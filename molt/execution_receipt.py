"""ADR-0043 D4. Immutable observations, never an execution/replay capability."""

from __future__ import annotations

import fcntl
import os
import re
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from molt import consumption, run_binding, run_descriptor, run_intent, session_run
from molt import session_state as sidecar
from molt.core.hash import canonical_json_bytes

RECEIPTS_NAME = "execution-receipts.jsonl"
RECEIPT_FORMAT = "molt.execution-receipt/1"
MAX_RECORDS = sidecar.MAX_RECORDS
MAX_JSON_BYTES = sidecar.MAX_JSON_BYTES
MAX_STATE_BYTES = sidecar.MAX_STATE_BYTES
_DIGESTS = frozenset({
    "snapshot_id", "content_digest", "binding_record_digest", "descriptor_digest",
    "execution_object_digest", "policy_digest", "request_digest", "executor_ref",
    "sandbox_receipt_ref",
})
PAYLOAD_KEYS = _DIGESTS | {
    "format", "run_id", "session_id", "dispatch_request_id", "approval_id", "adapter_ref",
    "status", "exit_code", "output_digest", "started_at", "finished_at", "evidence_refs",
    "provenance",
}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
_SENSITIVE = re.compile(r"api[._-]?key|token|secret|password|authorization|bearer|^sk-|^AKIA", re.I)


class ReceiptError(ValueError):
    """No complete acceptance on error. Never rerun the execution."""


class ReceiptInvalid(ReceiptError):
    """The supplied observation cannot be recorded."""


class ReceiptConflict(ReceiptError):
    """This dispatch already has a different immutable observation."""


class ReceiptCorrupt(ReceiptError):
    """Unsafe storage or invalid chain."""


class ReceiptPersistenceError(ReceiptError):
    """A durable append could not be confirmed."""


class ReceiptInconsistent(ReceiptError):
    """Missing or contradictory independent evidence."""


def _identifier(value) -> bool:
    return isinstance(value, str) and bool(_ID.fullmatch(value)) and not _SENSITIVE.search(value)


def _validate_payload(payload):
    if not isinstance(payload, dict) or payload.keys() != PAYLOAD_KEYS:
        raise ReceiptInvalid("invalid receipt fields")
    started, finished = payload["started_at"], payload["finished_at"]
    exit_code = payload["exit_code"]
    refs = payload["evidence_refs"]
    if (
        payload["format"] != RECEIPT_FORMAT
        or not _identifier(payload["run_id"]) or not _identifier(payload["approval_id"])
        or not sidecar._valid_session_id(payload["session_id"])
        or not consumption._valid_dispatch_request_id(payload["dispatch_request_id"])
        or any(not sidecar._tagged_digest(payload[k]) for k in _DIGESTS)
        or any(payload[k] is not None and not sidecar._tagged_digest(payload[k])
               for k in ("adapter_ref", "output_digest"))
        or payload["status"] not in (*run_intent.TERMINAL_STATUSES, "unknown")
        or payload["provenance"] not in ("synthetic", "live")
        or (exit_code is not None and (type(exit_code) is not int or not -127 <= exit_code <= 255))
        or not sidecar._utc(started)
        or (finished is not None and (not sidecar._utc(finished)
            or datetime.fromisoformat(finished) < datetime.fromisoformat(started)))
        or not isinstance(refs, list) or len(refs) > 256
        or not all(sidecar._tagged_digest(ref) for ref in refs)
        or (payload["status"] == "completed" and (
            exit_code != 0 or finished is None or payload["output_digest"] is None or not refs
        ))
    ):
        raise ReceiptInvalid("invalid receipt values")


def _validate_record(record):
    if (record.keys() != PAYLOAD_KEYS | {"seq", "prev"} or type(record["seq"]) is not int
            or not (record["prev"] is None or sidecar._hex_digest(record["prev"]))):
        raise ReceiptCorrupt("invalid receipt envelope")
    try:
        _validate_payload({key: record[key] for key in PAYLOAD_KEYS})
    except ReceiptInvalid as exc:
        raise ReceiptCorrupt("invalid receipt payload") from exc
    return record


