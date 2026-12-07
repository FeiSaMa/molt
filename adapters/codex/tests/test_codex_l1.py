"""Seven frozen L1 groups using canned CLI JSON and a subprocess fixture."""

import errno
import hashlib
import json
import os
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from adapters.codex import orchestrator, record
from adapters.codex.errors import AdapterError
from adapters.codex.transport import ProbeNoModel, StubCodexTransport
from adapters.conformance import claim
from adapters.conformance.model import (
    CatalogError,
    IdentityError,
    IdentityRecord,
    IdentityRef,
    ProvenanceError,
    load_catalog,
    validate_catalog,
    validate_identity_domains,
)

_SEED = b"synthetic seed\n"
_DIGESTS = {"seed.txt": hashlib.sha256(_SEED).hexdigest()}


class FakeMoltCLI:
    def __init__(self):
        self.calls = []
        self.generation = 3
        self.head = "head-1"
        self.body = _SEED

    def status(self):
        self.calls.append(("status",))
        return {"state_id": "state-1", "generation": self.generation,
                "branches": {"main": self.head}, "active": "unrelated"}

    def show(self, snapshot):
        self.calls.append(("show", snapshot))
        return {"snapshot": snapshot, "files": {
            name: {"sha256": f"sha256:{digest}"} for name, digest in _DIGESTS.items()
        }}

    def export(self, snapshot, into):
        self.calls.append(("export", snapshot))
        tree = into / "tree"
        tree.mkdir(parents=True)
        if self.body is not None:
            (tree / "seed.txt").write_bytes(self.body)
        return {"snapshot": snapshot, "tree": str(tree)}

    def commit_files(self, *args):
        self.calls.append(("commit-files", *args))
        pytest.fail("unexpected write")

    def request_status(self, request_id):
        self.calls.append(("request-status", request_id))
        return {"status": "committed"}


def _prepare(cli, tmp_path):
    return orchestrator.prepare(cli, "head-1", "state-1", "main", 3, "head-1",
                                tmp_path / "exports", _DIGESTS)


def _stub(tmp_path, fault=None):
    cmd = [sys.executable, str(Path(__file__).with_name("stub_codex.py"))]
    if fault:
        cmd.append("--" + fault.replace("_", "-"))
    return StubCodexTransport(cmd, tmp_path / "ingress", timeout=0.4)


def _count(tmp_path):
    counter = tmp_path / "ingress"
    return int(counter.read_text()) if counter.exists() else 0


def _execute(prepared, tmp_path, transport, *, rec="record.json", cl="claim.json"):
    return orchestrator.execute(prepared, tmp_path / rec, tmp_path / cl, transport, "test-owner")


def _code(expected, action, *args, **kwargs):
    with pytest.raises(AdapterError) as exc:
        action(*args, **kwargs)
    assert exc.value.code == expected
    return exc.value


def test_l1_identity_authority(tmp_path):
    with pytest.raises(IdentityError, match="substitution"):
        validate_identity_domains(IdentityRecord(
            adapter_record_id="same", molt_state_id="same", molt_snapshot_id="same",
            caller_correlation_ref="same", molt_kernel_request_id=IdentityRef("caller_correlation_ref", "same"),
        ))
    cli = FakeMoltCLI()
    grant = {"kind": "query", "state_id": "state-1", "authorization_ref": "query:1",
             "molt_kernel_request_id": "same"}
    _code("commit_not_authorized", orchestrator.query_local_write, cli,
          state_id="state-1", original_id=IdentityRef("caller_correlation_ref", "same"), grant=grant)
    assert cli.calls == []
    data = _execute(_prepare(cli, tmp_path), tmp_path, _stub(tmp_path))
    assert record.outcome_of(data) == "complete"
    assert data["harness_request_id"] is None
    assert data["harness_request_id_null_reason"] == "original_request_identity_unverified"
    assert data["molt_kernel_request_id"] is None
    assert all(data[field] for field in (
        "codex_thread_id", "codex_turn_id",
    ))
    assert data["result"]["assistant_result_id"]
    for field in ("codex_thread_id", "codex_turn_id"):
        _code("record_invalid", record.write, tmp_path / "invalid.json",
              {**data, "molt_kernel_request_id": data[field]})
        _code("commit_not_authorized", orchestrator.query_local_write, cli,
              state_id="state-1", original_id=IdentityRef(field, data[field]), grant=grant)
    assert _count(tmp_path) == 1


