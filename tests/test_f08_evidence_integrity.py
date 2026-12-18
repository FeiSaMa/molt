"""Offline synthetic fixtures for F08 integrity states; no runtime or external access."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
from f08_integrity_reference import (
    CP5_REQUIRED_FIELDS,
    ENVIRONMENT_ALLOWLIST,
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


def _seal(**overrides):
    seal = {
        "chain_head": "h",
        "line_count": 2,
        "spec_hash": "s",
        "disposition": "ok",
        "run_id": "r",
    }
    seal.update(overrides)
    seal["digest"] = seal_digest(seal)
    return seal


def _cp5_sample(**overrides):
    sample = {
        "identity_match": True,
        "populated": 0,
        "procs": "",
        "threads": "",
        "scope_present": False,
        "late_read": False,
    }
    sample.update(overrides)
    return sample


def _package():
    members = {name: f"bytes:{name}".encode() for name in REQUIRED}
    manifest = {
        "members": [
            {"path": name, "sha256": hashlib.sha256(members[name]).hexdigest()}
            for name in REQUIRED
        ]
    }
    return members, manifest


def test_fixture_1_cp5_fail_closed():
    assert cp5({"populated": 1}, False) == "CP-5-UNCONFIRMED-source-separation"
    assert cp5(_cp5_sample(), True) == "CP-5-confirmed"
    assert cp5(_cp5_sample(identity_match=False), True) == "CP-5-UNCONFIRMED-identity"
    assert cp5(_cp5_sample(identity_match=None), True) == "CP-5-UNCONFIRMED-sample"
    assert cp5(_cp5_sample(populated=1), True) == "CP-5-populated-nonzero"
    assert cp5(_cp5_sample(procs="pid"), True) == "CP-5-cgroup-not-empty"
    assert cp5(_cp5_sample(threads="tid"), True) == "CP-5-cgroup-not-empty"
    assert cp5(_cp5_sample(scope_present=True), True) == "CP-5-scope-still-present"
    assert cp5(_cp5_sample(late_read=True), True) == "CP-5-UNCONFIRMED-late-read"
    assert cp5({"missing": True}, True) == "CP-5-UNCONFIRMED-sample"
    assert cp5(None, True) == "CP-5-UNCONFIRMED-sample"
    for field in CP5_REQUIRED_FIELDS:
        missing = _cp5_sample()
        del missing[field]
        assert cp5(missing, True) == "CP-5-UNCONFIRMED-sample"
    type_errors = (
        {**_cp5_sample(), "identity_match": 1},
        {**_cp5_sample(), "populated": False},
        {**_cp5_sample(), "populated": "0"},
        {**_cp5_sample(), "procs": []},
        {**_cp5_sample(), "threads": None},
        {**_cp5_sample(), "scope_present": 0},
        {**_cp5_sample(), "late_read": "false"},
    )
    for bad in type_errors:
        assert cp5(bad, True) == "CP-5-UNCONFIRMED-sample"


def test_fixture_2_seal_rewrite_and_frame_tuple_mutation():
    seal = _seal()
    rewritten = {**seal, "disposition": "changed"}
    assert check_final_seal_digest(seal["digest"], rewritten) == "CP-3-seal-digest-mismatch"
    recomputed = {**rewritten}
    recomputed["digest"] = seal_digest(recomputed)
    assert recomputed["digest"] != seal["digest"]
    assert check_final_seal_digest(seal["digest"], recomputed) == "CP-3-seal-digest-mismatch"
    corrupted = {**seal, "digest": "0" * 64}
    assert check_final_seal_digest(seal["digest"], corrupted) == "CP-3-seal-digest-mismatch"
    assert check_final_seal_digest("0" * 64, seal) == "CP-3-seal-digest-mismatch"
    assert check_final_seal_digest(seal["digest"], seal) == "CP-3-seal-digest-match"
    for frame in (
        seal_frame("f" * 64, 2, "r"),
        seal_frame(seal["digest"], 3, "r"),
        seal_frame(seal["digest"], 2, "x"),
    ):
        assert parse_seal_frame(frame, seal) == "seal-frame-tuple-binding-mismatch"
    assert parse_seal_frame(seal_frame(seal["digest"], 2, "r"), seal) == (seal["digest"], 2, "r")


def test_fixture_2b_seal_frame_rejects_missing_lf_leading_zero_and_trailing_garbage():
    seal = _seal(line_count=23, run_id="r")
    frame = seal_frame(seal["digest"], 23, "r")
    assert parse_seal_frame(frame, seal) == (seal["digest"], 23, "r")
    assert parse_seal_frame(frame[:-1], seal) == "seal-frame-format-invalid"
    assert parse_seal_frame(frame + b"\n", seal) == "seal-frame-format-invalid"
    assert parse_seal_frame(seal["digest"].encode() + b"023r\n", seal) == "seal-frame-format-invalid"
    assert parse_seal_frame(seal["digest"].encode() + b"23r!\n", seal) == "seal-frame-format-invalid"
    assert parse_seal_frame(seal["digest"].encode() + b"23r\r\n", seal) == "seal-frame-format-invalid"
    assert parse_seal_frame(seal["digest"].encode() + b"23r", seal) == "seal-frame-format-invalid"
    assert parse_seal_frame(seal["digest"].upper().encode() + b"23r\n", seal) == "seal-frame-format-invalid"
    assert parse_seal_frame(b"\xff" + frame, seal) == "seal-frame-format-invalid"


def test_fixture_2c_seal_frame_rejects_ambiguous_split():
    seal_23_r = _seal(line_count=23, run_id="r")
    digest = seal_23_r["digest"]
    ambiguous = digest.encode() + b"23r\n"
    assert parse_seal_frame(ambiguous, seal_23_r) == (digest, 23, "r")
    # Old ambiguous reading (2, "3r") is rejected because run_id must start with a letter.
    assert parse_seal_frame(ambiguous, {**seal_23_r, "line_count": 2, "run_id": "3r"}) == "seal-frame-format-invalid"
    # Old collision shape (count 2, run_id "34") vs count 23, run_id "4" is not accepted.
    old_collision = digest.encode() + b"234\n"
    assert parse_seal_frame(old_collision, {**seal_23_r, "line_count": 2, "run_id": "34"}) == "seal-frame-format-invalid"
    assert parse_seal_frame(old_collision, {**seal_23_r, "line_count": 23, "run_id": "4"}) == "seal-frame-format-invalid"
    with pytest.raises(ValueError, match="seal-frame-format-invalid"):
        seal_frame(digest, 2, "34")
    with pytest.raises(ValueError, match="seal-frame-format-invalid"):
        seal_frame(digest, 1, "2a")


def test_fixture_3_mutated_arm_ack_bytes_fail_commitment():
    committed = hashlib.sha256(b'{"arm":true}\n').hexdigest()
    assert check_arm_ack(b'{"arm": true}\n', committed) == "arm-ack-byte-commitment-mismatch"
    assert check_arm_ack(b'{"arm":true}\n', committed) == "commitment-match"


def test_fixture_4_each_received_seal_tuple_value_is_bound():
    seal = _seal()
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
    a = str((tmp_path / "a").resolve())
    b = str((tmp_path / "b").resolve())
    mapping = {a: "${X}", b: "${X}"}
    with pytest.raises(ValueError, match="placeholder-collision"):
        canonical_manifest({"paths": ["path:a", "path:b"]}, tmp_path, mapping)
    # The whole mapping is validated before normalization, even if only one path is used.
    with pytest.raises(ValueError, match="placeholder-collision"):
        canonical_manifest({"path": "path:a"}, tmp_path, mapping)


def test_placeholder_mapping_paths_are_validated_before_normalization(tmp_path):
    with pytest.raises(ValueError, match="placeholder-path-not-absolute"):
        canonical_manifest({"path": "x"}, tmp_path, {"relative/path": "${X}"})
    with pytest.raises(ValueError, match="placeholder-path-not-normalized"):
        canonical_manifest({"path": "x"}, tmp_path, {str(tmp_path / "a") + "/": "${X}"})
    with pytest.raises(ValueError, match="placeholder-mapping-invalid"):
        canonical_manifest({"path": "x"}, tmp_path, {str(tmp_path.resolve()): "../escape"})
    with pytest.raises(ValueError, match="placeholder-mapping-invalid"):
        canonical_manifest({"path": "x"}, tmp_path, {str(tmp_path.resolve()): "/absolute"})


def test_fixture_9_secret_input_is_fail_closed(tmp_path):
    with pytest.raises(ValueError, match="secret-input-rejected"):
        canonical_manifest({"required": "CANARY:secret"}, tmp_path)


def test_unmapped_absolute_path_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="unmapped-absolute-path"):
        canonical_manifest({"path": str((tmp_path / "secret").resolve())}, tmp_path)


def test_fixture_10_unknown_environment_field_is_ineligible(tmp_path):
    assert "name" not in ENVIRONMENT_ALLOWLIST
    for bad in (
        {"name": "ODD"},
        {"os": "linux", "untracked": "1"},
        {"os": "windows"},
        {"os": 1},
    ):
        with pytest.raises(ValueError, match="ineligible-unknown-env"):
            canonical_manifest({"environment": bad}, tmp_path)
    with pytest.raises(ValueError, match="ineligible-unknown-env"):
        canonical_manifest({"environment": "linux"}, tmp_path)
    allowed = canonical_manifest(
        {"environment": {"os": "linux", "arch": "x86_64", "timezone": "UTC"}}, tmp_path
    )
    assert allowed.endswith(b"\n")
    assert json.loads(allowed) == {
        "environment": {"arch": "x86_64", "os": "linux", "timezone": "UTC"}
    }


def test_fixture_11_closure_exact_members_duplicates_and_mutation():
    members, manifest = _package()
    assert closure(members, manifest) == "complete"
    assert closure({k: v for k, v in members.items() if k != REQUIRED[0]}, manifest) == "evidence-package-member-missing"
    assert closure(members, {"members": manifest["members"] + [manifest["members"][0]]}) == "evidence-manifest-duplicate-path"
    assert closure({**members, "main.jsonl": b"mutated"}, manifest) == "evidence-manifest-mismatch"
    assert closure({**members, "extra.txt": b"extra"}, manifest) == "evidence-package-member-unlisted"
    assert closure(members, {"members": "not-a-list"}) == "evidence-manifest-malformed"
    assert closure(members, {"members": [{"path": "main.jsonl"}]}) == "evidence-manifest-malformed"
    missing_decl = {"members": [item for item in manifest["members"] if item["path"] != "witness.jsonl"]}
    assert closure(members, missing_decl) == "evidence-manifest-mismatch"
    # Explicitly listed extra metadata is accepted when present and digest-matching.
    extra = b"meta"
    listed_extra = {
        "members": manifest["members"] + [{"path": "extra.txt", "sha256": hashlib.sha256(extra).hexdigest()}]
    }
    assert closure({**members, "extra.txt": extra}, listed_extra) == "complete"
    d5_input = "reconstruction/procedure.txt"
    assert closure(members, manifest, d5_inputs=(d5_input,)) == "evidence-package-member-missing"
    d5_members = {**members, d5_input: b"procedure"}
    d5_manifest = {
        "members": manifest["members"] + [{"path": d5_input, "sha256": hashlib.sha256(b"procedure").hexdigest()}]
    }
    assert closure(d5_members, d5_manifest, d5_inputs=(d5_input,)) == "complete"


def test_fixture_11b_manifest_self_exclusion_requires_bound_receipt():
    members, _ = _package()
    others = [name for name in REQUIRED if name != "evidence.manifest.json"]
    manifest = {
        "members": [
            {"path": name, "sha256": hashlib.sha256(members[name]).hexdigest()}
            for name in others
        ]
    }
    manifest_bytes = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
    assert closure(members, manifest) == "manifest-self-exclusion-unbound"
    receipt = (
        json.dumps(
            {"manifest_digest": hashlib.sha256(manifest_bytes).hexdigest()},
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()
    pinned = hashlib.sha256(receipt).hexdigest()
    assert closure(
        members,
        manifest,
        manifest_bytes=manifest_bytes,
        receipt=receipt,
        pinned_receipt_digest=pinned,
    ) == "complete"
    assert closure(
        members,
        manifest,
        manifest_bytes=manifest_bytes,
        receipt=receipt,
        pinned_receipt_digest="0" * 64,
    ) == "receipt-package-mismatch"
    assert closure(
        members,
        manifest,
        manifest_bytes=manifest_bytes + b" ",
        receipt=receipt,
        pinned_receipt_digest=pinned,
    ) == "receipt-package-mismatch"
    wrong_receipt = (
        json.dumps(
            {"manifest_digest": "0" * 64},
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()
    assert closure(
        members,
        manifest,
        manifest_bytes=manifest_bytes,
        receipt=wrong_receipt,
        pinned_receipt_digest=hashlib.sha256(wrong_receipt).hexdigest(),
    ) == "receipt-package-mismatch"
    assert closure(
        members,
        manifest,
        manifest_bytes=None,
        receipt=receipt,
        pinned_receipt_digest=pinned,
    ) == "manifest-self-exclusion-unbound"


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
    assert outcome(True, True, 0) == "fail"
    assert outcome(True, False, 2) == "fail"
    assert outcome(False, True, 1) == "incomplete-observation"
    assert outcome(False, False, 0) == "observed-absent"


def test_fixture_13_publication_boundary_classification_and_no_backfill():
    surviving = {"main.jsonl": b"original", "witness.jsonl": b"witness"}
    before = dict(surviving)
    boundaries = (
        (False, True, True, "missing-final"),
        (True, False, True, "missing-seal"),
        (True, True, False, "no-receipt"),
    )
    for final_ok, seal_ok, receipt_ok, expected in boundaries:
        source = dict(surviving)
        state, after = interrupt_publication(source, final_ok, seal_ok, receipt_ok)
        assert state == expected
        assert after == before  # No backfill changes surviving evidence.
        assert after is not source
        assert source == before
    assert publication_state(True, True, True) == "publication-complete"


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
