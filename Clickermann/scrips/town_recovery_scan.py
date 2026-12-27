"""Classify a rare failed Town recovery without performing any game action."""
from __future__ import annotations

import argparse
import configparser
from functools import lru_cache
import hashlib
from pathlib import Path
import re
import subprocess
import time
import unicodedata

import cv2
import numpy as np

from intel_scan import capture_game, write_response
from recognition_evidence import prepare_evidence, write_evidence
from town_window import capture_ownership, window_owner

ROOT = Path(__file__).resolve().parent
WIDTH, HEIGHT, TOP = 550, 1007, 32
TEMPLATES = ROOT / "town_recovery_templates"
RECONNECT_REGION = (326, 590, 510, 664)
PROMO_CLOSE_REGION = (460, 110, 510, 161)


def white_mask(image: np.ndarray) -> np.ndarray:
    return (image.min(axis=2) >= 225).astype(np.uint8) * 255


def back_mask(image: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, (78, 25, 160), (108, 105, 255))


def match(mask: np.ndarray, names: tuple[str, ...], region: tuple[int, int, int, int]):
    x, y, right, bottom = region
    crop = mask[y:bottom, x:right]
    best = (0.0, None, None)
    for name in names:
        original = cv2.imread(str(TEMPLATES / f"{name}.png"), cv2.IMREAD_GRAYSCALE)
        if original is None:
            raise ValueError(f"Missing Town recovery template: {name}")
        for scale in (0.9, 1.0, 1.1):
            template = cv2.resize(original, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
            height, width = template.shape
            if height > crop.shape[0] or width > crop.shape[1]:
                continue
            _, score, _, (col, row) = cv2.minMaxLoc(cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED))
            if score > best[0]:
                best = (float(score), (x + col, y + row), template)
    return best


