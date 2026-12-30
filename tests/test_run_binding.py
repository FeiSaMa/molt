from __future__ import annotations

import fcntl
import os
import stat
import threading
from datetime import datetime, timedelta

import pytest

from molt import run_binding
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.run_binding import (
    BINDINGS_NAME,
    FORMAT,
    KIND,
    STATE_NAME,
    RunBindingBusy,
    RunBindingConflict,
    RunBindingCorrupt,
    RunBindingInvalid,
    RunBindingLimit,
    RunBindingStore,
)

SCOPE = "sha256:" + "11" * 32
SNAP = "sha256:" + "22" * 32
SNAP2 = "sha256:" + "33" * 32
CONTENT = "sha256:" + "44" * 32
CONTENT2 = "sha256:" + "55" * 32


def _store(workspace, *, scope=SCOPE, provenance="synthetic"):
    return RunBindingStore(workspace, scope=scope, provenance=provenance)


def _bind(store, run_id, *, snapshot=SNAP, generation=1, content_digest=CONTENT):
    return store.bind(
        run_id, snapshot=snapshot, generation=generation, content_digest=content_digest,
    )


def _make_sidecar(workspace, raw: bytes = b""):
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    sidecar.chmod(0o700)
    path = sidecar / BINDINGS_NAME
    if raw is not None:
        path.write_bytes(raw)
        path.chmod(0o600)
    return sidecar, path


def _build_chain(specs) -> bytes:
    prev = None
    lines = []
    for index, spec in enumerate(specs, 1):
        record = {
            "format": spec.get("format", FORMAT),
            "kind": spec.get("kind", KIND),
            "scope": spec.get("scope", SCOPE),
            "run_id": spec.get("run_id", f"run-{index}"),
            "snapshot": spec.get("snapshot", SNAP),
            "generation": spec.get("generation", 1),
            "content_digest": spec.get("content_digest", CONTENT),
            "created_at": spec.get("created_at", "2026-12-30T00:00:00+00:00"),
            "provenance": spec.get("provenance", "synthetic"),
            "seq": spec.get("seq", index),
            "prev": spec.get("prev", prev),
        }
        line = canonical_json_bytes(record) + b"\n"
        lines.append(line)
        prev = sha256_bytes(line)
    return b"".join(lines)


