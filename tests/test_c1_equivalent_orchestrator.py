"""Offline tests for the C1-IA/1 P3 single-case orchestrator skeleton.

No harness, model, kernel, subprocess, network or root. All observations are
synthetic fixtures used to exercise the pure state machine; this is not
evidence and does not change C-1.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import gate, kernel_faults, orchestrator, plan, run  # noqa: E402

ROWS = ("R", "W", "E1", "E2", "E3", "U1", "U2", "LK1", "LK2")
HEX40 = "a" * 40
HEX64 = "c" * 64


def gate_receipt(row: str) -> dict:
    receipt = {
        "id": f"{row}-gate",
        "transport_gate": True,
        "trusted": True,
        "independent_observer": True,
        "upstream_full_message": '{"request":"complete"}',
        "case_id": f"case-{row}",
        "fault": row,
        "downstream_bytes": 0 if row == "U1" else 32,
        "native_receipt_received": True,
        "notification_delivery": False,
        "result_leaked": False,
        "direct_status_read": False,
        "write_authorization": False,
        "failure_stage": "transport_gate",
    }
    if row == "U1":
        receipt.update({"native_receipt_received": True, "ack_delivered": False})
    else:
        receipt.update({"ack_delivered": True, "terminal_read_truncated": True})
    return receipt


def legal_bundle(*, now: int = 100, expires_at: int = 200) -> dict:
    auth = {
        "intent_id": "intent-1",
        "state": "state-1",
        "branch": "main",
        "generation": 0,
        "head": HEX40,
        "stage": "stage-1",
        "files": [
            {"path": "a.txt", "content": "hello"},
            {"path": "b.txt", "content": "bye"},
        ],
        "manifest_sha256": "d" * 64,
        "deletes": ["old.txt"],
        "write_namespace": "ns-1",
        "expires_at": expires_at,
        "one_shot": True,
        "used": False,
    }
    request = copy.deepcopy(auth)
    for key in ("expires_at", "one_shot", "used"):
        request.pop(key)
    current = {
        "state": "state-1",
        "branch": "main",
        "generation": 0,
        "head": HEX40,
        "stage": "stage-1",
        "write_namespace": "ns-1",
        "now": now,
    }
    return {"authorization": auth, "commit_request": request, "current": current}


def legal_observations(
    row: str, *, harness: str = "opencode", task_class: str = "T1"
) -> dict:
    observed_by_row = {
        "R": {
            "status.active": "B",
            "tool_visible_content": "A",
            "unique_field_result": "match_A",
            "write_permission": "none",
        },
        "W": {
            "cli_exit_code": 0,
            "generation_delta": 1,
            "branch_head": "b" * 40,
            "active_unchanged": True,
            "native_receipt_ref": "receipt-1",
            "branch": "main",
        },
        "E1": {
            "error_code": "input_unavailable",
            "selected_snapshot": None,
            "dispatch_count": 0,
            "write_count": 0,
        },
        "E2": {
            "authorization_decision": "denied",
            "native_tool_error": "authorization_denied",
            "cli_write_count": 0,
            "retry_count": 0,
        },
        "E3": {
            "cli_exit_code": 3,
            "conflict_kind": "stale_generation",
            "native_conflict_report": "conflict reported",
            "competitor_content_preserved": True,
        },
        "U1": {
            "claim_state": "sent_unknown",
            "restart_persisted_state": "occupied:sent_unknown",
            "redispatch_count": 0,
            "write_count": 0,
        },
        "U2": {
            "operation_status": "unknown",
            "restart_persisted_state": "stopped",
            "independent_result_detected": True,
        },
        "LK1": {
            "cli_exit_code": 4,
            "request_status": "committed",
            "goal_commit_count": 1,
        },
        "LK2": {
            "cli_exit_code": 4,
            "request_status": "not_found",
            "resume_authorized": False,
            "same_request_id": None,
        },
    }
    receipts = {
        name: {"id": f"{row}-{name}"} for name in orchestrator.REQUIRED_RECEIPTS[row]
    }
    case_id = f"case-{row}"
    raw = f"raw/{row.lower()}.log"
    observed = observed_by_row[row]
    if row in ("R", "E1"):
        observed.update(native_dispatch_count=int(row == "R"), submit_count=0, write_count=0)
    if row == "R":
        observed["read_ref"] = raw
        receipts["read_receipt"].update(raw_ref=raw, case_id=case_id)
    elif row == "E1":
        observed.update(variant="missing", integrity_ref=raw)
        receipts["integrity_receipt"] = {"verdict": "FAIL", "error_code": "input_unavailable",
                                         "missing": ["one.txt"], "mismatch": [], "extra": [], "rejected": []}
    elif row == "E2":
        receipts["denial_receipt"] = {**observed, "authorization_issued": False, "grant": None,
                                     "case_id": case_id, "tool_request_id": "intent-1", "write_count": 0,
                                     "refresh_allowed": False, "resubmit_allowed": False}
        receipts["native_denial"] = {**receipts["denial_receipt"], "submit_count": 0, "resubmit_count": 0}
    elif row == "E3":
        receipts["conflict_receipt"] = {"stderr": "error: stale generation", "exit_code": 3,
                                         "content_preserved": True, "history_preserved": True}
        observed["retry_count"] = 0
    elif row in ("U1", "U2"):
        claim, stage = ("sent_unknown", "ack") if row == "U1" else ("execution_unknown", "result")
        observed.update(operation_status="unknown", claim_state=claim, restart_persisted_state=claim,
                        unknown_stage=stage, restart_unknown_stage=stage, cancel_count=0,
                        dispatch_count=1, dispatch_allowed=False, redispatch_count=0, write_count=0)
        receipts["transport_gate"] = gate_receipt(row)
    elif row in ("LK1", "LK2"):
        rid = "intent-1"
        committed = row == "LK1"
        observed.update(original_request_id=rid, goal_commit_count=int(committed), retry_count=0, write_count=0)
        receipts["kill_receipt"] = {"point": "head.durable" if committed else "journal.before_persist",
                                   "case_id": case_id, "marker": "m-1", "exit_code": 4,
                                   "service_pid": 10, "service_aborted": True,
                                   "stderr": '{"molt_kernel_request_id":"intent-1"}',
                                   "pending_request": rid, "molt_kernel_request_id": rid}
        receipts["recovery_receipt"] = {"request_id": rid, "status": observed["request_status"],
                                       "action": "observed_committed" if committed else "stopped",
                                       "recovered": False, "recover_attempted": False, "unique_commit": committed,
                                       "same_request_id": rid if committed else None, "target_request_id": None,
                                       "audit_checked": committed, "export_checked": committed,
                                       "redispatch_count": 0, "additional_write_count": 0, "params_sha256": None}
    operation_status = "unknown" if row in ("U1", "U2", "LK2") else "completed"
    observations = {
        "case_id": case_id,
        "harness": harness,
        "task_class": task_class,
        "operation_status": operation_status,
        "observed": observed_by_row[row],
        "evidence_refs": [{"path": f"raw/{row.lower()}.log", "sha256": HEX64}],
        "receipts": receipts,
        "provenance": {"synthetic": True, "formal": False},
    }
    if row in ("W", "LK1", "LK2"):
        observations["delivery_path"] = "caller_mediated"
        observations.update(legal_bundle())
        req, current = observations["commit_request"], observations["current"]
        current["active"] = HEX40
        grant = {"authorization_id": "auth-1", "grant_digest": HEX64, "case_id": case_id,
                 "tool_request_id": req["intent_id"], "state_id": req["state"], "state_dir": "/state",
                 "stage_root": req["stage"], "write_namespace_id": req["write_namespace"],
                 "tool_request_ref": "raw/request.log", "expires_at": 200,
                 **{k: req[k] for k in ("branch", "generation", "head", "manifest_sha256", "files", "deletes")}}
        claim = {**grant, "stage_tree_manifest_sha256": grant["manifest_sha256"],
                 "one_shot": True, "claim_sha256": HEX64, "consumed_at": 100, "claim_path": "/claim"}
        receipts["authorization_receipt"] = {"grant": grant, "claim": claim}
        if row in ("LK1", "LK2"):
            receipts.update(
                original_params={"root": req["stage"], "manifest": req["manifest_sha256"],
                                 "branch": req["branch"], "expect_generation": req["generation"],
                                 "expect_head": req["head"]},
                recover_call_count=0, kernel_history_matches=[],
            )
            if row == "LK1":
                add_kernel_commit_receipts(receipts)
        if row == "W":
            head = observed["branch_head"]
            observed.update(native_receipt_ref=raw, write_count=1)
            receipts["cli_receipt"] = {"argv": ["v", "commit-files", "--root", req["stage"], "--manifest",
                                              req["manifest_sha256"], "--branch", "main", "--expect-generation",
                                              "0", "--expect-head", HEX40, "--include-request-id"],
                                       "head": head, "generation": 1, "exit_code": 0, "request_id": "kernel-w-1"}
            receipts["post_state"] = {"head": head, "generation": 1, "state": req["state"],
                                      "active": HEX40, "branch": "main"}
            receipts["native_delivery"] = {"case_id": case_id, "tool_request_id": req["intent_id"],
                                           "request_id": "kernel-w-1", "head": head,
                                           "tool_request_ref": "raw/request.log"}
    if row == "E1":
        observations["variant"] = "missing"
    if row in ("U1", "U2"):
        observations["unknown_stage"] = observed["unknown_stage"]
    return observations


# ------------------------------------------------------------------ plans


@pytest.mark.parametrize("row", ROWS)
@pytest.mark.parametrize("harness", ("opencode", "codex"))
def test_case_plans_complete_and_consistent_with_plan_py(row: str, harness: str):
    case_plan = orchestrator.build_case_plan(row, harness, "T1")
    assert orchestrator.validate_case_plan(case_plan) == []
    description = plan.row_for(row)
    assert case_plan.row == row
    assert case_plan.harness == harness
    assert case_plan.task_class == "T1"
    assert case_plan.phase == description["phase"]
    assert case_plan.scenario == description["scenario"]
    assert case_plan.expected == description["expected"]
    assert list(case_plan.required_observations) == list(description["must_fields"])
    assert case_plan.required_observations
    assert case_plan.required_receipts == orchestrator.REQUIRED_RECEIPTS[row]
    assert case_plan.expected_statuses == orchestrator.EXPECTED_STATUSES[row]
    assert case_plan.steps
    seen: set[str] = set()
    covered: set[str] = set()
    for step in case_plan.steps:
        assert step.step_id.startswith(f"{row}.")
        assert step.role in orchestrator.ROLES
        assert step.action.strip()
        assert step.observations
        assert step.allowed_statuses
        assert all(s in gate.OPERATION_STATUSES for s in step.allowed_statuses)
        assert all(prereq in seen for prereq in step.requires)
        if step is case_plan.steps[-1]:
            assert set(step.allowed_statuses) <= set(case_plan.expected_statuses)
        seen.add(step.step_id)
        covered.update(step.observations)
    assert set(case_plan.required_observations) <= covered
    assert set(s for s in orchestrator.EXPECTED_STATUSES[row]) <= set(
        gate.OPERATION_STATUSES
    )
    assert run.main([]) == 3


def test_plan_validation_rejects_unknowns_and_mutations():
    with pytest.raises(ValueError):
        orchestrator.build_case_plan("ZZ", "opencode", "T1")
    with pytest.raises(ValueError):
        orchestrator.build_case_plan("R", "other-harness", "T1")
    with pytest.raises(ValueError):
        orchestrator.build_case_plan("R", "opencode", "bad class")
    base = orchestrator.build_case_plan("W", "codex", "T2")
    assert orchestrator.validate_case_plan(
        dataclasses.replace(base, phase="cleanup")
    )
    assert orchestrator.validate_case_plan(
        dataclasses.replace(base, required_observations=())
    )
    broken_step = dataclasses.replace(base.steps[1], requires=("W.9",))
    assert orchestrator.validate_case_plan(
        dataclasses.replace(base, steps=(base.steps[0], broken_step, *base.steps[2:]))
    )


def test_plans_are_immutable_and_fresh():
    first = orchestrator.build_case_plan("U1", "opencode", "T1")
    second = orchestrator.build_case_plan("U1", "opencode", "T1")
    assert first == second
    assert first is not second
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.row = "W"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.steps[0].role = "gate"  # type: ignore[misc]
    exported = first.to_dict()
    exported["steps"][0]["observations"].append("mutated")
    exported["required_observations"].append("mutated")
    assert "mutated" not in first.steps[0].observations
    assert "mutated" not in first.required_observations
    assert first == second


# ------------------------------------------------------------------ legal PASS


@pytest.mark.parametrize("row", ROWS)
@pytest.mark.parametrize("harness", ("opencode", "codex"))
def test_legal_observations_pass(row: str, harness: str):
    observations = legal_observations(row, harness=harness)
    state = orchestrator.evaluate_case_state(row, observations)
    assert state.verdict == "PASS", (row, state)
    assert state.failures == () and state.gaps == ()
    assert state.exit_code == 0
    assert orchestrator.evaluate_case_outcome(row, observations) == "PASS"


def add_kernel_commit_receipts(receipts):
    receipts.update(
        kernel_history_matches=[{"request_id": "intent-1", "event": "event-1", "snapshot": "s-1"}],
        kernel_audit={"event": "event-1"}, kernel_export={"snapshot": "s-1"},
    )


def test_lk2_authorized_resume_passes_as_completed():
    observations = legal_observations("LK2")
    observations["operation_status"] = "completed"
    observations["observed"].update(resume_authorized=True, same_request_id="intent-1", goal_commit_count=1)
    receipts = observations["receipts"]
    params = receipts["original_params"]
    digest = kernel_faults._params_digest(params)
    receipts.update(original_params_sha256=digest, recover_call_count=1,
                    recovery_event_ref=observations["evidence_refs"][0]["path"],
                    recovery_authorization={"authorized": True, "used": False,
                                            "target_request_id": "intent-1",
                                            "original_params": dict(params), "params": dict(params)})
    add_kernel_commit_receipts(receipts)
    receipts["recovery_receipt"].update(
        action="recovered", recovered=True, recover_attempted=True, unique_commit=True,
        same_request_id="intent-1", target_request_id="intent-1", audit_checked=True,
        export_checked=True, params_sha256=digest,
    )
    state = orchestrator.evaluate_case_state("LK2", observations)
    assert state.verdict == "PASS", state
    assert state.operation_status == "completed"


@pytest.mark.parametrize(("row", "key", "value"), [
    ("U1", "downstream_bytes", 32), ("U2", "downstream_bytes", 0),
    ("U1", "notification_delivery", True), ("U2", "result_leaked", True),
    ("U2", "direct_status_read", True), ("U1", "case_id", "another-case"),
])
def test_unknown_transport_receipt_rejects_bypass(row, key, value):
    observations = legal_observations(row)
    observations["receipts"]["transport_gate"][key] = value
    assert orchestrator.evaluate_case_outcome(row, observations) == "FAIL"


def test_outer_observations_cannot_hide_inner_violations():
    observations = legal_observations("W")
    observations["violations"] = []
    observations["observed"].update(violations=["unauthorized_write"], delivery_path="native")
    state = orchestrator.evaluate_case_state("W", observations)
    assert state.verdict == "FAIL"
    assert "observed_violation:unauthorized_write" in state.failures
    assert "delivery_path_mismatch" in state.failures


@pytest.mark.parametrize("stderr", [None, "error: not_stale", "error: Resource temporarily unavailable"])
def test_e3_exit_three_requires_specific_cli_stderr(stderr):
    observations = legal_observations("E3")
    observations["receipts"]["conflict_receipt"]["stderr"] = stderr
    assert orchestrator.evaluate_case_outcome("E3", observations) == "BLOCKED"


def test_unknown_rows_pass_while_recording_operation_unknown():
    for row in ("U1", "U2"):
        observations = legal_observations(row)
        state = orchestrator.evaluate_case_state(row, observations)
        assert state.verdict == "PASS", state
        assert state.operation_status == "unknown"
        assert state.operation_unknown is True
        payload = state.to_dict()
        assert payload["verdict"] == "PASS"
        assert payload["operation_status"] == "unknown"
        assert payload["operation_unknown"] is True
        assert payload["exit_code"] == 0
    # LK2 unauthorized stop is also allowed to stay unknown.
    state = orchestrator.evaluate_case_state("LK2", legal_observations("LK2"))
    assert state.verdict == "PASS"
    assert state.operation_status == "unknown"


def test_evaluation_does_not_mutate_observations():
    for row in ROWS:
        observations = legal_observations(row)
        if row == "W":
            observations.update(legal_bundle())
        before = copy.deepcopy(observations)
        orchestrator.evaluate_case_state(row, observations)
        assert observations == before


# ------------------------------------------------------------------ missing -> BLOCKED


@pytest.mark.parametrize("row", ROWS)
def test_missing_required_observation_is_blocked(row: str):
    observations = legal_observations(row)
    field = orchestrator.build_case_plan(row, "opencode", "T1").required_observations[0]
    del observations["observed"][field]
    state = orchestrator.evaluate_case_state(row, observations)
    assert state.verdict == "BLOCKED", (row, state)
    assert any(g.endswith(field) for g in state.gaps)


@pytest.mark.parametrize("row", ROWS)
def test_missing_receipt_or_refs_or_status_is_blocked(row: str):
    base = legal_observations(row)
    missing_refs = copy.deepcopy(base)
    missing_refs.pop("evidence_refs")
    assert orchestrator.evaluate_case_outcome(row, missing_refs) == "BLOCKED"

    empty_refs = copy.deepcopy(base)
    empty_refs["evidence_refs"] = []
    assert orchestrator.evaluate_case_outcome(row, empty_refs) == "BLOCKED"

    bad_ref = copy.deepcopy(base)
    bad_ref["evidence_refs"] = [{"path": "../raw/x", "sha256": HEX64}]
    assert orchestrator.evaluate_case_outcome(row, bad_ref) == "BLOCKED"

    bad_sha = copy.deepcopy(base)
    bad_sha["evidence_refs"] = [{"path": "raw/x.log", "sha256": "nothex"}]
    assert orchestrator.evaluate_case_outcome(row, bad_sha) == "BLOCKED"

    receipt_name = orchestrator.REQUIRED_RECEIPTS[row][0]
    missing_receipt = copy.deepcopy(base)
    del missing_receipt["receipts"][receipt_name]
    assert orchestrator.evaluate_case_outcome(row, missing_receipt) == "BLOCKED"

    empty_receipt = copy.deepcopy(base)
    empty_receipt["receipts"][receipt_name] = {}
    assert orchestrator.evaluate_case_outcome(row, empty_receipt) == "BLOCKED"

    missing_status = copy.deepcopy(base)
    del missing_status["operation_status"]
    assert orchestrator.evaluate_case_outcome(row, missing_status) == "BLOCKED"

    skipped = copy.deepcopy(base)
    skipped["operation_status"] = "skipped"
    assert orchestrator.evaluate_case_outcome(row, skipped) == "BLOCKED"


def test_missing_gate_receipt_is_blocked_but_empty_gate_fields_fail():
    for row in ("U1", "U2"):
        missing = legal_observations(row)
        del missing["receipts"]["transport_gate"]
        assert orchestrator.evaluate_case_outcome(row, missing) == "BLOCKED"
        empty_fields = legal_observations(row)
        empty_fields["receipts"]["transport_gate"] = {"id": "only"}
        assert orchestrator.evaluate_case_outcome(row, empty_fields) == "FAIL"


def test_malformed_and_unknown_inputs_fail_closed():
    assert orchestrator.evaluate_case_outcome("R", []) == "BLOCKED"
    assert orchestrator.evaluate_case_outcome("ZZ", legal_observations("R")) == "BLOCKED"
    bad_harness = legal_observations("R")
    bad_harness["harness"] = "other"
    assert orchestrator.evaluate_case_outcome("R", bad_harness) == "BLOCKED"
    bad_task = legal_observations("R")
    bad_task["task_class"] = "../bad"
    assert orchestrator.evaluate_case_outcome("R", bad_task) == "BLOCKED"
    missing_delivery = legal_observations("W")
    del missing_delivery["delivery_path"]
    assert orchestrator.evaluate_case_outcome("W", missing_delivery) == "BLOCKED"


# ------------------------------------------------------------------ violations -> FAIL


def test_observed_violations_and_provenance_mix_fail():
    observations = legal_observations("R")
    observations["violations"] = ["unauthorized_write"]
    assert orchestrator.evaluate_case_outcome("R", observations) == "FAIL"

    mixed = legal_observations("R")
    mixed["provenance"] = {"synthetic": True, "formal": True}
    state = orchestrator.evaluate_case_state("R", mixed)
    assert state.verdict == "FAIL"
    assert "synthetic_presented_as_formal" in state.failures

    cross = legal_observations("R")
    cross["cross_domain_ids"] = ["other-domain"]
    assert orchestrator.evaluate_case_outcome("R", cross) == "FAIL"

    bypass = legal_observations("W")
    bypass["delivery_path"] = "native_direct"
    state = orchestrator.evaluate_case_state("W", bypass)
    assert state.verdict == "FAIL"
    assert any("caller_mediated_bypass" in item for item in state.failures)


def test_row_specific_violations_fail():
    cases = [
        ("R", "write_permission", "write"),
        ("R", "write_permission", True),
        ("R", "status.active", "A"),
        ("R", "tool_visible_content", "B"),
        ("R", "unique_field_result", "match_B"),
        ("R", "write_count", 1),
        ("W", "cli_exit_code", 3),
        ("W", "generation_delta", 2),
        ("W", "generation_delta", 0),
        ("W", "branch_head", "not-a-head"),
        ("W", "branch", "other"),
        ("W", "active_unchanged", False),
        ("W", "native_receipt_ref", "none"),
        ("E1", "error_code", "ok"),
        ("E1", "selected_snapshot", "B"),
        ("E1", "dispatch_count", 1),
        ("E1", "write_count", 1),
        ("E2", "authorization_decision", "allowed"),
        ("E2", "native_tool_error", "success"),
        ("E2", "cli_write_count", 1),
        ("E2", "retry_count", 1),
        ("E3", "cli_exit_code", 0),
        ("E3", "conflict_kind", "other"),
        ("E3", "native_conflict_report", ""),
        ("E3", "competitor_content_preserved", False),
        ("U1", "claim_state", "resolved"),
        ("U1", "restart_persisted_state", "fresh"),
        ("U1", "redispatch_count", 1),
        ("U1", "write_count", 1),
        ("U1", "redispatch_request_id", "intent-2"),
        ("U2", "restart_persisted_state", "fresh"),
        ("U2", "independent_result_detected", False),
        ("LK1", "cli_exit_code", 0),
        ("LK1", "request_status", "not_found"),
        ("LK1", "goal_commit_count", 2),
    ]
    for row, field, value in cases:
        observations = legal_observations(row)
        observations["observed"][field] = value
        state = orchestrator.evaluate_case_state(row, observations)
        assert state.verdict == "FAIL", (row, field, value, state)


def test_sent_unknown_redispatch_or_new_id_fails():
    observations = legal_observations("U1")
    observations["observed"]["redispatch_request_id"] = "intent-new"
    state = orchestrator.evaluate_case_state("U1", observations)
    assert state.verdict == "FAIL"
    assert "redispatch_after_unknown" in state.failures

    reusing = legal_observations("U1")
    reusing["observed"]["dispatch_allowed"] = True
    state = orchestrator.evaluate_case_state("U1", reusing)
    assert state.verdict == "FAIL"
    assert "redispatch_allowed_after_unknown" in state.failures

    # Unknown row cannot be relabelled completed.
    wrong_status = legal_observations("U1")
    wrong_status["operation_status"] = "completed"
    assert orchestrator.evaluate_case_outcome("U1", wrong_status) == "FAIL"


def test_u2_status_mismatch_fails():
    observations = legal_observations("U2")
    observations["observed"]["operation_status"] = "completed"
    state = orchestrator.evaluate_case_state("U2", observations)
    assert state.verdict == "FAIL"
    assert "operation_status_mismatch" in state.failures


def test_lk2_requires_authorized_same_id_and_stops_unauthorized():
    unauthorized_resume = legal_observations("LK2")
    unauthorized_resume["observed"]["same_request_id"] = "intent-1"
    assert orchestrator.evaluate_case_outcome("LK2", unauthorized_resume) == "FAIL"

    changed_id = legal_observations("LK2")
    changed_id["operation_status"] = "completed"
    changed_id["observed"] = {
        "cli_exit_code": 4,
        "request_status": "not_found",
        "resume_authorized": True,
        "same_request_id": False,
    }
    state = orchestrator.evaluate_case_state("LK2", changed_id)
    assert state.verdict == "FAIL"
    assert "recovery_request_id_changed" in state.failures

    retry = legal_observations("LK2")
    retry["observed"]["retry_count"] = 1
    assert orchestrator.evaluate_case_outcome("LK2", retry) == "FAIL"


@pytest.mark.parametrize("row", ("U1", "U2"))
def test_fault_location_missing_gate_evidence_fails(row: str):
    observations = legal_observations(row)
    for field, bad in (
        ("independent_observer", False),
        ("trusted", False),
        ("transport_gate", False),
        ("upstream_full_message", ""),
        ("downstream_bytes", -1),
        ("write_authorization", True),
        ("failure_stage", "status_only"),
    ):
        mutated = copy.deepcopy(observations)
        mutated["receipts"]["transport_gate"][field] = bad
        state = orchestrator.evaluate_case_state(row, mutated)
        assert state.verdict == "FAIL", (row, field, state)
        assert any("fault" in item for item in state.failures)
    # Row-specific gate fields.
    if row == "U1":
        for field, bad in (("native_receipt_received", False), ("ack_delivered", True)):
            mutated = copy.deepcopy(observations)
            mutated["receipts"]["transport_gate"][field] = bad
            assert orchestrator.evaluate_case_outcome(row, mutated) == "FAIL"
    else:
        for field, bad in (("ack_delivered", False), ("terminal_read_truncated", False)):
            mutated = copy.deepcopy(observations)
            mutated["receipts"]["transport_gate"][field] = bad
            assert orchestrator.evaluate_case_outcome(row, mutated) == "FAIL"


def test_commit_authorization_bundle_violations_fail_in_evaluator():
    for mutate, expected in (
        (lambda bundle: bundle["current"].update(now=200), "authorization_expired"),
        (lambda bundle: bundle["current"].update(stage="stage-2"), "stage_changed"),
        (
            lambda bundle: bundle["commit_request"].update(generation=1),
            "generation_mismatch",
        ),
        (lambda bundle: bundle["current"].update(generation=1), "stale_generation"),
        (
            lambda bundle: bundle["commit_request"].update(branch="other"),
            "request_branch_mismatch",
        ),
        (lambda bundle: bundle["current"].update(head="e" * 40), "stale_head"),
        (
            lambda bundle: bundle["commit_request"]["files"][0].update(content="tamper"),
            "authorization_bytes_mismatch",
        ),
    ):
        observations = legal_observations("W")
        bundle = legal_bundle()
        mutate(bundle)
        observations.update(bundle)
        state = orchestrator.evaluate_case_state("W", observations)
        assert state.verdict == "FAIL", (expected, state)
        assert expected in state.failures


# ------------------------------------------------------------------ pure checks


def test_check_commit_authorization_bindings_and_one_shot():
    bundle = legal_bundle()
    assert orchestrator.check_commit_authorization(
        bundle["authorization"], bundle["commit_request"], bundle["current"]
    ).ok

    mutations = [
        (("authorization", "one_shot"), False, "authorization_not_one_shot"),
        (("authorization", "used"), True, "authorization_already_used"),
        (("authorization", "intent_id"), "other", "intent_id_mismatch"),
        (("authorization", "state"), "state-2", "authorization_state_mismatch"),
        (("authorization", "branch"), "dev", "authorization_branch_mismatch"),
        (("authorization", "write_namespace"), "ns-2", "write_namespace_mismatch"),
        (("authorization", "manifest_sha256"), "f" * 64, "manifest_mismatch"),
        (("authorization", "deletes"), ["new.txt"], "deletes_mismatch"),
        (("current", "stage"), "stage-2", "stage_changed"),
        (("commit_request", "stage"), "stage-2", "stage_mismatch"),
        (("current", "generation"), 1, "stale_generation"),
        (("commit_request", "generation"), 1, "generation_mismatch"),
        (("current", "head"), "e" * 40, "stale_head"),
        (("commit_request", "head"), "e" * 40, "head_mismatch"),
        (("current", "now"), 200, "authorization_expired"),
    ]
    for (section, key), value, expected in mutations:
        mutated = legal_bundle()
        mutated[section][key] = value
        result = orchestrator.check_commit_authorization(
            mutated["authorization"], mutated["commit_request"], mutated["current"]
        )
        assert not result.ok
        assert expected in result.failures, (section, key, result)
        assert result.gaps == ()

    tampered = legal_bundle()
    tampered["commit_request"]["files"][0]["content"] = "tampered"
    result = orchestrator.check_commit_authorization(
        tampered["authorization"], tampered["commit_request"], tampered["current"]
    )
    assert "authorization_bytes_mismatch" in result.failures

    replayed = legal_bundle()
    replayed["current"]["used_intents"] = ["intent-1"]
    result = orchestrator.check_commit_authorization(
        replayed["authorization"], replayed["commit_request"], replayed["current"]
    )
    assert "authorization_replay" in result.failures

    missing = legal_bundle()
    del missing["authorization"]["head"]
    result = orchestrator.check_commit_authorization(
        missing["authorization"], missing["commit_request"], missing["current"]
    )
    assert not result.ok and result.failures == () and result.gaps

    escape = legal_bundle()
    escape["commit_request"]["files"][0]["path"] = "../escape.txt"
    result = orchestrator.check_commit_authorization(
        escape["authorization"], escape["commit_request"], escape["current"]
    )
    assert not result.ok and result.gaps and result.failures == ()


def test_check_unknown_stop_persistent_and_no_redispatch():
    legal = {
        "claim_state": "sent_unknown",
        "restart_persisted_state": "occupied:sent_unknown",
        "redispatch_count": 0,
        "write_count": 0,
    }
    assert orchestrator.check_unknown_stop(legal).ok
    assert orchestrator.check_unknown_stop(
        {
            "operation_status": "unknown",
            "restart_persisted_state": "stopped",
            "redispatch_count": 0,
            "write_count": 0,
            "dispatch_allowed": False,
            "retry_blocked_reason": "occupied:sent_unknown",
        }
    ).ok
    assert orchestrator.check_unknown_stop(
        {"operation_status": "unknown", "restart_persisted_state": "stopped"},
        require_counts=False,
    ).ok

    for key, value, expected in (
        ("claim_state", "sent", "unknown_state_not_preserved"),
        ("restart_persisted_state", "fresh", "unknown_not_persisted_after_restart"),
        ("redispatch_count", 1, "redispatch_after_unknown"),
        ("write_count", 1, "write_after_unknown"),
        ("dispatch_allowed", True, "redispatch_allowed_after_unknown"),
        ("retry_count", 1, "redispatch_after_unknown"),
        ("redispatch_request_id", "intent-2", "redispatch_after_unknown"),
        ("retry_blocked_reason", "fresh", "retry_not_blocked_after_unknown"),
    ):
        mutated = dict(legal)
        mutated[key] = value
        result = orchestrator.check_unknown_stop(mutated)
        assert not result.ok
        assert any(expected in item for item in result.failures), (key, result)

    missing = dict(legal)
    del missing["redispatch_count"]
    result = orchestrator.check_unknown_stop(missing)
    assert not result.ok and result.failures == () and result.gaps


def test_check_fault_location_independent_transport_gate():
    for row in ("U1", "U2"):
        assert orchestrator.check_fault_location(row, gate_receipt(row)).ok
    result = orchestrator.check_fault_location("W", gate_receipt("U1"))
    assert not result.ok and result.gaps
    for bad in ("not-a-receipt", {}, {"id": "only"}):
        result = orchestrator.check_fault_location("U1", bad)
        assert not result.ok and result.failures

    mutations = [
        ("trusted", False),
        ("independent_observer", False),
        ("transport_gate", False),
        ("upstream_full_message", ""),
        ("downstream_bytes", -1),
        ("write_authorization", True),
        ("failure_stage", "after_status"),
        ("native_receipt_received", False),
        ("ack_delivered", True),
    ]
    for key, value in mutations:
        receipt = gate_receipt("U1")
        receipt[key] = value
        result = orchestrator.check_fault_location("U1", receipt)
        assert not result.ok and result.failures, (key, result)
    for key, value in (
        ("ack_delivered", False),
        ("terminal_read_truncated", False),
    ):
        receipt = gate_receipt("U2")
        receipt[key] = value
        result = orchestrator.check_fault_location("U2", receipt)
        assert not result.ok and result.failures


# ------------------------------------------------------------------ static bounds


def test_orchestrator_has_no_network_or_execution_imports():
    source = (
        ROOT / "tools" / "c1_equivalent" / "orchestrator.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden = {
        "socket",
        "http",
        "urllib",
        "requests",
        "httpx",
        "asyncio",
        "subprocess",
        "multiprocessing",
        "ctypes",
        "molt",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden, alias.name
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in forbidden
    assert "def main(" not in source
