"""Recognize personal Mobilization screens and return guarded coordinates. Never clicks."""

from __future__ import annotations

import argparse
import configparser
import hashlib
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from intel_scan import capture_desktop, capture_game, crop_game, write_response
from mobilization_geometry import board_geometry
from mobilization_scan import TEMPLATE_DIR, load_templates, read_image
from recognition_evidence import prepare_evidence, write_evidence
from town_window import capture_ownership, window_owner
from translator_bot.mobilization_catalog import MISSIONS
from translator_bot.mobilization_policy import load_policy

ROOT = Path(__file__).resolve().parent
TOP = 32
WIDTH, HEIGHT = 550, 1007
EVENT_TAB_X = {1: 100, 2: 245, 3: 415}
STAGES = ("entry", "board", "detail", "confirm", "exit", "resume")
KEEP = {"training_power_120000", "terror_10", "gathering_30000000"}
KEEP_FAMILIES = {MISSIONS[key].category for key in KEEP}


@lru_cache(maxsize=64)
def stamp(key):
    template = read_image(TEMPLATE_DIR / "personal_ui" / (key + ".png"))
    if template is None:
        raise ValueError("missing_ui_template")
    return template


@dataclass
class Decision:
    action: str = "hold"
    reason: str = "unrecognized_screen"
    mission: str = ""
    target: tuple[int, int] | None = None
    regions: tuple = ()
    other_state: str = "unknown"


def strict_text(observed, reference, ink_limit):
    """Reject added text or a changed digit even when the overall title still matches."""

    def ink(image):
        return (cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) < 145).astype(np.uint8)

    a, b = ink(observed), ink(reference)
    kernel = np.ones((3, 3), np.uint8)
    diff = ((a > cv2.dilate(b, kernel)) | (b > cv2.dilate(a, kernel))).astype(np.uint8)
    if diff.sum() > ink_limit:
        return False
    # Catch local changes on bright lettering and colored payment icons too.
    delta = np.max(
        cv2.absdiff(
            cv2.GaussianBlur(observed, (3, 3), 0),
            cv2.GaussianBlur(reference, (3, 3), 0),
        ),
        axis=2,
    )
    smooth = (
        cv2.morphologyEx(
            cv2.cvtColor(reference, cv2.COLOR_BGR2GRAY), cv2.MORPH_GRADIENT, kernel
        )
        < 14
    )
    if (
        cv2.boxFilter(((delta > 20) & smooth).astype(np.float32), -1, (12, 12)).max()
        > 0.3
    ):
        return False
    return cv2.boxFilter((delta > 48).astype(np.float32), -1, (12, 12)).max() < 0.20


