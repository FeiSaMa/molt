"""Application-layer Dispatch Intent and dispatch event sidecar slice.

This module implements the minimal local Dispatch Intent slice for the M4 Run
contract (ADR-0033/0034/0035 and accepted ADR-0036). It stores two independent
append-only sidecar chains under ``<workspace>/run-state``:

- ``intents.jsonl`` (format ``molt.dispatch-intent/1``) records one immutable
  Dispatch Intent per Run with a deterministic ``dispatch_request_id`` derived
  from ``(scope, run_id)``.
- ``dispatch-events.jsonl`` (format ``molt.dispatch-event/1``) records the
  minimal per-Run dispatch state machine: at most one ``send_started`` and at
  most one ``terminal_recorded`` event.

Both files use canonical JSON lines with an internal SHA-256 hash chain,
private permissions, non-blocking ``flock`` locking and fail-closed reads. An
intent is one-way linked to the current valid binding and Execution Descriptor
by their canonical line digests; events reference the intent record digest.

This slice never sends a request to any executor, adapter or external service.
``dispatch_authorized`` and ``execution_proof`` are always ``False``, and
``evaluate_dispatch_ready`` always returns ``ready=False`` with a separate
``intent_creation_ready`` flag for local intent-creation preconditions. A local
Intent record means only that the controller persisted its intent before a
possible send; a persisted Intent means recovery must treat the request as
possibly already sent. Because locally missing records cannot prove absence of
a send, a run without an intent is reported conservatively as
``unknown`` / ``unknown`` (``DISPATCH_STATUS_UNVERIFIED``), never
``bound`` / ``not_sent``. Querying or confirming actual adapter state is
deferred to slice 6 and is not implemented here.
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import threading
import unicodedata
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes
from molt.run_binding import (
    MAX_PROVENANCE,
    MAX_RUN_ID,
    STATE_NAME,
    RunBindingBusy,
    RunBindingCorrupt,
    RunBindingError,
    RunBindingStore,
)
from molt.run_descriptor import ExecutionDescriptorStore, RunDescriptorCorrupt
from molt.run_reference import SnapshotReferenceManager

INTENTS_NAME = "intents.jsonl"
EVENTS_NAME = "dispatch-events.jsonl"

INTENT_FORMAT = "molt.dispatch-intent/1"
INTENT_KIND = "dispatch_intent"
EVENT_FORMAT = "molt.dispatch-event/1"
EVENT_KIND = "dispatch_event"

REQUEST_ID_DOMAIN = "molt.dispatch-request-id/1"
REQUEST_ID_PREFIX = "dreq-"

MAX_RECORDS = 10_000
MAX_STATE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024

EVENT_SEND_STARTED = "send_started"
EVENT_TERMINAL_RECORDED = "terminal_recorded"
TERMINAL_STATUSES = ("completed", "failed", "cancelled")

RUN_STATUS_BOUND = "bound"
RUN_STATUS_UNKNOWN = "unknown"

DISPATCH_STATUS_NOT_SENT = "not_sent"
DISPATCH_STATUS_POSSIBLY_SENT = "possibly_sent"
DISPATCH_STATUS_UNKNOWN = "unknown"

INPUT_STATUS_AVAILABLE = "available"
INPUT_STATUS_UNAVAILABLE = "unavailable"
INPUT_STATUS_INDETERMINATE = "indeterminate"

REASON_BINDINGS_CORRUPT = "BINDINGS_CORRUPT"
REASON_DESCRIPTORS_CORRUPT = "DESCRIPTORS_CORRUPT"
REASON_INTENT_STORE_CORRUPT = "INTENT_STORE_CORRUPT"
REASON_STORE_BUSY = "STORE_BUSY"
REASON_BINDING_NOT_FOUND = "BINDING_NOT_FOUND"
REASON_DESCRIPTOR_NOT_FOUND = "DESCRIPTOR_NOT_FOUND"
REASON_BINDING_MISMATCH = "BINDING_MISMATCH"
REASON_REFERENCE_NOT_ACTIVE = "REFERENCE_NOT_ACTIVE"
REASON_INTENT_EXISTS = "INTENT_EXISTS"
REASON_TERMINAL_RECORDED = "TERMINAL_RECORDED"
REASON_DISPATCH_INTENT_PENDING = "DISPATCH_INTENT_PENDING"
REASON_DISPATCH_STATUS_UNVERIFIED = "DISPATCH_STATUS_UNVERIFIED"
REASON_DISPATCH_NOT_AUTHORIZED = "DISPATCH_NOT_AUTHORIZED"

_INTENT_KEYS = frozenset({
    "format", "kind", "scope", "run_id",
    "binding_record_digest", "binding_seq",
    "descriptor_record_digest", "descriptor_seq",
    "snapshot", "generation", "content_digest",
    "dispatch_request_id", "created_at", "provenance", "seq", "prev",
})
_EVENT_KEYS = frozenset({
    "format", "kind", "scope", "run_id", "dispatch_request_id",
    "intent_record_digest", "event", "terminal_status",
    "created_at", "provenance", "seq", "prev",
})
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RW_FLAGS = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK


class RunIntentError(RunBindingError):
    """Base class for Dispatch Intent sidecar errors."""


class RunIntentInvalid(RunIntentError):
    """Invalid argument, handle, workspace path or store configuration."""


class RunIntentConflict(RunIntentError):
    """A Run's intent or dispatch state conflicts with the requested action."""


class RunIntentCorrupt(RunIntentError):
    """The intent/event sidecar, chain or cross-file association is corrupt."""


class RunIntentLimit(RunIntentError):
    """The intent or event store would exceed a record, line or byte limit."""


class RunIntentNotReady(RunIntentError):
    """A dispatch precondition is missing or an input is not available."""


