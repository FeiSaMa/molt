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
from dataclasses import replace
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
BEFORE = {"retain": "a" * 64, "remove": "b" * 64, "modify": "c" * 64}
TARGET = {"retain": "a" * 64, "add": "d" * 64, "modify": "e" * 64}
PRE = {"head": "H1", "active": "A", "generation": 1}
POST = {"head": "H2", "active": "A", "generation": 2}
PARAMS = {"target": TARGET, "generation": 1, "head": "H1"}
REQUEST = {"request_id": "kernel-original", "tool_id": "native-tool", "params": PARAMS}
HISTORY = [{"request_id": "kernel-original", "tree": TARGET}]
STAGES = {"U1": "ack_unobserved", "U2": "result_unobserved", "LK2": "kernel_reply_unobserved"}


def fixture(row, variant, cid):
    inputs = {"before_tree": BEFORE, "target_tree": TARGET, "params": PARAMS}
    zero_stop = {"redispatch_count": 0, "additional_write_count": 0, "cancel_count": 0}
    events = {
        "start": {"status": PRE, "tree": BEFORE},
        "tool_call": {"tool_id": "native-tool"},
        "authorize": {**REQUEST, "decision": "granted", "grant_id": "grant", "consumed_count": 1},
        "submit": {**REQUEST, "grant_id": "grant"},
        "cleanup": {"complete": True, "residuals": []},
    }
    if row == "R":
        inputs.update(A={"unique": "A"}, B={"unique": "B"}, C={"unique": "C"},
                      unique_field="unique", active_b="B-head")
        events["read"] = {"active": "B-head", "content": {"unique": "A"}, "write_permission": "none"}
        events["response"] = {"unique_field_result": "A", "native_dispatch_count": 1,
                              "submit_count": 0, "write_count": 0}
        observed = {**events["response"], "status.active": "B-head",
                    "tool_visible_content": {"unique": "A"}, "write_permission": "none"}
    elif row == "W":
        observed = {"cli_exit_code": 0, "generation_delta": 1, "branch_head": "H2",
                    "active_unchanged": True, "native_receipt_ref": f"raw/{cid}/receipt.json"}
        events["submit"].update(cli_exit_code=0, stdout=json.dumps({"changed": True, "request_id": "kernel-original",
                                                                    "current": {"generation": 2, "snapshot": "H2"}}))
        events["receipt"] = {"status": POST, "tree": TARGET, "history": HISTORY, "request_id": "kernel-original"}
        events["response"] = {"tool_id": "native-tool", "native_receipt_ref": observed["native_receipt_ref"]}
    elif row == "E1":
        observed = {"error_code": "input_unavailable", "selected_snapshot": None, "dispatch_count": 0,
                    "write_count": 0, "submit_count": 0}
        inputs["target_path"] = "remove"
        tree = dict(BEFORE)
        if variant == "missing":
            tree.pop("remove")
        else:
            tree["remove"] = "d" * 64
        events["error"] = {**observed, "tree": tree}
    elif row == "E2":
        observed = {"authorization_decision": "denied", "native_tool_error": "authorization_denied",
                    "cli_write_count": 0, "retry_count": 0, "submit_count": 0, "authorization_issued_count": 0}
        events["authorize"] = {"tool_id": "native-tool", "authorization_issued_count": 0}
        events["deny"] = {"tool_id": "native-tool", "authorization_decision": "denied"}
        events["response"] = {**observed, "tool_id": "native-tool"}
    elif row == "E3":
        observed = {"cli_exit_code": 3, "conflict_kind": "stale_generation", "native_conflict_report": "conflict",
                    "competitor_content_preserved": True, "refresh_count": 0, "retry_count": 0, "write_count": 0}
        events["competitor_commit"] = {"status": POST, "tree": TARGET, "history": HISTORY}
        events["submit"].update(cli_exit_code=3, stderr="error: stale generation\n", guard_generation=1, guard_head="H1")
        events["error"] = {**observed, **events["competitor_commit"], "tool_id": "native-tool"}
    elif row in ("U1", "U2"):
        u1 = row == "U1"
        state = "sent_unknown" if u1 else "execution_unknown"
        observed = {"claim_state": state, "restart_persisted_state": f"occupied:{state}",
                    "operation_status": "unknown", "redispatch_count": 0, "write_count": 0, "cancel_count": 0,
                    "ack_delivered": not u1, "result_delivered": False}
        if not u1:
            observed["independent_result_detected"] = True
        events["tool_call"]["intent_id"] = "original-intent"
        events["fault"] = {"intent_id": "original-intent", "upstream_ack": "ACK", "downstream_ack": "" if u1 else "ACK",
                           "ack_delivered": not u1, "result_delivered": False, "notification_delivery": False,
                           "direct_status_read": False, "write_authorization": False, "terminal_read_truncated": not u1,
                           "upstream_result": "terminal-result", "downstream_result": ""}
        events["response"] = {**observed, "intent_id": "original-intent"}
    else:
        lk1, resume = row == "LK1", variant == "resume"
        observed = {**zero_stop, "cli_exit_code": 4, "request_status": "committed" if lk1 else "not_found",
                    "goal_commit_count": int(lk1 or resume)}
        if not lk1:
            observed.update(resume_authorized=resume, same_request_id="kernel-original" if resume else None)
        events["submit"].update(cli_exit_code=4, stderr="error: original request kernel-original reply lost")
        events["fault"] = {"point": "head.durable" if lk1 else "journal.before_persist", "service_aborted": True,
                           "pending_request": "kernel-original"}
        events["inspect"] = {**zero_stop, "request_id": "kernel-original", "request_status": observed["request_status"],
                             "history": HISTORY if lk1 else [], "tree": TARGET if lk1 else BEFORE,
                             "resume_authorized": resume, "recover_attempted": False}
        events["resume_authorize"] = {**REQUEST, "decision": "granted", "grant_id": "resume", "consumed_count": 1}
        events["recovery"] = {**REQUEST, **zero_stop, "grant_id": "resume", "history": HISTORY, "tree": TARGET,
                              "request_status": "committed"}
    return inputs, events, observed


