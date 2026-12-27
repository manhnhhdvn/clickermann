"""Read the three Arrow Town training clocks from one physical game capture."""
from __future__ import annotations

import argparse
import configparser
import hashlib
from copy import deepcopy
from datetime import datetime, timezone, tzinfo
from functools import lru_cache
from pathlib import Path
import re
import time

import cv2
import numpy as np

from discord_status import interprocess_lock
from intel_scan import capture_desktop, crop_game, write_response
from recognition_evidence import TRAINING_UNREAD_REASONS, prepare_evidence, write_evidence

ROOT = Path(__file__).resolve().parent
HELPER_PROTOCOL = "3"
TENTATIVE_QUALITY = "unanimous_three"
SYMBOLS = "0123456789:"
TROOPS = ("infantry", "cavalry", "archer")
# Physical screen coordinates from the existing Clickermann layout. The red
# arrows are at y=462/520/574; the timers are directly below those controls.
CROP_LEFT, CROP_TOP, CROP_WIDTH, CROP_HEIGHT = 55, 430, 250, 215
# Separate bounded bands relative to the existing physical row controls.
# The rendered timer bars may shift within these bands with desktop scaling.
ROW_BANDS = ((462, 500), (518, 556), (573, 611))
BAR_SIDE_RANGES = ((78, 122), (235, 270))
TIMER_LEFT, TIMER_RIGHT = 110, 240


def normalized_glyph(mask: np.ndarray):
    yy, xx = np.nonzero(mask)
    if not len(yy):
        return None
    glyph = mask[yy.min():yy.max() + 1, xx.min():xx.max() + 1].astype(np.float32)
    return cv2.resize(glyph, (20, 24), interpolation=cv2.INTER_LINEAR), glyph.shape[1] / glyph.shape[0], glyph.shape[0]


