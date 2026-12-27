"""Read-only approximate Mobilization board geometry in native screen coordinates."""

from __future__ import annotations

import argparse
import configparser
import json
from pathlib import Path

DEFAULT_HAS_MASTER_SKILL = (True, True, False, True, True, True)


def board_geometry(account: int, config_path: Path | None = None) -> dict:
    """Return reference geometry only; no screenshot, recognition or UI action."""
    if type(account) is not int or not 1 <= account <= 6:
        raise ValueError("Invalid logical account")
    has_master_skill = DEFAULT_HAS_MASTER_SKILL[account - 1]
    if config_path is not None:
        config = configparser.ConfigParser(interpolation=None)
        with config_path.open(encoding="utf-8-sig") as file:
            config.read_file(file)
        if config.defaults():
            raise ValueError("Unexpected INI defaults")
        value = config.get(
            "mobilization",
            f"account{account}_has_master_skill",
            fallback=str(int(has_master_skill)),
        )
        if value not in ("0", "1"):
            raise ValueError("Master Skill flag must be 0 or 1")
        has_master_skill = value == "1"

    shift = (account - 1) % 3 * 600
    board_y = 0 if has_master_skill else -42

    def point(x: int, y: int) -> list[int]:
        return [x + shift, y]

    def rect(left: int, top: int, right: int, bottom: int) -> list[int]:
        return [left + shift, top, right + shift, bottom]

    # Active right and cooling left were measured without the Master Skill row.
    # The opposite card and Master Skill variants are geometric estimates.
    state_y = 42 + board_y
    exclusive = []
    for index, (left, right, center, refresh) in enumerate(
        ((47, 273, 160, 257), (298, 525, 412, 509)), 1
    ):
        active_x = -251 if index == 1 else 0
        cooling_x = 0 if index == 1 else 251
        exclusive.append(
            {
                "index": index,
                "rect": rect(left, 552 + board_y, right, 735 + board_y),
                "center": point(center, 644 + board_y),
                "available_refresh_badge_center": point(refresh, 562 + board_y),
                "active": {
                    "estimated": has_master_skill or index != 2,
                    "progress_center": point(411 + active_x, 653 + state_y),
                    "timer_bar_rect": rect(
                        307 + active_x, 664 + state_y, 516 + active_x, 684 + state_y
                    ),
                    "avatar_rect": rect(
                        309 + active_x, 598 + state_y, 353 + active_x, 638 + state_y
                    ),
                },
                "cooling": {
                    "estimated": has_master_skill or index != 1,
                    "timer_center": point(160 + cooling_x, 583 + state_y),
                    "instant_refresh": {
                        "rect": rect(
                            51 + cooling_x,
                            632 + state_y,
                            267 + cooling_x,
                            686 + state_y,
                        ),
                        "center": point(159 + cooling_x, 659 + state_y),
                        "observed_cost_gems": 500,
                        "automatic": False,
                    },
                },
            }
        )
    shared_row1 = [
        {
            "index": index,
            "rect": rect(left, 757 + board_y, right, 942 + board_y),
            "center": point(center, 850 + board_y),
        }
        for index, (left, right, center) in enumerate(
            ((46, 188, 117), (214, 356, 285), (382, 525, 453)), 1
        )
    ]
    return {
        "account": account,
        "shift": shift,
        "has_master_skill": has_master_skill,
        "exclusive": exclusive,
        "shared_row1": shared_row1,
        # The second row is clipped by the screen. No card centers are known.
        "shared_row2": {"top": 963 + board_y, "fully_visible": False},
        "available_popup": {
            "close": point(508, 354),
            "icon_rect": rect(85, 425, 192, 533),
            "description_rect": rect(222, 407, 514, 591),
            "points_center": point(286, 616),
            "refresh": point(169, 665),
            "accept": point(402, 665),
        },
        "active_popup": {
            "close": point(508, 354),
            "icon_rect": rect(85, 425, 192, 533),
            "description_rect": rect(222, 409, 513, 482),
            "progress_rect": rect(222, 490, 513, 592),
            "progress_bar_rect": rect(239, 540, 499, 569),
            "ttl_center": point(140, 565),
            "points_center": point(286, 616),
            "retire": {"center": point(169, 665), "automatic": False},
            "go": point(402, 665),
            "back_only": True,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", type=int, choices=range(1, 7), required=True)
    parser.add_argument(
        "--config",
        type=Path,
        help="Existing countdown.ini; omit to use reference flags",
    )
    args = parser.parse_args()
    try:
        result = board_geometry(args.account, args.config)
    except (OSError, UnicodeError, configparser.Error, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
