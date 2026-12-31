"""Fault-injection coverage for the M4 Run sidecar persistence boundaries.

Covers short writes and fsync failures with rollback, subprocess crash windows
around bind/descriptor/intent/send_event/terminal_event, half-line/truncated
chains, real multiprocess concurrent commits, interleaved readers/writers and
cross-sidecar fail-closed cascades. No model, network or real user state is
touched; every case uses its own ``tmp_path``.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from molt import run_binding, run_descriptor, run_intent
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.run_binding import (
    BINDINGS_NAME,
    STATE_NAME,
    VERDICT_FAIL,
    VERDICT_INDETERMINATE,
    VERDICT_PASS,
    RunBindingBusy,
    RunBindingCorrupt,
    RunBindingStore,
)
from molt.run_descriptor import (
    DESCRIPTORS_NAME,
    REASON_BINDING_MISMATCH,
    REASON_BINDINGS_CORRUPT,
    REASON_DESCRIPTOR_NOT_FOUND,
    REASON_DESCRIPTORS_CORRUPT,
    STATUS_AVAILABLE,
    STATUS_INDETERMINATE,
    STATUS_UNAVAILABLE,
    ExecutionDescriptorStore,
    RunDescriptorCorrupt,
)
from molt.run_intent import (
    DISPATCH_STATUS_POSSIBLY_SENT,
    DISPATCH_STATUS_UNKNOWN,
    EVENTS_NAME,
    INPUT_STATUS_AVAILABLE,
    INPUT_STATUS_INDETERMINATE,
    INPUT_STATUS_UNAVAILABLE,
    INTENTS_NAME,
    REASON_DISPATCH_INTENT_PENDING,
    REASON_DISPATCH_NOT_AUTHORIZED,
    REASON_INTENT_EXISTS,
    REASON_INTENT_STORE_CORRUPT,
    REASON_STORE_BUSY,
    RUN_STATUS_UNKNOWN,
    DispatchIntentStore,
    IntentCreation,
    RunIntentConflict,
    RunIntentCorrupt,
    RunIntentInvalid,
    RunIntentNotReady,
    derive_dispatch_request_id,
)
from molt.run_reference import SnapshotReferenceManager

SCOPE = "sha256:" + "11" * 32
SNAP = "sha256:" + "22" * 32
SNAP2 = "sha256:" + "33" * 32
CONTENT = "sha256:" + "44" * 32
CONTENT2 = "sha256:" + "55" * 32
CONFIG_DIGEST = "sha256:" + "66" * 32
EXEC_DIGEST = "sha256:" + "77" * 32

REPO_ROOT = Path(__file__).resolve().parents[1]
FAULTS = ("short", "enospc", "fsync_data", "fsync_dir")
CORRUPT_PAYLOADS = (
    pytest.param(b'{"format":', id="partial-no-newline"),
    pytest.param(b'{"broken":\n', id="bad-json"),
)


def _digest(label: str) -> str:
    return "sha256:" + sha256_bytes(label.encode("utf-8"))


def _binding_store(workspace, *, scope=SCOPE):
    return RunBindingStore(workspace, scope=scope, provenance="synthetic")


def _descriptor_store(workspace, *, scope=SCOPE):
    return ExecutionDescriptorStore(workspace, scope=scope, provenance="synthetic")


def _intent_store(workspace, *, scope=SCOPE):
    return DispatchIntentStore(workspace, scope=scope, provenance="synthetic")


def _bind(
    workspace,
    run_id="run-1",
    *,
    snapshot=SNAP,
    generation=1,
    content_digest=CONTENT,
):
    return _binding_store(workspace).bind(
        run_id,
        snapshot=snapshot,
        generation=generation,
        content_digest=content_digest,
    )


def _valid_inputs():
    return {
        "config_ref": {
            "kind": "local_file",
            "source": "configs/agent.yaml",
            "content_digest": CONFIG_DIGEST,
        },
        "executor": {
            "identity": "harness-a",
            "version": "1.0.0",
            "artifact_digest": EXEC_DIGEST,
        },
        "adapter": {"revision": "adapter-rev-1", "artifact_digest": EXEC_DIGEST},
        "model": None,
        "provider": None,
    }


def _register(workspace, run_id="run-1", **overrides):
    inputs = {**_valid_inputs(), **overrides}
    return _descriptor_store(workspace).register(run_id, **inputs)


def _ready(
    workspace,
    run_id="run-1",
    *,
    snapshot=SNAP,
    generation=1,
    content_digest=CONTENT,
):
    binding = _bind(
        workspace,
        run_id,
        snapshot=snapshot,
        generation=generation,
        content_digest=content_digest,
    )
    descriptor = _register(workspace, run_id)
    return binding, descriptor


def _ready_with_progress(workspace, run_id="run-1"):
    binding, descriptor = _ready(workspace, run_id)
    store = _intent_store(workspace)
    creation = store.create_intent(run_id)
    assert creation.created is True
    assert creation.handle is not None
    send_event = store.mark_send_started(creation.handle)
    assert send_event["event"] == "send_started"
    return binding, descriptor, creation, send_event


def _tree_fingerprint(root: Path) -> dict[str, tuple]:
    state: dict[str, tuple] = {
        ".": ("dir", stat.S_IMODE(os.lstat(root).st_mode)),
    }
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            state[relative] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            state[relative] = ("dir", stat.S_IMODE(info.st_mode))
        else:
            state[relative] = ("file", stat.S_IMODE(info.st_mode), path.read_bytes())
    return state


def _assert_chain(records: list[dict]) -> None:
    prev = None
    for seq, record in enumerate(records, 1):
        assert record["seq"] == seq
        assert record["prev"] == prev
        prev = sha256_bytes(canonical_json_bytes(record) + b"\n")


@contextmanager
def _inject_write_fault(monkeypatch, module, mode: str):
    if mode in ("short", "enospc"):
        real_write = os.write

        if mode == "short":

            def failing_write(fd, data):
                return real_write(fd, data[: max(1, len(data) // 2)])

        else:

            def failing_write(fd, data):
                raise OSError(errno.ENOSPC, "No space left on device")

        with monkeypatch.context() as patch:
            patch.setattr(module.os, "write", failing_write)
            yield
    elif mode in ("fsync_data", "fsync_dir"):
        target_call = 1 if mode == "fsync_data" else 2
        calls = {"count": 0}

        def failing_fsync(fd):
            calls["count"] += 1
            if calls["count"] == target_call:
                raise OSError(errno.EIO, "injected fsync failure")
            os.fsync(fd)

        with monkeypatch.context() as patch:
            patch.setattr(module, "_fsync", failing_fsync)
            yield
    else:  # pragma: no cover - parametrization guard
        raise AssertionError(f"unknown fault mode {mode}")


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    root = str(REPO_ROOT)
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = root if not existing else root + os.pathsep + existing
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_child(code: str, *args, expected: int = 0) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, "-c", code, *[str(arg) for arg in args]],
        cwd=REPO_ROOT,
        env=_child_env(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != expected:
        raise AssertionError(
            f"child exit {proc.returncode} != {expected}; "
            f"stdout={proc.stdout!r} stderr={proc.stderr!r}",
        )
    return proc


# ---------------------------------------------------------------- write faults


@pytest.mark.parametrize("fault", FAULTS)
def test_binding_append_fault_rolls_back_and_fresh_file_retries(
    tmp_path, monkeypatch, fault,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first = _bind(workspace, "run-1")
    store = _binding_store(workspace)
    path = store.bindings_path
    raw_before = path.read_bytes()

    with _inject_write_fault(monkeypatch, run_binding, fault):
        with pytest.raises(OSError):
            _bind(workspace, "run-2", snapshot=SNAP2, content_digest=CONTENT2)

    assert path.read_bytes() == raw_before
    assert store.get("run-1") == first
    assert store.get("run-2") is None
    second = _bind(workspace, "run-2", snapshot=SNAP2, content_digest=CONTENT2)
    assert second["seq"] == 2
    assert store.get("run-2") == second

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    sidecar = fresh / STATE_NAME
    sidecar.mkdir(mode=0o700)
    sidecar.chmod(0o700)
    fresh_store = _binding_store(fresh)
    fresh_path = fresh / STATE_NAME / BINDINGS_NAME

    with _inject_write_fault(monkeypatch, run_binding, fault):
        with pytest.raises(OSError):
            _bind(fresh, "run-1")

    assert fresh_path.exists()
    assert fresh_path.read_bytes() == b""
    assert stat.S_IMODE(fresh_path.stat().st_mode) == 0o600
    assert fresh_store.get("run-1") is None
    created = _bind(fresh, "run-1")
    assert created["seq"] == 1
    assert created["prev"] is None
    assert fresh_store.get("run-1") == created


@pytest.mark.parametrize("fault", FAULTS)
def test_descriptor_append_fault_rolls_back_and_fresh_file_retries(
    tmp_path, monkeypatch, fault,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _bind(workspace, "run-1")
    _bind(workspace, "run-2", snapshot=SNAP2, content_digest=CONTENT2)
    store = _descriptor_store(workspace)
    first = store.register("run-1", **_valid_inputs())
    path = store.descriptors_path
    raw_before = path.read_bytes()

    with _inject_write_fault(monkeypatch, run_descriptor, fault):
        with pytest.raises(OSError):
            store.register("run-2", **_valid_inputs())

    assert path.read_bytes() == raw_before
    assert store.get("run-1") == first
    assert store.get("run-2") is None
    second = store.register("run-2", **_valid_inputs())
    assert second["seq"] == 2
    assert store.get("run-2") == second

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _bind(fresh, "run-1")
    fresh_store = _descriptor_store(fresh)
    fresh_path = fresh / STATE_NAME / DESCRIPTORS_NAME

    with _inject_write_fault(monkeypatch, run_descriptor, fault):
        with pytest.raises(OSError):
            fresh_store.register("run-1", **_valid_inputs())

    assert fresh_path.exists()
    assert fresh_path.read_bytes() == b""
    assert stat.S_IMODE(fresh_path.stat().st_mode) == 0o600
    assert fresh_store.get("run-1") is None
    evaluation = fresh_store.evaluate("run-1")
    assert evaluation["input_status"] == STATUS_UNAVAILABLE
    assert evaluation["issues"] == [
        {"category": "descriptor", "reason_code": REASON_DESCRIPTOR_NOT_FOUND},
    ]
    created = fresh_store.register("run-1", **_valid_inputs())
    assert created["seq"] == 1
    assert created["prev"] is None
    assert fresh_store.get("run-1") == created


@pytest.mark.parametrize("fault", FAULTS)
def test_intent_create_fault_rolls_back_and_fresh_file_retries(
    tmp_path, monkeypatch, fault,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ready(workspace, "run-1")
    _ready(workspace, "run-2", snapshot=SNAP2, content_digest=CONTENT2)
    store = _intent_store(workspace)
    first = store.create_intent("run-1")
    path = store.intents_path
    raw_before = path.read_bytes()

    with _inject_write_fault(monkeypatch, run_intent, fault):
        with pytest.raises(OSError):
            store.create_intent("run-2")

    assert path.read_bytes() == raw_before
    assert store.get_intent("run-1") == first.record
    assert store.get_intent("run-2") is None
    second = store.create_intent("run-2")
    assert second.created is True
    assert second.handle is not None
    assert second.record["seq"] == 2
    assert store.get_intent("run-2") == second.record

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _ready(fresh, "run-1")
    fresh_store = _intent_store(fresh)
    fresh_path = fresh / STATE_NAME / INTENTS_NAME

    with _inject_write_fault(monkeypatch, run_intent, fault):
        with pytest.raises(OSError):
            fresh_store.create_intent("run-1")

    assert fresh_path.exists()
    assert fresh_path.read_bytes() == b""
    assert stat.S_IMODE(fresh_path.stat().st_mode) == 0o600
    assert fresh_store.get_intent("run-1") is None
    created = fresh_store.create_intent("run-1")
    assert created.created is True
    assert created.handle is not None
    assert created.record["seq"] == 1
    assert created.record["prev"] is None
    assert fresh_store.get_intent("run-1") == created.record


@pytest.mark.parametrize("fault", FAULTS)
def test_send_started_fault_preserves_handle_and_fresh_file_retries(
    tmp_path, monkeypatch, fault,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ready(workspace, "run-1")
    _ready(workspace, "run-2", snapshot=SNAP2, content_digest=CONTENT2)
    store = _intent_store(workspace)
    handle_one = store.create_intent("run-1").handle
    handle_two = store.create_intent("run-2").handle
    assert handle_one is not None and handle_two is not None
    first_event = store.mark_send_started(handle_two)
    path = store.events_path
    raw_before = path.read_bytes()

    with _inject_write_fault(monkeypatch, run_intent, fault):
        with pytest.raises(OSError):
            store.mark_send_started(handle_one)

    assert path.read_bytes() == raw_before
    assert store.recover("run-2")["events"] == [first_event]
    assert store.recover("run-1")["events"] == []
    event = store.mark_send_started(handle_one)
    assert event["seq"] == 2
    assert event["event"] == "send_started"
    assert store.recover("run-1")["events"] == [event]

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _ready(fresh, "run-1")
    fresh_store = _intent_store(fresh)
    creation = fresh_store.create_intent("run-1")
    assert creation.handle is not None
    fresh_path = fresh_store.events_path

    with _inject_write_fault(monkeypatch, run_intent, fault):
        with pytest.raises(OSError):
            fresh_store.mark_send_started(creation.handle)

    assert fresh_path.exists()
    assert fresh_path.read_bytes() == b""
    assert stat.S_IMODE(fresh_path.stat().st_mode) == 0o600
    view = fresh_store.recover("run-1")
    assert view["events"] == []
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == creation.record["dispatch_request_id"]
    retried = fresh_store.mark_send_started(creation.handle)
    assert retried["seq"] == 1
    assert retried["event"] == "send_started"
    assert fresh_store.recover("run-1")["events"] == [retried]


@pytest.mark.parametrize("fault", FAULTS)
def test_terminal_event_fault_rolls_back_and_fresh_file_retries(
    tmp_path, monkeypatch, fault,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store = _intent_store(workspace)
    creation = store.create_intent("run-1")
    assert creation.handle is not None
    send_event = store.mark_send_started(creation.handle)
    path = store.events_path
    raw_before = path.read_bytes()

    with _inject_write_fault(monkeypatch, run_intent, fault):
        with pytest.raises(OSError):
            store.record_terminal("run-1", "completed")

    assert path.read_bytes() == raw_before
    view = store.recover("run-1")
    assert view["run_status"] == RUN_STATUS_UNKNOWN
    assert view["events"] == [send_event]
    terminal = store.record_terminal("run-1", "completed")
    assert terminal["seq"] == 2
    assert terminal["terminal_status"] == "completed"
    assert store.recover("run-1")["run_status"] == "completed"

    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _ready(fresh, "run-1")
    fresh_store = _intent_store(fresh)
    created = fresh_store.create_intent("run-1")
    assert created.handle is not None
    fresh_path = fresh_store.events_path

    with _inject_write_fault(monkeypatch, run_intent, fault):
        with pytest.raises(OSError):
            fresh_store.record_terminal("run-1", "failed")

    assert fresh_path.exists()
    assert fresh_path.read_bytes() == b""
    assert stat.S_IMODE(fresh_path.stat().st_mode) == 0o600
    fresh_view = fresh_store.recover("run-1")
    assert fresh_view["run_status"] == RUN_STATUS_UNKNOWN
    assert fresh_view["events"] == []
    failed = fresh_store.record_terminal("run-1", "failed")
    assert failed["seq"] == 1
    assert failed["terminal_status"] == "failed"
    assert fresh_store.recover("run-1")["run_status"] == "failed"


# ------------------------------------------------------------ crash windows


def test_crash_after_bind_before_descriptor(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    run_id = "run-crash-bind"
    code = """