@lru_cache(maxsize=1)
def glyph_templates():
    """Small real-font atlas from the user's Arrow Town screenshots."""
    atlas = cv2.imread(str(ROOT / "training_timer_templates.png"), cv2.IMREAD_GRAYSCALE)
    if atlas is None or atlas.shape[0] != len(SYMBOLS) * 20 or atlas.shape[1] % 20:
        raise ValueError("Invalid training timer template atlas")
    bank = {}
    for row, symbol in enumerate(SYMBOLS):
        samples = []
        for col in range(atlas.shape[1] // 20):
            cell = atlas[row * 20:(row + 1) * 20, col * 20:(col + 1) * 20]
            yy, xx = np.nonzero(cell)
            if not len(yy):
                continue
            glyph = cell[:yy.max() + 1, :xx.max() + 1]
            # Model physical-pixel quantization and antialiasing of the same font.
            for scale in (0.58, 0.68, 0.78, 0.9, 1.0):
                scaled = cv2.resize(glyph, (max(1, round(glyph.shape[1] * scale)),
                                             max(1, round(glyph.shape[0] * scale))), interpolation=cv2.INTER_AREA)
                for threshold in (135, 155, 175, 195):
                    norm = normalized_glyph(scaled >= threshold)
                    if norm is not None:
                        samples.append(norm)
            # The same font can land on fractional physical pixels when the
            # emulator is resized. Preserve the existing confidence gate.
            padded = np.pad(glyph, 3)
            for dx, dy in ((0, 0), (0.5, 0), (0, 0.5), (0.5, 0.5)):
                shifted = cv2.warpAffine(
                    padded, np.float32([[1, 0, dx], [0, 1, dy]]),
                    (padded.shape[1], padded.shape[0]), flags=cv2.INTER_LINEAR,
                )
                for scale in (0.64, 0.69, 0.74):
                    scaled = cv2.resize(shifted, (
                        max(1, round(shifted.shape[1] * scale)),
                        max(1, round(shifted.shape[0] * scale)),
                    ), interpolation=cv2.INTER_AREA)
                    for threshold in (140, 160, 180):
                        norm = normalized_glyph(scaled >= threshold)
                        if norm is not None:
                            samples.append(norm)
        if not samples:
            raise ValueError(f"Missing training glyph {symbol}")
        unique = {(shape.tobytes(), round(aspect, 3)): (shape, aspect)
                  for shape, aspect, _ in samples}
        bank[symbol] = (np.stack([sample[0] for sample in unique.values()]),
                        np.array([sample[1] for sample in unique.values()], dtype=np.float32))
    return bank


def classify_glyph(mask: np.ndarray, colon: bool, line_height: int):
    norm = normalized_glyph(mask)
    if norm is None:
        return []
    glyph, aspect, height = norm
    if colon:
        if not 0.25 * line_height <= height <= 0.8 * line_height:
            return []
    elif not 0.7 * line_height <= height <= 1.2 * line_height:
        return []
    scores = []
    for symbol in ":" if colon else "0123456789":
        shapes, aspects = glyph_templates()[symbol]
        distance = np.abs(aspects - aspect)
        allowed = distance <= 0.30
        if not allowed.any():
            continue
        shapes = shapes[allowed]
        intersection = np.minimum(shapes, glyph).sum(axis=(1, 2))
        union = np.maximum(shapes, glyph).sum(axis=(1, 2))
        best = float(np.max(intersection / np.maximum(union, 1) - 0.18 * distance[allowed]))
        scores.append((symbol, best))
    return sorted(scores, key=lambda item: -item[1])[:2]


def decode_at_threshold(whiteness: np.ndarray, threshold: int):
    """Fit exactly HH:MM:SS, including colon glyphs and variable digit widths."""
    mask = whiteness >= threshold
    yy, xx = np.nonzero(mask)
    if not len(xx):
        return None
    left, right = int(xx.min()), int(xx.max()) + 1
    top, bottom = int(yy.min()), int(yy.max()) + 1
    height, width = bottom - top, right - left
    if not (7 <= height <= 14 and 43 <= width <= 73):
        return None
    mask = mask[top:bottom, left:right]
    columns = mask.any(axis=0)

    @lru_cache(maxsize=None)
    def candidates(start: int, end: int, colon: bool):
        return classify_glyph(mask[:, start:end], colon, height)

    @lru_cache(maxsize=None)
    def fit(start: int, index: int):
        while start < width and not columns[start]:
            start += 1
        if index == 8:
            return [(0.0, "", 1.0)] if start == width else []
        if start == width:
            return []
        colon = index in (2, 5)
        minimum, maximum = (1, max(2, round(height * 0.4))) if colon else (max(2, round(height * 0.22)), round(height * 1.15))
        solutions = {}
        for glyph_width in range(minimum, maximum + 1):
            end = start + glyph_width
            if end > width or not columns[end - 1]:
                continue
            penalty = 0.015 if end < width and columns[end] else 0
            for symbol, score in candidates(start, end, colon):
                if score < 0.60:
                    continue
                for suffix_score, suffix, minimum_score in fit(end, index + 1):
                    text = symbol + suffix
                    result = (score + suffix_score - penalty, text, min(score, minimum_score))
                    if text not in solutions or result[0] > solutions[text][0]:
                        solutions[text] = result
        return sorted(solutions.values(), key=lambda item: -item[0])[:2]

    results = fit(0, 0)
    if not results:
        return None
    score, text, minimum_score = results[0]
    margin = score - results[1][0] if len(results) > 1 else 1.0
    return text, score / 8, minimum_score, margin


def parse_timer_seconds(text: str) -> int | None:
    if not re.fullmatch(r"[0-9]{2}:[0-9]{2}:[0-9]{2}", text):
        return None
    hours, minutes, seconds = map(int, text.split(":"))
    if hours >= 24 or minutes >= 60 or seconds >= 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


def read_timer(roi: np.ndarray, diagnostics: dict | None = None) -> int | None:
    # Green progress and black remainder are both dark in their minimum RGB
    # channel; white timer digits stay bright even across their boundary.
    diagnostics = diagnostics if diagnostics is not None else {}
    for key in ("decoded", "tentative_seconds", "tentative_quality", "tentative_decoded"):
        diagnostics.pop(key, None)
    whiteness = roi.min(axis=2)
    results = [result for threshold in (135, 150, 165)
               if (result := decode_at_threshold(whiteness, threshold)) is not None]
    diagnostics["predictions"] = " | ".join(
        f"{text} avg={score:.3f} min={minimum:.3f} margin={margin:.3f}"
        for text, score, minimum, margin in results
    )
    diagnostics["reason"] = "no_glyph_fit" if not results else "low_confidence"
    strong = [r for r in results if r[1] >= 0.88 and r[2] >= 0.70]
    if len({r[0] for r in strong}) > 1:
        diagnostics["reason"] = "conflicting_predictions"
        return None
    if strong:
        text = strong[0][0]
        supporting = [r for r in results if r[0] == text and r[1] >= 0.845 and r[2] >= 0.60]
        if len(supporting) >= 2 and max(r[1] for r in strong) >= 0.89 and max(r[3] for r in supporting) >= 0.03:
            seconds = parse_timer_seconds(text)
            if seconds is None:
                diagnostics["reason"] = "out_of_range"
                return None
            diagnostics["reason"] = "accepted"
            diagnostics["decoded"] = text
            return seconds
        diagnostics["reason"] = "insufficient_consensus"

    # Do not promote a weak frame by itself. For temporal confirmation,
    # require all three threshold fits to agree, meaningful minimum glyph
    # scores and separation from each competing reading. The existing
    # strong-confidence gate above remains unchanged.
    if (len(results) == 3 and len({r[0] for r in results}) == 1 and
            all(score >= 0.83 and minimum >= 0.62 and margin >= 0.025
                for _, score, minimum, margin in results) and
            max(r[1] for r in results) >= 0.88 and max(r[2] for r in results) >= 0.70):
        text = results[0][0]
        seconds = parse_timer_seconds(text)
        if seconds is not None and seconds > 0:
            diagnostics["reason"] = "tentative"
            diagnostics["tentative_seconds"] = seconds
            diagnostics["tentative_quality"] = TENTATIVE_QUALITY
            diagnostics["tentative_decoded"] = text
    return None


def find_bar_runs(crop: np.ndarray) -> list[tuple[int, int]]:
    """Find short horizontal green/black bands, using both sides of the clock."""
    blue, green, red = np.moveaxis(crop.astype(np.int16), 2, 0)
    background = (crop.max(axis=2) <= 55) | (
        (green >= 130) & (green - red >= 45) & (green - blue >= 20) & (blue > red)
    )
    sides = [(background[:, left - CROP_LEFT:right - CROP_LEFT].mean(axis=1) >= 0.82)
             for left, right in BAR_SIDE_RANGES]
    rows = np.flatnonzero(sides[0] & sides[1])
    runs = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)
    return [(int(run[0]), int(run[-1])) for run in runs
            if 10 <= len(run) <= 20 or (
                5 <= len(run) < 10 and (run[0] == 0 or run[-1] == CROP_HEIGHT - 1)
            )]


