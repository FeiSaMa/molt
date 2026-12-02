from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup
from test_version_cli import _cli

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


def _run_project(config: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "molt", "project", "--config", str(config), *map(str, args)],
        capture_output=True, text=True, timeout=15,
    )


def _warning_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("warning:")]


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


def test_opencode_writes_metadata_and_keeps_output_shape(tmp_path, monkeypatch, capfd):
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

    captured = capfd.readouterr()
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


def test_tree_index_contention_reports_warning_and_keeps_tree(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin", "--label", "indexed")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        saved = _project(config, "save", "--reason", "first")
        index_before = index.read_bytes()
        with index.open("rb") as reader:
            fcntl.flock(reader.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            begin = _run_project(config, "begin", "--label", "degraded")
            read = _run_project(config, "read-tree", "--label", "degraded")
        assert begin.returncode == read.returncode == 0
        begin_result = json.loads(begin.stdout)
        read_result = json.loads(read.stdout)
        assert set(begin_result) == {"edit", "branch", "head", "generation", "previous_edit"}
        assert set(read_result) == {"contract", "snapshot", "tree"}
        assert read_result["snapshot"] == saved["snapshot"]
        for process in (begin, read):
            warnings = _warning_lines(process.stderr)
            assert len(warnings) == 1
            assert "was not appended" in warnings[0]
            assert "will not be listed" in warnings[0]
            assert "best-effort" in warnings[0]
        begin_tree = Path(begin_result["edit"])
        read_tree = Path(read_result["tree"])
        assert (begin_tree / "opencode.json").read_bytes() == b"version one"
        assert (read_tree / "opencode.json").read_bytes() == b"version one"
        assert json.loads((workspace / "project-session.json").read_bytes())["edit"] == str(begin_tree)
        assert index.read_bytes() == index_before

    assert [record["label"] for record in _project(config, "trees")] == ["indexed"]


@pytest.mark.parametrize("limit", ["MAX_TREE_RECORDS", "MAX_STATE_BYTES"])
def test_tree_index_capacity_skip_reports_warning(tmp_path, monkeypatch, capfd, limit):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin", "--label", "indexed")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "first")
        index_before = index.read_bytes()
        state = workspace / "project-state"
        maximum = 1 if limit == "MAX_TREE_RECORDS" else sum(
            path.stat().st_size for path in state.rglob("*") if path.is_file()
        )
        with monkeypatch.context() as patch:
            patch.setattr(project_state, limit, maximum)
            assert main(["project", "--config", str(config), "begin", "--label", "degraded"]) == 0
        captured = capfd.readouterr()
        result = json.loads(captured.out)
        assert (Path(result["edit"]) / "opencode.json").read_bytes() == b"version one"
        warnings = _warning_lines(captured.err)
        assert len(warnings) == 1
        assert "was not appended" in warnings[0] and "may be locked or at capacity" in warnings[0]
        assert "will not be listed" in warnings[0]
        assert json.loads((workspace / "project-session.json").read_bytes())["edit"] == result["edit"]
        assert index.read_bytes() == index_before

    assert [record["label"] for record in _project(config, "trees")] == ["indexed"]


@pytest.mark.parametrize("role", ["begin", "read-tree", "opencode"])
@pytest.mark.parametrize("error", [OSError, ProjectStateCorrupt], ids=["oserror", "corrupt"])
def test_tree_metadata_failure_reports_unattempted_append(tmp_path, monkeypatch, capfd, role, error):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    attempts = []
    launches = []
    original_append = project_state.ProjectState.append_tree

    def record_append(state, record):
        attempts.append(record["role"])
        return original_append(state, record)

    def fail(*_args):
        if error is ProjectStateCorrupt:
            raise ProjectStateCorrupt()
        raise OSError("synthetic metadata failure")

    def record_launch(tree, arguments):
        launches.append((tree, arguments))

    monkeypatch.setattr(version_cli, "run_opencode", record_launch)
    arguments = ["--", "run", "demo"] if role == "opencode" else []
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin", "--label", "indexed")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "first")
        index_before = index.read_bytes()
        with monkeypatch.context() as patch:
            patch.setattr(project_cli.Project, "_write_tree_meta", staticmethod(fail))
            patch.setattr(project_state.ProjectState, "append_tree", record_append)
            assert main([
                "project", "--config", str(config), role, "--label", "degraded", *arguments,
            ]) == 0
        captured = capfd.readouterr()
        result = json.loads(captured.out)

    assert attempts == []
    warnings = _warning_lines(captured.err)
    assert len(warnings) == 1
    assert "metadata could not be written" in warnings[0]
    assert "append was not attempted" in warnings[0]
    assert "will not be listed" in warnings[0] and "best-effort" in warnings[0]
    tree = Path(result["edit"] if role == "begin" else result["tree"])
    assert (tree / "opencode.json").read_bytes() == b"version one"
    assert not (tree.parent / "meta.json").exists()
    assert index.read_bytes() == index_before
    if role == "opencode":
        assert launches == [(tree, ["run", "demo"])]
    else:
        assert launches == []
    assert [record["label"] for record in _project(config, "trees")] == ["indexed"]


@pytest.mark.parametrize("error", [OSError, ProjectStateCorrupt], ids=["oserror", "corrupt"])
def test_tree_index_append_error_reports_unconfirmed(tmp_path, monkeypatch, capfd, error):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)

    def fail(*_args):
        if error is ProjectStateCorrupt:
            raise ProjectStateCorrupt()
        raise OSError("synthetic index failure")

    with _server(kernel, workspace / "state"):
        first = _project(config, "begin", "--label", "indexed")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "first")
        index_before = index.read_bytes()
        with monkeypatch.context() as patch:
            patch.setattr(project_state.ProjectState, "append_tree", fail)
            assert main(["project", "--config", str(config), "begin", "--label", "degraded"]) == 0
        captured = capfd.readouterr()
        result = json.loads(captured.out)

    warnings = _warning_lines(captured.err)
    assert len(warnings) == 1
    assert "could not be confirmed" in warnings[0]
    assert "may or may not be listed" in warnings[0]
    assert "will not be listed" not in warnings[0]
    assert (Path(result["edit"]) / "opencode.json").read_bytes() == b"version one"
    assert index.read_bytes() == index_before
    assert [record["label"] for record in _project(config, "trees")] == ["indexed"]


