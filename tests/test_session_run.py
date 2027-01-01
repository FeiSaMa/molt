from __future__ import annotations

import fcntl
import json
import os
import stat

import pytest

from molt import session_run
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.session_run import (
    FORMAT,
    SESSION_BINDINGS_NAME,
    SessionRunBindingStore,
    SessionRunBusy,
    SessionRunConflict,
    SessionRunCorrupt,
    SessionRunInvalid,
    SessionRunLimit,
)
from molt.session_state import SessionStore

SCOPE = "sha256:" + "aa" * 32
SNAP = "sha256:" + "11" * 32
CONTENT = "sha256:" + "33" * 32
ARTIFACT = "sha256:" + "ee" * 32
SESSION1 = "sess-11111111-1111-4111-8111-111111111111"
SESSION2 = "sess-22222222-2222-4222-8222-222222222222"
CHK1 = "chk-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CHK2 = "chk-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
RUN1 = "run-1"
RUN2 = "run-2"


def _workspace(tmp_path, name="ws"):
    path = tmp_path / name
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def _setup(
    workspace,
    *,
    session=SESSION1,
    checkpoint=CHK1,
    run=RUN1,
    snapshot=SNAP,
    content=CONTENT,
    register_descriptor=True,
    descriptor_overrides=None,
):
    sessions = SessionStore(workspace, provenance="synthetic")
    if sessions.get_session(session) is None:
        sessions.create_session(session)
    sessions.create_checkpoint(
        session, checkpoint, workspace_snapshot=snapshot,
    )
    bindings = RunBindingStore(workspace, scope=SCOPE, provenance="synthetic")
    bindings.bind(run, snapshot=snapshot, generation=1, content_digest=content)
    if register_descriptor:
        kwargs = {
            "config_ref": {
                "kind": "local_file",
                "source": "config/settings.json",
                "content_digest": ARTIFACT,
            },
            "executor": {
                "identity": "executor-1",
                "version": "1.0",
                "artifact_digest": ARTIFACT,
            },
            "adapter": {"revision": "rev-1", "artifact_digest": ARTIFACT},
            "model": None,
            "provider": None,
        }
        if descriptor_overrides:
            kwargs.update(descriptor_overrides)
        ExecutionDescriptorStore(
            workspace, scope=SCOPE, provenance="synthetic",
        ).register(run, **kwargs)
    return SessionRunBindingStore(workspace, SCOPE, "synthetic")


def test_bind_happy_path_record_permissions_and_verify(tmp_path):
    workspace = _workspace(tmp_path)
    store = _setup(workspace)
    record = store.bind(SESSION1, CHK1, RUN1)
    assert record["format"] == FORMAT == "molt.session-run-binding/1"
    assert record["event"] == "bound"
    assert record["session_id"] == SESSION1
    assert record["checkpoint_id"] == CHK1
    assert record["run_id"] == RUN1
    assert record["scope"] == SCOPE
    assert record["snapshot"] == SNAP
    assert record["content_digest"] == CONTENT
    assert record["binding_record_digest"].startswith("sha256:")
    assert record["descriptor_record_digest"].startswith("sha256:")
    assert record["created_at"].endswith("+00:00")
    assert record["provenance"] == "synthetic"
    assert record["seq"] == 1
    assert record["prev"] is None

    sidecar = workspace / "run-state"
    path = sidecar / SESSION_BINDINGS_NAME
    assert stat.S_IMODE(sidecar.stat().st_mode) == 0o700
    info = path.stat()
    assert stat.S_ISREG(info.st_mode)
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert info.st_uid == os.getuid()
    assert info.st_nlink == 1
    raw = path.read_bytes()
    persisted = json.loads(raw.split(b"\n")[0])
    assert raw == canonical_json_bytes(persisted) + b"\n"

    assert store.get(RUN1) == record
    verified = store.verify(SESSION1, CHK1, RUN1)
    assert verified["verdict"] == session_run.VERDICT_PASS
    assert verified["reason_code"] == session_run.REASON_VERIFIED
    assert verified["record"] == record
    assert verified["record_digest"] == session_run.line_digest(record)
    assert verified["execution_authorized"] is False
    assert verified["dispatch_authorized"] is False
    assert verified["execution_proof"] is False

    wrong = store.verify(SESSION2, CHK1, RUN1)
    assert wrong["verdict"] == session_run.VERDICT_FAIL
    assert wrong["reason_code"] == session_run.REASON_MISMATCH
    missing = store.verify(SESSION1, CHK1, "run-404")
    assert missing["verdict"] == session_run.VERDICT_FAIL
    assert missing["reason_code"] == session_run.REASON_NOT_FOUND
    assert store.get("run-404") is None