class Screen:
    def __init__(self, frame):
        if frame.shape != (HEIGHT, WIDTH, 3) or frame.dtype != np.uint8:
            raise ValueError("invalid_capture")
        self.frame = frame

    def crop(self, rect):
        x, y, right, bottom = rect
        return self.frame[y - TOP : bottom - TOP, x:right]

    def match(
        self,
        name,
        x,
        y,
        *,
        exact=False,
        threshold=0.89,
        radius=4,
        timer_digit=None,
        ink_limit=24,
    ):
        ref = stamp(name)
        h, w = ref.shape[:2]
        x0, y0 = max(x - radius, 0), max(y - radius, TOP)
        region = self.crop(
            (x0, y0, min(WIDTH, x + w + radius), min(TOP + HEIGHT, y + h + radius))
        )
        if region.shape[0] < h or region.shape[1] < w:
            return False
        _, score, _, (dx, dy) = cv2.minMaxLoc(
            cv2.matchTemplate(region, ref, cv2.TM_CCOEFF_NORMED)
        )
        actual = region[dy : dy + h, dx : dx + w]
        if (
            score < threshold
            or np.abs(actual.mean(axis=(0, 1)) - ref.mean(axis=(0, 1))).max() > 26
        ):
            return False
        if timer_digit:
            left, top, right, bottom = timer_digit
            actual = actual.copy()
            actual[top:bottom, left:right] = ref[top:bottom, left:right]
        return not exact or strict_text(actual, ref, ink_limit)

    def language(self, label, x, y):
        for language in ("en", "ja"):
            if self.match(label + "_" + language, x, y):
                return language
        return ""

    def trophy_tab(self, slot):
        # The gold emblem stays the same when the tab's background is deselected.
        # The three physical tab cells are disjoint. Search only the configured cell.
        left, right = ((30, 178), (178, 340), (340, 505))[slot - 1]
        top = 119
        region = self.crop((left, top, right, 170))
        for name in ("trophy", "trophy_inactive"):
            ref = stamp(name)
            b, g, r = cv2.split(ref.astype(np.int16))
            mask = ((r > 160) & (r - b > 70) & (g - b > 25)).astype(np.uint8)
            error = cv2.matchTemplate(region, ref, cv2.TM_SQDIFF, mask=mask)
            score, _, (dx, dy), _ = cv2.minMaxLoc(error)
            if score / (3 * mask.sum()) < 300:
                return left + dx, top + dy
        return None

    def selected_trophy(self, slot):
        position = self.trophy_tab(slot)
        if position is None:
            return False
        x, y = position
        # The same trophy appears on an inactive beige tab. Its selected tab
        # has a white background on both sides in either UI language.
        return all(
            np.mean(np.min(self.crop((left, y + 4, left + 7, y + 30)), axis=2) >= 235) > 0.9
            for left in (x - 13, x + 60)
        )

    def guards(self, regions, shift):
        points = []
        for x, y, w, h in regions:
            patch = self.crop((x, y, x + w, y + h))
            gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
            # Strong real edges identify changing labels, icons and controls.
            contrast = cv2.morphologyEx(
                gray, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)
            )
            _, maximum, _, (dx, dy) = cv2.minMaxLoc(contrast[1:-1, 1:-1])
            if maximum < 12:
                return []
            px, py = x + dx + 1, y + dy + 1
            b, g, r = map(int, self.frame[py - TOP, px])
            points.append((px + shift, py, r + 256 * g + 65536 * b))
        return points if len(points) == 6 and len({p[:2] for p in points}) == 6 else []


def family(screen):
    region = screen.crop((83, 422, 192, 533))
    scores = []
    for key, glyph in icon_templates().items():
        scores.append(
            (
                max(
                    cv2.minMaxLoc(cv2.matchTemplate(region, g, cv2.TM_CCOEFF_NORMED))[1]
                    for g in glyph
                ),
                key,
            )
        )
    scores.sort(reverse=True)
    return (
        scores[0][1]
        if scores[0][0] >= 0.91 and scores[0][0] - scores[1][0] >= 0.16
        else ""
    )


@lru_cache(maxsize=1)
def icon_templates():
    templates = {
        key: [
            cv2.resize(glyph, None, fx=s, fy=s) for s in (1.22, 1.28, 1.32, 1.36, 1.40)
        ]
        for key, glyph in load_templates().items()
    }
    # Construction speedups use a hammer and arrow on the personal card.
    # Keep it in the same score comparison as the generic speedup glyph.
    templates["speedup"].append(stamp("icon_speedup_construction"))
    return templates


def ocr(image, language, psm):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    scaled = cv2.resize(gray, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    _, binary = cv2.threshold(scaled, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    cmd = ["tesseract", "stdin", "stdout", "--psm", str(psm), "-l", language]
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            input=cv2.imencode(".png", binary)[1].tobytes(),
            capture_output=True,
            timeout=2.5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode or b"failed loading language" in proc.stderr.lower():
        return ""
    return unicodedata.normalize("NFKC", proc.stdout.decode("utf-8", "replace")).strip()


def read_objective(text, lang, category):
    clean = re.sub(r"\s+", "" if lang == "ja" else " ", text.casefold()).strip()
    number = r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]*)"
    # Japanese training text sometimes reads a comma as a dot and duplicates
    # the leading syllable of ポイント. Accept only complete 3-digit grouping
    # within this exact objective grammar; independent points remain required.
    training_ja_number = r"([1-9][0-9]{0,2}(?:,[0-9]{3})*|[1-9][0-9]{0,2}(?:\.[0-9]{3})+|[1-9][0-9]*)"
    grammar = {
        ("en", "training_power"): rf"raise {number} power by training/promoting troops",
        ("en", "terror"): rf"defeat terror {number} (?:times?|time\(s\))",
        (
            "en",
            "gathering",
        ): rf"gather (?:a total of )?{number} resources(?: in (?:the )?wilderness)?",
        ("ja", "training_power"): rf"兵士訓練[/・]昇格で総力を{training_ja_number}(?:ボ)?ポイント上昇",
        (
            "ja",
            "terror",
        ): rf"(?:野獣の巨獣|巨獣|恐獣|恐怖の巨獣|terror)(?:を)?{number}(?:回|体)(?:撃破|討伐)(?:する)?",
        (
            "ja",
            "gathering",
        ): rf"(?:郊外で)?資源を(?:累計|合計)?{number}(?:個|単位)?(?:採集|収集)(?:する)?",
    }
    expression = grammar.get((lang, category))
    matched = re.fullmatch(expression + r"[.!。!]*", clean) if expression else None
    if not matched and (lang, category) == ("ja", "gathering"):
        # Tesseract sometimes sees the info icon following this label as @.
        matched = re.fullmatch(rf"{number}資源を採集(?:する)?[.!。!]*@?", clean)
    if matched:
        mid = f"{category}_{int(matched[1].replace(',', '').replace('.', ''))}"
        if mid in MISSIONS:
            return mid
    return ""


