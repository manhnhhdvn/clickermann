"""Recognize the visible Daily list and normal Truegold refine controls without OCR."""
from __future__ import annotations

import argparse
import configparser
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import re
import time

import cv2
import numpy as np

from intel_scan import capture_game, write_response
from recognition_evidence import daily_cycle, prepare_evidence, write_evidence
from town_window import capture_ownership, window_owner

ROOT = Path(__file__).resolve().parent
TOP, WIDTH, HEIGHT = 32, 550, 1007
TEMPLATES = ROOT / "daily_templates"
TASKS = (
    "online_reward", "gourmet", "realm_journey", "journey_supplies",
    "fountain_of_life", "pet_adventure", "forest_of_life", "truegold",
    "super_refinement_discount", "ancient_trial", "alliance_contribution",
    "watchtower_intel", "arena",
)
CLAIM_ONLY = {"online_reward", "gourmet", "journey_supplies"}
ARROW_ONLY = set(TASKS) - CLAIM_ONLY - {"fountain_of_life"}


@dataclass(frozen=True)
class Row:
    key: str
    x: int
    y: int
    button: str
    score: float
    guards: tuple


@dataclass
class Decision:
    status: str = "hold"
    reason: str = "unrecognized_screen"
    checkbox: str = "unknown"
    checkbox_x: int = 0
    checkbox_y: int = 0
    layout: str = "unknown"
    refine_state: str = "unknown"
    target_x: int = 0
    target_y: int = 0
    guards: tuple = ()
    rows: list = field(default_factory=list)