def test_bind_idempotent_same_payload_and_conflicts(tmp_path):
    workspace = _workspace(tmp_path)
    store = _setup(workspace)
    first = store.bind(SESSION1, CHK1, RUN1)
    path = store.bindings_path
    raw = path.read_bytes()

    # Same payload returns original record without appending.
    again = store.bind(SESSION1, CHK1, RUN1)
    assert again == first
    assert path.read_bytes() == raw

    # Same session/checkpoint can own multiple runs.
    _setup(workspace, run=RUN2, register_descriptor=True)
    second = store.bind(SESSION1, CHK1, RUN2)
    assert second["run_id"] == RUN2
    assert second["seq"] == 2
    lines = path.read_bytes().splitlines()
    assert json.loads(lines[1])["prev"] == sha256_bytes(lines[0] + b"\n")
    assert {item["run_id"] for item in store.list_bindings()} == {RUN1, RUN2}

    # Rebind RUN1 to another checkpoint of the same session -> conflict.
    sessions = SessionStore(workspace, provenance="synthetic")
    sessions.create_checkpoint(SESSION1, CHK2, workspace_snapshot=SNAP)
    raw_before = path.read_bytes()
    with pytest.raises(SessionRunConflict):
        store.bind(SESSION1, CHK2, RUN1)
    assert path.read_bytes() == raw_before

    # Rebind RUN1 to another session/checkpoint -> conflict.
    sessions.create_session(SESSION2)
    chk3 = "chk-cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    sessions.create_checkpoint(SESSION2, chk3, workspace_snapshot=SNAP)
    with pytest.raises(SessionRunConflict):
        store.bind(SESSION2, chk3, RUN1)
    assert path.read_bytes() == raw_before