def test_tree_index_append_persisted_then_error_does_not_claim_absent(tmp_path, monkeypatch, capfd):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    original_append = project_state.ProjectState.append_tree

    def append_then_fail(state, record):
        assert original_append(state, record) == record
        raise OSError("synthetic post-append failure")

    with _server(kernel, workspace / "state"):
        first = _project(config, "begin", "--label", "indexed")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "first")
        with monkeypatch.context() as patch:
            patch.setattr(project_state.ProjectState, "append_tree", append_then_fail)
            assert main(["project", "--config", str(config), "begin", "--label", "degraded"]) == 0
        captured = capfd.readouterr()
        result = json.loads(captured.out)

    warnings = _warning_lines(captured.err)
    assert len(warnings) == 1
    assert "could not be confirmed" in warnings[0]
    assert "may or may not be listed" in warnings[0]
    assert (Path(result["edit"]) / "opencode.json").read_bytes() == b"version one"
    assert json.loads(index.read_bytes().splitlines()[-1])["label"] == "degraded"
    assert [record["label"] for record in _project(config, "trees")] == ["indexed", "degraded"]


@pytest.mark.parametrize("error", [OSError("synthetic stderr write failure"),
                                   ValueError("synthetic stderr write failure")],
                         ids=["oserror", "valueerror"])
def test_tree_warning_stream_failure_keeps_result(tmp_path, monkeypatch, capfd, error):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    writes = 0
    real_write = os.write

    def fail(*_args):
        raise OSError("synthetic metadata failure")

    def fail_write(fd, data):
        nonlocal writes
        if fd != 2:
            return real_write(fd, data)
        writes += 1
        raise error

    with _server(kernel, workspace / "state"):
        _project(config, "begin", "--label", "indexed")
        index_before = index.read_bytes()
        with monkeypatch.context() as patch:
            patch.setattr(project_cli.Project, "_write_tree_meta", staticmethod(fail))
            patch.setattr(project_cli.os, "write", fail_write)
            assert main(["project", "--config", str(config), "begin", "--label", "degraded"]) == 0
        captured = capfd.readouterr()
        result = json.loads(captured.out)

    assert writes == 1
    assert set(result) == {"edit", "branch", "head", "generation", "previous_edit"}
    assert index.read_bytes() == index_before
    assert [record["label"] for record in _project(config, "trees")] == ["indexed"]