def test_first_bind_permissions_and_chain(tmp_path):
    store = _store(tmp_path)
    first = _bind(store, "run-1")

    assert set(first) == {
        "format", "kind", "scope", "run_id", "snapshot", "generation",
        "content_digest", "created_at", "provenance", "seq", "prev",
    }
    assert first["format"] == FORMAT
    assert first["kind"] == KIND
    assert first["scope"] == SCOPE
    assert first["run_id"] == "run-1"
    assert first["snapshot"] == SNAP
    assert first["generation"] == 1
    assert first["content_digest"] == CONTENT
    assert first["provenance"] == "synthetic"
    assert first["seq"] == 1
    assert first["prev"] is None
    assert datetime.fromisoformat(first["created_at"]).utcoffset() == timedelta(0)

    sidecar = tmp_path / STATE_NAME
    path = sidecar / BINDINGS_NAME
    dir_info = sidecar.stat()
    file_info = path.stat()
    assert stat.S_ISDIR(dir_info.st_mode)
    assert stat.S_IMODE(dir_info.st_mode) == 0o700
    assert dir_info.st_uid == os.getuid()
    assert stat.S_ISREG(file_info.st_mode)
    assert stat.S_IMODE(file_info.st_mode) == 0o600
    assert file_info.st_uid == os.getuid()
    assert file_info.st_nlink == 1

    raw = path.read_bytes()
    assert raw == canonical_json_bytes(first) + b"\n"
    assert store.bindings_path == path

    second = _bind(store, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    assert second["seq"] == 2
    assert second["prev"] == sha256_bytes(raw)
    lines = path.read_bytes().split(b"\n")
    assert lines[-1] == b""
    assert lines[0] + b"\n" == raw
    assert lines[1] + b"\n" == canonical_json_bytes(second) + b"\n"

    assert store.get("run-1") == first
    assert store.get("run-2") == second
    assert store.list_bindings() == [first, second]

    result = store.verify(
        "run-2", content_digest=CONTENT2, snapshot=SNAP2, snapshot_committed=True,
    )
    assert result == {
        "verdict": "PASS",
        "reason_code": "ALL_CHECKS_PASSED",
        "run_id": "run-2",
        "binding": second,
        "execution_authorized": False,
        "execution_proof": False,
    }


def test_rejects_mutable_references_and_invalid_fields(tmp_path):
    store = _store(tmp_path)
    bad_snapshots = [
        "", "latest", "main", "HEAD", "refs/heads/main", "release-1",
        "sha256:", "sha256:abc", "sha256:" + "2" * 63, "sha256:" + "A" * 64,
        "22" * 32, "v1",
    ]
    for snapshot in bad_snapshots:
        with pytest.raises(RunBindingInvalid):
            store.bind(
                "run-1", snapshot=snapshot, generation=1, content_digest=CONTENT,
            )
    for generation in (0, -1, True, False, "1", 1.0, None):
        with pytest.raises(RunBindingInvalid):
            store.bind(
                "run-1", snapshot=SNAP, generation=generation, content_digest=CONTENT,
            )
    for content_digest in ("", "latest", "44" * 32, "sha256:" + "4" * 63):
        with pytest.raises(RunBindingInvalid):
            store.bind(
                "run-1", snapshot=SNAP, generation=1, content_digest=content_digest,
            )
    for run_id in ("", " ", " run ", "bad\nid", "x" * 201, 5, None):
        with pytest.raises(RunBindingInvalid):
            store.bind(
                run_id, snapshot=SNAP, generation=1, content_digest=CONTENT,
            )
    assert not (tmp_path / STATE_NAME).exists()

    for scope in ("", "latest", "11" * 32, "sha256:" + "1" * 63):
        with pytest.raises(RunBindingInvalid):
            RunBindingStore(tmp_path, scope=scope)
    for provenance in ("", " ", "bad\nprovenance"):
        with pytest.raises(RunBindingInvalid):
            RunBindingStore(tmp_path, scope=SCOPE, provenance=provenance)
    with pytest.raises(RunBindingInvalid):
        RunBindingStore("relative-workspace", scope=SCOPE)

    _bind(store, "run-1")
    for kwargs in (
        {"content_digest": "latest"},
        {"snapshot": "main"},
        {"snapshot_committed": "yes"},
        {"run_id": "bad\nid"},
    ):
        args = {"content_digest": CONTENT, "snapshot_committed": True}
        run_id = kwargs.pop("run_id", "run-1")
        args.update(kwargs)
        with pytest.raises(RunBindingInvalid):
            store.verify(run_id, **args)


def test_idempotent_bind_returns_original_without_growth(tmp_path):
    store = _store(tmp_path)
    first = _bind(store, "run-1")
    path = store.bindings_path
    raw = path.read_bytes()
    size = path.stat().st_size

    again = _bind(store, "run-1")
    assert again == first
    assert path.read_bytes() == raw
    assert path.stat().st_size == size
    assert len(store.list_bindings()) == 1


def test_first_create_race_preserves_existing_records(tmp_path, monkeypatch):
    store = _store(tmp_path)
    path = tmp_path / STATE_NAME / BINDINGS_NAME
    original = run_binding._open_bindings_write
    injected = False

    def racing_open(sidecar_fd):
        nonlocal injected
        fd, created = original(sidecar_fd)
        if created and not injected:
            injected = True
            path.write_bytes(_build_chain([{"run_id": "run-other"}]))
        return fd, created

    monkeypatch.setattr(run_binding, "_open_bindings_write", racing_open)
    record = _bind(store, "run-1")

    assert injected
    assert record["seq"] == 2
    assert record["prev"] == sha256_bytes(_build_chain([{"run_id": "run-other"}]))
    records = store.list_bindings()
    assert [item["seq"] for item in records] == [1, 2]
    assert [item["run_id"] for item in records] == ["run-other", "run-1"]
    assert store.get("run-other") == records[0]
    assert store.get("run-1") == record


def test_snapshot_content_conflict_across_runs(tmp_path):
    store = _store(tmp_path)
    first = _bind(store, "run-1", snapshot=SNAP, content_digest=CONTENT)
    raw = store.bindings_path.read_bytes()

    with pytest.raises(RunBindingConflict):
        _bind(store, "run-2", snapshot=SNAP, content_digest=CONTENT2)

    assert store.bindings_path.read_bytes() == raw
    assert store.get("run-1") == first
    assert store.get("run-2") is None


def test_conflicting_payload_does_not_overwrite(tmp_path):
    store = _store(tmp_path)
    first = _bind(store, "run-1")
    path = store.bindings_path
    raw = path.read_bytes()
    size = path.stat().st_size

    for kwargs in (
        {"snapshot": SNAP2},
        {"generation": 2},
        {"content_digest": CONTENT2},
    ):
        with pytest.raises(RunBindingConflict):
            _bind(store, "run-1", **kwargs)
        assert path.read_bytes() == raw
        assert path.stat().st_size == size
        assert store.get("run-1") == first

    result = store.verify(
        "run-1", content_digest=CONTENT, snapshot=SNAP, snapshot_committed=True,
    )
    assert result["verdict"] == "PASS"


def test_get_stable_after_workspace_changes_and_reopen(tmp_path):
    store = _store(tmp_path)
    first = _bind(store, "run-1")
    other = _bind(store, "run-2", snapshot=SNAP2)
    pointer = tmp_path / "active.json"
    pointer.write_text('{"snapshot": "sha256:' + "22" * 32 + '"}\n', encoding="utf-8")
    pointer.write_text('{"snapshot": "sha256:' + "33" * 32 + '"}\n', encoding="utf-8")
    (tmp_path / "unrelated.txt").write_text("changed\n", encoding="utf-8")

    assert store.get("run-1") == first
    reopened = _store(tmp_path)
    assert reopened.get("run-1") == first
    assert reopened.list_bindings() == [first, other]
    assert _bind(reopened, "run-1") == first
    assert len(reopened.list_bindings()) == 2
    result = reopened.verify(
        "run-1", content_digest=CONTENT, snapshot=SNAP, snapshot_committed=True,
    )
    assert result["verdict"] == "PASS"


def _concurrent_bind_round(store, run_id, count):
    barrier = threading.Barrier(count)
    outcomes = [None] * count

    def worker(index):
        barrier.wait()
        try:
            record = store.bind(
                run_id, snapshot=SNAP, generation=1, content_digest=CONTENT,
            )
            outcomes[index] = ("ok", record)
        except RunBindingBusy:
            outcomes[index] = ("busy", None)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            outcomes[index] = ("error", exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    return outcomes


def test_concurrent_bind_same_run_produces_one_record(tmp_path):
    store = _store(tmp_path)
    for round_index in range(3):
        run_id = f"run-concurrent-{round_index}"
        outcomes = _concurrent_bind_round(store, run_id, 8)
        assert all(outcome[0] in ("ok", "busy") for outcome in outcomes), outcomes
        ok = [record for kind, record in outcomes if kind == "ok"]
        assert ok
        assert all(record == ok[0] for record in ok)

        records = store.list_bindings()
        assert len(records) == round_index + 1
        matches = [record for record in records if record["run_id"] == run_id]
        assert len(matches) == 1
        assert matches[0] == ok[0]
        assert matches[0]["seq"] == round_index + 1

    verify = store.verify(
        "run-concurrent-2", content_digest=CONTENT, snapshot=SNAP,
        snapshot_committed=True,
    )
    assert verify["verdict"] == "PASS"


def test_corruption_variants_are_rejected(tmp_path):
    valid_chain = _build_chain([{"run_id": "run-1"}])
    canonical_with_space = valid_chain.replace(
        b'"format":"molt.run-binding/1"',
        b'"format": "molt.run-binding/1"',
        1,
    )
    cases = {
        "truncated": valid_chain[:-5],
        "partial_line": valid_chain + b'{"format":',
        "bad_json": b"{not json}\n",
        "noncanonical": canonical_with_space,
        "empty_line": valid_chain + b"\n",
        "seq_gap": _build_chain([
            {"run_id": "run-1"}, {"run_id": "run-2", "seq": 3},
        ]),
        "prev_wrong": _build_chain([
            {"run_id": "run-1"}, {"run_id": "run-2", "prev": "0" * 64},
        ]),
        "duplicate_conflict": _build_chain([
            {"run_id": "run-1", "snapshot": SNAP},
            {"run_id": "run-1", "snapshot": SNAP2},
        ]),
        "duplicate_same": _build_chain([
            {"run_id": "run-1"}, {"run_id": "run-1"},
        ]),
        "snapshot_content_conflict": _build_chain([
            {"run_id": "run-1", "snapshot": SNAP, "content_digest": CONTENT},
            {"run_id": "run-2", "snapshot": SNAP, "content_digest": CONTENT2},
        ]),
        "scope_mismatch": _build_chain([
            {"run_id": "run-1", "scope": "sha256:" + "99" * 32},
        ]),
        "mutable_snapshot_record": _build_chain([
            {"run_id": "run-1", "snapshot": "latest"},
        ]),
        "wrong_kind": _build_chain([
            {"run_id": "run-1", "kind": "other"},
        ]),
        "wrong_format": _build_chain([
            {"run_id": "run-1", "format": "molt.run-binding/2"},
        ]),
    }
    for name, raw in cases.items():
        workspace = tmp_path / name
        workspace.mkdir()
        _make_sidecar(workspace, raw)
        store = _store(workspace)
        with pytest.raises(RunBindingCorrupt):
            store.list_bindings()
        with pytest.raises(RunBindingCorrupt):
            store.get("run-1")
        with pytest.raises(RunBindingCorrupt):
            _bind(store, "run-new")
        assert store.bindings_path.read_bytes() == raw
        result = store.verify(
            "run-1", content_digest=CONTENT, snapshot_committed=True,
        )
        assert result["verdict"] == "FAIL"
        assert result["reason_code"] == "BINDINGS_CORRUPT"
        assert result["binding"] is None


def test_unsafe_filesystem_entries_are_rejected(tmp_path):
    workspace = tmp_path / "wrong-sidecar-mode"
    workspace.mkdir()
    store = _store(workspace)
    _bind(store, "run-1")
    (workspace / STATE_NAME).chmod(0o755)
    with pytest.raises(RunBindingCorrupt):
        store.get("run-1")
    with pytest.raises(RunBindingCorrupt):
        _bind(store, "run-2")
    assert store.verify(
        "run-1", content_digest=CONTENT, snapshot_committed=True,
    )["verdict"] == "FAIL"

    workspace = tmp_path / "wrong-file-mode"
    workspace.mkdir()
    store = _store(workspace)
    _bind(store, "run-1")
    store.bindings_path.chmod(0o644)
    with pytest.raises(RunBindingCorrupt):
        store.get("run-1")
    with pytest.raises(RunBindingCorrupt):
        _bind(store, "run-2")
    assert store.verify(
        "run-1", content_digest=CONTENT, snapshot_committed=True,
    )["verdict"] == "FAIL"

    workspace = tmp_path / "symlink-sidecar"
    workspace.mkdir()
    target = tmp_path / "outside-dir"
    target.mkdir(mode=0o700)
    (workspace / STATE_NAME).symlink_to(target, target_is_directory=True)
    store = _store(workspace)
    with pytest.raises(RunBindingCorrupt):
        store.get("run-1")
    with pytest.raises(RunBindingCorrupt):
        _bind(store, "run-1")

    workspace = tmp_path / "symlink-file"
    workspace.mkdir()
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(_build_chain([{"run_id": "run-1"}]))
    outside.chmod(0o600)
    (sidecar / BINDINGS_NAME).symlink_to(outside)
    store = _store(workspace)
    with pytest.raises(RunBindingCorrupt):
        store.get("run-1")
    with pytest.raises(RunBindingCorrupt):
        _bind(store, "run-2")

    workspace = tmp_path / "hardlink-file"
    workspace.mkdir()
    store = _store(workspace)
    _bind(store, "run-1")
    os.link(store.bindings_path, workspace / "alias.jsonl")
    with pytest.raises(RunBindingCorrupt):
        store.get("run-1")
    with pytest.raises(RunBindingCorrupt):
        _bind(store, "run-2")
    assert store.verify(
        "run-1", content_digest=CONTENT, snapshot_committed=True,
    )["verdict"] == "FAIL"

    workspace = tmp_path / "file-is-directory"
    workspace.mkdir()
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    (sidecar / BINDINGS_NAME).mkdir(mode=0o600)
    store = _store(workspace)
    with pytest.raises(RunBindingCorrupt):
        store.get("run-1")
    with pytest.raises(RunBindingCorrupt):
        _bind(store, "run-1")

    workspace = tmp_path / "symlink-workspace"
    real_workspace = tmp_path / "real-workspace"
    real_workspace.mkdir()
    workspace.symlink_to(real_workspace, target_is_directory=True)
    store = _store(workspace)
    with pytest.raises(RunBindingCorrupt):
        store.list_bindings()


def test_verify_verdict_branches(tmp_path):
    store = _store(tmp_path)
    missing = store.verify(
        "run-missing", content_digest=CONTENT, snapshot_committed=True,
    )
    assert missing["verdict"] == "INDETERMINATE"
    assert missing["reason_code"] == "BINDING_NOT_FOUND"
    assert missing["binding"] is None
    assert not (tmp_path / STATE_NAME).exists()

    record = _bind(store, "run-1")

    result = store.verify("run-1", content_digest=CONTENT, snapshot_committed=True)
    assert result["verdict"] == "INDETERMINATE"
    assert result["reason_code"] == "SNAPSHOT_MISSING"
    assert result["binding"] == record

    result = store.verify("run-1", snapshot_committed=True)
    assert result["verdict"] == "INDETERMINATE"
    assert result["reason_code"] == "SNAPSHOT_MISSING"
    assert result["binding"] == record

    result = store.verify("run-1", snapshot=SNAP, snapshot_committed=True)
    assert result["verdict"] == "INDETERMINATE"
    assert result["reason_code"] == "CONTENT_DIGEST_MISSING"
    assert result["binding"] == record

    result = store.verify("run-1", content_digest=CONTENT, snapshot=SNAP)
    assert result["verdict"] == "INDETERMINATE"
    assert result["reason_code"] == "SNAPSHOT_COMMIT_UNCONFIRMED"

    result = store.verify(
        "run-1", content_digest=CONTENT2, snapshot_committed=True,
    )
    assert result["verdict"] == "FAIL"
    assert result["reason_code"] == "CONTENT_DIGEST_MISMATCH"
    assert result["execution_authorized"] is False
    assert result["execution_proof"] is False

    result = store.verify(
        "run-1", content_digest=CONTENT, snapshot=SNAP2, snapshot_committed=True,
    )
    assert result["verdict"] == "FAIL"
    assert result["reason_code"] == "SNAPSHOT_MISMATCH"

    result = store.verify("run-1", content_digest=CONTENT, snapshot_committed=False)
    assert result["verdict"] == "FAIL"
    assert result["reason_code"] == "SNAPSHOT_NOT_COMMITTED"

    result = store.verify(
        "run-1", content_digest=CONTENT, snapshot=SNAP, snapshot_committed=True,
    )
    assert result["verdict"] == "PASS"
    assert result["reason_code"] == "ALL_CHECKS_PASSED"
    assert result["binding"] == record

    other = store.verify(
        "run-other", content_digest=CONTENT, snapshot_committed=True,
    )
    assert other["verdict"] == "INDETERMINATE"
    assert other["reason_code"] == "BINDING_NOT_FOUND"


def test_missing_and_empty_store(tmp_path):
    store = _store(tmp_path)
    assert store.get("run-1") is None
    assert store.list_bindings() == []
    assert not (tmp_path / STATE_NAME).exists()

    workspace = tmp_path / "empty"
    workspace.mkdir()
    _make_sidecar(workspace, b"")
    store = _store(workspace)
    assert store.get("run-1") is None
    assert store.list_bindings() == []
    record = _bind(store, "run-1")
    assert record["seq"] == 1
    assert record["prev"] is None


def test_busy_lock_raises_busy(tmp_path):
    store = _store(tmp_path)
    first = _bind(store, "run-1")
    path = store.bindings_path

    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RunBindingBusy):
            store.get("run-1")
        with pytest.raises(RunBindingBusy):
            store.list_bindings()
        with pytest.raises(RunBindingBusy):
            _bind(store, "run-2")
        result = store.verify(
            "run-1", content_digest=CONTENT, snapshot_committed=True,
        )
        assert result["verdict"] == "INDETERMINATE"
        assert result["reason_code"] == "STORE_BUSY"
        assert result["binding"] is None
    finally:
        os.close(fd)
    assert store.get("run-1") == first

    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with pytest.raises(RunBindingBusy):
            _bind(store, "run-2")
        assert store.get("run-1") == first
    finally:
        os.close(fd)


def test_resource_limits_are_enforced(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _bind(store, "run-1")
    with monkeypatch.context() as patch:
        patch.setattr(run_binding, "MAX_RECORDS", 1)
        with pytest.raises(RunBindingLimit):
            _bind(store, "run-2", snapshot=SNAP2, content_digest=CONTENT2)
    assert store.get("run-1") is not None
    assert store.get("run-2") is None

    workspace = tmp_path / "line-limit"
    workspace.mkdir()
    line_store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(run_binding, "MAX_JSON_BYTES", 16)
        with pytest.raises(RunBindingLimit):
            _bind(line_store, "run-1")
    assert line_store.bindings_path.read_bytes() == b""
    assert line_store.get("run-1") is None

    workspace = tmp_path / "byte-limit"
    workspace.mkdir()
    byte_store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(run_binding, "MAX_STATE_BYTES", 16)
        with pytest.raises(RunBindingLimit):
            _bind(byte_store, "run-1")
    assert byte_store.bindings_path.read_bytes() == b""
    assert byte_store.get("run-1") is None


def test_short_write_rolls_back(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _bind(store, "run-1")
    path = store.bindings_path
    raw = path.read_bytes()
    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[: len(data) // 2])

    with monkeypatch.context() as patch:
        patch.setattr(run_binding.os, "write", short_write)
        with pytest.raises(OSError, match="short append"):
            _bind(store, "run-2", snapshot=SNAP2, content_digest=CONTENT2)

    assert path.read_bytes() == raw
    assert store.get("run-2") is None


def test_append_readback_mismatch_rolls_back(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _bind(store, "run-1")
    path = store.bindings_path
    raw_before = path.read_bytes()

    real_fsync = run_binding._fsync
    real_read = run_binding._read_fd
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
        patch.setattr(run_binding, "_fsync", tracking_fsync)
        patch.setattr(run_binding, "_read_fd", truncated_readback)
        with pytest.raises(RunBindingCorrupt):
            _bind(store, "run-2", snapshot=SNAP2, content_digest=CONTENT2)

    assert path.read_bytes() == raw_before
    assert store.get("run-2") is None
    record = _bind(store, "run-2", snapshot=SNAP2, content_digest=CONTENT2)
    assert store.get("run-2") == record


def test_failure_rollback(tmp_path, monkeypatch):
    store = _store(tmp_path)
    _bind(store, "run-1")
    path = store.bindings_path
    raw_before = path.read_bytes()

    with monkeypatch.context() as patch:
        def fail_sync(fd):
            raise OSError("sync failed")

        patch.setattr(run_binding, "_fsync", fail_sync)
        with pytest.raises(OSError):
            _bind(store, "run-2")
    assert path.read_bytes() == raw_before
    assert store.get("run-2") is None

    calls = []

    with monkeypatch.context() as patch:
        def fail_second_sync(fd):
            calls.append(fd)
            if len(calls) == 2:
                raise OSError("directory sync failed")

        patch.setattr(run_binding, "_fsync", fail_second_sync)
        with pytest.raises(OSError):
            _bind(store, "run-2")
    assert len(calls) == 3
    assert path.read_bytes() == raw_before
    assert store.get("run-2") is None
    second = _bind(store, "run-2")
    assert second["seq"] == 2
    assert store.verify(
        "run-2", content_digest=CONTENT, snapshot=SNAP, snapshot_committed=True,
    )["verdict"] == "PASS"

    workspace = tmp_path / "fresh"
    workspace.mkdir()
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    sidecar.chmod(0o700)
    fresh_store = _store(workspace)
    with monkeypatch.context() as patch:
        def fail_new_sync(fd):
            raise OSError("sync failed")

        patch.setattr(run_binding, "_fsync", fail_new_sync)
        with pytest.raises(OSError):
            _bind(fresh_store, "run-new")
    fresh_path = fresh_store.bindings_path
    assert fresh_path.exists()
    assert fresh_path.read_bytes() == b""
    assert fresh_store.get("run-new") is None
    created = _bind(fresh_store, "run-new")
    assert created["seq"] == 1
    assert created["prev"] is None
    assert fresh_path.stat().st_mode & 0o777 == 0o600