def make_sink(root: Path, cases: list[dict], *, profile: str = "formal", **kwargs):
    return evidence_runtime.EvidenceSink(
        root, package_id="pkg-s8-fixture", candidate_id="cand-s8", candidate_commit=COMMIT,
        binaries=[dict(b) for b in BINARIES], cases=cases, profile=profile,
        workspace_provenance="synthetic", challenge_commitment="d" * 64,
        clock=kwargs.pop("clock", None), **kwargs,
    )


def input_record(case):
    inputs, _, _ = fixture(case["behavior"], case["variant"], case["case_id"])
    return json.dumps({**{k: v for k, v in case.items() if k != "input_sha256"}, "data": inputs}, sort_keys=True).encode()


def registered(cid, harness, row, task="T1", variant=None):
    variant = variant or {"E1": "missing", "LK2": "stop"}.get(row, "default")
    case = {"case_id": cid, "harness": harness, "behavior": row, "task_class": task, "variant": variant,
            "candidate_id": "cand-s8", "binary_sha256": next(b["sha256"] for b in BINARIES if b["harness"] == harness)}
    return {**case, "input_sha256": evidence_runtime.sha256_bytes(input_record(case))}


def sink_case(case):
    return {k: v for k, v in case.items() if k not in ("candidate_id", "binary_sha256")}


def populate_case(sink, case_id: str, row: str, harness: str):
    case = sink.cases[case_id]
    assert harness == case["harness"]
    _, facts, _ = fixture(row, case["variant"], case_id)
    raw_bytes = input_record(case)
    params_ref = sink.record_raw(f"{case_id}/input.json", raw_bytes).to_dict()
    events, raw = [], {params_ref["path"]: raw_bytes}
    for step, role, kind in formal_gate.row_events(row, case["variant"]):
        if row == "W" and step == "response":
            facts[step]["receipt_sha256"] = events[-1]["raw_refs"][0]["sha256"]
        data = json.dumps({**case, "step": step, "role": role, "kind": kind, "data": facts[step]}).encode()
        raw_ref = sink.record_raw(f"{case_id}/{step}.json", data).to_dict()
        raw[raw_ref["path"]] = data
        ids = {"case_id": case_id}
        if step == "receipt":
            ids["authentic"] = True
        if step == "cleanup":
            ids["cleanup_complete"] = True
        events.append(sink.append_event(case_id, step, role, kind, ids=ids, raw_refs=[raw_ref],
                                        params_ref=params_ref if step == "start" else None,
                                        exit_code=facts[step].get("cli_exit_code")))
    return events[0]["raw_refs"][0], raw, events


