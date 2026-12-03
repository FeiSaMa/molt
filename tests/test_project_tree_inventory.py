from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup

from molt import project_cli, project_state, version_cli
from molt.cli import main
from molt.core.hash import canonical_json_bytes
from molt.project_state import ProjectInventoryDrift, ProjectInventoryError

_TIME = "2026-12-01T00:00:00+00:00"


def _write_config(
    path: Path, *, workspace: str = "v", edits: str = "edit", exports: str = "export",
) -> None:
    path.write_text(json.dumps({
        "workspace": workspace, "edits": edits, "exports": exports, "files": ["a.txt"],
    }))


@pytest.fixture
def project(tmp_path):
    workspace = tmp_path / "v"
    workspace.mkdir(mode=0o700)
    edits = tmp_path / "edit"
    edits.mkdir(mode=0o700)
    exports = tmp_path / "export"
    exports.mkdir(mode=0o700)
    config = tmp_path / "project.json"
    _write_config(config)
    return tmp_path, workspace, edits, exports, config


def _offline_env() -> dict:
    env = dict(os.environ)
    for name in ("MOLT_KERNEL_BIN", "MOLT_KERNEL_SOCKET", "MOLT_KERNEL_BACKEND"):
        env.pop(name, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _inventory(config: Path, *, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "molt", "project", "--config", str(config), "tree-inventory"],
        capture_output=True, timeout=20, env=env or _offline_env(),
    )


def _inventory_json(config: Path, *, env: dict | None = None) -> list[dict]:
    process = _inventory(config, env=env)
    assert process.returncode == 0, process.stderr.decode()
    assert process.stderr == b""
    assert process.stdout.endswith(b"\n") and not process.stdout.endswith(b"\n\n")
    return json.loads(process.stdout)


def _inventory_main(config: Path | str) -> int:
    return main(["project", "--config", str(config), "tree-inventory"])


def _snapshot(root: Path) -> dict:
    entries = {}
    root = Path(root)

    def add(path: Path) -> None:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            payload = ("link", os.readlink(path))
        elif stat.S_ISREG(info.st_mode):
            payload = ("file", hashlib.sha256(path.read_bytes()).hexdigest())
        elif stat.S_ISDIR(info.st_mode):
            payload = ("dir", None)
        else:
            payload = ("other", None)
        entries[str(path.relative_to(root))] = (
            stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode),
            info.st_uid, info.st_ino, info.st_nlink, payload,
        )

    add(root)
    for base, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            add(Path(base) / name)
    return entries


def _meta(slot: Path) -> Path:
    path = slot / "meta.json"
    path.write_bytes(b"{}")
    path.chmod(0o600)
    return path


def _slot(
    root: Path, name: str = "molt-tree-alpha", *,
    project: bool = True, meta: bool = True, preparing: bool = False,
) -> Path:
    slot = root / name
    slot.mkdir(mode=0o700)
    if project:
        (slot / "project").mkdir(mode=0o700)
    if meta:
        _meta(slot)
    if preparing:
        (slot / "preparing").mkdir(mode=0o700)
    return slot


def _record(tree: Path, *, role: str = "begin", **overrides) -> dict:
    record = {
        "format": "molt.tree-index/1", "role": role,
        "snapshot": None if role == "begin" else "sha256:" + "a" * 64,
        "generation": 0, "branch": "main" if role == "begin" else None,
        "label": None, "task_sha256": None, "session": None,
        "created_at": _TIME, "writer": "synthetic",
        "pinned": False, "retention_until": None,
        "tree": str(tree), "meta": str(tree.parent / "meta.json"),
    }
    record.update(overrides)
    return record


def _index_path(workspace: Path) -> Path:
    return workspace / "project-state" / "trees.jsonl"


def _write_index(workspace: Path, records: list[dict]) -> Path:
    state = workspace / "project-state"
    state.mkdir(mode=0o700, exist_ok=True)
    state.chmod(0o700)
    path = state / "trees.jsonl"
    path.write_bytes(b"".join(canonical_json_bytes(record) + b"\n" for record in records))
    path.chmod(0o600)
    return path


def _read_index(workspace: Path) -> list[dict]:
    return [json.loads(line) for line in _index_path(workspace).read_bytes().splitlines()]


def _row_by_slot(rows: list[dict]) -> dict[str, dict]:
    return {row["slot"]: row for row in rows}


def test_tree_inventory_help_and_empty_workspace_are_read_only(project):
    tmp_path, workspace, edits, exports, config = project
    help_process = subprocess.run(
        [sys.executable, "-m", "molt", "project", "--help"],
        capture_output=True, text=True, timeout=15, env=_offline_env(),
    )
    assert help_process.returncode == 0
    assert "tree-inventory" in help_process.stdout
    assert "只读盘点" in help_process.stdout

    before = _snapshot(tmp_path)
    process = _inventory(config)
    assert process.returncode == 0
    assert process.stdout == b"[]\n"
    assert process.stderr == b""
    assert _snapshot(tmp_path) == before
    assert not (workspace / "project-session.json").exists()
    assert not (workspace / "project-session.lock").exists()
    assert not (workspace / "project-state").exists()


def test_tree_inventory_reports_mixed_layouts_counts_and_order(project):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    _slot(edits, "molt-tree-beta", meta=False)
    meta_only = _slot(edits, "molt-tree-metaonly", project=False)
    empty = _slot(edits, "molt-tree-测", project=False, meta=False)
    (edits / "unrelated").mkdir(mode=0o700)
    (edits / "molt-tree-").mkdir(mode=0o700)
    delta = _slot(exports, "molt-tree-delta", project=False, meta=False, preparing=True)
    (delta / ".meta-tmp").write_bytes(b"x")
    (delta / ".meta-").write_bytes(b"x")
    (delta / "other").write_bytes(b"x")
    _slot(exports, "molt-tree-gamma", preparing=True)

    rows = _inventory_json(config)
    assert [(row["root"], Path(row["slot"]).name) for row in rows] == [
        ("edits", "molt-tree-alpha"), ("edits", "molt-tree-beta"),
        ("edits", "molt-tree-metaonly"), ("edits", "molt-tree-测"),
        ("exports", "molt-tree-delta"), ("exports", "molt-tree-gamma"),
    ]
    by_slot = _row_by_slot(rows)
    assert by_slot[str(tmp_path / "edit" / "molt-tree-alpha")] == {
        "root": "edits", "slot": str(tmp_path / "edit" / "molt-tree-alpha"),
        "observation": "verified", "index_refs": [],
        "project": "present", "meta": "present", "preparing": "missing",
        "layout": "project_present", "temporary_entries": 0, "unknown_entries": 0,
    }
    assert by_slot[str(tmp_path / "edit" / "molt-tree-beta")] == {
        "root": "edits", "slot": str(tmp_path / "edit" / "molt-tree-beta"),
        "observation": "verified", "index_refs": [],
        "project": "present", "meta": "missing", "preparing": "missing",
        "layout": "project_without_meta", "temporary_entries": 0, "unknown_entries": 0,
    }
    assert by_slot[str(meta_only)]["layout"] == "incomplete"
    assert by_slot[str(empty)]["layout"] == "incomplete"
    assert str(edits / "unrelated") not in by_slot
    assert str(edits / "molt-tree-") not in by_slot
    assert by_slot[str(delta)]["layout"] == "preparing"
    assert by_slot[str(delta)]["temporary_entries"] == 1
    assert by_slot[str(delta)]["unknown_entries"] == 2
    assert by_slot[str(tmp_path / "export" / "molt-tree-gamma")]["layout"] == "incomplete"
    for row in rows:
        assert set(row) == {
            "root", "slot", "observation", "index_refs", "project", "meta",
            "preparing", "layout", "temporary_entries", "unknown_entries",
        }
        assert row["observation"] == "verified"
        assert row["index_refs"] == []


def test_tree_inventory_groups_duplicate_rows_and_export_roles_in_order(project):
    tmp_path, workspace, edits, exports, config = project
    edits_slot = _slot(edits, "molt-tree-alpha")
    exports_slot = _slot(exports, "molt-tree-gamma")
    read = _record(exports_slot / "project", role="read-tree")
    opencode = _record(exports_slot / "project", role="opencode")
    old = _record(exports / "molt-tree-gone" / "project", role="read-tree")
    _write_index(workspace, [
        read, _record(edits_slot / "project"), opencode, read, old,
    ])

    rows = _inventory_json(config)
    by_slot = _row_by_slot(rows)
    assert by_slot[str(exports_slot)]["index_refs"] == [
        {"line": 1, "role": "read-tree"},
        {"line": 3, "role": "opencode"},
        {"line": 4, "role": "read-tree"},
    ]
    assert by_slot[str(edits_slot)]["index_refs"] == [{"line": 2, "role": "begin"}]
    missing = by_slot[str(exports / "molt-tree-gone")]
    assert missing["observation"] == "missing"
    assert missing["index_refs"] == [{"line": 5, "role": "read-tree"}]
    assert [missing[field] for field in (
        "project", "meta", "preparing", "layout", "temporary_entries", "unknown_entries",
    )] == [None] * 6


