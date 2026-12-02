from __future__ import annotations

import hashlib
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup
from test_project_state import _policy_file
from test_version_cli import _cli

from molt import project_state
from molt.cli import main
from molt.core.hash import canonical_json_bytes
from molt.project_advise import _stable_advice

pytestmark = pytest.mark.integration


def _mode_path(workspace: Path) -> Path:
    return workspace / "project-state" / "mode.json"


def _tree(root: Path) -> dict[Path, tuple[int, bytes | None]]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root): (
            stat.S_IMODE(path.lstat().st_mode), path.read_bytes() if path.is_file() else None,
        )
        for path in root.rglob("*")
    }


def _project_process(config: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "molt", "project", "--config", str(config), *args],
        capture_output=True, text=True, timeout=15,
    )


def _refresh_advice_id(advice: dict) -> None:
    stable = _stable_advice(advice, advice["policy"]["sha256"])
    advice["advice_id"] = "sha256:" + hashlib.sha256(canonical_json_bytes(stable)).hexdigest()


def _write_advice(config: Path, edit: Path, *, branch: str = "main", mode: str = "auto") -> Path:
    files = {}
    for path in sorted(edit.rglob("*")):
        if path.is_file():
            name = path.relative_to(edit).as_posix()
            files[name] = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = edit.parent / "advice-manifest.json"
    manifest.write_bytes(canonical_json_bytes({
        "format": "molt.advice-manifest/1", "version": 1, "files": files,
    }))
    diff_stat = edit.parent / "advice-diff-stat.json"
    diff_stat.write_bytes(canonical_json_bytes({
        "files": [{"path": "opencode.json", "added": 1, "deleted": 0}],
    }))
    advice = edit.parent / "advice.json"
    process = _project_process(
        config, "advise", "--task", "save managed changes", "--task-class", "code", "--request", "snapshot",
        "--changed", "opencode.json", "--diff-stat", str(diff_stat), "--manifest", str(manifest),
        "--branch", branch, "--mode", mode,
    )
    assert process.returncode == 0, process.stderr
    advice.write_text(process.stdout)
    return advice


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
        else:
            mode_path.chmod(0o600)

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


def test_off_does_not_block_direct_promote_and_appends_no_override(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_bytes(b"captured candidate")
        draft = _project(config, "draft", "--reason", "captured draft")
        assert _project(config, "mode", "set", "off", "--actor", "human")["mode"] == "off"
        assert _project(config, "mode", "show") == {
            "mode": "off", "source": "mode-file", "policy_mode": "auto",
        }
        session_path = workspace / "project-session.json"
        before_session = session_path.read_bytes()
        before_mode = _mode_path(workspace).read_bytes()
        before = _cli(workspace, "status")
        promoted = _project(config, "promote", "--id", draft["id"])
        after = _cli(workspace, "status")

    assert promoted["kind"] == "promoted" and promoted["changed"] is True
    assert promoted["draft_id"] == draft["id"]
    assert after["generation"] == before["generation"] + 1 == promoted["generation"]
    assert after["active"] == promoted["snapshot"] and after["active"] != before["active"]
    assert _project(config, "mode", "show")["mode"] == "off"
    assert _mode_path(workspace).read_bytes() == before_mode
    assert session_path.read_bytes() == before_session
    on_disk = json.loads(before_session)
    assert on_disk["head"] == session["head"] and on_disk["generation"] == session["generation"]

    assert _project(config, "why", "--last")["record"]["kind"] == "promoted"
    assert _project(config, "why", "--event", promoted["event"])["record"] == promoted
    audit = workspace / "project-state" / "audit.jsonl"
    kinds = [json.loads(line)["kind"] for line in audit.read_bytes().splitlines()]
    assert kinds == ["draft", "promoted"]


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


@pytest.mark.parametrize("source", ["mode-file", "env", "policy"])
def test_save_mode_off_blocks_without_kernel_or_local_writes(tmp_path, monkeypatch, source):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"]) / "opencode.json"
        edit.write_text("candidate")
        before_edit = edit.read_bytes()
        if source == "mode-file":
            _project(config, "mode", "set", "off", "--actor", "human")
        elif source == "env":
            monkeypatch.setenv("MOLT_PROJECT_MODE", "off")
        else:
            _policy_file(config, {"format": "molt.policy/1", "version": 1, "mode": "off"})
        before_session = (workspace / "project-session.json").read_bytes()
        state = workspace / "project-state"
        before_state = _tree(state)
        before_trees = _tree(tmp_path / "edit")
        before_exports = _tree(tmp_path / "export")
        generation = _cli(workspace, "status")["generation"]

    error = _project(config, "save", "--reason", "blocked", expected=2)
    assert "skip --reason" in error and "--mode on" in error
    assert (workspace / "project-session.json").read_bytes() == before_session
    assert edit.read_bytes() == before_edit
    assert _tree(tmp_path / "edit") == before_trees
    assert _tree(state) == before_state
    assert not (workspace / "project-state" / "audit.jsonl").exists()
    assert _tree(tmp_path / "export") == before_exports
    with _server(kernel, workspace / "state"):
        assert _cli(workspace, "status")["generation"] == generation


def test_save_mode_on_overrides_off_and_keeps_reason_and_gate(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "mode": "off"})
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_text("candidate")
        saved = _project(config, "save", "--reason", "approved", "--mode", "on")
        assert saved["changed"] is True
        assert _cli(workspace, "status")["generation"] == 1
        assert _cli(workspace, "audit", saved["event"])["evidence"]["reason"]["text"] == "approved"