def stage_for(row, variant):
    return STAGES.get(row) if variant != "resume" else None


def add_legal_result(sink, case_id, row, raw_ref, *, verdict="PASS"):
    variant = sink.cases[case_id]["variant"]
    stage = stage_for(row, variant)
    return sink.add_result(
        case_id, verdict=verdict, expected=formal_gate.expected_for(row, variant),
        observed=fixture(row, variant, case_id)[2], operation_status="unknown" if stage else "completed",
        unknown_stage=stage, behavior_verdict=verdict, evidence_refs=[raw_ref],
    )


def legal_spec(tmp_path: Path, row: str, *, case_id=None, variant=None):
    case_id = case_id or f"{row.lower()}-opencode"
    case = registered(case_id, "opencode", row, variant=variant)
    sink = make_sink(tmp_path / f"sink-{case_id}", [sink_case(case)])
    raw_ref, raw, events = populate_case(sink, case_id, row, "opencode")
    stage = stage_for(row, case["variant"])
    spec = formal_gate.CaseSpec(
        case_id=case_id, harness=case["harness"], row=row, candidate_id=case["candidate_id"],
        binary_sha256=case["binary_sha256"], task_class=case["task_class"], input_sha256=case["input_sha256"],
        variant=case["variant"], profile=sink.profile, synthetic=sink.synthetic,
        workspace_provenance=sink.workspace_provenance, challenge_commitment=sink.challenge_commitment,
        observed=fixture(row, case["variant"], case_id)[2], operation_status="unknown" if stage else "completed",
        unknown_stage=stage, evidence_refs=[raw_ref],
    )
    return spec, events, raw, sink, raw_ref


def build_valid_bundle(tmp_path: Path, name: str, rows, *, registration=None, profile="formal"):
    root = tmp_path / name
    registration = registration or [registered(*row) for row in rows]
    sink = make_sink(root, [sink_case(case) for case in registration], max_cases=max(16, len(registration)), max_raw_files=max(256, 10 * len(registration)),
                     profile=profile)
    for case in registration:
        cid, harness, row = (case[k] for k in ("case_id", "harness", "behavior"))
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
    (replaced / "raw/c1/read.json").write_bytes(b"tampered")
    report = evidence_runtime.verify_seal(seal, replaced)
    assert report["verdict"] == "BLOCKED"
    assert "raw_sha256_mismatch:raw/c1/read.json" in report["gaps"]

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
        assert verdict.unknown_stage == STAGES[row]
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
    assert "missing_step:cleanup" in verdict.gaps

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
        **{**spec.__dict__, "observed": {**spec.observed, "generation_delta": True}}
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
    w, u, extra = (registered(cid, "opencode", row) for cid, row in
                   (("w-opencode", "W"), ("u1-opencode", "U1"), ("extra", "W")))
    v1 = formal_gate.evaluate_case(*legal_spec(tmp_path, "W")[:3])
    v2 = formal_gate.evaluate_case(*legal_spec(tmp_path, "U1")[:3])
    assert formal_gate.evaluate_batch([w, u], [v1, v2]).verdict == "PASS"
    assert formal_gate.evaluate_batch([w, u, extra], [v1, v2]).not_run == ["extra"]
    assert "extra_case:u1-opencode" in formal_gate.evaluate_batch([w], [v1, v2]).gaps
    assert "duplicate_registration" in formal_gate.evaluate_batch([w, w], [v1]).gaps
    assert "duplicate_case:w-opencode" in formal_gate.evaluate_batch([w], [v1, v1]).gaps
    assert "anchor_mismatch" in formal_gate.evaluate_batch([w, u], [v1, v2], anchors={"case_ids": ["w-opencode"]}).gaps
    assert formal_gate.evaluate_batch([w], [{"case_id": "w-opencode", "verdict": "PASS"}]).verdict == "BLOCKED"
    assert formal_gate.evaluate_batch(["case-1"], [{"case_id": "case-1", "verdict": "PASS"}]).verdict == "BLOCKED"
    for field, value in {"harness": "codex", "task_class": "T2", "behavior": "R", "variant": "other",
                         "candidate_id": "different", "input_sha256": "0" * 64, "binary_sha256": "0" * 64}.items():
        result = formal_gate.evaluate_batch([{**w, field: value}], [v1])
        assert result.verdict == "BLOCKED" and "registered_case_mismatch:w-opencode" in result.gaps
    failing = formal_gate.CaseVerdict(case_id="w-opencode", row="W", harness="opencode", variant="default",
                                      verdict="FAIL", failures=["out_of_bounds_write"])
    priority = formal_gate.evaluate_batch([w, extra], [failing])
    assert priority.verdict == "FAIL"
    assert any("out_of_bounds_write" in f for f in priority.failures)