@dataclass(frozen=True)
class _Ledger:
    fd: int
    directory: int
    raw: bytes
    records: list[dict]
    index: dict[str, dict]
    check_directory: Callable[[], None]


@contextmanager
def _ledger(workspace, *, write=False):
    """Reuse the session sidecar's fd checks, canonical decoder and chain validator."""
    path = Path(workspace)
    if not path.is_absolute() or ".." in path.parts:
        raise ReceiptInvalid("absolute workspace required")
    try:
        with ExitStack() as stack:
            flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
            root = os.open("/", flags)
            stack.callback(os.close, root)
            for component in path.parts[1:]:
                root = os.open(component, flags, dir_fd=root)
                stack.callback(os.close, root)
            if os.fstat(root).st_uid != os.getuid():
                raise ReceiptCorrupt("unsafe workspace")
            name = run_binding.STATE_NAME
            if write:
                try:
                    os.mkdir(name, mode=0o700, dir_fd=root)
                except FileExistsError:
                    pass
                else:
                    os.fsync(root)
            try:
                directory = os.open(name, flags, dir_fd=root)
            except FileNotFoundError:
                if write:
                    raise ReceiptCorrupt("missing run-state") from None
                yield None
                return
            stack.callback(os.close, directory)

            def check_directory():
                sidecar._check_name(root, name, directory)
                if (not sidecar._check_dir(os.fstat(directory))
                        or not os.path.samestat(path.lstat(), os.fstat(root))):
                    raise ReceiptCorrupt("unsafe run-state")

            check_directory()
            if write:
                fd, _ = sidecar._open_write(directory, RECEIPTS_NAME)
            else:
                fd = sidecar._open_read(directory, RECEIPTS_NAME)
                if fd is None:
                    yield None
                    return
            stack.callback(os.close, fd)
            fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            raw = sidecar._read_checked(fd, directory, RECEIPTS_NAME)
            records, index = sidecar._validate_chain(
                raw, _validate_record, "dispatch_request_id", "receipts",
            )
            check_directory()
            yield _Ledger(fd, directory, raw, records, index, check_directory)
    except sidecar.SessionError as exc:
        raise ReceiptCorrupt("unsafe or corrupt receipt ledger") from exc
    except OSError as exc:
        error = ReceiptPersistenceError if write else ReceiptError
        raise error("receipt ledger I/O failed or busy") from exc


def record_receipt(workspace: Path | str, payload: dict) -> dict:
    """Append once. The caller must not re-execute on any persistence failure."""
    _validate_payload(payload)
    payload = dict(payload, evidence_refs=list(payload["evidence_refs"]))
    with _ledger(workspace, write=True) as ledger:
        fd, directory, raw = ledger.fd, ledger.directory, ledger.raw
        existing = ledger.index.get(payload["dispatch_request_id"])
        if existing:
            if any(payload[key] != existing[key] for key in PAYLOAD_KEYS):
                raise ReceiptConflict("dispatch receipt conflict")
            return existing
        record = dict(payload, seq=len(ledger.records) + 1, prev=sidecar._chain_prev(raw))
        _validate_record(record)
        line = canonical_json_bytes(record) + b"\n"
        if (len(ledger.records) >= MAX_RECORDS or len(line) > MAX_JSON_BYTES
                or len(raw) + len(line) > MAX_STATE_BYTES):
            raise ReceiptPersistenceError("receipt ledger limit exceeded")
        try:
            if os.write(fd, line) != len(line):
                raise ReceiptPersistenceError("short receipt append")
            os.fsync(fd)
            os.fsync(directory)
            if sidecar._read_checked(fd, directory, RECEIPTS_NAME) != raw + line:
                raise ReceiptPersistenceError("receipt readback mismatch")
            ledger.check_directory()
        except BaseException:
            sidecar._rollback(fd, directory, True, len(raw))
            raise
        return record


