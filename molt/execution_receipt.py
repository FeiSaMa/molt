"""ADR-0043 D4. Immutable observations, never an execution/replay capability."""

from __future__ import annotations

import fcntl
import math
import os
import re
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from molt import consumption, run_binding, run_descriptor, run_intent, session_run
from molt import session_state as sidecar
from molt.core.hash import canonical_json_bytes, content_hash

RECEIPTS_NAME = "execution-receipts.jsonl"
RECEIPT_FORMAT = "molt.execution-receipt/1"
EVIDENCE_NAME = "execution-evidence.jsonl"
EVIDENCE_FORMAT = "molt.execution-evidence/1"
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
_SENSITIVE = re.compile(
    r"api[._-]?key|token|secret|password|passwd|credential|cookie|private[._-]?key|auth|"
    r"bearer|(?:^|[._-])sk-|AKIA", re.I,
)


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


def _reference(value) -> bool:
    return sidecar._tagged_digest(value) and not _SENSITIVE.search(value)


def _validate_payload(payload):
    if not isinstance(payload, dict) or payload.keys() != PAYLOAD_KEYS:
        raise ReceiptInvalid("invalid receipt fields")
    started, finished = payload["started_at"], payload["finished_at"]
    exit_code = payload["exit_code"]
    refs = payload["evidence_refs"]
    if (
        payload["format"] != RECEIPT_FORMAT
        or not all(_identifier(payload[k]) for k in (
            "run_id", "approval_id", "session_id", "dispatch_request_id"))
        or not sidecar._valid_session_id(payload["session_id"])
        or not consumption._valid_dispatch_request_id(payload["dispatch_request_id"])
        or any(not _reference(payload[k]) for k in _DIGESTS)
        or any(payload[k] is not None and not _reference(payload[k])
               for k in ("adapter_ref", "output_digest"))
        or payload["status"] not in (*run_intent.TERMINAL_STATUSES, "unknown")
        or payload["provenance"] not in ("synthetic", "live")
        or (exit_code is not None and (type(exit_code) is not int or not -127 <= exit_code <= 255))
        or not sidecar._utc(started)
        or (finished is not None and (not sidecar._utc(finished)
            or datetime.fromisoformat(finished) < datetime.fromisoformat(started)))
        or not isinstance(refs, list) or len(refs) > 256
        or not all(_reference(ref) for ref in refs)
        or (payload["status"] == "completed" and (
            exit_code != 0 or finished is None or payload["output_digest"] is None or not refs
        ))
    ):
        raise ReceiptInvalid("invalid receipt values")


def _valid_sandbox(sandbox):
    if not isinstance(sandbox, dict) or sandbox.get("backend") != "bwrap":
        return False
    material = sandbox.copy()
    ref = material.pop("sandbox_receipt_ref", None)
    if not _reference(ref) or ref != "sha256:" + content_hash(material):
        return False
    if material.keys() == {"backend", "reason", "detail"}:
        # A failed probe or lost status has no process output. Never accept free text.
        return (material["reason"] in ("sandbox_unavailable", "unverified_no_model_path")
                and material["detail"] in (
                    "opencode_unverified", "probe_failed", "child_probe_failed",
                    "child_isolation_failed", "isolation_check_failed", "backend_setup_failed",
                    "requires_unprivileged_linux", "backend_missing", "invalid_version",
                    "sandbox_io_failed", "unsafe_directory", "overlapping_directories",
                    "unsafe_workdir", "namespace_ids_unavailable"))
    digests = {"config_digest", "argv_digest", "stdout_digest", "stderr_digest", "output_digest"}
    if material.keys() != digests | {"backend", "version", "started_at", "finished_at",
                                     "exit_code", "timed_out", "timeout_seconds"}:
        return False
    timeout = material["timeout_seconds"]
    streams = {key: material[key] for key in ("stdout_digest", "stderr_digest")}
    return (all(_reference(material[k]) for k in digests)
            and material["output_digest"] == "sha256:" + content_hash(streams)
            and isinstance(material["version"], str)
            and re.fullmatch(r"bubblewrap [0-9]+(?:\.[0-9]+)+", material["version"])
            and sidecar._utc(material["started_at"]) and sidecar._utc(material["finished_at"])
            and datetime.fromisoformat(material["started_at"]) <= datetime.fromisoformat(material["finished_at"])
            and type(material["exit_code"]) is int and -127 <= material["exit_code"] <= 255
            and type(material["timed_out"]) is bool
            and type(timeout) in (int, float) and 0 < timeout <= 60 and math.isfinite(timeout))


def _validate_evidence(payload):
    if (payload.keys() != {"format", "dispatch_request_id", "sandbox_receipt", "observation_digest"}
            or payload["format"] != EVIDENCE_FORMAT
            or not _identifier(payload["dispatch_request_id"])
            or not consumption._valid_dispatch_request_id(payload["dispatch_request_id"])
            or not _reference(payload["observation_digest"])
            or not _valid_sandbox(payload["sandbox_receipt"])):
        raise ReceiptInvalid("invalid evidence")


