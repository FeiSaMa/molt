import hashlib
import json
import os
import stat
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, get_ident

import pytest

from adapters.conformance import claim, write_ledger
from adapters.conformance.claim import ClaimCorrupt, ClaimHeld, ClaimMissing
from adapters.conformance.model import (
    CapabilityStatus,
    CatalogError,
    ClaimError,
    IdentityError,
    IdentityRecord,
    IdentityRef,
    ProvenanceError,
    load_catalog,
    reject_substitution,
    validate_catalog,
    validate_identity_domains,
    validate_provenance,
)
from adapters.conformance.projection import assert_no_forbidden, diagnostic, project


@pytest.fixture
def catalog():
    return load_catalog()


def test_catalog_frozen_coverage(catalog):
    report = validate_catalog(catalog)
    assert (report.scenario_count, report.l1_group_count, report.required_l2_count) == (13, 7, 20)
    assert report.optional_l2_count == 3
    groups = catalog["l1_groups"]
    cases = catalog["l2_cases"]
    assert Counter(row["category"] for row in cases if row["required"]) == {
        "reads": 3,
        "writes": 5,
        "dispatch": 7,
        "result": 5,
    }
    assert {row["case_id"] for row in cases if not row["required"]} == {
        "commit_conflict.kernel_request_conflict",
        "commit_conflict.head_only_stale",
        "adapter_restart.positive_live_reattach",
    }
    ids = [row["scenario_id"] for row in catalog["scenarios"]]
    ids += [row["case_id"] for row in groups + cases]
    assert len(ids) == len(set(ids))
    assert all(row["expected_invariant"].strip() for row in catalog["scenarios"] + groups + cases)


@pytest.mark.parametrize("section", ["scenarios", "l1_groups", "l2_cases"])
def test_catalog_rejects_duplicate_ids(catalog, section):
    catalog[section].append(catalog[section][0].copy())
    with pytest.raises(CatalogError, match="duplicate"):
        validate_catalog(catalog)


def test_catalog_rejects_changed_coverage(catalog):
    catalog["l2_cases"][0]["required"] = False
    with pytest.raises(CatalogError, match="coverage"):
        validate_catalog(catalog)


@pytest.mark.parametrize("section", ["scenarios", "l1_groups", "l2_cases"])
def test_catalog_rejects_blank_invariants(catalog, section):
    catalog[section][0]["expected_invariant"] = "  "
    with pytest.raises(CatalogError, match="expected_invariant"):
        validate_catalog(catalog)


@pytest.mark.parametrize("verdict,reason", [("unknown", "detail"), ("not_applicable", "  ")])
def test_catalog_rejects_invalid_verdicts(catalog, verdict, reason):
    catalog["l2_cases"][0].update(verdict=verdict, reason=reason)
    with pytest.raises(CatalogError, match="verdict|reason"):
        validate_catalog(catalog)


def test_catalog_accepts_reasoned_not_applicable(catalog):
    catalog["l2_cases"][-1].update(verdict="not_applicable", reason="No verified live handle.")
    validate_catalog(catalog)


def test_provenance_is_closed(catalog):
    labels = catalog["provenance_labels"]
    assert len(labels) == 7
    assert set(labels) == {
        "real_binary_no_turn_zero_provider_requests",
        "real_harness_synthetic_fixture_turn_zero_model",
        "synthetic_harness_real_kernel",
        "unit_no_kernel_no_harness",
        "historical_investigation_not_current_revision",
        "caller_mediated",
        "documentation_only",
    }
    assert [validate_provenance(label).value for label in labels] == labels
    catalog["provenance_labels"][0] = "synthetic"
    with pytest.raises(ProvenanceError):
        validate_catalog(catalog)


@pytest.mark.parametrize("label", [None, "unknown", ["unit_no_kernel_no_harness"]])
def test_provenance_requires_one_label(label):
    with pytest.raises(ProvenanceError):
        validate_provenance(label)


def test_equal_literals_do_not_transfer_authority():
    with pytest.raises(IdentityError):
        reject_substitution("molt_kernel_request_id", "same", "harness_request_id", "same")
    record = IdentityRecord("record", "state", "snapshot", molt_kernel_request_id="same")
    with pytest.raises(IdentityError):
        validate_identity_domains(
            replace(
                record,
                harness_request_id=IdentityRef("molt_kernel_request_id", "same"),
            )
        )
    validate_identity_domains(replace(record, harness_request_id="same"))


def test_identity_accepts_nulls_and_rejects_execution_alias():
    record = IdentityRecord("record", "state", "snapshot")
    validate_identity_domains(record)
    with pytest.raises(IdentityError, match="molt_execution_id"):
        validate_identity_domains(replace(record, molt_execution_id="execution"))


