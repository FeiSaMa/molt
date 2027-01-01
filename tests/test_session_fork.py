"""Synthetic workspace tests for session forks."""

import fcntl
import multiprocessing as mp
import os
from uuid import uuid4

import pytest

from molt import session_fork as f
from molt import session_state as s


def child():
    return f"sess-{uuid4()}"


@pytest.fixture
def case(tmp_path):
    store = s.SessionStore(tmp_path, provenance="synthetic")
    sid = store.create_session()["session_id"]
    cid = store.create_checkpoint(sid, workspace_snapshot="sha256:" + "a" * 64)["checkpoint_id"]
    return store, sid, cid, child()


def tree(root):
    return {
        p: (
            p.stat().st_ino,
            p.stat().st_mode,
            p.stat().st_mtime_ns,
            p.read_bytes() if p.is_file() else None,
        )
        for p in [root, *root.rglob("*")]
    }


def test_history(case, tmp_path):
    store, a, x, b = case
    store.create_checkpoint(a)
    before = tree(tmp_path)
    assert store.plan_restore(a, x)["lineage_status"] == "no_recorded_origin"
    with pytest.raises(s.SessionNotFound):
        store.get_fork(b)
    assert tree(tmp_path) == before
    result = store.fork_session(a, x, b)
    assert store.create_session(b) == result["session"]
    assert store.list_checkpoints(b) == []
    assert result["origin_checkpoint"] == store.get_checkpoint(x)
    with pytest.raises(s.SessionNotFound):
        store.restore_session(b)
    for func in (store.restore_session, store.plan_restore):
        with pytest.raises(s.SessionInvalid):
            func(b, x)
    first = store.create_checkpoint(b)
    assert first["parent_checkpoint_id"] is None
    y = first["checkpoint_id"]
    z = store.create_checkpoint(b, workspace_snapshot="sha256:" + "b" * 64)["checkpoint_id"]
    plan = store.plan_restore(b, y)
    assert plan["lineage"][0]["origin_path"] == store.plan_restore(a, x)["path"]
    assert plan["lineage"][0]["fork"] == result["fork"]
    assert plan["workspace_snapshot"] is None and plan["snapshot_reason"] == "snapshot_ref_absent"
    assert plan["metadata_ready"] and plan["read_only"]
    assert not any(
        plan[k] for k in (*f.DENIAL, "can_restore", "snapshot_switched", "applied", "auto_execute")
    )
    second = store.plan_restore(b, z)
    assert [r["checkpoint_id"] for r in second["path"]] == [y, z]
    assert (
        second["snapshot_status"] == "unavailable"
        and second["snapshot_reason"] == "snapshot_unverified"
    )
    store.create_checkpoint(a)
    store.fork_session(a, x, child())
    before = tree(tmp_path)
    assert store.get_fork(b) == store.fork_session(a, x, b) == result
    assert store.plan_restore(b, y) == plan
    assert len(store.restore_session(b)) == 6
    assert tree(tmp_path) == before
    with pytest.raises(s.SessionConflict):
        store.fork_session(b, y, child())


def test_identity(case, tmp_path):
    store, a, x, b = case
    other = store.create_session()["session_id"]
    for cid in [None, "latest", [], "active"]:
        with pytest.raises(s.SessionInvalid):
            store.fork_session(a, cid, b)
    with pytest.raises(s.SessionInvalid):
        store.fork_session(other, x, b)
    with pytest.raises(s.SessionInvalid):
        store.fork_session(a, x, b[:19] + "3" + b[20:])
    with pytest.raises(s.SessionConflict):
        store.fork_session(a, x, other)
    assert not (tmp_path / s.STATE_NAME / f.F).exists()
    store.fork_session(a, x, b)
    for args in [(other, x, b), (a, store.create_checkpoint(a)["checkpoint_id"], b)]:
        with pytest.raises(s.SessionConflict):
            store.fork_session(*args)
    local = s.SessionStore(tmp_path)
    with pytest.raises(s.SessionConflict):
        local.fork_session(a, x, b)
    mixed = local.create_checkpoint(a)["checkpoint_id"]
    assert not store.plan_restore(a, mixed)["metadata_ready"]
    with pytest.raises(s.SessionConflict):
        store.fork_session(a, mixed, child())
    with pytest.raises(s.SessionInvalid):
        s.SessionStore(tmp_path, provenance="live").fork_session(a, x, child())
    store.fork_session(a, x, child())