def list_receipts(workspace: Path | str) -> list[dict]:
    with _ledger(workspace) as ledger:
        return [] if ledger is None else ledger.records


def get_receipt(workspace: Path | str, dispatch_request_id: str) -> dict | None:
    if not consumption._valid_dispatch_request_id(dispatch_request_id):
        raise ReceiptInvalid("invalid dispatch_request_id")
    with _ledger(workspace) as ledger:
        return None if ledger is None else ledger.index.get(dispatch_request_id)


def verify_receipt_consistency(workspace: Path | str, dispatch_request_id: str) -> dict:
    """Read-only current-Run cross-check. Consistency alone proves no execution."""
    receipt = get_receipt(workspace, dispatch_request_id)
    if receipt is None:
        raise ReceiptInconsistent("receipt_missing")
    run_id = receipt["run_id"]
    # Recovery validates all four Run chains, session materials, consumption anchor,
    # approval v2, recomputed execution object and send_started -> terminal order.
    recovered = consumption.recover_authorization(workspace, run_id)
    if recovered["status"] != consumption.RECOVER_TERMINAL:
        raise ReceiptInconsistent("authorization_or_terminal_unverified")
    intent, consumed = recovered["intent"], recovered["consumption"]
    terminal = recovered["events"][-1]
    scope = recovered["scope"]
    try:
        link = session_run.SessionRunBindingStore(workspace, scope).get(run_id)
        descriptor = run_descriptor.ExecutionDescriptorStore(workspace, scope=scope).get(run_id)
    except (run_binding.RunBindingError, session_run.SessionRunError, OSError) as exc:
        raise ReceiptInconsistent("binding_unverified") from exc
    if (link is None or descriptor is None
            or session_run.line_digest(link) != recovered["session_binding_record_digest"]
            or session_run.line_digest(descriptor) != intent["descriptor_record_digest"]):
        raise ReceiptInconsistent("binding_changed")
    if (consumed["format"] != consumption.CONSUMPTION_FORMAT
            or any(item["dispatch_request_id"] != dispatch_request_id
                   for item in (recovered, consumed, intent, terminal))
            or terminal["event"] != run_intent.EVENT_TERMINAL_RECORDED
            or terminal["intent_record_digest"] != session_run.line_digest(intent)
            or terminal["provenance"] != intent["provenance"]):
        raise ReceiptInconsistent("dispatch_mismatch")
    expected = {
        **{k: consumed[k] for k in ("approval_id", "binding_record_digest",
                                    "execution_object_digest", "policy_digest", "request_digest")},
        "session_id": link["session_id"], "snapshot_id": intent["snapshot"],
        "descriptor_digest": intent["descriptor_record_digest"],
        "content_digest": intent["content_digest"], "provenance": intent["provenance"],
        "executor_ref": (descriptor["executor"] or {}).get("artifact_digest"),
        "adapter_ref": (descriptor["adapter"] or {}).get("artifact_digest"),
        "status": terminal["terminal_status"],
    }
    for key, value in expected.items():
        if value is None or receipt[key] != value:
            raise ReceiptInconsistent(f"{key}_mismatch")
    if any(receipt[key] is None for key in ("finished_at", "output_digest", "exit_code")):
        raise ReceiptInconsistent("incomplete_observation")
    required_refs = {session_run.line_digest(consumed), session_run.line_digest(intent)}
    if not required_refs.issubset(receipt["evidence_refs"]):
        raise ReceiptInconsistent("evidence_refs_mismatch")
    return {"consistent": True, "dispatch_request_id": dispatch_request_id,
            "status": receipt["status"], "read_only": True, "auto_execute": False,
            "execution_proof": False}