def read_clocks(crop: np.ndarray, diagnostics: dict | None = None) -> dict[str, int | None]:
    if crop.shape != (CROP_HEIGHT, CROP_WIDTH, 3):
        raise ValueError("Unexpected training timer crop")
    diagnostics = diagnostics if diagnostics is not None else {}
    for troop in TROOPS:
        for key in ("decoded", "tentative_seconds", "tentative_quality", "tentative_decoded"):
            diagnostics.pop(f"{troop}_{key}", None)
    clocks = dict.fromkeys(TROOPS)
    runs = find_bar_runs(crop)
    row_runs = [
        [(start, end) for start, end in runs
         if lower <= CROP_TOP + (start + end) / 2 <= upper
         and start >= 2 and end < CROP_HEIGHT - 2]
        for lower, upper in ROW_BANDS
    ]
    # Establish all three row positions before identifying any clock. The
    # bars themselves need not contain readable digits. A missing bar can
    # otherwise let two displaced clocks masquerade as different troops.
    for troop, candidates in zip(TROOPS, row_runs):
        diagnostics[f"{troop}_candidates"] = " ; ".join(
            f"y={start + CROP_TOP}..{end + CROP_TOP}" for start, end in candidates
        )
    if any(len(candidates) != 1 for candidates in row_runs):
        for troop, candidates in zip(TROOPS, row_runs):
            diagnostics[f"{troop}_reason"] = ("ambiguous_bars" if len(candidates) > 1 else
                                              "incomplete_row_geometry" if candidates else "no_bar")
        return clocks
    centers = [CROP_TOP + (candidates[0][0] + candidates[0][1]) / 2
               for candidates in row_runs]
    if any(abs(next_center - center - 56) > 8 for center, next_center in zip(centers, centers[1:])):
        for troop in TROOPS:
            diagnostics[f"{troop}_reason"] = "inconsistent_row_spacing"
        return clocks
    # A partially visible bar outside the three bands can be evidence of a
    # shifted sequence. Do not accept clocks assigned to impossible row positions.
    for index, center in enumerate(centers):
        for start, end in runs:
            other_center = CROP_TOP + (start + end) / 2
            offset = round((other_center - center) / 56)
            if offset and abs(other_center - center - offset * 56) <= 8:
                if not 0 <= index + offset < len(TROOPS):
                    for troop in TROOPS:
                        diagnostics[f"{troop}_reason"] = "shifted_row_sequence"
                    return clocks
    for troop, candidates in zip(TROOPS, row_runs):
        start, end = candidates[0]
        # Include the whole bar and a small margin without reading the adjacent
        # label or clipping a leading day-format glyph.
        roi = crop[start - 2:end + 3, TIMER_LEFT - CROP_LEFT:TIMER_RIGHT - CROP_LEFT]
        details = {}
        clocks[troop] = read_timer(roi, details)
        diagnostics[f"{troop}_candidates"] += (
            f": {details['reason']} {details.get('predictions', '')}".strip()
        )
        diagnostics[f"{troop}_reason"] = details["reason"]
        if clocks[troop] is not None:
            diagnostics[f"{troop}_decoded"] = details["decoded"]
        elif "tentative_seconds" in details:
            diagnostics[f"{troop}_tentative_seconds"] = details["tentative_seconds"]
            diagnostics[f"{troop}_tentative_quality"] = details["tentative_quality"]
            diagnostics[f"{troop}_tentative_decoded"] = details["tentative_decoded"]
    return clocks


