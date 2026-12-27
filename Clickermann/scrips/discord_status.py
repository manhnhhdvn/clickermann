#!/usr/bin/env python3
"""Send Clickermann run status to Discord webhooks.

The Clickermann EXECUTE command is asynchronous, so every invocation takes an
inter-process lock before reading or updating the shared message state.
Webhook URLs are read only from the untracked discord_status.env file.
"""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from recognition_evidence import (EVENT_AGE, TRAINING_UNREAD_REASONS, daily_cycle,
                                  load_attachment, read_response, valid_context)


ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / "discord_status.env"
STATE_PATH = ROOT / "discord_status_state.json"
LOCK_PATH = ROOT / "discord_status.lock"
PUBLISH_LOCK_PATH = ROOT / "discord_status_publish.lock"
LOG_LOCK_PATH = ROOT / "discord_status_log.lock"
LOG_PATH = ROOT / "discord_status.log"
MERCHANT_ALERT_STATE_PATH = ROOT / "discord_merchant_alerts.json"
MERCHANT_ALERT_LOCK_PATH = ROOT / "discord_merchant_alerts.lock"
IN_GAME_ACTION_STATE_PATH = ROOT / "discord_in_game_actions.json"
IN_GAME_ACTION_LOCK_PATH = ROOT / "discord_in_game_actions.lock"
STATE_STORE_VERSION = 4
MAX_STORED_RUNS = 48
EVENT_SNAPSHOT_MAX_AGE_SECONDS = 2 * 24 * 60 * 60

ACCOUNT_KEYS = (
    "account1",
    "account2",
    "account3",
    "account4",
    "account5",
    "account6",
)
ACCOUNT_LABELS = {
    "account1": "Account 1",
    "account2": "Account 2",
    "account3": "Account 3",
    "account4": "Account 4",
    "account5": "Account 5",
    "account6": "Account 6",
}
TOWN_VIEW_POINTS = {
    "account1": (493, 1015),
    "account2": (1093, 1015),
    "account3": (1693, 1015),
    "account4": (493, 1015),
    "account5": (1093, 1015),
    "account6": (1693, 1015),
}
LEGACY_ACCOUNT_KEYS = {"left": "account1", "right": "account2"}
TOWN_VIEW_EXPECTED_COLOR = 16777215

TASKS: tuple[tuple[str, str], ...] = (
    ("wavebound", "Wavebound Voyage"),
    ("truegold", "Truegold Crucible"),
    ("pan_master", "Pan Master Skill"),
    ("gourmet", "Gourmet Feast"),
    ("rally", "Rally"),
    ("elite_rally", "Elite Rebel Rally"),
    ("terror_rally", "Terror Rally"),
    ("city_battle", "City Battle"),
    ("bank_deposit", "Bank Deposit"),
    ("online_reward", "Online Reward"),
    ("vip_points", "Claim VIP Point"),
    ("journey_supplies", "Journey Supplies"),
    ("fountain_of_life", "Fountain of Life"),
    ("pet_adventure", "Pet Adventure"),
    ("pet_skills", "Pet Skills"),
    ("mail", "Mail Rewards"),
    ("daily_reward", "Daily Reward"),
    ("governor_orders", "Governor Orders"),
    ("training", "Training Troops"),
    ("alliance", "Alliance Actions"),
    ("conquest", "Conquest Reward"),
    ("recruitment", "Free Hero Recruitment"),
    ("reset_gathering_buff", "Reset Gathering Buff"),
    ("collect_resources", "Collect Resources"),
)

TASK_LABELS = dict(TASKS)
STATUS_DISPLAY = {
    "pending": ("⬜", "Pending"),
    "running": ("⏳", "Running"),
    "success": ("✅", "Completed"),
    "skipped": ("⏭️", "Skipped"),
    "warning": ("⚠️", "Completed, then recovered to Town after post-check"),
    "error": ("❌", "Action, configuration, or Town check failed"),
    "blocked": ("⛔", "Blocked after Town failure"),
}


def log(message: str) -> None:
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    line = f"{timestamp} {message}\n"
    # Every Clickermann EXECUTE starts a separate Python process. Serialize log
    # appends as well, otherwise Windows can reject one of the simultaneous
    # opens and hide the exception we are trying to diagnose.
    with interprocess_lock(LOG_LOCK_PATH):
        for attempt in range(10):
            try:
                with LOG_PATH.open("a", encoding="utf-8") as stream:
                    stream.write(line)
                return
            except PermissionError:
                if attempt >= 9:
                    raise
                time.sleep(0.05)


def load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_PATH.exists():
        return values
    for raw_line in ENV_PATH.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


