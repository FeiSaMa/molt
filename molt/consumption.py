"""One-time approval consumption ledger, completeness anchor and recovery.

This module implements ADR-0042 D3/D4/D6 (M5-S3b):

- ``<workspace>/permission-state/consumptions.jsonl`` with format
  ``molt.approval-consumption/2`` and exact v2 keys, canonical JSON + LF hash
  chain, private ``0700/0600`` storage, non-blocking ``flock``, fsync/readback
  and append rollback;
- ``<workspace>/permission-state/consumption-anchor.json`` with format
  ``molt.approval-consumption-anchor/1`` storing an immutable ``ledger_id``,
  ``genesis_digest``, known ``last_seq`` and ``last_record_digest`` so complete
  tail deletion is detected; the anchor is rewritten atomically after every
  successful append and never runs ahead of the ledger;
- explicit initialization (``initialize_consumption_ledger``); gate and
  consumption paths never auto-create a ledger or anchor and never auto-repair
  an inconsistent one;
- ``AuthorizationCoordinator.authorize_and_begin`` which holds the exclusive
  ledger lock across full gate re-verification, Dispatch Intent persistence,
  consumption persistence and ``send_started`` persistence in that fixed
  order;
- ``recover_authorization`` strictly read-only recovery reporting.

Consumption never releases, resets or reuses an approval. The ledger only
detects locally detectable damage (missing/truncated/deleted tail or anchor/
ledger mismatches); it does not defend against a coordinated rollback of the
whole workspace.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import threading
import time
import unicodedata
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from molt import permissions
from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes

CONSUMPTIONS_NAME = "consumptions.jsonl"
ANCHOR_NAME = "consumption-anchor.json"
CONSUMPTION_FORMAT = "molt.approval-consumption/2"
ANCHOR_FORMAT = "molt.approval-consumption-anchor/1"
GENESIS_DOMAIN = "molt.consumption-genesis/1"

MAX_RECORDS = 10_000
MAX_STATE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024
MAX_TEXT = permissions.MAX_TEXT

STATUS_UNINITIALIZED = "uninitialized"
STATUS_INTACT = "intact"
STATUS_HISTORY_LOST = "history_lost"
STATUS_INCONSISTENT = "inconsistent"
STATUS_BUSY = "busy"

REASON_UNINITIALIZED = "consumption_uninitialized"
REASON_HISTORY_LOST = "consumption_history_lost"
REASON_INCONSISTENT = "consumption_inconsistent"
REASON_BUSY = "consumption_busy"
REASON_INTACT = "consumption_intact"

RECOVER_NO_INTENT = "no_intent"
RECOVER_INTENT_UNCONSUMED = "intent_unconsumed"
RECOVER_CONSUMED_NOT_STARTED = "consumed_not_started"
RECOVER_POSSIBLY_SENT_UNKNOWN = "possibly_sent_unknown"
RECOVER_TERMINAL = "terminal"
RECOVER_INCONSISTENT = "inconsistent"

CONSUMPTION_KEYS = frozenset({
    "format", "approval_id", "dispatch_request_id", "consumed_at",
    "policy_digest", "request_digest", "binding_record_digest",
    "execution_object_digest", "seq", "prev",
})
ANCHOR_KEYS = frozenset({
    "format", "ledger_id", "genesis_digest", "last_seq",
    "last_record_digest", "created_at",
})
_LEDGER_ID_RE = re.compile(
    r"cons-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",
)
_HEX64 = re.compile(r"[0-9a-f]{64}")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RW_FLAGS = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
_WRITE_FLAGS = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
_ISSUER = object()


class ConsumptionError(ValueError):
    """Base class for consumption ledger, coordinator and recovery errors."""


class ConsumptionInvalid(ConsumptionError):
    """Invalid argument, identifier or workspace path."""


class ConsumptionStateError(ConsumptionError):
    """The consumption ledger/anchor is missing, lost, inconsistent or unsafe."""

    def __init__(
        self,
        reason_code: str,
        *,
        status: str | None = None,
        message: str | None = None,
    ):
        self.reason_code = reason_code
        self.status = status
        super().__init__(message or reason_code)


class ConsumptionBusy(ConsumptionStateError):
    """The consumption ledger lock is held by another reader or writer."""

    def __init__(self, message: str | None = None):
        super().__init__(REASON_BUSY, status=STATUS_BUSY, message=message)


class ConsumptionLimit(ConsumptionError):
    """The ledger would exceed a record, line or byte limit."""


class ConsumptionDenied(ConsumptionError):
    """Authorization was refused by full gate re-verification."""

    def __init__(self, reason: str, decision: dict | None = None):
        self.reason = reason
        self.reason_code = reason
        self.decision = decision
        super().__init__(f"authorization denied: {reason}")


class ConsumptionConflict(ConsumptionDenied):
    """A one-time authorization or execution conflict (no side effects)."""


class ConsumptionIncomplete(ConsumptionError):
    """Consumption persisted but a later ordered step failed or was interrupted.

    The approval stays consumed; recovery must treat the state according to
    the D3 crash-window table and never release the approval.
    """

    def __init__(self, reason: str, *, state: dict | None = None):
        self.reason = reason
        self.reason_code = reason
        self.state = state
        super().__init__(f"authorization incomplete: {reason}")


def _fsync(fd: int) -> None:
    os.fsync(fd)


def _tagged_digest(value) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("sha256:")
        and is_sha256_hex(value[7:])
    )


def _hex_digest(value) -> bool:
    return isinstance(value, str) and _HEX64.fullmatch(value) is not None


def _safe_text(value, limit: int = MAX_TEXT) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= limit) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _valid_run_id(value) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= 200):
        return False
    if value != value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _valid_dispatch_request_id(value) -> bool:
    prefix = "dreq-"
    return (
        isinstance(value, str)
        and value.startswith(prefix)
        and is_sha256_hex(value[len(prefix):])
    )


def _utc(value) -> bool:
    if not isinstance(value, str) or "T" not in value:
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() == timedelta(0)
    except ValueError:
        return False


def _as_utc(value, label: str = "now") -> datetime:
    if value is None:
        return datetime.now(UTC)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ConsumptionInvalid(f"{label} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def resolve_trusted_now(now) -> datetime:
    """Resolve a trusted control-entry time.

    ``now`` may be a zero-argument callable returning a timezone-aware datetime
    (trusted clock, the only allowed form for real execution paths; sampled at
    the moment of the check) or a fixed timezone-aware datetime (deterministic
    tests only). The consumption path re-samples AFTER the exclusive ledger
    lock is acquired and again after Intent persistence (the latter value is
    also used for ``consumed_at``).
    """
    value = now() if callable(now) else now
    if value is None:
        raise ConsumptionInvalid(
            "now must be provided (trusted clock callable or timezone-aware datetime)",
        )
    return _as_utc(value)


def _reject_constant(value: str):
    raise ValueError(value)


def _line_digest(record: dict) -> str:
    return "sha256:" + sha256_bytes(canonical_json_bytes(record) + b"\n")


def _chain_prev(raw: bytes) -> str | None:
    if not raw:
        return None
    start = raw.rfind(b"\n", 0, len(raw) - 1) + 1
    return sha256_bytes(raw[start:])


def _check_dir(info: os.stat_result) -> bool:
    return (
        stat.S_ISDIR(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o700
        and info.st_uid == os.getuid()
    )


def _check_regular(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
    )


def _check_name(directory_fd: int, name: str, fd: int) -> None:
    try:
        named = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        opened = os.fstat(fd)
    except OSError:
        raise ValueError("path is unsafe") from None
    if not os.path.samestat(named, opened):
        raise ValueError("path is unsafe")


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        try:
            chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        except OSError:
            raise ValueError("file cannot be read") from None
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
        if offset > limit:
            break
    return b"".join(chunks)


def _read_checked(fd: int, directory_fd: int, name: str, limit: int) -> bytes:
    try:
        info = os.fstat(fd)
    except OSError:
        raise ValueError("file is unsafe") from None
    if not _check_regular(info):
        raise ValueError("file is unsafe")
    _check_name(directory_fd, name, fd)
    raw = _read_fd(fd, limit)
    try:
        after = os.fstat(fd)
    except OSError:
        raise ValueError("file is unsafe") from None
    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
        info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    ):
        raise ValueError("file changed during the read")
    _check_name(directory_fd, name, fd)
    return raw


def _flock(fd: int, operation: int) -> None:
    try:
        fcntl.flock(fd, operation)
    except BlockingIOError:
        raise ConsumptionBusy() from None
    except OSError:
        raise ValueError("store cannot be locked") from None


# --------------------------------------------------------------- validation


def _decode_json(raw: bytes) -> dict:
    try:
        value = json.loads(raw, parse_constant=_reject_constant)
        if isinstance(value, dict) and canonical_json_bytes(value) == raw:
            return value
    except (ValueError, RecursionError, UnicodeError):
        pass
    raise ValueError("not canonical JSON")


def _genesis(ledger_id: str) -> str:
    return sha256_bytes(canonical_json_bytes({
        "format": ANCHOR_FORMAT, "domain": GENESIS_DOMAIN, "ledger_id": ledger_id,
    }))


def _validate_anchor(anchor) -> dict:
    if not isinstance(anchor, dict) or set(anchor) != ANCHOR_KEYS:
        raise ValueError("consumption anchor keys are invalid")
    if (
        anchor["format"] != ANCHOR_FORMAT
        or not isinstance(anchor["ledger_id"], str)
        or _LEDGER_ID_RE.fullmatch(anchor["ledger_id"]) is None
        or anchor["genesis_digest"] != _genesis(anchor["ledger_id"])
        or type(anchor["last_seq"]) is not int
        or anchor["last_seq"] < 0
        or not _hex_digest(anchor["last_record_digest"])
        or not _utc(anchor["created_at"])
    ):
        raise ValueError("consumption anchor is invalid")
    if anchor["last_seq"] == 0 and (
        anchor["last_record_digest"] != anchor["genesis_digest"]
    ):
        raise ValueError("empty consumption anchor tail digest is invalid")
    return anchor


def _validate_consumption_record(record) -> dict:
    if not isinstance(record, dict) or set(record) != CONSUMPTION_KEYS:
        raise ValueError("consumption record keys are invalid")
    if (
        record["format"] != CONSUMPTION_FORMAT
        or not _safe_text(record["approval_id"])
        or not _valid_dispatch_request_id(record["dispatch_request_id"])
        or not _utc(record["consumed_at"])
        or not _tagged_digest(record["policy_digest"])
        or not _tagged_digest(record["request_digest"])
        or not _tagged_digest(record["binding_record_digest"])
        or not _tagged_digest(record["execution_object_digest"])
        or type(record["seq"]) is not int
        or record["seq"] < 1
        or not _hex_digest(record["prev"])
    ):
        raise ValueError("consumption record is invalid")
    return record


def _parse_ledger_records(raw: bytes) -> list[dict]:
    if len(raw) > MAX_STATE_BYTES:
        raise ValueError("consumption ledger exceeds the byte limit")
    if raw and not raw.endswith(b"\n"):
        raise ValueError("consumption ledger is truncated")
    records: list[dict] = []
    seen: set[str] = set()
    dispatches: set[str] = set()
    prev: str | None = None
    for seq, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            raise ValueError("consumption ledger contains an invalid line")
        if len(records) >= MAX_RECORDS:
            raise ValueError("consumption ledger exceeds the record limit")
        record = _validate_consumption_record(_decode_json(line))
        if record["seq"] != seq:
            raise ValueError("consumption sequence is not contiguous")
        if prev is None:
            if not _hex_digest(record["prev"]):
                raise ValueError("consumption genesis link is invalid")
        elif record["prev"] != prev:
            raise ValueError("consumption chain link does not match")
        if record["approval_id"] in seen:
            raise ValueError("consumption ledger duplicates an approval_id")
        if record["dispatch_request_id"] in dispatches:
            raise ValueError("consumption ledger duplicates a dispatch_request_id")
        dispatches.add(record["dispatch_request_id"])
        seen.add(record["approval_id"])
        records.append(record)
        prev = sha256_bytes(line + b"\n")
    return records


def _anchor_bytes(anchor: dict) -> bytes:
    return canonical_json_bytes(anchor)


def _state_result(
    status: str,
    reason_code: str,
    *,
    records: list[dict] | None = None,
    anchor: dict | None = None,
    message: str | None = None,
) -> dict:
    return {
        "status": status,
        "reason_code": reason_code,
        "initialized": status == STATUS_INTACT,
        "records": records if records is not None else [],
        "anchor": None if anchor is None else dict(anchor),
        "ledger_id": None if anchor is None else anchor["ledger_id"],
        "last_seq": None if anchor is None else anchor["last_seq"],
        "last_record_digest": (
            None if anchor is None else anchor["last_record_digest"]
        ),
        "message": message,
    }


def _integrity(
    anchor_raw: bytes,
    ledger_raw: bytes,
) -> tuple[str, str, list[dict], dict | None]:
    """Return (status, reason, records, anchor) for existing anchor+ledger."""
    try:
        anchor = _validate_anchor(_decode_json(anchor_raw))
    except ValueError:
        return STATUS_INCONSISTENT, REASON_INCONSISTENT, [], None
    try:
        records = _parse_ledger_records(ledger_raw)
    except ValueError:
        return STATUS_INCONSISTENT, REASON_INCONSISTENT, [], anchor
    if records:
        if records[0]["prev"] != anchor["genesis_digest"]:
            return STATUS_INCONSISTENT, REASON_INCONSISTENT, [], anchor
        if anchor["last_seq"] > len(records):
            return STATUS_HISTORY_LOST, REASON_HISTORY_LOST, [], anchor
        if anchor["last_seq"] < len(records):
            return STATUS_INCONSISTENT, REASON_INCONSISTENT, [], anchor
        tail = sha256_bytes(
            canonical_json_bytes(records[-1]) + b"\n",
        )
        if tail != anchor["last_record_digest"]:
            return STATUS_INCONSISTENT, REASON_INCONSISTENT, [], anchor
    else:
        if anchor["last_seq"] > 0:
            return STATUS_HISTORY_LOST, REASON_HISTORY_LOST, [], anchor
        if anchor["last_seq"] != 0:
            return STATUS_INCONSISTENT, REASON_INCONSISTENT, [], anchor
        if anchor["last_record_digest"] != anchor["genesis_digest"]:
            return STATUS_INCONSISTENT, REASON_INCONSISTENT, [], anchor
    return STATUS_INTACT, REASON_INTACT, records, anchor


def inspect_ledger(workspace: Path | str) -> dict:
    """Read-only integrity inspection of the consumption ledger and anchor."""
    workspace_path = Path(workspace)
    if not workspace_path.is_absolute():
        raise ConsumptionInvalid("workspace must be an absolute path")
    try:
        workspace_fd = os.open(workspace_path, _DIR_FLAGS)
    except OSError:
        return _state_result(
            STATUS_INCONSISTENT,
            REASON_INCONSISTENT,
            message="workspace is missing or unsafe",
        )
    try:
        info = os.fstat(workspace_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return _state_result(
                STATUS_INCONSISTENT,
                REASON_INCONSISTENT,
                message="workspace is unsafe",
            )
        try:
            sidecar_fd = os.open(
                permissions.STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd,
            )
        except FileNotFoundError:
            return _state_result(
                STATUS_UNINITIALIZED,
                REASON_UNINITIALIZED,
            )
        except OSError:
            return _state_result(
                STATUS_INCONSISTENT,
                REASON_INCONSISTENT,
                message="permission sidecar is unsafe",
            )
        try:
            if not _check_dir(os.fstat(sidecar_fd)):
                return _state_result(
                    STATUS_INCONSISTENT,
                    REASON_INCONSISTENT,
                    message="permission sidecar is unsafe",
                )
            try:
                _check_name(workspace_fd, permissions.STATE_NAME, sidecar_fd)
            except ValueError:
                return _state_result(
                    STATUS_INCONSISTENT,
                    REASON_INCONSISTENT,
                    message="permission sidecar is unsafe",
                )
            return _inspect_sidecar(sidecar_fd)
        finally:
            os.close(sidecar_fd)
    finally:
        os.close(workspace_fd)


def _open_read_checked(sidecar_fd: int, name: str) -> int | None:
    try:
        fd = os.open(name, _READ_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("file is unsafe") from None
    try:
        if not _check_regular(os.fstat(fd)):
            raise ValueError("file is unsafe")
        _check_name(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _inspect_sidecar(sidecar_fd: int) -> dict:
    try:
        ledger_fd = _open_read_checked(sidecar_fd, CONSUMPTIONS_NAME)
    except ValueError:
        return _state_result(
            STATUS_INCONSISTENT, REASON_INCONSISTENT,
            message="consumption ledger is unsafe",
        )
    if ledger_fd is None:
        try:
            anchor_fd = _open_read_checked(sidecar_fd, ANCHOR_NAME)
        except ValueError:
            return _state_result(
                STATUS_INCONSISTENT, REASON_INCONSISTENT,
                message="consumption anchor is unsafe",
            )
        if anchor_fd is None:
            return _state_result(STATUS_UNINITIALIZED, REASON_UNINITIALIZED)
        try:
            try:
                _read_checked(anchor_fd, sidecar_fd, ANCHOR_NAME, MAX_JSON_BYTES)
            except ValueError:
                return _state_result(
                    STATUS_INCONSISTENT, REASON_INCONSISTENT,
                    message="consumption anchor is unsafe",
                )
            return _state_result(
                STATUS_HISTORY_LOST,
                REASON_HISTORY_LOST,
                message="consumption anchor exists but ledger is missing",
            )
        finally:
            os.close(anchor_fd)
    try:
        try:
            _flock(ledger_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except ConsumptionBusy:
            return _state_result(
                STATUS_BUSY, REASON_BUSY, message="consumption ledger is busy",
            )
        except ValueError:
            return _state_result(
                STATUS_INCONSISTENT, REASON_INCONSISTENT,
                message="consumption ledger cannot be locked",
            )
        try:
            ledger_raw = _read_checked(
                ledger_fd, sidecar_fd, CONSUMPTIONS_NAME, MAX_STATE_BYTES,
            )
        except ValueError:
            return _state_result(
                STATUS_INCONSISTENT, REASON_INCONSISTENT,
                message="consumption ledger is unsafe",
            )
        try:
            anchor_fd = _open_read_checked(sidecar_fd, ANCHOR_NAME)
        except ValueError:
            return _state_result(
                STATUS_INCONSISTENT, REASON_INCONSISTENT,
                message="consumption anchor is unsafe",
            )
        if anchor_fd is None:
            return _state_result(
                STATUS_INCONSISTENT, REASON_INCONSISTENT,
                message="consumption ledger exists but anchor is missing",
            )
        try:
            try:
                anchor_raw = _read_checked(
                    anchor_fd, sidecar_fd, ANCHOR_NAME, MAX_JSON_BYTES,
                )
            except ValueError:
                return _state_result(
                    STATUS_INCONSISTENT, REASON_INCONSISTENT,
                    message="consumption anchor is unsafe",
                )
        finally:
            os.close(anchor_fd)
        status, reason, records, anchor = _integrity(anchor_raw, ledger_raw)
        return _state_result(
            status,
            reason,
            records=records,
            anchor=anchor,
            message=None if status == STATUS_INTACT else reason,
        )
    finally:
        os.close(ledger_fd)


# ------------------------------------------------------------------- writing


def _open_workspace_safe(workspace_path: Path) -> int:
    try:
        workspace_fd = os.open(workspace_path, _DIR_FLAGS)
    except OSError:
        raise ConsumptionStateError(
            REASON_INCONSISTENT,
            status=STATUS_INCONSISTENT,
            message="workspace is missing or unsafe",
        ) from None
    try:
        info = os.fstat(workspace_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="workspace is unsafe",
            )
    except BaseException:
        os.close(workspace_fd)
        raise
    return workspace_fd


def _open_sidecar_safe(workspace_fd: int, *, create: bool) -> int | None:
    created = False
    if create:
        try:
            os.mkdir(permissions.STATE_NAME, mode=0o700, dir_fd=workspace_fd)
            created = True
        except FileExistsError:
            pass
        except OSError:
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="permission sidecar is unsafe",
            ) from None
    try:
        sidecar_fd = os.open(
            permissions.STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd,
        )
    except FileNotFoundError:
        return None
    except OSError:
        raise ConsumptionStateError(
            REASON_INCONSISTENT,
            status=STATUS_INCONSISTENT,
            message="permission sidecar is unsafe",
        ) from None
    try:
        if created:
            try:
                os.fchmod(sidecar_fd, 0o700)
            except OSError:
                raise ConsumptionStateError(
                    REASON_INCONSISTENT,
                    status=STATUS_INCONSISTENT,
                    message="permission sidecar is unsafe",
                ) from None
        if not _check_dir(os.fstat(sidecar_fd)):
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="permission sidecar is unsafe",
            )
        try:
            _check_name(workspace_fd, permissions.STATE_NAME, sidecar_fd)
        except ValueError:
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="permission sidecar is unsafe",
            ) from None
        if created:
            _fsync(workspace_fd)
    except BaseException:
        os.close(sidecar_fd)
        raise
    return sidecar_fd


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        chunk = os.write(fd, view[written:])
        if chunk <= 0:
            raise OSError("short write")
        written += chunk


def _write_anchor_atomic(sidecar_fd: int, anchor: dict) -> None:
    raw = _anchor_bytes(anchor)
    tmp_name = f".{ANCHOR_NAME}.tmp-{uuid4().hex}"
    fd = os.open(tmp_name, _WRITE_FLAGS | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=sidecar_fd)
    renamed = False
    try:
        os.fchmod(fd, 0o600)
        _write_all(fd, raw)
        _fsync(fd)
        if _read_checked(fd, sidecar_fd, tmp_name, MAX_JSON_BYTES) != raw:
            raise ValueError("anchor readback mismatch")
        os.rename(tmp_name, ANCHOR_NAME, src_dir_fd=sidecar_fd, dst_dir_fd=sidecar_fd)
        renamed = True
        _fsync(sidecar_fd)
        _check_name(sidecar_fd, ANCHOR_NAME, fd)
    finally:
        if not renamed:
            with suppress(OSError, ValueError):
                _check_name(sidecar_fd, tmp_name, fd)
                os.unlink(tmp_name, dir_fd=sidecar_fd)
        os.close(fd)


def _write_anchor_exclusive(sidecar_fd: int, anchor: dict) -> None:
    raw = _anchor_bytes(anchor)
    fd = os.open(
        ANCHOR_NAME,
        _WRITE_FLAGS | os.O_CREAT | os.O_EXCL,
        0o600,
        dir_fd=sidecar_fd,
    )
    try:
        try:
            os.fchmod(fd, 0o600)
            _write_all(fd, raw)
            _fsync(fd)
            if _read_checked(fd, sidecar_fd, ANCHOR_NAME, MAX_JSON_BYTES) != raw:
                raise ValueError("anchor readback mismatch")
        except BaseException:
            with suppress(OSError, ValueError):
                _check_name(sidecar_fd, ANCHOR_NAME, fd)
                os.unlink(ANCHOR_NAME, dir_fd=sidecar_fd)
            raise
    finally:
        with suppress(BaseException):
            os.close(fd)
    _fsync(sidecar_fd)


def initialize_consumption_ledger(
    workspace: Path | str,
    *,
    ledger_id: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Explicitly initialize the consumption ledger and its anchor.

    Only trusted control entry points call this. If the ledger and anchor
    already exist and are intact, the call is idempotent and returns the
    current anchor without writing. Any partial or contradictory state fails
    closed; an existing ledger/anchor is never rebuilt, truncated or repaired.
    """
    workspace_path = Path(workspace)
    if not workspace_path.is_absolute():
        raise ConsumptionInvalid("workspace must be an absolute path")
    if ledger_id is not None:
        if not isinstance(ledger_id, str) or _LEDGER_ID_RE.fullmatch(ledger_id) is None:
            raise ConsumptionInvalid("ledger_id must match cons-<uuid>")
    now_dt = _as_utc(now)
    inspected = inspect_ledger(workspace_path)
    if inspected["status"] == STATUS_INTACT:
        if ledger_id is not None and ledger_id != inspected["ledger_id"]:
            raise ConsumptionInvalid(
                "ledger_id does not match the existing consumption ledger identity",
            )
        return {
            "created": False,
            "status": STATUS_INTACT,
            "reason_code": REASON_INTACT,
            "ledger_id": inspected["ledger_id"],
            "anchor": inspected["anchor"],
        }
    if inspected["status"] != STATUS_UNINITIALIZED:
        raise ConsumptionStateError(
            inspected["reason_code"],
            status=inspected["status"],
            message="consumption ledger is not in an initializable state",
        )
    chosen_ledger_id = ledger_id or f"cons-{uuid4()}"
    genesis = _genesis(chosen_ledger_id)
    anchor = {
        "format": ANCHOR_FORMAT,
        "ledger_id": chosen_ledger_id,
        "genesis_digest": genesis,
        "last_seq": 0,
        "last_record_digest": genesis,
        "created_at": now_dt.isoformat(),
    }
    _validate_anchor(anchor)
    workspace_fd = _open_workspace_safe(workspace_path)
    try:
        sidecar_fd = _open_sidecar_safe(workspace_fd, create=True)
        assert sidecar_fd is not None
        try:
            try:
                ledger_fd = os.open(
                    CONSUMPTIONS_NAME,
                    _RW_FLAGS | os.O_CREAT | os.O_EXCL,
                    0o600,
                    dir_fd=sidecar_fd,
                )
            except FileExistsError:
                return _initialize_race(sidecar_fd)
            except OSError:
                raise ConsumptionStateError(
                    REASON_INCONSISTENT,
                    status=STATUS_INCONSISTENT,
                    message="consumption ledger is unsafe",
                ) from None
            created_anchor = False
            try:
                try:
                    _flock(ledger_fd, fcntl.LOCK_EX)
                    os.fchmod(ledger_fd, 0o600)
                    _fsync(ledger_fd)
                    _fsync(sidecar_fd)
                    _write_anchor_exclusive(sidecar_fd, anchor)
                    created_anchor = True
                except BaseException:
                    with suppress(BaseException):
                        os.close(ledger_fd)
                    ledger_fd = -1
                    with suppress(BaseException):
                        os.unlink(CONSUMPTIONS_NAME, dir_fd=sidecar_fd)
                        # This call created the ledger exclusively, so any anchor
                        # present here belongs to this initialization attempt.
                        with suppress(FileNotFoundError):
                            os.unlink(ANCHOR_NAME, dir_fd=sidecar_fd)
                        _fsync(sidecar_fd)
                    raise
            finally:
                if ledger_fd >= 0:
                    os.close(ledger_fd)
            assert created_anchor
            return {
                "created": True,
                "status": STATUS_INTACT,
                "reason_code": REASON_INTACT,
                "ledger_id": chosen_ledger_id,
                "anchor": anchor,
            }
        finally:
            os.close(sidecar_fd)
    finally:
        os.close(workspace_fd)