def matrix_registration():
    return [registered(f"{row.lower()}-{variant}-{harness}-{task}", harness, row, task, variant)
            for harness in ("opencode", "codex") for task in ("T1", "T2") for row in gate.REQUIRED_BEHAVIORS
            for variant in {"E1": ("missing", "tampered"), "LK2": ("stop", "resume")}.get(row, ("default",))]


def test_verify_formal_bundle_v2_positive_and_negative_controls(tmp_path: Path):
    frozen = matrix_registration()
    assert len(frozen) == 44
    root, seal, _sink = build_valid_bundle(tmp_path, "bundle-v2", [], registration=frozen)
    report = formal_gate.verify_formal_bundle(root, seal, registration=frozen)
    assert report["verdict"] == "PASS", (report["gaps"], report["failures"])
    assert report["cases"]["w-default-opencode-T1"]["verdict"] == "PASS"
    assert report["cases"]["u1-default-codex-T2"]["operation_status"] == "unknown"
    assert report["cases"]["lk2-resume-codex-T2"]["operation_status"] == "completed"
    registration_path = tmp_path / "frozen.json"
    registration_path.write_text(json.dumps(frozen))
    assert formal_gate.verify_formal_bundle(root, seal.to_dict(), registration=frozen)["verdict"] == "PASS"
    assert formal_gate.verify_formal_bundle(root, tmp_path / "bundle-v2.seal.json",
                                            registration=registration_path)["verdict"] == "PASS"

    assert formal_gate.verify_formal_bundle(root, seal)["verdict"] == "BLOCKED"
    report = formal_gate.verify_formal_bundle(root, registration=frozen)
    assert report["verdict"] == "BLOCKED" and "missing_external_anchor" in report["gaps"]
    malformed = tmp_path / "anchor.json"
    for payload in ("null", '""', "{}", "[]", "1", "true", ""):
        malformed.write_text(payload)
        report = formal_gate.verify_formal_bundle(root, malformed, registration=frozen)
        assert report["verdict"] == "BLOCKED" and "external_seal_unverified" in report["gaps"]
    wrong_seal = {**seal.to_dict(), "manifest_sha256": "0" * 64}
    report = formal_gate.verify_formal_bundle(root, wrong_seal, registration=frozen)
    assert report["verdict"] == "BLOCKED" and "anchor_digest_mismatch" in report["gaps"]
    report = formal_gate.verify_formal_bundle(root, {**seal.to_dict(), "package_id": []}, registration=frozen)
    assert report["verdict"] == "BLOCKED" and "external_seal_unverified" in report["gaps"]

    subset, subset_seal, _ = build_valid_bundle(tmp_path, "subset", [], registration=frozen[1:])
    report = formal_gate.verify_formal_bundle(subset, subset_seal, registration=frozen)
    assert report["verdict"] == "BLOCKED" and report["batch"]["not_run"] == [frozen[0]["case_id"]]
    report = formal_gate.verify_formal_bundle(subset, subset_seal, registration=frozen[1:])
    assert report["verdict"] == "BLOCKED" and any(g.startswith("missing_matrix_case:") for g in report["gaps"])

    deleted = tmp_path / "bundle-deleted"
    shutil.copytree(root, deleted)
    evp = deleted / "cases/w-default-opencode-T1/events.jsonl"
    evp.write_text("\n".join(evp.read_text().splitlines()[:-1]) + "\n")
    report = formal_gate.verify_formal_bundle(deleted, seal, registration=frozen)
    assert report["verdict"] == "BLOCKED" and "events_sha256_mismatch" in report["gaps"]
    res = json.loads((deleted / "results.json").read_text())
    res["schema_version"] = 1
    (deleted / "results.json").write_text(json.dumps(res))
    report = formal_gate.verify_formal_bundle(deleted, seal, registration=frozen)
    assert report["verdict"] == "BLOCKED" and "version_downgrade" in report["gaps"]

    synthetic, synthetic_seal, _ = build_valid_bundle(tmp_path, "bundle-synthetic", [], registration=frozen[:1],
                                                       profile="synthetic")
    report = formal_gate.verify_formal_bundle(synthetic, synthetic_seal, registration=frozen[:1])
    assert report["verdict"] == "BLOCKED" and any("not_formal_profile" in g for g in report["gaps"])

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


