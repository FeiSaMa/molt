from __future__ import annotations

import fcntl
import os
import re
import stat
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from molt import session_state
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.session_state import (
    CHECKPOINT_FORMAT,
    CHECKPOINT_KIND,
    CHECKPOINTS_NAME,
    SESSION_FORMAT,
    SESSION_KIND,
    SESSIONS_NAME,
    STATE_NAME,
    SessionBusy,
    SessionConflict,
    SessionCorrupt,
    SessionInvalid,
    SessionLimit,
    SessionNotFound,
    SessionStore,
)

SESS = "sess-11111111-1111-4111-8111-111111111111"
SESS2 = "sess-22222222-2222-4222-8222-222222222222"
SESS3 = "sess-33333333-3333-4333-8333-333333333333"
CHK = "chk-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
SNAP = "sha256:" + "11" * 32
SNAP2 = "sha256:" + "22" * 32


def _sid(number: int) -> str:
    return f"sess-{number:08x}-1111-4111-8111-111111111111"


def _cid(number: int) -> str:
    return f"chk-{number:08x}-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def _store(workspace, *, provenance="synthetic"):
    return SessionStore(workspace, provenance=provenance)


def _make_sidecar(workspace, *, sessions_raw=b"", checkpoints_raw=b""):
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    sidecar.chmod(0o700)
    paths = []
    for name, raw in (
        (SESSIONS_NAME, sessions_raw),
        (CHECKPOINTS_NAME, checkpoints_raw),
    ):
        path = sidecar / name
        if raw is not None:
            path.write_bytes(raw)
            path.chmod(0o600)
        paths.append(path)
    return sidecar, paths


def _build_sessions(specs) -> bytes:
    prev = None
    lines = []
    for index, spec in enumerate(specs, 1):
        record = {
            "format": spec.get("format", SESSION_FORMAT),
            "kind": spec.get("kind", SESSION_KIND),
            "session_id": spec.get("session_id", _sid(index)),
            "created_at": spec.get("created_at", "2026-12-30T00:00:00+00:00"),
            "provenance": spec.get("provenance", "synthetic"),
            "seq": spec.get("seq", index),
            "prev": spec.get("prev", prev),
        }
        line = canonical_json_bytes(record) + b"\n"
        lines.append(line)
        prev = sha256_bytes(line)
    return b"".join(lines)


def _build_checkpoints(specs) -> bytes:
    prev = None
    lines = []
    last_by_session: dict[str, str] = {}
    for index, spec in enumerate(specs, 1):
        session_id = spec.get("session_id", SESS)
        if "parent_checkpoint_id" in spec:
            parent = spec["parent_checkpoint_id"]
        else:
            parent = last_by_session.get(session_id)
        record = {
            "format": spec.get("format", CHECKPOINT_FORMAT),
            "kind": spec.get("kind", CHECKPOINT_KIND),
            "checkpoint_id": spec.get("checkpoint_id", _cid(index)),
            "session_id": session_id,
            "parent_checkpoint_id": parent,
            "workspace_snapshot": spec.get("workspace_snapshot", None),
            "created_at": spec.get("created_at", "2026-12-30T00:00:00+00:00"),
            "provenance": spec.get("provenance", "synthetic"),
            "seq": spec.get("seq", index),
            "prev": spec.get("prev", prev),
        }
        line = canonical_json_bytes(record) + b"\n"
        lines.append(line)
        prev = sha256_bytes(line)
        last_by_session[session_id] = record["checkpoint_id"]
    return b"".join(lines)


def _tree(root: Path):
    entries = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            entries[relative] = ("symlink", os.readlink(path))
        elif path.is_file():
            entries[relative] = (
                "file", stat.S_IMODE(info.st_mode), info.st_size,
                info.st_mtime_ns, path.read_bytes(),
            )
        else:
            entries[relative] = ("dir", stat.S_IMODE(info.st_mode), info.st_mtime_ns)
    return entries