def test_l1_pinned_input_fail_closed(tmp_path):
    for index, body in enumerate((None, b"corrupt")):
        cli = FakeMoltCLI()
        cli.body = body
        _code("input_unavailable", _prepare, cli, tmp_path / str(index))
        assert cli.calls == [("status",), ("show", "head-1"), ("export", "head-1")]
    for generation, head in ((4, "head-1"), (3, "head-2")):
        cli = FakeMoltCLI()
        cli.generation, cli.head = generation, head
        _code("stale_base", _prepare, cli, tmp_path)
        assert cli.calls == [("status",)]
    class DriftingCLI(FakeMoltCLI):
        def export(self, snapshot, into):
            exported = super().export(snapshot, into)
            self.generation += 1
            return exported

    drifting = DriftingCLI()
    _code("stale_base", _prepare, drifting, tmp_path / "drift-during-export")
    assert drifting.calls == [("status",), ("show", "head-1"), ("export", "head-1"), ("status",)]
    cli = FakeMoltCLI()
    prepared = _prepare(cli, tmp_path)
    (Path(prepared["export_path"]) / "seed.txt").write_bytes(b"later edit")
    _code("workspace_changed", _execute, prepared, tmp_path, _stub(tmp_path))
    assert _count(tmp_path) == 0
    assert orchestrator.inspect(tmp_path / "record.json")["outcome"] == "input_unavailable"


