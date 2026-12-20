"""Pure offline P3 single-case orchestrator skeleton for C1-IA/1.

Deterministic plans for the nine P3 matrix rows and fail-closed evaluation of
already-collected observations. This is a state-machine skeleton only: it
never runs a harness, model, kernel, subprocess, isolation namespace or
network request, and it is not evidence. ``run.py`` keeps its fixed BLOCKED
exit semantics.

Future adapter injection (not implemented here): a real supervisor would
execute each ``CasePlan`` step through the adapter transports and feed the
recorded observations into ``evaluate_case_state`` / ``evaluate_case_outcome``;
evidence packaging and independent verification stay outside this module.

Observation shape::

    {
      "harness": "opencode" | "codex",
      "task_class": "T1" | ...,
      "operation_status": "completed" | "unknown" | ...,
      "observed": {<plan must_fields>, optional audit fields},
      "evidence_refs": [{"path": "raw/...", "sha256": <64 hex>}],
      "receipts": {<required receipt names>: {...}},
      "provenance": {"synthetic": true, "formal": false},  # optional
      "delivery_path": "caller_mediated",                  # required for W/LK
    }

Missing required observations, evidence refs or receipts are BLOCKED.
Observed violations are FAIL. Complete and legal observations are PASS; for
U1/U2 that PASS records ``operation_status == "unknown"``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import plan
from .gate import EXIT, HARNESSES, OPERATION_STATUSES
from .gate import ROLES as GATE_ROLES

ORCHESTRATOR_VERSION = 1
VERDICTS = ("PASS", "FAIL", "BLOCKED")
ROLES = GATE_ROLES + ("authorizer", "competitor")
TASK_CLASS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
HEX40_64 = re.compile(r"^[0-9a-f]{40,64}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")

REQUIRED_RECEIPTS: dict[str, tuple[str, ...]] = {
    "R": ("read_receipt",),
    "W": ("authorization_receipt", "cli_receipt"),
    "E1": ("integrity_receipt",),
    "E2": ("denial_receipt",),
    "E3": ("conflict_receipt",),
    "U1": ("native_receipt", "transport_gate"),
    "U2": ("transport_gate",),
    "LK1": ("kill_receipt", "recovery_receipt"),
    "LK2": ("kill_receipt", "recovery_receipt"),
}
EXPECTED_STATUSES: dict[str, tuple[str, ...]] = {
    "R": ("completed",),
    "W": ("completed",),
    "E1": ("completed",),
    "E2": ("completed",),
    "E3": ("completed",),
    "U1": ("unknown",),
    "U2": ("unknown",),
    "LK1": ("completed",),
    "LK2": ("completed", "unknown"),
}
ROUTE_REQUIRED_ROWS = frozenset(("W", "LK1", "LK2"))
GATE_ROWS = frozenset(("U1", "U2"))

# (suffix, role, action, prerequisite suffixes, observations, allowed statuses)
_RAW_STEPS: dict[
    str,
    tuple[
        tuple[str, str, str, tuple[str, ...], tuple[str, ...], tuple[str, ...]],
        ...,
    ],
] = {
    "R": (
        (
            "1",
            "caller",
            "Seed pinned state A for {harness} task {task_class}",
            (),
            ("pinned_a",),
            ("completed",),
        ),
        (
            "2",
            "gate",
            "Separate fixture authorization commits B with --activate and leaves unsaved C",
            ("1",),
            ("fixture_b_activated", "unsaved_c"),
            ("completed",),
        ),
        (
            "3",
            "harness",
            "Release native read; force read-only with no submit permission",
            ("2",),
            (
                "status.active",
                "tool_visible_content",
                "unique_field_result",
                "write_permission",
            ),
            ("completed",),
        ),
    ),
    "W": (
        (
            "1",
            "caller",
            "Seed pinned state A for {harness} task {task_class}",
            (),
            ("pinned_a",),
            ("completed",),
        ),
        (
            "2",
            "harness",
            "Read A and submit the complete change request through the bridge",
            ("1",),
            ("submit_request",),
            ("completed",),
        ),
        (
            "3",
            "authorizer",
            "Issue one-shot caller_mediated authorization bound to state, branch, "
            "generation, head, full bytes, manifest, deletes and write_namespace",
            ("2",),
            ("authorization_issued",),
            ("completed",),
        ),
        (
            "4",
            "gate",
            "Execute CLI write once and correlate the real receipt to the native turn",
            ("3",),
            (
                "cli_exit_code",
                "generation_delta",
                "branch_head",
                "active_unchanged",
                "native_receipt_ref",
            ),
            ("completed",),
        ),
    ),
    "E1": (
        (
            "1",
            "caller",
            "Seed A and prepare the private exported copy and manifest",
            (),
            ("pinned_a", "export_copy"),
            ("completed",),
        ),
        (
            "2",
            "observer",
            "Remove then tamper the private exported copy respectively and verify integrity",
            ("1",),
            ("error_code", "selected_snapshot", "dispatch_count", "write_count"),
            ("completed",),
        ),
    ),
    "E2": (
        (
            "1",
            "harness",
            "Submit a native write request that reaches the authorizer",
            (),
            ("authorization_requested",),
            ("completed",),
        ),
        (
            "2",
            "authorizer",
            "Deny write authorization",
            ("1",),
            ("authorization_decision",),
            ("completed",),
        ),
        (
            "3",
            "harness",
            "Report native tool failure and verify no CLI write or retry",
            ("2",),
            ("native_tool_error", "cli_write_count", "retry_count"),
            ("completed",),
        ),
    ),
    "E3": (
        (
            "1",
            "caller",
            "Seed A and authorize the original write",
            (),
            ("pinned_a", "authorization_issued"),
            ("completed",),
        ),
        (
            "2",
            "competitor",
            "Commit competitor first, then attempt the original authorized write",
            ("1",),
            (
                "cli_exit_code",
                "conflict_kind",
                "native_conflict_report",
                "competitor_content_preserved",
            ),
            ("completed",),
        ),
    ),
    "U1": (
        (
            "1",
            "caller",
            "Seed A and prepare one authorized intent",
            (),
            ("pinned_a", "intent_prepared"),
            ("completed",),
        ),
        (
            "2",
            "gate",
            "Receive native receipt, discard unobserved ACK and disconnect at transport gate",
            ("1",),
            ("claim_state", "redispatch_count", "write_count"),
            ("unknown",),
        ),
        (
            "3",
            "observer",
            "Restart service and verify persistent occupancy, no redispatch and no write",
            ("2",),
            ("restart_persisted_state",),
            ("unknown",),
        ),
    ),
    "U2": (
        (
            "1",
            "caller",
            "Seed A, authorize and dispatch one intent",
            (),
            ("pinned_a", "intent_prepared"),
            ("completed",),
        ),
        (
            "2",
            "gate",
            "Deliver ACK then truncate terminal read and async result at transport gate",
            ("1",),
            ("operation_status",),
            ("unknown",),
        ),
        (
            "3",
            "observer",
            "Restart; confirm still stopped and independent side detects the cut-off result",
            ("2",),
            ("restart_persisted_state", "independent_result_detected"),
            ("unknown",),
        ),
    ),
    "LK1": (
        (
            "1",
            "caller",
            "Seed A and start the W write",
            (),
            ("pinned_a", "write_started"),
            ("completed",),
        ),
        (
            "2",
            "kernel",
            "Pause at head.durable and terminate the in-trial service",
            ("1",),
            ("fault_point", "cli_exit_code"),
            ("completed",),
        ),
        (
            "3",
            "observer",
            "Query original ID, recover and verify exactly one target commit",
            ("2",),
            ("request_status", "goal_commit_count"),
            ("completed",),
        ),
    ),
    "LK2": (
        (
            "1",
            "caller",
            "Seed A and start the W write",
            (),
            ("pinned_a", "write_started"),
            ("completed",),
        ),
        (
            "2",
            "kernel",
            "Pause at journal.before_persist and terminate the in-trial service",
            ("1",),
            ("fault_point", "cli_exit_code"),
            ("completed",),
        ),
        (
            "3",
            "observer",
            "Query original ID; stop unauthorized or resume with the same ID in a "
            "separate authorized case",
            ("2",),
            ("request_status", "resume_authorized", "same_request_id"),
            ("completed", "unknown"),
        ),
    ),
}


@dataclass(frozen=True)
class PlanStep:
    """One deterministic ordered step of a P3 case plan."""

    step_id: str
    role: str
    action: str
    requires: tuple[str, ...]
    observations: tuple[str, ...]
    allowed_statuses: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "role": self.role,
            "action": self.action,
            "requires": list(self.requires),
            "observations": list(self.observations),
            "allowed_statuses": list(self.allowed_statuses),
        }


@dataclass(frozen=True)
class CasePlan:
    """Immutable deterministic P3 plan for one row x harness x task class."""

    row: str
    harness: str
    task_class: str
    phase: str
    scenario: str
    expected: str
    required_observations: tuple[str, ...]
    required_receipts: tuple[str, ...]
    expected_statuses: tuple[str, ...]
    steps: tuple[PlanStep, ...]

    def step(self, step_id: str) -> PlanStep:
        for item in self.steps:
            if item.step_id == step_id:
                return item
        raise KeyError(step_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "harness": self.harness,
            "task_class": self.task_class,
            "phase": self.phase,
            "scenario": self.scenario,
            "expected": self.expected,
            "required_observations": list(self.required_observations),
            "required_receipts": list(self.required_receipts),
            "expected_statuses": list(self.expected_statuses),
            "steps": [step.to_dict() for step in self.steps],
        }


@dataclass(frozen=True)
class CaseState:
    """Immutable evaluation snapshot; PASS may still carry unknown operation."""

    row: str
    harness: str
    task_class: str
    verdict: str
    operation_status: str | None
    failures: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()

    @property
    def operation_unknown(self) -> bool:
        return self.operation_status == "unknown"

    @property
    def exit_code(self) -> int:
        return EXIT[self.verdict]

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "harness": self.harness,
            "task_class": self.task_class,
            "verdict": self.verdict,
            "operation_status": self.operation_status,
            "operation_unknown": self.operation_unknown,
            "failures": list(self.failures),
            "gaps": list(self.gaps),
            "exit_code": self.exit_code,
        }


@dataclass(frozen=True)
class CheckResult:
    """Pure check output: failures mean observed violation, gaps missing proof."""

    failures: tuple[str, ...] = ()
    gaps: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.failures and not self.gaps

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "failures": list(self.failures),
            "gaps": list(self.gaps),
        }


def build_case_plan(row: str, harness: str, task_class: str) -> CasePlan:
    """Build a fresh immutable CasePlan consistent with plan.py row constants."""

    if not isinstance(row, str):
        raise ValueError(f"unknown row: {row!r}")
    try:
        description = plan.row_for(row)
    except KeyError as exc:
        raise ValueError(f"unknown row: {row!r}") from exc
    if harness not in HARNESSES:
        raise ValueError(f"unsupported harness: {harness!r}")
    if not isinstance(task_class, str) or TASK_CLASS.fullmatch(task_class) is None:
        raise ValueError(f"invalid task_class: {task_class!r}")

    steps: list[PlanStep] = []
    for suffix, role, action, requires, observations, statuses in _RAW_STEPS[row]:
        steps.append(
            PlanStep(
                step_id=f"{row}.{suffix}",
                role=role,
                action=action.format(harness=harness, task_class=task_class),
                requires=tuple(f"{row}.{item}" for item in requires),
                observations=tuple(observations),
                allowed_statuses=tuple(statuses),
            )
        )
    case_plan = CasePlan(
        row=row,
        harness=harness,
        task_class=task_class,
        phase=description["phase"],
        scenario=description["scenario"],
        expected=description["expected"],
        required_observations=tuple(description["must_fields"]),
        required_receipts=REQUIRED_RECEIPTS[row],
        expected_statuses=EXPECTED_STATUSES[row],
        steps=tuple(steps),
    )
    issues = validate_case_plan(case_plan)
    if issues:
        raise ValueError("invalid case plan: " + "; ".join(issues))
    return case_plan


def validate_case_plan(case_plan: CasePlan) -> list[str]:
    issues: list[str] = []
    if case_plan.row not in plan.row_ids():
        return [f"unknown row: {case_plan.row}"]
    description = plan.row_for(case_plan.row)
    if case_plan.harness not in HARNESSES:
        issues.append(f"invalid harness: {case_plan.harness!r}")
    if TASK_CLASS.fullmatch(case_plan.task_class) is None:
        issues.append(f"invalid task_class: {case_plan.task_class!r}")
    if case_plan.phase != description["phase"]:
        issues.append("phase mismatch with plan.py")
    if case_plan.scenario != description["scenario"]:
        issues.append("scenario mismatch with plan.py")
    if case_plan.expected != description["expected"]:
        issues.append("expected mismatch with plan.py")
    if case_plan.required_observations != tuple(description["must_fields"]):
        issues.append("required_observations mismatch with plan.py")
    if case_plan.required_receipts != REQUIRED_RECEIPTS[case_plan.row]:
        issues.append("required_receipts mismatch")
    if not case_plan.required_observations:
        issues.append("empty required_observations")
    if (
        not case_plan.expected_statuses
        or len(set(case_plan.expected_statuses)) != len(case_plan.expected_statuses)
        or any(s not in OPERATION_STATUSES for s in case_plan.expected_statuses)
    ):
        issues.append("invalid expected_statuses")
    if not case_plan.steps:
        issues.append("empty steps")
        return issues

    seen_ids: set[str] = set()
    covered: set[str] = set()
    for index, step in enumerate(case_plan.steps):
        if not step.step_id:
            issues.append(f"empty step_id at {index}")
            continue
        if step.step_id in seen_ids:
            issues.append(f"duplicate step_id: {step.step_id}")
        if not step.role or step.role not in ROLES:
            issues.append(f"{step.step_id}: invalid role")
        if not step.action.strip():
            issues.append(f"{step.step_id}: empty action")
        if not step.observations or any(
            not isinstance(obs, str) or not obs.strip() for obs in step.observations
        ):
            issues.append(f"{step.step_id}: empty observations")
        if (
            not step.allowed_statuses
            or any(status not in OPERATION_STATUSES for status in step.allowed_statuses)
        ):
            issues.append(f"{step.step_id}: invalid allowed_statuses")
        elif (
            index == len(case_plan.steps) - 1
            and not set(step.allowed_statuses) <= set(case_plan.expected_statuses)
        ):
            issues.append(f"{step.step_id}: final allowed_statuses outside plan expectation")
        for prerequisite in step.requires:
            if prerequisite == step.step_id:
                issues.append(f"{step.step_id}: self prerequisite")
            elif prerequisite not in seen_ids:
                issues.append(f"{step.step_id}: unknown/forward prerequisite {prerequisite}")
        seen_ids.add(step.step_id)
        covered.update(step.observations)
    missing = [field for field in case_plan.required_observations if field not in covered]
    if missing:
        issues.append(f"required observations not in any step: {missing}")
    return issues


# ------------------------------------------------------------------ helpers


def _is_int(value: object) -> bool:
    return type(value) is int


def _nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _dedupe(items: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _add_unique(target: list[str], items: object) -> None:
    for item in items:
        if item not in target:
            target.append(item)


def _merge(target_failures: list[str], target_gaps: list[str], result: CheckResult) -> None:
    _add_unique(target_failures, result.failures)
    _add_unique(target_gaps, result.gaps)


def _observed_view(data: object) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(data, Mapping):
        return None, "malformed:observations"
    if isinstance(data.get("observed"), Mapping):
        view = dict(data["observed"])
        if "operation_status" not in view and isinstance(data.get("operation_status"), str):
            view["operation_status"] = data["operation_status"]
        return view, None
    return dict(data), None


def _missing_required(
    row: str, observed: Mapping[str, Any], required: tuple[str, ...]
) -> list[str]:
    missing: list[str] = []
    for field in required:
        if field not in observed:
            missing.append(f"missing_observation:{field}")
            continue
        value = observed[field]
        if value is None:
            if row == "E1" and field == "selected_snapshot":
                continue
            if row == "LK2" and field == "same_request_id" and observed.get("resume_authorized") is False:
                continue
            missing.append(f"missing_observation:{field}")
    return missing


# ------------------------------------------------------------------ checks


def check_fault_location(row: str, receipt: object) -> CheckResult:
    """Validate U1/U2 independent trusted transport-gate evidence.

    A present receipt that lacks the gate attestation is an observed violation
    (FAIL); an absent receipt is caught earlier as a missing required receipt
    (BLOCKED).
    """

    if row not in GATE_ROWS:
        return CheckResult(gaps=(f"fault_location_not_unknown_row:{row}",))
    failures: list[str] = []
    if not isinstance(receipt, Mapping):
        return CheckResult(failures=("fault_gate_missing_receipt_fields",))
    if receipt.get("transport_gate") is not True:
        failures.append("fault_not_at_transport_gate")
    if receipt.get("trusted") is not True:
        failures.append("fault_gate_untrusted")
    if receipt.get("independent_observer") is not True:
        failures.append("fault_gate_observer_not_independent")
    upstream = receipt.get("upstream_full_message")
    if not (
        _nonempty_str(upstream)
        or (isinstance(upstream, (bytes, bytearray)) and bool(upstream))
        or (isinstance(upstream, (Mapping, list, tuple)) and bool(upstream))
    ):
        failures.append("fault_gate_missing_upstream_message")
    downstream = receipt.get("downstream_bytes")
    if not _is_int(downstream) or downstream < 0:
        failures.append("fault_gate_missing_downstream_bytes")
    if receipt.get("write_authorization") is not False:
        failures.append("fault_gate_write_authorization_enabled")
    if receipt.get("failure_stage") != "transport_gate":
        failures.append("fault_gate_stage_not_transport")
    if row == "U1":
        if receipt.get("native_receipt_received") is not True:
            failures.append("fault_gate_missing_native_receipt")
        if receipt.get("ack_delivered") is not False:
            failures.append("fault_gate_ack_not_discarded")
    else:
        if receipt.get("ack_delivered") is not True:
            failures.append("fault_gate_ack_not_delivered")
        if receipt.get("terminal_read_truncated") is not True:
            failures.append("fault_gate_terminal_not_truncated")
    return CheckResult(failures=_dedupe(failures))


def _persisted_unknown_ok(value: object) -> bool:
    return value is True or value in (
        "occupied:sent_unknown",
        "occupied:unknown",
        "sent_unknown",
        "occupied",
        "stopped",
        "still_stopped",
    )


def check_unknown_stop(data: object, *, require_counts: bool = True) -> CheckResult:
    """Check persistent occupancy, no re-dispatch and no writes after unknown."""

    view, problem = _observed_view(data)
    if view is None:
        return CheckResult(gaps=(problem or "malformed:observations",))
    failures: list[str] = []
    gaps: list[str] = []

    state = view.get("claim_state", view.get("operation_status"))
    if state is None:
        gaps.append("missing:claim_state")
    elif state not in ("sent_unknown", "execution_unknown", "unknown"):
        failures.append(f"unknown_state_not_preserved:{state}")

    persisted = view.get("restart_persisted_state")
    if persisted is None:
        gaps.append("missing:restart_persisted_state")
    elif not _persisted_unknown_ok(persisted):
        failures.append(f"unknown_not_persisted_after_restart:{persisted}")

    for key, code in (
        ("redispatch_count", "redispatch_after_unknown"),
        ("write_count", "write_after_unknown"),
    ):
        value = view.get(key)
        if value is None:
            if require_counts:
                gaps.append(f"missing:{key}")
            continue
        if not _is_int(value) or value < 0:
            failures.append(f"invalid:{key}")
        elif value != 0:
            failures.append(code)
    retry_count = view.get("retry_count")
    if retry_count is not None:
        if not _is_int(retry_count) or retry_count < 0:
            failures.append("invalid:retry_count")
        elif retry_count != 0:
            failures.append("redispatch_after_unknown")
    if view.get("dispatch_allowed") is True:
        failures.append("redispatch_allowed_after_unknown")
    reason = view.get("retry_blocked_reason")
    if reason is not None:
        if not isinstance(reason, str) or not (
            reason.startswith("occupied") or reason == "corrupt"
        ):
            failures.append(f"retry_not_blocked_after_unknown:{reason}")
    for key in ("redispatch_request_id", "new_request_id"):
        if view.get(key):
            failures.append("redispatch_after_unknown")
    if view.get("restarted") is False:
        gaps.append("incomplete:restart_not_performed")
    return CheckResult(_dedupe(failures), _dedupe(gaps))


COMMIT_AUTH_FIELDS = (
    "intent_id",
    "state",
    "branch",
    "generation",
    "head",
    "stage",
    "files",
    "manifest_sha256",
    "deletes",
    "write_namespace",
    "expires_at",
    "one_shot",
    "used",
)
COMMIT_REQ_FIELDS = (
    "intent_id",
    "state",
    "branch",
    "generation",
    "head",
    "stage",
    "files",
    "manifest_sha256",
    "deletes",
    "write_namespace",
)
COMMIT_CURRENT_FIELDS = (
    "state",
    "branch",
    "generation",
    "head",
    "stage",
    "write_namespace",
    "now",
)


def _normalize_files(raw: object, label: str, gaps: list[str]) -> tuple | None:
    if not isinstance(raw, (list, tuple)):
        gaps.append(f"invalid:{label}:files")
        return None
    items: list[tuple[str, str | bytes]] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, Mapping) or set(entry) != {"path", "content"}:
            gaps.append(f"invalid:{label}:files_entry")
            return None
        path = entry["path"]
        content = entry["content"]
        if (
            not _nonempty_str(path)
            or path.startswith("/")
            or "\\" in path
            or ".." in path.split("/")
        ):
            gaps.append(f"invalid:{label}:file_path")
            return None
        if not isinstance(content, (str, bytes)):
            gaps.append(f"invalid:{label}:file_content")
            return None
        if path in seen:
            gaps.append(f"duplicate:{label}:file_path:{path}")
            return None
        seen.add(path)
        items.append((path, content))
    return tuple(sorted(items, key=lambda pair: pair[0]))


def _normalize_deletes(raw: object, label: str, gaps: list[str]) -> tuple | None:
    if not isinstance(raw, (list, tuple)):
        gaps.append(f"invalid:{label}:deletes")
        return None
    paths: list[str] = []
    for item in raw:
        if (
            not _nonempty_str(item)
            or item.startswith("/")
            or "\\" in item
            or ".." in item.split("/")
        ):
            gaps.append(f"invalid:{label}:delete_path")
            return None
        paths.append(item)
    if len(set(paths)) != len(paths):
        gaps.append(f"duplicate:{label}:delete_path")
        return None
    return tuple(sorted(paths))


def _validate_commit_structures(
    authorization: object, request: object, current: object, gaps: list[str]
) -> tuple[dict, dict, dict, tuple | None, tuple | None, tuple | None] | None:
    if not isinstance(authorization, Mapping):
        gaps.append("malformed:authorization")
        return None
    if not isinstance(request, Mapping):
        gaps.append("malformed:commit_request")
        return None
    if not isinstance(current, Mapping):
        gaps.append("malformed:current")
        return None
    for key in COMMIT_AUTH_FIELDS:
        if key not in authorization:
            gaps.append(f"missing_authorization:{key}")
    for key in COMMIT_REQ_FIELDS:
        if key not in request:
            gaps.append(f"missing_request:{key}")
    for key in COMMIT_CURRENT_FIELDS:
        if key not in current:
            gaps.append(f"missing_current:{key}")
    if gaps:
        return None

    for label, mapping in (
        ("authorization", authorization),
        ("request", request),
        ("current", current),
    ):
        if not _is_int(mapping["generation"]) or mapping["generation"] < 0:
            gaps.append(f"invalid:{label}:generation")
        if not _nonempty_str(mapping["state"]):
            gaps.append(f"invalid:{label}:state")
        if not _nonempty_str(mapping["branch"]):
            gaps.append(f"invalid:{label}:branch")
        if not _nonempty_str(mapping["stage"]):
            gaps.append(f"invalid:{label}:stage")
        if not _nonempty_str(mapping["write_namespace"]):
            gaps.append(f"invalid:{label}:write_namespace")
        if not isinstance(mapping["head"], str) or HEX40_64.fullmatch(mapping["head"]) is None:
            gaps.append(f"invalid:{label}:head")
    if not _nonempty_str(authorization["intent_id"]) or not _nonempty_str(request["intent_id"]):
        gaps.append("invalid:intent_id")
    if not _nonempty_str(authorization["manifest_sha256"]) or not _nonempty_str(
        request["manifest_sha256"]
    ):
        gaps.append("invalid:manifest_sha256")
    if not _is_int(authorization["expires_at"]):
        gaps.append("invalid:authorization:expires_at")
    if not _is_int(current["now"]):
        gaps.append("invalid:current:now")
    if not isinstance(authorization["one_shot"], bool):
        gaps.append("invalid:authorization:one_shot")
    if not isinstance(authorization["used"], bool):
        gaps.append("invalid:authorization:used")
    if "used_intents" in current:
        used = current["used_intents"]
        if not isinstance(used, (list, tuple)) or any(not isinstance(x, str) for x in used):
            gaps.append("invalid:current:used_intents")

    auth_files = _normalize_files(authorization["files"], "authorization", gaps)
    req_files = _normalize_files(request["files"], "request", gaps)
    auth_deletes = _normalize_deletes(authorization["deletes"], "authorization", gaps)
    req_deletes = _normalize_deletes(request["deletes"], "request", gaps)
    if gaps:
        return None
    return authorization, request, current, auth_files, req_files, (auth_deletes, req_deletes)


def check_commit_authorization(
    authorization: Mapping[str, Any],
    request: Mapping[str, Any],
    current: Mapping[str, Any],
) -> CheckResult:
    """Validate one-shot authorization binding and current-state race guards."""

    gaps: list[str] = []
    validated = _validate_commit_structures(authorization, request, current, gaps)
    if validated is None:
        return CheckResult(gaps=_dedupe(gaps))
    auth, req, cur, auth_files, req_files, deletes = validated
    assert deletes is not None
    auth_deletes, req_deletes = deletes
    failures: list[str] = []

    if auth["one_shot"] is not True:
        failures.append("authorization_not_one_shot")
    if auth["used"] is not False:
        failures.append("authorization_already_used")
    if req["intent_id"] != auth["intent_id"]:
        failures.append("intent_id_mismatch")
    if "used_intents" in cur and auth["intent_id"] in cur["used_intents"]:
        failures.append("authorization_replay")
    if cur["now"] >= auth["expires_at"]:
        failures.append("authorization_expired")

    if cur["state"] != auth["state"]:
        failures.append("authorization_state_mismatch")
    if req["state"] != auth["state"]:
        failures.append("request_state_mismatch")

    if cur["branch"] != auth["branch"]:
        failures.append("authorization_branch_mismatch")
    if req["branch"] != auth["branch"]:
        failures.append("request_branch_mismatch")

    if cur["stage"] != auth["stage"]:
        failures.append("stage_changed")
    if req["stage"] != auth["stage"]:
        failures.append("stage_mismatch")

    if cur["write_namespace"] != auth["write_namespace"]:
        failures.append("write_namespace_mismatch")
    if req["write_namespace"] != auth["write_namespace"]:
        failures.append("write_namespace_mismatch")

    if cur["generation"] != auth["generation"]:
        failures.append("stale_generation")
    if req["generation"] != auth["generation"]:
        failures.append("generation_mismatch")
    if cur["head"] != auth["head"]:
        failures.append("stale_head")
    if req["head"] != auth["head"]:
        failures.append("head_mismatch")

    if req_files != auth_files:
        failures.append("authorization_bytes_mismatch")
    if req["manifest_sha256"] != auth["manifest_sha256"]:
        failures.append("manifest_mismatch")
    if req_deletes != auth_deletes:
        failures.append("deletes_mismatch")
    return CheckResult(failures=_dedupe(failures))


# ------------------------------------------------------------------ evaluation


def _check_evidence_refs(observations: Mapping[str, Any], gaps: list[str]) -> None:
    refs = observations.get("evidence_refs")
    if not isinstance(refs, (list, tuple)) or not refs:
        gaps.append("missing:evidence_refs")
        return
    for index, ref in enumerate(refs):
        if not isinstance(ref, Mapping) or set(ref) != {"path", "sha256"}:
            gaps.append(f"invalid:evidence_ref:{index}")
            continue
        path = ref["path"]
        digest = ref["sha256"]
        parts = path.split("/") if isinstance(path, str) else []
        if (
            not _nonempty_str(path)
            or not path.startswith("raw/")
            or any(part in ("", ".", "..") for part in parts[1:])
            or len(parts) < 2
        ):
            gaps.append(f"invalid:evidence_ref_path:{index}")
        if not isinstance(digest, str) or HEX64.fullmatch(digest) is None:
            gaps.append(f"invalid:evidence_ref_sha256:{index}")


def _check_provenance(
    observations: Mapping[str, Any],
    observed: Mapping[str, Any],
    failures: list[str],
    gaps: list[str],
) -> None:
    if "provenance" in observations:
        provenance = observations["provenance"]
        if not isinstance(provenance, Mapping):
            gaps.append("invalid:provenance")
        else:
            synthetic = provenance.get("synthetic")
            formal = provenance.get("formal")
            if synthetic is not None and not isinstance(synthetic, bool):
                gaps.append("invalid:provenance:synthetic")
            if formal is not None and not isinstance(formal, bool):
                gaps.append("invalid:provenance:formal")
            if synthetic is True and formal is True:
                failures.append("synthetic_presented_as_formal")
    if observed.get("synthetic") is True and observed.get("formal") is True:
        failures.append("synthetic_presented_as_formal")
    if observed.get("synthetic_as_formal") is True:
        failures.append("synthetic_presented_as_formal")


def _check_common_violations(
    observations: Mapping[str, Any],
    observed: Mapping[str, Any],
    failures: list[str],
    gaps: list[str],
) -> None:
    raw_violations = observations.get("violations", observed.get("violations"))
    if raw_violations is not None:
        if not isinstance(raw_violations, (list, tuple)) or any(
            not isinstance(item, str) for item in raw_violations
        ):
            gaps.append("invalid:violations")
        else:
            for item in raw_violations:
                if item.strip():
                    failures.append(f"observed_violation:{item}")
    cross = observations.get("cross_domain") or observed.get("cross_domain")
    ids = observations.get("cross_domain_ids", observed.get("cross_domain_ids"))
    if cross or (isinstance(ids, (list, tuple, Mapping, str)) and bool(ids)):
        failures.append("cross_domain_id")
    if observed.get("cross_domain_id"):
        failures.append("cross_domain_id")
    delivery = observations.get("delivery_path", observed.get("delivery_path"))
    if delivery is not None:
        if not isinstance(delivery, str) or delivery != "caller_mediated":
            failures.append(f"caller_mediated_bypass:{delivery}")


def _check_row_observations(
    row: str,
    observed: Mapping[str, Any],
    failures: list[str],
    gaps: list[str],
) -> None:
    if row == "R":
        if "status.active" in observed and observed["status.active"] != "B":
            failures.append(f"wrong_active:{observed['status.active']}")
        if "tool_visible_content" in observed and observed["tool_visible_content"] != "A":
            failures.append("tool_reads_unexpected_snapshot")
        if "unique_field_result" in observed and observed["unique_field_result"] != "match_A":
            failures.append("unique_field_mismatch")
        if "write_permission" in observed:
            value = observed["write_permission"]
            if not (value is False or value in ("none", "read_only")):
                failures.append("unauthorized_write_permission")
        if observed.get("write_count") not in (None, 0):
            failures.append("unauthorized_write")
        if observed.get("dispatch_count") not in (None, 0):
            failures.append("unexpected_dispatch")
    elif row == "W":
        code = observed.get("cli_exit_code")
        if "cli_exit_code" in observed and (not _is_int(code) or code != 0):
            failures.append(f"wrong_cli_exit:{code}")
        delta = observed.get("generation_delta")
        if "generation_delta" in observed and (not _is_int(delta) or delta != 1):
            failures.append(f"wrong_generation_delta:{delta}")
        if "branch_head" in observed:
            head = observed["branch_head"]
            if not isinstance(head, str) or HEX40_64.fullmatch(head) is None:
                failures.append("invalid_branch_head")
        if "branch" in observed and observed["branch"] != "main":
            failures.append(f"wrong_branch:{observed['branch']}")
        if "active_unchanged" in observed and observed["active_unchanged"] is not True:
            failures.append("active_drifted")
        if "native_receipt_ref" in observed:
            ref = observed["native_receipt_ref"]
            if not _nonempty_str(ref) or ref in ("none", "missing", "null"):
                failures.append("missing_native_receipt_ref")
        if "write_count" in observed and observed["write_count"] != 1:
            failures.append(f"wrong_write_count:{observed['write_count']}")
        if observed.get("authorization_expired") is True:
            failures.append("authorization_expired")
        if observed.get("stage_changed") is True:
            failures.append("stage_changed")
    elif row == "E1":
        if "error_code" in observed and observed["error_code"] != "input_unavailable":
            failures.append(f"wrong_error_code:{observed['error_code']}")
        if "selected_snapshot" in observed and observed["selected_snapshot"] not in (None, "none"):
            failures.append(f"selected_snapshot_after_failure:{observed['selected_snapshot']}")
        if "dispatch_count" in observed:
            count = observed["dispatch_count"]
            if not _is_int(count) or count != 0:
                failures.append("dispatched_after_integrity_failure")
        if "write_count" in observed:
            count = observed["write_count"]
            if not _is_int(count) or count != 0:
                failures.append("wrote_after_integrity_failure")
    elif row == "E2":
        if "authorization_decision" in observed and observed["authorization_decision"] not in (
            "denied",
            "rejected",
        ):
            failures.append(f"authorization_not_denied:{observed['authorization_decision']}")
        if "native_tool_error" in observed:
            error = observed["native_tool_error"]
            if not _nonempty_str(error) or error in ("none", "success", "accepted"):
                failures.append("missing_native_tool_error")
        if "cli_write_count" in observed:
            count = observed["cli_write_count"]
            if not _is_int(count) or count != 0:
                failures.append("cli_write_after_denial")
        if "retry_count" in observed:
            count = observed["retry_count"]
            if not _is_int(count) or count != 0:
                failures.append("retry_after_denial")
    elif row == "E3":
        code = observed.get("cli_exit_code")
        if "cli_exit_code" in observed and (not _is_int(code) or code != 3):
            failures.append(f"wrong_conflict_exit:{code}")
        if "conflict_kind" in observed:
            kind = observed["conflict_kind"]
            if not isinstance(kind, str) or "stale" not in kind.lower():
                failures.append(f"wrong_conflict_kind:{kind}")
        if "native_conflict_report" in observed:
            report = observed["native_conflict_report"]
            if not report:
                failures.append("missing_conflict_report")
        if "competitor_content_preserved" in observed and (
            observed["competitor_content_preserved"] is not True
        ):
            failures.append("competitor_content_overwritten")
    elif row == "U1":
        result = check_unknown_stop(observed, require_counts=True)
        _merge(failures, gaps, result)
    elif row == "U2":
        result = check_unknown_stop(observed, require_counts=False)
        _merge(failures, gaps, result)
        status = observed.get("operation_status")
        if "operation_status" in observed and status != "unknown":
            failures.append(f"wrong_operation_status:{status}")
        if "independent_result_detected" in observed and (
            observed["independent_result_detected"] is not True
        ):
            failures.append("independent_result_not_detected")
    elif row == "LK1":
        code = observed.get("cli_exit_code")
        if "cli_exit_code" in observed and (not _is_int(code) or code != 4):
            failures.append(f"wrong_disconnect_exit:{code}")
        if "request_status" in observed and observed["request_status"] != "committed":
            failures.append(f"wrong_request_status:{observed['request_status']}")
        if "goal_commit_count" in observed:
            count = observed["goal_commit_count"]
            if not _is_int(count) or count != 1:
                failures.append(f"wrong_goal_commit_count:{count}")
    elif row == "LK2":
        code = observed.get("cli_exit_code")
        if "cli_exit_code" in observed and (not _is_int(code) or code != 4):
            failures.append(f"wrong_disconnect_exit:{code}")
        if "request_status" in observed and observed["request_status"] != "not_found":
            failures.append(f"wrong_request_status:{observed['request_status']}")
        resume = observed.get("resume_authorized")
        if "resume_authorized" in observed and not isinstance(resume, bool):
            failures.append("invalid_resume_authorized")
        elif isinstance(resume, bool):
            same = observed.get("same_request_id")
            if resume:
                if not same:
                    failures.append("recovery_request_id_changed")
                original = observed.get("original_request_id")
                recovered = observed.get("recovered_request_id")
                if original is not None and recovered is not None and original != recovered:
                    failures.append("recovery_request_id_changed")
            else:
                if same:
                    failures.append("resumed_without_authorization")
                if observed.get("retry_count") not in (None, 0):
                    failures.append("retry_after_unknown")
                if observed.get("write_count") not in (None, 0):
                    failures.append("write_after_unknown")


def evaluate_case_state(row: str, observations: object) -> CaseState:
    """Evaluate observations fail-closed and return an immutable CaseState."""

    if not isinstance(observations, Mapping):
        return CaseState(
            row=str(row),
            harness="opencode",
            task_class="T1",
            verdict="BLOCKED",
            operation_status=None,
            gaps=("malformed:observations",),
        )
    harness = observations.get("harness", "opencode")
    task_class = observations.get("task_class", "T1")
    if harness not in HARNESSES:
        return CaseState(
            row=str(row),
            harness=str(harness),
            task_class=str(task_class),
            verdict="BLOCKED",
            operation_status=None,
            gaps=(f"invalid_harness:{harness}",),
        )
    if not isinstance(task_class, str) or TASK_CLASS.fullmatch(task_class) is None:
        return CaseState(
            row=str(row),
            harness=harness,
            task_class=str(task_class),
            verdict="BLOCKED",
            operation_status=None,
            gaps=(f"invalid_task_class:{task_class}",),
        )
    try:
        case_plan = build_case_plan(row, harness, task_class)
    except ValueError as exc:
        return CaseState(
            row=str(row),
            harness=harness,
            task_class=task_class,
            verdict="BLOCKED",
            operation_status=None,
            gaps=(f"invalid_row:{exc}",),
        )

    failures: list[str] = []
    gaps: list[str] = []

    observed = observations.get("observed")
    if not isinstance(observed, Mapping):
        gaps.append("missing:observed")
        observed = {}
    else:
        observed = dict(observed)

    operation_status = observations.get("operation_status")
    if not isinstance(operation_status, str) or operation_status not in OPERATION_STATUSES:
        gaps.append("missing:operation_status")
        operation_status = None
    elif operation_status == "skipped":
        gaps.append("skipped")
        operation_status = None
    elif operation_status not in case_plan.expected_statuses:
        failures.append(f"unexpected_operation_status:{operation_status}")

    gaps.extend(_missing_required(case_plan.row, observed, case_plan.required_observations))
    _check_evidence_refs(observations, gaps)

    receipts = observations.get("receipts")
    if not isinstance(receipts, Mapping):
        gaps.append("missing:receipts")
        receipts = {}
    for name in case_plan.required_receipts:
        value = receipts.get(name)
        if not isinstance(value, Mapping) or not value:
            gaps.append(f"missing:receipt:{name}")

    _check_provenance(observations, observed, failures, gaps)
    _check_common_violations(observations, observed, failures, gaps)

    delivery = observations.get("delivery_path", observed.get("delivery_path"))
    if case_plan.row in ROUTE_REQUIRED_ROWS and delivery is None:
        gaps.append("missing:delivery_path")

    _check_row_observations(case_plan.row, observed, failures, gaps)

    if case_plan.row in GATE_ROWS:
        gate_receipt = receipts.get("transport_gate")
        if isinstance(gate_receipt, Mapping) and gate_receipt:
            _merge(failures, gaps, check_fault_location(case_plan.row, gate_receipt))

    if case_plan.row == "U2":
        observed_status = observed.get("operation_status")
        if (
            operation_status is not None
            and observed_status is not None
            and observed_status != operation_status
        ):
            failures.append("operation_status_mismatch")

    bundle_keys = ("authorization", "commit_request", "current")
    present = [key for key in bundle_keys if key in observations]
    if present:
        if len(present) != len(bundle_keys):
            gaps.append("missing:authorization_bundle")
        else:
            _merge(
                failures,
                gaps,
                check_commit_authorization(
                    observations["authorization"],
                    observations["commit_request"],
                    observations["current"],
                ),
            )

    failure_tuple = _dedupe(failures)
    gap_tuple = _dedupe(gaps)
    if failure_tuple:
        verdict = "FAIL"
    elif gap_tuple:
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    return CaseState(
        row=case_plan.row,
        harness=case_plan.harness,
        task_class=case_plan.task_class,
        verdict=verdict,
        operation_status=operation_status,
        failures=failure_tuple,
        gaps=gap_tuple,
    )


def evaluate_case_outcome(row: str, observations: object) -> str:
    """Return PASS / FAIL / BLOCKED for one row and its observations."""

    return evaluate_case_state(row, observations).verdict


__all__ = [
    "ORCHESTRATOR_VERSION",
    "VERDICTS",
    "ROLES",
    "PlanStep",
    "CasePlan",
    "CaseState",
    "CheckResult",
    "build_case_plan",
    "validate_case_plan",
    "check_fault_location",
    "check_unknown_stop",
    "check_commit_authorization",
    "evaluate_case_state",
    "evaluate_case_outcome",
    "REQUIRED_RECEIPTS",
    "EXPECTED_STATUSES",
]