def test_create_session_permissions_chain_and_idempotency(tmp_path):
    store = _store(tmp_path)
    first = store.create_session()
    assert re.fullmatch(
        r"sess-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        first["session_id"],
    )
    assert set(first) == {
        "format", "kind", "session_id", "created_at", "provenance", "seq", "prev",
    }
    assert first["format"] == SESSION_FORMAT
    assert first["kind"] == SESSION_KIND
    assert first["provenance"] == "synthetic"
    assert first["seq"] == 1
    assert first["prev"] is None
    assert datetime.fromisoformat(first["created_at"]).utcoffset() == timedelta(0)

    sidecar = tmp_path / STATE_NAME
    path = sidecar / SESSIONS_NAME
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
    assert store.sessions_path == path
    assert not store.checkpoints_path.exists()

    second = store.create_session()
    assert second["seq"] == 2
    assert second["prev"] == sha256_bytes(raw)
    lines = path.read_bytes().split(b"\n")
    assert lines[-1] == b""
    assert lines[0] + b"\n" == raw
    assert lines[1] + b"\n" == canonical_json_bytes(second) + b"\n"

    explicit = store.create_session(SESS)
    assert explicit["session_id"] == SESS
    assert explicit["seq"] == 3
    raw_before = path.read_bytes()
    size_before = path.stat().st_size
    assert store.create_session(SESS) == explicit
    assert path.read_bytes() == raw_before
    assert path.stat().st_size == size_before
    assert store.get_session(SESS) == explicit
    assert store.list_sessions() == [first, second, explicit]

    reopened = _store(tmp_path)
    assert reopened.get_session(SESS) == explicit
    assert reopened.list_sessions() == [first, second, explicit]
    assert reopened.create_session(SESS) == explicit
    assert len(reopened.list_sessions()) == 3

    with pytest.raises(SessionConflict):
        _store(tmp_path, provenance="other").create_session(SESS)
    assert path.read_bytes() == raw_before
    assert store.get_session(SESS) == explicit


def test_rejects_invalid_session_ids_provenance_and_workspace(tmp_path):
    store = _store(tmp_path)
    bad_ids = [
        "", "sess-", "not-a-session", "sess-not-a-uuid",
        "SESS-" + SESS.split("-", 1)[1],
        "sess-" + "A" * 8 + "-1111-4111-8111-111111111111",
        "sess-11111111111141118111111111111111",
        "chk-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        5,
    ]
    for bad in bad_ids:
        with pytest.raises(SessionInvalid):
            store.create_session(bad)
        with pytest.raises(SessionInvalid):
            store.get_session(bad)
    assert not (tmp_path / STATE_NAME).exists()

    for provenance in ("", " ", "bad\nprovenance", "x" * 401, 5, None):
        with pytest.raises(SessionInvalid):
            SessionStore(tmp_path, provenance=provenance)
    with pytest.raises(SessionInvalid):
        SessionStore("relative-workspace", provenance="local")


