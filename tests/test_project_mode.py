from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup
from test_project_state import _policy_file
from test_version_cli import _cli

pytestmark = pytest.mark.integration


def _mode_path(workspace: Path) -> Path:
    return workspace / "project-state" / "mode.json"


def test_show_defaults_without_state_session_or_kernel(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    broker = (workspace / "broker.json").read_bytes()

    assert _project(config, "mode", "show") == {
        "mode": "auto", "source": "default", "policy_mode": "auto",
    }
    assert not (workspace / "project-state").exists()
    assert not (workspace / "project-session.json").exists()
    assert (workspace / "broker.json").read_bytes() == broker


def test_policy_and_environment_precedence(tmp_path, monkeypatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "mode": "draft"})

    assert _project(config, "mode", "show") == {
        "mode": "draft", "source": "policy", "policy_mode": "draft",
    }
    monkeypatch.setenv("MOLT_PROJECT_MODE", "on")
    assert _project(config, "mode", "show") == {
        "mode": "on", "source": "env", "policy_mode": "draft",
    }
    monkeypatch.setenv("MOLT_PROJECT_MODE", "invalid")
    assert "MOLT_PROJECT_MODE" in _project(config, "mode", "show", expected=2)


def test_set_is_private_local_and_does_not_create_session(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    broker = (workspace / "broker.json").read_bytes()

    record = _project(config, "mode", "set", "draft")
    mode_path = _mode_path(workspace)
    assert record == json.loads(mode_path.read_bytes())
    assert stat.S_IMODE(mode_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(mode_path.parent.stat().st_mode) == 0o700
    assert _project(config, "mode", "show") == {
        "mode": "draft", "source": "mode-file", "policy_mode": "auto",
    }
    assert not (workspace / "project-session.json").exists()
    assert (workspace / "project-session.lock").exists()
    assert sorted(path.name for path in mode_path.parent.iterdir()) == ["mode.json"]
    assert (workspace / "broker.json").read_bytes() == broker


def test_set_preserves_kernel_generation_without_a_session(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        before = _cli(workspace, "status")
        assert not (workspace / "project-session.json").exists()
        record = _project(config, "mode", "set", "draft")
        after = _cli(workspace, "status")

    assert record["mode"] == "draft"
    assert after["generation"] == before["generation"]
    assert not (workspace / "project-session.json").exists()


def test_cli_mode_override_and_actor_requirements(tmp_path, monkeypatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "mode": "draft"})
    _project(config, "mode", "set", "on")
    monkeypatch.setenv("MOLT_PROJECT_MODE", "draft")

    assert _project(config, "mode", "show", "--mode", "off") == {
        "mode": "off", "source": "cli", "policy_mode": "draft",
    }
    mode_path = _mode_path(workspace)
    mode_path.unlink()
    assert "requires --actor human" in _project(config, "mode", "set", "off", expected=2)
    assert not mode_path.exists()
    record = _project(config, "mode", "set", "off", "--actor", "human")
    assert record["actor"] == "human" and record["mode"] == "off"
    assert "requires --actor human" in _project(config, "mode", "clear", expected=2)
    assert mode_path.exists()
    result = _project(config, "mode", "clear", "--actor", "human")
    assert result == {"cleared": True, "mode": "draft", "source": "env", "policy_mode": "draft"}
    assert not mode_path.exists()


@pytest.mark.parametrize("damage", ["symlink", "permissions", "unknown", "invalid-mode"])
def test_mode_commands_reject_corrupt_mode_file(tmp_path, damage):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    state = workspace / "project-state"
    state.mkdir(mode=0o700)
    mode_path = state / "mode.json"
    if damage == "symlink":
        outside = tmp_path / "outside.json"
        outside.write_text("sensitive contents")
        mode_path.symlink_to(outside)
    else:
        record = {"format": "molt.project-mode/1", "mode": "draft",
                  "updated_at": "2026-11-29T00:00:00+00:00", "actor": "agent"}
        if damage == "unknown":
            record["private"] = "sensitive contents"
        if damage == "invalid-mode":
            record["mode"] = "unknown"
        mode_path.write_text(json.dumps(record, sort_keys=True, separators=(",", ":")))
        if damage == "permissions":
            mode_path.chmod(0o644)

    for args in (("show",), ("set", "draft"), ("clear", "--actor", "human")):
        error = _project(config, "mode", *args, expected=2)
        assert "sensitive contents" not in error


def test_mode_commands_do_not_write_through_replaced_state_directory(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    outside = tmp_path / "outside-state"
    outside.mkdir(mode=0o700)
    marker = outside / "marker"
    marker.write_text("preserve")
    (workspace / "project-state").symlink_to(outside, target_is_directory=True)

    for args in (("show",), ("set", "draft"), ("clear", "--actor", "human")):
        _project(config, "mode", *args, expected=2)
    assert sorted(path.name for path in outside.iterdir()) == ["marker"]
    assert marker.read_text() == "preserve"


def test_mode_file_does_not_change_draft_or_promote_flow(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        (edit / "opencode.json").write_bytes(b"candidate")
        _project(config, "mode", "set", "draft")
        draft = _project(config, "draft", "--reason", "candidate")
        assert _project(config, "drafts") == [draft]
        assert _project(config, "why", "--id", draft["id"])["record"] == draft
        promoted = _project(config, "promote", "--id", draft["id"])
        assert promoted["changed"] is True
        assert _project(config, "drafts") == [draft]
    assert (workspace / "project-state" / "audit.jsonl").exists()
    assert _mode_path(workspace).exists()


def test_mode_file_takes_precedence_over_policy(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "mode": "draft"})
    _project(config, "mode", "set", "on")

    assert _project(config, "mode", "show") == {
        "mode": "on", "source": "mode-file", "policy_mode": "draft",
    }


def test_cli_mode_override_still_rejects_corrupt_mode_file_without_replacing_state(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    state = workspace / "project-state"
    state.mkdir(mode=0o700)
    mode_path = state / "mode.json"
    mode_path.write_text(json.dumps({
        "format": "molt.project-mode/1",
        "mode": "draft",
        "updated_at": "2026-11-29T00:00:00+00:00",
        "actor": "agent",
        "unknown": "field",
    }, sort_keys=True, separators=(",", ":")))
    mode_bytes = mode_path.read_bytes()
    state_inode = state.stat().st_ino
    state_entries = sorted(path.name for path in state.iterdir())
    workspace_directories = sorted(path.name for path in workspace.iterdir() if path.is_dir())

    error = _project(config, "mode", "show", "--mode", "auto", expected=2)

    assert error
    assert state.is_dir() and state.stat().st_ino == state_inode
    assert sorted(path.name for path in state.iterdir()) == state_entries
    assert mode_path.read_bytes() == mode_bytes
    assert sorted(path.name for path in workspace.iterdir() if path.is_dir()) == workspace_directories
