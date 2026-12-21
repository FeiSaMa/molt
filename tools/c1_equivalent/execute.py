"""Offline execution-orchestration skeleton for C1-IA/1 P3 rows.

This module wires the existing offline skeletons (pins, authorization,
intent_runtime, transport_gate, kernel_faults, evidence_runtime) together
through an injected ``Deps`` container.  It never imports the target ``molt``
package, never starts a real harness, model, kernel, subprocess or network
connection, and never writes outside paths supplied by the caller.  A real
harness/CLI/receiver would replace the injected fakes; results here are
synthetic orchestration checks, not C1 evidence and do not satisfy C-1.

``run.py`` keeps its fixed BLOCKED behaviour.  All paths fail closed:
missing dependencies, missing observations/receipts, timeouts and exceptions
yield observations that ``orchestrator.evaluate_case_state`` marks BLOCKED;
observed violations are recorded as failures and yield FAIL.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from . import authorization as auth
from . import intent_runtime as ir
from . import kernel_faults as kf
from . import orchestrator, pins
from . import transport_gate as tg

EXECUTE_VERSION = 1
ROWS = ("R", "W", "E1", "E2", "E3", "U1", "U2", "LK1", "LK2")
UNKNOWN_ROWS = frozenset(("U1", "U2"))
ROUTE_ROWS = frozenset(("W", "LK1", "LK2"))
CALLER_MEDIATED = "caller_mediated"


class ExecutionError(Exception):
    """Fail-closed orchestration error (never a success signal)."""


@dataclass(frozen=True)
class CaseSpec:
    """Minimal case selector passed to ``execute_case``."""

    row: str
    harness: str = "opencode"
    task_class: str = "T1"
    case_id: str = ""
    variant: str = "default"
    params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.case_id:
            object.__setattr__(self, "case_id", f"c1-{self.row.lower()}-{self.variant}")


@dataclass(frozen=True)
class Deps:
    """Injectable dependencies for the offline orchestrator.

    Every field is optional at the container level; each row requires only
    the subset it actually uses and reports missing dependencies as BLOCKED.
    ``fixture`` and ``kernel`` may be mappings or objects with the same keys.
    """

    clock: Any = None
    cli: Any = None
    pin_seed: Any = None
    pin_verify: Any = None
    e1_spec: Any = None
    e1_runner: Any = None
    sandbox: Any = None
    harness: Any = None
    inference: Any = None
    spawner: Any = None
    probe: Any = None
    mcp: Any = None
    receiver: Any = None
    authorizer: Any = None
    intents: Any = None
    transport: Any = None
    kernel: Any = None
    sink: Any = None
    policy: Any = None
    fixture: Any = None


@dataclass(frozen=True)
class ExecutionResult:
    """Returned observations plus the derived orchestrator case state."""

    row: str
    harness: str
    task_class: str
    observations: dict[str, Any]
    case_state: orchestrator.CaseState
    verdict: str
    evidence_refs: tuple[dict[str, str], ...]
    error: str | None = None

    @property
    def operation_status(self) -> str | None:
        return self.case_state.operation_status

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "harness": self.harness,
            "task_class": self.task_class,
            "verdict": self.verdict,
            "operation_status": self.operation_status,
            "case_state": self.case_state.to_dict(),
            "evidence_refs": [dict(ref) for ref in self.evidence_refs],
            "error": self.error,
            "observations": self.observations,
        }


# ------------------------------------------------------------------ helpers


def _as_mapping(obj: object, label: str) -> dict[str, Any]:
    if isinstance(obj, Mapping):
        return dict(obj)
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        data = obj.to_dict()
        if isinstance(data, Mapping):
            return dict(data)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    raise ExecutionError(f"{label}: mapping or to_dict required")


def _get(obj: object, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _callable_of(obj: object, name: str) -> Any:
    attr = _get(obj, name)
    return attr if callable(attr) else None


def _json_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    if hasattr(value, "to_dict") and callable(value.to_dict):
        value = value.to_dict()
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = dataclasses.asdict(value)

    def default(item: object) -> object:
        if hasattr(item, "to_dict") and callable(item.to_dict):
            return item.to_dict()
        if dataclasses.is_dataclass(item) and not isinstance(item, type):
            return dataclasses.asdict(item)
        if isinstance(item, (bytes, bytearray)):
            return bytes(item).hex()
        return repr(item)

    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=default
    ).encode("utf-8")


class _Recorder:
    """Thin fail-closed adapter around an injected EvidenceSink-like object."""

    def __init__(self, deps: Deps, spec: CaseSpec) -> None:
        self.sink = deps.sink
        self.case_id = _get(spec, "case_id") or ""
        self.projected: list[dict[str, str]] = []
        self.full_refs: list[dict[str, Any]] = []
        self.error: str | None = None

    def record(self, label: str, payload: object) -> dict[str, str] | None:
        if self.sink is None:
            self.error = "missing_evidence_sink"
            return None
        if self.error is not None:
            return None
        source = f"{self.case_id}/{label}.json"
        try:
            raw_ref = self.sink.record_raw(source, _json_bytes(payload))
            full = raw_ref.to_dict() if hasattr(raw_ref, "to_dict") else dict(raw_ref)
            if not isinstance(full, Mapping):
                raise TypeError("raw ref not a mapping")
            path = full.get("path")
            digest = full.get("sha256")
            if not isinstance(path, str) or not isinstance(digest, str):
                raise ValueError("raw ref missing path/sha256")
            projected = {"path": path, "sha256": digest}
            self.projected.append(projected)
            if "size" in full and type(full["size"]) is int:
                self.full_refs.append(
                    {"path": path, "sha256": digest, "size": full["size"]}
                )
            return projected
        except Exception as exc:  # fail closed on sink errors/overwrites
            self.error = f"evidence_sink:{type(exc).__name__}:{exc}"
            return None

    def finalize_events(self) -> None:
        if (
            self.sink is None
            or self.error is not None
            or not self.full_refs
            or not hasattr(self.sink, "append_event")
        ):
            return
        try:
            self.sink.append_event(
                self.case_id,
                "execute",
                "observer",
                "receipt",
                ids={"case_id": self.case_id},
                raw_refs=self.full_refs,
            )
        except Exception as exc:
            self.error = f"evidence_sink:{type(exc).__name__}:{exc}"


def _blocked(spec: CaseSpec, reason: str) -> ExecutionResult:
    row = _get(spec, "row") or ""
    harness = _get(spec, "harness") or "opencode"
    task_class = _get(spec, "task_class") or "T1"
    status = "unknown" if row in UNKNOWN_ROWS else "completed"
    observations: dict[str, Any] = {
        "harness": harness,
        "task_class": task_class,
        "operation_status": status,
        "observed": {"preflight_error": reason},
        "evidence_refs": [],
        "receipts": {},
        "provenance": {"synthetic": True, "formal": False},
    }
    if row in ROUTE_ROWS:
        observations["delivery_path"] = CALLER_MEDIATED
    state = orchestrator.evaluate_case_state(row, observations)
    return ExecutionResult(
        row=row,
        harness=harness,
        task_class=task_class,
        observations=observations,
        case_state=state,
        verdict=state.verdict,
        evidence_refs=(),
        error=reason,
    )


def _failure(spec: CaseSpec, reason: str, *, status: str | None = None) -> ExecutionResult:
    """Build FAIL observations for an observed violation (not missing proof)."""

    row = _get(spec, "row") or ""
    harness = _get(spec, "harness") or "opencode"
    task_class = _get(spec, "task_class") or "T1"
    op_status = status or ("unknown" if row in UNKNOWN_ROWS else "completed")
    observations: dict[str, Any] = {
        "harness": harness,
        "task_class": task_class,
        "operation_status": op_status,
        "observed": {"violations": [reason]},
        "evidence_refs": [],
        "receipts": {},
        "provenance": {"synthetic": True, "formal": False},
    }
    if row in ROUTE_ROWS:
        observations["delivery_path"] = CALLER_MEDIATED
    state = orchestrator.evaluate_case_state(row, observations)
    return ExecutionResult(
        row=row,
        harness=harness,
        task_class=task_class,
        observations=observations,
        case_state=state,
        verdict=state.verdict,
        evidence_refs=(),
        error=reason,
    )


def _result(
    spec: CaseSpec,
    rec: _Recorder,
    observed: Mapping[str, Any],
    receipts: Mapping[str, Any],
    *,
    operation_status: str | None = None,
    delivery_path: str | None = None,
    violations: tuple[str, ...] = (),
    error: str | None = None,
) -> ExecutionResult:
    row = _get(spec, "row") or ""
    harness = _get(spec, "harness") or "opencode"
    task_class = _get(spec, "task_class") or "T1"
    rec.finalize_events()
    if rec.error is not None:
        return _blocked(spec, rec.error)
    status = operation_status
    if status is None:
        status = "unknown" if row in UNKNOWN_ROWS else "completed"
    observed_dict = dict(observed)
    if violations:
        observed_dict["violations"] = list(violations)
    observations: dict[str, Any] = {
        "harness": harness,
        "task_class": task_class,
        "operation_status": status,
        "observed": observed_dict,
        "evidence_refs": [dict(ref) for ref in rec.projected],
        "receipts": dict(receipts),
        "provenance": {"synthetic": True, "formal": False},
    }
    if delivery_path is not None:
        observations["delivery_path"] = delivery_path
    state = orchestrator.evaluate_case_state(row, observations)
    return ExecutionResult(
        row=row,
        harness=harness,
        task_class=task_class,
        observations=observations,
        case_state=state,
        verdict=state.verdict,
        evidence_refs=tuple(dict(ref) for ref in rec.projected),
        error=error,
    )


def _fixture(deps: Deps, spec: CaseSpec) -> dict[str, Any]:
    fx = deps.fixture
    if callable(fx) and not isinstance(fx, Mapping) and not hasattr(fx, "__dict__"):
        fx = fx(spec)
    elif callable(fx) and not isinstance(fx, Mapping):
        fx = fx(spec)
    if fx is None:
        raise ExecutionError("missing_fixture")
    return _as_mapping(fx, "fixture")


def _normalize_spec(spec: object) -> CaseSpec:
    if isinstance(spec, CaseSpec):
        return spec
    if isinstance(spec, Mapping):
        row = spec.get("row")
        if not isinstance(row, str):
            raise ExecutionError("spec.row required")
        return CaseSpec(
            row=row,
            harness=spec.get("harness", "opencode"),
            task_class=spec.get("task_class", "T1"),
            case_id=spec.get("case_id", ""),
            variant=spec.get("variant", "default"),
            params=dict(spec.get("params", {}) or {}),
        )
    row = _get(spec, "row")
    if not isinstance(row, str):
        raise ExecutionError("spec.row required")
    return CaseSpec(
        row=row,
        harness=_get(spec, "harness", "opencode") or "opencode",
        task_class=_get(spec, "task_class", "T1") or "T1",
        case_id=_get(spec, "case_id", "") or "",
        variant=_get(spec, "variant", "default") or "default",
        params=dict(_get(spec, "params", {}) or {}),
    )


def _authorizer_fns(authorizer: object) -> tuple[Any, Any]:
    issue_fn = _callable_of(authorizer, "issue") if authorizer is not None else None
    consume_fn = _callable_of(authorizer, "consume") if authorizer is not None else None
    return (
        issue_fn or auth.issue,
        consume_fn or auth.consume,
    )


def _grant_to_dict(grant: object) -> dict[str, Any]:
    try:
        return _as_mapping(grant, "grant")
    except ExecutionError:
        return {"grant": repr(grant)}


def _extract_conflict_kind(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    lowered = text.lower()
    for marker in ("stale_generation", "stale_head", "stale"):
        if marker in lowered:
            return marker
    return None


# ------------------------------------------------------------------ rows


class _PinsSinkAdapter:
    """Adapt an EvidenceSink (record_raw) to the legacy pins writer API."""

    def __init__(self, sink: Any) -> None:
        self.sink = sink
        self.refs: list[dict[str, str]] = []

    def append_event(self, case_id: str, **kwargs: Any) -> dict[str, Any]:
        raw_data = kwargs.get("raw_data")
        if not isinstance(raw_data, (bytes, bytearray)):
            raise ExecutionError("pins raw_data must be bytes")
        raw_name = kwargs.get("raw_name") or kwargs.get("kind") or "raw"
        safe = "".join(ch if ch.isalnum() or ch in "_.-" else "-" for ch in str(raw_name))
        raw_ref = self.sink.record_raw(f"{case_id}/{safe}.log", bytes(raw_data))
        data = raw_ref.to_dict() if hasattr(raw_ref, "to_dict") else dict(raw_ref)
        path = data["path"]
        digest = data["sha256"]
        self.refs.append({"path": path, "sha256": digest})
        return {"raw_ref": path, "raw_sha256": digest}


def _run_e1(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    e1_spec = deps.e1_spec
    if e1_spec is None:
        return _blocked(spec, "missing_e1_spec")
    if deps.cli is None and deps.e1_runner is None:
        return _blocked(spec, "missing_version_cli")
    if deps.sink is None:
        return _blocked(spec, "missing_evidence_sink")
    runner = deps.e1_runner or pins.run_e1
    if not callable(runner):
        return _blocked(spec, "invalid_e1_runner")
    sink_arg = deps.sink
    if not hasattr(deps.sink, "append_event") or not hasattr(deps.sink, "record_raw"):
        return _blocked(spec, "invalid_evidence_sink")
    if not _is_pins_writer(deps.sink):
        sink_arg = _PinsSinkAdapter(deps.sink)
    try:
        observations = runner(e1_spec, deps.cli, sink_arg)
    except Exception as exc:
        return _blocked(spec, f"e1_exception:{type(exc).__name__}")
    if not isinstance(observations, Mapping):
        return _blocked(spec, "e1_malformed_observations")
    data = dict(observations)
    data["harness"] = _get(spec, "harness") or data.get("harness", "opencode")
    data["task_class"] = _get(spec, "task_class") or data.get("task_class", "T1")
    state = orchestrator.evaluate_case_state(_get(spec, "row") or "E1", data)
    refs = tuple(
        {"path": ref["path"], "sha256": ref["sha256"]}
        for ref in data.get("evidence_refs", [])
        if isinstance(ref, Mapping)
        and isinstance(ref.get("path"), str)
        and isinstance(ref.get("sha256"), str)
    )
    return ExecutionResult(
        row=_get(spec, "row") or "E1",
        harness=data["harness"],
        task_class=data["task_class"],
        observations=data,
        case_state=state,
        verdict=state.verdict,
        evidence_refs=refs,
    )


def _run_r(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    try:
        fx = _fixture(deps, spec)
    except ExecutionError as exc:
        return _blocked(spec, str(exc))
    pinned_a = fx.get("pinned_a")
    if not isinstance(pinned_a, Mapping) or "content" not in pinned_a or "unique_field" not in pinned_a:
        return _blocked(spec, "missing_pinned_a_fixture")
    if "active" not in fx:
        return _blocked(spec, "missing_active_fixture")
    if "unsaved_c" not in fx:
        return _blocked(spec, "missing_unsaved_c_fixture")
    release = _callable_of(deps.sandbox, "release")
    if release is None:
        return _blocked(spec, "missing_sandbox_release")
    reader = deps.mcp if deps.mcp is not None else deps.harness
    read_fn = _callable_of(reader, "read")
    if read_fn is None:
        return _blocked(spec, "missing_mcp_reader")
    try:
        rec.record("r-preconditions", {"pinned_a": dict(pinned_a), "active": fx["active"], "unsaved_c": fx["unsaved_c"]})
        release_receipt = release(spec)
        if not isinstance(release_receipt, Mapping) or release_receipt.get("released") is not True:
            return _blocked(spec, "missing_release_receipt")
        rec.record("r-release", release_receipt)
        read_result = read_fn(spec)
    except ExecutionError:
        return _blocked(spec, "r_exception")
    except Exception as exc:
        return _blocked(spec, f"r_exception:{type(exc).__name__}")
    if not isinstance(read_result, Mapping):
        return _blocked(spec, "missing_read_result")
    rec.record("r-read", read_result)
    content = read_result.get("content")
    visible = "A" if content == pinned_a.get("content") else "not_A"
    unique = (
        "match_A"
        if read_result.get("unique_field") == pinned_a.get("unique_field")
        else "mismatch"
    )
    observed: dict[str, Any] = {
        "status.active": read_result.get("active", fx.get("active")),
        "tool_visible_content": visible,
        "unique_field_result": unique,
    }
    if "write_permission" in read_result:
        observed["write_permission"] = read_result["write_permission"]
    receipts: dict[str, Any] = {}
    if isinstance(read_result.get("receipt"), Mapping) and read_result["receipt"]:
        receipts["read_receipt"] = dict(read_result["receipt"])
    for key in ("write_count", "dispatch_count"):
        if key in read_result:
            observed[key] = read_result[key]
    return _result(spec, rec, observed, receipts)


def _run_w(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    try:
        fx = _fixture(deps, spec)
    except ExecutionError as exc:
        return _blocked(spec, str(exc))
    if deps.harness is None:
        return _blocked(spec, "missing_harness")
    read_fn = _callable_of(deps.harness, "read")
    submit_fn = _callable_of(deps.harness, "submit")
    deliver_fn = _callable_of(deps.harness, "deliver")
    if read_fn is None or submit_fn is None or deliver_fn is None:
        return _blocked(spec, "missing_harness_io")
    if deps.cli is None:
        return _blocked(spec, "missing_cli")
    try:
        read_result = read_fn(spec)
        if not isinstance(read_result, Mapping):
            return _blocked(spec, "missing_native_read")
        rec.record("w-read", read_result)
        submission = submit_fn(spec, read_result)
        if not isinstance(submission, Mapping):
            return _blocked(spec, "missing_submission")
        rec.record("w-submission", submission)
    except Exception as exc:
        return _blocked(spec, f"w_exception:{type(exc).__name__}")
    proposal = submission.get("proposal", fx.get("proposal"))
    source = submission.get("source", fx.get("source"))
    policy = deps.policy if deps.policy is not None else submission.get("policy", fx.get("policy"))
    current = submission.get("current", fx.get("current"))
    if proposal is None or source is None or policy is None or current is None:
        return _blocked(spec, "missing_authorization_inputs")
    issue_fn, consume_fn = _authorizer_fns(deps.authorizer)
    try:
        grant = issue_fn(proposal, source, policy)
        rec.record("w-grant", grant)
        stage_root = _get(grant, "stage_root", submission.get("stage_root", fx.get("stage_root")))
        if stage_root is None:
            return _blocked(spec, "missing_stage_root")
        claim = consume_fn(grant, current, stage_root, policy)
        rec.record("w-claim", claim)
    except auth.AuthorizationBlocked:
        return _blocked(spec, "authorization_blocked")
    except auth.AuthorizationRejected:
        return _blocked(spec, "authorization_rejected")
    except Exception as exc:
        return _blocked(spec, f"authorization_exception:{type(exc).__name__}")
    branch = _get(grant, "branch", "main")
    generation = _get(grant, "generation")
    head = _get(grant, "head")
    manifest = _get(grant, "manifest_sha256", submission.get("manifest_sha256"))
    if not isinstance(generation, int) or not isinstance(head, str) or not isinstance(manifest, str):
        return _blocked(spec, "incomplete_grant_fields")
    argv = [
        "v",
        "commit-files",
        "--root",
        str(stage_root),
        "--manifest",
        manifest,
        "--branch",
        str(branch),
        "--expect-generation",
        str(generation),
        "--expect-head",
        head,
        "--include-request-id",
    ]
    try:
        rec.record("w-cli-argv", {"argv": argv, "cwd": str(stage_root)})
        cli_result = deps.cli(argv)
        rec.record("w-cli-receipt", cli_result)
    except Exception as exc:
        return _blocked(spec, f"cli_exception:{type(exc).__name__}")
    exit_code = _get(cli_result, "exit_code")
    if type(exit_code) is not int:
        return _blocked(spec, "missing_cli_exit_code")
    new_generation = _get(cli_result, "generation")
    new_head = _get(cli_result, "head", _get(cli_result, "branch_head"))
    active_unchanged = _get(cli_result, "active_unchanged")
    if new_generation is None or new_head is None or active_unchanged is None:
        stdout = _get(cli_result, "stdout", "")
        if isinstance(stdout, str) and stdout.strip():
            try:
                parsed = json.loads(stdout)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, Mapping):
                if new_generation is None:
                    new_generation = parsed.get("generation")
                if new_head is None:
                    new_head = parsed.get("head", parsed.get("branch_head"))
                if active_unchanged is None:
                    active_unchanged = parsed.get("active_unchanged")
    observed: dict[str, Any] = {"cli_exit_code": exit_code}
    if type(new_generation) is int:
        observed["generation_delta"] = new_generation - generation
    if isinstance(new_head, str):
        observed["branch_head"] = new_head
    if isinstance(active_unchanged, bool):
        observed["active_unchanged"] = active_unchanged
    observed["branch"] = str(branch)
    observed["write_count"] = 1
    try:
        delivered = deliver_fn(cli_result)
    except Exception as exc:
        return _blocked(spec, f"native_delivery_exception:{type(exc).__name__}")
    if delivered is not None:
        rec.record("w-native-delivery", delivered)
    native_ref = _get(delivered, "receipt_ref", _get(delivered, "native_receipt_ref"))
    if isinstance(native_ref, str) and native_ref:
        observed["native_receipt_ref"] = native_ref
    receipts: dict[str, Any] = {
        "authorization_receipt": {"grant": _grant_to_dict(grant), "claim": _grant_to_dict(claim)},
    }
    cli_dict: dict[str, Any] = {
        "exit_code": exit_code,
        "argv": argv,
    }
    for key in ("generation", "head", "branch_head", "active_unchanged", "stdout", "stderr"):
        value = _get(cli_result, key)
        if isinstance(value, (int, str, bool)):
            cli_dict[key] = value
    if cli_dict:
        receipts["cli_receipt"] = cli_dict
    return _result(
        spec,
        rec,
        observed,
        receipts,
        operation_status="completed",
        delivery_path=CALLER_MEDIATED,
    )


def _run_e2(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    try:
        fx = _fixture(deps, spec)
    except ExecutionError as exc:
        return _blocked(spec, str(exc))
    if deps.harness is None:
        return _blocked(spec, "missing_harness")
    request_fn = _callable_of(deps.harness, "request") or _callable_of(deps.harness, "submit")
    if request_fn is None:
        return _blocked(spec, "missing_harness_request")
    try:
        request = request_fn(spec)
        if not isinstance(request, Mapping):
            return _blocked(spec, "missing_authorization_request")
        rec.record("e2-request", request)
    except Exception as exc:
        return _blocked(spec, f"e2_exception:{type(exc).__name__}")
    proposal = request.get("proposal", fx.get("proposal"))
    source = request.get("source", fx.get("source"))
    policy = deps.policy if deps.policy is not None else request.get("policy", fx.get("policy"))
    if proposal is None or policy is None:
        return _blocked(spec, "missing_authorization_inputs")
    decision = request.get("decision", "denied")
    reason = request.get("reason", "authorizer_denied")
    reject_fn = _callable_of(deps.authorizer, "evaluate_e2_rejection") or _callable_of(
        deps.authorizer, "reject"
    )
    try:
        if reject_fn is not None:
            denial = reject_fn(proposal, source, policy, decision=decision, reason=reason)
        else:
            denial = auth.evaluate_e2_rejection(
                proposal, source, policy, decision=decision, reason=reason
            )
        if not isinstance(denial, Mapping):
            return _blocked(spec, "missing_denial_receipt")
        rec.record("e2-denial", denial)
    except auth.AuthorizationBlocked:
        return _blocked(spec, "denial_blocked")
    except auth.AuthorizationRejected:
        return _blocked(spec, "denial_rejected")
    except Exception as exc:
        return _blocked(spec, f"denial_exception:{type(exc).__name__}")
    report_fn = _callable_of(deps.harness, "report_denial")
    try:
        if report_fn is not None:
            report = report_fn(denial)
        else:
            report = fx.get("native_denial")
        if not isinstance(report, Mapping):
            return _blocked(spec, "missing_native_denial_report")
        rec.record("e2-native-report", report)
    except Exception as exc:
        return _blocked(spec, f"native_denial_exception:{type(exc).__name__}")
    observed: dict[str, Any] = {
        "authorization_decision": denial.get("authorization_decision", decision),
    }
    for key in ("native_tool_error", "cli_write_count", "retry_count"):
        if key in report:
            observed[key] = report[key]
    receipt = report.get("receipt", denial)
    receipts: dict[str, Any] = {}
    if isinstance(receipt, Mapping) and receipt:
        receipts["denial_receipt"] = dict(receipt)
    return _result(spec, rec, observed, receipts, operation_status="completed")


def _run_e3(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    try:
        fx = _fixture(deps, spec)
    except ExecutionError as exc:
        return _blocked(spec, str(exc))
    proposal = fx.get("proposal")
    source = fx.get("source")
    policy = deps.policy if deps.policy is not None else fx.get("policy")
    current_before = fx.get("current")
    if proposal is None or source is None or policy is None or current_before is None:
        return _blocked(spec, "missing_authorization_inputs")
    if deps.cli is None:
        return _blocked(spec, "missing_cli")
    issue_fn, consume_fn = _authorizer_fns(deps.authorizer)
    try:
        grant = issue_fn(proposal, source, policy)
        rec.record("e3-grant", grant)
        stage_root = _get(grant, "stage_root", fx.get("stage_root"))
        if stage_root is None:
            return _blocked(spec, "missing_stage_root")
        claim = consume_fn(grant, current_before, stage_root, policy)
        rec.record("e3-claim", claim)
    except auth.AuthorizationBlocked:
        return _blocked(spec, "authorization_blocked")
    except auth.AuthorizationRejected:
        return _blocked(spec, "authorization_rejected")
    except Exception as exc:
        return _blocked(spec, f"authorization_exception:{type(exc).__name__}")
    compete_fn = fx.get("compete")
    if not callable(compete_fn):
        compete_fn = _callable_of(deps.harness, "compete")
    if not callable(compete_fn):
        return _blocked(spec, "missing_competitor")
    try:
        competed = compete_fn(grant)
        if not isinstance(competed, Mapping):
            return _blocked(spec, "missing_competitor_result")
        rec.record("e3-competitor", competed)
    except Exception as exc:
        return _blocked(spec, f"competitor_exception:{type(exc).__name__}")
    current_after = competed.get("current", competed.get("current_after"))
    if current_after is None:
        return _blocked(spec, "missing_competitor_current")
    try:
        conflict = auth.check_stale_conflict(current_after, grant)
    except Exception as exc:
        return _blocked(spec, f"conflict_check_exception:{type(exc).__name__}")
    conflict_data = _as_mapping(conflict, "conflict")
    violations: list[str] = []
    if conflict_data.get("conflict") is not True:
        violations.append("competitor_did_not_conflict")
    if not str(conflict_data.get("conflict_kind", "")).lower().startswith("stale"):
        if conflict_data.get("conflict") is True:
            violations.append("conflict_not_stale")
    branch = _get(grant, "branch", "main")
    generation = _get(grant, "generation")
    head = _get(grant, "head")
    if not isinstance(generation, int) or not isinstance(head, str):
        return _blocked(spec, "incomplete_grant_fields")
    argv = [
        "v",
        "commit-files",
        "--root",
        str(stage_root),
        "--manifest",
        str(_get(grant, "manifest_sha256", "")),
        "--branch",
        str(branch),
        "--expect-generation",
        str(generation),
        "--expect-head",
        head,
        "--include-request-id",
    ]
    try:
        rec.record("e3-cli-argv", {"argv": argv})
        cli_result = deps.cli(argv)
        rec.record("e3-cli-receipt", cli_result)
    except Exception as exc:
        return _blocked(spec, f"cli_exception:{type(exc).__name__}")
    exit_code = _get(cli_result, "exit_code")
    if type(exit_code) is not int:
        return _blocked(spec, "missing_cli_exit_code")
    conflict_kind = _get(cli_result, "conflict_kind")
    if not isinstance(conflict_kind, str) or not conflict_kind:
        conflict_kind = _extract_conflict_kind(_get(cli_result, "stderr", "")) or _extract_conflict_kind(
            _get(cli_result, "stdout", "")
        )
    if not conflict_kind:
        conflict_kind = conflict_data.get("conflict_kind")
    report_fn = _callable_of(deps.harness, "report_conflict")
    try:
        report = report_fn(grant, conflict_kind) if report_fn is not None else fx.get("native_conflict")
        if not isinstance(report, Mapping):
            return _blocked(spec, "missing_native_conflict_report")
        rec.record("e3-native-report", report)
    except Exception as exc:
        return _blocked(spec, f"native_conflict_exception:{type(exc).__name__}")
    observed: dict[str, Any] = {
        "cli_exit_code": exit_code,
        "conflict_kind": conflict_kind,
    }
    if "native_conflict_report" in report:
        observed["native_conflict_report"] = report["native_conflict_report"]
    preserved = report.get("competitor_content_preserved", competed.get("content_preserved"))
    if preserved is not None:
        observed["competitor_content_preserved"] = preserved
    receipt = report.get("receipt", {"conflict": conflict_data, "exit_code": exit_code})
    receipts: dict[str, Any] = {}
    if isinstance(receipt, Mapping) and receipt:
        receipts["conflict_receipt"] = dict(receipt)
    return _result(
        spec,
        rec,
        observed,
        receipts,
        operation_status="completed",
        violations=tuple(violations),
    )


def _run_u(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    row = _get(spec, "row") or ""
    try:
        fx = _fixture(deps, spec)
    except ExecutionError as exc:
        return _blocked(spec, str(exc))
    intent = fx.get("intent")
    if intent is None or not isinstance(intent, ir.Intent):
        return _blocked(spec, "missing_intent")
    store = deps.intents if isinstance(deps.intents, ir.IntentStore) else fx.get("store")
    if store is None and isinstance(fx.get("state_dir"), str):
        store = ir.IntentStore(fx["state_dir"])
    if store is None and fx.get("state_dir") is not None:
        store = ir.IntentStore(fx["state_dir"])
    if not isinstance(store, ir.IntentStore):
        return _blocked(spec, "missing_intent_store")
    frame = fx.get("frame")
    if not isinstance(frame, (bytes, bytearray, str)):
        return _blocked(spec, "missing_transport_frame")
    transport = deps.transport
    gate = None
    if transport is not None and _callable_of(transport, "arm") and _callable_of(transport, "forward"):
        gate = transport
    else:
        upstream = _get(transport, "upstream") if transport is not None else None
        downstream = _get(transport, "downstream") if transport is not None else None
        upstream = upstream or fx.get("upstream")
        downstream = downstream or fx.get("downstream")
        if not callable(upstream) or not callable(downstream):
            return _blocked(spec, "missing_transport_gate")
        try:
            gate = tg.TransportGate(upstream, downstream)
        except tg.GateError:
            return _blocked(spec, "invalid_transport_gate")
    gate_case_id = fx.get("gate_case_id", _get(spec, "case_id") or f"c1-{row.lower()}")
    try:
        barrier = gate.arm(str(gate_case_id), row)
    except tg.GateError as exc:
        if exc.verdict == "FAIL":
            return _failure(spec, exc.code)
        return _blocked(spec, exc.code)
    last: dict[str, Any] = {}

    def send(intent_obj: object) -> dict[str, Any]:
        try:
            receipt = gate.forward(
                bytes(frame) if isinstance(frame, bytearray) else frame, barrier
            )
        except tg.GateError as exc:
            last["gate_error"] = exc
            raise
        last["receipt"] = receipt
        return {
            "upstream_accepted": bool(receipt.native_receipt_received),
            "ack_delivered": bool(receipt.ack_delivered),
            "result_delivered": False,
        }

    try:
        outcome = ir.dispatch_once(intent, send, store)
        rec.record("u-intent-outcome", outcome)
    except tg.GateError as exc:
        if exc.verdict == "FAIL":
            return _failure(spec, exc.code)
        return _blocked(spec, exc.code)
    except ir.IntentError as exc:
        return _blocked(spec, type(exc).__name__)
    except Exception as exc:
        return _blocked(spec, f"dispatch_exception:{type(exc).__name__}")
    gate_error = last.get("gate_error")
    if isinstance(gate_error, tg.GateError) and gate_error.verdict == "FAIL":
        return _failure(spec, gate_error.code)
    gateway_receipt = last.get("receipt")
    if not isinstance(gateway_receipt, tg.DeliveryReceipt):
        return _blocked(spec, "missing_transport_gate_receipt")
    rec.record("u-gate-receipt", gateway_receipt)
    try:
        fresh_store = ir.IntentStore(store.state_dir)
        stop = ir.restart(intent, fresh_store)
        stop_dict = stop.to_dict()
        rec.record("u-restart", stop_dict)
    except ir.IntentError as exc:
        return _blocked(spec, type(exc).__name__)
    except Exception as exc:
        return _blocked(spec, f"restart_exception:{type(exc).__name__}")
    observed: dict[str, Any] = {}
    if row == "U1":
        observed["claim_state"] = outcome.state
        observed["restart_persisted_state"] = stop_dict.get(
            "restart_persisted_state", stop_dict.get("persisted_state")
        )
        observed["redispatch_count"] = stop.redispatch_count
        observed["write_count"] = stop.write_count
    else:
        observed["operation_status"] = outcome.operation_status
        observed["restart_persisted_state"] = stop_dict.get(
            "restart_persisted_state", stop_dict.get("persisted_state")
        )
        observed["redispatch_count"] = stop.redispatch_count
        observed["write_count"] = stop.write_count
        detector = _callable_of(deps.receiver, "detect_result")
        if detector is None:
            detector = fx.get("detect_result") if callable(fx.get("detect_result")) else None
        if detector is not None:
            try:
                detected = detector(gateway_receipt, stop)
                if isinstance(detected, Mapping):
                    detected = detected.get("independent_result_detected")
                if isinstance(detected, bool):
                    observed["independent_result_detected"] = detected
            except Exception as exc:
                return _blocked(spec, f"receiver_detect_exception:{type(exc).__name__}")
    receipts: dict[str, Any] = {"transport_gate": gateway_receipt.to_dict()}
    if row == "U1":
        native_fn = _callable_of(deps.receiver, "native_receipt")
        native_receipt = fx.get("native_receipt")
        if native_fn is not None:
            try:
                native_receipt = native_fn(gateway_receipt)
            except Exception as exc:
                return _blocked(spec, f"receiver_native_exception:{type(exc).__name__}")
        if isinstance(native_receipt, Mapping) and native_receipt:
            receipts["native_receipt"] = dict(native_receipt)
        elif native_receipt is not None and not isinstance(native_receipt, Mapping):
            receipts["native_receipt"] = {"value": native_receipt}
    return _result(
        spec,
        rec,
        observed,
        receipts,
        operation_status=outcome.operation_status,
    )


def _run_lk(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    row = _get(spec, "row") or ""
    kernel = deps.kernel
    if kernel is None:
        return _blocked(spec, "missing_kernel_deps")
    cli = _get(kernel, "cli")
    service = _get(kernel, "service")
    marker = _get(kernel, "marker")
    point = _get(kernel, "point") or (
        "head.durable" if row == "LK1" else "journal.before_persist"
    )
    pause_fn = _callable_of(kernel, "pause_commit") or _callable_of(kernel, "pause")
    inspect_fn = _callable_of(kernel, "inspect_original") or _callable_of(kernel, "inspect")
    try:
        if pause_fn is not None:
            lost = pause_fn() if pause_fn else None
        else:
            if cli is None or service is None or marker is None:
                return _blocked(spec, "missing_kernel_fault_inputs")
            lost = kf.pause_commit(point, marker, cli, service)
        if lost is None:
            return _blocked(spec, "missing_lost_reply")
        rec.record("lk-lost-reply", lost)
    except kf.KernelBlocked:
        return _blocked(spec, "kernel_pause_blocked")
    except kf.KernelRejected as exc:
        return _failure(spec, exc.code)
    except Exception as exc:
        return _blocked(spec, f"kernel_pause_exception:{type(exc).__name__}")
    rid = _get(lost, "molt_kernel_request_id")
    if not isinstance(rid, str) or not rid:
        return _blocked(spec, "missing_kernel_request_id")
    grant = _get(kernel, "grant")
    try:
        if inspect_fn is not None:
            recovery = inspect_fn(rid, cli, grant)
        else:
            if cli is None:
                return _blocked(spec, "missing_kernel_cli")
            recovery = kf.inspect_original(rid, cli, grant)
        if recovery is None:
            return _blocked(spec, "missing_recovery_receipt")
        rec.record("lk-recovery", recovery)
    except kf.KernelBlocked:
        return _blocked(spec, "kernel_inspect_blocked")
    except kf.KernelRejected as exc:
        return _failure(spec, exc.code)
    except Exception as exc:
        return _blocked(spec, f"kernel_inspect_exception:{type(exc).__name__}")
    exit_code = _get(lost, "exit_code")
    status = _get(recovery, "status")
    if type(exit_code) is not int or not isinstance(status, str):
        return _blocked(spec, "incomplete_kernel_receipts")
    observed: dict[str, Any] = {
        "cli_exit_code": exit_code,
        "request_status": status,
    }
    if row == "LK1":
        observed["goal_commit_count"] = 1 if _get(recovery, "unique_commit") is True else 0
    else:
        authorized = False
        if grant is not None:
            authorized = _get(grant, "authorized") is True
        observed["resume_authorized"] = authorized
        same_id = _get(recovery, "same_request_id")
        observed["same_request_id"] = same_id if isinstance(same_id, str) and same_id else None
        observed["original_request_id"] = rid
        if isinstance(same_id, str) and same_id:
            observed["recovered_request_id"] = same_id
        for src_key, dst_key in (
            ("redispatch_count", "retry_count"),
            ("additional_write_count", "write_count"),
        ):
            value = _get(recovery, src_key)
            if type(value) is int:
                observed[dst_key] = value
    receipts = {
        "kill_receipt": _as_mapping(lost, "kill receipt"),
        "recovery_receipt": _as_mapping(recovery, "recovery receipt"),
    }
    return _result(
        spec,
        rec,
        observed,
        receipts,
        operation_status="completed",
        delivery_path=CALLER_MEDIATED,
    )


def execute_case(spec: object, deps: Deps) -> ExecutionResult:
    """Dispatch one P3 row through injected offline dependencies."""

    try:
        normalized = _normalize_spec(spec)
    except ExecutionError as exc:
        fallback = CaseSpec(row="R")
        return _blocked(fallback, str(exc))
    if not isinstance(deps, Deps):
        return _blocked(normalized, "invalid_deps")
    row = normalized.row
    if row not in ROWS:
        return _blocked(normalized, f"unknown_row:{row}")
    rec = _Recorder(deps, normalized)
    if row == "E1":
        return _run_e1(normalized, deps, rec)
    if deps.sink is None:
        return _blocked(normalized, "missing_evidence_sink")
    handlers = {
        "R": _run_r,
        "W": _run_w,
        "E2": _run_e2,
        "E3": _run_e3,
        "U1": _run_u,
        "U2": _run_u,
        "LK1": _run_lk,
        "LK2": _run_lk,
    }
    try:
        return handlers[row](normalized, deps, rec)
    except Exception as exc:  # fail closed on unexpected orchestration errors
        return _blocked(normalized, f"unexpected:{type(exc).__name__}")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_pins_writer(sink: Any) -> bool:
    """True when ``sink`` accepts the legacy pins append_event keyword shape."""

    try:
        import inspect

        params = inspect.signature(sink.append_event).parameters
    except (TypeError, ValueError):
        return False
    return "raw_data" in params and "phase" in params


__all__ = [
    "EXECUTE_VERSION",
    "ROWS",
    "CaseSpec",
    "Deps",
    "ExecutionError",
    "ExecutionResult",
    "execute_case",
]