def _initialize_race(sidecar_fd: int) -> dict:
    inspected = _inspect_sidecar(sidecar_fd)
    if inspected["status"] == STATUS_INTACT:
        return {
            "created": False,
            "status": STATUS_INTACT,
            "reason_code": REASON_INTACT,
            "ledger_id": inspected["ledger_id"],
            "anchor": inspected["anchor"],
        }
    raise ConsumptionStateError(
        inspected["reason_code"],
        status=inspected["status"],
        message="consumption ledger is not in an initializable state",
    )


class _LedgerTransaction:
    """Held exclusive ledger transaction (internal)."""

    def __init__(
        self,
        workspace_fd: int,
        sidecar_fd: int,
        ledger_fd: int,
        raw: bytes,
        records: list[dict],
        anchor: dict,
    ):
        self.workspace_fd = workspace_fd
        self.sidecar_fd = sidecar_fd
        self.ledger_fd = ledger_fd
        self.raw = raw
        self.records = records
        self.anchor = anchor
        self._closed = False

    def state(self) -> dict:
        return _state_result(
            STATUS_INTACT,
            REASON_INTACT,
            records=[dict(record) for record in self.records],
            anchor=self.anchor,
        )

    def has_approval(self, approval_id: str) -> dict | None:
        return next(
            (dict(item) for item in self.records if item["approval_id"] == approval_id),
            None,
        )

    def append(
        self,
        *,
        approval_id: str,
        dispatch_request_id: str,
        consumed_at: str,
        policy_digest: str,
        request_digest: str,
        binding_record_digest: str,
        execution_object_digest: str,
    ) -> dict:
        if self.has_approval(approval_id) is not None:
            raise ConsumptionConflict("approval_consumed")
        if any(item["dispatch_request_id"] == dispatch_request_id for item in self.records):
            raise ConsumptionConflict("authorization_inconsistent")
        if len(self.records) >= MAX_RECORDS:
            raise ConsumptionLimit("consumption record limit exceeded")
        prev = (
            self.anchor["genesis_digest"]
            if not self.raw
            else _chain_prev(self.raw)
        )
        record = {
            "format": CONSUMPTION_FORMAT,
            "approval_id": approval_id,
            "dispatch_request_id": dispatch_request_id,
            "consumed_at": consumed_at,
            "policy_digest": policy_digest,
            "request_digest": request_digest,
            "binding_record_digest": binding_record_digest,
            "execution_object_digest": execution_object_digest,
            "seq": len(self.records) + 1,
            "prev": prev,
        }
        try:
            _validate_consumption_record(record)
        except ValueError as exc:
            raise ConsumptionInvalid(f"invalid consumption record: {exc}") from None
        line = canonical_json_bytes(record) + b"\n"
        if len(line) > MAX_JSON_BYTES:
            raise ConsumptionLimit("consumption record exceeds the line limit")
        if len(self.raw) + len(line) > MAX_STATE_BYTES:
            raise ConsumptionLimit("consumption ledger exceeds the byte limit")
        start = len(self.raw)
        durable = False
        try:
            if os.write(self.ledger_fd, line) != len(line):
                raise OSError("short append")
            _fsync(self.ledger_fd)
            # Never undo a durable consumption if anchor publication fails.
            durable = True
            _fsync(self.sidecar_fd)
            expected = self.raw + line
            readback = _read_fd(self.ledger_fd, MAX_STATE_BYTES)
            if readback != expected:
                raise ConsumptionStateError(
                    REASON_INCONSISTENT,
                    status=STATUS_INCONSISTENT,
                    message=(
                        "consumption append readback does not match "
                        "the written record"
                    ),
                )
            try:
                _check_name(self.sidecar_fd, CONSUMPTIONS_NAME, self.ledger_fd)
            except ValueError:
                raise ConsumptionStateError(
                    REASON_INCONSISTENT,
                    status=STATUS_INCONSISTENT,
                    message="consumption ledger path is unsafe",
                ) from None
            # Check the old anchor again before replacing it. A missing or
            # altered anchor must never be silently repaired by an append.
            self.raw = expected
            self.verify_current()
            updated_anchor = dict(self.anchor)
            updated_anchor["last_seq"] = record["seq"]
            updated_anchor["last_record_digest"] = sha256_bytes(line)
            _validate_anchor(updated_anchor)
            try:
                _write_anchor_atomic(self.sidecar_fd, updated_anchor)
            except (OSError, ValueError) as exc:
                raise ConsumptionStateError(
                    REASON_INCONSISTENT,
                    status=STATUS_INCONSISTENT,
                    message="consumption anchor update failed",
                ) from exc
            self.records.append(dict(record))
            self.anchor = updated_anchor
            return dict(record)
        finally:
            if not durable:
                with suppress(OSError):
                    os.ftruncate(self.ledger_fd, start)
                    _fsync(self.ledger_fd)

    def verify_current(self) -> None:
        """Refuse replacement or loss while the ledger inode is locked."""
        try:
            _check_name(self.workspace_fd, permissions.STATE_NAME, self.sidecar_fd)
            if _read_checked(self.ledger_fd, self.sidecar_fd, CONSUMPTIONS_NAME,
                             MAX_STATE_BYTES) != self.raw:
                raise ValueError("ledger changed")
            fd = _open_read_checked(self.sidecar_fd, ANCHOR_NAME)
            if fd is None:
                raise ValueError("anchor missing")
            try:
                if _read_checked(fd, self.sidecar_fd, ANCHOR_NAME,
                                 MAX_JSON_BYTES) != _anchor_bytes(self.anchor):
                    raise ValueError("anchor changed")
            finally:
                os.close(fd)
        except (ValueError, OSError) as exc:
            raise ConsumptionStateError(REASON_INCONSISTENT, status=STATUS_INCONSISTENT) from exc

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with suppress(BaseException):
            os.close(self.ledger_fd)
        with suppress(BaseException):
            os.close(self.sidecar_fd)
        with suppress(BaseException):
            os.close(self.workspace_fd)