class _StoreIssue(Exception):
    """Internal fail-closed reason carrier for binding/descriptor failures."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


class IntentHandle:
    """Non-serializable in-process token for one newly created intent.

    A handle is bound to the store instance that created it, one ``run_id`` and
    the canonical record digest of the created intent. It can only be used once
    with ``mark_send_started``. Reopening a store and calling ``create_intent``
    for an existing intent returns ``handle=None`` so a restarted process can
    never obtain a send handle for an already recorded intent.
    """

    __slots__ = ("_store_token", "_run_id", "_record_digest", "_consumed")

    def __init__(self, store_token: object, run_id: str, record_digest: str):
        self._store_token = store_token
        self._run_id = run_id
        self._record_digest = record_digest
        self._consumed = False

    def __repr__(self) -> str:
        return f"<IntentHandle run_id={self._run_id!r} digest={self._record_digest!r}>"

    def __reduce__(self):
        raise TypeError("IntentHandle is process-local and cannot be serialized")

    def __getstate__(self):
        raise TypeError("IntentHandle is process-local and cannot be serialized")


@dataclass(frozen=True)
class IntentCreation:
    """Result of ``create_intent``.

    ``created`` is ``True`` only when this call appended a new intent record
    and returned a fresh ``IntentHandle``. An idempotent repeat returns the
    existing record with ``handle=None`` and ``created=False``.
    """

    record: dict
    handle: IntentHandle | None
    created: bool


def _fsync(fd: int) -> None:
    os.fsync(fd)


def _tagged_digest(value) -> bool:
    return isinstance(value, str) and value.startswith("sha256:") and is_sha256_hex(value[7:])


def _hex_digest(value) -> bool:
    return isinstance(value, str) and is_sha256_hex(value)


def _safe_text(value, limit: int) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= limit) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _valid_run_id(value) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= MAX_RUN_ID):
        return False
    if value != value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _utc(value) -> bool:
    if not isinstance(value, str) or "T" not in value:
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() == timedelta(0)
    except ValueError:
        return False


def _reject_constant(value: str):
    raise ValueError(value)


def _decode(raw: bytes) -> dict:
    try:
        value = json.loads(raw, parse_constant=_reject_constant)
        if isinstance(value, dict) and canonical_json_bytes(value) == raw:
            return value
    except RunIntentCorrupt:
        raise
    except (ValueError, RecursionError, UnicodeEncodeError):
        pass
    raise RunIntentCorrupt("run intent record is not canonical JSON") from None


def _line_digest(record: dict) -> str:
    return "sha256:" + sha256_bytes(canonical_json_bytes(record) + b"\n")


def derive_dispatch_request_id(scope: str, run_id: str) -> str:
    """Return the deterministic ``dispatch_request_id`` for ``(scope, run_id)``.

    Callers cannot choose or reassign this identity. The derivation includes a
    domain separator and both scope and run_id so distinct Runs or scopes never
    share an identity by construction.
    """
    if not _tagged_digest(scope):
        raise RunIntentInvalid("scope must be a sha256:<64 hex> digest")
    if not _valid_run_id(run_id):
        raise RunIntentInvalid("run_id must be non-empty text without control characters")
    payload = {
        "domain": REQUEST_ID_DOMAIN,
        "scope": scope,
        "run_id": run_id,
    }
    return REQUEST_ID_PREFIX + sha256_bytes(canonical_json_bytes(payload))


def _valid_request_id(value) -> bool:
    return (
        isinstance(value, str)
        and value.startswith(REQUEST_ID_PREFIX)
        and is_sha256_hex(value[len(REQUEST_ID_PREFIX):])
    )


def _validate_run_id(run_id) -> str:
    if not _valid_run_id(run_id):
        raise RunIntentInvalid("run_id must be non-empty text without control characters")
    return run_id


def _validate_intent_record(record) -> dict:
    if not isinstance(record, dict) or record.keys() != _INTENT_KEYS:
        raise RunIntentCorrupt("run dispatch intent record is invalid")
    if (
        record["format"] != INTENT_FORMAT
        or record["kind"] != INTENT_KIND
        or not _tagged_digest(record["scope"])
        or not _valid_run_id(record["run_id"])
        or not _tagged_digest(record["binding_record_digest"])
        or type(record["binding_seq"]) is not int
        or record["binding_seq"] < 1
        or not _tagged_digest(record["descriptor_record_digest"])
        or type(record["descriptor_seq"]) is not int
        or record["descriptor_seq"] < 1
        or not _tagged_digest(record["snapshot"])
        or type(record["generation"]) is not int
        or record["generation"] < 1
        or not _tagged_digest(record["content_digest"])
        or not _valid_request_id(record["dispatch_request_id"])
        or not _utc(record["created_at"])
        or not _safe_text(record["provenance"], MAX_PROVENANCE)
        or type(record["seq"]) is not int
        or record["seq"] < 1
        or not (record["prev"] is None or _hex_digest(record["prev"]))
    ):
        raise RunIntentCorrupt("run dispatch intent record is invalid")
    if record["dispatch_request_id"] != derive_dispatch_request_id(
        record["scope"], record["run_id"],
    ):
        raise RunIntentCorrupt("dispatch_request_id is not derived from scope and run_id")
    return record


def _validate_event_record(record) -> dict:
    if not isinstance(record, dict) or record.keys() != _EVENT_KEYS:
        raise RunIntentCorrupt("run dispatch event record is invalid")
    event = record["event"]
    terminal_status = record["terminal_status"]
    if event == EVENT_SEND_STARTED:
        valid_status = terminal_status is None
    elif event == EVENT_TERMINAL_RECORDED:
        valid_status = terminal_status in TERMINAL_STATUSES
    else:
        valid_status = False
    if (
        record["format"] != EVENT_FORMAT
        or record["kind"] != EVENT_KIND
        or not _tagged_digest(record["scope"])
        or not _valid_run_id(record["run_id"])
        or not _valid_request_id(record["dispatch_request_id"])
        or not _tagged_digest(record["intent_record_digest"])
        or not valid_status
        or not _utc(record["created_at"])
        or not _safe_text(record["provenance"], MAX_PROVENANCE)
        or type(record["seq"]) is not int
        or record["seq"] < 1
        or not (record["prev"] is None or _hex_digest(record["prev"]))
    ):
        raise RunIntentCorrupt("run dispatch event record is invalid")
    if record["dispatch_request_id"] != derive_dispatch_request_id(
        record["scope"], record["run_id"],
    ):
        raise RunIntentCorrupt("dispatch event request id is not derived from scope and run_id")
    return record


def _parse_intent_records(raw: bytes, scope: str) -> list[dict]:
    if len(raw) > MAX_STATE_BYTES:
        raise RunIntentCorrupt("run dispatch intent chain exceeds the byte limit")
    if raw and not raw.endswith(b"\n"):
        raise RunIntentCorrupt("run dispatch intent chain is truncated")
    records: list[dict] = []
    seen_runs: set[str] = set()
    seen_requests: set[str] = set()
    prev: str | None = None
    for seq, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            raise RunIntentCorrupt("run dispatch intent chain contains an invalid line")
        if len(records) >= MAX_RECORDS:
            raise RunIntentCorrupt("run dispatch intent chain exceeds the record limit")
        record = _validate_intent_record(_decode(line))
        if record["scope"] != scope:
            raise RunIntentCorrupt("run dispatch intent record has a different scope")
        if record["seq"] != seq:
            raise RunIntentCorrupt("run dispatch intent sequence is not contiguous")
        if record["prev"] != prev:
            raise RunIntentCorrupt("run dispatch intent chain link does not match")
        if record["run_id"] in seen_runs:
            raise RunIntentCorrupt("run dispatch intent chain duplicates a run_id")
        if record["dispatch_request_id"] in seen_requests:
            raise RunIntentCorrupt(
                "run dispatch intent chain duplicates a dispatch_request_id",
            )
        seen_runs.add(record["run_id"])
        seen_requests.add(record["dispatch_request_id"])
        records.append(record)
        prev = sha256_bytes(line + b"\n")
    return records


def _parse_event_records(raw: bytes, scope: str) -> list[dict]:
    if len(raw) > MAX_STATE_BYTES:
        raise RunIntentCorrupt("run dispatch event chain exceeds the byte limit")
    if raw and not raw.endswith(b"\n"):
        raise RunIntentCorrupt("run dispatch event chain is truncated")
    records: list[dict] = []
    prev: str | None = None
    for seq, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            raise RunIntentCorrupt("run dispatch event chain contains an invalid line")
        if len(records) >= MAX_RECORDS:
            raise RunIntentCorrupt("run dispatch event chain exceeds the record limit")
        record = _validate_event_record(_decode(line))
        if record["scope"] != scope:
            raise RunIntentCorrupt("run dispatch event record has a different scope")
        if record["seq"] != seq:
            raise RunIntentCorrupt("run dispatch event sequence is not contiguous")
        if record["prev"] != prev:
            raise RunIntentCorrupt("run dispatch event chain link does not match")
        records.append(record)
        prev = sha256_bytes(line + b"\n")
    return records


def _chain_prev(raw: bytes) -> str | None:
    if not raw:
        return None
    start = raw.rfind(b"\n", 0, len(raw) - 1) + 1
    return sha256_bytes(raw[start:])


def _descriptor_matches_binding(descriptor: dict, binding: dict) -> bool:
    return (
        descriptor["scope"] == binding["scope"]
        and descriptor["run_id"] == binding["run_id"]
        and descriptor["binding_record_digest"] == _line_digest(binding)
        and descriptor["binding_seq"] == binding["seq"]
        and descriptor["snapshot"] == binding["snapshot"]
        and descriptor["generation"] == binding["generation"]
        and descriptor["content_digest"] == binding["content_digest"]
    )


def _intent_matches_components(intent: dict, binding: dict, descriptor: dict) -> bool:
    return (
        intent["scope"] == binding["scope"]
        and intent["run_id"] == binding["run_id"]
        and intent["binding_record_digest"] == _line_digest(binding)
        and intent["binding_seq"] == binding["seq"]
        and intent["descriptor_record_digest"] == _line_digest(descriptor)
        and intent["descriptor_seq"] == descriptor["seq"]
        and intent["snapshot"] == binding["snapshot"] == descriptor["snapshot"]
        and intent["generation"] == binding["generation"] == descriptor["generation"]
        and intent["content_digest"] == binding["content_digest"] == descriptor["content_digest"]
    )


def _validate_intents_against(
    intents: list[dict],
    bindings: list[dict],
    descriptors: list[dict],
) -> None:
    bindings_by_run = {record["run_id"]: record for record in bindings}
    descriptors_by_run = {record["run_id"]: record for record in descriptors}
    for intent in intents:
        run_id = intent["run_id"]
        binding = bindings_by_run.get(run_id)
        if binding is None:
            raise RunIntentCorrupt("run dispatch intent references a missing binding")
        descriptor = descriptors_by_run.get(run_id)
        if descriptor is None:
            raise RunIntentCorrupt("run dispatch intent references a missing descriptor")
        if not _descriptor_matches_binding(descriptor, binding):
            raise RunIntentCorrupt("run descriptor does not match the run binding")
        if not _intent_matches_components(intent, binding, descriptor):
            raise RunIntentCorrupt(
                "run dispatch intent does not match the current binding and descriptor",
            )


def _validate_events_against(events: list[dict], intents: list[dict]) -> None:
    intents_by_run = {record["run_id"]: record for record in intents}
    intent_digests = {
        record["run_id"]: _line_digest(record) for record in intents
    }
    state: dict[str, dict] = {}
    for event in events:
        run_id = event["run_id"]
        intent = intents_by_run.get(run_id)
        if intent is None:
            raise RunIntentCorrupt("run dispatch event references an unknown intent")
        if event["intent_record_digest"] != intent_digests[run_id]:
            raise RunIntentCorrupt("run dispatch event intent digest does not match")
        if event["dispatch_request_id"] != intent["dispatch_request_id"]:
            raise RunIntentCorrupt("run dispatch event request id does not match")
        run_state = state.setdefault(run_id, {
            "send_started": False,
            "terminal": None,
        })
        if run_state["terminal"] is not None:
            raise RunIntentCorrupt("run dispatch event appears after a terminal event")
        if event["event"] == EVENT_SEND_STARTED:
            if run_state["send_started"]:
                raise RunIntentCorrupt("run dispatch events duplicate send_started")
            run_state["send_started"] = True
        else:
            if event["terminal_status"] == "completed" and not run_state["send_started"]:
                raise RunIntentCorrupt("completed terminal event requires send_started first")
            run_state["terminal"] = event["terminal_status"]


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
        raise RunIntentCorrupt("run intent path is unsafe") from None
    if not os.path.samestat(named, opened):
        raise RunIntentCorrupt("run intent path is unsafe")


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        try:
            chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        except OSError:
            raise RunIntentCorrupt("run intent file cannot be read") from None
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
        if offset > limit:
            break
    return b"".join(chunks)


def _flock(fd: int, operation: int) -> None:
    try:
        fcntl.flock(fd, operation)
    except BlockingIOError:
        raise RunBindingBusy("run intent store is busy") from None
    except OSError:
        raise RunIntentCorrupt("run intent store cannot be locked") from None


def _open_file_read(sidecar_fd: int, name: str) -> int | None:
    try:
        fd = os.open(name, _READ_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise RunIntentCorrupt("run intent file is unsafe") from None
    try:
        if not _check_regular(os.fstat(fd)):
            raise RunIntentCorrupt("run intent file is unsafe")
        _check_name(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_file_write(sidecar_fd: int, name: str) -> tuple[int, bool]:
    created = False
    try:
        fd = os.open(name, _RW_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        try:
            fd = os.open(
                name, _RW_FLAGS | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=sidecar_fd,
            )
            created = True
        except FileExistsError:
            try:
                fd = os.open(name, _RW_FLAGS, dir_fd=sidecar_fd)
            except OSError:
                raise RunIntentCorrupt("run intent file is unsafe") from None
        except OSError:
            raise RunIntentCorrupt("run intent file is unsafe") from None
    except OSError:
        raise RunIntentCorrupt("run intent file is unsafe") from None
    try:
        if created:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                raise RunIntentCorrupt("run intent file is unsafe") from None
        if not _check_regular(os.fstat(fd)):
            raise RunIntentCorrupt("run intent file is unsafe")
        _check_name(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd, created


def _rollback(fd: int, sidecar_fd: int, created: bool, start: int | None) -> None:
    if start is not None:
        with suppress(BaseException):
            os.ftruncate(fd, start)
        with suppress(BaseException):
            _fsync(fd)
    if created:
        with suppress(BaseException):
            _fsync(sidecar_fd)


def _read_locked_fd(fd: int, sidecar_fd: int, name: str) -> bytes:
    try:
        info = os.fstat(fd)
    except OSError:
        raise RunIntentCorrupt("run intent file is unsafe") from None
    if not _check_regular(info):
        raise RunIntentCorrupt("run intent file is unsafe")
    _check_name(sidecar_fd, name, fd)
    raw = _read_fd(fd, MAX_STATE_BYTES)
    try:
        after = os.fstat(fd)
    except OSError:
        raise RunIntentCorrupt("run intent file is unsafe") from None
    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
        info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    ):
        raise RunIntentCorrupt("run intent file changed during the read")
    _check_name(sidecar_fd, name, fd)
    return raw


def _reason(category: str, reason_code: str) -> dict:
    return {"category": category, "reason_code": reason_code}


def _dedupe_issues(issues: list[dict]) -> list[dict]:
    """Return issues deduplicated by ``(category, reason_code)``, preserving order."""
    seen: set[tuple[str, str]] = set()
    unique: list[dict] = []
    for issue in issues:
        key = (issue["category"], issue["reason_code"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(dict(issue))
    return unique


class DispatchIntentStore:
    """Local Dispatch Intent and dispatch event sidecar store for one scope.

    The store requires a valid binding, a matching Execution Descriptor, an
    active Snapshot reference and ``input_status=available`` before it will
    create an intent. Reads validate the full intent and event chains plus
    their cross-file associations in the order binding -> descriptor -> intents
    -> events and fail closed on any corruption. Queries are strictly
    read-only and never create ``run-state/``.

    The store never sends a request. ``dispatch_authorized`` and
    ``execution_proof`` are always ``False``.
    """

    def __init__(self, workspace: Path | str, *, scope: str, provenance: str = "local"):
        workspace_path = Path(workspace)
        if not workspace_path.is_absolute():
            raise RunIntentInvalid("run intent workspace must be an absolute path")
        if not _tagged_digest(scope):
            raise RunIntentInvalid("scope must be a sha256:<64 hex> digest")
        if not _safe_text(provenance, MAX_PROVENANCE):
            raise RunIntentInvalid(
                "provenance must be non-empty text without control characters",
            )
        self.workspace = workspace_path
        self.scope = scope
        self.provenance = provenance
        self._token = object()
        # Immutable issuance record per handle: handle -> (run_id, record_digest).
        # Stored separately so tampering with the handle's attributes is detected.
        self._issued_handles: dict[IntentHandle, tuple[str, str]] = {}
        self._handle_lock = threading.Lock()

    @property
    def intents_path(self) -> Path:
        return self.workspace / STATE_NAME / INTENTS_NAME

    @property
    def events_path(self) -> Path:
        return self.workspace / STATE_NAME / EVENTS_NAME

    # ------------------------------------------------------------------ opening

    def _open_workspace(self) -> int:
        try:
            fd = os.open(self.workspace, _DIR_FLAGS)
        except OSError:
            raise RunIntentCorrupt("run intent workspace is missing or unsafe") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise RunIntentCorrupt("run intent workspace is missing or unsafe")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _open_sidecar(
        self, workspace_fd: int, *, create: bool,
    ) -> tuple[int, bool] | None:
        created = False
        if create:
            try:
                os.mkdir(STATE_NAME, mode=0o700, dir_fd=workspace_fd)
                created = True
            except FileExistsError:
                pass
            except OSError:
                raise RunIntentCorrupt("run intent sidecar is unsafe") from None
        try:
            fd = os.open(STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd)
        except FileNotFoundError:
            if create:
                raise RunIntentCorrupt("run intent sidecar is missing") from None
            return None
        except OSError:
            raise RunIntentCorrupt("run intent sidecar is unsafe") from None
        try:
            if created:
                try:
                    os.fchmod(fd, 0o700)
                except OSError:
                    raise RunIntentCorrupt("run intent sidecar is unsafe") from None
            if not _check_dir(os.fstat(fd)):
                raise RunIntentCorrupt("run intent sidecar is unsafe")
            _check_name(workspace_fd, STATE_NAME, fd)
            if created:
                _fsync(workspace_fd)
        except BaseException:
            os.close(fd)
            raise
        return fd, created

    # ------------------------------------------------------------ chain loading

    def _load_bindings(self) -> list[dict]:
        try:
            return RunBindingStore(self.workspace, scope=self.scope).list_bindings()
        except RunBindingBusy:
            raise
        except RunBindingCorrupt:
            raise _StoreIssue(REASON_BINDINGS_CORRUPT) from None

    def _load_descriptors(self) -> list[dict]:
        try:
            return ExecutionDescriptorStore(
                self.workspace, scope=self.scope,
            ).list_descriptors()
        except RunBindingBusy:
            raise
        except RunDescriptorCorrupt as exc:
            text = str(exc)
            if REASON_BINDINGS_CORRUPT in text:
                raise _StoreIssue(REASON_BINDINGS_CORRUPT) from None
            if REASON_BINDING_MISMATCH in text:
                raise _StoreIssue(REASON_BINDING_MISMATCH) from None
            raise _StoreIssue(REASON_DESCRIPTORS_CORRUPT) from None

    def _load_intents_events(self) -> tuple[list[dict], list[dict]]:
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=False)
            if sidecar is None:
                return [], []
            sidecar_fd = sidecar[0]
            try:
                intents = self._read_records(sidecar_fd, INTENTS_NAME, _parse_intent_records)
                events = self._read_records(sidecar_fd, EVENTS_NAME, _parse_event_records)
                return intents, events
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def _read_records(self, sidecar_fd: int, name: str, parser) -> list[dict]:
        fd = _open_file_read(sidecar_fd, name)
        if fd is None:
            return []
        try:
            _flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            raw = _read_locked_fd(fd, sidecar_fd, name)
            return parser(raw, self.scope)
        finally:
            os.close(fd)

    def _load_bound_state(
        self, intents: list[dict],
    ) -> tuple[list[dict], list[dict]]:
        """Load bindings/descriptors and validate intents against them.

        The three sidecar files are written independently, so another Run's
        committed write can be observed across files as a transient mismatch.
        Retry a bounded number of full reloads for cross-file inconsistency;
        structural corruption and lock contention fail immediately.
        """
        for attempt in range(3):
            try:
                bindings = self._load_bindings()
                descriptors = self._load_descriptors()
            except _StoreIssue as failure:
                if failure.reason_code == REASON_BINDING_MISMATCH and attempt < 2:
                    continue
                raise
            try:
                _validate_intents_against(intents, bindings, descriptors)
            except RunIntentCorrupt:
                if attempt < 2:
                    continue
                raise
            return bindings, descriptors
        raise RunIntentCorrupt("run intent cross-file validation did not converge")

    def _load_intents_events_validated(self) -> tuple[list[dict], list[dict]]:
        """Load intents/events and validate their order with bounded retries."""
        for attempt in range(3):
            intents, events = self._load_intents_events()
            try:
                _validate_events_against(events, intents)
            except RunIntentCorrupt:
                if attempt < 2:
                    continue
                raise
            return intents, events
        raise RunIntentCorrupt("run dispatch event validation did not converge")

    def _load_strict(self) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
        for attempt in range(3):
            try:
                bindings = self._load_bindings()
                descriptors = self._load_descriptors()
            except _StoreIssue as failure:
                if failure.reason_code == REASON_BINDING_MISMATCH and attempt < 2:
                    continue
                raise
            intents, events = self._load_intents_events()
            try:
                _validate_intents_against(intents, bindings, descriptors)
                _validate_events_against(events, intents)
            except RunIntentCorrupt:
                if attempt < 2:
                    continue
                raise
            return bindings, descriptors, intents, events
        raise RunIntentCorrupt("run intent cross-file validation did not converge")

    def _load_strict_or_raise(self) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
        try:
            return self._load_strict()
        except _StoreIssue as failure:
            raise RunIntentCorrupt(
                f"run intent store is corrupt or inconsistent: {failure.reason_code}",
            ) from None

    # -------------------------------------------------------------- preconditions

    def _check_reference(self, binding: dict, run_id: str) -> None:
        manager = SnapshotReferenceManager(self.workspace, self.scope)
        lookup = manager.lookup(binding["snapshot"])
        if lookup["status"] == "indeterminate":
            if lookup["reason_code"] == REASON_STORE_BUSY:
                raise RunBindingBusy("run intent store is busy")
            raise RunIntentCorrupt(
                f"snapshot reference projection is indeterminate: {lookup['reason_code']}",
            )
        if lookup["status"] != "referenced":
            raise RunIntentNotReady(
                f"snapshot {binding['snapshot']!r} is not actively referenced",
            )
        binding_digest = _line_digest(binding)
        if not any(
            ref.get("run_id") == run_id
            and ref.get("scope") == self.scope
            and ref.get("record_digest") == binding_digest
            for ref in lookup["references"]
        ):
            raise RunIntentNotReady(
                "snapshot reference projection does not include the run binding",
            )

    def _check_input_available(self, run_id: str) -> None:
        result = ExecutionDescriptorStore(
            self.workspace, scope=self.scope,
        ).evaluate(run_id)
        if result["input_status"] == INPUT_STATUS_AVAILABLE:
            return
        if result["input_status"] == INPUT_STATUS_INDETERMINATE:
            codes = [issue["reason_code"] for issue in result["issues"]]
            if REASON_STORE_BUSY in codes:
                raise RunBindingBusy("run intent store is busy")
            raise RunIntentCorrupt(
                f"execution descriptor storage is indeterminate: {codes}",
            )
        raise RunIntentNotReady(
            f"execution descriptor input is not available for run {run_id!r}: "
            f"{result['issues']}",
        )

    def _precondition_input_available(self, run_id: str) -> tuple[dict, dict]:
        try:
            bindings = self._load_bindings()
            descriptors = self._load_descriptors()
        except _StoreIssue as failure:
            raise RunIntentCorrupt(
                f"run intent store is corrupt or inconsistent: {failure.reason_code}",
            ) from None
        binding = next((item for item in bindings if item["run_id"] == run_id), None)
        if binding is None:
            raise RunIntentNotReady(f"run {run_id!r} has no valid binding")
        descriptor = next((item for item in descriptors if item["run_id"] == run_id), None)
        if descriptor is None:
            raise RunIntentNotReady(f"run {run_id!r} has no execution descriptor")
        if not _descriptor_matches_binding(descriptor, binding):
            raise RunIntentCorrupt("run descriptor does not match the run binding")
        self._check_reference(binding, run_id)
        self._check_input_available(run_id)
        return binding, descriptor

    # ------------------------------------------------------------------- queries

    def get_intent(self, run_id: str) -> dict | None:
        """Return the fully validated Dispatch Intent for ``run_id`` or ``None``.

        Validates binding -> descriptor -> intents -> events and their
        associations. Corruption raises ``RunIntentCorrupt``; lock contention
        raises ``RunBindingBusy``. Queries never create files.
        """
        _validate_run_id(run_id)
        _, _, intents, _ = self._load_strict_or_raise()
        return next((dict(item) for item in intents if item["run_id"] == run_id), None)

    def list_intents(self) -> list[dict]:
        """Return all validated Dispatch Intent records in append order."""
        _, _, intents, _ = self._load_strict_or_raise()
        return [dict(item) for item in intents]

    def evaluate_dispatch_ready(self, run_id: str) -> dict:
        """Read-only local readiness check for creating a Dispatch Intent.

        ``ready`` is always ``False`` in this slice: real dispatch is not
        authorized and no adapter capability exists, so ``dispatch_authorized``
        and ``execution_proof`` are always ``False``. ``intent_creation_ready``
        reports the local preconditions for creating the first Dispatch Intent:
        it is ``True`` only when no intent exists, binding/descriptor/reference
        are consistent and ``input_status=available``. ``reasons`` lists the
        blocking conditions for intent creation plus ``DISPATCH_NOT_AUTHORIZED``.
        """
        _validate_run_id(run_id)
        reasons: list[dict] = []
        input_status = INPUT_STATUS_INDETERMINATE
        intent_exists = False
        terminal_status = None
        try:
            bindings, descriptors, intents, events = self._load_strict()
        except RunBindingBusy:
            reasons.append(_reason("store", REASON_STORE_BUSY))
            return self._ready_result(
                run_id, False, reasons, input_status, intent_exists, terminal_status,
            )
        except _StoreIssue as failure:
            reasons.append(_reason("store", failure.reason_code))
            return self._ready_result(
                run_id, False, reasons, input_status, intent_exists, terminal_status,
            )
        except RunIntentCorrupt:
            reasons.append(_reason("store", REASON_INTENT_STORE_CORRUPT))
            return self._ready_result(
                run_id, False, reasons, input_status, intent_exists, terminal_status,
            )
        intent = next((item for item in intents if item["run_id"] == run_id), None)
        intent_exists = intent is not None
        terminal = self._find_terminal(events, run_id)
        if terminal is not None:
            terminal_status = terminal["terminal_status"]
        if intent_exists:
            reasons.append(_reason("dispatch", REASON_INTENT_EXISTS))
        if terminal is not None:
            reasons.append(_reason("dispatch", REASON_TERMINAL_RECORDED))
        binding = next((item for item in bindings if item["run_id"] == run_id), None)
        descriptor = next(
            (item for item in descriptors if item["run_id"] == run_id), None,
        )
        if binding is None:
            reasons.append(_reason("binding", REASON_BINDING_NOT_FOUND))
        if descriptor is None:
            reasons.append(_reason("descriptor", REASON_DESCRIPTOR_NOT_FOUND))
        if binding is not None and descriptor is not None:
            if not _descriptor_matches_binding(descriptor, binding):
                reasons.append(_reason("store", REASON_BINDING_MISMATCH))
            try:
                self._check_reference(binding, run_id)
            except RunBindingBusy:
                reasons.append(_reason("store", REASON_STORE_BUSY))
            except RunIntentCorrupt as exc:
                reasons.append(_reason("store", self._reason_from_message(exc)))
            except RunIntentNotReady:
                reasons.append(_reason("dispatch", REASON_REFERENCE_NOT_ACTIVE))
        eval_result = ExecutionDescriptorStore(
            self.workspace, scope=self.scope,
        ).evaluate(run_id)
        input_status = eval_result["input_status"]
        if input_status != INPUT_STATUS_AVAILABLE:
            reasons.extend(
                _reason(issue["category"], issue["reason_code"])
                for issue in eval_result["issues"]
            )
        intent_creation_ready = not reasons
        reasons.append(_reason("dispatch", REASON_DISPATCH_NOT_AUTHORIZED))
        return self._ready_result(
            run_id, False, reasons, input_status, intent_exists, terminal_status,
            intent_creation_ready=intent_creation_ready,
        )

    @staticmethod
    def _reason_from_message(error: Exception) -> str:
        text = str(error)
        if "STORE_BUSY" in text:
            return REASON_STORE_BUSY
        if "BINDINGS_CORRUPT" in text:
            return REASON_BINDINGS_CORRUPT
        return REASON_BINDING_MISMATCH

    @staticmethod
    def _ready_result(
        run_id: str,
        ready: bool,
        reasons: list[dict],
        input_status: str,
        intent_exists: bool,
        terminal_status: str | None,
        *,
        intent_creation_ready: bool = False,
    ) -> dict:
        return {
            "run_id": run_id,
            "ready": ready,
            "intent_creation_ready": intent_creation_ready,
            "reasons": _dedupe_issues(reasons),
            "input_status": input_status,
            "intent_exists": intent_exists,
            "terminal_status": terminal_status,
            "dispatch_authorized": False,
            "execution_proof": False,
        }

    # ------------------------------------------------------------------ recovery

    @staticmethod
    def _find_terminal(events: list[dict], run_id: str) -> dict | None:
        for event in events:
            if (
                event["run_id"] == run_id
                and event["event"] == EVENT_TERMINAL_RECORDED
            ):
                return event
        return None

    @staticmethod
    def _find_send_started(events: list[dict], run_id: str) -> dict | None:
        for event in events:
            if event["run_id"] == run_id and event["event"] == EVENT_SEND_STARTED:
                return event
        return None

    def _input_evaluation(self, run_id: str) -> tuple[str, list[dict]]:
        result = ExecutionDescriptorStore(
            self.workspace, scope=self.scope,
        ).evaluate(run_id)
        return result["input_status"], [dict(issue) for issue in result["issues"]]

    @staticmethod
    def _input_issues(input_status: str, issues: list[dict]) -> list[dict]:
        if input_status == INPUT_STATUS_AVAILABLE:
            return []
        return [dict(issue) for issue in issues]

    def recover(self, run_id: str) -> dict:
        """Read-only conservative dispatch recovery view for ``run_id``.

        Returns ``run_status``, ``input_status`` and ``dispatch_status`` as
        separate dimensions. Without a persisted intent, recovery reports
        ``unknown`` / ``unknown`` with ``DISPATCH_STATUS_UNVERIFIED`` because
        missing locally stored data does not prove the request was not sent; it
        never reports ``bound`` / ``not_sent``. A persisted intent without a
        terminal event is always reported as ``unknown`` / ``possibly_sent``
        and recovery never authorizes sending again. A persisted terminal event
        is preserved even if the descriptor or binding is later corrupt or
        input becomes unavailable. ``input_status`` is reported independently
        from the descriptor evaluation and ``dispatch_authorized`` and
        ``execution_proof`` are always ``False``.
        """
        _validate_run_id(run_id)
        issues: list[dict] = []
        intent = None
        run_events: list[dict] = []
        dispatch_request_id = None
        bindings = None
        descriptors = None
        cross_error = None

        for attempt in range(3):
            try:
                intents, events = self._load_intents_events()
            except RunBindingBusy:
                issues.append(_reason("store", REASON_STORE_BUSY))
                return self._recover_result(
                    run_id, RUN_STATUS_UNKNOWN, INPUT_STATUS_INDETERMINATE,
                    DISPATCH_STATUS_UNKNOWN, None, None, [], issues,
                )
            except RunIntentCorrupt:
                issues.append(_reason("store", REASON_INTENT_STORE_CORRUPT))
                return self._recover_result(
                    run_id, RUN_STATUS_UNKNOWN, INPUT_STATUS_INDETERMINATE,
                    DISPATCH_STATUS_UNKNOWN, None, None, [], issues,
                )
            try:
                _validate_events_against(events, intents)
            except RunIntentCorrupt:
                if attempt < 2:
                    continue
                issues.append(_reason("store", REASON_INTENT_STORE_CORRUPT))
                return self._recover_result(
                    run_id, RUN_STATUS_UNKNOWN, INPUT_STATUS_INDETERMINATE,
                    DISPATCH_STATUS_UNKNOWN, None, None, [], issues,
                )

            intent = None
            run_events = []
            dispatch_request_id = None
            intent_record = next(
                (item for item in intents if item["run_id"] == run_id), None,
            )
            if intent_record is not None:
                intent = dict(intent_record)
                dispatch_request_id = intent_record["dispatch_request_id"]
                run_events = [
                    dict(item) for item in events if item["run_id"] == run_id
                ]
            terminal = self._find_terminal(run_events, run_id)

            # Load binding and descriptor storage, capturing failure reasons.
            bindings = None
            descriptors = None
            store_corrupt_reasons: list[str] = []
            try:
                bindings = self._load_bindings()
            except RunBindingBusy:
                issues.append(_reason("store", REASON_STORE_BUSY))
                return self._recover_result(
                    run_id, RUN_STATUS_UNKNOWN, INPUT_STATUS_INDETERMINATE,
                    DISPATCH_STATUS_UNKNOWN, dispatch_request_id, intent,
                    run_events, issues,
                )
            except _StoreIssue as failure:
                store_corrupt_reasons.append(failure.reason_code)
            if bindings is not None:
                try:
                    descriptors = self._load_descriptors()
                except RunBindingBusy:
                    issues.append(_reason("store", REASON_STORE_BUSY))
                    return self._recover_result(
                        run_id, RUN_STATUS_UNKNOWN, INPUT_STATUS_INDETERMINATE,
                        DISPATCH_STATUS_UNKNOWN, dispatch_request_id, intent,
                        run_events, issues,
                    )
                except _StoreIssue as failure:
                    store_corrupt_reasons.append(failure.reason_code)

            if store_corrupt_reasons:
                if (
                    attempt < 2
                    and all(code == REASON_BINDING_MISMATCH for code in store_corrupt_reasons)
                ):
                    continue
                for code in store_corrupt_reasons:
                    issues.append(_reason("store", code))
                if terminal is not None:
                    return self._recover_result(
                        run_id, terminal["terminal_status"], INPUT_STATUS_INDETERMINATE,
                        DISPATCH_STATUS_POSSIBLY_SENT, dispatch_request_id, intent,
                        run_events, issues,
                    )
                if intent is not None:
                    return self._recover_result(
                        run_id, RUN_STATUS_UNKNOWN, INPUT_STATUS_INDETERMINATE,
                        DISPATCH_STATUS_POSSIBLY_SENT, dispatch_request_id, intent,
                        run_events, issues,
                    )
                return self._recover_result(
                    run_id, RUN_STATUS_UNKNOWN, INPUT_STATUS_INDETERMINATE,
                    DISPATCH_STATUS_UNKNOWN, None, None, [], issues,
                )

            assert bindings is not None and descriptors is not None
            try:
                _validate_intents_against(intents, bindings, descriptors)
            except RunIntentCorrupt:
                if attempt < 2:
                    continue
                cross_error = True
            break

        assert bindings is not None and descriptors is not None
        input_status, eval_issues = self._input_evaluation(run_id)

        if cross_error:
            issues.append(_reason("store", REASON_BINDING_MISMATCH))
            if terminal is not None:
                return self._recover_result(
                    run_id, terminal["terminal_status"], input_status,
                    DISPATCH_STATUS_POSSIBLY_SENT, dispatch_request_id, intent,
                    run_events, issues,
                )
            if intent is not None:
                return self._recover_result(
                    run_id, RUN_STATUS_UNKNOWN, input_status,
                    DISPATCH_STATUS_POSSIBLY_SENT, dispatch_request_id, intent,
                    run_events, issues,
                )
            return self._recover_result(
                run_id, RUN_STATUS_UNKNOWN, input_status,
                DISPATCH_STATUS_UNKNOWN, None, None, [], issues,
            )

        if terminal is not None:
            issues.extend(self._input_issues(input_status, eval_issues))
            return self._recover_result(
                run_id, terminal["terminal_status"], input_status,
                DISPATCH_STATUS_POSSIBLY_SENT, dispatch_request_id, intent,
                run_events, issues,
            )

        if intent is not None:
            issues.append(_reason("dispatch", REASON_DISPATCH_INTENT_PENDING))
            issues.extend(self._input_issues(input_status, eval_issues))
            return self._recover_result(
                run_id, RUN_STATUS_UNKNOWN, input_status,
                DISPATCH_STATUS_POSSIBLY_SENT, dispatch_request_id, intent,
                run_events, issues,
            )

        # No intent: absence of an intent does not prove the request was not
        # sent (whole-file deletion or chain rewrite is undetectable locally).
        # Report conservative unknown/unknown instead of bound/not_sent.
        binding = next((item for item in bindings if item["run_id"] == run_id), None)
        descriptor = next(
            (item for item in descriptors if item["run_id"] == run_id), None,
        )
        issues.append(_reason("dispatch", REASON_DISPATCH_STATUS_UNVERIFIED))
        issues.extend(self._input_issues(input_status, eval_issues))
        if binding is None:
            issues.append(_reason("binding", REASON_BINDING_NOT_FOUND))
        elif descriptor is None:
            issues.append(_reason("descriptor", REASON_DESCRIPTOR_NOT_FOUND))
        elif not _descriptor_matches_binding(descriptor, binding):
            issues.append(_reason("store", REASON_BINDING_MISMATCH))
        return self._recover_result(
            run_id, RUN_STATUS_UNKNOWN, input_status,
            DISPATCH_STATUS_UNKNOWN, None, None, [], issues,
        )

    def status(self, run_id: str) -> dict:
        """Alias for ``recover``."""
        return self.recover(run_id)

    @staticmethod
    def _recover_result(
        run_id: str,
        run_status: str,
        input_status: str,
        dispatch_status: str,
        dispatch_request_id: str | None,
        intent: dict | None,
        events: list[dict],
        issues: list[dict],
    ) -> dict:
        return {
            "run_id": run_id,
            "run_status": run_status,
            "input_status": input_status,
            "dispatch_status": dispatch_status,
            "dispatch_request_id": dispatch_request_id,
            "intent": intent,
            "events": events,
            "issues": _dedupe_issues(issues),
            "dispatch_authorized": False,
            "execution_proof": False,
        }

    # -------------------------------------------------------------------- writes

    def create_intent(self, run_id: str) -> IntentCreation:
        """Create the unique immutable Dispatch Intent for ``run_id``.

        Requires a valid binding, matching descriptor, active Snapshot
        reference and ``input_status=available``; otherwise raises
        ``RunIntentNotReady`` without creating sidecar files. A successful new
        creation returns a fresh ``IntentHandle``; an idempotent repeat returns
        the existing record with ``handle=None``. A terminal run or conflicting
        intent raises ``RunIntentConflict``. The method never sends a request.
        """
        _validate_run_id(run_id)
        self._precondition_input_available(run_id)
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=True)
            assert sidecar is not None
            sidecar_fd = sidecar[0]
            try:
                return self._create_in_sidecar(sidecar_fd, run_id)
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def _create_in_sidecar(self, sidecar_fd: int, run_id: str) -> IntentCreation:
        fd, created = _open_file_write(sidecar_fd, INTENTS_NAME)
        written = False
        start: int | None = None
        try:
            _flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raw = _read_locked_fd(fd, sidecar_fd, INTENTS_NAME)
            intents = _parse_intent_records(raw, self.scope)
            try:
                bindings, descriptors = self._load_bound_state(intents)
            except _StoreIssue as failure:
                raise RunIntentCorrupt(
                    f"run intent store is corrupt or inconsistent: {failure.reason_code}",
                ) from None
            events = self._read_records(sidecar_fd, EVENTS_NAME, _parse_event_records)
            _validate_events_against(events, intents)

            binding = next(
                (item for item in bindings if item["run_id"] == run_id), None,
            )
            descriptor = next(
                (item for item in descriptors if item["run_id"] == run_id), None,
            )
            if binding is None:
                raise RunIntentNotReady(f"run {run_id!r} has no valid binding")
            if descriptor is None:
                raise RunIntentNotReady(f"run {run_id!r} has no execution descriptor")
            if not _descriptor_matches_binding(descriptor, binding):
                raise RunIntentCorrupt("run descriptor does not match the run binding")
            self._check_reference(binding, run_id)
            self._check_input_available(run_id)

            expected_request_id = derive_dispatch_request_id(self.scope, run_id)
            existing = next(
                (item for item in intents if item["run_id"] == run_id), None,
            )
            if existing is not None:
                if not _intent_matches_components(existing, binding, descriptor):
                    raise RunIntentConflict(
                        f"dispatch intent conflict for run_id {run_id!r}",
                    )
                if existing["dispatch_request_id"] != expected_request_id:
                    raise RunIntentConflict(
                        f"dispatch intent conflict for run_id {run_id!r}",
                    )
                if self._find_terminal(events, run_id) is not None:
                    raise RunIntentConflict(
                        f"run_id {run_id!r} already has a terminal dispatch event",
                    )
                return IntentCreation(record=dict(existing), handle=None, created=False)

            if len(intents) >= MAX_RECORDS:
                raise RunIntentLimit("run dispatch intent record limit exceeded")
            record = {
                "format": INTENT_FORMAT,
                "kind": INTENT_KIND,
                "scope": self.scope,
                "run_id": run_id,
                "binding_record_digest": _line_digest(binding),
                "binding_seq": binding["seq"],
                "descriptor_record_digest": _line_digest(descriptor),
                "descriptor_seq": descriptor["seq"],
                "snapshot": binding["snapshot"],
                "generation": binding["generation"],
                "content_digest": binding["content_digest"],
                "dispatch_request_id": expected_request_id,
                "created_at": datetime.now(UTC).isoformat(),
                "provenance": self.provenance,
                "seq": len(intents) + 1,
                "prev": _chain_prev(raw),
            }
            _validate_intent_record(record)
            line = canonical_json_bytes(record) + b"\n"
            if len(line) > MAX_JSON_BYTES:
                raise RunIntentLimit("run dispatch intent record exceeds the line limit")
            if len(raw) + len(line) > MAX_STATE_BYTES:
                raise RunIntentLimit("run dispatch intent chain exceeds the byte limit")
            start = len(raw)
            if os.write(fd, line) != len(line):
                raise OSError("short append")
            _fsync(fd)
            _fsync(sidecar_fd)
            expected = raw + line
            readback = _read_fd(fd, MAX_STATE_BYTES)
            if readback != expected:
                raise RunIntentCorrupt(
                    "run dispatch intent append readback does not match the written record",
                )
            written = True
            digest = "sha256:" + sha256_bytes(line)
            handle = IntentHandle(self._token, run_id, digest)
            with self._handle_lock:
                self._issued_handles[handle] = (run_id, digest)
            return IntentCreation(record=record, handle=handle, created=True)
        finally:
            try:
                if not written:
                    _rollback(fd, sidecar_fd, created, start)
            finally:
                os.close(fd)

    def _validate_handle(self, handle) -> tuple[str, str]:
        if type(handle) is not IntentHandle:
            raise RunIntentInvalid("mark_send_started requires an IntentHandle")
        if handle._store_token is not self._token:
            raise RunIntentInvalid("IntentHandle belongs to a different store instance")
        if handle._consumed:
            raise RunIntentInvalid("IntentHandle has already been consumed")
        issued = self._issued_handles.get(handle)
        if issued is None:
            raise RunIntentInvalid("IntentHandle was not issued by this store instance")
        if not _valid_run_id(handle._run_id):
            raise RunIntentInvalid("IntentHandle is invalid")
        if (handle._run_id, handle._record_digest) != issued:
            raise RunIntentInvalid(
                "IntentHandle fields do not match the issued handle record",
            )
        return issued

    def mark_send_started(self, handle) -> dict:
        """Append ``send_started`` for the intent bound to ``handle``.

        Only a fresh, unconsumed ``IntentHandle`` created by this store
        instance is accepted. Binding, descriptor, reference and input
        availability are revalidated before appending; any failure rejects
        without writing an event. A terminal event or an existing
        ``send_started`` for the run raises ``RunIntentConflict``. A consumed
        handle raises ``RunIntentInvalid``. The store never sends a request.

        Handle validation and consumption are serialized in-process so that
        concurrent threads using the same store and handle can append at most
        one event; all other callers receive ``RunIntentInvalid``.
        """
        with self._handle_lock:
            run_id, record_digest = self._validate_handle(handle)
            try:
                bindings, descriptors, intents, events = self._load_strict()
            except _StoreIssue as failure:
                raise RunIntentCorrupt(
                    f"run intent store is corrupt or inconsistent: {failure.reason_code}",
                ) from None
            intent = next((item for item in intents if item["run_id"] == run_id), None)
            if intent is None:
                raise RunIntentConflict(
                    f"no dispatch intent exists for run_id {run_id!r}",
                )
            if _line_digest(intent) != record_digest:
                raise RunIntentInvalid("IntentHandle does not match the recorded intent")
            if self._find_terminal(events, run_id) is not None:
                raise RunIntentConflict(f"run_id {run_id!r} already has a terminal event")
            if self._find_send_started(events, run_id) is not None:
                raise RunIntentConflict(f"run_id {run_id!r} already has send_started")
            binding, descriptor = self._precondition_input_available(run_id)
            if not _intent_matches_components(intent, binding, descriptor):
                raise RunIntentCorrupt(
                    "run dispatch intent does not match the current binding and descriptor",
                )

            workspace_fd = self._open_workspace()
            try:
                sidecar = self._open_sidecar(workspace_fd, create=False)
                if sidecar is None:
                    raise RunIntentCorrupt("run intent sidecar is missing")
                sidecar_fd = sidecar[0]
                try:
                    return self._mark_send_started_in_sidecar(
                        sidecar_fd, handle, run_id, record_digest,
                    )
                finally:
                    os.close(sidecar_fd)
            finally:
                os.close(workspace_fd)

    def _mark_send_started_in_sidecar(
        self, sidecar_fd: int, handle: IntentHandle, run_id: str, record_digest: str,
    ) -> dict:
        intent_fd = _open_file_read(sidecar_fd, INTENTS_NAME)
        if intent_fd is None:
            raise RunIntentCorrupt("run dispatch intent file is missing")
        try:
            _flock(intent_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            raw_intents = _read_locked_fd(intent_fd, sidecar_fd, INTENTS_NAME)
            intents = _parse_intent_records(raw_intents, self.scope)
            event_fd, created = _open_file_write(sidecar_fd, EVENTS_NAME)
            written = False
            start: int | None = None
            try:
                _flock(event_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                raw_events = _read_locked_fd(event_fd, sidecar_fd, EVENTS_NAME)
                events = _parse_event_records(raw_events, self.scope)
                try:
                    bindings, descriptors = self._load_bound_state(intents)
                except _StoreIssue as failure:
                    raise RunIntentCorrupt(
                        f"run intent store is corrupt or inconsistent: {failure.reason_code}",
                    ) from None
                _validate_events_against(events, intents)
                intent = next(
                    (item for item in intents if item["run_id"] == run_id), None,
                )
                if intent is None:
                    raise RunIntentConflict(
                        f"no dispatch intent exists for run_id {run_id!r}",
                    )
                if _line_digest(intent) != record_digest:
                    raise RunIntentInvalid(
                        "IntentHandle does not match the recorded intent",
                    )
                if self._find_terminal(events, run_id) is not None:
                    raise RunIntentConflict(
                        f"run_id {run_id!r} already has a terminal event",
                    )
                if self._find_send_started(events, run_id) is not None:
                    raise RunIntentConflict(f"run_id {run_id!r} already has send_started")
                binding = next(
                    (item for item in bindings if item["run_id"] == run_id), None,
                )
                descriptor = next(
                    (item for item in descriptors if item["run_id"] == run_id), None,
                )
                if binding is None:
                    raise RunIntentNotReady(f"run {run_id!r} has no valid binding")
                if descriptor is None:
                    raise RunIntentNotReady(f"run {run_id!r} has no execution descriptor")
                if not _intent_matches_components(intent, binding, descriptor):
                    raise RunIntentCorrupt(
                        "run dispatch intent does not match the current binding "
                        "and descriptor",
                    )
                self._check_reference(binding, run_id)
                self._check_input_available(run_id)
                if len(events) >= MAX_RECORDS:
                    raise RunIntentLimit("run dispatch event record limit exceeded")
                record = {
                    "format": EVENT_FORMAT,
                    "kind": EVENT_KIND,
                    "scope": self.scope,
                    "run_id": run_id,
                    "dispatch_request_id": intent["dispatch_request_id"],
                    "intent_record_digest": _line_digest(intent),
                    "event": EVENT_SEND_STARTED,
                    "terminal_status": None,
                    "created_at": datetime.now(UTC).isoformat(),
                    "provenance": self.provenance,
                    "seq": len(events) + 1,
                    "prev": _chain_prev(raw_events),
                }
                _validate_event_record(record)
                line = canonical_json_bytes(record) + b"\n"
                if len(line) > MAX_JSON_BYTES:
                    raise RunIntentLimit("run dispatch event record exceeds the line limit")
                if len(raw_events) + len(line) > MAX_STATE_BYTES:
                    raise RunIntentLimit("run dispatch event chain exceeds the byte limit")
                start = len(raw_events)
                if os.write(event_fd, line) != len(line):
                    raise OSError("short append")
                _fsync(event_fd)
                _fsync(sidecar_fd)
                expected = raw_events + line
                readback = _read_fd(event_fd, MAX_STATE_BYTES)
                if readback != expected:
                    raise RunIntentCorrupt(
                        "run dispatch event append readback does not match "
                        "the written record",
                    )
                written = True
                handle._consumed = True
                self._issued_handles.pop(handle, None)
                return record
            finally:
                try:
                    if not written:
                        _rollback(event_fd, sidecar_fd, created, start)
                finally:
                    os.close(event_fd)
        finally:
            os.close(intent_fd)

    def record_terminal(self, run_id: str, status: str) -> dict:
        """Append ``terminal_recorded`` for ``run_id`` with ``status``.

        ``status`` is ``completed``, ``failed`` or ``cancelled``. A Dispatch
        Intent must exist; ``completed`` requires a preceding ``send_started``
        while ``failed``/``cancelled`` may precede it. Repeating the same
        terminal status is idempotent and returns the original event; a
        different status raises ``RunIntentConflict``. Input availability and
        current bindings/descriptors are not loaded or rechecked: an already
        observed terminal state is appended even if binding or descriptor
        storage later becomes missing, corrupt or inconsistent.
        """
        _validate_run_id(run_id)
        if status not in TERMINAL_STATUSES:
            raise RunIntentInvalid("terminal status must be completed, failed or cancelled")
        intents, events = self._load_intents_events_validated()
        intent = next((item for item in intents if item["run_id"] == run_id), None)
        if intent is None:
            raise RunIntentConflict(
                f"cannot record a terminal event without a dispatch intent for {run_id!r}",
            )
        terminal = self._find_terminal(events, run_id)
        if terminal is not None:
            if terminal["terminal_status"] == status:
                return dict(terminal)
            raise RunIntentConflict(
                f"run_id {run_id!r} already has terminal status "
                f"{terminal['terminal_status']!r}",
            )
        if status == "completed" and self._find_send_started(events, run_id) is None:
            raise RunIntentConflict(
                "completed terminal status requires a recorded send_started event",
            )

        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=False)
            if sidecar is None:
                raise RunIntentCorrupt("run intent sidecar is missing")
            sidecar_fd = sidecar[0]
            try:
                return self._record_terminal_in_sidecar(sidecar_fd, run_id, status)
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def _record_terminal_in_sidecar(
        self, sidecar_fd: int, run_id: str, status: str,
    ) -> dict:
        intent_fd = _open_file_read(sidecar_fd, INTENTS_NAME)
        if intent_fd is None:
            raise RunIntentCorrupt("run dispatch intent file is missing")
        try:
            _flock(intent_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            raw_intents = _read_locked_fd(intent_fd, sidecar_fd, INTENTS_NAME)
            intents = _parse_intent_records(raw_intents, self.scope)
            event_fd, created = _open_file_write(sidecar_fd, EVENTS_NAME)
            written = False
            start: int | None = None
            try:
                _flock(event_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                raw_events = _read_locked_fd(event_fd, sidecar_fd, EVENTS_NAME)
                events = _parse_event_records(raw_events, self.scope)
                _validate_events_against(events, intents)
                intent = next(
                    (item for item in intents if item["run_id"] == run_id), None,
                )
                if intent is None:
                    raise RunIntentConflict(
                        "cannot record a terminal event without a dispatch intent "
                        f"for {run_id!r}",
                    )
                terminal = self._find_terminal(events, run_id)
                if terminal is not None:
                    if terminal["terminal_status"] == status:
                        return dict(terminal)
                    raise RunIntentConflict(
                        f"run_id {run_id!r} already has terminal status "
                        f"{terminal['terminal_status']!r}",
                    )
                if status == "completed" and self._find_send_started(
                    events, run_id,
                ) is None:
                    raise RunIntentConflict(
                        "completed terminal status requires a recorded send_started event",
                    )
                if len(events) >= MAX_RECORDS:
                    raise RunIntentLimit("run dispatch event record limit exceeded")
                record = {
                    "format": EVENT_FORMAT,
                    "kind": EVENT_KIND,
                    "scope": self.scope,
                    "run_id": run_id,
                    "dispatch_request_id": intent["dispatch_request_id"],
                    "intent_record_digest": _line_digest(intent),
                    "event": EVENT_TERMINAL_RECORDED,
                    "terminal_status": status,
                    "created_at": datetime.now(UTC).isoformat(),
                    "provenance": self.provenance,
                    "seq": len(events) + 1,
                    "prev": _chain_prev(raw_events),
                }
                _validate_event_record(record)
                line = canonical_json_bytes(record) + b"\n"
                if len(line) > MAX_JSON_BYTES:
                    raise RunIntentLimit("run dispatch event record exceeds the line limit")
                if len(raw_events) + len(line) > MAX_STATE_BYTES:
                    raise RunIntentLimit("run dispatch event chain exceeds the byte limit")
                start = len(raw_events)
                if os.write(event_fd, line) != len(line):
                    raise OSError("short append")
                _fsync(event_fd)
                _fsync(sidecar_fd)
                expected = raw_events + line
                readback = _read_fd(event_fd, MAX_STATE_BYTES)
                if readback != expected:
                    raise RunIntentCorrupt(
                        "run dispatch event append readback does not match "
                        "the written record",
                    )
                written = True
                return record
            finally:
                try:
                    if not written:
                        _rollback(event_fd, sidecar_fd, created, start)
                finally:
                    os.close(event_fd)
        finally:
            os.close(intent_fd)


__all__ = [
    "DISPATCH_STATUS_NOT_SENT",
    "DISPATCH_STATUS_POSSIBLY_SENT",
    "DISPATCH_STATUS_UNKNOWN",
    "EVENTS_NAME",
    "EVENT_FORMAT",
    "EVENT_KIND",
    "EVENT_SEND_STARTED",
    "EVENT_TERMINAL_RECORDED",
    "INPUT_STATUS_AVAILABLE",
    "INPUT_STATUS_INDETERMINATE",
    "INPUT_STATUS_UNAVAILABLE",
    "INTENTS_NAME",
    "INTENT_FORMAT",
    "INTENT_KIND",
    "MAX_JSON_BYTES",
    "MAX_RECORDS",
    "MAX_STATE_BYTES",
    "REASON_BINDINGS_CORRUPT",
    "REASON_BINDING_MISMATCH",
    "REASON_BINDING_NOT_FOUND",
    "REASON_DESCRIPTOR_NOT_FOUND",
    "REASON_DESCRIPTORS_CORRUPT",
    "REASON_DISPATCH_INTENT_PENDING",
    "REASON_DISPATCH_NOT_AUTHORIZED",
    "REASON_DISPATCH_STATUS_UNVERIFIED",
    "REASON_INTENT_EXISTS",
    "REASON_INTENT_STORE_CORRUPT",
    "REASON_REFERENCE_NOT_ACTIVE",
    "REASON_STORE_BUSY",
    "REASON_TERMINAL_RECORDED",
    "REQUEST_ID_DOMAIN",
    "REQUEST_ID_PREFIX",
    "RUN_STATUS_BOUND",
    "RUN_STATUS_UNKNOWN",
    "TERMINAL_STATUSES",
    "DispatchIntentStore",
    "IntentCreation",
    "IntentHandle",
    "RunIntentConflict",
    "RunIntentCorrupt",
    "RunIntentError",
    "RunIntentInvalid",
    "RunIntentLimit",
    "RunIntentNotReady",
    "derive_dispatch_request_id",
]