def guard_points(image: np.ndarray, mask: np.ndarray, match_result) -> tuple[tuple[int, int, int], ...]:
    _, (left, top), template = match_result
    height, width = template.shape
    # Pick three separated foreground pixels from the actual recognized glyph.
    # The macro rechecks the same pixels before clicking the fixed control.
    foreground = (template > 0) & (mask[top:top + height, left:left + width] > 0)
    rows, cols = np.where(foreground)
    if len(cols) < 12:
        return ()
    points = []
    for part in np.array_split(np.argsort(cols), 3):
        index = part[len(part) // 2]
        x, y = left + int(cols[index]), top + int(rows[index])
        blue, green, red = map(int, image[y, x])
        points.append((x, y + TOP, red + 256 * green + 65536 * blue))
    return tuple(points)


def back_page_signature(image: np.ndarray, match_result) -> str:
    # Compare the stable heading next to Back. Animations and changing
    # content elsewhere on the page must not authorize another Back click.
    _, (left, top), _ = match_result
    heading = image[top + 3:top + 42, left + 60:left + 260].min(axis=2)
    # Soft white coverage keeps antialiased Japanese strokes stable under
    # subpixel motion and modest brightness changes. Quantize each cell
    # to one digit so Clickermann can compare a compact signature.
    soft_white = np.clip((heading.astype(np.float32) - 160) / 70, 0, 1)
    cells = cv2.resize(soft_white, (24, 6), interpolation=cv2.INTER_AREA)
    return "".join(str(int(value)) for value in np.rint(cells * 9).ravel())


def device_conflict(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    japanese = re.sub(r"\s+", "", normalized)
    if "他のデバイス" in japanese and "ログイン" in japanese and "ログアウト" in japanese:
        return True
    english = " ".join(normalized.split())
    return bool(re.search(
        r"\b(?:logged|signed|logging) in\b[^.!?]{0,40}"
        r"\b(?:another|(?:an )?other|a different) device\b", english,
    ))


def read_reconnect_notice(gray: np.ndarray) -> str:
    scaled = cv2.resize(gray, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    _, binary = cv2.threshold(scaled, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    try:
        proc = subprocess.run(
            ["tesseract", "stdin", "stdout", "--psm", "6", "-l", "eng+jpn"],
            input=cv2.imencode(".png", binary)[1].tobytes(), capture_output=True,
            timeout=3, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout.decode("utf-8", "replace") if proc.returncode == 0 else ""


def reconnect_notice_matches(image: np.ndarray, button_top: int) -> bool:
    # The notice is above the Reconnect label. Exclude the other button,
    # the dialog title and the game screen behind the dialog.
    gray = cv2.cvtColor(image[button_top - 180:button_top - 70, 39:513], cv2.COLOR_BGR2GRAY)
    ink = cv2.inRange(gray, 0, 165)
    score, _, _ = match(ink, ("device_conflict_ja", "device_conflict_en"),
                        (0, 0, ink.shape[1], ink.shape[0]))
    return score >= 0.84 or device_conflict(read_reconnect_notice(gray))


@lru_cache(maxsize=2)
def promo_template(name: str) -> np.ndarray:
    template = cv2.imread(str(TEMPLATES / f"promo_winter_carol_{name}.png"))
    if template is None:
        raise ValueError(f"Missing Town promo template: {name}")
    return template


def winter_carol_close(image: np.ndarray):
    """Find the close control only when the same promo artwork is present."""
    x, y, right, bottom = PROMO_CLOSE_REGION
    close = promo_template("close")
    result = cv2.matchTemplate(image[y:bottom, x:right], close, cv2.TM_CCOEFF_NORMED)
    _, score, _, (dx, dy) = cv2.minMaxLoc(result)
    if score < 0.94:
        return (), {}
    x, y = x + dx, y + dy
    art = promo_template("art")
    art_x, art_y = x - 150, y + 36
    observed = image[art_y:art_y + art.shape[0], art_x:art_x + art.shape[1]]
    if cv2.matchTemplate(observed, art, cv2.TM_CCOEFF_NORMED).item() < 0.94:
        return (), {}
    width, height = close.shape[1], close.shape[0]
    close_x, close_y = x + width // 2, y + height // 2
    guards = []
    for px, py in ((close_x, close_y), (art_x + 24, art_y + 29), (art_x + 65, art_y + 36)):
        blue, green, red = map(int, image[py, px])
        guards.append((px, py + TOP, red + 256 * green + 65536 * blue))
    return tuple(guards), {"popup_x": close_x, "popup_y": close_y + TOP}


def classify(image: np.ndarray, *, verify_reconnect: bool = False):
    if image.shape != (HEIGHT, WIDTH, 3) or np.all(np.ptp(image, axis=(0, 1)) <= 1):
        return "unknown", (), {}
    white = white_mask(image)
    reconnect = match(white, ("reconnect_en", "reconnect_ja", "reconnect_en_device"), RECONNECT_REGION)
    diagnostics = {"reconnect_score": round(reconnect[0], 3)}
    if reconnect[0] >= 0.78:
        _, (left, top), template = reconnect
        if verify_reconnect and reconnect_notice_matches(image, top):
            guards = guard_points(image, white, reconnect)
            if guards:
                height, width = template.shape
                diagnostics.update(device_conflict=1, reconnect_x=left + width // 2,
                                   reconnect_y=top + height // 2 + TOP)
                return "reconnect", guards, diagnostics
        return "reconnect", (), diagnostics

    guards, popup = winter_carol_close(image)
    if guards:
        return "popup_close", guards, diagnostics | popup

    nav_region = (475, 972, 550, 1006)
    town = match(white, ("town_en", "town_ja"), nav_region)
    world = match(white, ("world_en", "world_ja"), nav_region)
    diagnostics.update(town_score=round(town[0], 3), world_score=round(world[0], 3))
    if town[0] >= 0.80 and town[0] - world[0] >= 0.08:
        return "town", (), diagnostics
    if world[0] >= 0.80 and world[0] - town[0] >= 0.08:
        guards = guard_points(image, white, world)
        return ("world", guards, diagnostics) if guards else ("unknown", (), diagnostics)

    cyan = back_mask(image)
    back = match(cyan, ("back", "back_profile"), (0, 0, 80, 65))
    diagnostics["back_score"] = round(back[0], 3)
    if back[0] >= 0.80:
        guards = guard_points(image, cyan, back)
        diagnostics["back_page_signature"] = back_page_signature(image, back)
        return ("back", guards, diagnostics) if guards else ("unknown", (), diagnostics)
    return "unknown", (), diagnostics


def no_progress_reason(state, fingerprint, signature, previous, previous_back, clicks, switched):
    """Describe the existing CMS stop rule for this frame. CMS decides whether to stop."""
    if state not in {"back", "world", "popup_close"} or not clicks:
        return ""
    if clicks >= 4:
        return "click_limit"
    if state == "world" and switched:
        return "world_already_switched"
    if fingerprint == previous:
        return "same_frame"
    if state == "back" and len(previous_back) == 144 and len(signature) == 144:
        if sum(abs(int(a) - int(b)) for a, b in zip(signature, previous_back)) <= 110:
            return "same_heading"
    return ""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request_id")
    parser.add_argument("account", type=int, choices=range(1, 7))
    parser.add_argument("slot", type=int, choices=range(7))
    parser.add_argument("shift", type=int, choices=(0, 600, 1200))
    parser.add_argument("previous", nargs="?", default="-")
    parser.add_argument("previous_back", nargs="?", default="-")
    parser.add_argument("clicks", nargs="?", type=int, choices=range(5), default=0)
    parser.add_argument("switched", nargs="?", type=int, choices=(0, 1), default=0)
    parser.add_argument("--reconnect-failure", action="store_true")
    args = parser.parse_args()
    if (args.previous != "-" and not re.fullmatch(r"[0-9a-f]{64}", args.previous)) or (
            args.previous_back != "-" and not re.fullmatch(r"[0-9]{144}", args.previous_back)):
        parser.error("Invalid previous Town scan")
    if not re.fullmatch(r"\d+_\d+_\d+", args.request_id) or args.shift != (args.account - 1) % 3 * 600:
        parser.error("Invalid recovery request context")
    if args.slot == 0 and args.account > 3:
        parser.error("A shared-position account requires a slot")
    response = configparser.ConfigParser()
    response["result"] = {}
    result = response["result"]
    result.update(request_id=args.request_id, account=str(args.account), slot=str(args.slot), shift=str(args.shift),
                  crop_rect=f"{args.shift},{TOP},{WIDTH},{HEIGHT}")
    diagnostics = {}
    image = None
    rect = (args.shift, TOP, WIDTH, HEIGHT)
    reason = ""
    owner = {"window_owner": "unavailable"}
    try:
        before = window_owner(rect)
        image = capture_game(*rect)
        owner = capture_ownership(before, window_owner(rect))
        if args.reconnect_failure:
            state, guards = "unknown", ()
        else:
            state, guards, diagnostics = classify(image, verify_reconnect=owner["window_owner"] == "game")
            if state == "popup_close" and owner["window_owner"] != "game":
                state, guards = "unknown", ()
        result.update(status="ok", state=state, fingerprint=hashlib.sha256(image.tobytes()).hexdigest())
        if state == "back":
            result["back_page_signature"] = diagnostics["back_page_signature"]
        if state == "popup_close":
            result.update(popup_x=str(args.shift + diagnostics["popup_x"]),
                          popup_y=str(diagnostics["popup_y"]))
        if diagnostics.get("device_conflict"):
            result.update(device_conflict="1", reconnect_x=str(args.shift + diagnostics["reconnect_x"]),
                          reconnect_y=str(diagnostics["reconnect_y"]))
        reason = no_progress_reason(state, result["fingerprint"], result.get("back_page_signature", ""),
                                    args.previous, args.previous_back, args.clicks, args.switched)
        if reason:
            result["no_progress_reason"] = reason
        for index, (x, y, color) in enumerate(guards, 1):
            response[f"guard{index}"] = {"x": str(x + args.shift), "y": str(y), "color": str(color)}
    except Exception as error:
        result.update(status="error", state="unknown")
        diagnostics["detail"] = str(error).replace("\r", " ").replace("\n", " ").replace("%", "%%")
    diagnostics.update(owner)
    response["diagnostics"] = {key: str(value) for key, value in diagnostics.items()}
    issue = "town_scan_failed" if result["status"] == "error" else ("town_unknown" if result["state"] == "unknown" else "")
    if reason and result["status"] == "ok":
        issue = "town_no_progress"
    if args.reconnect_failure:
        issue = "town_reconnect_failed"
    fields, job = prepare_evidence("town", args.request_id, args.account, args.slot, args.shift,
                                   rect, image if owner["window_owner"] == "game" else None, issue)
    result.update(fields)
    write_response(f"town_recovery_{args.request_id}.ini", response)
    if job is not None:
        write_evidence(ROOT, job)
    cleanup()


def cleanup() -> None:
    for pattern in ("town_recovery_*.ini", "town_recovery_*.tmp"):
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
        if pattern.endswith(".ini"):
            for _, path in sorted(recent, reverse=True)[240:]:
                try:
                    path.unlink()
                except OSError:
                    pass



if __name__ == "__main__":
    main()