@pytest.mark.parametrize("name", [f.S, f.C, f.F, f.H])
def test_busy(case, tmp_path, name):
    store, a, x, b = case
    store.fork_session(a, x, b)
    with (tmp_path / s.STATE_NAME / name).open() as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        for op in [
            lambda: store.get_fork(b),
            lambda: store.plan_restore(a, x),
            lambda: store.fork_session(a, x, b),
        ]:
            with pytest.raises(s.SessionBusy):
                op()


@pytest.mark.parametrize("name", [f.S, f.C, f.F, f.H])
@pytest.mark.parametrize("fault", ["missing", "mode", "partial", "link"])
def test_corruption(case, tmp_path, name, fault):
    store, a, x, b = case
    store.fork_session(a, x, b)
    path = tmp_path / s.STATE_NAME / name
    if fault == "missing":
        path.rename(tmp_path / name)
    elif fault == "mode":
        path.chmod(0o644)
    elif fault == "partial":
        path.write_bytes(path.read_bytes()[:-1])
    else:
        (tmp_path / name).hardlink_to(path)
    before = tree(tmp_path)
    for op in [
        lambda: store.get_fork(b),
        lambda: store.plan_restore(a, x),
        lambda: store.fork_session(a, x, b),
    ]:
        with pytest.raises(s.SessionCorrupt):
            op()
    assert before == tree(tmp_path)
    if name in (f.F, f.H):
        assert store.get_session(b)
        store.create_checkpoint(b)


def _worker(case, barrier, queue):
    store, *args = case
    barrier.wait(timeout=10)
    try:
        queue.put(store.fork_session(*args)["fork_record_digest"])
    except (s.SessionBusy, s.SessionConflict) as exc:
        queue.put(type(exc).__name__)


def test_processes(case):
    ctx = mp.get_context("spawn")
    queue = ctx.Queue()
    barrier = ctx.Barrier(4)
    workers = [ctx.Process(target=_worker, args=(case, barrier, queue)) for _ in range(4)]
    for proc in workers:
        proc.start()
    for proc in workers:
        proc.join(15)
        assert proc.exitcode == 0
    results = [queue.get(timeout=2) for _ in workers]
    store, _, _, sid = case
    digest = store.get_fork(sid)["fork_record_digest"]
    assert digest in results and set(results) <= {digest, "SessionBusy"}
    assert len(store.list_sessions()) == 2


def _interrupt(case, index, mode):
    store, *args = case
    original = getattr(os, mode)
    count = 0

    def hook(*values, **kw):
        nonlocal count
        count += 1
        if count == index:
            if mode == "write":
                original(values[0], values[1][:10])
            os._exit(71)
        return original(*values, **kw)

    setattr(os, mode, hook)
    store.fork_session(*args)


@pytest.mark.parametrize(
    "mode,index",
    [("fsync", n) for n in range(1, 8)] + [("write", n) for n in range(1, 4)] + [("replace", 1)],
)
def test_crash(case, mode, index, tmp_path):
    store, a, x, b = case
    proc = mp.get_context("spawn").Process(target=_interrupt, args=(case, index, mode))
    proc.start()
    proc.join(15)
    assert proc.exitcode == 71
    before = tree(tmp_path)
    if mode == "fsync" and index >= 6:
        assert store.get_fork(b) == store.fork_session(a, x, b)
    else:
        for op in [
            lambda: store.get_fork(b),
            lambda: store.plan_restore(a, x),
            lambda: store.fork_session(a, x, b),
        ]:
            with pytest.raises(s.SessionCorrupt):
                op()
        if mode == "write" and index == 3:
            with pytest.raises(s.SessionCorrupt):
                store.get_session(b)
        else:
            assert store.get_session(b) is None
    assert before == tree(tmp_path)