def _open_transaction(workspace_path: Path) -> _LedgerTransaction:
    workspace_fd = _open_workspace_safe(workspace_path)
    sidecar_fd: int | None = None
    ledger_fd: int | None = None
    try:
        sidecar_fd = _open_sidecar_safe(workspace_fd, create=False)
        if sidecar_fd is None:
            raise ConsumptionStateError(
                REASON_UNINITIALIZED,
                status=STATUS_UNINITIALIZED,
                message="consumption ledger is not initialized",
            )
        try:
            ledger_fd = os.open(
                CONSUMPTIONS_NAME, _RW_FLAGS, dir_fd=sidecar_fd,
            )
        except FileNotFoundError:
            anchor_exists = False
            try:
                anchor_fd = _open_read_checked(sidecar_fd, ANCHOR_NAME)
            except ValueError:
                raise ConsumptionStateError(
                    REASON_INCONSISTENT,
                    status=STATUS_INCONSISTENT,
                    message="consumption anchor is unsafe",
                ) from None
            if anchor_fd is not None:
                os.close(anchor_fd)
                anchor_exists = True
            if anchor_exists:
                raise ConsumptionStateError(
                    REASON_HISTORY_LOST,
                    status=STATUS_HISTORY_LOST,
                    message="consumption anchor exists but ledger is missing",
                ) from None
            raise ConsumptionStateError(
                REASON_UNINITIALIZED,
                status=STATUS_UNINITIALIZED,
                message="consumption ledger is not initialized",
            ) from None
        except OSError:
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="consumption ledger is unsafe",
            ) from None
        try:
            # Serialize competing consumers, but bound waits on a stuck writer.
            deadline = time.monotonic() + 5
            while True:
                try:
                    _flock(ledger_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except ConsumptionBusy:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.005)
        except ConsumptionBusy:
            raise
        except ValueError:
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="consumption ledger cannot be locked",
            ) from None
        try:
            raw = _read_checked(
                ledger_fd, sidecar_fd, CONSUMPTIONS_NAME, MAX_STATE_BYTES,
            )
        except ValueError:
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="consumption ledger is unsafe",
            ) from None
        try:
            anchor_fd = _open_read_checked(sidecar_fd, ANCHOR_NAME)
        except ValueError:
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="consumption anchor is unsafe",
            ) from None
        if anchor_fd is None:
            raise ConsumptionStateError(
                REASON_INCONSISTENT,
                status=STATUS_INCONSISTENT,
                message="consumption ledger exists but anchor is missing",
            )
        try:
            try:
                anchor_raw = _read_checked(
                    anchor_fd, sidecar_fd, ANCHOR_NAME, MAX_JSON_BYTES,
                )
            except ValueError:
                raise ConsumptionStateError(
                    REASON_INCONSISTENT,
                    status=STATUS_INCONSISTENT,
                    message="consumption anchor is unsafe",
                ) from None
        finally:
            os.close(anchor_fd)
        status, reason, records, anchor = _integrity(anchor_raw, raw)
        if status != STATUS_INTACT:
            raise ConsumptionStateError(
                reason,
                status=status,
                message="consumption ledger integrity check failed",
            )
        tx = _LedgerTransaction(
            workspace_fd, sidecar_fd, ledger_fd, raw, records, anchor,
        )
        workspace_fd = -1
        sidecar_fd = -1
        ledger_fd = -1
        return tx
    finally:
        if ledger_fd is not None and ledger_fd >= 0:
            with suppress(BaseException):
                os.close(ledger_fd)
        if sidecar_fd is not None and sidecar_fd >= 0:
            with suppress(BaseException):
                os.close(sidecar_fd)
        if workspace_fd is not None and workspace_fd >= 0:
            with suppress(BaseException):
                os.close(workspace_fd)


