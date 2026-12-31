import fcntl
import os
import stat

import pytest
import test_consumption as fixture

from molt import consumption, run_intent
from molt import execution_receipt as receipts
from molt.core.hash import canonical_json_bytes, sha256_bytes

DREQ = run_intent.derive_dispatch_request_id(fixture.SCOPE, fixture.RUN)
OTHER = "sha256:" + "f" * 64


def payload(**changes):
    return {
        "format": receipts.RECEIPT_FORMAT, "run_id": fixture.RUN, "session_id": fixture.SESSION,
        "dispatch_request_id": DREQ, "approval_id": fixture.APR, "snapshot_id": fixture.SNAP,
        "descriptor_digest": OTHER, "content_digest": fixture.CONTENT, "binding_record_digest": OTHER,
        "execution_object_digest": OTHER, "policy_digest": OTHER, "request_digest": OTHER,
        "executor_ref": fixture.ARTIFACT, "adapter_ref": fixture.ARTIFACT,
        "sandbox_receipt_ref": OTHER, "status": "completed", "exit_code": 0,
        "output_digest": OTHER, "started_at": fixture.NOW.isoformat(),
        "finished_at": fixture.NOW.isoformat(), "evidence_refs": [OTHER],
        "provenance": "synthetic", **changes,
    }


def second():
    return payload(dispatch_request_id="dreq-" + "b" * 64, run_id="run-2")


def ledger(workspace):
    return workspace / "run-state" / receipts.RECEIPTS_NAME


def test_chain_modes_idempotency_conflict_and_zero_writes(tmp_path):
    empty = fixture._tree_snapshot(tmp_path)
    assert receipts.get_receipt(tmp_path, DREQ) is None
    assert receipts.list_receipts(tmp_path) == []
    with pytest.raises(receipts.ReceiptInconsistent, match="receipt_missing"):
        receipts.verify_receipt_consistency(tmp_path, DREQ)
    assert fixture._tree_snapshot(tmp_path) == empty
    first = receipts.record_receipt(tmp_path, payload())
    assert first == dict(payload(), seq=1, prev=None)
    line = canonical_json_bytes(first) + b"\n"
    last = receipts.record_receipt(tmp_path, second())
    assert last["seq"] == 2 and last["prev"] == sha256_bytes(line)
    path = ledger(tmp_path)
    assert path.read_bytes() == line + canonical_json_bytes(last) + b"\n"
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = fixture._tree_snapshot(tmp_path)
    assert receipts.record_receipt(tmp_path, payload()) == first
    with pytest.raises(receipts.ReceiptConflict):
        receipts.record_receipt(tmp_path, payload(output_digest=fixture.CONTENT))
    assert receipts.get_receipt(tmp_path, DREQ) == first
    assert receipts.list_receipts(tmp_path) == [first, last]
    assert fixture._tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("case", ["symlink", "hardlink", "dir_link", "dir_mode", "file_mode",
                                  "truncate", "noncanonical", "duplicate", "broken_prev", "extra"])
def test_unsafe_or_invalid_ledger_refuses_read_and_append(tmp_path, case):
    path = ledger(tmp_path)
    first = receipts.record_receipt(tmp_path, payload())
    last = receipts.record_receipt(tmp_path, second())
    raw = path.read_bytes()
    if case == "symlink":
        path.symlink_to(path.rename(tmp_path / "target"))
    elif case == "hardlink":
        os.link(path, tmp_path / "alias")
    elif case == "dir_link":
        path.parent.symlink_to(path.parent.rename(tmp_path / "target"))
    elif case == "dir_mode":
        path.parent.chmod(0o755)
    elif case == "file_mode":
        path.chmod(0o640)
    elif case == "truncate":
        path.write_bytes(raw[:-1])
    elif case == "noncanonical":
        path.write_bytes(b" " + raw)
    else:
        if case == "duplicate":
            last["dispatch_request_id"] = DREQ
        elif case == "extra":
            last["extra"] = "synthetic"
        else:
            last["prev"] = "0" * 64
        path.write_bytes(canonical_json_bytes(first) + b"\n" + canonical_json_bytes(last) + b"\n")
    before = path.read_bytes()
    with pytest.raises(receipts.ReceiptError):
        receipts.list_receipts(tmp_path)
    with pytest.raises(receipts.ReceiptError):
        receipts.record_receipt(tmp_path, second())
    assert path.read_bytes() == before


