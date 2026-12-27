from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mobilization_geometry import board_geometry

SCRIPTS = Path(__file__).resolve().parents[1]


class MobilizationGeometryTests(unittest.TestCase):
    def test_default_layouts_and_physical_shifts(self):
        for account in range(1, 7):
            with self.subTest(account=account):
                actual = board_geometry(account)
                shift = (account - 1) % 3 * 600
                board_y = -42 if account == 3 else 0
                self.assertEqual(shift, actual["shift"])
                self.assertEqual(account != 3, actual["has_master_skill"])
                self.assertEqual(
                    [[160 + shift, 644 + board_y], [412 + shift, 644 + board_y]],
                    [card["center"] for card in actual["exclusive"]],
                )
                self.assertEqual(
                    [
                        [47 + shift, 552 + board_y, 273 + shift, 735 + board_y],
                        [298 + shift, 552 + board_y, 525 + shift, 735 + board_y],
                    ],
                    [card["rect"] for card in actual["exclusive"]],
                )
                self.assertEqual(
                    [[257 + shift, 562 + board_y], [509 + shift, 562 + board_y]],
                    [
                        card["available_refresh_badge_center"]
                        for card in actual["exclusive"]
                    ],
                )
                self.assertEqual(
                    [[x + shift, 850 + board_y] for x in (117, 285, 453)],
                    [card["center"] for card in actual["shared_row1"]],
                )
                self.assertEqual(
                    [
                        [left + shift, 757 + board_y, right + shift, 942 + board_y]
                        for left, right in ((46, 188), (214, 356), (382, 525))
                    ],
                    [card["rect"] for card in actual["shared_row1"]],
                )
                self.assertEqual(
                    {"top": 963 + board_y, "fully_visible": False},
                    actual["shared_row2"],
                )
                self.assertEqual(
                    {
                        "close": [508 + shift, 354],
                        "icon_rect": [85 + shift, 425, 192 + shift, 533],
                        "description_rect": [222 + shift, 407, 514 + shift, 591],
                        "points_center": [286 + shift, 616],
                        "refresh": [169 + shift, 665],
                        "accept": [402 + shift, 665],
                    },
                    actual["available_popup"],
                )

    def test_active_cooling_and_separate_popup_layouts(self):
        actual = board_geometry(3)  # Measured no-Master reference.
        shift = actual["shift"]
        left, right = actual["exclusive"]
        self.assertFalse(right["active"]["estimated"])
        self.assertEqual([411 + shift, 653], right["active"]["progress_center"])
        self.assertEqual(
            [307 + shift, 664, 516 + shift, 684], right["active"]["timer_bar_rect"]
        )
        self.assertEqual(
            [309 + shift, 598, 353 + shift, 638], right["active"]["avatar_rect"]
        )
        self.assertFalse(left["cooling"]["estimated"])
        self.assertEqual([160 + shift, 583], left["cooling"]["timer_center"])
        self.assertEqual(
            {
                "rect": [51 + shift, 632, 267 + shift, 686],
                "center": [159 + shift, 659],
                "observed_cost_gems": 500,
                "automatic": False,
            },
            left["cooling"]["instant_refresh"],
        )
        self.assertTrue(left["active"]["estimated"])
        self.assertTrue(right["cooling"]["estimated"])
        self.assertEqual([160 + shift, 653], left["active"]["progress_center"])
        self.assertEqual(
            [410 + shift, 659], right["cooling"]["instant_refresh"]["center"]
        )
        master = board_geometry(1)
        self.assertTrue(
            all(
                card["active"]["estimated"] and card["cooling"]["estimated"]
                for card in master["exclusive"]
            )
        )
        self.assertEqual(
            [411, 695], master["exclusive"][1]["active"]["progress_center"]
        )
        self.assertEqual(
            [159, 701], master["exclusive"][0]["cooling"]["instant_refresh"]["center"]
        )
        self.assertEqual(
            {
                "close": [508 + shift, 354],
                "icon_rect": [85 + shift, 425, 192 + shift, 533],
                "description_rect": [222 + shift, 409, 513 + shift, 482],
                "progress_rect": [222 + shift, 490, 513 + shift, 592],
                "progress_bar_rect": [239 + shift, 540, 499 + shift, 569],
                "ttl_center": [140 + shift, 565],
                "points_center": [286 + shift, 616],
                "retire": {"center": [169 + shift, 665], "automatic": False},
                "go": [402 + shift, 665],
                "back_only": True,
            },
            actual["active_popup"],
        )
        self.assertEqual([508, 354], master["active_popup"]["close"])
        self.assertNotIn("refresh", actual["active_popup"])
        self.assertNotIn("accept", actual["active_popup"])

    def test_configuration_override_default_and_invalid(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "countdown.ini"
            config.write_text(
                "[mobilization]\naccount1_has_master_skill=0\naccount3_has_master_skill=1\n"
            )
            original = config.read_bytes()
            self.assertFalse(board_geometry(1, config)["has_master_skill"])
            self.assertTrue(board_geometry(3, config)["has_master_skill"])
            self.assertTrue(board_geometry(2, config)["has_master_skill"])
            self.assertEqual(original, config.read_bytes())
            for content in (
                "[mobilization]\naccount1_has_master_skill=yes\n",
                "[mobilization]\naccount1_has_master_skill=01\n",
                "[DEFAULT]\naccount1_has_master_skill=0\n[mobilization]\n",
            ):
                with self.subTest(content=content):
                    config.write_text(content)
                    with self.assertRaises(ValueError):
                        board_geometry(1, config)
        for account in (0, 7, True, "1"):
            with self.assertRaises(ValueError):
                board_geometry(account)

    def test_cli_geometry_without_runtime_config(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "mobilization_geometry.py"),
                "--account",
                "3",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(board_geometry(3), json.loads(result.stdout))


if __name__ == "__main__":
    unittest.main()