def exact_mission(screen, lang, category):
    for name, mid, point_stamp in (
        ("amount_training_en", "training_power_120000", "training_points"),
        ("amount_terror_en", "terror_10", "terror_points"),
    ):
        if (
            lang == "en"
            and MISSIONS[mid].category == category
            and screen.match(name, 228, 454, exact=True, threshold=0.97)
            and screen.match(
                "number_" + category,
                *({"training_power": (311, 479), "terror": (386, 492)}[category]),
                threshold=0.995,
            )
            and screen.match(point_stamp, 279, 600, exact=True, threshold=0.95)
        ):
            return mid
    # Native JA 30,000-power reference: verify the entire wrapped objective,
    # individual amount and complete bonus-point text separately. A different
    # amount, obscured digit or score still requires independent OCR evidence.
    if (
        lang == "ja"
        and category == "training_power"
        and screen.match("amount_training_30k_ja", 219, 467, exact=True, threshold=0.98)
        and screen.match("number_training_30k_ja", 422, 473, exact=True, threshold=0.995, ink_limit=5)
        and any(
            screen.match(name, 279, 600, exact=True, threshold=0.995, ink_limit=8)
            for name in ("training_30k_points_ja", "training_30k_points_420_ja")
        )
    ):
        return "training_power_30000"
    # Verify the number-first Japanese gathering objective and its separate
    # bonus so that a 30,000,000 keep mission cannot match this refresh case.
    if (
        lang == "ja"
        and category == "gathering"
        and screen.match("amount_gathering_20m_ja", 242, 484, exact=True, threshold=0.98)
        and screen.match("number_gathering_20m_ja", 246, 491, exact=True, threshold=0.995, ink_limit=5)
        and screen.match("gathering_20m_points_ja", 279, 601, exact=True, threshold=0.995, ink_limit=8)
    ):
        return "gathering_20000000"
    mid = ""
    if lang == "ja" and category == "gathering" and screen.match(
        "gathering_suffix_ja", 357, 485, exact=True, threshold=0.96
    ):
        # The verified Japanese suffix lets Tesseract read only the amount.
        # This avoids having to recognize Kanji to distinguish adjacent tiers.
        amount = ocr(screen.crop((239, 484, 357, 521)), "eng", 7)
        mid = read_objective(f"{amount}資源を採集", lang, category)
    if not mid:
        text = ocr(
            screen.crop((225, 410, 510, 590)), "eng" if lang == "en" else "jpn+eng", 6
        )
        mid = read_objective(text, lang, category)
    if mid:
        points = ocr(screen.crop((279, 598, 366, 636)), "eng", 7)
        match = re.fullmatch(r"\s*\+?\s*([0-9]{2,4}|[0-9],[0-9]{3})\s*", points)
        if match and int(match[1].replace(",", "")) in MISSIONS[mid].points[1:]:
            return mid
    return ""


def completed_button_green(screen, dx, dy):
    # Both sides of the button must be green, independently of its label.
    green_sides = []
    for left, right in ((60, 95), (227, 257)):
        b, g, r = cv2.split(screen.crop((left + dx, 627 + dy, right + dx, 657 + dy)).astype(np.int16))
        green_sides.append(np.mean((g - r > 45) & (g - b > 30)))
    return min(green_sides) > 0.75