@pytest.mark.parametrize("failure", ["short", "fsync", "readback", "limit", "lock"])
def test_failed_persistence_rolls_back(tmp_path, failure, monkeypatch):
    receipts.record_receipt(tmp_path, payload())
    path = ledger(tmp_path)
    before = path.read_bytes()
    with path.open() as file, monkeypatch.context() as patch:
        if failure == "short":
            write = os.write
            patch.setattr(os, "write", lambda fd, data: write(fd, data[:11]))
        elif failure == "fsync":
            def full(fd):
                raise OSError("no space")
            patch.setattr(os, "fsync", full)
        elif failure == "readback":
            read = receipts.sidecar._read_checked
            def damaged(*args):
                raw = read(*args)
                return raw if raw == before else raw[:-1]
            patch.setattr(receipts.sidecar, "_read_checked", damaged)
        elif failure == "limit":
            patch.setattr(receipts, "MAX_RECORDS", 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX)
            with pytest.raises(receipts.ReceiptError):
                receipts.list_receipts(tmp_path)
        with pytest.raises(receipts.ReceiptPersistenceError):
            receipts.record_receipt(tmp_path, second())
    assert path.read_bytes() == before
    assert receipts.get_receipt(tmp_path, second()["dispatch_request_id"]) is None


@pytest.mark.parametrize("key", ["api_key", "token", "secret", "password", "authorization", "extra"])
def test_no_sensitive_or_unknown_material(tmp_path, key):
    for changes in ({key: "synthetic"}, {"evidence_refs": [{key: "synthetic"}]},
                    {"evidence_refs": [key]}, {"provenance": key}):
        with pytest.raises(receipts.ReceiptInvalid):
            receipts.record_receipt(tmp_path, payload(**changes))
    assert not ledger(tmp_path).parent.exists()


def test_explicit_missing_values(tmp_path):
    for key in receipts.PAYLOAD_KEYS:
        partial = payload()
        del partial[key]
        with pytest.raises(receipts.ReceiptInvalid):
            receipts.record_receipt(tmp_path, partial)
    for changes in ({"exit_code": False}, {"exit_code": 1}, {"output_digest": None},
                    {"finished_at": None}, {"evidence_refs": []}, {"executor_ref": "v1"},
                    {"started_at": "not-a-time"}, {"finished_at": fixture.T0.isoformat()},
                    {"approval_id": "api_key"}, {"run_id": "sk-synthetic"}):
        with pytest.raises(receipts.ReceiptInvalid):
            receipts.record_receipt(tmp_path, payload(**changes))
    partial = payload(status="unknown", exit_code=None, finished_at=None, adapter_ref=None,
                      output_digest=None, evidence_refs=[])
    assert receipts.record_receipt(tmp_path, partial)["exit_code"] is None
    with pytest.raises(receipts.ReceiptInconsistent):
        receipts.verify_receipt_consistency(tmp_path, DREQ)


def begin(workspace):
    fixture._setup(workspace)
    auth = consumption.AuthorizationCoordinator(workspace).authorize_and_begin(
        fixture._gate_request(), now=fixture.NOW,
    )
    auth.claim_execution()
    data = payload(descriptor_digest=auth.descriptor_record_digest,
                   binding_record_digest=auth.binding_record_digest,
                   execution_object_digest=auth.execution_object_digest,
                   policy_digest=auth.policy_digest, request_digest=auth.request_digest,
                   evidence_refs=[auth.consumption_record_digest, auth.intent_record_digest])
    return auth, data