def test_l1_grant_matching(tmp_path, monkeypatch):
    prepared = _prepare(FakeMoltCLI(), tmp_path)
    stage = tmp_path / "stage"
    state_dir = tmp_path / "adapter-state"
    state_dir.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(state_dir, target_is_directory=True)
    non_directory = tmp_path / "file"
    non_directory.touch()
    for bad_path in (Path("relative"), tmp_path / "missing", alias, non_directory, f"{state_dir}/../adapter-state"):
        _code("input_unavailable", orchestrator.propose_commit, prepared, _DIGESTS["seed.txt"], stage, [],
              state_dir=bad_path)
    state_dir.chmod(0o750)
    _code("input_unavailable", orchestrator.propose_commit, prepared, _DIGESTS["seed.txt"], stage, [], state_dir=state_dir)
    state_dir.chmod(0o700)
    with monkeypatch.context() as patch:
        uid = os.geteuid()
        patch.setattr(os, "geteuid", lambda: uid + 1)
        _code("input_unavailable", orchestrator.propose_commit, prepared, _DIGESTS["seed.txt"], stage, [],
              state_dir=state_dir)
    assert not (state_dir / "writes").exists()
    for overlapping in (state_dir / "inside", tmp_path):
        _code("input_unavailable", orchestrator.propose_commit, prepared, _DIGESTS["seed.txt"], overlapping, [],
              state_dir=state_dir)
    assert not (state_dir / "inside").exists()
    assert not stage.exists()

    proposal = orchestrator.propose_commit(prepared, _DIGESTS["seed.txt"], stage, [], state_dir=state_dir)
    assert proposal["state_dir"] == str(state_dir)
    assert proposal["deletions"] == ["seed.txt"]
    assert json.loads((stage / "result.json").read_text()) == {"result_text_digest": _DIGESTS["seed.txt"]}
    grant = {key: proposal[key] for key in (
        "authorization_ref", "state_id", "branch", "generation", "head", "manifest_digest",
        "state_dir", "write_namespace_id",
    )}
    cli = FakeMoltCLI()
    _code("commit_not_authorized", orchestrator.commit, cli, proposal, None, state_dir=state_dir)
    for key in grant:
        _code("commit_not_authorized", orchestrator.commit, cli, proposal, {**grant, key: "different"}, state_dir=state_dir)
    _code("commit_not_authorized", orchestrator.commit, cli, {**proposal, "deletions": []}, grant, state_dir=state_dir)
    _code("commit_not_authorized", orchestrator.commit, cli, proposal, grant, state_dir=alias)
    legacy_fields = {"state_dir", "write_namespace_id"}
    _code("commit_not_authorized", orchestrator.commit, cli,
          {key: value for key, value in proposal.items() if key not in legacy_fields},
          {key: value for key, value in grant.items() if key not in legacy_fields}, state_dir=state_dir)
    for key in legacy_fields:
        # Even matching grant/proposal fields invalidate the original digest.
        _code("commit_not_authorized", orchestrator.commit, cli, {**proposal, key: "different"},
              {**grant, key: "different"}, state_dir=state_dir)
    writes = state_dir / "writes"
    marker = writes / ".namespace.claim"
    marker_bytes = marker.read_bytes()
    marker.write_text("invalid")
    _code("commit_not_authorized", orchestrator.commit, cli, proposal, grant, state_dir=state_dir)
    _code("input_unavailable", orchestrator.propose_commit, prepared, _DIGESTS["seed.txt"], tmp_path / "new-stage", [],
          state_dir=state_dir)
    assert marker.read_text() == "invalid"
    marker.write_bytes(marker_bytes)
    staged_result = stage / "result.json"
    result_bytes = staged_result.read_bytes()
    staged_result.write_text("changed")
    _code("commit_not_authorized", orchestrator.commit, cli, proposal, grant, state_dir=state_dir)
    assert cli.calls == []
    staged_result.write_bytes(result_bytes)

    grant_key = claim.intent_digest({"state_id": proposal["state_id"], "authorization_ref": proposal["authorization_ref"]})
    basename = f"{grant_key}.claim"
    real_open = os.open
    attempts = []

    def deny_claim_create(path, flags, *args, **kwargs):
        if path == basename and flags & os.O_EXCL:
            attempts.append(path)
            assert os.path.samestat(os.fstat(kwargs["dir_fd"]), writes.stat())
            raise PermissionError(errno.EACCES, "injected exclusive-create denial")
        return real_open(path, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", deny_claim_create)
        _code("commit_not_authorized", orchestrator.commit, cli, proposal, grant, state_dir=state_dir)
    assert attempts == [basename]
    assert cli.calls == [("status",), ("show", "head-1")]
    assert list(writes.iterdir()) == [marker]
    assert sorted(tmp_path.rglob("*.claim")) == [marker]

    acquire = claim.acquire
    detached = state_dir / "detached"

    def replace_writes(path, owner, intent, *, dir_fd):
        assert path == basename
        writes.rename(detached)
        writes.mkdir(mode=0o700)
        # Even a copied marker cannot turn a replacement into the opened directory.
        marker.write_bytes(marker_bytes)
        return acquire(path, owner, intent, dir_fd=dir_fd)

    monkeypatch.setattr(claim, "acquire", replace_writes)
    _code("commit_not_authorized", orchestrator.commit, cli, proposal, grant, state_dir=state_dir)
    assert cli.calls == [("status",), ("show", "head-1")] * 2
    assert (detached / basename).is_file()
    assert list(writes.iterdir()) == [marker]


def test_l1_claim_restart(tmp_path):
    prepared = _prepare(FakeMoltCLI(), tmp_path)
    claim_path = tmp_path / "claim.json"
    claim.acquire(claim_path, "dead-owner", {"pin": "head-1"})
    error = _code("dispatch_unknown", _execute, prepared, tmp_path, _stub(tmp_path))
    assert error.detail == "claim held"
    assert _count(tmp_path) == 0
    assert _code("record_invalid", orchestrator.inspect, tmp_path / "record.json").detail == "missing"
    (tmp_path / "record.json").write_text("{corrupt")
    _code("record_invalid", _execute, prepared, tmp_path, _stub(tmp_path))
    _code("record_invalid", orchestrator.inspect, tmp_path / "record.json")
    assert _count(tmp_path) == 0

    # An explicit rejection supplies a not-sent fact but never reopens a claim.
    tmp_path = tmp_path / "rejected"
    prepared = _prepare(FakeMoltCLI(), tmp_path)
    _code("turn_rejected", _execute, prepared, tmp_path, _stub(tmp_path, "reject_before_accept"),
          cl="original.claim", rec="original.json")
    assert orchestrator.inspect(tmp_path / "original.json")["outcome"] == "dispatch_not_sent"
    first = record.load(tmp_path / "original.json")
    record.write(tmp_path / "different.json", {**first, "adapter_record_id": "new-id",
                                               "caller_correlation_ref": "new-correlation"})
    _code("dispatch_unknown", _execute, prepared, tmp_path, _stub(tmp_path),
          cl="original.claim", rec="different.json")
    # A fresh record and fresh claim filename in the same namespace still race
    # for the pin claim. Deleting the original record gives no new authority.
    (tmp_path / "original.json").unlink()
    _code("dispatch_unknown", _execute, prepared, tmp_path, _stub(tmp_path),
          cl="different.claim", rec="fresh.json")
    assert not (tmp_path / "fresh.json").exists()
    assert _count(tmp_path) == 0


def test_l1_ambiguity_recovery(tmp_path):
    for fault, code, outcome, count in (
        ("drop_response_after_accept", "dispatch_unknown", "dispatch_unknown", 1),
        ("fail_terminal", "execution_failed", "execution_failed", 1),
        ("result_missing", "result_unavailable", "result_unavailable", 1),
        ("start_fail", "session_create_failed", "dispatch_not_sent", 0),
    ):
        path = tmp_path / fault
        prepared = _prepare(FakeMoltCLI(), path)
        _code(code, _execute, prepared, path, _stub(path, fault))
        inspected = orchestrator.inspect(path / "record.json")
        assert inspected["outcome"] == outcome
        if fault == "drop_response_after_accept":
            assert inspected["facts"]["dispatch"]["state"] == "sent_unknown"
            assert inspected["facts"]["codex_turn_id"] is None
            assert claim.load(path / "claim.json")["state"] == "intent"
            _code("dispatch_unknown", _execute, prepared, path, _stub(path))
        if fault == "result_missing":
            assert inspected["facts"]["result"]["terminal"] == "completed"
            assert "assistant_result_id" not in inspected["facts"]["result"]
        assert _count(path) == count
    path = tmp_path / "reattach"
    prepared = _prepare(FakeMoltCLI(), path)
    _execute(prepared, path, _stub(path))
    _code("reattach_unverified", orchestrator.reattach, path / "record.json", _stub(path))
    assert _count(path) == 1
    _code("reattach_unverified", orchestrator.reattach,
          tmp_path / "drop_response_after_accept" / "record.json", _stub(path))
    assert _count(path) == 1
    # Retain the actual fixture process during execution to exercise read-only
    # reattachment with a live instance and persisted mapping.
    live = tmp_path / "live"
    prepared = _prepare(FakeMoltCLI(), live)
    transport = _stub(live)
    close = transport.close
    try:
        transport.close = lambda: None
        data = _execute(prepared, live, transport)
        transport.close = close
        assert orchestrator.reattach(live / "record.json", transport) == {
            "codex_thread_id": data["codex_thread_id"], "codex_turn_id": data["codex_turn_id"],
            "state": "completed",
        }
        assert _count(live) == 1
    finally:
        if transport._process is not None and not transport._process.stdin.closed:
            close()
    cli = FakeMoltCLI()
    original = IdentityRef("molt_kernel_request_id", "original-1")
    grant = {"kind": "query", "state_id": "state-1", "authorization_ref": "query:1",
             "molt_kernel_request_id": original.value}
    assert orchestrator.query_local_write(cli, state_id="state-1", original_id=original, grant=grant) == {
        "molt_kernel_request_id": "original-1", "scope": "query_only", "request_status": "committed",
    }
    assert cli.calls == [("status",), ("request-status", "original-1")]


def test_l1_capability_gating(monkeypatch):
    profile_path = Path(__file__).parents[2] / "conformance" / "capabilities" / "codex.json"
    profile = next(row for row in json.loads(profile_path.read_text())["capabilities"]
                   if row["capability_id"] == "C7")
    scope = {"capability_id": "C7", "adapter_revision": "test-revision", "harness_version": profile["harness_version"],
             "scope": profile["scope_limitation"]}
    calls = []
    for status in ("unverified", "unsupported", "not_applicable"):
        row = {**profile, "status": status, "adapter_revision": "test-revision", "reason": "outside scope"}

        def dependent_action(row=row):
            orchestrator.require_capability(row, **scope)
            calls.append("native query")

        _code("probe_blocked", dependent_action)
    assert calls == []
    _code("record_invalid", orchestrator.require_capability, {**profile, "status": "not_applicable"}, **scope)
    catalog = deepcopy(load_catalog())
    catalog["l1_groups"][0]["verdict"] = "not_applicable"
    with pytest.raises(CatalogError, match="requires a reason"):
        validate_catalog(catalog)
    catalog["l1_groups"][0]["reason"] = "fixture scope only"
    validate_catalog(catalog)
    monkeypatch.delenv("MOLT_CODEX_PROBE", raising=False)
    assert ProbeNoModel("not-an-executable") == {
        "status": "blocked", "reason": "l3_opt_in_not_implemented_in_v0",
    }


def test_l1_projection_provenance():
    evidence = {"case_id": "l1_projection_provenance", "prompt": "private", "body": "raw",
                "credential": "secret", "stderr": "raw error", "extra": {"api_key": "secret"}}
    with pytest.raises(ProvenanceError, match="missing or unknown"):
        record.publish_evidence(evidence, "unit")
    evidence["provenance_label"] = "unit_no_kernel_no_harness"
    assert record.publish_evidence(evidence, "unit") == {
        "case_id": "l1_projection_provenance", "provenance_label": "unit_no_kernel_no_harness",
        "scope": "unit",
    }
    with pytest.raises(ProvenanceError, match="exceeds"):
        record.publish_evidence(evidence, "synthetic_harness_real_kernel")
