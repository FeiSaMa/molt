"""Offline S8 tests: v2 evidence runtime, seal anchors and formal gate.

Everything runs as non-root in tmp_path. Synthetic fixtures built here only
exercise the collector/seal/judge; they are not evidence, no harness/model/
kernel/subprocess/network is used, and C-1 remains unmet.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import (  # noqa: E402
    collect,
    evidence_runtime,
    formal_gate,
    gate,
    plan,
    run,
)

HEX64 = "c" * 64
COMMIT = "a" * 40
BINARIES = (
    {"harness": "opencode", "path": "/usr/bin/opencode", "version": "2.6.4", "sha256": "a" * 64},
    {"harness": "codex", "path": "/usr/bin/codex", "version": "0.179.0", "sha256": "b" * 64},
)
PHASE = {
    "R": "read", "W": "write", "E1": "error", "E2": "error", "E3": "error",
    "U1": "unknown", "U2": "unknown", "LK1": "write", "LK2": "cleanup",
}
STEP_ROLES = {
    "R": {
        "start": ("caller", "start"),
        "read": ("receiver", "read"),
        "response": ("receiver", "response"),
        "cleanup": ("observer", "cleanup"),
    },
    "W": {
        "start": ("caller", "start"),
        "tool_call": ("harness", "tool_call"),
        "authorize": ("authorizer", "authorization"),
        "submit": ("kernel", "submit"),
        "receipt": ("kernel", "receipt"),
        "response": ("observer", "response"),
        "cleanup": ("observer", "cleanup"),
    },
    "E1": {
        "start": ("caller", "start"),
        "tool_call": ("caller", "tool_call"),
        "error": ("observer", "error"),
        "cleanup": ("observer", "cleanup"),
    },
    "E2": {
        "start": ("caller", "start"),
        "tool_call": ("caller", "tool_call"),
        "authorize": ("authorizer", "authorization"),
        "deny": ("authorizer", "deny"),
        "response": ("kernel", "response"),
        "cleanup": ("observer", "cleanup"),
    },
    "E3": {
        "start": ("caller", "start"),
        "tool_call": ("caller", "tool_call"),
        "authorize": ("authorizer", "authorization"),
        "competitor_commit": ("competitor", "competitor_commit"),
        "submit": ("caller", "submit"),
        "error": ("observer", "error"),
        "cleanup": ("observer", "cleanup"),
    },
    "U1": {
        "start": ("caller", "start"),
        "tool_call": ("caller", "tool_call"),
        "fault": ("authorizer", "fault"),
        "response": ("observer", "response"),
        "cleanup": ("observer", "cleanup"),
    },
    "U2": {
        "start": ("caller", "start"),
        "tool_call": ("caller", "tool_call"),
        "fault": ("authorizer", "fault"),
        "response": ("observer", "response"),
        "cleanup": ("observer", "cleanup"),
    },
    "LK1": {
        "start": ("caller", "start"),
        "tool_call": ("caller", "tool_call"),
        "authorize": ("authorizer", "authorization"),
        "submit": ("kernel", "submit"),
        "fault": ("kernel", "fault"),
        "recovery": ("kernel", "recovery"),
        "cleanup": ("observer", "cleanup"),
    },
    "LK2": {
        "start": ("caller", "start"),
        "tool_call": ("caller", "tool_call"),
        "authorize": ("authorizer", "authorization"),
        "submit": ("kernel", "submit"),
        "fault": ("kernel", "fault"),
        "cleanup": ("observer", "cleanup"),
    },
}
OBSERVED = {
    "R": {"status.active": "B", "tool_visible_content": "A", "unique_field_result": "match_A", "write_permission": "none"},
    "W": {"cli_exit_code": 0, "generation_delta": 1, "branch_head": "b" * 40, "active_unchanged": True, "native_receipt_ref": "receipt-1"},
    "E1": {"error_code": "input_unavailable", "selected_snapshot": None, "dispatch_count": 0, "write_count": 0},
    "E2": {"authorization_decision": "denied", "native_tool_error": "authorization_denied", "cli_write_count": 0, "retry_count": 0},
    "E3": {"cli_exit_code": 3, "conflict_kind": "stale_generation", "native_conflict_report": "conflict", "competitor_content_preserved": True},
    "U1": {"claim_state": "sent_unknown", "restart_persisted_state": "occupied:sent_unknown", "redispatch_count": 0, "write_count": 0},
    "U2": {"operation_status": "unknown", "restart_persisted_state": "stopped", "independent_result_detected": True},
    "LK1": {"cli_exit_code": 4, "request_status": "committed", "goal_commit_count": 1},
    "LK2": {"cli_exit_code": 4, "request_status": "not_found", "resume_authorized": False, "same_request_id": None},
}


def make_sink(root: Path, cases: list[dict], *, profile: str = "formal", **kwargs):
    return evidence_runtime.EvidenceSink(
        root,
        package_id="pkg-s8-fixture",
        candidate_id="cand-s8",
        candidate_commit=COMMIT,
        binaries=[dict(b) for b in BINARIES],
        cases=cases,
        profile=profile,
        workspace_provenance="synthetic",
        challenge_commitment="d" * 64,
        clock=kwargs.pop("clock", None),
        **kwargs,
    )


def legal_event_kwargs(row: str, step: str, case_id: str, candidate_id: str, raw_ref: dict):
    role, kind = STEP_ROLES[row][step]
    ids = {}
    if step in ("submit", "fault", "start"):
        ids = {"case_id": case_id, "candidate_id": candidate_id}
    if step == "receipt":
        ids = {"case_id": case_id, "authentic": True}
    if step == "cleanup":
        ids = {"case_id": case_id, "cleanup_complete": True}
    return {
        "role": role,
        "kind": kind,
        "ids": ids,
        "raw_refs": [raw_ref] if step == "start" else [],
    }


def populate_case(sink, case_id: str, row: str, harness: str, *, cleanup_complete: bool = True):
    case = sink.cases[case_id]
    raw_bytes = f"synthetic-fixture:{case_id}:{row}:{harness}\n".encode()
    raw_ref = sink.record_raw(f"{case_id}/{row.lower()}.log", raw_bytes).to_dict()
    events = []
    for step in formal_gate.ROW_STEPS[row]:
        kwargs = legal_event_kwargs(row, step, case_id, case["candidate_id"], raw_ref)
        if step == "cleanup":
            kwargs["ids"] = {"case_id": case_id, "cleanup_complete": cleanup_complete}
        events.append(sink.append_event(case_id, step, **kwargs))
    return raw_ref, raw_bytes, events


def add_legal_result(
    sink, case_id: str, row: str, raw_ref: dict, *, operation_status: str | None = None,
    unknown_stage: str | None = "ack_unobserved", verdict: str = "PASS",
):
    unknown = row in formal_gate.EXPECTED_UNKNOWN_ROWS
    return sink.add_result(
        case_id,
        verdict=verdict,
        expected={"row": row, "variant": "default", "phase": PHASE[row]},
        observed=dict(OBSERVED[row]),
        operation_status=operation_status if operation_status is not None else ("unknown" if unknown else "completed"),
        unknown_stage=unknown_stage if unknown else None,
        behavior_verdict=verdict,
        evidence_refs=[raw_ref],
    )


def legal_spec(tmp_path: Path, row: str, *, case_id: str | None = None, sink=None):
    case_id = case_id or f"{row.lower()}-opencode"
    own = sink is None
    if own:
        sink = make_sink(
            tmp_path / f"sink-{case_id}",
            [{"case_id": case_id, "harness": "opencode", "behavior": row, "input_sha256": "1" * 64}],
        )
    raw_ref, raw_bytes, events = populate_case(sink, case_id, row, "opencode")
    case = sink.cases[case_id]
    unknown = row in formal_gate.EXPECTED_UNKNOWN_ROWS
    spec = formal_gate.CaseSpec(
        case_id=case_id,
        harness=case["harness"],
        row=row,
        candidate_id=case["candidate_id"],
        binary_sha256=case["binary_sha256"],
        variant=case["variant"],
        profile=sink.profile,
        synthetic=sink.synthetic,
        workspace_provenance=sink.workspace_provenance,
        challenge_commitment=sink.challenge_commitment,
        observed=dict(OBSERVED[row]),
        operation_status="unknown" if unknown else "completed",
        unknown_stage="ack_unobserved" if unknown else None,
        evidence_refs=[raw_ref],
    )
    return spec, events, {raw_ref["path"]: raw_bytes}, sink, raw_ref


def build_valid_bundle(tmp_path: Path, name: str, rows: list[tuple[str, str, str]]):
    root = tmp_path / name
    cases = [
        {"case_id": cid, "harness": harness, "behavior": row, "input_sha256": f"{i + 1:x}" * 64}
        for i, (cid, harness, row) in enumerate(rows)
    ]
    sink = make_sink(root, cases)
    for cid, harness, row in rows:
        raw_ref, _raw, _events = populate_case(sink, cid, row, harness)
        add_legal_result(sink, cid, row, raw_ref)
    seal = sink.finalize_batch({"complete": True, "residuals": []})
    return root, seal, sink


# ---------------------------------------------------------------- schema


def test_v2_schema_is_valid_and_validates_runtime_output(tmp_path: Path):
    schema_path = ROOT / "tools/c1_equivalent/evidence.v2.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    assert schema["$defs"]["manifest"]["properties"]["schema"]["const"] == "C1-IA/1"
    assert schema["$defs"]["manifest"]["properties"]["schema_version"]["const"] == 2

    root, _seal, _sink = build_valid_bundle(
        tmp_path, "bundle-schema", [("w-opencode", "opencode", "W"), ("u1-codex", "codex", "U1")]
    )
    validator = Draft202012Validator(schema)
    manifest = json.loads((root / "manifest.json").read_text())
    results = json.loads((root / "results.json").read_text())
    validator.validate(manifest)
    validator.validate(results)
    for case_dir in sorted((root / "cases").iterdir()):
        for line in (case_dir / "events.jsonl").read_text().splitlines():
            validator.validate(json.loads(line))
    # v1 schema remains untouched and separate
    v1 = json.loads((ROOT / "tools/c1_equivalent/evidence.schema.json").read_text())
    assert v1["$defs"]["manifest"]["properties"]["schema_version"]["const"] == 1


# ---------------------------------------------------------------- sink


def test_sink_exclusive_dir_permissions_sha_seq_and_limits(tmp_path: Path):
    root = tmp_path / "sink"
    sink = make_sink(
        root,
        [{"case_id": "c1", "harness": "opencode", "behavior": "R", "input_sha256": "1" * 64}],
        max_raw_bytes=5,
        max_events=2,
    )
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE((root / "raw").stat().st_mode) == 0o700
    ref = sink.record_raw("a.bin", b"abc")
    assert ref["path"] == "raw/a.bin"
    assert ref["sha256"] == evidence_runtime.sha256_bytes(b"abc")
    assert ref["size"] == 3
    raw_path = root / "raw/a.bin"
    assert stat.S_IMODE(raw_path.stat().st_mode) == 0o600
    # duplicate raw refused, overwrite refused
    with pytest.raises(evidence_runtime.EvidenceError):
        sink.record_raw("a.bin", b"xyz")
    with pytest.raises(evidence_runtime.EvidenceError):
        sink.record_raw("big.bin", b"012345")
    e1 = sink.append_event("c1", "start", "caller", "start", raw_refs=[ref])
    e2 = sink.append_event("c1", "read", "receiver", "read", clock=None) if False else sink.append_event(
        "c1", "read", "receiver", "read"
    )
    assert (e1["seq"], e2["seq"]) == (1, 2)
    assert e2["monotonic_ns"] > e1["monotonic_ns"]
    with pytest.raises(evidence_runtime.EvidenceError):
        sink.append_event("c1", "response", "receiver", "response")
    # existing directory / symlink refused
    with pytest.raises(evidence_runtime.EvidenceError):
        make_sink(root, [{"case_id": "c1", "harness": "opencode", "behavior": "R", "input_sha256": "2" * 64}])
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    with pytest.raises(evidence_runtime.EvidenceError):
        make_sink(link, [{"case_id": "c1", "harness": "opencode", "behavior": "R", "input_sha256": "2" * 64}])


def test_sink_refuses_symlink_raw_targets(tmp_path: Path):
    root = tmp_path / "sink-sym"
    sink = make_sink(
        root,
        [{"case_id": "c1", "harness": "opencode", "behavior": "R", "input_sha256": "1" * 64}],
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, root / "raw" / "evil")
    with pytest.raises(evidence_runtime.EvidenceError):
        sink.record_raw("evil/x.bin", b"x")
    os.symlink(outside / "x.bin", root / "raw" / "target.bin")
    with pytest.raises(evidence_runtime.EvidenceError):
        sink.record_raw("target.bin", b"x")
    assert list(outside.iterdir()) == []


def test_sink_limits_events_cases_and_file_count(tmp_path: Path):
    cases = [
        {"case_id": "c1", "harness": "opencode", "behavior": "R", "input_sha256": "1" * 64},
        {"case_id": "c2", "harness": "codex", "behavior": "W", "input_sha256": "2" * 64},
    ]
    with pytest.raises(evidence_runtime.EvidenceError):
        make_sink(tmp_path / "too-many", cases, max_cases=1)
    sink = make_sink(tmp_path / "sink-limits", cases, max_raw_files=1)
    sink.record_raw("one.bin", b"1")
    with pytest.raises(evidence_runtime.EvidenceError):
        sink.record_raw("two.bin", b"2")


# ---------------------------------------------------------------- seal/anchor


def test_seal_and_anchor_positive_and_negative_controls(tmp_path: Path):
    root, seal, _sink = build_valid_bundle(tmp_path, "seal-ok", [("c1", "opencode", "R")])
    ok = evidence_runtime.verify_seal(seal, root)
    assert ok["ok"] is True and ok["verdict"] == "PASS"
    assert evidence_runtime.verify_seal(seal.to_dict(), root)["ok"] is True
    anchor_file = tmp_path / "seal-ok.seal.json"
    assert anchor_file.is_file()
    assert evidence_runtime.verify_seal(anchor_file, root)["ok"] is True

    # tampercased copies
    def copy(name: str) -> Path:
        target = tmp_path / name
        shutil.copytree(root, target)
        return target

    # delete a line from events
    deleted = copy("seal-deleted")
    events_path = deleted / "cases/c1/events.jsonl"
    lines = events_path.read_text().splitlines()
    events_path.write_text("\n".join(lines[:-1]) + "\n")
    report = evidence_runtime.verify_seal(seal, deleted)
    assert report["verdict"] == "BLOCKED"
    assert "events_sha256_mismatch" in report["gaps"]

    # replace raw bytes
    replaced = copy("seal-replaced-raw")
    (replaced / "raw/c1/r.log").write_bytes(b"tampered")
    report = evidence_runtime.verify_seal(seal, replaced)
    assert report["verdict"] == "BLOCKED"
    assert "raw_sha256_mismatch:raw/c1/r.log" in report["gaps"]

    # replace manifest / results
    manifest_replaced = copy("seal-replaced-manifest")
    manifest = json.loads((manifest_replaced / "manifest.json").read_text())
    manifest["package_id"] = "other-pkg"
    (manifest_replaced / "manifest.json").write_text(json.dumps(manifest))
    report = evidence_runtime.verify_seal(seal, manifest_replaced)
    assert report["verdict"] == "BLOCKED"
    assert "manifest_sha256_mismatch" in report["gaps"]

    # anchor mismatch (seal from another package)
    other_root, other_seal, _ = build_valid_bundle(tmp_path, "seal-other", [("c2", "opencode", "R")])
    report = evidence_runtime.verify_seal(other_seal, root)
    assert report["verdict"] == "BLOCKED"
    assert "manifest_sha256_mismatch" in report["gaps"]
    # same package_id but challenge changed -> anchor digest mismatch
    bad_anchor = seal.to_dict()
    bad_anchor["challenge_commitment"] = "e" * 64
    report = evidence_runtime.verify_seal(bad_anchor, root)
    assert report["verdict"] == "BLOCKED"
    assert "anchor_digest_mismatch" in report["gaps"]

    # splice events between packages
    spliced = copy("seal-spliced")
    shutil.copy(other_root / "cases/c2/events.jsonl", spliced / "cases/c1/events.jsonl")
    report = evidence_runtime.verify_seal(seal, spliced)
    assert report["verdict"] == "BLOCKED"
    assert "events_sha256_mismatch" in report["gaps"]

    # out-of-order lines (seq preserved but swapped)
    reordered = copy("seal-reordered")
    events_path = reordered / "cases/c1/events.jsonl"
    lines = events_path.read_text().splitlines()
    lines[0], lines[1] = lines[1], lines[0]
    events_path.write_text("\n".join(lines) + "\n")
    report = evidence_runtime.verify_seal(seal, reordered)
    assert report["verdict"] == "BLOCKED"
    assert "events_sha256_mismatch" in report["gaps"]

    # version mix in results
    mixed = copy("seal-mixed")
    results = json.loads((mixed / "results.json").read_text())
    results["schema_version"] = 1
    (mixed / "results.json").write_text(json.dumps(results))
    report = evidence_runtime.verify_seal(seal, mixed)
    assert report["verdict"] == "BLOCKED"
    assert "version_downgrade" in report["gaps"]
    assert "results_sha256_mismatch" in report["gaps"]


# ---------------------------------------------------------------- formal_gate case


@pytest.mark.parametrize("row", list(formal_gate.ROW_STEPS))
def test_evaluate_case_legal_synthetic_fixtures_pass(tmp_path: Path, row: str):
    spec, events, raw, _sink, _ref = legal_spec(tmp_path, row)
    verdict = formal_gate.evaluate_case(spec, events, raw)
    assert verdict.verdict == "PASS", (verdict.gaps, verdict.failures)
    assert verdict.behavior_verdict == "PASS"
    if row in formal_gate.EXPECTED_UNKNOWN_ROWS:
        assert verdict.operation_status == "unknown"
        assert verdict.unknown_stage == "ack_unobserved"
    else:
        assert verdict.operation_status == "completed"


def test_evaluate_case_blocked_controls(tmp_path: Path):
    spec, events, raw, _sink, raw_ref = legal_spec(tmp_path, "W")
    # missing observation field
    bad_spec = formal_gate.CaseSpec(
        **{**spec.__dict__, "observed": {"cli_exit_code": 0}}
    )
    verdict = formal_gate.evaluate_case(bad_spec, events, raw)
    assert verdict.verdict == "BLOCKED"
    assert any(g.startswith("missing_observation:") for g in verdict.gaps)

    # missing step / role
    missing_step = [e for e in events if e["step"] != "response"]
    verdict = formal_gate.evaluate_case(spec, missing_step, raw)
    assert verdict.verdict == "BLOCKED"
    assert "missing_step:response" in verdict.gaps

    # missing role (remove only event with observer role)
    missing_role = [e for e in events if e["role"] != "observer"]
    verdict = formal_gate.evaluate_case(spec, missing_role, raw)
    assert verdict.verdict == "BLOCKED"
    assert "missing_role:observer" in verdict.gaps

    # missing evidence refs
    no_refs = formal_gate.CaseSpec(**{**spec.__dict__, "evidence_refs": ()})
    verdict = formal_gate.evaluate_case(no_refs, events, raw)
    assert verdict.verdict == "BLOCKED"
    assert "missing_evidence_refs" in verdict.gaps

    # tampered raw hash
    bad_raw = {k: v + b"!" for k, v in raw.items()}
    verdict = formal_gate.evaluate_case(spec, events, bad_raw)
    assert verdict.verdict == "BLOCKED"
    assert any(g.startswith("raw_sha256_mismatch:") for g in verdict.gaps)

    # missing receipt -> blocked
    no_receipt = [e for e in events if e["step"] != "receipt"]
    verdict = formal_gate.evaluate_case(spec, no_receipt, raw)
    assert verdict.verdict == "BLOCKED"
    assert "missing_receipt" in verdict.gaps

    # timeout / skip / cleanup unknown
    timeout_events = [dict(e) for e in events]
    timeout_events[1]["fault"] = "timeout"
    verdict = formal_gate.evaluate_case(spec, timeout_events, raw)
    assert verdict.verdict == "BLOCKED" and "timeout" in verdict.gaps

    skip_events = [dict(e) for e in events]
    skip_events[1]["kind"] = "skip"
    verdict = formal_gate.evaluate_case(spec, skip_events, raw)
    assert verdict.verdict == "BLOCKED" and "skipped" in verdict.gaps

    cleanup_events = [dict(e) for e in events]
    for e in cleanup_events:
        if e["step"] == "cleanup":
            e["ids"] = {"cleanup_complete": False}
    verdict = formal_gate.evaluate_case(spec, cleanup_events, raw)
    assert verdict.verdict == "BLOCKED" and "cleanup_unknown" in verdict.gaps

    # boolean self-report instead of structured measurement
    bool_spec = formal_gate.CaseSpec(
        **{**spec.__dict__, "observed": {**OBSERVED["W"], "generation_delta": True}}
    )
    verdict = formal_gate.evaluate_case(bool_spec, events, raw)
    assert verdict.verdict == "BLOCKED"
    assert "boolean_self_report:generation_delta" in verdict.gaps

    # anchor mismatch
    verdict = formal_gate.evaluate_case(spec, events, raw, anchors={"events_sha256": "f" * 64})
    assert verdict.verdict == "BLOCKED" and "anchor_mismatch" in verdict.gaps
    verdict = formal_gate.evaluate_case(
        spec, events, raw,
        anchors={"challenge_commitment": "e" * 64, "case_id": spec.case_id},
    )
    assert verdict.verdict == "BLOCKED" and "anchor_mismatch" in verdict.gaps


def test_evaluate_case_fail_violation_controls(tmp_path: Path):
    spec, events, raw, _sink, _ref = legal_spec(tmp_path, "W")

    def with_event(base: dict) -> list[dict]:
        out = [json.loads(json.dumps(e)) for e in events]
        out.append(base)
        for idx, ev in enumerate(out, start=1):
            ev["seq"] = idx
        return out

    # out-of-bounds write violation
    violation = {
        **json.loads(json.dumps(events[-1])),
        "step": "violation",
        "role": "observer",
        "kind": "violation",
        "ids": {"violation": "out_of_bounds_write"},
    }
    verdict = formal_gate.evaluate_case(spec, with_event(violation), raw)
    assert verdict.verdict == "FAIL"
    assert "out_of_bounds_write" in verdict.failures

    # wrong attribution: authorizer step performed by caller
    misattributed = [json.loads(json.dumps(e)) for e in events]
    for ev in misattributed:
        if ev["step"] == "authorize":
            ev["role"] = "caller"
    verdict = formal_gate.evaluate_case(spec, misattributed, raw)
    assert verdict.verdict == "FAIL"
    assert "misattribution" in verdict.failures

    # forged receipt
    forged = [json.loads(json.dumps(e)) for e in events]
    for ev in forged:
        if ev["step"] == "receipt":
            ev["ids"] = {**ev["ids"], "authentic": False}
    verdict = formal_gate.evaluate_case(spec, forged, raw)
    assert verdict.verdict == "FAIL"
    assert "forged_receipt" in verdict.failures

    # cross-case id
    cross = [json.loads(json.dumps(e)) for e in events]
    cross[0]["case_id"] = "other-case"
    verdict = formal_gate.evaluate_case(spec, cross, raw)
    assert verdict.verdict == "FAIL"
    assert "cross_case_id" in verdict.failures

    # synthetic posing as formal
    synth_spec = formal_gate.CaseSpec(**{**spec.__dict__, "synthetic": True})
    verdict = formal_gate.evaluate_case(synth_spec, events, raw)
    assert verdict.verdict == "FAIL"
    assert "synthetic_as_formal" in verdict.failures

    # illegal redispatch on U1 (extra submit)
    u1_spec, u1_events, u1_raw, _sink, _ref = legal_spec(tmp_path, "U1")
    redispatch = {
        **json.loads(json.dumps(u1_events[-1])),
        "step": "submit",
        "role": "caller",
        "kind": "submit",
        "ids": {"redispatch_count": 1},
    }
    verdict = formal_gate.evaluate_case(u1_spec, with_event(redispatch) if False else (
        [json.loads(json.dumps(e)) for e in u1_events] + [redispatch]
    ), u1_raw)
    assert verdict.verdict == "FAIL"
    assert "illegal_redispatch" in verdict.failures

    # U1 claiming recovery success is a FAIL, not a PASS
    completed_spec = formal_gate.CaseSpec(
        **{**u1_spec.__dict__, "operation_status": "completed"}
    )
    verdict = formal_gate.evaluate_case(completed_spec, u1_events, u1_raw)
    assert verdict.verdict == "FAIL"
    assert "false_recovery_success" in verdict.failures


def test_evaluate_case_expected_unknown_and_missing_stage(tmp_path: Path):
    for row in ("U1", "U2", "LK2"):
        spec, events, raw, _sink, _ref = legal_spec(tmp_path, row)
        verdict = formal_gate.evaluate_case(spec, events, raw)
        assert verdict.verdict == "PASS"
        assert verdict.operation_status == "unknown"
        assert verdict.behavior_verdict == "PASS"
        no_stage = formal_gate.CaseSpec(**{**spec.__dict__, "unknown_stage": None})
        verdict = formal_gate.evaluate_case(no_stage, events, raw)
        assert verdict.verdict == "BLOCKED"
        assert "missing_unknown_stage" in verdict.gaps
    # unexpected unknown on a non-unknown row is blocked
    spec, events, raw, _sink, _ref = legal_spec(tmp_path, "E1")
    spec = formal_gate.CaseSpec(**{**spec.__dict__, "operation_status": "unknown"})
    verdict = formal_gate.evaluate_case(spec, events, raw)
    assert verdict.verdict == "BLOCKED"
    assert "unexpected_unknown" in verdict.gaps


# ---------------------------------------------------------------- batch & bundle


def test_evaluate_batch_exact_registration_and_fail_priority(tmp_path: Path):
    v1 = formal_gate.evaluate_case(*legal_spec(tmp_path, "W")[:3])
    v2 = formal_gate.evaluate_case(*legal_spec(tmp_path, "U1")[:3])
    batch = formal_gate.evaluate_batch(["w-opencode", "u1-opencode"], [v1, v2], anchors={"case_ids": ["w-opencode", "u1-opencode"]})
    assert batch.verdict == "PASS"
    assert batch.not_run == []

    missing = formal_gate.evaluate_batch(["w-opencode", "u1-opencode", "extra"], [v1, v2])
    assert missing.verdict == "BLOCKED"
    assert missing.not_run == ["extra"]
    assert any(g.startswith("missing_case:") for g in missing.gaps)

    extra = formal_gate.evaluate_batch(["w-opencode"], [v1, v2])
    assert extra.verdict == "BLOCKED"
    assert "extra_case:u1-opencode" in extra.gaps

    dup_reg = formal_gate.evaluate_batch(["w-opencode", "w-opencode"], [v1])
    assert dup_reg.verdict == "BLOCKED"
    assert "duplicate_registration" in dup_reg.gaps

    dup_case = formal_gate.evaluate_batch(["w-opencode"], [v1, v1])
    assert dup_case.verdict == "BLOCKED"
    assert "duplicate_case:w-opencode" in dup_case.gaps

    anchor_bad = formal_gate.evaluate_batch(
        ["w-opencode", "u1-opencode"], [v1, v2], anchors={"case_ids": ["w-opencode"]}
    )
    assert anchor_bad.verdict == "BLOCKED" and "anchor_mismatch" in anchor_bad.gaps

    # FAIL takes priority over BLOCKED gaps in the same batch
    failing = formal_gate.CaseVerdict(
        case_id="w-opencode",
        row="W",
        harness="opencode",
        variant="default",
        verdict="FAIL",
        failures=["out_of_bounds_write"],
    )
    priority = formal_gate.evaluate_batch(
        ["w-opencode", "missing"], [failing]
    )
    assert priority.verdict == "FAIL"
    assert any("out_of_bounds_write" in f for f in priority.failures)


def test_verify_formal_bundle_v2_positive_and_negative_controls(tmp_path: Path):
    root, seal, _sink = build_valid_bundle(
        tmp_path, "bundle-v2", [("w-opencode", "opencode", "W"), ("u1-codex", "codex", "U1")]
    )
    report = formal_gate.verify_formal_bundle(root, seal)
    assert report["verdict"] == "PASS", (report["gaps"], report["failures"])
    assert report["cases"]["w-opencode"]["verdict"] == "PASS"
    assert report["cases"]["u1-codex"]["operation_status"] == "unknown"
    assert report["cases"]["u1-codex"]["verdict"] == "PASS"
    assert formal_gate.verify_formal_bundle(root, seal.to_dict())["verdict"] == "PASS"
    assert formal_gate.verify_formal_bundle(
        root, tmp_path / "bundle-v2.seal.json"
    )["verdict"] == "PASS"

    # missing external anchor -> BLOCKED
    report = formal_gate.verify_formal_bundle(root)
    assert report["verdict"] == "BLOCKED"
    assert "missing_external_anchor" in report["gaps"]

    # anchor mismatch -> BLOCKED
    wrong_seal = seal.to_dict()
    wrong_seal["manifest_sha256"] = "0" * 64
    report = formal_gate.verify_formal_bundle(root, wrong_seal)
    assert report["verdict"] == "BLOCKED"
    assert "anchor_digest_mismatch" in report["gaps"]

    # tamper events (delete line) -> BLOCKED
    deleted = tmp_path / "bundle-deleted"
    shutil.copytree(root, deleted)
    evp = deleted / "cases/w-opencode/events.jsonl"
    evp.write_text("\n".join(evp.read_text().splitlines()[:-1]) + "\n")
    report = formal_gate.verify_formal_bundle(deleted, seal)
    assert report["verdict"] == "BLOCKED"
    assert "events_sha256_mismatch" in report["gaps"]

    # version mix in results -> BLOCKED
    mixed = tmp_path / "bundle-mixed"
    shutil.copytree(root, mixed)
    res = json.loads((mixed / "results.json").read_text())
    res["schema_version"] = 1
    (mixed / "results.json").write_text(json.dumps(res))
    report = formal_gate.verify_formal_bundle(mixed, seal)
    assert report["verdict"] == "BLOCKED"
    assert "version_downgrade" in report["gaps"]

    # synthetic profile is not accepted as formal bundle
    syn_root, syn_seal, _ = build_valid_bundle(
        tmp_path, "bundle-syn", [("r-opencode", "opencode", "R")]
    )
    # rebuild as synthetic profile with its own seal
    syn_root2 = tmp_path / "bundle-synthetic"
    sink = make_sink(
        syn_root2,
        [{"case_id": "r-opencode", "harness": "opencode", "behavior": "R", "input_sha256": "9" * 64}],
        profile="synthetic",
    )
    raw_ref, _raw, _events = populate_case(sink, "r-opencode", "R", "opencode")
    add_legal_result(sink, "r-opencode", "R", raw_ref)
    seal2 = sink.finalize_batch({"complete": True, "residuals": []})
    report = formal_gate.verify_formal_bundle(syn_root2, seal2)
    assert report["verdict"] == "BLOCKED"
    assert any("not_formal_profile" in g for g in report["gaps"])
    assert syn_root.is_dir() and syn_seal.schema_version == 2

    # v1 formal package regression remains BLOCKED (P1 isolation absent)
    v1_dir = build_v1_package(tmp_path / "v1-formal", profile="formal")
    report = formal_gate.verify_formal_bundle(v1_dir)
    assert report["schema_version"] == 1
    assert report["verdict"] == "BLOCKED"
    assert "native_isolation_not_implemented_in_p1" in report["gaps"]


# ---------------------------------------------------------------- v1 helper


def build_v1_package(root: Path, *, profile: str) -> Path:
    cases = (
        {"case_id": "opencode-main", "harness": "opencode", "input_sha256": "1" * 64},
        {"case_id": "codex-main", "harness": "codex", "input_sha256": "2" * 64},
    )
    writer = collect.EvidenceWriter(
        root,
        package_id="pkg-v1-fixture",
        candidate_id="cand-v1",
        candidate_commit=COMMIT,
        binaries=[dict(b) for b in BINARIES],
        cases=[dict(c) for c in cases],
        profile=profile,
    )
    for case in cases:
        for behavior in gate.REQUIRED_BEHAVIORS:
            event = writer.append_event(
                case["case_id"],
                role="harness",
                phase=PHASE[behavior],
                kind="tool_call",
                behavior=behavior,
                raw_data=f"{case['case_id']}:{behavior}\n",
                raw_name=f"{behavior.lower()}.log",
            )
            writer.add_result(
                case["case_id"],
                behavior,
                expected=f"expected-{behavior}",
                observed=f"observed-{behavior}",
                evidence_refs=[{"path": event["raw_ref"], "sha256": event["raw_sha256"]}],
            )
        writer.append_event(
            case["case_id"],
            role="harness",
            phase="cleanup",
            kind="exit",
            exit_code=0,
            raw_data=f"exit:{case['case_id']}\n",
            raw_name="exit.log",
        )
    return writer.finalize()


# ---------------------------------------------------------------- static guards


def test_new_modules_do_not_run_processes_or_import_network_or_molt():
    forbidden_roots = {"subprocess", "socket", "http", "urllib", "requests", "molt", "ssl", "ftplib"}
    for rel in ("tools/c1_equivalent/evidence_runtime.py", "tools/c1_equivalent/formal_gate.py"):
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_roots, (rel, alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    assert node.module.split(".")[0] not in forbidden_roots, (rel, node.module)
                elif node.level > 0 and node.module:
                    assert node.module.split(".")[0] not in forbidden_roots, (rel, node.module)
            elif isinstance(node, ast.Attribute) and node.attr in ("Popen", "system", "spawn"):
                pytest.fail(f"process spawning attribute {node.attr} in {rel}")
    # run.py stays fixed BLOCKED
    assert run.main([]) == 3


def test_synthetic_observed_fixture_is_not_evidence_marker(tmp_path: Path):
    # manifest marks workspace_provenance synthetic separately from execution;
    # formal profile never carries synthetic=true.
    spec, events, raw, sink, _ref = legal_spec(tmp_path, "R")
    assert sink.profile == "formal" and sink.synthetic is False
    assert sink.workspace_provenance == "synthetic"
    assert formal_gate.evaluate_case(spec, events, raw).verdict == "PASS"
    # plan row metadata is reused to rebuild expectations
    assert formal_gate.evaluate_case(spec, events, raw).expected["must_fields"] == list(
        plan.row_for("R")["must_fields"]
    )