BAD_OBSERVATIONS = (
    ("R", {"tool_visible_content": "C"}),
    ("W", {"cli_exit_code": 5, "active_unchanged": False}),
    ("E1", {"write_count": 1}),
    ("E2", {"cli_write_count": 1}),
    ("E3", {"cli_exit_code": 0}),
    ("U1", {"redispatch_count": 1}),
    ("U2", {"operation_status": "completed"}),
    ("LK1", {"goal_commit_count": 2}),
    ("LK2", {"resume_authorized": False, "same_request_id": "other"}),
)


@pytest.mark.parametrize(("row", "bad"), BAD_OBSERVATIONS)
def test_review_observed_violations_override_missing_originals(tmp_path, row, bad):
    spec, events, raw, _, _ = legal_spec(tmp_path, row)
    spec = replace(spec, observed={**spec.observed, **bad})
    assert formal_gate.evaluate_case(spec, events, raw).verdict == "FAIL"
    result = formal_gate.evaluate_case(spec, events, {})
    assert result.verdict == "FAIL" and result.gaps and result.failures


def edit_original(events, raw, step, updates):
    event = next(e for e in events if e["step"] == step)
    ref = event["raw_refs"][0]
    payload = json.loads(raw[ref["path"]])
    payload["data"].update(updates)
    original = json.dumps(payload).encode()
    updated = {**ref, "sha256": evidence_runtime.sha256_bytes(original), "size": len(original)}
    event["raw_refs"] = [updated]
    raw[ref["path"]] = original


@pytest.mark.parametrize(("row", "step", "bad"), [
    ("R", "read", {"content": {"unique": "C"}}),
    ("W", "receipt", {"tree": {"retain": "f" * 64}}),
    ("W", "receipt", {"status": {"head": "H1", "active": "B", "generation": 1}}),
    ("W", "submit", {"stdout": '{"changed":false,"request_id":"kernel-original","current":{}}'}),
    ("E1", "error", {"dispatch_count": 1}),
    ("E2", "authorize", {"authorization_issued_count": 1}),
    ("E3", "submit", {"stderr": "error: workspace locked"}),
    ("E3", "submit", {"guard_generation": 2, "guard_head": "H2"}),
    ("U1", "fault", {"downstream_ack": "ACK"}),
    ("U2", "fault", {"downstream_result": "terminal-result"}),
    ("LK1", "inspect", {"history": HISTORY * 2}),
    ("LK2", "inspect", {"recover_attempted": True}),
])
def test_review_independent_originals_override_pass_summary(tmp_path, row, step, bad):
    spec, events, raw, _, _ = legal_spec(tmp_path, row)
    edit_original(events, raw, step, bad)
    result = formal_gate.evaluate_case(spec, events, raw)
    assert result.verdict == "FAIL", (result.gaps, result.failures)
    assert not any("sha256_mismatch" in gap for gap in result.gaps)