@pytest.mark.parametrize("index", [1, 2, 3])
def test_short_write(case, index, monkeypatch, tmp_path):
    store, a, x, b = case
    original = os.write
    count = 0

    def short(fd, data):
        nonlocal count
        count += 1
        return original(fd, data[:10] if count == index else data)

    monkeypatch.setattr(os, "write", short)
    with pytest.raises(OSError):
        store.fork_session(a, x, b)
    assert store.get_session(b) is None
    assert (tmp_path / s.STATE_NAME / [f.F, f.TEMP, f.S][index - 1]).read_bytes().count(
        b"\n"
    ) == int(index == 3)
    with pytest.raises(s.SessionCorrupt):
        store.get_fork(b)


@pytest.mark.parametrize("index", range(1, 8))
def test_sync_error(case, monkeypatch, index):
    store, a, x, b = case
    fsync = s._fsync
    count = 0

    def fail(fd):
        nonlocal count
        count += 1
        if index == count:
            raise OSError("sync error")
        fsync(fd)

    monkeypatch.setattr(s, "_fsync", fail)
    with pytest.raises(OSError, match="sync error"):
        store.fork_session(a, x, b)
    assert store.get_session(b) is None
    with pytest.raises(s.SessionCorrupt):
        store.get_fork(b)


@pytest.mark.parametrize(
    "fault", ["head", "tail", "digest", "extra", "seq", "point", "temp", "both"]
)
def test_anchor(case, tmp_path, fault):
    store, a, x, b = case
    first = store.fork_session(a, x, b)
    folder = tmp_path / s.STATE_NAME
    edges = folder / f.F
    head = folder / f.H
    raw = edges.read_bytes()
    old = head.read_bytes()
    second = store.fork_session(a, x, child())
    if fault == "head":
        head.write_bytes(old)
    elif fault == "tail":
        edges.write_bytes(raw)
    elif fault == "temp":
        (folder / f.TEMP).write_bytes(old)
    elif fault == "both":
        edges.rename(tmp_path / f.F)
        head.rename(tmp_path / f.H)
        with pytest.raises(s.SessionNotFound):
            store.get_fork(b)
        assert store.plan_restore(a, x)["lineage_status"] == "no_recorded_origin"
        return
    elif fault == "point":
        (folder / f.C).write_bytes(
            f._line(dict(first["origin_checkpoint"], workspace_snapshot=None))
        )
    else:
        edge = second["fork"]
        if fault == "digest":
            edge["session_digest"] = first["fork"]["session_digest"]
        if fault == "extra":
            edge["approval"] = True
        if fault == "seq":
            edge["seq"] = True
        edges.write_bytes(raw + f._line(edge))
        head.write_bytes(f._head(edge))
    assert store.restore_session(a, x)
    with pytest.raises(s.SessionCorrupt):
        store.get_fork(b)


def test_limit(case, monkeypatch, tmp_path):
    store, a, x, b = case
    original = store.fork_session(a, x, b)
    monkeypatch.setattr(s, "MAX_RECORDS", 2)
    before = tree(tmp_path)
    assert store.fork_session(a, x, b) == original
    with pytest.raises(s.SessionLimit):
        store.fork_session(a, x, child())
    assert before == tree(tmp_path)


def test_capacity_byte_limits(case, monkeypatch):
    record = {"seq": 1}
    monkeypatch.setattr(s, "MAX_JSON_BYTES", 2)
    with pytest.raises(s.SessionLimit):
        f._capacity(b"", record)
    monkeypatch.setattr(s, "MAX_JSON_BYTES", 64 * 1024)
    monkeypatch.setattr(s, "MAX_STATE_BYTES", 2)
    with pytest.raises(s.SessionLimit):
        f._capacity(b"", record)


@pytest.mark.parametrize("name", [f.F, f.TEMP])
def test_origin_file_create_failure(case, monkeypatch, tmp_path, name):
    store, a, x, b = case
    real_open = os.open

    def failing(path, flags, *args, **kwargs):
        if path == name and flags & os.O_CREAT:
            raise PermissionError("simulated create failure")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(f.os, "open", failing)
    with pytest.raises(PermissionError):
        store.fork_session(a, x, b)
    assert not (tmp_path / s.STATE_NAME / name).exists()
    if name == f.TEMP:
        with pytest.raises(s.SessionCorrupt):
            store.get_fork(b)
    else:
        with pytest.raises(s.SessionNotFound):
            store.get_fork(b)