def test_save_mode_on_overrides_off_and_records_off_override(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _project(config, "mode", "set", "off", "--actor", "human")
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
        saved = _project(
            config, "save", "--reason", "approved override", "--reason-source", "override test", "--mode", "on",
        )
        assert saved["changed"] is True
        assert _cli(workspace, "status")["generation"] == 1
        on_disk = json.loads((workspace / "project-session.json").read_bytes())
        assert on_disk["head"] == saved["snapshot"]
        assert on_disk["generation"] == 1

    record = _project(config, "why", "--last")["record"]
    assert record["kind"] == "off_override"
    assert record["id"].startswith("override-")
    assert record["mode"] == "on"
    assert record["files"] == ["opencode.json"]
    assert record["reason"] == {"text": "approved override", "source": "override test"}
    assert set(record["policy"]) == {"source", "sha256", "mode"}
    assert record["prev"] is None
    assert _project(config, "drafts") == []
    audit = workspace / "project-state" / "audit.jsonl"
    assert audit.read_bytes() == canonical_json_bytes(record) + b"\n"


def test_save_without_override_blocks_off_and_records_nothing(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _project(config, "mode", "set", "off", "--actor", "human")
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
        before_session = (workspace / "project-session.json").read_bytes()
        error = _project(config, "save", "--reason", "blocked", expected=2)
        assert "project mode is off" in error and "--mode on" in error
        assert (workspace / "project-session.json").read_bytes() == before_session
        assert _cli(workspace, "status")["generation"] == 0

    assert not (workspace / "project-state" / "audit.jsonl").exists()


def test_save_mode_auto_cannot_override_off(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _project(config, "mode", "set", "off", "--actor", "human")
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
        before_session = (workspace / "project-session.json").read_bytes()
        error = _project(config, "save", "--reason", "blocked", "--mode", "auto", expected=2)
        assert "project mode is off" in error and "--mode on" in error
        assert (workspace / "project-session.json").read_bytes() == before_session
        assert _cli(workspace, "status")["generation"] == 0

    assert not (workspace / "project-state" / "audit.jsonl").exists()


def test_save_mode_draft_from_off_stays_local_and_records_no_override(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _project(config, "mode", "set", "off", "--actor", "human")
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
        before_session = (workspace / "project-session.json").read_bytes()

    result = _project(config, "save", "--reason", "local draft", "--mode", "draft")
    assert result["mode"] == "draft" and result["source"] == "cli"
    assert result["id"].startswith("draft-")
    assert (workspace / "project-session.json").read_bytes() == before_session
    assert _project(config, "why", "--last")["record"]["kind"] == "draft"
    assert _project(config, "drafts") == [
        {key: value for key, value in result.items() if key not in {"mode", "source"}}
    ]
    with _server(kernel, workspace / "state"):
        assert _cli(workspace, "status")["generation"] == 0


@pytest.mark.parametrize("source", ["mode-file", "env", "policy"])
def test_save_mode_draft_promote_is_blocked_by_off(tmp_path, monkeypatch, source):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
        if source == "mode-file":
            _project(config, "mode", "set", "off", "--actor", "human")
        elif source == "env":
            monkeypatch.setenv("MOLT_PROJECT_MODE", "off")
        else:
            _policy_file(config, {"format": "molt.policy/1", "version": 1, "mode": "off"})
        before_session = (workspace / "project-session.json").read_bytes()
        state = workspace / "project-state"
        before_state = _tree(state)
        generation = _cli(workspace, "status")["generation"]

    error = _project(
        config, "save", "--reason", "blocked", "--mode", "draft", "--promote", expected=2,
    )
    assert "project mode is off" in error and "--mode on" in error
    assert (workspace / "project-session.json").read_bytes() == before_session
    assert _tree(state) == before_state
    assert not (workspace / "project-state" / "audit.jsonl").exists()
    assert _project(config, "drafts") == []
    with _server(kernel, workspace / "state"):
        assert _cli(workspace, "status")["generation"] == generation


def test_save_mode_on_without_off_does_not_record_override(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
        saved = _project(config, "save", "--reason", "plain on", "--mode", "on")
        assert saved["changed"] is True
        assert _cli(workspace, "status")["generation"] == 1

    assert not (workspace / "project-state" / "audit.jsonl").exists()


def test_save_mode_on_with_no_changes_records_no_override(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _project(config, "mode", "set", "off", "--actor", "human")
    with _server(kernel, workspace / "state"):
        _project(config, "begin")
        result = _project(config, "save", "--reason", "no changes", "--mode", "on")
        assert result["changed"] is False
        assert _cli(workspace, "status")["generation"] == 0

    assert not (workspace / "project-state" / "audit.jsonl").exists()


def test_save_mode_on_with_existing_head_and_no_changes_records_no_override(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
        saved = _project(config, "save", "--reason", "baseline")
        assert saved["changed"] is True
        assert _cli(workspace, "status")["generation"] == 1
        _project(config, "mode", "set", "off", "--actor", "human")
        _project(config, "begin")
        result = _project(config, "save", "--reason", "no changes", "--mode", "on")
        assert result["changed"] is False
        assert _cli(workspace, "status")["generation"] == 1

    assert not (workspace / "project-state" / "audit.jsonl").exists()


def test_save_off_override_audit_failure_reports_kernel_commit(tmp_path, monkeypatch, capsys):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _project(config, "mode", "set", "off", "--actor", "human")
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")

        def fail_append(*args):
            raise OSError("synthetic audit failure")

        with monkeypatch.context() as patch:
            patch.setattr(project_state.ProjectState, "_append", fail_append)
            assert main([
                "project", "--config", str(config), "save",
                "--reason", "override", "--mode", "on",
            ]) == 1
        output = capsys.readouterr()
        assert not output.out and "kernel commit succeeded" in output.err
        assert "synthetic audit failure" not in output.err
        assert _cli(workspace, "status")["generation"] == 1

    assert not (workspace / "project-state" / "audit.jsonl").exists()


def test_save_mode_draft_works_without_kernel_then_promotes(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"]) / "opencode.json"
        edit.write_text("candidate")
        before_session = (workspace / "project-session.json").read_bytes()
        generation = _cli(workspace, "status")["generation"]

    result = _project(config, "save", "--reason", "local draft", "--mode", "draft")
    assert result["mode"] == "draft" and result["source"] == "cli"
    assert result["id"].startswith("draft-")
    assert _project(config, "drafts") == [{key: value for key, value in result.items() if key not in {"mode", "source"}}]
    direct = _project(config, "draft", "--reason", "direct draft")
    assert result["policy"] == direct["policy"]
    assert (workspace / "project-session.json").read_bytes() == before_session
    assert (workspace / "project-state" / "audit.jsonl").exists()
    with _server(kernel, workspace / "state"):
        assert _cli(workspace, "status")["generation"] == generation
        promoted = _project(config, "promote", "--id", result["id"])
        assert promoted["changed"] is True
        assert _cli(workspace, "status")["generation"] == generation + 1


@pytest.mark.parametrize("source", ["mode-file", "env", "policy"])
def test_begin_off_mode_warns_after_success(tmp_path, monkeypatch, source):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    if source == "mode-file":
        _project(config, "mode", "set", "off", "--actor", "human")
    elif source == "env":
        monkeypatch.setenv("MOLT_PROJECT_MODE", "off")
    else:
        _policy_file(config, {"format": "molt.policy/1", "version": 1, "mode": "off"})

    with _server(kernel, workspace / "state"):
        process = _project_process(config, "begin")

    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout)["generation"] == 0
    assert "warning: project mode is off; save is blocked until mode changes or --mode on is used" in process.stderr
    assert (workspace / "project-session.json").exists()


@pytest.mark.parametrize("mode", ["auto", "draft"])
def test_begin_non_off_mode_does_not_warn(tmp_path, monkeypatch, mode):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    monkeypatch.setenv("MOLT_PROJECT_MODE", mode)
    with _server(kernel, workspace / "state"):
        process = _project_process(config, "begin")
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout)["generation"] == 0
    assert process.stderr == ""
    assert (workspace / "project-session.json").exists()


def test_begin_corrupt_mode_file_is_best_effort_and_save_still_fails(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _project(config, "mode", "set", "off", "--actor", "human")
    mode_path = _mode_path(workspace)
    mode_path.write_text("not-json")
    mode_path.chmod(0o600)
    with _server(kernel, workspace / "state"):
        process = _project_process(config, "begin")
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout)["generation"] == 0
    assert process.stderr == ""
    assert (workspace / "project-session.json").exists()
    error = _project(config, "save", "--reason", "blocked", expected=2)
    assert "project-state is corrupt or unsafe" in error


def test_save_draft_promote_records_both_events_and_updates_session(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"]) / "opencode.json"
        edit.write_text("candidate")
        result = _project(
            config, "save", "--reason", "promoted draft", "--reason-source", "mode test",
            "--mode", "draft", "--promote",
        )

        assert result["kind"] == "promoted"
        assert result["draft_id"].startswith("draft-")
        assert result["changed"] is True
        assert result["generation"] == session["generation"] + 1
        assert result["mode"] == "draft" and result["source"] == "cli"
        assert any(draft["id"] == result["draft_id"] for draft in _project(config, "drafts"))
        meta = json.loads(
            (workspace / "project-state" / "drafts" / f"{result['draft_id']}.json").read_bytes()
        )
        saved_session = json.loads((workspace / "project-session.json").read_bytes())
        assert saved_session["baseline"] == {
            path: item["sha256"] for path, item in meta["files"].items()
        }
        promoted = _project(config, "why", "--event", result["event"])
        draft = _project(config, "why", "--id", result["draft_id"])
        assert promoted["record"]["kind"] == "promoted"
        assert draft["record"]["kind"] == "draft"
        assert promoted["record"]["policy"] == draft["record"]["policy"]
        evidence = _cli(workspace, "audit", result["event"])["evidence"]
        assert evidence["reason"] == {"text": "promoted draft", "source": "mode test"}
        updated_session = json.loads((workspace / "project-session.json").read_bytes())
        assert updated_session["head"] == result["snapshot"]
        assert updated_session["generation"] == result["generation"]


def test_save_draft_promote_requires_kernel_before_writing(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
    before_session = (workspace / "project-session.json").read_bytes()
    state = workspace / "project-state"
    before_state_exists = state.exists()
    before_state = _tree(state)

    process = _project_process(config, "save", "--reason", "promoted draft", "--mode", "draft", "--promote")
    assert process.returncode != 0
    assert process.stderr.strip()
    assert (workspace / "project-session.json").read_bytes() == before_session
    assert state.exists() is before_state_exists
    assert _tree(state) == before_state


def test_save_draft_promote_stale_session_retains_draft_without_promotion(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"]) / "opencode.json"
        edit.write_text("advance workspace")
        _project(config, "save", "--reason", "advance workspace", "--mode", "on")

        session_path = workspace / "project-session.json"
        stale_session = json.loads(session_path.read_bytes())
        stale_session["generation"] = 0
        stale_session["head"] = None
        session_path.write_text(json.dumps(stale_session, sort_keys=True, separators=(",", ":")))
        edit.write_text("candidate draft")
        before_session = session_path.read_bytes()
        before_drafts = _project(config, "drafts")

        error = _project(
            config, "save", "--reason", "stale promotion", "--mode", "draft", "--promote", expected=3,
        )

        assert "stale generation or branch head" in error
        assert session_path.read_bytes() == before_session
        drafts = _project(config, "drafts")
        assert len(drafts) == len(before_drafts) + 1
        draft_id = next(item["id"] for item in drafts if item not in before_drafts)
        assert _project(config, "why", "--id", draft_id)["record"]["kind"] == "draft"
        audit = [
            json.loads(line)
            for line in (workspace / "project-state" / "audit.jsonl").read_text().splitlines()
        ]
        assert all(record["kind"] != "promoted" for record in audit)


@pytest.mark.parametrize("mode", ["auto", "on", "off"])
def test_save_promote_rejects_non_draft_before_writes(tmp_path, mode):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        _project(config, "begin")
        before_session = (workspace / "project-session.json").read_bytes()
        before_state = _tree(workspace / "project-state")
        process = _project_process(config, "save", "--reason", "blocked", "--mode", mode, "--promote")

    assert process.returncode == 2
    assert (workspace / "project-session.json").read_bytes() == before_session
    assert _tree(workspace / "project-state") == before_state
    if mode == "off":
        assert "project mode is off" in process.stderr
        assert "--promote requires draft mode" not in process.stderr
    else:
        assert "--promote requires draft mode" in process.stderr


@pytest.mark.parametrize("mode", ["auto", "on", "off"])
def test_save_promote_mode_rejection_precedes_pending_and_stopped_kernel(tmp_path, mode):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        _project(config, "begin")
    session_path = workspace / "project-session.json"
    session = json.loads(session_path.read_bytes())
    session["pending"] = {"request_id": "pending-before-mode-check"}
    session_path.write_text(json.dumps(session, sort_keys=True, separators=(",", ":")))

    process = _project_process(
        config, "save", "--reason", "blocked", "--mode", mode, "--promote",
    )

    assert process.returncode == 2
    if mode == "off":
        assert "project mode is off" in process.stderr
        assert "--promote requires draft mode" not in process.stderr
    else:
        assert process.stderr.strip().endswith("--promote requires draft mode")


def test_save_draft_promote_bypasses_advice_gate(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {
        "format": "molt.policy/1", "version": 1, "mode": "draft", "require_advice": True,
    })
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        (Path(session["edit"]) / "opencode.json").write_text("candidate")
        promoted = _project(config, "save", "--reason", "approved", "--promote")
        assert promoted["kind"] == "promoted"
        assert promoted["generation"] == 1

        _policy_file(config, {
            "format": "molt.policy/1", "version": 1, "mode": "auto", "require_advice": True,
        })
        rejected = _project_process(config, "save", "--reason", "blocked", "--promote")
        assert rejected.returncode == 2
        assert "--promote requires draft mode" in rejected.stderr


@pytest.mark.parametrize("mode", ["auto", "on"])
def test_save_auto_and_on_preserve_commit_behavior(tmp_path, mode):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_text("candidate")
        result = _project(config, "save", "--reason", "normal", "--mode", mode)
        assert result["changed"] is True
        assert _cli(workspace, "status")["generation"] == 1


@pytest.mark.parametrize("mode", ["auto", "on"])
def test_save_pending_recovery_precedes_advice_gate(tmp_path, mode):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "require_advice": True})
    with _server(kernel, workspace / "state"):
        _project(config, "begin")
    session_path = workspace / "project-session.json"
    session = json.loads(session_path.read_text())
    request_id = "original-request-42"
    session["pending"] = {"request_id": request_id}
    session_path.write_text(json.dumps(session, sort_keys=True, separators=(",", ":")))

    error = _project(config, "save", "--reason", "recover", "--mode", mode, expected=4)
    assert request_id in error
    assert "needs --advice" not in error


@pytest.mark.parametrize("mode", ["auto", "on"])
def test_save_requires_advice_fails_closed_but_off_and_draft_route(tmp_path, mode):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "require_advice": True})
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_text("candidate")
    before_broker = (workspace / "broker.json").read_bytes()
    before_session = (workspace / "project-session.json").read_bytes()
    before_state = _tree(workspace / "project-state")
    before_edit = _tree(Path(edit).parent)
    error = _project(config, "save", "--reason", "blocked", "--mode", mode, expected=2)
    assert "needs --advice" in error
    assert (workspace / "broker.json").read_bytes() == before_broker
    assert (workspace / "project-session.json").read_bytes() == before_session
    assert _tree(workspace / "project-state") == before_state
    assert _tree(Path(edit).parent) == before_edit
    with _server(kernel, workspace / "state"):
        draft = _project(config, "save", "--reason", "draft", "--mode", "draft")
        assert draft["mode"] == "draft"
        assert "--mode on" in _project(config, "save", "--reason", "off", "--mode", "off", expected=2)


@pytest.mark.parametrize("invalid", ["env", "mode-file", "policy"])
def test_save_rejects_invalid_mode_inputs_before_kernel_or_tree_changes(tmp_path, monkeypatch, invalid):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"]) / "opencode.json"
        edit.write_text("candidate")
        before_session = (workspace / "project-session.json").read_bytes()
        if invalid == "env":
            monkeypatch.setenv("MOLT_PROJECT_MODE", "invalid")
        elif invalid == "mode-file":
            state = workspace / "project-state"
            state.mkdir(mode=0o700, exist_ok=True)
            mode_path = state / "mode.json"
            mode_path.write_text(json.dumps({
                "format": "molt.project-mode/1", "mode": "invalid",
                "updated_at": "2026-11-29T00:00:00+00:00", "actor": "agent",
            }, sort_keys=True, separators=(",", ":")))
            mode_path.chmod(0o600)
        else:
            _policy_file(config, {"format": "molt.policy/1", "version": 1, "mode": "invalid"})
        before_trees = _tree(tmp_path / "edit")
        before_exports = _tree(tmp_path / "export")
        state = workspace / "project-state"
        before_state = _tree(state)

    error = _project(config, "save", "--reason", "blocked", "--mode", "on", expected=2)
    expected_error = {
        "env": "invalid MOLT_PROJECT_MODE", "mode-file": "corrupt or unsafe", "policy": "mode",
    }[invalid]
    assert expected_error in error and "candidate" not in error
    assert (workspace / "project-session.json").read_bytes() == before_session
    assert _tree(tmp_path / "edit") == before_trees
    assert _tree(tmp_path / "export") == before_exports
    assert _tree(state) == before_state


@pytest.mark.parametrize("require_advice", [True, False])
def test_save_accepts_manifest_bound_advice_and_rejects_stale_contents(tmp_path, require_advice):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "require_advice": require_advice})
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"])
        target = edit / "opencode.json"
        target.write_text("candidate")
        advice = _write_advice(config, edit)
        saved = _project(config, "save", "--reason", "bound", "--mode", "auto", "--advice", advice)
        assert saved["changed"] is True
        assert _cli(workspace, "status")["generation"] == 1
        audit = _cli(workspace, "audit", saved["event"])
        assert audit["evidence"]["reason"] == {"text": "bound", "source": "local operator"}
        assert "ext" not in audit["evidence"]

        fresh = _project(config, "begin", "--keep-old")
        edit = Path(fresh["edit"])
        target = edit / "opencode.json"
        target.write_text("candidate two")
        advice = _write_advice(config, edit)
        before_session = (workspace / "project-session.json").read_bytes()
        before_state = _tree(workspace / "project-state")
        target.write_text("changed after advice")
        error = _project(config, "save", "--reason", "stale", "--mode", "auto", "--advice", advice, expected=3)
        assert "advice content is stale" in error
        assert (workspace / "project-session.json").read_bytes() == before_session
        assert _tree(workspace / "project-state") == before_state
        assert _cli(workspace, "status")["generation"] == 1


@pytest.mark.parametrize("mismatch", ["policy", "mode", "branch"])
def test_save_rejects_advice_for_changed_current_state(tmp_path, mismatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "require_advice": True})
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"])
        (edit / "opencode.json").write_text("candidate")
        advice = _write_advice(config, edit, branch="other" if mismatch == "branch" else "main")
        arguments = ["save", "--reason", "stale", "--mode", "auto", "--advice", advice]
        if mismatch == "policy":
            _policy_file(config, {"format": "molt.policy/1", "version": 1,
                                  "require_advice": True, "reason": "policy changed"})
        elif mismatch == "mode":
            arguments[arguments.index("auto")] = "on"
        before_session = (workspace / "project-session.json").read_bytes()
        before_broker = (workspace / "broker.json").read_bytes()
        error = _project(config, *arguments, expected=3)
        assert "advice" in error
        assert (workspace / "project-session.json").read_bytes() == before_session
        assert (workspace / "broker.json").read_bytes() == before_broker
        assert _cli(workspace, "status")["generation"] == 0


@pytest.mark.parametrize("mutation", [
    "id", "format", "decision", "human", "denied", "managed-null", "missing-file",
    "guard-extra", "policy-version", "policy-extra",
])
@pytest.mark.parametrize("require_advice", [True, False])
def test_save_rejects_invalid_advice_without_mutation(tmp_path, mutation, require_advice):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "require_advice": require_advice})
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"])
        (edit / "opencode.json").write_text("candidate")
        advice_path = _write_advice(config, edit)
        advice = json.loads(advice_path.read_text())
        if mutation == "id":
            advice["advice_id"] = "sha256:" + "0" * 64
        elif mutation == "format":
            advice["format"] = "wrong"
        elif mutation == "decision":
            advice["decision"] = "ask"
        elif mutation == "human":
            advice["requires_human"] = True
        elif mutation == "denied":
            advice["save_allowed"] = False
        elif mutation == "managed-null":
            advice["managed"]["opencode.json"] = None
        elif mutation == "missing-file":
            advice["files"] = []
        elif mutation == "guard-extra":
            advice["guard"]["unexpected"] = True
        elif mutation == "policy-version":
            advice["policy"]["version"] = 2
        elif mutation == "policy-extra":
            advice["policy"]["unexpected"] = True
        if mutation in {
            "decision", "human", "denied", "managed-null", "missing-file", "guard-extra",
            "policy-version", "policy-extra",
        }:
            _refresh_advice_id(advice)
        advice_path.write_bytes(canonical_json_bytes(advice))
        before_session = (workspace / "project-session.json").read_bytes()
        before_state = _tree(workspace / "project-state")
        error = _project(config, "save", "--reason", "blocked", "--mode", "auto", "--advice", advice_path, expected=2)
        assert "invalid advice" in error
        assert (workspace / "project-session.json").read_bytes() == before_session
        assert _tree(workspace / "project-state") == before_state
        assert _cli(workspace, "status")["generation"] == 0


