"""Read-only S3a/S3b Runtime Authorization Gate (offline, no execution).

This module implements the M5-S3a slice of ADR-0041 and ADR-0042 checks with the standard library
and the existing read-only M5 sidecar APIs only. It evaluates one explicit
execution request against the Session/Checkpoint sidecar, Run Binding,
Snapshot reference view, Execution Descriptor, current permission rules, the
durable Approval store and the read-only approval consumption ledger.

The gate is strictly offline and read-only:

- it never creates a directory or file, never appends, never flips an approval
  record and never writes a consumption record;
- it never imports the kernel client, versioning layer, project CLI, adapters
  or subprocess/socket/network modules;
- missing or corrupt state always becomes a denied result with a reason code;
- only request/argument programming errors raise ``GateInvalid``;
- passing the gate means only "ready to enter S3b", never execution
  authorization, dispatch authorization or consumed approval.

``now`` must be supplied explicitly by the trusted control entry point. The
request mapping is never allowed to carry its own time field.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path

from molt import (
    consumption,
    permissions,
    run_binding,
    run_descriptor,
    run_intent,
    run_reference,
    session_run,
    session_state,
)
from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes

CONSUMPTION_FORMAT = consumption.CONSUMPTION_FORMAT
CONSUMPTIONS_NAME = consumption.CONSUMPTIONS_NAME

MAX_TEXT = permissions.MAX_TEXT
MAX_RESOURCES = permissions.MAX_RESOURCES
MAX_RECORDS = permissions.MAX_RECORDS
MAX_STATE_BYTES = permissions.MAX_STATE_BYTES
MAX_JSON_BYTES = permissions.MAX_JSON_BYTES

REQUEST_REQUIRED = frozenset({
    "subject_id",
    "session_id",
    "checkpoint_id",
    "run_id",
    "action",
    "resources",
    "approval_id",
    "rules",
})
# ``snapshot_material`` is semantically required, but is validated in the
# run_binding check so missing/partial/invalid material yields binding_*
# reason codes instead of a generic request-invalid code.
REQUEST_OPTIONAL = frozenset({"run_ref", "snapshot_material", "policy_digest"})
MATERIAL_KEYS = frozenset({"snapshot", "content_digest", "snapshot_committed"})

CONSUMPTION_KEYS = consumption.CONSUMPTION_KEYS

REASON_GATE_PASSED = "gate_passed_ready_for_s3b"

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_HEX64 = re.compile(r"[0-9a-f]{64}")
_MISSING = object()


class AuthorizationGateError(ValueError):
    """Base class for authorization gate argument/programming errors."""


class GateInvalid(AuthorizationGateError):
    """Invalid trusted argument (workspace, now) supplied by the caller."""


class _StateFailure(Exception):
    """Internal carrier turning an unreadable/unsafe state into a reason code."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


class _RequestInvalid(ValueError):
    """Internal carrier for an invalid request mapping."""


def _safe_text(value, limit: int = MAX_TEXT) -> bool:
    if (
        not isinstance(value, str)
        or not value.strip()
        or not (1 <= len(value) <= limit)
    ):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _require_text(value, label: str) -> str:
    if not _safe_text(value):
        raise _RequestInvalid(f"{label} must be non-empty text without control characters")
    return value


def _valid_run_id(value) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= run_binding.MAX_RUN_ID):
        return False
    if value != value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _tagged_digest(value) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("sha256:")
        and is_sha256_hex(value[7:])
    )


def _line_digest(record: dict) -> str:
    return "sha256:" + sha256_bytes(canonical_json_bytes(record) + b"\n")


def _nfkc_eq(left, right) -> bool:
    return (
        isinstance(left, str)
        and isinstance(right, str)
        and unicodedata.normalize("NFKC", left)
        == unicodedata.normalize("NFKC", right)
    )


def _strip_stable_text(value, label: str) -> str:
    text = _require_text(value, label)
    if text != text.strip():
        raise _RequestInvalid(f"{label} must not have leading or trailing whitespace")
    return text


