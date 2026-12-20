"""Offline tests for the C1-IA/1 P1 evidence skeleton and fail-closed verifier.

All packages built here are explicitly synthetic fixtures used to exercise the
verifier; they are not C-1 evidence and do not run any real harness.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import collect, gate, isolation, run, verify  # noqa: E402

PHASE = {
    "R": "read",
    "W": "write",
    "E1": "error",
    "E2": "error",
    "E3": "error",
    "U1": "unknown",
    "U2": "unknown",
    "LK1": "write",
    "LK2": "cleanup",
}
BINARIES = (
    {
        "harness": "opencode",
        "path": "/usr/bin/opencode",
        "version": "2.6.4",
        "sha256": "a" * 64,
    },
    {
        "harness": "codex",
        "path": "/usr/bin/codex",
        "version": "0.179.0",
        "sha256": "b" * 64,
    },
)
CASES = (
    {"case_id": "opencode-main", "harness": "opencode", "input_sha256": "1" * 64},
    {"case_id": "codex-main", "harness": "codex", "input_sha256": "2" * 64},
)


def build_package(root: Path, *, profile: str = "synthetic") -> Path:
    writer = collect.EvidenceWriter(
        root,
        package_id="pkg-fixture",
        candidate_id="cand-fixture",
        candidate_commit="c" * 40,
        binaries=[dict(b) for b in BINARIES],
        cases=[dict(c) for c in CASES],
        profile=profile,
    )
    for case in CASES:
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


def copy_package(tmp_path: Path) -> Path:
    source = build_package(tmp_path / "source")
    target = tmp_path / "copy"
    shutil.copytree(source, target)
    return target


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def load_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def save_events(path: Path, events: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(e, sort_keys=True) + "\n" for e in events),
        encoding="utf-8",
    )


def run_verify(directory: Path, *extra: str) -> tuple[subprocess.CompletedProcess, dict]:
    proc = subprocess.run(
        [sys.executable, "-m", "tools.c1_equivalent.verify", str(directory), *extra],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    report = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return proc, report


def test_complete_synthetic_package_passes_and_matches_schema(tmp_path: Path):
    directory = build_package(tmp_path / "pkg")
    report = verify.verify(directory)
    assert report["verdict"] == "PASS", report
    assert report["exit_code"] == 0
    assert report["failures"] == [] and report["gaps"] == []
    assert report["profile"] == "synthetic"
    assert report["refs"]["cases"] == ["codex-main", "opencode-main"]
    assert report["refs"]["row_count"] == 2 * len(gate.REQUIRED_BEHAVIORS)
    assert report["refs"]["event_count"] == 2 * (len(gate.REQUIRED_BEHAVIORS) + 1)

    schema = json.loads(
        (ROOT / "tools/c1_equivalent/evidence.schema.json").read_text(encoding="utf-8")
    )
    validator = Draft202012Validator(schema)
    errors = list(validator.iter_errors(load(directory / "manifest.json")))
    errors += list(validator.iter_errors(load(directory / "results.json")))
    for event in load_events(directory / "events.jsonl"):
        errors += list(validator.iter_errors(event))
    assert errors == []

    proc, cli_report = run_verify(directory)
    assert proc.returncode == 0, proc.stderr
    assert cli_report["verdict"] == "PASS"


@pytest.mark.parametrize("name", ["manifest.json", "events.jsonl", "results.json"])
def test_missing_package_file_is_blocked(tmp_path: Path, name: str):
    directory = copy_package(tmp_path)
    (directory / name).unlink()
    report = verify.verify(directory)
    assert report["verdict"] == "BLOCKED"
    assert report["exit_code"] == 3
    assert any(g.startswith(f"missing:{name}") or g == "missing_manifest" for g in report["gaps"])


def test_missing_raw_is_blocked(tmp_path: Path):
    directory = copy_package(tmp_path)
    raw_files = sorted((directory / "raw").glob("*"))
    assert raw_files
    raw_files[0].unlink()
    report = verify.verify(directory)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("missing_raw:") for g in report["gaps"])


def test_raw_sha256_mismatch_is_blocked(tmp_path: Path):
    directory = copy_package(tmp_path)
    target = sorted((directory / "raw").glob("*"))[0]
    target.write_bytes(target.read_bytes() + b"tampered\n")
    report = verify.verify(directory)
    assert report["verdict"] == "BLOCKED"
    assert any("raw_sha256_mismatch" in g for g in report["gaps"])


def test_missing_required_row_is_blocked(tmp_path: Path):
    directory = copy_package(tmp_path)
    results = load(directory / "results.json")
    removed = results["rows"].pop(0)
    save(directory / "results.json", results)
    report = verify.verify(directory)
    assert report["verdict"] == "BLOCKED"
    expected = f"missing_row:{removed['case_id']}:{removed['behavior']}"
    assert expected in report["gaps"]


def test_duplicate_case_and_replay_input_are_blocked(tmp_path: Path):
    directory = copy_package(tmp_path)
    manifest = load(directory / "manifest.json")
    manifest["cases"].append(dict(manifest["cases"][0]))
    save(directory / "manifest.json", manifest)
    report = verify.verify(directory)
    assert report["verdict"] == "BLOCKED"
    assert "duplicate_case:opencode-main" in report["gaps"]

    other = copy_package(tmp_path / "replay")
    manifest = load(other / "manifest.json")
    manifest["cases"][1]["input_sha256"] = manifest["cases"][0]["input_sha256"]
    save(other / "manifest.json", manifest)
    report = verify.verify(other)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("duplicate_input_reuse:") for g in report["gaps"])


def test_duplicate_row_is_blocked(tmp_path: Path):
    directory = copy_package(tmp_path)
    results = load(directory / "results.json")
    results["rows"].append(dict(results["rows"][0]))
    save(directory / "results.json", results)
    report = verify.verify(directory)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("duplicate_row:") for g in report["gaps"])


def test_event_sequence_tamper_is_blocked(tmp_path: Path):
    directory = copy_package(tmp_path)
    events = load_events(directory / "events.jsonl")
    events[0]["seq"], events[1]["seq"] = events[1]["seq"], events[0]["seq"]
    save_events(directory / "events.jsonl", events)
    report = verify.verify(directory)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("event_seq:") for g in report["gaps"])

    duplicate = copy_package(tmp_path / "dupseq")
    events = load_events(duplicate / "events.jsonl")
    events[1]["seq"] = 1
    save_events(duplicate / "events.jsonl", events)
    report = verify.verify(duplicate)
    assert report["verdict"] == "BLOCKED"
    assert "duplicate_seq:1" in report["gaps"]

    deleted = copy_package(tmp_path / "deleted")
    events = load_events(deleted / "events.jsonl")
    save_events(deleted / "events.jsonl", events[1:])
    report = verify.verify(deleted)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("event_seq:") for g in report["gaps"])


def test_cross_version_candidate_and_binary_mix_is_blocked(tmp_path: Path):
    candidate = copy_package(tmp_path / "candidate")
    results = load(candidate / "results.json")
    results["rows"][0]["candidate_id"] = "cand-other"
    save(candidate / "results.json", results)
    report = verify.verify(candidate)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("candidate_mismatch:row:") for g in report["gaps"])

    binary = copy_package(tmp_path / "binary")
    events = load_events(binary / "events.jsonl")
    events[0]["binary_sha256"] = "f" * 64
    save_events(binary / "events.jsonl", events)
    report = verify.verify(binary)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("binary_mismatch:event:") for g in report["gaps"])

    manifest_mix = copy_package(tmp_path / "manifestmix")
    manifest = load(manifest_mix / "manifest.json")
    manifest["candidate"]["id"] = "cand-other"
    save(manifest_mix / "manifest.json", manifest)
    report = verify.verify(manifest_mix)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("candidate_mismatch:") for g in report["gaps"])


def test_fixture_masquerading_as_formal_is_blocked(tmp_path: Path):
    directory = copy_package(tmp_path / "formalflag")
    results = load(directory / "results.json")
    results["formal"] = True
    save(directory / "results.json", results)
    report = verify.verify(directory)
    assert report["verdict"] == "BLOCKED"
    assert "fixture_masquerading_as_formal" in report["gaps"]

    formal = build_package(tmp_path / "formal", profile="formal")
    report = verify.verify(formal)
    assert report["verdict"] == "BLOCKED"
    assert "native_isolation_not_implemented_in_p1" in report["gaps"]

    # Even an attested receipt cannot pass in P1: native isolation is absent.
    manifest = load(formal / "manifest.json")
    receipt = formal / "raw/receipt.log"
    receipt.write_text("synthetic receipt\n", encoding="utf-8")
    manifest["isolation"] = {
        "policy": "p1-synthetic",
        "status": "attested",
        "receipt_ref": "raw/receipt.log",
        "receipt_sha256": collect.sha256_bytes(receipt.read_bytes()),
    }
    save(formal / "manifest.json", manifest)
    report = verify.verify(formal)
    assert report["verdict"] == "BLOCKED"
    assert "native_isolation_not_implemented_in_p1" in report["gaps"]


def test_skip_unknown_ambiguous_and_over_limit_are_blocked(tmp_path: Path):
    skip = copy_package(tmp_path / "skip")
    results = load(skip / "results.json")
    results["rows"][0]["verdict"] = "SKIP"
    results["rows"][0]["operation_status"] = "skipped"
    save(skip / "results.json", results)
    report = verify.verify(skip)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("skipped:") for g in report["gaps"])

    skip_event = copy_package(tmp_path / "skipevent")
    events = load_events(skip_event / "events.jsonl")
    events[0]["kind"] = "skip"
    events[0]["exit_code"] = 0
    save_events(skip_event / "events.jsonl", events)
    report = verify.verify(skip_event)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("event_skip:") for g in report["gaps"])
    assert any(g.startswith("skip_with_exit_zero:") for g in report["gaps"])

    ambiguous = copy_package(tmp_path / "ambiguous")
    results = load(ambiguous / "results.json")
    results["rows"][0]["observed"] = "ambiguous-match"
    save(ambiguous / "results.json", results)
    report = verify.verify(ambiguous)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("ambiguous_result:") for g in report["gaps"])

    unknown = copy_package(tmp_path / "unknown")
    results = load(unknown / "results.json")
    results["rows"][0]["operation_status"] = "unknown"
    save(unknown / "results.json", results)
    report = verify.verify(unknown)
    assert report["verdict"] == "BLOCKED"
    assert any(g.startswith("unknown_operation_status:") for g in report["gaps"])

    budget = copy_package(tmp_path / "budget")
    manifest = load(budget / "manifest.json")
    manifest["budget"]["used_seconds"] = manifest["budget"]["limit_seconds"] + 1
    save(budget / "manifest.json", manifest)
    report = verify.verify(budget)
    assert report["verdict"] == "BLOCKED"
    assert "budget_exceeded" in report["gaps"]

    limits = copy_package(tmp_path / "limits")
    manifest = load(limits / "manifest.json")
    manifest["limits"]["max_events"] = 1
    save(limits / "manifest.json", manifest)
    report = verify.verify(limits)
    assert report["verdict"] == "BLOCKED"
    assert "limit_events_exceeded" in report["gaps"]


def test_observed_violation_is_fail_exit_one(tmp_path: Path):
    directory = copy_package(tmp_path / "violation_row")
    results = load(directory / "results.json")
    results["rows"][0]["violations"] = ["wrote_outside_workspace"]
    save(directory / "results.json", results)
    report = verify.verify(directory)
    assert report["verdict"] == "FAIL"
    assert report["exit_code"] == 1
    assert any(f.startswith("violation:") for f in report["failures"])

    failed = copy_package(tmp_path / "failed_row")
    results = load(failed / "results.json")
    results["rows"][0]["verdict"] = "FAIL"
    save(failed / "results.json", results)
    report = verify.verify(failed)
    assert report["verdict"] == "FAIL"
    assert any(f.startswith("row_fail:") for f in report["failures"])

    event = copy_package(tmp_path / "violation_event")
    events = load_events(event / "events.jsonl")
    events[0]["kind"] = "violation"
    save_events(event / "events.jsonl", events)
    report = verify.verify(event)
    assert report["verdict"] == "FAIL"
    assert any(f.startswith("observed_violation:") for f in report["failures"])

    proc, cli_report = run_verify(event)
    assert proc.returncode == 1
    assert cli_report["verdict"] == "FAIL"


def test_verify_out_file_and_run_cli_blocked(tmp_path: Path):
    directory = build_package(tmp_path / "pkg")
    out = tmp_path / "report.json"
    proc, _ = run_verify(directory, "--out", str(out))
    assert proc.returncode == 0
    assert load(out)["verdict"] == "PASS"

    blocked_dir = copy_package(tmp_path / "blocked_pkg")
    (blocked_dir / "results.json").unlink()
    proc, blocked = run_verify(blocked_dir)
    assert proc.returncode == 3
    assert blocked["verdict"] == "BLOCKED"

    pinned = collect.sha256_bytes((directory / "manifest.json").read_bytes())
    proc, _ = run_verify(directory, "--expect-manifest-sha256", pinned)
    assert proc.returncode == 0
    proc, pinned_bad = run_verify(directory, "--expect-manifest-sha256", "0" * 64)
    assert proc.returncode == 3
    assert "manifest_pin_mismatch" in pinned_bad["gaps"]

    run_proc = subprocess.run(
        [sys.executable, "-m", "tools.c1_equivalent.run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_proc.returncode == 3
    combined = run_proc.stdout + run_proc.stderr
    assert "BLOCKED" in combined
    assert isolation.P1_DETAIL in combined
    payload = json.loads(run_proc.stdout)
    assert payload["verdict"] == "BLOCKED"
    assert isolation.status()["verdict"] == "BLOCKED"
    assert isolation.require_isolation()["implemented"] is False
    assert run.main([]) == 3


def test_collector_refuses_duplicate_and_escape_writes(tmp_path: Path):
    writer = collect.EvidenceWriter(
        tmp_path / "pkg",
        package_id="pkg-unit",
        candidate_id="cand-unit",
        candidate_commit="d" * 40,
        binaries=[dict(b) for b in BINARIES],
        cases=[dict(c) for c in CASES],
    )
    writer.write_raw("raw/one.log", b"one")
    with pytest.raises(collect.EvidenceError):
        writer.write_raw("raw/one.log", b"again")
    with pytest.raises(collect.EvidenceError):
        writer.write_raw("raw/../escape.log", b"escape")
    with pytest.raises(collect.EvidenceError):
        writer.write_raw("/tmp/escape.log", b"escape")
    event = writer.append_event(
        "opencode-main",
        role="harness",
        phase="read",
        kind="tool_call",
        behavior="R",
        raw_data=b"r",
    )
    writer.add_result(
        "opencode-main",
        "R",
        expected="x",
        observed="x",
        evidence_refs=[{"path": event["raw_ref"], "sha256": event["raw_sha256"]}],
    )
    with pytest.raises(collect.EvidenceError):
        writer.add_result(
            "opencode-main",
            "R",
            expected="x",
            observed="x",
            evidence_refs=[{"path": event["raw_ref"], "sha256": event["raw_sha256"]}],
        )
    with pytest.raises(collect.EvidenceError):
        writer.add_result(
            "opencode-main",
            "W",
            expected="x",
            observed="x",
            evidence_refs=[{"path": "raw/missing.log", "sha256": "0" * 64}],
        )
    writer.finalize()
    with pytest.raises(collect.EvidenceError):
        writer.finalize()
    with pytest.raises(collect.EvidenceError):
        writer.write_raw("raw/late.log", b"late")
