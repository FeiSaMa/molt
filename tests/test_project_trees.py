from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup

from molt import project_cli, project_state, version_cli
from molt.cli import main
from molt.core.hash import canonical_json_bytes, sha256_text
from molt.kernel_client import KernelClient
from molt.project_state import ProjectStateCorrupt

pytestmark = pytest.mark.integration


def _index(workspace: Path) -> Path:
    return workspace / "project-state" / "trees.jsonl"


def _tree(root: Path) -> dict[Path, tuple[int, bytes | None]]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root): (
            stat.S_IMODE(path.lstat().st_mode), path.read_bytes() if path.is_file() else None,
        )
        for path in root.rglob("*")
    }


def _index_records(workspace: Path) -> list[dict]:
    return [json.loads(line) for line in _index(workspace).read_bytes().splitlines()]


def test_begin_writes_meta_and_index_without_raw_task(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    task = "implement the private slice"
    with _server(kernel, workspace / "state"):
        result = _project(
            config, "begin", "--label", "slice-a", "--task", task, "--session", "session-1",
        )

    tree = Path(result["edit"])
    meta_path = tree.parent / "meta.json"
    meta = json.loads(meta_path.read_bytes())
    assert meta == {
        "format": "molt.tree-meta/1", "role": "begin", "snapshot": None,
        "generation": 0, "branch": "main", "label": "slice-a",
        "task_sha256": "sha256:" + sha256_text(task), "session": "session-1",
        "created_at": meta["created_at"], "writer": "synthetic",
        "pinned": False, "retention_until": None,
    }
    assert stat.S_IMODE(meta_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(meta_path.parent.stat().st_mode) == 0o700
    assert task.encode() not in meta_path.read_bytes()

    index_path = _index(workspace)
    assert stat.S_IMODE(index_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(index_path.parent.stat().st_mode) == 0o700
    index = _index_records(workspace)[0]
    assert index == {
        **meta, "format": "molt.tree-index/1",
        "tree": str(tree), "meta": str(meta_path),
    }
    assert index_path.read_bytes() == canonical_json_bytes(index) + b"\n"
    assert task.encode() not in index_path.read_bytes()

    # The kernel is stopped: trees neither loads the session nor needs audit.jsonl.
    records = _project(config, "trees")
    assert records == [{**index, "missing": False}]
    assert "missing" not in json.loads(index_path.read_text().strip())
    assert not (workspace / "project-state" / "audit.jsonl").exists()


def test_begin_after_save_records_tagged_snapshot_and_generation(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        saved = _project(config, "save", "--reason", "first")
        second = _project(config, "begin", "--label", "after-save")

    meta = json.loads((Path(second["edit"]).parent / "meta.json").read_bytes())
    assert meta["snapshot"] == "sha256:" + saved["snapshot"]
    assert meta["generation"] == saved["current"]["generation"] == 1
    assert meta["branch"] == "main" and meta["role"] == "begin"
    assert second["head"] == saved["snapshot"]


def test_read_tree_writes_metadata_and_keeps_output_shape(tmp_path, monkeypatch, capsys):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    task = "pin the reader tree"
    reads = 0
    current = KernelClient.current

    def read_current(client):
        nonlocal reads
        reads += 1
        return current(client)

    def unexpected_status(_self):
        raise AssertionError("read-tree queried project status after exporting")

    with _server(kernel, workspace / "state"):
        first = _project(config, "begin", "--label", "before-read")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        saved = _project(config, "save", "--reason", "first")
        monkeypatch.setattr(project_cli.Project, "_status", unexpected_status)
        monkeypatch.setattr(KernelClient, "current", read_current)
        assert main(["project", "--config", str(config), "read-tree", "--label", "reader", "--task", task]) == 0
    pinned = json.loads(capsys.readouterr().out)

    assert reads == 1
    assert set(pinned) == {"contract", "snapshot", "tree"}
    assert pinned["snapshot"] == saved["snapshot"]
    tree = Path(pinned["tree"])
    meta_path = tree.parent / "meta.json"
    meta = json.loads(meta_path.read_bytes())
    assert meta["format"] == "molt.tree-meta/1" and meta["role"] == "read-tree"
    assert meta["snapshot"] == "sha256:" + saved["snapshot"]
    assert meta["generation"] == saved["current"]["generation"] == 1 and meta["branch"] is None
    assert meta["label"] == "reader" and meta["task_sha256"] == "sha256:" + sha256_text(task)
    assert meta["writer"] == "synthetic" and meta["pinned"] is False
    assert task.encode() not in meta_path.read_bytes()

    index = _index_records(workspace)[-1]
    assert index == {
        **meta, "format": "molt.tree-index/1", "tree": str(tree), "meta": str(meta_path),
    }


def test_opencode_writes_metadata_and_keeps_output_shape(tmp_path, monkeypatch, capsys):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    launches = []

    def record_launch(tree, arguments):
        launches.append((tree, arguments))

    monkeypatch.setattr(version_cli, "run_opencode", record_launch)
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        saved = _project(config, "save", "--reason", "first")
        assert main([
            "project", "--config", str(config), "opencode",
            "--label", "job", "--task", "task", "--session", "s1", "--", "run", "demo",
        ]) == 0

    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert json.loads(captured.err) == result
    tree = Path(result["tree"])
    assert result == {"snapshot": saved["snapshot"], "tree": str(tree)}
    assert launches == [(tree, ["run", "demo"])]
    assert (tree / "opencode.json").read_bytes() == b"version one"

    meta_path = tree.parent / "meta.json"
    meta = json.loads(meta_path.read_bytes())
    assert meta["format"] == "molt.tree-meta/1" and meta["role"] == "opencode"
    assert meta["snapshot"] == "sha256:" + saved["snapshot"]
    assert meta["generation"] == saved["current"]["generation"] == 1 and meta["branch"] is None
    assert meta["label"] == "job" and meta["session"] == "s1"
    assert meta["task_sha256"] == "sha256:" + sha256_text("task")

    index = _index_records(workspace)[-1]
    assert index == {
        **meta, "format": "molt.tree-index/1", "tree": str(tree), "meta": str(meta_path),
    }
    assert _project(config, "trees", "--role", "opencode") == [{**index, "missing": False}]


def test_trees_filters_missing_and_does_not_touch_files(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        alpha = _project(config, "begin", "--label", "alpha")
        (Path(alpha["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "first")
        _project(config, "begin", "--label", "beta")
        pinned = _project(config, "read-tree", "--label", "alpha")

    # Remove one exported slot and leave a corrupt session to prove it is unused.
    shutil.rmtree(Path(alpha["edit"]).parent)
    (workspace / "project-session.json").write_bytes(b"not a session")

    state_before = _tree(workspace / "project-state")
    tree_before = _tree(Path(pinned["tree"]).parent)
    records = _project(config, "trees")
    assert _tree(workspace / "project-state") == state_before
    assert _tree(Path(pinned["tree"]).parent) == tree_before

    by_label = {(record["label"], record["role"]): record for record in records}
    assert by_label[("alpha", "begin")]["missing"] is True
    assert by_label[("beta", "begin")]["missing"] is False
    assert by_label[("alpha", "read-tree")]["missing"] is False

    assert [record["role"] for record in _project(config, "trees", "--role", "read-tree")] == ["read-tree"]
    filtered = _project(config, "trees", "--label", "beta", "--role", "begin")
    assert [record["missing"] for record in filtered] == [False]


def test_trees_without_state_is_read_only(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    before = _tree(workspace)
    assert _project(config, "trees") == []
    assert _tree(workspace) == before
    assert not (workspace / "project-session.json").exists()
    assert not (workspace / "project-session.lock").exists()
    assert not (workspace / "project-state").exists()


def test_tree_index_contention_keeps_metadata_and_reports_busy_read(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    with _server(kernel, workspace / "state"):
        _project(config, "begin", "--label", "indexed")
        index_before = index.read_bytes()
        with index.open("rb") as reader:
            fcntl.flock(reader.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            edit = Path(_project(config, "begin", "--label", "skipped")["edit"])
        assert json.loads((edit.parent / "meta.json").read_bytes())["label"] == "skipped"
        assert index.read_bytes() == index_before

    session_lock = workspace / "project-session.lock"
    session_lock.unlink()
    before = _tree(tmp_path)
    with index.open("rb") as writer:
        fcntl.flock(writer.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert _project(config, "trees", expected=3).strip() == "error: project tree index is busy"
        assert _tree(tmp_path) == before
    assert [record["label"] for record in _project(config, "trees")] == ["indexed"]
    assert _tree(tmp_path) == before
    assert not session_lock.exists()


def test_trees_reports_missing_export_root_without_writes(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        (edit / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "first")
        tree = Path(_project(config, "read-tree")["tree"])

    tree.chmod(0o700)
    shutil.rmtree(tmp_path / "export")
    (workspace / "project-session.lock").unlink()
    before = _tree(tmp_path)
    records = _project(config, "trees")
    assert [(r["tree"], r["missing"]) for r in records] == [(str(edit), False), (str(tree), True)]
    _project(config, "read-tree", expected=1)
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("arguments", [
    ("begin", "--label", "x" * 81),
    ("begin", "--label", "a\nb"),
    ("begin", "--label", "a\u0085b"),
    ("begin", "--session", "x" * 121),
    ("begin", "--session", "a\x7fb"),
    ("begin", "--task", ""),
    ("begin", "--task", "   "),
    ("begin", "--label", "\udcff"),
    ("begin", "--task", "\udcff"),
    ("begin", "--session", "\udcff"),
    ("read-tree", "--label", "x" * 81),
    ("read-tree", "--session", "a\u0085b"),
    ("read-tree", "--task", " "),
    ("opencode", "--label", "x" * 81, "--", "run", "demo"),
    ("opencode", "--session", "a\u0085b", "--", "run", "demo"),
    ("opencode", "--", "run", "--server=example"),
])
def test_invalid_tree_arguments_reject_without_metadata(tmp_path, arguments):
    kernel = _binary()
    _, config = _setup(tmp_path, kernel)
    before = _tree(tmp_path)
    error = _project(config, *arguments, expected=2)
    assert "error:" in error
    assert _tree(tmp_path) == before


@pytest.mark.parametrize(("field", "flag"), [("label", "label"), ("task", "task"), ("session_id", "session")])
def test_tree_fields_reject_surrogates(field, flag):
    fields = dict(label=None, task=None, session_id=None)
    fields[field] = "\udcff"
    with pytest.raises(ValueError, match=f"--{flag}.*UTF-8"):
        project_cli.Project._tree_fields(**fields)


@pytest.mark.parametrize("unsafe", ["slot-mode", "ancestor-symlink", "symlink", "hardlink", "directory", "0644"])
def test_tree_meta_rejects_unsafe_targets_without_writes(tmp_path, unsafe):
    parent = tmp_path / "parent"
    parent.mkdir()
    slot = parent / "slot"
    slot.mkdir(mode=0o700)
    target = slot / "meta.json"
    original = tmp_path / "original"
    original.write_bytes(b"original")

    if unsafe == "slot-mode":
        slot.chmod(0o750)
    elif unsafe == "ancestor-symlink":
        alias = tmp_path / "alias"
        alias.symlink_to(parent, target_is_directory=True)
        target = alias / "slot" / target.name
    elif unsafe == "symlink":
        target.symlink_to(original)
    elif unsafe == "hardlink":
        original.chmod(0o600)
        os.link(original, target)
    elif unsafe == "0644":
        target.write_bytes(b"existing metadata")
        target.chmod(0o644)
    else:
        target.mkdir()

    before = _tree(tmp_path)
    with pytest.raises(OSError):
        project_cli.Project._write_tree_meta(target, {"test": "record"})
    assert _tree(tmp_path) == before
    if unsafe == "symlink":
        assert target.is_symlink()
    if unsafe == "hardlink":
        assert target.samefile(original)


def test_tree_meta_replaces_existing_private_file(tmp_path):
    slot = tmp_path / "slot"
    slot.mkdir(mode=0o700)
    target = slot / "meta.json"
    target.write_bytes(b"existing metadata")
    target.chmod(0o600)
    record = {"test": "record"}

    project_cli.Project._write_tree_meta(target, record)

    assert _tree(slot) == {Path("meta.json"): (0o600, canonical_json_bytes(record))}


@pytest.mark.parametrize("operation", ["write", "fsync", None], ids=["write", "fsync", "close-only"])
def test_tree_meta_close_preserves_primary_error(tmp_path, monkeypatch, operation):
    slot = tmp_path / "slot"
    slot.mkdir(mode=0o700)
    close = os.close
    close_error = OSError("synthetic temporary close failure")
    operation_error = OSError(f"synthetic metadata {operation} failure")

    def fail_operation(*args):
        raise operation_error

    def fail_temporary_close(fd):
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
        close(fd)
        if regular:
            raise close_error

    with monkeypatch.context() as patch:
        patch.setattr(os, "close", fail_temporary_close)
        if operation is not None:
            patch.setattr(os, operation, fail_operation)
        with pytest.raises(OSError) as caught:
            project_cli.Project._write_tree_meta(slot / "meta.json", {"test": "record"})

    assert caught.value is (operation_error if operation is not None else close_error)
    assert list(slot.iterdir()) == []


def test_meta_write_failure_keeps_begin_and_skips_index(tmp_path, monkeypatch, capsys):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)

    def fail(*_args):
        raise OSError("synthetic meta failure")

    with _server(kernel, workspace / "state"):
        with monkeypatch.context() as patch:
            patch.setattr(project_cli.Project, "_write_tree_meta", staticmethod(fail))
            assert main(["project", "--config", str(config), "begin", "--label", "x"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert set(result) == {"edit", "branch", "head", "generation", "previous_edit"}
    assert not (Path(result["edit"]).parent / "meta.json").exists()
    assert not _index(workspace).exists()
    assert (workspace / "project-session.json").exists()


def test_index_write_failure_keeps_begin_and_meta(tmp_path, monkeypatch, capsys):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)

    def fail(*_args):
        raise OSError("synthetic index failure")

    with _server(kernel, workspace / "state"):
        with monkeypatch.context() as patch:
            patch.setattr(project_state.ProjectState, "append_tree", fail)
            assert main(["project", "--config", str(config), "begin", "--label", "x"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (Path(result["edit"]).parent / "meta.json").exists()
    assert not _index(workspace).exists()


def test_index_write_failure_keeps_opencode_launch_and_meta(tmp_path, monkeypatch, capsys):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    append_attempts = []
    launches = []

    def fail_append(_state, record):
        append_attempts.append(record["role"])
        raise OSError("synthetic index failure")

    def record_launch(tree, arguments):
        launches.append((tree, arguments))

    with _server(kernel, workspace / "state"):
        first = _project(config, "begin")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        saved = _project(config, "save", "--reason", "first")
        before = index.read_bytes()
        monkeypatch.setattr(project_state.ProjectState, "append_tree", fail_append)
        monkeypatch.setattr(version_cli, "run_opencode", record_launch)
        assert main(["project", "--config", str(config), "opencode", "--", "run", "demo"]) == 0

    pin = json.loads(capsys.readouterr().err)
    tree = Path(pin["tree"])
    assert pin["snapshot"] == saved["snapshot"]
    assert append_attempts == ["opencode"]
    assert launches == [(tree, ["run", "demo"])]
    assert json.loads((tree.parent / "meta.json").read_bytes())["role"] == "opencode"
    assert index.read_bytes() == before


@pytest.mark.parametrize("command", [("read-tree",), ("opencode", "--", "run", "demo")])
def test_export_failure_skips_metadata_and_index(tmp_path, command):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        _project(config, "begin")
        before = _index(workspace).read_bytes()
        error = _project(config, command[0], "--label", "x", *command[1:], expected=2)
    assert "no such committed snapshot" in error
    assert list((tmp_path / "export").iterdir()) == []
    assert _index(workspace).read_bytes() == before


@pytest.mark.parametrize("role", ["read-tree", "opencode"])
def test_export_meta_failure_keeps_output(tmp_path, monkeypatch, capsys, role):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)

    def fail(*_args):
        raise ProjectStateCorrupt()

    launches = []

    def record_launch(tree, arguments):
        launches.append((tree, arguments))

    monkeypatch.setattr(version_cli, "run_opencode", record_launch)
    arguments = ["--", "run", "demo"] if role == "opencode" else []
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        saved = _project(config, "save", "--reason", "first")
        with monkeypatch.context() as patch:
            patch.setattr(project_cli.Project, "_write_tree_meta", staticmethod(fail))
            assert main(["project", "--config", str(config), role, *arguments]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["snapshot"] == saved["snapshot"] and Path(result["tree"]).is_dir()
    assert launches == ([(Path(result["tree"]), ["run", "demo"])] if arguments else [])
    assert not (Path(result["tree"]).parent / "meta.json").exists()
    assert [record["role"] for record in _index_records(workspace)] == ["begin"]


def test_trees_reports_corrupt_index_with_exit_2(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        _project(config, "begin")
    index = _index(workspace)
    index.write_bytes(index.read_bytes() + b"{}\n")
    error = _project(config, "trees", expected=2)
    assert "corrupt or unsafe" in error