@lru_cache(maxsize=64)
def template(name):
    img = cv2.imread(str(TEMPLATES / (name + ".png")), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("missing_template")
    return img


def crop(frame, left, top, right, bottom):
    return frame[top - TOP:bottom - TOP, left:right]


def white_signal(frame):
    return np.clip((frame.min(axis=2).astype(np.float32) - 130) / 95, 0, 1)


def correlate(region, ref):
    if region.shape[0] < ref.shape[0] or region.shape[1] < ref.shape[1]:
        return 0.0, (0, 0)
    _, score, _, location = cv2.minMaxLoc(cv2.matchTemplate(region, ref, cv2.TM_CCOEFF_NORMED))
    return float(score), location


@lru_cache(maxsize=64)
def stamp_templates(name):
    original = template(name)
    return tuple(cv2.resize(original, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
                 for scale in (1.0, 1.035, 1.07))


def stamp_match(frame, name, rect, threshold=0.83):
    region = crop(frame, *rect)
    score, loc, shape = max((score, loc, ref.shape) for ref in stamp_templates(name)
                            for score, loc in [correlate(region, ref)])
    return score >= threshold, score, (rect[0] + loc[0], rect[1] + loc[1]), shape


def sample(frame, x, y, shift):
    b, g, r = map(int, frame[y - TOP, x])
    return shift + x, y, r + g * 256 + b * 65536


def points(frame, coords, shift):
    if len(coords) != 5 or len(set(coords)) != 5:
        return ()
    if any(not (0 <= x < WIDTH and TOP <= y < TOP + HEIGHT) for x, y in coords):
        return ()
    return tuple(sample(frame, x, y, shift) for x, y in coords)


def glyph_points(frame, x, y, radius, count):
    patch = crop(frame, x-radius, y-radius, x+radius+1, y+radius+1)
    mask = white_signal(patch) > 0.85
    yy, xx = np.indices(mask.shape)
    mask &= (xx-radius)**2 + (yy-radius)**2 <= radius**2
    ys, xs = np.where(mask)
    if len(xs) < count * 3:
        return []
    ordered = np.argsort(xs)
    groups = np.array_split(ordered, count)
    return [(x-radius+int(xs[g[len(g)//2]]), y-radius+int(ys[g[len(g)//2]])) for g in groups]


def daily_panel(frame, shift):
    # Use the actual native Windows coordinates for these fixed controls. The
    # selector owns the checkbox toggle; this scanner never locates or clicks it.
    # The Arrow handle is deliberately excluded: opening and closing use the
    # original fixed macro controls. Just attest the selected Daily tab and
    # its fixed checkbox before recognizing rows.
    for x, y in ((250, 240), (330, 245)):
        b, g, r = map(int, frame[y - TOP, x])
        if not (70 <= r <= 115 and 150 <= g <= 205 and 145 <= b <= 200):
            return None
    if sample(frame, 327, 690, shift)[2] != 10021174:
        return "unknown", 0, 0, 264, 660, ()
    guards = points(frame, [(20, 240), (130, 240), (250, 240), (330, 245), (327, 690)], shift)
    return "checked", 327, 690, 264, 660, guards


LIVE_ICONS = {"realm_journey", "ancient_trial", "forest_of_life", "truegold",
              "super_refinement_discount", "watchtower_intel", "arena"}


@lru_cache(maxsize=64)
def glyph_templates(name):
    # Native rows are about 3–6% larger than the images resized from the
    # earlier chat screenshots. Match bounded scale variations for those
    # remaining icons and the Claim glyph, without relaxing score/margin.
    key = name.removeprefix("row_")
    scales = (0.97, 1.0, 1.03) if key in LIVE_ICONS or name == "button_arrow" else (1.0, 1.03, 1.06, 1.10)
    original = template(name)
    return tuple(white_signal(cv2.resize(original, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)) for scale in scales)


def glyph_match(region, name):
    signal = white_signal(region)
    return max((score, loc, ref.shape) for ref in glyph_templates(name) for score, loc in [correlate(signal, ref)])


def button_at(frame, x, y):
    # Confirm both the white glyph and its colored button interior. The red
    # notification at the top-right is deliberately outside the glyph crop.
    region = crop(frame, x-18, y-18, x+19, y+19)
    scores = []
    for kind in ("arrow", "claim"):
        score, loc, shape = glyph_match(region, "button_"+kind)
        scores.append((score, kind, loc, shape))
    scores.sort(reverse=True)
    score, kind, (dx, dy), (h, w) = scores[0]
    if score < 0.80 or score - scores[1][0] < 0.10:
        return None
    bx, by = x-18+dx+w//2, y-18+dy+h//2
    if abs(by-y) > 5 or not 305 <= bx <= 334:
        return None
    patch = cv2.cvtColor(crop(frame, bx-16, by-8, bx-8, by+9), cv2.COLOR_BGR2HSV)
    hue, sat, val = cv2.split(patch)
    if kind == "arrow":
        fill = (hue >= 85) & (hue <= 107) & (sat >= 90) & (val >= 100)
    else:
        fill = (hue >= 65) & (hue <= 89) & (sat >= 90) & (val >= 100)
    if np.mean(fill) < 0.45:
        return None
    return kind, bx, by, score


def recognise_list(frame, stage, shift):
    panel = daily_panel(frame, shift)
    if panel is None:
        return Decision(reason="daily_panel_unconfirmed")
    checkbox, bx, by, list_top, list_bottom, guards = panel
    result = Decision("ok", "daily_panel", checkbox, bx, by, guards=guards)
    if checkbox == "unknown" or not guards:
        result.status, result.reason = "hold", "daily_checkbox_unconfirmed"
        return result
    # The left circular teal badges are independent of text language. Detect a
    # full circle in the viewport; clipped badges are deliberately ignored.
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    start, stop = list_top, list_bottom
    roi = crop(hsv, 5, start, 60, stop)
    mask = cv2.inRange(roi, (72, 65, 75), (110, 255, 255))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    rows = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        cx, cy = x+5+w//2, y+start+h//2
        if not (29 <= w <= 44 and 29 <= h <= 44 and cv2.contourArea(contour) >= 0.70*w*h
                and 26 <= cx <= 44 and cy-23 >= start and cy+23 <= stop):
            continue
        region = crop(frame, cx-20, cy-20, cx+21, cy+21)
        scores = sorted((glyph_match(region, "row_"+key)[0], key) for key in TASKS)
        score, key = scores[-1]
        if score < 0.84 or score-scores[-2][0] < 0.10:
            continue
        button = button_at(frame, 320, cy)
        if button is None:
            continue
        kind, tx, ty, button_score = button
        if (key in CLAIM_ONLY and kind != "claim") or (key in ARROW_ONLY and kind != "arrow"):
            continue
        row_guards = points(frame, glyph_points(frame, cx, cy, 13, 2) + glyph_points(frame, tx, ty, 11, 1) + [(tx-12, ty+5), (tx+12, ty+5)], shift)
        if row_guards:
            rows.append(Row(key, tx, ty, kind, round(min(score, button_score), 3), row_guards))
    # Distinct row keys prevent a false duplicate from dispatching twice.
    counts = {r.key: sum(other.key == r.key for other in rows) for r in rows}
    result.rows = sorted((r for r in rows if counts[r.key] == 1), key=lambda r: r.y, reverse=stage=="top")
    if not result.rows:
        result.status, result.reason = "hold", "daily_no_recognized_rows"
    return result


def blue_button(frame, x, y, half_width=70):
    region = cv2.cvtColor(crop(frame, x-half_width, y-18, x+half_width, y+18), cv2.COLOR_BGR2HSV)
    hue, sat, val = cv2.split(region)
    return np.mean((hue >= 85) & (hue <= 110) & (sat >= 105) & (val >= 105)) > 0.65


def recognise_refine(frame, shift):
    # Independent item icons and header symbols identify the Crucible in
    # either wheel position; no localized headings, counters or other text.
    back = stamp_match(frame, "refine_back", (0, 33, 85, 105))
    info = stamp_match(frame, "refine_info", (490, 89, 550, 142))
    bread = stamp_match(frame, "refine_bread", (35, 150, 160, 365), 0.79)
    stone = stamp_match(frame, "refine_stone", (390, 150, 540, 380), 0.79)
    center = stamp_match(frame, "refine_center", (205, 235, 370, 485), 0.78)
    if not (back[0] and info[0]) or sum(match[0] for match in (bread, stone, center)) < 2:
        return Decision(reason="truegold_screen_unconfirmed")
    # The separated lower Super controls and exchange panel are advanced-only;
    # the single centered lower button + plate are basic-only. An unknown
    # verified layout may use the upper normal position, never the lower one.
    advanced = (any(blue_button(frame, 150, y, 65) and blue_button(frame, 400, y, 65) for y in (915, 945))
                or stamp_match(frame, "refine_advanced_deal", (55, 650, 185, 850), 0.80)[0])
    basic = (not advanced and any(blue_button(frame, 280, y, 75) for y in (925, 945))
             and stamp_match(frame, "refine_basic_plate", (210, 625, 365, 790), 0.80)[0])
    layout = "advanced" if advanced else "basic" if basic else "unknown"
    target_y = 945 if basic else 640
    state = "enabled" if any(blue_button(frame, 280, y, 65) for y in ((925, 945) if basic else (625, 640))) else "unknown"
    # A grey normal upper button is a verified completed/disabled control.
    disabled_patch = crop(frame, 190, 615, 235, 644).astype(np.int16)
    grey = np.mean((disabled_patch.max(axis=2)-disabled_patch.min(axis=2) < 45) & (disabled_patch.mean(axis=2) >= 65) & (disabled_patch.mean(axis=2) <= 170))
    if advanced and state == "unknown" and grey > 0.80:
        state = "disabled"
    # The outer wooden wheel frame stays still while its inner wheel animates.
    # Infer its top from a recognized item/center anchor, guard the outer arch
    # and left edge rather than any moving resources or dynamic counters.
    wheel_top = center[2][1] - 174 if center[0] else bread[2][1] - 70
    back_x, back_y = back[2]
    info_x, info_y = info[2]
    info_h, info_w = info[3][:2]
    last_guard = (215, 629) if state == "disabled" else (info_x + info_w//2 + 4, info_y + info_h//2)
    base_guards = points(frame, [(back_x+20, back_y+20), (info_x+info_w//2, info_y+info_h//2), (275, wheel_top+2), (18, wheel_top+215), last_guard], shift)
    return Decision("ok", "truegold_screen", layout=layout, refine_state=state,
                    target_x=0 if state=="disabled" else 280, target_y=0 if state=="disabled" else target_y, guards=base_guards)


def analyse(frame, stage, shift=0):
    if frame.shape != (HEIGHT, WIDTH, 3) or frame.dtype != np.uint8:
        raise ValueError("invalid_capture")
    if stage == "refine":
        return recognise_refine(frame, shift)
    return recognise_list(frame, stage, shift)


def guard_fields(section, guards):
    section["guard_count"] = str(len(guards))
    for n, (x, y, color) in enumerate(guards, 1):
        section.update({f"guard{n}_x": str(x), f"guard{n}_y": str(y), f"guard{n}_color": str(color)})


def scan_one(args):
    rect = (args.shift, TOP, WIDTH, HEIGHT)
    frame = None
    owner = {"window_owner": "unavailable"}
    issue = ""
    cycle = daily_cycle()
    try:
        if args.shift != ((args.account-1)%3)*600 or (args.account >= 4 and args.slot == 0):
            raise ValueError("invalid_context")
        before = window_owner(rect)
        frame = capture_game(*rect)
        owner = capture_ownership(before, window_owner(rect))
        if owner["window_owner"] == "game":
            result = analyse(frame, args.stage, args.shift)
        else:
            result = Decision(reason="unverified_window")
        if result.status == "hold":
            issue = "daily_uncertain"
    except (OSError, ValueError, cv2.error, RuntimeError) as exc:
        detail = str(exc)
        result = Decision(reason=detail if re.fullmatch(r"[a-z_]{1,64}", detail) else type(exc).__name__)
        issue = "daily_scan_failed"
    fields, job = prepare_evidence("daily", args.request, args.account, args.slot, args.shift, rect,
                                   frame if owner["window_owner"] == "game" else None, issue, cycle=cycle)
    out = configparser.ConfigParser(interpolation=None)
    out["result"] = {
        "request_id": args.request, "account": str(args.account), "slot": str(args.slot), "shift": str(args.shift),
        "stage": args.stage, "crop_rect": ",".join(map(str, rect)), "window_owner": owner["window_owner"],
        "cycle": str(cycle), "status": result.status, "reason": result.reason,
        "checkbox": result.checkbox, "checkbox_x": str(result.checkbox_x+args.shift if result.checkbox_x else 0),
        "checkbox_y": str(result.checkbox_y), "count": str(len(result.rows)), "layout": result.layout,
        "refine_state": result.refine_state, "target_x": str(result.target_x+args.shift if result.target_x else 0), "target_y": str(result.target_y),
        **fields,
    }
    guard_fields(out["result"], result.guards)
    for n, row in enumerate(result.rows, 1):
        out[f"row{n}"] = {"key": row.key, "x": str(row.x+args.shift), "y": str(row.y), "button": row.button, "score": str(row.score)}
        guard_fields(out[f"row{n}"], row.guards)
    out["diagnostics"] = owner
    write_response(f"daily_scan_{args.request}.ini", out)
    if job is not None:
        write_evidence(ROOT, job)
    return result


def cleanup():
    cutoff = time.time() - 86400
    for path in ROOT.glob("daily_scan_*.ini"):
        if re.fullmatch(r"daily_scan_[0-9_]{1,80}\.ini", path.name):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--account", type=int, choices=range(1, 7), required=True)
    parser.add_argument("--slot", type=int, choices=range(7), required=True)
    parser.add_argument("--shift", type=int, choices=(0, 600, 1200), required=True)
    parser.add_argument("--stage", choices=("top", "bottom", "refine"), required=True)
    args = parser.parse_args()
    if len(args.request) > 80 or not re.fullmatch(r"[0-9]+(?:_[0-9]+)*", args.request):
        parser.error("invalid_request")
    scan_one(args)
    cleanup()


if __name__ == "__main__":
    main()
