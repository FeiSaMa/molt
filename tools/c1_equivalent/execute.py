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
import os
import stat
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
    current: Any = None
    source: Any = None
    post_state: Any = None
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
        self.pending = False
        self.facts: dict[str, Any] = {}
        self.violations: list[str] = []

    def record(self, label: str, payload: object, *, raw_bytes: bool = False) -> dict[str, str]:
        if self.error is not None:
            raise ExecutionError(self.error)
        source = f"{self.case_id}/{label}.json"
        try:
            raw = payload if raw_bytes and isinstance(payload, bytes) else _json_bytes(payload)
            raw_ref = self.sink.record_raw(source, raw)
            full = raw_ref.to_dict() if hasattr(raw_ref, "to_dict") else dict(raw_ref)
            if not isinstance(full, Mapping):
                raise TypeError("raw ref not a mapping")
            path = full.get("path")
            digest = full.get("sha256")
            if not isinstance(path, str) or not path or digest != _sha256(raw):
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
            raise ExecutionError(self.error) from exc

    def recovery_event(self, ref: Mapping[str, str]) -> None:
        try:
            raw = next(item for item in self.full_refs if item["path"] == ref["path"])
            self.sink.append_event(self.case_id, "lk_recovery", "observer", "recovery",
                                   ids={"case_id": self.case_id}, raw_refs=[raw])
        except Exception as exc:
            self.error = f"evidence_sink:{type(exc).__name__}:{exc}"
            raise ExecutionError(self.error) from exc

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
    bundle: Mapping[str, Any] | None = None,
) -> ExecutionResult:
    row = _get(spec, "row") or ""
    harness = _get(spec, "harness") or "opencode"
    task_class = _get(spec, "task_class") or "T1"
    rec.finalize_events()
    if rec.error is not None:
        error = rec.error
        if rec.pending:
            operation_status = "unknown"
    status = operation_status
    if status is None:
        status = "unknown" if row in UNKNOWN_ROWS else "completed"
    observed_dict = {**rec.facts, **observed}
    if error:
        observed_dict["preflight_error"] = error
    reported = observed_dict.get("violations")
    if isinstance(reported, (list, tuple)) and all(isinstance(item, str) for item in reported):
        violations = (*reported, *violations)
    elif "violations" in observed_dict:
        error = error or "malformed_reported_violations"
        observed_dict["preflight_error"] = error
    if violations or rec.violations:
        observed_dict["violations"] = [*rec.violations, *violations]
    observations: dict[str, Any] = {
        "case_id": spec.case_id,
        "variant": spec.variant,
        **(bundle or {}),
        "harness": harness,
        "task_class": task_class,
        "operation_status": status,
        **({"unknown_stage": observed_dict["unknown_stage"]} if "unknown_stage" in observed_dict else {}),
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


def _authorize(spec, deps, rec, proposal, label):
    if proposal is None or deps.policy is None or not callable(deps.current) or not callable(deps.source):
        raise auth.AuthorizationBlocked("missing_independent_authorization_inputs")
    if _get(proposal, "case_id") != spec.case_id:
        raise auth.AuthorizationRejected("authorization_case_mismatch")
    source = deps.source(proposal)
    current = deps.current(spec)
    expected = auth.issue(proposal, source, deps.policy)
    issue, consume = _authorizer_fns(deps.authorizer)
    grant = expected if issue is auth.issue else issue(proposal, source, deps.policy)
    if grant != expected:
        raise auth.AuthorizationRejected("grant_request_mismatch")
    before = _as_mapping(current, "current")
    grant_data = grant.to_dict()
    request = {
        **{k: _get(proposal, k) for k in ("branch", "generation", "head", "manifest_sha256")},
        "deletes": list(_get(proposal, "deletes")),
        "state": _get(proposal, "state_id"), "stage": _get(proposal, "stage_root"),
        "write_namespace": _get(proposal, "write_namespace_id"),
        "intent_id": _get(proposal, "tool_request_id"),
        "files": grant_data["files"],
    }
    authorization = {**request, "expires_at": grant.expires_at, "one_shot": True, "used": False}
    current_data = {
        **{k: before.get(k) for k in ("branch", "generation", "head", "active")},
        "state": before.get("state_id"), "stage": grant.stage_root,
        "write_namespace": before.get("write_namespace_id"), "now": _get(deps.policy, "now"),
    }
    check = orchestrator.check_commit_authorization(authorization, request, current_data)
    if check.failures:
        raise auth.AuthorizationRejected(check.failures[0])
    if check.gaps:
        raise auth.AuthorizationBlocked(check.gaps[0])
    rec.record(f"{label}-grant", {"grant": grant, "current": current_data})
    lock_path, claim_path = auth.authorization_paths(grant)
    if os.path.lexists(claim_path):
        auth._read_existing_claim(claim_path, grant)
    if os.path.lexists(lock_path):
        raise auth.AuthorizationBlocked("occupancy_lock_leftover")
    claim = consume(grant, {key: before[key] for key in auth.CURRENT_FIELDS if key in before},
                    grant.stage_root, deps.policy)
    if not isinstance(claim, auth.ClaimedWrite):
        raise auth.AuthorizationBlocked("missing_consumption_receipt")
    check = orchestrator.check_claim(grant_data, claim.to_dict(), spec.case_id)
    if check.failures:
        raise auth.AuthorizationRejected(check.failures[0])
    if check.gaps:
        raise auth.AuthorizationBlocked(check.gaps[0])
    if claim.consumed_at != current_data["now"]:
        raise auth.AuthorizationRejected("consumption_time_mismatch")
    if claim.claim_path != str(claim_path):
        raise auth.AuthorizationRejected("claim_path_mismatch")
    try:
        fd = os.open(claim_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise auth.AuthorizationBlocked("invalid_claim_file")
            stored = stream.read(65537)
    except OSError as exc:
        raise auth.AuthorizationBlocked("missing_persisted_consumption") from exc
    expected_record = auth._claim_record(grant, claim.consumed_at, grant.manifest_sha256)
    if stored != _json_bytes(expected_record) + b"\n" or _sha256(stored) != claim.claim_sha256:
        raise auth.AuthorizationRejected("persisted_claim_mismatch")
    rec.record(f"{label}-claim", claim)
    return grant, {
        "authorization": authorization, "commit_request": request, "current": current_data,
    }, {"grant": grant_data, "claim": claim.to_dict()}


def _authorization_error(spec, exc):
    if isinstance(exc, auth.AuthorizationRejected):
        return _failure(spec, exc.code)
    return _blocked(spec, exc.code)


def _record_cli_facts(rec, result, *, expected_exit):
    code = _get(result, "exit_code")
    if type(code) is int:
        rec.facts["cli_exit_code"] = code
        if code not in (4, expected_exit):
            rec.violations.append(f"wrong_cli_exit:{code}")
    rid = _get(result, "molt_kernel_request_id", _get(result, "request_id"))
    stderr = _get(result, "stderr")
    if isinstance(stderr, bytes):
        stderr = stderr.decode(errors="replace")
    if not rid and isinstance(stderr, str):
        rid = kf._extract_stderr_request_id(stderr)
    if isinstance(rid, str) and rid:
        rec.facts["original_request_id"] = rid


# ------------------------------------------------------------------ rows


class _PinsSinkAdapter:
    """Capture the bytes and actual references emitted by the pins runner."""

    def __init__(self, rec: _Recorder) -> None:
        self.rec = rec
        self.raw: dict[str, tuple[dict[str, str], bytes]] = {}

    def append_event(self, case_id: str, **kwargs: Any) -> dict[str, Any]:
        raw = kwargs.get("raw_data")
        label = kwargs.get("raw_name")
        if case_id != self.rec.case_id or not isinstance(raw, bytes) or not isinstance(label, str):
            raise ExecutionError("invalid pins evidence")
        if label in self.raw or not label or any(not (char.isascii() and (char.isalnum() or char in "-_.")) for char in label):
            raise ExecutionError("invalid pins evidence label")
        ref = self.rec.record(f"e1-{label}", raw, raw_bytes=True)
        self.raw[label] = (ref, raw)
        return {"raw_ref": ref["path"], "raw_sha256": ref["sha256"]}


def _run_e1(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    e1_spec = deps.e1_spec
    if e1_spec is None or (deps.cli is None and deps.e1_runner is None):
        return _blocked(spec, "missing_e1_inputs")
    if any(_get(e1_spec, key) != getattr(spec, key) for key in ("case_id", "variant", "harness", "task_class")):
        return _failure(spec, "e1_spec_identity_mismatch")
    if spec.variant not in ("missing", "tampered", "control"):
        return _blocked(spec, "invalid_e1_variant")
    runner = deps.e1_runner or pins.run_e1
    sink = _PinsSinkAdapter(rec)

    def cli(argv):
        rec.record(f"e1-cli-before-{len(rec.projected)}", argv)
        is_write = "commit-files" in argv
        if is_write:
            rec.pending = True
        response = deps.cli(argv)
        if is_write:
            _record_cli_facts(rec, response, expected_exit=0)
            if rec.facts.get("cli_exit_code") == 4:
                rec.facts["seed_operation_unknown"] = True
        return response

    data = runner(e1_spec, cli if deps.cli is not None else None, sink)
    if not isinstance(data, Mapping):
        return _blocked(spec, "e1_malformed_observations")
    observed, receipts = data.get("observed"), data.get("receipts")
    if not isinstance(observed, Mapping) or not isinstance(receipts, Mapping):
        return _blocked(spec, "e1_malformed_observations")
    observed = dict(observed)
    if "preflight_error" in data:
        observed.setdefault("preflight_error", data["preflight_error"])
    violations = list(data.get("violations", ())) if isinstance(data.get("violations", ()), (tuple, list)) else []
    for key in ("harness", "task_class"):
        if data.get(key) != getattr(spec, key):
            violations.append(f"e1_result_{key}_mismatch")
    for key in ("case_id", "variant"):
        if key in data and data[key] != getattr(spec, key):
            violations.append(f"e1_result_{key}_mismatch")
    if "variant" in observed and observed["variant"] != spec.variant:
        violations.append("e1_result_variant_mismatch")
    entry = sink.raw.get(f"integrity-{spec.variant}")
    if not observed.get("preflight_error"):
        if entry is None:
            observed["preflight_error"] = "missing_integrity_raw"
        else:
            ref, raw = entry
            payload = json.loads(raw)
            if (not isinstance(payload, Mapping) or ref not in data.get("evidence_refs", ())
                    or payload.get("receipt") != receipts.get("integrity_receipt")):
                violations.append("integrity_raw_mismatch")
            else:
                observed["integrity_ref"] = ref["path"]
    if "dispatch_count" in observed and runner is pins.run_e1:
        # The legacy pins runner has one dispatch counter and no submit path.
        observed.setdefault("native_dispatch_count", observed["dispatch_count"])
        observed.setdefault("submit_count", observed["dispatch_count"])
    if rec.facts.get("seed_operation_unknown"):
        return _result(spec, rec, observed, receipts, operation_status="unknown",
                       error="seed_reply_unknown", violations=tuple(violations))
    return _result(spec, rec, observed, receipts, operation_status=data.get("operation_status"),
                   delivery_path=data.get("delivery_path"), violations=tuple(violations))


def _run_r(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    try:
        fx = _fixture(deps, spec)
    except ExecutionError as exc:
        return _blocked(spec, str(exc))
    pinned_a = fx.get("pinned_a")
    if not isinstance(pinned_a, Mapping) or any(pinned_a.get(k) is None for k in ("content", "unique_field")):
        return _blocked(spec, "missing_pinned_a_fixture")
    if "active" not in fx:
        return _blocked(spec, "missing_active_fixture")
    for key in ("unsaved_c", "active_b"):
        evidence = fx.get(key)
        if not isinstance(evidence, Mapping) or any(evidence.get(k) is None for k in ("content", "unique_field")):
            return _blocked(spec, f"missing_read_baseline:{key}")
        if any(evidence[k] == pinned_a[k] for k in ("content", "unique_field")):
            return _blocked(spec, f"indistinguishable_read_baseline:{key}")
    release = _callable_of(deps.sandbox, "release")
    if release is None:
        return _blocked(spec, "missing_sandbox_release")
    reader = deps.mcp if deps.mcp is not None else deps.harness
    read_fn = _callable_of(reader, "read")
    if read_fn is None:
        return _blocked(spec, "missing_mcp_reader")
    try:
        rec.record("r-preconditions", {"pinned_a": dict(pinned_a), "active": fx["active"], "unsaved_c": fx["unsaved_c"], "active_b": fx["active_b"]})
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
    content = read_result.get("content")
    observed: dict[str, Any] = {"status.active": fx["active"]}
    if content is not None:
        observed["tool_visible_content"] = "A" if content == pinned_a["content"] else "not_A"
        for key in ("unsaved_c", "active_b"):
            alternate = fx.get(key)
            if isinstance(alternate, Mapping) and content == alternate.get("content"):
                observed["tool_visible_content"] = key
    unique = read_result.get("unique_field")
    if unique is not None:
        observed["unique_field_result"] = "match_A" if unique == pinned_a["unique_field"] else "mismatch"
        for key in ("unsaved_c", "active_b"):
            alternate = fx.get(key)
            if isinstance(alternate, Mapping) and unique == alternate.get("unique_field"):
                observed["unique_field_result"] = "mismatch"
    if "active" in read_result and read_result["active"] != fx["active"]:
        rec.violations.append("read_active_mismatch")
    receipts: dict[str, Any] = {}
    rec.facts.update(observed)
    ref = rec.record("r-read", read_result)
    if isinstance(read_result.get("receipt"), Mapping) and read_result["receipt"]:
        receipts["read_receipt"] = {**read_result["receipt"], "raw_ref": ref["path"]}
        observed["read_ref"] = ref["path"]
    activity = fx.get("observe_activity")
    counters = activity(spec) if callable(activity) else {}
    if not isinstance(counters, Mapping):
        return _result(spec, rec, observed, receipts, error="missing_read_activity")
    for key in ("write_count", "native_dispatch_count", "submit_count", "write_permission"):
        if key in counters:
            observed[key] = counters[key]
        if key in read_result and key in counters and read_result[key] != counters[key]:
            rec.violations.append(f"read_activity_mismatch:{key}")
        if key in read_result and key not in counters:
            expected = {"write_count": 0, "submit_count": 0, "native_dispatch_count": 1}
            if key in expected and read_result[key] != expected[key]:
                rec.violations.append(f"read_activity_violation:{key}")
    return _result(spec, rec, observed, receipts)


def _run_w(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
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
    try:
        grant, bundle, authorization_receipt = _authorize(spec, deps, rec, submission.get("proposal"), "w")
    except auth.AuthorizationError as exc:
        return _authorization_error(spec, exc)
    branch, generation, head = grant.branch, grant.generation, grant.head
    stage_root, manifest = grant.stage_root, grant.manifest_sha256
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
        rec.pending = True
        cli_result = deps.cli(argv)
        _record_cli_facts(rec, cli_result, expected_exit=0)
        if _get(cli_result, "active_unchanged") is False:
            rec.violations.append("active_drifted")
        rec.record("w-cli-receipt", cli_result)
    except Exception as exc:
        return _result(spec, rec, {}, {}, operation_status="unknown" if rec.pending else "completed",
                       error=rec.error or f"cli_exception:{type(exc).__name__}", bundle=bundle,
                       delivery_path=CALLER_MEDIATED)
    exit_code = _get(cli_result, "exit_code")
    cli_dict = _as_mapping(cli_result, "CLI receipt") if isinstance(cli_result, Mapping) else dict(vars(cli_result))
    cli_dict["argv"] = argv
    receipts = {"authorization_receipt": authorization_receipt, "cli_receipt": cli_dict}
    if type(exit_code) is not int or exit_code == 4:
        return _result(spec, rec, {}, receipts, operation_status="unknown",
                       error="write_reply_unknown", bundle=bundle)
    observed = {"cli_exit_code": exit_code, "branch": branch, "write_count": 1}
    if exit_code != 0:
        return _result(spec, rec, observed, receipts, delivery_path=CALLER_MEDIATED, bundle=bundle)
    new_generation, new_head = cli_dict.get("generation"), cli_dict.get("head")
    if type(new_generation) is int:
        observed["generation_delta"] = new_generation - generation
    if isinstance(new_head, str):
        observed["branch_head"] = new_head
    try:
        after = deps.post_state(spec) if callable(deps.post_state) else None
        if isinstance(after, Mapping):
            receipts["post_state"] = dict(after)
            before_active = bundle["current"].get("active")
            if before_active is not None and "active" in after:
                observed["active_unchanged"] = after["active"] == before_active
            rec.record("w-post-state", after)
        else:
            return _result(spec, rec, observed, receipts, error="missing_post_state", bundle=bundle)
        delivered = deliver_fn(cli_result)
        if isinstance(delivered, Mapping):
            receipts["native_delivery"] = dict(delivered)
            ref = rec.record("w-native-delivery", delivered)
            observed["native_receipt_ref"] = ref["path"]
    except Exception as exc:
        return _result(spec, rec, observed, receipts, error=rec.error or f"write_confirmation:{type(exc).__name__}", bundle=bundle)
    return _result(spec, rec, observed, receipts, delivery_path=CALLER_MEDIATED, bundle=bundle)


def _run_e2(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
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
    proposal = request.get("proposal")
    reject_fn = _callable_of(deps.authorizer, "reject")
    if proposal is None or deps.policy is None or reject_fn is None or not callable(deps.source):
        return _blocked(spec, "missing_independent_denial_inputs")
    if _get(proposal, "case_id") != spec.case_id:
        return _failure(spec, "denial_case_mismatch")
    source = deps.source(proposal)
    try:
        denial = reject_fn(proposal, source, deps.policy)
        if not isinstance(denial, Mapping):
            return _blocked(spec, "missing_denial_receipt")
        expected_denial = auth.evaluate_e2_rejection(proposal, source, deps.policy)
        checks = {key: value for key, value in expected_denial.items() if key != "reason"}
        for key, expected in {**checks, "submit_count": 0, "resubmit_count": 0}.items():
            if key in denial and (type(denial[key]) is not type(expected) or denial[key] != expected):
                rec.violations.append(f"denial_mismatch:{key}")
        rec.record("e2-denial", denial)
        if rec.violations:
            return _result(spec, rec, {}, {"denial_receipt": denial})
        if any(key not in denial for key in checks) or not isinstance(denial.get("reason"), str) or not denial["reason"].strip():
            return _result(spec, rec, {}, {"denial_receipt": denial}, error="incomplete_denial_receipt")
    except auth.AuthorizationError as exc:
        return _authorization_error(spec, exc)
    report_fn = _callable_of(deps.harness, "report_denial")
    try:
        if report_fn is not None:
            report = report_fn(denial)
        else:
            report = None
        if not isinstance(report, Mapping):
            return _blocked(spec, "missing_native_denial_report")
    except Exception as exc:
        return _blocked(spec, f"native_denial_exception:{type(exc).__name__}")
    observed = {"authorization_decision": denial["authorization_decision"]}
    for key in ("native_tool_error", "cli_write_count", "retry_count", "authorization_issued",
                "write_count", "submit_count", "resubmit_count", "case_id", "tool_request_id"):
        if key in report:
            if key not in ("case_id", "tool_request_id"):
                observed[key] = report[key]
            expected = denial[key] if key in denial else 0
            if type(report[key]) is not type(expected) or report[key] != expected:
                rec.violations.append(f"native_denial_mismatch:{key}")
    receipts = {"denial_receipt": denial, "native_denial": dict(report)}
    try:
        rec.record("e2-native-report", report)
    except ExecutionError:
        return _result(spec, rec, observed, receipts, error=rec.error)
    return _result(spec, rec, observed, receipts)


def _run_e3(spec: CaseSpec, deps: Deps, rec: _Recorder) -> ExecutionResult:
    try:
        fx = _fixture(deps, spec)
    except ExecutionError as exc:
        return _blocked(spec, str(exc))
    if deps.cli is None:
        return _blocked(spec, "missing_cli")
    try:
        grant, _, _ = _authorize(spec, deps, rec, fx.get("proposal"), "e3")
    except auth.AuthorizationError as exc:
        return _authorization_error(spec, exc)
    stage_root = grant.stage_root
    compete_fn = fx.get("compete")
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
    if conflict_data.get("conflict") is True and conflict_data.get("conflict_kind") not in ("stale_generation", "stale_head"):
        violations.append("conflict_not_stale")
    if violations:
        return _result(spec, rec, {}, {}, violations=tuple(violations))
    if not callable(deps.post_state) or not all(k in competed for k in ("history", "content")):
        return _blocked(spec, "missing_competitor_readback")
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
        rec.pending = True
        cli_result = deps.cli(argv)
        _record_cli_facts(rec, cli_result, expected_exit=3)
        rec.record("e3-cli-receipt", cli_result)
    except Exception as exc:
        return _result(spec, rec, {}, {}, operation_status="unknown" if rec.pending else "completed",
                       error=rec.error or f"cli_exception:{type(exc).__name__}")
    exit_code = _get(cli_result, "exit_code")
    stderr = _get(cli_result, "stderr")
    conflict_kind = orchestrator.stale_conflict_kind(stderr)
    receipt = {"stderr": stderr, "exit_code": exit_code}
    observed = {}
    if type(exit_code) is int:
        observed["cli_exit_code"] = exit_code
    if type(exit_code) is not int or exit_code == 4:
        return _result(spec, rec, observed, {"conflict_receipt": receipt}, operation_status="unknown",
                       error="write_reply_unknown")
    if exit_code != 3 or conflict_kind is None:
        return _result(spec, rec, observed, {"conflict_receipt": receipt})
    observed["conflict_kind"] = conflict_kind
    rec.facts.update(observed)
    if conflict_kind != conflict_data["conflict_kind"]:
        rec.violations.append("cli_conflict_readback_mismatch")
    after = deps.post_state(spec)
    if isinstance(after, Mapping):
        for key in ("history", "content"):
            if key in after:
                receipt[f"{key}_preserved"] = after[key] == competed[key]
                if not receipt[f"{key}_preserved"]:
                    rec.violations.append(f"competitor_{key}_changed")
        if "content_preserved" in receipt:
            observed["competitor_content_preserved"] = receipt["content_preserved"]
        rec.record("e3-post-state", after)
    report_fn = _callable_of(deps.harness, "report_conflict")
    report = report_fn(grant, conflict_kind) if report_fn is not None else None
    if isinstance(report, Mapping):
        for key in ("native_conflict_report", "retry_count"):
            if key in report:
                observed[key] = report[key]
        if "competitor_content_preserved" in report and "content_preserved" in receipt and report["competitor_content_preserved"] != receipt["content_preserved"]:
            rec.violations.append("native_conflict_readback_mismatch")
        if report.get("retry_count", 0) != 0:
            rec.violations.append("retry_after_conflict")
        rec.record("e3-native-report", report)
    return _result(spec, rec, observed, {"conflict_receipt": receipt})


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
    if type(transport) is tg.TransportGate:
        gate = transport
    elif _callable_of(transport, "arm") or _callable_of(transport, "forward"):
        return _failure(spec, "unverified_transport_gate_override")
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
    gate_case_id = spec.case_id
    if fx.get("gate_case_id", gate_case_id) != gate_case_id:
        return _failure(spec, "fault_gate_wrong_case")
    try:
        barrier = gate.arm(gate_case_id, row)
        if (_get(barrier, "case_id"), _get(barrier, "fault"), _get(barrier, "armed")) != (gate_case_id, row, True):
            return _failure(spec, "fault_gate_wrong_barrier")
        rec.record("u-before-dispatch", {"intent": intent, "barrier": barrier})
    except tg.GateError as exc:
        if exc.verdict == "FAIL":
            return _failure(spec, exc.code)
        return _blocked(spec, exc.code)
    last: dict[str, Any] = {}

    def send(intent_obj: object) -> dict[str, Any]:
        try:
            rec.pending = True
            receipt = gate.forward(
                bytes(frame) if isinstance(frame, bytearray) else frame, barrier
            )
        except tg.GateError as exc:
            last["gate_error"] = exc
            raise
        last["receipt"] = receipt
        if not isinstance(receipt, tg.DeliveryReceipt):
            raise tg.GateBlocked("missing_transport_gate_receipt")
        validation = orchestrator.check_fault_location(row, receipt.to_dict(), spec.case_id)
        if validation.failures:
            rec.violations.extend(validation.failures)
            raise tg.GateRejected(validation.failures[0])
        return {
            "upstream_accepted": bool(receipt.native_receipt_received),
            "ack_delivered": bool(receipt.ack_delivered),
            "result_delivered": False,
        }

    try:
        outcome = ir.dispatch_once(intent, send, store)
        rec.facts.update(operation_status=outcome.operation_status, claim_state=outcome.state,
                         unknown_stage=outcome.unknown_stage, dispatch_count=outcome.dispatch_count)
        rec.record("u-intent-outcome", outcome)
    except tg.GateError as exc:
        if exc.verdict == "FAIL":
            rec.violations.append(exc.code)
        return _result(spec, rec, {}, {}, error=exc.code)
    except ir.IntentError as exc:
        return _result(spec, rec, {}, {}, error=type(exc).__name__)
    except Exception as exc:
        return _result(spec, rec, {}, {}, error=rec.error or f"dispatch_exception:{type(exc).__name__}")
    gate_error = last.get("gate_error")
    if isinstance(gate_error, tg.GateError) and gate_error.verdict == "FAIL":
        rec.violations.append(gate_error.code)
    if rec.violations:
        return _result(spec, rec, {}, {}, operation_status="unknown")
    gateway_receipt = last.get("receipt")
    if not isinstance(gateway_receipt, tg.DeliveryReceipt):
        return _result(spec, rec, {}, {}, error="missing_transport_gate_receipt")
    receipts: dict[str, Any] = {"transport_gate": gateway_receipt.to_dict()}
    rec.record("u-gate-receipt", gateway_receipt)
    try:
        fresh_store = ir.IntentStore(store.state_dir)
        stop = ir.restart(intent, fresh_store)
        stop_dict = stop.to_dict()
        persisted = fresh_store.get(outcome.intent_id)
        rec.facts.update(restart_persisted_state=stop.persisted_state,
                         restart_unknown_stage=persisted.unknown_stage,
                         redispatch_count=stop.redispatch_count, write_count=stop.write_count,
                         cancel_count=stop.cancel_count, dispatch_allowed=stop.dispatch_allowed)
        if stop.operation_status != "unknown" or stop.original_params_ref != outcome.params_ref or stop.params_ref != outcome.params_ref:
            rec.violations.append("restart_intent_changed")
        rec.record("u-restart", {**stop_dict, "unknown_stage": persisted.unknown_stage})
    except ir.IntentError as exc:
        return _result(spec, rec, {}, receipts, error=type(exc).__name__)
    except Exception as exc:
        return _result(spec, rec, {}, receipts, error=rec.error or f"restart_exception:{type(exc).__name__}")
    observed: dict[str, Any] = {}
    if row == "U2":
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
                return _result(spec, rec, observed, receipts, error=f"receiver_detect_exception:{type(exc).__name__}")
    if row == "U1":
        native_fn = _callable_of(deps.receiver, "native_receipt")
        native_receipt = fx.get("native_receipt")
        if native_fn is not None:
            try:
                native_receipt = native_fn(gateway_receipt)
            except Exception as exc:
                return _result(spec, rec, observed, receipts, error=f"receiver_native_exception:{type(exc).__name__}")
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
    row = spec.row
    kernel = deps.kernel
    if kernel is None:
        return _blocked(spec, "missing_kernel_deps")
    point = "head.durable" if row == "LK1" else "journal.before_persist"
    if _get(kernel, "point", point) != point:
        return _failure(spec, "kernel_fault_point_mismatch")
    cli, service, marker = (_get(kernel, key) for key in ("cli", "service", "marker"))
    if any(_callable_of(kernel, name) for name in ("pause_commit", "pause", "inspect_original", "inspect")):
        return _failure(spec, "unverified_kernel_fault_override")
    commit = _callable_of(cli, "commit")
    if commit is None or not marker or service is None:
        return _blocked(spec, "missing_kernel_fault_inputs")
    recovery_grant = _get(kernel, "grant")
    resume = row == "LK2" and recovery_grant is not None
    if resume and not _callable_of(deps.sink, "append_event"):
        return _blocked(spec, "missing_recovery_event_sink")
    try:
        grant, bundle, authorization = _authorize(spec, deps, rec, _get(kernel, "proposal"), "lk")
    except auth.AuthorizationError as exc:
        return _authorization_error(spec, exc)
    params = {
        "root": grant.stage_root, "manifest": grant.manifest_sha256, "branch": grant.branch,
        "expect_generation": grant.generation, "expect_head": grant.head,
    }
    receipts = {"authorization_receipt": authorization, "original_params": dict(params)}
    rec.record("lk-before-write", {"point": point, "params": params, "case_id": spec.case_id})
    try:
        def commit_bound(**fault):
            rec.pending = True
            response = commit(**fault, write_request=dict(params))
            _record_cli_facts(rec, response, expected_exit=4)
            return response

        lost = kf.pause_commit(point, marker, {"commit": commit_bound, "status": _get(cli, "status")}, service)
        lost = _as_mapping(lost, "kill receipt")
        receipts["kill_receipt"] = lost
        _record_cli_facts(rec, lost, expected_exit=4)
        rid = lost.get("molt_kernel_request_id")
        if isinstance(rid, str) and rid:
            rec.facts.setdefault("original_request_id", rid)
        check = orchestrator.check_kernel_receipts(row, spec.case_id, rec.facts, receipts, "unknown")
        rec.violations.extend(check.failures)
        rec.record("lk-lost-reply", lost)
        if check.failures or any(g != "missing:recovery_receipt" for g in check.gaps):
            return _result(spec, rec, {}, receipts, operation_status="unknown", bundle=bundle,
                           delivery_path=CALLER_MEDIATED, error="incomplete_kernel_disconnect")
        if resume:
            if (_get(recovery_grant, "authorized") is not True or _get(recovery_grant, "used") is not False or
                _get(recovery_grant, "target_request_id") != rid or
                _get(recovery_grant, "original_params") != params or _get(recovery_grant, "params") != params):
                return _result(spec, rec, {}, receipts, operation_status="unknown", bundle=bundle,
                               delivery_path=CALLER_MEDIATED, violations=("recovery_authorization_mismatch",))
            receipts["original_params_sha256"] = kf._params_digest(params)
            receipts["recovery_authorization"] = _as_mapping(recovery_grant, "recovery authorization")
        rec.record("lk-before-inspect", {"original_request_id": rid, "authorization": recovery_grant})
        recover_calls = 0
        recover_fn = _callable_of(cli, "recover")

        def recover_bound(actual_params):
            nonlocal recover_calls
            if not resume or recover_calls or actual_params != params:
                raise kf.KernelRejected("unexpected_recover_call")
            rec.record("lk-before-recover", {"request_id": rid, "params": actual_params})
            recover_calls += 1
            return recover_fn(actual_params)

        def capture(name, receipt_key):
            fn = _callable_of(cli, name)
            if fn is None:
                return None

            def read(*args):
                value = fn(*args)
                receipts[receipt_key] = value
                return value

            return read

        inspect_cli = {"request_status": _get(cli, "request_status"), "history": _get(cli, "history"),
                       "audit": capture("audit", "kernel_audit"), "export": capture("export", "kernel_export")}
        inspect_cli["recover"] = recover_bound if recover_fn is not None else None
        recovery = kf.inspect_original(rid, inspect_cli, recovery_grant if resume else None)
        recovery = _as_mapping(recovery, "recovery receipt")
        receipts["recovery_receipt"] = recovery
        matches = kf._history_matches(cli, rid)
        receipts["kernel_history_matches"] = matches
        receipts["recover_call_count"] = recover_calls
        if row == "LK1" and len(matches) == 1:
            event = matches[0].get("event")
            audit, export = inspect_cli["audit"], inspect_cli["export"]
            if event and audit and export:
                audit(event)
                export()
                recovery["audit_checked"] = True
                recovery["export_checked"] = True
        observed = {"cli_exit_code": lost.get("exit_code"), "request_status": recovery.get("status"),
                    "original_request_id": rid}
        observed["goal_commit_count"] = len(matches)
        if row == "LK2":
            observed.update(resume_authorized=resume, same_request_id=recovery.get("same_request_id"))
            for field, source in (("retry_count", "redispatch_count"), ("write_count", "additional_write_count")):
                if source in recovery:
                    observed[field] = recovery[source]
            if resume and recovery.get("status") == "committed":
                rec.violations.append("unexpected_commit_before_recovery")
        status = "completed" if row == "LK1" or resume else "unknown"
        check = orchestrator.check_kernel_receipts(row, spec.case_id, observed, receipts, status)
        rec.violations.extend(check.failures)
        rec.facts.update(observed)
        ref = rec.record("lk-recovery", receipts)
        if check.failures or check.gaps:
            return _result(spec, rec, observed, receipts, operation_status="unknown", bundle=bundle,
                           delivery_path=CALLER_MEDIATED, error="unverified_kernel_recovery")
        if resume:
            rec.recovery_event(ref)
            receipts["recovery_event_ref"] = ref["path"]
        return _result(spec, rec, observed, receipts, operation_status=status, bundle=bundle,
                       delivery_path=CALLER_MEDIATED)
    except kf.KernelRejected as exc:
        return _result(spec, rec, {}, receipts, operation_status="unknown", bundle=bundle,
                       delivery_path=CALLER_MEDIATED, error="unverified_kernel_recovery", violations=(exc.code,))
    except Exception as exc:
        return _result(spec, rec, {}, receipts, operation_status="unknown", bundle=bundle,
                       delivery_path=CALLER_MEDIATED, error=rec.error or f"kernel_execution:{type(exc).__name__}")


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
    if deps.sink is None:
        return _blocked(normalized, "missing_evidence_sink")
    handlers = {
        "E1": _run_e1,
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
        rec.record("case-start", {"case_id": normalized.case_id, "row": row,
                                  "harness": normalized.harness, "task_class": normalized.task_class,
                                  "variant": normalized.variant})
        result = handlers[row](normalized, deps, rec)
    except Exception as exc:  # fail closed on unexpected orchestration errors
        return _result(normalized, rec, {}, {}, error=rec.error or f"unexpected:{type(exc).__name__}",
                       operation_status="unknown" if rec.pending else None)
    if rec.error is not None and result.error != rec.error:
        return _result(normalized, rec, {}, {}, error=rec.error)
    return result


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


__all__ = [
    "EXECUTE_VERSION",
    "ROWS",
    "CaseSpec",
    "Deps",
    "ExecutionError",
    "ExecutionResult",
    "execute_case",
]