@pytest.mark.parametrize(
    "native_field,reason",
    [
        ("opencode_session_id", "no_verified_original_request_identity"),
        ("codex_thread_id", "original_request_identity_unverified"),
    ],
)
def test_identity_requires_harness_specific_null_reason(native_field, reason):
    record = IdentityRecord("record", "state", "snapshot", **{native_field: "native-id"})
    with pytest.raises(IdentityError, match="null reason"):
        validate_identity_domains(record)
    validate_identity_domains(replace(record, harness_request_id_null_reason=reason))


def test_claim_is_exclusive_and_cannot_be_reopened(tmp_path):
    path = tmp_path / "claim.json"
    claim.acquire(path, "original", {"snapshot": "pin"})
    with pytest.raises(ClaimHeld):
        claim.acquire(path, "original", {"snapshot": "pin"})
    with pytest.raises(ClaimHeld):
        claim.mark_sent(path, "replacement")
    assert claim.load(path)["state"] == "intent"

    claim.mark_sent(path, "original")
    assert claim.load(path)["state"] == "sent"
    with pytest.raises(ClaimHeld):
        claim.acquire(path, "replacement", {"snapshot": "pin"})
    with pytest.raises(ClaimHeld):
        claim.mark_sent(path, "original")


def test_concurrent_claim_admits_one_owner(tmp_path, monkeypatch):
    path = tmp_path / "claim.json"
    start = Barrier(2)

    def compete(owner):
        start.wait(timeout=5)
        try:
            claim.acquire(path, owner, {})
        except ClaimHeld:
            return None
        return owner

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [owner for owner in pool.map(compete, ("first", "second")) if owner is not None]
    assert winners == [claim.load(path)["owner_token"]]

    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o700)
    start = Barrier(2)
    fsync, load = os.fsync, claim.load
    syncs = {}

    def track_fsync(fd):
        syncs.setdefault(get_ident(), []).append(os.fstat(fd))
        fsync(fd)

    def prepare():
        start.wait(timeout=5)
        with write_ledger.prepare_namespace(state_dir) as namespace:
            return namespace.namespace_id, syncs.pop(get_ident())

    monkeypatch.setattr(os, "fsync", track_fsync)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(prepare) for _ in range(2)]
        first, second = [job.result(timeout=10) for job in jobs]
    assert first[0] == second[0]
    writes = state_dir / "writes"
    marker = writes / ".namespace.claim"
    assert first[0] == load(marker)["owner_token"]
    assert sorted(len(sequence) for _, sequence in (first, second)) == [3, 5]
    for _, sequence in (first, second):
        assert all(os.path.samestat(synced, path.stat())
                   for synced, path in zip(sequence[-3:], (marker, writes, state_dir), strict=True))

    with write_ledger.open_namespace(state_dir, first[0]) as namespace:
        namespace.revalidate()
    assert not syncs
    writes.chmod(0o705)
    with pytest.raises(ClaimError):
        with write_ledger.open_namespace(state_dir, first[0]):
            pytest.fail("opened a nonprivate writes directory")
    writes.chmod(0o700)
    marker.unlink()
    for open_state, args in ((write_ledger.prepare_namespace, ()), (write_ledger.open_namespace, (first[0],))):
        with pytest.raises(ClaimMissing):
            with open_state(state_dir, *args):
                pytest.fail("opened a namespace without a marker")
    assert list(writes.iterdir()) == []


def test_missing_claim(tmp_path):
    with pytest.raises(ClaimMissing):
        claim.load(tmp_path / "missing.json")


@pytest.mark.parametrize("data", ["{", "{}", '{"version": 1, "state": "sent"}'])
def test_corrupt_claim_still_occupies_path(tmp_path, data):
    path = tmp_path / "claim.json"
    path.write_text(data, encoding="utf-8")
    with pytest.raises(ClaimCorrupt):
        claim.load(path)
    with pytest.raises(ClaimHeld):
        claim.acquire(path, "replacement", {})


