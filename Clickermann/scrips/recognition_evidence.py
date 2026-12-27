"""Correlated, bounded screenshots for recognition failures only.

Control INIs are published before evidence is encoded or written. Workers may
wait briefly for the matching completion record without delaying the macro.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Mapping

HELPERS = {
    "merchant": "merchant_scan_", "popup": "merchant_popup_",
    "town": "town_recovery_", "intel": "intel_scan_", "training": "training_scan_",
    "mobilization": "mobilization_personal_", "rally_reward": "rally_reward_",
    "daily": "daily_scan_",
}
MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_PER_HELPER = 48
MAX_AGE = 24 * 3600
EVENT_AGE = 600
TRAINING_UNREAD_REASONS = {"no_glyph_fit", "low_confidence", "conflicting_predictions", "insufficient_consensus",
                           "out_of_range", "ambiguous_bars", "inconsistent_row_spacing", "shifted_row_sequence"}


def daily_cycle() -> int:
    # Gregorian Julian day, matching Clickermann's local 09:00 day boundary.
    return (datetime.now() - timedelta(hours=9)).date().toordinal() + 1721425


def valid_context(request: str, account: str, slot: str, shift: str) -> bool:
    return bool(re.fullmatch(r"[0-9_]{1,80}", request)
                and account in {str(n) for n in range(1, 7)}
                and slot in {str(n) for n in range(7)}
                and (slot != "0" or int(account) <= 3)
                and shift == str((int(account) - 1) % 3 * 600))


def safe_rect(rect: tuple[int, int, int, int], shift: int) -> bool:
    x, y, w, h = rect
    return 0 < w <= 600 and 0 < h <= 1080 and shift <= x and x + w <= shift + 600 and 0 <= y and y + h <= 1080


@dataclass(frozen=True)
class Evidence:
    meta: dict[str, str]
    image: Any

    @property
    def stem(self) -> str:
        return evidence_stem(self.meta)


def evidence_stem(meta: Mapping[str, str]) -> str:
    return "_".join(meta[key] for key in ("helper", "request_id", "account", "slot", "recognition_token"))


def prepare_evidence(helper: str, request: str, account: int, slot: int, shift: int,
                     rect: tuple[int, int, int, int], image: Any, issue: str, *,
                     cycle: int | None = None, epoch: int | None = None,
                     rows: tuple[str, ...] = ()) -> tuple[dict[str, str], Evidence | None]:
    """Reserve the artifact identity without filesystem operations or encoding."""
    if not issue:
        return {}, None
    account, slot, shift = map(str, (account, slot, shift))
    if helper not in HELPERS or not valid_context(request, account, slot, shift):
        return {}, None
    fields = {
        "recognition_issue": issue,
        "recognition_cycle": str(cycle if cycle is not None else daily_cycle()),
        "recognition_crop": ",".join(map(str, rect)),
        "recognition_rows": ",".join(rows),
        "recognition_token": "",
    }
    if image is None or not safe_rect(rect, int(shift)) or image.shape != (rect[3], rect[2], 3):
        return fields, None
    try:
        fields["recognition_token"] = uuid.uuid4().hex
    except OSError:
        return fields, None
    meta = {**fields, "helper": helper, "request_id": request, "account": account,
            "slot": slot, "shift": shift, "epoch": "" if epoch is None else str(epoch)}
    return fields, Evidence(meta, image)


def atomic_bytes(path: Path, data: bytes) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def cleanup_evidence(directory: Path, helper: str) -> None:
    now = time.time()
    max_age = 48 * 3600 if helper == "rally_reward" else MAX_AGE
    images = []
    for path in directory.glob(f"{helper}_*.png"):
        try:
            modified = path.stat().st_mtime
            if now - modified > max_age:
                path.with_suffix(".json").unlink(missing_ok=True)
                path.unlink(missing_ok=True)
            else:
                images.append((modified, path))
        except OSError:
            pass
    for _, path in sorted(images, reverse=True)[MAX_PER_HELPER:]:
        try:
            path.with_suffix(".json").unlink(missing_ok=True)
            path.unlink(missing_ok=True)
        except OSError:
            pass
    for pattern in (f"{helper}_*.json", "*.tmp"):
        for path in directory.glob(pattern):
            try:
                if now - path.stat().st_mtime > max_age:
                    path.unlink(missing_ok=True)
            except OSError:
                pass


def write_evidence(root: Path, job: Evidence) -> None:
    """Best effort, after all control responses for this capture are published."""
    import cv2

    directory = root / "recognition_evidence"
    try:
        if directory.is_symlink():
            return
        directory.mkdir(exist_ok=True)
        ok, encoded = cv2.imencode(".png", job.image, [cv2.IMWRITE_PNG_COMPRESSION, 3])
        if not ok or not 0 < encoded.nbytes <= MAX_IMAGE_BYTES:
            return
        data = encoded.tobytes()
        path = directory / f"{job.stem}.png"
        atomic_bytes(path, data)
        record = {**job.meta, "size": str(len(data)), "sha256": hashlib.sha256(data).hexdigest()}
        atomic_bytes(path.with_suffix(".json"), json.dumps(record).encode("ascii"))
    except (OSError, ValueError, cv2.error):
        pass
    finally:
        try:
            if not directory.is_symlink():
                cleanup_evidence(directory, job.meta["helper"])
        except OSError:
            pass


def read_response(root: Path, helper: str, request: str, account: str, slot: str):
    import configparser

    if helper not in HELPERS or account not in {str(n) for n in range(1, 7)}:
        return None
    shift = str((int(account) - 1) % 3 * 600)
    if not valid_context(request, account, slot, shift):
        return None
    path = root / f"{HELPERS[helper]}{request}.ini"
    config = configparser.ConfigParser(interpolation=None)
    try:
        age = time.time() - path.stat().st_mtime
        if path.is_symlink() or not -2 <= age <= EVENT_AGE:
            return None
        config.read(path, encoding="utf-8-sig")
        result = config["result"]
        if any(result.get(key) != value for key, value in
               {"request_id": request, "account": account, "slot": slot, "shift": shift}.items()):
            return None
        return config
    except (OSError, ValueError, KeyError, configparser.Error):
        return None


def load_attachment(root: Path, helper: str, result: Mapping[str, str], wait: float = 2.0) -> bytes | None:
    """Wait only in the asynchronous Discord worker, never in a scanner."""
    token = result.get("recognition_token", "")
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        return None
    try:
        request, account, slot, shift = (result[key] for key in ("request_id", "account", "slot", "shift"))
        if helper not in HELPERS or not valid_context(request, account, slot, shift):
            return None
        rect = tuple(map(int, result["recognition_crop"].split(",")))
        if len(rect) != 4 or not safe_rect(rect, int(shift)):
            return None
        meta = {key: result[key] for key in ("recognition_issue", "recognition_cycle", "recognition_crop", "recognition_rows", "recognition_token")}
        if result.get("cycle") and result["cycle"] != meta["recognition_cycle"]:
            return None
        meta.update(helper=helper, request_id=request, account=account, slot=slot, shift=shift, epoch=result.get("epoch", ""))
        directory = root / "recognition_evidence"
        if directory.is_symlink():
            return None
        path = directory / f"{evidence_stem(meta)}.png"
        manifest = path.with_suffix(".json")
        deadline = time.monotonic() + wait
        while not manifest.is_file():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(0.05, remaining))
        if manifest.is_symlink() or path.is_symlink() or manifest.stat().st_size > 4096:
            return None
        age = time.time() - manifest.stat().st_mtime
        if not -2 <= age <= EVENT_AGE:
            return None
        record = json.loads(manifest.read_text(encoding="ascii"))
        if any(record.get(k) != v for k, v in meta.items()):
            return None
        with path.open("rb") as stream:
            data = stream.read(MAX_IMAGE_BYTES + 1)
        if (not 0 < len(data) <= MAX_IMAGE_BYTES or record.get("size") != str(len(data))
                or len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n")
                or data[12:16] != b"IHDR" or struct.unpack("!II", data[16:24]) != (rect[2], rect[3])
                or record.get("sha256") != hashlib.sha256(data).hexdigest()):
            return None
        return data
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