def test_read_only_queries_do_not_create_sidecar(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    assert store.get_session(SESS) is None
    assert store.list_sessions() == []
    assert store.get_checkpoint(CHK) is None
    assert store.list_checkpoints() == []
    with pytest.raises(SessionNotFound):
        store.restore_session(SESS)
    assert not (workspace / STATE_NAME).exists()

    session = store.create_session(SESS)
    assert session["session_id"] == SESS
    assert store.list_checkpoints() == []
    assert store.get_checkpoint(CHK) is None
    with pytest.raises(SessionNotFound):
        store.restore_session(SESS)
    assert not (workspace / STATE_NAME / CHECKPOINTS_NAME).exists()


def test_checkpoint_linear_chain_idempotency_and_conflicts(tmp_path):
    store = _store(tmp_path)
    store.create_session(SESS)
    cp1 = store.create_checkpoint(SESS)
    assert re.fullmatch(
        r"chk-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        cp1["checkpoint_id"],
    )
    assert set(cp1) == {
        "format", "kind", "checkpoint_id", "session_id", "parent_checkpoint_id",
        "workspace_snapshot", "created_at", "provenance", "seq", "prev",
    }
    assert cp1["format"] == CHECKPOINT_FORMAT
    assert cp1["kind"] == CHECKPOINT_KIND
    assert cp1["session_id"] == SESS
    assert cp1["parent_checkpoint_id"] is None
    assert cp1["workspace_snapshot"] is None
    assert cp1["provenance"] == "synthetic"
    assert cp1["seq"] == 1
    assert cp1["prev"] is None
    assert datetime.fromisoformat(cp1["created_at"]).utcoffset() == timedelta(0)

    path = store.checkpoints_path
    dir_info = (tmp_path / STATE_NAME).stat()
    file_info = path.stat()
    assert stat.S_IMODE(dir_info.st_mode) == 0o700
    assert stat.S_ISREG(file_info.st_mode)
    assert stat.S_IMODE(file_info.st_mode) == 0o600
    assert file_info.st_uid == os.getuid()
    assert file_info.st_nlink == 1
    raw1 = path.read_bytes()
    assert raw1 == canonical_json_bytes(cp1) + b"\n"

    cp2 = store.create_checkpoint(SESS, workspace_snapshot=SNAP)
    assert cp2["parent_checkpoint_id"] == cp1["checkpoint_id"]
    assert cp2["seq"] == 2
    assert cp2["prev"] == sha256_bytes(raw1)
    assert cp2["workspace_snapshot"] == SNAP

    cp3 = store.create_checkpoint(
        SESS, checkpoint_id=CHK, workspace_snapshot=SNAP2,
    )
    assert cp3["checkpoint_id"] == CHK
    assert cp3["parent_checkpoint_id"] == cp2["checkpoint_id"]
    assert cp3["seq"] == 3
    raw_before = path.read_bytes()
    size_before = path.stat().st_size

    assert store.create_checkpoint(
        SESS, checkpoint_id=CHK, workspace_snapshot=SNAP2,
    ) == cp3
    assert store.create_checkpoint(
        SESS, checkpoint_id=CHK,
        parent_checkpoint_id=cp2["checkpoint_id"],
        workspace_snapshot=SNAP2,
    ) == cp3
    assert path.read_bytes() == raw_before
    assert path.stat().st_size == size_before

    for kwargs in (
        {"workspace_snapshot": SNAP},
        {"workspace_snapshot": None},
        {"parent_checkpoint_id": cp1["checkpoint_id"]},
        {"parent_checkpoint_id": cp2["checkpoint_id"]},
        {"parent_checkpoint_id": cp1["checkpoint_id"], "workspace_snapshot": SNAP2},
    ):
        with pytest.raises(SessionConflict):
            store.create_checkpoint(SESS, checkpoint_id=CHK, **kwargs)
    with pytest.raises(SessionConflict):
        _store(tmp_path, provenance="other").create_checkpoint(
            SESS, checkpoint_id=CHK, workspace_snapshot=SNAP2,
        )
    assert path.read_bytes() == raw_before

    store.create_session(SESS2)
    with pytest.raises(SessionConflict):
        store.create_checkpoint(
            SESS2, checkpoint_id=CHK, workspace_snapshot=SNAP2,
        )
    assert path.read_bytes() == raw_before
    cp_other = store.create_checkpoint(SESS2)
    assert cp_other["parent_checkpoint_id"] is None
    assert cp_other["seq"] == 4

    with pytest.raises(SessionConflict):
        store.create_checkpoint(
            SESS, checkpoint_id=_cid(90),
            parent_checkpoint_id=cp1["checkpoint_id"],
        )
    with pytest.raises(SessionConflict):
        store.create_checkpoint(
            SESS, checkpoint_id=_cid(91),
            parent_checkpoint_id=_cid(99),
        )
    with pytest.raises(SessionInvalid):
        store.create_checkpoint(
            SESS, checkpoint_id=_cid(92),
            parent_checkpoint_id=cp_other["checkpoint_id"],
        )

    cp4 = store.create_checkpoint(
        SESS, checkpoint_id=_cid(4),
        parent_checkpoint_id=CHK, workspace_snapshot=SNAP,
    )
    assert cp4["parent_checkpoint_id"] == CHK
    assert cp4["seq"] == 5
    raw_after = path.read_bytes()
    with pytest.raises(SessionConflict):
        store.create_checkpoint(
            SESS, checkpoint_id=_cid(5),
            parent_checkpoint_id=CHK,
        )
    assert path.read_bytes() == raw_after

    assert store.get_checkpoint(cp1["checkpoint_id"]) == cp1
    assert store.get_checkpoint(_cid(99)) is None
    assert store.list_checkpoints(SESS) == [cp1, cp2, cp3, cp4]
    assert store.list_checkpoints(SESS2) == [cp_other]
    assert store.list_checkpoints() == [cp1, cp2, cp3, cp_other, cp4]

    with pytest.raises(SessionNotFound):
        store.create_checkpoint(_sid(77))
    assert path.read_bytes() == raw_after

    for snapshot in (
        "", "latest", "active", "main", "HEAD", "refs/heads/main",
        "sha256:", "sha256:abc", "sha256:" + "A" * 64, "11" * 32, "v1",
    ):
        with pytest.raises(SessionInvalid):
            store.create_checkpoint(SESS, workspace_snapshot=snapshot)
    for bad_session in ("", "not-a-session", SESS2 + "x"):
        with pytest.raises(SessionInvalid):
            store.create_checkpoint(bad_session)
    for bad_checkpoint in ("", "chk-bad", "sess-11111111-1111-4111-8111-111111111111"):
        with pytest.raises(SessionInvalid):
            store.create_checkpoint(SESS, checkpoint_id=bad_checkpoint)
    with pytest.raises(SessionInvalid):
        store.create_checkpoint(SESS, parent_checkpoint_id="bad-parent")
    with pytest.raises(SessionInvalid):
        store.get_checkpoint("bad-checkpoint")
    with pytest.raises(SessionInvalid):
        store.list_checkpoints("bad-session")
    assert path.read_bytes() == raw_after


def test_restore_session_is_read_only_and_never_switches_snapshot(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.create_session(SESS)
    cp1 = store.create_checkpoint(SESS, workspace_snapshot=SNAP)
    cp2 = store.create_checkpoint(SESS, workspace_snapshot=SNAP2)
    (workspace / "active.json").write_text(
        '{"snapshot": "' + SNAP2 + '"}\n', encoding="utf-8",
    )
    (workspace / "STATE").write_text("kernel-state-sentinel\n", encoding="utf-8")
    nested = workspace / "nested"
    nested.mkdir(mode=0o700)
    (nested / "file").write_bytes(b"workspace-bytes")
    before = _tree(workspace)

    result = store.restore_session(SESS)
    assert result == {
        "session_id": SESS,
        "checkpoint_id": cp2["checkpoint_id"],
        "checkpoint": cp2,
        "workspace_snapshot": SNAP2,
        "snapshot_switched": False,
        "applied": False,
    }
    explicit = store.restore_session(SESS, cp1["checkpoint_id"])
    assert explicit == {
        "session_id": SESS,
        "checkpoint_id": cp1["checkpoint_id"],
        "checkpoint": cp1,
        "workspace_snapshot": SNAP,
        "snapshot_switched": False,
        "applied": False,
    }
    assert _tree(workspace) == before

    from molt.kernel_client import KernelClient

    def refuse(self, method, params=None):
        raise AssertionError("restore_session must not call the kernel")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(KernelClient, "call", refuse)
        assert store.restore_session(SESS)["checkpoint_id"] == cp2["checkpoint_id"]
    assert _tree(workspace) == before

    with pytest.raises(SessionNotFound):
        store.restore_session(_sid(99))
    with pytest.raises(SessionNotFound):
        store.restore_session(SESS, _cid(99))
    store.create_session(SESS2)
    cp_other = store.create_checkpoint(SESS2)
    with pytest.raises(SessionInvalid):
        store.restore_session(SESS, cp_other["checkpoint_id"])
    store.create_session(SESS3)
    with pytest.raises(SessionNotFound):
        store.restore_session(SESS3)
    with pytest.raises(SessionInvalid):
        store.restore_session("bad")
    with pytest.raises(SessionInvalid):
        store.restore_session(SESS, "bad")


def test_missing_sidecar_restore_does_not_create_directory(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    with pytest.raises(SessionNotFound):
        _store(workspace).restore_session(SESS)
    assert not (workspace / STATE_NAME).exists()


def test_corrupt_session_chain_fails_closed(tmp_path):
    valid = _build_sessions([{"session_id": SESS}])
    cases = {
        "truncated": valid[:-5],
        "partial_line": valid + b'{"format":',
        "bad_json": b"{not json}\n",
        "noncanonical": valid.replace(
            b'"format":"molt.session/1"', b'"format": "molt.session/1"', 1,
        ),
        "empty_line": valid + b"\n",
        "seq_gap": _build_sessions([
            {"session_id": SESS}, {"session_id": _sid(2), "seq": 3},
        ]),
        "prev_wrong": _build_sessions([
            {"session_id": SESS},
            {"session_id": _sid(2), "prev": "0" * 64},
        ]),
        "duplicate_id": _build_sessions([
            {"session_id": SESS}, {"session_id": SESS},
        ]),
        "wrong_format": _build_sessions([
            {"session_id": SESS, "format": "molt.session/2"},
        ]),
        "wrong_kind": _build_sessions([
            {"session_id": SESS, "kind": "other"},
        ]),
        "bad_session_id": _build_sessions([{"session_id": "not-a-session"}]),
        "bad_provenance": _build_sessions([
            {"session_id": SESS, "provenance": "bad\nprovenance"},
        ]),
    }
    for name, raw in cases.items():
        workspace = tmp_path / name
        workspace.mkdir(mode=0o700)
        _make_sidecar(workspace, sessions_raw=raw, checkpoints_raw=b"")
        store = _store(workspace)
        with pytest.raises(SessionCorrupt):
            store.list_sessions()
        with pytest.raises(SessionCorrupt):
            store.get_session(SESS)
        with pytest.raises(SessionCorrupt):
            store.create_session(_sid(9))
        with pytest.raises(SessionCorrupt):
            store.list_checkpoints()
        with pytest.raises(SessionCorrupt):
            store.restore_session(SESS)
        assert (workspace / STATE_NAME / SESSIONS_NAME).read_bytes() == raw


def test_corrupt_checkpoint_chain_and_references_fail_closed(tmp_path):
    sessions_valid = _build_sessions([
        {"session_id": SESS}, {"session_id": SESS2},
    ])
    valid = _build_checkpoints([
        {"checkpoint_id": CHK, "session_id": SESS},
    ])
    cases = {
        "truncated": (sessions_valid, valid[:-5]),
        "partial_line": (sessions_valid, valid + b'{"format":'),
        "bad_json": (sessions_valid, b"{not json}\n"),
        "noncanonical": (
            sessions_valid,
            valid.replace(
                b'"format":"molt.session-checkpoint/1"',
                b'"format": "molt.session-checkpoint/1"', 1,
            ),
        ),
        "empty_line": (sessions_valid, valid + b"\n"),
        "seq_gap": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS},
                {"checkpoint_id": _cid(2), "session_id": SESS, "seq": 3},
            ]),
        ),
        "prev_wrong": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS},
                {"checkpoint_id": _cid(2), "session_id": SESS, "prev": "0" * 64},
            ]),
        ),
        "duplicate_id": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS},
                {"checkpoint_id": CHK, "session_id": SESS, "parent_checkpoint_id": None},
            ]),
        ),
        "wrong_format": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS, "format": "molt.session-checkpoint/2"},
            ]),
        ),
        "wrong_kind": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS, "kind": "other"},
            ]),
        ),
        "mutable_snapshot": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS, "workspace_snapshot": "latest"},
            ]),
        ),
        "active_snapshot": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS, "workspace_snapshot": "active"},
            ]),
        ),
        "unknown_session": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": _sid(99)},
            ]),
        ),
        "parent_missing": (
            sessions_valid,
            _build_checkpoints([
                {
                    "checkpoint_id": CHK, "session_id": SESS,
                    "parent_checkpoint_id": _cid(99),
                },
            ]),
        ),
        "parent_cross_session": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS, "parent_checkpoint_id": None},
                {
                    "checkpoint_id": _cid(2), "session_id": SESS2,
                    "parent_checkpoint_id": CHK,
                },
            ]),
        ),
        "non_linear_fork": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS, "parent_checkpoint_id": None},
                {
                    "checkpoint_id": _cid(2), "session_id": SESS,
                    "parent_checkpoint_id": CHK,
                },
                {
                    "checkpoint_id": _cid(3), "session_id": SESS,
                    "parent_checkpoint_id": CHK,
                },
            ]),
        ),
        "double_root": (
            sessions_valid,
            _build_checkpoints([
                {"checkpoint_id": CHK, "session_id": SESS, "parent_checkpoint_id": None},
                {
                    "checkpoint_id": _cid(2), "session_id": SESS,
                    "parent_checkpoint_id": None,
                },
            ]),
        ),
    }
    for name, (sessions_raw, checkpoints_raw) in cases.items():
        workspace = tmp_path / name
        workspace.mkdir(mode=0o700)
        _make_sidecar(
            workspace,
            sessions_raw=sessions_raw,
            checkpoints_raw=checkpoints_raw,
        )
        store = _store(workspace)
        with pytest.raises(SessionCorrupt):
            store.list_checkpoints()
        with pytest.raises(SessionCorrupt):
            store.get_checkpoint(CHK)
        with pytest.raises(SessionCorrupt):
            store.list_checkpoints(SESS)
        with pytest.raises(SessionCorrupt):
            store.create_checkpoint(SESS, checkpoint_id=_cid(77))
        with pytest.raises(SessionCorrupt):
            store.restore_session(SESS)
        assert (
            workspace / STATE_NAME / CHECKPOINTS_NAME
        ).read_bytes() == checkpoints_raw


