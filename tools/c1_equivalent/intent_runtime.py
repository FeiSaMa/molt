"""Offline S7 intent dispatch/restart state machine for C1-IA/1.

Pure standard library only. This module never imports ``molt`` or a network
module and never starts a subprocess or real transport. It models the
write-before-action intent lifecycle with a durable, exclusively created
record under a caller-supplied ``state_dir``:

``intent`` -> ``dispatching`` -> ``sent`` -> ``resolved``
                              -> ``sent_unknown`` (ACK not delivered)
                 ``sent`` -> ``execution_unknown`` (result not delivered)

Every transition is persisted with fsync before the next action. Any crash
or exception window fails closed: no automatic resend, no new intent id and
no claim release. Transport witness secrets are never returned to callers.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

INTENT_SCHEMA_VERSION = 1
DISPATCH_STATES = (
    "intent",
    "dispatching",
    "sent",
    "sent_unknown",
    "execution_unknown",
    "resolved",
)
HARNESSES = ("opencode", "codex")
IDENTITY_REASONS = {
    "opencode": "no_verified_original_request_identity",
    "codex": "original_request_identity_unverified",
}
FORBIDDEN_IDENTITY_DOMAINS = frozenset(
    (
        "session",
        "session_id",
        "thread",
        "thread_id",
        "turn",
        "turn_id",
        "rpc",
        "rpc_id",
        "tool",
        "tool_id",
        "kernel",
        "kernel_id",
        "molt_kernel_request_id",
    )
)
INTENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
RECORD_KEYS = frozenset(
    (
        "v",
        "intent_id",
        "caller",
        "record",
        "harness",
        "params_ref",
        "state",
        "unknown_stage",
        "dispatch_count",
        "write_count",
        "cancel_count",
        "result",
        "harness_request_id",
        "identity_reason",
    )
)


class IntentError(Exception):
    """Base intent failure."""

    code = "intent_error"


class IntentInvalid(IntentError):
    """Malformed intent or illegal transition."""

    code = "intent_invalid"


class IntentExists(IntentError):
    """Intent is already occupied; blind re-dispatch is refused."""

    code = "intent_exists"


class IntentMismatch(IntentError):
    """Caller or original record does not match the stored claim."""

    code = "intent_mismatch"


class IntentCorrupt(IntentError):
    """Unreadable/malformed/symlinked claim; fail closed."""

    code = "intent_corrupt"


class IntentNotFound(IntentError):
    """No stored claim for this intent."""

    code = "intent_not_found"


class IntentBusy(IntentError):
    """Exclusive transition lock is currently held; fail closed."""

    code = "intent_busy"


@dataclass(frozen=True)
class Intent:
    """Caller intent; original params reference is retained across restart."""

    intent_id: str
    caller: str
    record: object
    harness: str = "opencode"
    params_ref: str = ""
    harness_request_id: str | None = None
    identity_ids: Mapping[str, str] = field(default_factory=dict)
    original_request_identity_unverified: bool = True


@dataclass(frozen=True)
class IntentRecord:
    intent_id: str
    caller: str
    record: str
    harness: str
    params_ref: str
    state: str
    unknown_stage: str | None = None
    dispatch_count: int = 0
    write_count: int = 0
    cancel_count: int = 0
    result: str | None = None
    harness_request_id: str | None = None
    identity_reason: str = "no_verified_original_request_identity"

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": INTENT_SCHEMA_VERSION,
            "intent_id": self.intent_id,
            "caller": self.caller,
            "record": self.record,
            "harness": self.harness,
            "params_ref": self.params_ref,
            "state": self.state,
            "unknown_stage": self.unknown_stage,
            "dispatch_count": self.dispatch_count,
            "write_count": self.write_count,
            "cancel_count": self.cancel_count,
            "result": self.result,
            "harness_request_id": self.harness_request_id,
            "identity_reason": self.identity_reason,
        }


@dataclass(frozen=True)
class DispatchOutcome:
    intent_id: str
    state: str
    operation_status: str
    unknown_stage: str | None
    dispatched: bool
    dispatch_count: int
    redispatch_count: int
    write_count: int
    cancel_count: int
    result: str | None
    params_ref: str
    harness_request_id: str | None
    identity_reason: str
    harness: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "state": self.state,
            "operation_status": self.operation_status,
            "unknown_stage": self.unknown_stage,
            "dispatched": self.dispatched,
            "dispatch_count": self.dispatch_count,
            "redispatch_count": self.redispatch_count,
            "write_count": self.write_count,
            "cancel_count": self.cancel_count,
            "result": self.result,
            "params_ref": self.params_ref,
            "harness_request_id": self.harness_request_id,
            "identity_reason": self.identity_reason,
            "harness": self.harness,
        }


@dataclass(frozen=True)
class StopReceipt:
    intent_id: str
    persisted_state: str
    claim_state: str
    operation_status: str
    restarted: bool
    still_occupied: bool
    dispatch_allowed: bool
    redispatch_count: int
    write_count: int
    cancel_count: int
    retry_blocked_reason: str
    original_params_ref: str
    params_ref: str
    harness: str
    harness_request_id: str | None
    identity_reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "persisted_state": self.persisted_state,
            "claim_state": self.claim_state,
            "operation_status": self.operation_status,
            "restarted": self.restarted,
            "still_occupied": self.still_occupied,
            "dispatch_allowed": self.dispatch_allowed,
            "redispatch_count": self.redispatch_count,
            "write_count": self.write_count,
            "cancel_count": self.cancel_count,
            "restart_persisted_state": (
                "occupied:resolved"
                if self.persisted_state == "resolved"
                else "occupied"
            ),
            "retry_blocked_reason": self.retry_blocked_reason,
            "original_params_ref": self.original_params_ref,
            "params_ref": self.params_ref,
            "harness": self.harness,
            "harness_request_id": self.harness_request_id,
            "identity_reason": self.identity_reason,
        }


def _validate_intent_id(intent_id: object) -> str:
    if not isinstance(intent_id, str) or INTENT_ID_RE.fullmatch(intent_id) is None:
        raise IntentInvalid(f"invalid intent id: {intent_id!r}")
    return intent_id


def _validate_caller(caller: object) -> str:
    if not isinstance(caller, str) or not caller.strip():
        raise IntentInvalid("caller must be a non-empty string")
    return caller


def _canonical_record(record: object) -> str:
    if isinstance(record, str):
        if not record:
            raise IntentInvalid("record must be non-empty")
        return record
    if isinstance(record, Mapping):
        try:
            return "json:" + json.dumps(
                record, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            )
        except (TypeError, ValueError) as exc:
            raise IntentInvalid("record is not JSON serializable") from exc
    raise IntentInvalid("record must be a non-empty string or mapping")


def identity_status(
    harness: str,
    harness_request_id: str | None = None,
    *,
    identity_ids: Mapping[str, str] | None = None,
    original_request_identity_unverified: bool = True,
) -> tuple[str | None, str]:
    """Return (harness_request_id, reason); unverified IDs are refused."""

    if harness not in HARNESSES:
        raise IntentInvalid(f"unsupported harness: {harness!r}")
    ids = identity_ids or {}
    if not isinstance(ids, Mapping):
        raise IntentInvalid("identity_ids must be a mapping")
    for domain, value in ids.items():
        if not isinstance(domain, str) or not domain.strip():
            raise IntentInvalid("identity domain must be a non-empty string")
        if not isinstance(value, str) or not value:
            raise IntentInvalid(f"identity {domain!r} must be a non-empty string")
    if harness_request_id is not None:
        if not isinstance(harness_request_id, str) or not harness_request_id.strip():
            raise IntentInvalid("harness_request_id must be a non-empty string")
        if harness_request_id in ids.values():
            raise IntentInvalid(
                "identity_substitution_forbidden: domain id cannot replace original request id"
            )
        # No harness capability is verified offline; constructing/accepting an
        # alleged original id without measured support would fabricate proof.
        raise IntentInvalid("unverified_harness_request_id")
    if harness == "opencode":
        return None, IDENTITY_REASONS["opencode"]
    if original_request_identity_unverified:
        return None, IDENTITY_REASONS["codex"]
    return None, IDENTITY_REASONS["opencode"]


def _validate_intent(intent: object) -> tuple[Intent, str, str, str, str | None, str]:
    if not isinstance(intent, Intent):
        raise IntentInvalid("Intent required")
    intent_id = _validate_intent_id(intent.intent_id)
    caller = _validate_caller(intent.caller)
    record = _canonical_record(intent.record)
    if not isinstance(intent.params_ref, str) or not intent.params_ref.strip():
        raise IntentInvalid("params_ref must be a non-empty string")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in intent.params_ref):
        raise IntentInvalid("params_ref contains control characters")
    if intent.harness not in HARNESSES:
        raise IntentInvalid(f"unsupported harness: {intent.harness!r}")
    for domain, value in intent.identity_ids.items():
        if domain not in FORBIDDEN_IDENTITY_DOMAINS and not isinstance(domain, str):
            raise IntentInvalid("invalid identity domain")
        if not isinstance(domain, str) or not domain.strip():
            raise IntentInvalid("identity domain must be a non-empty string")
        if not isinstance(value, str) or not value:
            raise IntentInvalid(f"identity {domain!r} must be a non-empty string")
    rid, reason = identity_status(
        intent.harness,
        intent.harness_request_id,
        identity_ids=intent.identity_ids,
        original_request_identity_unverified=intent.original_request_identity_unverified,
    )
    return intent, intent_id, caller, record, rid, reason


def _encode(record: IntentRecord) -> bytes:
    return (
        json.dumps(
            record.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        + "\n"
    ).encode("utf-8")


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        raise IntentCorrupt(f"cannot open dir: {type(exc).__name__}") from exc
    try:
        os.fsync(fd)
    except OSError as exc:
        raise IntentCorrupt(f"dir fsync failed: {type(exc).__name__}") from exc
    finally:
        os.close(fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


def _is_int(value: object) -> bool:
    return type(value) is int


class IntentStore:
    """Exclusive durable per-intent records rooted at state_dir/intents."""

    def __init__(self, state_dir: Path) -> None:
        self._state_dir = Path(state_dir)
        self._intents_dir = self._state_dir / "intents"

    @property
    def state_dir(self) -> Path:
        return self._state_dir

    @property
    def intents_dir(self) -> Path:
        return self._intents_dir

    def _ensure_dir(self) -> None:
        for path, label in ((self._state_dir, "state_dir"), (self._intents_dir, "intents_dir")):
            try:
                info = os.lstat(path)
            except FileNotFoundError:
                try:
                    path.mkdir(mode=0o700, parents=True, exist_ok=False)
                    info = os.lstat(path)
                except FileExistsError:
                    info = os.lstat(path)
                except OSError as exc:
                    raise IntentCorrupt(f"cannot create {label}: {type(exc).__name__}") from exc
            except OSError as exc:
                raise IntentCorrupt(f"cannot stat {label}: {type(exc).__name__}") from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                raise IntentCorrupt(f"{label} must be a real directory")

    def _path(self, intent_id: str) -> Path:
        _validate_intent_id(intent_id)
        return self._intents_dir / f"{intent_id}.json"

    def _lock_path(self, intent_id: str) -> Path:
        return self._intents_dir / f".{intent_id}.lock"

    def _acquire_lock(self, intent_id: str) -> Path:
        path = self._lock_path(intent_id)
        try:
            fd = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
        except FileExistsError as exc:
            raise IntentBusy(f"intent {intent_id} transition lock held") from exc
        except OSError as exc:
            raise IntentCorrupt(f"cannot lock intent {intent_id}: {type(exc).__name__}") from exc
        try:
            _write_all(fd, f"{os.getpid()}\n".encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        return path

    def _release_lock(self, path: Path) -> None:
        try:
            os.unlink(path)
        except OSError:
            pass

    def _read(self, intent_id: str) -> IntentRecord:
        path = self._path(intent_id)
        try:
            info = os.lstat(path)
        except FileNotFoundError as exc:
            raise IntentNotFound(intent_id) from exc
        except OSError as exc:
            raise IntentCorrupt(f"cannot stat intent {intent_id}") from exc
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise IntentCorrupt(f"intent {intent_id} is not a regular file")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise IntentCorrupt(f"cannot read intent {intent_id}") from exc
        return self._decode(intent_id, raw)

    def _decode(self, intent_id: str, raw: bytes) -> IntentRecord:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise IntentCorrupt(f"intent {intent_id} is not valid JSON") from exc
        if not isinstance(data, dict) or set(data) != RECORD_KEYS:
            raise IntentCorrupt(f"intent {intent_id} has invalid fields")
        if data["v"] != INTENT_SCHEMA_VERSION or data["intent_id"] != intent_id:
            raise IntentCorrupt(f"intent {intent_id} header mismatch")
        caller = data["caller"]
        record = data["record"]
        harness = data["harness"]
        params_ref = data["params_ref"]
        state = data["state"]
        stage = data["unknown_stage"]
        result = data["result"]
        rid = data["harness_request_id"]
        reason = data["identity_reason"]
        if not isinstance(caller, str) or not caller.strip():
            raise IntentCorrupt(f"intent {intent_id} caller invalid")
        if not isinstance(record, str) or not record:
            raise IntentCorrupt(f"intent {intent_id} record invalid")
        if harness not in HARNESSES or not isinstance(params_ref, str) or not params_ref:
            raise IntentCorrupt(f"intent {intent_id} intent metadata invalid")
        if state not in DISPATCH_STATES:
            raise IntentCorrupt(f"intent {intent_id} state invalid")
        if stage is not None and (not isinstance(stage, str) or not stage):
            raise IntentCorrupt(f"intent {intent_id} unknown_stage invalid")
        if result is not None and (not isinstance(result, str) or not result):
            raise IntentCorrupt(f"intent {intent_id} result invalid")
        if rid is not None and (not isinstance(rid, str) or not rid):
            raise IntentCorrupt(f"intent {intent_id} harness_request_id invalid")
        if not isinstance(reason, str) or not reason:
            raise IntentCorrupt(f"intent {intent_id} identity_reason invalid")
        counts = []
        for key in ("dispatch_count", "write_count", "cancel_count"):
            value = data[key]
            if not _is_int(value) or value < 0:
                raise IntentCorrupt(f"intent {intent_id} counter invalid")
            counts.append(value)
        if counts[1] != 0 or counts[2] != 0:
            raise IntentCorrupt(f"intent {intent_id} write/cancel counter nonzero")
        if state == "resolved" and result is None:
            raise IntentCorrupt(f"intent {intent_id} resolved without result")
        if state != "resolved" and result is not None:
            raise IntentCorrupt(f"intent {intent_id} result before resolve")
        if state in ("dispatching", "sent") and stage is not None:
            raise IntentCorrupt(f"intent {intent_id} unknown_stage on active state")
        if state in ("intent",) and counts[0] != 0:
            raise IntentCorrupt(f"intent {intent_id} dispatched before dispatching")
        if state not in ("intent",) and counts[0] != 1:
            raise IntentCorrupt(f"intent {intent_id} dispatch count invalid")
        return IntentRecord(
            intent_id=intent_id,
            caller=caller,
            record=record,
            harness=harness,
            params_ref=params_ref,
            state=state,
            unknown_stage=stage,
            dispatch_count=counts[0],
            write_count=counts[1],
            cancel_count=counts[2],
            result=result,
            harness_request_id=rid,
            identity_reason=reason,
        )

    def _check_identity(self, claim: IntentRecord, caller: str, record: str) -> None:
        if claim.caller != caller or claim.record != record:
            raise IntentMismatch(
                f"intent {claim.intent_id} belongs to a different caller or record"
            )

    def _replace(self, record: IntentRecord) -> None:
        path = self._path(record.intent_id)
        data = _encode(record)
        tmp = self._intents_dir / (
            f".{record.intent_id}.{os.getpid()}.{os.urandom(8).hex()}.tmp"
        )
        fd = os.open(
            tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        try:
            _write_all(fd, data)
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        os.close(fd)
        try:
            os.replace(tmp, path)
            _fsync_dir(self._intents_dir)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def acquire(self, intent: Intent) -> IntentRecord:
        """Persist the exclusive intent record before any action is taken."""

        parsed, intent_id, caller, record, rid, reason = _validate_intent(intent)
        self._ensure_dir()
        lock = self._acquire_lock(intent_id)
        try:
            path = self._path(intent_id)
            claim = IntentRecord(
                intent_id=intent_id,
                caller=caller,
                record=record,
                harness=parsed.harness,
                params_ref=parsed.params_ref,
                state="intent",
                harness_request_id=rid,
                identity_reason=reason,
            )
            try:
                fd = os.open(
                    path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                )
            except FileExistsError as exc:
                try:
                    existing = self._read(intent_id)
                except IntentCorrupt:
                    raise IntentCorrupt(
                        f"existing intent {intent_id} is corrupt; refusing"
                    ) from exc
                if existing.caller != caller or existing.record != record:
                    raise IntentMismatch(
                        f"intent {intent_id} exists for another caller or record"
                    ) from exc
                raise IntentExists(
                    f"intent {intent_id} already exists in state {existing.state}"
                ) from exc
            try:
                _write_all(fd, _encode(claim))
                os.fsync(fd)
            except BaseException:
                os.close(fd)
                try:
                    os.unlink(path)
                except OSError:
                    pass
                raise
            os.close(fd)
            _fsync_dir(self._intents_dir)
            return claim
        finally:
            self._release_lock(lock)

    def _transition(
        self,
        intent_id: str,
        caller: str,
        record: object,
        allowed_from: tuple[str, ...],
        new_state: str,
        *,
        unknown_stage: str | None = None,
        result: str | None = None,
        increment_dispatch: bool = False,
    ) -> IntentRecord:
        _validate_intent_id(intent_id)
        caller = _validate_caller(caller)
        record_key = _canonical_record(record)
        self._ensure_dir()
        lock = self._acquire_lock(intent_id)
        try:
            current = self._read(intent_id)
            self._check_identity(current, caller, record_key)
            if current.state not in allowed_from:
                raise IntentInvalid(
                    f"intent {intent_id} state {current.state} cannot become {new_state}"
                )
            dispatch_count = current.dispatch_count + (1 if increment_dispatch else 0)
            if dispatch_count > 1:
                raise IntentInvalid(f"intent {intent_id} redispatch refused")
            if new_state == "resolved":
                if not isinstance(result, str) or not result:
                    raise IntentInvalid("resolved requires a non-empty result")
            elif result is not None:
                raise IntentInvalid("result is only valid on resolve")
            if new_state in ("sent_unknown", "execution_unknown"):
                if not isinstance(unknown_stage, str) or not unknown_stage:
                    raise IntentInvalid(f"{new_state} requires unknown_stage")
            elif unknown_stage is not None:
                raise IntentInvalid("unknown_stage only valid on unknown states")
            updated = IntentRecord(
                intent_id=current.intent_id,
                caller=current.caller,
                record=current.record,
                harness=current.harness,
                params_ref=current.params_ref,
                state=new_state,
                unknown_stage=unknown_stage,
                dispatch_count=dispatch_count,
                write_count=current.write_count,
                cancel_count=current.cancel_count,
                result=result,
                harness_request_id=current.harness_request_id,
                identity_reason=current.identity_reason,
            )
            self._replace(updated)
            return updated
        finally:
            self._release_lock(lock)

    def mark_dispatching(self, intent_id: str, caller: str, record: object) -> IntentRecord:
        """Persist the send boundary before any byte can leave."""

        return self._transition(
            intent_id,
            caller,
            record,
            ("intent",),
            "dispatching",
            increment_dispatch=True,
        )

    def record_sent(self, intent_id: str, caller: str, record: object) -> IntentRecord:
        """Record a genuine ACK receipt (dispatching -> sent only)."""

        return self._transition(intent_id, caller, record, ("dispatching",), "sent")

    def mark_sent_unknown(
        self, intent_id: str, caller: str, record: object, *, stage: str = "ack"
    ) -> IntentRecord:
        """Mark dispatching as unknown when ACK was not delivered."""

        return self._transition(
            intent_id,
            caller,
            record,
            ("dispatching",),
            "sent_unknown",
            unknown_stage=stage,
        )

    def mark_execution_unknown(
        self, intent_id: str, caller: str, record: object, *, stage: str = "result"
    ) -> IntentRecord:
        """Mark an ACKed dispatch whose result was not delivered."""

        return self._transition(
            intent_id,
            caller,
            record,
            ("sent",),
            "execution_unknown",
            unknown_stage=stage,
        )

    def resolve(
        self,
        intent_id: str,
        caller: str,
        record: object,
        outcome: str,
    ) -> IntentRecord:
        """Resolve only after a fully delivered successful result."""

        return self._transition(
            intent_id, caller, record, ("sent",), "resolved", result=outcome
        )

    def get(self, intent_id: str) -> IntentRecord:
        self._ensure_dir()
        return self._read(intent_id)

    def dispatch_allowed(self, intent_id: str) -> bool:
        _validate_intent_id(intent_id)
        self._ensure_dir()
        try:
            os.lstat(self._path(intent_id))
        except FileNotFoundError:
            return False if self._lock_path(intent_id).exists() else True
        except OSError:
            return False
        return False

    def retry_blocked_reason(self, intent_id: str) -> str:
        _validate_intent_id(intent_id)
        self._ensure_dir()
        try:
            claim = self._read(intent_id)
        except IntentNotFound:
            return "fresh" if not os.path.lexists(self._lock_path(intent_id)) else "corrupt"
        except IntentError:
            return "corrupt"
        return f"occupied:{claim.state}"


def _operation_status(state: str) -> str:
    return "completed" if state == "resolved" else "unknown"


def _outcome_from(record: IntentRecord, *, dispatched: bool) -> DispatchOutcome:
    return DispatchOutcome(
        intent_id=record.intent_id,
        state=record.state,
        operation_status=_operation_status(record.state),
        unknown_stage=record.unknown_stage,
        dispatched=dispatched,
        dispatch_count=record.dispatch_count,
        redispatch_count=0,
        write_count=record.write_count,
        cancel_count=record.cancel_count,
        result=record.result,
        params_ref=record.params_ref,
        harness_request_id=record.harness_request_id,
        identity_reason=record.identity_reason,
        harness=record.harness,
    )


def _field(observation: object, name: str) -> object:
    if isinstance(observation, Mapping):
        return observation.get(name)
    return getattr(observation, name, None)


def dispatch_once(intent: Intent, transport: object, store: IntentStore) -> DispatchOutcome:
    """Dispatch an intent at most once, failing closed on every crash window.

    Order: persist ``intent`` -> persist ``dispatching`` -> call transport.
    The transport observation may carry a witness secret; it is never stored
    or returned to the caller.
    """

    if not isinstance(store, IntentStore):
        raise IntentInvalid("IntentStore required")
    parsed, intent_id, caller, record, _rid, _reason = _validate_intent(intent)
    try:
        store.acquire(parsed)
    except IntentExists as exc:
        raise IntentExists(f"{exc}; redispatch refused") from exc
    store.mark_dispatching(intent_id, caller, record)
    try:
        send = getattr(transport, "send", transport)
        if not callable(send):
            raise IntentInvalid("transport must be callable or provide send()")
        observation = send(parsed)
    except BaseException:
        # Unknown whether bytes left after the persisted send boundary. Never
        # resend, never switch request id; record unknown and fail closed.
        updated = store.mark_sent_unknown(
            intent_id, caller, record, stage="dispatch_exception"
        )
        return _outcome_from(updated, dispatched=True)
    if observation is None:
        updated = store.mark_sent_unknown(
            intent_id, caller, record, stage="missing_observation"
        )
        return _outcome_from(updated, dispatched=True)
    upstream_accepted = _field(observation, "upstream_accepted")
    ack_delivered = _field(observation, "ack_delivered")
    result_delivered = _field(observation, "result_delivered")
    for name, value in (
        ("upstream_accepted", upstream_accepted),
        ("ack_delivered", ack_delivered),
        ("result_delivered", result_delivered),
    ):
        if not isinstance(value, bool):
            updated = store.mark_sent_unknown(
                intent_id, caller, record, stage=f"malformed_{name}"
            )
            return _outcome_from(updated, dispatched=True)
    if not upstream_accepted:
        updated = store.mark_sent_unknown(
            intent_id, caller, record, stage="upstream_not_accepted"
        )
        return _outcome_from(updated, dispatched=True)
    if not ack_delivered:
        updated = store.mark_sent_unknown(intent_id, caller, record, stage="ack")
        return _outcome_from(updated, dispatched=True)
    store.record_sent(intent_id, caller, record)
    if not result_delivered:
        updated = store.mark_execution_unknown(
            intent_id, caller, record, stage="result"
        )
        return _outcome_from(updated, dispatched=True)
    result = _field(observation, "result")
    if not isinstance(result, str) or not result:
        updated = store.mark_execution_unknown(
            intent_id, caller, record, stage="missing_result"
        )
        return _outcome_from(updated, dispatched=True)
    updated = store.resolve(intent_id, caller, record, result)
    return _outcome_from(updated, dispatched=True)


def restart(intent: Intent, store: IntentStore) -> StopReceipt:
    """Read persisted state after restart; never redispatch, write or cancel."""

    if not isinstance(store, IntentStore):
        raise IntentInvalid("IntentStore required")
    _parsed, intent_id, caller, record, _rid, _reason = _validate_intent(intent)
    claim = store.get(intent_id)
    if claim.caller != caller or claim.record != record:
        raise IntentMismatch(
            f"intent {intent_id} belongs to a different caller or record"
        )
    persisted = claim.state
    return StopReceipt(
        intent_id=claim.intent_id,
        persisted_state=persisted,
        claim_state=persisted,
        operation_status=_operation_status(persisted),
        restarted=True,
        still_occupied=True,
        dispatch_allowed=False,
        redispatch_count=0,
        write_count=claim.write_count,
        cancel_count=claim.cancel_count,
        retry_blocked_reason=f"occupied:{persisted}",
        original_params_ref=claim.params_ref,
        params_ref=claim.params_ref,
        harness=claim.harness,
        harness_request_id=claim.harness_request_id,
        identity_reason=claim.identity_reason,
    )