# ------------------------------------------------------ authorized execution


class AuthorizedExecution:
    """One-time in-process execution capability issued by the coordinator.

    Holding this object means the full gate re-verification passed and the
    approval was durably consumed. It never grants a second execution: the
    executor claims it once and records exactly one terminal status. All
    authorization flags remain ``False`` (this is not a proof of execution).
    """

    __slots__ = (
        "run_id", "session_id", "checkpoint_id", "approval_id", "scope",
        "snapshot", "content_digest", "binding_record_digest",
        "descriptor_record_digest", "session_binding_record_digest",
        "execution_object_digest", "policy_digest", "request_digest",
        "dispatch_request_id", "action", "resources", "run_ref",
        "intent_record_digest", "consumption_record_digest", "ledger_id",
        "started_at", "workspace", "provenance",
        "_lock", "_claimed", "_terminal_status", "_terminal_record",
        "_issuer", "_pid",
    )

    def __init__(self, *, issuer, **fields):
        if issuer is not _ISSUER:
            raise ConsumptionInvalid(
                "AuthorizedExecution can only be issued by the coordinator",
            )
        for name, value in fields.items():
            setattr(self, name, value)
        self._pid = os.getpid()
        self._issuer = issuer
        self._lock = threading.Lock()
        self._claimed = False
        self._terminal_status = None
        self._terminal_record = None

    def __setattr__(self, name, value):
        if hasattr(self, name):
            raise AttributeError("execution capability is immutable")
        object.__setattr__(self, name, value)

    def __delattr__(self, name):
        raise AttributeError("execution capability is immutable")

    def __reduce__(self):
        raise TypeError("execution capability cannot be copied or serialized")

    def _check_owner(self):
        if self._issuer is not _ISSUER or self._pid != os.getpid():
            raise ConsumptionInvalid("execution capability belongs to its issuing process")

    def claim_execution(self) -> None:
        """Claim the single execution attempt; a second claim conflicts."""
        self._check_owner()
        with self._lock:
            if self._terminal_status is not None:
                raise ConsumptionConflict("terminal_already_recorded")
            if self._claimed:
                raise ConsumptionConflict("execution_already_claimed")
            report = recover_authorization(self.workspace, self.run_id, scope=self.scope)
            if (
                report["status"] != RECOVER_POSSIBLY_SENT_UNKNOWN
                or report["ledger"]["ledger_id"] != self.ledger_id
                or _line_digest(report["intent"]) != self.intent_record_digest
                or _line_digest(report["consumption"]) != self.consumption_record_digest
                or report["session_binding_record_digest"] != self.session_binding_record_digest
            ):
                raise ConsumptionDenied("authorization_inconsistent")
            object.__setattr__(self, "_claimed", True)

    @property
    def execution_claimed(self) -> bool:
        return self._claimed

    @property
    def terminal_status(self) -> str | None:
        return self._terminal_status

    def record_terminal(self, status: str) -> dict:
        """Persist one terminal dispatch status for the authorized run."""
        from molt import run_intent

        if status not in run_intent.TERMINAL_STATUSES:
            raise ConsumptionInvalid(
                "terminal status must be completed, failed or cancelled",
            )
        self._check_owner()
        with self._lock:
            if self._terminal_status is not None:
                raise ConsumptionConflict("terminal_already_recorded")
            if not self._claimed:
                raise ConsumptionConflict("execution_not_claimed")
            _crash_point("before_terminal")
            store = run_intent.DispatchIntentStore(
                self.workspace, scope=self.scope, provenance=self.provenance,
            )
            try:
                record = store.record_terminal(self.run_id, status)
            except Exception as exc:  # noqa: BLE001 - wrap into consumption error
                raise ConsumptionIncomplete(
                    "terminal_record_failed",
                    state={"run_id": self.run_id, "status": status, "error": str(exc)},
                ) from exc
            object.__setattr__(self, "_terminal_status", status)
            object.__setattr__(self, "_terminal_record", dict(record))
            return dict(record)

    def terminal_record(self) -> dict | None:
        return None if self._terminal_record is None else dict(self._terminal_record)


