"""Read the daily Terror initiator reward count from one owned game frame."""
from __future__ import annotations

import argparse
import configparser
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from intel_scan import capture_game
from recognition_evidence import daily_cycle, prepare_evidence, valid_context, write_evidence
from town_window import capture_ownership, window_owner

ROOT = Path(__file__).resolve().parent
TOP, WIDTH, HEIGHT = 32, 550, 1007
# Fixed native coordinates, with small search regions for language and width shifts.
REGIONS = {
    "title_en": (185, 125, 385, 177), "title_ja": (220, 125, 350, 177),
    "close": (500, 125, 550, 177),
    "prefix_en": (136, 365, 420, 415), "prefix_ja": (136, 365, 420, 415),
    "suffix_en": (345, 365, 415, 415), "suffix_ja": (387, 365, 417, 415),
}
GUARDS = ((32, 150), (525, 150), (60, 390))


@dataclass(frozen=True)
class Reading:
    popup: bool = False
    count: int | None = None
    source: str = "unknown"
    color: str = "unknown"
    language: str = "unknown"
    text: str = ""
    red_pixels: int = 0
    white_pixels: int = 0


@lru_cache(maxsize=None)
def template(name: str) -> np.ndarray:
    image = cv2.imread(str(ROOT / "rally_reward_templates" / f"{name}.png"), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise ValueError(f"missing reward template {name}")
    return image


def match(frame: np.ndarray, name: str, threshold: float = 0.76) -> tuple[int, int, int, int] | None:
    x, y, right, bottom = REGIONS[name]
    image = frame[y - TOP:bottom - TOP, x:right]
    target = template(name)
    h, w = target.shape
    values = cv2.matchTemplate(image, target, cv2.TM_CCOEFF_NORMED)
    _, score, _, (dx, dy) = cv2.minMaxLoc(values)
    return (x + dx, y + dy, x + dx + w, y + dy + h) if score >= threshold else None


def digit_components(mask: np.ndarray) -> np.ndarray:
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    kept = np.zeros(mask.shape, np.uint8)
    for index, (_, _, width, height, area) in enumerate(stats[1:], 1):
        if width >= 2 and height >= 7 and area >= 8:
            kept[labels == index] = 255
    return kept


def ocr_number(mask: np.ndarray) -> str:
    points = cv2.findNonZero(mask)
    if points is None:
        return ""
    x, y, w, h = cv2.boundingRect(points)
    enlarged = cv2.resize(255 - mask[y:y+h, x:x+w], None, fx=5, fy=5, interpolation=cv2.INTER_NEAREST)
    image = cv2.copyMakeBorder(enlarged, 15, 15, 15, 15, cv2.BORDER_CONSTANT, value=255)
    try:
        process = subprocess.run(
            ["tesseract", "stdin", "stdout", "--psm", "7", "-l", "eng", "-c", "tessedit_char_whitelist=0123456789"],
            input=cv2.imencode(".png", image)[1].tobytes(), capture_output=True,
            timeout=2.5, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    text = process.stdout.decode("ascii", "ignore").strip()
    return text if process.returncode == 0 and re.fullmatch(r"[0-9]{1,2}", text) else ""


def recognize(frame: np.ndarray) -> Reading:
    if frame.shape != (HEIGHT, WIDTH, 3):
        return Reading()
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    language = next((lang for lang in ("en", "ja") if match(gray, "title_" + lang)), "")
    if not language or not match(gray, "close"):
        return Reading()
    prefix = match(gray, "prefix_" + language)
    suffix = match(gray, "suffix_" + language)
    if prefix is None or suffix is None:
        return Reading(popup=True, count=1, language=language)
    left, right = prefix[2], suffix[0]
    top, bottom = prefix[1], prefix[3]
    if not 8 <= right - left <= 38 or abs(prefix[1] - suffix[1]) > 3:
        return Reading(popup=True, count=1, language=language)
    region = frame[top - TOP:bottom - TOP, left:right]
    b, g, r = (channel.astype(np.int16) for channel in cv2.split(region))
    red = digit_components((r >= 120) & (r - g >= 42) & (r - b >= 42) & (g <= 155))
    white = digit_components((np.min(region, axis=2) >= 200) & (np.ptp(region, axis=2) <= 45))
    reds, whites = cv2.countNonZero(red), cv2.countNonZero(white)
    color = "unknown"
    if reds >= 12 and reds > whites * 2:
        color, mask = "red", red
    elif whites >= 12 and whites > reds * 2:
        color, mask = "white", white
    else:
        # If color classification fails, still try OCR of the isolated digit(s).
        _, binary = cv2.threshold(cv2.cvtColor(region, cv2.COLOR_BGR2GRAY), 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        mask = digit_components(binary > 0)
    text = ocr_number(mask)
    count = int(text) if re.fullmatch(r"(?:[0-9]|10)", text) else None
    if count is not None and ((count == 0 and color != "white") or (count > 0 and color != "red")):
        return Reading(True, count, "ocr", color, language, text, reds, whites)
    if color == "red":
        return Reading(True, 0, "red", color, language, text, reds, whites)
    if color == "white":
        return Reading(True, 1, "white", color, language, text, reds, whites)
    # Only a positively identified Reward Details popup may authorize the
    # requested provisional retry when neither the number nor color is readable.
    return Reading(True, 1, "unknown", color, language, text, reds, whites)


def scan(request: str, account: int, slot: int, shift: int, cycle: int) -> None:
    if not valid_context(request, str(account), str(slot), str(shift)) or cycle != daily_cycle():
        return
    rect = (shift, TOP, WIDTH, HEIGHT)
    frame = None
    owner = "unavailable"
    result = Reading()
    try:
        before = window_owner(rect)
        frame = capture_game(*rect)
        owner = capture_ownership(before, window_owner(rect))["window_owner"]
        if owner == "game":
            result = recognize(frame)
    except (OSError, RuntimeError, ValueError, cv2.error):
        pass
    issue = ("rally_reward_unread" if result.popup and result.source == "unknown" else
             "rally_reward_observed" if result.popup else "rally_reward_popup_unknown")
    # Store the exact title/remaining line used for each confirmation for later
    # reconciliation, including successful reads. Do not capture a second frame.
    evidence_rect = (shift, 115, WIDTH, 315)
    crop = frame[115-TOP:430-TOP] if frame is not None and owner == "game" else None
    fields, job = prepare_evidence("rally_reward", request, account, slot, shift, evidence_rect, crop, issue, cycle=cycle)
    response = configparser.ConfigParser(interpolation=None)
    response["result"] = {
        "status": "ok" if result.popup else "hold", "request_id": request, "account": str(account),
        "slot": str(slot), "shift": str(shift), "cycle": str(cycle), "window_owner": owner,
        "crop_rect": ",".join(map(str, evidence_rect)), "count": str(result.count if result.count is not None else -1),
        "source": result.source, "color": result.color, "language": result.language, "ocr": result.text or "none",
        "red_pixels": str(result.red_pixels), "white_pixels": str(result.white_pixels), **fields,
    }
    if result.popup and frame is not None:
        for i, (x, y) in enumerate(GUARDS, 1):
            blue, green, red = map(int, frame[y - TOP, x])
            response["result"][f"guard{i}"] = str(red + 256 * green + 65536 * blue)
    path = ROOT / f"rally_reward_{request}.ini"
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="ascii") as stream:
        response.write(stream)
    temporary.replace(path)
    if job is not None:
        write_evidence(ROOT, job)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("request")
    for argument in ("account", "slot", "shift", "cycle"):
        parser.add_argument(argument, type=int)
    args = parser.parse_args()
    scan(args.request, args.account, args.slot, args.shift, args.cycle)