def test_real_v2_intent_and_terminal(tmp_path):
    auth, data = begin(tmp_path)
    receipts.record_receipt(tmp_path, data)
    with pytest.raises(receipts.ReceiptInconsistent, match="terminal"):
        receipts.verify_receipt_consistency(tmp_path, DREQ)
    auth.record_terminal("completed")
    before = fixture._tree_snapshot(tmp_path)
    result = receipts.verify_receipt_consistency(tmp_path, DREQ)
    assert result["consistent"] and result["status"] == "completed"
    assert not result["execution_proof"] and not result["auto_execute"]
    assert fixture._tree_snapshot(tmp_path) == before


@pytest.mark.parametrize("key", ["session_id", "approval_id", "dispatch_request_id", "snapshot_id",
                                 "binding_record_digest", "execution_object_digest", "policy_digest",
                                 "request_digest", "content_digest", "descriptor_digest", "status",
                                 "executor_ref", "adapter_ref", "provenance"])
def test_mismatch_is_closed(tmp_path, key):
    auth, data = begin(tmp_path)
    auth.record_terminal("completed")
    data[key] = {"session_id": fixture.SESSION.replace("1", "2"), "approval_id": fixture.APR2,
                 "dispatch_request_id": second()["dispatch_request_id"], "status": "failed",
                 "adapter_ref": None, "provenance": "live"}.get(key, OTHER)
    receipts.record_receipt(tmp_path, data)
    with pytest.raises(receipts.ReceiptInconsistent):
        receipts.verify_receipt_consistency(tmp_path, data["dispatch_request_id"])


@pytest.mark.parametrize("missing", ["consumption", "intent", "terminal"])
def test_missing_cross_file_evidence(tmp_path, missing):
    auth, data = begin(tmp_path)
    auth.record_terminal("completed")
    receipts.record_receipt(tmp_path, data)
    path = {"intent": tmp_path / "run-state" / run_intent.INTENTS_NAME,
            "terminal": tmp_path / "run-state" / run_intent.EVENTS_NAME,
            "consumption": fixture._ledger_path(tmp_path)}[missing]
    path.write_bytes(b"")
    before = fixture._tree_snapshot(tmp_path)
    with pytest.raises(receipts.ReceiptInconsistent):
        receipts.verify_receipt_consistency(tmp_path, DREQ)
    assert fixture._tree_snapshot(tmp_path) == before


def test_completed_but_persistence_failed_no_reexecution(tmp_path, monkeypatch):
    auth, data = begin(tmp_path)
    auth.record_terminal("completed")
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", lambda fd, data: 0)
        with pytest.raises(receipts.ReceiptPersistenceError):
            receipts.record_receipt(tmp_path, data)
    with pytest.raises(receipts.ReceiptInconsistent, match="receipt_missing"):
        receipts.verify_receipt_consistency(tmp_path, DREQ)
    state = consumption.recover_authorization(tmp_path, fixture.RUN)
    assert state["status"] == consumption.RECOVER_TERMINAL and not state["auto_execute"]
    with pytest.raises(consumption.ConsumptionConflict):
        auth.claim_execution()


@pytest.mark.parametrize("missing", ["exit_code", "output_digest", "finished_at", "evidence_refs"])
def test_failed_terminal_requires_verifiable_observations(tmp_path, missing):
    auth, data = begin(tmp_path)
    auth.record_terminal("failed")
    data.update(status="failed", exit_code=1)
    data[missing] = [OTHER] if missing == "evidence_refs" else None
    receipts.record_receipt(tmp_path, data)
    with pytest.raises(receipts.ReceiptInconsistent, match="incomplete_observation|evidence_refs"):
        receipts.verify_receipt_consistency(tmp_path, DREQ)