def test_tree_warning_write_failure_to_full_device_keeps_begin(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    with _server(kernel, workspace / "state"):
        _project(config, "begin", "--label", "indexed")
        with index.open("rb") as reader:
            fcntl.flock(reader.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            with open("/dev/full", "wb") as full:
                process = subprocess.run(
                    [
                        sys.executable, "-m", "molt", "project", "--config", str(config),
                        "begin", "--label", "degraded",
                    ],
                    stdout=subprocess.PIPE, text=True, timeout=15, stderr=full,
                )
        assert process.returncode == 0, process.stderr
        result = json.loads(process.stdout)
        tree = Path(result["edit"])
        assert tree.is_dir()
        (tree / "usable.txt").write_text("ok", encoding="utf-8")
        assert (tree / "usable.txt").read_text(encoding="utf-8") == "ok"
        assert [record["label"] for record in _project(config, "trees")] == ["indexed"]
        assert (tree.parent / "meta.json").exists()


def test_tree_warning_write_failure_to_full_device_keeps_read_tree(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    with _server(kernel, workspace / "state"):
        started = _project(config, "begin")
        (Path(started["edit"]) / "opencode.json").write_bytes(b"one")
        saved = _project(config, "save", "--reason", "baseline")
        with index.open("rb") as reader:
            fcntl.flock(reader.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            with open("/dev/full", "wb") as full:
                process = subprocess.run(
                    [
                        sys.executable, "-m", "molt", "project", "--config", str(config),
                        "read-tree",
                    ],
                    stdout=subprocess.PIPE, text=True, timeout=15, stderr=full,
                )
        assert process.returncode == 0, process.stderr
        result = json.loads(process.stdout)
        assert result["snapshot"] == saved["snapshot"]
        tree = Path(result["tree"])
        assert (tree / "opencode.json").read_bytes() == b"one"
        assert (tree.parent / "meta.json").exists()


def test_tree_warnings_are_emitted_once_and_skip_missing_stderr(tmp_path, monkeypatch):
    project = object.__new__(project_cli.Project)
    project.tree_warnings = ["warning: synthetic once"]
    writes = []

    real_write = os.write

    def record(fd, data):
        if fd != 2:
            return real_write(fd, data)
        writes.append(bytes(data))
        return len(data)

    with monkeypatch.context() as patch:
        patch.setattr(project_cli.os, "write", record)
        project.emit_tree_warnings()
        project.emit_tree_warnings()
    assert writes == [b"warning: synthetic once\n"]
    assert project.tree_warnings == []

    project.tree_warnings = ["warning: dropped"]
    with monkeypatch.context() as patch:
        patch.setattr(project_cli.sys, "stderr", None)
        patch.setattr(project_cli.os, "write", record)
        project.emit_tree_warnings()
    assert project.tree_warnings == []


def test_opencode_index_degradation_keeps_pin_first_then_warning(tmp_path, monkeypatch, capfd):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    emitted: list[str] = []
    warning_writes: list[bytes] = []
    launches = []

    def record_launch(tree, arguments):
        launches.append((tree, arguments, "".join(emitted)))

    real_write = os.write

    def record_warning(fd, data):
        if fd != 2:
            return real_write(fd, data)
        warning_writes.append(bytes(data))
        emitted.append(bytes(data).decode("utf-8"))
        return len(data)

    monkeypatch.setattr(version_cli, "run_opencode", record_launch)
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        saved = _project(config, "save", "--reason", "first")
        index_before = index.read_bytes()
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stderr", _RecordingStream(emitted))
            patch.setattr(project_cli.os, "write", record_warning)
            with index.open("rb") as reader:
                fcntl.flock(reader.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
                assert main([
                    "project", "--config", str(config), "opencode",
                    "--label", "job", "--", "run", "demo",
                ]) == 0

    captured = capfd.readouterr()
    result = json.loads(captured.out)
    tree = Path(result["tree"])
    assert result == {"snapshot": saved["snapshot"], "tree": str(tree)}
    assert len(launches) == 1
    launched_tree, arguments, at_launch = launches[0]
    assert launched_tree == tree and arguments == ["run", "demo"]
    lines = at_launch.splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0]) == result
    assert lines[1].startswith("warning:") and "was not appended" in lines[1]
    assert "".join(emitted) == at_launch
    assert len(warning_writes) == 1
    assert warning_writes[0].startswith(b"warning:")
    assert b"was not appended" in warning_writes[0]
    assert (tree / "opencode.json").read_bytes() == b"version one"
    assert json.loads((tree.parent / "meta.json").read_bytes())["role"] == "opencode"
    assert index.read_bytes() == index_before
    assert _project(config, "trees", "--role", "opencode") == []


def test_opencode_warning_write_failure_still_launches_tree(tmp_path, monkeypatch, capfd):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    index = _index(workspace)
    launches = []

    def record_launch(tree, arguments):
        launches.append((tree, arguments))

    real_write = os.write

    def fail_warning(fd, data):
        if fd != 2:
            return real_write(fd, data)
        raise OSError("synthetic warning write failure")

    monkeypatch.setattr(version_cli, "run_opencode", record_launch)
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin", "--label", "indexed")
        (Path(first["edit"]) / "opencode.json").write_bytes(b"version one")
        saved = _project(config, "save", "--reason", "first")
        with index.open("rb") as reader:
            fcntl.flock(reader.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            with monkeypatch.context() as patch:
                patch.setattr(project_cli.os, "write", fail_warning)
                assert main([
                    "project", "--config", str(config), "opencode",
                    "--label", "job", "--", "run", "demo",
                ]) == 0
    captured = capfd.readouterr()
    pin = json.loads(captured.err.splitlines()[0])
    assert pin["snapshot"] == saved["snapshot"]
    tree = Path(pin["tree"])
    assert launches == [(tree, ["run", "demo"])]
    assert (tree / "opencode.json").read_bytes() == b"version one"
    assert (tree.parent / "meta.json").exists()
    assert [record["label"] for record in _project(config, "trees")] == ["indexed"]


class _RecordingStream:
    def __init__(self, sink: list[str] | None = None):
        self.chunks = [] if sink is None else sink

    def write(self, text: str) -> int:
        self.chunks.append(text)
        return len(text)

    def flush(self) -> None:
        pass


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


def test_index_write_failure_keeps_opencode_launch_and_meta(tmp_path, monkeypatch, capfd):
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

    captured = capfd.readouterr()
    lines = captured.err.splitlines()
    assert len(lines) == 2
    pin = json.loads(lines[0])
    assert lines[1].startswith("warning:") and "could not be confirmed" in lines[1]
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


_TREE_TIME = "2026-12-01T00:00:00+00:00"


def _record_for(tree: Path, *, role: str = "begin", **overrides) -> dict:
    record = {
        "format": "molt.tree-index/1", "role": role,
        "snapshot": None if role == "begin" else "sha256:" + "a" * 64,
        "generation": 0, "branch": "main" if role == "begin" else None,
        "label": None, "task_sha256": None, "session": None,
        "created_at": _TREE_TIME, "writer": "synthetic",
        "pinned": False, "retention_until": None,
        "tree": str(tree), "meta": str(tree.parent / "meta.json"),
    }
    record.update(overrides)
    return record


def _make_slot(root: Path, name: str = "molt-tree-alpha", *, project: bool = True, meta: bool = True) -> Path:
    slot = root / name
    slot.mkdir(mode=0o700)
    if project:
        (slot / "project").mkdir(mode=0o700)
    if meta:
        path = slot / "meta.json"
        path.write_bytes(b"{}")
        path.chmod(0o600)
    return slot


def _write_index(workspace: Path, records: list[dict]) -> None:
    state = workspace / "project-state"
    state.mkdir(mode=0o700, exist_ok=True)
    state.chmod(0o700)
    path = state / "trees.jsonl"
    path.write_bytes(b"".join(canonical_json_bytes(record) + b"\n" for record in records))
    path.chmod(0o600)


def _trees_process(config: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "molt", "project", "--config", str(config), "trees", *args],
        capture_output=True, text=True, timeout=15,
    )


def _assert_corrupt_trees(config: Path, *args: str) -> None:
    process = _trees_process(config, *args)
    assert process.returncode == 2, process.stderr
    assert process.stdout == ""
    assert "corrupt or unsafe" in process.stderr


def test_trees_three_roles_keep_file_order_and_apply_filters(tmp_path, monkeypatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    launches = []
    monkeypatch.setattr(version_cli, "run_opencode", lambda tree, arguments: launches.append(tree))
    with _server(kernel, workspace / "state"):
        begin = _project(config, "begin", "--label", "first")
        (Path(begin["edit"]) / "opencode.json").write_bytes(b"version one")
        _project(config, "save", "--reason", "first")
        _project(config, "read-tree", "--label", "reader")
        assert main([
            "project", "--config", str(config), "opencode", "--label", "job", "--", "run", "demo",
        ]) == 0

    records = _project(config, "trees")
    assert [(record["role"], record["label"]) for record in records] == [
        ("begin", "first"), ("read-tree", "reader"), ("opencode", "job"),
    ]
    assert all(record["missing"] is False for record in records)
    assert [record["role"] for record in _project(config, "trees", "--role", "read-tree")] == ["read-tree"]
    assert [record["role"] for record in _project(config, "trees", "--label", "job")] == ["opencode"]
    assert Path(records[0]["tree"]).is_relative_to(tmp_path / "edit")
    assert Path(records[1]["tree"]).is_relative_to(tmp_path / "export")
    assert Path(records[2]["tree"]).is_relative_to(tmp_path / "export")


def test_trees_rejects_cross_slot_and_wrong_role_root(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    edit_slot = _make_slot(tmp_path / "edit", "molt-tree-edit")
    export_slot = _make_slot(tmp_path / "export", "molt-tree-export")
    begin = _record_for(edit_slot / "project", label="begin")
    read = _record_for(export_slot / "project", role="read-tree", label="read")
    _write_index(workspace, [begin, read])
    assert [record["missing"] for record in _project(config, "trees")] == [False, False]

    _write_index(workspace, [begin, {**read, "meta": str(edit_slot / "meta.json")}])
    _assert_corrupt_trees(config, "--label", "read")

    _write_index(workspace, [
        begin,
        {**read, "tree": str(edit_slot / "project"), "meta": str(edit_slot / "meta.json")},
    ])
    _assert_corrupt_trees(config, "--role", "read-tree")

    _write_index(workspace, [
        {**begin, "tree": str(export_slot / "project"), "meta": str(export_slot / "meta.json")},
        read,
    ])
    _assert_corrupt_trees(config, "--role", "begin")


def test_trees_requires_exact_canonical_slot_paths(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    root = tmp_path / "edit"
    slot = _make_slot(root, "molt-tree-alpha")
    record = _record_for(slot / "project")
    _write_index(workspace, [record])
    assert _project(config, "trees")[0]["missing"] is False

    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    prefixed = tmp_path / "edit-extra"
    prefixed.mkdir(mode=0o700)
    _make_slot(prefixed, "molt-tree-alpha")

    for tree, meta in [
        (slot / "nested" / "project", slot / "nested" / "meta.json"),
        (slot / "tree", slot / "meta.json"),
        (root / "project", root / "meta.json"),
        (root / "molt-tree-" / "project", root / "molt-tree-" / "meta.json"),
        (root / ".." / "edit" / "molt-tree-alpha" / "project", slot / "meta.json"),
        (alias / "molt-tree-alpha" / "project", alias / "molt-tree-alpha" / "meta.json"),
        (prefixed / "molt-tree-alpha" / "project", prefixed / "molt-tree-alpha" / "meta.json"),
    ]:
        _write_index(workspace, [{**record, "tree": str(tree), "meta": str(meta)}])
        _assert_corrupt_trees(config)

    _write_index(workspace, [record])


def test_trees_accepts_a_configured_root_alias(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    _write_index(workspace, [_record_for(slot / "project")])
    (tmp_path / "edit-alias").symlink_to(tmp_path / "edit", target_is_directory=True)
    aliased = tmp_path / "project-alias.json"
    aliased.write_text(json.dumps({**json.loads(config.read_text()), "edits": "edit-alias"}))
    assert _project(aliased, "trees")[0]["missing"] is False


def test_trees_validates_records_hidden_by_filters(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-good")
    good = _record_for(slot / "project", label="good")
    hidden = _record_for(slot / "project", role="opencode", label="hidden")
    _write_index(workspace, [good])
    assert [record["label"] for record in _project(config, "trees", "--role", "begin")] == ["good"]
    _write_index(workspace, [good, hidden])
    for args in ((), ("--role", "begin"), ("--label", "good")):
        _assert_corrupt_trees(config, *args)


def test_trees_old_root_rows_fail_across_new_root_states(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        _project(config, "begin", "--label", "old")
    second = tmp_path / "project2.json"
    second.write_text(json.dumps({
        **json.loads(config.read_text()), "edits": "edit2", "exports": "export2",
    }))

    _assert_corrupt_trees(second)
    for name in ("edit2", "export2"):
        (tmp_path / name).mkdir(mode=0o700)
    _assert_corrupt_trees(second)

    (workspace / "project-session.json").unlink()
    with _server(kernel, workspace / "state"):
        _project(second, "begin", "--label", "new")
    assert [record["label"] for record in _index_records(workspace)] == ["old", "new"]
    _assert_corrupt_trees(second)
    _assert_corrupt_trees(config)


def test_trees_reports_missing_root_slot_and_project_but_not_missing_meta(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    _write_index(workspace, [_record_for(slot / "project")])
    assert _project(config, "trees")[0]["missing"] is False

    (slot / "project").rename(slot / "project-moved")
    assert _project(config, "trees")[0]["missing"] is True
    (slot / "project-moved").rename(slot / "project")

    slot.rename(tmp_path / "slot-moved")
    assert _project(config, "trees")[0]["missing"] is True
    (tmp_path / "slot-moved").rename(slot)

    (slot / "meta.json").unlink()
    _assert_corrupt_trees(config)
    _make_slot_meta(slot)

    (tmp_path / "edit").rename(tmp_path / "edit-moved")
    assert _project(config, "trees")[0]["missing"] is True
    (tmp_path / "edit-moved").rename(tmp_path / "edit")
    assert _project(config, "trees")[0]["missing"] is False


def _make_slot_meta(slot: Path) -> None:
    path = slot / "meta.json"
    path.write_bytes(b"{}")
    path.chmod(0o600)


@pytest.mark.parametrize("unsafe", [
    "root-mode", "root-file", "slot-mode", "slot-symlink", "slot-unreadable",
    "meta-missing", "meta-symlink", "meta-hardlink", "meta-mode", "meta-directory",
    "project-symlink", "project-file",
])
def test_trees_rejects_unsafe_objects(tmp_path, unsafe):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    project = slot / "project"
    meta = slot / "meta.json"
    root = tmp_path / "edit"
    _write_index(workspace, [_record_for(project)])

    if unsafe == "root-mode":
        root.chmod(0o750)
    elif unsafe == "root-file":
        root.rename(tmp_path / "edit-moved")
        root.write_bytes(b"not a directory")
    elif unsafe == "slot-mode":
        slot.chmod(0o750)
    elif unsafe == "slot-symlink":
        decoy = tmp_path / "decoy"
        slot.rename(decoy)
        slot.symlink_to(decoy, target_is_directory=True)
    elif unsafe == "slot-unreadable":
        slot.chmod(0o000)
    elif unsafe == "meta-missing":
        meta.unlink()
    elif unsafe == "meta-symlink":
        (slot / "meta-real.json").write_bytes(b"{}")
        (slot / "meta-real.json").chmod(0o600)
        meta.unlink()
        meta.symlink_to(slot / "meta-real.json")
    elif unsafe == "meta-hardlink":
        os.link(meta, slot / "meta-copy.json")
    elif unsafe == "meta-mode":
        meta.chmod(0o644)
    elif unsafe == "meta-directory":
        meta.unlink()
        meta.mkdir(mode=0o700)
    elif unsafe == "project-symlink":
        project.rename(tmp_path / "project-real")
        project.symlink_to(tmp_path / "project-real", target_is_directory=True)
    else:
        project.rename(tmp_path / "project-moved")
        project.write_bytes(b"not a directory")

    _assert_corrupt_trees(config)


def test_tree_index_check_requires_owned_objects(tmp_path, monkeypatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    _write_index(workspace, [_record_for(slot / "project")])
    records = _index_records(workspace)
    uid = os.getuid()
    monkeypatch.setattr(project_state.os, "getuid", lambda: uid + 1)
    roots = {
        "edits": (tmp_path / "edit", tmp_path / "edit"),
        "exports": (tmp_path / "export", tmp_path / "export"),
    }
    with pytest.raises(ProjectStateCorrupt):
        project_state.tree_missing_flags(records, roots=roots)


@pytest.mark.parametrize("drift", ["move", "symlink", "replace"])
def test_project_drift_between_observations_exits_2(tmp_path, monkeypatch, capfd, drift):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    project = slot / "project"
    _write_index(workspace, [_record_for(project)])

    observe = project_state._observe_tree
    calls = 0

    def observe_then_drift(record, root):
        nonlocal calls
        observed = observe(record, root)
        calls += 1
        if calls == 1:
            if drift == "move":
                project.rename(slot / "project-moved")
            elif drift == "symlink":
                (tmp_path / "decoy-project").mkdir(mode=0o700)
                project.rename(tmp_path / "decoy-project" / "project")
                project.symlink_to(tmp_path / "decoy-project" / "project", target_is_directory=True)
            else:
                project.rename(slot / "project-old")
                project.mkdir(mode=0o700)
        return observed

    monkeypatch.setattr(project_state, "_observe_tree", observe_then_drift)
    assert main(["project", "--config", str(config), "trees"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "corrupt or unsafe" in captured.err


@pytest.mark.parametrize("drift", ["move", "symlink"])
def test_project_drift_inside_second_observation_exits_2(tmp_path, monkeypatch, capfd, drift):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    project = slot / "project"
    _write_index(workspace, [_record_for(project)])

    observe_at = project_state._observe_tree_at
    observe_project = project_state._observe_project
    state = {"round": 0, "armed": False}

    def track_round(record, root):
        state["round"] += 1
        state["armed"] = state["round"] == 2
        return observe_at(record, root)

    def drift_then_observe(slot_fd):
        if state["armed"]:
            state["armed"] = False
            if drift == "move":
                slot.rename(tmp_path / "slot-moved")
            else:
                decoy = tmp_path / "slot-decoy"
                slot.rename(decoy)
                slot.symlink_to(decoy, target_is_directory=True)
        return observe_project(slot_fd)

    monkeypatch.setattr(project_state, "_observe_tree_at", track_round)
    monkeypatch.setattr(project_state, "_observe_project", drift_then_observe)
    assert main(["project", "--config", str(config), "trees"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "corrupt or unsafe" in captured.err


def test_missing_slot_rechecks_root_after_absence_probe(tmp_path, monkeypatch, capfd):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    root = tmp_path / "edit"
    project = root / "molt-tree-missing" / "project"
    _write_index(workspace, [_record_for(project)])

    check_absent = project_state._check_name_absent
    calls = 0

    def absent_then_swap(name, parent_fd):
        nonlocal calls
        check_absent(name, parent_fd)
        calls += 1
        if calls == 2:
            root.rename(tmp_path / "edit-moved")
            root.mkdir(mode=0o700)
            slot = root / "molt-tree-missing"
            slot.mkdir(mode=0o700)
            (slot / "project").mkdir(mode=0o700)

    monkeypatch.setattr(project_state, "_check_name_absent", absent_then_swap)
    assert main(["project", "--config", str(config), "trees"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "corrupt or unsafe" in captured.err


def test_root_binding_checks_identity_of_present_final_component(tmp_path):
    canonical = tmp_path / "real"
    canonical.mkdir(mode=0o700)
    other = tmp_path / "other"
    (other / "exports").mkdir(parents=True, mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(other, target_is_directory=True)
    with pytest.raises(ProjectStateCorrupt):
        project_state._check_root_binding(canonical, alias / "exports")


def test_trees_reports_missing_root_from_relative_parent_config(tmp_path):
    kernel = _binary()
    config_dir = tmp_path / "cfg"
    config_dir.mkdir(mode=0o700)
    workspace = config_dir / "v"
    _cli(workspace, "init", "--kernel", kernel, "--synthetic")
    (tmp_path / "edit").mkdir(mode=0o700)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    config = config_dir / "project.json"
    config.write_text(json.dumps({
        "workspace": "v", "edits": "../edit", "exports": "../exports", "files": ["a.txt"],
    }))
    begin = _record_for(slot / "project")
    read = _record_for(
        tmp_path / "exports" / "molt-tree-alpha" / "project", role="read-tree",
    )
    _write_index(workspace, [begin, read])
    process = _trees_process(config)
    assert process.returncode == 0, process.stderr
    assert [record["missing"] for record in json.loads(process.stdout)] == [False, True]


def test_trees_reports_missing_under_valid_ancestor_alias(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    real = tmp_path / "real-root"
    real.mkdir(mode=0o700)
    (tmp_path / "root-alias").symlink_to(real, target_is_directory=True)
    missing_slot = real / "edit" / "molt-tree-alpha"
    _write_index(workspace, [
        _record_for(missing_slot / "project"),
    ])
    aliased = tmp_path / "project-alias.json"
    aliased.write_text(json.dumps({
        **json.loads(config.read_text()),
        "edits": "root-alias/edit", "exports": "export",
    }))
    process = _trees_process(aliased)
    assert process.returncode == 0, process.stderr
    assert [record["missing"] for record in json.loads(process.stdout)] == [True]


def test_trees_dangling_configured_root_alias_is_corrupt_not_missing(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    (tmp_path / "edit-alias").symlink_to(tmp_path / "missing-root", target_is_directory=True)
    aliased = tmp_path / "project-alias.json"
    aliased.write_text(json.dumps({**json.loads(config.read_text()), "edits": "edit-alias"}))
    _write_index(workspace, [_record_for(tmp_path / "missing-root" / "molt-tree-alpha" / "project")])
    _assert_corrupt_trees(aliased)


def test_trees_circular_configured_root_alias_is_not_missing(tmp_path):
    kernel = _binary()
    _, config = _setup(tmp_path, kernel)
    (tmp_path / "loop-a").symlink_to(tmp_path / "loop-b")
    (tmp_path / "loop-b").symlink_to(tmp_path / "loop-a")
    aliased = tmp_path / "project-alias.json"
    aliased.write_text(json.dumps({**json.loads(config.read_text()), "edits": "loop-a"}))
    process = _trees_process(aliased)
    assert process.returncode == 2, process.stderr
    assert process.stdout == ""
    assert "error:" in process.stderr


def test_configured_root_alias_repoint_mid_read_is_corrupt(tmp_path, monkeypatch, capfd):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    _write_index(workspace, [_record_for(slot / "project")])
    alias = tmp_path / "edit-alias"
    alias.symlink_to(tmp_path / "edit", target_is_directory=True)
    aliased = tmp_path / "project-alias.json"
    aliased.write_text(json.dumps({**json.loads(config.read_text()), "edits": "edit-alias"}))
    decoy = tmp_path / "decoy"
    decoy.mkdir(mode=0o700)

    observe = project_state._observe_tree
    calls = 0

    def observe_then_repoint(record, roots):
        nonlocal calls
        observed = observe(record, roots)
        calls += 1
        if calls == 1:
            alias.unlink()
            alias.symlink_to(decoy, target_is_directory=True)
        return observed

    monkeypatch.setattr(project_state, "_observe_tree", observe_then_repoint)
    assert main(["project", "--config", str(aliased), "trees"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "corrupt or unsafe" in captured.err


V1_STATE_SIGNATURE = ("runs", "genomes", "ledger", "results", "decisions", "events")


def _v1_root(path: Path) -> Path:
    path.mkdir(mode=0o700)
    for name in V1_STATE_SIGNATURE:
        (path / name).mkdir(mode=0o700)
    return path


def test_project_publish_rejects_v1_signature_edit_root(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    v1 = _v1_root(tmp_path / "v1-edit")
    config.write_text(json.dumps({**json.loads(config.read_text()), "edits": "v1-edit"}))
    before = _tree(v1)
    with _server(kernel, workspace / "state"):
        process = _run_project(config, "begin")
    assert process.returncode == 1, process.stderr
    assert process.stdout == ""
    assert "v1 state is read-only" in process.stderr
    assert _tree(v1) == before
    assert not (workspace / "project-state").exists()
    assert not (workspace / "project-session.json").exists()


def test_read_tree_rejects_v1_signature_export_root(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    v1 = _v1_root(tmp_path / "v1-export")
    config.write_text(json.dumps({**json.loads(config.read_text()), "exports": "v1-export"}))
    with _server(kernel, workspace / "state"):
        started = _project(config, "begin")
        (Path(started["edit"]) / "opencode.json").write_bytes(b"one")
        _project(config, "save", "--reason", "baseline")
        index = _index(workspace)
        index_before = index.read_bytes()
        before = _tree(v1)
        process = _run_project(config, "read-tree")
    assert process.returncode == 1, process.stderr
    assert process.stdout == ""
    assert "v1 state is read-only" in process.stderr
    assert _tree(v1) == before
    assert index.read_bytes() == index_before


def test_project_drift_after_final_read_exits_2(tmp_path, monkeypatch, capfd):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    slot = _make_slot(tmp_path / "edit", "molt-tree-alpha")
    project = slot / "project"
    _write_index(workspace, [_record_for(project)])

    observe_project = project_state._observe_project
    calls = 0

    def move_after_final_read(slot_fd):
        nonlocal calls
        observed = observe_project(slot_fd)
        calls += 1
        if calls == 4:
            slot.rename(tmp_path / "slot-moved")
        return observed

    monkeypatch.setattr(project_state, "_observe_project", move_after_final_read)
    assert main(["project", "--config", str(config), "trees"]) == 2
    captured = capfd.readouterr()
    assert captured.out == ""
    assert "corrupt or unsafe" in captured.err
