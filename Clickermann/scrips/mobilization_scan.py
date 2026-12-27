"""Offline icon crop classifier for Alliance Mobilization. No screen capture or UI actions."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import cv2
import numpy as np

# The bot's stdlib-only catalog/policy is shared with the Windows helper.
BOT_DIRECTORY = Path(__file__).resolve().parents[2] / "DiscordTranslatorBot"
sys.path.insert(0, str(BOT_DIRECTORY))
from translator_bot.mobilization_catalog import CATEGORIES, possible_missions

TEMPLATE_DIR = Path(__file__).with_name("mobilization_templates")
SIZE = (72, 54)
MIN_SCORE = 0.90
MIN_MARGIN = 0.16


@dataclass(frozen=True)
class Classification:
    category: str | None
    score: float
    margin: float
    reason: str
    candidate_ids: tuple[str, ...] = ()


def read_image(path: Path) -> np.ndarray | None:
    return cv2.imdecode(
        np.frombuffer(path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR
    )


def load_templates(directory: Path = TEMPLATE_DIR) -> dict[str, np.ndarray]:
    templates = {}
    for category in CATEGORIES:
        image = read_image(directory / f"{category}.png")
        if (
            image is None
            or image.shape != (SIZE[1], SIZE[0], 3)
            or np.std(image, axis=(0, 1)).max() < 8
        ):
            raise ValueError(f"Missing or invalid template: {category}")
        # The central glyph is compared at small offsets within the supplied crop.
        templates[category] = image[6:-6, 6:-6]
    return templates


def classify_crop(
    image: np.ndarray,
    templates: dict[str, np.ndarray],
    *,
    points: int | None = None,
    multiplier: int | None = None,
) -> Classification:
    if (
        not isinstance(image, np.ndarray)
        or image.ndim != 3
        or image.shape[2] != 3
        or image.dtype != np.uint8
        or image.shape[0] < 27
        or image.shape[1] < 36
        or abs(image.shape[1] / image.shape[0] - 4 / 3) > 0.12
    ):
        return Classification(None, 0.0, 0.0, "invalid_crop")
    if set(templates) != set(CATEGORIES):
        return Classification(None, 0.0, 0.0, "templates_unavailable")
    normalized = cv2.resize(image, SIZE, interpolation=cv2.INTER_AREA)
    scores = sorted(
        (
            (
                float(
                    cv2.matchTemplate(normalized, template, cv2.TM_CCOEFF_NORMED).max()
                ),
                category,
            )
            for category, template in templates.items()
        ),
        reverse=True,
    )
    score, category = scores[0]
    margin = score - scores[1][0]
    if not np.isfinite(score) or not np.isfinite(margin):
        return Classification(None, 0.0, 0.0, "uncertain_icon")
    if score < MIN_SCORE or margin < MIN_MARGIN:
        return Classification(None, round(score, 4), round(margin, 4), "uncertain_icon")
    candidates = (
        possible_missions(category, points, multiplier)
        if points is not None and multiplier is not None
        else ()
    )
    return Classification(
        category, round(score, 4), round(margin, 4), "family_only", candidates
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "image", type=Path, help="Local icon crop (or source image with --crop)"
    )
    parser.add_argument(
        "--crop", type=int, nargs=4, metavar=("X", "Y", "WIDTH", "HEIGHT")
    )
    parser.add_argument(
        "--points", type=int, help="Manually read points for possible IDs only"
    )
    parser.add_argument("--multiplier", type=int, choices=(100, 120, 200))
    args = parser.parse_args()
    if (args.points is None) != (args.multiplier is None) or (
        args.points is not None and args.points <= 0
    ):
        parser.error("positive --points and --multiplier must be supplied together")
    try:
        image = read_image(args.image)
        if image is None:
            raise ValueError("image could not be read")
        if args.crop is not None:
            x, y, width, height = args.crop
            if (
                x < 0
                or y < 0
                or width <= 0
                or height <= 0
                or x + width > image.shape[1]
                or y + height > image.shape[0]
            ):
                raise ValueError("crop is outside image")
            image = image[y : y + height, x : x + width]
        result = classify_crop(
            image, load_templates(), points=args.points, multiplier=args.multiplier
        )
    except (OSError, ValueError, cv2.error):
        print(
            json.dumps(
                asdict(Classification(None, 0.0, 0.0, "input_or_template_error"))
            )
        )
        return 2
    print(json.dumps(asdict(result)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