def _crash_point(stage: str) -> None:
    """No-op crash-injection hook used by tests via monkeypatching."""
    return None


class AuthorizationCoordinator:
    """Serialized one-time approval consumption and ordered dispatch begin."""

    def __init__(self, workspace: Path | str, *, provenance: str = "synthetic"):
        workspace_path = Path(workspace)
        if not workspace_path.is_absolute():
            raise ConsumptionInvalid("workspace must be an absolute path")
        if not _safe_text(provenance, 400):
            raise ConsumptionInvalid(
                "provenance must be non-empty text without control characters",
            )
        self.workspace = workspace_path
        self.provenance = provenance

    def authorize_and_begin(self, request, *, now, _interrupt_at=None) -> AuthorizedExecution:
        """Re-verify, persist intent, consume approval, then record send_started.

        The exclusive consumption-ledger lock is held across the whole
        sequence. The ordered steps are non-negotiable (ADR-0042 D3):
        full gate re-verification -> Dispatch Intent -> ``consumed`` ->
        ``send_started``. An interruption may leave an unconsumed intent; a failure after consumption leaves the approval
        consumed and reports ``consumption_incomplete`` without retry.
        """
        from molt import authorization_gate, run_intent

        tx = _open_transaction(self.workspace)
        try:
            # Sample the trusted clock only after the exclusive lock is held:
            # a lock wait must not leave a stale timestamp for the expiry check.
            now_dt = resolve_trusted_now(now)
            decision = authorization_gate._evaluate_locked(
                request,
                workspace=self.workspace,
                now=now_dt,
                consumption_state=tx.state(),
            )
            if not decision.get("allowed"):
                reason = decision.get("reason") or "authorization_denied"
                if reason in ("approval_consumed", "intent_already_exists"):
                    raise ConsumptionConflict(reason, decision)
                raise ConsumptionDenied(reason, decision)
            approval_id = decision["approval_id"]
            run_id = decision["run_id"]
            scope = decision["scope"]
            dispatch_request_id = decision["dispatch_request_id"]
            execution_object_digest = decision["execution_object_digest"]
            if tx.has_approval(approval_id) is not None:
                raise ConsumptionConflict("approval_consumed", decision)
            # 2. Persist Dispatch Intent with the deterministic request id.
            intent_store = run_intent.DispatchIntentStore(
                self.workspace, scope=scope, provenance=self.provenance,
            )
            try:
                creation = intent_store.create_intent(run_id)
            except Exception as exc:  # noqa: BLE001 - wrap into consumption error
                raise ConsumptionError(
                    f"dispatch intent persistence failed: {exc}",
                ) from exc
            if not creation.created or creation.handle is None:
                raise ConsumptionConflict("intent_already_exists", decision)
            _crash_point("after_intent")
            if _interrupt_at == "after_intent":
                raise InterruptedError
            tx.verify_current()
            # Post-intent re-verification samples the trusted clock again; the
            # same fresh value is recorded as consumed_at so the audit time
            # matches the final gate check (M6 recomputation relies on it).
            consume_now = resolve_trusted_now(now)
            if any(creation.record[key] != decision[key] for key in (
                "scope", "run_id", "snapshot", "content_digest", "dispatch_request_id",
                "binding_record_digest", "descriptor_record_digest",
            )) or authorization_gate._evaluate_locked(
                request, workspace=self.workspace, now=consume_now,
                consumption_state=tx.state(), expected_intent=creation.record,
            ) != decision:
                raise ConsumptionDenied("authorization_inconsistent")
            # 3. Persist consumed in the v2 ledger, then update the anchor.
            consumption_record = tx.append(
                approval_id=approval_id,
                dispatch_request_id=dispatch_request_id,
                consumed_at=consume_now.isoformat(),
                policy_digest=decision["policy_digest"],
                request_digest=decision["request_digest"],
                binding_record_digest=decision["binding_record_digest"],
                execution_object_digest=execution_object_digest,
            )
            _crash_point("after_consumed")
            if _interrupt_at == "after_consumed":
                raise InterruptedError
            tx.verify_current()
            report = _recover_from_ledger(self.workspace, run_id, scope, tx.state())
            if (report["status"] != RECOVER_CONSUMED_NOT_STARTED
                    or report["intent"] != creation.record
                    or report["session_binding_record_digest"] != decision["session_binding_record_digest"]):
                raise ConsumptionIncomplete("authorization_inconsistent", state=report)
            # 4. Persist send_started with the fresh intent handle.
            try:
                send_record = intent_store.mark_send_started(creation.handle)
            except Exception as exc:  # noqa: BLE001 - approval stays consumed
                raise ConsumptionIncomplete(
                    "send_started_failed",
                    state={
                        "run_id": run_id,
                        "approval_id": approval_id,
                        "dispatch_request_id": dispatch_request_id,
                        "consumption_record_digest": _line_digest(
                            consumption_record,
                        ),
                        "error": str(exc),
                    },
                ) from exc
            _crash_point("after_send_started")
            if _interrupt_at == "after_send_started":
                raise InterruptedError
            return AuthorizedExecution(
                issuer=_ISSUER,
                run_id=run_id,
                session_id=decision["session_id"],
                checkpoint_id=decision["checkpoint_id"],
                approval_id=approval_id,
                scope=scope,
                snapshot=decision["snapshot"],
                content_digest=decision["content_digest"],
                binding_record_digest=decision["binding_record_digest"],
                descriptor_record_digest=decision["descriptor_record_digest"],
                session_binding_record_digest=decision[
                    "session_binding_record_digest"
                ],
                execution_object_digest=execution_object_digest,
                policy_digest=decision["policy_digest"],
                request_digest=decision["request_digest"],
                dispatch_request_id=dispatch_request_id,
                action=decision["action"],
                resources=tuple(decision["resources"]),
                run_ref=decision["run_ref"],
                intent_record_digest=_line_digest(creation.record),
                consumption_record_digest=_line_digest(consumption_record),
                ledger_id=tx.anchor["ledger_id"],
                started_at=send_record["created_at"],
                workspace=self.workspace,
                provenance=self.provenance,
            )
        finally:
            tx.close()


