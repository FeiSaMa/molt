from __future__ import annotations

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

pytestmark = pytest.mark.integration

DEMO = Path(".opencode/agents/demo.md")
DEMO_TEXT = "---\ndescription: Synthetic pinned agent\nmode: subagent\n---\nRead the snapshot.\n"
EDIT_DEMO_TEXT = DEMO_TEXT.replace("Synthetic pinned agent", "Unsaved edit agent")


def _save_and_read_tree(config):
    edit = Path(_project(config, "begin")["edit"])
    (edit / "opencode.json").write_text("{}\n", encoding="utf-8")
    (edit / DEMO).parent.mkdir(parents=True)
    (edit / DEMO).write_text(DEMO_TEXT, encoding="utf-8")
    receipt = _project(config, "save", "--reason", "synthetic OpenCode adapter input")
    pinned = _project(config, "read-tree")
    assert pinned["snapshot"] == receipt["snapshot"]
    (edit / DEMO).write_text(EDIT_DEMO_TEXT, encoding="utf-8")
    return receipt["snapshot"], Path(pinned["tree"]), edit


def _tree_snapshot(root):
    snapshot = {}
    for path in (root, *root.rglob("*")):
        mode = path.lstat().st_mode
        content = None
        if stat.S_ISREG(mode):
            content = path.read_bytes()
        elif stat.S_ISLNK(mode):
            content = os.readlink(path)
        snapshot[path.relative_to(root)] = (mode, content)
    return snapshot


def _tree_snapshot_without_index(root):
    snapshot = _tree_snapshot(root)
    snapshot.pop(Path("project-state/trees.jsonl"), None)
    return snapshot


def _assert_opencode_index_append(index, before, mode_before, pin):
    after = index.read_bytes()
    assert after.startswith(before)
    appended = after[len(before):]
    assert appended.endswith(b"\n")
    assert appended[:-1].strip()
    assert after.count(b"\n") == before.count(b"\n") + 1
    assert stat.S_IMODE(index.stat().st_mode) == mode_before == 0o600
    entry = json.loads(appended)
    assert entry["role"] == "opencode"
    assert entry["snapshot"] == "sha256:" + pin["snapshot"]
    assert entry["branch"] is None


def _debug_agents(config, *, env):
    return subprocess.run(
        [sys.executable, "-B", "-m", "molt", "project", "--config", config,
         "opencode", "--", "debug", "agents"],
        cwd=config.parent, env=env, capture_output=True, text=True, timeout=60, check=False,
    )


