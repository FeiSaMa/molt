from __future__ import annotations

import fcntl
import json
import os
import pickle
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from molt import run_intent
from molt.core.hash import canonical_json_bytes, sha256_bytes, sha256_file
from molt.run_binding import (
    BINDINGS_NAME,
    STATE_NAME,
    RunBindingBusy,
    RunBindingCorrupt,
    RunBindingError,
    RunBindingInvalid,
    RunBindingStore,
)
from molt.run_descriptor import (
    DESCRIPTORS_NAME,
    ExecutionDescriptorStore,
    RunDescriptorConflict,
    RunDescriptorCorrupt,
    RunDescriptorError,
)
from molt.run_intent import (
    DISPATCH_STATUS_NOT_SENT,
    DISPATCH_STATUS_POSSIBLY_SENT,
    DISPATCH_STATUS_UNKNOWN,
    EVENT_FORMAT,
    EVENT_KIND,
    EVENT_SEND_STARTED,
    EVENT_TERMINAL_RECORDED,
    EVENTS_NAME,
    INPUT_STATUS_AVAILABLE,
    INPUT_STATUS_INDETERMINATE,
    INPUT_STATUS_UNAVAILABLE,
    INTENT_FORMAT,
    INTENT_KIND,
    INTENTS_NAME,
    REASON_BINDING_MISMATCH,
    REASON_BINDING_NOT_FOUND,
    REASON_BINDINGS_CORRUPT,
    REASON_DESCRIPTOR_NOT_FOUND,
    REASON_DISPATCH_NOT_AUTHORIZED,
    REASON_DISPATCH_STATUS_UNVERIFIED,
    REASON_INTENT_STORE_CORRUPT,
    REASON_STORE_BUSY,
    RUN_STATUS_BOUND,
    RUN_STATUS_UNKNOWN,
    DispatchIntentStore,
    IntentCreation,
    IntentHandle,
    RunIntentConflict,
    RunIntentCorrupt,
    RunIntentError,
    RunIntentInvalid,
    RunIntentLimit,
    RunIntentNotReady,
    derive_dispatch_request_id,
)

SCOPE = "sha256:" + "11" * 32
SCOPE2 = "sha256:" + "12" * 32
SNAP = "sha256:" + "22" * 32
SNAP2 = "sha256:" + "33" * 32
CONTENT = "sha256:" + "44" * 32
CONTENT2 = "sha256:" + "55" * 32
CONFIG_DIGEST = "sha256:" + "66" * 32
EXEC_DIGEST = "sha256:" + "77" * 32


def _store(workspace, *, scope=SCOPE, provenance="synthetic"):
    return DispatchIntentStore(workspace, scope=scope, provenance=provenance)