def gold_card_panel(screen, dx, dy):
    # Two broad strips of the mission panel, independent of the changing glyph.
    left = screen.crop((69 + dx, 594 + dy, 84 + dx, 638 + dy)).mean(axis=(0, 1))
    right = screen.crop((230 + dx, 594 + dy, 245 + dx, 638 + dy)).mean(axis=(0, 1))
    return all(r > 205 and g > 155 and r - b > 80 for b, g, r in (left, right))


def plain_cooldown_card(screen, dx, dy):
    # Long cooldown cards have a gray panel, a red countdown, and no paid button.
    for x, y in ((90, 605), (215, 610), (85, 699)):
        b, g, r = screen.frame[y + dy - TOP, x + dx]
        if not (190 <= r <= 205 and 169 <= g <= 185 and 144 <= b <= 159):
            return False
    b, g, r = cv2.split(
        screen.crop((105 + dx, 610 + dy, 225 + dx, 635 + dy)).astype(np.int16)
    )
    return np.count_nonzero((r >= 155) & (r - g >= 45) & (r - b >= 35)) >= 80


def classify_card(screen, lang, card, dy):
    dx = (card - 1) * 251
    if screen.match("completed_" + lang, 99 + dx, 625 + dy) and completed_button_green(screen, dx, dy):
        return "completed"
    if screen.match("gems500", 123 + dx, 701 + dy):
        return "cooling"
    if plain_cooldown_card(screen, dx, dy):
        return "exhausted"
    if screen.match("active_bar", 55 + dx, 703 + dy, threshold=0.87):
        return "active"
    label_x, label_y = (113, 651) if lang == "en" else (136, 653)
    if screen.match("exclusive_" + lang, label_x + dx, label_y + dy, threshold=0.86) and gold_card_panel(screen, dx, dy):
        return "available"
    # Only an identifiable gold personal card may be inspected. Even when a
    # label is unreadable, green reward or paid controls must stay untouched.
    if (
        gold_card_panel(screen, dx, dy)
        and screen.match("card_refresh_badge_" + lang, 238 + dx, 543 + dy)
        and not completed_button_green(screen, dx, dy)
        and not has_gem_price(screen, (43 + dx, 685 + dy, 275 + dx, 735 + dy))
    ):
        return "inspect"
    return "unknown"