# ------------------------------------------------------------------ recovery


def _discover_scope(workspace: Path) -> str | None:
    try:
        workspace_fd = os.open(workspace, _DIR_FLAGS)
    except OSError:
        return None
    try:
        try:
            sidecar_fd = os.open("run-state", _DIR_FLAGS, dir_fd=workspace_fd)
        except OSError:
            return None
        try:
            if not _check_dir(os.fstat(sidecar_fd)):
                return None
            try:
                fd = _open_read_checked(sidecar_fd, "bindings.jsonl")
            except ValueError:
                return None
            if fd is None:
                return None
            try:
                raw = _read_checked(fd, sidecar_fd, "bindings.jsonl", MAX_STATE_BYTES)
            except ValueError:
                return None
            finally:
                os.close(fd)
        finally:
            os.close(sidecar_fd)
    finally:
        os.close(workspace_fd)
    if not raw:
        return None
    line = raw.split(b"\n", 1)[0]
    try:
        value = json.loads(line, parse_constant=_reject_constant)
    except (ValueError, RecursionError, UnicodeEncodeError):
        return None
    if not isinstance(value, dict):
        return None
    scope = value.get("scope")
    if not _tagged_digest(scope):
        return None
    return scope


def _recover_result(
    run_id: str,
    status: str,
    *,
    issues: list[dict],
    scope: str | None = None,
    dispatch_request_id: str | None = None,
    intent: dict | None = None,
    events: list[dict] | None = None,
    consumption: dict | None = None,
    approval_id: str | None = None,
    execution_object_digest: str | None = None,
    terminal_status: str | None = None,
    session_binding_record_digest: str | None = None,
    ledger: dict | None = None,
) -> dict:
    return {
        "run_id": run_id,
        "status": status,
        "reason_code": "authorization_inconsistent" if status == RECOVER_INCONSISTENT else status,
        "session_binding_record_digest": session_binding_record_digest,
        "scope": scope,
        "dispatch_request_id": dispatch_request_id,
        "intent": intent,
        "events": events or [],
        "consumption": consumption,
        "approval_id": approval_id,
        "execution_object_digest": execution_object_digest,
        "terminal_status": terminal_status,
        "ledger_status": (
            None if ledger is None else ledger.get("status")
        ),
        "ledger": (
            None if ledger is None else {
                "status": ledger.get("status"),
                "reason_code": ledger.get("reason_code"),
                "ledger_id": ledger.get("ledger_id"),
                "last_seq": ledger.get("last_seq"),
                "last_record_digest": ledger.get("last_record_digest"),
                "records_count": len(ledger.get("records") or []),
            }
        ),
        "issues": issues,
        "read_only": True,
        "auto_execute": False,
        "release_approval": False,
        "dispatch_authorized": False,
        "execution_authorized": False,
        "execution_proof": False,
    }