@contextmanager
def interprocess_lock(path: Path) -> Iterator[None]:
    if os.name == "nt":
        # Touching/opening one lock file from many short-lived processes caused
        # the recurring Errno 13 failures on Windows. A named OS mutex has no
        # shared-file race and is released automatically if a process exits.
        import ctypes
        from ctypes import wintypes

        mutex_key = hashlib.sha256(str(path.resolve()).lower().encode("utf-8")).hexdigest()
        mutex_name = f"Local\\KingshotClickermann_{mutex_key}"
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        kernel32.ReleaseMutex.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateMutexW(None, False, mutex_name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        wait_result = kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
        if wait_result not in {0x00000000, 0x00000080}:
            kernel32.CloseHandle(handle)
            raise OSError(f"Could not acquire Windows mutex: result={wait_result}")
        try:
            yield
        finally:
            kernel32.ReleaseMutex(handle)
            kernel32.CloseHandle(handle)
        return

    path.touch(exist_ok=True)
    with path.open("r+b") as lock_file:
        import fcntl

        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@contextmanager
def state_lock() -> Iterator[None]:
    with interprocess_lock(LOCK_PATH):
        yield


@contextmanager
def publish_lock() -> Iterator[None]:
    with interprocess_lock(PUBLISH_LOCK_PATH):
        yield


def normalize_account_key(account: str) -> str:
    return LEGACY_ACCOUNT_KEYS.get(account, account)


def new_state(run_id: str) -> dict[str, Any]:
    pending = {task_key: "pending" for task_key, _ in TASKS}
    state = {
        "run_id": run_id,
        "revision": 0,
        "published_revision": 0,
        "message_id": "",
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "enabled_accounts": list(ACCOUNT_KEYS),
    }
    for account in ACCOUNT_KEYS:
        state[account] = dict(pending)
    return state


def load_state_store() -> dict[str, Any]:
    if STATE_PATH.exists():
        for attempt in range(10):
            try:
                saved = json.loads(STATE_PATH.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and isinstance(saved.get("runs"), dict):
                    return saved
                # Transparently migrate the original single-run state format.
                legacy_run_id = str(saved.get("run_id", "")) if isinstance(saved, dict) else ""
                if legacy_run_id:
                    return {
                        "version": STATE_STORE_VERSION,
                        "runs": {legacy_run_id: saved},
                    }
                break
            except PermissionError:
                if attempt >= 9:
                    raise
                time.sleep(0.05)
            except (OSError, ValueError, TypeError):
                log("Ignoring unreadable status state")
                break
    return {"version": STATE_STORE_VERSION, "runs": {}}


def load_state(run_id: str) -> dict[str, Any]:
    store = load_state_store()
    state = store["runs"].get(run_id)
    if isinstance(state, dict):
        had_enabled_accounts = isinstance(state.get("enabled_accounts"), list)
        state["run_id"] = run_id
        state.setdefault("revision", 0)
        state.setdefault("published_revision", 0)
        state.setdefault("message_id", "")
        if not had_enabled_accounts:
            # Preserve the number of accounts represented by an older state
            # instead of implicitly enabling newly introduced accounts.
            legacy_enabled_count = 2
            for account_index, account in enumerate(ACCOUNT_KEYS, 1):
                if isinstance(state.get(account), dict):
                    legacy_enabled_count = max(legacy_enabled_count, account_index)
            state["enabled_accounts"] = list(ACCOUNT_KEYS[:legacy_enabled_count])
        for legacy_account, account in LEGACY_ACCOUNT_KEYS.items():
            if account not in state and isinstance(state.get(legacy_account), dict):
                state[account] = state.pop(legacy_account)
        enabled_accounts = set(state["enabled_accounts"])
        for account in ACCOUNT_KEYS:
            account_state = state.setdefault(account, {})
            for task_key, _ in TASKS:
                account_state.setdefault(task_key, "pending")
                if account not in enabled_accounts:
                    account_state[task_key] = "skipped"
        return state
    return new_state(run_id)


def save_state(state: dict[str, Any]) -> None:
    state["updated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    store = load_state_store()
    runs = store.setdefault("runs", {})
    run_id = str(state["run_id"])
    runs[run_id] = state
    if len(runs) > MAX_STORED_RUNS:
        newest_run_ids = sorted(
            runs,
            key=lambda saved_run_id: (
                str(runs[saved_run_id].get("updated_at", "")),
                saved_run_id,
            ),
            reverse=True,
        )[:MAX_STORED_RUNS]
        store["runs"] = {
            saved_run_id: runs[saved_run_id] for saved_run_id in newest_run_ids
        }
    store["version"] = STATE_STORE_VERSION
    temporary = STATE_PATH.with_name(
        f"{STATE_PATH.name}.{os.getpid()}.{time.time_ns()}.tmp"
    )
    try:
        temporary.write_text(
            json.dumps(store, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        for attempt in range(20):
            try:
                os.replace(temporary, STATE_PATH)
                return
            except PermissionError:
                # Virus scanners and file indexers can briefly hold the JSON
                # destination even though our own processes are serialized.
                if attempt >= 19:
                    raise
                time.sleep(0.05)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def save_status_event(state: dict[str, Any]) -> None:
    state["revision"] = int(state.get("revision", 0)) + 1
    save_state(state)


def event_snapshot_path(run_id: str) -> Path:
    safe_run_id = re.sub(r"[^A-Za-z0-9_-]", "_", run_id)
    return ROOT / f"discord_status_events_{safe_run_id}.ini"


def resolve_task_status(current_status: str, incoming_status: str) -> str:
    """Apply monotonic task semantics to delayed or replayed status events."""
    if current_status in {"error", "blocked"}:
        return current_status
    if current_status in {"success", "warning"} and incoming_status in {"running", "skipped"}:
        return current_status
    if current_status == "warning" and incoming_status == "success":
        return current_status
    if current_status == "skipped" and incoming_status == "running":
        return current_status
    return incoming_status


def load_persisted_task_events(run_id: str) -> dict[str, dict[str, str]]:
    path = event_snapshot_path(run_id)
    if not path.exists():
        return {}

    for attempt in range(3):
        parser = configparser.ConfigParser(interpolation=None)
        try:
            with path.open("r", encoding="utf-8-sig") as stream:
                parser.read_file(stream)
            events: dict[str, dict[str, str]] = {}
            # Read legacy sections first so canonical accountN sections win
            # when both forms exist during migration.
            for raw_account in (*LEGACY_ACCOUNT_KEYS, *ACCOUNT_KEYS):
                if not parser.has_section(raw_account):
                    continue
                account = normalize_account_key(raw_account)
                account_events: dict[str, str] = {}
                for task_key, status in parser.items(raw_account):
                    normalized_status = status.strip().lower()
                    if task_key in TASK_LABELS and normalized_status in STATUS_DISPLAY:
                        account_events[task_key] = normalized_status
                if account_events:
                    events.setdefault(account, {}).update(account_events)
            return events
        except (OSError, configparser.Error) as exc:
            if attempt >= 2:
                log(f"Could not read task snapshot for run {run_id}: {type(exc).__name__}")
                return {}
            time.sleep(0.05)
    return {}


def merge_persisted_task_events(state: dict[str, Any]) -> bool:
    changed = False
    enabled_accounts = set(state.get("enabled_accounts", ACCOUNT_KEYS))
    for account, account_events in load_persisted_task_events(str(state["run_id"])).items():
        if account not in enabled_accounts:
            continue
        for task_key, incoming_status in account_events.items():
            current_status = str(state[account].get(task_key, "pending"))
            resolved_status = resolve_task_status(current_status, incoming_status)
            if resolved_status != current_status:
                state[account][task_key] = resolved_status
                changed = True
    return changed


def cleanup_old_event_snapshots() -> None:
    cutoff = time.time() - EVENT_SNAPSHOT_MAX_AGE_SECONDS
    for path in ROOT.glob("discord_status_events_*.ini"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def webhook_url_with_wait(webhook_url: str) -> str:
    separator = "&" if "?" in webhook_url else "?"
    return f"{webhook_url}{separator}wait=true"


def request_json(
    method: str,
    url: str,
    payload: dict[str, Any],
    *,
    dry_run: bool,
    attachment: bytes | None = None,
) -> dict[str, Any]:
    if dry_run:
        # Never write any portion of a webhook URL to disk; its token is a secret.
        log(f"DRY RUN {method} payload={json.dumps(payload, ensure_ascii=False)}")
        return {"id": "dry-run-message"}

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    content_type = "application/json; charset=utf-8"
    if attachment is not None:
        boundary = uuid.uuid4().hex
        filename = "recognition.png"
        embeds = [dict(embed) for embed in payload.get("embeds", [])]
        if embeds:
            embeds[0]["image"] = {"url": f"attachment://{filename}"}
        upload = {**payload, "embeds": embeds, "attachments": [{"id": 0, "filename": filename}]}
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
                "Content-Type: application/json\r\n\r\n").encode("ascii")
        body += json.dumps(upload, ensure_ascii=False).encode("utf-8")
        body += (f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"{filename}\"\r\n"
                 "Content-Type: image/png\r\n\r\n").encode("ascii")
        body += attachment + f"\r\n--{boundary}--\r\n".encode("ascii")
        content_type = f"multipart/form-data; boundary={boundary}"
    for attempt in range(4):
        request = urllib.request.Request(
            url,
            data=body,
            method=method,
            headers={
                "Content-Type": content_type,
                "User-Agent": "KingshotClickermannStatus/1.0",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                response_body = response.read()
                if not response_body:
                    return {}
                return json.loads(response_body.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            response_body = exc.read().decode("utf-8", errors="replace")
            # Discord rejected the attachment; this response guarantees the
            # message was not accepted. Never retry as text after an ambiguous
            # timeout or server failure.
            if attachment is not None and exc.code in (400, 413):
                return request_json(method, url, payload, dry_run=dry_run)
            if exc.code == 429 and attempt < 3:
                try:
                    retry_after = float(json.loads(response_body).get("retry_after", 1.0))
                except (TypeError, ValueError, json.JSONDecodeError):
                    retry_after = 1.0
                time.sleep(max(retry_after, 0.25))
                continue
            if 500 <= exc.code < 600 and attempt < 3:
                time.sleep(1.0 + attempt)
                continue
            raise RuntimeError(f"Discord returned HTTP {exc.code}: {response_body[:300]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt >= 3:
                raise RuntimeError(f"Discord request failed: {exc}") from exc
            time.sleep(1.0 + attempt)
    raise RuntimeError("Discord request failed after retries")


def account_embed(account: str, state: dict[str, Any]) -> dict[str, Any]:
    lines: list[str] = []
    account_state = state[account]
    for task_key, task_label in TASKS:
        status = str(account_state.get(task_key, "pending"))
        icon, _ = STATUS_DISPLAY.get(status, STATUS_DISPLAY["pending"])
        lines.append(f"{icon} {task_label}")
    complete = all(value not in {"pending", "running"} for value in account_state.values())
    if any(value in {"error", "blocked"} for value in account_state.values()):
        color = 0xED4245
    elif any(value == "warning" for value in account_state.values()):
        color = 0xF47B67
    elif complete:
        color = 0x57F287
    else:
        color = 0xFEE75C
    enabled_accounts = state.get("enabled_accounts", ACCOUNT_KEYS)
    account_title = ACCOUNT_LABELS[account]
    if account not in enabled_accounts:
        account_title = f"{account_title} (OFF)"
    return {
        "title": account_title,
        "description": "\n".join(lines),
        "color": color,
    }


def status_payload(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": f"Kingshot automation · Run `{state['run_id']}`",
        "embeds": [account_embed(account, state) for account in ACCOUNT_KEYS],
        "allowed_mentions": {"parse": []},
    }


def publish_status(
    state: dict[str, Any],
    status_webhook_url: str,
    *,
    dry_run: bool,
) -> None:
    payload = status_payload(state)
    message_id = str(state.get("message_id", ""))
    if message_id:
        edit_url = f"{status_webhook_url.rstrip('/')}/messages/{message_id}"
        request_json("PATCH", edit_url, payload, dry_run=dry_run)
    else:
        response = request_json(
            "POST",
            webhook_url_with_wait(status_webhook_url),
            payload,
            dry_run=dry_run,
        )
        state["message_id"] = str(response.get("id", ""))
        if not state["message_id"]:
            raise RuntimeError("Discord created a status message without returning its ID")


def publish_latest_status(
    run_id: str,
    status_webhook_url: str,
    *,
    dry_run: bool,
) -> None:
    """Publish the newest durable snapshot without blocking later state writes."""
    # Discord calls are serialized separately from local state updates. This
    # prevents a slow PATCH or rate-limit retry from holding the state lock and
    # building a long queue of Clickermann notifier processes.
    with publish_lock():
        while True:
            with state_lock():
                state = load_state(run_id)
                target_revision = int(state.get("revision", 0))
                if (
                    state.get("message_id")
                    and int(state.get("published_revision", 0)) >= target_revision
                ):
                    return

            publish_status(state, status_webhook_url, dry_run=dry_run)

            with state_lock():
                latest = load_state(run_id)
                if state.get("message_id") and not latest.get("message_id"):
                    latest["message_id"] = state["message_id"]
                latest["published_revision"] = max(
                    int(latest.get("published_revision", 0)),
                    target_revision,
                )
                save_state(latest)
                latest_revision = int(latest.get("revision", 0))

            # Events saved while the request was in flight are folded into one
            # immediate follow-up PATCH. Waiting processes see the persisted
            # published revision and exit without sending a duplicate PATCH.
            if latest_revision == target_revision:
                return


def publish_error_payload(error_url: str, payload: dict, attachment: bytes | None, *, dry_run: bool) -> None:
    url = webhook_url_with_wait(error_url)
    if attachment is None:
        request_json("POST", url, payload, dry_run=dry_run)
    else:
        request_json("POST", url, payload, dry_run=dry_run, attachment=attachment)


def deduplicated_error(cycle: str, keys: list[str], fields: list[dict], publish, dry_run: bool,
                       *, still_valid=None) -> None:
    today = daily_cycle()
    if not re.fullmatch(r"[1-9][0-9]{0,8}", cycle) or int(cycle) > today:
        return
    if dry_run:
        if still_valid is None or still_valid():
            publish(fields)
        return
    with interprocess_lock(MERCHANT_ALERT_LOCK_PATH):
        # Re-evaluate the day after waiting for another sender. A worker
        # that began before 09:00 must not replace a new day's journal.
        today = daily_cycle()
        if int(cycle) > today:
            return
        try:
            state = json.loads(MERCHANT_ALERT_STATE_PATH.read_text(encoding="utf-8"))
            stored_cycle = int(state.get("cycle", 0))
            sent = set(state.get("sent", ())) if isinstance(state.get("sent"), list) else set()
        except (OSError, ValueError, TypeError, AttributeError):
            stored_cycle, sent = 0, set()
        if stored_cycle > today:
            stored_cycle, sent = 0, set()
        if int(cycle) < stored_cycle:
            return
        if int(cycle) != stored_cycle:
            sent = set()
        new = [(key, field) for key, field in zip(keys, fields) if key not in sent]
        if not new or len(sent) >= 1000 or (still_valid is not None and not still_valid()):
            return
        new = new[:1000 - len(sent)]
        publish([field for _, field in new])
        sent.update(key for key, _ in new)
        temporary = MERCHANT_ALERT_STATE_PATH.with_suffix(".tmp")
        temporary.write_text(json.dumps({"cycle": int(cycle), "sent": sorted(sent)}), encoding="utf-8")
        os.replace(temporary, MERCHANT_ALERT_STATE_PATH)


DAILY_WARNING_TASKS = {
    "ancient_trial": "Ancient Trial",
    "super_refinement_discount": "Super Refinement Discount",
}


def send_daily_navigation_error(error_url: str, request: str, account: str,
                                slot: str, stage: str, reason: str, *, dry_run: bool) -> None:
    messages = {
        "retry_failed": "Daily still failed after reopening Arrow once. The visit was stopped.",
        "arrow_close_failed": "Arrow could not be confirmed closed after the attempted recovery.",
        "refine_exit_failed": "Could not return to Town using Back after Truegold. Account blocked for this run.",
        "gourmet_town_unconfirmed": "Could not verify Town before or after the Gourmet Feast stamina popup. Account blocked for this run.",
        "refine_sequence_stopped": "Normal Refine stopped before the configured count because the screen or configuration changed.",
    }
    if (account not in ACCOUNT_KEYS or slot not in "0123456" or len(slot) != 1
            or stage not in {"top", "bottom", "refine"} or reason not in messages
            or not re.fullmatch(r"[0-9]+(?:_[0-9]+)*", request) or len(request) > 80):
        return
    field = {"name": stage.title(), "value": messages[reason], "inline": False}

    def publish(fields):
        payload = {"content": "⚠️ **Daily navigation failed**", "embeds": [{
            "title": f"{ACCOUNT_LABELS[account]} · Slot {slot}", "color": 0xFEE75C,
            "description": f"Request: {request}", "fields": fields,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }], "allowed_mentions": {"parse": []}}
        publish_error_payload(error_url, payload, None, dry_run=dry_run)

    deduplicated_error(str(daily_cycle()), [f"daily-nav:{account}:{slot}:{stage}:{reason}"],
                       [field], publish, dry_run)


def daily_warning_allowed(account: str, slot: str, cycle: str) -> bool:
    if cycle != str(daily_cycle()):
        return False
    config = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        config.read_string((ROOT / "countdown.ini").read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, configparser.Error):
        return False
    if config.get("discord_status", "enabled", fallback="0") != "1":
        return False
    start = config.get("daily", "alert_start_hour", fallback="20") or "20"
    if not re.fullmatch(r"[0-9]{1,8}", start) or int(start) > 23:
        return False
    hour, start_hour = datetime.now().hour, int(start)
    if start_hour < 9:
        if not start_hour <= hour < 9:
            return False
    elif not (hour >= start_hour or hour < 9):
        return False

    def enabled(key: str) -> bool:
        return config.get("accounts", f"{key}_enabled", fallback="1" if key in ACCOUNT_KEYS[:2] else "0") == "1"

    def configured_slot(key: str) -> str:
        return config.get("accounts", f"{key}_slot", fallback="") or "0"

    if not enabled(account) or configured_slot(account) != slot:
        return False
    peer = ACCOUNT_KEYS[(ACCOUNT_KEYS.index(account) + 3) % 6]
    for other in ACCOUNT_KEYS:
        if other == account or not enabled(other):
            continue
        other_slot = configured_slot(other)
        if (slot != "0" and other_slot == slot) or (other == peer and (slot == "0" or other_slot not in set("123456"))):
            return False
    return True


def send_daily_warning(error_url: str, request: str, account: str, slot: str, task: str,
                       stage: str, *, dry_run: bool) -> None:
    if account not in ACCOUNT_KEYS or task not in DAILY_WARNING_TASKS or stage not in {"top", "bottom"}:
        return
    if len(request) > 80 or not re.fullmatch(r"[0-9]+(?:_[0-9]+)*", request):
        return
    scan = read_response(ROOT, "daily", request, account.removeprefix("account"), slot)
    if scan is None:
        return
    result = scan["result"]
    cycle = result.get("cycle", "")
    shift = int(result["shift"])
    expected = {"stage": stage, "window_owner": "game", "status": "ok", "checkbox": "checked",
                "crop_rect": f"{shift},32,550,1007"}
    if any(result.get(key) != value for key, value in expected.items()) or not daily_warning_allowed(account, slot, cycle):
        return
    if result.get("checkbox_x") != str(327 + shift) or result.get("checkbox_y") != "690":
        return

    def in_daily_list(row) -> bool:
        x, y = row.get("x", ""), row.get("y", "")
        return bool(re.fullmatch(r"0|[1-9][0-9]{0,3}", x) and re.fullmatch(r"[1-9][0-9]{0,3}", y)
                    and shift + 285 <= int(x) <= shift + 355 and 278 <= int(y) <= 660)

    count = result.get("count", "")
    if not re.fullmatch(r"[1-9]|1[0-6]", count):
        return
    rows = [f"row{index}" for index in range(1, int(count) + 1)]
    if not all(scan.has_section(row) for row in rows):
        return
    matches = [scan[row] for row in rows if scan[row].get("key") == task]
    if len(matches) != 1 or matches[0].get("button") != "arrow" or not in_daily_list(matches[0]):
        return

    field = {"name": DAILY_WARNING_TASKS[task], "value": "Still visible in Daily. Please complete it before the 09:00 reset.",
             "inline": False}

    def publish(fields):
        payload = {"content": "⚠️ **Daily action remaining**", "embeds": [{
            "title": f"{ACCOUNT_LABELS[account]} · Slot {slot}", "color": 0xFEE75C,
            "description": f"Request: {request}", "fields": fields,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }], "allowed_mentions": {"parse": []}}
        publish_error_payload(error_url, payload, None, dry_run=dry_run)

    deduplicated_error(cycle, [f"daily:{account}:{task}"], [field], publish, dry_run,
                       still_valid=lambda: daily_warning_allowed(account, slot, cycle))


def recognition_crop_matches(scan, helper: str) -> bool:
    result = scan["result"]
    if helper == "merchant":
        crop = result.get("crop", "")
    elif helper in {"town", "popup", "mobilization", "rally_reward", "daily"}:
        crop = result.get("crop_rect", "")
    else:
        crop = scan.get("diagnostics", "crop_rect", fallback="")
    return bool(crop and result.get("recognition_crop") == crop)


def recent_recognition_cycle(cycle: str) -> bool:
    today = daily_cycle()
    return bool(re.fullmatch(r"[1-9][0-9]{0,8}", cycle) and today - 1 <= int(cycle) <= today)


def matching_recognition(helper: str, request: str, account: str, slot: str, issue: str, scope: str = "none"):
    if account not in ACCOUNT_KEYS:
        return None
    scan = read_response(ROOT, helper, request, account.removeprefix("account"), slot)
    if scan is None:
        return None
    result = scan["result"]
    if not recognition_crop_matches(scan, helper) or result.get("recognition_issue") != issue or not recent_recognition_cycle(result.get("recognition_cycle", "")):
        return None
    if helper in {"merchant", "popup", "rally_reward"} and (result.get("cycle") != scope or result.get("recognition_cycle") != scope):
        return None
    if helper == "intel" and (result.get("epoch") != scope or not re.fullmatch(r"[1-9][0-9]{0,9}", scope)
                              or int(scope) // 10 != int(result["recognition_cycle"]) or int(scope) % 10 not in (1, 2, 3)):
        return None
    status = result.get("status")
    valid = False
    if helper == "town":
        valid = result.get("state") == "unknown" and ((issue == "town_unknown" and status == "ok") or (issue == "town_scan_failed" and status == "error"))
        if issue == "town_reconnect_failed":
            valid = (status == "ok" and result.get("state") == "unknown"
                     and scan.get("diagnostics", "window_owner", fallback="") == "game")
        if issue == "town_no_progress" and status == "ok":
            reasons = {"back": {"click_limit", "same_frame", "same_heading"},
                       "world": {"click_limit", "same_frame", "world_already_switched"}}
            valid = result.get("no_progress_reason") in reasons.get(result.get("state"), set())
    elif helper == "mobilization":
        valid = (
            scope in {"entry", "board", "detail", "confirm", "exit"}
            and result.get("stage") == scope
            and result.get("crop_rect") == f"{result.get('shift')},32,550,1007"
            and ((issue == "mobilization_uncertain" and status in {"ok", "hold"}
                  and result.get("action") in {"hold", "skip", "close"})
                 or (issue == "mobilization_scan_failed" and status in {"error", "hold"}
                     and result.get("action") == "hold"))
        )
    elif helper == "rally_reward":
        valid = (result.get("crop_rect") == f"{result.get('shift')},115,550,315"
                 and ((issue == "rally_reward_unread" and status == "ok" and result.get("count") == "1"
                       and result.get("source") == "unknown" and result.get("window_owner") == "game")
                      or (issue == "rally_reward_popup_unknown" and status == "hold" and result.get("source") == "unknown")))
    elif helper == "daily":
        valid = (scope in {"top", "bottom", "refine"} and result.get("stage") == scope
                 and result.get("crop_rect") == f"{result.get('shift')},32,550,1007"
                 and result.get("cycle") == result.get("recognition_cycle") == str(daily_cycle())
                 and status == "hold" and issue in {"daily_uncertain", "daily_scan_failed"})
    elif helper == "intel":
        valid = (issue == "intel_scan_failed" and status == "error") or (issue == "intel_uncertain" and status == "uncertain" and result.get("count") == "0") or (issue == "intel_empty_map_unconfirmed" and status == "ok" and result.get("count") == "0" and scan.get("diagnostics", "empty_map_green", fallback="") != "9099789" and scan.get("diagnostics", "empty_map_white", fallback="") != "16777215")
    elif helper == "merchant":
        valid = ((issue == "merchant_scan_failed" and status == "error")
                 or (issue == "merchant_view_unconfirmed" and status == "error" and result.get("detail") == issue)
                 or (status == "ok" and result.get("action") == "hold" and result.get("eligible_count") == "0" and (
                     (issue == "merchant_board_unconfirmed" and result.get("complete") == "0") or
                     (issue in {"unknown_refresh_balance", "unknown_refresh_affordability"} and result.get("detail") == issue))))
    elif helper == "popup":
        valid = status == "hold" and (issue == "merchant_popup_failed" or (issue in {
            "buy_title_unconfirmed", "quantity_controls_unconfirmed", "quantity_unconfirmed", "item_unconfirmed",
            "gold_button_unconfirmed", "gem_button_unconfirmed", "price_unconfirmed"} and result.get("detail") == issue))
    elif helper == "training":
        valid = (issue == "training_scan_failed" and status == "error") or (issue == "training_timer_unread" and status == "ok")
    return scan if valid else None


def recognition_attachment(helper: str, scan):
    if helper == "town" and scan.get("diagnostics", "window_owner", fallback="") != "game":
        return None
    if helper in {"mobilization", "rally_reward", "daily"} and scan["result"].get("window_owner") != "game":
        return None
    if helper == "mobilization" and scan["result"].get("stage") == "detail":
        # A batch writes each control result before finishing the remaining
        # crops and saving evidence. The asynchronous alert can wait for the
        # popup image without blocking the macro or scanner.
        return load_attachment(ROOT, helper, scan["result"], wait=12.0)
    return load_attachment(ROOT, helper, scan["result"])


def send_recognition_error(error_url: str, request: str, helper: str, account: str, slot: str,
                           issue: str, scope: str = "none", extra: str = "none", card: str = "0", *, dry_run: bool) -> None:
    scan = matching_recognition(helper, request, account, slot, issue, scope)
    if scan is None:
        return
    result = scan["result"]
    if helper == "popup":
        if result.get("board_id") != extra or result.get("card") != card:
            return
        board = read_response(ROOT, "merchant", extra, account.removeprefix("account"), slot)
        if (board is None or board["result"].get("cycle") != scope or board["result"].get("action") != "probe"
                or not re.fullmatch(r"(?:[1-9]|1[0-9]|2[0-4])", card)
                or not board.has_section(f"offer{card}") or board[f"offer{card}"].get("decision") != "probe"):
            return
    if helper == "mobilization":
        valid_cards = {"0"} if scope in {"entry", "exit"} else {"1", "2"}
        if card not in valid_cards or result.get("card") != card:
            return
        reason = result.get("reason", "")
        if not re.fullmatch(r"[a-z0-9_]{1,80}", reason):
            reason = issue
        fields = [{"name": "Recognition", "value": f"{issue} ({scope}, card {card}): {reason}", "inline": False}]
        key = f"{helper}:{account}:{slot}:{issue}:{scope}:{card}"
        if scope == "detail":
            # Separate a covered popup or uncertain icon from an unread amount.
            # Report distinct verified popup objectives in the same card, while
            # suppressing repeated visits to the same unchanged mission.
            fingerprint = result.get("objective_fingerprint", "")
            key += ":" + reason
            if re.fullmatch(r"[0-9a-f]{64}", fingerprint):
                key += ":" + fingerprint
        keys = [key]
    elif helper == "rally_reward":
        message = ("Reward count and color unreadable. Provisional quota: 1; confirmation stays pending."
                   if issue == "rally_reward_unread" else "Reward Details popup could not be verified. Confirmation stays pending.")
        fields = [{"name": "Rally quota", "value": message, "inline": False}]
        # Each new zero-confirmation observation has its own screenshot.
        keys = [f"{helper}:{account}:{slot}:{issue}:{request}"]
    elif helper == "daily":
        if card != "0" or extra != "none":
            return
        reason = result.get("reason", "")
        if not re.fullmatch(r"[a-z0-9_]{1,80}", reason):
            reason = issue
        fields = [{"name": "Recognition", "value": f"{issue} ({scope}): {reason}", "inline": False}]
        keys = [f"{helper}:{account}:{slot}:{issue}:{scope}:{reason}"]
    elif helper == "training":
        allowed = {"infantry", "cavalry", "archer"}
        rows = set(result.get("recognition_rows", "").split(","))
        selected = set(extra.split(","))
        if not rows <= allowed or not selected <= allowed:
            return
        selected &= rows
        if not selected:
            return
        reasons = {}
        for row in sorted(selected):
            reason = scan.get("diagnostics", f"{row}_reason", fallback="") if issue == "training_timer_unread" else issue
            if issue == "training_scan_failed" or reason in TRAINING_UNREAD_REASONS:
                reasons[row] = reason
        if not reasons:
            return
        fields = [{"name": row.title(), "value": reason, "inline": True} for row, reason in reasons.items()]
        keys = [f"{helper}:{account}:{slot}:{issue}:{row}:{reason}" for row, reason in reasons.items()]
    else:
        fields = [{"name": "Recognition", "value": issue, "inline": False}]
        keys = [f"{helper}:{account}:{slot}:{issue}"]
    def publish(new_fields):
        payload = {"content": f"⚠️ **{helper.upper()} - Recognition failed**",
                   "embeds": [{"title": f"{ACCOUNT_LABELS[account]} · Slot {slot}", "color": 0xFEE75C,
                               "description": f"Request: {request}", "fields": new_fields,
                               "timestamp": datetime.now(timezone.utc).isoformat()}], "allowed_mentions": {"parse": []}}
        publish_error_payload(error_url, payload, recognition_attachment(helper, scan), dry_run=dry_run)
    deduplicated_error(result["recognition_cycle"], keys, fields, publish, dry_run)


def send_intel_batch_error(error_url: str, request: str, epoch: str, contexts_raw: str, source: str, *, dry_run: bool) -> None:
    """The shared capture failed before any image existed. One warning per batch group."""
    contexts = [part.split(":") for part in contexts_raw.split(",")]
    if not (1 <= len(contexts) <= 3 and re.fullmatch(r"[1-9][0-9]{0,9}", epoch)
            and all(len(part) == 3 and valid_context(request, *part) for part in contexts)):
        return
    group = (int(contexts[0][0]) - 1) // 3
    if (any((int(account) - 1) // 3 != group for account, _, _ in contexts)
            or len({account for account, _, _ in contexts}) != len(contexts)):
        return
    if source == "marker":
        path = ROOT / f"intel_scan_{request}_batch.ini"
        conf = configparser.ConfigParser(interpolation=None)
        try:
            age = time.time() - path.stat().st_mtime
            if not -2 <= age <= EVENT_AGE or path.is_symlink():
                return
            conf.read(path, encoding="utf-8-sig")
            result = conf["result"]
            expected = {"request_id": request, "epoch": epoch, "status": "desktop_error", "contexts": contexts_raw}
            if any(result.get(k) != v for k, v in expected.items()):
                return
        except (OSError, ValueError, TypeError, KeyError, configparser.Error):
            return
    else:
        context = next((part for part in contexts if part[0] == source), None)
        if context is None:
            return
        account, slot, _ = context
        conf = read_response(ROOT, "intel", f"{request}_{account}", account, slot)
        if conf is None:
            return
        result = conf["result"]
        if (result.get("epoch") != epoch or result.get("status") != "error"
                or result.get("recognition_issue") != "intel_scan_failed"
                or conf.get("diagnostics", "desktop_capture_failed", fallback="") != "1"
                or conf.get("diagnostics", "batch_contexts", fallback="") != contexts_raw):
            return
    cycle = result.get("recognition_cycle", "")
    if not recent_recognition_cycle(cycle) or int(epoch) // 10 != int(cycle) or int(epoch) % 10 not in (1, 2, 3):
        return
    accounts = ", ".join(f"{ACCOUNT_LABELS['account' + account]} (slot {slot})" for account, slot, _ in contexts)
    fields = [{"name": "Recognition", "value": "Desktop capture failed before an image was available.", "inline": False}]
    def publish(new_fields):
        payload = {"content": "⚠️ **INTEL - Shared desktop capture failed**",
                   "embeds": [{"title": accounts, "description": f"Request: {request}", "fields": new_fields,
                               "color": 0xFEE75C, "timestamp": datetime.now(timezone.utc).isoformat()}], "allowed_mentions": {"parse": []}}
        publish_error_payload(error_url, payload, None, dry_run=dry_run)
    deduplicated_error(cycle, [f"intel_batch:{group}:desktop_capture_failed"], fields, publish, dry_run)


def send_reconnect_result(error_url: str, request: str, account: str, slot: str,
                          status: str, evidence: str, *, dry_run: bool) -> None:
    if (account not in ACCOUNT_KEYS or not re.fullmatch(r"[0-6]", slot)
            or status not in {"success", "failed"} or not re.fullmatch(r"\d+_\d+_\d+", request)):
        return
    success = status == "success"
    attachment = None
    if not success and evidence != "none":
        scan = matching_recognition("town", evidence, account, slot, "town_reconnect_failed")
        if scan is not None:
            attachment = recognition_attachment("town", scan)
    embed = {
        "title": f"{ACCOUNT_LABELS[account]} · Slot {slot}",
        "description": f"Request: {request}",
        "color": 0x57F287 if success else 0xED4245,
    }
    if success:
        japanese = "✅ **再接続に成功しました**\n都市画面への復帰を確認しました。"
        english = "✅ **Reconnect succeeded**\nConfirmed the return to TownView."
    else:
        japanese = "⚠️ **再接続に失敗しました**\n再試行と復旧処理の後も都市画面の確認に失敗しました。"
        english = "⚠️ **Reconnect failed**\nTownView could not be confirmed after retries and recovery."
        if attachment is None:
            japanese += "\n最後の確認時の画面を添付できませんでした。"
            english += "\nNo game screenshot was available from the final check."
    publish_error_payload(error_url, {"content": f"{japanese}\n\n{english}", "embeds": [embed],
                                       "allowed_mentions": {"parse": []}}, attachment, dry_run=dry_run)


def send_town_error(
    error_webhook_url: str,
    run_id: str,
    account: str,
    phase: str,
    task_key: str,
    previous_task_key: str,
    actual_color: str,
    recovery: str,
    *,
    dry_run: bool,
    recognition_request: str = "",
    recognition_slot: str = "",
) -> None:
    account = normalize_account_key(account)
    account_label = ACCOUNT_LABELS.get(account, account)
    task_label = TASK_LABELS.get(task_key, task_key)
    previous_label = TASK_LABELS.get(previous_task_key, previous_task_key or "None")
    x, y = TOWN_VIEW_POINTS.get(account, (0, 0))
    phase_label = "before action" if phase == "before" else "after action"
    payload = {
        "content": "🚨 **TOWN VIEW CHECK FAILED**",
        "embeds": [
            {
                "title": account_label,
                "color": 0xED4245,
                "fields": [
                    {"name": "Phase", "value": phase_label, "inline": True},
                    {"name": "Action", "value": task_label, "inline": True},
                    {"name": "Previous action", "value": previous_label, "inline": True},
                    {"name": "Check point", "value": f"({x}, {y})", "inline": True},
                    {"name": "Expected / actual", "value": f"{TOWN_VIEW_EXPECTED_COLOR} / {actual_color}", "inline": True},
                    {"name": "Recovery", "value": recovery.replace("_", " "), "inline": True},
                    {"name": "Run", "value": run_id, "inline": True},
                ],
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ],
        "allowed_mentions": {"parse": []},
    }
    if recognition_request:
        issue = {"smart_unknown": "town_unknown", "smart_scan_failed": "town_scan_failed",
                 "smart_no_progress": "town_no_progress"}.get(recovery)
        scan = matching_recognition("town", recognition_request, account, recognition_slot, issue) if issue else None
        if scan is None:
            optional = read_response(ROOT, "town", recognition_request, account.removeprefix("account"), recognition_slot)
            if optional is not None and not recent_recognition_cycle(optional["result"].get("recognition_cycle", "")):
                return
            # The legacy Town alert is valid on its own. An unavailable or
            # mismatched optional response cannot supply an attachment.
            if account in ACCOUNT_KEYS and recognition_slot in {str(n) for n in range(7)} and issue:
                def publish_text(_):
                    publish_error_payload(error_webhook_url, payload, None, dry_run=dry_run)
                deduplicated_error(str(daily_cycle()), [f"town:{account}:{recognition_slot}:{issue}"], [{}], publish_text, dry_run)
            else:
                publish_error_payload(error_webhook_url, payload, None, dry_run=dry_run)
            return
        result = scan["result"]
        payload["embeds"][0]["fields"].append({"name": "Request", "value": recognition_request, "inline": False})
        payload["embeds"][0]["title"] = f"{account_label} · Slot {recognition_slot}"
        owner = scan.get("diagnostics", "window_owner", fallback="unavailable")
        if issue == "town_no_progress":
            fields = payload["embeds"][0]["fields"]
            fields.append({"name": "Stop reason", "value": result["no_progress_reason"], "inline": True})
            if owner in {"game", "other", "mixed", "changed", "unavailable"}:
                pid = scan.get("diagnostics", "window_pid", fallback="")
                hwnd = scan.get("diagnostics", "window_hwnd", fallback="")
                identity = f"{owner} (PID {pid}, HWND {hwnd})" if pid.isdecimal() and hwnd.isdecimal() else owner
                fields.append({"name": "Visible window", "value": identity, "inline": True})
        def publish(_):
            attachment = recognition_attachment("town", scan)
            publish_error_payload(error_webhook_url, payload, attachment, dry_run=dry_run)
        deduplicated_error(result["recognition_cycle"], [f"town:{account}:{recognition_slot}:{issue}"], [{}], publish, dry_run)
    else:
        publish_error_payload(error_webhook_url, payload, None, dry_run=dry_run)


def send_config_error(
    error_webhook_url: str,
    run_id: str,
    account: str,
    task_key: str,
    config_key: str,
    fallback: str,
    *,
    dry_run: bool,
) -> None:
    account = normalize_account_key(account)
    account_label = ACCOUNT_LABELS.get(account, account)
    task_label = TASK_LABELS.get(task_key, task_key)
    payload = {
        "content": "🚨 **CONFIGURATION ERROR**",
        "embeds": [
            {
                "title": account_label,
                "color": 0xED4245,
                "fields": [
                    {"name": "Action", "value": task_label, "inline": True},
                    {"name": "Missing/invalid key", "value": config_key, "inline": True},
                    {"name": "Fallback", "value": fallback.replace("_", " "), "inline": True},
                    {"name": "Script", "value": "Continues running", "inline": True},
                    {"name": "Run", "value": run_id, "inline": True},
                ],
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ],
        "allowed_mentions": {"parse": []},
    }
    request_json(
        "POST",
        webhook_url_with_wait(error_webhook_url),
        payload,
        dry_run=dry_run,
    )

def send_merchant_unread(
    error_webhook_url: str,
    request_id: str,
    account: str,
    slot: str,
    cycle: str,
    mode: str,
    selected: str = "0",
    probe_issue: str = "none",
    popup_request: str = "",
    *,
    dry_run: bool,
) -> None:
    """Warn only for unread cells in the correlated, valid merchant scan."""
    if (not re.fullmatch(r"[0-9_]{1,78}", request_id)
            or account not in ACCOUNT_KEYS or not re.fullmatch(r"[0-6]", slot)
            or not re.fullmatch(r"[1-9][0-9]{0,8}", cycle)
            or mode not in {"hold", "probe", "refresh"} or not re.fullmatch(r"[0-9]{1,2}", selected)):
        return
    account_number = account.removeprefix("account")
    if slot == "0" and int(account_number) > 3:
        return
    response_path = ROOT / f"merchant_scan_{request_id}.ini"
    scan = configparser.ConfigParser(interpolation=None)
    try:
        if time.time() - response_path.stat().st_mtime > 600:
            return
        scan.read(response_path, encoding="utf-8-sig")
        result = scan["result"]
        expected = {"request_id": request_id, "account": account_number, "slot": slot,
                    "cycle": cycle, "status": "ok", "complete": "1",
                    "action": "hold" if mode == "refresh" else mode, "eligible_count": "0"}
        if any(result.get(key) != value for key, value in expected.items()):
            return
        count = int(result["count"])
        if not 1 <= count <= 24:
            return
        if "shift" in result and result.get("shift") != str((int(account_number) - 1) % 3 * 600):
            return
    except (OSError, ValueError, KeyError, configparser.Error):
        return

    fields = []
    keys = []
    issue_labels = {"item_unconfirmed": "kind", "price_unconfirmed": "price",
                    "quantity_unconfirmed": "availability", "gem_button_unconfirmed": "currency"}
    if mode == "refresh":
        if (selected != "0" or probe_issue != "unknown_refresh"
                or result.get("detail") != "unknown_refresh"
                or result.get("refresh_kind") != "unknown"
                or result.get("refresh_price") != ""
                or any(not scan.has_section(f"offer{index}")
                       or scan[f"offer{index}"].get("decision") not in {"skip", "unaffordable"}
                       or scan[f"offer{index}"].get("eligible") != "0"
                       for index in range(1, count + 1))):
            return
        keys.append(f"{account}:{slot}:unknown_refresh")
        fields.append({"name": "Refresh button", "value": f"Unread: unknown_refresh\nRequest: {request_id}",
                       "inline": False})
    for index in range(1, count + 1) if mode != "refresh" else ():
        if int(selected) not in (0, index):
            continue
        try:
            offer = scan[f"offer{index}"]
            if offer.get("decision") not in ({"unknown", "probe"} if mode == "hold" else {"probe"}):
                continue
            reasons = set(offer.get("unread_reason", "").split(","))
            if not reasons or not reasons <= {"kind", "currency", "price", "availability"}:
                continue
            if probe_issue in issue_labels:
                reasons.add(issue_labels[probe_issue])
            row, column, x, y = (int(offer[key]) for key in ("row", "column", "x", "y"))
            signature = offer["visual_signature"]
            if not (1 <= row <= 24 and 1 <= column <= 3 and 0 <= x < 1920 and 0 <= y < 1080
                    and re.fullmatch(r"[a-f0-9]{64}", signature)):
                continue
        except (KeyError, ValueError):
            continue
        keys.append(f"{account}:{slot}:{row}:{column}:{signature}")
        fields.append({"name": f"Row {row}, column {column}",
                       "value": f"Unread: {', '.join(sorted(reasons))}\nPosition: ({x}, {y})",
                       "inline": False})
    if not fields:
        return
    expected_issue = {"hold": "unread_offer", "probe": "unread_currency", "refresh": "unknown_refresh"}[mode]
    attachment_result = result if (result.get("recognition_issue") == expected_issue and result.get("recognition_cycle") == cycle and recognition_crop_matches(scan, "merchant")) else {}
    attachment_helper = "merchant"
    if popup_request:
        if mode != "probe":
            return
        popup = matching_recognition("popup", popup_request, account, slot, probe_issue, cycle)
        if popup is not None and popup["result"].get("board_id") == request_id and popup["result"].get("card") == selected:
            attachment_result = popup["result"]
            attachment_helper = "popup"
        else:
            attachment_result = {}  # Preserve the independently validated board warning as text.
    elif mode == "probe" and probe_issue != "none":
        # Older macros can send a text warning but never attach a board image
        # as if it were evidence from the subsequent Buy popup.
        attachment_result = {}

    def publish(new_fields: list[dict[str, Any]]) -> None:
        subject = "Unread refresh" if mode == "refresh" else "Unread offer"
        payload = {"content": f"⚠️ **NOMADIC MERCHANT - {subject}**",
                   "embeds": [{"title": f"{ACCOUNT_LABELS[account]} · Slot {slot}",
                               "color": 0xFEE75C, "fields": new_fields,
                               "description": "Merchant left pending after the retry.",
                               "timestamp": datetime.now(timezone.utc).isoformat()}],
                   "allowed_mentions": {"parse": []}}
        attachment = load_attachment(ROOT, attachment_helper, attachment_result)
        publish_error_payload(error_webhook_url, payload, attachment, dry_run=dry_run)

    deduplicated_error(cycle, keys, fields, publish, dry_run)


IN_GAME_ACTION_MESSAGES = {
    "tech": ("Tech Research", "Tech research is idle. Please open the game to start research.\n科学研究が休止中です。ゲーム内で研究を開始してください。"),
    "master": ("Master Skill", "Master skill learning is idle. Please open the game and start learning.\nマスターのスキル学習が休止中です。ゲーム内で学習を開始してください。"),
}


def load_in_game_action_webhook(env: dict[str, str]) -> str:
    """Prefer the local dedicated webhook file; support the earlier env setting."""
    try:
        raw = (ROOT / "in-game-action-required.txt").read_bytes()
    except FileNotFoundError:
        return env.get("DISCORD_IN_GAME_ACTION_WEBHOOK_URL", "").strip()
    except OSError:
        log("In-game action webhook file could not be read")
        return ""

    try:
        encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        url = raw.decode(encoding).strip()
    except UnicodeError:
        log("In-game action webhook file has an unsupported encoding")
        return ""
    # Only accept an incoming Discord webhook, never an unrelated HTTPS endpoint.
    webhook_pattern = r"https://(?:(?:canary|ptb)\.)?(?:discord\.com|discordapp\.com)/api(?:/v[1-9][0-9]*)?/webhooks/[0-9]+/[A-Za-z0-9._-]+/?(?:\?[^\s#]+)?"
    if not re.fullmatch(webhook_pattern, url):
        log("In-game action webhook file must contain one Discord webhook URL")
        return ""
    return url


def current_in_game_episodes(account: str, slot: str, episodes: dict[str, str]) -> dict[str, str]:
    """The synchronous producer owns each idle episode; ignore superseded events."""
    config = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        config.read_string((ROOT / "countdown.ini").read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, configparser.Error):
        return {}
    def enabled(key: str) -> bool:
        value = config.get("accounts", f"{key}_enabled", fallback="")
        if value not in {"0", "1"}:
            return key in ACCOUNT_KEYS[:2]
        return value == "1"

    configured_slot = config.get("accounts", f"{account}_slot", fallback="")
    if not enabled(account) or (configured_slot or "0") != slot:
        return {}
    peer = ACCOUNT_KEYS[(ACCOUNT_KEYS.index(account) + 3) % 6]
    for other in ACCOUNT_KEYS:
        if other == account or not enabled(other):
            continue
        other_slot = config.get("accounts", f"{other}_slot", fallback="")
        if (slot != "0" and other_slot == slot) or (other == peer and (slot == "0" or other_slot not in "123456" or len(other_slot) != 1)):
            return {}
    return {
        kind: episode for kind, episode in episodes.items()
        if config.get("in_game_action_required", f"{account}_{kind}_state", fallback="") == f"idle_{episode}"
    }


def send_in_game_action(webhook_url: str, account: str, slot: str, tech: str, master: str, *, dry_run: bool) -> None:
    if account not in ACCOUNT_KEYS or slot not in set("0123456") or (slot == "0" and account not in ACCOUNT_KEYS[:3]):
        return
    episodes = {kind: episode for kind, episode in (("tech", tech), ("master", master))
                if re.fullmatch(r"[0-9]{1,12}_[0-9]{1,10}", episode)}
    if not episodes:
        return
    if not webhook_url and not dry_run:
        log("In-game action webhook is not configured; alert remains pending")
        return
    with interprocess_lock(IN_GAME_ACTION_LOCK_PATH):
        episodes = current_in_game_episodes(account, slot, episodes)
        if not episodes:
            return
        try:
            stored = json.loads(IN_GAME_ACTION_STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            stored = {}
        if not isinstance(stored, dict):
            stored = {}
        new = {kind: episode for kind, episode in episodes.items()
               if stored.get(f"{account}_{kind}") != episode}
        if not new:
            return
        payload = {"embeds": [{
            "title": "In-game action required / ゲーム内での操作が必要です",
            "description": f"{ACCOUNT_LABELS[account]} (Slot {slot})",
            "fields": [{"name": IN_GAME_ACTION_MESSAGES[kind][0],
                        "value": IN_GAME_ACTION_MESSAGES[kind][1], "inline": False} for kind in new],
        }], "allowed_mentions": {"parse": []}}
        try:
            request_json("POST", webhook_url_with_wait(webhook_url), payload, dry_run=dry_run)
        except Exception as exc:
            # Never log a webhook URL or token from a transport exception.
            log(f"In-game action alert failed: {type(exc).__name__}; account={account}")
            return
        if not dry_run:
            stored.update({f"{account}_{kind}": episode for kind, episode in new.items()})
            temporary = IN_GAME_ACTION_STATE_PATH.with_suffix(".tmp")
            temporary.write_text(json.dumps(stored), encoding="utf-8")
            os.replace(temporary, IN_GAME_ACTION_STATE_PATH)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 0

    env = load_env()
    status_url = env.get("DISCORD_STATUS_WEBHOOK_URL", "").strip()
    error_url = env.get("DISCORD_ERROR_WEBHOOK_URL", "").strip()
    dry_run = env.get("DISCORD_STATUS_DRY_RUN", "0").strip() == "1"
    command = argv[1].lower()
    run_id = argv[2] if len(argv) > 2 else "unknown"

    # Dedicated human-action alerts are independent of the checklist and error channels.
    if command == "in-game-action":
        if len(argv) == 6:
            send_in_game_action(load_in_game_action_webhook(env),
                                *argv[2:6], dry_run=dry_run)
        return 0

    if command == "daily-warning":
        if len(argv) == 7:
            if error_url or dry_run:
                send_daily_warning(error_url, run_id, *argv[3:7], dry_run=dry_run)
            else:
                log("Error webhook is not configured; Daily warning was not sent")
        return 0

    if command == "daily-navigation-error":
        if len(argv) == 7:
            if error_url or dry_run:
                send_daily_navigation_error(error_url, run_id, *argv[3:7], dry_run=dry_run)
            else:
                log("Error webhook is not configured; Daily navigation warning was not sent")
        return 0

    if command == "reconnect-result":
        if len(argv) == 7:
            if error_url or dry_run:
                send_reconnect_result(error_url, run_id, *argv[3:7], dry_run=dry_run)
            else:
                log("Error webhook is not configured; reconnect result was not sent")
        return 0

    if command not in {"town-error", "config-error", "merchant-unread", "recognition-error", "intel-batch-error"} and not status_url and not dry_run:
        log("Status webhook is not configured; event ignored")
        return 0

    # Error notifications do not read or mutate the checklist state. Keep the
    # network request outside state_lock so a slow error webhook cannot delay
    # task updates queued by asynchronous Clickermann EXECUTE calls.
    if command == "merchant-unread" and len(argv) >= 7:
        if error_url or dry_run:
            send_merchant_unread(error_url, run_id, *argv[3:7],
                                 argv[7] if len(argv) > 7 else "0",
                                 argv[8] if len(argv) > 8 else "none", argv[9] if len(argv) > 9 else "", dry_run=dry_run)
        else:
            log("Error webhook is not configured; Merchant unread alert was not sent")
        return 0

    if command == "intel-batch-error" and len(argv) >= 6:
        if error_url or dry_run:
            send_intel_batch_error(error_url, run_id, *argv[3:6], dry_run=dry_run)
        else:
            log("Error webhook is not configured; Intel batch error was not sent")
        return 0

    if command == "recognition-error" and len(argv) >= 8:
        if error_url or dry_run:
            send_recognition_error(error_url, run_id, *argv[3:8],
                                   argv[8] if len(argv) > 8 else "none",
                                   argv[9] if len(argv) > 9 else "0", dry_run=dry_run)
        else:
            log("Error webhook is not configured; recognition alert was not sent")
        return 0

    if command == "town-error" and len(argv) >= 9:
        account, phase, task_key, previous, actual, recovery = argv[3:9]
        if error_url or dry_run:
            send_town_error(
                error_url,
                run_id,
                account,
                phase,
                task_key,
                previous,
                actual,
                recovery,
                dry_run=dry_run,
                recognition_request=argv[9] if len(argv) > 9 else "",
                recognition_slot=argv[10] if len(argv) > 10 else "",
            )
        else:
            log("Error webhook is not configured; Town error was not sent")
        return 0

    if command == "config-error" and len(argv) >= 7:
        account, task_key, config_key, fallback = argv[3:7]
        if error_url or dry_run:
            send_config_error(
                error_url,
                run_id,
                account,
                task_key,
                config_key,
                fallback,
                dry_run=dry_run,
            )
        else:
            log("Error webhook is not configured; configuration error was not sent")
        return 0

    if command == "start":
        # A caller without enable flags is a legacy caller. Preserve
        # the old two-window behavior instead of clicking an unconfigured third
        # window.
        enabled_accounts = set(ACCOUNT_KEYS[:2])
        if len(argv) >= 4:
            enabled_accounts = {
                account
                for account, flag in zip(ACCOUNT_KEYS, argv[3:9])
                if flag == "1"
            }
        with state_lock():
            state = load_state(run_id)
            merge_persisted_task_events(state)
            state["enabled_accounts"] = [
                account for account in ACCOUNT_KEYS if account in enabled_accounts
            ]
            for account in ACCOUNT_KEYS:
                if account not in enabled_accounts:
                    for task_key, _ in TASKS:
                        state[account][task_key] = "skipped"
            save_status_event(state)
            revision = int(state["revision"])
        log(f"STATUS start run={run_id} revision={revision}")
        cleanup_old_event_snapshots()
        publish_latest_status(run_id, status_url, dry_run=dry_run)
        return 0

    if command == "task" and len(argv) >= 6:
        with state_lock():
            state = load_state(run_id)
            account, task_key, incoming_status = argv[3:6]
            account = normalize_account_key(account)
            if account not in ACCOUNT_KEYS or task_key not in TASK_LABELS:
                log(f"Ignoring invalid task event: {argv[3:6]}")
                return 0
            if account not in state.get("enabled_accounts", ACCOUNT_KEYS):
                log(f"Ignoring task event for disabled account: {account}")
                return 0
            if incoming_status not in STATUS_DISPLAY:
                incoming_status = "error"
            snapshot_changed = merge_persisted_task_events(state)
            current_status = str(state[account].get(task_key, "pending"))
            # A task can be called more than once in one loop (for example,
            # timed actions around rally). Do not let a later ineligible call
            # erase an already completed result or its recovery warning.
            resolved_status = resolve_task_status(current_status, incoming_status)
            if resolved_status == current_status and not snapshot_changed:
                log(
                    f"STATUS task run={run_id} account={account} task={task_key} "
                    f"incoming={incoming_status} resolved={resolved_status} unchanged=1"
                )
                return 0
            state[account][task_key] = resolved_status
            save_status_event(state)
            revision = int(state["revision"])
        log(
            f"STATUS task run={run_id} account={account} task={task_key} "
            f"incoming={incoming_status} resolved={resolved_status} revision={revision}"
        )
        publish_latest_status(run_id, status_url, dry_run=dry_run)
        return 0

    if command == "block-account" and len(argv) >= 4:
        account = normalize_account_key(argv[3])
        with state_lock():
            state = load_state(run_id)
            merge_persisted_task_events(state)
            if account in ACCOUNT_KEYS:
                for task_key, value in state[account].items():
                    if value in {"pending", "running"}:
                        state[account][task_key] = "blocked"
                save_status_event(state)
        if account in ACCOUNT_KEYS:
            publish_latest_status(run_id, status_url, dry_run=dry_run)
        return 0

    if command == "finalize-account" and len(argv) >= 4:
        account = normalize_account_key(argv[3])
        with state_lock():
            state = load_state(run_id)
            merge_persisted_task_events(state)
            if account in ACCOUNT_KEYS:
                for task_key, _ in TASKS:
                    if state[account].get(task_key) in {"pending", "running"}:
                        state[account][task_key] = "skipped"
                # Always create a new revision. This repairs the Discord
                # message after an earlier PATCH failed while state was saved.
                save_status_event(state)
                revision = int(state["revision"])
        if account in ACCOUNT_KEYS:
            log(f"STATUS finalize run={run_id} account={account} revision={revision}")
            publish_latest_status(run_id, status_url, dry_run=dry_run)
        return 0

    log(f"Ignoring invalid command: {' '.join(argv[1:])}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except Exception as exc:  # Keep Clickermann independent from notifier failures.
        command = sys.argv[1] if len(sys.argv) > 1 else "missing"
        run_id = sys.argv[2] if len(sys.argv) > 2 else "unknown"
        trace = traceback.format_exc(limit=8).strip().replace("\n", " | ")
        log(
            f"ERROR command={command} run={run_id} pid={os.getpid()} "
            f"{type(exc).__name__}: {exc}; trace={trace}"
        )
        raise SystemExit(0)