import os, sys
from molt.run_binding import RunBindingStore
workspace, scope, run_id, snapshot, content = sys.argv[1:6]
RunBindingStore(workspace, scope=scope, provenance="synthetic").bind(
    run_id, snapshot=snapshot, generation=1, content_digest=content,
)
os._exit(9)
"""
    _run_child(code, workspace, SCOPE, run_id, SNAP, CONTENT, expected=9)

    binding_store = _binding_store(workspace)
    binding = binding_store.get(run_id)
    assert binding is not None
    assert binding["seq"] == 1
    assert binding["prev"] is None
    assert binding["snapshot"] == SNAP
    assert binding["content_digest"] == CONTENT
    assert not (workspace / STATE_NAME / DESCRIPTORS_NAME).exists()
    assert not (workspace / STATE_NAME / INTENTS_NAME).exists()

    descriptor_store = _descriptor_store(workspace)
    evaluation = descriptor_store.evaluate(run_id)
    assert evaluation["input_status"] == STATUS_UNAVAILABLE
    assert evaluation["issues"] == [
        {"category": "descriptor", "reason_code": REASON_DESCRIPTOR_NOT_FOUND},
    ]
    assert evaluation["descriptor"] is None

    intent_store = _intent_store(workspace)
    with pytest.raises(RunIntentNotReady):
        intent_store.create_intent(run_id)
    assert not (workspace / STATE_NAME / INTENTS_NAME).exists()
    assert intent_store.get_intent(run_id) is None

    descriptor = descriptor_store.register(run_id, **_valid_inputs())
    assert descriptor["snapshot"] == SNAP
    assert descriptor_store.evaluate(run_id)["input_status"] == STATUS_AVAILABLE
    creation = intent_store.create_intent(run_id)
    assert creation.created is True
    assert creation.handle is not None
    assert creation.record["dispatch_request_id"] == derive_dispatch_request_id(
        SCOPE, run_id,
    )
    event = intent_store.mark_send_started(creation.handle)
    assert event["event"] == "send_started"


def test_crash_after_create_intent_before_send_started(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    run_id = "run-crash-intent"
    _ready(workspace, run_id)
    code = """
