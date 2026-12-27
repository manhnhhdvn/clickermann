import json
import re
import tempfile
import unittest
from configparser import ConfigParser
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import discord_status


class DiscordStatusDurabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.path_patches = (
            patch.object(discord_status, "ROOT", root),
            patch.object(discord_status, "STATE_PATH", root / "state.json"),
            patch.object(discord_status, "LOCK_PATH", root / "state.lock"),
            patch.object(discord_status, "PUBLISH_LOCK_PATH", root / "publish.lock"),
            patch.object(discord_status, "LOG_LOCK_PATH", root / "log.lock"),
            patch.object(discord_status, "LOG_PATH", root / "status.log"),
            patch.object(
                discord_status,
                "load_env",
                return_value={"DISCORD_STATUS_DRY_RUN": "1"},
            ),
        )
        for path_patch in self.path_patches:
            path_patch.start()

    def tearDown(self) -> None:
        for path_patch in reversed(self.path_patches):
            path_patch.stop()
        self.temporary.cleanup()

    def load_saved_state(self, run_id: str) -> dict:
        store = json.loads(discord_status.STATE_PATH.read_text(encoding="utf-8"))
        return store["runs"][run_id]

    def daily_warning_fixture(self, request="123_456_1", cycle="2460000", account=3, slot=6, stage="top"):
        shift = (account - 1) % 3 * 600
        scan = ConfigParser()
        scan["result"] = {
            "request_id": request, "account": str(account), "slot": str(slot), "shift": str(shift),
            "stage": stage, "cycle": cycle, "window_owner": "game", "status": "ok", "checkbox": "checked",
            "checkbox_x": str(327 + shift), "checkbox_y": "690", "count": "2", "crop_rect": f"{shift},32,550,1007",
        }
        scan["row1"] = {"key": "ancient_trial", "x": str(320 + shift), "y": "620", "button": "arrow"}
        scan["row2"] = {"key": "super_refinement_discount", "x": str(320 + shift), "y": "550", "button": "arrow"}
        return scan

    def write_daily_warning_fixture(self, scan, request=None):
        request = request or scan["result"]["request_id"]
        with (discord_status.ROOT / f"daily_scan_{request}.ini").open("w", encoding="utf-8") as file:
            scan.write(file)

    def test_reconnect_result_publishes_japanese_then_english(self):
        with patch.object(discord_status, "publish_error_payload") as publish:
            for outcome, japanese_title, english_title in (
                ("success", "再接続に成功しました", "Reconnect succeeded"),
                ("failed", "再接続に失敗しました", "Reconnect failed"),
            ):
                discord_status.send_reconnect_result("example", "123_456_1", "account2", "2",
                                                     outcome, "none", dry_run=True)
                payload = publish.call_args.args[1]
                japanese, english = payload["content"].split("\n\n")
                self.assertIn(japanese_title, japanese)
                self.assertIn(english_title, english)
                self.assertEqual(payload["embeds"][0]["description"], "Request: 123_456_1")
            self.assertIn("画面を添付できませんでした", japanese)
            self.assertIn("No game screenshot", english)

    def test_daily_navigation_failure_is_reported_once_per_reason(self):
        root = discord_status.ROOT
        with (patch.object(discord_status, "MERCHANT_ALERT_STATE_PATH", root / "alerts.json"),
              patch.object(discord_status, "MERCHANT_ALERT_LOCK_PATH", root / "alerts.lock"),
              patch.object(discord_status, "daily_cycle", return_value=2460000),
              patch.object(discord_status, "publish_error_payload") as publish):
            for _ in range(2):
                discord_status.send_daily_navigation_error("example", "123_456", "account2", "2",
                                                           "top", "retry_failed", dry_run=False)
            self.assertEqual(publish.call_count, 1)
            self.assertIn("reopening Arrow", str(publish.call_args))
            discord_status.send_daily_navigation_error("example", "123_457", "account2", "2",
                                                       "top", "arrow_close_failed", dry_run=False)
            self.assertEqual(publish.call_count, 2)
            discord_status.send_daily_navigation_error("example", "123_458", "account2", "2",
                                                       "top", "unchecked", dry_run=False)
            self.assertEqual(publish.call_count, 2)

    def test_daily_warning_validates_window_and_deduplicates_account_task_cycle(self):
        root = discord_status.ROOT
        config = "[accounts]\naccount3_enabled=1\naccount3_slot=6\n[discord_status]\nenabled=1\n[daily]\nalert_start_hour=20\n"
        (root / "countdown.ini").write_text(config, encoding="utf-8")
        scan = self.daily_warning_fixture()

        def notify(task="ancient_trial"):
            self.write_daily_warning_fixture(scan)
            return discord_status.main(["discord_status.py", "daily-warning", scan["result"]["request_id"],
                                        "account3", scan["result"]["slot"], task, scan["result"]["stage"]])

        with (patch.object(discord_status, "MERCHANT_ALERT_STATE_PATH", root / "alerts.json"),
              patch.object(discord_status, "MERCHANT_ALERT_LOCK_PATH", root / "alerts.lock"),
              patch.object(discord_status, "load_env", return_value={"DISCORD_ERROR_WEBHOOK_URL": "https://example.invalid/error"}),
              patch.object(discord_status, "daily_cycle", return_value=2460000) as cycle,
              patch.object(discord_status, "datetime", wraps=datetime) as clock,
              patch.object(discord_status, "request_json") as send):
            clock.now.return_value = datetime(2026, 12, 23, 19, 59)
            notify()
            self.assertEqual(send.call_count, 0)
            clock.now.return_value = datetime(2026, 12, 23, 20, 0)
            notify(); notify()
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[:2], ("POST", "https://example.invalid/error?wait=true"))
            self.assertEqual(send.call_args.args[2]["embeds"][0]["fields"][0]["name"], "Ancient Trial")
            self.assertEqual(send.call_args.args[2]["embeds"][0]["title"], "Account 3 · Slot 6")
            scan["result"]["stage"] = "bottom"
            notify(); notify("super_refinement_discount")
            self.assertEqual(send.call_count, 2)
            # A slot remap does not alter the logical account's daily deduplication.
            scan["result"]["slot"] = "5"
            (root / "countdown.ini").write_text(config.replace("slot=6", "slot=5"), encoding="utf-8")
            clock.now.return_value = datetime(2026, 12, 24, 8, 59)
            notify(); notify("super_refinement_discount")
            self.assertEqual(send.call_count, 2)
            cycle.return_value = 2460001
            clock.now.return_value = datetime(2026, 12, 24, 9, 0)
            scan["result"]["cycle"] = "2460001"
            notify()
            self.assertEqual(send.call_count, 2)
            clock.now.return_value = datetime(2026, 12, 24, 20, 0)
            notify()
            self.assertEqual(send.call_count, 3)
            self.assertEqual(json.loads((root / "alerts.json").read_text())["sent"], ["daily:account3:ancient_trial"])
            self.assertFalse(discord_status.STATE_PATH.exists())

    def test_daily_warning_rejects_invalid_scan_or_current_config_and_retries_send_failure(self):
        root = discord_status.ROOT
        config = "[accounts]\naccount3_enabled=1\naccount3_slot=6\n[discord_status]\nenabled=1\n"
        (root / "countdown.ini").write_text(config, encoding="utf-8")
        scan = self.daily_warning_fixture()
        with (patch.object(discord_status, "MERCHANT_ALERT_STATE_PATH", root / "alerts.json"),
              patch.object(discord_status, "MERCHANT_ALERT_LOCK_PATH", root / "alerts.lock"),
              patch.object(discord_status, "daily_cycle", return_value=2460000),
              patch.object(discord_status, "datetime", wraps=datetime) as clock,
              patch.object(discord_status, "request_json") as send):
            clock.now.return_value = datetime(2026, 12, 23, 21, 0)

            def notify(task="ancient_trial", stage="top", slot="6"):
                self.write_daily_warning_fixture(scan, "123_456_1")
                discord_status.send_daily_warning("https://example.invalid/error", "123_456_1", "account3", slot, task, stage, dry_run=False)

            for field, wrong in (("window_owner", "mixed"), ("checkbox", "unchecked"), ("status", "hold"),
                                 ("account", "2"), ("request_id", "123_456_2"), ("shift", "600"),
                                 ("cycle", "2459999"), ("crop_rect", "600,32,550,1007"), ("count", "3"),
                                 ("checkbox_x", "320"), ("checkbox_y", "660")):
                original = scan["result"][field]
                scan["result"][field] = wrong
                notify()
                scan["result"][field] = original
            for field, wrong in (("key", "arena"), ("x", "490"), ("button", "claim")):
                original = scan["row1"][field]
                scan["row1"][field] = wrong
                notify()
                scan["row1"][field] = original
            notify(task="arena"); notify(stage="refine"); notify(slot="1")
            for bad_config in (config.replace("account3_enabled=1", "account3_enabled=0"), config + "[daily]\nalert_start_hour=99\n",
                               config.replace("[discord_status]", "account2_enabled=1\naccount2_slot=6\n[discord_status]"),
                               config.replace("[discord_status]\nenabled=1", "[discord_status]\nenabled=0")):
                (root / "countdown.ini").write_text(bad_config, encoding="utf-8")
                notify()
            self.assertEqual(send.call_count, 0)
            self.assertFalse((root / "alerts.json").exists())
            (root / "countdown.ini").write_text(config, encoding="utf-8")
            send.side_effect = OSError("webhook failed")
            with self.assertRaises(OSError):
                notify()
            self.assertFalse((root / "alerts.json").exists())
            send.side_effect = None
            notify(); notify()
            self.assertEqual(send.call_count, 2)

    def test_daily_warning_configurable_hours_and_recheck_after_queue(self):
        root = discord_status.ROOT
        config = "[accounts]\naccount3_enabled=1\naccount3_slot=6\n[discord_status]\nenabled=1\n[daily]\nalert_start_hour={}\n"
        scan = self.daily_warning_fixture()
        self.write_daily_warning_fixture(scan)
        with (patch.object(discord_status, "MERCHANT_ALERT_STATE_PATH", root / "alerts.json"),
              patch.object(discord_status, "MERCHANT_ALERT_LOCK_PATH", root / "alerts.lock"),
              patch.object(discord_status, "daily_cycle", return_value=2460000),
              patch.object(discord_status, "datetime", wraps=datetime) as clock,
              patch.object(discord_status, "request_json") as send):
            for start, hour, expected in ((0, 8, True), (0, 9, False), (3, 2, False), (3, 3, True),
                                          (9, 9, True), (9, 0, True), (13, 12, False), (13, 13, True),
                                          (23, 22, False), (23, 23, True), (23, 8, True), (24, 21, False)):
                (root / "countdown.ini").write_text(config.format(start), encoding="utf-8")
                clock.now.return_value = datetime(2026, 12, 23, hour, 0)
                self.assertEqual(discord_status.daily_warning_allowed("account3", "6", "2460000"), expected)
            (root / "countdown.ini").write_text(config.format(20), encoding="utf-8")
            clock.now.side_effect = [datetime(2026, 12, 24, 8, 59), datetime(2026, 12, 24, 9, 0)]
            discord_status.send_daily_warning("https://example.invalid/error", "123_456_1", "account3", "6", "ancient_trial", "top", dry_run=False)
            send.assert_not_called()
            self.assertFalse((root / "alerts.json").exists())

    def test_daily_recognition_error_attaches_only_owned_correlated_hold(self):
        root = discord_status.ROOT
        scan = self.daily_warning_fixture()
        scan["result"].update({"status": "hold", "reason": "unrecognized_daily", "recognition_issue": "daily_uncertain",
                               "recognition_cycle": "2460000", "recognition_crop": scan["result"]["crop_rect"]})
        with (patch.object(discord_status, "MERCHANT_ALERT_STATE_PATH", root / "alerts.json"),
              patch.object(discord_status, "MERCHANT_ALERT_LOCK_PATH", root / "alerts.lock"),
              patch.object(discord_status, "daily_cycle", return_value=2460000),
              patch.object(discord_status, "load_attachment", return_value=b"correlated image") as load,
              patch.object(discord_status, "request_json") as send):
            def notify(stage="top", card="0"):
                self.write_daily_warning_fixture(scan)
                discord_status.send_recognition_error("https://example.invalid/error", "123_456_1", "daily", "account3", "6",
                                                      "daily_uncertain", stage, "none", card, dry_run=False)
            notify(stage="bottom"); notify(card="1")
            send.assert_not_called()
            notify(); notify()
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.kwargs["attachment"], b"correlated image")
            scan["result"].update({"reason": "window_owner_changed", "window_owner": "mixed"})
            notify()
            self.assertEqual(send.call_count, 2)
            self.assertEqual(load.call_count, 1)
            self.assertNotIn("attachment", send.call_args.kwargs)
            scan["result"]["status"] = "ok"
            notify()
            self.assertEqual(send.call_count, 2)

    def test_in_game_action_webhook_file_precedes_env_and_stays_local(self):
        path = discord_status.ROOT / "in-game-action-required.txt"
        env = {"DISCORD_IN_GAME_ACTION_WEBHOOK_URL": "https://example.invalid/env", "DISCORD_ERROR_WEBHOOK_URL": "https://example.invalid/error"}
        command = ["discord_status.py", "in-game-action", "account1", "4", "100_20", "none"]
        with patch.object(discord_status, "load_env", return_value=env), patch.object(discord_status, "send_in_game_action") as send:
            discord_status.main(command)
            self.assertEqual(send.call_args.args[0], "https://example.invalid/env")
            file_url = "https://discord.com/api/webhooks/123456789012345678/test_token"
            for encoding in ("utf-8-sig", "utf-16"):
                path.write_text(file_url + "\r\n", encoding=encoding)
                discord_status.main(command)
                self.assertEqual(send.call_args.args[0], file_url)
            path.write_text(" \n", encoding="utf-8")
            discord_status.main(command)
            self.assertEqual(send.call_args.args[0], "")
            path.write_text("https://example.invalid/file\nhttps://example.invalid/other", encoding="utf-8")
            discord_status.main(command)
            self.assertEqual(send.call_args.args[0], "")
        log = discord_status.LOG_PATH.read_text(encoding="utf-8")
        self.assertNotIn("https://example.invalid", log)
        self.assertNotIn("test_token", log)

    def test_in_game_action_rejects_non_webhook_file_without_sending_or_marking(self):
        root = discord_status.ROOT
        (root / "countdown.ini").write_text("[accounts]\naccount1_enabled=1\naccount1_slot=4\n[in_game_action_required]\naccount1_tech_state=idle_100_20\n", encoding="utf-8")
        state_path = root / "actions.json"
        command = ["discord_status.py", "in-game-action", "account1", "4", "100_20", "none"]
        env = {"DISCORD_IN_GAME_ACTION_WEBHOOK_URL": "https://example.invalid/env"}
        with patch.object(discord_status, "IN_GAME_ACTION_STATE_PATH", state_path), patch.object(discord_status, "IN_GAME_ACTION_LOCK_PATH", root / "actions.lock"), patch.object(discord_status, "load_env", return_value=env), patch.object(discord_status, "request_json") as send:
            for url in ("https://example.invalid/channels/1/2", "https://discord.com/channels/1/2", "https://discord.com.evil.invalid/api/webhooks/123/token", "http://discord.com/api/webhooks/123/token"):
                (root / "in-game-action-required.txt").write_text(url, encoding="utf-8")
                discord_status.main(command)
            self.assertEqual(send.call_count, 0)
            self.assertFalse(state_path.exists())

    def test_in_game_action_uses_current_episode_and_dedicated_webhook(self):
        root = discord_status.ROOT
        config = ConfigParser()
        config["accounts"] = {"account1_enabled": "1", "account1_slot": "4", "account4_enabled": "1", "account4_slot": "1"}
        config["in_game_action_required"] = {"account1_tech_state": "idle_100_20", "account1_master_state": "active", "account4_tech_state": "idle_100_20"}
        state_path = root / "actions.json"

        def write():
            with (root / "countdown.ini").open("w", encoding="utf-8") as stream:
                config.write(stream)

        def notify(account="account1", slot="4", tech="100_20", master="none"):
            return discord_status.main(["discord_status.py", "in-game-action", account, slot, tech, master])

        env = {"DISCORD_IN_GAME_ACTION_WEBHOOK_URL": "https://example.invalid/action", "DISCORD_ERROR_WEBHOOK_URL": "https://example.invalid/error"}
        with patch.object(discord_status, "IN_GAME_ACTION_STATE_PATH", state_path), patch.object(discord_status, "IN_GAME_ACTION_LOCK_PATH", root / "actions.lock"), patch.object(discord_status, "load_env", return_value=env), patch.object(discord_status, "request_json") as send:
            write()
            notify(); notify()
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[1], "https://example.invalid/action?wait=true")
            self.assertIn("科学研究", send.call_args.args[2]["embeds"][0]["fields"][0]["value"])
            self.assertIn("Account 1 (Slot 4)", send.call_args.args[2]["embeds"][0]["description"])
            notify("account4", "1")
            self.assertEqual(send.call_count, 2)
            # Producer observes active then a new idle before the earlier worker runs.
            config["in_game_action_required"]["account1_tech_state"] = "active"
            write()
            config["in_game_action_required"]["account1_tech_state"] = "idle_200_30"
            config["in_game_action_required"]["account1_master_state"] = "idle_200_30"
            write()
            send.side_effect = OSError("offline")
            notify(tech="200_30", master="200_30")
            self.assertEqual(send.call_count, 3)
            self.assertEqual(json.loads(state_path.read_text())["account1_tech"], "100_20")
            send.side_effect = None
            notify(tech="100_20")  # late previous episode: ignored
            notify(tech="200_30", master="none")  # unknown Master must not clear its episode
            notify(tech="200_30", master="200_30")  # retry the remaining Master alert
            notify(tech="200_30", master="200_30")
            self.assertEqual(send.call_count, 5)
            self.assertIn("スキル学習", send.call_args.args[2]["embeds"][0]["fields"][0]["value"])
            self.assertEqual(json.loads(state_path.read_text())["account1_master"], "200_30")
            config["in_game_action_required"]["account1_tech_state"] = "idle_300_40"
            write()
            env.pop("DISCORD_IN_GAME_ACTION_WEBHOOK_URL")
            notify(tech="300_40")
            self.assertEqual(send.call_count, 5)
            env["DISCORD_IN_GAME_ACTION_WEBHOOK_URL"] = "https://example.invalid/action"
            notify(slot="6", tech="300_40")
            self.assertEqual(send.call_count, 5)
            # Two enabled logical accounts cannot own the same explicit slot.
            config["accounts"]["account4_slot"] = "4"
            config["in_game_action_required"]["account4_tech_state"] = "idle_300_40"
            write()
            notify(tech="300_40")
            notify("account4", "4", "300_40")
            self.assertEqual(send.call_count, 5)
            config["accounts"]["account4_slot"] = "1"
            write()
            notify(tech="300_40")
            self.assertEqual(send.call_count, 6)

    def test_merchant_unread_uses_error_only_and_deduplicates_by_cycle_and_cell(self):
        root = discord_status.ROOT
        request = "123_456_6_1"
        path = root / f"merchant_scan_{request}.ini"
        scan = ConfigParser()
        scan["result"] = {"request_id": request, "account": "1", "slot": "4", "cycle": "2460000", "status": "ok", "complete": "1", "action": "hold", "eligible_count": "0", "count": "3"}
        scan["offer1"] = {"decision": "unknown", "unread_reason": "kind", "row": "2", "column": "3", "x": "466", "y": "770", "visual_signature": "a"*64}
        scan["offer2"] = dict(scan["offer1"], decision="unknown_failed_currency", unread_reason="currency", row="1")
        scan["offer3"] = dict(scan["offer1"], decision="skip", row="1")
        def write():
            with path.open("w") as f:
                scan.write(f)
        def notify(cycle="2460000"):
            discord_status.main(["discord_status.py", "merchant-unread", request, "account1", "4", cycle, "hold", "0", "none"])
        write()
        with patch.object(discord_status, "MERCHANT_ALERT_STATE_PATH", root / "merchant.json"), patch.object(discord_status, "MERCHANT_ALERT_LOCK_PATH", root / "merchant.lock"), patch.object(discord_status, "load_env", return_value={"DISCORD_ERROR_WEBHOOK_URL": "https://example.invalid/error"}), patch.object(discord_status, "request_json") as send:
            notify(); notify()
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[2]["embeds"][0]["fields"], [{"name": "Row 2, column 3", "value": "Unread: kind\nPosition: (466, 770)", "inline": False}])
            scan["offer1"]["visual_signature"] = "b"*64
            write(); notify()
            self.assertEqual(send.call_count, 2)
            scan["result"]["cycle"] = "2460001"
            write(); notify("2460001")
            self.assertEqual(send.call_count, 3)
            scan["result"]["cycle"] = "2460000"
            write(); notify()
            scan["result"]["cycle"] = "2460001"
            scan["result"]["status"] = "error"
            write(); notify("2460001")
            self.assertEqual(send.call_count, 3)
            self.assertFalse(discord_status.STATE_PATH.exists())

    def test_merchant_unknown_refresh_alert_validates_and_deduplicates(self):
        root = discord_status.ROOT
        cycle = "2460000"
        scan = ConfigParser()
        scan["result"] = {"account": "4", "slot": "1", "cycle": cycle,
                          "status": "ok", "complete": "1", "action": "hold",
                          "eligible_count": "0", "count": "2",
                          "detail": "unknown_refresh", "refresh_kind": "unknown",
                          "refresh_price": ""}
        scan["offer1"] = {"decision": "skip", "eligible": "0"}
        scan["offer2"] = {"decision": "unaffordable", "eligible": "0"}

        def notify(request):
            scan["result"]["request_id"] = request
            with (root / f"merchant_scan_{request}.ini").open("w") as file:
                scan.write(file)
            discord_status.main(["discord_status.py", "merchant-unread", request,
                                 "account4", "1", scan["result"]["cycle"],
                                 "refresh", "0", "unknown_refresh"])

        with patch.object(discord_status, "MERCHANT_ALERT_STATE_PATH", root / "merchant.json"), patch.object(discord_status, "MERCHANT_ALERT_LOCK_PATH", root / "merchant.lock"), patch.object(discord_status, "load_env", return_value={"DISCORD_ERROR_WEBHOOK_URL": "https://example.invalid/error"}), patch.object(discord_status, "request_json") as send:
            for detail in ("unknown_refresh_balance", "unknown_refresh_affordability", "unaffordable_refresh", "unverified_board_or_offer"):
                scan["result"]["detail"] = detail
                notify("123_456_1_4")
            scan["result"]["detail"] = "unknown_refresh"
            scan["offer2"]["decision"] = "unknown"
            notify("123_456_2_4")
            scan["offer2"]["decision"] = "unaffordable"
            scan["result"]["refresh_price"] = "100"
            notify("123_456_3_4")
            scan["result"]["refresh_price"] = ""
            self.assertEqual(send.call_count, 0)
            notify("123_456_4_4")
            notify("123_456_5_4")
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[2]["embeds"][0]["fields"], [
                {"name": "Refresh button", "value": "Unread: unknown_refresh\nRequest: 123_456_4_4", "inline": False}])
            scan["result"]["cycle"] = "2460001"
            notify("123_456_6_4")
            self.assertEqual(send.call_count, 2)
            self.assertFalse(discord_status.STATE_PATH.exists())

    def test_task_state_survives_discord_publish_failure(self) -> None:
        with patch.object(
            discord_status,
            "publish_latest_status",
            side_effect=RuntimeError("temporary Discord failure"),
        ):
            with self.assertRaises(RuntimeError):
                discord_status.main(
                    ["discord_status.py", "task", "run-1", "account1", "wavebound", "success"]
                )

        state = self.load_saved_state("run-1")
        self.assertEqual(state["account1"]["wavebound"], "success")

    def test_state_replace_retries_a_transient_windows_permission_error(self) -> None:
        real_replace = discord_status.os.replace
        calls = 0

        def flaky_replace(source, destination):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise PermissionError(13, "temporarily locked")
            return real_replace(source, destination)

        with (
            patch.object(discord_status.os, "replace", side_effect=flaky_replace),
            patch.object(discord_status.time, "sleep"),
        ):
            discord_status.save_state(discord_status.new_state("retry-run"))

        self.assertEqual(calls, 2)
        self.assertEqual(self.load_saved_state("retry-run")["run_id"], "retry-run")
        self.assertEqual(list(discord_status.ROOT.glob("*.tmp")), [])

    def test_start_marks_disabled_account_off_and_keeps_third_account_active(self) -> None:
        with patch.object(discord_status, "publish_latest_status"):
            result = discord_status.main(
                ["discord_status.py", "start", "three-accounts", "1", "0", "1"]
            )

        self.assertEqual(result, 0)
        state = self.load_saved_state("three-accounts")
        self.assertEqual(state["enabled_accounts"], ["account1", "account3"])
        self.assertTrue(all(value == "pending" for value in state["account1"].values()))
        self.assertTrue(all(value == "skipped" for value in state["account2"].values()))
        self.assertTrue(all(value == "pending" for value in state["account3"].values()))
        payload = discord_status.status_payload(state)
        self.assertEqual([embed["title"] for embed in payload["embeds"]], [
            "Account 1",
            "Account 2 (OFF)",
            "Account 3",
            "Account 4 (OFF)",
            "Account 5 (OFF)",
            "Account 6 (OFF)",
        ])

        with patch.object(discord_status, "publish_latest_status") as publish:
            discord_status.main(
                [
                    "discord_status.py",
                    "task",
                    "three-accounts",
                    "account2",
                    "wavebound",
                    "success",
                ]
            )
        self.assertEqual(
            self.load_saved_state("three-accounts")["account2"]["wavebound"],
            "skipped",
        )
        publish.assert_not_called()

    def test_third_account_task_event_is_persisted(self) -> None:
        with patch.object(discord_status, "publish_latest_status"):
            result = discord_status.main(
                [
                    "discord_status.py",
                    "task",
                    "third-account",
                    "account3",
                    "rally",
                    "success",
                ]
            )

        self.assertEqual(result, 0)
        self.assertEqual(
            self.load_saved_state("third-account")["account3"]["rally"],
            "success",
        )

    def test_rally_status_distinguishes_elite_and_terror(self) -> None:
        state = discord_status.new_state("rally-detail")
        self.assertIn("elite_rally", state["account1"])
        self.assertIn("terror_rally", state["account1"])
        payload = discord_status.status_payload(state)
        description = payload["embeds"][0]["description"]
        self.assertIn("Elite Rebel Rally", description)
        self.assertIn("Terror Rally", description)

    def test_start_accepts_six_independent_account_flags(self) -> None:
        with patch.object(discord_status, "publish_latest_status"):
            result = discord_status.main(
                [
                    "discord_status.py",
                    "start",
                    "six-accounts",
                    "1",
                    "0",
                    "1",
                    "0",
                    "1",
                    "1",
                ]
            )

        self.assertEqual(result, 0)
        state = self.load_saved_state("six-accounts")
        self.assertEqual(
            state["enabled_accounts"],
            ["account1", "account3", "account5", "account6"],
        )
        self.assertTrue(all(value == "pending" for value in state["account6"].values()))
        self.assertTrue(all(value == "skipped" for value in state["account4"].values()))

    def test_legacy_left_right_state_is_migrated_to_account_numbers(self) -> None:
        pending = {task_key: "pending" for task_key, _ in discord_status.TASKS}
        legacy = {
            "run_id": "legacy-run",
            "left": dict(pending),
            "right": dict(pending),
        }
        legacy["left"]["wavebound"] = "success"
        discord_status.save_state(legacy)

        state = discord_status.load_state("legacy-run")

        self.assertEqual(state["account1"]["wavebound"], "success")
        self.assertIn("account2", state)
        self.assertIn("account3", state)
        self.assertEqual(state["enabled_accounts"], ["account1", "account2"])
        self.assertTrue(all(value == "skipped" for value in state["account3"].values()))

    def test_start_without_flags_preserves_two_account_compatibility(self) -> None:
        with patch.object(discord_status, "publish_latest_status"):
            result = discord_status.main(
                ["discord_status.py", "start", "legacy-start"]
            )

        self.assertEqual(result, 0)
        state = self.load_saved_state("legacy-start")
        self.assertEqual(state["enabled_accounts"], ["account1", "account2"])
        self.assertTrue(all(value == "skipped" for value in state["account3"].values()))

    def test_legacy_three_account_state_does_not_enable_new_accounts(self) -> None:
        pending = {task_key: "pending" for task_key, _ in discord_status.TASKS}
        legacy = {
            "run_id": "legacy-three",
            "account1": dict(pending),
            "account2": dict(pending),
            "account3": dict(pending),
        }
        discord_status.save_state(legacy)

        state = discord_status.load_state("legacy-three")

        self.assertEqual(
            state["enabled_accounts"],
            ["account1", "account2", "account3"],
        )
        for account in ("account4", "account5", "account6"):
            self.assertTrue(all(value == "skipped" for value in state[account].values()))

    def test_canonical_snapshot_event_overrides_legacy_section(self) -> None:
        snapshot = discord_status.event_snapshot_path("mixed-snapshot")
        snapshot.write_text(
            "[account1]\nwavebound=success\n\n[left]\nwavebound=running\n",
            encoding="utf-8",
        )

        events = discord_status.load_persisted_task_events("mixed-snapshot")

        self.assertEqual(events["account1"]["wavebound"], "success")

    def test_discord_timeout_is_retried(self) -> None:
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return b'{}'

        with (
            patch.object(
                discord_status.urllib.request,
                "urlopen",
                side_effect=[TimeoutError("timed out"), Response()],
            ) as urlopen,
            patch.object(discord_status.time, "sleep"),
        ):
            result = discord_status.request_json(
                "POST",
                "https://example.invalid/webhook",
                {"content": "test"},
                dry_run=False,
            )

        self.assertEqual(result, {})
        self.assertEqual(urlopen.call_count, 2)

    def test_finalize_closes_only_target_account_and_republishes(self) -> None:
        state = discord_status.new_state("run-2")
        state["account1"]["wavebound"] = "success"
        state["account1"]["truegold"] = "running"
        discord_status.save_state(state)

        with patch.object(discord_status, "publish_status") as publish:
            result = discord_status.main(
                ["discord_status.py", "finalize-account", "run-2", "account1"]
            )

        self.assertEqual(result, 0)
        saved = self.load_saved_state("run-2")
        self.assertEqual(saved["account1"]["wavebound"], "success")
        self.assertTrue(
            all(value not in {"pending", "running"} for value in saved["account1"].values())
        )
        self.assertTrue(all(value == "pending" for value in saved["account2"].values()))
        publish.assert_called_once()

    def test_stale_running_event_does_not_reopen_finalized_task(self) -> None:
        state = discord_status.new_state("run-3")
        state["account1"]["wavebound"] = "skipped"
        discord_status.save_state(state)

        with patch.object(discord_status, "publish_status") as publish:
            result = discord_status.main(
                ["discord_status.py", "task", "run-3", "account1", "wavebound", "running"]
            )

        self.assertEqual(result, 0)
        self.assertEqual(self.load_saved_state("run-3")["account1"]["wavebound"], "skipped")
        publish.assert_not_called()

    def test_late_terminal_event_upgrades_finalized_task(self) -> None:
        state = discord_status.new_state("run-4")
        state["account1"]["wavebound"] = "skipped"
        discord_status.save_state(state)

        with patch.object(discord_status, "publish_status") as publish:
            result = discord_status.main(
                ["discord_status.py", "task", "run-4", "account1", "wavebound", "success"]
            )

        self.assertEqual(result, 0)
        self.assertEqual(self.load_saved_state("run-4")["account1"]["wavebound"], "success")
        publish.assert_called_once()

    def test_interleaved_runs_do_not_overwrite_each_other(self) -> None:
        current = discord_status.new_state("current-run")
        current["account1"]["wavebound"] = "success"
        discord_status.save_state(current)

        delayed_old = discord_status.new_state("old-run")
        delayed_old["account2"]["rally"] = "success"
        discord_status.save_state(delayed_old)

        reloaded_current = discord_status.load_state("current-run")
        reloaded_old = discord_status.load_state("old-run")
        self.assertEqual(reloaded_current["account1"]["wavebound"], "success")
        self.assertEqual(reloaded_current["account2"]["rally"], "pending")
        self.assertEqual(reloaded_old["account2"]["rally"], "success")
        self.assertEqual(reloaded_old["account1"]["wavebound"], "pending")

    def test_publish_rechecks_state_saved_during_discord_request(self) -> None:
        initial = discord_status.new_state("run-5")
        initial["account1"]["wavebound"] = "success"
        discord_status.save_status_event(initial)
        published_revisions = []

        def publish_with_concurrent_update(state, _url, *, dry_run):
            del dry_run
            published_revisions.append(state["revision"])
            if len(published_revisions) == 1:
                with discord_status.state_lock():
                    concurrent = discord_status.load_state("run-5")
                    concurrent["account1"]["truegold"] = "success"
                    discord_status.save_status_event(concurrent)

        with patch.object(discord_status, "publish_status", publish_with_concurrent_update):
            discord_status.publish_latest_status("run-5", "unused", dry_run=True)

        self.assertEqual(published_revisions, [1, 2])

    def test_queued_publisher_skips_already_published_revision(self) -> None:
        state = discord_status.new_state("run-6")
        state["revision"] = 3
        state["published_revision"] = 3
        state["message_id"] = "existing-message"
        discord_status.save_state(state)

        with patch.object(discord_status, "publish_status") as publish:
            discord_status.publish_latest_status("run-6", "unused", dry_run=True)

        publish.assert_not_called()

    def test_finalize_replays_clickermann_snapshot_before_marking_skipped(self) -> None:
        snapshot = discord_status.event_snapshot_path("run-7")
        snapshot.write_text(
            "[account2]\nwavebound=success\n",
            encoding="utf-8",
        )

        with patch.object(discord_status, "publish_status"):
            result = discord_status.main(
                ["discord_status.py", "finalize-account", "run-7", "account2"]
            )

        self.assertEqual(result, 0)
        saved = self.load_saved_state("run-7")
        self.assertEqual(saved["account2"]["wavebound"], "success")
        self.assertTrue(
            all(value not in {"pending", "running"} for value in saved["account2"].values())
        )

    def test_config_error_uses_error_webhook_without_mutating_status(self) -> None:
        with patch.object(discord_status, "send_config_error") as send_error:
            result = discord_status.main(
                [
                    "discord_status.py",
                    "config-error",
                    "run-config",
                    "account1",
                    "wavebound",
                    "event_tab_slot",
                    "slot_1_continue",
                ]
            )

        self.assertEqual(result, 0)
        send_error.assert_called_once_with(
            "",
            "run-config",
            "account1",
            "wavebound",
            "event_tab_slot",
            "slot_1_continue",
            dry_run=True,
        )
        self.assertFalse(discord_status.STATE_PATH.exists())


class AutomationStatusSemanticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.trace_source = (Path(__file__).resolve().parents[1] / "automation.cms").read_text(
            encoding="utf-8"
        )
        # Existing tests assert the native action/wait sequence. The trace is
        # an independent append after each action, verified on the raw source.
        cls.source = "\n".join(
            line for line in cls.trace_source.splitlines()
            if not line.lstrip().startswith("action_trace_emit(")
        ) + "\n"

    def test_daily_action_trace_covers_native_input_and_diagnostics(self) -> None:
        lines = self.trace_source.splitlines()
        routine = "main"
        input_commands = {"LCLICK", "LDOWN", "LUP", "MOVE", "RCLICK", "RDOWN", "RUP",
                          "MCLICK", "MDOWN", "MUP", "DBLCLICK", "MOVER"}
        wheel_commands = {"WHEELUP", "WHEELDOWN"}
        key_commands = {"KEYPRESS", "KEYDOWN", "KEYUP", "KEYSTRING"}
        commands = input_commands | wheel_commands | key_commands | {"LOGWRITE", "EXECUTE", "SCREENSHOTFIX"}
        seen = set()
        for index, line in enumerate(lines):
            if line.startswith("SUB("):
                routine = re.match(r"SUB\((\w+)", line)[1]
            elif line == "END_SUB":
                routine = "main"
            match = re.fullmatch(r"\s*([A-Z_]+)\((.*)\)", line)
            if not match or match[1] not in commands:
                continue
            command, args = match.groups()
            seen.add(command)
            event = command
            if command in input_commands:
                x, y = (arg.strip() for arg in args.split(","))
                detail = f'STRCONCAT("x=", {x}, "; y=", {y})'
            elif command in wheel_commands:
                detail = f'STRCONCAT("steps=", {args})'
            elif command in key_commands:
                detail = f'STRCONCAT("key=", {args})'
            elif command == "LOGWRITE":
                event = "LOG"
                detail = f'STRCONCAT("", {args})'
            elif command == "EXECUTE":
                program = args.split(",", 1)[0]
                detail = f'STRCONCAT("program=", {program})'
            else:
                left, top, right, bottom, filename, _ = (arg.strip() for arg in args.split(","))
                detail = (f'STRCONCAT("file=", {filename}, "; left=", {left}, "; top=", {top}, '
                          f'"; right=", {right}, "; bottom=", {bottom})')
            self.assertEqual(f'action_trace_emit("{routine}", "{event}", {detail})',
                             lines[index + 1].strip(), f"untraced action at line {index + 1}")
        self.assertTrue({"LCLICK", "LDOWN", "LUP", "MOVE", "WHEELUP", "WHEELDOWN", "LOGWRITE", "EXECUTE"} <= seen)

    def test_daily_action_trace_is_local_append_only(self) -> None:
        start = self.trace_source.index("SUB(action_trace_emit,")
        helper = self.trace_source[start:self.trace_source.index("END_SUB", start)]
        self.assertIn('STRCONCAT("action_trace_", $action_trace_today, ".log")', helper)
        self.assertIn("$_date_y", helper)
        self.assertIn("$_date_m", helper)
        self.assertIn("$_date_d", helper)
        self.assertIn("STRWRITELN($action_trace_file, STRCONCAT(", helper)
        self.assertNotIn("EXECUTE(", helper)
        self.assertNotIn("LOGWRITE(", helper)
        self.assertNotIn("PXL(", helper)
        for event in ("SESSION_START", "LOOP_BEGIN", "LOOP_END", "ACCOUNT_SELECTION", "TASK_BEGIN", "TASK_END", "TASK_STATUS"):
            self.assertIn(f'"{event}"', self.trace_source)
        self.assertLess(start, self.trace_source.index('action_trace_emit("alliance_button"'))

    def test_post_daily_mobilization_action_trace_has_loop_and_task_end_markers(self) -> None:
        main = self.trace_source[self.trace_source.rindex("WHILE(1)"):]
        begin = main.index('action_trace_emit("main", "LOOP_BEGIN", "kind=mobilization")')
        run = main.index("run_mobilization_personal_for_enabled_accounts()")
        end = main.index('action_trace_emit("main", "LOOP_END", "kind=mobilization")')
        self.assertLess(main.index('action_trace_emit("main", "LOOP_END", STRCONCAT("kind=", $loop_kind))'), begin)
        self.assertLess(begin, run)
        self.assertLess(run, end)
        self.assertIn('$action_trace_task = "mobilization"', main[:begin])
        self.assertIn('$action_trace_task = "mobilization"', main[run:end])
        pass_start = main.index('IF(($loop_kind = "daily") & (INIREAD("countdown.ini", "enabled", "mobilization") = "1")')
        mobilization_pass = main[pass_start:end]
        self.assertIn('personal_auto_enabled", "mobilization") = "1"', mobilization_pass)
        self.assertIn('load_enabled_accounts()', mobilization_pass)
        self.assertIn('reset_loop_town_state()', mobilization_pass)
        self.assertIn('$special_loop_active = 1', mobilization_pass)
        self.assertIn('$force_terror_mode = 0', mobilization_pass)
        self.assertIn('$discord_run_id = "none"', mobilization_pass)
        for call in ("discord_status_start_run()", "run_priority_town_actions()", "run_full_loop_actions()", "run_intel_for_enabled_accounts()", "run_merchant_for_enabled_accounts()", "INC($loop_normal_count, 1)", "INC($discord_run_sequence, 1)"):
            self.assertNotIn(call, mobilization_pass)
        self.assertEqual(main.count("run_mobilization_personal_for_enabled_accounts()"), 1)
        start = self.trace_source.index("SUB(mobilization_personal_finish,")
        finish = self.trace_source[start:self.trace_source.index("END_SUB", start)]
        self.assertIn('action_trace_emit("mobilization_personal_finish", "TASK_END", STRCONCAT("task=mobilization; town_ready=", $town_view_ready, "; context=", $mob_context_ok))', finish)
        self.assertTrue(finish.rstrip().endswith('action_trace_emit("mobilization_personal_finish", "TASK_END", STRCONCAT("task=mobilization; town_ready=", $town_view_ready, "; context=", $mob_context_ok))'))

    def test_shared_ui_colors_are_defined_once(self) -> None:
        self.assertIn("$ui_color_white = 16777215", self.source)
        self.assertIn("$ui_color_red = 2039551", self.source)
        self.assertEqual(self.source.count("16777215"), 1)
        self.assertEqual(self.source.count("2039551"), 1)

    def test_town_view_uses_dual_white_pixels(self) -> None:
        capture_start = self.source.index("SUB(capture_town_view")
        capture_end = self.source.index("END_SUB", capture_start)
        capture_source = self.source[capture_start:capture_end]

        self.assertIn("$town_primary_x = 493 + $town_capture_shift", capture_source)
        self.assertIn("$town_secondary_x = 520 + $town_capture_shift", capture_source)
        self.assertIn("PXL($town_primary_x, 1015)", capture_source)
        self.assertIn("PXL($town_secondary_x, 1015)", capture_source)
        self.assertIn("IF($town_view_color = $ui_color_white)", capture_source)
        self.assertIn("IF($town_secondary_color = $ui_color_white)", capture_source)
        # Match the World label's strokes and gaps, not the icon or an arbitrary white pixel.
        self.assertIn("town_world_label($town_capture_shift)", capture_source)
        self.assertIn('$town_label_match ! "none"', capture_source)
        self.assertEqual(capture_source.count("GETSCREEN"), 1)
        for name in ("town_match_label", "town_world_label"):
            start = self.source.index(f"SUB({name}")
            patch = self.source[start:self.source.index("END_SUB", start)]
            self.assertNotIn("GETSCREEN", patch)
            self.assertIn("PXL(", patch)
            self.assertIn("COLORR(", patch)
            self.assertIn(">= 225", patch)
        self.assertNotIn("SUB(town_map_patch", self.source)
        self.assertIn('INIWRITE("town_view_latest.ini"', capture_source)

    def test_six_accounts_have_independent_config_and_shared_shifts(self) -> None:
        self.assertIn('$account_config_key = STRCONCAT("account", $new_account_number)', self.source)
        expected_accounts = (
            (1, 0),
            (2, 600),
            (3, 1200),
            (4, 0),
            (5, 600),
            (6, 1200),
        )
        for account_number, shift in expected_accounts:
            self.assertIn(
                f"set_account_context({account_number}, {shift})",
                self.source,
            )
            self.assertIn(
                f"select_account_for_actions({account_number}, {shift})",
                self.source,
            )
            self.assertIn(f"$account{account_number}_enabled", self.source)
        self.assertIn("run_account(0)", self.source)
        self.assertIn("run_account(600)", self.source)
        self.assertIn("run_account(1200)", self.source)
        self.assertIn("force_terror_rally($normal_account_shift)", self.source)

    def test_account_selector_uses_configured_six_taskbar_slots(self) -> None:
        selector_start = self.source.index("SUB(select_account_for_actions")
        selector_end = self.source.index("END_SUB", selector_start)
        selector_source = self.source[selector_start:selector_end]
        self.assertIn('STRCONCAT("account", $select_wrapper_number, "_slot")', selector_source)
        self.assertIn('INIREAD("countdown.ini", $account_slot_key, "accounts")', selector_source)
        self.assertIn("select_account_slot_for_actions($select_wrapper_number, $select_wrapper_shift, $account_slot_config)", selector_source)
        selector_start = self.source.index("SUB(select_account_slot_for_actions")
        selector_end = self.source.index("END_SUB", selector_start)
        selector_source = self.source[selector_start:selector_end]
        self.assertIn("LCLICK(455, 1060)", selector_source)
        for x in (200, 300, 400, 500, 600, 700):
            self.assertIn(f"LCLICK({x}, 975)", selector_source)
        self.assertIn("LCLICK(455, 1060)\n      WAITMS(2000)", selector_source)
        self.assertEqual(selector_source.count("WAITMS(2000)"), 2)

    def test_daily_reset_preserves_active_logical_account(self) -> None:
        reset_start = self.source.index("SUB(reset_rally_countdown_if_new_day)")
        reset_end = self.source.index("END_SUB", reset_start)
        reset_source = self.source[reset_start:reset_end]
        self.assertIn(
            "$reset_previous_active_account_number = $active_account_number",
            reset_source,
        )
        self.assertIn(
            "$reset_previous_active_account_shift = $active_account_shift",
            reset_source,
        )
        self.assertIn(
            "set_account_context($reset_previous_active_account_number, $reset_previous_active_account_shift)",
            reset_source,
        )

    def test_daily_reset_updates_all_six_account_quotas(self) -> None:
        writer_start = self.source.index("SUB(write_all_account_config_values")
        writer_end = self.source.index("END_SUB", writer_start)
        writer_source = self.source[writer_start:writer_end]
        for account_number in range(1, 7):
            self.assertIn(
                f'$all_account{account_number}_key = STRCONCAT("account{account_number}_", $all_account_suffix)',
                writer_source,
            )
        self.assertEqual(writer_source.count('INIWRITE("countdown.ini"'), 6)

        reset_start = self.source.index("SUB(reset_rally_countdown_if_new_day)")
        reset_end = self.source.index("END_SUB", reset_start)
        reset_source = self.source[reset_start:reset_end]
        for call in (
            'write_all_account_config_values("remaining", 10, "rally")',
            'write_all_account_config_values("remaining", 7, "hero_recruitment")',
            'write_all_account_config_values("remaining", 1, "pan_master_skill")',
        ):
            self.assertIn(call, reset_source)

        example = ConfigParser()
        example.read(Path(__file__).resolve().parents[1] / "countdown.example.ini", encoding="utf-8")
        for account_number in range(3, 7):
            self.assertEqual(example.getint("rally", f"account{account_number}_remaining"), 10)

    def test_invalid_explicit_account_slot_blocks_only_that_account(self) -> None:
        selector_start = self.source.index("SUB(select_account_slot_for_actions")
        selector_end = self.source.index("END_SUB", selector_start)
        selector_source = self.source[selector_start:selector_end]
        self.assertIn("$account_slot_config_valid = 0", selector_source)
        self.assertIn(
            "IF(($account_slot = 0) & ($select_account_number >= 4))",
            selector_source,
        )
        for account_number in range(1, 7):
            self.assertIn(
                f"$account{account_number}_account_blocked = 1",
                selector_source,
            )

    def test_custom_subroutines_are_declared_before_their_first_call(self) -> None:
        lines = self.source.splitlines()
        definitions = {}
        duplicate_definitions = []
        for line_number, line in enumerate(lines, 1):
            match = re.match(r"^SUB\((\w+)", line)
            if match:
                if match.group(1) in definitions:
                    duplicate_definitions.append(
                        f"{match.group(1)}: lines {definitions[match.group(1)]} and {line_number}"
                    )
                definitions[match.group(1)] = line_number

        forward_calls = []
        undefined_calls = []
        for line_number, line in enumerate(lines, 1):
            if line.startswith("SUB("):
                continue
            match = re.match(r"^(\w+)\(", line.strip())
            if not match:
                continue
            sub_name = match.group(1)
            if sub_name[0].islower() and sub_name not in definitions:
                undefined_calls.append(f"{sub_name}: call line {line_number}")
                continue
            if sub_name not in definitions:
                continue
            if line_number < definitions[sub_name]:
                forward_calls.append(
                    f"{sub_name}: call line {line_number}, definition line {definitions[sub_name]}"
                )

        self.assertEqual(duplicate_definitions, [])
        self.assertEqual(undefined_calls, [])
        self.assertEqual(forward_calls, [])

    def test_clickermann_control_blocks_are_balanced_and_properly_nested(
        self,
    ) -> None:
        stack: list[tuple[str, int]] = []
        closing_tokens = {
            "END_SUB": "SUB",
            "END_IF": "IF",
            "END_CYC": "WHILE",
        }

        for line_number, raw_line in enumerate(self.source.splitlines(), 1):
            line = raw_line.strip()
            if not line or line.startswith("//"):
                continue
            if line.startswith("SUB("):
                self.assertFalse(
                    stack,
                    f"SUB cannot be nested at line {line_number}; open={stack}",
                )
                stack.append(("SUB", line_number))
            elif line.startswith("IF("):
                stack.append(("IF", line_number))
            elif line == "ELSE":
                self.assertTrue(
                    stack and stack[-1][0] == "IF",
                    f"ELSE without matching IF at line {line_number}; open={stack}",
                )
            elif line.startswith("WHILE("):
                stack.append(("WHILE", line_number))
            elif line in closing_tokens:
                expected = closing_tokens[line]
                self.assertTrue(
                    stack and stack[-1][0] == expected,
                    f"{line} at line {line_number} expected {expected}; open={stack}",
                )
                stack.pop()

        self.assertEqual(stack, [], f"Unclosed Clickermann blocks: {stack}")

    def test_world_town_switch_and_search_button_waits(self) -> None:
        expected_buttons = {
            "switch_between_world_and_town_button": (
                "LCLICK(510 + $shift, 990)",
                "WAITMS(5000)",
            ),
            "search_button": ("LCLICK(30 + $shift, 720)", "WAITMS(3000)"),
        }

        for sub_name, (expected_click, expected_wait) in expected_buttons.items():
            with self.subTest(subroutine=sub_name):
                sub_start = self.source.index(f"SUB({sub_name},")
                sub_end = self.source.index("END_SUB", sub_start)
                sub_source = self.source[sub_start:sub_end]

                self.assertIn(expected_click, sub_source)
                self.assertEqual(sub_source.count("WAITMS("), 1)
                self.assertIn(expected_wait, sub_source)

    def test_world_action_precheck_uses_wilderness_slot_row_for_rally_and_resources(self) -> None:
        precheck_start = self.source.index("SUB(check_wilderness_before_world_action,")
        precheck_end = self.source.index("END_SUB", precheck_start)
        precheck_source = self.source[precheck_start:precheck_end]
        self.assertIn(
            "$wilderness_action_color = PXL($wilderness_check_x, 560)",
            precheck_source,
        )
        self.assertIn("; y=560; color=", precheck_source)
        self.assertNotIn("PXL($wilderness_check_x, 615)", precheck_source)

        callers = {
            "collect_all_resources": "$resource_collection_shift",
            "auto_terror_rally": "$auto_shift",
            "auto_elite_rebel_rally": "$auto_shift",
            "force_terror_rally": "$force_shift",
        }
        for sub_name, shift in callers.items():
            with self.subTest(subroutine=sub_name):
                sub_start = self.source.index(f"SUB({sub_name},")
                sub_end = self.source.index("END_SUB", sub_start)
                sub_source = self.source[sub_start:sub_end]
                self.assertIn(
                    f"check_wilderness_before_world_action({shift})",
                    sub_source,
                )

    def test_rally_and_resource_target_searches_wait_four_seconds(self) -> None:
        terror_start = self.source.index("SUB(search_terror_target,")
        terror_end = self.source.index("END_SUB", terror_start)
        terror_source = self.source[terror_start:terror_end]
        self.assertIn(
            "LCLICK(278 + $terror_search_shift, 985)\n   WAITMS(4000)", terror_source
        )

        elite_start = self.source.index("SUB(perform_elite_rebel_rally,")
        elite_end = self.source.index("END_SUB", elite_start)
        elite_source = self.source[elite_start:elite_end]
        self.assertEqual(
            elite_source.count(
                "LCLICK(284 + $rally_shift, 961)\n   WAITMS(4000)"
            ),
            2,
        )

        resource_start = self.source.index("SUB(collect_current_resource,")
        resource_end = self.source.index("END_SUB", resource_start)
        resource_source = self.source[resource_start:resource_end]
        self.assertIn(
            "LCLICK(278 + $current_resource_shift, 985)\n   WAITMS(4000)",
            resource_source,
        )

    def test_r4_and_non_r4_use_inverse_alliance_color_checks(self) -> None:
        resource_start = self.source.index("SUB(collect_current_resource,")
        resource_end = self.source.index("END_SUB", resource_start)
        resource_source = self.source[resource_start:resource_end]
        alliance_branch = (
            "LCLICK(278 + $current_resource_shift, 985)\n"
            "   WAITMS(4000)\n"
            "   IF($collecting_alliance_resource = 1)\n"
            "      // Check availability immediately after the Alliance search result loads.\n"
            "      GETSCREEN\n"
            "      $alliance_resource_entry_allowed = 0\n"
            "      IF($resource_account_is_r4 = 1)\n"
            "         $alliance_r4_cancel_color = PXL(283 + $current_resource_shift, 1008)\n"
            "         IF($alliance_r4_cancel_color ! 15726077)\n"
            "            $alliance_resource_entry_allowed = 1"
        )
        self.assertIn(alliance_branch, resource_source)
        non_r4_branch = (
            "      ELSE\n"
            "         $alliance_non_r4_cancel_color = PXL(380 + $current_resource_shift, 962)\n"
            "         IF($alliance_non_r4_cancel_color = 15726077)\n"
            "            $alliance_resource_entry_allowed = 1\n"
            "         END_IF\n"
            "      END_IF"
        )
        self.assertIn(non_r4_branch, resource_source)
        allowed_branch = (
            "IF($alliance_resource_entry_allowed = 1)\n"
            "         LCLICK(345 + $current_resource_shift, 945)\n"
            "         WAITMS(1500)\n"
            "         LCLICK(280 + $current_resource_shift, 985)\n"
            "         WAITMS(1500)\n"
            "      ELSE\n"
            "         back_button($current_resource_shift)\n"
            "         back_button($current_resource_shift)\n"
            "         $skip_current_resource_heroes = 1"
        )
        self.assertIn(allowed_branch, resource_source)

        all_start = self.source.index("SUB(collect_all_resources,")
        all_end = self.source.index("END_SUB", all_start)
        all_source = self.source[all_start:all_end]
        self.assertIn(
            'read_account_config_value($resource_collection_shift, "is_r4", "accounts", 0)',
            all_source,
        )
        self.assertIn("$resource_account_is_r4 = 0", all_source)
        self.assertIn("$resource_account_is_r4 = 1", all_source)
        self.assertIn(
            '$resource_is_r4_digits = STRFILTER($account_value_config, "1", 1)',
            all_source,
        )
        self.assertIn(
            "IF((STRLEN($account_value_config) = 1) & (STRLEN($resource_is_r4_digits) = 1))",
            all_source,
        )

        example_config = (
            Path(__file__).resolve().parents[1] / "countdown.example.ini"
        ).read_text(encoding="utf-8")
        for account_number in range(1, 7):
            self.assertIn(f"account{account_number}_is_r4=0", example_config)

    def test_resource_formation_layout_is_configurable_per_account(self) -> None:
        swipe_start = self.source.index("SUB(resource_formation_swipe_right,")
        swipe_end = self.source.index("END_SUB", swipe_start)
        swipe_source = self.source[swipe_start:swipe_end]
        self.assertEqual(
            swipe_source.count(
                "LDOWN(400 + $resource_formation_shift, 130)"
            ),
            2,
        )
        self.assertEqual(
            swipe_source.count("LUP(100 + $resource_formation_shift, 130)"),
            2,
        )
        for x in (300, 200, 100):
            self.assertEqual(
                swipe_source.count(f"MOVE({x} + $resource_formation_shift, 130)"),
                2,
            )
        self.assertIn("WAITMS(2000)", swipe_source)

        collect_start = self.source.index("SUB(collect_current_resource,")
        collect_end = self.source.index("END_SUB", collect_start)
        collect_source = self.source[collect_start:collect_end]
        rally_branch = collect_source[collect_source.index("IF($use_rally_heros_group = 1)"):]
        reservation = rally_branch.index("intel_check_rally_preset_reservation($current_resource_shift)")
        self.assertLess(reservation, rally_branch.index("rally_heros_group($current_resource_shift)"))
        self.assertIn("$skip_current_resource_heroes = 1", rally_branch)
        self.assertIn("resource_formation_swipe_right($current_resource_shift)", rally_branch)

        all_start = self.source.index("SUB(collect_all_resources,")
        all_end = self.source.index("END_SUB", all_start)
        all_source = self.source[all_start:all_end]
        self.assertIn(
            'read_account_config_value($resource_collection_shift, "is_new_formation", "resource_gathering", 0)',
            all_source,
        )
        self.assertIn(
            '$resource_new_formation_digits = STRFILTER($account_value_config, "12", 1)',
            all_source,
        )
        self.assertIn(
            "IF((STRLEN($account_value_config) = 1) & (STRLEN($resource_new_formation_digits) = 1))",
            all_source,
        )
        self.assertIn("$resource_is_new_formation = INT($account_value_config)", all_source)
        for layout, coordinates in ((1, (205, 265, 325, 385)), (2, (265, 325, 385, 440))):
            branch_start = all_source.index(f"IF($resource_is_new_formation = {layout})")
            branch = all_source[branch_start:all_source.index("END_IF", branch_start)]
            for resource, x in zip(("bread", "wood", "stone", "iron"), coordinates):
                self.assertIn(f"${resource}_heroes_x = {x}", branch)

        example_config = (
            Path(__file__).resolve().parents[1] / "countdown.example.ini"
        ).read_text(encoding="utf-8")
        for account_number in (1, 4, 5, 6):
            self.assertIn(f"account{account_number}_is_new_formation=2", example_config)
        for account_number in (2, 3):
            self.assertIn(f"account{account_number}_is_new_formation=1", example_config)

    def test_production_main_loop_has_no_resource_gathering_test_mode(self) -> None:
        self.assertNotIn("resource_gathering_test_mode", self.source)
        self.assertNotIn("run_resource_gathering_test", self.source)

        full_start = self.source.index("SUB(run_full_loop_actions)")
        main_source = self.source[full_start:self.source.index("END_SUB", full_start)]
        self.assertIn("wavebound_voyage_if_enabled", main_source)
        self.assertIn("run_all_without_rally()", main_source)
        self.assertNotIn("run_rally_for_enabled_accounts()", main_source)
        self.assertNotIn("run_priority_town_actions()", main_source)

    def test_account_config_migrates_legacy_left_right_keys(self) -> None:
        reader_start = self.source.index("SUB(read_account_config_value")
        reader_end = self.source.index("END_SUB", reader_start)
        reader_source = self.source[reader_start:reader_end]
        self.assertIn('$legacy_account_key = "left"', self.source)
        self.assertIn('$legacy_account_key = "right"', self.source)
        self.assertIn("$legacy_account_value_key", reader_source)
        self.assertIn("INIREAD", reader_source)

    def test_example_config_contains_all_six_account_keys_and_slots(self) -> None:
        example_config = (
            Path(__file__).resolve().parents[1] / "countdown.example.ini"
        ).read_text(encoding="utf-8")
        expected_slots = {1: 4, 2: 5, 3: 6, 4: 1, 5: 2, 6: 3}
        for account_number, slot in expected_slots.items():
            self.assertRegex(example_config, rf"(?m)^account{account_number}_enabled=[01]$")
            self.assertIn(f"account{account_number}_slot={slot}", example_config)
            self.assertIn(f"account{account_number}_remaining=", example_config)

    def test_training_uses_per_account_per_troop_max_flags(self) -> None:
        reader_start = self.source.index("SUB(read_training_is_max")
        reader_end = self.source.index("END_SUB", reader_start)
        reader_source = self.source[reader_start:reader_end]
        self.assertIn("resolve_account_context($training_max_shift)", reader_source)
        self.assertIn(
            'STRCONCAT($account_config_key, "_", $training_troop_key, "_is_max")',
            reader_source,
        )
        expected_validation_block = (
            '   $training_max_config = INIREAD("countdown.ini", '
            '$training_max_key, "training")\n'
            "   $training_max_value = $training_max_default\n"
            '   $training_max_digits = STRFILTER($training_max_config, "01", 1)\n'
            "   IF((STRLEN($training_max_config) = 1) & "
            "(STRLEN($training_max_digits) = 1))\n"
            "      $training_max_value = INT($training_max_config)\n"
            "   END_IF"
        )
        self.assertIn(expected_validation_block, reader_source)

        click_start = self.source.index("SUB(click_training_level_button")
        click_end = self.source.index("END_SUB", click_start)
        click_source = self.source[click_start:click_end]
        self.assertIn(
            "IF($training_level_is_max = 1)\n"
            "      LCLICK(330 + $training_level_shift, 630)\n"
            "   ELSE\n"
            "      LCLICK(380 + $training_level_shift, 610)",
            click_source,
        )

        training_start = self.source.index("SUB(training_troops_if_needed")
        training_end = self.source.index("END_SUB", training_start)
        training_source = self.source[training_start:training_end]
        self.assertIn("resolve_account_context($training_shift)", training_source)
        self.assertIn("$training_is_max_default = 1", training_source)
        self.assertIn("$training_account = $account_number", training_source)
        self.assertIn(
            "IF($training_account = 1)\n         $training_is_max_default = 0",
            training_source,
        )
        troops = ("infantry", "cavalry", "archer")
        for troop_index, troop in enumerate(troops):
            read_call = (
                f'read_training_is_max($training_shift, "{troop}", '
                "$training_is_max_default)"
            )
            read_index = training_source.index(read_call)
            assignment_index = training_source.index(
                f"${troop}_training_is_max = $training_max_value",
                read_index,
            )
            if troop_index + 1 < len(troops):
                next_read_index = training_source.index(
                    f'read_training_is_max($training_shift, "{troops[troop_index + 1]}",',
                    read_index,
                )
                self.assertLess(assignment_index, next_read_index)
            self.assertIn(
                f"training_process_row({(462, 520, 574)[troop_index]}, "
                f'${troop}_training_is_max)',
                training_source,
            )

        # This table is the acceptance-spec model. The exact CMS validation
        # block above connects these cases to the production source contract.
        def expected_training_max_from_spec(
            account_number: int, raw_value: str
        ) -> int:
            default = 0 if account_number == 1 else 1
            if len(raw_value) == 1 and raw_value in "01":
                return int(raw_value)
            return default

        fallback_scenarios = (
            (1, "", 0),
            (2, "", 1),
            (3, "", 1),
            (1, "invalid", 0),
            (2, "2", 1),
            (3, "01", 1),
            (1, "1", 1),
            (2, "0", 0),
            (3, "0", 0),
        )
        for account_number, raw_value, expected in fallback_scenarios:
            with self.subTest(account=account_number, raw_value=raw_value):
                self.assertEqual(
                    expected_training_max_from_spec(account_number, raw_value),
                    expected,
                )

        mixed_troop_config = {
            "infantry": "1",
            "cavalry": "0",
            "archer": "1",
        }
        self.assertEqual(
            {
                troop: expected_training_max_from_spec(1, raw_value)
                for troop, raw_value in mixed_troop_config.items()
            },
            {"infantry": 1, "cavalry": 0, "archer": 1},
        )

        example_config = (
            Path(__file__).resolve().parents[1] / "countdown.example.ini"
        ).read_text(encoding="utf-8")
        expected_max_state = {1: 0, 2: 1, 3: 1}
        for account_number, is_max in expected_max_state.items():
            for troop in ("infantry", "cavalry", "archer"):
                self.assertIn(
                    f"account{account_number}_{troop}_is_max={is_max}",
                    example_config,
                )

    def test_rally_hero_rejection_is_never_reported_as_error(self) -> None:
        self.assertNotIn('finish_town_action($auto_shift, "rally", "error")', self.source)
        self.assertNotIn('finish_town_action($force_shift, "rally", "error")', self.source)
        self.assertGreaterEqual(
            self.source.count('finish_town_action($auto_shift, "rally", "skipped")'),
            6,
        )
        self.assertGreaterEqual(
            self.source.count('finish_town_action($force_shift, "rally", "skipped")'),
            3,
        )

    def test_normal_rally_fallback_is_decided_per_account(self) -> None:
        helper_start = self.source.index("SUB(run_normal_rally_for_account")
        helper_end = self.source.index("END_SUB", helper_start)
        helper_source = self.source[helper_start:helper_end]

        elite_call = helper_source.index(
            "auto_elite_rebel_rally($normal_account_shift)"
        )
        terror_call = helper_source.index("auto_terror_rally($normal_account_shift)")
        self.assertLess(elite_call, terror_call)
        self.assertIn("IF($elite_rebel_rally_outcome = 1)", helper_source)
        self.assertIn(
            "IF(($elite_rebel_rally_outcome = 3) | ($elite_rebel_rally_outcome = 4) | ($elite_rebel_rally_outcome = 5))",
            helper_source,
        )
        self.assertIn("$normal_account_try_terror = 0", helper_source)
        self.assertIn("IF($normal_account_try_terror = 1)", helper_source)

        orchestrator_start = self.source.index("SUB(run_rally_for_enabled_accounts)")
        orchestrator_end = self.source.index("END_SUB", orchestrator_start)
        orchestrator_source = self.source[orchestrator_start:orchestrator_end]
        self.assertNotIn("update_elite_rebel_pending()", orchestrator_source)
        expected_accounts = ((1, 0), (2, 600), (3, 1200), (4, 0), (5, 600), (6, 1200))
        for account_number, shift in expected_accounts:
            account_guard = orchestrator_source.index(
                f"IF($account{account_number}_enabled = 1)"
            )
            account_call = orchestrator_source.index(
                f"run_scheduled_rally_for_account({account_number}, {shift})", account_guard
            )
            self.assertLess(account_guard, account_call)
        self.assertEqual(
            orchestrator_source.count("run_scheduled_rally_for_account("), 6
        )

    def test_elite_outcomes_preserve_success_blackout_and_hard_errors(self) -> None:
        elite_start = self.source.index("SUB(auto_elite_rebel_rally,")
        elite_end = self.source.index("END_SUB", elite_start)
        elite_source = self.source[elite_start:elite_end]

        for outcome in range(6):
            self.assertIn(f"$elite_rebel_rally_outcome = {outcome}", elite_source)
        self.assertIn("$last_elite_rebel_rally_succeeded = 1", elite_source)
        self.assertIn(
            'discord_status_task($auto_shift, "elite_rally", "success")',
            elite_source,
        )
        self.assertIn(
            'discord_status_task($auto_shift, "elite_rally", "error")',
            elite_source,
        )
        self.assertIn(
            'LOGWRITE("Auto Elite Rebel rally: outcome="', elite_source
        )

        failed_confirmation = elite_source.index(
            'LOGWRITE("Auto Elite Rebel rally: rally did not complete; counters unchanged; shift="'
        )
        failed_confirmation_end = elite_source.index(
            'finish_town_action($auto_shift, "rally", "skipped")',
            failed_confirmation,
        )
        failed_confirmation_source = elite_source[
            failed_confirmation:failed_confirmation_end
        ]
        self.assertIn("IF($rally_blackout_active = 1)", failed_confirmation_source)
        self.assertIn(
            "$elite_rebel_rally_outcome = 3", failed_confirmation_source
        )

    def test_rally_dispatch_respects_current_intel_completion(self) -> None:
        def subroutine(name: str) -> str:
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        gate = subroutine("check_rally_dispatch_allowed,")
        self.assertIn("intel_check_rally_preset_reservation($rally_gate_shift)", gate)
        self.assertIn("$rally_dispatch_allowed = 0", gate)
        eligible_elite = subroutine("check_elite_pending_for_account,")
        self.assertLess(eligible_elite.index("IF($intel_rally_preset_reserved = 0)"),
                        eligible_elite.index("$elite_rebel_pending = 1"))
        for name, shift, kind in (("auto_terror_rally", "auto", "terror_rally"),
                                  ("auto_elite_rebel_rally", "auto", "elite_rally"),
                                  ("force_terror_rally", "force", "terror_rally")):
            rally = subroutine(name + ",")
            self.assertLess(rally.index(f'check_rally_dispatch_allowed(${shift}_shift, "{kind}")'),
                            rally.index("prepare_town_action("))
            after_wilderness = rally[rally.index("check_wilderness_before_world_action("):]
            self.assertIn(f"IF($wilderness_world_action_allowed = 1)\n                     close_arrow_button(${shift}_shift)", after_wilderness)
        confirm = subroutine("confirm_rally_heroes_and_start,")
        self.assertLess(confirm.index("check_rally_dispatch_allowed("), confirm.index("LCLICK("))
        self.assertIn("($rally_dispatch_allowed = 1)", confirm)
        self.assertIn("(INT($_time_t / 60) = $rally_confirm_minute)", confirm)
        force_pending = subroutine("count_force_terror_pending_for_account,")
        self.assertIn("intel_check_rally_preset_reservation($force_pending_shift)", force_pending)
        self.assertIn("INC($force_terror_intel_blocked_count, 1)", force_pending)
        self.assertIn("INC($force_terror_eligible_account_count, 1)", force_pending)
        full = subroutine("run_full_loop_actions)")
        self.assertIn("run_all_without_rally()", full)
        self.assertNotIn("$force_wait_for_intel", self.source)

    def test_zero_terror_quota_reconciliation_and_daily_done_flag(self) -> None:
        def sub(name):
            start = self.source.index("SUB(" + name)
            return self.source[start:self.source.index("END_SUB", start)]

        auto = sub("auto_terror_rally,")
        self.assertIn('(($rally_remaining = 0) & ($rally_quota_confirmed ! 1))', auto)
        self.assertLess(auto.index('confirm_terror_reward_quota($auto_shift)'),
                        auto.index('perform_terror_rally($auto_shift)'))
        self.assertIn('IF(($reward_probe_continue = 1) & ($rally_remaining > 0))', auto)
        self.assertIn('write_account_config_value($auto_shift, "quota_confirmed", 0, "rally")', auto)
        confirm = sub("confirm_terror_reward_quota,")
        self.assertLess(confirm.index("search_terror_target($reward_confirm_shift)"),
                        confirm.index("LCLICK(425 + $reward_confirm_shift, 267)"))
        self.assertNotIn("LCLICK(279", confirm)
        self.assertIn('IF($reward_count = 0)\n                        write_account_config_value($reward_confirm_shift, "quota_confirmed", 1, "rally")', confirm)
        self.assertIn('write_account_config_value($reward_confirm_shift, "quota_confirmed", 0, "rally")', confirm)
        self.assertIn('LCLICK(525 + $reward_confirm_shift, 150)', confirm)
        self.assertIn('discord_recognition_error("rally_reward"', confirm)
        self.assertIn('"RALLY_QUOTA_CONFIRM"', self.trace_source)
        self.assertIn('"RALLY_DISPATCH"', self.trace_source)
        reset = sub("reset_rally_countdown_if_new_day)")
        self.assertIn('write_all_account_config_values("quota_confirmed", 0, "rally")', reset)
        self.assertIn('($resource_reward_confirmed = 1)', sub("check_force_resource_collection,"))

    def test_terror_quota_changes_only_after_confirmed_dispatch(self) -> None:
        terror_start = self.source.index("SUB(auto_terror_rally,")
        terror_end = self.source.index("END_SUB", terror_start)
        terror_source = self.source[terror_start:terror_end]

        success_guard = terror_source.index(
            "IF($terror_rally_confirmation_succeeded = 1)"
        )
        decrement = terror_source.index("INC($rally_remaining, -1)")
        write = terror_source.index(
            'write_account_config_value($auto_shift, "remaining", $rally_remaining, "rally")'
        )
        self.assertLess(success_guard, decrement)
        self.assertLess(decrement, write)
        self.assertEqual(terror_source.count("INC($rally_remaining, -1)"), 1)
        self.assertEqual(
            terror_source.count(
                'write_account_config_value($auto_shift, "remaining", $rally_remaining, "rally")'
            ),
            1,
        )
        self.assertIn("$last_terror_rally_succeeded = 1", terror_source)
        self.assertIn(
            'discord_status_task($auto_shift, "terror_rally", "success")',
            terror_source,
        )

    def test_force_and_blackout_guards_remain_in_scheduled_rally_flow(self) -> None:
        start = self.source.index("SUB(run_scheduled_rally_for_account,")
        flow = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("update_rally_blackout_status()", flow)
        self.assertLess(flow.index("IF($rally_blackout_active = 0)"), flow.index("select_account_for_actions("))
        self.assertLess(flow.index("intel_check_rally_preset_reservation("), flow.index("select_account_for_actions("))
        self.assertIn('($rally_schedule_remaining = 0) & ($account_config_value ! 1)', flow)
        start = self.source.index("SUB(run_normal_rally_for_account,")
        route = self.source[start:self.source.index("END_SUB", start)]
        self.assertLess(route.index("auto_elite_rebel_rally("), route.index("force_terror_rally("))
        self.assertIn('read_account_config_value($normal_account_shift, "countdown", "force_terror_rally", 0)', route)
        self.assertIn("auto_terror_rally($normal_account_shift)", route)

    def test_auto_join_reset_remains_enabled_during_force_rally(self) -> None:
        reset_start = self.source.index("SUB(reset_auto_join_rally_if_allowed")
        reset_end = self.source.index("END_SUB", reset_start)
        reset_source = self.source[reset_start:reset_end]

        guard_start = reset_source.index("IF($reset_auto_join_rally_enabled = 1)")
        guard_end = reset_source.index("END_IF", guard_start)
        guard_source = reset_source[guard_start:guard_end]
        outside_guard = (
            reset_source[:guard_start]
            + reset_source[guard_end + len("END_IF"):]
        )

        for action in (
            "LCLICK(150 + $auto_join_shift, 560)",
            "LCLICK(270 + $auto_join_shift, 1000)",
            "LCLICK(390 + $auto_join_shift, 895)",
            "LCLICK(520 + $auto_join_shift, 150)",
            "back_button($auto_join_shift)",
        ):
            self.assertIn(action, guard_source)
        self.assertNotIn("LCLICK(", outside_guard)
        self.assertNotIn("back_button(", outside_guard)
        self.assertNotIn("$force_terror_mode", reset_source)

        alliance_start = self.source.index("SUB(alliance_contribution_actions")
        alliance_end = self.source.index("END_SUB", alliance_start)
        alliance_source = self.source[alliance_start:alliance_end]
        reset_call = alliance_source.index(
            "reset_auto_join_rally_if_allowed($alliance_action_shift)"
        )
        final_chest_click = alliance_source.rindex(
            "LCLICK(276 + $alliance_action_shift, 205)", 0, reset_call
        )
        chest_back = alliance_source.index(
            "back_button($alliance_action_shift)", final_chest_click, reset_call
        )
        tech_call = alliance_source.index(
            "tech_button($alliance_action_shift)", reset_call
        )
        self.assertLess(final_chest_click, chest_back)
        self.assertLess(chest_back, reset_call)
        self.assertLess(reset_call, tech_call)

        run_account_start = self.source.index("SUB(run_account,")
        run_account_end = self.source.index("END_SUB", run_account_start)
        run_account_source = self.source[run_account_start:run_account_end]
        self.assertIn(
            "alliance_contribution_actions($account_shift)", run_account_source
        )

        run_all_start = self.source.index("SUB(run_all_without_rally)")
        run_all_end = self.source.index("END_SUB", run_all_start)
        run_all_source = self.source[run_all_start:run_all_end]
        for account_number, shift in (
            (1, 0),
            (2, 600),
            (3, 1200),
            (4, 0),
            (5, 600),
            (6, 1200),
        ):
            account_guard = run_all_source.index(
                f"IF($account{account_number}_enabled = 1)"
            )
            account_guard_end = run_all_source.index("END_IF", account_guard)
            account_call = run_all_source.index(f"run_account({shift})", account_guard)
            self.assertLess(account_guard, account_call)
            self.assertLess(account_call, account_guard_end)

        full_start = self.source.index("SUB(run_full_loop_actions)")
        main_source = self.source[full_start:self.source.index("END_SUB", full_start)]
        force_mode = main_source.index("$force_terror_mode = $force_terror_pending")
        normal_tasks = main_source.index("run_all_without_rally()", force_mode)
        self.assertLess(main_source.index("update_force_terror_pending()"), force_mode)
        self.assertLess(force_mode, normal_tasks)
        self.assertNotIn("run_rally_for_enabled_accounts()", main_source)

    def test_rally_blackout_uses_validated_config_with_current_defaults(self) -> None:
        blackout_start = self.source.index("SUB(update_rally_blackout_status)")
        blackout_end = self.source.index("END_SUB", blackout_start)
        blackout_source = self.source[blackout_start:blackout_end]

        self.assertIn("$rally_blackout_start_hour = 20", blackout_source)
        self.assertIn("$rally_blackout_start_minute = 0", blackout_source)
        self.assertIn("$rally_blackout_end_hour = 23", blackout_source)
        self.assertIn("$rally_blackout_end_minute = 0", blackout_source)
        self.assertIn("$rally_blackout_start_total_minutes = 1200", blackout_source)
        self.assertIn("$rally_blackout_end_total_minutes = 1380", blackout_source)
        self.assertIn(
            'INIREAD("countdown.ini", "blackout_start_hour", "rally")',
            blackout_source,
        )
        self.assertIn(
            'INIREAD("countdown.ini", "blackout_start_minute", "rally")',
            blackout_source,
        )
        self.assertIn(
            'INIREAD("countdown.ini", "blackout_end_hour", "rally")',
            blackout_source,
        )
        self.assertIn(
            'INIREAD("countdown.ini", "blackout_end_minute", "rally")',
            blackout_source,
        )
        self.assertIn(
            'STRFILTER($rally_blackout_start_config, "0123456789", 1)',
            blackout_source,
        )
        self.assertIn(
            'STRFILTER($rally_blackout_start_minute_config, "0123456789", 1)',
            blackout_source,
        )
        self.assertIn(
            'STRFILTER($rally_blackout_end_minute_config, "0123456789", 1)',
            blackout_source,
        )
        self.assertIn("STRLEN($rally_blackout_start_config) <= 2", blackout_source)
        self.assertIn(
            "STRLEN($rally_blackout_start_minute_config) <= 2",
            blackout_source,
        )
        self.assertIn("STRLEN($rally_blackout_end_config) <= 2", blackout_source)
        self.assertIn(
            "STRLEN($rally_blackout_end_minute_config) <= 2",
            blackout_source,
        )
        self.assertIn("$configured_rally_blackout_start_hour <= 23", blackout_source)
        self.assertIn("$configured_rally_blackout_start_minute <= 59", blackout_source)
        self.assertIn("$configured_rally_blackout_end_hour <= 23", blackout_source)
        self.assertIn("$configured_rally_blackout_end_minute <= 59", blackout_source)
        self.assertIn(
            "$configured_rally_blackout_start_total_minutes ! $configured_rally_blackout_end_total_minutes",
            blackout_source,
        )
        self.assertIn(
            'IF(STRLEN($rally_blackout_start_minute_config) = 0)\n'
            '      $rally_blackout_start_minute_config = "0"',
            blackout_source,
        )
        self.assertIn(
            'IF(STRLEN($rally_blackout_end_minute_config) = 0)\n'
            '      $rally_blackout_end_minute_config = "0"',
            blackout_source,
        )

        def parse_blackout_config(start_hour, start_minute, end_hour, end_minute):
            default = (20, 0, 23, 0)
            start_minute = start_minute or "0"
            end_minute = end_minute or "0"
            raw_values = (start_hour, start_minute, end_hour, end_minute)
            if any(
                not value
                or len(value) > 2
                or any(character not in "0123456789" for character in value)
                for value in raw_values
            ):
                return default

            parsed = tuple(int(value) for value in raw_values)
            parsed_start_hour, parsed_start_minute, parsed_end_hour, parsed_end_minute = parsed
            if not (
                0 <= parsed_start_hour <= 23
                and 0 <= parsed_start_minute <= 59
                and 0 <= parsed_end_hour <= 23
                and 0 <= parsed_end_minute <= 59
            ):
                return default
            if (
                (parsed_start_hour * 60) + parsed_start_minute
                == (parsed_end_hour * 60) + parsed_end_minute
            ):
                return default
            return parsed

        validation_scenarios = (
            (("20", "30", "23", "15"), (20, 30, 23, 15)),
            (("05", "07", "06", "09"), (5, 7, 6, 9)),
            (("21", "", "22", ""), (21, 0, 22, 0)),
            (("20", "", "23", "15"), (20, 0, 23, 15)),
            (("20", "59", "21", "00"), (20, 59, 21, 0)),
            (("20", "60", "23", "00"), (20, 0, 23, 0)),
            (("23", "59", "24", "00"), (20, 0, 23, 0)),
            (("", "00", "23", "00"), (20, 0, 23, 0)),
            (("20", "x", "23", "00"), (20, 0, 23, 0)),
            (("020", "00", "23", "00"), (20, 0, 23, 0)),
            (("20", "15", "20", "15"), (20, 0, 23, 0)),
            (("20", "15", "20", "45"), (20, 15, 20, 45)),
            (("23", "30", "06", "15"), (23, 30, 6, 15)),
        )
        for raw_config, expected in validation_scenarios:
            with self.subTest(raw_config=raw_config):
                self.assertEqual(parse_blackout_config(*raw_config), expected)

    def test_rally_blackout_supports_same_day_and_overnight_ranges(self) -> None:
        blackout_start = self.source.index("SUB(update_rally_blackout_status)")
        blackout_end = self.source.index("END_SUB", blackout_start)
        blackout_source = self.source[blackout_start:blackout_end]

        self.assertIn(
            "$rally_blackout_current_total_minutes = ($_time_h * 60) + $_time_m",
            blackout_source,
        )
        self.assertIn(
            "($rally_blackout_current_total_minutes >= $rally_blackout_start_total_minutes) & ($rally_blackout_current_total_minutes < $rally_blackout_end_total_minutes)",
            blackout_source,
        )
        self.assertIn(
            "($rally_blackout_current_total_minutes >= $rally_blackout_start_total_minutes) | ($rally_blackout_current_total_minutes < $rally_blackout_end_total_minutes)",
            blackout_source,
        )
        self.assertNotIn("(($_time_h < 20) | ($_time_h >= 23))", self.source)

        def is_blackout(hour, minute, start_hour, start_minute, end_hour, end_minute):
            current = (hour * 60) + minute
            start = (start_hour * 60) + start_minute
            end = (end_hour * 60) + end_minute
            if start < end:
                return start <= current < end
            return current >= start or current < end

        scenarios = (
            ((20, 29, 20, 30, 23, 15), False),
            ((20, 30, 20, 30, 23, 15), True),
            ((23, 14, 20, 30, 23, 15), True),
            ((23, 15, 20, 30, 23, 15), False),
            ((23, 30, 23, 30, 6, 15), True),
            ((6, 14, 23, 30, 6, 15), True),
            ((6, 15, 23, 30, 6, 15), False),
            ((20, 14, 20, 15, 20, 45), False),
            ((20, 15, 20, 15, 20, 45), True),
            ((20, 45, 20, 15, 20, 45), False),
        )
        for arguments, expected in scenarios:
            with self.subTest(arguments=arguments):
                self.assertEqual(is_blackout(*arguments), expected)

    def test_every_rally_flow_rechecks_configured_blackout(self) -> None:
        for sub_name in (
            "confirm_rally_heroes_and_start",
            "auto_terror_rally",
            "auto_elite_rebel_rally",
            "run_scheduled_rally_for_account",
            "force_terror_rally",
        ):
            sub_start = self.source.index(f"SUB({sub_name}")
            sub_end = self.source.index("END_SUB", sub_start)
            sub_source = self.source[sub_start:sub_end]
            self.assertIn("update_rally_blackout_status()", sub_source)
            self.assertIn("$rally_blackout_active", sub_source)

    def test_rally_phase_visits_each_enabled_account_once_without_batch_wait(self) -> None:
        start = self.source.index("SUB(run_rally_for_enabled_accounts)")
        phase = self.source[start:self.source.index("END_SUB", start)]
        accounts = ((1, 0), (2, 600), (3, 1200), (4, 0), (5, 600), (6, 1200))
        indices = [phase.index(f"run_scheduled_rally_for_account({n}, {shift})") for n, shift in accounts]
        self.assertEqual(indices, sorted(indices))
        self.assertEqual(phase.count("run_scheduled_rally_for_account("), 6)
        self.assertIn("update_force_terror_pending()", phase)
        self.assertIn("reset_rally_countdown_if_new_day()", phase)
        self.assertNotIn("WHILE(", phase)
        self.assertNotIn("WAIT(60)", phase)
        pending_start = self.source.index("SUB(update_force_terror_pending)")
        pending = self.source[pending_start:self.source.index("END_SUB", pending_start)]
        for n, shift in accounts:
            self.assertIn(f"IF($account{n}_enabled = 1)\n      set_account_context({n}, {shift})\n      count_force_terror_pending_for_account({shift})", pending)

    def test_scheduled_main_loop_keeps_distinct_phases_and_one_checklist(self) -> None:
        main = self.source[self.source.rindex("WHILE(1)"):]
        self.assertNotIn("WAIT(60)", main)
        self.assertIn("WAIT(1)", main[main.index("// No work is enabled."):])
        self.assertIn('STRCONCAT($_time_t, "_", $_ms, "_", $discord_run_sequence)', main)
        self.assertIn('IF($loop_cycle_open = 0)', main)
        self.assertEqual(main.count("discord_status_start_run()"), 1)
        self.assertIn('IF($loop_kind = "daily")\n         run_priority_town_actions()', main)
        self.assertIn('IF($loop_kind = "rally")\n         run_rally_for_enabled_accounts()', main)
        self.assertIn('IF($loop_kind = "normal")\n         run_full_loop_actions()', main)
        self.assertIn('IF($loop_intel_pending = 1)\n            run_intel_for_enabled_accounts()', main)
        self.assertIn('IF($loop_merchant_pending = 1)\n            run_merchant_for_enabled_accounts()', main)
        self.assertIn('IF($loop_schedule_step > STRLEN($loop_schedule))\n         loop_finalize_cycle()', main)
        self.assertLess(main.index("load_enabled_accounts()"), main.index("loop_read_pending()"))
        self.assertLess(main.index("loop_read_pending()"), main.index("loop_select_kind()"))
        full_start = self.source.index("SUB(run_full_loop_actions)")
        full = self.source[full_start:self.source.index("END_SUB", full_start)]
        self.assertIn("run_all_without_rally()", full)
        self.assertIn('INIWRITE("countdown.ini", "run_count", $script_run_count, "script")', full)
        self.assertNotIn("run_rally_for_enabled_accounts()", full)
        self.assertNotIn("training_debug_begin(", main)
        self.assertNotIn("training_debug_finish()", main)
        self.assertNotIn("training_clear_disabled_evidence()", self.source)
        self.assertNotIn("training_reset_deadlines()", self.source)

    def test_special_loop_uses_pending_markers_and_no_special_checklist(self) -> None:
        def routine(name: str) -> str:
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        pending = routine("loop_read_pending")
        self.assertIn("intel_read_current_window()", pending)
        self.assertIn("merchant_read_window()", pending)
        self.assertIn('STRCONCAT("_window", $intel_window, "_done_cycle")', pending)
        self.assertIn('loop_has_pending_account("nomadic_merchant", "_done_cycle", $local_daily_cycle)', pending)
        select = routine("loop_select_kind")
        self.assertIn('$loop_schedule_now = "IRDIRMF"', select)
        self.assertIn('IF(($_time_h >= 9) & ($_time_h < 11))\n      $loop_schedule_now = "DDDDDIRF"', select)
        self.assertIn('IF(($_time_h >= 11) & ($_time_h < 17))\n      $loop_schedule_now = "IDFR"', select)
        self.assertIn('IF($_time_h = 17)\n      $loop_schedule_now = "IRDFIR"', select)
        self.assertIn('IF(($_time_h >= 18) | ($_time_h < 3))\n      $loop_schedule_now = "MIRDFIR"', select)
        self.assertIn('STRCUT($loop_schedule, $loop_schedule_step, 1)', select)
        self.assertIn('loop_finalize_cycle()', select)
        for sub in ("discord_status_task", "discord_status_block_account"):
            self.assertIn("($special_loop_active = 0)", routine(sub))
        self.assertNotIn("$special_loop_active", routine("discord_status_town_error"))

    def test_intel_special_drains_only_progressing_accounts(self) -> None:
        def routine(name: str) -> str:
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        run = routine("run_intel_for_enabled_accounts)")
        self.assertLess(run.index("WHILE(($intel_batch_cancelled = 0)"), run.index("intel_run_batch(1,"))
        self.assertLess(run.index("intel_run_batch(1,"), run.index("intel_run_batch(4,"))
        for account in range(1, 7):
            self.assertIn(f'$intel_account{account}_visited = ""', run)
            self.assertIn(f"$intel_drain_account{account} = $intel_batch_next{(account - 1) % 3 + 1}", run)
        consume = routine("intel_consume_account,")
        self.assertLess(consume.index("intel_check_visited()"), consume.index("intel_run_mission("))
        self.assertIn("$intel_drain_progress = 1", consume)
        self.assertIn("($intel_drain_failed = 0)", consume)
        self.assertIn('($intel_queue_count = 0) & ($intel_queue_status = "ok")', consume)
        self.assertIn("($intel_empty_confirmed = 1)", consume)
        self.assertIn("intel_visit_current()", consume)
        context = routine("intel_visit_current)")
        self.assertIn("intel_batch_alert_check_enabled($intel_account)", context)
        self.assertIn("intel_batch_alert_check_enabled($intel_visit_peer)", context)
        self.assertIn("$intel_visit_cancelled = 1", context)

    def test_merchant_window_uses_own_start_and_daily_cutoff(self) -> None:
        def routine(name: str) -> str:
            start = self.source.index(f"SUB({name})")
            return self.source[start:self.source.index("END_SUB", start)]

        window = routine("merchant_read_window")
        self.assertIn('INIREAD("countdown.ini", "start_hour", "nomadic_merchant")', window)
        self.assertIn('INIREAD("countdown.ini", "start_minute", "nomadic_merchant")', window)
        self.assertIn('$merchant_hour_text = "18"', window)
        self.assertIn("$merchant_start_minutes = 1080", window)
        self.assertIn("$merchant_current_minutes < 540", window)
        self.assertNotIn("rally", window)
        batch = routine("merchant_check_batch")
        self.assertIn("merchant_read_window()", batch)
        self.assertIn("$merchant_window_open = 0", batch)
        self.assertIn("$local_daily_cycle ! $merchant_cycle", batch)
        self.assertIn("$merchant_start_minutes ! $merchant_batch_start_minutes", batch)
        self.assertIn("merchant_check_batch()", routine("merchant_check_account"))
        entry = routine("run_merchant_for_enabled_accounts")
        self.assertIn("$merchant_batch_start_minutes = $merchant_start_minutes", entry)
        self.assertLess(entry.index("$merchant_window_open = 1"), entry.index("merchant_run_batch(1"))

    def test_merchant_purchase_uses_light_guard_and_board_refresh_keeps_regions(self) -> None:
        def subroutine(name: str) -> str:
            start = self.source.index(f"SUB({name})")
            return self.source[start:self.source.index("END_SUB", start)]

        purchase = subroutine("merchant_purchase_snapshot")
        self.assertIn('merchant_live_guard()\n            $merchant_post_guard_age = $_ms - $merchant_request_ms\n            merchant_check_transaction()', purchase)
        self.assertNotIn("merchant_check_live_regions()", purchase)
        self.assertNotIn("merchant_verify_buy_popup()", purchase)
        self.assertIn("merchant_verify_buy_popup()", subroutine("merchant_probe_currency"))
        self.assertIn("merchant_check_live_regions()", subroutine("merchant_consume"))
        guard = subroutine("merchant_live_guard")
        self.assertIn("$merchant_guard_index <= 3", guard)

    def test_merchant_subroutine_parameters_stay_local(self) -> None:
        # Clickermann destroys a SUB's formal parameters upon return.
        routines = {
            name: (re.findall(r"\$\w+", parameters), body)
            for name, parameters, body in re.findall(
                r"^SUB\((merchant_\w+)([^\n)]*)\)\n(.*?)^END_SUB$",
                self.source, re.M | re.S,
            )
        }
        for owner, (parameters, _) in routines.items():
            for parameter in parameters:
                for caller, (_, body) in routines.items():
                    if caller != owner:
                        self.assertNotRegex(body, re.escape(parameter) + r"\b",
                                            f"{parameter} from {owner} used by {caller}")
        for caller in ("merchant_read_result", "merchant_purchase_snapshot"):
            self.assertIn(
                '$merchant_offer_section = STRCONCAT("offer", $merchant_offer_index)'
                '\n', routines[caller][1],
            )
            self.assertIn('merchant_read_offer($merchant_offer_section)', routines[caller][1])

    def test_training_visit_attempts_daily_skill_before_red_rows(self) -> None:
        def subroutine(name: str) -> str:
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        visit = subroutine("training_troops_if_needed")
        steps = ("training_open_list()", "training_try_master_barracks()", "training_read_red_rows()")
        positions = [visit.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(visit.count("training_try_master_barracks()"), 1)
        self.assertNotIn("training_try_master_barracks()", subroutine("training_process_row"))
        skill = subroutine("training_try_master_barracks")
        self.assertNotIn("PXL(", skill)
        steps = [
            "LCLICK(328 + $training_shift, 462)",
            "capture_town_view($training_shift)",
            "LCLICK(283 + $training_shift, 375)",
            'INIWRITE("countdown.ini", $training_master_key, $training_master_cycle, "training")',
            "training_open_list()",
        ]
        positions = [skill.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))

    def test_training_reads_three_red_indicators_from_one_arrow_capture(self) -> None:
        def routine(name: str) -> str:
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        open_list = routine("training_open_list")
        self.assertIn("($training_arrow_open = 0)", open_list)
        order = ("prepare_town_action(", "open_arrow_button(", "arrow_town_tab(", "GETSCREEN")
        self.assertEqual([open_list.index(step) for step in order], sorted(open_list.index(step) for step in order))
        # One initial capture; at most one additional capture to restore a wrong scroll position.
        self.assertEqual(open_list.count("GETSCREEN"), 2)
        self.assertIn("training_check_top_layout()", open_list)
        self.assertIn("scroll_to_top($training_shift)", open_list)
        self.assertIn("training_abort_list()", open_list)
        rows = routine("training_read_red_rows")
        self.assertEqual(rows.count("PXL("), 3)
        self.assertNotIn("GETSCREEN", rows)
        for y in (462, 520, 574):
            self.assertIn(f"PXL(328 + $training_shift, {y}) = $ui_color_red", rows)
        visit = routine("training_troops_if_needed")
        self.assertEqual(visit.count("training_read_red_rows()"), 1)
        self.assertEqual(visit.count("training_open_list()"), 1)

    def test_training_in_game_action_reads_bottom_then_restores_top(self) -> None:
        def routine(name: str) -> str:
            start = self.source.index(f"SUB({name})")
            return self.source[start:self.source.index("END_SUB", start)]

        observe = routine("training_check_in_game_actions")
        steps = ("training_observe_tech()", "scroll_to_bottom($training_shift)", "GETSCREEN", "training_observe_master()", "training_publish_actions()", "scroll_to_top($training_shift)", "training_check_top_layout()")
        self.assertEqual([observe.index(step) for step in steps], sorted(observe.index(step) for step in steps))
        for name, check in (
            ("training_observe_tech", "PXL(329 + $training_shift, 666) = $ui_color_red"),
            ("training_observe_master", "PXL(66 + $training_shift, 690) = 9099789"),
        ):
            source = routine(name)
            self.assertEqual(source.count("PXL("), 1)
            self.assertIn(check, source)
            self.assertNotIn("GETSCREEN", source)
            self.assertNotIn("training_find_header", source)
            self.assertNotIn("training_check_town_tab", source)
        self.assertIn("IF($training_scroll_count = 4)", observe)
        self.assertNotIn("$training_tab_ready", observe)
        publish = routine("training_publish_actions")
        self.assertIn('($training_tech_episode ! "none") | ($training_master_episode ! "none")', publish)
        self.assertEqual(publish.count("discord_status_execute_hidden("), 1)

    def test_training_rechecks_ready_row_when_list_reopened(self) -> None:
        start = self.source.index("SUB(training_process_row,")
        process = self.source[start:self.source.index("END_SUB", start)]
        self.assertLess(process.index("training_open_list()"), process.index("PXL("))
        self.assertLess(process.index("PXL("), process.index("LCLICK("))
        self.assertIn("PXL(328 + $training_shift, $training_row_y) = $ui_color_red", process)
        self.assertLess(process.index("$training_arrow_open = 0"), process.index("back_button("))
        start = self.source.index("SUB(training_troops_if_needed,")
        visit = self.source[start:self.source.index("END_SUB", start)]
        for troop, y in (("infantry", 462), ("cavalry", 520), ("archer", 574)):
            self.assertIn(f"IF(($training_flow_ok = 1) & (${troop}_training_available = 1))", visit)
            self.assertIn(f"training_process_row({y}, ${troop}_training_is_max)", visit)

    def test_training_closes_only_remaining_open_list_and_finishes_town(self) -> None:
        start = self.source.index("SUB(training_troops_if_needed,")
        visit = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("IF($training_arrow_open = 1)\n               close_arrow_button($training_shift)", visit)
        self.assertEqual(visit.count("close_arrow_button("), 1)
        self.assertLess(visit.index("close_arrow_button("), visit.index('finish_town_action($training_shift, "training", "success")'))
        self.assertIn('finish_town_action($training_shift, "training", "skipped")', visit)
        self.assertIn('discord_status_task($training_shift, "training", "skipped")', visit)

    def test_training_runtime_never_launches_timer_detector_or_uses_deadlines(self) -> None:
        self.assertNotIn("training_scan_hidden.vbs", self.source)
        self.assertNotIn("training_timer_unread", self.source)
        self.assertNotIn("$training_request_sequence", self.source)
        self.assertNotIn("SUB(training_update_deadline", self.source)
        self.assertNotIn("SUB(training_confirm_tentative", self.source)
        self.assertNotIn("SUB(training_check_clock_basis", self.source)

    def test_rally_blackout_keys_are_in_example_config(self) -> None:
        scripts_dir = Path(__file__).resolve().parents[1]
        example_config = (scripts_dir / "countdown.example.ini").read_text(
            encoding="utf-8"
        )
        readme = (scripts_dir / "README.md").read_text(encoding="utf-8")

        self.assertIn("blackout_start_hour=20", example_config)
        self.assertIn("blackout_start_minute=0", example_config)
        self.assertIn("blackout_end_hour=23", example_config)
        self.assertIn("blackout_end_minute=0", example_config)
        self.assertIn("blackout_start_hour=20", readme)
        self.assertIn("blackout_start_minute=30", readme)
        self.assertIn("blackout_end_hour=23", readme)
        self.assertIn("blackout_end_minute=15", readme)

    def test_resource_collection_tracks_real_dispatches(self) -> None:
        self.assertIn("$resource_hero_confirmation_succeeded = 0", self.source)
        self.assertIn("$resource_hero_confirmation_succeeded = 1", self.source)
        self.assertIn("$resource_collection_dispatched_count = 0", self.source)
        self.assertIn("IF($resource_collection_dispatched_count > 0)", self.source)
        self.assertIn(
            'finish_town_action($resource_collection_shift, "collect_resources", "skipped")',
            self.source,
        )

    def test_search_swipes_twice_then_waits_two_seconds(self) -> None:
        for sub_name, start_x, end_x in (
            ("search_swipe_left", 500, 100),
            ("search_swipe_right", 40, 440),
        ):
            swipe_start = self.source.index(f"SUB({sub_name}")
            swipe_end = self.source.index("END_SUB", swipe_start)
            swipe_source = self.source[swipe_start:swipe_end]
            self.assertEqual(
                swipe_source.count(f"LDOWN({start_x} + $shift, 740)"),
                2,
            )
            self.assertEqual(
                swipe_source.count(f"LUP({end_x} + $shift, 740)"),
                2,
            )
            self.assertTrue(swipe_source.rstrip().endswith("WAITMS(2000)"))

    def test_gathering_buff_runs_only_when_status_color_does_not_match(self) -> None:
        buff_start = self.source.index("SUB(reset_gathering_speed_buff_if_enabled")
        buff_end = self.source.index("END_SUB", buff_start)
        buff_source = self.source[buff_start:buff_end]
        self.assertIn(
            'read_account_config_value($gathering_buff_shift, "enabled", "reset_buff_gathering_speed"',
            buff_source,
        )
        self.assertIn(
            "IF($account_config_value = 1)",
            buff_source,
        )
        self.assertIn(
            "IF($gathering_buff_status_color ! 9099789)",
            buff_source,
        )
        self.assertIn(
            "PXL(133 + $gathering_buff_shift, 515)",
            buff_source,
        )
        self.assertIn(
            "LCLICK(133 + $gathering_buff_shift, 515)",
            buff_source,
        )
        self.assertNotIn(
            "IF($gathering_buff_status_color = 9099789)",
            buff_source,
        )

    def test_gathering_buff_stops_when_navigation_leaves_it_in_town(self) -> None:
        start = self.trace_source.index("SUB(reset_gathering_speed_buff_if_enabled,")
        source = self.trace_source[start:self.trace_source.index("END_SUB", start)]
        profile = source.index("LCLICK(28 + $gathering_buff_shift, 140)")
        buff_list = source.index("LCLICK(420 + $gathering_buff_shift, 125)")
        reset = source.index("PXL(133 + $gathering_buff_shift, 515)")
        for before, after, message in (
            (profile, buff_list, "Profile did not open; still in Town"),
            (buff_list, reset, "Returned to Town after opening buff list"),
        ):
            segment = source[before:after]
            capture = segment.index("capture_town_view($gathering_buff_shift)")
            self.assertLess(segment.index("WAITMS(5000)"), capture)
            branch = segment[segment.index("IF($town_view_ready = 1)", capture):segment.index("ELSE", capture)]
            self.assertIn(message, branch)
            self.assertIn('finish_town_action($gathering_buff_shift, "reset_gathering_buff", "warning")', branch)
            self.assertNotIn("LCLICK(", branch)
            self.assertNotIn("back_button(", branch)
        self.assertEqual(source.count("capture_town_view($gathering_buff_shift)"), 2)
        self.assertNotIn("GETSCREEN", source)

    def test_resource_collection_can_run_in_alliance_only_mode(self) -> None:
        collect_start = self.source.index("SUB(collect_all_resources")
        collect_end = self.source.index("END_SUB", collect_start)
        collect_source = self.source[collect_start:collect_end]
        self.assertIn(
            'INIREAD("countdown.ini", "enable_collect_all_resources", "resource_gathering")',
            collect_source,
        )
        self.assertIn(
            'INIWRITE("countdown.ini", "enable_collect_all_resources", 1, "resource_gathering")',
            collect_source,
        )
        self.assertIn("IF($enable_collect_all_resources = 1)", collect_source)
        self.assertIn("$current_resource_type = $alliance_resource_type", collect_source)
        self.assertIn(
            "IF(($enable_collect_all_resources = 1) & ($force_collect_resource_enable = 1)",
            collect_source,
        )

    def test_intel_unconfirmed_stamina_rechecks_town_without_dispatch(self) -> None:
        start = self.source.index("SUB(intel_prepare_account,")
        prepare = self.source[start:self.source.index("END_SUB", start)]
        branch = prepare[prepare.index("IF(($stamina_ready = 0)"):]
        self.assertLess(branch.index('$intel_navigation = "unknown"'), branch.index("intel_return_to_town()"))
        self.assertIn('intel_record_pending("stamina_unconfirmed"', branch)
        self.assertNotIn("intel_open_map()", branch)
        start = self.source.index("SUB(recover_town_view,")
        recovery = self.source[start:self.source.index("END_SUB", start)]
        self.assertEqual(recovery.count("switch_between_world_and_town_button("), 2)
        self.assertEqual(recovery.count("back_button("), 2)
        self.assertGreater(recovery.index("smart_recover_town_view("), recovery.rindex("capture_town_view("))

    def test_intel_retries_town_before_opening_and_does_not_repeat_recovery(self) -> None:
        start = self.source.index("SUB(intel_open_map)")
        opening = self.source[start:self.source.index("END_SUB", start)]
        wait = opening.index("WAITMS(1500)")
        retry = opening.index("capture_town_view($intel_shift)", wait)
        recovery = opening.index("recover_town_view($intel_shift)", retry)
        switch = opening.index("switch_between_world_and_town_button($intel_shift)", recovery)
        self.assertLess(wait, retry)
        self.assertLess(retry, recovery)
        self.assertLess(recovery, switch)
        self.assertIn('$intel_town_retry_result = "retry_ready"', opening)
        self.assertIn('$intel_town_retry_result = "recovered"', opening)
        self.assertIn("$intel_open_cleanup_done = 1", opening)
        start = self.source.index("SUB(intel_prepare_account,")
        prepare = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("IF($intel_open_cleanup_done = 0)\n                        intel_return_to_town()", prepare)

    def test_intel_opens_only_after_verified_town_transition(self) -> None:
        start = self.source.index("SUB(intel_open_map)")
        opening = self.source[start:self.source.index("END_SUB", start)]
        capture = opening.index("capture_town_view($intel_shift)")
        switch = opening.index("switch_between_world_and_town_button($intel_shift)")
        click = opening.index("LCLICK(520 + $intel_shift, 710)")
        self.assertLess(capture, switch)
        self.assertIn('IF($town_view_ready = 0)', opening[capture:switch])
        self.assertIn('WAITMS(1000)', opening[switch:click])
        self.assertIn('town_world_label($intel_shift)', opening[switch:click])
        self.assertIn('intel_mark_retry_selection("world_switch_failed")', opening[switch:click])
        self.assertIn('intel_check_reopened_map()', opening[click:])

    def test_intel_pin_clicks_require_fresh_target_verification(self) -> None:
        for name, target in (("intel_run_mission", "$intel_kind, $intel_x, $intel_y"),
                             ("intel_confirm_mission", "$intel_confirm_kind, $intel_confirm_x, $intel_confirm_y")):
            start = self.source.index(f"SUB({name},")
            source = self.source[start:self.source.index("END_SUB", start)]
            verify = source.index(f"intel_verify_mission_with_retry({target})")
            gate = source.index("IF($intel_target_verified = 1)", verify)
            click = source.index("LCLICK(", gate)
            self.assertIn("intel_read_map_color()", source[click:])
            self.assertNotIn("LCLICK($intel_confirm_x, $intel_confirm_y)", source)
        start = self.source.index("SUB(intel_verify_mission,")
        verify_source = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('INIREAD($intel_verify_source_file, "pixel_count", $intel_verify_section) = "8"', verify_source)
        self.assertIn('$intel_verify_index <= 8', verify_source)
        self.assertEqual(verify_source.count("GETSCREEN"), 1)
        self.assertIn("PXL($intel_pixel_x, $intel_pixel_y)", verify_source)
        self.assertNotIn("EXECUTE(", verify_source)

    def test_intel_retry_is_bounded_and_keeps_verified_completion(self) -> None:
        def routine(name: str) -> str:
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]
        verify = routine("intel_verify_mission,")
        self.assertIn("WHILE($intel_verify_index <= 8)", verify)
        self.assertIn('"signature_metadata_invalid"', verify)
        self.assertIn('"signature_pixel_unread"', verify)
        retry = routine("intel_verify_mission_with_retry,")
        self.assertEqual(retry.count("WAITMS(1000)"), 1)
        self.assertIn("intel_map_color_from_screen()", retry)
        self.assertIn("$intel_mission_rescan = 1", retry)
        consume = routine("intel_consume_account,")
        self.assertIn("($intel_rescan_used = 0)", consume)
        self.assertIn("$intel_rescan_used = 1", consume)
        self.assertIn('INT(INIREAD("countdown.ini", $intel_run_done_key, "intel")) = $intel_run_cycle', consume)
        self.assertIn('"|reason=completed"', consume)
        mission = routine("intel_run_mission,")
        self.assertLess(mission.index("LCLICK($intel_x, $intel_y)"), mission.index('LOGWRITE("[INTEL] Mission; account="'))
        self.assertEqual(mission.count("rally_heros_group($intel_shift)"), 1)
        self.assertEqual(mission.count("intel_check_heroes()"), 2)
        self.assertIn('$intel_mission_context_lost = 1', mission)

    def test_intel_live_verify_is_limited_to_map_mismatch_and_preserves_queue(self) -> None:
        def routine(name: str) -> str:
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]
        retry = routine("intel_verify_mission_with_retry,")
        self.assertIn('IF($intel_live_verify_used = 0)', retry)
        self.assertIn('intel_try_live_verify($intel_retry_kind, $intel_retry_x, $intel_retry_y)', retry)
        live = routine("intel_try_live_verify,")
        self.assertIn('intel_live_verify_check_context()', live)
        self.assertIn('intel_check_visited_target($intel_live_target_kind, $intel_live_x, $intel_live_y)', live)
        self.assertIn('intel_verify_mission($intel_live_target_kind, $intel_live_x, $intel_live_y)', live)
        proof = routine("intel_verify_mission,")
        self.assertIn('intel_map_color_from_screen()', proof)
        self.assertIn('intel_live_verify_check_context()', proof)
        self.assertIn('($intel_target_verified = 1) & ($intel_verify_uses_live_proof = 1)', retry)
        self.assertNotIn('$intel_queue_file =', live)
        self.assertNotIn('$intel_queue_index =', live)
        self.assertNotIn('LCLICK(', live)
        consume = routine("intel_consume_account,")
        self.assertIn('$intel_item_x - $intel_shift + 1000', consume)
        self.assertIn('$intel_item_y + 1000', consume)

    def test_intel_reports_only_invalid_or_zero_actionable_queue(self) -> None:
        start = self.source.index("SUB(intel_consume_account,")
        consume = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('IF(($intel_batch_failure_reported = 0) & ($intel_needs_scan = 1) & ($intel_result_ready = 1) & (($intel_queue_ready = 0) | ($intel_queue_count = 0)))\n      intel_report_recognition()', consume)
        self.assertIn("WHILE(($intel_queue_index <= $intel_queue_count) & ($intel_continue = 1))", consume)

    def test_intel_retries_failed_selection_and_checks_empty_result(self) -> None:
        prepare_start = self.source.index("SUB(intel_prepare_account,")
        prepare_source = self.source[prepare_start:self.source.index("END_SUB", prepare_start)]
        self.assertLess(prepare_source.index("intel_invalidate_window_selection()"),
                        prepare_source.index("select_account_slot_for_actions("))
        self.assertIn('intel_mark_retry_selection("town_precheck")', prepare_source)
        retry_start = self.source.index("SUB(intel_mark_retry_selection,")
        retry_source = self.source[retry_start:self.source.index("END_SUB", retry_start)]
        for account in range(1, 7):
            self.assertIn(f"$intel_account{account}_reselect = 1", retry_source)
        consume_start = self.source.index("SUB(intel_consume_account,")
        consume_source = self.source[consume_start:self.source.index("END_SUB", consume_start)]
        empty_start = consume_source.index('IF(($intel_needs_scan = 1) & ($intel_queue_count = 0) & ($intel_queue_status = "ok"))')
        self.assertLess(empty_start, consume_source.index("intel_read_map_color()"))
        self.assertIn('INIREAD($intel_queue_file, "empty_map_green", "diagnostics")', consume_source)
        self.assertIn('INIREAD($intel_queue_file, "empty_map_white", "diagnostics")', consume_source)
        self.assertIn('(($intel_empty_scan_green = "9099789") | ($intel_empty_scan_white = STRCONCAT("", $ui_color_white))) & ($intel_map_color_ready = 1)', consume_source)
        self.assertIn('intel_mark_retry_selection("empty_map_unconfirmed")', consume_source)
        self.assertIn("$intel_empty_confirmed = 1", consume_source)

    def test_force_gathering_requires_local_time_and_finished_rally_quotas(self) -> None:
        start = self.source.index("SUB(check_force_resource_collection,")
        gate = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("($_time_h >= 2)", gate)
        self.assertIn("($force_terror_mode = 0)", gate)
        self.assertIn('INIREAD("countdown.ini", "force_collect_resource_enable", "resource_gathering")', gate)
        self.assertIn('INIREAD("countdown.ini", "enable_collect_all_resources", "resource_gathering")', gate)
        self.assertLess(gate.index("reset_rally_countdown_if_new_day()"),
                        gate.index('read_account_config_value($force_resource_shift, "remaining", "rally", -1)'))
        self.assertIn('read_account_config_value($force_resource_shift, "countdown", "force_terror_rally", 0)', gate)
        self.assertIn('($resource_rally_remaining = 0) & (STRCONCAT("n", $account_value_config) = "n0")', gate)
        self.assertNotIn('"elite_rebel"', gate)
        start = self.source.index("SUB(confirm_resource_heroes_and_start,")
        confirmation = self.source[start:self.source.index("END_SUB", start)]
        self.assertLess(confirmation.index("IF($use_rally_heros_group = 1)"),
                        confirmation.index("check_force_resource_collection($resource_confirm_shift)"))
        self.assertLess(confirmation.index("check_force_resource_collection($resource_confirm_shift)"),
                        confirmation.index("LCLICK(439 + $resource_confirm_shift, 988)"))
        self.assertIn("($force_resource_collection_allowed = 1)", confirmation)

    def test_pending_intel_reserves_only_extra_rally_gathering_preset(self) -> None:
        collect_start = self.source.index("SUB(collect_all_resources,")
        collect_source = self.source[collect_start:self.source.index("END_SUB", collect_start)]
        four_resources = collect_source.index("WHILE($current_resource_type <= 4)")
        quota = collect_source.index("check_force_resource_collection($resource_collection_shift)")
        reservation = collect_source.index("intel_check_rally_preset_reservation($resource_collection_shift)")
        dispatch = collect_source.index("$use_rally_heros_group = 1")
        self.assertLess(four_resources, quota)
        self.assertLess(quota, reservation)
        self.assertLess(reservation, dispatch)
        self.assertIn("IF($intel_rally_preset_reserved = 0)", collect_source[reservation:dispatch])
        reserve_start = self.source.index("SUB(intel_check_rally_preset_reservation,")
        reserve_source = self.source[reserve_start:self.source.index("END_SUB", reserve_start)]
        self.assertIn("intel_read_current_window()", reserve_source)
        self.assertIn("resolve_account_context($intel_reservation_shift)", reserve_source)
        self.assertIn('STRCONCAT("account", $account_number, "_window", $intel_window, "_done_cycle")', reserve_source)
        self.assertIn("IF($intel_reservation_done_cycle ! $intel_cycle)", reserve_source)
        confirm_start = self.source.index("SUB(confirm_resource_heroes_and_start,")
        confirm_source = self.source[confirm_start:self.source.index("END_SUB", confirm_start)]
        self.assertIn("IF($use_rally_heros_group = 1)", confirm_source)
        self.assertIn("INT($_time_t / 60) ! $resource_confirm_minute", confirm_source)
        self.assertLess(confirm_source.index("intel_check_rally_preset_reservation($resource_confirm_shift)"),
                        confirm_source.index("LCLICK(439 + $resource_confirm_shift, 988)"))
        self.assertIn("($intel_rally_preset_reserved = 0)", confirm_source)
        window_start = self.source.index("SUB(intel_current_window)")
        window_source = self.source[window_start:self.source.index("END_SUB", window_start)]
        self.assertIn("intel_read_current_window()", window_source)

    def test_daily_reset_rotates_alliance_resource_type(self) -> None:
        reset_start = self.source.index("SUB(reset_rally_countdown_if_new_day")
        reset_end = self.source.index("END_SUB", reset_start)
        reset_source = self.source[reset_start:reset_end]
        self.assertIn(
            '$previous_alliance_resource_type = INT(INIREAD("countdown.ini", "alliance_resource_type", "resource_gathering"))',
            reset_source,
        )
        self.assertIn("($previous_alliance_resource_type >= 4)", reset_source)
        self.assertIn("$next_alliance_resource_type = 1", reset_source)
        self.assertIn("INC($next_alliance_resource_type, 1)", reset_source)
        self.assertIn(
            'INIWRITE("countdown.ini", "alliance_resource_type", $next_alliance_resource_type, "resource_gathering")',
            reset_source,
        )
        self.assertNotIn(
            'INIWRITE("countdown.ini", "alliance_resource_type", 0, "resource_gathering")',
            reset_source,
        )

    def test_warning_is_only_emitted_from_post_action_recovery(self) -> None:
        finish_start = self.source.index("SUB(finish_town_action")
        finish_end = self.source.index("END_SUB", finish_start)
        finish_source = self.source[finish_start:finish_end]
        warning_index = finish_source.index(
            'discord_status_task($town_finish_shift, $town_finish_key, "warning")'
        )
        post_check_index = finish_source.index("recover_town_view($town_finish_shift)")
        self.assertGreater(warning_index, post_check_index)
        self.assertEqual(finish_source.count('"warning"'), 1)

    def test_task_status_is_snapshotted_before_async_notifier_launch(self) -> None:
        task_start = self.source.index("SUB(discord_status_task")
        task_end = self.source.index("END_SUB", task_start)
        task_source = self.source[task_start:task_end]
        snapshot_index = task_source.index("INIWRITE($discord_event_file")
        launch_index = task_source.index("discord_status_execute_hidden($discord_status_params)")
        self.assertLess(snapshot_index, launch_index)

    def test_fountain_uses_correlated_daily_row_and_preserves_both_claims(self) -> None:
        policy = self.source[self.source.index("SUB(daily_row_policy)"):self.source.index("END_SUB", self.source.index("SUB(daily_row_policy)"))]
        self.assertIn('($daily_key = "fountain_of_life") & (($daily_button = "claim") | ($daily_button = "arrow"))', policy)
        start = self.source.index("SUB(daily_handle_row)")
        handler = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('daily_uint($daily_section, "x", 1920)', handler)
        self.assertIn('daily_uint($daily_section, "y", 1080)', handler)
        self.assertLess(handler.index('daily_live_guards("result")'), handler.index("daily_live_guards($daily_section)"))
        self.assertLess(handler.index("daily_live_guards($daily_section)"), handler.index("LCLICK($daily_x, $daily_y)"))
        fountain = handler[handler.index('IF($daily_key = "fountain_of_life")'):]
        self.assertLess(fountain.index("big_fountain_claim($daily_shift)"), fountain.index("small_fountain_claim($daily_shift)"))
        self.assertLess(fountain.index("small_fountain_claim($daily_shift)"), fountain.index("daily_destination_back()"))


    def test_daily_actions_verify_hide_completed_checkbox_before_reading_rows(self) -> None:
        def routine(name):
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        checkbox = routine("ensure_complete_missions_visible,")
        verification = checkbox.index("daily_read_panel()")
        selected = checkbox.index("($daily_tab_selected = 1)", verification)
        pixel = checkbox.index("PXL(327 + $completed_missions_shift, 690)", selected)
        toggle = checkbox.index("hide_show_complete_missions($completed_missions_shift)", pixel)
        recheck = checkbox.index("daily_read_panel()", toggle)
        self.assertIn("= 10021174", checkbox[pixel:toggle])
        self.assertIn("($daily_context_ok = 1) & ($complete_missions_checkbox_color = 10021174)", checkbox[recheck:])
        self.assertEqual(checkbox.count("hide_show_complete_missions($completed_missions_shift)"), 1)
        self.assertIn("LCLICK(326 + $mission_toggle_shift, 686)", routine("hide_show_complete_missions,"))
        opening = routine("daily_open_list)")
        self.assertIn('($daily_context_ok = 1) & ($town_action_allowed = 1) & ($daily_closed_badge = 1)', opening)
        self.assertLess(opening.index("open_arrow_button($daily_shift)"), opening.index("arrow_daily_tab($daily_shift)"))
        self.assertLess(opening.index("arrow_daily_tab($daily_shift)"), opening.index("ensure_complete_missions_visible($daily_shift)"))
        self.assertIn("($daily_checked = 0) & ($daily_checkbox_attempted = 0)", opening)
        self.assertLess(opening.index("ensure_complete_missions_visible($daily_shift)"), opening.index("daily_anchor()"))
        self.assertIn("IF($daily_checked = 1)", opening)
        visit = routine("daily_list_pass,")
        self.assertEqual(visit.count("daily_scan($daily_pass)"), 1)
        self.assertIn('($daily_match = 1) & (INIREAD($daily_file, "checkbox", "result") = "checked")', visit)
        self.assertNotIn("checkbox_x", visit)
        self.assertNotIn("checkbox_y", visit)
        self.assertNotIn("LCLICK(", visit)
        self.assertIn('($daily_pass = "top") & ($daily_order_y >= $daily_previous_y)', visit)
        self.assertIn('($daily_pass = "bottom") & ($daily_order_y <= $daily_previous_y)', visit)
        self.assertNotIn("hide_show_complete_missions(", visit)

    def test_daily_scroll_and_close_use_fresh_native_panel_verification(self) -> None:
        def routine(name):
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        panel = routine("daily_read_panel)")
        self.assertIn("GETSCREEN", panel)
        self.assertIn("PXL(327 + $daily_shift, 690) = 10021174", panel)
        self.assertIn('$daily_arrow_state = "unknown"', panel)
        self.assertIn('$daily_arrow_state = "open"', panel)
        self.assertIn('$daily_arrow_state = "closed"', panel)
        self.assertIn("PXL(24 + $daily_shift, 431) = $ui_color_red", panel)
        self.assertIn('$daily_closed_badge = 1\n         $daily_arrow_state = "closed"', panel)
        self.assertIn('IF($daily_arrow_requested = 1)', panel)
        self.assertNotIn("daily_panel_sample", panel)
        scroll = routine("daily_anchor)")
        move = scroll.index("MOVE(36 + $daily_shift, 460)")
        self.assertLess(scroll.index("daily_read_panel()"), move)
        loop = scroll[scroll.index("WHILE("):]
        self.assertNotIn("WHEELUP", scroll)
        self.assertIn('IF($daily_pass = "top")\n         // Opening Daily selects the default top position.\n         $daily_list_open = 1', scroll)
        self.assertLess(loop.index("daily_read_panel()"), loop.index("WHEELDOWN(2)"))
        self.assertIn("IF(($daily_tab_selected = 1) & ($daily_checked = 1))", loop)
        self.assertIn("$daily_scroll < 4", loop)
        finish = routine("daily_finish_panel,")
        self.assertLess(finish.index("daily_read_panel()"), finish.index("close_arrow_button($daily_shift)"))
        close = finish.index("close_arrow_button($daily_shift)")
        self.assertIn('($daily_arrow_state = "open")', finish[:close])
        self.assertIn('$daily_arrow_requested = 1', finish[:close])
        self.assertIn("daily_read_panel()", finish[close:])
        self.assertIn('IF($daily_arrow_state = "open")', finish[close:])
        self.assertIn("daily_block_navigation()", finish)
        self.assertNotIn("daily_live_guards(", finish)
        visit = routine("daily_visit,")
        self.assertIn('IF(($daily_arrow_state ! "open") & ($daily_closed_badge = 0))', visit)
        self.assertIn('IF(($daily_no_pending = 0) & (($daily_mode = "full") | ($daily_gourmet_allowed = 1)))', visit)
        entry = routine("daily_open_list)")
        self.assertLess(entry.index('($daily_closed_badge = 1)'), entry.index("open_arrow_button("))
        self.assertIn("$daily_no_pending = 1", entry)
        self.assertIn('IF(($daily_pass_ok = 0) & ($daily_context_ok = 1) & ($daily_scan_exhausted = 0))', visit)
        self.assertIn('daily_finish_panel("daily", "skipped")', visit)

    def test_daily_failed_or_empty_scan_closes_then_retries_once(self) -> None:
        start = self.source.index("SUB(daily_list_pass,")
        body = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("$daily_scan_attempt < 2", body)
        self.assertIn("IF($daily_count > 0)", body)
        scan = body.index("daily_scan($daily_pass)")
        close = body.index('daily_finish_panel("daily", "skipped")', scan)
        recheck = body.index("daily_read_panel()", close)
        retry = body.index('$daily_checkbox_attempted = 0', recheck)
        self.assertLess(scan, close)
        self.assertLess(close, recheck)
        self.assertLess(recheck, retry)
        self.assertIn("IF($daily_closed_badge = 0)", body[recheck:retry])
        self.assertIn('daily_notify_failure("retry_failed")', body)
        self.assertIn("$daily_scan_exhausted = 1", body)
        scan_start = self.source.index("SUB(daily_scan,")
        scan_body = self.source[scan_start:self.source.index("END_SUB", scan_start)]
        self.assertIn('(($daily_scan_attempt >= 2) | ($daily_stage = "refine"))', scan_body)


    def test_online_reward_closes_completed_mission_after_correlated_claim(self) -> None:
        start = self.source.index("SUB(online_reward,")
        reward = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('daily_visit($online_reward_shift, "full")', reward)
        start = self.source.index("SUB(run_priority_town_actions)")
        priority = self.source[start:self.source.index("END_SUB", start)]
        self.assertEqual(priority.count("online_reward("), 6)
        start = self.source.index("SUB(daily_handle_row)")
        handler = self.source[start:self.source.index("END_SUB", start)]
        reward_body = handler[handler.index('IF($daily_key = "online_reward")'):]
        claim = reward_body.index("daily_destination_click(280, 393, 3000)")
        dismiss = reward_body.index("daily_destination_click(477, 176, 3000)")
        close = reward_body.index("daily_destination_click(10, 240, 1500)")
        self.assertLess(claim, dismiss)
        self.assertLess(dismiss, close)
        self.assertLess(close, reward_body.index("daily_finish_panel($daily_key, $daily_body_status)"))


    def test_daily_entry_uses_task_specific_waits_and_not_destination_arrow_state(self) -> None:
        start = self.source.index("SUB(daily_handle_row)")
        handler = self.source[start:self.source.index("END_SUB", start)]
        entry = handler[handler.index("LCLICK($daily_x, $daily_y)"):]
        self.assertIn('IF($daily_key = "online_reward")\n               $daily_entry_wait = 3000', entry)
        self.assertIn('IF($daily_key = "fountain_of_life")\n               $daily_entry_wait = 6000', entry)
        self.assertIn('IF($daily_key = "journey_supplies")\n               $daily_entry_wait = 2000', entry)
        self.assertIn('($daily_action = "enter") & ($daily_entry_open = 0)', entry)
        self.assertNotIn('$daily_arrow_state = "unknown"', entry)
        self.assertLess(entry.index("WAITMS($daily_entry_wait)"), entry.index("daily_destination_click(280, 393, 3000)"))
        self.assertIn("daily_journey_destination()", entry)
        self.assertIn("daily_pet_destination()", entry)

    def test_refine_exit_never_uses_generic_recovery(self) -> None:
        start = self.source.index("SUB(daily_refine_exit)")
        exit_body = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("daily_destination_back()", exit_body)
        self.assertIn("capture_town_view($daily_shift)", exit_body)
        self.assertIn("$daily_refine_back_count < 2", exit_body)
        self.assertIn('daily_notify_failure("refine_exit_failed")', exit_body)
        self.assertIn("daily_block_account()", exit_body)
        self.assertNotIn("recover_town_view(", exit_body)
        self.assertNotIn("finish_town_action(", exit_body)
        self.assertNotIn("LCLICK(", exit_body)
        start = self.source.index("SUB(daily_handle_row)")
        handler = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("$daily_refine_entered = 1\n                  daily_refine_destination()\n                  daily_refine_exit()", handler)
        self.assertIn("IF(($daily_context_ok = 1) & ($daily_refine_entered = 0))\n               daily_finish_panel", handler)

    def test_pet_adventure_checks_correlated_entry_and_claims_three_times(self) -> None:
        self.assertEqual(discord_status.TASK_LABELS["pet_adventure"], "Pet Adventure")
        start = self.source.index("SUB(daily_row_policy)")
        policy = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('($daily_key = "pet_adventure") & ($daily_button = "arrow")', policy)
        start = self.source.index("SUB(daily_pet_destination)")
        pet = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("PXL(525 + $daily_shift, 950)", pet)
        self.assertIn("$daily_pet_claim_index < 3", pet)
        self.assertLess(pet.index("daily_check_context()"), pet.index("claim_and_hunt_all($daily_shift)"))
        self.assertLess(pet.index("claim_and_hunt_all($daily_shift)"), pet.index("IF($daily_pet_ally = $ui_color_red)"))
        for point in ("500, 975, 1500", "410, 270, 1500", "285, 865, 3000"):
            self.assertIn(f"daily_destination_click({point})", pet)
        self.assertEqual(pet.count("daily_destination_click(525, 208, 1500)"), 2)
        claim_start = self.source.index("SUB(claim_and_hunt_all")
        claim = self.source[claim_start:self.source.index("END_SUB", claim_start)]
        self.assertIn("LCLICK(290 + $pet_adventure_claim_shift, 965)", claim)


    def test_truegold_only_uses_verified_refinement_layout_and_configured_count(self) -> None:
        start = self.source.index("SUB(daily_refine_destination)")
        refine = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('daily_scan("refine")', refine)
        self.assertIn('INIREAD($daily_file, "layout", "result")', refine)
        self.assertIn('INIREAD($daily_file, "refine_state", "result")', refine)
        self.assertIn('($daily_layout = "basic") & ($daily_refine_y = 945)', refine)
        self.assertIn('$daily_refine_y = 640', refine)
        self.assertIn('$daily_refine_x = 280 + $daily_shift', refine)
        self.assertIn('$daily_refine_state = "disabled"', refine)
        loop = refine[refine.index("WHILE(($daily_refine_index"):]
        self.assertLess(loop.index('daily_live_guards("result")'), loop.index("LCLICK($daily_refine_x, $daily_refine_y)"))
        self.assertLess(loop.index("daily_refine_allowed()"), loop.index("LCLICK($daily_refine_x, $daily_refine_y)"))
        self.assertIn("$daily_refine_limit ! $daily_refine_count", loop)
        self.assertIn("$daily_refine_cycle ! $local_daily_cycle", loop)
        self.assertIn("$daily_refine_index < $daily_refine_limit", loop)
        self.assertIn("$daily_refine_retry < 2", loop)
        self.assertIn('daily_scan("refine")', loop)
        self.assertIn("$daily_refine_new_layout = $daily_layout", loop)
        self.assertIn("$daily_refine_new_x = $daily_refine_x", loop)
        self.assertIn("$daily_refine_new_y = $daily_refine_y", loop)
        self.assertNotIn("truegold_crucible_remaining", refine)


    def test_journey_supplies_enters_only_correlated_claim_row(self) -> None:
        start = self.source.index("SUB(daily_row_policy)")
        policy = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('($daily_key = "journey_supplies") & ($daily_button = "claim")', policy)
        start = self.source.index("SUB(daily_journey_destination)")
        journey = self.source[start:self.source.index("END_SUB", start)]
        self.assertLess(journey.index("daily_destination_click(440, 60, 2000)"), journey.index("daily_destination_click(440, 475, 2000)"))
        self.assertLess(journey.index("daily_destination_click(440, 475, 2000)"), journey.index("daily_destination_back()"))


    def test_journey_supplies_idle_flow_is_configured_per_account(self) -> None:
        start = self.source.index("SUB(daily_visit,")
        visit = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('read_account_config_value($daily_shift, "idle_realm_journey", "journey_supplies", 0)', visit)
        start = self.source.index("SUB(daily_journey_destination)")
        journey = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('($daily_idle = 1) & (STRPOS($daily_seen, "|realm_journey|") = 0)', journey)
        self.assertIn("daily_idle_realm()", journey)
        start = self.source.index("SUB(daily_idle_realm)")
        idle = self.source[start:self.source.index("END_SUB", start)]
        points = ("470, 520, 10000", "490, 960, 1500", "480, 595, 1500", "290, 695, 1500")
        indices = [idle.index(f"daily_destination_click({point})") for point in points]
        self.assertEqual(indices, sorted(indices))
        self.assertLess(indices[-1], idle.index("daily_destination_back()"))
        example_config = (Path(__file__).resolve().parents[1] / "countdown.example.ini").read_text(encoding="utf-8")
        for account_number in range(1, 7):
            self.assertIn(f"account{account_number}_idle_realm_journey=0", example_config)


    def test_nested_subroutine_parameters_do_not_overlap(self) -> None:
        # Clickermann clears the callee's parameters when its SUB returns.
        # Sharing a parameter name with any reachable child therefore destroys
        # the caller's value, even if both were passed the same argument.
        subroutines = {
            name: (set(re.findall(r"\$\w+", params)), body)
            for name, params, body in re.findall(
                r"^SUB\((\w+)([^\n]*)\)\s*\n(.*?)^END_SUB",
                self.trace_source, re.MULTILINE | re.DOTALL,
            )
        }
        self.assertIn("check_stamina", subroutines)
        self.assertIn("read_stamina", subroutines)
        children = {
            name: set(re.findall(r"^\s*(\w+)\(", body, re.MULTILINE)) & subroutines.keys()
            for name, (_, body) in subroutines.items()
        }
        self.assertIn("read_stamina", children["check_stamina"])
        self.assertIn("perform_wavebound_voyage", children["wavebound_voyage_if_enabled"])
        for name, (params, _) in subroutines.items():
            seen = set()
            pending = list(children[name])
            while pending:
                child = pending.pop()
                if child in seen:
                    continue
                seen.add(child)
                self.assertFalse(params & subroutines[child][0], f"{name} calls {child} with overlapping parameters")
                pending.extend(children[child] - seen)

    def test_stamina_popup_flow_for_rally_intel_and_gourmet(self) -> None:
        def subroutine(name: str) -> str:
            start = self.source.index(f"SUB({name},")
            return self.source[start:self.source.index("END_SUB", start)]

        self.assertIn("LCLICK(25 + $stamina_popup_shift, 110)", subroutine("open_stamina_popup"))
        self.assertIn("LCLICK(525 + $stamina_popup_shift, 145)", subroutine("close_stamina_popup"))
        check = subroutine("check_stamina")
        self.assertLess(check.index("open_stamina_popup("), check.index("read_stamina("))
        self.assertLess(check.index("read_stamina("), check.index("close_stamina_popup("))
        read = subroutine("read_stamina")
        self.assertEqual(read.count("GETSCREEN"), 1)
        self.assertLess(read.index("GETSCREEN"), read.index("PXL(180 + $stamina_read_shift, 255)"))
        self.assertIn("IF($stamina_color = 9165325)", read)
        for name in ("auto_terror_rally", "auto_elite_rebel_rally", "intel_prepare_account"):
            flow = subroutine(name)
            self.assertIn("check_stamina(", flow)
            self.assertIn("$stamina_ready = 1", flow)
        self.assertNotIn("49702", self.source)
        force = subroutine("force_terror_rally")
        self.assertEqual(force.count("read_stamina($force_shift)"), 1)
        self.assertEqual(force.count("open_stamina_popup($force_shift)"), 1)
        self.assertEqual(force.count("close_stamina_popup($force_shift)"), 1)
        self.assertLess(force.index("read_stamina("), force.index("prepare_force_terror_rally("))
        self.assertLess(force.index("prepare_force_terror_rally("), force.index("close_stamina_popup("))
        self.assertIn("(($stamina_ready = 1) | ($force_stamina_refilled = 1))", force)
        refill = subroutine("prepare_force_terror_rally")
        self.assertEqual(refill.count("LCLICK(460 + $gourmet_feast_shift, 580)"), 2)
        self.assertNotIn("open_stamina_popup(", refill)
        self.assertNotIn("close_stamina_popup(", refill)
        start = self.source.index("SUB(daily_gourmet_eligibility)")
        gourmet = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("($_time_h = 8) | ($_time_h = 20)", gourmet)
        self.assertNotIn("check_stamina(", gourmet)
        self.assertIn('$daily_mode = "gourmet_low_stamina"', gourmet)
        meal = subroutine("claim_gourmet_after_stamina")
        self.assertIn("IF($stamina_ready = 0)", meal)
        self.assertIn('daily_visit($stamina_gourmet_shift, "gourmet_low_stamina")', meal)
        self.assertLess(meal.index("IF($daily_gourmet_claimed = 1)"), meal.index("check_stamina($stamina_gourmet_shift)"))
        for name in ("auto_terror_rally", "auto_elite_rebel_rally", "force_terror_rally", "intel_prepare_account"):
            flow = subroutine(name)
            self.assertLess(flow.index("check_stamina("), flow.index("claim_gourmet_after_stamina("))

    def test_gourmet_uses_verified_home_stamina_popup_instead_of_daily_row_click(self) -> None:
        start = self.source.index("SUB(daily_gourmet_from_home)")
        claim = self.source[start:self.source.index("END_SUB", start)]
        close_arrow = claim.index("close_arrow_button($daily_shift)")
        town = claim.index("capture_town_view($daily_shift)")
        start_popup = claim.index("open_stamina_popup($daily_shift)")
        claim_click = claim.index("LCLICK(460 + $daily_shift, 370)")
        close_popup = claim.index("close_stamina_popup($daily_shift)")
        self.assertEqual([close_arrow, town, start_popup, claim_click, close_popup],
                         sorted([close_arrow, town, start_popup, claim_click, close_popup]))
        self.assertIn("IF($town_view_ready = 1)", claim[town:start_popup])
        self.assertIn("$daily_gourmet_claimed = 1", claim[close_popup:])
        self.assertIn('daily_notify_failure("gourmet_town_unconfirmed")', claim)
        self.assertNotIn("recover_town_view(", claim)
        start = self.source.index("SUB(daily_handle_row)")
        handler = self.source[start:self.source.index("END_SUB", start)]
        branch = handler[handler.index('IF($daily_action = "gourmet_home")'):handler.index("LCLICK($daily_x, $daily_y)")]
        self.assertIn('daily_gourmet_from_home()\n         END_IF\n         IF($daily_action = "enter")', branch)

    def test_daily_full_pass_warns_independently_of_truegold_and_restricts_gourmet_pass(self) -> None:
        start = self.source.index("SUB(daily_row_policy)")
        policy = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('($daily_key = "gourmet") & ($daily_button = "claim") & ($daily_gourmet_allowed = 1)', policy)
        full = policy.index('IF($daily_mode = "full")')
        warning = policy.index('($daily_key = "super_refinement_discount") | ($daily_key = "ancient_trial")')
        refine = policy.index('($daily_key = "truegold") & ($daily_button = "arrow")')
        self.assertLess(full, warning)
        self.assertLess(warning, refine)
        self.assertIn('$daily_action = "warn"', policy[warning:refine])
        self.assertIn("daily_refine_allowed()", policy[refine:])
        start = self.source.index("SUB(daily_refine_allowed)")
        allowed = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('INIREAD("countdown.ini", "enabled", "truegold_crucible")', allowed)
        self.assertIn('INIREAD("countdown.ini", "refine_clicks", "truegold_crucible")', allowed)
        self.assertNotIn('"run_count"', allowed)
        self.assertNotIn('"remaining"', allowed)
        start = self.source.index("SUB(run_time_sensitive_actions_before_rally,")
        timed = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('daily_visit($timed_action_shift, "gourmet")', timed)
        example = ConfigParser()
        example.read(Path(__file__).resolve().parents[1] / "countdown.example.ini", encoding="utf-8")
        self.assertEqual(example.getint("truegold_crucible", "refine_clicks"), 7)
        self.assertEqual(example.getint("daily", "alert_start_hour"), 20)


    def test_mobilization_uses_six_guard_pixels_and_resumes_second_card(self) -> None:
        def routine(name):
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        click = routine("mobilization_personal_click)")
        guards = routine("mobilization_personal_guards,")
        self.assertIn("mobilization_personal_guards(1)", click)
        self.assertIn("$mob_guard_index <= 6", guards)
        self.assertEqual(1, guards.count("PXL("))
        self.assertIn('IF(($mob_guard_ok = 1) & ($mob_guard_live = 1))', guards)
        self.assertNotIn("mobilization_personal_regions", self.source)
        self.assertIn("[MOBILIZATION] Guard mismatch", guards)
        self.assertIn("[MOBILIZATION] Click held", click)
        failed = routine("mobilization_personal_card_failed)")
        self.assertIn('$mob_visit_card = 2\n         $mob_resume_attempts = 0\n         $mob_phase = "resume"', failed)
        self.assertIn('$mob_reason = "unexpected_personal_detail"', failed)
        self.assertIn('$mob_phase = "exit"', failed)
        consume = routine("mobilization_personal_consume)")
        resume = consume[consume.index('IF($mob_stage = "resume")'):consume.index('IF($mob_stage = "exit")')]
        self.assertIn('$mob_action = "ready"', resume)
        self.assertIn('$mob_phase = "board"', resume)
        self.assertIn('$mob_resume_attempts >= 3', resume)
        target = routine("mobilization_personal_target)")
        resume_target = target[target.index('IF(($mob_stage = "resume")'):target.index('IF(($mob_stage = "exit")')]
        self.assertIn('$mob_action = "close"', resume_target)
        self.assertNotIn('$mob_local_target_x = 35', resume_target)
        next_card = routine("mobilization_personal_next_card)")
        self.assertIn('$mob_visit_card = 2\n      $mob_phase = "board"', next_card)

    def test_mobilization_claims_completed_card_and_never_accepts(self) -> None:
        def routine(name):
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        target = routine("mobilization_personal_target)")
        self.assertIn('($mob_action = "claim") & ($mob_reason = "completed_personal")', target)
        self.assertIn("$mob_target_y = 644 + $mob_board_y", target)
        self.assertNotIn('$mob_action = "accept"', target)
        self.assertNotIn("$mob_local_target_x = 402", target)
        card = routine("mobilization_personal_consume)")
        claim = card[card.index('IF($mob_action = "claim")'):card.index('IF(($mob_action = "open") | ($mob_action = "inspect"))')]
        self.assertEqual(1, claim.count("mobilization_personal_click()"))
        self.assertNotIn("mobilization_personal_scan(", claim)
        self.assertIn("mobilization_personal_next_card()", claim)
        self.assertIn("mobilization_personal_card_failed()", claim)

    def test_mobilization_inspects_only_upper_panel_and_checks_refresh_reason(self) -> None:
        start = self.source.index("SUB(mobilization_personal_target)")
        target = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('($mob_action = "inspect") & ($mob_reason = "unclassified_personal") & ($mob_target_y = 604 + $mob_board_y)', target)
        self.assertIn('($mob_action = "refresh") & (($mob_reason = "excluded_family") | ($mob_reason = "exact_nonkeep"))', target)
        start = self.source.index("SUB(mobilization_personal_consume)")
        card = self.source[start:self.source.index("END_SUB", start)]
        inspect = card[card.index('IF(($mob_action = "open") | ($mob_action = "inspect"))'):]
        self.assertLess(inspect.index("mobilization_personal_click()"), inspect.index('$mob_phase = "detail"'))

    def test_mobilization_skips_cooldown_before_external_scan(self) -> None:
        start = self.source.index("SUB(mobilization_personal_cooldown,")
        cooldown = self.source[start:self.source.index("END_SUB", start)]
        self.assertLess(cooldown.index("mobilization_personal_context()"), cooldown.index("GETSCREEN"))
        self.assertEqual(6, cooldown.count("PXL("))
        for point in (
            "PXL(25 + $mob_shift, 208)",
            "PXL(90 + $mob_cooldown_dx, 605 + $mob_board_y)",
            "PXL(215 + $mob_cooldown_dx, 610 + $mob_board_y)",
            "PXL(85 + $mob_cooldown_dx, 699 + $mob_board_y)",
            "PXL(117 + $mob_cooldown_dx, 614 + $mob_board_y)",
            "PXL(120 + $mob_cooldown_dx, 622 + $mob_board_y)",
        ):
            self.assertIn(point, cooldown)
        self.assertIn("$mob_shift + ($mob_cooldown_card - 1) * 251", cooldown)
        self.assertNotIn("LCLICK(", cooldown)
        start = self.source.index("SUB(mobilization_personal_preflight)")
        preflight = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn('IF($mob_board_verified = 1)\n            mobilization_personal_cooldown($mob_visit_card)', preflight)
        self.assertLess(preflight.index("mobilization_personal_cooldown("), preflight.index("$mob_queued = 1"))
        self.assertIn('IF($mob_cooling = 1)', preflight)
        self.assertIn('mobilization_personal_cooldown(3 - $mob_visit_card)', preflight)
        self.assertIn('IF($mob_cooldown_exhausted = 1)\n                  mobilization_personal_mark_daily_done()', preflight)
        self.assertIn('IF($mob_phase = "board")\n               mobilization_personal_next_card()', preflight)

    def test_mobilization_daily_done_skips_entry_for_current_cycle_only(self) -> None:
        def routine(name):
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        mark = routine("mobilization_personal_mark_daily_done)")
        self.assertLess(mark.index("mobilization_personal_context()"), mark.index("INIWRITE("))
        self.assertIn('STRCONCAT("account", $mob_account, "_daily_done_cycle"), $local_daily_cycle', mark)
        self.assertIn('$mob_phase = "exit"', mark)
        batch = routine("mobilization_personal_run_batch,")
        self.assertLess(batch.index("read_local_daily_cycle()"), batch.index('"_daily_done_cycle"'))
        self.assertLess(batch.index('"_daily_done_cycle"'), batch.index("mobilization_personal_account("))
        self.assertIn("! $local_daily_cycle", batch)
        consume = routine("mobilization_personal_consume)")
        self.assertIn('IF($mob_reason = "daily_exhausted")\n               mobilization_personal_mark_daily_done()', consume)

    def test_mobilization_batches_visible_accounts_and_preserves_request_context(self) -> None:
        def routine(name):
            start = self.source.index(f"SUB({name}")
            return self.source[start:self.source.index("END_SUB", start)]

        run = routine("run_mobilization_personal_for_enabled_accounts)")
        self.assertIn("mobilization_personal_run_batch(1, $account1_enabled, $account2_enabled, $account3_enabled)", run)
        self.assertIn("mobilization_personal_run_batch(4, $account4_enabled, $account5_enabled, $account6_enabled)", run)
        batch = routine("mobilization_personal_run_batch,")
        self.assertLess(batch.index("mobilization_personal_account("), batch.index("mobilization_personal_request_batch()"))
        load = routine("mobilization_personal_load_state,")
        self.assertIn("set_account_context($mob_account, $mob_shift)", load)
        self.assertNotIn("select_account_slot_for_actions(", load)
        request = routine("mobilization_personal_request_batch)")
        self.assertEqual(1, request.count('EXECUTE("wscript.exe"'))
        self.assertIn('mobilization_personal_scan_hidden.vbs batch', request)
        self.assertIn('" --context ", $mob_request, ",", $mob_account, ",", $mob_slot, ",", $mob_shift, ",", $mob_stage, ",", $mob_card, ",", $mob_other_active, ",", $mob_event_tab_slot', request)
        self.assertIn('$mob_started_ms = $_ms\n      $mob_started_time = $_time_t\n      EXECUTE(', request)
        self.assertLess(request.index("$mob_queued = 0"), request.index("mobilization_personal_consume()"))
        self.assertIn('$mob_timeout_retry = 1', request)
        self.assertIn('mobilization_personal_read_response(1)', request)
        self.assertIn('$mob_timeout_retry = 0\n                     mobilization_personal_consume()', request)
        response = routine("mobilization_personal_read_response,")
        self.assertIn('IF($mob_allow_stale = 1)', response)
        self.assertIn('mobilization_personal_guards(0)', response)
        self.assertTrue(response.rstrip().endswith('$mob_click_ready = 0\n   END_IF'))
        self.assertEqual(1, request.count("$mob_started_ms ="))
        result = routine("mobilization_personal_batch_result)")
        self.assertIn('STRCONCAT($mob_batch_request, "_", $mob_account)', result)
        self.assertIn('STRCONCAT("mobilization_personal_", $mob_request, ".ini")', result)

    def test_mobilization_retries_only_obscured_owned_detail_before_alert(self) -> None:
        start = self.source.index("SUB(mobilization_personal_read_response,")
        response = self.source[start:self.source.index("END_SUB", start)]
        retry = response[response.index('($mob_stage = "detail") & ($mob_detail_retry = 0)'):response.index('$mob_detail_retry_needed = 1')]
        self.assertIn('($mob_status = "hold") & ($mob_action = "hold")', retry)
        self.assertIn('$mob_reason = "detail_header_obscured"', retry)
        self.assertIn('INIREAD($mob_file, "window_owner", "result") = "game"', retry)
        self.assertIn('STRCONCAT("n", INIREAD($mob_file, "guard_count", "result")) = "n0"', retry)
        self.assertIn('($mob_detail_retry_needed = 0) & (($mob_issue = "mobilization_uncertain")', response)
        start = self.source.index("SUB(mobilization_personal_consume)")
        consume = self.source[start:self.source.index("END_SUB", start)]
        first_retry = consume[consume.index('IF($mob_detail_retry_needed = 1)'):consume.index('ELSE\n         mobilization_personal_click()', consume.index('IF($mob_detail_retry_needed = 1)'))]
        self.assertIn('$mob_detail_retry = 1', first_retry)
        self.assertIn('$mob_batch_settle_retry = 1', first_retry)
        self.assertNotIn('mobilization_personal_click()', first_retry)
        start = self.source.index("SUB(mobilization_personal_request_batch)")
        batch = self.source[start:self.source.index("END_SUB", start)]
        self.assertTrue(batch.rstrip().endswith('IF($mob_batch_settle_retry = 1)\n      WAITMS(1500)\n   END_IF'))

    def test_mobilization_opens_events_instead_of_deals(self) -> None:
        start = self.source.index("SUB(mobilization_personal_account,")
        source = self.source[start:self.source.index("END_SUB", start)]
        self.assertIn("LCLICK(520 + $mob_shift, 150)\n            WAITMS(1500)", source)
        self.assertNotIn("event_button($mob_shift)", source)
        self.assertLess(source.index("LCLICK(520 + $mob_shift, 150)"),
                        source.index("wavebound_voyage_swipe_left($mob_shift)"))

    def test_bank_deposit_runs_before_recruitment_and_gathering_buff(self) -> None:
        self.assertEqual(discord_status.TASK_LABELS["bank_deposit"], "Bank Deposit")

        event_start = self.source.index("SUB(event_button")
        event_end = self.source.index("END_SUB", event_start)
        event_source = self.source[event_start:event_end]
        self.assertIn("LCLICK(525 + $event_button_shift, 225)", event_source)

        for slot, x in ((1, 100), (2, 245), (3, 415)):
            slot_start = self.source.index(f"SUB(event_tab_slot_{slot}")
            slot_end = self.source.index("END_SUB", slot_start)
            slot_source = self.source[slot_start:slot_end]
            self.assertIn(f"LCLICK({x} + $event_tab_slot_{slot}_shift, 145)", slot_source)

        wavebound_start = self.source.index("SUB(perform_wavebound_voyage")
        wavebound_end = self.source.index("END_SUB", wavebound_start)
        wavebound_source = self.source[wavebound_start:wavebound_end]
        self.assertIn("event_button($wavebound_voyage_shift)", wavebound_source)
        self.assertIn(
            'INIREAD("countdown.ini", "event_tab_slot", "wavebound_voyage")',
            wavebound_source,
        )
        self.assertNotIn('INIWRITE("countdown.ini", "event_tab_slot"', wavebound_source)
        self.assertIn("$wavebound_event_tab_slot = 1", wavebound_source)
        self.assertIn("$wavebound_event_tab_config_error = 1", wavebound_source)
        self.assertIn(
            'discord_status_config_error($wavebound_voyage_shift, "wavebound", "event_tab_slot", "slot_1_continue")',
            wavebound_source,
        )
        self.assertIn("event_tab_slot_1($wavebound_voyage_shift)", wavebound_source)
        self.assertIn("event_tab_slot_2($wavebound_voyage_shift)", wavebound_source)
        self.assertIn("event_tab_slot_3($wavebound_voyage_shift)", wavebound_source)

        wrapper_start = self.source.index("SUB(wavebound_voyage_if_enabled")
        wrapper_end = self.source.index("END_SUB", wrapper_start)
        wrapper_source = self.source[wrapper_start:wrapper_end]
        self.assertIn(
            'finish_town_action($wavebound_visit_shift, "wavebound", "error")',
            wrapper_source,
        )
        self.assertIn(
            'finish_town_action($wavebound_visit_shift, "wavebound", "success")',
            wrapper_source,
        )

        swipe_start = self.source.index("SUB(bank_deposit_swipe_right")
        swipe_end = self.source.index("END_SUB", swipe_start)
        swipe_source = self.source[swipe_start:swipe_end]
        self.assertIn("LDOWN(500 + $bank_deposit_swipe_shift, 145)", swipe_source)
        self.assertIn("LUP(100 + $bank_deposit_swipe_shift, 145)", swipe_source)
        self.assertIn("MOVE(450 + $bank_deposit_swipe_shift, 145)", swipe_source)
        self.assertIn("MOVE(100 + $bank_deposit_swipe_shift, 145)", swipe_source)
        self.assertIn("WAITMS(150)", swipe_source)
        self.assertIn("WAITMS(2000)", swipe_source)

        bank_start = self.source.index("SUB(bank_deposit,")
        bank_end = self.source.index("END_SUB", bank_start)
        bank_source = self.source[bank_start:bank_end]
        self.assertIn(
            "event_button($bank_deposit_shift)\n"
            "         event_tab_slot_3($bank_deposit_shift)\n"
            "         bank_deposit_swipe_right($bank_deposit_shift)",
            bank_source,
        )
        self.assertEqual(bank_source.count("event_tab_slot_3($bank_deposit_shift)"), 2)
        self.assertNotIn("LCLICK(455 + $bank_deposit_shift, 145)", bank_source)
        self.assertEqual(
            bank_source.count("bank_deposit_swipe_right($bank_deposit_shift)"),
            3,
        )
        deposit_click = "LCLICK(75 + $bank_deposit_shift, 710)"
        self.assertEqual(bank_source.count(deposit_click), 3)
        self.assertIn(f"{deposit_click}\n         WAITMS(2000)", bank_source)
        self.assertIn("finish_town_action($bank_deposit_shift, \"bank_deposit\", \"success\")", bank_source)

        run_start = self.source.index("SUB(run_account")
        run_end = self.source.index("END_SUB", run_start)
        run_source = self.source[run_start:run_end]
        bank_index = run_source.index("bank_deposit($account_shift)")
        recruitment_index = run_source.index(
            "recruit_heroes_if_remaining($account_shift)"
        )
        self.assertLess(bank_index, recruitment_index)
        self.assertLess(
            recruitment_index,
            run_source.index("reset_gathering_speed_buff_if_enabled($account_shift)"),
        )

    def test_priority_town_actions_run_once_per_enabled_account(self) -> None:
        priority_start = self.source.index("SUB(run_priority_town_actions)")
        priority_source = self.source[priority_start:self.source.index("END_SUB", priority_start)]
        expected_blocks = []
        for account, shift in ((1, 0), (2, 600), (3, 1200), (4, 0), (5, 600), (6, 1200)):
            expected_blocks.append(
                f"   IF($account{account}_enabled = 1)\n"
                f"      select_account_for_actions({account}, {shift})\n"
                f"      vip_begin_check({shift})\n"
                f"      city_battle_if_needed({shift})\n"
                f"      claim_vip_points_if_needed({shift})\n"
                f"      online_reward({shift})\n"
                "   END_IF\n"
            )
        self.assertEqual(priority_source, "SUB(run_priority_town_actions)\n" + "".join(expected_blocks))
        # No call to either action remains in the later full-loop tasks.
        self.assertEqual(self.source.count("city_battle_if_needed("), 6)
        self.assertEqual(self.source.count("online_reward("), 6)

    def test_vip_points_reuses_verified_town_capture_on_every_priority_pass(self) -> None:
        self.assertIn(("vip_points", "Claim VIP Point"), discord_status.TASKS)
        capture_start = self.source.index("SUB(capture_town_view,")
        capture = self.source[capture_start:self.source.index("END_SUB", capture_start)]
        self.assertLess(capture.index("$vip_snapshot_ms = $_ms"), capture.index("GETSCREEN"))
        self.assertLess(capture.index("town_world_label("), capture.index("PXL(554 + $town_capture_shift, 88)"))
        self.assertEqual(capture.count("GETSCREEN"), 1)
        self.assertIn("IF($town_view_ready = 1)\n      $vip_snapshot_color = PXL", capture)
        self.assertLess(capture.index("town_world_label("), capture.index("PXL(107 + $town_capture_shift, 229)"))
        city_start = self.source.index("SUB(city_battle_if_needed,")
        city = self.source[city_start:self.source.index("END_SUB", city_start)]
        self.assertNotIn("GETSCREEN", city)
        self.assertLess(city.index("$city_battle_capture_pending = 1"), city.index("prepare_town_action("))
        self.assertIn("$city_battle_snapshot_color = $ui_color_white", city)
        self.assertIn("$vip_shared_home = 1", city)
        self.assertIn('discord_status_task($city_battle_shift, "city_battle", "skipped")', city)
        self.assertLess(capture.index("PXL(554 + $town_capture_shift, 88)"), capture.index('INIWRITE("town_view_latest.ini"'))
        claim_start = self.source.index("SUB(claim_vip_points_if_needed,")
        claim = self.source[claim_start:self.source.index("END_SUB", claim_start)]
        clicks = list(re.finditer(r"LCLICK\((\d+) \+ \$vip_shift, (\d+)\)", claim))
        self.assertEqual([click.groups() for click in clicks], [("515", "95"), ("490", "255"), ("490", "255"), ("460", "685"), ("460", "685")])
        between_claims = claim[clicks[3].end():clicks[4].start()]
        self.assertIn("WAITMS(1500)", between_claims)
        self.assertIn("vip_check_context()", between_claims)
        self.assertIn("IF($vip_context_ok = 1)", between_claims)
        self.assertIn("WAITMS(1500)", claim[clicks[4].end():claim.index("back_button($vip_shift)")])
        self.assertEqual(claim.count("back_button($vip_shift)"), 1)
        self.assertNotIn("GETSCREEN", claim)
        self.assertNotIn('"_checked_cycle"', self.source)
        self.assertNotIn("INIWRITE", claim)
        self.assertIn("IF($vip_snapshot_color = $ui_color_red)", claim)
        self.assertIn('(($vip_cached_town = 1) | ($vip_shared_home = 1)) & ($vip_snapshot_fresh = 1)', claim)
        self.assertIn('discord_status_task($vip_shift, "vip_points", "skipped")', claim)

    def test_periodic_actions_use_independent_persistent_intervals(self) -> None:
        due_start = self.source.index("SUB(check_account_action_due")
        due_end = self.source.index("END_SUB", due_start)
        due_source = self.source[due_start:due_end]
        self.assertIn(
            'STRCONCAT($timed_action_key, "_last_action_at")',
            due_source,
        )
        self.assertIn('"action_last_run", 0', due_source)
        self.assertIn(
            "$timed_action_elapsed_seconds = $_time_t - $timed_action_last_action_at",
            due_source,
        )
        self.assertIn("$_time_t < $timed_action_last_action_at", due_source)
        self.assertIn(
            "$timed_action_elapsed_seconds >= $timed_action_interval_seconds",
            due_source,
        )

        mark_start = self.source.index("SUB(mark_account_action_checked")
        mark_end = self.source.index("END_SUB", mark_start)
        mark_source = self.source[mark_start:mark_end]
        self.assertIn(
            'write_account_config_value($timed_action_shift, $timed_action_suffix, $_time_t, "action_last_run")',
            mark_source,
        )

        bank_start = self.source.index("SUB(bank_deposit,")
        bank_end = self.source.index("END_SUB", bank_start)
        bank_source = self.source[bank_start:bank_end]
        self.assertIn(
            'check_account_action_due($bank_deposit_shift, "bank_deposit", 3600)',
            bank_source,
        )
        self.assertLess(
            bank_source.index("IF($town_action_allowed = 1)"),
            bank_source.index(
                'mark_account_action_checked($bank_deposit_shift, "bank_deposit")'
            ),
        )

        home_start = self.source.index("SUB(home_available_actions,")
        home_end = self.source.index("END_SUB", home_start)
        home_source = self.source[home_start:home_end]
        for action in ("pet_skills", "mail", "daily_reward", "governor_orders"):
            with self.subTest(action=action):
                self.assertIn(
                    f'check_account_action_due($home_action_shift, "{action}", 3600)',
                    home_source,
                )
                self.assertIn(
                    f'mark_account_action_checked($home_action_shift, "{action}")',
                    home_source,
                )
                self.assertIn(
                    f'discord_status_task($home_action_shift, "{action}", "skipped")',
                    home_source,
                )

        run_start = self.source.index("SUB(run_account,")
        run_end = self.source.index("END_SUB", run_start)
        run_source = self.source[run_start:run_end]
        for action in ("alliance", "conquest"):
            with self.subTest(action=action):
                self.assertIn(
                    f'check_account_action_due($account_shift, "{action}", 3600)',
                    run_source,
                )
                self.assertIn(
                    f'mark_account_action_checked($account_shift, "{action}")',
                    run_source,
                )
        self.assertNotIn("pet_adventure($account_shift)", run_source)
        self.assertNotIn('daily_visit($account_shift, "full")', run_source)
        self.assertIn("collect_all_resources_if_available($account_shift)", run_source)

        collect_start = self.source.index("SUB(collect_all_resources_if_available,")
        collect_end = self.source.index("END_SUB", collect_start)
        collect_source = self.source[collect_start:collect_end]
        prepare_index = collect_source.index(
            'prepare_town_action($resource_collection_gate_shift, "collect_resources")'
        )
        allowed_index = collect_source.index("IF($town_action_allowed = 1)")
        open_arrow_index = collect_source.index(
            "open_arrow_button($resource_collection_gate_shift)"
        )
        wilderness_index = collect_source.index(
            "arrow_wilderness_tab($resource_collection_gate_shift)"
        )
        screenshot_index = collect_source.index("GETSCREEN")
        pixel_index = collect_source.index("PXL($resource_collection_gate_x, 500)")
        close_arrow_index = collect_source.index(
            "close_arrow_button($resource_collection_gate_shift)"
        )
        collect_index = collect_source.index(
            "collect_all_resources($resource_collection_gate_shift)"
        )
        self.assertLess(prepare_index, allowed_index)
        self.assertLess(allowed_index, open_arrow_index)
        self.assertLess(open_arrow_index, wilderness_index)
        self.assertLess(wilderness_index, screenshot_index)
        self.assertLess(screenshot_index, pixel_index)
        self.assertLess(pixel_index, close_arrow_index)
        self.assertLess(close_arrow_index, collect_index)
        self.assertIn(
            "$resource_collection_gate_x = 320 + $resource_collection_gate_shift",
            collect_source,
        )
        self.assertIn(
            "PXL($resource_collection_gate_x, 500)",
            collect_source,
        )
        self.assertIn(
            "IF($resource_collection_gate_color ! $ui_color_white)",
            collect_source,
        )
        self.assertIn("collect_all_resources($resource_collection_gate_shift)", collect_source)
        self.assertIn(
            'finish_town_action($resource_collection_gate_shift, "collect_resources", "skipped")',
            collect_source,
        )
        self.assertNotIn("10800", collect_source)
        self.assertNotIn("mark_account_action_checked", collect_source)

        example_config = (
            Path(__file__).resolve().parents[1] / "countdown.example.ini"
        ).read_text(encoding="utf-8")
        self.assertIn("[action_last_run]", example_config)
        actions = (
            "bank_deposit",
            "pet_skills",
            "mail",
            "daily_reward",
            "governor_orders",
            "alliance",
            "conquest",
        )
        for account_number in range(1, 7):
            for action in actions:
                with self.subTest(account=account_number, action=action):
                    self.assertIn(
                        f"account{account_number}_{action}_last_action_at=0",
                        example_config,
                    )
        self.assertNotIn("collect_resources_last_action_at", example_config)

    def test_hero_recruitment_is_limited_to_seven_checks_per_daily_cycle(
        self,
    ) -> None:
        recruit_start = self.source.index("SUB(recruit_heroes_if_remaining")
        recruit_end = self.source.index("END_SUB", recruit_start)
        recruit_source = self.source[recruit_start:recruit_end]

        self.assertIn(
            'read_account_config_value($recruit_limit_shift, "remaining", "hero_recruitment", 7)',
            recruit_source,
        )
        self.assertIn("IF($hero_recruitment_remaining > 7)", recruit_source)
        self.assertIn("IF($hero_recruitment_remaining < 0)", recruit_source)
        self.assertIn("IF($hero_recruitment_remaining > 0)", recruit_source)
        self.assertIn(
            'prepare_town_action($recruit_limit_shift, "recruitment")',
            recruit_source,
        )
        self.assertIn("IF($town_action_allowed = 1)", recruit_source)
        check_index = recruit_source.index(
            "recruitment_if_available($recruit_limit_shift)"
        )
        decrement_index = recruit_source.index(
            "INC($hero_recruitment_remaining, -1)"
        )
        self.assertLess(check_index, decrement_index)
        self.assertIn(
            'write_account_config_value($recruit_limit_shift, "remaining", $hero_recruitment_remaining, "hero_recruitment")',
            recruit_source,
        )
        self.assertIn(
            'discord_status_task($recruit_limit_shift, "recruitment", "skipped")',
            recruit_source,
        )

        example_config = (
            Path(__file__).resolve().parents[1] / "countdown.example.ini"
        ).read_text(encoding="utf-8")
        self.assertIn("[hero_recruitment]", example_config)
        for account_number in range(1, 7):
            self.assertIn(
                f"account{account_number}_remaining=7",
                example_config,
            )


if __name__ == "__main__":
    unittest.main()