def _valid_utc_text(value) -> bool:
    if not isinstance(value, str) or "T" not in value:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.utcoffset() == timedelta(0)


def _reject_constant(value: str):
    raise ValueError(value)


def _validate_now(now) -> datetime:
    if not isinstance(now, datetime):
        raise GateInvalid("now must be an explicit timezone-aware datetime")
    if now.tzinfo is None or now.utcoffset() is None:
        raise GateInvalid("now must be timezone-aware")
    return now.astimezone(UTC)


def _validate_workspace(workspace) -> Path:
    try:
        path = Path(workspace)
    except TypeError:
        raise GateInvalid("workspace must be an absolute path") from None
    if not path.is_absolute():
        raise GateInvalid("workspace must be an absolute path")
    return path


def _normalize_gate_request(request) -> dict:
    if not isinstance(request, dict):
        raise _RequestInvalid("request must be a mapping")
    keys = set(request)
    if any(not isinstance(key, str) for key in keys):
        raise _RequestInvalid("request keys must be strings")
    if not REQUEST_REQUIRED <= keys or not keys <= (REQUEST_REQUIRED | REQUEST_OPTIONAL):
        raise _RequestInvalid("request has missing, unknown or time fields")

    subject_id = _strip_stable_text(request["subject_id"], "subject_id")
    session_id = _require_text(request["session_id"], "session_id")
    run_id = request["run_id"]
    if not _valid_run_id(run_id):
        raise _RequestInvalid("run_id must be non-empty text without control characters")
    approval_id = _require_text(request["approval_id"], "approval_id")

    action = request["action"]
    if not isinstance(action, str) or action not in permissions.ACTIONS:
        raise _RequestInvalid("action must be fs.read or fs.write")

    raw_resources = request["resources"]
    if not isinstance(raw_resources, (list, tuple)):
        raise _RequestInvalid("resources must be a list of workspace resources")
    if not (1 <= len(raw_resources) <= MAX_RESOURCES):
        raise _RequestInvalid("resources must contain between 1 and 256 items")
    resources: list[str] = []
    seen_resources: set[str] = set()
    for item in raw_resources:
        try:
            normalized = permissions.normalize_resource(item)
        except permissions.PermissionInvalid:
            raise _RequestInvalid("resource is invalid") from None
        if normalized in seen_resources:
            raise _RequestInvalid("resources must not contain duplicates")
        seen_resources.add(normalized)
        resources.append(normalized)
    resources.sort()

    checkpoint_id = _require_text(request["checkpoint_id"], "checkpoint_id")
    run_ref = request.get("run_ref")
    if run_ref is not None:
        _require_text(run_ref, "run_ref")

    rules = request["rules"]
    if not isinstance(rules, (list, tuple)):
        raise _RequestInvalid("rules must be a list of rule objects")

    # ``policy_digest`` is an optional assertion only; ``rules`` remains the
    # single trusted source used to compute the effective policy digest.
    # Only an absent key means "not provided": an explicit null is invalid.
    if "policy_digest" in request:
        policy_digest_value = request["policy_digest"]
        if not _tagged_digest(policy_digest_value):
            raise _RequestInvalid("policy_digest must be a sha256 digest")
    else:
        policy_digest_value = None

    material = (
        request["snapshot_material"]
        if "snapshot_material" in request
        else _MISSING
    )

    return {
        "subject_id": subject_id,
        "session_id": session_id,
        "checkpoint_id": checkpoint_id,
        "run_id": run_id,
        "action": action,
        "resources": resources,
        "run_ref": run_ref,
        "approval_id": approval_id,
        "rules": rules,
        "snapshot_material": material,
        "policy_digest": policy_digest_value,
    }