import os, sys
from molt.run_intent import DispatchIntentStore
workspace, scope, run_id = sys.argv[1:4]
store = DispatchIntentStore(workspace, scope=scope, provenance="synthetic")
creation = store.create_intent(run_id)
assert creation.created is True
assert creation.handle is not None
os._exit(9)
"""
    _run_child(code, workspace, SCOPE, run_id, expected=9)
    request_id = derive_dispatch_request_id(SCOPE, run_id)

    store = _intent_store(workspace)
    view = store.recover(run_id)
    assert view["run_status"] == RUN_STATUS_UNKNOWN
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == request_id
    assert view["intent"] is not None
    assert view["intent"]["dispatch_request_id"] == request_id
    assert view["events"] == []
    assert view["dispatch_authorized"] is False
    assert view["execution_proof"] is False
    assert store.intents_path.read_bytes().count(b"\n") == 1
    assert not store.events_path.exists()

    repeat = store.create_intent(run_id)
    assert repeat.created is False
    assert repeat.handle is None
    assert repeat.record["dispatch_request_id"] == request_id
    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(repeat.handle)
    ready = store.evaluate_dispatch_ready(run_id)
    assert ready["ready"] is False
    assert ready["intent_creation_ready"] is False
    assert ready["intent_exists"] is True
    assert any(issue["reason_code"] == REASON_INTENT_EXISTS for issue in ready["reasons"])


def test_crash_after_send_started_then_terminal_completed(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    run_id = "run-crash-send"
    _ready(workspace, run_id)
    code = """