def recover_authorization(
    workspace: Path | str,
    run_id: str,
    *,
    scope: str | None = None,
) -> dict:
    """Strictly read-only recovery report for one Run (ADR-0042 D6).

    Reports what happened, which evidence exists and what can currently be
    confirmed. Never releases an approval, appends a record, repairs state,
    retries, replays or executes. Every integrity or cross-file contradiction
    yields ``inconsistent``.
    """
    workspace_path = Path(workspace)
    if not workspace_path.is_absolute():
        raise ConsumptionInvalid("workspace must be an absolute path")
    if not _valid_run_id(run_id):
        raise ConsumptionInvalid(
            "run_id must be non-empty text without control characters",
        )
    if scope is not None and not _tagged_digest(scope):
        raise ConsumptionInvalid("scope must be a sha256:<64 hex> digest")

    return _recover_from_ledger(workspace_path, run_id, scope, inspect_ledger(workspace_path))


def _recover_from_ledger(workspace: Path, run_id: str, scope: str | None, ledger: dict) -> dict:
    """Use the coordinator's locked ledger view or an independent read-only view."""
    from molt import run_binding, run_intent, session_run

    evidence = {"ledger": ledger, "scope": scope}

    def report(status, **extra):
        return _recover_result(run_id, status, issues=[], **evidence, **extra)

    def inconsistent(category, reason):
        return _recover_result(
            run_id, RECOVER_INCONSISTENT, **evidence,
            issues=[{"category": category, "reason_code": reason}],
        )

    if ledger["status"] not in (STATUS_INTACT, STATUS_UNINITIALIZED):
        return inconsistent("consumption", ledger["reason_code"])
    if scope is None:
        scope = _discover_scope(workspace)
        if scope is None:
            try:
                (workspace / "run-state").lstat()
            except FileNotFoundError:
                if not ledger["records"]:
                    return report(RECOVER_NO_INTENT)
            except OSError:
                pass
            return inconsistent("store", "binding_not_found")
        evidence["scope"] = scope
    try:
        dispatch_id = run_intent.derive_dispatch_request_id(scope, run_id)
        evidence["dispatch_request_id"] = dispatch_id
        store = run_intent.DispatchIntentStore(workspace, scope=scope, provenance="recovery")
        # M4 recover preserves observations even on cross-file contradictions.
        # Here the strict reader must validate all four chains and their links.
        _, _, intents, all_events = store._load_strict_or_raise()
    except (run_binding.RunBindingError, run_intent.RunIntentError, OSError):
        return inconsistent("store", "intent_store_corrupt")
    intent = next((item for item in intents if item["run_id"] == run_id), None)
    events = [item for item in all_events if item["run_id"] == run_id]
    consumed = next((item for item in ledger["records"]
                     if item["dispatch_request_id"] == dispatch_id), None)
    evidence.update(intent=intent, events=events, consumption=consumed)
    if intent is None:
        if consumed is not None:
            return inconsistent("consumption", "consumption_without_intent")
        return report(RECOVER_NO_INTENT)
    if ledger["status"] != STATUS_INTACT:
        return inconsistent("consumption", REASON_UNINITIALIZED)
    if intent["dispatch_request_id"] != dispatch_id:
        return inconsistent("store", "dispatch_request_id_mismatch")
    try:
        bindings = session_run.SessionRunBindingStore(workspace, scope)
        link = bindings.get(run_id)
        if link is None:
            return inconsistent("session_run_binding", "session_run_binding_missing")
        bindings._validate_materials(link["session_id"], link["checkpoint_id"], run_id)
    except (session_run.SessionRunError, OSError):
        return inconsistent("session_run_binding", "session_run_binding_corrupt")
    evidence["session_binding_record_digest"] = _line_digest(link)
    if any(link[key] != intent[key] for key in (
        "scope", "snapshot", "content_digest", "binding_record_digest", "descriptor_record_digest",
    )):
        return inconsistent("session_run_binding", "session_run_binding_mismatch")
    if consumed is None:
        if events:
            return inconsistent("dispatch", "dispatch_event_without_consumption")
        return report(RECOVER_INTENT_UNCONSUMED)
    evidence.update(approval_id=consumed["approval_id"],
                    execution_object_digest=consumed["execution_object_digest"])
    if consumed["binding_record_digest"] != intent["binding_record_digest"]:
        return inconsistent("consumption", "consumption_intent_binding_mismatch")
    try:
        approval = permissions.ApprovalStore(workspace).get(consumed["approval_id"])
        if approval is None:
            return inconsistent("approval", "approval_not_found")
        if (
            not approval["execution_eligible"] or approval["status"] != "approved"
            or approval["session_id"] != link["session_id"]
            or not (datetime.fromisoformat(approval["decided_at"])
                    <= datetime.fromisoformat(consumed["consumed_at"])
                    < datetime.fromisoformat(approval["expires_at"]))
            or any(approval[k] != consumed[k] for k in (
                "execution_object_digest", "policy_digest", "request_digest",
            ))
        ):
            return inconsistent("approval", "approval_consumption_mismatch")
        expected = permissions.compute_execution_object_digest(
            **{k: link[k] for k in (
                "scope", "session_id", "checkpoint_id", "run_id", "snapshot",
                "content_digest", "binding_record_digest", "descriptor_record_digest",
            )},
            **{k: approval[k] for k in (
                "subject_id", "action", "resources", "run_ref", "request_digest", "policy_digest",
            )},
        )
    except (permissions.PermissionStateError, OSError):
        return inconsistent("approval", "approval_corrupt")
    if expected != consumed["execution_object_digest"]:
        return inconsistent("approval", "execution_object_mismatch")
    if not events:
        return report(RECOVER_CONSUMED_NOT_STARTED)
    if events[0]["event"] != run_intent.EVENT_SEND_STARTED:
        return inconsistent("dispatch", "terminal_without_send_started")
    if events[-1]["event"] == run_intent.EVENT_TERMINAL_RECORDED:
        return report(RECOVER_TERMINAL, terminal_status=events[-1]["terminal_status"])
    return report(RECOVER_POSSIBLY_SENT_UNKNOWN)


