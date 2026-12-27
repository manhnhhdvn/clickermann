"""Nomadic Merchant recognition and batch IPC (read-only screen capture)."""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
from intel_scan import capture_desktop, crop_game, write_response
from recognition_evidence import prepare_evidence, write_evidence

ROOT = Path(__file__).resolve().parent
TEMPLATE_DIR = ROOT / "merchant_templates"
SIZE = (550, 978)
REFRESH_EDGE_MARGIN = 16
RESOURCES = {"bread", "wood", "stone", "iron"}
SPEEDUPS = {"general", "training", "construction", "research", "learning"}
GEM_ALWAYS = {
    "vip_xp",
    "teleport_advanced",
    "teleport_alliance",
    "teleport_territory",
}
GEM_ALLOWED = GEM_ALWAYS | SPEEDUPS | {"hero_xp"}
SKIP = {"healing", "commodity", "skill_book", "other"}
MAX_AMOUNT = 999_999_999
MAX_MONEY = 999_999_999_999
CURRENCIES = ("gem", "bread", "wood", "stone", "iron")
FAILURE_LIMIT = 2
HISTORY_FILE = "merchant_runtime_latest.ini"


@dataclass(frozen=True)
class Offer:
    x: int
    y: int
    currency: str | None
    kind: str | None
    price: int | None
    availability: str
    guard: tuple[tuple[int, int, int], ...] = ()
    visual_signature: str = ""
    regions: tuple[tuple[int, ...], ...] = ()
    display_price: str = ""
    price_lower: int | None = None
    visual_samples: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class AmountReading:
    text: str
    lower: int
    upper: int