def zero_attempts(screen, lang):
    # Only an explicit zero numerator is actionable. The caller never visits the plus button.
    left, right = (135, 186) if lang == "en" else (180, 239)
    digits = cv2.inRange(
        screen.crop((left, 448, right, 475)), (215, 215, 215), (255, 255, 255)
    )
    white = cv2.copyMakeBorder(255 - digits, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    text = ocr(cv2.cvtColor(white, cv2.COLOR_GRAY2BGR), "eng", 7)
    return bool(re.fullmatch(r"0\s*/\s*[1-9][0-9]?", text))


def has_gem_price(screen, rect):
    # Check for the known gem symbol in the payment area, independently of the
    # button's color or label. The mission icon itself is outside this area.
    ref = stamp("gems500")[:24, :28]
    b, g, r = cv2.split(ref.astype(np.int16))
    mask = ((b - r > 65) & (b > 140) & (g - r > 25)).astype(np.uint8)
    score, _, _, _ = cv2.minMaxLoc(
        cv2.matchTemplate(screen.crop(rect), ref, cv2.TM_SQDIFF, mask=mask)
    )
    return score / (3 * mask.sum()) < 300


def free_confirmation_body(screen, lang):
    if has_gem_price(screen, (43, 408, 528, 705)):
        return False
    # The confirmation is authorized by the free-refresh sentence. Its button
    # label and background are irrelevant to the fixed click position.
    if screen.match("confirm_body_" + lang, 69, 420, exact=True, threshold=0.96):
        return True
    text = ocr(
        screen.crop((69, 420, 501, 615)), "eng" if lang == "en" else "jpn+eng", 6
    )
    if lang == "en":
        return bool(
            re.fullmatch(
                r"refresh this exclusive mission and a new one will appear in [25]\s*mins[!'’]?",
                " ".join(text.casefold().split()),
            )
        )
    return bool(
        re.fullmatch(
            r"対象の専用クエストを更新。[25]分後、新しいクエスト(?:が|かが)出現します[!！]?",
            "".join(text.split()),
        )
    )


def popup_close(stage="detail"):
    if stage == "confirm":
        return Decision(
            "close",
            "known_confirmation",
            target=(504, 384),
            regions=(
                (213, 370, 53, 27),
                (350, 639, 85, 35),
                (109, 638, 81, 36),
                (91, 483, 112, 37),
                (489, 370, 28, 30),
                (270, 496, 86, 34),
            ),
        )
    return Decision(
        "close",
        "known_personal_detail",
        target=(508, 354),
        regions=(
            (192, 339, 90, 32),
            (340, 643, 110, 40),
            (112, 643, 108, 40),
            (90, 431, 90, 88),
            (493, 338, 30, 33),
            (277, 597, 72, 36),
        ),
    )


def available_control(screen, lang):
    return any(screen.match("accept_" + lang + suffix, 343, 649) for suffix in ("", "_live"))


def recognize(frame, geometry, stage, card, other_active=True):
    screen = Screen(frame)
    events = screen.language("events", 75, 47)
    slot = geometry.get("event_tab_slot", 2)
    events_page = bool(events and screen.match("back", 18, 45))
    if events_page and stage == "exit":
        # Only Back is permitted on a recognized Events page during exit,
        # including a different selected event or a moved tab strip.
        return Decision(
            "close",
            "board_back",
            target=(35, 60),
            regions=(
                (18, 45, 26, 39),
                (44, 45, 27, 39),
                (75, 47, 36, 33),
                (111, 47, 41, 33),
                (30, 116, 148, 54),
                (178, 116, 162, 54),
            ),
        )
    if events_page and (
        screen.selected_trophy(slot) or screen.language("board", 43, 197) == events
    ):
        lang = events
        if stage in {"entry", "confirm", "resume"}:
            return Decision("ready", "personal_board")
        if stage != "board":
            return Decision(reason="unexpected_board")
        dy = 0 if geometry["has_master_skill"] else -42
        state = classify_card(screen, lang, card, dy)
        other = classify_card(screen, lang, 3 - card, dy)
        if state == other == "exhausted":
            return Decision("skip", "daily_exhausted", other_state=other)
        if state == "completed":
            # Reward is already earned; remaining attempts do not gate claiming.
            dx = (card - 1) * 251
            return Decision(
                "claim",
                "completed_personal",
                target=((160, 412)[card - 1], 644 + dy),
                other_state=other,
                regions=(
                    (43, 197, 140, 32),
                    (110 + dx, 564 + dy, 100, 49),
                    (49 + dx, 612 + dy, 35, 58),
                    (232 + dx, 612 + dy, 35, 58),
                    (99 + dx, 626 + dy, 122, 34),
                    (100 + dx, 691 + dy, 114, 34),
                ),
            )
        if state not in {"available", "inspect"}:
            return Decision("skip", "card_" + state, other_state=other)
        if zero_attempts(screen, lang):
            return Decision("skip", "no_attempts", other_state=other)
        dx = (card - 1) * 251
        if state == "inspect":
            return Decision(
                "inspect",
                "unclassified_personal",
                target=((160, 412)[card - 1], 604 + dy),
                other_state=other,
                regions=(
                    (43, 197, 140, 32),
                    (238 + dx, 540 + dy, 38, 44),
                    (60 + dx, 565 + dy, 50, 72),
                    (213 + dx, 565 + dy, 34, 72),
                    (110 + dx, 581 + dy, 49, 57),
                    (159 + dx, 581 + dy, 52, 57),
                ),
            )
        return Decision(
            "open",
            "available_personal",
            target=((160, 412)[card - 1], 644 + dy),
            other_state=other,
            regions=(
                (43, 197, 140, 32),
                (115 + dx, 651 + dy, 88, 23),
                (110 + dx, 581 + dy, 49, 57),
                (159 + dx, 581 + dy, 52, 57),
                (104 + dx, 691 + dy, 58, 39),
                (165 + dx, 692 + dy, 58, 32),
            ),
        )
    if stage == "entry" and events_page:
        trophy = screen.trophy_tab(slot)
        if trophy is not None:
            x, y = trophy
            return Decision(
                "open_tab",
                "events_trophy",
                target=(EVENT_TAB_X[slot], 145),
                regions=(
                    (18, 45, 53, 39),
                    (75, 47, 60, 33),
                    (x, y, 26, 22),
                    (x + 26, y, 27, 22),
                    (x, y + 22, 26, 21),
                    (x + 26, y + 22, 27, 21),
                ),
            )
    confirm_lang = screen.language("confirm_header", 209, 367)
    if confirm_lang and screen.match("close", 489, 370):
        if stage in {"exit", "resume"}:
            return popup_close("confirm")
        if stage == "confirm" and free_confirmation_body(screen, confirm_lang):
            return Decision(
                "confirm",
                "verified_free_confirmation",
                target=(405, 655),
                regions=(
                    (215, 368, 109, 36),
                    (92, 482, 109, 28),
                    (204, 490, 85, 43),
                    (322, 479, 112, 37),
                    (109, 636, 106, 37),
                    (347, 635, 110, 38),
                ),
            )
        return Decision(reason="unverified_confirmation")
    lang = screen.language("detail", 184, 340)
    if not lang or not screen.match("close", 493, 339):
        # A short in-game notification can cover the heading and X while the
        # mission icon and Accept button remain visible. Ask for a fresh
        # detail frame; never authorize input from this incomplete popup.
        languages = (lang,) if lang else ("en", "ja")
        if (
            stage == "detail"
            and any(available_control(screen, language) for language in languages)
            and family(screen)
        ):
            return Decision(reason="detail_header_obscured")
        return Decision()
    if stage in {"exit", "resume"}:
        return popup_close()
    if stage != "detail":
        return Decision(reason="unexpected_personal_detail")
    # Active mission controls occupy the same positions as Refresh and Accept
    # on an available detail. Check their localized labels first.
    active_positions = ((115, 645), (367, 645), (310, 503)) if lang == "en" else ((114, 648), (362, 648), (332, 504))
    if any(
        screen.match("active_" + label + "_" + lang, x, y)
        for label, (x, y) in zip(("retire", "go", "label"), active_positions)
    ):
        close = popup_close()
        close.reason = "active_personal"
        return close
    # Require an available mission's Accept control before applying policy.
    available = available_control(screen, lang)
    if not available:
        return popup_close()
    category = family(screen)
    if not category:
        close = popup_close()
        close.reason = "uncertain_family"
        return close
    if category not in KEEP_FAMILIES:
        action, reason, mission = "refresh", "excluded_family", "category:" + category
    else:
        mission = exact_mission(screen, lang, category)
        if not mission or mission in KEEP:
            close = popup_close()
            close.reason = "exact_keep" if mission else "unverified_objective"
            close.mission = mission
            return close
        action, reason = "refresh", "exact_nonkeep"
    if has_gem_price(screen, (43, 637, 528, 705)):
        return popup_close()
    return Decision(
        action,
        reason,
        mission,
        (169, 665),
        (
            (188, 339, 112, 34),
            (87, 432, 98, 90),
            (236, 456, 136, 81),
            (375, 456, 126, 81),
            (279, 598, 83, 38),
            (77, 643, 169, 43),
        ),
    )


def configured_policy(path, account, slot):
    cfg = configparser.ConfigParser(interpolation=None)
    with path.open(encoding="utf-8-sig") as src:
        cfg.read_file(src)
    if (
        cfg.defaults()
        or cfg.get("accounts", f"account{account}_enabled", fallback="0") != "1"
    ):
        raise ValueError("account_disabled")
    expected_slot = cfg.get("accounts", f"account{account}_slot", fallback="0") or "0"
    if expected_slot != str(slot):
        raise ValueError("slot_mismatch")
    if any(
        cfg.get("mobilization", key, fallback="0") != "1"
        for key in ("enabled", "personal_auto_enabled")
    ):
        raise ValueError("feature_disabled")
    tab = cfg.get("mobilization", "event_tab_slot", fallback="2") or "2"
    if tab not in {"1", "2", "3"}:
        raise ValueError("invalid_event_config")
    personal = Path(cfg.get("mobilization", "personal_policy_path", fallback=""))
    if not personal.is_absolute():
        raise ValueError("missing_personal_policy")
    shared = Path(cfg.get("mobilization", "alliance_policy_path", fallback=""))
    if shared.is_absolute() and (
        shared.resolve() == personal.resolve()
        or (shared.exists() and personal.exists() and shared.samefile(personal))
    ):
        raise ValueError("policy_paths_overlap")
    policy = load_policy(personal, "personal")
    if policy.keep != {"mission:" + key for key in KEEP}:
        raise ValueError("unexpected_personal_policy")
    return int(tab)


def validated_geometry(args):
    geometry = board_geometry(args.account, args.config)
    if args.shift != geometry["shift"] or (args.account > 3 and args.slot == 0):
        raise ValueError("invalid_context")
    if (args.stage in {"entry", "exit", "resume"}) != (args.card == 0):
        raise ValueError("invalid_card")
    tab = configured_policy(args.config, args.account, args.slot)
    if tab != args.event_tab_slot:
        raise ValueError("event_config_changed")
    geometry["event_tab_slot"] = tab
    return geometry


def analyze(args, geometry, frame):
    result = recognize(frame, geometry, args.stage, args.card, bool(args.other_active))
    if result.target:
        guards = Screen(frame).guards(result.regions, args.shift)
        if not guards:
            return Decision(reason="unverified_objective" if result.reason == "unverified_objective" else "missing_visual_guards"), []
        return result, guards
    return result, []


def cleanup():
    # Unique request files allow delayed helpers to finish without overwriting siblings.
    import time

    cutoff = time.time() - 86400
    for path in ROOT.glob("mobilization_personal_[0-9]*.*"):
        if re.fullmatch(r"mobilization_personal_[0-9_]{1,80}\.(?:ini|tmp)", path.name):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink()
            except OSError:
                pass


def capture_single(rect):
    before = window_owner(rect)
    frame = capture_game(*rect)
    return frame, capture_ownership(before, window_owner(rect))


def scan_one(args, snapshot=capture_single):
    rect = (args.shift, TOP, WIDTH, HEIGHT)
    owner = {"window_owner": "unavailable"}
    frame = None
    issue = ""
    try:
        geometry = validated_geometry(args)
        issue = "mobilization_scan_failed"
        frame, owner = snapshot(rect)
        if owner["window_owner"] == "game":
            result, points = analyze(args, geometry, frame)
        else:
            result, points = Decision(reason="unverified_window"), []
        uncertain = result.action == "hold" or result.reason in {
            "card_unknown",
            "uncertain_family",
            "unverified_objective",
        }
        issue = "mobilization_uncertain" if uncertain else ""
    except (OSError, ValueError, cv2.error, RuntimeError, configparser.Error) as exc:
        detail = str(exc)
        reason = detail if re.fullmatch(r"[a-z_]{1,64}", detail) else type(exc).__name__
        result, points = Decision(reason=reason), []
    evidence_fields, job = prepare_evidence(
        "mobilization",
        args.request,
        args.account,
        args.slot,
        args.shift,
        rect,
        frame if owner["window_owner"] == "game" else None,
        issue,
    )
    out = configparser.ConfigParser(interpolation=None)
    tx, ty = result.target or (0, 0)
    out["result"] = {
        "request_id": args.request,
        "account": str(args.account),
        "slot": str(args.slot),
        "crop_rect": ",".join(map(str, rect)),
        "window_owner": owner["window_owner"],
        "shift": str(args.shift),
        "stage": args.stage,
        "event_tab_slot": str(args.event_tab_slot),
        "card": str(args.card),
        "status": "hold" if result.action == "hold" else "ok",
        "action": result.action,
        "reason": result.reason,
        "mission": result.mission or "none",
        "guard_count": str(len(points)),
        "target_x": str(tx + args.shift if result.target else 0),
        "target_y": str(ty),
        "other_state": result.other_state,
        "other_active": str(int(result.other_state not in {"available", "cooling", "exhausted"})),
    }
    out["result"]["region_count"] = "0"
    if (
        args.stage == "detail"
        and result.reason in {"unverified_objective", "uncertain_family", "detail_header_obscured"}
        and frame is not None
        and owner["window_owner"] == "game"
    ):
        screen = Screen(frame)
        objective = screen.crop((225, 410, 510, 590))
        points_crop = screen.crop((279, 598, 366, 636))
        out["result"]["objective_fingerprint"] = hashlib.sha256(objective.tobytes() + points_crop.tobytes()).hexdigest()
    out["result"].update(evidence_fields)
    out["diagnostics"] = owner
    for index, (x, y, color) in enumerate(points, 1):
        out[f"guard{index}"] = {"x": str(x), "y": str(y), "color": str(color)}
    write_response(f"mobilization_personal_{args.request}.ini", out)
    return job


def valid_request(request):
    return len(request) <= 80 and re.fullmatch(r"[0-9]+(?:_[0-9]+)*", request)


def batch_context(value):
    fields = value.split(",")
    if len(fields) != 8:
        raise argparse.ArgumentTypeError("expected request,account,slot,shift,stage,card,other_active,event_tab_slot")
    request, account, slot, shift, stage, card, other, tab = fields
    numeric = (account, slot, shift, card, other, tab)
    if (
        not valid_request(request)
        or stage not in STAGES
        or not all(re.fullmatch(r"0|[1-9][0-9]{0,3}", v) for v in numeric)
    ):
        raise argparse.ArgumentTypeError("invalid context")
    account, slot, shift, card, other, tab = map(int, numeric)
    if not (
        1 <= account <= 6
        and 0 <= slot <= 6
        and shift == (account - 1) % 3 * 600
        and card in (0, 1, 2)
        and other in (0, 1)
        and 1 <= tab <= 3
    ):
        raise argparse.ArgumentTypeError("invalid context values")
    return argparse.Namespace(
        request=request, account=account, slot=slot, shift=shift,
        stage=stage, card=card, other_active=other, event_tab_slot=tab,
    )


def batch_main(argv):
    parser = argparse.ArgumentParser(description="Scan up to three physical game windows in one desktop capture.")
    parser.add_argument("--context", action="append", type=batch_context, required=True)
    parser.add_argument("--config", type=Path, default=ROOT / "countdown.ini")
    args = parser.parse_args(argv)
    contexts = args.context
    if not 1 <= len(contexts) <= 3:
        parser.error("expected one to three contexts")
    for field in ("request", "account", "shift"):
        if len({getattr(ctx, field) for ctx in contexts}) != len(contexts):
            parser.error(f"duplicate {field}")
    slots = [ctx.slot for ctx in contexts if ctx.slot]
    if len(set(slots)) != len(slots):
        parser.error("duplicate configured slot")
    if len({(ctx.account - 1) // 3 for ctx in contexts}) != 1:
        parser.error("contexts must belong to one physical window group")

    # Probe every crop immediately on either side of the single shared frame.
    # Results are independent: one invalid crop must not suppress its siblings.
    rects = [(ctx.shift, TOP, WIDTH, HEIGHT) for ctx in contexts]
    before = {rect: window_owner(rect) for rect in rects}
    try:
        desktop = capture_desktop()
    except (OSError, ValueError, RuntimeError, cv2.error):
        desktop = None
    owners = {rect: capture_ownership(before[rect], window_owner(rect)) for rect in rects}
    game_hwnds = [owner["window_hwnd"] for owner in owners.values() if owner["window_owner"] == "game"]
    for owner in owners.values():
        if owner["window_owner"] == "game" and game_hwnds.count(owner["window_hwnd"]) > 1:
            owner["window_owner"] = "mixed"

    def snapshot(rect):
        if desktop is None:
            raise RuntimeError("desktop_capture_failed")
        owner = owners[rect]
        frame = crop_game(*desktop, *rect) if owner["window_owner"] == "game" else None
        return frame, owner

    deferred = []
    for ctx in contexts:
        ctx.config = args.config
        try:
            job = scan_one(ctx, snapshot)
            if job is not None:
                deferred.append(job)
        except OSError:
            # A response-write error on one lane must not prevent other results.
            continue
    for job in deferred:
        write_evidence(ROOT, job)
    cleanup()


def main():
    if sys.argv[1:2] == ["batch"]:
        batch_main(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True)
    parser.add_argument("--account", type=int, choices=range(1, 7), required=True)
    parser.add_argument("--slot", type=int, choices=range(7), required=True)
    parser.add_argument("--shift", type=int, choices=(0, 600, 1200), required=True)
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--card", type=int, choices=(0, 1, 2), required=True)
    parser.add_argument("--other-active", type=int, choices=(0, 1), default=1)
    parser.add_argument("--event-tab-slot", type=int, choices=(1, 2, 3), default=2)
    parser.add_argument("--config", type=Path, default=ROOT / "countdown.ini")
    args = parser.parse_args()
    if not valid_request(args.request):
        parser.error("invalid_request")
    job = scan_one(args)
    if job is not None:
        write_evidence(ROOT, job)
    cleanup()


if __name__ == "__main__":
    main()