def test_unsafe_filesystem_entries_are_rejected(tmp_path):
    workspace = tmp_path / "wrong-sidecar-mode"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.create_session(SESS)
    store.create_checkpoint(SESS, workspace_snapshot=SNAP)
    (workspace / STATE_NAME).chmod(0o755)
    for call in (
        lambda: store.get_session(SESS),
        lambda: store.list_sessions(),
        lambda: store.create_session(_sid(2)),
        lambda: store.get_checkpoint(CHK),
        lambda: store.list_checkpoints(),
        lambda: store.create_checkpoint(SESS),
        lambda: store.restore_session(SESS),
    ):
        with pytest.raises(SessionCorrupt):
            call()

    workspace = tmp_path / "wrong-session-file-mode"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.create_session(SESS)
    store.sessions_path.chmod(0o644)
    with pytest.raises(SessionCorrupt):
        store.get_session(SESS)
    with pytest.raises(SessionCorrupt):
        store.create_session(_sid(2))

    workspace = tmp_path / "wrong-checkpoint-file-mode"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.create_session(SESS)
    cp = store.create_checkpoint(SESS)
    store.checkpoints_path.chmod(0o644)
    with pytest.raises(SessionCorrupt):
        store.get_checkpoint(cp["checkpoint_id"])
    with pytest.raises(SessionCorrupt):
        store.list_checkpoints()
    with pytest.raises(SessionCorrupt):
        store.create_checkpoint(SESS)
    with pytest.raises(SessionCorrupt):
        store.restore_session(SESS)

    workspace = tmp_path / "symlink-sidecar"
    workspace.mkdir(mode=0o700)
    target = tmp_path / "outside-dir"
    target.mkdir(mode=0o700)
    (workspace / STATE_NAME).symlink_to(target, target_is_directory=True)
    store = _store(workspace)
    with pytest.raises(SessionCorrupt):
        store.list_sessions()
    with pytest.raises(SessionCorrupt):
        store.create_session(SESS)

    workspace = tmp_path / "symlink-session-file"
    workspace.mkdir(mode=0o700)
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    outside = tmp_path / "outside-sessions.jsonl"
    outside.write_bytes(_build_sessions([{"session_id": SESS}]))
    outside.chmod(0o600)
    (sidecar / SESSIONS_NAME).symlink_to(outside)
    with pytest.raises(SessionCorrupt):
        _store(workspace).list_sessions()

    workspace = tmp_path / "symlink-checkpoint-file"
    workspace.mkdir(mode=0o700)
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    (sidecar / SESSIONS_NAME).write_bytes(_build_sessions([{"session_id": SESS}]))
    (sidecar / SESSIONS_NAME).chmod(0o600)
    outside = tmp_path / "outside-checkpoints.jsonl"
    outside.write_bytes(_build_checkpoints([{"checkpoint_id": CHK, "session_id": SESS}]))
    outside.chmod(0o600)
    (sidecar / CHECKPOINTS_NAME).symlink_to(outside)
    with pytest.raises(SessionCorrupt):
        _store(workspace).list_checkpoints()

    workspace = tmp_path / "hardlink-session-file"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.create_session(SESS)
    os.link(store.sessions_path, workspace / "alias.jsonl")
    with pytest.raises(SessionCorrupt):
        store.get_session(SESS)
    with pytest.raises(SessionCorrupt):
        store.create_session(_sid(2))

    workspace = tmp_path / "hardlink-checkpoint-file"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.create_session(SESS)
    store.create_checkpoint(SESS)
    os.link(store.checkpoints_path, workspace / "alias-checkpoints.jsonl")
    with pytest.raises(SessionCorrupt):
        store.list_checkpoints()
    with pytest.raises(SessionCorrupt):
        store.create_checkpoint(SESS)

    workspace = tmp_path / "file-is-directory"
    workspace.mkdir(mode=0o700)
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    (sidecar / SESSIONS_NAME).mkdir(mode=0o600)
    store = _store(workspace)
    with pytest.raises(SessionCorrupt):
        store.list_sessions()
    with pytest.raises(SessionCorrupt):
        store.create_session(SESS)

    workspace = tmp_path / "symlink-workspace"
    real_workspace = tmp_path / "real-workspace"
    real_workspace.mkdir(mode=0o700)
    workspace.symlink_to(real_workspace, target_is_directory=True)
    with pytest.raises(SessionCorrupt):
        _store(workspace).list_sessions()