@dataclass(frozen=True)
class Board:
    status: str
    complete: bool
    offers: tuple[Offer, ...]
    refresh_kind: str | None = None
    refresh_price: int | None = None
    guard: tuple[tuple[int, int, int], ...] = ()
    detail: str = ""
    view_evidence: tuple[tuple[str, str], ...] = ()
    regions: tuple[tuple[int, ...], ...] = ()
    balances: tuple[tuple[str, AmountReading | None], ...] = ()

    @property
    def fingerprint(self) -> str:
        # Exclude the refresh timer, balances and raw capture pixels.
        data = [
            (
                offer.x,
                offer.y,
                offer.currency,
                offer.kind,
                offer.price,
                offer.availability,
                offer.visual_signature,
            )
            for offer in self.offers
        ]
        return hashlib.sha256(
            json.dumps(
                [data, self.refresh_kind, self.refresh_price, self.complete],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()


@dataclass(frozen=True)
class Plan:
    action: str
    offers: tuple[Offer, ...] = ()
    reason: str = ""
    decisions: tuple[str, ...] = ()
    remaining: tuple[tuple[str, int | None], ...] = ()
    remaining_upper: tuple[tuple[str, int | None], ...] = ()

    @property
    def eligible_count(self) -> int:
        return len(self.offers)


def offer_action(offer: Offer, speedup_cap: int, hero_xp_cap: int | None = None) -> str:
    if offer.kind == "teleport_random" or offer.availability == "soldout":
        return "skip"
    if offer.availability != "available" or offer.kind == "teleport_random_suspect":
        return "unknown"
    if offer.currency in RESOURCES:
        if offer.price is None and offer.price_lower is None:
            return "buy"
        lower = offer.price if offer.price_lower is None else offer.price_lower
        return (
            "buy"
            if type(offer.price) is int
            and 0 < offer.price <= MAX_MONEY
            and type(lower) is int
            and 0 <= lower <= offer.price
            else "unknown"
        )
    if (offer.currency is None and offer.price is None and offer.price_lower is None
            and offer.kind in GEM_ALLOWED | SKIP | {None}):
        return "probe"
    if offer.currency == "gem" and offer.kind in SKIP:
        return "skip"
    # Every valid gem price is positive, so a zero Hero XP cap excludes a
    # confirmed gem offer even when its price cannot be read.
    if offer.currency == "gem" and offer.kind == "hero_xp" and (speedup_cap if hero_xp_cap is None else hero_xp_cap) == 0:
        return "skip"
    if (
        offer.currency != "gem"
        or type(offer.price) is not int
        or not 0 < offer.price <= MAX_AMOUNT
    ):
        return "unknown"
    if offer.kind in GEM_ALWAYS:
        return "buy"
    if offer.kind == "hero_xp":
        cap = speedup_cap if hero_xp_cap is None else hero_xp_cap
        return "buy" if offer.price <= cap else "skip"
    if offer.kind in SPEEDUPS:
        return "buy" if offer.price <= speedup_cap else "skip"
    return "unknown"


def unread_reason(offer: Offer, speedup_cap: int, hero_xp_cap: int | None = None) -> str:
    """Explain only unread card data, not budget or repeated-purchase holds."""
    if offer_action(offer, speedup_cap, hero_xp_cap) not in {"unknown", "probe"}:
        return ""
    reasons = []
    if offer.availability != "available":
        reasons.append("availability")
    if offer.currency not in CURRENCIES:
        reasons.append("currency")
    if offer.kind == "teleport_random_suspect" or (offer.currency == "gem" and offer.kind not in GEM_ALLOWED | SKIP | {"teleport_random"}):
        reasons.append("kind")
    if offer.currency == "gem" and offer.kind not in SKIP and not (type(offer.price) is int and 0 < offer.price <= MAX_AMOUNT):
        reasons.append("price")
    if offer.currency in RESOURCES and (offer.price is not None or offer.price_lower is not None):
        lower = offer.price if offer.price_lower is None else offer.price_lower
        if not (type(offer.price) is int and 0 < offer.price <= MAX_MONEY and type(lower) is int and 0 <= lower <= offer.price):
            reasons.append("price")
    return ",".join(dict.fromkeys(reasons))


def plan_board(
    board: Board, speedup_cap: int, refresh_cap: int, *,
    hero_xp_cap: int | None = None, blocked: frozenset[str] = frozenset()
) -> Plan:
    if hero_xp_cap is None:
        hero_xp_cap = speedup_cap
    if (
        board.status != "ok"
        or not board.offers
        or len({(offer.x, offer.y) for offer in board.offers}) != len(board.offers)
        or not all(
            type(cap) is int and 0 <= cap <= MAX_AMOUNT
            for cap in (speedup_cap, hero_xp_cap, refresh_cap)
        )
    ):
        return Plan("hold", reason="invalid_board_or_cap")
    balances = {
        kind: reading
        for kind, reading in board.balances
        if reading is not None
        and type(reading.lower) is int
        and type(reading.upper) is int
        and 0 <= reading.lower <= reading.upper <= MAX_MONEY
    }
    remaining = {
        kind: (reading.lower if (reading := balances.get(kind)) is not None else None)
        for kind in CURRENCIES
    }
    remaining_upper = {
        kind: (reading.upper if (reading := balances.get(kind)) is not None else None)
        for kind in CURRENCIES
    }
    decisions = []
    eligible = []
    for offer in board.offers:
        decision = offer_action(offer, speedup_cap, hero_xp_cap)
        if (decision == "unknown" and offer.availability == "available" and offer.currency == "gem"
                and type(offer.price) is int and 0 < offer.price <= MAX_AMOUNT
                and remaining_upper["gem"] is not None and offer.price > remaining_upper["gem"]):
            decision = "unaffordable"
        if decision == "buy":
            available = remaining[offer.currency]
            available_upper = remaining_upper[offer.currency]
            cost_lower = offer.price if offer.price_lower is None else offer.price_lower
            if available_upper is not None and (
                available_upper == 0 or (cost_lower is not None and cost_lower > available_upper)
            ):
                decision = "unaffordable"
            elif offer.currency in blocked:
                decision = "unknown_failed_currency"
            else:
                if offer.price is None:
                    decision = "buy_unknown_price"
                    remaining[offer.currency] = None
                    remaining_upper[offer.currency] = None
                elif available is None or available_upper is None:
                    decision = "buy_unknown_balance"
                else:
                    if offer.price > available:
                        decision = "buy_uncertain_affordability"
                    # Reserve the possible cost even if the game must decide
                    # whether the overlapping balance and price are enough.
                    remaining[offer.currency] = max(0, available - offer.price)
                    remaining_upper[offer.currency] = available_upper - cost_lower
                eligible.append(offer)
        decisions.append(decision)

    def result(action, reason=""):
        return Plan(
            action,
            tuple(eligible),
            reason,
            tuple(decisions),
            tuple(remaining.items()),
            tuple(remaining_upper.items()),
        )

    if eligible:
        return result("buy")
    if not board.complete or any(
        decision.startswith("unknown") for decision in decisions
    ):
        return result("hold", "unverified_board_or_offer")
    if "probe" in decisions:
        return result("probe", "unresolved_currency")
    if board.refresh_kind == "free":
        return result("refresh_free")
    if (
        board.refresh_kind == "paid"
        and type(board.refresh_price) is int
        and 0 < board.refresh_price <= MAX_AMOUNT
    ):
        if board.refresh_price > refresh_cap:
            return result("done")
        gems = remaining["gem"]
        if gems is None:
            return result("hold", "unknown_refresh_balance")
        if gems < board.refresh_price:
            if remaining_upper["gem"] < board.refresh_price:
                return result("done", "unaffordable_refresh")
            return result("hold", "unknown_refresh_affordability")
        return result("refresh_paid")
    return result("hold", "unknown_refresh")


def _visual_signature(*images: np.ndarray) -> str:
    # Coarse signed edge hashes ignore tiny interpolation noise but distinguish
    # changes to a resource quantity, commodity picture or displayed price.
    values = []
    for image in images:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(gray, (17, 16), interpolation=cv2.INTER_AREA).astype(
            np.int16
        )
        edges = np.diff(small, axis=1)
        values.append(
            np.packbits(
                np.concatenate((edges.ravel() > 12, edges.ravel() < -12))
            ).tobytes()
        )
    return hashlib.sha256(b"".join(values)).hexdigest()


def _visual_samples(image: np.ndarray) -> tuple[str, ...]:
    # Compare the same artwork at adjacent pixel alignments without lowering
    # item/price recognition confidence or depending on an exact edge hash.
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    samples = []
    for dx in (-2, -1, 0, 1, 2):
        for dy in (-2, -1, 0, 1, 2):
            aligned = gray[4 + dy:gray.shape[0] - 4 + dy, 4 + dx:gray.shape[1] - 4 + dx]
            small = cv2.resize(aligned, (17, 16), interpolation=cv2.INTER_AREA).astype(np.int16)
            edges = np.diff(small, axis=1).ravel()
            samples.append(np.packbits(np.concatenate((edges > 12, edges < -12))).tobytes().hex())
    return tuple(samples)


def _visual_evidence(offer: Offer) -> str:
    return ":".join(samples[12] for samples in offer.visual_samples)


def _same_visual(offer: Offer, signature: str, evidence: str = "") -> bool:
    if offer.visual_signature == signature:
        return True
    # Require both the item artwork and currency/price strip to agree after
    # alignment. Four changed bits accommodates observed subpixel noise.
    parts = evidence.split(":")
    if len(offer.visual_samples) != 2 or len(parts) != 2 or any(
        not re.fullmatch(r"[a-f0-9]{128}", part) for part in parts
    ):
        return False
    return all(
        min((int(part, 16) ^ int(sample, 16)).bit_count() for sample in samples) <= 4
        for part, samples in zip(parts, offer.visual_samples)
    )


def _read(path: Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray:
    image = cv2.imdecode(np.frombuffer(path.read_bytes(), dtype=np.uint8), flags)
    if image is None:
        raise ValueError(f"Unreadable merchant template {path.name}")
    return image


def _norm_digit(mask: np.ndarray) -> np.ndarray:
    height, width = mask.shape
    scale = min(20 / height, 16 / width)
    glyph = cv2.resize(
        mask.astype(np.uint8), None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST
    ).astype(bool)
    output = np.zeros((24, 20), dtype=bool)
    y, x = (24 - glyph.shape[0]) // 2, (20 - glyph.shape[1]) // 2
    output[y : y + glyph.shape[0], x : x + glyph.shape[1]] = glyph
    return output


def _spans(mask: np.ndarray) -> list[tuple[int, int, np.ndarray]]:
    cols = np.flatnonzero(mask.sum(0) > 0)
    result = []
    for span in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1):
        if not len(span):
            continue
        x, end = int(span[0]), int(span[-1]) + 1
        glyph = mask[:, x:end]
        ys = np.flatnonzero(glyph.sum(1) > 0)
        if len(ys):
            y = int(ys[0])
            result.append((x, y, glyph[y : int(ys[-1]) + 1]))
    return result


def _expanded(masks: np.ndarray) -> np.ndarray:
    return np.stack(
        [
            np.roll(np.roll(mask, dx, axis=1), dy, axis=0)
            for mask in masks
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
        ]
    ).astype(bool)


def _digit_scores(
    mask: np.ndarray, atlas: dict[str, np.ndarray]
) -> list[tuple[float, str]]:
    digit = _norm_digit(mask)
    scores = []
    for label, samples in atlas.items():
        union = np.count_nonzero(samples | digit, axis=(1, 2))
        intersection = np.count_nonzero(samples & digit, axis=(1, 2))
        scores.append((float(np.max(intersection / np.maximum(union, 1))), label))
    return sorted(scores, reverse=True)


def _number(
    masks: list[np.ndarray], atlas: dict[str, np.ndarray], *, light: bool = False
) -> int | None:
    accepted = []
    for mask in masks:
        spans = _spans(mask)
        if not spans:
            continue
        text = ""
        if spans[0][0] < 1 or spans[-1][0] + spans[-1][2].shape[1] >= mask.shape[1] - 1:
            continue
        for _, y, glyph in spans:
            height, width = glyph.shape
            if not light and 5 <= height <= 8 and 2 <= width <= 5 and y > 19:
                text += ","
                continue
            if not ((10 if light else 13) <= height <= 24 and 3 <= width <= 20):
                break
            scores = _digit_scores(glyph, atlas)
            best, digit = scores[0]
            if best < (0.82 if light else 0.80) or best - scores[1][0] < 0.12:
                break
            text += digit
        else:
            if re.fullmatch(
                r"(?:[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2})", text
            ):
                value = int(text.replace(",", ""))
                if value <= MAX_AMOUNT:
                    accepted.append(value)
    if len(accepted) >= 2 and len(set(accepted)) == 1:
        return accepted[0]
    return None


def parse_money(text: str, compact: bool = True) -> AmountReading | None:
    """Exact integers or conservative interval for a displayed abbreviated amount."""
    if re.fullmatch(r"(?:0|[1-9][0-9]{0,11}|[1-9][0-9]{0,2}(?:,[0-9]{3}){1,3})", text):
        value = int(text.replace(",", ""))
        return AmountReading(text, value, value) if value <= MAX_MONEY else None
    match = (
        re.fullmatch(r"(0|[1-9][0-9]{0,5})(?:\.([0-9]{1,2}))?([KMB])", text)
        if compact
        else None
    )
    if not match:
        return None
    whole, fraction, suffix = match.groups()
    fraction = fraction or ""
    multiplier = {"K": 1000, "M": 1000000, "B": 1000000000}[suffix]
    quantum = multiplier // 10 ** len(fraction)
    value = int(whole) * multiplier + int(fraction or "0") * quantum
    # A compact display may be rounded or truncated. Bound both directions
    # by one displayed unit, never overestimate funds or underestimate cost.
    upper = value + quantum - 1
    return (
        AmountReading(text, max(0, value - quantum), upper)
        if upper <= MAX_MONEY
        else None
    )


def _money_number(masks, atlas, *, light: bool, compact: bool) -> AmountReading | None:
    accepted = []
    reference = _spans(masks[0] if light else masks[-1])
    if not reference:
        return None
    reference_left = reference[0][0]
    reference_right = reference[-1][0] + reference[-1][2].shape[1]
    punctuation = [
        x
        for x, y, glyph in reference
        if glyph.shape[0] <= (5 if light else 8)
        and glyph.shape[1] <= 5
        and y >= masks[0].shape[0] // 2
    ]
    for mask in masks:
        spans = _spans(mask)
        if (
            not spans
            or spans[0][0] < 1
            or spans[-1][0] + spans[-1][2].shape[1] >= mask.shape[1] - 1
        ):
            continue
        if (
            abs(spans[0][0] - reference_left) > 2
            or abs(spans[-1][0] + spans[-1][2].shape[1] - reference_right) > 2
        ):
            continue
        if any(
            not any(
                abs(x - position) <= 2
                and glyph.shape[0] <= (5 if light else 8)
                and glyph.shape[1] <= 5
                for x, _, glyph in spans
            )
            for position in punctuation
        ):
            continue
        tokens = []
        for _, y, glyph in spans:
            height, width = glyph.shape
            if (
                height <= (5 if light else 8)
                and 1 <= width <= 5
                and y >= (mask.shape[0] // 2)
            ):
                tokens.append(("punct", height))
                continue
            if not (
                (9 if light else 13) <= height <= 24
                and 3 <= width <= (17 if light else 20)
            ):
                break
            scores = _digit_scores(glyph, atlas)
            best, letter = scores[0]
            if best < (0.82 if light else 0.80) or best - scores[1][0] < 0.12:
                break
            tokens.append((letter, height))
        else:
            suffix = tokens[-1][0] in {"K", "M", "B"}
            if suffix and any(
                height > (3 if light else 5)
                for letter, height in tokens
                if letter == "punct"
            ):
                continue
            text = "".join(
                ("." if suffix else ",") if letter == "punct" else letter
                for letter, _ in tokens
            )
            reading = parse_money(text, compact)
            if reading is not None:
                accepted.append(reading)
    return accepted[0] if len(accepted) >= 2 and len(set(accepted)) == 1 else None


def _ncc(image: np.ndarray, template: np.ndarray) -> tuple[float, tuple[int, int]]:
    if template.shape[0] > image.shape[0] or template.shape[1] > image.shape[1]:
        return -1.0, (0, 0)
    _, score, _, location = cv2.minMaxLoc(
        cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED)
    )
    return float(score), location


def _category_from_template(name: str) -> str:
    if name.startswith("commodity_"):
        return "commodity"
    if name.startswith("skill_"):
        return "skill_book"
    if name.startswith("other_"):
        return "other"
    if name.startswith("vip_xp"):
        return "vip_xp"
    if name.startswith("research_"):
        return "research"
    if name.startswith("healing_"):
        return "healing"
    if name.startswith("construction_"):
        return "construction"
    if name.startswith("hero_xp"):
        return "hero_xp"
    return name


class Detector:
    def __init__(self, template_dir: Path = TEMPLATE_DIR):
        header_paths = sorted(template_dir.glob("header_*.png"))
        tab_paths = sorted(template_dir.glob("tab_*.png"))
        self.header_names = [path.stem for path in header_paths]
        self.tab_names = [path.stem for path in tab_paths]
        self.headers = [_read(path) for path in header_paths]
        self.tabs = [_read(path) for path in tab_paths]
        self.left = [_read(path) for path in sorted(template_dir.glob("left_*.png"))]
        self.free = [_read(path) for path in sorted(template_dir.glob("free_*.png"))]
        self.refresh_gem = _read(template_dir / "refresh_gem.png")
        self.currencies = {
            path.stem.removeprefix("currency_"): _read(path)
            for path in template_dir.glob("currency_*.png")
        }
        self.items = {
            path.stem.removeprefix("item_"): _read(path)
            for path in template_dir.glob("item_*.png")
        }
        self.references = {
            path.stem.removeprefix("ref_"): _read(path, cv2.IMREAD_UNCHANGED)
            for path in template_dir.glob("ref_*.png")
        }
        if not (
            self.headers
            and self.tabs
            and self.left
            and self.free
            and self.items
            and "teleport_random" in self.references
            and set(self.currencies) == RESOURCES | {"gem"}
        ):
            raise ValueError("Incomplete merchant template set")
        with np.load(template_dir / "digits.npz", allow_pickle=False) as atlas:
            self.dark = {
                str(digit): _expanded(atlas[f"dark_{digit}"]) for digit in range(10)
            }
            self.light = {
                str(digit): _expanded(atlas[f"light_{digit}"]) for digit in range(10)
            }
        with np.load(template_dir / "money_digits.npz", allow_pickle=False) as atlas:
            self.balance_atlas = {
                key.removeprefix("white_"): _expanded(atlas[key])
                for key in atlas.files
                if key.startswith("white_")
            }
            self.resource_price_atlas = {
                **self.dark,
                **{
                    key.removeprefix("dark_"): _expanded(atlas[key])
                    for key in atlas.files
                    if key.startswith("dark_")
                },
            }
        # Keep the main atlas for resource labels and for already verified Gem
        # readings. The native Windows variants are used only for unread Gems.
        self.gem_balance_atlas = self.balance_atlas.copy()
        with np.load(template_dir / "gem_balance_variants.npz", allow_pickle=False) as atlas:
            for digit in atlas.files:
                self.gem_balance_atlas[digit] = np.concatenate(
                    (self.balance_atlas[digit], _expanded(atlas[digit]))
                )
        # Match the center of observed resource artwork, excluding pack
        # amount, inventory count and shield overlays. Shop tiles and
        # inventory variants use the same underlying resource glyphs.
        with np.load(template_dir / "commodity_glyphs.npz", allow_pickle=False) as atlas:
            commodity_glyphs = [atlas[key] for key in atlas.files]
        commodity_glyphs.extend(image[13:52, 10:77] for name, image in self.items.items()
                               if name.startswith("commodity_"))
        self.commodity_glyphs = [
            cv2.resize(glyph, None, fx=scale, fy=scale,
                       interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
            for glyph in commodity_glyphs for scale in (0.90, 0.95, 1.0, 1.05, 1.10)
        ]
        self.balance_gem = _read(template_dir / "balance_gem.png")
        self.healing_cross = _read(template_dir / "healing_cross.png", cv2.IMREAD_GRAYSCALE)
        self.remaining_one = []
        for image in self.left:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            for level in (145, 155, 175):
                spans = _spans(gray < level)
                if spans:
                    _, _, glyph = spans[-1]
                    if 8 <= glyph.shape[0] <= 18 and 2 <= glyph.shape[1] <= 8:
                        self.remaining_one.append(_norm_digit(glyph))
        if not self.remaining_one:
            raise ValueError("Missing remaining-count template")
        self.remaining_atlas = {
            **self.dark,
            "1": _expanded(np.stack(self.remaining_one)),
        }
        # Precompute reference scales and alpha masks once per process.
        self.reference_variants = {}
        self.hero_xp_core = []
        self.speedup_core = {}
        self.teleport_core = {}
        for name, sprite in self.references.items():
            if sprite.ndim != 3 or sprite.shape[2] != 4:
                raise ValueError("Merchant reference must preserve alpha")
            variants = []
            ordinary_sizes = (48, 52, 56, 60, 62, 64, 68, 72) if name == "hero_xp" else (48, 52, 56, 60, 64, 68, 72)
            is_speedup = name in SPEEDUPS | {"healing"}
            is_teleport = name in {"teleport_advanced", "teleport_alliance", "teleport_territory", "teleport_random"}
            sizes = range(48, 75, 2) if is_speedup or is_teleport else ordinary_sizes
            for size in sizes:
                scale = size / max(sprite.shape[:2])
                image = cv2.resize(
                    sprite, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
                )
                mask = (image[:, :, 3] > 220).astype(np.uint8)
                if mask.sum() > 20:
                    if size in ordinary_sizes:
                        variants.append((image[:, :, :3], mask, int(mask.sum()) * 3))
                    if is_speedup:
                        # Ignore duration text at the top and inventory
                        # totals at the lower-right. Emphasize the distinct
                        # lower-left suffix while keeping the shared arrows.
                        h, w = mask.shape
                        core = mask.astype(np.float32)
                        core[:round(h * 0.10)] = 0
                        core[round(h * 0.76):, round(w * 0.47):] = 0
                        core[round(h * 0.45):, :round(w * 0.36)] *= np.sqrt(2)
                        self.speedup_core.setdefault(name, []).append((image[:, :, :3], core, float((core ** 2).sum()) * 3))
                    if is_teleport:
                        h, w = mask.shape
                        core = mask.copy()
                        core[round(h * 0.73):, round(w * 0.50):] = 0
                        self.teleport_core.setdefault(name, []).append((image[:, :, :3], core, int(core.sum()) * 3))
                    if name == "hero_xp":
                        # The quantity label overlaps the bottle neck in the
                        # shop. Separately match the visible potion body.
                        core = mask.copy()
                        core[:round(len(core) * 0.25)] = 0
                        self.hero_xp_core.append((image[:, :, :3], core, int(core.sum()) * 3))
            self.reference_variants[name] = variants

    def _view(self, image: np.ndarray, evidence: dict[str, str] | None = None) -> bool:
        # Correlation alone is insensitive to a darkened modal overlay. The
        # clipped Windows tab is a separately observed selected-tab template;
        # both the merchant illustration and selected tab must still match.
        view_ok = True
        for name, region, templates, names, threshold in (
            ("header", image[77:239, 45:356], self.headers, self.header_names, 0.84),
            ("tab", image[914:978, 0:157], self.tabs, self.tab_names, 0.80),
        ):
            matches = []
            for template, template_name in zip(templates, names):
                score, (x, y) = _ncc(region, template)
                if score < 0:
                    continue
                h, w = template.shape[:2]
                patch = region[y : y + h, x : x + w]
                delta = max(
                    abs(a - b)
                    for a, b in zip(cv2.mean(patch)[:3], cv2.mean(template)[:3])
                )
                matches.append(
                    (score >= threshold and delta <= 30, score, delta, template_name)
                )
            accepted, score, delta, template_name = max(
                matches,
                default=(False, -1.0, 255.0, "none"),
                key=lambda value: (value[0], value[1]),
            )
            if evidence is not None:
                evidence.update(
                    {
                        f"{name}_ok": str(int(accepted)),
                        f"{name}_ncc": f"{score:.4f}",
                        f"{name}_color_delta": f"{delta:.2f}",
                        f"{name}_template": template_name,
                    }
                )
            view_ok &= accepted
        return view_ok

    def currency(self, band: np.ndarray) -> tuple[str | None, int, tuple[int, int]]:
        scores = []
        for kind, template in self.currencies.items():
            best = (-1.0, 0, (0, 0))
            for scale in (0.88, 0.94, 1.0, 1.06):
                scaled = cv2.resize(
                    template, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR
                )
                score, (x, y) = _ncc(band, scaled)
                if score > best[0]:
                    best = (
                        score,
                        x + scaled.shape[1],
                        (x + scaled.shape[1] // 2, y + scaled.shape[0] // 2),
                    )
            scores.append((best[0], kind, best[1], best[2]))
        scores.sort(reverse=True)
        score, kind, end, point = scores[0]
        if score < 0.91 or score - scores[1][0] < 0.12 or end >= 130:
            return None, 0, (0, 0)
        return kind, end, point

    def dark_price(self, band: np.ndarray, currency_end: int) -> int | None:
        gray = cv2.cvtColor(band[:, max(0, currency_end + 1) : -6], cv2.COLOR_BGR2GRAY)
        masks = []
        for threshold in (105, 120, 135):
            mask = gray < threshold
            mask[:3] = False
            mask[-5:] = False
            masks.append(mask)
        return _number(masks, self.dark)

    def resource_price(
        self, band: np.ndarray, currency_end: int
    ) -> AmountReading | None:
        gray = cv2.cvtColor(band[:, max(0, currency_end + 1) : -6], cv2.COLOR_BGR2GRAY)
        masks = []
        for threshold in (105, 120, 135):
            mask = gray < threshold
            mask[:3] = False
            mask[-5:] = False
            masks.append(mask)
        return _money_number(
            masks, self.resource_price_atlas, light=False, compact=True
        )

    def _balance_text(self, crop, compact):
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        # Neighboring high thresholds separate touching gem digits after scaling.
        # Each reading still requires two complete, independently accepted masks.
        levels = (180, 200, 220) if compact else (180, 200, 205, 210, 215, 220)
        masks = [(hsv[:, :, 2] > level) & (hsv[:, :, 1] < 80) for level in levels]
        reading = _money_number(masks, self.balance_atlas, light=True, compact=compact)
        if reading is None and not compact:
            return _money_number(masks, self.gem_balance_atlas, light=True, compact=False)
        return reading

    def balances(self, image: np.ndarray, tab_template: str):
        amounts = {}
        # The gem symbol moves left for larger balances. Locate it before
        # extracting the complete integer, so a leading digit is never clipped.
        top = image[8:48, 250:550]
        scores = []
        for scale in (0.86, 0.9, 0.94, 1.0, 1.04, 1.08):
            template = cv2.resize(
                self.balance_gem,
                None,
                fx=scale,
                fy=scale,
                interpolation=cv2.INTER_LINEAR,
            )
            score, (x, y) = _ncc(top, template)
            scores.append((score, x + template.shape[1]))
        score, end = max(scores)
        if score >= 0.87 and end < 293:
            amounts["gem"] = self._balance_text(top[:, max(0, end - 4) : 295], False)
        # Each resource occupies a separate horizontal slot, after its icon.
        # The actual clipped Win viewport is slightly enlarged relative to
        # the normalized full-tab photos, so use the observed positions.
        if tab_template in {"tab_win_en", "tab_win_ja"}:
            bounds = (
                (55, 251, 133, 280),
                (190, 251, 266, 280),
                (320, 251, 401, 280),
                (454, 251, 550, 280),
            )
        else:
            bounds = (
                (45, 237, 139, 277),
                (170, 237, 278, 277),
                (292, 237, 415, 277),
                (420, 237, 549, 277),
            )
        for currency, (x, y, x2, y2) in zip(CURRENCIES[1:], bounds):
            amounts[currency] = self._balance_text(image[y:y2, x:x2], True)
        return tuple((currency, amounts.get(currency)) for currency in CURRENCIES)

    def availability(self, image: np.ndarray) -> str:
        # Verify the localized label separately from its last numeral. A
        # similar card saying 0 or obscured by a label must not be purchased.
        prefix = image[:, :60]
        if max(_ncc(prefix, template[:, :55])[0] for template in self.left) < 0.77:
            return "unknown"
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        votes = []
        for level in (145, 155, 175):
            spans = _spans(gray < level)
            if not spans:
                continue
            x, _, glyph = spans[-1]
            height, width = glyph.shape
            if x < 57 or not (8 <= height <= 19 and 2 <= width <= 12):
                continue
            scores = _digit_scores(glyph, self.remaining_atlas)
            if scores[0][0] >= 0.78 and scores[0][0] - scores[1][0] >= 0.12:
                votes.append(scores[0][1])
        if len(votes) >= 2 and set(votes) == {"1"}:
            return "available"
        # Only actual 1 is verified in the supplied game labels. Unknown or
        # possible sold-out displays remain pending until game evidence exists.
        return "unknown"

    @staticmethod
    def _speedup_safe(kind: str, image: np.ndarray) -> str | None:
        if kind in SPEEDUPS:
            # Veto a bright green cross remnant at the lower-left suffix.
            # The rarity tile is teal, whereas the verified healing suffix
            # is lime green; uncertainty must never approve a gem speedup.
            hsv = cv2.cvtColor(image[40:77, 5:42], cv2.COLOR_BGR2HSV)
            cross = (
                (hsv[:, :, 0] >= 28)
                & (hsv[:, :, 0] <= 60)
                & (hsv[:, :, 1] > 130)
                & (hsv[:, :, 2] > 170)
            ).astype(np.uint8)
            _, _, stats, _ = cv2.connectedComponentsWithStats(cross)
            if max(stats[1:, 4], default=0) >= 35:
                return None
        return kind

    @staticmethod
    def _reference_score(image: np.ndarray, variants) -> float:
        best = 0.0
        for template, mask, count in variants:
            result = cv2.matchTemplate(image, template, cv2.TM_SQDIFF, mask=mask)
            score = 1 - np.sqrt(max(0.0, float(np.min(result))) / count) / 255
            best = max(best, score)
        return best

    def resource_item(self, image: np.ndarray) -> str | None:
        # A weaker match is enough to hold a possible Random Teleporter,
        # never to classify it as confirmed. The existing stricter classifier
        # separates a verified different teleport from the prohibited item.
        if self._reference_score(image, self.reference_variants["teleport_random"]) < 0.79:
            return None
        kind = self.item(image)
        if kind == "teleport_random":
            return kind
        if kind in {"teleport_advanced", "teleport_alliance", "teleport_territory"}:
            return None
        return "teleport_random_suspect"

    def _healing_cross_matches(self, image: np.ndarray) -> bool:
        # Match just the lime-green healing cross, independent of labels.
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
        cross = cv2.inRange(hsv[36:84, :46], (28, 131, 171), (60, 255, 255))
        if np.count_nonzero(cross) < 35:
            return False
        cross_score = max(
            _ncc(cross, cv2.resize(self.healing_cross, None, fx=scale, fy=scale,
                                   interpolation=cv2.INTER_NEAREST))[0]
            for scale in (0.7, 0.8, 0.9, 1.0, 1.1, 1.2)
        )
        return cross_score >= 0.78

    def _healing_shape(self, image: np.ndarray) -> bool:
        if not self._healing_cross_matches(image):
            return False
        healing = self._reference_score(image, self.reference_variants["healing"])
        others = max(self._reference_score(image, variants) for name, variants in self.reference_variants.items()
                     if name != "healing")
        return healing >= 0.86 and healing - others >= 0.055

    def item(self, image: np.ndarray) -> str | None:
        if self._healing_shape(image):
            return "healing"
        grouped = {}
        for name, template in self.items.items():
            kind = _category_from_template(name)
            grouped[kind] = max(grouped.get(kind, -1.0), _ncc(image, template)[0])
        scores = sorted(
            ((score, kind) for kind, score in grouped.items()), reverse=True
        )
        if scores[0][0] >= 0.91 and scores[0][0] - scores[1][0] >= 0.08:
            return self._speedup_safe(scores[0][1], image)
        # Compare verified reference art with alpha masks. A reference-only
        # family must win by a wide margin; uncertain suffixes never spend.
        grouped = {}
        for name, variants in self.reference_variants.items():
            kind = _category_from_template(name)
            best = self._reference_score(image, variants)
            grouped[kind] = max(grouped.get(kind, 0.0), best)
        scores = sorted(
            ((score, kind) for kind, score in grouped.items()), reverse=True
        )
        if scores[0][0] >= 0.89 and scores[0][0] - scores[1][0] >= 0.065:
            return self._speedup_safe(scores[0][1], image)
        # A different Hero XP amount can obscure the top of the same
        # bottle. Require both a clear lead over all other complete reference
        # glyphs and a strong match of the unobscured bottle body.
        if (scores[0][1] == "hero_xp" and scores[0][0] >= 0.84
                and scores[0][0] - scores[1][0] >= 0.10
                and self._reference_score(image, self.hero_xp_core) >= 0.90):
            return "hero_xp"
        # Some genuine inventory/shop variants obscure the reference with
        # duration or quantity labels. The entire reference must still favor
        # the same family; the masked suffix/body must agree independently.
        full_score, kind = scores[0]
        if kind in self.speedup_core and full_score >= 0.84:
            other_score = max(score for score, name in scores if name not in self.speedup_core)
            if full_score - other_score >= 0.10:
                core = sorted(((self._reference_score(image, variants), name)
                               for name, variants in self.speedup_core.items()), reverse=True)
                if core[0][1] == kind and core[0][0] >= 0.875 and core[0][0] - core[1][0] >= 0.07:
                    if kind == "healing":
                        return kind if self._healing_cross_matches(image) else None
                    return self._speedup_safe(kind, image)
        if kind in self.teleport_core and full_score >= 0.84 and full_score - scores[1][0] >= 0.10:
            if self._reference_score(image, self.teleport_core[kind]) >= 0.90:
                return kind
        # Only unresolved items reach the commodity-body fallback. A close
        # match to a known resource/chest glyph is independent of quantity.
        if any(_ncc(image, glyph)[0] >= 0.90 for glyph in self.commodity_glyphs):
            return "commodity"
        return None

    def refresh(self, image: np.ndarray, evidence: dict[str, int] | None = None) -> tuple[str | None, int | None]:
        button = image[175:224, 382:529]
        hsv = cv2.cvtColor(button, cv2.COLOR_BGR2HSV)
        green = np.mean(
            (hsv[:, :, 0] >= 38)
            & (hsv[:, :, 0] <= 90)
            & (hsv[:, :, 1] >= 70)
            & (hsv[:, :, 2] >= 80)
        )
        orange = np.mean(
            (hsv[:, :, 0] >= 8)
            & (hsv[:, :, 0] <= 35)
            & (hsv[:, :, 1] >= 95)
            & (hsv[:, :, 2] >= 120)
        )
        if (
            green >= 0.45
            and max(
                _ncc(image[175:223, 379:532], template)[0] for template in self.free
            )
            >= 0.81
        ):
            return "free", 0
        score, (gem_x, gem_y) = _ncc(image[197:231, 385:SIZE[0]], self.refresh_gem)
        if orange < 0.43 or score < 0.85:
            return None, None
        # Locate the actual gem first. A larger price shifts left; a fixed
        # text crop could silently lose its leading digit and understate cost.
        text_start = 385 + gem_x + self.refresh_gem.shape[1] - 1
        if text_start >= SIZE[0] - 6:
            return None, None
        # The actual Windows refresh control can sit several pixels lower
        # than the mobile examples. Follow the detected gem vertically as
        # well as horizontally so the title and price never merge or clip.
        price_top = 197 + gem_y
        price_bottom = price_top + 21
        # The digits may extend past the old right edge (522). Read and
        # hash through the complete game edge, so a final digit cannot be
        # hidden immediately beyond the price strip.
        roi = cv2.cvtColor(image[price_top:price_bottom, text_start:SIZE[0]], cv2.COLOR_BGR2HSV)
        masks = [
            (roi[:, :, 2] > level) & (roi[:, :, 1] < 80) for level in (190, 210, 230)
        ]
        # Require enough blank space for a complete additional digit. A
        # number near the crop edge might otherwise be missing its final digit.
        if any(mask[:, -REFRESH_EDGE_MARGIN:].any() for mask in masks):
            return None, None
        # A digit clipped at either vertical edge cannot provide an exact
        # price. Keep the two-independent-threshold agreement rule.
        masks = [mask for mask in masks if not mask[0].any() and not mask[-1].any()]
        price = _number(masks, self.light, light=True)
        if price is not None and evidence is not None:
            evidence.update(price_start=text_start, price_top=price_top, price_bottom=price_bottom,
                            gem_x=385 + gem_x + self.refresh_gem.shape[1] // 2,
                            gem_y=197 + gem_y + self.refresh_gem.shape[0] // 2)
        return ("paid", price) if price is not None else (None, None)

    @staticmethod
    def _bands(image: np.ndarray) -> tuple[list[tuple[int, int, int, int]], bool]:
        blue, green, red = cv2.split(image)
        mask = (
            (red > 210)
            & (green > 195)
            & (blue > 180)
            & ((red.astype(int) - blue.astype(int)) < 55)
        ).astype(np.uint8)
        mask[:320] = 0
        mask[914:] = 0
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        bands = []
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            if (
                92 <= width <= 165
                and 22 <= height <= 45
                and 2.8 <= width / height <= 5.8
            ):
                center = x + width / 2
                if min(abs(center - expected) for expected in (98, 275, 452)) <= 25:
                    bands.append((x, y, width, height))
        bands.sort(key=lambda box: (round(box[1] / 10), box[0]))
        if not bands:
            return [], False
        rows = []
        for band in bands:
            if not rows or abs(band[1] - rows[-1][0][1]) > 8:
                rows.append([])
            rows[-1].append(band)
        complete = all(
            len(row) == 3
            and len(
                {
                    min(
                        range(3),
                        key=lambda idx: abs(box[0] + box[2] / 2 - (98, 275, 452)[idx]),
                    )
                    for box in row
                }
            )
            == 3
            for row in rows
        )
        first_y, first_h = rows[0][0][1], rows[0][0][3]
        complete &= abs(first_y - (325 + 158 * first_h / 36)) <= 21
        complete &= max(y + height for _, y, _, height in bands) < 908
        # Look for unexplained light card pixels, including a clipped extra
        # row without its price band. Wood background is much darker.
        unexplained = ((red > 185) & (green > 155) & (blue > 100)).astype(np.uint8)
        unexplained[:321] = 0
        unexplained[913:] = 0
        for x, y, width, height in bands:
            top = max(321, int(y - 175 * height / 36))
            bottom = min(913, y + height + 5)
            unexplained[top:bottom, max(0, x - 14) : min(550, x + width + 14)] = 0
        components, _ = cv2.findContours(
            unexplained, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        if any(cv2.contourArea(component) >= 90 for component in components):
            complete = False
        return bands, bool(complete)

    def scan(self, source: np.ndarray, origin: tuple[int, int] = (0, 32)) -> Board:
        if (
            source.ndim != 3
            or source.shape[2] != 3
            or source.shape[1] < 350
            or source.shape[0] < 620
            or abs(source.shape[1] / source.shape[0] - 550 / 978) > 0.03
        ):
            return Board("error", False, (), detail="invalid_crop")
        image = cv2.resize(
            source,
            SIZE,
            interpolation=cv2.INTER_AREA
            if source.shape[1] >= 550
            else cv2.INTER_LINEAR,
        )
        view_evidence = {"source_size": f"{source.shape[1]}x{source.shape[0]}"}
        if not self._view(image, view_evidence):
            return Board(
                "error",
                False,
                (),
                detail="merchant_view_unconfirmed",
                view_evidence=tuple(view_evidence.items()),
            )
        bands, complete = self._bands(image)
        if not bands:
            return Board(
                "error",
                False,
                (),
                detail="no_price_bands",
                view_evidence=tuple(view_evidence.items()),
            )

        def physical(x: int, y: int) -> tuple[int, int]:
            return min(
                source.shape[1] - 1,
                max(0, round((x + 0.5) * source.shape[1] / SIZE[0] - 0.5)),
            ), min(
                source.shape[0] - 1,
                max(0, round((y + 0.5) * source.shape[0] / SIZE[1] - 0.5)),
            )

        def sample(x: int, y: int) -> tuple[int, int, int]:
            px, py = physical(x, y)
            blue, green, red = map(int, source[py, px])
            return (origin[0] + px, origin[1] + py, red + green * 256 + blue * 65536)

        def region(x1: int, y1: int, x2: int, y2: int, step: int) -> tuple[int, ...]:
            left, top = physical(x1, y1)
            right, bottom = physical(x2 - 1, y2 - 1)
            # Hash the exact physical samples, in row-major order, with two
            # small moduli so the same calculation is safe in Clickermann.
            pixels = source[top : bottom + 1 : step, left : right + 1 : step].astype(
                np.int64
            )
            colors = pixels[:, :, 2] + pixels[:, :, 1] * 256 + pixels[:, :, 0] * 65536
            first = second = 0
            for color in colors.ravel():
                first = (first * 31 + int(color)) % 999983
                second = (second * 37 + int(color)) % 999979
            return (
                origin[0] + left,
                origin[1] + top,
                origin[0] + right,
                origin[1] + bottom,
                step,
                first,
                second,
            )

        header = sample(40, 105)
        offers = []
        for x, y, width, height in bands:
            center = x + width // 2
            scale_x, scale_y = width / 148, height / 36
            band = cv2.resize(
                image[y : y + height, x : x + width],
                (148, 36),
                interpolation=cv2.INTER_LINEAR,
            )
            currency, end, point = self.currency(band)
            x1, x2 = round(center - 43 * scale_x), round(center + 43 * scale_x)
            y1, y2 = round(y - 124 * scale_y), round(y - 38 * scale_y)
            left_x1, left_x2 = (
                round(center - 43 * scale_x),
                round(center + 42 * scale_x),
            )
            left_y1, left_y2 = round(y - 36 * scale_y), round(y - 7 * scale_y)
            if not (
                0 <= x1 < x2 <= 550
                and 321 <= y1 < y2 <= 914
                and 0 <= left_x1 < left_x2 <= 550
                and y2 <= left_y2 <= y
            ):
                complete = False
                continue
            icon = cv2.resize(
                image[y1:y2, x1:x2], (86, 86), interpolation=cv2.INTER_LINEAR
            )
            remaining = cv2.resize(
                image[left_y1:left_y2, left_x1:left_x2],
                (85, 29),
                interpolation=cv2.INTER_LINEAR,
            )
            availability = self.availability(remaining)
            # Currency is independent of the displayed item and amount.
            kind = self.item(icon) if currency == "gem" else self.resource_item(icon)
            if currency is None and kind is None:
                kind = self.item(icon)
            price = self.dark_price(band, end) if currency == "gem" else None
            display_price = str(price) if price is not None else ""
            price_lower = price
            if currency in RESOURCES:
                reading = self.resource_price(band, end)
                if reading is not None:
                    price, display_price = reading.upper, reading.text
                    price_lower = reading.lower
            px, py = physical(center, y + height // 2)
            guards = (
                header,
                sample(
                    x + round(point[0] * width / 148), y + round(point[1] * height / 36)
                ),
                sample(center, (y1 + y2) // 2),
            )
            offers.append(
                Offer(
                    origin[0] + px,
                    origin[1] + py,
                    currency,
                    kind,
                    price,
                    availability,
                    guards,
                    _visual_signature(icon, band),
                    (
                        region(x, y, x + width, y + height, 1),
                        region(left_x1, left_y1, left_x2, left_y2, 2),
                        region(x1, y1, x2, y2, 4),
                    ),
                    display_price=display_price,
                    price_lower=price_lower,
                    visual_samples=(_visual_samples(icon), _visual_samples(band)),
                )
            )
        refresh_evidence = {}
        refresh_kind, refresh_price = self.refresh(image, refresh_evidence)
        refresh_guard = sample(395, 191)
        refresh_regions = ()
        if refresh_kind == "paid":
            refresh_guard = sample(refresh_evidence["gem_x"], refresh_evidence["gem_y"])
            refresh_regions = (
                region(refresh_evidence["price_start"], refresh_evidence["price_top"], SIZE[0], refresh_evidence["price_bottom"], 2),
                # A new clipped trailing glyph must not slip between the
                # sampled rows/columns of the ordinary price region.
                region(SIZE[0] - REFRESH_EDGE_MARGIN, refresh_evidence["price_top"], SIZE[0], refresh_evidence["price_bottom"], 1),
            )
        return Board(
            "ok",
            complete and len(offers) == len(bands),
            tuple(offers),
            refresh_kind,
            refresh_price,
            (header, refresh_guard, sample(32, 940)),
            view_evidence=tuple(view_evidence.items()),
            balances=self.balances(image, view_evidence["tab_template"]),
            regions=refresh_regions,
        )


@dataclass(frozen=True)
class PurchaseHistory:
    previous_request: str = ""
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(CURRENCIES, 0))
    evidence: int = 0
    failed_slots: dict[str, tuple[tuple[int, int, str] | tuple[int, int, str, str], ...]] = field(
        default_factory=lambda: dict.fromkeys(CURRENCIES, ())
    )

    funds_rechecked: frozenset[str] = frozenset()
    refresh_snapshot: str = ""
    refresh_unchanged: bool = False
    probe_snapshot: str = ""
    probe_changed: bool = False

    @property
    def blocked(self) -> frozenset[str]:
        return frozenset(kind for kind, count in self.counts.items() if count >= FAILURE_LIMIT)


def _history_uint(value: str, maximum: int) -> int | None:
    if not re.fullmatch(r"[0-9]{1,12}", value):
        return None
    number = int(value)
    return number if number <= maximum else None


def _refresh_progress(board: Board, previous: configparser.ConfigParser,
                      attempts: dict[str, str], previous_request: str) -> tuple[str, bool]:
    saved = previous.get("history", "refresh_snapshot", fallback="")
    if attempts.get("refresh") == previous_request and previous["result"].get("action") in {
        "refresh_free", "refresh_paid"
    }:
        count = _history_uint(previous["result"].get("count", ""), 24)
        if count is not None and count > 0:
            cards = []
            for index in range(1, count + 1):
                old = previous[f"offer{index}"]
                cards.append([int(old["x"]), int(old["y"]), old["visual_signature"],
                              old.get("visual_evidence", "")])
            saved = json.dumps([previous["result"]["refresh_kind"],
                                int(previous["result"]["refresh_price"]), cards], separators=(",", ":"))
    if not saved or not board.complete:
        return saved, False
    kind, price, cards = json.loads(saved)
    if len(cards) != len(board.offers) or any(
        abs(x - offer.x) > 3 or abs(y - offer.y) > 3 or not _same_visual(offer, signature, evidence)
        for (x, y, signature, evidence), offer in zip(cards, board.offers)
    ):
        return "", False
    if board.refresh_kind is None or board.refresh_price is None:
        return saved, False
    if (kind, price) != (board.refresh_kind, board.refresh_price):
        return "", False
    return saved, True


def _probe_progress(board: Board, previous: configparser.ConfigParser,
                    attempts: dict[str, str], previous_request: str) -> tuple[str, bool]:
    saved = previous.get("history", "probe_snapshot", fallback="")
    if attempts.get("probe") == previous_request and previous["result"].get("action") == "probe":
        index = _history_uint(attempts.get("probe_card", ""), 24)
        if index and previous.has_section(f"offer{index}"):
            old = previous[f"offer{index}"]
            if old.get("decision") == "probe":
                saved = json.dumps([int(old["x"]), int(old["y"]), old["visual_signature"],
                                    old.get("visual_evidence", "")], separators=(",", ":"))
    if not saved or not board.complete:
        return saved, False
    x, y, signature, evidence = json.loads(saved)
    nearby = [offer for offer in board.offers if abs(offer.x - x) <= 3 and abs(offer.y - y) <= 3]
    if len(nearby) == 1 and not _same_visual(nearby[0], signature, evidence):
        return "", True
    return saved, False


def reconcile_purchases(
    board: Board,
    previous: configparser.ConfigParser,
    attempts: dict[str, str],
    previous_request: str,
    cap: int,
    hero_xp_cap: int | None = None,
) -> PurchaseHistory:
    """Count only actual attempted slots still unchanged on a fresh image."""
    count = _history_uint(previous["result"].get("count", ""), 24)
    if count is None:
        return PurchaseHistory(previous_request)
    counts = {
        kind: _history_uint(previous.get("history", kind, fallback=""), FAILURE_LIMIT)
        for kind in CURRENCIES
    }
    if any(value is None for value in counts.values()):
        return PurchaseHistory(previous_request)
    funds_rechecked = {
        currency for currency in CURRENCIES
        if previous.get("history", f"funds_rechecked_{currency}", fallback="0") == "1"
    }
    failed_slots = {}
    for currency in CURRENCIES:
        raw_slots = json.loads(previous.get("history", f"failed_{currency}", fallback="[]"))
        if not isinstance(raw_slots, list) or len(raw_slots) > FAILURE_LIMIT:
            return PurchaseHistory(previous_request)
        slots = []
        for entry in raw_slots:
            if (
                not isinstance(entry, list) or len(entry) not in (3, 4)
                or type(entry[0]) is not int or not 0 <= entry[0] < 1920
                or type(entry[1]) is not int or not 0 <= entry[1] < 1080
                or not isinstance(entry[2], str) or not re.fullmatch(r"[a-f0-9]{64}", entry[2])
                or (len(entry) == 4 and (not isinstance(entry[3], str) or not re.fullmatch(r"[a-f0-9]{128}:[a-f0-9]{128}", entry[3])))
            ):
                return PurchaseHistory(previous_request)
            slots.append(tuple(entry))
        failed_slots[currency] = slots

    def current_slot(x: int, y: int) -> Offer | None:
        nearby = [candidate for candidate in board.offers
                  if abs(candidate.x - x) <= 3 and abs(candidate.y - y) <= 3]
        if len(nearby) != 1:
            return None
        offer = nearby[0]
        if not re.fullmatch(r"[a-f0-9]{64}", offer.visual_signature):
            return None
        return offer

    def clear(currency: str) -> None:
        counts[currency] = 0
        failed_slots[currency] = []
        funds_rechecked.discard(currency)

    # Keep the actual failed slots while a currency is held, even when none
    # of its cards were clicked in the previous round. A newly visible offer
    # can release the hold without assuming any unattempted purchase failed.
    for currency, slots in failed_slots.items():
        for x, y, signature, *comparison in slots:
            offer = current_slot(x, y)
            if offer is not None and not _same_visual(offer, signature, comparison[0] if comparison else ""):
                clear(currency)
                break

    evidence = 0
    for index in range(1, count + 1):
        if attempts.get(f"offer{index}") != previous_request:
            continue
        old = previous[f"offer{index}"]
        if old.get("eligible") != "1" or old.get("currency") not in CURRENCIES:
            continue
        x = _history_uint(old.get("x", ""), 1920)
        y = _history_uint(old.get("y", ""), 1080)
        if x is None or y is None:
            continue
        offer = current_slot(x, y)
        signature = old.get("visual_signature", "")
        if offer is None or not re.fullmatch(r"[a-f0-9]{64}", signature):
            continue
        currency = old["currency"]
        same_visual = _same_visual(offer, signature, old.get("visual_evidence", ""))
        if (
            # If the actual tile remains visually unchanged, inconsistent OCR
            # of its amount or currency is not evidence of a purchase/refill.
            same_visual
            and offer.availability in {old.get("availability"), "unknown"}
        ):
            counts[currency] = min(FAILURE_LIMIT, counts[currency] + 1)
            failed = (offer.x, offer.y, offer.visual_signature)
            if offer.visual_samples:
                failed += (_visual_evidence(offer),)
            if failed not in failed_slots[currency]:
                failed_slots[currency] = (failed_slots[currency] + [failed])[-FAILURE_LIMIT:]
        elif not same_visual or offer.availability == "soldout":
            clear(currency)
        else:
            continue
        evidence += 1
    # A new reliable balance can release a currency that was previously
    # uncertain or too low. Re-reading the same sufficient balance cannot
    # repeatedly revive a purchase that still fails.
    balances = dict(board.balances)
    for currency, failures in counts.items():
        if failures == 0 or currency in funds_rechecked:
            continue
        prior_lower = _history_uint(previous.get(f"balance_{currency}", "lower", fallback=""), MAX_MONEY)
        reading = balances.get(currency)
        if reading is not None and any(
            offer.currency == currency
            and offer_action(offer, cap, hero_xp_cap) == "buy"
            and offer.price is not None
            and reading.lower >= offer.price
            and (prior_lower is None or prior_lower < offer.price)
            for offer in board.offers
        ):
            # Permit one new attempt series when funds become readable or
            # sufficient. Keep the failed slot evidence so OCR fluctuations
            # alone cannot repeatedly reopen the same unchanged offers.
            counts[currency] = 0
            funds_rechecked.add(currency)
    refresh_snapshot, refresh_unchanged = _refresh_progress(board, previous, attempts, previous_request)
    probe_snapshot, probe_changed = _probe_progress(board, previous, attempts, previous_request)
    return PurchaseHistory(previous_request, counts, evidence,
                           {kind: tuple(slots) for kind, slots in failed_slots.items()},
                           frozenset(funds_rechecked), refresh_snapshot, refresh_unchanged,
                           probe_snapshot, probe_changed)


def _merchant_context(context: tuple[int, ...]) -> tuple[int, int, int, int, int]:
    if len(context) == 4:
        account, slot, shift, cap = context
        return account, slot, shift, cap, cap
    if len(context) == 5:
        account, slot, shift, cap, hero_xp_cap = context
        return account, slot, shift, cap, hero_xp_cap
    raise ValueError("Invalid merchant context length")


def purchase_history(
    request_id: str, context: tuple[int, ...], cycle: int,
    crop: tuple[int, int, int, int], refresh_cap: int, board: Board,
) -> PurchaseHistory:
    account, slot, shift, cap, hero_xp_cap = _merchant_context(context)
    base = ""
    try:
        journal = configparser.ConfigParser(interpolation=None)
        journal.read(ROOT / HISTORY_FILE, encoding="utf-8-sig")
        attempts = dict(journal[f"attempt_account{account}"])
        if attempts.get("current") != request_id:
            return PurchaseHistory()
        base = attempts.get("base", "")
        if not base or not re.fullmatch(r"[0-9_]{1,78}_" + str(account), base) or base == request_id:
            return PurchaseHistory(base)
        previous = configparser.ConfigParser(interpolation=None)
        previous.read(ROOT / f"merchant_scan_{base}.ini", encoding="utf-8-sig")
        expected = {
            "request_id": base, "account": str(account), "slot": str(slot),
            "shift": str(shift), "cycle": str(cycle), "crop": ",".join(map(str, crop)),
            "speedup_max": str(cap), "hero_xp_max": str(hero_xp_cap), "refresh_max": str(refresh_cap), "status": "ok",
        }
        if board.status != "ok" or any(previous["result"].get(k) != v for k, v in expected.items()):
            return PurchaseHistory(base)
        return reconcile_purchases(board, previous, attempts, base, cap, hero_xp_cap)
    except (OSError, KeyError, UnicodeError, configparser.Error, ValueError):
        return PurchaseHistory(base)


def _atomic_result(
    request_id: str,
    context: tuple[int, ...],
    cycle: int,
    crop: tuple[int, int, int, int],
    refresh_cap: int,
    board: Board,
    plan: Plan,
    history: PurchaseHistory | None = None,
    recognition: dict[str, str] | None = None,
) -> None:
    history = history or PurchaseHistory()
    account, slot, shift, cap, hero_xp_cap = _merchant_context(context)
    response = configparser.ConfigParser()
    response["result"] = {
        "request_id": request_id,
        "account": str(account),
        "slot": str(slot),
        "shift": str(shift),
        "cycle": str(cycle),
        "crop": ",".join(map(str, crop)),
        "speedup_max": str(cap),
        "hero_xp_max": str(hero_xp_cap),
        "refresh_max": str(refresh_cap),
        "status": board.status,
        "complete": str(int(board.complete)),
        "count": str(len(board.offers)),
        "eligible_count": str(plan.eligible_count),
        "action": plan.action,
        "detail": board.detail or plan.reason,
        "fingerprint": board.fingerprint,
        "refresh_kind": board.refresh_kind or "unknown",
        "refresh_price": str(board.refresh_price)
        if board.refresh_price is not None
        else "",
    }

    response["result"].update(recognition or {})

    def write_guards(prefix, guards, regions):
        for index, (x, y, color) in enumerate(guards, 1):
            response[f"{prefix}guard{index}"] = {
                "x": str(x),
                "y": str(y),
                "color": str(color),
            }
        for index, region in enumerate(regions, 1):
            response[f"{prefix}region{index}"] = dict(
                zip(
                    ("left", "top", "right", "bottom", "step", "hash1", "hash2"),
                    map(str, region),
                )
            )

    response["history"] = {
        "previous_request": history.previous_request,
        "evidence": str(history.evidence),
        "refresh_snapshot": history.refresh_snapshot,
        "refresh_unchanged": str(int(history.refresh_unchanged)),
        "probe_snapshot": history.probe_snapshot,
        "probe_changed": str(int(history.probe_changed)),
        **{kind: str(history.counts[kind]) for kind in CURRENCIES},
        **{f"failed_{kind}": json.dumps(history.failed_slots[kind], separators=(",", ":"))
           for kind in CURRENCIES},
        **{f"funds_rechecked_{kind}": str(int(kind in history.funds_rechecked))
           for kind in CURRENCIES},
    }
    if board.view_evidence:
        response["view"] = dict(board.view_evidence)

    # Every eligible tile carries only its own live validation evidence.
    # Only the paid refresh price region is retained for the board decision.
    remaining = dict(plan.remaining)
    remaining_upper = dict(plan.remaining_upper)
    for currency, reading in board.balances:
        lower = reading.lower if reading else None
        hi, lo = divmod(lower, 1_000_000_000) if lower is not None else (None, None)
        upper = reading.upper if reading else None
        upper_hi, upper_lo = (
            divmod(upper, 1_000_000_000) if upper is not None else (None, None)
        )
        response[f"balance_{currency}"] = {
            "text": reading.text if reading else "",
            "lower": str(lower) if lower is not None else "",
            "high": str(hi) if hi is not None else "",
            "low": str(lo) if lo is not None else "",
            "upper": str(upper) if upper is not None else "",
            "upper_high": str(upper_hi) if upper_hi is not None else "",
            "upper_low": str(upper_lo) if upper_lo is not None else "",
            "remaining_upper": str(remaining_upper[currency])
            if remaining_upper.get(currency) is not None
            else "",
            "remaining": str(remaining[currency])
            if remaining.get(currency) is not None
            else "",
        }
    rows = {}
    row = 0
    row_y = None
    for offer in sorted(board.offers, key=lambda item: (item.y, item.x)):
        if row_y is None or offer.y - row_y > max(8, crop[3] * 0.025):
            row += 1
            row_y = offer.y
        rows[(offer.x, offer.y)] = row
    for index, offer in enumerate(board.offers, 1):
        eligible = offer in plan.offers
        hi, lo = (
            divmod(offer.price, 1_000_000_000)
            if offer.price is not None
            else (None, None)
        )
        section = f"offer{index}"
        cost_lower = offer.price if offer.price_lower is None else offer.price_lower
        lower_hi, lower_lo = (
            divmod(cost_lower, 1_000_000_000)
            if cost_lower is not None
            else (None, None)
        )
        response[section] = {
            "x": str(offer.x),
            "y": str(offer.y),
            "row": str(rows[(offer.x, offer.y)]),
            "column": str(max(1, min(3, (offer.x - crop[0]) * 3 // crop[2] + 1))),
            "unread_reason": unread_reason(offer, cap, hero_xp_cap),
            "currency": offer.currency or "unknown",
            "kind": offer.kind or "unknown",
            "price": str(offer.price) if offer.price is not None else "",
            "availability": offer.availability,
            "visual_signature": offer.visual_signature,
            "visual_evidence": _visual_evidence(offer),
            "display_price": offer.display_price,
            "price_high": str(hi) if hi is not None else "",
            "price_low": str(lo) if lo is not None else "",
            "price_lower_high": str(lower_hi) if lower_hi is not None else "",
            "price_lower_low": str(lower_lo) if lower_lo is not None else "",
            "decision": plan.decisions[index - 1]
            if len(plan.decisions) >= index
            else "unknown",
            "eligible": str(int(eligible)),
            "region_count": str(len(offer.regions)) if eligible else "0",
        }
        if eligible:
            write_guards(section + "_", offer.guard, offer.regions)
        elif plan.action == "probe" and plan.decisions[index - 1] == "probe":
            write_guards(section + "_", offer.guard, ())
    response["result"]["region_count"] = str(len(board.regions))
    write_guards("", board.guard, board.regions)
    write_response(f"merchant_scan_{request_id}.ini", response)


def board_recognition_issue(board: Board, plan: Plan, cap: int, hero_cap: int) -> str:
    if board.status == "error":
        return "merchant_view_unconfirmed" if board.detail == "merchant_view_unconfirmed" else "merchant_scan_failed"
    if plan.action == "probe":
        return "unread_currency"
    if plan.action != "hold":
        return ""
    if plan.reason in {"unknown_refresh", "unknown_refresh_balance", "unknown_refresh_affordability"}:
        return plan.reason
    if not board.complete:
        return "merchant_board_unconfirmed"
    if any(decision == "unknown" and unread_reason(offer, cap, hero_cap)
           for offer, decision in zip(board.offers, plan.decisions)):
        return "unread_offer"
    return ""


def batch_scan(
    request_id: str,
    cycle: int,
    x: int,
    y: int,
    width: int,
    height: int,
    refresh_cap: int,
    contexts: list[tuple[int, ...]],
    *,
    debug: bool = False,
) -> None:
    if not re.fullmatch(r"[0-9_]{1,78}", request_id) or not 1 <= len(contexts) <= 3:
        raise ValueError("Invalid batch identity")
    if (
        not 0 <= refresh_cap <= MAX_AMOUNT
        or cycle <= 0
        or not (350 <= width <= 600 and 620 <= height <= 1080)
    ):
        raise ValueError("Invalid batch config")
    contexts = [_merchant_context(context) for context in contexts]
    accounts = [a for a, _, _, _, _ in contexts]
    slots = [s for _, s, _, _, _ in contexts if s]
    shifts = [s for _, _, s, _, _ in contexts]
    if (
        len(set(accounts)) != len(accounts)
        or len(set(slots)) != len(slots)
        or len(set(shifts)) != len(shifts)
        or len({(account - 1) // 3 for account in accounts}) != 1
    ):
        raise ValueError("Duplicate or mixed merchant batch context")
    for account, slot, shift, cap, hero_xp_cap in contexts:
        if not (
            1 <= account <= 6
            and 0 <= slot <= 6
            and (account <= 3 or slot > 0)
            and shift == (account - 1) % 3 * 600
            and 0 <= cap <= MAX_AMOUNT
            and 0 <= hero_xp_cap <= MAX_AMOUNT
        ):
            raise ValueError("Invalid merchant context")
    snapshot = detector = None
    try:
        snapshot = capture_desktop()
        detector = Detector()
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        ImportError,
        cv2.error,
    ) as exc:
        error = type(exc).__name__
    jobs = []
    debug_crops = []
    for context in contexts:
        account, slot, shift, cap, hero_xp_cap = context
        crop = (x + shift, y, width, height)
        full_id = f"{request_id}_{account}"
        source = None
        try:
            if snapshot is not None:
                source = crop_game(*snapshot, *crop)
            if source is None or detector is None:
                board = Board("error", False, (), detail=f"capture_or_template_{error}")
            else:
                board = detector.scan(source, origin=(crop[0], crop[1]))
            history = purchase_history(full_id, context, cycle, crop, refresh_cap, board)
            plan = plan_board(board, cap, refresh_cap, hero_xp_cap=hero_xp_cap, blocked=history.blocked)
            fields, job = prepare_evidence("merchant", full_id, account, slot, shift, crop,
                                           source, board_recognition_issue(board, plan, cap, hero_xp_cap), cycle=cycle)
            _atomic_result(
                full_id,
                context,
                cycle,
                crop,
                refresh_cap,
                board,
                plan,
                history,
                recognition=fields,
            )
            if job is not None:
                jobs.append(job)
            if debug and source is not None:
                debug_crops.append((account, source))
        except (OSError, RuntimeError, ValueError, TypeError, cv2.error) as exc:
            try:
                board = Board("error", False, (), detail=type(exc).__name__)
                fields, job = prepare_evidence("merchant", full_id, account, slot, shift, crop,
                                               source, "merchant_scan_failed", cycle=cycle)
                _atomic_result(full_id, context, cycle, crop, refresh_cap, board, Plan("hold"), recognition=fields)
                if job is not None:
                    jobs.append(job)
            except OSError:
                pass
    # All account responses for the shared snapshot are available before any
    # error evidence or optional diagnostic encoding can delay a sibling.
    for job in jobs:
        write_evidence(ROOT, job)
    for account, source in debug_crops:
        try:
            cv2.imwrite(str(ROOT / f"merchant_debug_account{account}.png"), source)
        except (OSError, cv2.error):
            pass
    # Keep only recent response files; late responses never match a new request.
    now = time.time()
    recent = []
    for pattern in ("merchant_scan_*.ini", "merchant_scan_*.tmp"):
        for path in ROOT.glob(pattern):
            try:
                modified = path.stat().st_mtime
                if now - modified > 24 * 3600:
                    path.unlink()
                elif pattern.endswith(".ini"):
                    recent.append((modified, path))
            except OSError:
                pass
    for _, path in sorted(recent, reverse=True)[240:]:
        if not path.name.startswith(f"merchant_scan_{request_id}_"):
            try:
                path.unlink()
            except OSError:
                pass


@dataclass(frozen=True)
class PopupCheck:
    approved: bool
    detail: str
    funds: str = "unknown"
    guards: tuple[tuple[int, int, int], ...] = ()
    regions: tuple[tuple[int, ...], ...] = ()
    balance: int | None = None
    kind: str | None = None
    price: int | None = None


def _popup_atlas(detector: Detector, prefix: str) -> dict[str, np.ndarray]:
    result = dict(detector.balance_atlas)
    with np.load(TEMPLATE_DIR / "popup_digits.npz", allow_pickle=False) as atlas:
        for name in atlas.files:
            if name.startswith(prefix + "_"):
                digit = name.removeprefix(prefix + "_")
                result[digit] = np.concatenate((result[digit], _expanded(atlas[name])))
    return result


def _popup_amount(crop: np.ndarray, atlas: dict[str, np.ndarray], levels: tuple[int, ...]):
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    masks = [(hsv[:, :, 2] > level) & (hsv[:, :, 1] < 80) for level in levels]
    return _money_number(masks, atlas, light=True, compact=False)


def _popup_normalized(source: np.ndarray) -> np.ndarray:
    if (source.ndim != 3 or source.shape[2] != 3 or not 350 <= source.shape[1] <= 600
            or not 620 <= source.shape[0] <= 1080 or abs(source.shape[1] / source.shape[0] - 550 / 978) > 0.03):
        raise ValueError("Invalid popup crop")
    return cv2.resize(source, SIZE, interpolation=cv2.INTER_AREA if source.shape[1] >= 550 else cv2.INTER_LINEAR)


def verify_buy_popup(source: np.ndarray, expected_kind: str, expected_price: int,
                     origin: tuple[int, int] = (0, 32), *, speedup_cap: int = MAX_AMOUNT,
                     hero_xp_cap: int | None = None, detector: Detector | None = None, shift: int | None = None) -> PopupCheck:
    """Verify the actual Buy form after probing an unresolved currency."""
    if hero_xp_cap is None:
        hero_xp_cap = speedup_cap
    if not all(type(cap) is int and 0 <= cap <= MAX_AMOUNT for cap in (expected_price, speedup_cap, hero_xp_cap)):
        return PopupCheck(False, "invalid_context")
    try:
        image = _popup_normalized(source)
    except ValueError:
        return PopupCheck(False, "invalid_context")
    shift = origin[0] if shift is None else shift
    title = _read(TEMPLATE_DIR / "popup_buy_en.png")
    score, (x, y) = _ncc(image[301:363, 238:329], title)
    dx, dy = x + 238 - 250, y + 301 - 313
    if score < 0.90 or abs(dx) > 9 or abs(dy) > 9:
        return PopupCheck(False, "buy_title_unconfirmed")

    def crop(x1: int, y1: int, x2: int, y2: int):
        return image[y1 + dy:y2 + dy, x1 + dx:x2 + dx]

    slider = _read(TEMPLATE_DIR / "popup_slider.png")
    slider_score, _ = _ncc(crop(53, 514, 517, 579), slider)
    if slider_score < 0.88:
        return PopupCheck(False, "quantity_controls_unconfirmed")
    detector = detector or Detector()
    quantity = _popup_amount(crop(361, 535, 446, 560), _popup_atlas(detector, "quantity"), (205, 210, 215, 220, 225, 230, 235, 240))
    if quantity is None or quantity.lower != quantity.upper:
        return PopupCheck(False, "quantity_unconfirmed")
    if quantity.lower != 1:
        return PopupCheck(False, "quantity_mismatch")
    item = cv2.resize(crop(49, 378, 141, 472), (86, 86), interpolation=cv2.INTER_LINEAR)
    actual_kind = detector.item(item)
    excluded = actual_kind in SKIP | {"teleport_random"}
    if actual_kind not in GEM_ALLOWED and not excluded:
        return PopupCheck(False, "item_unconfirmed")
    if expected_kind != "unknown" and actual_kind != expected_kind:
        return PopupCheck(False, "item_mismatch")

    button = crop(174, 620, 394, 676)
    hsv = cv2.cvtColor(button, cv2.COLOR_BGR2HSV)
    gold = (hsv[:, :, 0] >= 12) & (hsv[:, :, 0] <= 35) & (hsv[:, :, 1] > 100) & (hsv[:, :, 2] >= 180)
    if np.mean(gold[12:42, 15:50]) < 0.80 or np.mean(gold[12:42, -50:-15]) < 0.80:
        return PopupCheck(False, "gold_button_unconfirmed")
    # The existing physical click must be inside the recognized control.
    click_x = (288 + shift - origin[0]) * SIZE[0] / source.shape[1]
    click_y = (666 - origin[1]) * SIZE[1] / source.shape[0]
    if not 174 + dx + 8 <= click_x < 394 + dx - 8 or not 620 + dy + 8 <= click_y < 676 + dy - 8:
        return PopupCheck(False, "button_outside_click")
    gem = _read(TEMPLATE_DIR / "popup_gem.png")
    gem_score, (gem_x, gem_y) = _ncc(button, gem)
    if gem_score < 0.88 or not 6 <= gem_y <= 16 or gem_x + gem.shape[1] >= button.shape[1] - 15:
        return PopupCheck(False, "gem_button_unconfirmed")
    if excluded:
        return PopupCheck(False, "excluded_gem_item", kind=actual_kind)
    if actual_kind == "hero_xp" and hero_xp_cap == 0:
        return PopupCheck(False, "hero_xp_over_cap", kind=actual_kind)
    price_left = 174 + gem_x + gem.shape[1] + 1
    price_crop = crop(price_left, 630, 388, 665)
    price = _popup_amount(price_crop, _popup_atlas(detector, "price"), (180, 200, 205, 210, 220))
    if price is None or price.lower != price.upper or not 0 < price.lower <= MAX_AMOUNT:
        return PopupCheck(False, "price_unconfirmed")
    actual_price = price.lower
    if expected_price and actual_price != expected_price:
        return PopupCheck(False, "price_mismatch")
    if actual_kind in SPEEDUPS and actual_price > speedup_cap:
        return PopupCheck(False, "speedup_over_cap")
    if actual_kind == "hero_xp" and actual_price > hero_xp_cap:
        return PopupCheck(False, "hero_xp_over_cap")

    # Try the current, visible gem balance again. The popup's own icon and
    # glyph samples are used only on this rare confirmation path.
    balance_icon = _read(TEMPLATE_DIR / "popup_balance_gem.png")
    balance_score, (balance_x, _) = _ncc(image[:48, 250:545], balance_icon)
    balance = None
    if balance_score >= 0.88:
        end = 250 + balance_x + balance_icon.shape[1]
        if end < 525:
            reading = _popup_amount(image[8:38, max(0, end - 3):532], _popup_atlas(detector, "balance"), (180, 200, 205, 210, 220))
            if reading and reading.lower == reading.upper:
                balance = reading.lower
                if balance < actual_price:
                    return PopupCheck(False, "insufficient_gem_balance", balance=balance)
    funds = "sufficient" if balance is not None else "unknown"

    def physical(x: int, y: int) -> tuple[int, int]:
        return min(source.shape[1] - 1, max(0, round((x + 0.5) * source.shape[1] / SIZE[0] - 0.5))), min(source.shape[0] - 1, max(0, round((y + 0.5) * source.shape[0] / SIZE[1] - 0.5)))

    def physical_color(x: int, y: int) -> int:
        blue, green, red = map(int, source[y, x])
        return red + 256 * green + 65536 * blue

    def sample(x: int, y: int) -> tuple[int, int, int]:
        px, py = physical(x, y)
        return origin[0] + px, origin[1] + py, physical_color(px, py)

    def region(left: int, top: int, right: int, bottom: int, step: int):
        left, top = physical(left, top)
        right, bottom = physical(right, bottom)
        first = second = 0
        for y in range(top, bottom + 1, step):
            for x in range(left, right + 1, step):
                color = physical_color(x, y)
                first = (first * 31 + color) % 999983
                second = (second * 37 + color) % 999979
        return origin[0] + left, origin[1] + top, origin[0] + right, origin[1] + bottom, step, first, second

    # Revalidate the same visual evidence just before the click. Only the
    # rare popup path samples these regions, never ordinary card purchases.
    guards = (sample(283 + dx, 330 + dy), sample(94 + dx, 423 + dy),
              sample(174 + gem_x + gem.shape[1] // 2 + dx, 640 + dy))
    # Match the entire displayed price plus gem and selected quantity. A
    # changed digit or inserted additional digit cannot reuse the old plan.
    hsv_price = cv2.cvtColor(price_crop, cv2.COLOR_BGR2HSV)
    price_spans = _spans((hsv_price[:, :, 2] > 180) & (hsv_price[:, :, 1] < 80))
    first_x, _, _ = price_spans[0]
    last_x, _, last_glyph = price_spans[-1]
    price_guard_left = max(price_left, price_left + first_x - 3)
    price_right = min(387, price_left + last_x + last_glyph.shape[1] + 14)
    regions = (region(price_guard_left + dx, 630 + dy, price_right + dx, 664 + dy, 2),
               region(377 + dx, 535 + dy, 432 + dx, 559 + dy, 4))
    return PopupCheck(True, "buy_verified", funds, guards, regions, balance, actual_kind, actual_price)


def popup_scan_main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("request_id")
    parser.add_argument("board_id")
    for name in ("account", "slot", "shift", "cycle", "x", "y", "width", "height", "card", "price", "speedup_cap"):
        parser.add_argument(name, type=int)
    parser.add_argument("kind")
    parser.add_argument("--hero-xp-cap", type=int)
    args = parser.parse_args(argv)
    hero_xp_cap = args.speedup_cap if args.hero_xp_cap is None else args.hero_xp_cap
    if not re.fullmatch(r"\d+_\d+_\d+_\d+_\d+", args.request_id) or not re.fullmatch(r"\d+(?:_\d+)+", args.board_id):
        parser.error("Invalid popup request ID")
    if not (1 <= args.account <= 6 and 0 <= args.slot <= 6 and (args.account <= 3 or args.slot > 0)
            and args.shift == (args.account - 1) % 3 * 600
            and 350 <= args.width <= 600 and 620 <= args.height <= 1080
            and args.shift <= args.x and args.x + args.width <= args.shift + 600
            and 0 <= args.y and args.y + args.height <= 1080 and args.cycle > 0
            and 1 <= args.card <= 24
            and args.price == 0 and 0 <= args.speedup_cap <= MAX_AMOUNT and 0 <= hero_xp_cap <= MAX_AMOUNT
            and args.kind in GEM_ALLOWED | SKIP | {"unknown"}):
        parser.error("Invalid popup request geometry or identity")
    image = None
    popup_error = False
    try:
        image = crop_game(*capture_desktop(), args.x, args.y, args.width, args.height)
        detector = Detector()
        if detector._view(_popup_normalized(image)):
            checked = PopupCheck(False, "shop_after_probe")
        else:
            checked = verify_buy_popup(image, args.kind, args.price, (args.x, args.y), speedup_cap=args.speedup_cap, hero_xp_cap=hero_xp_cap, detector=detector, shift=args.shift)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, cv2.error) as error:
        checked = PopupCheck(False, type(error).__name__)
        popup_error = True
    result = configparser.ConfigParser()
    result["result"] = {"status": "verified" if checked.approved else ("shop" if checked.detail == "shop_after_probe" else "hold"), "request_id": args.request_id,
                        "board_id": args.board_id, "account": str(args.account), "slot": str(args.slot),
                        "shift": str(args.shift), "cycle": str(args.cycle), "card": str(args.card),
                        "requested_kind": args.kind, "requested_price": str(args.price), "speedup_cap": str(args.speedup_cap), "hero_xp_cap": str(hero_xp_cap),
                        "kind": checked.kind or "unknown", "price": str(checked.price) if checked.price is not None else "", "crop_rect": f"{args.x},{args.y},{args.width},{args.height}",
                        "funds": checked.funds, "balance": "" if checked.balance is None else str(checked.balance),
                        "region_count": str(len(checked.regions)), "quantity": "1" if checked.approved else "",
                        "detail": checked.detail}
    unread_popup = {"buy_title_unconfirmed", "quantity_controls_unconfirmed", "quantity_unconfirmed",
                    "item_unconfirmed", "gold_button_unconfirmed", "gem_button_unconfirmed", "price_unconfirmed"}
    issue = "merchant_popup_failed" if popup_error else (checked.detail if checked.detail in unread_popup else "")
    fields, job = prepare_evidence("popup", args.request_id, args.account, args.slot, args.shift,
                                   (args.x, args.y, args.width, args.height), image, issue, cycle=args.cycle)
    result["result"].update(fields)
    for index, (x, y, color) in enumerate(checked.guards, 1):
        result[f"guard{index}"] = {"x": str(x), "y": str(y), "color": str(color)}
    for index, values in enumerate(checked.regions, 1):
        result[f"region{index}"] = dict(zip(("left", "top", "right", "bottom", "step", "hash1", "hash2"), map(str, values)))
    write_response(f"merchant_popup_{args.request_id}.ini", result)
    if job is not None:
        write_evidence(ROOT, job)
    recent = []
    for path in ROOT.glob("merchant_popup_*.ini"):
        try:
            modified = path.stat().st_mtime
            if time.time() - modified > 86400:
                path.unlink()
            else:
                recent.append((modified, path))
        except OSError:
            pass
    for _, path in sorted(recent, reverse=True)[60:]:
        try:
            path.unlink()
        except OSError:
            pass


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "popup":
        popup_scan_main(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request_id")
    for name in ("cycle", "x", "y", "width", "height", "refresh_cap"):
        parser.add_argument(name, type=int)
    parser.add_argument("accounts", nargs="+", type=int)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    if len(args.accounts) in (5, 10, 15):
        context_size = 5
    elif len(args.accounts) in (4, 8, 12):
        context_size = 4  # legacy callers inherit their speedup cap
    else:
        parser.error("Expected one to three account, slot, shift, speedup cap, Hero XP cap groups")
    contexts = [tuple(args.accounts[i:i + context_size]) for i in range(0, len(args.accounts), context_size)]
    batch_scan(
        args.request_id,
        args.cycle,
        args.x,
        args.y,
        args.width,
        args.height,
        args.refresh_cap,
        contexts,
        debug=args.debug,
    )


if __name__ == "__main__":
    main()