def _validate_record(record, filename):
    if (type(record.get("seq")) is not int or "prev" not in record
            or not (record["prev"] is None or sidecar._hex_digest(record["prev"]))):
        raise ReceiptCorrupt("invalid receipt envelope")
    try:
        validate = _validate_evidence if filename == EVIDENCE_NAME else _validate_payload
        validate({k: v for k, v in record.items() if k not in ("seq", "prev")})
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
def _ledger(workspace, filename=RECEIPTS_NAME, *, write=False):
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
                fd, _ = sidecar._open_write(directory, filename)
            else:
                fd = sidecar._open_read(directory, filename)
                if fd is None:
                    yield None
                    return
            stack.callback(os.close, fd)
            fcntl.flock(fd, (fcntl.LOCK_EX if write else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            raw = sidecar._read_checked(fd, directory, filename)
            records, index = sidecar._validate_chain(
                raw, lambda row: _validate_record(row, filename), "dispatch_request_id", filename,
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
    return _append(workspace, RECEIPTS_NAME, payload)


def record_evidence(workspace, dispatch_request_id, sandbox_receipt, observation_digest):
    if not isinstance(sandbox_receipt, dict):
        raise ReceiptInvalid("invalid sandbox receipt")
    payload = {"format": EVIDENCE_FORMAT, "dispatch_request_id": dispatch_request_id,
               "sandbox_receipt": sandbox_receipt.copy(), "observation_digest": observation_digest}
    _validate_evidence(payload)
    return _append(workspace, EVIDENCE_NAME, payload)


def _append(workspace, filename, payload):
    with _ledger(workspace, filename, write=True) as ledger:
        fd, directory, raw = ledger.fd, ledger.directory, ledger.raw
        existing = ledger.index.get(payload["dispatch_request_id"])
        if existing:
            if any(payload[key] != existing[key] for key in payload):
                raise ReceiptConflict("dispatch receipt conflict")
            return existing
        record = dict(payload, seq=len(ledger.records) + 1, prev=sidecar._chain_prev(raw))
        _validate_record(record, filename)
        line = canonical_json_bytes(record) + b"\n"
        if (len(ledger.records) >= MAX_RECORDS or len(line) > MAX_JSON_BYTES
                or len(raw) + len(line) > MAX_STATE_BYTES):
            raise ReceiptPersistenceError("receipt ledger limit exceeded")
        try:
            if os.write(fd, line) != len(line):
                raise ReceiptPersistenceError("short receipt append")
            os.fsync(fd)
            os.fsync(directory)
            if sidecar._read_checked(fd, directory, filename) != raw + line:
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


def get_evidence(workspace, dispatch_request_id):
    if not consumption._valid_dispatch_request_id(dispatch_request_id):
        raise ReceiptInvalid("invalid dispatch_request_id")
    with _ledger(workspace, EVIDENCE_NAME) as ledger:
        return None if ledger is None else ledger.index.get(dispatch_request_id)


def _verify_evidence(workspace, receipt):
    try:
        evidence = get_evidence(workspace, receipt["dispatch_request_id"])
    except ReceiptError as exc:
        raise ReceiptInconsistent("sandbox_evidence_invalid") from exc
    if evidence is None:
        raise ReceiptInconsistent("sandbox_evidence_missing")
    # The ledger validator recomputes the reference and both-stream digest.
    sandbox = evidence["sandbox_receipt"]
    if sandbox["sandbox_receipt_ref"] != receipt["sandbox_receipt_ref"]:
        raise ReceiptInconsistent("sandbox_receipt_ref_mismatch")
    if "reason" in sandbox:
        if receipt["exit_code"] is not None or receipt["output_digest"] is not None:
            raise ReceiptInconsistent("sandbox_observation_mismatch")
    elif (any(sandbox[k] != receipt[k] for k in (
            "started_at", "finished_at", "exit_code", "output_digest"))
            or (receipt["status"] == "completed" and sandbox["timed_out"])):
        raise ReceiptInconsistent("sandbox_observation_mismatch")
    return evidence["observation_digest"]


def verify_receipt_consistency(workspace: Path | str, dispatch_request_id: str) -> dict:
    """Read-only current-Run cross-check. Consistency alone proves no execution."""
    receipt = get_receipt(workspace, dispatch_request_id)
    if receipt is None:
        raise ReceiptInconsistent("receipt_missing")
    observation_digest = _verify_evidence(workspace, receipt)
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
    send = recovered["events"][0]
    if (send["event"] != run_intent.EVENT_SEND_STARTED
            or send["provenance"] != intent["provenance"]
            or not (datetime.fromisoformat(send["created_at"])
                    <= datetime.fromisoformat(receipt["started_at"])
                    <= datetime.fromisoformat(receipt["finished_at"])
                    <= datetime.fromisoformat(terminal["created_at"]))):
        raise ReceiptInconsistent("dispatch_time_mismatch")
    required_refs = {session_run.line_digest(consumed), session_run.line_digest(intent)}
    if descriptor["executor"]["identity"] == "molt.opencode-sandbox":
        task_digest = (descriptor["config_ref"] or {}).get("content_digest")
        if not _reference(task_digest):
            raise ReceiptInconsistent("task_digest_missing")
        required_refs.update((task_digest, observation_digest))
    if not required_refs.issubset(receipt["evidence_refs"]):
        raise ReceiptInconsistent("evidence_refs_mismatch")
    return {"consistent": True, "dispatch_request_id": dispatch_request_id,
            "status": receipt["status"], "read_only": True, "auto_execute": False,
            "execution_proof": False}