import os, sys
from molt.run_intent import DispatchIntentStore
workspace, scope, run_id = sys.argv[1:4]
store = DispatchIntentStore(workspace, scope=scope, provenance="synthetic")
creation = store.create_intent(run_id)
assert creation.handle is not None
event = store.mark_send_started(creation.handle)
assert event["event"] == "send_started"
os._exit(9)
"""
    _run_child(code, workspace, SCOPE, run_id, expected=9)
    request_id = derive_dispatch_request_id(SCOPE, run_id)

    store = _intent_store(workspace)
    view = store.recover(run_id)
    assert view["run_status"] == RUN_STATUS_UNKNOWN
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == request_id
    assert len(view["events"]) == 1
    assert view["events"][0]["event"] == "send_started"

    terminal = store.record_terminal(run_id, "completed")
    assert terminal["event"] == "terminal_recorded"
    assert terminal["terminal_status"] == "completed"
    final = _intent_store(workspace).recover(run_id)
    assert final["run_status"] == "completed"
    assert final["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert final["dispatch_request_id"] == request_id
    assert len(final["events"]) == 2


def test_crash_after_terminal_failed_preserves_failed_status(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    run_id = "run-crash-failed"
    _ready(workspace, run_id)
    code = """
import os, sys
from molt.run_intent import DispatchIntentStore
workspace, scope, run_id = sys.argv[1:4]
store = DispatchIntentStore(workspace, scope=scope, provenance="synthetic")
creation = store.create_intent(run_id)
assert creation.created is True
event = store.record_terminal(run_id, "failed")
assert event["terminal_status"] == "failed"
os._exit(9)
"""
    _run_child(code, workspace, SCOPE, run_id, expected=9)
    request_id = derive_dispatch_request_id(SCOPE, run_id)

    store = _intent_store(workspace)
    view = store.recover(run_id)
    assert view["run_status"] == "failed"
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == request_id
    assert len(view["events"]) == 1
    assert view["events"][0]["terminal_status"] == "failed"
    ready = store.evaluate_dispatch_ready(run_id)
    assert ready["ready"] is False
    assert ready["intent_creation_ready"] is False
    assert ready["terminal_status"] == "failed"
    with pytest.raises(RunIntentConflict):
        store.create_intent(run_id)


# ---------------------------------------------------------- half-line corruption


@pytest.mark.parametrize("payload", CORRUPT_PAYLOADS)
@pytest.mark.parametrize("target", ("bindings", "descriptors", "intents", "events"))
def test_half_line_corruption_fails_closed(tmp_path, target, payload):
    workspace = tmp_path / target
    workspace.mkdir()
    binding, descriptor, creation, send_event = _ready_with_progress(workspace)
    request_id = creation.record["dispatch_request_id"]
    paths = {
        "bindings": workspace / STATE_NAME / BINDINGS_NAME,
        "descriptors": workspace / STATE_NAME / DESCRIPTORS_NAME,
        "intents": workspace / STATE_NAME / INTENTS_NAME,
        "events": workspace / STATE_NAME / EVENTS_NAME,
    }
    target_path = paths[target]
    target_path.write_bytes(target_path.read_bytes() + payload)
    target_path.chmod(0o600)
    before = _tree_fingerprint(workspace)

    reference = SnapshotReferenceManager(workspace, SCOPE)
    descriptor_store = _descriptor_store(workspace)
    intent_store = _intent_store(workspace)

    if target == "bindings":
        with pytest.raises(RunBindingCorrupt):
            _binding_store(workspace).list_bindings()
        with pytest.raises(RunBindingCorrupt):
            _binding_store(workspace).get("run-1")
        result = _binding_store(workspace).verify(
            "run-1",
            content_digest=CONTENT,
            snapshot=SNAP,
            snapshot_committed=True,
        )
        assert result["verdict"] == VERDICT_FAIL
        assert result["reason_code"] == REASON_BINDINGS_CORRUPT
        assert result["binding"] is None
        lookup = reference.lookup(SNAP)
        assert lookup["status"] == "indeterminate"
        assert lookup["reason_code"] == REASON_BINDINGS_CORRUPT
        with pytest.raises(RunBindingCorrupt):
            reference.protected_snapshots()
        with pytest.raises(RunBindingCorrupt):
            reference.references_for(SNAP)
        evaluation = descriptor_store.evaluate("run-1")
        assert evaluation["input_status"] == STATUS_INDETERMINATE
        assert evaluation["issues"] == [
            {"category": "store", "reason_code": REASON_BINDINGS_CORRUPT},
        ]
        with pytest.raises(RunDescriptorCorrupt):
            descriptor_store.list_descriptors()
        with pytest.raises(RunIntentCorrupt):
            intent_store.get_intent("run-1")
        with pytest.raises(RunIntentCorrupt):
            intent_store.create_intent("run-1")
        view = intent_store.recover("run-1")
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_INDETERMINATE
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
        assert view["dispatch_request_id"] == request_id
        assert view["intent"] == creation.record
        assert view["events"] == [send_event]
        assert any(
            issue["reason_code"] == REASON_BINDINGS_CORRUPT
            for issue in view["issues"]
        )
    elif target == "descriptors":
        assert reference.lookup(SNAP)["status"] == "referenced"
        with pytest.raises(RunDescriptorCorrupt):
            descriptor_store.list_descriptors()
        with pytest.raises(RunDescriptorCorrupt):
            descriptor_store.get("run-1")
        evaluation = descriptor_store.evaluate("run-1")
        assert evaluation["input_status"] == STATUS_INDETERMINATE
        assert evaluation["issues"] == [
            {"category": "store", "reason_code": REASON_DESCRIPTORS_CORRUPT},
        ]
        with pytest.raises(RunIntentCorrupt):
            intent_store.get_intent("run-1")
        with pytest.raises(RunIntentCorrupt):
            intent_store.create_intent("run-1")
        view = intent_store.recover("run-1")
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_INDETERMINATE
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
        assert view["dispatch_request_id"] == request_id
        assert view["intent"] == creation.record
        assert view["events"] == [send_event]
        assert any(
            issue["reason_code"] == REASON_DESCRIPTORS_CORRUPT
            for issue in view["issues"]
        )
    elif target == "intents":
        assert reference.lookup(SNAP)["status"] == "referenced"
        assert descriptor_store.evaluate("run-1")["input_status"] == STATUS_AVAILABLE
        with pytest.raises(RunIntentCorrupt):
            intent_store.list_intents()
        with pytest.raises(RunIntentCorrupt):
            intent_store.get_intent("run-1")
        with pytest.raises(RunIntentCorrupt):
            intent_store.create_intent("run-1")
        with pytest.raises(RunIntentCorrupt):
            intent_store.record_terminal("run-1", "completed")
        view = intent_store.recover("run-1")
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_INDETERMINATE
        assert view["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
        assert view["dispatch_request_id"] is None
        assert view["intent"] is None
        assert view["events"] == []
        assert any(
            issue["reason_code"] == REASON_INTENT_STORE_CORRUPT
            for issue in view["issues"]
        )
        ready = intent_store.evaluate_dispatch_ready("run-1")
        assert ready["ready"] is False
        assert ready["intent_creation_ready"] is False
        assert any(
            issue["reason_code"] == REASON_INTENT_STORE_CORRUPT
            for issue in ready["reasons"]
        )
    else:
        assert reference.lookup(SNAP)["status"] == "referenced"
        assert descriptor_store.evaluate("run-1")["input_status"] == STATUS_AVAILABLE
        with pytest.raises(RunIntentCorrupt):
            intent_store.list_intents()
        with pytest.raises(RunIntentCorrupt):
            intent_store.get_intent("run-1")
        with pytest.raises(RunIntentCorrupt):
            intent_store.create_intent("run-1")
        with pytest.raises(RunIntentCorrupt):
            intent_store.record_terminal("run-1", "completed")
        view = intent_store.recover("run-1")
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_INDETERMINATE
        assert view["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
        assert view["dispatch_request_id"] is None
        assert view["intent"] is None
        assert view["events"] == []
        assert any(
            issue["reason_code"] == REASON_INTENT_STORE_CORRUPT
            for issue in view["issues"]
        )

    assert _tree_fingerprint(workspace) == before
    assert binding["run_id"] == "run-1"
    assert descriptor["run_id"] == "run-1"


@pytest.mark.parametrize("payload", CORRUPT_PAYLOADS)
@pytest.mark.parametrize("target", ("bindings", "descriptors"))
def test_terminal_preserved_when_bindings_or_descriptors_half_line_corrupt(
    tmp_path, target, payload,
):
    workspace = tmp_path / f"terminal-{target}"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store = _intent_store(workspace)
    creation = store.create_intent("run-1")
    assert creation.handle is not None
    store.mark_send_started(creation.handle)
    terminal = store.record_terminal("run-1", "completed")
    request_id = creation.record["dispatch_request_id"]

    paths = {
        "bindings": workspace / STATE_NAME / BINDINGS_NAME,
        "descriptors": workspace / STATE_NAME / DESCRIPTORS_NAME,
    }
    path = paths[target]
    path.write_bytes(path.read_bytes() + payload)
    path.chmod(0o600)
    before = _tree_fingerprint(workspace)

    view = _intent_store(workspace).recover("run-1")
    assert view["run_status"] == "completed"
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == request_id
    assert view["intent"] == creation.record
    assert len(view["events"]) == 2
    assert view["events"][1] == terminal
    assert view["input_status"] == INPUT_STATUS_INDETERMINATE
    expected_reason = (
        REASON_BINDINGS_CORRUPT if target == "bindings" else REASON_DESCRIPTORS_CORRUPT
    )
    assert any(issue["reason_code"] == expected_reason for issue in view["issues"])
    assert _tree_fingerprint(workspace) == before


# ------------------------------------------------------- multiprocess commits


_MULTIPROC_CHILD = """
import json, os, sys, time
from pathlib import Path
from molt.run_binding import RunBindingBusy, RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.run_intent import DispatchIntentStore

