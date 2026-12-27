"""Evaluate a manually verified observation against local policy. No game actions."""

from __future__ import annotations

import argparse
import configparser
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path

BOT_DIRECTORY = Path(__file__).resolve().parents[2] / "DiscordTranslatorBot"
sys.path.insert(0, str(BOT_DIRECTORY))
from translator_bot.mobilization_policy import (
    Decision,
    Observation,
    evaluate_file,
    unique_json_object,
    valid_discord_id,
)


def _guild_id(value: object) -> int | None:
    # Use decimal strings to avoid rounded snowflakes in other JSON runtimes.
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
        return None
    result = int(value)
    return result if valid_discord_id(result) else None


def check(config_path: Path, account: int, data: object) -> Decision:
    if type(account) is not int or not 1 <= account <= 6:
        return Decision("hold", "invalid_account")
    if (
        not isinstance(data, dict)
        or not {"pool", "event_active", "state"} <= set(data)
        or set(data)
        - {
            "pool",
            "event_active",
            "state",
            "exact_mission_id",
            "points",
            "multiplier",
            "exact_verified",
            "guild_id",
            "refresh_ready",
        }
    ):
        return Decision("hold", "invalid_observation")
    if "guild_id" in data and _guild_id(data["guild_id"]) is None:
        return Decision("hold", "invalid_observation_guild")
    observation = Observation(**{**data, "guild_id": _guild_id(data.get("guild_id"))})
    config = configparser.ConfigParser(interpolation=None)
    try:
        with config_path.open(encoding="utf-8-sig") as file:
            config.read_file(file)
        if config.defaults():
            return Decision("hold", "unexpected_ini_defaults")
        if (
            config.get("mobilization", "enabled", fallback="0") != "1"
            or config.get("accounts", f"account{account}_enabled", fallback="0") != "1"
        ):
            return Decision("hold", "feature_or_account_disabled")
        alliance_path = Path(
            config.get("mobilization", "alliance_policy_path", fallback="")
        )
        personal_path = Path(
            config.get("mobilization", "personal_policy_path", fallback="")
        )
        if alliance_path.is_absolute() and personal_path.is_absolute():
            alliance_path = alliance_path.resolve()
            personal_path = personal_path.resolve()
            if alliance_path == personal_path:
                return Decision("hold", "policy_paths_overlap")
            try:
                # Existing hard links may resolve to different path names.
                if alliance_path.samefile(personal_path):
                    return Decision("hold", "policy_paths_overlap")
            except FileNotFoundError:
                pass
        if observation.pool == "alliance":
            expected_guild = _guild_id(
                config.get("mobilization", "guild_id", fallback="")
            )
            if expected_guild is None or expected_guild != observation.guild_id:
                return Decision("hold", "unconfigured_or_mismatched_guild")
            path = alliance_path
        elif observation.pool == "personal":
            expected_guild = None
            path = personal_path
        else:
            return Decision("hold", "unknown_pool")
        if not path.is_absolute():
            return Decision("hold", "unconfigured_policy_path")
        return evaluate_file(
            path,
            observation,
            expected_guild_id=expected_guild,
            account_is_r4=config.get(
                "accounts", f"account{account}_is_r4", fallback="0"
            )
            == "1",
            reset_enabled=config.get(
                "mobilization", "alliance_reset_enabled", fallback="0"
            )
            == "1",
        )
    except (
        OSError,
        UnicodeError,
        configparser.Error,
        TypeError,
        ValueError,
        RuntimeError,
    ):
        return Decision("hold", "invalid_configuration_or_observation")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).with_name("countdown.ini")
    )
    parser.add_argument("--account", type=int, choices=range(1, 7), required=True)
    parser.add_argument(
        "--observation",
        type=Path,
        required=True,
        help="Local JSON with independently verified evidence",
    )
    args = parser.parse_args()
    try:
        with args.observation.open(encoding="utf-8") as file:
            raw = file.read(64 * 1024 + 1)
            if len(raw) > 64 * 1024:
                raise ValueError("Observation file too large")
            data = json.loads(raw, object_pairs_hook=unique_json_object)
        result = check(args.config, args.account, data)
    except (OSError, UnicodeError, ValueError, RecursionError):
        result = Decision("hold", "invalid_observation_file")
    print(json.dumps(asdict(result)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