def test_bind_validates_referenced_materials_fail_closed(tmp_path):
    # Missing session / checkpoint.
    workspace = _workspace(tmp_path, "missing-session")
    _setup(workspace)
    store = SessionRunBindingStore(workspace, SCOPE, "synthetic")
    with pytest.raises(SessionRunCorrupt):
        store.bind(SESSION2, CHK1, RUN1)

    ws2 = _workspace(tmp_path, "missing-checkpoint")
    _setup(ws2)
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(ws2, SCOPE, "synthetic").bind(
            SESSION1, CHK2, RUN1,
        )

    # Checkpoint belongs to another session.
    ws3 = _workspace(tmp_path, "checkpoint-owner")
    _setup(ws3)
    sessions = SessionStore(ws3, provenance="synthetic")
    sessions.create_session(SESSION2)
    sessions.create_checkpoint(SESSION2, CHK2, workspace_snapshot=SNAP)
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(ws3, SCOPE, "synthetic").bind(
            SESSION1, CHK2, RUN1,
        )

    # Checkpoint snapshot mismatch / missing snapshot.
    ws4 = _workspace(tmp_path, "snapshot-mismatch")
    sessions4 = SessionStore(ws4, provenance="synthetic")
    sessions4.create_session(SESSION1)
    sessions4.create_checkpoint(
        SESSION1, CHK1, workspace_snapshot="sha256:" + "22" * 32,
    )
    RunBindingStore(ws4, scope=SCOPE, provenance="synthetic").bind(
        RUN1, snapshot=SNAP, generation=1, content_digest=CONTENT,
    )
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(ws4, SCOPE, "synthetic").bind(
            SESSION1, CHK1, RUN1,
        )
    ws5 = _workspace(tmp_path, "snapshot-missing")
    sessions5 = SessionStore(ws5, provenance="synthetic")
    sessions5.create_session(SESSION1)
    sessions5.create_checkpoint(SESSION1, CHK1, workspace_snapshot=None)
    RunBindingStore(ws5, scope=SCOPE, provenance="synthetic").bind(
        RUN1, snapshot=SNAP, generation=1, content_digest=CONTENT,
    )
    ExecutionDescriptorStore(ws5, scope=SCOPE, provenance="synthetic").register(
        RUN1,
        config_ref={
            "kind": "local_file",
            "source": "config/settings.json",
            "content_digest": ARTIFACT,
        },
        executor={
            "identity": "executor-1",
            "version": "1.0",
            "artifact_digest": ARTIFACT,
        },
        adapter={"revision": "rev-1", "artifact_digest": ARTIFACT},
    )
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(ws5, SCOPE, "synthetic").bind(
            SESSION1, CHK1, RUN1,
        )
    assert not (ws5 / "run-state" / SESSION_BINDINGS_NAME).exists()

    # Missing binding / descriptor.
    ws6 = _workspace(tmp_path, "no-binding")
    sessions6 = SessionStore(ws6, provenance="synthetic")
    sessions6.create_session(SESSION1)
    sessions6.create_checkpoint(SESSION1, CHK1, workspace_snapshot=SNAP)
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(ws6, SCOPE, "synthetic").bind(
            SESSION1, CHK1, RUN1,
        )

    ws7 = _workspace(tmp_path, "no-descriptor")
    _setup(ws7, register_descriptor=False)
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(ws7, SCOPE, "synthetic").bind(
            SESSION1, CHK1, RUN1,
        )
    assert not (ws7 / "run-state" / SESSION_BINDINGS_NAME).exists()

    # Unavailable descriptor.
    ws8 = _workspace(tmp_path, "unavailable-descriptor")
    _setup(
        ws8,
        descriptor_overrides={
            "config_ref": {"kind": "mutable", "reference": "latest"},
        },
    )
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(ws8, SCOPE, "synthetic").bind(
            SESSION1, CHK1, RUN1,
        )

    # Wrong scope for the existing binding.
    ws9 = _workspace(tmp_path, "wrong-scope")
    _setup(ws9)
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(
            ws9, "sha256:" + "bb" * 32, "synthetic",
        ).bind(SESSION1, CHK1, RUN1)


def test_corrupt_chain_and_tampered_digest_fail_closed(tmp_path):
    workspace = _workspace(tmp_path)
    store = _setup(workspace)
    record = store.bind(SESSION1, CHK1, RUN1)
    path = store.bindings_path
    path.write_bytes(path.read_bytes() + b"garbage\n")
    raw = path.read_bytes()
    with pytest.raises(SessionRunCorrupt):
        store.get(RUN1)
    with pytest.raises(SessionRunCorrupt):
        store.bind(SESSION1, CHK1, RUN1)
    assert path.read_bytes() == raw
    verified = store.verify(SESSION1, CHK1, RUN1)
    assert verified["verdict"] == session_run.VERDICT_FAIL
    assert verified["reason_code"] == session_run.REASON_CORRUPT

    # Tampered digest field keeps the chain canonical but changes payload.
    tampered_ws = _workspace(tmp_path, "tampered")
    tampered_store = _setup(tampered_ws)
    tampered_store.bind(SESSION1, CHK1, RUN1)
    tampered_path = tampered_store.bindings_path
    tampered = json.loads(tampered_path.read_bytes().splitlines()[0])
    tampered["binding_record_digest"] = "sha256:" + "77" * 32
    tampered_path.write_bytes(canonical_json_bytes(tampered) + b"\n")
    with pytest.raises(SessionRunConflict):
        tampered_store.bind(SESSION1, CHK1, RUN1)
    assert record["binding_record_digest"] != tampered["binding_record_digest"]