def test_tree_inventory_rejects_bad_indexes_without_stdout(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    other = _slot(edits, "molt-tree-other")
    begin = _record(slot / "project")
    cases = {
        "partial": canonical_json_bytes(begin) + b"\n{",
        "invalid-json": b'{"format":"molt.tree-index/1"}\n',
        "old-root": b"".join(
            canonical_json_bytes(record) + b"\n"
            for record in [_record(tmp_path / "old" / "molt-tree-alpha" / "project")]
        ),
        "wrong-role-root": canonical_json_bytes(
            _record(slot / "project", role="read-tree")
        ) + b"\n",
        "cross-slot": canonical_json_bytes(
            {**begin, "meta": str(other / "meta.json")}
        ) + b"\n",
        "non-exact": canonical_json_bytes({
            **begin, "tree": str(edits / "molt-tree-alpha" / ".." / "molt-tree-alpha" / "project"),
        }) + b"\n",
        "extra-newline": canonical_json_bytes(begin) + b"\n\n",
        "empty-line": b"\n",
        "empty-file": b"",
    }
    # An empty file is valid and is checked separately.
    del cases["empty-file"]
    index = _index_path(workspace)
    for label, raw in cases.items():
        _write_index(workspace, [])
        index.write_bytes(raw)
        index.chmod(0o600)
        process = _inventory(config)
        assert process.returncode == 2, (label, process.stderr)
        assert process.stdout == b"", label
        assert process.stderr, label

    index.write_bytes(b"")
    index.chmod(0o600)
    assert _inventory_json(config) != []


def test_tree_inventory_rejects_unsafe_index_objects(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    index = _write_index(workspace, [_record(slot / "project")])

    decoy = tmp_path / "index-decoy"
    decoy.write_bytes(index.read_bytes())
    decoy.chmod(0o600)
    index.unlink()
    index.symlink_to(decoy)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""

    index.unlink()
    os.mkfifo(index, mode=0o600)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""

    index.unlink()
    index.write_bytes(b"")
    index.chmod(0o644)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""

    index.chmod(0o600)
    os.link(index, tmp_path / "index-hardlink")
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""

    (tmp_path / "index-hardlink").unlink()
    index.unlink()
    index.mkdir(mode=0o700)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""


def test_tree_inventory_accepts_stable_final_and_ancestor_root_aliases(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    _write_index(workspace, [_record(slot / "project")])
    (tmp_path / "edit-link").symlink_to(edits, target_is_directory=True)
    final_alias = tmp_path / "project-final-alias.json"
    _write_config(final_alias, edits="edit-link")
    direct = _inventory_json(config)
    assert _inventory_json(final_alias) == direct

    parent = tmp_path / "real-parent"
    (parent / "child").mkdir(parents=True, mode=0o700)
    slot = _slot(parent / "child", "molt-tree-beta")
    _write_index(workspace, [_record(slot / "project")])
    (tmp_path / "parent-link").symlink_to(parent, target_is_directory=True)
    ancestor_alias = tmp_path / "project-ancestor-alias.json"
    _write_config(ancestor_alias, edits="parent-link/child")
    aliased = _inventory_json(ancestor_alias)
    assert [row["slot"].split("/")[-2:] for row in aliased] == [
        ["child", "molt-tree-beta"],
    ]
    assert aliased[0]["observation"] == "verified"
    assert aliased[0]["slot"] == str(parent / "child" / "molt-tree-beta")


def test_tree_inventory_resolves_relative_parent_roots_from_the_config_directory(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    _write_index(workspace, [_record(slot / "project")])
    config_dir = tmp_path / "cfg"
    config_dir.mkdir(mode=0o700)
    nested = config_dir / "project.json"
    nested.write_text(json.dumps({
        "workspace": str(workspace), "edits": "../edit", "exports": "../export",
        "files": ["a.txt"],
    }))
    rows = _inventory_json(nested)
    assert rows[0]["slot"] == str(edits / "molt-tree-alpha")
    assert rows[0]["observation"] == "verified"


def test_tree_inventory_observes_missing_roots_under_stable_aliases(project):
    tmp_path, workspace, edits, exports, config = project
    real = tmp_path / "real-parent"
    real.mkdir(mode=0o700)
    (tmp_path / "root-link").symlink_to(real, target_is_directory=True)
    _write_index(workspace, [
        _record(real / "missing-root" / "molt-tree-gone" / "project", role="read-tree"),
    ])
    aliased = tmp_path / "project-missing-alias.json"
    _write_config(aliased, exports="root-link/missing-root")
    (tmp_path / "edit").rmdir()
    (tmp_path / "edit").mkdir(mode=0o700)
    rows = _inventory_json(aliased)
    assert len(rows) == 1
    assert rows[0]["root"] == "exports"
    assert rows[0]["observation"] == "missing"
    assert rows[0]["slot"] == str(real / "missing-root" / "molt-tree-gone")
    assert rows[0]["index_refs"] == [{"line": 1, "role": "read-tree"}]
    assert not (real / "missing-root").exists()


def test_tree_inventory_rejects_dangling_and_circular_root_aliases(project):
    tmp_path, workspace, edits, exports, config = project
    (tmp_path / "dangling").symlink_to(tmp_path / "does-not-exist", target_is_directory=True)
    dangling = tmp_path / "project-dangling.json"
    _write_config(dangling, edits="dangling")
    process = _inventory(dangling)
    assert process.returncode == 2 and process.stdout == b""

    (tmp_path / "loop-a").symlink_to(tmp_path / "loop-b")
    (tmp_path / "loop-b").symlink_to(tmp_path / "loop-a")
    circular = tmp_path / "project-circular.json"
    _write_config(circular, edits="loop-a")
    process = _inventory(circular)
    assert process.returncode == 2 and process.stdout == b""


def test_tree_inventory_rejects_unsafe_workspace_and_roots(project):
    tmp_path, workspace, edits, exports, config = project
    workspace.chmod(0o755)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""
    workspace.chmod(0o700)

    (tmp_path / "workspace-link").symlink_to(workspace, target_is_directory=True)
    linked = tmp_path / "project-workspace-link.json"
    _write_config(linked, workspace="workspace-link")
    process = _inventory(linked)
    assert process.returncode == 2 and process.stdout == b""

    edits.chmod(0o750)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""
    edits.chmod(0o700)

    edits.rename(tmp_path / "edit-moved")
    edits.write_bytes(b"not a directory")
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""


def test_tree_inventory_accepts_a_config_alias_to_a_regular_file(project):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    alias = tmp_path / "config-link.json"
    alias.symlink_to(config)
    assert [row["observation"] for row in _inventory_json(alias)] == ["verified"]

    fifo = tmp_path / "config-fifo"
    os.mkfifo(fifo, mode=0o600)
    process = _inventory(fifo)
    assert process.returncode == 2 and process.stdout == b""


@pytest.mark.parametrize("unsafe", [
    "slot-mode", "slot-file", "slot-symlink", "slot-unreadable",
    "meta-symlink", "meta-hardlink", "meta-mode", "meta-directory",
    "project-file", "project-symlink", "preparing-file", "preparing-mode",
])
def test_tree_inventory_reports_special_and_unsafe_slots(project, unsafe):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", preparing=True)
    project_path = slot / "project"
    meta_path = slot / "meta.json"
    preparing = slot / "preparing"

    if unsafe == "slot-mode":
        slot.chmod(0o750)
    elif unsafe == "slot-file":
        slot.rename(tmp_path / "slot-moved")
        slot.write_bytes(b"not a directory")
    elif unsafe == "slot-symlink":
        decoy = tmp_path / "slot-decoy"
        decoy.mkdir(mode=0o700)
        slot.rename(decoy)
        slot.symlink_to(decoy, target_is_directory=True)
    elif unsafe == "slot-unreadable":
        slot.chmod(0o000)
    elif unsafe == "meta-symlink":
        decoy = slot / "meta-real.json"
        decoy.write_bytes(b"{}")
        decoy.chmod(0o600)
        meta_path.unlink()
        meta_path.symlink_to(decoy)
    elif unsafe == "meta-hardlink":
        os.link(meta_path, slot / "meta-copy.json")
    elif unsafe == "meta-mode":
        meta_path.chmod(0o644)
    elif unsafe == "meta-directory":
        meta_path.unlink()
        meta_path.mkdir(mode=0o700)
    elif unsafe == "project-file":
        project_path.rename(tmp_path / "project-moved")
        project_path.write_bytes(b"not a directory")
    elif unsafe == "project-symlink":
        project_path.rename(tmp_path / "project-real")
        project_path.symlink_to(tmp_path / "project-real", target_is_directory=True)
    elif unsafe == "preparing-file":
        preparing.rmdir()
        preparing.write_bytes(b"not a directory")
        preparing.chmod(0o600)
    else:
        preparing.chmod(0o755)

    process = _inventory(config)
    assert process.returncode == 0, process.stderr
    rows = json.loads(process.stdout)
    assert len(rows) == 1 and rows[0]["observation"] == "unsafe"
    assert [rows[0][field] for field in (
        "project", "meta", "preparing", "layout", "temporary_entries", "unknown_entries",
    )] == [None] * 6
    if unsafe == "slot-unreadable":
        slot.chmod(0o700)


def test_tree_inventory_accepts_preparing_0500(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(exports, "molt-tree-alpha", project=False, meta=False, preparing=True)
    (slot / "preparing").chmod(0o500)
    rows = _inventory_json(config)
    assert rows[0]["observation"] == "verified"
    assert rows[0]["layout"] == "preparing"
    assert rows[0]["preparing"] == "present"


def test_tree_inventory_reports_local_drift_as_changed(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    original = project_state._inventory_slot_round

    def round_then_change(root_fd, name):
        nonlocal calls
        observed = original(root_fd, name)
        calls += 1
        if calls == 1:
            if drift == "slot":
                slot.rename(tmp_path / "slot-moved")
            else:
                (slot / "meta.json").unlink()
        return observed

    for drift in ("slot", "component"):
        calls = 0
        monkeypatch.setattr(project_state, "_inventory_slot_round", round_then_change)
        assert main(["project", "--config", str(config), "tree-inventory"]) == 0
        captured = capfd.readouterr()
        rows = json.loads(captured.out)
        assert captured.err == ""
        assert rows[0]["observation"] == "changed"
        assert rows[0]["project"] is None and rows[0]["layout"] is None
        monkeypatch.undo()
        if drift == "slot":
            slot = _slot(edits, "molt-tree-beta")
        else:
            _meta(slot)


def test_tree_inventory_reports_unverifiable_without_enough_evidence(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    monkeypatch.setattr(
        project_state, "_inventory_slot_round",
        lambda root_fd, name: project_state._InventorySlotRound("error"),
    )
    assert main(["project", "--config", str(config), "tree-inventory"]) == 0
    captured = capfd.readouterr()
    rows = json.loads(captured.out)
    assert rows[0]["observation"] == "unverifiable"
    assert rows[0]["project"] is None and rows[0]["layout"] is None


def test_tree_inventory_global_index_drift_exits_3_before_static_failure(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    index = _write_index(workspace, [_record(slot / "project")])
    original = project_state._inventory_slot_round
    calls = 0

    def round_then_append(root_fd, name):
        nonlocal calls
        observed = original(root_fd, name)
        calls += 1
        if calls == 1:
            # A partial append is a visible index version change; exit 3 wins
            # even though the bytes are not parseable.
            index.write_bytes(index.read_bytes() + b"{")
        return observed

    monkeypatch.setattr(project_state, "_inventory_slot_round", round_then_append)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_inventory_global_root_and_alias_drift_exits_3(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    alias = tmp_path / "edit-link"
    alias.symlink_to(edits, target_is_directory=True)
    aliased = tmp_path / "project-alias.json"
    _write_config(aliased, edits="edit-link")
    _write_index(workspace, [_record(slot / "project")])
    decoy = tmp_path / "decoy-root"
    decoy.mkdir(mode=0o700)
    _slot(decoy, "molt-tree-alpha")
    original = project_state._inventory_slot_round

    def round_then_replace(root_fd, name):
        nonlocal calls
        observed = original(root_fd, name)
        calls += 1
        if calls == 1:
            if mode == "alias":
                alias.unlink()
                alias.symlink_to(decoy, target_is_directory=True)
            else:
                edits.rename(tmp_path / "edit-old")
                decoy.rename(edits)
        return observed

    for mode in ("alias", "root"):
        calls = 0
        monkeypatch.setattr(project_state, "_inventory_slot_round", round_then_replace)
        assert main(["project", "--config", str(aliased), "tree-inventory"]) == 3
        captured = capfd.readouterr()
        assert captured.out == ""
        monkeypatch.undo()
        if mode == "alias":
            alias.unlink()
            alias.symlink_to(edits, target_is_directory=True)
        else:
            edits.rename(tmp_path / "decoy-old")
            (tmp_path / "edit-old").rename(edits)
            decoy.mkdir(mode=0o700)
            _slot(decoy, "molt-tree-alpha")


def test_tree_inventory_index_drift_wins_over_unparseable_bytes(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    index = _write_index(workspace, [])
    index.write_bytes(canonical_json_bytes(_record(slot / "project")) + b"\n{")
    index.chmod(0o600)
    original = project_state._recheck_inventory_index

    def recheck_after_change(view, workspace_fd):
        index.write_bytes(index.read_bytes() + b"x")
        return original(view, workspace_fd)

    monkeypatch.setattr(project_state, "_recheck_inventory_index", recheck_after_change)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 3
    captured = capfd.readouterr()
    assert captured.out == ""


def test_tree_inventory_missing_index_first_create_is_global_drift(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    original = project_state._inventory_slot_round
    calls = 0

    def round_then_create(root_fd, name):
        nonlocal calls
        observed = original(root_fd, name)
        calls += 1
        if calls == 1:
            (workspace / "project-state").mkdir(mode=0o700)
            index = workspace / "project-state" / "trees.jsonl"
            index.write_bytes(canonical_json_bytes(_record(slot / "project")) + b"\n")
            index.chmod(0o600)
        return observed

    monkeypatch.setattr(project_state, "_inventory_slot_round", round_then_create)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 3
    captured = capfd.readouterr()
    assert captured.out == ""


def test_tree_inventory_new_unrelated_slot_is_not_global_drift(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    original = project_state._inventory_slot_round
    calls = 0

    def round_then_add(root_fd, name):
        nonlocal calls
        observed = original(root_fd, name)
        calls += 1
        if calls == 1:
            _slot(edits, "molt-tree-late")
        return observed

    monkeypatch.setattr(project_state, "_inventory_slot_round", round_then_add)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 0
    captured = capfd.readouterr()
    rows = json.loads(captured.out)
    assert [Path(row["slot"]).name for row in rows] == ["molt-tree-alpha"]


def test_tree_inventory_output_is_utf8_bytes_independent_of_text_encoding(project):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-测")
    ascii_env = {**_offline_env(), "PYTHONIOENCODING": "ascii", "LC_ALL": "C", "LANG": "C"}
    utf8_env = {**_offline_env(), "PYTHONIOENCODING": "utf-8"}
    ascii_process = _inventory(config, env=ascii_env)
    utf8_process = _inventory(config, env=utf8_env)
    assert ascii_process.returncode == utf8_process.returncode == 0
    assert ascii_process.stderr == utf8_process.stderr == b""
    assert ascii_process.stdout == utf8_process.stdout
    assert b"molt-tree-\xe6\xb5\x8b" in ascii_process.stdout
    assert ascii_process.stdout.startswith(b"[") and ascii_process.stdout.endswith(b"\n")
    assert not ascii_process.stdout.startswith(b"\xef\xbb\xbf")
    assert json.loads(ascii_process.stdout)[0]["observation"] == "verified"


def test_tree_inventory_rejects_unrepresentable_slot_names(project):
    tmp_path, workspace, edits, exports, config = project
    os.mkdir(edits / os.fsdecode(b"molt-tree-\xff"), mode=0o700)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""

    invalid = edits / os.fsdecode(b"molt-tree-\xff")
    invalid.rmdir()
    (edits / "molt-tree-bad\nname").mkdir(mode=0o700)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""


def test_tree_inventory_failure_paths_are_read_only(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    index = _write_index(workspace, [])
    index.write_bytes(canonical_json_bytes(_record(slot / "project")) + b"\n{")
    index.chmod(0o600)
    before = _snapshot(tmp_path)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""
    assert _snapshot(tmp_path) == before

    index.write_bytes(b"")
    index.chmod(0o600)
    (slot / "meta.json").unlink()
    (slot / "meta.json").mkdir(mode=0o700)
    before = _snapshot(tmp_path)
    process = _inventory(config)
    assert process.returncode == 0 and process.stderr == b""
    assert json.loads(process.stdout)[0]["observation"] == "unsafe"
    assert _snapshot(tmp_path) == before


def test_tree_inventory_does_not_lock_the_index_or_write(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(exports, "molt-tree-alpha")
    index = _write_index(workspace, [_record(slot / "project", role="read-tree")])
    before = _snapshot(tmp_path)
    with index.open("rb") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        process = _inventory(config)
    assert process.returncode == 0, process.stderr
    rows = json.loads(process.stdout)
    assert rows[0]["index_refs"] == [{"line": 1, "role": "read-tree"}]
    assert _snapshot(tmp_path) == before


def test_tree_inventory_budget_boundaries_are_inclusive(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    (edits / "other").mkdir(mode=0o700)
    _write_index(workspace, [_record(slot / "project")])
    monkeypatch.setattr(project_state, "MAX_INVENTORY_ROOT_ENTRIES", 2)
    monkeypatch.setattr(project_state, "MAX_INVENTORY_SLOT_ENTRIES", 2)
    monkeypatch.setattr(project_state, "MAX_TREE_RECORDS", 1)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 0
    captured = capfd.readouterr()
    assert json.loads(captured.out)[0]["observation"] == "verified"


def test_tree_inventory_budgets_are_enforced(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    for name in ("molt-tree-a", "molt-tree-b", "other"):
        (edits / name).mkdir(mode=0o700)
    monkeypatch.setattr(project_state, "MAX_INVENTORY_ROOT_ENTRIES", 2)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    monkeypatch.undo()

    for name in ("other",):
        (edits / name).rmdir()
    (edits / "molt-tree-a").rmdir()
    (edits / "molt-tree-b").rmdir()
    slot = _slot(edits, "molt-tree-alpha", preparing=True)
    (slot / "extra").write_bytes(b"x")
    monkeypatch.setattr(project_state, "MAX_INVENTORY_SLOT_ENTRIES", 3)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    monkeypatch.undo()

    (slot / "extra").unlink()
    records = [_record(slot / "project") for _ in range(2)]
    _write_index(workspace, records)
    monkeypatch.setattr(project_state, "MAX_TREE_RECORDS", 1)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    monkeypatch.undo()

    monkeypatch.setattr(project_state, "MAX_JSON_BYTES", 64)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""


@pytest.mark.parametrize("error", [
    BrokenPipeError(32, "broken pipe"),
    BlockingIOError(11, "try again"),
])
def test_tree_inventory_output_errors_map_to_exit_1(project, monkeypatch, capfd, error):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")

    def fail(_payload):
        raise error

    monkeypatch.setattr(version_cli, "_write_inventory", fail)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "cannot write tree inventory output" in captured.err


def test_tree_inventory_closed_stdout_pipe_exits_1(project):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    try:
        process = subprocess.run(
            [sys.executable, "-m", "molt", "project", "--config", str(config),
             "tree-inventory"],
            stdout=write_fd, stderr=subprocess.PIPE, timeout=20, env=_offline_env(),
        )
    finally:
        os.close(write_fd)
    assert process.returncode == 1, process.stderr
    assert b"cannot write tree inventory output" in process.stderr
    assert b"Exception ignored" not in process.stderr
    assert b"BrokenPipeError" not in process.stderr


def test_tree_inventory_stdout_backpressure_exits_1(project):
    tmp_path, workspace, edits, exports, config = project
    for index in range(200):
        _slot(edits, f"molt-tree-{index:03d}-" + "x" * 120, project=False, meta=False)
    read_fd, write_fd = os.pipe()
    fcntl.fcntl(read_fd, fcntl.F_SETPIPE_SZ, 4096)
    code = (
        "import os, sys\n"
        "os.set_blocking(1, False)\n"
        "from molt.cli import main\n"
        "sys.exit(main(['project', '--config', sys.argv[1], 'tree-inventory']))\n"
    )
    try:
        process = subprocess.run(
            [sys.executable, "-c", code, str(config)],
            stdout=write_fd, stderr=subprocess.PIPE, timeout=20, env=_offline_env(),
        )
    finally:
        os.close(write_fd)
        os.close(read_fd)
    assert process.returncode == 1, process.stderr
    assert b"cannot write tree inventory output" in process.stderr
    assert b"Exception ignored" not in process.stderr


def test_tree_inventory_rejects_index_alias_spelling(project):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    (tmp_path / "edit-link").symlink_to(edits, target_is_directory=True)
    aliased = tmp_path / "project-alias.json"
    _write_config(aliased, edits="edit-link")
    _write_index(workspace, [_record(tmp_path / "edit-link" / "molt-tree-alpha" / "project")])
    process = _inventory(aliased)
    assert process.returncode == 2
    assert process.stdout == b""
    assert b"different root or slot" in process.stderr


def test_tree_inventory_never_data_opens_slot_components(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", preparing=True)
    _write_index(workspace, [_record(slot / "project")])
    real_open = os.open
    calls = []

    def recording_open(path, flags, *args, **kwargs):
        calls.append((path, flags))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(project_state.os, "open", recording_open)
    assert main(["project", "--config", str(config), "tree-inventory"]) == 0
    names = {"project", "meta.json", "preparing"}
    component_calls = [flags for path, flags in calls if isinstance(path, str) and path in names]
    assert component_calls
    assert all(flags & os.O_PATH for flags in component_calls)
    index_calls = [flags for path, flags in calls if path == "trees.jsonl"]
    assert index_calls and all(flags & os.O_PATH for flags in index_calls)
    assert any(
        isinstance(path, str) and path.startswith("/proc/self/fd/") for path, _ in calls
    )


def test_tree_inventory_rejects_missing_inputs(project):
    tmp_path, workspace, edits, exports, config = project
    missing_config = _inventory(tmp_path / "missing.json")
    assert missing_config.returncode == 2 and missing_config.stdout == b""

    workspace.rmdir()
    missing_workspace = _inventory(config)
    assert missing_workspace.returncode == 2 and missing_workspace.stdout == b""

    workspace.mkdir(mode=0o700)
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps({"workspace": "v"}))
    invalid_process = _inventory(invalid)
    assert invalid_process.returncode == 2 and invalid_process.stdout == b""
    assert "workspace、edits、exports 和 files" in invalid_process.stderr.decode()


def test_tree_inventory_index_data_open_uses_the_pinned_object(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    index = _write_index(workspace, [_record(slot / "project")])
    expected = index.read_bytes()
    fd = os.open(index, os.O_PATH | os.O_NOFOLLOW)
    try:
        index.unlink()
        os.mkfifo(index, mode=0o600)
        assert project_state._read_pinned_regular(fd) == expected
    finally:
        os.close(fd)


@pytest.mark.integration
def test_tree_inventory_observes_real_publisher_roles(tmp_path, monkeypatch, capfd):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    launches = []

    def record_launch(tree, arguments):
        launches.append((tree, arguments))

    monkeypatch.setattr(version_cli, "run_opencode", record_launch)
    with _server(kernel, workspace / "state"):
        begin = _project(config, "begin", "--label", "begin")
        (Path(begin["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "one")
        reader = _project(config, "read-tree", "--label", "reader")
        assert main([
            "project", "--config", str(config), "opencode",
            "--label", "job", "--", "run", "demo",
        ]) == 0
    capfd.readouterr()

    rows = _inventory_json(config)
    assert len(rows) == 3
    by_role = {row["index_refs"][0]["role"]: row for row in rows}
    assert set(by_role) == {"begin", "read-tree", "opencode"}
    assert by_role["begin"]["slot"] == str(Path(begin["edit"]).parent)
    assert by_role["read-tree"]["slot"] == str(Path(reader["tree"]).parent)
    opencode_tree = launches[0][0]
    assert by_role["opencode"]["slot"] == str(opencode_tree.parent)
    for line, role in ((1, "begin"), (2, "read-tree"), (3, "opencode")):
        row = by_role[role]
        assert row["index_refs"] == [{"line": line, "role": role}]
        assert row["observation"] == "verified"
        assert row["layout"] == "project_present"


@pytest.mark.integration
def test_tree_inventory_observes_trees_with_skipped_index_appends(
    tmp_path, monkeypatch, capfd,
):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index_path(workspace)
    monkeypatch.setattr(version_cli, "run_opencode", lambda tree, arguments: None)
    with _server(kernel, workspace / "state"):
        indexed = _project(config, "begin", "--label", "indexed")
        (Path(indexed["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "one")
        with index.open("rb") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            begin = subprocess.run(
                [sys.executable, "-m", "molt", "project", "--config", str(config),
                 "begin", "--label", "unindexed-begin"],
                capture_output=True, text=True, timeout=20,
            )
            reader = subprocess.run(
                [sys.executable, "-m", "molt", "project", "--config", str(config),
                 "read-tree", "--label", "unindexed-read"],
                capture_output=True, text=True, timeout=20,
            )
            assert main([
                "project", "--config", str(config), "opencode",
                "--label", "unindexed-open", "--", "run", "demo",
            ]) == 0
            opencode_result = json.loads(capfd.readouterr().out)
        for publisher in (begin, reader):
            assert publisher.returncode == 0, publisher.stderr
            assert "was not appended" in publisher.stderr
    begin_result = json.loads(begin.stdout)
    reader_result = json.loads(reader.stdout)
    assert [record["label"] for record in _read_index(workspace)] == ["indexed"]

    rows = _inventory_json(config)
    by_slot = _row_by_slot(rows)
    indexed_row = by_slot[str(Path(indexed["edit"]).parent)]
    assert indexed_row["index_refs"] == [{"line": 1, "role": "begin"}]
    for slot in (
        Path(begin_result["edit"]).parent,
        Path(reader_result["tree"]).parent,
        Path(opencode_result["tree"]).parent,
    ):
        row = by_slot[str(slot)]
        assert row["index_refs"] == []
        assert row["observation"] == "verified"
        assert row["layout"] == "project_present"


@pytest.mark.integration
def test_tree_inventory_read_does_not_make_publisher_skip_append(
    tmp_path, monkeypatch, capfd,
):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        _project(config, "begin", "--label", "first")

    started = threading.Event()
    release = threading.Event()
    observed = []
    original = project_state._inventory_slot_round

    def pause_for_publisher(root_fd, name):
        observed.append(name)
        started.set()
        if not release.wait(20):
            raise AssertionError("inventory did not resume")
        return original(root_fd, name)

    monkeypatch.setattr(project_state, "_inventory_slot_round", pause_for_publisher)
    results = []

    def run_inventory():
        results.append(main(["project", "--config", str(config), "tree-inventory"]))

    thread = threading.Thread(target=run_inventory)
    thread.start()
    try:
        assert started.wait(20)
        with _server(kernel, workspace / "state"):
            publisher = subprocess.run(
                [sys.executable, "-m", "molt", "project", "--config", str(config),
                 "begin", "--label", "concurrent"],
                capture_output=True, text=True, timeout=20,
            )
        assert publisher.returncode == 0, publisher.stderr
        assert "warning:" not in publisher.stderr
        assert [record["label"] for record in _read_index(workspace)] == [
            "first", "concurrent",
        ]
        before = _snapshot(tmp_path)
    finally:
        release.set()
        thread.join(20)
    assert not thread.is_alive()
    assert results == [3]
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err
    assert _snapshot(tmp_path) == before
    assert len(observed) == 2 and observed[0] == observed[1]


@pytest.mark.integration
def test_tree_inventory_application_writes_are_zero(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    external = tmp_path / "external-target"
    external.mkdir(mode=0o700)
    (external / "keep.txt").write_bytes(b"keep")
    (tmp_path / "edit" / "external-link").symlink_to(external, target_is_directory=True)
    with _server(kernel, workspace / "state"):
        begin = _project(config, "begin")
        (Path(begin["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "one")
        _project(config, "read-tree")
    index = _index_path(workspace)
    saved = index.read_bytes()

    before = _snapshot(tmp_path)
    process = _inventory(config)
    assert process.returncode == 0 and process.stderr == b""
    assert _snapshot(tmp_path) == before

    index.unlink()
    before = _snapshot(tmp_path)
    process = _inventory(config)
    assert process.returncode == 0 and process.stderr == b""
    assert not index.exists()
    assert _snapshot(tmp_path) == before
    index.write_bytes(saved)
    index.chmod(0o600)

    index.write_bytes(saved + b"{")
    index.chmod(0o600)
    before = _snapshot(tmp_path)
    process = _inventory(config)
    assert process.returncode == 2 and process.stdout == b""
    assert _snapshot(tmp_path) == before
    index.write_bytes(saved)
    index.chmod(0o600)

    meta = Path(begin["edit"]).parent / "meta.json"
    meta.unlink()
    meta.mkdir(mode=0o700)
    before = _snapshot(tmp_path)
    process = _inventory(config)
    assert process.returncode == 0 and process.stderr == b""
    rows = json.loads(process.stdout)
    begin_row = next(row for row in rows if row["slot"] == str(Path(begin["edit"]).parent))
    assert begin_row["observation"] == "unsafe"
    assert _snapshot(tmp_path) == before


@pytest.mark.integration
def test_tree_inventory_alias_repoint_does_not_scan_new_target(
    project, monkeypatch, capfd,
):
    tmp_path, workspace, edits, exports, config = project
    alpha = _slot(edits, "molt-tree-alpha")
    alias = tmp_path / "edit-link"
    alias.symlink_to(edits, target_is_directory=True)
    aliased = tmp_path / "project-alias.json"
    _write_config(aliased, edits="edit-link")
    _write_index(workspace, [_record(alpha / "project")])
    decoy = tmp_path / "decoy-root"
    decoy.mkdir(mode=0o700)
    _slot(decoy, "molt-tree-beta")

    observed = []
    original = project_state._inventory_slot_round

    def repoint_then_observe(root_fd, name):
        observed.append(name)
        if len(observed) == 1:
            alias.unlink()
            alias.symlink_to(decoy, target_is_directory=True)
        return original(root_fd, name)

    monkeypatch.setattr(project_state, "_inventory_slot_round", repoint_then_observe)
    assert main(["project", "--config", str(aliased), "tree-inventory"]) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert observed == ["molt-tree-alpha", "molt-tree-alpha"]


def test_tree_inventory_internal_errors_are_typed(project):
    tmp_path, workspace, edits, exports, config = project
    path = tmp_path / "not-a-config"
    path.write_bytes(b"{}")
    process = subprocess.run(
        [sys.executable, "-m", "molt", "project", "--config", str(path), "tree-inventory"],
        capture_output=True, timeout=15, env=_offline_env(),
    )
    assert process.returncode == 2 and process.stdout == b""
    assert ProjectInventoryError is not ProjectInventoryDrift


@pytest.mark.parametrize("mode", [
    "in-place", "replace", "alias-repoint", "path-missing",
    "fd-unavailable", "read-error", "bad-json", "oversized-result",
])
def test_tree_inventory_config_window_change_exits_3(project, monkeypatch, capfd, mode):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    _write_index(workspace, [_record(slot / "project")])
    alias = tmp_path / "config-link.json"
    alias.symlink_to(config)
    other = tmp_path / "other-config.json"
    _write_config(other, workspace="missing", edits="missing-edit", exports="missing-export")
    mirror = tmp_path / "mirror-config.json"
    mirror.write_bytes(config.read_bytes())
    mirror.chmod(0o600)
    if mode == "bad-json":
        config.write_bytes(b"{")
    argument = alias if mode == "alias-repoint" else config
    before = _snapshot(tmp_path)
    state: dict = {}
    original = version_cli._read_bound_regular
    real_fstat = os.fstat

    def read_then_change(fd, limit):
        data = original(fd, limit)
        state["at_read"] = _snapshot(tmp_path)
        if mode == "in-place":
            with config.open("r+b") as handle:
                handle.write(b"X")
            info = config.stat()
            os.utime(config, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
        elif mode == "replace":
            temporary = tmp_path / ".config-new"
            temporary.write_bytes(other.read_bytes())
            temporary.chmod(0o600)
            os.replace(temporary, config)
        elif mode == "alias-repoint":
            alias.unlink()
            alias.symlink_to(mirror)
        elif mode == "path-missing":
            config.unlink()
        elif mode == "fd-unavailable":
            state["fd"] = fd
        elif mode == "read-error":
            with config.open("r+b") as handle:
                handle.write(b"X")
            state["after_change"] = _snapshot(tmp_path)
            raise OSError("simulated read failure")
        elif mode == "bad-json":
            with config.open("r+b") as handle:
                handle.write(b"[")
        elif mode == "oversized-result":
            with config.open("r+b") as handle:
                handle.write(b"X")
            data = b"x" * 65537
        state["after_change"] = _snapshot(tmp_path)
        return data

    def fstat_or_fail(fd):
        if state.get("fd") == fd:
            state["fd"] = None
            raise OSError("simulated recheck failure")
        return real_fstat(fd)

    monkeypatch.setattr(version_cli, "_read_bound_regular", read_then_change)
    monkeypatch.setattr(version_cli.os, "fstat", fstat_or_fail)
    assert _inventory_main(argument) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "configuration changed" in captured.err
    assert "re-observe" in captured.err
    assert state["at_read"] == before
    assert _snapshot(tmp_path) == state["after_change"]


def test_tree_inventory_ignores_config_signature_change_after_last_sample(
    project, monkeypatch, capfd,
):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    _write_index(workspace, [_record(slot / "project")])
    before = _snapshot(tmp_path)
    state: dict = {}
    original = version_cli._read_bound_regular
    real_stat = os.stat
    real_fstat = os.fstat

    def read_then_arm(fd, limit):
        data = original(fd, limit)
        state["at_read"] = _snapshot(tmp_path)
        state["armed"] = True
        return data

    def record_post_read_fstat(fd):
        info = real_fstat(fd)
        if state.get("armed"):
            state["post_read_fstat"] = True
        return info

    def stat_then_rewrite(path, *args, **kwargs):
        if (
            state.get("armed")
            and kwargs.get("follow_symlinks", True)
            and isinstance(path, (str, os.PathLike))
            and Path(path) == config
        ):
            assert state.get("post_read_fstat")
            state["armed"] = False
            with config.open("r+b") as handle:
                handle.write(b"Y")
            info = real_stat(config)
            os.utime(config, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
            state["after_change"] = _snapshot(tmp_path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(version_cli, "_read_bound_regular", read_then_arm)
    monkeypatch.setattr(version_cli.os, "fstat", record_post_read_fstat)
    monkeypatch.setattr(version_cli.os, "stat", stat_then_rewrite)
    assert _inventory_main(config) == 0
    captured = capfd.readouterr()
    assert captured.err == ""
    rows = json.loads(captured.out)
    assert rows and rows[0]["slot"] == str(slot)
    assert state["post_read_fstat"] is True
    assert state["at_read"] == before
    assert _snapshot(tmp_path) == state["after_change"]


def test_tree_inventory_config_read_error_without_drift_is_static(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    before = _snapshot(tmp_path)

    def fail_read(fd, limit):
        raise OSError("simulated read failure")

    monkeypatch.setattr(version_cli, "_read_bound_regular", fail_read)
    assert _inventory_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "simulated read failure" in captured.err
    assert _snapshot(tmp_path) == before


def test_tree_inventory_config_result_over_limit_is_static(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    before = _snapshot(tmp_path)

    def oversized_read(fd, limit):
        return b"x" * 65537

    monkeypatch.setattr(version_cli, "_read_bound_regular", oversized_read)
    assert _inventory_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "64 KiB" in captured.err
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("mode", ["replace-config", "repoint-alias"])
def test_tree_inventory_keeps_captured_config_after_its_window(project, monkeypatch, capfd, mode):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    _write_index(workspace, [_record(slot / "project")])
    alias = tmp_path / "config-link.json"
    alias.symlink_to(config)
    other = tmp_path / "other-config.json"
    _write_config(other, workspace="missing", edits="missing-edit", exports="missing-export")
    argument = config if mode == "replace-config" else alias
    original = version_cli._bounded_control_json

    def read_then_replace(path):
        captured = original(path)
        if mode == "replace-config":
            config.write_bytes(other.read_bytes())
        else:
            alias.unlink()
            alias.symlink_to(other)
        return captured

    monkeypatch.setattr(version_cli, "_bounded_control_json", read_then_replace)
    assert _inventory_main(argument) == 0
    captured = capfd.readouterr()
    assert captured.err == ""
    rows = json.loads(captured.out)
    assert rows and rows[0]["slot"] == str(slot)


def test_tree_inventory_resolves_relative_config_from_explicit_spelling(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    explicit = tmp_path / "explicit"
    target = tmp_path / "target"
    for base in (explicit, target):
        base.mkdir(mode=0o700)
        for name in ("ws", "ed", "ex"):
            (base / name).mkdir(mode=0o700)
    explicit_slot = _slot(explicit / "ed", "molt-tree-explicit")
    export_slot = _slot(
        explicit / "ex", "molt-tree-export", project=False, meta=False, preparing=True,
    )
    _write_index(explicit / "ws", [
        _record(explicit_slot / "project", role="begin"),
        _record(export_slot / "project", role="read-tree"),
    ])
    decoy_slot = _slot(target / "ed", "molt-tree-decoy")
    _write_index(target / "ws", [_record(decoy_slot / "project")])
    content = json.dumps({
        "workspace": "ws", "edits": "ed", "exports": "ex", "files": ["a.txt"],
    })
    (target / "project.json").write_text(content)
    (explicit / "project.json").symlink_to(target / "project.json")

    monkeypatch.chdir(tmp_path)
    assert _inventory_main("explicit/project.json") == 0
    captured = capfd.readouterr()
    assert captured.err == ""
    rows = _row_by_slot(json.loads(captured.out))
    assert str(explicit_slot) in rows
    assert rows[str(explicit_slot)]["root"] == "edits"
    assert rows[str(explicit_slot)]["index_refs"] == [{"line": 1, "role": "begin"}]
    assert str(export_slot) in rows
    assert rows[str(export_slot)]["root"] == "exports"
    assert rows[str(export_slot)]["index_refs"] == [{"line": 2, "role": "read-tree"}]
    assert str(decoy_slot) not in rows


@pytest.mark.parametrize("kind", ["fifo", "fifo-alias", "directory"])
def test_tree_inventory_never_data_opens_config_special_nodes(
    project, monkeypatch, capfd, kind,
):
    tmp_path, workspace, edits, exports, config = project
    target = tmp_path / "config-special"
    if kind == "directory":
        target.mkdir(mode=0o700)
        argument = target
    else:
        os.mkfifo(target, mode=0o600)
        alias = tmp_path / "config-special-link.json"
        alias.symlink_to(target)
        argument = target if kind == "fifo" else alias
    data_opens = []

    def fail_read(fd, limit):
        data_opens.append(fd)
        raise AssertionError("configuration special node was opened as data")

    monkeypatch.setattr(version_cli, "_read_bound_regular", fail_read)
    assert _inventory_main(argument) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert captured.err
    assert data_opens == []


def test_tree_inventory_enforces_config_byte_limit(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    base = json.dumps({
        "workspace": "v", "edits": "edit", "exports": "export", "files": ["a.txt"],
    }, separators=(",", ":")).encode("utf-8")
    config.write_bytes(base + b" " * (65536 - len(base)))
    process = _inventory(config)
    assert process.returncode == 0, process.stderr.decode()
    assert process.stderr == b""
    assert json.loads(process.stdout)[0]["slot"] == str(slot)

    config.write_bytes(base + b" " * (65537 - len(base)))
    process = _inventory(config)
    assert process.returncode == 2
    assert process.stdout == b""
    assert b"64 KiB" in process.stderr


def test_tree_inventory_config_depth_exhaustion_is_an_outer_failure(project):
    tmp_path, workspace, edits, exports, config = project
    depth = 10_000
    config.write_bytes(b"[" * depth + b"]" * depth)
    process = _inventory(config)
    assert process.returncode == 1
    assert process.stdout == b""
    assert b"recursion" in process.stderr.lower()


def test_tree_inventory_rejects_ordinary_config_json_failures(project):
    tmp_path, workspace, edits, exports, config = project
    invalid = tmp_path / "invalid.json"
    invalid.write_bytes(b"{")
    process = _inventory(invalid)
    assert process.returncode == 2 and process.stdout == b""
    assert process.stderr

    non_object = tmp_path / "non-object.json"
    non_object.write_bytes(b"[]")
    process = _inventory(non_object)
    assert process.returncode == 2 and process.stdout == b""
    assert b"JSON" in process.stderr


def _tree_meta(record: dict, **overrides) -> dict:
    meta = {key: value for key, value in record.items() if key not in ("tree", "meta")}
    meta["format"] = "molt.tree-meta/1"
    meta.update(overrides)
    return meta


def _write_tree_meta(slot: Path, meta: dict) -> Path:
    path = slot / "meta.json"
    path.write_bytes(canonical_json_bytes(meta))
    path.chmod(0o600)
    return path


def _check_metadata(
    config: Path, *args: str, env: dict | None = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "molt", "project", "--config", str(config),
         "trees", "--check-metadata", *map(str, args)],
        capture_output=True, timeout=20, env=env or _offline_env(),
    )


def _check_metadata_json(config: Path, *args: str) -> list[dict]:
    process = _check_metadata(config, *args)
    assert process.returncode == 0, process.stderr.decode()
    assert process.stderr == b""
    assert process.stdout.endswith(b"\n") and not process.stdout.endswith(b"\n\n")
    return json.loads(process.stdout)


def _check_main(config: Path, *args: str) -> int:
    return main(["project", "--config", str(config), "trees", "--check-metadata", *args])


def _valid_index_case(
    workspace: Path, root: Path, *, role: str = "begin",
    name: str = "molt-tree-alpha", project: bool = True,
) -> tuple[Path, dict]:
    slot = _slot(root, name, project=project, meta=False)
    record = _record(slot / "project", role=role)
    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record])
    return slot, record


def test_tree_metadata_check_help_and_empty_workspace_are_read_only(project):
    tmp_path, workspace, edits, exports, config = project
    help_process = subprocess.run(
        [sys.executable, "-m", "molt", "project", "trees", "--help"],
        capture_output=True, text=True, timeout=15, env=_offline_env(),
    )
    assert help_process.returncode == 0
    assert "--check-metadata" in help_process.stdout
    assert "meta.json" in help_process.stdout
    assert "不读取 meta 载荷" in help_process.stdout
    assert "过滤不缩小检查范围" in help_process.stdout

    before = _snapshot(tmp_path)
    process = _check_metadata(config)
    assert process.returncode == 0
    assert process.stdout == b"[]\n"
    assert process.stderr == b""
    assert _snapshot(tmp_path) == before
    assert not (workspace / "project-session.json").exists()
    assert not (workspace / "project-session.lock").exists()
    assert not (workspace / "project-state").exists()

    _write_index(workspace, [])
    before = _snapshot(tmp_path)
    process = _check_metadata(config)
    assert process.returncode == 0 and process.stdout == b"[]\n"
    assert process.stderr == b""
    assert _snapshot(tmp_path) == before


def test_tree_metadata_check_ignores_unreferenced_roots(project):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    expected = [{**record, "missing": False}]

    exports.rmdir()
    assert _check_metadata_json(config) == expected

    exports.write_bytes(b"not a directory")
    exports.chmod(0o600)
    assert _check_metadata_json(config) == expected

    exports.unlink()
    exports.mkdir(mode=0o755)
    assert _check_metadata_json(config) == expected

    # Only the exports root is referenced: an unusable edits root is not observed.
    exports.chmod(0o700)
    exports_slot, read = _valid_index_case(workspace, exports, role="read-tree", name="molt-tree-gamma")
    expected = [{**read, "missing": False}]
    edits.rename(tmp_path / "edit-old")
    edits.write_bytes(b"not a directory")
    edits.chmod(0o600)
    assert _check_metadata_json(config) == expected

    # An empty index observes neither root.
    _write_index(workspace, [])
    assert _check_metadata_json(config) == []
    assert exports_slot.exists()


@pytest.mark.parametrize("kind", ["missing", "file", "mode", "dangling"])
def test_tree_metadata_check_rejects_unsafe_or_missing_referenced_root(project, kind, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(exports, "molt-tree-alpha", meta=False)
    record = _record(slot / "project", role="read-tree")
    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record])

    if kind == "missing":
        exports.rename(tmp_path / "export-old")
    elif kind == "file":
        exports.rename(tmp_path / "export-old")
        exports.write_bytes(b"not a directory")
        exports.chmod(0o600)
    elif kind == "mode":
        exports.chmod(0o750)
    else:
        exports.rename(tmp_path / "export-old")
        exports.symlink_to(tmp_path / "does-not-exist", target_is_directory=True)

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "root" in captured.err


def _field_mismatch_cases() -> list[tuple[str, dict]]:
    return [
        ("role", {"role": "opencode", "snapshot": "sha256:" + "b" * 64, "branch": None}),
        ("snapshot", {"snapshot": "sha256:" + "b" * 64}),
        ("generation", {"generation": 1}),
        ("branch", {"branch": "other"}),
        ("label", {"label": "other"}),
        ("task_sha256", {"task_sha256": "sha256:" + "b" * 64}),
        ("session", {"session": "other"}),
        ("created_at", {"created_at": "2026-12-02T00:00:00+00:00"}),
        ("writer", {"writer": "local"}),
    ]


@pytest.mark.parametrize(
    ("field", "overrides"), _field_mismatch_cases(),
    ids=[field for field, _ in _field_mismatch_cases()],
)
def test_tree_metadata_check_compares_every_variable_field(project, field, overrides, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    _write_tree_meta(slot, _tree_meta(record, **overrides))

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert field in captured.err
    assert "index line 1" in captured.err


def test_tree_metadata_check_keeps_original_time_spelling(project, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", meta=False)
    record = _record(slot / "project", created_at="2026-12-01T00:00:00Z")
    _write_tree_meta(slot, _tree_meta(record, created_at="2026-12-01T00:00:00+00:00"))
    _write_index(workspace, [record])

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "created_at" in captured.err


@pytest.mark.parametrize("kind", [
    "empty-object", "wrong-format", "extra-key", "trailing-lf", "non-canonical",
    "invalid-utf8", "pinned", "retention-until", "snapshot-prefix",
])
def test_tree_metadata_check_rejects_invalid_metadata_documents(project, kind, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", meta=False)
    record = _record(slot / "project")
    meta = _tree_meta(record)
    if kind == "empty-object":
        raw = b"{}"
    elif kind == "wrong-format":
        raw = canonical_json_bytes({**meta, "format": "molt.tree-meta/2"})
    elif kind == "extra-key":
        raw = canonical_json_bytes({**meta, "extra": 1})
    elif kind == "trailing-lf":
        raw = canonical_json_bytes(meta) + b"\n"
    elif kind == "non-canonical":
        raw = json.dumps(meta, indent=1).encode()
    elif kind == "invalid-utf8":
        raw = b"\xff"
    elif kind == "pinned":
        raw = canonical_json_bytes({**meta, "pinned": True})
    elif kind == "retention-until":
        raw = canonical_json_bytes({**meta, "retention_until": "2026-12-02T00:00:00+00:00"})
    else:
        raw = canonical_json_bytes({**meta, "snapshot": "b" * 64})
    path = slot / "meta.json"
    path.write_bytes(raw)
    path.chmod(0o600)
    _write_index(workspace, [record])

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "invalid" in captured.err
    assert "index line 1" in captured.err


def test_tree_metadata_check_missing_metadata_and_project_are_distinct(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", project=False, meta=False)
    record = _record(slot / "project")
    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record])

    assert _check_metadata_json(config) == [{**record, "missing": True}]
    (slot / "project").mkdir(mode=0o700)
    assert _check_metadata_json(config) == [{**record, "missing": False}]

    (slot / "meta.json").unlink()
    process = _check_metadata(config)
    assert process.returncode == 2 and process.stdout == b""
    assert b"metadata is missing" in process.stderr
    assert b"index line 1" in process.stderr


def test_tree_metadata_check_missing_slot_and_root_are_static(project):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    slot.rename(tmp_path / "slot-old")
    process = _check_metadata(config)
    assert process.returncode == 2 and process.stdout == b""
    assert b"slot is missing" in process.stderr

    edits.rmdir()
    process = _check_metadata(config)
    assert process.returncode == 2 and process.stdout == b""
    assert b"root is missing" in process.stderr


def test_tree_metadata_check_role_conflict_precedes_static_slot_errors(
    project, monkeypatch, capfd,
):
    tmp_path, workspace, edits, exports, config = project
    other = _slot(edits, "molt-tree-other", project=False, meta=False)
    begin = _record(other / "project")
    slot = _slot(exports, "molt-tree-alpha", project=False, meta=False)
    read = _record(slot / "project", role="read-tree", label="a")
    opencode = _record(slot / "project", role="opencode", label="b")
    _write_index(workspace, [begin, read, opencode])
    monkeypatch.setattr(
        project_state, "_observe_meta_check_slot",
        lambda root, name: pytest.fail("a role conflict must not observe slots"),
    )

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "role conflict" in captured.err
    assert "read-tree" in captured.err and "opencode" in captured.err
    assert "line 2" in captured.err and "line 3" in captured.err
    assert "metadata is missing" not in captured.err

    assert _check_main(config, "--label", "a") == 2
    captured = capfd.readouterr()
    assert captured.out == "" and "role conflict" in captured.err
    assert _check_main(config, "--role", "read-tree") == 2
    captured = capfd.readouterr()
    assert captured.out == "" and "role conflict" in captured.err


def test_tree_metadata_check_role_conflict_closes_global_evidence(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(exports, "molt-tree-alpha", project=False, meta=False)
    read = _record(slot / "project", role="read-tree")
    opencode = _record(slot / "project", role="opencode")
    index = _write_index(workspace, [read, opencode])
    original = project_state._tree_role_conflict

    def conflict_then_append(records, roots):
        result = original(records, roots)
        index.write_bytes(index.read_bytes() + canonical_json_bytes(read) + b"\n")
        return result

    monkeypatch.setattr(project_state, "_tree_role_conflict", conflict_then_append)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_bad_index_does_not_create_role_conflict(project, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(exports, "molt-tree-alpha", project=False, meta=False)
    other = _slot(exports, "molt-tree-other", project=False, meta=False)
    read = _record(slot / "project", role="read-tree")
    opencode = _record(slot / "project", role="opencode")
    state = workspace / "project-state"
    state.mkdir(mode=0o700, exist_ok=True)
    index = state / "trees.jsonl"
    index.write_bytes(
        canonical_json_bytes({**read, "meta": str(other / "meta.json")}) + b"\n"
        + canonical_json_bytes(opencode) + b"\n"
    )
    index.chmod(0o600)

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "role conflict" not in captured.err


def test_tree_metadata_check_preserves_duplicates_and_separates_roots(project):
    tmp_path, workspace, edits, exports, config = project
    edits_slot = _slot(edits, "molt-tree-alpha", meta=False)
    begin = _record(edits_slot / "project")
    _write_tree_meta(edits_slot, _tree_meta(begin))
    exports_slot = _slot(exports, "molt-tree-alpha", meta=False)
    read = _record(exports_slot / "project", role="read-tree")
    _write_tree_meta(exports_slot, _tree_meta(read))
    _write_index(workspace, [begin, read, begin, read])

    assert _check_metadata_json(config) == [
        {**begin, "missing": False}, {**read, "missing": False},
        {**begin, "missing": False}, {**read, "missing": False},
    ]


def test_tree_metadata_check_compares_each_duplicate_line(project, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(exports, "molt-tree-alpha", meta=False)
    first = _record(slot / "project", role="read-tree", label="secret-alpha")
    second = _record(slot / "project", role="read-tree", label="secret-beta")
    _write_tree_meta(slot, _tree_meta(first))
    _write_index(workspace, [first, second])

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "index line 2" in captured.err
    assert "label" in captured.err
    assert "secret-alpha" not in captured.err and "secret-beta" not in captured.err


def test_tree_metadata_check_filters_only_after_full_validation(project):
    tmp_path, workspace, edits, exports, config = project
    begin_slot = _slot(edits, "molt-tree-alpha", meta=False)
    begin = _record(begin_slot / "project", label="keep")
    _write_tree_meta(begin_slot, _tree_meta(begin))
    read_slot = _slot(exports, "molt-tree-gamma", meta=False)
    read = _record(read_slot / "project", role="read-tree", label="other")
    _write_tree_meta(read_slot, _tree_meta(read))
    index = _write_index(workspace, [begin, read])

    original = (read_slot / "meta.json").read_bytes()
    _write_tree_meta(read_slot, _tree_meta(read, label="drifted"))
    process = _check_metadata(config, "--label", "keep")
    assert process.returncode == 2 and process.stdout == b""
    assert b"index line 2" in process.stderr

    (read_slot / "meta.json").write_bytes(original)
    (read_slot / "meta.json").chmod(0o600)
    assert _check_metadata_json(config, "--label", "keep") == [{**begin, "missing": False}]
    assert _check_metadata_json(config, "--role", "read-tree") == [{**read, "missing": False}]
    assert _check_metadata_json(config) == [
        {**begin, "missing": False}, {**read, "missing": False},
    ]
    assert index.exists()


@pytest.mark.parametrize("kind", [
    "workspace-mode", "workspace-symlink", "sidecar-mode", "index-mode",
    "index-symlink", "index-fifo", "index-hardlink", "index-directory",
])
def test_tree_metadata_check_rejects_unsafe_global_inputs(project, kind, capfd):
    tmp_path, workspace, edits, exports, config = project
    _write_index(workspace, [])
    target_config = config
    if kind == "workspace-mode":
        workspace.chmod(0o755)
    elif kind == "workspace-symlink":
        (tmp_path / "workspace-link").symlink_to(workspace, target_is_directory=True)
        target_config = tmp_path / "project-workspace-link.json"
        _write_config(target_config, workspace="workspace-link")
    elif kind == "sidecar-mode":
        (workspace / "project-state").chmod(0o755)
    else:
        index = _index_path(workspace)
        if kind == "index-mode":
            index.chmod(0o644)
        elif kind == "index-symlink":
            decoy = tmp_path / "index-decoy"
            decoy.write_bytes(b"")
            decoy.chmod(0o600)
            index.unlink()
            index.symlink_to(decoy)
        elif kind == "index-fifo":
            index.unlink()
            os.mkfifo(index, mode=0o600)
        elif kind == "index-hardlink":
            os.link(index, tmp_path / "index-hardlink")
        else:
            index.unlink()
            index.mkdir(mode=0o700)

    assert _check_main(target_config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""


@pytest.mark.parametrize("kind", [
    "slot-mode", "slot-file", "slot-symlink", "meta-symlink", "meta-hardlink",
    "meta-mode", "meta-directory", "meta-fifo", "project-file", "project-symlink",
])
def test_tree_metadata_check_rejects_unsafe_referenced_objects(project, kind, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    project_path = slot / "project"
    meta = slot / "meta.json"
    if kind == "slot-mode":
        slot.chmod(0o750)
    elif kind == "slot-file":
        slot.rename(tmp_path / "slot-moved")
        slot.write_bytes(b"not a directory")
    elif kind == "slot-symlink":
        decoy = tmp_path / "slot-decoy"
        decoy.mkdir(mode=0o700)
        slot.rename(decoy / "real")
        slot.symlink_to(decoy / "real", target_is_directory=True)
    elif kind == "meta-symlink":
        real = slot / "meta-real.json"
        real.write_bytes(meta.read_bytes())
        real.chmod(0o600)
        meta.unlink()
        meta.symlink_to(real)
    elif kind == "meta-hardlink":
        os.link(meta, slot / "meta-copy.json")
    elif kind == "meta-mode":
        meta.chmod(0o644)
    elif kind == "meta-directory":
        meta.unlink()
        meta.mkdir(mode=0o700)
    elif kind == "meta-fifo":
        meta.unlink()
        os.mkfifo(meta, mode=0o600)
    elif kind == "project-file":
        project_path.rename(tmp_path / "project-moved")
        project_path.write_bytes(b"not a directory")
    else:
        project_path.rename(tmp_path / "project-real")
        project_path.symlink_to(tmp_path / "project-real", target_is_directory=True)

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""


def test_tree_metadata_check_null_is_not_an_empty_string(project, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    _write_tree_meta(slot, _tree_meta(record, label=""))

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "label" in captured.err


def test_tree_metadata_check_requires_config(project, capfd):
    tmp_path, workspace, edits, exports, config = project
    assert main(["project", "trees", "--check-metadata"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "--config" in captured.err


def test_tree_metadata_check_detects_missing_metadata_appearance(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", project=False, meta=False)
    record = _record(slot / "project")
    _write_tree_meta(slot, _tree_meta(record))
    (slot / "meta.json").unlink()
    _write_index(workspace, [record])
    original = project_state._observe_meta_check_slot

    def observe_then_create(root, name):
        observed = original(root, name)
        _write_tree_meta(slot, _tree_meta(record))
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_create)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_detects_root_alias_repoint(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    alias = tmp_path / "edit-link"
    alias.symlink_to(edits, target_is_directory=True)
    aliased = tmp_path / "project-alias.json"
    _write_config(aliased, edits="edit-link")
    decoy = tmp_path / "decoy-root"
    decoy.mkdir(mode=0o700)
    _slot(decoy, "molt-tree-beta")
    original = project_state._observe_meta_check_slot

    def observe_then_repoint(root_fd, name):
        observed = original(root_fd, name)
        alias.unlink()
        alias.symlink_to(decoy, target_is_directory=True)
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_repoint)
    assert _check_main(aliased) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_ignores_unrelated_slot_addition(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    original = project_state._observe_meta_check_slot

    def observe_then_add(root_fd, name):
        observed = original(root_fd, name)
        _slot(edits, "molt-tree-late")
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_add)
    assert _check_main(config) == 0
    captured = capfd.readouterr()
    assert captured.out != ""
    assert captured.err == ""
    assert json.loads(captured.out) == [{**record, "missing": False}]


def test_tree_metadata_check_detects_project_and_slot_appearance(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", project=False, meta=False)
    record = _record(slot / "project")
    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record])
    original = project_state._observe_meta_check_slot

    def observe_then_create_project(root, name):
        observed = original(root, name)
        (slot / "project").mkdir(mode=0o700)
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_create_project)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    monkeypatch.undo()

    (slot / "project").rmdir()
    slot.rename(tmp_path / "slot-old")
    missing = _record(edits / "molt-tree-gone" / "project")
    _write_index(workspace, [missing])

    def observe_then_create_slot(root, name):
        observed = original(root, name)
        _slot(edits, "molt-tree-gone")
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_create_slot)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""


def test_tree_metadata_check_unreadable_metadata_is_static(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _valid_index_case(workspace, edits)
    original = project_state._read_pinned_regular

    def fail_metadata(fd, limit=project_state.MAX_STATE_BYTES):
        if limit == project_state.MAX_JSON_BYTES:
            raise ProjectInventoryError("cannot read the bound regular file")
        return original(fd, limit)

    monkeypatch.setattr(project_state, "_read_pinned_regular", fail_metadata)
    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "metadata cannot be read" in captured.err


def test_tree_metadata_check_invalid_metadata_plus_rewrite_is_drift(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", meta=False)
    record = _record(slot / "project")
    meta = slot / "meta.json"
    meta.write_bytes(b"{}")
    meta.chmod(0o600)
    _write_index(workspace, [record])
    original = project_state._observe_meta_check_slot

    def observe_then_rewrite(root, name):
        observed = original(root, name)
        with meta.open("r+b") as handle:
            handle.write(b"X")
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_rewrite)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


@pytest.mark.parametrize("mode", ["in-place", "replace", "slot-move", "index-append"])
def test_tree_metadata_check_detects_established_evidence_changes(
    project, monkeypatch, capfd, mode,
):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    index = _index_path(workspace)
    meta = slot / "meta.json"
    original = project_state._observe_meta_check_slot

    def observe_then_change(root, name):
        observed = original(root, name)
        if mode == "in-place":
            with meta.open("r+b") as handle:
                handle.write(b"X")
        elif mode == "replace":
            temporary = slot / ".meta-new"
            temporary.write_bytes(meta.read_bytes())
            temporary.chmod(0o600)
            os.replace(temporary, meta)
        elif mode == "slot-move":
            slot.rename(tmp_path / "slot-moved")
        else:
            index.write_bytes(index.read_bytes() + canonical_json_bytes(record) + b"\n")
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_change)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_closes_earlier_slots_on_later_failure(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    first_slot = _slot(edits, "molt-tree-alpha", meta=False)
    first = _record(first_slot / "project")
    _write_tree_meta(first_slot, _tree_meta(first))
    second_slot = _slot(edits, "molt-tree-beta", project=False, meta=False)
    second = _record(second_slot / "project")
    _write_index(workspace, [first, second])
    original = project_state._observe_meta_check_slot

    def observe_then_change_first(root, name):
        observed = original(root, name)
        if name == "molt-tree-beta":
            with (first_slot / "meta.json").open("r+b") as handle:
                handle.write(b"X")
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_change_first)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_missing_index_creation_is_drift(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", meta=False)
    record = _record(slot / "project")
    _write_tree_meta(slot, _tree_meta(record))
    original = project_state._open_inventory_index

    def open_then_create(workspace_fd, roots):
        view = original(workspace_fd, roots)
        _write_index(workspace, [record])
        return view

    monkeypatch.setattr(project_state, "_open_inventory_index", open_then_create)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_rejects_config_change_during_read(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _valid_index_case(workspace, edits)
    original = version_cli._read_bound_regular

    def read_then_rewrite(fd, limit):
        data = original(fd, limit)
        config.write_bytes(config.read_bytes())
        return data

    monkeypatch.setattr(version_cli, "_read_bound_regular", read_then_rewrite)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "configuration changed" in captured.err


def test_tree_metadata_check_rejects_config_alias_repoint_during_read(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _valid_index_case(workspace, edits)
    alias = tmp_path / "config-link.json"
    alias.symlink_to(config)
    other = tmp_path / "other-config.json"
    _write_config(other)
    original = version_cli._read_bound_regular

    def read_then_repoint(fd, limit):
        data = original(fd, limit)
        alias.unlink()
        alias.symlink_to(other)
        return data

    monkeypatch.setattr(version_cli, "_read_bound_regular", read_then_repoint)
    assert _check_main(alias) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "configuration changed" in captured.err


def test_tree_metadata_check_keeps_captured_config_after_its_window(project, monkeypatch):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    original = project_cli.Project.metadata_check

    def replace_then_check(self, **kwargs):
        config.write_text(json.dumps({"workspace": "missing"}))
        return original(self, **kwargs)

    monkeypatch.setattr(project_cli.Project, "metadata_check", replace_then_check)
    assert _check_metadata_json(config) == [{**record, "missing": False}]
    assert slot.exists()


def test_tree_metadata_check_rejects_bad_config_inputs(project):
    tmp_path, workspace, edits, exports, config = project
    missing = _check_metadata(tmp_path / "missing.json")
    assert missing.returncode == 2 and missing.stdout == b""

    fifo = tmp_path / "config-fifo"
    os.mkfifo(fifo, mode=0o600)
    fifo_process = _check_metadata(fifo)
    assert fifo_process.returncode == 2 and fifo_process.stdout == b""

    invalid = tmp_path / "invalid.json"
    invalid.write_text("{")
    invalid_process = _check_metadata(invalid)
    assert invalid_process.returncode == 2 and invalid_process.stdout == b""

    non_object = tmp_path / "non-object.json"
    non_object.write_text("[]")
    non_object_process = _check_metadata(non_object)
    assert non_object_process.returncode == 2 and non_object_process.stdout == b""

    config.write_bytes(b"{" + b" " * 65536 + b"}")
    oversized = _check_metadata(config)
    assert oversized.returncode == 2 and oversized.stdout == b""

    _write_config(config)
    workspace.rmdir()
    missing_workspace = _check_metadata(config)
    assert missing_workspace.returncode == 2 and missing_workspace.stdout == b""


def test_tree_metadata_check_enforces_bounded_inputs(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    config.write_bytes(b"{" + b" " * 65536 + b"}")
    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    _write_config(config)

    slot, record = _valid_index_case(workspace, edits)
    meta = slot / "meta.json"
    meta.write_bytes(b"x" * 65537)
    meta.chmod(0o600)
    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""

    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record, record])
    monkeypatch.setattr(project_state, "MAX_TREE_RECORDS", 1)
    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    monkeypatch.undo()

    monkeypatch.setattr(project_state, "MAX_JSON_BYTES", 64)
    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""


def test_tree_metadata_check_takes_no_index_lock_and_writes_nothing(project, monkeypatch):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    index = _index_path(workspace)
    # No root or slot enumeration budget applies to this entry point.
    monkeypatch.setattr(project_state, "MAX_INVENTORY_ROOT_ENTRIES", 0)
    monkeypatch.setattr(project_state, "MAX_INVENTORY_SLOT_ENTRIES", 0)
    before = _snapshot(tmp_path)
    with index.open("rb") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        process = _check_metadata(config)
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == [{**record, "missing": False}]
    assert _snapshot(tmp_path) == before


def test_tree_metadata_check_data_opens_only_pinned_objects(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _valid_index_case(workspace, edits)
    real_open = os.open
    calls = []

    def recording_open(path, flags, *args, **kwargs):
        calls.append((path, flags))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(project_state.os, "open", recording_open)
    assert _check_main(config) == 0
    captured = capfd.readouterr()
    assert captured.err == ""
    for name in ("trees.jsonl", "meta.json"):
        matching = [flags for path, flags in calls if path == name]
        assert matching
        assert all(flags & os.O_PATH for flags in matching)
    config_calls = [
        flags for path, flags in calls
        if isinstance(path, (str, Path)) and str(path).endswith("project.json")
    ]
    assert config_calls
    assert all(flags & os.O_PATH for flags in config_calls)
    assert any(
        isinstance(path, str) and path.startswith("/proc/self/fd/")
        for path, _ in calls
    )


def test_tree_metadata_check_accepts_stable_root_aliases(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", meta=False)
    record = _record(slot / "project")
    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record])
    (tmp_path / "edit-link").symlink_to(edits, target_is_directory=True)
    final_alias = tmp_path / "project-final-alias.json"
    _write_config(final_alias, edits="edit-link")
    assert _check_metadata_json(final_alias) == [{**record, "missing": False}]

    parent = tmp_path / "real-parent"
    (parent / "child").mkdir(parents=True, mode=0o700)
    nested_slot = _slot(parent / "child", "molt-tree-beta", meta=False)
    nested = _record(nested_slot / "project")
    _write_tree_meta(nested_slot, _tree_meta(nested))
    _write_index(workspace, [nested])
    (tmp_path / "parent-link").symlink_to(parent, target_is_directory=True)
    ancestor_alias = tmp_path / "project-ancestor-alias.json"
    _write_config(ancestor_alias, edits="parent-link/child")
    assert _check_metadata_json(ancestor_alias) == [{**nested, "missing": False}]


def test_tree_metadata_check_rejects_index_alias_spelling(project):
    tmp_path, workspace, edits, exports, config = project
    _slot(edits, "molt-tree-alpha")
    (tmp_path / "edit-link").symlink_to(edits, target_is_directory=True)
    aliased = tmp_path / "project-alias.json"
    _write_config(aliased, edits="edit-link")
    _write_index(workspace, [_record(tmp_path / "edit-link" / "molt-tree-alpha" / "project")])

    process = _check_metadata(aliased)
    assert process.returncode == 2
    assert process.stdout == b""
    assert b"different root or slot" in process.stderr


def test_tree_metadata_check_failure_paths_are_read_only(project):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    before = _snapshot(tmp_path)
    assert _check_metadata_json(config) == [{**record, "missing": False}]
    assert _snapshot(tmp_path) == before

    (slot / "meta.json").unlink()
    before = _snapshot(tmp_path)
    process = _check_metadata(config)
    assert process.returncode == 2 and process.stdout == b""
    assert _snapshot(tmp_path) == before
    assert not (workspace / "project-session.json").exists()
    assert not (workspace / "project-session.lock").exists()


def test_tree_metadata_check_output_bytes_ignore_text_encoding(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-测", meta=False)
    record = _record(slot / "project", label="测")
    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record])
    ascii_env = {**_offline_env(), "PYTHONIOENCODING": "ascii", "LC_ALL": "C", "LANG": "C"}
    utf8_env = {**_offline_env(), "PYTHONIOENCODING": "utf-8"}
    ascii_process = _check_metadata(config, env=ascii_env)
    utf8_process = _check_metadata(config, env=utf8_env)
    assert ascii_process.returncode == utf8_process.returncode == 0
    assert ascii_process.stderr == utf8_process.stderr == b""
    assert ascii_process.stdout == utf8_process.stdout
    assert b"molt-tree-\xe6\xb5\x8b" in ascii_process.stdout
    assert json.loads(ascii_process.stdout) == [{**record, "missing": False}]


def test_tree_metadata_check_closed_stdout_pipe_exits_1(project):
    tmp_path, workspace, edits, exports, config = project
    _valid_index_case(workspace, edits)
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    try:
        process = subprocess.run(
            [sys.executable, "-m", "molt", "project", "--config", str(config),
             "trees", "--check-metadata"],
            stdout=write_fd, stderr=subprocess.PIPE, timeout=20, env=_offline_env(),
        )
    finally:
        os.close(write_fd)
    assert process.returncode == 1, process.stderr
    assert b"cannot write tree metadata check output" in process.stderr
    assert b"Exception ignored" not in process.stderr


def test_tree_metadata_check_output_errors_map_to_exit_1(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _valid_index_case(workspace, edits)

    def fail(_payload):
        raise BlockingIOError(11, "try again")

    monkeypatch.setattr(version_cli, "_write_inventory", fail)
    assert _check_main(config) == 1
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "cannot write tree metadata check output" in captured.err


@pytest.mark.integration
def test_tree_metadata_check_matches_real_publishers_and_default_trees(
    tmp_path, monkeypatch, capfd,
):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    monkeypatch.setattr(version_cli, "run_opencode", lambda tree, arguments: None)
    with _server(kernel, workspace / "state"):
        begin = _project(config, "begin", "--label", "begin")
        (Path(begin["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "one")
        _project(config, "read-tree", "--label", "reader")
        assert main([
            "project", "--config", str(config), "opencode",
            "--label", "job", "--", "run", "demo",
        ]) == 0
    capfd.readouterr()

    records = _read_index(workspace)
    assert [record["role"] for record in records] == ["begin", "read-tree", "opencode"]
    rows = _check_metadata_json(config)
    assert rows == [{**record, "missing": False} for record in records]
    assert _project(config, "trees") == rows

    # The default `trees` query still does not read metadata payloads.
    for record in records:
        meta = Path(record["meta"])
        meta.write_bytes(b"{}")
        meta.chmod(0o600)
    assert _project(config, "trees") == [{**record, "missing": False} for record in records]
    process = _check_metadata(config)
    assert process.returncode == 2 and process.stdout == b""
    assert b"metadata is invalid" in process.stderr


@pytest.mark.integration
def test_tree_metadata_check_read_does_not_make_publisher_skip_append(
    tmp_path, monkeypatch, capfd,
):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        _project(config, "begin", "--label", "first")

    started = threading.Event()
    release = threading.Event()
    observed = []
    original = project_state._observe_meta_check_slot

    def pause_for_publisher(root_fd, name):
        observed.append(name)
        started.set()
        if not release.wait(20):
            raise AssertionError("metadata check did not resume")
        return original(root_fd, name)

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", pause_for_publisher)
    results = []

    def run_check():
        results.append(_check_main(config))

    thread = threading.Thread(target=run_check)
    thread.start()
    try:
        assert started.wait(20)
        with _server(kernel, workspace / "state"):
            publisher = subprocess.run(
                [sys.executable, "-m", "molt", "project", "--config", str(config),
                 "begin", "--label", "concurrent"],
                capture_output=True, text=True, timeout=20,
            )
        assert publisher.returncode == 0, publisher.stderr
        assert "warning:" not in publisher.stderr
        assert [record["label"] for record in _read_index(workspace)] == [
            "first", "concurrent",
        ]
    finally:
        release.set()
        thread.join(20)
    assert not thread.is_alive()
    assert results == [3]
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err
    assert len(observed) == 1


# --- branch-review-remediation: strict project drift, line diagnostics ---


def _index_roots(edits: Path, exports: Path) -> dict[str, tuple[Path, Path]]:
    return {"edits": (edits, edits), "exports": (exports, exports)}


def _open_index_view(project, raw: bytes):
    tmp_path, workspace, edits, exports, config = project
    state = workspace / "project-state"
    state.mkdir(mode=0o700, exist_ok=True)
    state.chmod(0o700)
    index = state / "trees.jsonl"
    index.write_bytes(raw)
    index.chmod(0o600)
    fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return project_state._open_inventory_index(fd, _index_roots(edits, exports))
    finally:
        os.close(fd)


def _close_index_view(view) -> None:
    if view is None:
        return
    for fd in (view.fd, view.parent_fd):
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _index_error_for(project, raw: bytes):
    view = _open_index_view(project, raw)
    try:
        return view.error
    finally:
        _close_index_view(view)


def _good_record(project) -> tuple[Path, dict]:
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", meta=False)
    return slot, _record(slot / "project")


@pytest.mark.parametrize("kind", ["project-file", "project-symlink"])
def test_tree_metadata_check_initial_project_failure_is_static(project, kind, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    project_path = slot / "project"
    if kind == "project-file":
        project_path.rename(tmp_path / "project-moved")
        project_path.write_bytes(b"not a directory")
    else:
        project_path.rename(tmp_path / "project-real")
        project_path.symlink_to(tmp_path / "project-real", target_is_directory=True)

    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "project entry is unsafe" in captured.err
    assert "index line 1" in captured.err


def test_tree_metadata_check_project_replaced_after_open_is_drift(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    project_path = slot / "project"
    original = project_state._check_name_binding
    state = {"replaced": False}

    def replace_then_check(name, fd, parent_fd):
        if name == "project" and not state["replaced"]:
            state["replaced"] = True
            project_path.rename(tmp_path / "project-moved")
            project_path.mkdir(mode=0o700)
        return original(name, fd, parent_fd)

    monkeypatch.setattr(project_state, "_check_name_binding", replace_then_check)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_project_disappearance_after_observation_is_drift(
    project, monkeypatch, capfd,
):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    original = project_state._observe_meta_check_slot

    def observe_then_remove(root, name):
        observed = original(root, name)
        (slot / "project").rmdir()
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_remove)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_project_identity_read_failure_is_drift(
    project, monkeypatch, capfd,
):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    original_check = project_state._check_name_binding
    original_fstat = project_state._fstat_entry
    project_fds: set[int] = set()

    def check(name, fd, parent_fd):
        if name == "project":
            project_fds.add(fd)
        return original_check(name, fd, parent_fd)

    def fstat(fd):
        if fd in project_fds:
            raise project_state.ProjectStateCorrupt()
        return original_fstat(fd)

    monkeypatch.setattr(project_state, "_check_name_binding", check)
    monkeypatch.setattr(project_state, "_fstat_entry", fstat)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_open_inventory_index_line_diagnostics(project):
    slot, record = _good_record(project)
    tmp_path, workspace, edits, exports, config = project
    good = canonical_json_bytes(record)
    wrong_root = canonical_json_bytes({**record, "tree": str(exports / slot.name / "project")})
    wrong_schema = canonical_json_bytes({**record, "format": "molt.tree-index/0"})
    cases = [
        ("bad-json", good + b"\n" + b"{" + b"\n" + good + b"\n", 2, "line"),
        ("bad-schema", good + b"\n" + wrong_schema + b"\n" + good + b"\n", 2, "line"),
        ("reference", good + b"\n" + wrong_root + b"\n" + good + b"\n", 2, "reference"),
        ("partial", good + b"\n" + good + b"\n" + b"{", 3, "line"),
        ("empty", good + b"\n\n" + good + b"\n", 2, "line"),
    ]
    for kind, raw, line, category in cases:
        error = _index_error_for(project, raw)
        assert error is not None, kind
        assert isinstance(error, ProjectInventoryError), kind
        assert error.line == line, kind
        assert error.category == category, kind
        assert f"index line {line}" in str(error), kind


def test_open_inventory_index_overlong_line_diagnostic(project, monkeypatch):
    slot, record = _good_record(project)
    good = canonical_json_bytes(record)
    monkeypatch.setattr(project_state, "MAX_JSON_BYTES", len(good) + 1)
    raw = good + b"\n" + b"x" * (len(good) + 10) + b"\n" + good + b"\n"
    error = _index_error_for(project, raw)
    assert error is not None
    assert error.line == 2 and error.category == "line"
    assert "index line 2" in str(error)


def test_open_inventory_index_global_diagnostics(project, monkeypatch):
    slot, record = _good_record(project)
    tmp_path, workspace, edits, exports, config = project
    good = canonical_json_bytes(record) + b"\n"

    monkeypatch.setattr(project_state, "MAX_TREE_RECORDS", 1)
    # The record limit must win over a partial trailing line: an oversized
    # index cannot be reported (or truncated) as a line-local fault.
    error = _index_error_for(project, good + good + b"{")
    assert error is not None
    assert error.line is None and error.category == "state"
    assert "record limit" in str(error)
    assert "partial" not in str(error)
    assert "index line" not in str(error)
    monkeypatch.undo()

    monkeypatch.setattr(project_state, "MAX_STATE_BYTES", 16)
    error = _index_error_for(project, good)
    assert error is not None
    assert error.line is None and error.category == "state"
    assert "index line" not in str(error)
    monkeypatch.undo()

    state = workspace / "project-state"
    state.mkdir(mode=0o700, exist_ok=True)
    state.chmod(0o755)
    fd = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
    try:
        view = project_state._open_inventory_index(fd, _index_roots(edits, exports))
    finally:
        os.close(fd)
    try:
        assert view.error is not None
        assert view.error.line is None and view.error.category == "state"
        assert "index line" not in str(view.error)
    finally:
        _close_index_view(view)


def test_tree_role_conflict_is_structured(project):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(exports, "molt-tree-alpha", meta=False)
    records = [
        _record(slot / "project", role="read-tree"),
        _record(slot / "project", role="opencode"),
    ]
    error = project_state._tree_role_conflict(records, _index_roots(edits, exports))
    assert isinstance(error, ProjectInventoryError)
    assert error.line is None and error.category == "conflict"
    assert "index line 1" in str(error) and "index line 2" in str(error)


def test_meta_check_line_error_is_structured(project):
    tmp_path, workspace, edits, exports, config = project
    record = _record(edits / "molt-tree-alpha" / "project")
    root = project_state._MetaCheckRoot("edits", edits, edits)
    slot = project_state._MetaCheckSlot("edits", "molt-tree-alpha")
    slot.state = "missing"

    error = project_state._meta_check_line_error(root, slot, record, 7)
    assert error is not None and error.line == 7 and error.category == "observation"
    assert "index line 7" in str(error)

    root.error = "referenced tree root is missing"
    slot.state = "present"
    error = project_state._meta_check_line_error(root, slot, record, 8)
    assert error is not None and error.line == 8 and error.category == "observation"
    assert "index line 8" in str(error)


def test_tree_metadata_check_interleaved_duplicate_slots_report_first_line(
    project, capfd,
):
    tmp_path, workspace, edits, exports, config = project
    alpha = _slot(edits, "molt-tree-alpha", meta=False)
    beta = _slot(edits, "molt-tree-beta", meta=False)
    good = _record(alpha / "project")
    _write_tree_meta(alpha, _tree_meta(good))
    mismatched = _record(alpha / "project", label="different")
    missing = _record(beta / "project")

    _write_index(workspace, [good, missing, mismatched])
    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "index line 2" in captured.err
    assert "metadata is missing" in captured.err
    assert "index line 3" not in captured.err

    _write_index(workspace, [mismatched, missing, good])
    assert _check_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "index line 1" in captured.err
    assert "index line 3" not in captured.err


def test_tree_metadata_check_duplicate_rows_keep_evidence(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", meta=False)
    record = _record(slot / "project")
    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record, record])

    process = _check_metadata(config)
    assert process.returncode == 0, process.stderr.decode()
    assert process.stderr == b""
    assert json.loads(process.stdout) == [
        {**record, "missing": False}, {**record, "missing": False},
    ]

    original = project_state._observe_meta_check_slot
    meta_path = slot / "meta.json"
    calls = {"count": 0}

    def observe_then_rewrite(root, name):
        observed = original(root, name)
        calls["count"] += 1
        if calls["count"] == 1:
            meta_path.write_bytes(meta_path.read_bytes())
            meta_path.chmod(0o600)
            info = meta_path.stat()
            os.utime(meta_path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_rewrite)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


def test_tree_metadata_check_duplicate_rows_detect_slot_replacement(
    project, monkeypatch, capfd,
):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha", meta=False)
    record = _record(slot / "project")
    _write_tree_meta(slot, _tree_meta(record))
    _write_index(workspace, [record, record])
    original = project_state._observe_meta_check_slot
    calls = {"count": 0}

    def observe_then_replace(root, name):
        observed = original(root, name)
        calls["count"] += 1
        if calls["count"] == 1:
            slot.rename(tmp_path / "slot-old")
            replacement = _slot(edits, "molt-tree-alpha", meta=False)
            _write_tree_meta(replacement, _tree_meta(record))
        return observed

    monkeypatch.setattr(project_state, "_observe_meta_check_slot", observe_then_replace)
    assert _check_main(config) == 3
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "re-observe" in captured.err


class _CountingScandir:
    def __init__(self, iterator, counter: dict):
        self._iterator = iterator
        self._counter = counter

    def __iter__(self):
        return self

    def __next__(self):
        entry = next(self._iterator)
        self._counter["pulls"] += 1
        return entry

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._iterator.close()

    def close(self) -> None:
        self._iterator.close()


def _counting_scandir(monkeypatch, target: Path, counter: dict) -> None:
    real = os.scandir
    target_text = str(target)

    def counting(fd):
        iterator = real(fd)
        try:
            resolved = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            return iterator
        if resolved == target_text:
            return _CountingScandir(iterator, counter)
        return iterator

    monkeypatch.setattr(project_state.os, "scandir", counting)


def test_tree_inventory_stops_root_enumeration_at_budget(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    for name in ("molt-tree-a", "molt-tree-b", "molt-tree-c", "molt-tree-d"):
        _slot(edits, name)
    monkeypatch.setattr(project_state, "MAX_INVENTORY_ROOT_ENTRIES", 2)
    counter = {"pulls": 0}
    _counting_scandir(monkeypatch, edits, counter)

    assert _inventory_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert counter["pulls"] == 3

    for name in ("molt-tree-c", "molt-tree-d"):
        (edits / name / "meta.json").unlink()
        (edits / name / "project").rmdir()
        (edits / name).rmdir()
    counter["pulls"] = 0
    assert _inventory_main(config) == 0
    capfd.readouterr()
    assert counter["pulls"] == 2


def test_tree_inventory_stops_slot_enumeration_at_budget(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    slot = _slot(edits, "molt-tree-alpha")
    (slot / "extra").write_bytes(b"x")
    monkeypatch.setattr(project_state, "MAX_INVENTORY_SLOT_ENTRIES", 2)
    counter = {"pulls": 0}
    _counting_scandir(monkeypatch, slot, counter)

    assert _inventory_main(config) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert counter["pulls"] == 3


def test_tree_metadata_check_help_states_output_window(project):
    tmp_path, workspace, edits, exports, config = project
    help_process = subprocess.run(
        [sys.executable, "-m", "molt", "project", "trees", "--help"],
        capture_output=True, text=True, timeout=15, env=_offline_env(),
    )
    assert help_process.returncode == 0
    assert "输出开始前" in help_process.stdout
    assert "前缀" in help_process.stdout
    assert "meta.json" in help_process.stdout
    assert "不读取 meta 载荷" in help_process.stdout
    assert "过滤不缩小检查范围" in help_process.stdout


def test_tree_metadata_check_prefix_write_failure_exits_1(project, monkeypatch, capfd):
    tmp_path, workspace, edits, exports, config = project
    _valid_index_case(workspace, edits)

    def write_prefix(payload):
        os.write(1, payload[:1])
        raise BlockingIOError(11, "try again")

    monkeypatch.setattr(version_cli, "_write_inventory", write_prefix)
    assert _check_main(config) == 1
    captured = capfd.readouterr()
    assert captured.out == "["
    assert "cannot write tree metadata check output" in captured.err


def test_tree_metadata_check_success_bytes_are_stable(project):
    tmp_path, workspace, edits, exports, config = project
    slot, record = _valid_index_case(workspace, edits)
    stored = _read_index(workspace)[0]
    expected = (
        json.dumps(
            [{**stored, "missing": False}], ensure_ascii=False, allow_nan=False,
        ) + "\n"
    ).encode("utf-8")

    process = _check_metadata(config)
    assert process.returncode == 0, process.stderr.decode()
    assert process.stderr == b""
    assert process.stdout == expected
