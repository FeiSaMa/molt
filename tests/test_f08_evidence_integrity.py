"""Offline synthetic fixtures for F08 integrity states; no runtime or external access."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from f08_integrity_reference import (
    REQUIRED,
    canonical_manifest,
    check_arm_ack,
    check_final_seal_digest,
    check_pre_removal,
    check_writer_order,
    closure,
    compare_scope_identity,
    cp5,
    interrupt_publication,
    outcome,
    package_digest,
    parse_seal_frame,
    partial_tail,
    publication_state,
    receipt_mismatch,
    seal_digest,
    seal_frame,
)


def test_fixture_1_cp5_fail_closed():
    assert cp5({"populated": 1}) == "CP-5-UNCONFIRMED-source-separation"
    assert cp5({"populated": 0, "procs": "pid", "threads": "", "scope_present": False}, True) == "CP-5-cgroup-not-empty"
    assert cp5({"populated": 0, "procs": "", "threads": "", "scope_present": True}, True) == "CP-5-scope-still-present"
    assert cp5({"missing": True}, True) == "CP-5-UNCONFIRMED-sample"
    assert cp5({"populated": 0, "procs": "", "threads": "", "scope_present": False}, True) == "CP-5-confirmed"


def test_fixture_2_seal_rewrite_and_frame_tuple_mutation():
    seal = {"chain_head": "h", "line_count": 2, "spec_hash": "s", "disposition": "ok", "run_id": "r"}
    seal["digest"] = seal_digest(seal)
    rewritten = {**seal, "disposition": "changed"}
    assert check_final_seal_digest(seal["digest"], rewritten) == "CP-3-seal-digest-mismatch"
    for frame in (seal_frame("f" * 64, 2, "r"), seal_frame(seal["digest"], 3, "r"), seal_frame(seal["digest"], 2, "x")):
        assert parse_seal_frame(frame, seal) == "seal-frame-tuple-binding-mismatch"
    assert parse_seal_frame(seal_frame(seal["digest"], 2, "r"), seal) == (seal["digest"], 2, "r")


def test_fixture_3_mutated_arm_ack_bytes_fail_commitment():
    committed = hashlib.sha256(b'{"arm":true}\n').hexdigest()
    assert check_arm_ack(b'{"arm": true}\n', committed) == "arm-ack-byte-commitment-mismatch"
    assert check_arm_ack(b'{"arm":true}\n', committed) == "commitment-match"


def test_fixture_4_each_received_seal_tuple_value_is_bound():
    seal = {"chain_head": "h", "line_count": 2, "spec_hash": "s", "disposition": "ok", "run_id": "r"}
    seal["digest"] = seal_digest(seal)
    frames = (seal_frame("a" * 64, 2, "r"), seal_frame(seal["digest"], 9, "r"), seal_frame(seal["digest"], 2, "x"))
    assert [parse_seal_frame(f, seal) for f in frames] == ["seal-frame-tuple-binding-mismatch"] * 3


def test_fixture_5_scope_identity_is_compared():
    assert compare_scope_identity("leaf-2", "leaf-1") == "scope-identity-mismatch"
    assert compare_scope_identity("leaf-1", "leaf-1") == "scope-identity-match"


def test_fixture_6_pre_removal_commitment_and_presence():
    observed = b"populated=0\n"
    digest = hashlib.sha256(observed).hexdigest()
    assert check_pre_removal(b"populated=1\n", digest) == "pre-removal-observation-commitment-mismatch"
    assert check_pre_removal(None, digest) == "pre-removal-observation-missing"
    assert check_pre_removal(observed, digest) == "commitment-match"


def test_fixture_7_same_inputs_two_roots_same_canonical_bytes(tmp_path):
    roots = [tmp_path / "left", tmp_path / "right"]
    outputs = [canonical_manifest({"source": "path:input", "entries": ["z", "a"], "argv": ["--x", "v"]}, root, {str((root / "input").resolve()): "${ROOT}/input"}) for root in roots]
    assert outputs[0] == outputs[1]


def test_fixture_8_distinct_paths_colliding_placeholder_rejected(tmp_path):
    mapping = {str((tmp_path / p).resolve()): "${X}" for p in ("a", "b")}
    with pytest.raises(ValueError, match="placeholder-collision"):
        canonical_manifest({"paths": ["path:a", "path:b"]}, tmp_path, mapping)


def test_fixture_9_secret_input_is_fail_closed(tmp_path):
    with pytest.raises(ValueError, match="secret-input-rejected"):
        canonical_manifest({"required": "CANARY:secret"}, tmp_path)


def test_unmapped_absolute_path_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="unmapped-absolute-path"):
        canonical_manifest({"path": str((tmp_path / "secret").resolve())}, tmp_path)


def test_fixture_10_unknown_environment_is_ineligible(tmp_path):
    with pytest.raises(ValueError, match="ineligible-unknown-env"):
        canonical_manifest({"environment": {"kind": "unknown-env", "name": "ODD"}}, tmp_path)


def test_fixture_11_closure_detects_missing_duplicate_and_mutation():
    members = {name: name.encode() for name in REQUIRED}
    manifest = {"members": [{"path": name, "sha256": hashlib.sha256(members[name]).hexdigest()} for name in REQUIRED]}
    assert closure({k: v for k, v in members.items() if k != REQUIRED[0]}, manifest) == "evidence-package-member-missing"
    assert closure(members, {"members": manifest["members"] + [manifest["members"][0]]}) == "evidence-manifest-duplicate-path"
    assert closure({**members, "main.jsonl": b"mutated"}, manifest) == "evidence-manifest-mismatch"


def test_fixture_12_writer_sequence_and_partial_tail_classification():
    expected = ["observer", "watchdog", "harness"]
    assert check_writer_order([{"writer": x} for x in expected], expected) == "writer-order-match"
    assert check_writer_order([{"writer": x} for x in reversed(expected)], expected) == "writer-order-mismatch"
    record = {"payload": "synthetic", "digest": hashlib.sha256(b"synthetic").hexdigest()}
    complete = json.dumps(record, separators=(",", ":")).encode() + b"\n"
    assert partial_tail(complete) == "complete"
    assert partial_tail(complete[:-1]) == "incomplete"
    bad = {**record, "digest": "0" * 64}
    assert partial_tail(json.dumps(bad).encode() + b"\n") == "integrity-failure"
    assert partial_tail(b"garbage\n") == "bytes-only"


def test_fixture_13_distinct_termination_and_publication_boundaries_no_backfill():
    surviving = {"main.jsonl": b"original", "witness.jsonl": b"witness"}
    before = dict(surviving)
    boundaries = (
        (False, True, True, "missing-final"),
        (True, False, True, "missing-seal"),
        (True, True, False, "no-receipt"),
    )
    for final_ok, seal_ok, receipt_ok, expected in boundaries:
        state, after = interrupt_publication(surviving, final_ok, seal_ok, receipt_ok)
        assert state == expected
        assert after == before  # No backfill changes surviving evidence.
    assert publication_state(True, True, True) == "publication-complete"
    assert outcome(False, True, 1) == "incomplete-observation"


def test_fixture_receipt_detects_member_mutation_but_coordinated_rewrite_is_undecidable():
    original = {"member": b"original"}
    receipt = json.dumps({"package_digest": package_digest(original)}, sort_keys=True).encode()
    pinned = hashlib.sha256(receipt).hexdigest()
    expected = package_digest(original)
    mutated = {"member": b"tampered"}
    assert receipt_mismatch(expected, receipt, pinned, package_digest(mutated)) == "receipt-package-mismatch"
    coordinated = {"member": b"coordinately rewritten"}
    rewritten_receipt = json.dumps({"package_digest": package_digest(coordinated)}, sort_keys=True).encode()
    # Without an independently trusted new pin, both rewritten artifacts are undecidable.
    assert receipt_mismatch(package_digest(coordinated), rewritten_receipt, None, package_digest(coordinated)) == "coordinated-rewrite-undecidable"


def test_receipt_pin_digest_mismatch_is_detected_and_falsifiable(tmp_path):
    """Pin comparison alone detects changed receipt bytes; isolated mutant goes red."""
    import f08_integrity_reference

    package = "unchanged-package-digest"
    original_receipt = b"original-receipt"
    tampered_receipt = b"tampered-receipt"
    pinned = hashlib.sha256(original_receipt).hexdigest()
    assert receipt_mismatch(package, tampered_receipt, pinned, package) == "receipt-package-mismatch"

    source = Path(f08_integrity_reference.__file__).read_text()
    comparison = "if hashlib.sha256(receipt).hexdigest() != pinned_digest or actual_digest != expected_digest:"
    assert comparison in source
    disabled = source.replace(comparison, "if actual_digest != expected_digest:", 1)
    (tmp_path / "f08_integrity_reference.py").write_text(disabled)
    (tmp_path / "mutant_check.py").write_text(
        "from f08_integrity_reference import receipt_mismatch\n"
        "assert receipt_mismatch('unchanged-package-digest', b'tampered-receipt', "
        f"'{pinned}', 'unchanged-package-digest') == 'receipt-package-mismatch'\n"
    )
    result = subprocess.run(
        [sys.executable, "mutant_check.py"],
        cwd=tmp_path,
        env={"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "AssertionError" in result.stderr


def test_disabling_check_breaks_fixture(tmp_path):
    """A real mutated comparator is executed and its fixture assertion goes red."""
    import f08_integrity_reference

    source = Path(f08_integrity_reference.__file__).read_text()
    original = 'return "scope-identity-mismatch" if declared != committed else "scope-identity-match"'
    assert original in source
    mutated = source.replace(original, 'return "scope-identity-match"', 1)
    (tmp_path / "f08_integrity_reference.py").write_text(mutated)
    (tmp_path / "mutant_check.py").write_text(
        "from f08_integrity_reference import compare_scope_identity\n"
        "assert compare_scope_identity('mutated', 'committed') == 'scope-identity-mismatch'\n"
    )
    result = subprocess.run(
        [sys.executable, "mutant_check.py"],
        cwd=tmp_path,
        env={"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "AssertionError" in result.stderr