def _is_private_dir(info: os.stat_result) -> bool:
    return (
        stat.S_ISDIR(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o700
        and info.st_uid == os.getuid()
    )


def _is_private_file(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
    )


def _entry_matches(parent_fd: int, name: str, fd: int) -> bool:
    try:
        named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        opened = os.fstat(fd)
    except OSError:
        return False
    return os.path.samestat(named, opened)


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
        if offset > limit:
            break
    return b"".join(chunks)


def _read_sidecar_bytes(
    workspace: Path,
    sidecar_name: str,
    file_name: str,
    max_bytes: int,
    *,
    corrupt_reason: str,
    busy_reason: str | None = None,
) -> bytes | None:
    """Safely read one sidecar file read-only; missing sidecar/file -> None."""
    busy = busy_reason or corrupt_reason
    try:
        workspace_fd = os.open(workspace, _DIR_FLAGS)
    except OSError:
        raise _StateFailure(corrupt_reason) from None
    try:
        info = os.fstat(workspace_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise _StateFailure(corrupt_reason)
        try:
            sidecar_fd = os.open(sidecar_name, _DIR_FLAGS, dir_fd=workspace_fd)
        except FileNotFoundError:
            return None
        except OSError:
            raise _StateFailure(corrupt_reason) from None
        try:
            if not _is_private_dir(os.fstat(sidecar_fd)):
                raise _StateFailure(corrupt_reason)
            if not _entry_matches(workspace_fd, sidecar_name, sidecar_fd):
                raise _StateFailure(corrupt_reason)
            try:
                fd = os.open(file_name, _READ_FLAGS, dir_fd=sidecar_fd)
            except FileNotFoundError:
                return None
            except OSError:
                raise _StateFailure(corrupt_reason) from None
            try:
                before = os.fstat(fd)
                if not _is_private_file(before):
                    raise _StateFailure(corrupt_reason)
                if not _entry_matches(sidecar_fd, file_name, fd):
                    raise _StateFailure(corrupt_reason)
                try:
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise _StateFailure(busy) from None
                except OSError:
                    raise _StateFailure(corrupt_reason) from None
                try:
                    raw = _read_fd(fd, max_bytes)
                except OSError:
                    raise _StateFailure(corrupt_reason) from None
                after = os.fstat(fd)
                if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                    before.st_size,
                    before.st_mtime_ns,
                    before.st_ctime_ns,
                ):
                    raise _StateFailure(corrupt_reason)
                if not _entry_matches(sidecar_fd, file_name, fd):
                    raise _StateFailure(corrupt_reason)
                if len(raw) > max_bytes:
                    raise _StateFailure(corrupt_reason)
                return raw
            finally:
                os.close(fd)
        finally:
            os.close(sidecar_fd)
    finally:
        os.close(workspace_fd)


def _discover_scope(workspace: Path) -> str:
    """Return the single scope recorded in ``bindings.jsonl`` (read-only).

    Binding v1 is single-scope and every record carries ``scope``. The gate
    reads the first canonical line only to obtain the candidate scope, then
    relies exclusively on ``RunBindingStore`` for full chain/record validation.
    """
    raw = _read_sidecar_bytes(
        workspace,
        run_binding.STATE_NAME,
        run_binding.BINDINGS_NAME,
        run_binding.MAX_STATE_BYTES,
        corrupt_reason="binding_corrupt",
        busy_reason="binding_busy",
    )
    if raw is None or not raw:
        raise _StateFailure("binding_not_found")
    if not raw.endswith(b"\n"):
        raise _StateFailure("binding_corrupt")
    line = raw.split(b"\n", 1)[0]
    if not line or len(line) + 1 > run_binding.MAX_JSON_BYTES:
        raise _StateFailure("binding_corrupt")
    try:
        value = json.loads(line, parse_constant=_reject_constant)
    except (ValueError, RecursionError, UnicodeEncodeError):
        raise _StateFailure("binding_corrupt") from None
    if not isinstance(value, dict):
        raise _StateFailure("binding_corrupt")
    scope = value.get("scope")
    if not _tagged_digest(scope):
        raise _StateFailure("binding_corrupt")
    return scope


def _check_snapshot_material(
    binding_store,
    run_id: str,
    binding: dict,
    material,
) -> tuple[str | None, dict | None]:
    """Validate required snapshot material; any partial/invalid input fails closed."""
    if material is _MISSING or material is None:
        return "binding_material_missing", None
    if not isinstance(material, dict):
        return "binding_material_invalid", None
    if any(not isinstance(key, str) for key in material):
        return "binding_material_invalid", None
    keys = set(material)
    if not keys <= MATERIAL_KEYS:
        return "binding_material_invalid", None
    if keys != MATERIAL_KEYS:
        return "binding_material_incomplete", None
    snapshot = material["snapshot"]
    content_digest = material["content_digest"]
    committed = material["snapshot_committed"]
    if (
        not _tagged_digest(snapshot)
        or not _tagged_digest(content_digest)
        or type(committed) is not bool
    ):
        return "binding_material_invalid", None
    if snapshot != binding["snapshot"]:
        return "binding_snapshot_mismatch", None
    if content_digest != binding["content_digest"]:
        return "binding_content_digest_mismatch", None
    if committed is False:
        return "binding_snapshot_not_committed", None
    result = binding_store.verify(
        run_id,
        content_digest=content_digest,
        snapshot=snapshot,
        snapshot_committed=committed,
    )
    if result.get("verdict") == run_binding.VERDICT_PASS:
        return None, dict(material)
    mapping = {
        run_binding.REASON_BINDINGS_CORRUPT: "binding_corrupt",
        run_binding.REASON_STORE_BUSY: "binding_busy",
        run_binding.REASON_BINDING_NOT_FOUND: "binding_not_found",
        run_binding.REASON_CONTENT_DIGEST_MISMATCH: "binding_content_digest_mismatch",
        run_binding.REASON_SNAPSHOT_MISMATCH: "binding_snapshot_mismatch",
        run_binding.REASON_SNAPSHOT_NOT_COMMITTED: "binding_snapshot_not_committed",
    }
    return mapping.get(result.get("reason_code"), "binding_material_mismatch"), None


_CONSUMPTION_FAILURE_CODES = {
    consumption.STATUS_UNINITIALIZED: "consumption_uninitialized",
    consumption.STATUS_HISTORY_LOST: "consumption_history_lost",
    consumption.STATUS_INCONSISTENT: "consumption_inconsistent",
    consumption.STATUS_BUSY: "consumption_busy",
}


def _check_consumption(
    workspace: Path,
    approval_id: str,
    expected: dict,
    *,
    run_id: str,
    scope: str,
    expected_intent: dict | None,
    state: dict | None = None,
) -> tuple[str | None, str | None]:
    try:
        ledger_state = (
            consumption.inspect_ledger(workspace) if state is None else state
        )
    except consumption.ConsumptionInvalid:
        return "consumption_inconsistent", None
    except consumption.ConsumptionError:
        return "consumption_busy", None
    except (OSError, ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        return "consumption_inconsistent", None
    status = ledger_state.get("status") if isinstance(ledger_state, dict) else None
    if status != consumption.STATUS_INTACT:
        return _CONSUMPTION_FAILURE_CODES.get(
            status, "consumption_inconsistent",
        ), None
    records = ledger_state.get("records")
    if not isinstance(records, list):
        return "consumption_inconsistent", None
    hits = [
        record for record in records
        if isinstance(record, dict) and record.get("approval_id") == approval_id
    ]
    if hits:
        if len(hits) > 1:
            return "consumption_inconsistent", None
        record = hits[0]
        if any(record.get(field) != value for field, value in expected.items()):
            return "consumption_inconsistent", None
    report = consumption._recover_from_ledger(workspace, run_id, scope, ledger_state)
    if report["status"] == consumption.RECOVER_INCONSISTENT:
        return "authorization_inconsistent", None
    if hits:
        return "approval_consumed", None
    if expected_intent is not None:
        if (report["intent"] != expected_intent
                or report["status"] != consumption.RECOVER_INTENT_UNCONSUMED):
            return "authorization_inconsistent", None
    elif report["intent"] is not None:
        return "intent_already_exists", None
    return None, "consumption_clear"


def evaluate(request, *, workspace, now) -> dict:
    """Evaluate one execution request read-only and return a structured decision.

    ``now`` is a required trusted control-entry timestamp (timezone-aware).
    Invalid ``workspace``/``now`` raise ``GateInvalid``; every request/state
    issue is returned as a denied decision with a stable reason code.
    """
    return _evaluate_locked(
        request, workspace=workspace, now=now, consumption_state=None,
    )


def _evaluate_locked(
    request,
    *,
    workspace,
    now,
    consumption_state,
    expected_intent=None,
) -> dict:
    """Internal gate implementation; may reuse a caller-held ledger state."""
    now_dt = _validate_now(now)
    workspace_path = _validate_workspace(workspace)
    checks: list[dict] = []
    result = {
        "allowed": False,
        "reason": "",
        "checks": checks,
        "subject_id": None,
        "session_id": None,
        "checkpoint_id": None,
        "run_id": None,
        "approval_id": None,
        "action": None,
        "resources": None,
        "run_ref": None,
        "snapshot": None,
        "content_digest": None,
        "scope": None,
        "binding_record_digest": None,
        "descriptor_record_digest": None,
        "session_binding_record_digest": None,
        "execution_object_digest": None,
        "dispatch_request_id": None,
        "policy_digest": None,
        "request_digest": None,
        "execution_authorized": False,
        "dispatch_authorized": False,
        "execution_proof": False,
    }

    def fail(name: str, reason: str) -> dict:
        checks.append({"name": name, "passed": False, "reason": reason})
        result["reason"] = reason
        result["allowed"] = False
        return result

    def passed(name: str, reason: str) -> None:
        checks.append({"name": name, "passed": True, "reason": reason})

    # 1. Request shape.
    try:
        normalized = _normalize_gate_request(request)
    except _RequestInvalid:
        return fail("request", "request_invalid")
    result["subject_id"] = normalized["subject_id"]
    result["session_id"] = normalized["session_id"]
    result["checkpoint_id"] = normalized["checkpoint_id"]
    result["run_id"] = normalized["run_id"]
    result["approval_id"] = normalized["approval_id"]
    result["action"] = normalized["action"]
    result["resources"] = list(normalized["resources"])
    result["run_ref"] = normalized["run_ref"]
    passed("request", "request_valid")

    # 2. Session and optional checkpoint.
    try:
        session_store = session_state.SessionStore(workspace_path)
    except session_state.SessionInvalid:
        return fail("session", "session_corrupt")
    try:
        session = session_store.get_session(normalized["session_id"])
    except session_state.SessionInvalid:
        return fail("session", "session_invalid")
    except session_state.SessionNotFound:
        return fail("session", "session_not_found")
    except session_state.SessionBusy:
        return fail("session", "session_busy")
    except session_state.SessionError:
        return fail("session", "session_corrupt")
    if session is None:
        return fail("session", "session_not_found")
    try:
        checkpoint_record = session_store.get_checkpoint(normalized["checkpoint_id"])
    except session_state.SessionInvalid:
        return fail("session", "checkpoint_invalid")
    except session_state.SessionBusy:
        return fail("session", "session_busy")
    except session_state.SessionError:
        return fail("session", "session_corrupt")
    if checkpoint_record is None:
        return fail("session", "checkpoint_not_found")
    if checkpoint_record["session_id"] != normalized["session_id"]:
        return fail("session", "checkpoint_session_mismatch")
    passed("session", "session_valid")

    # 3. Run binding and required snapshot material consistency.
    try:
        scope = _discover_scope(workspace_path)
    except _StateFailure as failure:
        return fail("run_binding", failure.reason_code)
    except run_binding.RunBindingError:
        return fail("run_binding", "binding_corrupt")
    result["scope"] = scope
    try:
        result["dispatch_request_id"] = run_intent.derive_dispatch_request_id(
            scope,
            normalized["run_id"],
        )
    except run_intent.RunIntentInvalid:
        return fail("run_binding", "binding_corrupt")
    try:
        binding_store = run_binding.RunBindingStore(workspace_path, scope=scope)
        binding = binding_store.get(normalized["run_id"])
    except run_binding.RunBindingInvalid:
        return fail("run_binding", "binding_invalid")
    except run_binding.RunBindingBusy:
        return fail("run_binding", "binding_busy")
    except run_binding.RunBindingError:
        return fail("run_binding", "binding_corrupt")
    if binding is None:
        return fail("run_binding", "binding_not_found")
    result["snapshot"] = binding["snapshot"]
    result["content_digest"] = binding["content_digest"]
    result["binding_record_digest"] = _line_digest(binding)
    material_failure, material = _check_snapshot_material(
        binding_store,
        normalized["run_id"],
        binding,
        normalized["snapshot_material"],
    )
    if material_failure is not None:
        return fail("run_binding", material_failure)
    passed("run_binding", "binding_valid")

    # 4. Checkpoint workspace_snapshot is required and must match both the
    #    Binding snapshot and the verified snapshot material.
    checkpoint_snapshot = checkpoint_record.get("workspace_snapshot")
    if checkpoint_snapshot is None:
        return fail("checkpoint_snapshot", "checkpoint_snapshot_missing")
    if (
        checkpoint_snapshot != binding["snapshot"]
        or checkpoint_snapshot != material["snapshot"]
    ):
        return fail("checkpoint_snapshot", "checkpoint_snapshot_mismatch")
    passed("checkpoint_snapshot", "checkpoint_snapshot_match")

    # 5. Snapshot reference view (read-only, fail-closed).
    try:
        manager = run_reference.SnapshotReferenceManager(workspace_path, scope)
        view = manager.lookup(binding["snapshot"])
    except run_reference.SnapshotReferenceError:
        return fail("snapshot_reference", "snapshot_reference_invalid")
    except run_binding.RunBindingBusy:
        return fail("snapshot_reference", "snapshot_reference_indeterminate")
    except run_binding.RunBindingError:
        return fail("snapshot_reference", "snapshot_reference_invalid")
    status = view.get("status")
    if status == run_reference.STATUS_INDETERMINATE:
        return fail("snapshot_reference", "snapshot_reference_indeterminate")
    if status == run_reference.STATUS_UNREFERENCED:
        return fail("snapshot_reference", "snapshot_reference_unreferenced")
    if status != run_reference.STATUS_REFERENCED:
        return fail("snapshot_reference", "snapshot_reference_indeterminate")
    references = view.get("references")
    if not isinstance(references, list) or not any(
        isinstance(item, dict)
        and item.get("run_id") == normalized["run_id"]
        and item.get("snapshot") == binding["snapshot"]
        for item in references
    ):
        return fail("snapshot_reference", "snapshot_reference_mismatch")
    passed("snapshot_reference", "snapshot_referenced")

    # 6. Execution Descriptor association and declared input availability.
    try:
        descriptor_store = run_descriptor.ExecutionDescriptorStore(
            workspace_path,
            scope=scope,
        )
        descriptor_view = descriptor_store.evaluate(normalized["run_id"])
    except run_descriptor.RunDescriptorInvalid:
        return fail("descriptor", "descriptor_invalid")
    except run_binding.RunBindingBusy:
        return fail("descriptor", "descriptor_busy")
    except run_descriptor.RunDescriptorError:
        return fail("descriptor", "descriptor_corrupt")
    except run_binding.RunBindingError:
        return fail("descriptor", "descriptor_corrupt")
    status = descriptor_view.get("input_status")
    if status != run_descriptor.STATUS_AVAILABLE:
        issues = descriptor_view.get("issues")
        codes = {
            issue.get("reason_code")
            for issue in (issues if isinstance(issues, list) else [])
            if isinstance(issue, dict)
        }
        if run_descriptor.REASON_DESCRIPTOR_NOT_FOUND in codes:
            return fail("descriptor", "descriptor_not_found")
        if run_descriptor.REASON_BINDING_MISMATCH in codes:
            return fail("descriptor", "descriptor_binding_mismatch")
        if codes & {
            run_descriptor.REASON_DESCRIPTORS_CORRUPT,
            run_descriptor.REASON_BINDINGS_CORRUPT,
        }:
            return fail("descriptor", "descriptor_corrupt")
        if run_descriptor.REASON_STORE_BUSY in codes:
            return fail("descriptor", "descriptor_busy")
        if status == run_descriptor.STATUS_INDETERMINATE:
            return fail("descriptor", "descriptor_indeterminate")
        return fail("descriptor", "descriptor_unavailable")
    descriptor = descriptor_view.get("descriptor")
    expected_binding_digest = result["binding_record_digest"]
    if (
        not isinstance(descriptor, dict)
        or descriptor.get("run_id") != normalized["run_id"]
        or descriptor.get("scope") != scope
        or descriptor.get("binding_record_digest") != expected_binding_digest
    ):
        return fail("descriptor", "descriptor_binding_mismatch")
    result["descriptor_record_digest"] = _line_digest(descriptor)
    passed("descriptor", "descriptor_available")

    # 7. Explicit Session-Run identity binding (S3b precondition 1).
    try:
        session_run_store = session_run.SessionRunBindingStore(
            workspace_path, scope,
        )
        session_binding = session_run_store.get(normalized["run_id"])
    except session_run.SessionRunBusy:
        return fail("session_run_binding", "session_run_binding_busy")
    except session_run.SessionRunInvalid:
        return fail("session_run_binding", "session_run_binding_invalid")
    except session_run.SessionRunError:
        return fail("session_run_binding", "session_run_binding_corrupt")
    if session_binding is None:
        return fail("session_run_binding", "session_run_binding_missing")
    if (
        session_binding["session_id"] != normalized["session_id"]
        or session_binding["checkpoint_id"] != normalized["checkpoint_id"]
        or session_binding["run_id"] != normalized["run_id"]
        or session_binding["scope"] != scope
        or session_binding["snapshot"] != binding["snapshot"]
        or session_binding["content_digest"] != binding["content_digest"]
        or session_binding["binding_record_digest"]
        != result["binding_record_digest"]
        or session_binding["descriptor_record_digest"]
        != result["descriptor_record_digest"]
    ):
        return fail("session_run_binding", "session_run_binding_mismatch")
    result["session_binding_record_digest"] = _line_digest(session_binding)
    passed("session_run_binding", "session_run_binding_valid")

    # 8. Permission re-evaluation with the current rules.
    permission_request = {
        "subject_id": normalized["subject_id"],
        "session_id": normalized["session_id"],
        "action": normalized["action"],
        "resources": normalized["resources"],
        "run_ref": normalized["run_ref"],
    }
    try:
        decision = permissions.evaluate(permission_request, normalized["rules"])
    except permissions.PermissionStateError:
        return fail("permission", "permission_invalid")
    policy = decision.get("policy_digest")
    if (
        not _tagged_digest(policy)
        or decision.get("decision") not in ("allow", "ask", "deny")
    ):
        return fail("permission", "permission_invalid")
    request_digest = permissions.compute_request_digest(permission_request, policy_digest=policy)
    result["policy_digest"] = policy
    if (
        normalized["policy_digest"] is not None
        and normalized["policy_digest"] != policy
    ):
        return fail("permission", "policy_digest_mismatch")
    result["request_digest"] = request_digest
    if decision["decision"] == "deny":
        return fail("permission", "permission_denied")
    if decision["decision"] == "allow":
        return fail("permission", "permission_allow_not_authorized")
    passed("permission", "permission_ask")

    # 9. Recompute the concrete execution object digest from verified material.
    try:
        execution_object_digest = permissions.compute_execution_object_digest(
            scope=scope,
            subject_id=normalized["subject_id"],
            session_id=normalized["session_id"],
            checkpoint_id=normalized["checkpoint_id"],
            run_id=normalized["run_id"],
            snapshot=binding["snapshot"],
            content_digest=binding["content_digest"],
            binding_record_digest=result["binding_record_digest"],
            descriptor_record_digest=result["descriptor_record_digest"],
            action=normalized["action"],
            resources=normalized["resources"],
            run_ref=normalized["run_ref"],
            request_digest=request_digest,
            policy_digest=policy,
        )
    except permissions.PermissionInvalid:
        return fail("approval", "execution_object_invalid")
    result["execution_object_digest"] = execution_object_digest

    # 10. Durable approval binding, digests, approver and expiry.
    try:
        approval_store = permissions.ApprovalStore(workspace_path)
        record = approval_store.get(normalized["approval_id"], now=now_dt)
    except permissions.PermissionInvalid:
        return fail("approval", "approval_invalid")
    except permissions.PermissionBusy:
        return fail("approval", "approval_busy")
    except permissions.PermissionStateError:
        return fail("approval", "approval_corrupt")
    if record is None:
        return fail("approval", "approval_not_found")
    expires = record.get("expires_at")
    if not _valid_utc_text(expires):
        return fail("approval", "approval_corrupt")
    expires_at = datetime.fromisoformat(expires)
    expired = not (now_dt < expires_at)
    status = record.get("status")
    # Expiry is classified before the finer state distinction: a stored
    # pending record past expires_at and a stored denied(expire) record both
    # report approval_expired.
    if status == "denied" and record.get("deny_reason") == "expire":
        return fail("approval", "approval_expired")
    if status == "pending":
        if expired:
            return fail("approval", "approval_expired")
        return fail("approval", "approval_pending")
    if status == "denied":
        return fail("approval", "approval_denied")
    if status != "approved":
        return fail("approval", "approval_invalid")
    if expired:
        return fail("approval", "approval_expired")
    if record.get("format") != permissions.APPROVAL_FORMAT_V2:
        return fail("approval", "approval_version_not_executable")
    if now_dt < datetime.fromisoformat(record["decided_at"]):
        return fail("approval", "approval_not_yet_decided")
    if record.get("policy_digest") != policy:
        return fail("approval", "approval_policy_mismatch")
    if (
        record.get("subject_id") != normalized["subject_id"]
        or record.get("session_id") != normalized["session_id"]
        or record.get("action") != normalized["action"]
        or record.get("resources") != normalized["resources"]
        or record.get("run_ref") != normalized["run_ref"]
        or record.get("request_digest") != request_digest
    ):
        return fail("approval", "approval_request_mismatch")
    approver_id = record.get("approver_id")
    if not _safe_text(approver_id) or approver_id != approver_id.strip():
        return fail("approval", "approval_approver_invalid")
    if _nfkc_eq(approver_id, normalized["subject_id"]) or _nfkc_eq(
        approver_id,
        record.get("subject_id"),
    ):
        return fail("approval", "approval_self_approved")
    if record.get("execution_object_digest") != execution_object_digest:
        return fail("approval", "execution_object_mismatch")
    passed("approval", "approval_valid")

    # 11. Consumption ledger v2 + completeness anchor check.
    consumption_failure, consumption_passed = _check_consumption(
        workspace_path,
        normalized["approval_id"],
        {
            "dispatch_request_id": result["dispatch_request_id"],
            "policy_digest": result["policy_digest"],
            "request_digest": result["request_digest"],
            "binding_record_digest": result["binding_record_digest"],
            "execution_object_digest": result["execution_object_digest"],
        },
        run_id=normalized["run_id"], scope=scope, expected_intent=expected_intent,
        state=consumption_state,
    )
    if consumption_failure is not None:
        return fail("consumption", consumption_failure)
    passed("consumption", consumption_passed)

    result["allowed"] = True
    result["reason"] = REASON_GATE_PASSED
    return result


__all__ = [
    "AuthorizationGateError",
    "CONSUMPTIONS_NAME",
    "CONSUMPTION_FORMAT",
    "CONSUMPTION_KEYS",
    "GateInvalid",
    "MATERIAL_KEYS",
    "REASON_GATE_PASSED",
    "REQUEST_OPTIONAL",
    "REQUEST_REQUIRED",
    "evaluate",
]