def _bind(workspace, run_id="run-1", *, snapshot=SNAP, generation=1,
          content_digest=CONTENT, scope=SCOPE):
    return RunBindingStore(workspace, scope=scope, provenance="synthetic").bind(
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


def _register(workspace, run_id="run-1", *, scope=SCOPE, **overrides):
    inputs = {**_valid_inputs(), **overrides}
    return ExecutionDescriptorStore(
        workspace, scope=scope, provenance="synthetic",
    ).register(run_id, **inputs)


def _ready(workspace, run_id="run-1", *, snapshot=SNAP, generation=1,
           content_digest=CONTENT, scope=SCOPE, **descriptor_overrides):
    binding = _bind(
        workspace, run_id, snapshot=snapshot, generation=generation,
        content_digest=content_digest, scope=scope,
    )
    descriptor = _register(
        workspace, run_id, scope=scope, **descriptor_overrides,
    )
    return binding, descriptor


def _tree_snapshot(root: Path) -> dict:
    state: dict[str, tuple] = {}
    root_info = os.lstat(root)
    state["."] = ("dir", stat.S_IMODE(root_info.st_mode))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for name in dirnames + filenames:
            path = base / name
            rel = path.relative_to(root).as_posix()
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                state[rel] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                state[rel] = ("dir", stat.S_IMODE(info.st_mode))
            elif stat.S_ISREG(info.st_mode):
                state[rel] = (
                    "file",
                    stat.S_IMODE(info.st_mode),
                    info.st_size,
                    info.st_mtime_ns,
                    sha256_file(path),
                )
            else:
                state[rel] = ("other", info.st_mode)
    return state


def _rec_digest(record: dict) -> str:
    return "sha256:" + sha256_bytes(canonical_json_bytes(record) + b"\n")


def _chain(records: list[dict]) -> bytes:
    prev = None
    lines = []
    for index, source in enumerate(records, 1):
        record = dict(source)
        record.setdefault("seq", index)
        record.setdefault("prev", prev)
        line = canonical_json_bytes(record) + b"\n"
        lines.append(line)
        prev = sha256_bytes(line)
    return b"".join(lines)


def _write_raw(path: Path, raw: bytes) -> None:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.parent.chmod(0o700)
    path.write_bytes(raw)
    path.chmod(0o600)


def _event_spec(intent: dict, *, run_id=None, event=EVENT_SEND_STARTED,
                terminal_status=None, intent_digest=None,
                dispatch_request_id=None, scope=SCOPE) -> dict:
    target_run = run_id if run_id is not None else intent["run_id"]
    return {
        "format": EVENT_FORMAT,
        "kind": EVENT_KIND,
        "scope": scope,
        "run_id": target_run,
        "dispatch_request_id": (
            dispatch_request_id
            if dispatch_request_id is not None
            else derive_dispatch_request_id(scope, target_run)
        ),
        "intent_record_digest": (
            intent_digest if intent_digest is not None else _rec_digest(intent)
        ),
        "event": event,
        "terminal_status": terminal_status,
        "created_at": "2026-12-30T00:00:00+00:00",
        "provenance": "synthetic",
    }


def _base_fields(record: dict) -> dict:
    return {key: value for key, value in record.items() if key not in ("seq", "prev")}


def test_create_intent_requires_binding_descriptor_reference_and_input(tmp_path):
    workspace = tmp_path / "empty"
    workspace.mkdir()
    before = _tree_snapshot(workspace)
    with pytest.raises(RunIntentNotReady):
        _store(workspace).create_intent("run-1")
    assert _tree_snapshot(workspace) == before
    assert not (workspace / STATE_NAME).exists()

    # Binding without descriptor is not ready.
    workspace_b = tmp_path / "binding-only"
    workspace_b.mkdir()
    _bind(workspace_b, "run-1")
    before_b = _tree_snapshot(workspace_b)
    with pytest.raises(RunIntentNotReady):
        _store(workspace_b).create_intent("run-1")
    assert _tree_snapshot(workspace_b) == before_b
    assert not (workspace_b / STATE_NAME / INTENTS_NAME).exists()

    # Descriptor input unavailable (mutable config) is not ready.
    workspace_m = tmp_path / "mutable"
    workspace_m.mkdir()
    _bind(workspace_m, "run-1")
    _register(
        workspace_m, "run-1",
        config_ref={"kind": "mutable", "reference": "latest"},
    )
    before_m = _tree_snapshot(workspace_m)
    store_m = _store(workspace_m)
    with pytest.raises(RunIntentNotReady):
        store_m.create_intent("run-1")
    assert _tree_snapshot(workspace_m) == before_m
    assert not store_m.intents_path.exists()
    assert not store_m.events_path.exists()
    assert store_m.get_intent("run-1") is None
    assert store_m.list_intents() == []
    assert store_m.evaluate_dispatch_ready("run-1")["ready"] is False


def test_create_intent_fields_chain_permissions_and_reopen(tmp_path):
    binding, descriptor = _ready(tmp_path, "run-1")
    store = _store(tmp_path)
    creation = store.create_intent("run-1")
    assert isinstance(creation, IntentCreation)
    assert creation.created is True
    assert isinstance(creation.handle, IntentHandle)
    record = creation.record
    assert set(record) == {
        "format", "kind", "scope", "run_id",
        "binding_record_digest", "binding_seq",
        "descriptor_record_digest", "descriptor_seq",
        "snapshot", "generation", "content_digest",
        "dispatch_request_id", "created_at", "provenance", "seq", "prev",
    }
    assert record["format"] == INTENT_FORMAT
    assert record["kind"] == INTENT_KIND
    assert record["scope"] == SCOPE
    assert record["run_id"] == "run-1"
    assert record["binding_record_digest"] == _rec_digest(binding)
    assert record["binding_seq"] == binding["seq"] == 1
    assert record["descriptor_record_digest"] == _rec_digest(descriptor)
    assert record["descriptor_seq"] == descriptor["seq"] == 1
    assert record["snapshot"] == SNAP
    assert record["generation"] == 1
    assert record["content_digest"] == CONTENT
    assert record["dispatch_request_id"] == derive_dispatch_request_id(SCOPE, "run-1")
    assert record["provenance"] == "synthetic"
    assert record["seq"] == 1
    assert record["prev"] is None
    assert datetime.fromisoformat(record["created_at"]).utcoffset() == timedelta(0)
    with pytest.raises(TypeError):
        json.dumps(creation.handle)
    with pytest.raises(TypeError):
        pickle.dumps(creation.handle)

    sidecar = tmp_path / STATE_NAME
    path = sidecar / INTENTS_NAME
    dir_info = sidecar.stat()
    file_info = path.stat()
    assert stat.S_IMODE(dir_info.st_mode) == 0o700
    assert dir_info.st_uid == os.getuid()
    assert stat.S_IMODE(file_info.st_mode) == 0o600
    assert file_info.st_uid == os.getuid()
    assert file_info.st_nlink == 1
    raw = path.read_bytes()
    assert raw == canonical_json_bytes(record) + b"\n"
    assert store.intents_path == path
    assert store.get_intent("run-1") == record
    assert store.list_intents() == [record]

    reopened = _store(tmp_path)
    assert reopened.get_intent("run-1") == record

    _ready(tmp_path, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    second_creation = reopened.create_intent("run-2")
    assert second_creation.created is True
    second = second_creation.record
    assert second["seq"] == 2
    assert second["prev"] == sha256_bytes(raw)
    assert reopened.list_intents() == [record, second]


def test_idempotent_create_returns_no_handle_and_terminal_conflicts(tmp_path):
    _ready(tmp_path, "run-1")
    store = _store(tmp_path)
    first = store.create_intent("run-1")
    path = store.intents_path
    raw_before = path.read_bytes()

    reopened = _store(tmp_path)
    repeat = reopened.create_intent("run-1")
    assert repeat.created is False
    assert repeat.handle is None
    assert repeat.record == first.record
    assert path.read_bytes() == raw_before

    reopened.record_terminal("run-1", "failed")
    with pytest.raises(RunIntentConflict):
        reopened.create_intent("run-1")
    assert path.read_bytes() == raw_before


def test_dispatch_request_id_deterministic_and_distinct(tmp_path):
    one = derive_dispatch_request_id(SCOPE, "run-1")
    assert one == derive_dispatch_request_id(SCOPE, "run-1")
    assert one.startswith("dreq-")
    assert len(one) == len("dreq-") + 64
    assert one != derive_dispatch_request_id(SCOPE, "run-2")
    assert one != derive_dispatch_request_id(SCOPE2, "run-1")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ready(workspace, "run-1")
    _ready(workspace, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    store = _store(workspace)
    record1 = store.create_intent("run-1").record
    record2 = store.create_intent("run-2").record
    assert record1["dispatch_request_id"] == one
    assert record2["dispatch_request_id"] == derive_dispatch_request_id(SCOPE, "run-2")
    assert record1["dispatch_request_id"] != record2["dispatch_request_id"]


def test_concurrent_create_same_run_produces_one_intent(tmp_path):
    _ready(tmp_path, "run-1")

    def attempt(_):
        store = _store(tmp_path)
        try:
            return store.create_intent("run-1")
        except RunBindingBusy:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt, range(6)))
    creations = [result for result in results if result is not None]
    assert creations
    assert sum(1 for result in creations if result.created) == 1
    for result in creations:
        if not result.created:
            assert result.handle is None
    store = _store(tmp_path)
    assert len(store.list_intents()) == 1
    assert store.get_intent("run-1")["run_id"] == "run-1"


def test_send_started_handle_rules_and_events(tmp_path):
    _ready(tmp_path, "run-1")
    store = _store(tmp_path)
    creation = store.create_intent("run-1")
    handle = creation.handle
    assert handle is not None

    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(None)
    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(object())
    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(IntentHandle(object(), "run-1", _rec_digest(creation.record)))

    event = store.mark_send_started(handle)
    assert set(event) == {
        "format", "kind", "scope", "run_id", "dispatch_request_id",
        "intent_record_digest", "event", "terminal_status",
        "created_at", "provenance", "seq", "prev",
    }
    assert event["format"] == EVENT_FORMAT
    assert event["kind"] == EVENT_KIND
    assert event["run_id"] == "run-1"
    assert event["event"] == EVENT_SEND_STARTED
    assert event["terminal_status"] is None
    assert event["dispatch_request_id"] == creation.record["dispatch_request_id"]
    assert event["intent_record_digest"] == _rec_digest(creation.record)
    assert event["seq"] == 1
    assert event["prev"] is None
    path = store.events_path
    assert path.read_bytes() == canonical_json_bytes(event) + b"\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.stat().st_nlink == 1

    # Consumed handle cannot be reused.
    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(handle)

    # A reopened store cannot obtain a handle for the existing intent.
    reopened = _store(tmp_path)
    repeat = reopened.create_intent("run-1")
    assert repeat.created is False
    assert repeat.handle is None
    with pytest.raises(RunIntentInvalid):
        reopened.mark_send_started(None)

    # Old store handle is rejected by a different store instance.
    workspace2 = tmp_path / "workspace2"
    workspace2.mkdir()
    _ready(workspace2, "run-9")
    other_store = _store(workspace2)
    other_handle = other_store.create_intent("run-9").handle
    with pytest.raises(RunIntentInvalid):
        _store(tmp_path).mark_send_started(other_handle)

    # Crash before send_started: recover is unknown/possibly_sent, same id.
    workspace3 = tmp_path / "workspace3"
    workspace3.mkdir()
    _ready(workspace3, "run-crash")
    store3 = _store(workspace3)
    crashed = store3.create_intent("run-crash")
    crashed_id = crashed.record["dispatch_request_id"]
    recovered = _store(workspace3).recover("run-crash")
    assert recovered["run_status"] == RUN_STATUS_UNKNOWN
    assert recovered["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert recovered["dispatch_request_id"] == crashed_id
    assert recovered["intent"] == crashed.record
    assert recovered["events"] == []
    assert recovered["dispatch_authorized"] is False
    assert recovered["execution_proof"] is False
    assert _store(workspace3).evaluate_dispatch_ready("run-crash")["ready"] is False


def test_tampered_handle_fields_are_rejected(tmp_path):
    _ready(tmp_path, "run-1")
    _ready(tmp_path, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    store = _store(tmp_path)
    handle = store.create_intent("run-1").handle
    assert handle is not None
    other_record = store.create_intent("run-2").record
    original_run_id = handle._run_id
    original_digest = handle._record_digest
    other_digest = _rec_digest(other_record)

    # Tamper run_id, record_digest, or both to point at the existing run-2 intent.
    handle._run_id = "run-2"
    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(handle)
    handle._run_id = original_run_id
    handle._record_digest = other_digest
    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(handle)
    handle._run_id = "run-2"
    handle._record_digest = other_digest
    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(handle)
    assert not store.events_path.exists()

    # Restoring the issued fields lets the untouched handle succeed exactly once.
    handle._run_id = original_run_id
    handle._record_digest = original_digest
    event = store.mark_send_started(handle)
    assert event["run_id"] == "run-1"
    assert event["event"] == EVENT_SEND_STARTED
    with pytest.raises(RunIntentInvalid):
        store.mark_send_started(handle)
    assert store.events_path.read_bytes().count(b"\n") == 1
    assert _store(tmp_path).recover("run-2")["events"] == []


def test_mark_send_started_revalidates_and_rejects_without_event(tmp_path):
    _ready(tmp_path, "run-1")
    store = _store(tmp_path)
    handle = store.create_intent("run-1").handle
    # Corrupt the descriptor association after intent creation.
    (tmp_path / STATE_NAME / DESCRIPTORS_NAME).unlink()
    with pytest.raises((RunIntentCorrupt, RunIntentNotReady)):
        store.mark_send_started(handle)
    assert not store.events_path.exists()
    with pytest.raises(RunIntentCorrupt):
        store.get_intent("run-1")

    workspace = tmp_path / "tampered"
    workspace.mkdir()
    binding, _ = _ready(workspace, "run-1")
    store2 = _store(workspace)
    handle2 = store2.create_intent("run-1").handle
    # Tamper the binding file chain.
    path = workspace / STATE_NAME / BINDINGS_NAME
    path.write_bytes(path.read_bytes()[:-1])
    path.chmod(0o600)
    with pytest.raises((RunIntentCorrupt, RunIntentNotReady)):
        store2.mark_send_started(handle2)
    assert not store2.events_path.exists()
    assert binding["run_id"] == "run-1"


def test_record_terminal_rules_and_idempotency(tmp_path):
    _ready(tmp_path, "run-1")
    _ready(tmp_path, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    store = _store(tmp_path)
    with pytest.raises(RunIntentConflict):
        store.record_terminal("run-1", "failed")
    with pytest.raises(RunIntentInvalid):
        store.record_terminal("run-1", "done")

    store.create_intent("run-1")
    with pytest.raises(RunIntentConflict):
        store.record_terminal("run-1", "completed")
    failed = store.record_terminal("run-1", "failed")
    assert failed["event"] == EVENT_TERMINAL_RECORDED
    assert failed["terminal_status"] == "failed"
    assert failed["seq"] == 1
    raw_after_failed = store.events_path.read_bytes()
    repeat = store.record_terminal("run-1", "failed")
    assert repeat == failed
    assert store.events_path.read_bytes() == raw_after_failed
    with pytest.raises(RunIntentConflict):
        store.record_terminal("run-1", "cancelled")
    with pytest.raises(RunIntentConflict):
        store.record_terminal("run-1", "completed")

    # Failed before send_started: an unconsumed handle still cannot send.
    workspace = tmp_path / "unconsumed"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store2 = _store(workspace)
    handle = store2.create_intent("run-1").handle
    store2.record_terminal("run-1", "cancelled")
    with pytest.raises(RunIntentConflict):
        store2.mark_send_started(handle)
    assert store2.events_path.read_bytes().count(b"\n") == 1

    # completed requires send_started first.
    creation2 = store.create_intent("run-2")
    store.mark_send_started(creation2.handle)
    raw_before_completed = store.events_path.read_bytes()
    completed = store.record_terminal("run-2", "completed")
    assert completed["event"] == EVENT_TERMINAL_RECORDED
    assert completed["terminal_status"] == "completed"
    assert completed["seq"] == 3
    last_line = raw_before_completed.split(b"\n")[-2] + b"\n"
    assert completed["prev"] == sha256_bytes(last_line)
    assert store.record_terminal("run-2", "completed") == completed
    with pytest.raises(RunIntentConflict):
        store.create_intent("run-2")


def test_recover_state_dimensions_and_terminal_preservation(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ready(workspace, "run-ready")
    _ready(
        workspace, "run-unavailable",
        snapshot=SNAP2, generation=2, content_digest=CONTENT2,
        config_ref={"kind": "mutable", "reference": "latest"},
    )
    workspace_missing_desc = tmp_path / "missing-desc"
    workspace_missing_desc.mkdir()
    _bind(workspace_missing_desc, "run-1")

    store = _store(workspace)
    ready_view = store.recover("run-ready")
    assert ready_view["run_status"] == RUN_STATUS_UNKNOWN
    assert ready_view["run_status"] != RUN_STATUS_BOUND
    assert ready_view["input_status"] == INPUT_STATUS_AVAILABLE
    assert ready_view["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
    assert ready_view["dispatch_status"] != DISPATCH_STATUS_NOT_SENT
    assert ready_view["dispatch_request_id"] is None
    assert ready_view["intent"] is None
    assert ready_view["events"] == []
    assert ready_view["dispatch_authorized"] is False
    assert ready_view["execution_proof"] is False
    assert any(
        issue["category"] == "dispatch"
        and issue["reason_code"] == REASON_DISPATCH_STATUS_UNVERIFIED
        for issue in ready_view["issues"]
    )
    assert store.status("run-ready") == ready_view

    unavailable = store.recover("run-unavailable")
    assert unavailable["run_status"] == RUN_STATUS_UNKNOWN
    assert unavailable["input_status"] == INPUT_STATUS_UNAVAILABLE
    assert unavailable["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
    assert any(issue["reason_code"] == "CONFIG_MUTABLE" for issue in unavailable["issues"])
    assert any(
        issue["reason_code"] == REASON_DISPATCH_STATUS_UNVERIFIED
        for issue in unavailable["issues"]
    )

    missing_desc = _store(workspace_missing_desc).recover("run-1")
    assert missing_desc["run_status"] == RUN_STATUS_UNKNOWN
    assert missing_desc["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
    assert any(
        issue["reason_code"] == REASON_DESCRIPTOR_NOT_FOUND
        for issue in missing_desc["issues"]
    )
    assert missing_desc["dispatch_authorized"] is False

    missing_binding = _store(workspace).recover("run-absent")
    assert missing_binding["run_status"] == RUN_STATUS_UNKNOWN
    assert missing_binding["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
    assert any(
        issue["reason_code"] == REASON_BINDING_NOT_FOUND
        for issue in missing_binding["issues"]
    )

    # Dispatched completed run keeps terminal and original id.
    workspace_done = tmp_path / "done"
    workspace_done.mkdir()
    _ready(workspace_done, "run-1")
    store_done = _store(workspace_done)
    creation = store_done.create_intent("run-1")
    send = store_done.mark_send_started(creation.handle)
    terminal = store_done.record_terminal("run-1", "completed")
    view = store_done.recover("run-1")
    assert view["run_status"] == "completed"
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == creation.record["dispatch_request_id"]
    assert view["intent"] == creation.record
    assert view["events"] == [send, terminal]
    assert view["dispatch_authorized"] is False
    assert view["execution_proof"] is False

    # Input unavailable does not change the persisted terminal.
    (workspace_done / STATE_NAME / DESCRIPTORS_NAME).unlink()
    after_missing_desc = store_done.recover("run-1")
    assert after_missing_desc["run_status"] == "completed"
    assert after_missing_desc["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert after_missing_desc["dispatch_request_id"] == creation.record["dispatch_request_id"]
    assert after_missing_desc["input_status"] == INPUT_STATUS_UNAVAILABLE

    # Corrupt binding after terminal: terminal and id are still preserved.
    bindings_path = workspace_done / STATE_NAME / BINDINGS_NAME
    bindings_path.write_bytes(b"corrupt\n")
    bindings_path.chmod(0o600)
    after_corrupt = store_done.recover("run-1")
    assert after_corrupt["run_status"] == "completed"
    assert after_corrupt["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert after_corrupt["dispatch_request_id"] == creation.record["dispatch_request_id"]
    assert after_corrupt["input_status"] == INPUT_STATUS_INDETERMINATE
    assert any(
        issue["reason_code"] == REASON_BINDINGS_CORRUPT
        for issue in after_corrupt["issues"]
    )


def test_evaluate_dispatch_ready_and_read_only(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ready(workspace, "run-1")
    _ready(
        workspace, "run-unavailable",
        snapshot=SNAP2, generation=2, content_digest=CONTENT2,
        config_ref={"kind": "mutable", "reference": "latest"},
    )
    store = _store(workspace)
    before = _tree_snapshot(workspace)
    ready = store.evaluate_dispatch_ready("run-1")
    assert ready == {
        "run_id": "run-1",
        "ready": False,
        "intent_creation_ready": True,
        "reasons": [{"category": "dispatch", "reason_code": "DISPATCH_NOT_AUTHORIZED"}],
        "input_status": INPUT_STATUS_AVAILABLE,
        "intent_exists": False,
        "terminal_status": None,
        "dispatch_authorized": False,
        "execution_proof": False,
    }
    unavailable = store.evaluate_dispatch_ready("run-unavailable")
    assert unavailable["ready"] is False
    assert unavailable["intent_creation_ready"] is False
    assert unavailable["input_status"] == INPUT_STATUS_UNAVAILABLE
    assert unavailable["dispatch_authorized"] is False
    assert unavailable["execution_proof"] is False
    assert any(issue["reason_code"] == "CONFIG_MUTABLE" for issue in unavailable["reasons"])
    assert any(
        issue["reason_code"] == REASON_DISPATCH_NOT_AUTHORIZED
        for issue in unavailable["reasons"]
    )
    assert _tree_snapshot(workspace) == before

    creation = store.create_intent("run-1")
    before_intent_eval = _tree_snapshot(workspace)
    after_intent = store.evaluate_dispatch_ready("run-1")
    assert after_intent["ready"] is False
    assert after_intent["intent_creation_ready"] is False
    assert after_intent["intent_exists"] is True
    assert any(issue["reason_code"] == "INTENT_EXISTS" for issue in after_intent["reasons"])
    assert after_intent["dispatch_authorized"] is False
    assert _tree_snapshot(workspace) == before_intent_eval
    store.mark_send_started(creation.handle)
    store.record_terminal("run-1", "completed")
    before_terminal_eval = _tree_snapshot(workspace)
    after_terminal = store.evaluate_dispatch_ready("run-1")
    assert after_terminal["ready"] is False
    assert after_terminal["intent_creation_ready"] is False
    assert after_terminal["terminal_status"] == "completed"
    assert any(
        issue["reason_code"] == "TERMINAL_RECORDED"
        for issue in after_terminal["reasons"]
    )
    assert _tree_snapshot(workspace) == before_terminal_eval


def test_queries_without_run_state_do_not_create_files(tmp_path):
    workspace = tmp_path / "empty"
    workspace.mkdir()
    before = _tree_snapshot(workspace)
    store = _store(workspace)
    assert store.get_intent("run-1") is None
    assert store.list_intents() == []
    view = store.recover("run-1")
    assert view["run_status"] == RUN_STATUS_UNKNOWN
    assert view["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
    assert view["input_status"] == INPUT_STATUS_UNAVAILABLE
    codes = [issue["reason_code"] for issue in view["issues"]]
    assert REASON_DISPATCH_STATUS_UNVERIFIED in codes
    assert len(codes) == len(set(codes))
    ready = store.evaluate_dispatch_ready("run-1")
    assert ready["ready"] is False
    assert ready["intent_creation_ready"] is False
    assert _tree_snapshot(workspace) == before
    assert not (workspace / STATE_NAME).exists()


def test_queries_are_strictly_read_only_and_status_busy(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store = _store(workspace)
    creation = store.create_intent("run-1")
    store.mark_send_started(creation.handle)
    store.record_terminal("run-1", "failed")
    before = _tree_snapshot(workspace)
    assert store.get_intent("run-1") == creation.record
    assert store.list_intents() == [creation.record]
    store.evaluate_dispatch_ready("run-1")
    store.recover("run-1")
    assert _tree_snapshot(workspace) == before

    fd = os.open(store.intents_path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RunBindingBusy):
            store.get_intent("run-1")
        with pytest.raises(RunBindingBusy):
            store.list_intents()
        busy = store.recover("run-1")
        assert busy["run_status"] == RUN_STATUS_UNKNOWN
        assert busy["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
        assert busy["input_status"] == INPUT_STATUS_INDETERMINATE
        assert any(issue["reason_code"] == REASON_STORE_BUSY for issue in busy["issues"])
        ready = store.evaluate_dispatch_ready("run-1")
        assert ready["ready"] is False
        assert ready["intent_creation_ready"] is False
        assert any(issue["reason_code"] == REASON_STORE_BUSY for issue in ready["reasons"])
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    fd = os.open(store.events_path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RunBindingBusy):
            store.get_intent("run-1")
        with pytest.raises(RunBindingBusy):
            store.record_terminal("run-1", "cancelled")
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_intent_corruption_variants_are_rejected(tmp_path):
    workspace = tmp_path / "base"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store = _store(workspace)
    creation = store.create_intent("run-1")
    intent = creation.record
    intents_path = workspace / STATE_NAME / INTENTS_NAME
    base = _base_fields(intent)

    cases = {
        "bad_json": b"{not-json\n",
        "tail_truncated": canonical_json_bytes(intent),
        "seq_gap": _chain([{**base, "seq": 2}]),
        "prev_wrong": _chain([{**base, "prev": "0" * 64}]),
        "duplicate_run_id": _chain([base, base]),
        "wrong_format": _chain([{**base, "format": "molt.dispatch-intent/2"}]),
        "wrong_kind": _chain([{**base, "kind": "binding"}]),
        "wrong_request_id": _chain([{**base, "dispatch_request_id": "dreq-" + "99" * 32}]),
        "wrong_binding_digest": _chain([{**base, "binding_record_digest": "sha256:" + "aa" * 32}]),
        "wrong_binding_seq": _chain([{**base, "binding_seq": 2}]),
        "wrong_descriptor_digest": _chain([
            {**base, "descriptor_record_digest": "sha256:" + "bb" * 32},
        ]),
        "wrong_descriptor_seq": _chain([{**base, "descriptor_seq": 2}]),
        "wrong_content_digest": _chain([{**base, "content_digest": "sha256:" + "cc" * 32}]),
        "wrong_scope": _chain([{**base, "scope": SCOPE2}]),
    }
    for name, raw in cases.items():
        _write_raw(intents_path, raw)
        with pytest.raises(RunIntentCorrupt):
            store.get_intent("run-1")
        with pytest.raises(RunIntentCorrupt):
            store.list_intents()
        ready = store.evaluate_dispatch_ready("run-1")
        assert ready["ready"] is False
        assert ready["intent_creation_ready"] is False
        assert ready["reasons"]
        assert ready["dispatch_authorized"] is False
        with pytest.raises((RunIntentCorrupt, RunIntentNotReady)):
            store.mark_send_started(creation.handle)
        # Queries did not modify the corrupt raw file.
        assert intents_path.read_bytes() == raw, name


def test_event_corruption_and_order_variants_are_rejected(tmp_path):
    workspace = tmp_path / "base"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store = _store(workspace)
    creation = store.create_intent("run-1")
    intent = creation.record
    events_path = workspace / STATE_NAME / EVENTS_NAME
    send = _event_spec(intent)
    cases = {
        "bad_json": b"{not-json\n",
        "tail_truncated": canonical_json_bytes(send) + b"\n"[:-1],
        "seq_gap": _chain([{**send, "seq": 2}]),
        "prev_wrong": _chain([{**send, "prev": "0" * 64}]),
        "unknown_run": _chain([
            _event_spec(
                intent, run_id="run-x",
                intent_digest="sha256:" + "aa" * 32,
            ),
        ]),
        "wrong_intent_digest": _chain([
            _event_spec(intent, intent_digest="sha256:" + "bb" * 32),
        ]),
        "wrong_request_id": _chain([
            _event_spec(
                intent,
                dispatch_request_id=derive_dispatch_request_id(SCOPE, "run-2"),
            ),
        ]),
        "completed_without_send": _chain([
            _event_spec(intent, event=EVENT_TERMINAL_RECORDED,
                        terminal_status="completed"),
        ]),
        "duplicate_send_started": _chain([send, send]),
        "event_after_terminal": _chain([
            send,
            _event_spec(intent, event=EVENT_TERMINAL_RECORDED, terminal_status="failed"),
            send,
        ]),
        "duplicate_terminal": _chain([
            send,
            _event_spec(intent, event=EVENT_TERMINAL_RECORDED, terminal_status="failed"),
            _event_spec(intent, event=EVENT_TERMINAL_RECORDED, terminal_status="completed"),
        ]),
        "terminal_missing_status": _chain([
            _event_spec(intent, event=EVENT_TERMINAL_RECORDED, terminal_status=None),
        ]),
        "send_with_status": _chain([
            _event_spec(intent, event=EVENT_SEND_STARTED, terminal_status="failed"),
        ]),
        "wrong_format": _chain([{**send, "format": "molt.dispatch-event/2"}]),
        "wrong_scope": _chain([{**send, "scope": SCOPE2}]),
    }
    for name, raw in cases.items():
        _write_raw(events_path, raw)
        with pytest.raises(RunIntentCorrupt):
            store.get_intent("run-1")
        with pytest.raises(RunIntentCorrupt):
            store.list_intents()
        with pytest.raises(RunIntentCorrupt):
            store.record_terminal("run-1", "failed")
        with pytest.raises((RunIntentCorrupt, RunIntentNotReady)):
            store.mark_send_started(creation.handle)
        assert events_path.read_bytes() == raw, name
        recover = store.recover("run-1")
        assert recover["run_status"] == RUN_STATUS_UNKNOWN
        assert recover["dispatch_status"] == DISPATCH_STATUS_UNKNOWN
        assert recover["input_status"] == INPUT_STATUS_INDETERMINATE
        assert any(
            issue["reason_code"] == REASON_INTENT_STORE_CORRUPT
            for issue in recover["issues"]
        )
        assert events_path.read_bytes() == raw, name


def test_unsafe_intent_and_event_filesystem_entries(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store = _store(workspace)
    creation = store.create_intent("run-1")
    store.mark_send_started(creation.handle)
    intents_path = store.intents_path
    events_path = store.events_path

    intents_path.chmod(0o644)
    with pytest.raises(RunIntentCorrupt):
        store.get_intent("run-1")
    assert store.recover("run-1")["input_status"] == INPUT_STATUS_INDETERMINATE
    intents_path.chmod(0o600)
    assert store.get_intent("run-1") == creation.record

    os.link(intents_path, workspace / "alias-intents.jsonl")
    with pytest.raises(RunIntentCorrupt):
        store.get_intent("run-1")
    (workspace / "alias-intents.jsonl").unlink()
    assert store.get_intent("run-1") == creation.record

    events_path.chmod(0o644)
    with pytest.raises(RunIntentCorrupt):
        store.get_intent("run-1")
    events_path.chmod(0o600)

    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(events_path.read_bytes())
    outside.chmod(0o600)
    original = events_path.read_bytes()
    events_path.unlink()
    events_path.symlink_to(outside)
    with pytest.raises(RunIntentCorrupt):
        store.get_intent("run-1")
    events_path.unlink()
    _write_raw(events_path, original)
    assert store.get_intent("run-1") == creation.record

    # Wrong sidecar directory permissions also fail closed.
    (workspace / STATE_NAME).chmod(0o755)
    with pytest.raises(RunIntentCorrupt):
        store.get_intent("run-1")
    (workspace / STATE_NAME).chmod(0o700)
    assert store.get_intent("run-1") == creation.record


def test_resource_limits_and_failure_rollback(tmp_path, monkeypatch):
    workspace = tmp_path / "limits"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(run_intent, "MAX_RECORDS", 0)
        with pytest.raises(RunIntentLimit):
            store.create_intent("run-1")
    assert store.intents_path.read_bytes() == b""
    assert store.get_intent("run-1") is None

    creation = store.create_intent("run-1")
    raw_before = store.intents_path.read_bytes()
    _ready(workspace, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    with monkeypatch.context() as patch:
        def fail_sync(fd):
            raise OSError("sync failed")

        patch.setattr(run_intent, "_fsync", fail_sync)
        with pytest.raises(OSError):
            store.create_intent("run-2")
    assert store.intents_path.read_bytes() == raw_before
    assert store.get_intent("run-2") is None

    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[: len(data) // 2])

    with monkeypatch.context() as patch:
        patch.setattr(run_intent.os, "write", short_write)
        with pytest.raises(OSError, match="short append"):
            store.mark_send_started(creation.handle)
    assert store.events_path.read_bytes() == b""

    event = store.mark_send_started(creation.handle)
    assert event["seq"] == 1


def test_append_readback_mismatch_rolls_back(tmp_path, monkeypatch):
    workspace = tmp_path / "intent"
    workspace.mkdir()
    _ready(workspace, "run-1")
    store = _store(workspace)
    real_fsync = run_intent._fsync
    real_read = run_intent._read_fd
    armed = {"after_sync": False}

    def tracking_fsync(fd):
        real_fsync(fd)
        armed["after_sync"] = True

    def truncated_readback(fd, limit):
        data = real_read(fd, limit)
        if armed["after_sync"]:
            return data[:-1]
        return data

    with monkeypatch.context() as patch:
        patch.setattr(run_intent, "_fsync", tracking_fsync)
        patch.setattr(run_intent, "_read_fd", truncated_readback)
        with pytest.raises(RunIntentCorrupt):
            store.create_intent("run-1")

    assert store.intents_path.read_bytes() == b""
    assert store.get_intent("run-1") is None
    armed["after_sync"] = False
    creation = store.create_intent("run-1")
    assert creation.created is True
    assert store.get_intent("run-1") == creation.record

    armed["after_sync"] = False
    with monkeypatch.context() as patch:
        patch.setattr(run_intent, "_fsync", tracking_fsync)
        patch.setattr(run_intent, "_read_fd", truncated_readback)
        with pytest.raises(RunIntentCorrupt):
            store.mark_send_started(creation.handle)
    assert store.events_path.read_bytes() == b""
    assert store.recover("run-1")["events"] == []
    armed["after_sync"] = False
    event = store.mark_send_started(creation.handle)
    assert event["event"] == EVENT_SEND_STARTED
    assert store.events_path.read_bytes().count(b"\n") == 1

    armed["after_sync"] = False
    with monkeypatch.context() as patch:
        patch.setattr(run_intent, "_fsync", tracking_fsync)
        patch.setattr(run_intent, "_read_fd", truncated_readback)
        with pytest.raises(RunIntentCorrupt):
            store.record_terminal("run-1", "completed")
    assert store.events_path.read_bytes().count(b"\n") == 1
    assert store.recover("run-1")["run_status"] == RUN_STATUS_UNKNOWN
    armed["after_sync"] = False
    terminal = store.record_terminal("run-1", "completed")
    assert terminal["terminal_status"] == "completed"
    assert store.events_path.read_bytes().count(b"\n") == 2


def test_concurrent_same_handle_allows_one_send_started(tmp_path):
    _ready(tmp_path, "run-1")
    store = _store(tmp_path)
    handle = store.create_intent("run-1").handle
    assert handle is not None
    barrier = threading.Barrier(6)
    outcomes = [None] * 6

    def worker(index):
        barrier.wait()
        try:
            outcomes[index] = ("ok", store.mark_send_started(handle))
        except RunIntentInvalid:
            outcomes[index] = ("invalid", None)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            outcomes[index] = ("error", exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(6)))
    successful = [record for kind, record in outcomes if kind == "ok"]
    invalid = [kind for kind, _ in outcomes if kind == "invalid"]
    assert len(successful) == 1
    assert successful[0]["event"] == EVENT_SEND_STARTED
    assert len(invalid) == 5
    assert store.events_path.read_bytes().count(b"\n") == 1


def test_load_strict_retries_transient_cross_file_mismatch(tmp_path, monkeypatch):
    _ready(tmp_path, "run-1")
    store = _store(tmp_path)
    creation = store.create_intent("run-1")
    real_bindings = store._load_bindings
    calls = []

    def stale_first():
        calls.append(1)
        if len(calls) == 1:
            return []
        return real_bindings()

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_bindings", stale_first)
        assert store.get_intent("run-1") == creation.record
    assert len(calls) == 2

    calls.clear()

    def always_stale():
        calls.append(1)
        return []

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_bindings", always_stale)
        with pytest.raises(RunIntentCorrupt):
            store.get_intent("run-1")
    assert len(calls) == 3

    real_events = store._load_intents_events
    event_calls = []

    def stale_events_first():
        event_calls.append(1)
        intents, events = real_events()
        if len(event_calls) == 1:
            return [], events
        return intents, events

    store.mark_send_started(creation.handle)
    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_intents_events", stale_events_first)
        assert store.get_intent("run-1") == creation.record
    assert len(event_calls) == 2

    event_calls.clear()

    def always_missing_intents():
        event_calls.append(1)
        _, events = real_events()
        return [], events

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_intents_events", always_missing_intents)
        with pytest.raises(RunIntentCorrupt):
            store.get_intent("run-1")
    assert len(event_calls) == 3


def test_recover_retries_transient_cross_file_mismatch(tmp_path, monkeypatch):
    _ready(tmp_path, "run-1")
    store = _store(tmp_path)
    creation = store.create_intent("run-1")
    real_bindings = store._load_bindings
    calls = []

    def stale_first():
        calls.append(1)
        if len(calls) == 1:
            return []
        return real_bindings()

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_bindings", stale_first)
        view = store.recover("run-1")
    assert len(calls) == 2
    assert view["run_status"] == RUN_STATUS_UNKNOWN
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == creation.record["dispatch_request_id"]
    assert not any(
        issue["reason_code"] == REASON_BINDING_MISMATCH for issue in view["issues"]
    )

    calls.clear()

    def always_stale():
        calls.append(1)
        return []

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_bindings", always_stale)
        view = store.recover("run-1")
    assert len(calls) == 3
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == creation.record["dispatch_request_id"]
    assert any(
        issue["reason_code"] == REASON_BINDING_MISMATCH for issue in view["issues"]
    )


def test_observations_retry_concurrent_other_run_commit(tmp_path, monkeypatch):
    _ready(tmp_path, "run-1")
    store = _store(tmp_path)
    creation = store.create_intent("run-1")
    real_descriptors = store._load_descriptors
    calls = []

    def inject_concurrent_run():
        calls.append(1)
        if len(calls) == 1:
            _ready(tmp_path, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
            _store(tmp_path).create_intent("run-2")
        return real_descriptors()

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_descriptors", inject_concurrent_run)
        assert store.get_intent("run-1") == creation.record
        intents = store.list_intents()
    assert [item["run_id"] for item in intents] == ["run-1", "run-2"]
    assert len(calls) >= 2

    workspace = tmp_path / "recover"
    workspace.mkdir()
    _ready(workspace, "run-1")
    recovery_store = _store(workspace)
    recovery_creation = recovery_store.create_intent("run-1")
    stale_bindings = recovery_store._load_bindings()
    _ready(workspace, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    _store(workspace).create_intent("run-2")
    real_recover_bindings = recovery_store._load_bindings
    recover_calls = []

    def stale_bindings_first():
        recover_calls.append(1)
        if len(recover_calls) == 1:
            return stale_bindings
        return real_recover_bindings()

    with monkeypatch.context() as patch:
        patch.setattr(recovery_store, "_load_bindings", stale_bindings_first)
        view = recovery_store.recover("run-1")
    assert len(recover_calls) == 2
    assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT
    assert view["dispatch_request_id"] == recovery_creation.record["dispatch_request_id"]
    assert not any(
        issue["reason_code"] == REASON_BINDING_MISMATCH for issue in view["issues"]
    )


def test_record_terminal_independent_of_binding_and_descriptor(tmp_path):
    scenarios = (
        "bindings-corrupt",
        "bindings-truncated",
        "bindings-deleted",
        "bindings-chmod",
        "descriptors-corrupt",
        "descriptors-truncated",
        "descriptors-deleted",
        "descriptors-chmod",
    )
    for name in scenarios:
        workspace = tmp_path / name
        workspace.mkdir()
        _ready(workspace, "run-1")
        store = _store(workspace)
        creation = store.create_intent("run-1")
        store.mark_send_started(creation.handle)
        request_id = creation.record["dispatch_request_id"]
        bindings_path = workspace / STATE_NAME / BINDINGS_NAME
        descriptors_path = workspace / STATE_NAME / DESCRIPTORS_NAME
        target = bindings_path if name.startswith("bindings") else descriptors_path
        if name.endswith("corrupt"):
            target.write_bytes(b"corrupt\n")
            target.chmod(0o600)
        elif name.endswith("truncated"):
            target.write_bytes(target.read_bytes()[:-1])
            target.chmod(0o600)
        elif name.endswith("deleted"):
            target.unlink()
        else:
            target.chmod(0o644)

        terminal = _store(workspace).record_terminal("run-1", "completed")
        assert terminal["event"] == EVENT_TERMINAL_RECORDED, name
        assert terminal["terminal_status"] == "completed", name
        events_raw = (workspace / STATE_NAME / EVENTS_NAME).read_bytes()
        assert events_raw.count(b"\n") == 2, name
        assert _store(workspace).record_terminal("run-1", "completed") == terminal, name
        assert (workspace / STATE_NAME / EVENTS_NAME).read_bytes() == events_raw, name
        with pytest.raises(RunIntentConflict):
            _store(workspace).record_terminal("run-1", "failed")

        view = _store(workspace).recover("run-1")
        assert view["run_status"] == "completed", name
        assert view["dispatch_status"] == DISPATCH_STATUS_POSSIBLY_SENT, name
        assert view["dispatch_request_id"] == request_id, name
        assert view["intent"] == creation.record, name
        if name == "descriptors-deleted":
            assert view["input_status"] == INPUT_STATUS_UNAVAILABLE, name
        else:
            assert view["input_status"] == INPUT_STATUS_INDETERMINATE, name


def test_exception_hierarchy_and_api_surface(tmp_path):
    assert issubclass(RunIntentError, RunBindingError)
    assert issubclass(RunIntentInvalid, RunIntentError)
    assert issubclass(RunIntentConflict, RunIntentError)
    assert issubclass(RunIntentCorrupt, RunIntentError)
    assert issubclass(RunIntentLimit, RunIntentError)
    assert issubclass(RunIntentNotReady, RunIntentError)
    assert issubclass(RunBindingBusy, RunBindingError)
    assert issubclass(RunBindingCorrupt, RunBindingError)
    assert issubclass(RunBindingInvalid, RunBindingError)
    assert issubclass(RunDescriptorError, RunBindingError)
    assert issubclass(RunDescriptorConflict, RunBindingError)
    assert issubclass(RunDescriptorCorrupt, RunBindingError)

    store = DispatchIntentStore(tmp_path / "api", scope=SCOPE)
    public_callables = {
        name
        for name in dir(store)
        if not name.startswith("_") and callable(getattr(store, name))
    }
    assert public_callables == {
        "create_intent", "get_intent", "list_intents",
        "mark_send_started", "record_terminal",
        "evaluate_dispatch_ready", "recover", "status",
    }
    for name in ("dispatch", "authorize", "execute", "release", "delete", "gc",
                 "tombstone", "send"):
        assert not hasattr(store, name), name
        assert name not in run_intent.__all__
    assert "DispatchIntentStore" in run_intent.__all__
    assert "RunIntentError" in run_intent.__all__
    assert "IntentHandle" in run_intent.__all__
    assert "IntentCreation" in run_intent.__all__