def test_busy_lock_raises_session_busy_not_corrupt(tmp_path):
    store = _store(tmp_path)
    store.create_session(SESS)
    cp = store.create_checkpoint(SESS, workspace_snapshot=SNAP)

    session_fd = os.open(store.sessions_path, os.O_RDWR)
    try:
        fcntl.flock(session_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(SessionBusy):
            store.get_session(SESS)
        with pytest.raises(SessionBusy):
            store.list_sessions()
        with pytest.raises(SessionBusy):
            store.create_session(_sid(2))
        with pytest.raises(SessionBusy):
            store.list_checkpoints()
        with pytest.raises(SessionBusy):
            store.create_checkpoint(SESS)
        with pytest.raises(SessionBusy):
            store.restore_session(SESS)
    finally:
        os.close(session_fd)

    checkpoint_fd = os.open(store.checkpoints_path, os.O_RDWR)
    try:
        fcntl.flock(checkpoint_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(SessionBusy):
            store.get_checkpoint(cp["checkpoint_id"])
        with pytest.raises(SessionBusy):
            store.list_checkpoints()
        with pytest.raises(SessionBusy):
            store.create_checkpoint(SESS)
        with pytest.raises(SessionBusy):
            store.restore_session(SESS)
        assert store.get_session(SESS)["session_id"] == SESS
    finally:
        os.close(checkpoint_fd)

    checkpoint_fd = os.open(store.checkpoints_path, os.O_RDONLY)
    try:
        fcntl.flock(checkpoint_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with pytest.raises(SessionBusy):
            store.create_checkpoint(SESS)
        assert store.get_checkpoint(cp["checkpoint_id"]) == cp
        assert store.list_checkpoints() == [cp]
        assert store.restore_session(SESS)["checkpoint_id"] == cp["checkpoint_id"]
    finally:
        os.close(checkpoint_fd)

    session_fd = os.open(store.sessions_path, os.O_RDONLY)
    try:
        fcntl.flock(session_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        with pytest.raises(SessionBusy):
            store.create_session(_sid(2))
        assert store.get_session(SESS)["session_id"] == SESS
    finally:
        os.close(session_fd)
    assert store.get_session(SESS)["session_id"] == SESS


def test_resource_limits_are_enforced(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.create_session(SESS)
    with monkeypatch.context() as patch:
        patch.setattr(session_state, "MAX_RECORDS", 1)
        with pytest.raises(SessionLimit):
            store.create_session(_sid(2))
    assert len(store.list_sessions()) == 1

    workspace = tmp_path / "checkpoint-limit"
    workspace.mkdir(mode=0o700)
    cp_store = _store(workspace)
    cp_store.create_session(SESS)
    cp_store.create_checkpoint(SESS)
    with monkeypatch.context() as patch:
        patch.setattr(session_state, "MAX_RECORDS", 1)
        with pytest.raises(SessionLimit):
            cp_store.create_checkpoint(SESS)
    assert len(cp_store.list_checkpoints()) == 1

    workspace = tmp_path / "line-limit"
    workspace.mkdir(mode=0o700)
    line_store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(session_state, "MAX_JSON_BYTES", 16)
        with pytest.raises(SessionLimit):
            line_store.create_session(SESS)
    assert line_store.sessions_path.read_bytes() == b""
    assert line_store.get_session(SESS) is None

    workspace = tmp_path / "byte-limit"
    workspace.mkdir(mode=0o700)
    byte_store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(session_state, "MAX_STATE_BYTES", 16)
        with pytest.raises(SessionLimit):
            byte_store.create_session(SESS)
    assert byte_store.sessions_path.read_bytes() == b""
    assert byte_store.get_session(SESS) is None


def test_short_write_and_readback_failure_roll_back(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.create_session(SESS)
    path = store.sessions_path
    raw = path.read_bytes()
    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[: len(data) // 2])

    with monkeypatch.context() as patch:
        patch.setattr(session_state.os, "write", short_write)
        with pytest.raises(OSError, match="short append"):
            store.create_session(_sid(2))
    assert path.read_bytes() == raw
    assert store.get_session(_sid(2)) is None

    cp = store.create_checkpoint(SESS)
    cp_path = store.checkpoints_path
    cp_raw = cp_path.read_bytes()
    real_fsync = session_state._fsync
    real_read = session_state._read_fd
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
        patch.setattr(session_state, "_fsync", tracking_fsync)
        patch.setattr(session_state, "_read_fd", truncated_readback)
        with pytest.raises(SessionCorrupt):
            store.create_checkpoint(SESS, workspace_snapshot=SNAP)
    assert cp_path.read_bytes() == cp_raw
    assert store.list_checkpoints() == [cp]


def _real_kernel_restore(root: Path, monkeypatch):
    from test_kernel_transactions import _binary, _server
    from test_project_cli import _project, _setup

    from molt.kernel_client import KernelClient
    from molt.versioning import VersionSandbox

    kernel = _binary()
    workspace, config = _setup(root, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        (edit / "opencode.json").write_bytes(b"snapshot A")
        snap_a = _project(config, "save", "--reason", "snapshot A")
        (edit / "opencode.json").write_bytes(b"snapshot B")
        snap_b = _project(config, "save", "--reason", "snapshot B")
        before = VersionSandbox(workspace).workspace_status()
        assert before["active"] == snap_b["snapshot"]
        store = SessionStore(workspace, provenance="synthetic")
        session = store.create_session()
        cp_a = store.create_checkpoint(
            session["session_id"], workspace_snapshot="sha256:" + snap_a["snapshot"],
        )
        cp_b = store.create_checkpoint(
            session["session_id"], workspace_snapshot="sha256:" + snap_b["snapshot"],
        )

        def refuse(self, method, params=None):
            raise AssertionError("restore_session must not call the kernel")

        with monkeypatch.context() as patch:
            patch.setattr(KernelClient, "call", refuse)
            restored = store.restore_session(
                session["session_id"], cp_a["checkpoint_id"],
            )
            latest = store.restore_session(session["session_id"])
            child = "sess-00000000-0000-4000-8000-000000000001"
            store.fork_session(session["session_id"], cp_a["checkpoint_id"], child)
            target = store.create_checkpoint(child, workspace_snapshot=cp_a["workspace_snapshot"])
            plan = store.plan_restore(child, target["checkpoint_id"])
            assert plan["snapshot_status"] == "unavailable"
            assert plan["applied"] is False
        assert restored["checkpoint_id"] == cp_a["checkpoint_id"]
        assert restored["workspace_snapshot"] == "sha256:" + snap_a["snapshot"]
        assert restored["snapshot_switched"] is False
        assert restored["applied"] is False
        assert latest["checkpoint_id"] == cp_b["checkpoint_id"]
        assert latest["workspace_snapshot"] == "sha256:" + snap_b["snapshot"]

        after = VersionSandbox(workspace).workspace_status()
        for key in (
            "state_id", "provenance", "generation", "current", "active",
            "branches", "last_event", "pending_request",
        ):
            assert after[key] == before[key]
        assert after["active"] == snap_b["snapshot"]


def test_real_kernel_restore_does_not_switch_workspace_snapshot(tmp_path, monkeypatch):
    socket_path = tmp_path / "v" / "state" / "kernel.sock"
    if len(os.fsencode(socket_path)) < 108:
        _real_kernel_restore(tmp_path, monkeypatch)
        return
    with tempfile.TemporaryDirectory(prefix="molt-session-", dir="/tmp") as root:
        assert len(os.fsencode(Path(root) / "v" / "state" / "kernel.sock")) < 108
        _real_kernel_restore(Path(root), monkeypatch)