def unread_clock_rows(crop: np.ndarray, diagnostics: dict, clocks: dict, read_mask: int) -> tuple[str, ...]:
    """Only non-ready, uncached rows with actual timer ink are OCR failures."""
    unread = []
    for index, troop in enumerate(TROOPS):
        if (not read_mask & (1 << index) or clocks[troop] is not None
                or diagnostics.get(f"{troop}_reason") not in TRAINING_UNREAD_REASONS):
            continue
        for start, end in re.findall(r"y=(\d+)\.\.(\d+)", diagnostics.get(f"{troop}_candidates", "")):
            roi = crop[max(0, int(start) - CROP_TOP - 2):int(end) - CROP_TOP + 3,
                       TIMER_LEFT - CROP_LEFT:TIMER_RIGHT - CROP_LEFT]
            yy, xx = np.nonzero(roi.min(axis=2) >= 135)
            # A dark empty bar is legitimate; require a finite group of
            # timer-sized white strokes, not a single bright boundary pixel.
            if (len(xx) >= 20 and 15 <= int(xx.max() - xx.min() + 1) <= 80
                    and 5 <= int(yy.max() - yy.min() + 1) <= 17):
                unread.append(troop)
                break
    return tuple(unread)


def publish_debug(account: int, result: configparser.ConfigParser, crop: np.ndarray | None) -> None:
    """Publish the latest correlated crop and INI without racing another helper."""
    stem = f"training_debug_account{account}"
    latest_path = ROOT / f"{stem}.ini"
    images = (ROOT / f"{stem}.png", ROOT / f"{stem}_next.png")
    with interprocess_lock(ROOT / f"{stem}.lock"):
        previous = configparser.ConfigParser()
        try:
            previous.read(latest_path, encoding="ascii")
            previous_generation = previous.getint("diagnostics", "capture_generation", fallback=0)
        except (configparser.Error, OSError, ValueError):
            previous = configparser.ConfigParser()
            previous_generation = 0
        if previous_generation > result.getint("diagnostics", "capture_generation"):
            return
        # Use the inactive image slot. The previous INI continues to refer
        # to its own crop until the new INI is atomically published.
        previous_image = previous.get("diagnostics", "debug_image", fallback="")
        image_path = images[1] if previous_image == images[0].name else images[0]
        if crop is not None:
            try:
                encoded, png = cv2.imencode(".png", crop)
                if not encoded:
                    raise OSError("Could not encode training crop")
                temporary = image_path.with_suffix(".png.tmp")
                temporary.write_bytes(png.tobytes())
                temporary.replace(image_path)
                result["diagnostics"]["debug_image"] = image_path.name
            except (OSError, cv2.error) as exc:
                # A failed write is different from a failed capture. Preserve
                # the last complete diagnostic pair when a new crop cannot
                # be saved, instead of publishing an INI that discards it.
                if any(path.name == previous_image and path.is_file() for path in images):
                    return
                result["diagnostics"]["debug_error"] = str(exc).replace("%", "%%")
        write_response(latest_path.name, result)
        # Publish succeeded. Keep only the image named by the latest INI.
        for path in images:
            if path.name != result["diagnostics"]["debug_image"]:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


