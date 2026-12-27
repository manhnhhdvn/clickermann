"""Local, guild-bound keep-list and pure mission decisions. No game actions."""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .mobilization_catalog import MISSIONS, SELECTORS

MAX_POLICY_BYTES = 64 * 1024


class PolicyError(ValueError):
    pass


class PolicyMissing(PolicyError):
    pass


def valid_discord_id(value: object) -> bool:
    return type(value) is int and 0 < value < 2**64


@dataclass(frozen=True)
class Policy:
    pool: str
    guild_id: int | None
    keep: frozenset[str]


def _validate_scope(pool: str, guild_id: int | None) -> None:
    if pool == "alliance" and valid_discord_id(guild_id):
        return
    if pool == "personal" and guild_id is None:
        return
    raise PolicyError("Invalid pool or guild binding")


def unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value = {}
    for key, item in pairs:
        if key in value:
            raise PolicyError("Duplicate JSON key")
        value[key] = item
    return value


def _decode(raw: bytes, pool: str, guild_id: int | None) -> Policy:
    _validate_scope(pool, guild_id)
    if len(raw) > MAX_POLICY_BYTES:
        raise PolicyError("Keep-list file too large")
    try:
        data = json.loads(raw, object_pairs_hook=unique_json_object)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise PolicyError("Invalid keep-list JSON") from exc
    keys = {"schema", "pool", "keep"}
    if pool == "alliance":
        keys.add("guild_id")
    if (
        not isinstance(data, dict)
        or set(data) != keys
        or type(data["schema"]) is not int
        or data["schema"] != 1
        or data["pool"] != pool
        or (pool == "alliance" and data["guild_id"] != str(guild_id))
    ):
        raise PolicyError("Keep-list schema, pool or guild mismatch")
    entries = data["keep"]
    if (
        not isinstance(entries, list)
        or len(entries) > len(SELECTORS)
        or any(
            not isinstance(entry, str) or entry not in SELECTORS for entry in entries
        )
        or len(set(entries)) != len(entries)
    ):
        raise PolicyError("Invalid or duplicate keep-list selector")
    return Policy(pool, guild_id, frozenset(entries))


def load_policy(path: Path, pool: str, guild_id: int | None = None) -> Policy:
    """Read one atomic snapshot; callers must handle unavailable policy as hold."""
    _validate_scope(pool, guild_id)
    try:
        with path.open("rb") as file:
            raw = file.read(MAX_POLICY_BYTES + 1)
    except FileNotFoundError as exc:
        raise PolicyMissing("Keep-list is not configured") from exc
    except OSError as exc:
        raise PolicyError("Keep-list could not be read") from exc
    return _decode(raw, pool, guild_id)


@contextmanager
def _policy_lock(path: Path, timeout: float = 2.0) -> Iterator[None]:
    """Lock a stable sidecar inode, not the replaceable policy file."""
    deadline = time.monotonic() + timeout
    with path.with_name(path.name + ".lock").open("a+b") as lock:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise PolicyError("Keep-list is busy; try again") from exc
                time.sleep(0.025)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def atomic_write_json(path: Path, data: dict[str, object]) -> None:
    """Publish JSON in one replace without truncating the previous file."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f"{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary = Path(file.name)
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def update_alliance_policy(
    path: Path, guild_id: int, selector: str, *, add: bool
) -> tuple[Policy | None, bool]:
    """Idempotent read-modify-replace under an inter-process lock."""
    _validate_scope("alliance", guild_id)
    if (
        not isinstance(selector, str)
        or selector not in SELECTORS
        or type(add) is not bool
    ):
        raise PolicyError("Unknown keep-list selector")
    try:
        path = path.resolve()
        with _policy_lock(path):
            try:
                old = load_policy(path, "alliance", guild_id)
            except PolicyMissing:
                if not add:
                    return None, False
                old = Policy("alliance", guild_id, frozenset())
            entries = old.keep | {selector} if add else old.keep - {selector}
            if entries == old.keep:
                return old, False
            changed = Policy("alliance", guild_id, frozenset(entries))
            atomic_write_json(
                path,
                {
                    "schema": 1,
                    "pool": "alliance",
                    "guild_id": str(changed.guild_id),
                    "keep": sorted(changed.keep),
                },
            )
            return changed, True
    except (OSError, RuntimeError) as exc:
        raise PolicyError("Keep-list update failed; try again") from exc


@dataclass(frozen=True)
class Observation:
    pool: str
    event_active: bool | None
    state: str
    exact_mission_id: str | None = None
    points: int | None = None
    multiplier: int | None = None
    exact_verified: bool = False
    guild_id: int | None = None
    refresh_ready: bool | None = None


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str


def evaluate(
    policy: Policy | None,
    observation: Observation,
    *,
    expected_guild_id: int | None = None,
    account_is_r4: bool = False,
    reset_enabled: bool = False,
) -> Decision:
    if observation.event_active is not True or observation.state != "available":
        return Decision("hold", "event_or_state_unavailable")
    if policy is None or not policy.keep:
        return Decision("hold", "policy_missing_or_empty")
    try:
        _validate_scope(policy.pool, policy.guild_id)
        _validate_scope(observation.pool, observation.guild_id)
        _validate_scope(observation.pool, expected_guild_id)
    except PolicyError:
        return Decision("hold", "invalid_scope")
    if (
        policy.pool != observation.pool
        or policy.guild_id != observation.guild_id
        or policy.guild_id != expected_guild_id
        or not isinstance(policy.keep, frozenset)
        or any(
            not isinstance(entry, str) or entry not in SELECTORS
            for entry in policy.keep
        )
    ):
        return Decision("hold", "policy_scope_or_selector_mismatch")
    if observation.exact_verified is not True or not isinstance(
        observation.exact_mission_id, str
    ):
        return Decision("hold", "unverified_objective")
    mission = MISSIONS.get(observation.exact_mission_id)
    if (
        mission is None
        or type(observation.points) is not int
        or mission.points_for(observation.multiplier) != observation.points
        or (observation.pool == "alliance" and observation.multiplier != 100)
    ):
        return Decision("hold", "unverified_points")
    if observation.pool == "alliance" and observation.refresh_ready is not True:
        return Decision("hold", "refresh_unavailable")
    if (
        f"category:{mission.category}" in policy.keep
        or f"mission:{mission.id}" in policy.keep
    ):
        return Decision("keep", "keep_list_match")
    if (
        observation.pool == "alliance"
        and account_is_r4 is True
        and reset_enabled is True
    ):
        return Decision("reset_candidate", "verified_available_alliance_mission")
    return Decision("hold", "not_kept_or_reset_disabled")


def evaluate_file(
    path: Path,
    observation: Observation,
    *,
    expected_guild_id: int | None = None,
    account_is_r4: bool = False,
    reset_enabled: bool = False,
) -> Decision:
    """Policy read failures hold; neither this nor evaluate performs a reset."""
    try:
        policy = load_policy(path, observation.pool, observation.guild_id)
    except PolicyError:
        return Decision("hold", "invalid_or_missing_policy")
    return evaluate(
        policy,
        observation,
        expected_guild_id=expected_guild_id,
        account_is_r4=account_is_r4,
        reset_enabled=reset_enabled,
    )
