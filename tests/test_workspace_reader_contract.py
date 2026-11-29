from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup
from test_version_cli import _cli

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.integration
def test_read_tree_exports_committed_managed_files(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    settings = json.loads(config.read_text())
    missing = "never-saved.txt"
    settings["files"].append(missing)
    config.write_text(json.dumps(settings))
    exports = (config.parent / settings["exports"]).resolve()
    contents = {name: f"saved: {name}\n".encode() for name in settings["files"] if name != missing}

    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        for name, data in contents.items():
            path = edit / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (edit / "unmanaged.txt").write_text("exclude from snapshot")
        saved = _project(config, "save", "--reason", "reader contract")
        pin = _project(config, "read-tree")

    assert pin["contract"] == "molt.workspace-reader/1"
    assert isinstance(pin["snapshot"], str) and pin["snapshot"] == saved["snapshot"]
    assert "generation" not in pin
    tree = Path(pin["tree"])
    assert tree.is_absolute() and tree.resolve() == tree
    assert tree != exports and tree.is_relative_to(exports)
    assert not tree.is_relative_to(workspace.resolve())
    assert stat.S_IMODE(exports.stat().st_mode) == 0o700
    assert exports.stat().st_uid == os.getuid()

    exported = {}
    for path in (tree, *tree.rglob("*")):
        mode = path.lstat().st_mode
        assert not stat.S_ISLNK(mode), path
        if stat.S_ISDIR(mode):
            assert stat.S_IMODE(mode) == 0o500, path
        else:
            assert stat.S_ISREG(mode) and stat.S_IMODE(mode) == 0o400, path
            exported[path.relative_to(tree).as_posix()] = path.read_bytes()
    assert exported == contents
    assert missing not in exported


@pytest.mark.integration
def test_read_tree_pins_survive_rollback(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    name = "opencode.json"

    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"]) / name
        edit.write_bytes(b"A\n")
        saved_a = _project(config, "save", "--reason", "save A")
        pin_a = _project(config, "read-tree")
        file_a = Path(pin_a["tree"]) / name
        assert pin_a["snapshot"] == saved_a["snapshot"] and file_a.read_bytes() == b"A\n"

        edit.write_bytes(b"B\n")
        saved_b = _project(config, "save", "--reason", "save B")
        pin_b = _project(config, "read-tree")
        file_b = Path(pin_b["tree"]) / name
        assert pin_b["snapshot"] == saved_b["snapshot"] and file_b.read_bytes() == b"B\n"

        _project(config, "rollback", saved_a["snapshot"])
        assert _cli(workspace, "status")["branches"]["main"] == saved_b["snapshot"]
        current = _project(config, "read-tree")
        assert current["snapshot"] == saved_a["snapshot"]
        assert len({pin_a["tree"], pin_b["tree"], current["tree"]}) == 3
        assert (Path(current["tree"]) / name).read_bytes() == b"A\n"
        assert file_a.read_bytes() == b"A\n"
        assert file_b.read_bytes() == b"B\n"


@pytest.mark.integration
def test_read_tree_without_project_session(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    name = "opencode.json"

    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        (edit / name).write_bytes(b"committed\n")
        saved = _project(config, "save", "--reason", "before removing edit session")
        session = workspace / "project-session.json"
        session.unlink()

        before = _cli(workspace, "status")
        pin = _project(config, "read-tree")
        assert pin["snapshot"] == saved["snapshot"]
        assert (Path(pin["tree"]) / name).read_bytes() == b"committed\n"
        assert _cli(workspace, "status") == before
        assert not session.exists()


@pytest.mark.integration
def test_node_reader_consumes_cli_pin(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for cross-language Reader conformance")

    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    contents = {"opencode.json": '{"profile":"reader"}\n', ".opencode/agents/demo.md": "中文\n"}
    wrapper = tmp_path / "molt-wrapper"
    captured = tmp_path / "cli-pin.json"
    # Capture the same CLI call that Node consumes. A second call would export a different tree.
    wrapper.write_text(
        "#!/bin/sh\n"
        f'pin=$(exec {shlex.quote(sys.executable)} -m molt "$@") || exit "$?"\n'
        f"printf '%s\\n' \"$pin\" > {shlex.quote(str(captured))} || exit 1\n"
        "printf '%s\\n' \"$pin\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o700)

    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        for name, value in contents.items():
            path = edit / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
        saved = _project(config, "save", "--reason", "Node reader")
        result = subprocess.run(
            [node, REPO_ROOT / "examples/project-reader.mjs", wrapper, config, *contents],
            capture_output=True, encoding="utf-8", timeout=20,
        )

    assert result.returncode == 0, result.stderr
    cli_pin = json.loads(captured.read_text(encoding="utf-8"))
    assert cli_pin["contract"] == "molt.workspace-reader/1"
    assert cli_pin["snapshot"] == saved["snapshot"]
    assert json.loads(result.stdout) == {
        "snapshot": cli_pin["snapshot"], "tree": cli_pin["tree"], "files": contents,
    }


def test_node_reader_rejects_invalid_pins_and_missing_files(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for cross-language Reader conformance")

    workspace = tmp_path / "workspace"
    exports = tmp_path / "exports"
    outside = tmp_path / "outside"
    workspace.mkdir()
    exports.mkdir()
    outside.mkdir()
    config = tmp_path / "project.json"
    config.write_text(json.dumps({
        "workspace": str(workspace), "exports": str(exports),
        "files": ["nested/file.txt"],
    }), encoding="utf-8")

    tree = exports / "tree"
    (tree / "nested").mkdir(parents=True)
    (tree / "nested" / "file.txt").write_text("pinned\n", encoding="utf-8")
    (tree / "nested-target").mkdir()
    (tree / "nested-target" / "file.txt").write_text("target\n", encoding="utf-8")
    outside_tree = outside / "tree"
    outside_tree.mkdir()

    cases = [
        ("wrong contract", {"contract": "molt.workspace-reader/2", "snapshot": "s1", "tree": str(tree)}, None, ["nested/file.txt"], "nested/file.txt", "invalid pin"),
        ("missing contract", {"snapshot": "s1", "tree": str(tree)}, None, ["nested/file.txt"], "nested/file.txt", "invalid pin"),
        ("tree symlink", {"contract": "molt.workspace-reader/1", "snapshot": "s1", "tree": str(exports / "tree-link")}, "tree-link", ["nested/file.txt"], "nested/file.txt", "non-symlink directory"),
        ("intermediate symlink", {"contract": "molt.workspace-reader/1", "snapshot": "s1", "tree": str(tree)}, "intermediate", ["nested-link/file.txt"], "nested-link/file.txt", "non-directory or symlink"),
        ("outside tree", {"contract": "molt.workspace-reader/1", "snapshot": "s1", "tree": str(outside_tree)}, None, ["nested/file.txt"], "nested/file.txt", "export boundary"),
        ("workspace tree", {"contract": "molt.workspace-reader/1", "snapshot": "s1", "tree": str(workspace)}, None, ["nested/file.txt"], "nested/file.txt", "export boundary"),
        ("missing requested file", {"contract": "molt.workspace-reader/1", "snapshot": "s1", "tree": str(tree)}, None, ["nested/absent.txt"], "nested/absent.txt", "ENOENT"),
        ("target symlink", {"contract": "molt.workspace-reader/1", "snapshot": "s1", "tree": str(tree)}, "target-link", ["nested/target-link"], "nested/target-link", "not a regular file"),
        ("unsafe config path", {"contract": "molt.workspace-reader/1", "snapshot": "s1", "tree": str(tree)}, None, ["../escape"], "../escape", "relative paths"),
        ("requested path not listed", {"contract": "molt.workspace-reader/1", "snapshot": "s1", "tree": str(tree)}, None, ["nested/file.txt"], "other.txt", "file is not listed"),
    ]

    for name, pin, symlink_case, config_files, requested, expected in cases:
        if symlink_case == "tree-link":
            (exports / "tree-link").symlink_to(tree, target_is_directory=True)
            pin["tree"] = str(exports / "tree-link")
        elif symlink_case == "intermediate":
            (tree / "nested-link").symlink_to(tree / "nested-target", target_is_directory=True)
        elif symlink_case == "target-link":
            (tree / "nested" / "target-link").symlink_to(tree / "nested" / "file.txt")

        config.write_text(json.dumps({
            "workspace": str(workspace), "exports": str(exports),
            "files": config_files,
        }), encoding="utf-8")

        fake_molt = tmp_path / f"fake-molt-{name.replace(' ', '-')}.sh"
        fake_molt.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' {shlex.quote(json.dumps(pin))}\n",
            encoding="utf-8",
        )
        fake_molt.chmod(0o700)
        result = subprocess.run(
            [node, REPO_ROOT / "examples/project-reader.mjs", fake_molt, config, requested],
            capture_output=True, encoding="utf-8", timeout=10,
        )
        assert result.returncode != 0, f"{name} unexpectedly succeeded: {result.stdout}"
        assert expected in result.stderr, f"{name} had unexpected diagnostic: {result.stderr}"

        if symlink_case == "intermediate":
            (tree / "nested-link").unlink()
        elif symlink_case == "tree-link":
            (exports / "tree-link").unlink()
        elif symlink_case == "target-link":
            (tree / "nested" / "target-link").unlink()


def test_workspace_reader_contract_is_documented():
    contract = "operations/workspace-reader-contract.md"
    doc = (REPO_ROOT / "docs" / contract).read_text(encoding="utf-8")
    for clause in ("molt.workspace-reader/1", "snapshot", "tree", "符号链接", "非目标", "暂不承诺"):
        assert clause in doc
    assert f"]({contract})" in (REPO_ROOT / "docs/architecture.md").read_text(encoding="utf-8")