def local_capture_epoch(captured_at: int, zone: tzinfo | None = None) -> int:
    """Match Clickermann's local-clock Unix-style timestamp on Windows."""
    offset = datetime.fromtimestamp(captured_at, timezone.utc).astimezone(zone).utcoffset()
    return captured_at + int(offset.total_seconds() if offset is not None else 0)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request_id")
    parser.add_argument("account", type=int)
    parser.add_argument("slot", type=int)
    parser.add_argument("shift", type=int)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--read-mask", type=int, choices=range(8), default=0)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9_]{1,80}", args.request_id):
        raise ValueError("Invalid training request ID")
    captured_at = 0
    captured_at_local = 0
    clocks = dict.fromkeys(TROOPS)
    status = "error"
    detail = ""
    crop = None
    diagnostics = {
        "helper_path": str(Path(__file__).resolve()),
        "helper_sha256": "",
        "capture_generation": str(time.time_ns()),
        "crop_rect": f"{CROP_LEFT + args.shift},{CROP_TOP},{CROP_WIDTH},{CROP_HEIGHT}",
        "capture_size": "",
        "desktop_origin": "",
        "debug_image": "",
    }
    if args.debug and 1 <= args.account <= 6:
        diagnostics["debug_latest_ini"] = f"training_debug_account{args.account}.ini"
    try:
        diagnostics["helper_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    except OSError:
        pass
    try:
        if (not 1 <= args.account <= 6 or not 0 <= args.slot <= 6 or
                (args.account >= 4 and args.slot == 0) or args.shift != (args.account - 1) % 3 * 600):
            raise ValueError("Invalid training account context")
        captured_at = int(time.time())  # conservative UTC timestamp before ImageGrab
        captured_at_local = local_capture_epoch(captured_at)
        diagnostics["utc_offset_seconds"] = str(captured_at_local - captured_at)
        diagnostics["capture_generation"] = str(time.time_ns())
        desktop, left, top = capture_desktop()
        diagnostics["capture_size"] = f"{desktop.width}x{desktop.height}"
        diagnostics["desktop_origin"] = f"{left},{top}"
        crop = crop_game(desktop, left, top, CROP_LEFT + args.shift, CROP_TOP, CROP_WIDTH, CROP_HEIGHT)
        clocks = read_clocks(crop, diagnostics)
        status = "ok"
    except Exception as exc:
        detail = str(exc).replace("\r", " ").replace("\n", " ").replace("%", "%%")
    result = configparser.ConfigParser()
    result["result"] = {
        "helper_protocol": HELPER_PROTOCOL,
        "request_id": args.request_id, "account": str(args.account), "slot": str(args.slot),
        "shift": str(args.shift), "captured_at": str(captured_at),
        "captured_at_local": str(captured_at_local), "status": status, "detail": detail,
    }
    for troop, seconds in clocks.items():
        result["result"][troop] = "" if seconds is None else str(seconds)
        # An older CMS ignores these optional fields. Only a clock from
        # the successfully validated row geometry may be tentative.
        result["result"][f"{troop}_tentative"] = str(diagnostics.get(f"{troop}_tentative_seconds", "")) if status == "ok" and seconds is None else ""
        result["result"][f"{troop}_tentative_quality"] = diagnostics.get(f"{troop}_tentative_quality", "") if status == "ok" and seconds is None else ""
    result["diagnostics"] = {key: str(value).replace("%", "%%").replace("\n", " ").replace("\r", " ")
                             for key, value in diagnostics.items()}
    issue = ""
    rows = ()
    if args.read_mask:
        if status == "error":
            issue = "training_scan_failed"
            rows = tuple(troop for index, troop in enumerate(TROOPS) if args.read_mask & (1 << index))
        elif crop is not None:
            rows = unread_clock_rows(crop, diagnostics, clocks, args.read_mask)
            if rows:
                issue = "training_timer_unread"
    fields, job = prepare_evidence("training", args.request_id, args.account, args.slot, args.shift,
                                   (CROP_LEFT + args.shift, CROP_TOP, CROP_WIDTH, CROP_HEIGHT), crop,
                                   issue, rows=rows)
    result["result"].update(fields)
    # The macro's own correlated response must not wait for the shared
    # diagnostic files or depend on diagnostic write permissions.
    write_response(f"training_scan_{args.request_id}.ini", result)
    if job is not None:
        write_evidence(ROOT, job)
    if args.debug and 1 <= args.account <= 6:
        try:
            publish_debug(args.account, deepcopy(result), crop)
        except (OSError, configparser.Error):
            pass
    # Retain only recent transient responses from the standalone scanner.
    for path in ROOT.glob("training_scan_*.ini"):
        try:
            if time.time() - path.stat().st_mtime > 86400:
                path.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