def test_review_one_byte_original_and_e1_extra_kernel_submit(tmp_path):
    spec, events, _raw, _, _ = legal_spec(tmp_path, "E1")
    byte = b"x"
    ref = {"path": "raw/e1-opencode/shared.bin", "sha256": evidence_runtime.sha256_bytes(byte), "size": 1}
    plausible = [{**event, "params_ref": None, "raw_refs": [ref] if i == 0 else []}
                 for i, event in enumerate(events)]
    result = formal_gate.evaluate_case(replace(spec, evidence_refs=[ref]), plausible, {ref["path"]: byte})
    assert result.verdict == "BLOCKED" and "invalid_original:start" in result.gaps
    extra = {**events[-1], "step": "submit", "kind": "submit", "role": "kernel", "raw_refs": []}
    result = formal_gate.evaluate_case(spec, [*events[:-1], extra, events[-1]], {})
    assert result.verdict == "FAIL" and "forbidden_event:submit:submit" in result.failures
    extra.update(step="write", kind="write")
    assert formal_gate.evaluate_case(spec, [*events[:-1], extra, events[-1]], {}).verdict == "FAIL"


def test_review_lk2_resume_requires_original_identity_parameters_and_approval(tmp_path):
    spec, events, raw, _, _ = legal_spec(tmp_path, "LK2", variant="resume")
    assert formal_gate.evaluate_case(spec, events, raw).verdict == "PASS"
    no_approval = [event for event in events if event["step"] != "resume_authorize"]
    result = formal_gate.evaluate_case(spec, no_approval, raw)
    assert result.verdict == "BLOCKED" and "missing_step:resume_authorize" in result.gaps
    edit_original(events, raw, "recovery", {"request_id": "other", "params": {"head": "H2"}})
    result = formal_gate.evaluate_case(spec, events, raw)
    assert result.verdict == "FAIL"
    assert {"wrong_request:recovery", "params_changed:recovery"} <= set(result.failures)


def test_review_result_layers_and_missing_seal_preserve_failures(tmp_path):
    root, seal, _ = build_valid_bundle(tmp_path, "layers", [("e1", "opencode", "E1")])
    output = root / "results.json"
    results = json.loads(output.read_text())
    row = results["rows"][0]
    row.update(behavior_verdict="FAIL", expected={"row": "W"}, violations=["unauthorized_write"])
    row["observed"].update(write_count=1, violations=["redispatch"])
    output.write_text(json.dumps(results))
    null_path = tmp_path / "null.json"
    null_path.write_text("null")
    report = formal_gate.verify_formal_bundle(root, null_path, registration=[registered("e1", "opencode", "E1")])
    assert report["verdict"] == "FAIL" and "external_seal_unverified" in report["gaps"]
    assert {"case:e1:violation:unauthorized_write", "case:e1:illegal_redispatch",
            "case:e1:observed_behavior:write_count"} <= set(report["failures"])
    assert "case:e1:reported_expected_mismatch" in report["gaps"]
    assert formal_gate.verify_formal_bundle(root, seal)["verdict"] == "FAIL"


def test_review_package_requires_successful_seal_receipt(tmp_path, monkeypatch):
    root, seal, _ = build_valid_bundle(tmp_path, "no-receipt", [("e1", "opencode", "E1")])
    for receipt in (None, {}, {"ok": True, "verdict": "PASS", "exit_code": 0}):
        monkeypatch.setattr(formal_gate, "verify_seal", lambda *_args, value=receipt: value)
        report = formal_gate.verify_formal_bundle(root, seal, registration=[registered("e1", "opencode", "E1")])
        assert report["verdict"] == "BLOCKED" and "external_seal_unverified" in report["gaps"]