def test_workspace_and_read_only(tmp_path):
    root = tmp_path / "new"
    root.mkdir()
    store = s.SessionStore(root)
    before = tree(tmp_path)
    with pytest.raises(s.SessionNotFound):
        store.get_fork(child())
    assert before == tree(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(root)
    with pytest.raises(s.SessionCorrupt):
        s.SessionStore(link).get_fork(child())
    with pytest.raises(s.SessionInvalid):
        s.SessionStore(root / "..").get_fork(child())


@pytest.mark.parametrize("index", [1, 2, 3])
def test_readback_mismatch(case, monkeypatch, index):
    store, a, x, b = case
    write = os.write
    read = s._read_checked
    count = 0
    armed = False

    def observe(fd, data):
        nonlocal count, armed
        count += 1
        armed = count == index
        return write(fd, data)

    def mismatch(fd, folder, name):
        nonlocal armed
        data = read(fd, folder, name)
        if armed:
            armed = False
            return data + b"!"
        return data

    monkeypatch.setattr(os, "write", observe)
    monkeypatch.setattr(s, "_read_checked", mismatch)
    with pytest.raises(s.SessionCorrupt):
        store.fork_session(a, x, b)
    assert store.get_session(b) is None
    with pytest.raises(s.SessionCorrupt):
        store.plan_restore(a, x)


def test_old_create_race_after_interrupted_publish(case, tmp_path, monkeypatch):
    store, a, x, b = case
    replace = os.replace

    def interrupt(*args, **kwargs):
        replace(*args, **kwargs)
        raise OSError("lost reply")

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(OSError):
        store.fork_session(a, x, b)
    store.create_session(b)
    store.create_checkpoint(b)
    before = tree(tmp_path)
    with pytest.raises(s.SessionCorrupt):
        store.fork_session(a, x, b)
    assert tree(tmp_path) == before


def test_replace_directory_before_head(case, tmp_path, monkeypatch):
    store, a, x, b = case
    write = os.write
    folder = tmp_path / s.STATE_NAME

    def move(fd, data):
        written = write(fd, data)
        if b"molt.session-fork-head" in data:
            folder.rename(tmp_path / "held")
            folder.mkdir(mode=0o700)
        return written

    monkeypatch.setattr(os, "write", move)
    with pytest.raises(s.SessionCorrupt):
        store.fork_session(a, x, b)
    assert not list(folder.iterdir())
    assert not (tmp_path / "held" / f.H).exists()


def test_no_writes_on_query(case, monkeypatch, tmp_path):
    store, a, x, b = case
    store.fork_session(a, x, b)
    point = store.create_checkpoint(b)["checkpoint_id"]
    before = tree(tmp_path)
    original = os.open

    def readonly(name, flags, *args, **kw):
        assert not flags & (os.O_CREAT | os.O_RDWR | os.O_WRONLY | os.O_TRUNC | os.O_APPEND)
        return original(name, flags, *args, **kw)

    monkeypatch.setattr(os, "open", readonly)
    store.plan_restore(b, point)
    store.get_fork(b)
    assert tree(tmp_path) == before


def _pause_before_child(case, published, resume):
    store, *args = case
    replace = os.replace

    def pause(*values, **options):
        replace(*values, **options)
        published.set()
        assert resume.wait(timeout=12)

    os.replace = pause
    store.fork_session(*args)


def test_interleaved_old_apis(case):
    store, source, point, sid = case
    ctx = mp.get_context("spawn")
    published = ctx.Event()
    resume = ctx.Event()
    process = ctx.Process(target=_pause_before_child, args=(case, published, resume))
    process.start()
    try:
        assert published.wait(timeout=10)
        for operation in (
            lambda: store.create_session(sid),
            lambda: store.create_checkpoint(source),
            lambda: store.get_session(sid),
            lambda: store.get_fork(sid),
            lambda: store.fork_session(source, point, sid),
            lambda: store.plan_restore(source, point),
            lambda: store.restore_session(source, point),
            lambda: store.list_sessions(),
            lambda: store.list_checkpoints(source),
        ):
            with pytest.raises(s.SessionBusy):
                operation()
    finally:
        resume.set()
        process.join(15)
    assert process.exitcode == 0
    assert store.create_session(sid) == store.get_fork(sid)["session"]
    assert len(store.list_checkpoints(source)) == 1


def test_verified_reopen_after_legacy_writes(case, tmp_path, monkeypatch):
    store, source, point, sid = case
    first = store.fork_session(source, point, sid)
    with monkeypatch.context() as patch:

        def forbidden(*args, **kwargs):
            raise AssertionError("legacy entry depended on origin records")

        patch.setattr(f, "_locked", forbidden)
        legacy = s.SessionStore(tmp_path, provenance="synthetic")
        assert legacy.get_session(sid) == first["session"]
        child_point = legacy.create_checkpoint(sid)["checkpoint_id"]
        legacy.create_session()
        legacy.create_checkpoint(source)
        assert legacy.restore_session(sid)["checkpoint_id"] == child_point
    reopened = s.SessionStore(tmp_path, provenance="synthetic")
    assert reopened.get_fork(sid) == first
    assert reopened.plan_restore(sid, child_point)["lineage"][0]["fork"] == first["fork"]


def test_unrelated_workflow_state(case, tmp_path):
    store, source, point, sid = case
    for directory in ("run-state", "permission-state", "project-state"):
        folder = tmp_path / directory
        folder.mkdir()
        (folder / "synthetic").write_bytes(b"synthetic")
    before = tree(tmp_path)
    store.fork_session(source, point, sid)
    result = store.plan_restore(source, point)
    assert result["snapshot_status"] == "unavailable"
    after = tree(tmp_path)
    assert before.keys() ^ after.keys() == {tmp_path / s.STATE_NAME / n for n in (f.F, f.H)}
    for path, entry in before.items():
        if path not in (tmp_path / s.STATE_NAME, tmp_path / s.STATE_NAME / f.S):
            assert after[path] == entry


def test_second_publication_stops_all_new_queries(case, tmp_path, monkeypatch):
    store, a, x, b = case
    store.fork_session(a, x, b)
    y = store.create_checkpoint(b)["checkpoint_id"]
    folder = tmp_path / s.STATE_NAME
    original = (folder / f.F).read_bytes()
    anchor = (folder / f.H).read_bytes()

    def fail(*args, **kwargs):
        raise OSError("replacement failed")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        store.fork_session(a, x, child())
    assert (folder / f.F).read_bytes().startswith(original)
    assert (folder / f.H).read_bytes() == anchor
    assert (folder / f.TEMP).exists()
    with pytest.raises(s.SessionCorrupt):
        store.get_fork(b)
    with pytest.raises(s.SessionCorrupt):
        store.plan_restore(b, y)
    assert store.restore_session(b, y)["checkpoint_id"] == y


def test_file_and_directory_modes(case, tmp_path):
    store, a, x, b = case
    store.fork_session(a, x, b)
    folder = tmp_path / s.STATE_NAME
    folder.chmod(0o755)
    with pytest.raises(s.SessionCorrupt):
        store.plan_restore(a, x)
    folder.chmod(0o700)
    head = folder / f.H
    old = tmp_path / "head"
    head.rename(old)
    head.symlink_to(old)
    with pytest.raises(s.SessionCorrupt):
        store.get_fork(b)


def test_explicit_early_prefix_and_mixed_child(case, tmp_path):
    store, a, x, b = case
    for _ in range(2):
        x = store.create_checkpoint(a)["checkpoint_id"]
    store.fork_session(a, x, b)
    parent = store.create_checkpoint(b)["checkpoint_id"]
    foreign = s.SessionStore(tmp_path).create_checkpoint(b)["checkpoint_id"]
    plan = store.plan_restore(b, foreign)
    assert len(plan["lineage"][0]["origin_path"]) == 3
    assert not plan["provenance_consistent"]
    assert plan["metadata_reason"] == "mixed_provenance"
    assert store.plan_restore(b, parent)["metadata_ready"]
