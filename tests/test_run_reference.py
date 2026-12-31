from __future__ import annotations

import fcntl
import os
import stat
from pathlib import Path

import pytest

from molt import run_reference
from molt.core.hash import canonical_json_bytes, sha256_bytes, sha256_file
from molt.run_binding import (
    BINDINGS_NAME,
    FORMAT,
    KIND,
    STATE_NAME,
    RunBindingBusy,
    RunBindingCorrupt,
    RunBindingError,
    RunBindingInvalid,
    RunBindingStore,
)
from molt.run_reference import (
    REASON_BINDINGS_CORRUPT,
    REASON_NO_BINDINGS,
    REASON_REFERENCED,
    REASON_STORE_BUSY,
    REASON_UNREFERENCED,
    STATUS_INDETERMINATE,
    STATUS_REFERENCED,
    STATUS_UNREFERENCED,
    SnapshotReferenced,
    SnapshotReferenceError,
    SnapshotReferenceIndeterminate,
    SnapshotReferenceManager,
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


def _manager(workspace, *, scope=SCOPE):
    return SnapshotReferenceManager(workspace, scope)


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


def test_aggregates_references_across_runs_and_record_digest(tmp_path):
    store = _store(tmp_path)
    first = _bind(store, "run-1", snapshot=SNAP, generation=1)
    second = _bind(store, "run-2", snapshot=SNAP, generation=2)
    third = _bind(store, "run-3", snapshot=SNAP2, content_digest=CONTENT2)
    manager = _manager(tmp_path)

    assert manager.protected_snapshots() == [SNAP, SNAP2]

    refs = manager.references_for(SNAP)
    assert len(refs) == 2
    assert [ref["run_id"] for ref in refs] == ["run-1", "run-2"]
    assert [ref["seq"] for ref in refs] == [1, 2]
    assert [ref["generation"] for ref in refs] == [1, 2]
    assert all(ref["snapshot"] == SNAP for ref in refs)
    assert all(ref["content_digest"] == CONTENT for ref in refs)
    assert all(ref["scope"] == SCOPE for ref in refs)
    assert refs[0]["record_digest"] == (
        "sha256:" + sha256_bytes(canonical_json_bytes(first) + b"\n")
    )
    assert refs[1]["record_digest"] == (
        "sha256:" + sha256_bytes(canonical_json_bytes(second) + b"\n")
    )
    lines = manager.bindings_path.read_bytes().split(b"\n")[:-1]
    assert refs[0]["record_digest"] == "sha256:" + sha256_bytes(lines[0] + b"\n")
    assert refs[1]["record_digest"] == "sha256:" + sha256_bytes(lines[1] + b"\n")

    refs_other = manager.references_for(SNAP2)
    assert len(refs_other) == 1
    assert refs_other[0]["run_id"] == "run-3"
    assert refs_other[0]["record_digest"] == (
        "sha256:" + sha256_bytes(canonical_json_bytes(third) + b"\n")
    )

    result = manager.lookup(SNAP)
    assert result == {
        "snapshot": SNAP,
        "status": STATUS_REFERENCED,
        "reason_code": REASON_REFERENCED,
        "references": refs,
    }


def test_idempotent_bind_does_not_duplicate_reference(tmp_path):
    store = _store(tmp_path)
    first = _bind(store, "run-1")
    manager = _manager(tmp_path)
    before = manager.references_for(SNAP)
    assert len(before) == 1

    again = _bind(store, "run-1")
    assert again == first
    after = manager.references_for(SNAP)
    assert after == before
    assert len(after) == 1
    assert after[0]["record_digest"] == (
        "sha256:" + sha256_bytes(canonical_json_bytes(first) + b"\n")
    )


def test_unreferenced_and_missing_store_is_read_only(tmp_path):
    workspace = tmp_path / "empty"
    workspace.mkdir()
    manager = _manager(workspace)
    before = _tree_snapshot(workspace)

    assert manager.protected_snapshots() == []
    assert manager.references_for(SNAP) == []
    assert manager.lookup(SNAP) == {
        "snapshot": SNAP,
        "status": STATUS_UNREFERENCED,
        "reason_code": REASON_NO_BINDINGS,
        "references": [],
    }
    result = manager.assert_reclaimable(SNAP)
    assert result["status"] == STATUS_UNREFERENCED
    assert result["reason_code"] == REASON_NO_BINDINGS
    assert not (workspace / STATE_NAME).exists()
    assert _tree_snapshot(workspace) == before

    store = _store(workspace)
    _bind(store, "run-1")
    after_bind = _tree_snapshot(workspace)
    assert manager.lookup(SNAP2) == {
        "snapshot": SNAP2,
        "status": STATUS_UNREFERENCED,
        "reason_code": REASON_UNREFERENCED,
        "references": [],
    }
    assert manager.references_for(SNAP2) == []
    assert manager.assert_reclaimable(SNAP2)["status"] == STATUS_UNREFERENCED
    assert _tree_snapshot(workspace) == after_bind
    assert manager.protected_snapshots() == [SNAP]


def test_queries_are_strictly_read_only(tmp_path):
    store = _store(tmp_path)
    _bind(store, "run-1", snapshot=SNAP)
    _bind(store, "run-2", snapshot=SNAP2, content_digest=CONTENT2)
    manager = _manager(tmp_path)
    before = _tree_snapshot(tmp_path)

    assert manager.protected_snapshots() == [SNAP, SNAP2]
    assert len(manager.references_for(SNAP)) == 1
    assert len(manager.references_for(SNAP2)) == 1
    assert manager.lookup(SNAP)["status"] == STATUS_REFERENCED
    assert manager.lookup("sha256:" + "66" * 32)["status"] == STATUS_UNREFERENCED
    with pytest.raises(SnapshotReferenced):
        manager.assert_reclaimable(SNAP)
    assert manager.assert_reclaimable("sha256:" + "66" * 32)["status"] == (
        STATUS_UNREFERENCED
    )

    assert _tree_snapshot(tmp_path) == before


def test_invalid_snapshot_and_manager_arguments(tmp_path):
    store = _store(tmp_path)
    _bind(store, "run-1")
    manager = _manager(tmp_path)
    before = _tree_snapshot(tmp_path)
    bad_snapshots = [
        "", "latest", "main", "HEAD", "sha256:", "sha256:abc",
        "sha256:" + "2" * 63, "sha256:" + "A" * 64, "22" * 32, None, 123,
    ]
    for snapshot in bad_snapshots:
        with pytest.raises(RunBindingInvalid):
            manager.references_for(snapshot)
        with pytest.raises(RunBindingInvalid):
            manager.lookup(snapshot)
        with pytest.raises(RunBindingInvalid):
            manager.assert_reclaimable(snapshot)
    assert _tree_snapshot(tmp_path) == before

    with pytest.raises(RunBindingInvalid):
        SnapshotReferenceManager("relative-workspace", SCOPE)
    for scope in ("", "latest", "11" * 32, "sha256:" + "1" * 63):
        with pytest.raises(RunBindingInvalid):
            SnapshotReferenceManager(tmp_path, scope)


def test_corrupt_store_is_indeterminate_and_fails_closed(tmp_path):
    valid_chain = _build_chain([{"run_id": "run-1"}])
    cases = {
        "truncated": valid_chain[:-5],
        "partial_line": valid_chain + b'{"format":',
        "bad_json": b"{not json}\n",
        "prev_wrong": _build_chain([
            {"run_id": "run-1"}, {"run_id": "run-2", "prev": "0" * 64},
        ]),
        "seq_gap": _build_chain([
            {"run_id": "run-1"}, {"run_id": "run-2", "seq": 3},
        ]),
        "duplicate_conflict": _build_chain([
            {"run_id": "run-1", "snapshot": SNAP},
            {"run_id": "run-1", "snapshot": SNAP2},
        ]),
        "snapshot_content_conflict": _build_chain([
            {"run_id": "run-1", "snapshot": SNAP, "content_digest": CONTENT},
            {"run_id": "run-2", "snapshot": SNAP, "content_digest": CONTENT2},
        ]),
        "scope_mismatch": _build_chain([
            {"run_id": "run-1", "scope": "sha256:" + "99" * 32},
        ]),
    }
    for name, raw in cases.items():
        workspace = tmp_path / name
        workspace.mkdir()
        _make_sidecar(workspace, raw)
        manager = _manager(workspace)

        result = manager.lookup(SNAP)
        assert result == {
            "snapshot": SNAP,
            "status": STATUS_INDETERMINATE,
            "reason_code": REASON_BINDINGS_CORRUPT,
            "references": [],
        }, name
        with pytest.raises(SnapshotReferenceIndeterminate) as caught:
            manager.assert_reclaimable(SNAP)
        assert caught.value.reason_code == REASON_BINDINGS_CORRUPT
        assert caught.value.snapshot == SNAP
        assert isinstance(caught.value, SnapshotReferenceError)
        assert isinstance(caught.value, RunBindingError)
        with pytest.raises(RunBindingCorrupt):
            manager.protected_snapshots()
        with pytest.raises(RunBindingCorrupt):
            manager.references_for(SNAP)
        assert manager.bindings_path.read_bytes() == raw

    workspace = tmp_path / "wrong-file-mode"
    workspace.mkdir()
    store = _store(workspace)
    _bind(store, "run-1")
    store.bindings_path.chmod(0o644)
    manager = _manager(workspace)
    assert manager.lookup(SNAP)["status"] == STATUS_INDETERMINATE
    assert manager.lookup(SNAP)["reason_code"] == REASON_BINDINGS_CORRUPT
    with pytest.raises(SnapshotReferenceIndeterminate):
        manager.assert_reclaimable(SNAP)
    with pytest.raises(RunBindingCorrupt):
        manager.protected_snapshots()

    workspace = tmp_path / "wrong-sidecar-mode"
    workspace.mkdir()
    store = _store(workspace)
    _bind(store, "run-1")
    (workspace / STATE_NAME).chmod(0o755)
    manager = _manager(workspace)
    assert manager.lookup(SNAP)["status"] == STATUS_INDETERMINATE
    assert manager.lookup(SNAP)["reason_code"] == REASON_BINDINGS_CORRUPT

    workspace = tmp_path / "unreadable-file"
    workspace.mkdir()
    store = _store(workspace)
    _bind(store, "run-1")
    store.bindings_path.chmod(0o000)
    manager = _manager(workspace)
    assert manager.lookup(SNAP)["status"] == STATUS_INDETERMINATE
    assert manager.lookup(SNAP)["reason_code"] == REASON_BINDINGS_CORRUPT
    with pytest.raises(SnapshotReferenceIndeterminate):
        manager.assert_reclaimable(SNAP)

    workspace = tmp_path / "missing-workspace"
    manager = _manager(workspace)
    assert manager.lookup(SNAP)["status"] == STATUS_INDETERMINATE
    assert manager.lookup(SNAP)["reason_code"] == REASON_BINDINGS_CORRUPT
    with pytest.raises(RunBindingCorrupt):
        manager.protected_snapshots()


def test_busy_store_is_indeterminate_and_fails_closed(tmp_path):
    store = _store(tmp_path)
    _bind(store, "run-1")
    manager = _manager(tmp_path)
    path = manager.bindings_path

    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert manager.lookup(SNAP) == {
            "snapshot": SNAP,
            "status": STATUS_INDETERMINATE,
            "reason_code": REASON_STORE_BUSY,
            "references": [],
        }
        with pytest.raises(SnapshotReferenceIndeterminate) as caught:
            manager.assert_reclaimable(SNAP)
        assert caught.value.reason_code == REASON_STORE_BUSY
        assert isinstance(caught.value, RunBindingError)
        with pytest.raises(RunBindingBusy):
            manager.protected_snapshots()
        with pytest.raises(RunBindingBusy):
            manager.references_for(SNAP)
    finally:
        os.close(fd)

    assert manager.lookup(SNAP)["status"] == STATUS_REFERENCED
    assert manager.protected_snapshots() == [SNAP]


def test_assert_reclaimable_referenced_includes_sources(tmp_path):
    store = _store(tmp_path)
    _bind(store, "run-1", snapshot=SNAP)
    _bind(store, "run-2", snapshot=SNAP, generation=2)
    manager = _manager(tmp_path)
    expected = manager.references_for(SNAP)

    with pytest.raises(SnapshotReferenced) as caught:
        manager.assert_reclaimable(SNAP)
    assert caught.value.snapshot == SNAP
    assert caught.value.references == expected
    assert [item["run_id"] for item in caught.value.references] == ["run-1", "run-2"]
    assert "run-1" in str(caught.value)
    assert "run-2" in str(caught.value)
    assert isinstance(caught.value, SnapshotReferenceError)
    assert isinstance(caught.value, RunBindingError)

    unreferenced = "sha256:" + "77" * 32
    result = manager.assert_reclaimable(unreferenced)
    assert result == {
        "snapshot": unreferenced,
        "status": STATUS_UNREFERENCED,
        "reason_code": REASON_UNREFERENCED,
        "references": [],
    }


def test_no_release_or_delete_api(tmp_path):
    manager = _manager(tmp_path)
    for name in (
        "release", "release_reference", "delete", "delete_reference", "remove",
        "remove_reference", "gc", "collect", "prune", "tombstone", "unpin",
        "mark_terminal", "clear",
    ):
        assert not hasattr(manager, name), name
    for name in ("release", "delete", "gc"):
        assert name not in run_reference.__all__
    public_callables = {
        name
        for name in dir(manager)
        if not name.startswith("_") and callable(getattr(manager, name))
    }
    assert public_callables == {
        "protected_snapshots", "references_for", "lookup", "assert_reclaimable",
    }
