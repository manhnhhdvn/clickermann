"""Detect Intel map missions and publish a correlated, atomic INI response."""
from __future__ import annotations

import argparse
import configparser
import ctypes
import os
from pathlib import Path
import re
import sys
import time
from dataclasses import dataclass

import cv2
import numpy as np

from recognition_evidence import daily_cycle, prepare_evidence, write_evidence

ROOT = Path(__file__).resolve().parent
REFERENCE_SIZE = (816, 1452)
KINDS = ("sword", "tent", "monster")
# Sample the glyph and colored head at eight distinctive positions in the
# reference crop. All samples are inside the normal circular marker head.
SIGNATURE_OFFSETS = ((-6, 18), (6, 18), (-24, 12), (24, -12),
                     (-24, 0), (-12, 18), (12, -24), (24, 12))


@dataclass(frozen=True)
class Mission:
    kind: str
    x: int
    y: int
    score: float


def template(name: str, mode: int = cv2.IMREAD_COLOR) -> np.ndarray:
    image = cv2.imread(str(ROOT / "intel_templates" / f"{name}.png"), mode)
    if image is None:
        raise ValueError(f"Missing Intel template: {name}")
    return image


def normalize(image: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    if width < 350 or height < 620 or abs(width / height - 816 / 1452) > 0.025:
        raise ValueError("Unexpected Intel game crop dimensions")
    return cv2.resize(image, REFERENCE_SIZE, interpolation=cv2.INTER_LINEAR)


def marker_head_color(hsv: np.ndarray, x: int, y: int) -> bool:
    if not (29 <= x < hsv.shape[1] - 29 and 29 <= y < hsv.shape[0] - 29):
        return False
    roi = hsv[y - 29:y + 30, x - 29:x + 30]
    yy, xx = np.ogrid[-29:30, -29:30]
    disk = xx * xx + yy * yy <= 29 ** 2
    hue, saturation, value = cv2.split(roi)
    colored = disk & (saturation > 95) & (value > 50) & (value < 235)
    count = np.count_nonzero(colored)
    if count < 350:
        return False
    eligible = ((hue >= 12) & (hue <= 27)) | ((hue >= 95) & (hue <= 145))
    return np.count_nonzero(colored & eligible) >= 0.80 * count


def marker_context(hsv: np.ndarray, x: int, y: int) -> bool:
    if not (44 <= x < hsv.shape[1] - 44 and 44 <= y < hsv.shape[0] - 44):
        return False
    if not marker_head_color(hsv, x, y):
        return False
    roi = hsv[y - 44:y + 45, x - 44:x + 45]
    yy, xx = np.ogrid[-44:45, -44:45]
    # Circular pin heads have a dark rim on both sides of the glyph.
    side = (xx * xx + yy * yy >= 34 ** 2) & (xx * xx + yy * yy <= 45 ** 2) & (abs(yy) < 25)
    dark = roi[:, :, 2] < 100
    return all(np.count_nonzero(side & dark & half) >= 35 for half in (xx < 0, xx > 0))


def badge_shoulder_visible(hsv: np.ndarray, x: int, y: int) -> bool:
    # A nearby pin does not necessarily cover this one: the entire shoulder
    # may be drawn in front. Require the colored inner rim and dark outer rim
    # along the arc traversed by the completion badge, in all three sectors.
    roi = hsv[y - 46:y + 47, x - 46:x + 47]
    if roi.shape[:2] != (93, 93):
        return False
    yy, xx = np.ogrid[-46:47, -46:47]
    radius = np.hypot(xx, yy)
    angle = np.degrees(np.arctan2(yy, xx))
    hue, saturation, value = cv2.split(roi)
    eligible = ((hue >= 12) & (hue <= 27)) | ((hue >= 95) & (hue <= 145))
    bright = eligible & (saturation > 95) & (value > 145)
    dark = value < 115
    for low, high in ((-75, -55), (-55, -35), (-35, -15)):
        sector = (angle >= low) & (angle < high)
        inner = sector & (radius >= 35) & (radius <= 39)
        outer = sector & (radius >= 40) & (radius <= 46)
        # A contrast check distinguishes the pin rim from a neighboring dark
        # area, while tolerating minor capture brightness changes.
        contrast = np.median(value[inner]) - np.median(value[outer])
        if np.mean(bright[inner]) < 0.60 or np.mean(dark[outer]) < 0.35 or contrast < 40:
            return False
    return True


def completion_badge(hsv: np.ndarray, x: int, y: int, tick: np.ndarray) -> str:
    # A completed pin has a green check on a small white disk at its
    # upper-right shoulder. Match the check shape and require the white rim.
    patch = hsv[max(0, y-45):y+5, x+3:x+50]
    if patch.shape[0] != 50 or patch.shape[1] < 32:
        return "uncertain"
    green = cv2.inRange(patch, (40, 75, 65), (75, 255, 255))
    best = 0.0
    partial = False
    for scale in (0.9, 1.0, 1.1):
        glyph = cv2.resize(tick, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
        h, w = glyph.shape
        _, score, _, (left, top) = cv2.minMaxLoc(
            cv2.matchTemplate(green, glyph, cv2.TM_CCOEFF_NORMED)
        )
        cx, cy = x + 3 + left + w // 2, y - 45 + top + h // 2
        if not (18 <= cx-x <= 34 and -28 <= cy-y <= -12):
            continue
        disk = hsv[cy-17:cy+18, cx-17:cx+18]
        if disk.shape[:2] != (35, 35):
            if score >= 0.55:
                return "uncertain"
            continue
        yy, xx = np.ogrid[-17:18, -17:18]
        ring = (xx*xx + yy*yy >= 10**2) & (xx*xx + yy*yy <= 15**2)
        white = (disk[:, :, 1] <= 86) & (disk[:, :, 2] >= 175)
        white_ratio = np.count_nonzero(white & ring) / np.count_nonzero(ring)
        if white_ratio >= 0.70:
            best = max(best, score)
        # A partly covered green tick may lose most of its white rim.
        # Never promote this ambiguous pin into the actionable list.
        if score >= 0.35 and white_ratio >= 0.30:
            partial = True
    if best >= 0.78:
        return "completed"
    if partial:
        return "uncertain"
    return ""


def find_missions(image: np.ndarray, diagnostics: dict | None = None) -> tuple[list[Mission], bool]:
    """Return confident frontmost glyphs and whether another glyph is ambiguous."""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    white = cv2.inRange(hsv, (0, 0, 185), (179, 76, 255))
    candidates: list[Mission] = []
    unverified_heads: list[Mission] = []
    edge_uncertain = False
    for kind in KINDS:
        original = template(kind, cv2.IMREAD_GRAYSCALE)
        for scale in (0.90, 1.0, 1.10):
            glyph = cv2.resize(original, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
            h, w = glyph.shape
            scores = cv2.matchTemplate(white, glyph, cv2.TM_CCOEFF_NORMED)
            scores[:max(0, 194 - h // 2)] = -1
            scores[1290 - h // 2:] = -1
            for _ in range(60):
                _, score, _, (left, top) = cv2.minMaxLoc(scores)
                if score < 0.70:
                    break
                x, y = left + w // 2, top + h // 2
                if marker_context(hsv, x, y):
                    candidates.append(Mission(kind, x, y, score))
                elif score >= 0.80:
                    if not (44 <= x < 772):
                        # The glyph is clear but the marker rim is clipped.
                        edge_uncertain = True
                    elif marker_head_color(hsv, x, y):
                        # A strongly matching glyph with a colored mission
                        # head but missing rim may be partially overlapped.
                        unverified_heads.append(Mission(kind, x, y, score))
                scores[max(0, top - 35):top + 36, max(0, left - 35):left + 36] = -1

    chosen: list[Mission] = []
    completed: list[Mission] = []
    uncertain = edge_uncertain
    tick = template("completed_tick", cv2.IMREAD_GRAYSCALE)
    for item in sorted(candidates, key=lambda candidate: -candidate.score):
        if any((item.x - previous.x) ** 2 + (item.y - previous.y) ** 2 < 55 ** 2
               for previous in chosen):
            continue
        nearby_completed = [
            (item.x - previous.x)**2 + (item.y - previous.y)**2 for previous in completed
            if (item.x - previous.x)**2 + (item.y - previous.y)**2 < 55**2
        ]
        if nearby_completed:
            # If a separate visible glyph sits behind a completed front pin,
            # skip its unsafe coordinate but do not declare the map empty.
            if min(nearby_completed) >= 18**2 and item.score >= 0.75:
                uncertain = True
            continue
        badge = completion_badge(hsv, item.x, item.y, tick)
        if badge == "completed":
            completed.append(item)
        elif item.score < 0.80 or badge == "uncertain":
            uncertain = True
        else:
            # A nearby head can hide the upper-right badge entirely. Only a
            # clearly visible shoulder establishes the pin is unobscured.
            covered_badge = any(
                other.score >= 0.80
                and (other.x - item.x)**2 + (other.y - item.y)**2 >= 45**2
                and (other.x - item.x - 26)**2 + (other.y - item.y + 20)**2 < 58**2
                for other in candidates
            )
            if covered_badge and not badge_shoulder_visible(hsv, item.x, item.y):
                uncertain = True
            else:
                chosen.append(item)
    # Do not let a strong but unverified head turn into an empty scan.
    # Ignore duplicate scale matches of the same already classified pin.
    if any(not any((head.x - item.x)**2 + (head.y - item.y)**2 < 18**2
                   for item in chosen + completed) for head in unverified_heads):
        uncertain = True
    # Completed pins are not actionable and must not be mistaken for unknown
    # heads in the empty-map fallback. Others still keep the window pending.
    if not chosen and not uncertain:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        circles = cv2.HoughCircles(
            cv2.GaussianBlur(gray, (5, 5), 0), cv2.HOUGH_GRADIENT, 1.2, 45,
            param1=100, param2=26, minRadius=32, maxRadius=47,
        )
        if circles is not None:
            uncertain = any(
                194 < y < 1290 and marker_context(hsv, round(x), round(y))
                and not any((x - item.x)**2 + (y - item.y)**2 < 26**2 for item in completed)
                for x, y, _ in circles[0]
            )
    if diagnostics is not None:
        diagnostics["completed_count"] = len(completed)
    chosen.sort(key=lambda item: (KINDS.index(item.kind), item.y, item.x))
    return chosen, uncertain


def capture_desktop(diagnostics: dict | None = None):
    from PIL import ImageGrab

    if os.name != "nt":
        raise RuntimeError("Desktop capture requires Windows")
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except AttributeError:
        user32.SetProcessDPIAware()
    left, top, desktop_width, desktop_height = (user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))
    desktop = ImageGrab.grab(all_screens=True)
    if diagnostics is not None:
        diagnostics["desktop_rect"] = f"{left},{top},{desktop_width},{desktop_height}"
        diagnostics["capture_size"] = f"{desktop.width}x{desktop.height}"
    if desktop.size != (desktop_width, desktop_height):
        raise RuntimeError("Capture and physical desktop dimensions differ")
    return desktop, left, top


def crop_game(desktop, left: int, top: int, x: int, y: int, width: int, height: int) -> np.ndarray:
    box = (x - left, y - top, x - left + width, y - top + height)
    if width <= 0 or height <= 0 or box[0] < 0 or box[1] < 0 or box[2] > desktop.width or box[3] > desktop.height:
        raise ValueError("Intel crop outside desktop")
    return cv2.cvtColor(np.asarray(desktop.crop(box)), cv2.COLOR_RGB2BGR)


def capture_game(x: int, y: int, width: int, height: int, diagnostics: dict | None = None) -> np.ndarray:
    return crop_game(*capture_desktop(diagnostics), x, y, width, height)


def interpret(image: np.ndarray, mode: str, origin: tuple[int, int],
              target: tuple[str, int, int] | None = None,
              diagnostics: dict | None = None) -> tuple[str, list[Mission]]:
    normalized = normalize(image)
    # A failed/blank capture is not evidence that the mission list is empty.
    # No map background, title, anchor or intermediate UI classification.
    if np.all(np.ptp(image, axis=(0, 1)) <= 1):
        if diagnostics is not None:
            diagnostics["capture_error"] = "blank_frame"
        return "error", []
    missions, uncertain = find_missions(normalized, diagnostics)
    height, width = image.shape[:2]
    translated = [
        Mission(item.kind, origin[0] + round(item.x * width / 816),
                origin[1] + round(item.y * height / 1452), item.score)
        for item in missions
    ]
    if mode == "verify":
        assert target is not None
        kind, x, y = target
        matches = [item for item in translated if item.kind == kind and
                   (item.x - x) ** 2 + (item.y - y) ** 2 <= 10 ** 2]
        if matches:
            return "verified", matches[:1]
        return ("uncertain" if uncertain else "stale"), []
    return ("uncertain" if uncertain else "ok"), translated


def mission_signature(image: np.ndarray, origin: tuple[int, int], mission: Mission) -> list[tuple[int, int, int]]:
    """Read eight native pixels from the exact frame that produced the mission."""
    height, width = image.shape[:2]
    signature = []
    for dx, dy in SIGNATURE_OFFSETS:
        x = mission.x + round(dx * width / REFERENCE_SIZE[0])
        y = mission.y + round(dy * height / REFERENCE_SIZE[1])
        if not (origin[0] <= x < origin[0] + width and origin[1] <= y < origin[1] + height):
            return []
        blue, green, red = map(int, image[y - origin[1], x - origin[0]])
        signature.append((x, y, red + 256 * green + 65536 * blue))
    return signature


def publish(args: argparse.Namespace, status: str, missions: list[Mission], detail: str = "", diagnostics: dict | None = None,
            recognition: dict[str, str] | None = None, image: np.ndarray | None = None) -> None:
    config = configparser.ConfigParser()
    config["result"] = {
        "request_id": args.request_id, "account": str(args.account), "slot": str(args.slot),
        "shift": str(args.shift), "epoch": str(args.epoch), "status": status,
        "count": str(len(missions)),
        "detail": detail.replace("\n", " ").replace("\r", " ").replace("%", "%%"),
    }
    config["result"].update(recognition or {})
    if diagnostics is not None:
        config["diagnostics"] = {key: str(value) for key, value in diagnostics.items()}
    for index, item in enumerate(missions, 1):
        config[f"item{index}"] = {"kind": item.kind, "x": str(item.x), "y": str(item.y)}
        if image is not None:
            signature = mission_signature(image, (args.x + args.shift, args.y), item)
            section = config[f"item{index}"]
            section["pixel_count"] = str(len(signature))
            for i, (x, y, color) in enumerate(signature, 1):
                section[f"pixel{i}_x"] = str(x)
                section[f"pixel{i}_y"] = str(y)
                section[f"pixel{i}_color"] = str(color)
    write_response(f"intel_scan_{args.request_id}.ini", config)


def write_response(filename: str, config: configparser.ConfigParser) -> None:
    path = ROOT / filename
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="ascii", errors="backslashreplace") as stream:
        config.write(stream)
    os.replace(temporary, path)


def empty_map_pixels(image: np.ndarray, origin: tuple[int, int], shift: int) -> tuple[int, int]:
    """Read the same two map colors on the unmodified mission-scan crop."""
    def pixel(x: int, y: int) -> int:
        local_x, local_y = x + shift - origin[0], y - origin[1]
        if not (0 <= local_x < image.shape[1] and 0 <= local_y < image.shape[0]):
            return -1
        blue, green, red = map(int, image[local_y, local_x])
        return red + 256 * green + 65536 * blue

    green = pixel(109, 999)
    return green, -1 if green == 9099789 else pixel(325, 992)


def scan_one(args: argparse.Namespace, capture, deferred=None) -> None:
    if not re.fullmatch(r"[0-9_]{1,80}", args.request_id):
        raise ValueError("Invalid request ID")
    origin = (args.x + args.shift, args.y)
    diagnostics = {
        "mode": args.mode,
        "crop_rect": f"{origin[0]},{origin[1]},{args.width},{args.height}",
    }
    detail = ""
    missions = []
    image = None
    try:
        if (not 1 <= args.account <= 6 or not 0 <= args.slot <= 6
                or (args.account >= 4 and args.slot == 0)
                or args.shift != ((args.account - 1) % 3) * 600):
            raise ValueError("Invalid account context")
        image = capture(*origin, args.width, args.height, diagnostics)
        diagnostics["crop_size"] = f"{image.shape[1]}x{image.shape[0]}"
        if args.debug:
            diagnostics["debug_crop"] = f"intel_debug_{args.request_id}.png"
        if args.mode == "verify":
            green, white = empty_map_pixels(image, origin, args.shift)
            diagnostics.update(verify_map_green=green, verify_map_white=white,
                               verify_kind=args.kind, verify_x=args.target_x,
                               verify_y=args.target_y)
            if green != 9099789 and white != 16777215:
                status = "stale"
                detail = "verify_map_unconfirmed"
            else:
                status, missions = interpret(
                    image, args.mode, origin, (args.kind, args.target_x, args.target_y),
                    diagnostics
                )
        else:
            status, missions = interpret(
                image, args.mode, origin, (args.kind, args.target_x, args.target_y),
                diagnostics
            )
        # Only an empty scan needs map evidence, and it must refer to the
        # exact captured frame rather than a later screenshot of the window.
        if args.mode == "scan" and status == "ok" and not missions:
            diagnostics["empty_map_green"], diagnostics["empty_map_white"] = empty_map_pixels(
                image, origin, args.shift
            )
    except Exception as exc:
        status = "error"
        detail = str(exc)
    if status == "error":
        detail = " ".join(filter(None, (
            detail, *(f"{key}={value}" for key, value in diagnostics.items())
        )))
    issue = ""
    if status == "error":
        issue = "intel_scan_failed"
    elif status == "uncertain" and not missions:
        issue = "intel_uncertain"
    elif args.mode == "scan" and not missions and status == "ok" and not (
        diagnostics.get("empty_map_green") == 9099789 or diagnostics.get("empty_map_white") == 16777215
    ):
        issue = "intel_empty_map_unconfirmed"
    fields, job = prepare_evidence("intel", args.request_id, args.account, args.slot, args.shift,
                                   (*origin, args.width, args.height), image, issue, epoch=args.epoch)
    publish(args, status, missions, detail, diagnostics, fields,
            image=image if args.mode == "scan" or status == "verified" else None)
    debug = (ROOT / f"intel_debug_{args.request_id}.png", image) if args.debug and image is not None else None
    if deferred is None:
        flush_scan_evidence([(job, debug)])
    elif job is not None or debug is not None:
        deferred.append((job, debug))


def flush_scan_evidence(deferred) -> None:
    for job, debug in deferred:
        if job is not None:
            write_evidence(ROOT, job)
        if debug is not None:
            path, image = debug
            try:
                cv2.imwrite(str(path), image)
            except (OSError, cv2.error):
                pass


def cleanup() -> None:
    # Retain recent responses and opted-in crops for troubleshooting.
    for pattern in ("intel_scan_*.ini", "intel_debug_*.png"):
        recent = []
        for path in ROOT.glob(pattern):
            try:
                modified = path.stat().st_mtime
                if time.time() - modified > 86400:
                    path.unlink()
                else:
                    recent.append((modified, path))
            except OSError:
                pass
        if pattern == "intel_debug_*.png":
            for _, path in sorted(recent, reverse=True)[60:]:
                try:
                    path.unlink()
                except OSError:
                    pass


def batch_main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request_id")
    for field in ("epoch", "x", "y", "width", "height"):
        parser.add_argument(field, type=int)
    parser.add_argument("accounts", nargs="+", type=int, help="Account, slot and shift triples")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9_]{1,78}", args.request_id):
        raise ValueError("Invalid batch request ID")
    if len(args.accounts) not in (3, 6, 9):
        raise ValueError("Expected one to three account/slot/shift triples")
    contexts = list(zip(args.accounts[::3], args.accounts[1::3], args.accounts[2::3]))
    accounts = [account for account, _, _ in contexts]
    shifts = [shift for _, _, shift in contexts]
    if len(set(accounts)) != len(accounts) or len(set(shifts)) != len(shifts):
        raise ValueError("Batch contains duplicate accounts or physical shifts")
    batch_contexts = ",".join(f"{account}:{slot}:{shift}" for account, slot, shift in contexts)
    # Snapshot once before detecting any icons; every crop observes that frame.
    desktop_diagnostics = {}
    desktop = None
    capture_error = ""
    try:
        desktop = capture_desktop(desktop_diagnostics)
    except Exception as exc:
        capture_error = str(exc)
        # Distinguish failure of the shared desktop snapshot from an error
        # in one crop. Publish this before any per-account error responses.
        failure = configparser.ConfigParser()
        failure["result"] = {
            "request_id": args.request_id, "epoch": str(args.epoch),
            "status": "desktop_error",
            "recognition_cycle": str(daily_cycle()),
            "contexts": batch_contexts,
        }
        try:
            write_response(f"intel_scan_{args.request_id}_batch.ini", failure)
        except OSError:
            pass

    def crop_snapshot(x, y, width, height, diagnostics):
        diagnostics.update(desktop_diagnostics)
        if desktop is None:
            diagnostics["desktop_capture_failed"] = 1
            diagnostics["batch_contexts"] = batch_contexts
            raise RuntimeError(capture_error or "Desktop capture failed")
        return crop_game(*desktop, x, y, width, height)

    deferred = []
    for account, slot, shift in contexts:
        individual = argparse.Namespace(
            request_id=f"{args.request_id}_{account}", account=account, slot=slot,
            shift=shift, epoch=args.epoch, x=args.x, y=args.y, width=args.width,
            height=args.height, mode="scan", kind="none", target_x=0, target_y=0,
            debug=args.debug,
        )
        try:
            scan_one(individual, crop_snapshot, deferred)
        except OSError:
            # A failed result file must not prevent the other crops from
            # publishing; the macro treats the missing response as pending.
            continue
    flush_scan_evidence(deferred)
    cleanup()


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "batch":
        batch_main(sys.argv[2:])
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("request_id")
    for field in ("account", "slot", "shift", "epoch", "x", "y", "width", "height"):
        parser.add_argument(field, type=int)
    parser.add_argument("mode", choices=("scan", "verify"))
    parser.add_argument("kind", choices=(*KINDS, "none"))
    parser.add_argument("target_x", type=int)
    parser.add_argument("target_y", type=int)
    parser.add_argument("--debug", action="store_true", help="Save only the requested game crop for diagnostics")
    scan_one(parser.parse_args(), capture_game)
    cleanup()


if __name__ == "__main__":
    main()
