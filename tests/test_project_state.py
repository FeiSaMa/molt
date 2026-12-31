from __future__ import annotations

import fcntl
import json
import os
import stat
import tempfile
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup
from test_version_cli import _cli

from molt import project_cli, project_state
from molt.cli import main
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.core.store import StateStore
from molt.kernel_client import KernelClient
from molt.project_advise import FORMAT_POLICY, advise
from molt.version_files import MAX_FILE_BYTES
from molt.versioning import VersionSandbox

pytestmark = pytest.mark.integration


def _audit(workspace):
    return workspace / "project-state" / "audit.jsonl"


def _policy_file(config, data):
    path = config.parent / ".molt" / "policy.json"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(canonical_json_bytes(data))
    return path


def _tree(root):
    return {
        path.relative_to(root): (
            stat.S_IMODE(path.lstat().st_mode), path.read_bytes() if path.is_file() else None,
        )
        for path in root.rglob("*")
    }


@pytest.fixture
def edit_project(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        (edit / "opencode.json").write_bytes(b"initial")
        saved = _project(config, "save", "--reason", "baseline")
    return kernel, workspace, config, edit, saved


def test_skip_offline_records_changed_paths(edit_project):
    kernel, workspace, config, edit, _ = edit_project
    agent = edit / ".opencode/agents/demo.md"
    agent.parent.mkdir(parents=True)
    agent.write_bytes(b"agent")
    with _server(kernel, workspace / "state"):
        saved = _project(config, "save", "--reason", "add agent")
    agent.unlink()
    (edit / "opencode.json").write_bytes(b"unsaved")
    policy_path = _policy_file(config, {"format": FORMAT_POLICY, "version": 1, "mode": "off"})
    before = _tree(edit)
    session_file = workspace / "project-session.json"
    session = session_file.read_bytes()
    broker = (workspace / "broker.json").read_bytes()
    record = _project(config, "skip", "--reason", "defer change", "--reason-source", "test")

    assert record["kind"] == "skipped" and record["decision"] == "skip"
    assert record["files"] == [".opencode/agents/demo.md", "opencode.json"]
    assert record["reason"] == {"text": "defer change", "source": "test"}
    assert record["policy"] == {
        "source": "file", "sha256": "sha256:" + sha256_bytes(policy_path.read_bytes()), "mode": "off",
    }
    assert record["provenance"] == "synthetic"
    assert datetime.fromisoformat(record["created_at"]).utcoffset() == timedelta(0)
    assert record["prev"] is None
    assert _audit(workspace).read_bytes() == canonical_json_bytes(record) + b"\n"
    assert set(p.name for p in _audit(workspace).parent.iterdir()) == {"audit.jsonl", "trees.jsonl"}
    assert session_file.read_bytes() == session
    assert json.loads(session)["generation"] == saved["current"]["generation"]
    assert json.loads(session)["head"] == saved["snapshot"]
    assert (workspace / "broker.json").read_bytes() == broker
    assert _tree(edit) == before

    agent.write_bytes(b"agent")
    (edit / "opencode.json").write_bytes(b"initial")
    empty = _project(config, "skip", "--reason", "no edits")
    assert empty["files"] == []
    assert empty["reason"]["source"] == "local operator"
    assert empty["prev"] == sha256_bytes(canonical_json_bytes(record) + b"\n")


def test_draft_offline_is_private_and_listed(edit_project):
    _, workspace, config, edit, saved = edit_project
    path = edit / ".opencode/agents/demo.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"initial")
    session_file = workspace / "project-session.json"
    session = session_file.read_bytes()
    before = _tree(edit)
    draft = _project(config, "draft", "--reason", "capture both")
    state = _audit(workspace).parent
    draft_path = state / "drafts" / f"{draft['id']}.json"
    raw = draft_path.read_bytes()
    meta = json.loads(raw)
    digest = sha256_bytes(b"initial")
    assert meta == {
        "format": "molt.project-draft/1",
        "base": {"generation": 1, "head": saved["snapshot"], "branch": "main"},
        "files": {name: {"sha256": digest, "size": 7} for name in (".opencode/agents/demo.md", "opencode.json")},
        "policy": draft["policy"],
        "provenance": "synthetic",
        "reason": {"text": "capture both", "source": "local operator"},
    }
    assert raw == canonical_json_bytes(meta)
    assert draft["draft_sha256"] == sha256_bytes(raw)
    assert draft["base"] == meta["base"]
    assert draft["files"] == sorted(meta["files"])
    assert (state / "blobs" / digest).read_bytes() == b"initial"
    assert list((state / "blobs").iterdir()) == [state / "blobs" / digest]
    duplicate = _project(config, "draft", "--reason", "same bytes")
    assert duplicate["id"] != draft["id"]
    assert duplicate["prev"] == sha256_bytes(canonical_json_bytes(draft) + b"\n")
    assert list((state / "blobs").iterdir()) == [state / "blobs" / digest]
    for path in (state, *state.rglob("*")):
        assert not path.is_symlink()
        assert path.stat().st_uid == os.getuid()
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    assert session_file.read_bytes() == session
    assert _tree(edit) == before

    session_file.unlink()
    assert _project(config, "drafts") == [draft, duplicate]
    assert _project(config, "why", "--last")["record"] == duplicate
    assert _project(config, "why", "--id", draft["id"]) == {"record": draft, "draft": meta}


def test_promote_commits_captured_bytes_and_retains_draft(edit_project):
    kernel, workspace, config, edit, saved = edit_project
    path = edit / "opencode.json"
    path.write_bytes(b"draft content")
    draft = _project(config, "draft", "--reason", "promote me", "--reason-source", "integration test")
    path.write_bytes(b"later edit")
    state = _audit(workspace).parent
    meta = _project(config, "why", "--id", draft["id"])["draft"]
    policy_path = _policy_file(config, {"format": FORMAT_POLICY, "version": 1, "mode": "draft"})
    session_file = workspace / "project-session.json"
    session = session_file.read_bytes()
    contents = [_tree(state / child) for child in ("drafts", "blobs")]
    with _server(kernel, workspace / "state"):
        receipt = _project(config, "promote", "--id", draft["id"])
        status = _cli(workspace, "status")
        assert receipt["generation"] == status["generation"] == saved["current"]["generation"] + 1
        assert status["active"] == status["branches"]["main"] == receipt["snapshot"]
        assert status["last_event"] == receipt["event"]
        assert _cli(workspace, "audit", receipt["event"])["evidence"]["reason"] == draft["reason"]
        tree = Path(_project(config, "read-tree")["tree"])
        assert (tree / path.name).read_bytes() == b"draft content"
        assert not (tree / "project-state").exists()
    assert receipt["kind"] == "promoted" and receipt["changed"] is True
    assert receipt["draft_id"] == draft["id"] and receipt["base"] == draft["base"]
    assert receipt["files"] == draft["files"]
    assert receipt["policy"]["sha256"] == "sha256:" + sha256_bytes(policy_path.read_bytes())
    assert receipt["policy"]["mode"] == "draft"
    assert receipt["prev"] == sha256_bytes(canonical_json_bytes(draft) + b"\n")
    assert [_tree(state / child) for child in ("drafts", "blobs")] == contents
    assert _project(config, "drafts") == [draft]
    assert _project(config, "why", "--event", receipt["event"]) == {"record": receipt, "draft": meta}
    assert _project(config, "why", "--last")["record"] == receipt
    assert session_file.read_bytes() == session
    assert path.read_bytes() == b"later edit"


def test_promote_noop_and_stale_draft(edit_project):
    kernel, workspace, config, edit, saved = edit_project
    draft = _project(config, "draft", "--reason", "same bytes")
    with _server(kernel, workspace / "state"):
        receipt = _project(config, "promote", "--id", draft["id"])
        assert (receipt["snapshot"], receipt["changed"], receipt["event"], receipt["generation"]) == (
            saved["snapshot"], False, None, 1,
        )
        (edit / "opencode.json").write_bytes(b"advanced")
        advanced = _project(config, "save", "--reason", "advance branch")
        assert advanced["changed"] is True
        before = _audit(workspace).read_bytes()
        assert "stale generation or branch head" in _project(config, "promote", "--id", draft["id"], expected=3)
        assert _cli(workspace, "status")["branches"]["main"] == advanced["snapshot"]
    assert _audit(workspace).read_bytes() == before
    assert _project(config, "drafts") == [draft]
    assert _project(config, "why", "--last")["record"] == receipt


@pytest.mark.parametrize("replacement", [[], ["renamed.json"]])
def test_promote_rejects_paths_removed_from_config(edit_project, replacement):
    kernel, workspace, config, edit, _ = edit_project
    (edit / "opencode.json").write_bytes(b"captured under original config")
    draft = _project(config, "draft", "--reason", "before configuration change")
    state = _audit(workspace).parent
    before = _tree(state)
    data = json.loads(config.read_bytes())
    data["files"] = [".opencode/agents/demo.md", *replacement]
    config.write_bytes(canonical_json_bytes(data))
    with _server(kernel, workspace / "state"):
        status = _cli(workspace, "status")
        assert "outside the current managed files" in _project(config, "promote", "--id", draft["id"], expected=2)
        assert _cli(workspace, "status") == status
    assert _tree(state) == before
    assert _project(config, "drafts") == [draft]


def test_promote_empty_base_without_session(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
    (edit / "opencode.json").write_bytes(b"first")
    assert _project(config, "skip", "--reason", "added")["files"] == ["opencode.json"]
    draft = _project(config, "draft", "--reason", "first snapshot")
    assert draft["base"] == {"generation": 0, "head": None, "branch": "main"}
    session = workspace / "project-session.json"
    session.unlink()
    with _server(kernel, workspace / "state"):
        receipt = _project(config, "promote", "--id", draft["id"])
        assert receipt["changed"] is True and receipt["generation"] == 1
    assert not session.exists()


def test_promote_refuses_pending_kernel_request(edit_project, monkeypatch, capsys):
    kernel, workspace, config, edit, _ = edit_project
    (edit / "opencode.json").write_bytes(b"pending")
    draft = _project(config, "draft", "--reason", "candidate")
    call = KernelClient.call
    requests = []

    def lose_reply(client, method, params=None):
        result = call(client, method, params)
        if method == "generation.commit":
            requests.append(params["request_id"])
            raise ConnectionResetError("synthetic lost commit reply")
        return result

    before = _audit(workspace).read_bytes()
    with _server(kernel, workspace / "state"):
        with monkeypatch.context() as patch:
            patch.setattr(KernelClient, "call", lose_reply)
            assert main(["project", "--config", str(config), "save", "--reason", "advance"]) == 4
        request, = requests
        assert request in capsys.readouterr().err
        assert request in _project(config, "promote", "--id", draft["id"], expected=4)
        assert _project(config, "recover")["request_id"] == request
    assert _audit(workspace).read_bytes() == before
    assert _project(config, "drafts") == [draft]


def test_promote_recovers_original_request_after_lost_reply(edit_project, monkeypatch, capsys):
    kernel, workspace, config, edit, saved = edit_project
    (edit / "opencode.json").write_bytes(b"captured for promotion")
    draft = _project(config, "draft", "--reason", "promote original request")
    state = _audit(workspace).parent
    before = _tree(state)
    call = KernelClient.call
    attempts = []

    def lose_reply(client, method, params=None):
        result = call(client, method, params)
        if method == "generation.commit":
            attempts.append(params["request_id"])
            raise ConnectionResetError("synthetic lost promote reply")
        return result

    args = ["project", "--config", str(config), "promote", "--id", draft["id"]]
    with _server(kernel, workspace / "state"):
        with monkeypatch.context() as patch:
            patch.setattr(KernelClient, "call", lose_reply)
            assert main(args) == 4
            request_id, = attempts
            assert request_id in capsys.readouterr().err
            assert request_id in _project(config, "promote", "--id", draft["id"], expected=4)
            receipt = main(["project", "--config", str(config), "recover"])
            assert receipt == 0
            recovered = json.loads(capsys.readouterr().out)["current"]
            assert attempts == [request_id]
        assert _cli(workspace, "request-status", request_id)["result"] == recovered
        status = _cli(workspace, "status")
        assert status["generation"] == saved["current"]["generation"] + 1
        assert status["pending_request"] is None
        assert _cli(workspace, "audit", status["last_event"])["evidence"]["reason"] == draft["reason"]
        assert "stale generation" in _project(config, "promote", "--id", draft["id"], expected=3)
    assert _tree(state) == before
    assert _project(config, "drafts") == [draft]


def test_promote_broker_rechecks_base_after_preflight(edit_project, monkeypatch, capsys):
    kernel, workspace, config, edit, saved = edit_project
    (edit / "opencode.json").write_bytes(b"draft bytes")
    draft = _project(config, "draft", "--reason", "candidate")
    state = _audit(workspace).parent
    before = _tree(state)
    commit = VersionSandbox.commit_file_contents
    advances = []

    def advance_then_commit(box, branch, contents, **kwargs):
        assert kwargs["expected"] == saved["current"]["generation"]
        assert kwargs["expected_head"] == saved["snapshot"]
        assert contents == {"opencode.json": b"draft bytes"}
        advances.append(commit(box, branch, {"opencode.json": b"concurrent"}, **kwargs))
        return commit(box, branch, contents, **kwargs)

    with _server(kernel, workspace / "state"):
        monkeypatch.setattr(VersionSandbox, "commit_file_contents", advance_then_commit)
        assert main(["project", "--config", str(config), "promote", "--id", draft["id"]]) == 3
        assert "stale generation" in capsys.readouterr().err
        advanced, = advances
        status = _cli(workspace, "status")
        assert status["generation"] == saved["current"]["generation"] + 1
        assert status["branches"]["main"] == advanced["snapshot"]
    assert _tree(state) == before
    assert _project(config, "drafts") == [draft]


@pytest.mark.parametrize("damage", ["prev", "truncated", "unknown", "noncanonical", "duplicate-id"])
def test_why_rejects_invalid_audit(edit_project, damage):
    _, workspace, config, _, _ = edit_project
    for command, key in (("why", "--id"), ("why", "--event"), ("promote", "--id")):
        assert "not found" in _project(config, command, key, "unknown", expected=2)
    first = _project(config, "skip", "--reason", "first")
    second = _project(config, "skip", "--reason", "second")
    audit = _audit(workspace)
    prefix = canonical_json_bytes(first) + b"\n"
    raw = {
        "prev": canonical_json_bytes(second | {"prev": "0" * 64}) + b"\n",
        "truncated": canonical_json_bytes(second),
        "unknown": canonical_json_bytes(second | {"unknown": "PRIVATE INPUT"}) + b"\n",
        "noncanonical": json.dumps(second).encode() + b"\n",
        "duplicate-id": canonical_json_bytes(second | {"id": first["id"]}) + b"\n",
    }[damage]
    audit.write_bytes(prefix + raw)
    for args in (
        ("why", "--id", first["id"]), ("drafts",), ("skip", "--reason", "refused"),
    ):
        error = _project(config, *args, expected=2)
        assert "project-state is corrupt or unsafe" in error
        assert "PRIVATE INPUT" not in error
    assert audit.read_bytes() == prefix + raw


@pytest.mark.parametrize("mode", ["bogus", "auto"])
def test_off_override_record_rejects_non_on_mode(edit_project, mode):
    _, workspace, config, edit, _ = edit_project
    (edit / "opencode.json").write_bytes(b"changed")
    first = _project(config, "skip", "--reason", "first")
    prefix = canonical_json_bytes(first) + b"\n"
    record = {key: value for key, value in first.items() if key != "decision"} | {
        "kind": "off_override", "id": f"override-{uuid4()}",
        "mode": mode, "prev": sha256_bytes(prefix),
    }
    _audit(workspace).write_bytes(prefix + canonical_json_bytes(record) + b"\n")
    assert "corrupt or unsafe" in _project(config, "why", "--last", expected=2)


def test_off_override_method_requires_on_mode_and_files(tmp_path):
    policy = {"source": "default", "sha256": "sha256:" + "0" * 64, "mode": "auto"}
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        state = project_state.ProjectState(fd, "synthetic")
        with pytest.raises(ValueError):
            state.off_override(policy, "reason", "source", ["opencode.json"], "auto")
        with pytest.raises(ValueError):
            state.off_override(policy, "reason", "source", [], "on")
    finally:
        os.close(fd)


@pytest.mark.parametrize("part", [".", "audit.jsonl", "blobs", "drafts", "meta", "blob"])
def test_sidecar_rejects_symlinks(edit_project, tmp_path, part):
    _, workspace, config, _, _ = edit_project
    _project(config, "draft", "--reason", "existing")
    state = _audit(workspace).parent
    path = {
        "meta": next((state / "drafts").iterdir()),
        "blob": next((state / "blobs").iterdir()),
    }.get(part, state / part)
    # Rename the genuine entry outside the sidecar to check that it is never followed.
    target = tmp_path / "external"
    path.rename(target)
    path.symlink_to(target)
    before = _tree(target) if target.is_dir() else target.read_bytes()
    assert "corrupt or unsafe" in _project(config, "skip", "--reason", "refused", expected=2)
    assert "corrupt or unsafe" in _project(config, "drafts", expected=2)
    assert path.is_symlink()
    assert (_tree(target) if target.is_dir() else target.read_bytes()) == before


def test_sidecar_append_uses_pinned_root_after_symlink_swap(edit_project, tmp_path, monkeypatch, capsys):
    _, workspace, config, _, _ = edit_project
    first = _project(config, "skip", "--reason", "first")
    state = _audit(workspace).parent
    original = tmp_path / "original-state"
    external = tmp_path / "external-state"
    external.mkdir(mode=0o700)
    load = project_state.ProjectState._load

    def swap_after_load(sidecar, root_fd):
        ledger = load(sidecar, root_fd)
        state.rename(original)
        state.symlink_to(external)
        return ledger

    with monkeypatch.context() as patch:
        patch.setattr(project_state.ProjectState, "_load", swap_after_load)
        assert main(["project", "--config", str(config), "skip", "--reason", "second"]) == 0
    second = json.loads(capsys.readouterr().out)
    prefix = canonical_json_bytes(first) + b"\n"
    assert second["prev"] == sha256_bytes(prefix)
    assert (original / "audit.jsonl").read_bytes() == prefix + canonical_json_bytes(second) + b"\n"
    assert _tree(external) == {}
    assert "corrupt or unsafe" in _project(config, "why", "--last", expected=2)


def test_project_rejects_workspace_through_ancestor_symlink(edit_project, tmp_path):
    _, workspace, config, _, _ = edit_project
    alias = tmp_path / "alias"
    alias.symlink_to(workspace.parent, target_is_directory=True)
    data = json.loads(config.read_bytes())
    data["workspace"] = f"alias/{workspace.name}"
    config.write_bytes(canonical_json_bytes(data))

    _project(config, "skip", "--reason", "must reject alias", expected=1)
    assert not _audit(workspace).exists()


@pytest.mark.parametrize("command", ["skip", "begin", "promote"])
def test_project_keeps_locked_workspace_after_ancestor_swap(tmp_path, monkeypatch, capsys, command):
    kernel = _binary()
    ancestor, moved, substitute = (tmp_path / name for name in ("ancestor", "moved", "other"))
    workspace, replacement = ancestor / "v", substitute / "v"
    for directory in (workspace, replacement):
        directory.parent.mkdir()
        _cli(directory, "init", "--kernel", kernel, "--synthetic")
    # Keep the edit and export paths fixed while changing the workspace ancestor.
    for role in ("edits", "exports"):
        (tmp_path / role).mkdir(mode=0o700)
    config = tmp_path / "project.json"
    config.write_bytes(canonical_json_bytes({
        "workspace": "ancestor/v", "edits": "edits", "exports": "exports",
        "files": ["opencode.json"],
    }))
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
    (edit / "opencode.json").write_bytes(b"original draft")
    session = workspace / "project-session.json"
    session.chmod(0o644)  # Sessions created before private writes remain readable.
    before = session.read_bytes()
    args = {
        "skip": ["--reason", "after swap"],
        "begin": ["--keep-old"],
        "promote": [],
    }[command]
    if command == "promote":
        draft = _project(config, "draft", "--reason", "before swap")
        args = ["--id", draft["id"]]

    lock = project_cli._workspace_lock
    pinned = moved / workspace.name
    with ExitStack() as stack:
        @contextmanager
        def swap_after_lock(workspace_fd):
            with lock(workspace_fd):
                assert os.path.samestat(os.fstat(workspace_fd), workspace.stat())
                ancestor.rename(moved)
                ancestor.symlink_to(substitute, target_is_directory=True)
                if command != "skip":
                    # Bind both sockets at their physical paths after the rename.
                    stack.enter_context(_server(kernel, pinned / "state"))
                    stack.enter_context(_server(kernel, replacement / "state"))
                yield

        monkeypatch.setattr(project_cli, "_workspace_lock", swap_after_lock)
        assert main(["project", "--config", str(config), command, *args]) == 0
        result = json.loads(capsys.readouterr().out)
        if command == "promote":
            assert _cli(pinned, "status")["active"] == result["snapshot"]
            assert _cli(replacement, "status")["generation"] == 0

    pinned_session = pinned / session.name
    if command == "begin":
        assert result["previous_edit"] == str(edit)
        assert json.loads(pinned_session.read_bytes())["edit"] == result["edit"]
        assert stat.S_IMODE(pinned_session.stat().st_mode) == 0o600
    else:
        assert pinned_session.read_bytes() == before
        assert result["files"] == ["opencode.json"]
        assert _audit(pinned).read_bytes().endswith(canonical_json_bytes(result) + b"\n")
    assert not _audit(replacement).parent.exists()
    assert not (replacement / session.name).exists()
    assert not (replacement / "project-session.lock").exists()


@pytest.mark.parametrize("entry", ["project-session.json", "project-session.lock"])
@pytest.mark.parametrize("unsafe", ["symlink", "fifo"])
def test_project_rejects_unsafe_session_entries(edit_project, entry, unsafe):
    _, workspace, config, _, _ = edit_project
    path = workspace / entry
    original = path.rename(workspace.parent / entry)
    before = original.read_bytes()
    if unsafe == "symlink":
        path.symlink_to(original)
    else:
        os.mkfifo(path, 0o600)
    _project(config, "skip", "--reason", "must reject entry", expected=2)
    assert original.read_bytes() == before
    assert not _audit(workspace).exists()


def test_project_session_lock_is_nonblocking(edit_project):
    _, workspace, config, _, _ = edit_project
    with project_cli.open_directory(workspace) as workspace_fd, project_cli._workspace_lock(workspace_fd):
        _project(config, "skip", "--reason", "contending invocation", expected=3)
    assert not _audit(workspace).exists()


def test_project_lock_keeps_legacy_state_read_only(edit_project):
    _, workspace, config, _, _ = edit_project
    lock = workspace / "project-session.lock"
    lock.rename(workspace.parent / "previous-project-lock")
    StateStore(workspace.parent).ensure()
    assert not (workspace.parent / "current.json").exists()
    assert not (workspace.parent / "lock").exists()
    before = _tree(workspace)
    assert "v1 state is read-only" in _project(config, "skip", "--reason", "blocked", expected=1)
    assert not lock.exists()
    assert not _audit(workspace).exists()
    assert _tree(workspace) == before


def test_archive_only_ancestor_allows_init_and_skip(tmp_path):
    kernel = _binary()
    (tmp_path / "archive").mkdir()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        (edit / "opencode.json").write_bytes(b"archived")
        record = _project(config, "skip", "--reason", "archive-only ancestor")
    assert record["kind"] == "skipped" and record["files"] == ["opencode.json"]
    assert _audit(workspace).is_file()


@pytest.mark.parametrize("kind", ["unsafe-mode", "fifo", "hardlink"])
def test_sidecar_rejects_unsafe_files(edit_project, kind):
    _, workspace, config, _, _ = edit_project
    _project(config, "skip", "--reason", "record")
    audit = _audit(workspace)
    if kind == "unsafe-mode":
        audit.chmod(0o644)
    elif kind == "fifo":
        audit.unlink()
        os.mkfifo(audit, 0o600)
    else:
        os.link(audit, workspace / "outside-audit")
    assert "corrupt or unsafe" in _project(config, "why", "--last", expected=2)
    assert "corrupt or unsafe" in _project(config, "skip", "--reason", "refused", expected=2)


@pytest.mark.parametrize("directory", [".", "drafts", "blobs"])
def test_sidecar_rejects_unknown_temporary_file(edit_project, directory):
    _, workspace, config, _, _ = edit_project
    _project(config, "draft", "--reason", "existing")
    state = _audit(workspace).parent
    with (state / directory / ".tmp-interrupted").open("xb") as handle:
        handle.write(b"partial")
    (state / directory / ".tmp-interrupted").chmod(0o600)
    before = _tree(state)
    assert "corrupt or unsafe" in _project(config, "why", "--last", expected=2)
    assert "corrupt or unsafe" in _project(config, "draft", "--reason", "refused", expected=2)
    assert _tree(state) == before


@pytest.mark.parametrize(
    "path",
    [
        "project-state", "project-state/x",
        "run-state", "run-state/x",
        "session-state", "session-state/x",
        "permission-state", "permission-state/x",
    ],
)
def test_project_rejects_reserved_managed_path(tmp_path, path):
    if len(os.fsencode(tmp_path / "v" / "state" / "kernel.sock")) >= 108:
        with tempfile.TemporaryDirectory(prefix="molt-reserved-", dir="/tmp") as root:
            _check_reserved_managed_path(Path(root), path)
        return
    _check_reserved_managed_path(tmp_path, path)


def _check_reserved_managed_path(root, path):
    _, config = _setup(root, _binary())
    data = json.loads(config.read_bytes()) | {"files": [path]}
    config.write_bytes(canonical_json_bytes(data))
    assert "reserved managed path" in _project(config, "drafts", expected=2)
    with pytest.raises(ValueError, match="reserved managed path"):
        advise(task="check configuration", cwd=root, config_path=config)


def test_project_state_requires_session_and_valid_reason(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    for command in ("skip", "draft"):
        assert "project begin" in _project(config, command, "--reason", "no edit", expected=2)
        assert "--reason" in _project(config, command, expected=2)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
    assert "at least one managed file" in _project(config, "draft", "--reason", "empty", expected=2)
    (edit / "opencode.json").write_bytes(b"present")
    for command in ("skip", "draft"):
        for options in (("--reason", " "), ("--reason", "x" * 401), ("--reason", "ok", "--reason-source", "")):
            assert "1 to 400" in _project(config, command, *options, expected=2)
    session_file = workspace / "project-session.json"
    session = json.loads(session_file.read_bytes())
    session_file.write_bytes(canonical_json_bytes(session | {"pending": {"request_id": "original"}}))
    for command in ("skip", "draft"):
        assert "original" in _project(config, command, "--reason", "pending", expected=4)
    assert not _audit(workspace).exists()


def test_invalid_policy_rejects_all_writes(edit_project):
    _, workspace, config, _, _ = edit_project
    draft = _project(config, "draft", "--reason", "valid policy")
    _policy_file(config, {"format": FORMAT_POLICY, "version": 1, "mode": "bad"})
    before = _audit(workspace).read_bytes()
    for args in (("skip", "--reason", "x"), ("draft", "--reason", "x"), ("promote", "--id", draft["id"])):
        assert "policy" in _project(config, *args, expected=2)
    assert _project(config, "drafts") == [draft]
    assert _audit(workspace).read_bytes() == before


@pytest.mark.parametrize("damage", ["missing-meta", "meta-hash", "blob-hash", "blob-size"])
def test_draft_integrity_checks(edit_project, damage):
    kernel, workspace, config, edit, _ = edit_project
    (edit / "opencode.json").write_bytes(b"candidate")
    draft = _project(config, "draft", "--reason", "test integrity")
    state = _audit(workspace).parent
    if damage.startswith(("missing", "meta")):
        path = state / "drafts" / f"{draft['id']}.json"
        if damage == "missing-meta":
            path.unlink()
        else:
            path.write_bytes(path.read_bytes() + b" ")
        assert "corrupt or unsafe" in _project(config, "drafts", expected=2)
        assert "corrupt or unsafe" in _project(config, "why", "--last", expected=2)
    else:
        path = state / "blobs" / sha256_bytes(b"candidate")
        path.write_bytes(b"corrupted" if damage == "blob-hash" else b"short")
        assert _project(config, "drafts") == [draft]
        assert _project(config, "why", "--last")["record"] == draft
    before = _audit(workspace).read_bytes()
    with _server(kernel, workspace / "state"):
        assert "corrupt or unsafe" in _project(config, "promote", "--id", draft["id"], expected=2)
        assert _cli(workspace, "status")["generation"] == 1
    assert _audit(workspace).read_bytes() == before


@pytest.mark.parametrize("limit", ["MAX_RECORDS", "MAX_DRAFTS", "MAX_STATE_BYTES"])
def test_capacity_rejects_new_writes(edit_project, monkeypatch, capsys, limit):
    kernel, workspace, config, edit, _ = edit_project
    (edit / "opencode.json").write_bytes(b"second")
    draft = _project(config, "draft", "--reason", "candidate")
    state = _audit(workspace).parent
    before = _tree(state)
    maximum = sum(len(data) for _, data in before.values() if data is not None) if limit == "MAX_STATE_BYTES" else 1
    monkeypatch.setattr(project_state, limit, maximum)
    prefix = ["project", "--config", str(config)]
    assert main([*prefix, "draft", "--reason", "at capacity"]) == 2
    if limit != "MAX_DRAFTS":
        assert main([*prefix, "skip", "--reason", "at capacity"]) == 2
        with _server(kernel, workspace / "state"):
            assert main([*prefix, "promote", "--id", draft["id"]]) == 2
            assert _cli(workspace, "status")["generation"] == 1
    assert "exceeded" in capsys.readouterr().err
    assert _tree(state) == before


def test_draft_reuses_managed_capture_limit(edit_project):
    _, workspace, config, edit, _ = edit_project
    (edit / "opencode.json").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    assert "size exceeds limit" in _project(config, "draft", "--reason", "oversized", expected=2)
    assert not _audit(workspace).exists()


def test_sidecar_checks_capacity_before_creating_root(edit_project, monkeypatch, capsys):
    _, workspace, config, edit, _ = edit_project
    state_dir = workspace / "project-state"
    (state_dir / "trees.jsonl").unlink()
    state_dir.rmdir()
    lock = Path("project-session.lock")
    (workspace / lock).unlink()
    before = _tree(workspace)
    edit_before = _tree(edit)
    monkeypatch.setattr(project_state, "MAX_STATE_BYTES", 0)
    for action in ("skip", "draft"):
        assert main(["project", "--config", str(config), action, "--reason", "no capacity"]) == 2
        assert "capacity exceeded" in capsys.readouterr().err
        assert not state_dir.exists()
        after = _tree(workspace)
        assert after.pop(lock) == (0o600, b"")  # The CLI acquires its session lock first.
        assert after == before
        assert _tree(edit) == edit_before


@pytest.mark.parametrize("fail_rename", [False, True])
def test_draft_renames_private_temporary_files(edit_project, monkeypatch, capsys, fail_rename):
    _, workspace, config, _, _ = edit_project
    args = ["project", "--config", str(config), "draft", "--reason", "private writes"]
    rename = os.rename
    observed = []

    def inspect_rename(src, dst, *, src_dir_fd=None, dst_dir_fd=None):
        if not src.startswith(".tmp-"):
            return rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        assert src_dir_fd is not None and src_dir_fd == dst_dir_fd
        info = os.stat(src, dir_fd=src_dir_fd, follow_symlinks=False)
        assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
        assert info.st_nlink == 1 and info.st_uid == os.getuid()
        with pytest.raises(FileNotFoundError):
            os.stat(dst, dir_fd=dst_dir_fd, follow_symlinks=False)
        observed.append(dst)
        if fail_rename:
            raise OSError("synthetic rename failure")
        rename(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        assert os.stat(dst, dir_fd=dst_dir_fd, follow_symlinks=False).st_ino == info.st_ino

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", inspect_rename)
        assert main(args) == (1 if fail_rename else 0)
    output = capsys.readouterr()
    state = _audit(workspace).parent
    digest = sha256_bytes(b"initial")
    if fail_rename:
        assert observed == [digest]
        assert not output.out and "cannot write project-state draft" in output.err
        assert not _audit(workspace).exists()
        assert {path: entry for path, entry in _tree(state).items() if path != Path("trees.jsonl")} == {
            Path("blobs"): (0o700, None), Path("drafts"): (0o700, None),
        }
        draft = _project(config, "draft", "--reason", "retry")
    else:
        draft = json.loads(output.out)
        assert observed == [digest, f"{draft['id']}.json"]
    assert _project(config, "drafts") == [draft]
    assert all(mode == (0o700 if data is None else 0o600) for mode, data in _tree(state).values())


@pytest.mark.parametrize("point", ["root-created", "first-audit", "existing-audit", "blob-renamed"])
def test_directory_sync_failure_is_reported_and_retry_keeps_chain(edit_project, monkeypatch, capsys, point):
    _, workspace, config, _, _ = edit_project
    audit = _audit(workspace)
    first = _project(config, "skip", "--reason", "prior record") if point == "existing-audit" else None
    before = audit.read_bytes() if first else b""
    sync_dir = project_state.ProjectState._sync_dir
    failed = []
    expected_directory = {
        "root-created": workspace,
        "first-audit": audit.parent,
        "existing-audit": audit.parent,
        "blob-renamed": audit.parent / "blobs",
    }[point]

    def fail_sync(fd):
        opened = os.fstat(fd)
        try:
            expected = expected_directory.stat()
        except FileNotFoundError:
            sync_dir(fd)
            return
        if (opened.st_dev, opened.st_ino) == (expected.st_dev, expected.st_ino):
            if point.endswith("audit"):
                assert audit.read_bytes().startswith(before) and audit.stat().st_size > len(before)
            failed.append(fd)
            raise OSError("synthetic directory sync failure")
        sync_dir(fd)

    action = "draft" if point == "blob-renamed" else "skip"
    with monkeypatch.context() as patch:
        patch.setattr(project_state.ProjectState, "_sync_dir", staticmethod(fail_sync))
        assert main(["project", "--config", str(config), action, "--reason", "interrupted"]) == 1
    output = capsys.readouterr()
    assert not output.out and output.err
    assert len(failed) == 1
    if point.endswith("audit"):
        prefix = audit.read_bytes()
        interrupted = _project(config, "why", "--last")["record"]
        assert interrupted["reason"]["text"] == "interrupted"
        assert prefix == before + canonical_json_bytes(interrupted) + b"\n"
    else:
        assert not audit.exists()
        prefix = b""
    if point == "blob-renamed":
        (blob,) = expected_directory.iterdir()
        blob_before = blob.stat()
    synced = []

    def record_sync(fd):
        info = os.fstat(fd)
        sync_dir(fd)
        synced.append((info.st_dev, info.st_ino))

    with monkeypatch.context() as patch:
        patch.setattr(project_state.ProjectState, "_sync_dir", staticmethod(record_sync))
        assert main(["project", "--config", str(config), action, "--reason", "retry"]) == 0
    retry = json.loads(capsys.readouterr().out)
    expected_sync = {workspace, audit.parent, expected_directory}
    assert {(info.st_dev, info.st_ino) for info in (path.stat() for path in expected_sync)} <= set(synced)
    if point == "blob-renamed":
        assert os.path.samestat(blob_before, blob.stat())
    last = audit.read_bytes().splitlines(keepends=True)[-1]
    assert audit.read_bytes() == prefix + canonical_json_bytes(retry) + b"\n"
    assert retry["prev"] == (sha256_bytes(prefix.splitlines(keepends=True)[-1]) if prefix else None)
    assert json.loads(last) == _project(config, "why", "--last")["record"] == retry


@pytest.mark.parametrize("action", ["skip", "draft"])
def test_sidecar_reports_short_write(edit_project, monkeypatch, capsys, action):
    _, workspace, config, _, _ = edit_project
    write = os.write

    def short_write(fd, data):
        return write(fd, data[:1])

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", short_write)
        assert main(["project", "--config", str(config), action, "--reason", "short write"]) == 1
    output = capsys.readouterr()
    assert not output.out and "cannot write project-state" in output.err
    if action == "skip":
        assert _audit(workspace).read_bytes() == b"{"
        assert "corrupt or unsafe" in _project(config, "why", "--last", expected=2)
    else:
        assert not _audit(workspace).exists()
        assert not list((_audit(workspace).parent / "blobs").iterdir())
        assert _project(config, "drafts") == []


def test_draft_failure_keeps_unreferenced_files(edit_project, monkeypatch, capsys):
    _, workspace, config, _, _ = edit_project

    def fail_append(*args):
        raise OSError("synthetic audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(project_state.ProjectState, "_append", fail_append)
        assert main(["project", "--config", str(config), "draft", "--reason", "candidate"]) == 1
    output = capsys.readouterr()
    assert not output.out and "audit failure" in output.err
    state = _audit(workspace).parent
    assert len(list((state / "drafts").iterdir())) == 1
    assert len(list((state / "blobs").iterdir())) == 1
    assert _project(config, "drafts") == []
    before = _tree(state)
    for limit, maximum in (
        ("MAX_DRAFTS", 1),
        ("MAX_STATE_BYTES", sum(len(data) for _, data in before.values() if data is not None)),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(project_state, limit, maximum)
            assert main(["project", "--config", str(config), "draft", "--reason", "at orphan quota"]) == 2
        assert "exceeded" in capsys.readouterr().err
        assert _tree(state) == before
    draft = _project(config, "draft", "--reason", "new candidate")
    assert _project(config, "drafts") == [draft]
    assert len(list((state / "blobs").iterdir())) == 1


def test_promote_audit_failure_reports_kernel_result(edit_project, monkeypatch, capsys):
    kernel, workspace, config, edit, _ = edit_project
    (edit / "opencode.json").write_bytes(b"committed")
    draft = _project(config, "draft", "--reason", "candidate")
    start = _audit(workspace).read_bytes()

    def fail_append(*args):
        raise OSError("synthetic audit failure")

    with _server(kernel, workspace / "state"):
        with monkeypatch.context() as patch:
            patch.setattr(project_state.ProjectState, "_append", fail_append)
            assert main(["project", "--config", str(config), "promote", "--id", draft["id"]]) == 1
        output = capsys.readouterr()
        assert not output.out and "kernel result received" in output.err
        assert _cli(workspace, "status")["generation"] == 2
        assert _project(config, "promote", "--id", draft["id"], expected=3)
        assert _cli(workspace, "status")["generation"] == 2
    assert _audit(workspace).read_bytes() == start
    assert _project(config, "drafts") == [draft]


_TREE_TIME = "2026-11-30T00:00:00+00:00"


def _tree_record(**overrides):
    record = {
        "format": "molt.tree-index/1",
        "role": "begin",
        "snapshot": None,
        "generation": 0,
        "branch": "main",
        "label": None,
        "task_sha256": None,
        "session": None,
        "created_at": _TREE_TIME,
        "writer": "synthetic",
        "pinned": False,
        "retention_until": None,
        "tree": "/tmp/molt-tree-example/project",
        "meta": "/tmp/molt-tree-example/meta.json",
    }
    record.update(overrides)
    return record


@pytest.mark.parametrize("role", ["read-tree", "opencode"])
def test_tree_index_append_and_read_is_private(tmp_path, role):
    first = _tree_record(label="first", session="session-a")
    second = _tree_record(
        role=role, snapshot="sha256:" + "a" * 64, generation=2, branch=None,
        label="second", tree="/tmp/molt-tree-other/project", meta="/tmp/molt-tree-other/meta.json",
    )
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        assert state.append_tree(first) == first
        assert state.append_tree(second) == second
        assert state.trees() == [first, second]
        # trees.jsonl must not make the audit chain or mode required.
        assert state.drafts() == []
        assert state.read_mode() is None
    path = tmp_path / "project-state" / "trees.jsonl"
    assert path.read_bytes() == canonical_json_bytes(first) + b"\n" + canonical_json_bytes(second) + b"\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_tree_index_missing_file_returns_empty_without_creating_state(tmp_path):
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        assert state.trees() == []
    assert not (tmp_path / "project-state").exists()


def test_tree_index_read_and_append_lock_the_same_file(tmp_path, monkeypatch):
    record = _tree_record()
    index = tmp_path / "project-state" / "trees.jsonl"
    flock, write = fcntl.flock, os.write
    locks = []

    def track_lock(fd, operation):
        assert os.path.samestat(os.fstat(fd), index.stat())
        flock(fd, operation)
        locks.append(operation)

    def write_with_lock_check(fd, data):
        with index.open("rb") as reader:
            with pytest.raises(BlockingIOError):
                flock(reader.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        return write(fd, data)

    monkeypatch.setattr(fcntl, "flock", track_lock)
    monkeypatch.setattr(os, "write", write_with_lock_check)
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        assert state.append_tree(record) == record
        assert state.trees() == [record]
    assert locks == [fcntl.LOCK_EX | fcntl.LOCK_NB, fcntl.LOCK_SH | fcntl.LOCK_NB]


@pytest.mark.parametrize("close_fails", [False, True])
def test_tree_index_read_reports_busy_without_changes(tmp_path, monkeypatch, close_fails):
    record = _tree_record()
    index = tmp_path / "project-state" / "trees.jsonl"
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        assert state.append_tree(record) == record
        before = index.read_bytes()
        with index.open("rb") as writer:
            fcntl.flock(writer.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            close = os.close
            index_info = os.fstat(writer.fileno())

            def fail_close(fd):
                is_index = os.path.samestat(os.fstat(fd), index_info)
                close(fd)
                if is_index:
                    raise OSError("synthetic close failure")

            with monkeypatch.context() as patch:
                if close_fails:
                    patch.setattr(os, "close", fail_close)
                with pytest.raises(BlockingIOError, match="^project tree index is busy$"):
                    state.trees()
            assert index.read_bytes() == before
        assert state.trees() == [record]


def test_open_file_preserves_validation_error_when_close_fails(tmp_path, monkeypatch):
    path = tmp_path / "entry"
    path.touch(mode=0o600)
    close = os.close
    validation_error = OSError("synthetic fstat failure")

    def fail_fstat(fd):
        raise validation_error

    def fail_close(fd):
        close(fd)
        raise OSError("synthetic close failure")

    with project_cli.open_directory(tmp_path) as directory_fd, monkeypatch.context() as patch:
        patch.setattr(os, "fstat", fail_fstat)
        patch.setattr(os, "close", fail_close)
        with pytest.raises(OSError) as caught:
            project_state._open_file(directory_fd, path.name)
        assert caught.value is validation_error


@pytest.mark.parametrize("bad_schema", [False, True])
def test_tree_index_read_close_error_preserves_schema_error(tmp_path, monkeypatch, bad_schema):
    index = tmp_path / "project-state" / "trees.jsonl"
    close = os.close
    close_error = OSError("synthetic close failure")

    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        state.append_tree(_tree_record())
        if bad_schema:
            index.write_bytes(b"{}\n")
        index_info = index.stat()

        def fail_close(fd):
            is_index = os.path.samestat(os.fstat(fd), index_info)
            close(fd)
            if is_index:
                raise close_error

        with monkeypatch.context() as patch:
            patch.setattr(os, "close", fail_close)
            if bad_schema:
                with pytest.raises(project_state.ProjectStateCorrupt):
                    state.trees()
            else:
                with pytest.raises(OSError) as caught:
                    state.trees()
                assert caught.value is close_error


def test_tree_index_append_skips_busy_index_without_changes(tmp_path):
    first = _tree_record(label="first")
    second = _tree_record(label="second")
    index = tmp_path / "project-state" / "trees.jsonl"
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        assert state.append_tree(first) == first
        before = index.read_bytes()
        with index.open("rb") as reader:
            fcntl.flock(reader.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            assert state.append_tree(second) is None
            assert index.read_bytes() == before
        assert state.append_tree(second) == second
        assert state.trees() == [first, second]


@pytest.mark.parametrize("overrides", [
    {"format": "molt.tree-meta/1"},
    {"role": "save"},
    {"role": "read-tree", "snapshot": None, "branch": None},
    {"role": "read-tree", "snapshot": "sha256:" + "a" * 64, "branch": "main"},
    {"role": "opencode", "snapshot": None, "branch": None},
    {"role": "opencode", "snapshot": None, "branch": "main"},
    {"role": "opencode", "snapshot": "sha256:" + "a" * 64, "branch": "main"},
    {"snapshot": "abc"},
    {"snapshot": "sha256:" + "A" * 64},
    {"generation": -1},
    {"generation": True},
    {"branch": "bad branch"},
    {"role": "begin", "branch": None},
    {"label": "x" * 81},
    {"label": "a\nb"},
    {"label": "a\u0085b"},
    {"task_sha256": "sha256:XYZ"},
    {"session": "x" * 121},
    {"session": "a\u009fb"},
    {"created_at": "2026-11-30T00:00:00"},
    {"writer": "other"},
    {"pinned": True},
    {"retention_until": _TREE_TIME},
    {"tree": "relative/project"},
    {"meta": ""},
    {"unknown": 1},
])
def test_tree_index_rejects_invalid_records(tmp_path, overrides):
    record = _tree_record(**overrides)
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        with pytest.raises(project_state.ProjectStateCorrupt):
            state.append_tree(record)
    assert not (tmp_path / "project-state" / "trees.jsonl").exists()


def test_tree_index_requires_all_fields(tmp_path):
    record = _tree_record()
    record.pop("role")
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        with pytest.raises(project_state.ProjectStateCorrupt):
            state.append_tree(record)


def test_tree_meta_schema_rejects_index_only_fields():
    meta = {
        key: value for key, value in _tree_record().items() if key not in ("tree", "meta")
    } | {"format": "molt.tree-meta/1"}
    assert project_state.validate_tree_meta(meta) is meta
    with pytest.raises(project_state.ProjectStateCorrupt):
        project_state.validate_tree_meta(meta | {"tree": "/tmp/tree"})


@pytest.mark.parametrize("field", ["label", "session"])
def test_tree_metadata_schemas_reject_surrogates(field):
    index = _tree_record(**{field: "\udcff"})
    meta = {
        key: value for key, value in index.items() if key not in ("tree", "meta")
    } | {"format": "molt.tree-meta/1"}
    with pytest.raises(project_state.ProjectStateCorrupt):
        project_state.validate_tree_index(index)
    with pytest.raises(project_state.ProjectStateCorrupt):
        project_state.validate_tree_meta(meta)


def test_tree_index_stops_silently_at_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(project_state, "MAX_TREE_RECORDS", 2)
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        assert state.append_tree(_tree_record(label="one")) is not None
        assert state.append_tree(_tree_record(label="two")) is not None
        assert state.append_tree(_tree_record(label="three")) is None
        assert [record["label"] for record in state.trees()] == ["one", "two"]
    path = tmp_path / "project-state" / "trees.jsonl"
    assert path.read_bytes().count(b"\n") == 2


def test_tree_index_stops_at_shared_capacity(tmp_path, monkeypatch):
    first = _tree_record(label="one")
    second = _tree_record(label="two")
    sidecar = tmp_path / "project-state"
    index = sidecar / "trees.jsonl"
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        state.set_mode("on", "human")
        assert state.append_tree(first) == first
        capacity = (sidecar / "mode.json").stat().st_size + index.stat().st_size
        capacity += len(canonical_json_bytes(second)) + 1
        monkeypatch.setattr(project_state, "MAX_STATE_BYTES", capacity - 1)
        assert state.append_tree(second) is None
        assert state.trees() == [first]
        monkeypatch.setattr(project_state, "MAX_STATE_BYTES", capacity)
        assert state.append_tree(second) == second
        assert state.trees() == [first, second]


@pytest.mark.parametrize(("module", "function", "error"), [
    (fcntl, "flock", BlockingIOError), (fcntl, "flock", OSError),
    (os, "fchmod", OSError), (os, "lseek", OSError),
])
def test_tree_index_removes_failed_first_creation(tmp_path, monkeypatch, module, function, error):
    record = _tree_record()
    index = tmp_path / "project-state" / "trees.jsonl"

    def fail(*args):
        raise error(f"synthetic {function} failure")

    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        with monkeypatch.context() as patch:
            patch.setattr(module, function, fail)
            if error is BlockingIOError:
                assert state.append_tree(record) is None
            else:
                with pytest.raises(OSError, match="cannot write project tree index"):
                    state.append_tree(record)
        assert not index.exists()
        assert state.trees() == []
        assert state.append_tree(record) == record
        assert state.trees() == [record]


@pytest.mark.parametrize("replace", [False, True], ids=["missing", "replaced"])
def test_tree_index_read_ignores_rolled_back_first_append(tmp_path, monkeypatch, replace):
    index = tmp_path / "project-state" / "trees.jsonl"
    rolled_back = _tree_record(label="rolled back")
    replacement = _tree_record(label="replacement")
    open_file, fsync = os.open, os.fsync
    opens = []

    def open_reader(name, flags, mode=0o777, *, dir_fd=None):
        if name != index.name or flags != project_state._READ_FLAGS:
            return open_file(name, flags, mode, dir_fd=dir_fd)
        opens.append(name)
        if len(opens) != 1:
            return open_file(name, flags, dir_fd=dir_fd)
        reader_fd = None

        def fail_index_sync(fd):
            nonlocal reader_fd
            if stat.S_ISREG(os.fstat(fd).st_mode):
                reader_fd = open_file(name, flags, dir_fd=dir_fd)
                raise OSError("synthetic first append sync failure")
            fsync(fd)

        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", fail_index_sync)
            with pytest.raises(OSError, match="cannot write project tree index"):
                state.append_tree(rolled_back)
        assert reader_fd is not None and os.fstat(reader_fd).st_nlink == 0
        assert not index.exists()
        if replace:
            assert state.append_tree(replacement) == replacement
        return reader_fd

    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        # Open the sidecar for the reader, with the first index still to be created.
        index.parent.mkdir(mode=0o700)
        monkeypatch.setattr(os, "open", open_reader)
        assert state.trees() == ([replacement] if replace else [])
    assert opens == [index.name] * (2 if replace else 1)


def test_tree_index_read_rejects_repeated_inode_mismatch(tmp_path, monkeypatch):
    flock = fcntl.flock
    checks = []

    def track_flock(fd, operation):
        flock(fd, operation)
        checks.append(operation)

    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        state.append_tree(_tree_record())
        monkeypatch.setattr(fcntl, "flock", track_flock)
        monkeypatch.setattr(os.path, "samestat", lambda left, right: False)
        with pytest.raises(project_state.ProjectStateCorrupt):
            state.trees()
    assert checks == [fcntl.LOCK_SH | fcntl.LOCK_NB] * 2


def test_tree_index_read_rechecks_file_mode_after_lock(tmp_path, monkeypatch):
    index = tmp_path / "project-state" / "trees.jsonl"
    flock = fcntl.flock

    def lock_and_change_mode(fd, operation):
        flock(fd, operation)
        index.chmod(0o644)

    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        state.append_tree(_tree_record())
        monkeypatch.setattr(fcntl, "flock", lock_and_change_mode)
        with pytest.raises(project_state.ProjectStateCorrupt):
            state.trees()


@pytest.mark.parametrize("failure", ["short-write", "write-error", "file-sync", "directory-sync", "interrupt"])
def test_tree_index_rolls_back_failed_append(tmp_path, monkeypatch, failure):
    first = _tree_record(label="first")
    second = _tree_record(label="second")
    write, fsync = os.write, os.fsync
    sidecar = tmp_path / "project-state"
    index = sidecar / "trees.jsonl"
    interrupt = KeyboardInterrupt("synthetic interrupt")
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        assert state.append_tree(first) == first
        before = index.read_bytes()
        sync_target = sidecar if failure == "directory-sync" else index
        target = sync_target.stat()

        def fail_write(fd, data):
            written = write(fd, data[: len(data) // 2])
            if failure == "interrupt":
                raise interrupt
            if failure == "write-error":
                raise OSError("synthetic write failure")
            return written

        def fail_sync(fd):
            if os.path.samestat(os.fstat(fd), target):
                raise OSError("synthetic sync failure")
            fsync(fd)

        with monkeypatch.context() as patch:
            if failure in {"short-write", "write-error", "interrupt"}:
                patch.setattr(os, "write", fail_write)
            else:
                patch.setattr(os, "fsync", fail_sync)
            if failure == "interrupt":
                with pytest.raises(KeyboardInterrupt) as caught:
                    state.append_tree(second)
                assert caught.value is interrupt
            else:
                with pytest.raises(OSError, match="cannot write project tree index"):
                    state.append_tree(second)
        assert index.read_bytes() == before
        assert state.trees() == [first]
        assert state.append_tree(second) == second
        assert state.trees() == [first, second]


@pytest.mark.parametrize("existing", [True, False], ids=["existing", "new"])
def test_tree_index_preserves_write_interrupt_during_cleanup(tmp_path, monkeypatch, existing):
    first = _tree_record(label="first")
    second = _tree_record(label="second")
    index = tmp_path / "project-state" / "trees.jsonl"
    write, fsync, unlink, close = os.write, os.fsync, os.unlink, os.close
    interrupt = KeyboardInterrupt("original write interrupt")
    index_fd = None
    cleanup = []

    def interrupt_write(fd, data):
        nonlocal index_fd
        index_fd = fd
        write(fd, data[: len(data) // 2])
        raise interrupt

    def interrupt_sync(fd):
        if fd == index_fd:
            cleanup.append("fsync")
            raise KeyboardInterrupt("rollback sync interrupt")
        fsync(fd)

    def interrupt_unlink(path, *, dir_fd=None):
        unlink(path, dir_fd=dir_fd)
        if path == index.name:
            cleanup.append("unlink")
            raise KeyboardInterrupt("rollback unlink interrupt")

    def interrupt_close(fd):
        is_sidecar = index_fd is not None and os.path.samestat(os.fstat(fd), index.parent.stat())
        close(fd)
        if fd == index_fd:
            cleanup.append("close")
            raise KeyboardInterrupt("close interrupt")
        if is_sidecar:
            cleanup.append("close sidecar")
            raise KeyboardInterrupt("sidecar close interrupt")

    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        if existing:
            assert state.append_tree(first) == first
            before = index.read_bytes()
        fds_before = set(os.listdir("/proc/self/fd"))
        with monkeypatch.context() as patch:
            patch.setattr(os, "write", interrupt_write)
            patch.setattr(os, "fsync", interrupt_sync)
            patch.setattr(os, "unlink", interrupt_unlink)
            patch.setattr(os, "close", interrupt_close)
            with pytest.raises(KeyboardInterrupt) as caught:
                state.append_tree(second)
        assert caught.value is interrupt
        assert set(os.listdir("/proc/self/fd")) == fds_before
        assert cleanup == ["fsync" if existing else "unlink", "close", "close sidecar"]
        if existing:
            assert index.read_bytes() == before
        else:
            assert not index.exists()
        records = [first] if existing else []
        assert state.trees() == records
        assert state.append_tree(second) == second
        assert state.trees() == [*records, second]


def test_tree_index_rejects_excess_lines_before_decoding(tmp_path, monkeypatch):
    state_dir = tmp_path / "project-state"
    state_dir.mkdir(mode=0o700)
    index = state_dir / "trees.jsonl"
    line = canonical_json_bytes(_tree_record()) + b"\n"
    payload = line * (project_state.MAX_TREE_RECORDS + 1)
    assert len(payload) < project_state.MAX_STATE_BYTES
    index.write_bytes(payload)
    index.chmod(0o600)

    def unexpected_decode(_line):
        pytest.fail("record decoded before the index line limit was checked")

    monkeypatch.setattr(project_state, "_decode", unexpected_decode)
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        with pytest.raises(project_state.ProjectStateCorrupt):
            state.trees()


@pytest.mark.parametrize("payload", [
    b"not json\n",
    b"{}\n",
    b'{"format":"molt.tree-index/1"}\n',
    canonical_json_bytes(_tree_record()) + b" \n",
    canonical_json_bytes(_tree_record()) + b"\n" + canonical_json_bytes(_tree_record())[:-1],
])
def test_tree_index_rejects_corrupt_lines(tmp_path, payload):
    state_dir = tmp_path / "project-state"
    state_dir.mkdir(mode=0o700)
    path = state_dir / "trees.jsonl"
    path.write_bytes(payload)
    path.chmod(0o600)
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        with pytest.raises(project_state.ProjectStateCorrupt):
            state.trees()


@pytest.mark.parametrize("damage", ["mode", "symlink", "hardlink"])
def test_tree_index_rejects_unsafe_file(tmp_path, damage):
    state_dir = tmp_path / "project-state"
    state_dir.mkdir(mode=0o700)
    path = state_dir / "trees.jsonl"
    path.write_bytes(canonical_json_bytes(_tree_record()) + b"\n")
    path.chmod(0o600)
    if damage == "mode":
        path.chmod(0o644)
    elif damage == "symlink":
        target = path.rename(tmp_path / "outside-trees")
        path.symlink_to(target)
    else:
        os.link(path, tmp_path / "outside-trees")
    with project_cli.open_directory(tmp_path) as workspace_fd:
        state = project_state.ProjectState(workspace_fd, "synthetic")
        with pytest.raises(project_state.ProjectStateCorrupt):
            state.trees()
        with pytest.raises((OSError, project_state.ProjectStateCorrupt)):
            state.append_tree(_tree_record(label="next"))