def test_invalid_inputs_busy_limits_and_rollback(tmp_path, monkeypatch):
    with pytest.raises(SessionRunInvalid):
        SessionRunBindingStore("relative", SCOPE)
    with pytest.raises(SessionRunInvalid):
        SessionRunBindingStore(tmp_path, "not-a-digest")
    with pytest.raises(SessionRunInvalid):
        SessionRunBindingStore(tmp_path / "x", SCOPE, provenance="bad\nprov")

    workspace = _workspace(tmp_path)
    store = _setup(workspace)
    for args in (
        ("sess-not-uuid", CHK1, RUN1),
        (SESSION1, "chk-not-uuid", RUN1),
        (SESSION1, CHK1, "run\nbad"),
        (SESSION1, CHK1, " run-1"),
    ):
        with pytest.raises(SessionRunInvalid):
            store.bind(*args)
    with pytest.raises(SessionRunInvalid):
        store.get("bad\nrun")

    store.bind(SESSION1, CHK1, RUN1)
    path = store.bindings_path
    raw = path.read_bytes()
    lock_fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(SessionRunBusy):
            store.get(RUN1)
        with pytest.raises(SessionRunBusy):
            store.bind(SESSION1, CHK1, RUN1)
        assert store.verify(SESSION1, CHK1, RUN1)["verdict"] == (
            session_run.VERDICT_INDETERMINATE
        )
    finally:
        os.close(lock_fd)
    assert path.read_bytes() == raw

    # Record limit leaves the original record intact.
    _setup(workspace, run=RUN2, register_descriptor=True)
    with monkeypatch.context() as patch:
        patch.setattr(session_run, "MAX_RECORDS", 1)
        with pytest.raises(SessionRunLimit):
            store.bind(SESSION1, CHK1, RUN2)
    assert path.read_bytes() == raw

    # Short write rolls back and does not append a partial record.
    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[: max(1, len(data) // 2)])

    with monkeypatch.context() as patch:
        patch.setattr(session_run.os, "write", short_write)
        with pytest.raises(OSError):
            store.bind(SESSION1, CHK1, RUN2)
    assert path.read_bytes() == raw
    assert store.get(RUN2) is None

    # Sidecar safety: file permissions and unsupported scope path.
    path.chmod(0o644)
    with pytest.raises(SessionRunCorrupt):
        store.get(RUN1)
    empty = _workspace(tmp_path, "empty")
    assert SessionRunBindingStore(empty, SCOPE).get(RUN1) is None
    assert not (empty / "run-state").exists()
    with pytest.raises(SessionRunCorrupt):
        SessionRunBindingStore(tmp_path / "absent", SCOPE).get(RUN1)


def test_fork_cannot_reuse_origin_run(tmp_path):
    workspace = _workspace(tmp_path)
    bindings = _setup(workspace)
    original = bindings.bind(SESSION1, CHK1, RUN1)
    raw = bindings.bindings_path.read_bytes()
    sessions = SessionStore(workspace, provenance="synthetic")
    sessions.fork_session(SESSION1, CHK1, SESSION2)
    sessions.create_checkpoint(SESSION2, CHK2, workspace_snapshot=SNAP)
    sessions.plan_restore(SESSION2, CHK2)
    assert bindings.verify(SESSION2, CHK2, RUN1)["verdict"] == session_run.VERDICT_FAIL
    with pytest.raises(SessionRunConflict):
        bindings.bind(SESSION2, CHK2, RUN1)
    assert bindings.bindings_path.read_bytes() == raw
    assert bindings.verify(SESSION1, CHK1, RUN1)["record"] == original
