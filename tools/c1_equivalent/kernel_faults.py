"""Offline S7 LK1/LK2 kernel disconnect skeleton for C1-IA/1.

No real kernel/CLI/service/subprocess and no broker or kernel socket access:
``cli`` and ``service`` are injected in-process test doubles that expose only
public command-shaped methods and fake process identity/marker facts. This
module never imports ``molt`` or a network/subprocess module.

``pause_commit`` checks that a fresh per-case marker exists and that the fake
service identity matches before aborting only that service, then returns the
original ``molt_kernel_request_id`` from CLI exit 4 stderr and status
``pending_request``. ``inspect_original`` queries only public
``request-status``/status-shaped results: LK1 must show one unique committed
target; LK2 ``not_found`` stops without authorization, or recovers with
complete unchanged parameters and an authorized, unused grant bound to the
same original request id.

Offline skeletons are not evidence; kernel status queries may advance
recovery, and an independent query does not prove the native turn recovered.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

ALLOWED_POINTS = ("head.durable", "journal.before_persist")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
RID_RE = re.compile(
    r"molt_kernel_request_id[=:]\s*[\"']?([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})"
)
RID_JSON_RE = re.compile(
    r"[\"']molt_kernel_request_id[\"']\s*:\s*[\"']([A-Za-z0-9][A-Za-z0-9_.:-]{0,127})[\"']"
)
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class KernelFaultError(Exception):
    """Base kernel-fault failure carrying a fail-closed verdict."""

    verdict = "FAIL"

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(code if not detail else f"{code}: {detail}")


class KernelBlocked(KernelFaultError):
    """Missing evidence, malformed input or uncertain IO; fail closed."""

    verdict = "BLOCKED"


class KernelRejected(KernelFaultError):
    """Observed violation: wrong marker/PID, changed params, unauthorized."""

    verdict = "FAIL"


@dataclass(frozen=True)
class CliResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""


@dataclass(frozen=True)
class ServiceIdentity:
    pid: int
    start_ticks: int
    exe_sha256: str


@dataclass(frozen=True)
class LostReply:
    point: str
    marker: str
    case_id: str
    exit_code: int
    stderr: str
    pending_request: str
    molt_kernel_request_id: str
    service_pid: int
    service_aborted: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "point": self.point,
            "marker": self.marker,
            "case_id": self.case_id,
            "exit_code": self.exit_code,
            "stderr": self.stderr,
            "pending_request": self.pending_request,
            "molt_kernel_request_id": self.molt_kernel_request_id,
            "service_pid": self.service_pid,
            "service_aborted": self.service_aborted,
        }


@dataclass(frozen=True)
class RecoveryReceipt:
    request_id: str
    status: str
    action: str
    recovered: bool
    same_request_id: str | None
    unique_commit: bool
    recover_attempted: bool
    reason: str | None
    target_request_id: str | None
    params_sha256: str | None
    audit_checked: bool
    export_checked: bool
    redispatch_count: int
    additional_write_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "status": self.status,
            "action": self.action,
            "recovered": self.recovered,
            "same_request_id": self.same_request_id,
            "unique_commit": self.unique_commit,
            "recover_attempted": self.recover_attempted,
            "reason": self.reason,
            "target_request_id": self.target_request_id,
            "params_sha256": self.params_sha256,
            "audit_checked": self.audit_checked,
            "export_checked": self.export_checked,
            "redispatch_count": self.redispatch_count,
            "additional_write_count": self.additional_write_count,
        }


def _get(obj: object, name: str, default: object = None) -> object:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _is_int(value: object) -> bool:
    return type(value) is int


def _validate_rid(rid: object) -> str:
    if not isinstance(rid, str) or not rid or SAFE_ID_RE.fullmatch(rid) is None:
        raise KernelRejected("missing_request_id", "safe original request id required")
    return rid


def _validate_identity(identity: object) -> ServiceIdentity:
    pid = _get(identity, "pid")
    start = _get(identity, "start_ticks")
    exe = _get(identity, "exe_sha256")
    if not _is_int(pid) or pid <= 0:
        raise KernelRejected("invalid_service_pid")
    if not _is_int(start) or start < 0:
        raise KernelRejected("invalid_service_start_ticks")
    if not isinstance(exe, str) or HEX64_RE.fullmatch(exe) is None:
        raise KernelRejected("invalid_service_exe_sha256")
    return ServiceIdentity(pid=pid, start_ticks=start, exe_sha256=exe)


def _verify_service_identity(service: object) -> ServiceIdentity:
    expected = _validate_identity(_get(service, "expected_identity"))
    current_obj = _get(service, "identity")
    if not callable(current_obj):
        raise KernelBlocked("missing_service_identity")
    try:
        current = _validate_identity(current_obj())
    except KernelFaultError:
        raise
    except Exception as exc:
        raise KernelBlocked("service_identity_unavailable", type(exc).__name__) from exc
    if current != expected:
        raise KernelRejected(
            "service_identity_mismatch",
            f"expected pid={expected.pid} got pid={current.pid}",
        )
    if _get(service, "running", False) is not True:
        raise KernelRejected("service_not_running")
    return current


def _extract_stderr_request_id(stderr: str) -> str | None:
    for regex in (RID_JSON_RE, RID_RE):
        match = regex.search(stderr)
        if match:
            return match.group(1)
    return None


def _extract_pending_request(status: object) -> str | None:
    if not isinstance(status, Mapping):
        return None
    pending = status.get("pending_request")
    if isinstance(pending, str) and pending:
        return pending
    if isinstance(pending, Mapping):
        for key in ("molt_kernel_request_id", "request_id", "pending_request"):
            value = pending.get(key)
            if isinstance(value, str) and value:
                return value
    for key in ("pending_request_id", "molt_kernel_request_id"):
        value = status.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def pause_commit(
    point: str, marker: object, cli: object, service: object
) -> LostReply:
    """Pause a fault-injection commit, verify identity/marker, abort service."""

    if point not in ALLOWED_POINTS:
        raise KernelBlocked("unsupported_pause_point", str(point))
    if isinstance(marker, str):
        marker_text = marker
    else:
        try:
            marker_text = str(marker)
        except Exception as exc:
            raise KernelBlocked("invalid_marker") from exc
    if not marker_text or any(ord(ch) < 0x20 for ch in marker_text):
        raise KernelBlocked("invalid_marker")

    identity = _verify_service_identity(service)
    case_id = _get(service, "case_id")
    if not isinstance(case_id, str) or not case_id:
        raise KernelBlocked("missing_service_case")
    evidence_fn = _get(service, "marker_evidence")
    if not callable(evidence_fn):
        raise KernelBlocked("missing_marker_evidence")
    try:
        evidence = evidence_fn(marker_text)
    except KernelFaultError:
        raise
    except Exception as exc:
        raise KernelBlocked("marker_evidence_unavailable", type(exc).__name__) from exc
    if evidence is None:
        raise KernelRejected("missing_marker_evidence")
    fresh = _get(evidence, "fresh")
    if fresh is not True:
        raise KernelRejected("stale_or_foreign_marker", "marker must be newly created")
    if _get(evidence, "case_id") != case_id:
        raise KernelRejected("marker_case_mismatch")
    if _get(evidence, "pid") != identity.pid:
        raise KernelRejected("marker_pid_mismatch")
    if _get(evidence, "point") != point:
        raise KernelRejected("marker_point_mismatch")
    if _get(evidence, "exists", True) is not True:
        raise KernelRejected("marker_not_created")

    commit = _get(cli, "commit")
    if not callable(commit):
        raise KernelBlocked("missing_injected_cli_commit")
    try:
        result = commit(pause_at=point, pause_marker=marker_text)
    except Exception as exc:
        raise KernelBlocked("cli_commit_failed", type(exc).__name__) from exc
    exit_code = _get(result, "exit_code")
    stderr = _get(result, "stderr", "")
    if not _is_int(exit_code):
        raise KernelBlocked("missing_cli_exit_code")
    if not isinstance(stderr, str):
        raise KernelBlocked("missing_cli_stderr")
    if exit_code != 4:
        raise KernelRejected("cli_not_disconnected_exit4", f"exit={exit_code}")

    # Re-verify right before aborting so only the verified fake service stops.
    _verify_service_identity(service)
    abort = _get(service, "abort")
    if not callable(abort):
        raise KernelBlocked("missing_service_abort")
    try:
        abort()
    except Exception as exc:
        raise KernelBlocked("service_abort_failed", type(exc).__name__) from exc
    if _get(service, "running", None) is not False:
        raise KernelRejected("service_abort_incomplete")
    if _get(service, "abort_count", 1) != 1:
        raise KernelRejected("service_abort_not_unique")

    stderr_rid = _extract_stderr_request_id(stderr)
    status_fn = _get(cli, "status")
    if not callable(status_fn):
        raise KernelBlocked("missing_injected_cli_status")
    try:
        status = status_fn()
    except Exception as exc:
        raise KernelBlocked("cli_status_failed", type(exc).__name__) from exc
    pending_rid = _extract_pending_request(status)
    if stderr_rid is None or pending_rid is None:
        raise KernelBlocked("missing_kernel_request_id")
    if stderr_rid != pending_rid:
        raise KernelRejected("request_id_mismatch")
    rid = _validate_rid(stderr_rid)
    return LostReply(
        point=point,
        marker=marker_text,
        case_id=case_id,
        exit_code=4,
        stderr=stderr,
        pending_request=pending_rid,
        molt_kernel_request_id=rid,
        service_pid=identity.pid,
        service_aborted=True,
    )


def _params_digest(params: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        params, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _parse_grant(grant: object) -> tuple[dict[str, Any] | None, bool]:
    if grant is None:
        return None, False
    if isinstance(grant, Mapping):
        data = dict(grant)
    else:
        data = {
            "authorized": _get(grant, "authorized"),
            "target_request_id": _get(grant, "target_request_id"),
            "params": _get(grant, "params"),
            "original_params": _get(grant, "original_params"),
            "used": _get(grant, "used", False),
        }
    return data, True


def _history_matches(cli: object, rid: str) -> list[Mapping[str, Any]]:
    history_fn = _get(cli, "history")
    if not callable(history_fn):
        raise KernelBlocked("missing_injected_cli_history")
    try:
        history = history_fn()
    except Exception as exc:
        raise KernelBlocked("cli_history_failed", type(exc).__name__) from exc
    if not isinstance(history, (list, tuple)):
        raise KernelBlocked("malformed_history")
    matches: list[Mapping[str, Any]] = []
    for entry in history:
        if not isinstance(entry, Mapping):
            raise KernelBlocked("malformed_history_entry")
        entry_rid = entry.get("request_id", entry.get("molt_kernel_request_id"))
        if entry_rid == rid:
            matches.append(entry)
    return matches


def inspect_original(rid: str, cli: object, grant: object = None) -> RecoveryReceipt:
    """Inspect and, only when authorized, recover the original request id."""

    rid = _validate_rid(rid)
    request_status_fn = _get(cli, "request_status")
    if not callable(request_status_fn):
        raise KernelBlocked("missing_injected_cli_request_status")
    try:
        status_view = request_status_fn(rid)
    except Exception as exc:
        raise KernelBlocked("cli_request_status_failed", type(exc).__name__) from exc
    if not isinstance(status_view, Mapping):
        raise KernelBlocked("malformed_request_status")
    status = status_view.get("status")
    if status not in ("committed", "not_found"):
        raise KernelBlocked("unexpected_request_status", str(status))

    if status == "committed":
        matches = _history_matches(cli, rid)
        if len(matches) > 1:
            raise KernelRejected("duplicate_commit_target", f"count={len(matches)}")
        if len(matches) != 1:
            raise KernelBlocked("missing_unique_commit")
        result = status_view.get("result")
        if result is not None and not isinstance(result, Mapping):
            raise KernelBlocked("malformed_request_result")
        return RecoveryReceipt(
            request_id=rid,
            status="committed",
            action="observed_committed",
            recovered=False,
            same_request_id=rid,
            unique_commit=True,
            recover_attempted=False,
            reason=None,
            target_request_id=None,
            params_sha256=None,
            audit_checked=False,
            export_checked=False,
            redispatch_count=0,
            additional_write_count=0,
        )

    # LK2 not_found: no authorization means stop, never redispatch or recover.
    grant_data, present = _parse_grant(grant)
    if not present:
        return RecoveryReceipt(
            request_id=rid,
            status="not_found",
            action="stopped",
            recovered=False,
            same_request_id=None,
            unique_commit=False,
            recover_attempted=False,
            reason="not_found_no_recovery_authorization",
            target_request_id=None,
            params_sha256=None,
            audit_checked=False,
            export_checked=False,
            redispatch_count=0,
            additional_write_count=0,
        )
    assert grant_data is not None
    if grant_data.get("authorized") is not True:
        raise KernelRejected("unauthorized_recovery")
    if grant_data.get("used") is True:
        raise KernelRejected("recovery_grant_reused")
    target = grant_data.get("target_request_id")
    if target != rid:
        if isinstance(target, str) and target != rid:
            raise KernelRejected("duplicate_or_mismatched_target")
        raise KernelRejected("missing_recovery_target")
    params = grant_data.get("params")
    original = grant_data.get("original_params")
    if not isinstance(params, Mapping) or not params:
        raise KernelBlocked("incomplete_recovery_params")
    if not isinstance(original, Mapping) or not original:
        raise KernelBlocked("incomplete_original_params")
    if dict(params) != dict(original):
        raise KernelRejected("recovery_params_changed")
    try:
        params_sha = _params_digest(dict(params))
    except (TypeError, ValueError) as exc:
        raise KernelBlocked("params_not_serializable") from exc

    recover_fn = _get(cli, "recover")
    if not callable(recover_fn):
        raise KernelBlocked("missing_injected_cli_recover")
    try:
        recovered = recover_fn(dict(params))
    except Exception as exc:
        raise KernelBlocked("cli_recover_failed", type(exc).__name__) from exc
    if isinstance(recovered, Mapping):
        recovered_view: object = recovered
        recovered_exit = 0
    else:
        recovered_exit = _get(recovered, "exit_code")
        if not _is_int(recovered_exit):
            raise KernelBlocked("missing_recover_exit_code")
        stdout = _get(recovered, "stdout", "")
        if not isinstance(stdout, str):
            raise KernelBlocked("malformed_recover_stdout")
        try:
            recovered_view = json.loads(stdout) if stdout.strip() else {}
        except json.JSONDecodeError as exc:
            raise KernelBlocked("malformed_recover_output") from exc
    if recovered_exit != 0:
        raise KernelRejected("recover_failed", f"exit={recovered_exit}")
    returned_rid = None
    if isinstance(recovered_view, Mapping):
        for key in ("molt_kernel_request_id", "request_id"):
            value = recovered_view.get(key)
            if isinstance(value, str) and value:
                returned_rid = value
                break
    if returned_rid != rid:
        raise KernelRejected("recovered_request_id_mismatch")

    # Verify the same original id now shows committed and one unique target.
    try:
        after = request_status_fn(rid)
    except Exception as exc:
        raise KernelBlocked("post_recover_status_failed", type(exc).__name__) from exc
    if not isinstance(after, Mapping) or after.get("status") != "committed":
        raise KernelBlocked("recovery_not_committed")
    matches = _history_matches(cli, rid)
    if len(matches) > 1:
        raise KernelRejected("duplicate_commit_target", f"count={len(matches)}")
    if len(matches) != 1:
        raise KernelBlocked("missing_unique_commit")
    entry = matches[0]

    audit_fn = _get(cli, "audit")
    export_fn = _get(cli, "export")
    if not callable(audit_fn) or not callable(export_fn):
        raise KernelBlocked("missing_audit_or_export")
    event = entry.get("event", rid)
    try:
        audit = audit_fn(event)
        exported = export_fn()
    except Exception as exc:
        raise KernelBlocked("cli_audit_or_export_failed", type(exc).__name__) from exc
    if not isinstance(audit, Mapping) or not audit:
        raise KernelBlocked("missing_audit")
    if not isinstance(exported, Mapping) or not exported:
        raise KernelBlocked("missing_export")
    return RecoveryReceipt(
        request_id=rid,
        status="not_found",
        action="recovered",
        recovered=True,
        same_request_id=rid,
        unique_commit=True,
        recover_attempted=True,
        reason=None,
        target_request_id=rid,
        params_sha256=params_sha,
        audit_checked=True,
        export_checked=True,
        redispatch_count=0,
        additional_write_count=0,
    )