def test_save_rejects_advice_for_different_policy_path(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    _policy_file(config, {"format": "molt.policy/1", "version": 1, "require_advice": True})
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"])
        (edit / "opencode.json").write_text("candidate")
        advice_path = _write_advice(config, edit)
        advice = json.loads(advice_path.read_text())
        advice["policy"]["path"] = ".molt/other-policy.json"
        _refresh_advice_id(advice)
        advice_path.write_bytes(canonical_json_bytes(advice))

        before_session = (workspace / "project-session.json").read_bytes()
        before_state = _tree(workspace / "project-state")
        before_broker = (workspace / "broker.json").read_bytes()
        error = _project(config, "save", "--reason", "stale", "--mode", "auto", "--advice", advice_path, expected=3)
        assert "advice" in error
        assert (workspace / "project-session.json").read_bytes() == before_session
        assert _tree(workspace / "project-state") == before_state
        assert (workspace / "broker.json").read_bytes() == before_broker
        assert _cli(workspace, "status")["generation"] == 0


def test_save_rejects_changed_path_marked_unmanaged(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"])
        (edit / "opencode.json").write_text("candidate")
        advice_path = _write_advice(config, edit)
        advice = json.loads(advice_path.read_text())
        advice["managed"]["opencode.json"] = False
        _refresh_advice_id(advice)
        advice_path.write_bytes(canonical_json_bytes(advice))

        before_session = (workspace / "project-session.json").read_bytes()
        before_state = _tree(workspace / "project-state")
        before_broker = (workspace / "broker.json").read_bytes()
        error = _project(config, "save", "--reason", "blocked", "--mode", "auto", "--advice", advice_path, expected=2)
        assert "invalid advice" in error
        assert (workspace / "project-session.json").read_bytes() == before_session
        assert _tree(workspace / "project-state") == before_state
        assert (workspace / "broker.json").read_bytes() == before_broker
        assert _cli(workspace, "status")["generation"] == 0


def test_save_rejects_advice_with_stale_rules_digest_without_mutation(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"])
        (edit / "opencode.json").write_text("candidate")
        advice_path = _write_advice(config, edit)
        advice = json.loads(advice_path.read_text())
        advice["guard"]["rules_sha256"] = "sha256:" + "0" * 64
        _refresh_advice_id(advice)
        advice_path.write_bytes(canonical_json_bytes(advice))

        before_session = (workspace / "project-session.json").read_bytes()
        before_state = _tree(workspace / "project-state")
        before_broker = (workspace / "broker.json").read_bytes()
        error = _project(
            config, "save", "--reason", "stale rules", "--mode", "auto", "--advice", advice_path, expected=3,
        )
        assert "rules" in error
        assert (workspace / "project-session.json").read_bytes() == before_session
        assert _tree(workspace / "project-state") == before_state
        assert (workspace / "broker.json").read_bytes() == before_broker
        assert _cli(workspace, "status")["generation"] == 0


def test_save_advice_mode_precedence_and_file_safety(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        session = _project(config, "begin")
        edit = Path(session["edit"])
        (edit / "opencode.json").write_text("candidate")
        advice = _write_advice(config, edit)
        assert "draft mode" in _project(
            config, "save", "--reason", "draft", "--mode", "draft", "--advice", advice, expected=2,
        )
        assert "project mode is off" in _project(
            config, "save", "--reason", "off", "--mode", "off", "--advice", advice, expected=2,
        )
        assert "--promote requires draft mode" in _project(
            config, "save", "--reason", "promote", "--mode", "auto", "--promote", "--advice", advice,
            expected=2,
        )
        link = advice.with_name("advice-link.json")
        link.symlink_to(advice)
        assert "invalid advice" in _project(config, "save", "--reason", "link", "--advice", link, expected=2)
        large = advice.with_name("large-advice.json")
        large.write_bytes(b"x" * (64 * 1024 + 1))
        assert "invalid advice" in _project(config, "save", "--reason", "large", "--advice", large, expected=2)
        advice.write_bytes(b'{"format":"molt.advise/1","format":"molt.advise/1"}')
        assert "invalid advice" in _project(
            config, "save", "--reason", "duplicate", "--advice", advice, expected=2,
        )