def test_claim_fsyncs_file_and_parent_then_reads_back(tmp_path, monkeypatch):
    path = tmp_path / "claim.json"
    expected = {
        "version": 1,
        "owner_token": "original",
        "state": "intent",
        "intent_digest": hashlib.sha256(b'{"a":1,"b":2}').hexdigest(),
    }
    calls = []
    fsync, load = os.fsync, claim.load

    def track_fsync(fd):
        calls.append(stat.S_IFMT(os.fstat(fd).st_mode))
        fsync(fd)

    def track_load(claim_path):
        calls.append("readback")
        assert claim_path == path
        return load(claim_path)

    monkeypatch.setattr(claim.os, "fsync", track_fsync)
    monkeypatch.setattr(claim, "load", track_load)
    claim.acquire(path, "original", {"b": 2, "a": 1})
    assert calls == [stat.S_IFREG, stat.S_IFDIR, "readback"]
    assert load(path) == expected
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_claim_readback_mismatch_keeps_path_occupied(tmp_path, monkeypatch):
    path = tmp_path / "claim.json"
    load = claim.load
    monkeypatch.setattr(claim, "load", lambda path: {"state": "sent"})
    with pytest.raises(ClaimCorrupt, match="readback"):
        claim.acquire(path, "original", {})
    with pytest.raises(ClaimHeld):
        claim.acquire(path, "replacement", {})

    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for invalid in ("../claim.json", "./claim.json", "/claim.json", ".."):
            with pytest.raises(ClaimCorrupt):
                claim.acquire(invalid, "original", {}, dir_fd=fd)
            with pytest.raises(ClaimCorrupt):
                # The original path-caller load remains mocked in this test.
                load(invalid, dir_fd=fd)
        (tmp_path / "link").symlink_to(path)
        os.mkfifo(tmp_path / "pipe")
        for nonregular in ("link", "pipe"):
            with pytest.raises(ClaimCorrupt):
                load(nonregular, dir_fd=fd)
            with pytest.raises(ClaimHeld):
                claim.acquire(nonregular, "original", {}, dir_fd=fd)

        fsync = os.fsync
        replacement = tmp_path / "replacement"

        def replace_before_readback(synced_fd):
            if synced_fd == fd:
                relative = tmp_path / "relative"
                replacement.write_bytes(relative.read_bytes())
                replacement.replace(relative)
            fsync(synced_fd)

        monkeypatch.setattr(os, "fsync", replace_before_readback)
        with pytest.raises(ClaimCorrupt, match="identity"):
            claim.acquire("relative", "original", {}, dir_fd=fd)
        with pytest.raises(ClaimHeld):
            claim.acquire("relative", "replacement", {}, dir_fd=fd)
        assert load("relative", dir_fd=fd)["owner_token"] == "original"
    finally:
        os.close(fd)


def test_projection_keeps_only_allowlisted_fields():
    allowed = {
        "molt_state_id": "state",
        "molt_kernel_request_id": None,
        "input_digest": "digest",
        "capability_id": "C1",
        "evidence_refs": ["fixture-ref"],
        "verdict": "passed",
        "provenance_label": "unit_no_kernel_no_harness",
        "scope": "shared foundation",
        "diagnostic_code": "fixture_ok",
    }
    raw = {**allowed, "prompt": "sensitive fixture", "molt_execution_id": None, "trace": {}}
    assert project(raw) == allowed
    assert_no_forbidden(allowed)
    with pytest.raises(ValueError, match="forbidden evidence key"):
        assert_no_forbidden(raw)
    with pytest.raises(ValueError, match="forbidden evidence key"):
        project({"evidence_refs": [{"stderr": "sensitive fixture"}]})


def test_projection_checks_typed_identity_roles():
    ref = IdentityRef("molt_snapshot_id", "pin")
    assert project({"molt_snapshot_id": ref}) == {"molt_snapshot_id": "pin"}
    with pytest.raises(IdentityError):
        project({"molt_state_id": ref})


def test_diagnostic_strips_newlines_and_truncates():
    message = "a\nb\r\n" + "x" * 205
    expected = {"code": "fixture_error", "message": "ab" + "x" * 198}
    assert diagnostic("fixture_error", message) == expected
    assert project({"diagnostic": {"code": "fixture_error", "message": message}}) == {
        "diagnostic": expected,
    }


@pytest.mark.parametrize("harness,version", [("opencode", "2.4.4"), ("codex", "0.174.0-alpha.17")])
def test_seed_capability_profile_is_unverified(harness, version):
    path = Path(__file__).resolve().parents[1] / "capabilities" / f"{harness}.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    assert "not the 12-item native lifecycle matrix" in profile["note"]
    rows = profile["capabilities"]
    assert [row["capability_id"] for row in rows] == [f"C{i}" for i in range(1, 11)]
    for row in rows:
        assert row.keys() == {
            "capability_id",
            "title",
            "status",
            "harness",
            "harness_version",
            "adapter_revision",
            "evidence",
            "evidence_test_id",
            "scope_limitation",
            "source",
        }
        assert row["status"] == CapabilityStatus.UNVERIFIED
        assert row["harness"] == harness
        assert row["harness_version"] == version
        assert row["adapter_revision"] == "v0"
        assert row["evidence"] is None