def test_opencode_wrapper_uses_pinned_tree_and_temp_home(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    capture = tmp_path / "capture"
    executable = fake_bin / "opencode"
    executable.write_text(
        '#!/bin/sh\n'
        'set -eu\n'
        '{\n'
        '    pwd\n'
        '    printf "%s\\n" "$HOME" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" \\\n'
        '        "$XDG_CACHE_HOME" "$XDG_STATE_HOME" \\\n'
        '        "$OPENCODE_DISABLE_AUTOUPDATE" "$OPENCODE_DISABLE_MODELS_FETCH" "$@"\n'
        '} > "$MOLT_TEST_OPENCODE_CAPTURE"\n'
        'exit 0\n',
        encoding="utf-8",
    )
    executable.chmod(0o700)
    host_home = tmp_path / "host-home"
    env = {
        **os.environ,
        "PATH": os.pathsep.join((str(fake_bin), os.environ.get("PATH", os.defpath))),
        "HOME": str(host_home),
        "XDG_CONFIG_HOME": str(host_home / "config"),
        "XDG_DATA_HOME": str(host_home / "data"),
        "XDG_CACHE_HOME": str(host_home / "cache"),
        "XDG_STATE_HOME": str(host_home / "state"),
        "MOLT_TEST_OPENCODE_CAPTURE": str(capture),
        "OPENCODE_DISABLE_AUTOUPDATE": "false",
        "OPENCODE_DISABLE_MODELS_FETCH": "false",
    }

    with _server(kernel, workspace / "state"):
        snapshot, reference, edit = _save_and_read_tree(config)
        edit_before = _tree_snapshot(edit)
        workspace_before = _tree_snapshot_without_index(workspace)
        tree_before = _tree_snapshot(reference)
        index = workspace / "project-state/trees.jsonl"
        index_before = index.read_bytes()
        index_mode_before = stat.S_IMODE(index.stat().st_mode)
        result = _debug_agents(config, env=env)

        assert result.returncode == 0, result.stderr
        assert result.stdout == ""
        pin = json.loads(result.stderr)
        assert pin.keys() == {"snapshot", "tree"}
        assert pin["snapshot"] == snapshot
        tree = Path(pin["tree"])
        assert tree != reference
        assert tree.is_dir()
        assert tree.is_relative_to(tmp_path / "export")
        assert not tree.stat().st_mode & 0o222
        demo_text = (tree / DEMO).read_text(encoding="utf-8")
        assert demo_text == DEMO_TEXT
        assert demo_text != EDIT_DEMO_TEXT

        (
            cwd, home, config_home, data_home, cache_home, state_home,
            disable_autoupdate, disable_models_fetch, *args,
        ) = capture.read_text(encoding="utf-8").splitlines()
        assert Path(cwd) == tree
        assert Path(config_home) == Path(home) / "config"
        assert Path(data_home) == Path(home) / "data"
        assert Path(cache_home) == Path(home) / "cache"
        assert Path(state_home) == Path(home) / "state"
        for directory in map(Path, (home, config_home, data_home, cache_home, state_home)):
            assert tree.parent in directory.parents
            assert not directory.is_relative_to(workspace)
            assert not directory.is_relative_to(tree)
        assert disable_autoupdate == "true"
        assert disable_models_fetch == "true"
        assert args == ["--standalone", "debug", "agents"]
        assert not any(Path(home).iterdir())

        assert _tree_snapshot(edit) == edit_before
        assert _tree_snapshot_without_index(workspace) == workspace_before
        _assert_opencode_index_append(index, index_before, index_mode_before, pin)
        assert _tree_snapshot(reference) == tree_before
        # The wrapper publishes a fresh tree for the same saved snapshot.
        assert _tree_snapshot(tree) == tree_before


def test_opencode_debug_agents_reads_pinned_tree(tmp_path):
    executable = shutil.which("opencode")
    if executable is None:
        pytest.skip("OpenCode is not installed")

    env = {"PATH": os.environ.get("PATH", os.defpath)}
    version_home = tmp_path / "version-home"
    version_home.mkdir()
    version_env = {
        **env,
        "HOME": str(version_home),
        "XDG_CONFIG_HOME": str(version_home / "config"),
        "XDG_DATA_HOME": str(version_home / "data"),
        "XDG_CACHE_HOME": str(version_home / "cache"),
        "XDG_STATE_HOME": str(version_home / "state"),
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
    }
    try:
        version = subprocess.run(
            [Path(executable).absolute(), "--version"], cwd=version_home, env=version_env,
            capture_output=True, text=True, timeout=15, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"OpenCode --version failed: {exc}")

    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        snapshot, reference, edit = _save_and_read_tree(config)
        edit_before = _tree_snapshot(edit)
        workspace_before = _tree_snapshot_without_index(workspace)
        tree_before = _tree_snapshot(reference)
        index = workspace / "project-state/trees.jsonl"
        index_before = index.read_bytes()
        index_mode_before = stat.S_IMODE(index.stat().st_mode)
        # debug agents inspects the synthetic configuration without invoking a model.
        result = _debug_agents(config, env=env)

        assert result.returncode == 0, f"OpenCode {version.stdout.strip()}: {result.stderr}"
        agents = json.loads(result.stdout)
        assert isinstance(agents, list)
        assert any(
            agent.get("id") == "demo" and agent.get("description") == "Synthetic pinned agent"
            for agent in agents
        ), agents
        assert "Unsaved edit agent" not in result.stdout
        pin = json.loads(result.stderr.splitlines()[0])
        assert pin["snapshot"] == snapshot
        tree = Path(pin["tree"])
        assert tree != reference
        assert (tree / DEMO).read_text(encoding="utf-8") == DEMO_TEXT
        assert _tree_snapshot(tree) == tree_before
        assert _tree_snapshot(edit) == edit_before
        assert _tree_snapshot_without_index(workspace) == workspace_before
        _assert_opencode_index_append(index, index_before, index_mode_before, pin)
        assert _tree_snapshot(reference) == tree_before