workspace, scope, run_id, snapshot, content, barrier_dir, index, count = sys.argv[1:9]
barrier = Path(barrier_dir)
(barrier / ("ready-" + index)).write_text("1", encoding="utf-8")
deadline = time.monotonic() + 10.0
while True:
    if all((barrier / ("ready-" + str(i))).exists() for i in range(int(count))):
        break
    if time.monotonic() > deadline:
        raise SystemExit("barrier timeout")
    time.sleep(0.005)

def call(fn):
    for _ in range(2000):
        try:
            return fn()
        except RunBindingBusy:
            time.sleep(0.001)
    raise SystemExit("busy retry exhausted")

binding = call(lambda: RunBindingStore(workspace, scope=scope, provenance="synthetic").bind(
    run_id, snapshot=snapshot, generation=1, content_digest=content,
))
inputs = {
    "config_ref": {
        "kind": "local_file",
        "source": "configs/agent.yaml",
        "content_digest": content,
    },
    "executor": {
        "identity": "harness-a",
        "version": "1.0.0",
        "artifact_digest": "sha256:" + "77" * 32,
    },
    "adapter": {"revision": "adapter-rev-1", "artifact_digest": "sha256:" + "77" * 32},
    "model": None,
    "provider": None,
}
descriptor = call(lambda: ExecutionDescriptorStore(
    workspace, scope=scope, provenance="synthetic",
).register(run_id, **inputs))
creation = call(lambda: DispatchIntentStore(
    workspace, scope=scope, provenance="synthetic",
).create_intent(run_id))
print(json.dumps({
    "run_id": run_id,
    "binding_seq": binding["seq"],
    "descriptor_seq": descriptor["seq"],
    "intent_seq": creation.record["seq"],
    "request_id": creation.record["dispatch_request_id"],
    "created": creation.created,
}), flush=True)
"""


def test_multiprocess_bind_descriptor_intent_no_lost_updates(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    count = 4
    runs = []
    for index in range(count):
        run_id = f"run-mp-{index}"
        runs.append((run_id, _digest("snap-" + run_id), _digest("content-" + run_id)))

    processes = []
    for index, (run_id, snapshot, content) in enumerate(runs):
        proc = subprocess.Popen(
            [
                sys.executable, "-c", _MULTIPROC_CHILD,
                str(workspace), SCOPE, run_id, snapshot, content,
                str(barrier), str(index), str(count),
            ],
            cwd=REPO_ROOT,
            env=_child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        processes.append((proc, run_id))

    outputs = []
    for proc, run_id in processes:
        try:
            stdout, stderr = proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise AssertionError(f"child {run_id} timed out") from None
        assert proc.returncode == 0, (
            f"{run_id}: rc={proc.returncode} stdout={stdout!r} stderr={stderr!r}"
        )
        lines = [line for line in stdout.splitlines() if line.strip()]
        assert lines, f"{run_id}: no output"
        outputs.append(json.loads(lines[-1]))

    binding_store = _binding_store(workspace)
    bindings = binding_store.list_bindings()
    assert len(bindings) == count
    _assert_chain(bindings)
    assert {item["run_id"] for item in bindings} == {item[0] for item in runs}

    descriptor_store = _descriptor_store(workspace)
    descriptors = descriptor_store.list_descriptors()
    assert len(descriptors) == count
    _assert_chain(descriptors)
    assert {item["run_id"] for item in descriptors} == {item[0] for item in runs}

    intent_store = _intent_store(workspace)
    intents = intent_store.list_intents()
    assert len(intents) == count
    _assert_chain(intents)
    assert {item["run_id"] for item in intents} == {item[0] for item in runs}
    request_ids = {item["dispatch_request_id"] for item in intents}
    assert len(request_ids) == count

    by_run = {item["run_id"]: item for item in outputs}
    for run_id, snapshot, content in runs:
        assert binding_store.get(run_id)["snapshot"] == snapshot
        assert descriptor_store.get(run_id)["snapshot"] == snapshot
        record = intent_store.get_intent(run_id)
        expected_id = derive_dispatch_request_id(SCOPE, run_id)
        assert record["dispatch_request_id"] == expected_id
        assert expected_id in request_ids
        assert by_run[run_id]["run_id"] == run_id
        assert by_run[run_id]["created"] is True
        assert by_run[run_id]["request_id"] == expected_id
        verify = binding_store.verify(
            run_id,
            content_digest=content,
            snapshot=snapshot,
            snapshot_committed=True,
        )
        assert verify["verdict"] == VERDICT_PASS
        ready = intent_store.evaluate_dispatch_ready(run_id)
        assert ready["ready"] is False
        assert ready["intent_creation_ready"] is False
        assert ready["intent_exists"] is True
        assert ready["input_status"] == INPUT_STATUS_AVAILABLE
        assert SnapshotReferenceManager(workspace, SCOPE).lookup(snapshot)[
            "status"
        ] == "referenced"

    for name in (BINDINGS_NAME, DESCRIPTORS_NAME, INTENTS_NAME):
        raw = (workspace / STATE_NAME / name).read_bytes()
        assert raw.count(b"\n") == count
    assert not (workspace / STATE_NAME / EVENTS_NAME).exists()


# ----------------------------------------------------- interleaved read/write


def test_concurrent_binding_reads_never_observe_partial_views(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = _binding_store(workspace)
    total = 30
    done = threading.Event()
    start = threading.Barrier(2)
    errors: list[BaseException] = []
    reader_stats = {"ok": 0, "busy": 0, "max_seen": 0}

    def writer():
        try:
            start.wait()
            for index in range(1, total + 1):
                run_id = f"run-{index}"
                snapshot = _digest(f"snap-{index}")
                content = _digest(f"content-{index}")
                for _ in range(5000):
                    try:
                        store.bind(
                            run_id,
                            snapshot=snapshot,
                            generation=1,
                            content_digest=content,
                        )
                        break
                    except RunBindingBusy:
                        time.sleep(0.0005)
                else:
                    raise AssertionError("writer busy retry exhausted")
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            errors.append(exc)
        finally:
            done.set()

    def reader():
        try:
            start.wait()
            while True:
                finished = done.is_set()
                try:
                    records = store.list_bindings()
                except RunBindingBusy:
                    reader_stats["busy"] += 1
                    if finished:
                        break
                    time.sleep(0.0005)
                    continue
                reader_stats["ok"] += 1
                _assert_chain(records)
                assert len(records) >= reader_stats["max_seen"]
                reader_stats["max_seen"] = len(records)
                if records:
                    last = records[-1]
                    try:
                        got = store.get(last["run_id"])
                    except RunBindingBusy:
                        reader_stats["busy"] += 1
                    else:
                        assert got == last
                verify = store.verify(
                    "run-1",
                    content_digest=_digest("content-1"),
                    snapshot=_digest("snap-1"),
                    snapshot_committed=True,
                )
                assert verify["verdict"] in (VERDICT_PASS, VERDICT_INDETERMINATE)
                assert verify["reason_code"] in (
                    "ALL_CHECKS_PASSED",
                    "BINDING_NOT_FOUND",
                    REASON_STORE_BUSY,
                )
                lookup = SnapshotReferenceManager(workspace, SCOPE).lookup(
                    _digest("snap-1"),
                )
                assert lookup["status"] in ("referenced", "unreferenced", "indeterminate")
                if lookup["status"] == "indeterminate":
                    assert lookup["reason_code"] == REASON_STORE_BUSY
                if finished:
                    break
                time.sleep(0.0005)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            errors.append(exc)

    writer_thread = threading.Thread(target=writer)
    reader_thread = threading.Thread(target=reader)
    writer_thread.start()
    reader_thread.start()
    writer_thread.join(timeout=30)
    reader_thread.join(timeout=30)
    assert not writer_thread.is_alive()
    assert not reader_thread.is_alive()
    assert not errors
    assert reader_stats["ok"] + reader_stats["busy"] > 0

    final = store.list_bindings()
    assert len(final) == total
    _assert_chain(final)
    for index in range(1, total + 1):
        run_id = f"run-{index}"
        assert store.get(run_id)["seq"] == index
    assert store.bindings_path.read_bytes().count(b"\n") == total


def _assert_recover_invariants(view: dict, run_id: str) -> None:
    request_id = derive_dispatch_request_id(SCOPE, run_id)
    codes = {issue["reason_code"] for issue in view["issues"]}
    assert view["dispatch_authorized"] is False
    assert view["execution_proof"] is False
    if REASON_STORE_BUSY in codes:
        return
    assert view["intent"] is not None
    assert view["dispatch_request_id"] == request_id
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["input_status"] == INPUT_STATUS_AVAILABLE
    assert REASON_BINDINGS_CORRUPT not in codes
    assert REASON_DESCRIPTORS_CORRUPT not in codes
    assert REASON_INTENT_STORE_CORRUPT not in codes
    assert REASON_BINDING_MISMATCH not in codes
    events = view["events"]
    assert len(events) <= 2
    for event in events:
        assert event["run_id"] == run_id
        assert event["dispatch_request_id"] == request_id
    if not events:
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert REASON_DISPATCH_INTENT_PENDING in codes
    elif len(events) == 1:
        assert events[0]["event"] == "send_started"
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert REASON_DISPATCH_INTENT_PENDING in codes
    else:
        assert events[0]["event"] == "send_started"
        assert events[1]["event"] == "terminal_recorded"
        assert events[1]["terminal_status"] == "completed"
        assert view["run_status"] == "completed"


def test_concurrent_event_reads_never_observe_partial_views(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    total = 8
    run_ids = [f"run-{index}" for index in range(1, total + 1)]
    for index, run_id in enumerate(run_ids, 1):
        _ready(
            workspace,
            run_id,
            snapshot=_digest(f"snap-{index}"),
            content_digest=_digest(f"content-{index}"),
        )
    writer_store = _intent_store(workspace)
    handles = {}
    for run_id in run_ids:
        creation = writer_store.create_intent(run_id)
        assert creation.created is True
        assert creation.handle is not None
        handles[run_id] = creation.handle
    reader_store = _intent_store(workspace)
    done = threading.Event()
    start = threading.Barrier(2)
    errors: list[BaseException] = []
    stats = {"ok": 0}

    def retry_busy(fn):
        for _ in range(5000):
            try:
                return fn()
            except RunBindingBusy:
                time.sleep(0.0005)
        raise AssertionError("busy retry exhausted")

    def writer():
        try:
            start.wait()
            for run_id in run_ids:
                handle = handles[run_id]
                event = retry_busy(
                    lambda current=handle: writer_store.mark_send_started(current),
                )
                assert event["event"] == "send_started"
                terminal = retry_busy(
                    lambda current=run_id: writer_store.record_terminal(current, "completed"),
                )
                assert terminal["terminal_status"] == "completed"
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            errors.append(exc)
        finally:
            done.set()

    def reader():
        try:
            start.wait()
            iteration = 0
            while True:
                finished = done.is_set()
                run_id = run_ids[iteration % total]
                try:
                    intents = reader_store.list_intents()
                except RunBindingBusy:
                    stats.setdefault("busy", 0)
                    stats["busy"] += 1
                else:
                    stats["ok"] += 1
                    _assert_chain(intents)
                    assert len(intents) == total
                try:
                    record = reader_store.get_intent(run_id)
                except RunBindingBusy:
                    stats["busy"] = stats.get("busy", 0) + 1
                else:
                    assert record is not None
                    assert record["run_id"] == run_id
                    assert record["dispatch_request_id"] == derive_dispatch_request_id(
                        SCOPE, run_id,
                    )
                view = reader_store.recover(run_id)
                _assert_recover_invariants(view, run_id)
                ready = reader_store.evaluate_dispatch_ready(run_id)
                assert ready["ready"] is False
                assert ready["dispatch_authorized"] is False
                assert ready["execution_proof"] is False
                ready_codes = {issue["reason_code"] for issue in ready["reasons"]}
                if REASON_STORE_BUSY not in ready_codes:
                    assert ready["intent_exists"] is True
                    assert ready["intent_creation_ready"] is False
                    assert ready["input_status"] == INPUT_STATUS_AVAILABLE
                    assert REASON_INTENT_EXISTS in ready_codes
                    assert REASON_DISPATCH_NOT_AUTHORIZED in ready_codes
                    assert ready["terminal_status"] in (None, "completed")
                iteration += 1
                if finished:
                    break
                time.sleep(0.0005)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            errors.append(exc)

    writer_thread = threading.Thread(target=writer)
    reader_thread = threading.Thread(target=reader)
    writer_thread.start()
    reader_thread.start()
    writer_thread.join(timeout=30)
    reader_thread.join(timeout=30)
    assert not writer_thread.is_alive()
    assert not reader_thread.is_alive()
    assert not errors
    assert stats["ok"] + stats.get("busy", 0) > 0

    intents = reader_store.list_intents()
    assert len(intents) == total
    _assert_chain(intents)
    events_path = workspace / STATE_NAME / EVENTS_NAME
    assert events_path.read_bytes().count(b"\n") == total * 2
    for run_id in run_ids:
        view = _intent_store(workspace).recover(run_id)
        assert view["run_status"] == "completed"
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
        assert view["dispatch_request_id"] == derive_dispatch_request_id(SCOPE, run_id)
        assert len(view["events"]) == 2


# ------------------------------------------------------ cross-sidecar cascades


@pytest.mark.parametrize(
    "scenario",
    (
        "bindings-corrupt",
        "bindings-deleted",
        "descriptors-corrupt",
        "descriptors-deleted",
        "events-corrupt",
        "events-deleted",
    ),
)
def test_cross_sidecar_cascade_fails_closed_without_new_writes(tmp_path, scenario):
    workspace = tmp_path / scenario
    workspace.mkdir()
    binding, descriptor, creation, send_event = _ready_with_progress(workspace)
    run_id = "run-1"
    request_id = creation.record["dispatch_request_id"]
    targets = {
        "bindings": workspace / STATE_NAME / BINDINGS_NAME,
        "descriptors": workspace / STATE_NAME / DESCRIPTORS_NAME,
        "events": workspace / STATE_NAME / EVENTS_NAME,
    }
    target_name = scenario.split("-", 1)[0]
    target_path = targets[target_name]
    if scenario.endswith("corrupt"):
        target_path.write_bytes(target_path.read_bytes() + b'{"broken":\n')
        target_path.chmod(0o600)
    else:
        target_path.unlink()
    before = _tree_fingerprint(workspace)

    reference = SnapshotReferenceManager(workspace, SCOPE)
    descriptor_store = _descriptor_store(workspace)
    intent_store = _intent_store(workspace)
    lookup = reference.lookup(SNAP)
    evaluation = descriptor_store.evaluate(run_id)
    create_outcome = None
    create_error = None
    try:
        create_outcome = intent_store.create_intent(run_id)
    except Exception as exc:  # noqa: BLE001 - asserted below per scenario
        create_error = exc
    view = intent_store.recover(run_id)

    if scenario == "bindings-corrupt":
        assert lookup["status"] == "indeterminate"
        assert lookup["reason_code"] == REASON_BINDINGS_CORRUPT
        with pytest.raises(RunBindingCorrupt):
            reference.protected_snapshots()
        with pytest.raises(RunBindingCorrupt):
            reference.references_for(SNAP)
        assert evaluation["input_status"] == STATUS_INDETERMINATE
        assert evaluation["issues"] == [
            {"category": "store", "reason_code": REASON_BINDINGS_CORRUPT},
        ]
        with pytest.raises(RunDescriptorCorrupt):
            descriptor_store.list_descriptors()
        assert create_outcome is None
        assert isinstance(create_error, RunIntentCorrupt)
        assert REASON_BINDINGS_CORRUPT in str(create_error)
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_INDETERMINATE
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
        assert view["dispatch_request_id"] == request_id
        assert view["intent"] == creation.record
        assert view["events"] == [send_event]
        assert any(
            issue["reason_code"] == REASON_BINDINGS_CORRUPT
            for issue in view["issues"]
        )
    elif scenario == "bindings-deleted":
        assert lookup["status"] == "unreferenced"
        assert lookup["reason_code"] == "NO_BINDINGS"
        assert evaluation["input_status"] == STATUS_INDETERMINATE
        assert evaluation["issues"] == [
            {"category": "store", "reason_code": REASON_BINDING_MISMATCH},
        ]
        with pytest.raises(RunDescriptorCorrupt):
            descriptor_store.list_descriptors()
        assert create_outcome is None
        assert isinstance(create_error, RunIntentCorrupt)
        assert REASON_BINDING_MISMATCH in str(create_error)
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_INDETERMINATE
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
        assert view["dispatch_request_id"] == request_id
        assert view["intent"] == creation.record
        assert view["events"] == [send_event]
        assert any(
            issue["reason_code"] == REASON_BINDING_MISMATCH
            for issue in view["issues"]
        )
    elif scenario == "descriptors-corrupt":
        assert lookup["status"] == "referenced"
        assert evaluation["input_status"] == STATUS_INDETERMINATE
        assert evaluation["issues"] == [
            {"category": "store", "reason_code": REASON_DESCRIPTORS_CORRUPT},
        ]
        with pytest.raises(RunDescriptorCorrupt):
            descriptor_store.list_descriptors()
        assert create_outcome is None
        assert isinstance(create_error, RunIntentCorrupt)
        assert REASON_DESCRIPTORS_CORRUPT in str(create_error)
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_INDETERMINATE
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
        assert view["dispatch_request_id"] == request_id
        assert view["intent"] == creation.record
        assert view["events"] == [send_event]
        assert any(
            issue["reason_code"] == REASON_DESCRIPTORS_CORRUPT
            for issue in view["issues"]
        )
    elif scenario == "descriptors-deleted":
        assert lookup["status"] == "referenced"
        assert evaluation["input_status"] == STATUS_UNAVAILABLE
        assert evaluation["issues"] == [
            {"category": "descriptor", "reason_code": REASON_DESCRIPTOR_NOT_FOUND},
        ]
        assert evaluation["descriptor"] is None
        assert descriptor_store.get(run_id) is None
        assert descriptor_store.list_descriptors() == []
        assert create_outcome is None
        assert isinstance(create_error, RunIntentNotReady)
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_UNAVAILABLE
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
        assert view["dispatch_request_id"] == request_id
        assert view["intent"] == creation.record
        assert view["events"] == [send_event]
        assert any(
            issue["reason_code"] == REASON_BINDING_MISMATCH
            for issue in view["issues"]
        )
    elif scenario == "events-corrupt":
        assert lookup["status"] == "referenced"
        assert evaluation["input_status"] == STATUS_AVAILABLE
        with pytest.raises(RunIntentCorrupt):
            intent_store.list_intents()
        with pytest.raises(RunIntentCorrupt):
            intent_store.get_intent(run_id)
        with pytest.raises(RunIntentCorrupt):
            intent_store.record_terminal(run_id, "completed")
        assert create_outcome is None
        assert isinstance(create_error, RunIntentCorrupt)
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_INDETERMINATE
        assert view["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
        assert view["dispatch_request_id"] is None
        assert view["intent"] is None
        assert view["events"] == []
        assert any(
            issue["reason_code"] == REASON_INTENT_STORE_CORRUPT
            for issue in view["issues"]
        )
    else:
        assert scenario == "events-deleted"
        assert lookup["status"] == "referenced"
        assert evaluation["input_status"] == STATUS_AVAILABLE
        assert isinstance(create_outcome, IntentCreation)
        assert create_outcome.created is False
        assert create_outcome.handle is None
        assert create_error is None
        assert create_outcome.record["dispatch_request_id"] == request_id
        assert not (workspace / STATE_NAME / EVENTS_NAME).exists()
        assert view["run_status"] == RUN_STATUS_UNKNOWN
        assert view["input_status"] == INPUT_STATUS_AVAILABLE
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
        assert view["dispatch_request_id"] == request_id
        assert view["intent"] == creation.record
        assert view["events"] == []
        assert any(
            issue["reason_code"] == REASON_DISPATCH_INTENT_PENDING
            for issue in view["issues"]
        )

    assert _tree_fingerprint(workspace) == before
    assert binding["run_id"] == "run-1"
    assert descriptor["run_id"] == "run-1"