__all__ = [
    "ANCHOR_FORMAT",
    "ANCHOR_KEYS",
    "ANCHOR_NAME",
    "CONSUMPTIONS_NAME",
    "CONSUMPTION_FORMAT",
    "CONSUMPTION_KEYS",
    "GENESIS_DOMAIN",
    "MAX_JSON_BYTES",
    "MAX_RECORDS",
    "MAX_STATE_BYTES",
    "REASON_BUSY",
    "REASON_HISTORY_LOST",
    "REASON_INCONSISTENT",
    "REASON_INTACT",
    "REASON_UNINITIALIZED",
    "RECOVER_CONSUMED_NOT_STARTED",
    "RECOVER_INCONSISTENT",
    "RECOVER_INTENT_UNCONSUMED",
    "RECOVER_NO_INTENT",
    "RECOVER_POSSIBLY_SENT_UNKNOWN",
    "RECOVER_TERMINAL",
    "STATUS_BUSY",
    "STATUS_HISTORY_LOST",
    "STATUS_INCONSISTENT",
    "STATUS_INTACT",
    "STATUS_UNINITIALIZED",
    "AuthorizationCoordinator",
    "AuthorizedExecution",
    "ConsumptionBusy",
    "ConsumptionConflict",
    "ConsumptionDenied",
    "ConsumptionError",
    "ConsumptionIncomplete",
    "ConsumptionInvalid",
    "ConsumptionLimit",
    "ConsumptionStateError",
    "initialize_consumption_ledger",
    "inspect_ledger",
    "recover_authorization",
]
