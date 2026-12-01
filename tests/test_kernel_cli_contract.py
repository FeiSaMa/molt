"""Generic CLI failure, UDS and legacy entry-point rejection; synthetic data only."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from test_kernel_transactions import TS, _binary, _run, _server
from test_v1_compatibility import _write, build_compatibility_fixture

from molt.cli import main
from molt.core import write_policy
from molt.core.events import EventLog, make_event
from molt.core.fsutil import append_line, atomic_write_bytes, atomic_write_text, exclusive_lock
from molt.core.ledger import Ledger
from molt.core.store import StateStore
from molt.kernel_client import KernelClient

V1_SIGNATURE = ("runs", "genomes", "ledger", "results", "decisions", "events")


def _v1_fixture(root: Path, *, full: bool = False) -> Path:
    """Create the six-directory signature, or the full layout via StateStore.ensure."""
    if full:
        StateStore(root).ensure()
    else:
        for name in V1_SIGNATURE:
            (root / name).mkdir(parents=True)
    return root


def _tree_snapshot(root: Path) -> tuple:
    entries = []
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        value = os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else ""
        entries.append((str(path.relative_to(root)), stat.S_IMODE(info.st_mode), value))
    return tuple(entries)


@pytest.mark.parametrize("command", [["current"], ["commit", "--manifest", "sha256:" + "a" * 64,
                                                      "--request-id", "same-id", "--at", TS]])
@pytest.mark.parametrize("explicit_backend", [False, True])
def test_no_service_never_falls_back(tmp_path, monkeypatch, capsys, command, explicit_backend):
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")
    monkeypatch.delenv("MOLT_KERNEL_SOCKET", raising=False)
    monkeypatch.delenv("MOLT_KERNEL_BACKEND", raising=False)
    if explicit_backend:
        monkeypatch.setenv("MOLT_KERNEL_BACKEND", "kernel")
    before = _tree_snapshot(tmp_path)
    assert main(command) == 2
    assert "requires MOLT_KERNEL_SOCKET" in capsys.readouterr().err
    assert _tree_snapshot(tmp_path) == before
    monkeypatch.setenv("MOLT_KERNEL_SOCKET", str(tmp_path / "absent.sock"))
    assert main(command) == 1
    error = capsys.readouterr().err
    if command[0] == "commit":
        assert "outcome unknown" in error and "same-id" in error
    assert _tree_snapshot(tmp_path) == before


def test_kernel_rejects_platform_before_file_or_socket_access(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MOLT_KERNEL_BACKEND", "kernel")
    monkeypatch.setattr("molt.cli.platform.machine", lambda: "aarch64")
    assert main(["object", "put", str(tmp_path / "absent")]) == 2
    assert "Linux x86_64" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_v1_writes_are_rejected_even_when_legacy_default_is_patched(tmp_path, monkeypatch, capsys):
    source = _v1_fixture(tmp_path / "legacy")
    (source / "operator-link").symlink_to("runs")
    store = StateStore(source)
    before = _tree_snapshot(source)
    monkeypatch.setenv("MOLT_KERNEL_BACKEND", "v1")
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")
    commands = [
        ["commit", "--manifest", "unused", "--request-id", "unused", "--at", TS],
        ["recover", "--state", str(source)],
        ["object", "put", str(source / "unused")],
        ["manifest", "create", str(source / "unused")],
        ["checkpoint", "export", "--state", str(source), "--out", str(source / "unused"),
         "--created-at", TS],
    ]
    for command in commands:
        assert main(command) == 2
        assert "MOLT_KERNEL_BACKEND=v1 is retired" in capsys.readouterr().err
        assert _tree_snapshot(source) == before
    for mutation in (
        store.ensure, store.recover,
        lambda: Ledger(source).append("owner", {"cost_usd": 0}),
        lambda: EventLog(source).append(make_event(scope="search", event_type="run.started",
                                                   payload={"genome_id": "g", "task_id": "t"})),
        lambda: atomic_write_text(source / "runs" / "new.json", "{}"),
    ):
        with pytest.raises(PermissionError):
            mutation()
        assert _tree_snapshot(source) == before


def test_shared_write_primitives_reject_full_v1_layout(tmp_path, monkeypatch):
    root = _v1_fixture(tmp_path / "legacy", full=True)
    before = _tree_snapshot(root)
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")

    def lock():
        with exclusive_lock(root / "new.lock"):
            pass

    for mutation in (
        lambda: atomic_write_bytes(root / "new.bin", b"payload"),
        lambda: atomic_write_text(root / "new.txt", "payload"),
        lambda: append_line(root / "runs" / "new.jsonl", "{}\n"),
        lock,
    ):
        with pytest.raises(PermissionError, match="v1 state is read-only"):
            mutation()
        assert _tree_snapshot(root) == before


def test_state_store_ensure_rejects_empty_root(tmp_path, monkeypatch):
    root = tmp_path / "empty"
    root.mkdir()
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")
    with pytest.raises(PermissionError, match="v1 state is read-only"):
        StateStore(root).ensure()
    assert list(root.iterdir()) == []


def test_partial_layout_with_current_json_allows_writes(tmp_path, monkeypatch):
    root = tmp_path / "project"
    for name in ("archive", "snapshots", "runs"):
        (root / name).mkdir(parents=True)
    (root / "current.json").write_text("{}")
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")
    atomic_write_bytes(root / "note.bin", b"ok")
    atomic_write_text(root / "note.txt", "ok")
    append_line(root / "runs" / "log.jsonl", "entry\n")
    with exclusive_lock(root / "lock") as fd:
        os.write(fd, b"held")
    assert (root / "note.bin").read_bytes() == b"ok"
    assert (root / "note.txt").read_text() == "ok"
    assert (root / "runs" / "log.jsonl").read_text() == "entry\n"


@pytest.mark.parametrize("kind", ["file", "symlink", "dangling-symlink"])
def test_non_directory_signature_entry_allows_writes(tmp_path, monkeypatch, kind):
    root = tmp_path / "project"
    for name in V1_SIGNATURE[1:]:
        (root / name).mkdir(parents=True)
    if kind == "file":
        (root / "runs").write_text("not a directory")
    elif kind == "symlink":
        (root / "runs").symlink_to(root / "genomes")
    else:
        (root / "runs").symlink_to(root / "missing")
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")
    atomic_write_text(root / "note.txt", "ok")
    assert (root / "note.txt").read_text() == "ok"


def test_alias_into_v1_root_is_rejected(tmp_path, monkeypatch):
    root = _v1_fixture(tmp_path / "legacy", full=True)
    alias = tmp_path / "alias"
    alias.symlink_to(root)
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")
    with pytest.raises(PermissionError, match="v1 state is read-only"):
        atomic_write_text(alias / "note.txt", "blocked")
    assert not (root / "note.txt").exists()


def test_final_symlink_out_of_v1_root_is_rejected(tmp_path, monkeypatch):
    root = _v1_fixture(tmp_path / "legacy", full=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "note.txt").symlink_to(outside / "target.txt")
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")
    with pytest.raises(PermissionError, match="v1 state is read-only"):
        atomic_write_text(root / "note.txt", "blocked")
    assert not (outside / "target.txt").exists()
    assert (root / "note.txt").is_symlink()


def test_external_parent_alias_with_in_root_link_is_rejected(tmp_path, monkeypatch):
    root = _v1_fixture(tmp_path / "legacy", full=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "state").symlink_to(root)
    (root / "note.txt").symlink_to(outside / "target.txt")
    monkeypatch.setattr(write_policy, "DEFAULT_BACKEND", "kernel")
    with pytest.raises(PermissionError, match="v1 state is read-only"):
        atomic_write_text(outside / "state" / "note.txt", "blocked")
    assert not (outside / "target.txt").exists()


def test_generic_cli_real_socket_transactions(tmp_path, monkeypatch, capsys):
    binary = _binary()
    state = tmp_path / "kernel"
    _run(binary, "init", "--state", state)
    monkeypatch.setenv("MOLT_KERNEL_BACKEND", "kernel")
    payload = tmp_path / "synthetic.json"
    payload.write_bytes(b'{"provenance":"synthetic","value":1}')
    with _server(binary, state) as socket:
        monkeypatch.setenv("MOLT_KERNEL_SOCKET", socket)
        assert main(["current"]) == 0
        assert json.loads(capsys.readouterr().out) is None
        assert main(["object", "put", str(payload)]) == 0
        digest = json.loads(capsys.readouterr().out)["hash"]
        roots = tmp_path / "roots.json"
        _write(roots, {"workspace": {"synthetic.json": {
            "type": "file", "mode": 0o600, "size": payload.stat().st_size, "sha256": digest,
        }}})
        assert main(["manifest", "create", str(roots)]) == 0
        manifest = json.loads(capsys.readouterr().out)["hash"]
        assert main(["manifest", "get", manifest]) == 0
        assert json.loads(capsys.readouterr().out)["roots"] == json.loads(roots.read_text())
        command = ["commit", "--manifest", manifest, "--request-id", "cli-synthetic", "--at", TS]
        assert main(command) == 0
        first = json.loads(capsys.readouterr().out)
        assert first["generation"] == 1
        assert main(command) == 0
        assert json.loads(capsys.readouterr().out) == first
        assert main(command[:-1] + ["2026-11-19T00:00:01Z"]) == 1
        error = capsys.readouterr().err
        assert "request_conflict" in error and "outcome unknown" not in error
        assert main(["inspect"]) == 0
        assert json.loads(capsys.readouterr().out)["current"] == first
        assert main(["request-status", "cli-synthetic"]) == 0
        assert json.loads(capsys.readouterr().out) == {"status": "committed", "result": first}
        assert main(["request-status", "never-submitted"]) == 0
        assert json.loads(capsys.readouterr().out) == {
            "status": "not_found", "retry_with_same_request_id": True,
        }
        output = tmp_path / "download.json"
        assert main(["object", "get", digest, "--out", str(output)]) == 0
        assert output.read_bytes() == payload.read_bytes()
        capsys.readouterr()
        output.write_bytes(b"preserve")
        assert main(["object", "get", digest, "--out", str(output)]) == 1
        assert output.read_bytes() == b"preserve"
        capsys.readouterr()
        assert main(["audit"]) == 0
        assert json.loads(capsys.readouterr().out)["ok"] is True
    with _server(binary, state) as socket:
        assert main(["--socket", socket, "request-status", "cli-synthetic"]) == 0
        assert json.loads(capsys.readouterr().out)["result"] == first
        assert main(["--socket", socket, *command]) == 0
        assert json.loads(capsys.readouterr().out) == first


def test_cli_rejects_legacy_arguments_before_socket_or_state_access(tmp_path, monkeypatch, capsys):
    source = tmp_path / "legacy"
    build_compatibility_fixture(source)
    before = _tree_snapshot(source)
    monkeypatch.delenv("MOLT_KERNEL_BACKEND", raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("retired entry point attempted kernel access")

    monkeypatch.setattr("molt.cli.KernelClient", forbidden)
    monkeypatch.setattr("molt.cli._kernel_local", forbidden)
    for command in (
        ["audit", "--state", str(source), "--scenario", "synthetic"],
        ["audit", "--state", str(source), "--shell", "synthetic"],
        ["migrate", "--state", str(source)],
        ["migrate", "--state", str(source), "--apply", "--migration-id", "legacy"],
        ["schema", "validate", "--all"],
    ):
        with pytest.raises(SystemExit) as rejected:
            main(command)
        assert rejected.value.code == 2
        assert capsys.readouterr().err
        assert _tree_snapshot(source) == before


def test_cli_lost_commit_response_requires_original_id(tmp_path, monkeypatch, capsys):
    from test_kernel_transactions import _manifest

    binary = _binary()
    state = tmp_path / "kernel"
    _run(binary, "init", "--state", state)
    monkeypatch.setenv("MOLT_KERNEL_BACKEND", "kernel")
    original_call = KernelClient.call
    with _server(binary, state) as socket:
        monkeypatch.setenv("MOLT_KERNEL_SOCKET", socket)
        with KernelClient(socket) as client:
            manifest, _ = _manifest(client, b'{"provenance":"synthetic"}')

        def lose_response(self, method, params=None):
            result = original_call(self, method, params)
            if method == "generation.commit":
                raise ConnectionError("synthetic response loss after durable commit")
            return result

        command = ["commit", "--manifest", manifest, "--request-id", "lost-cli", "--at", TS]
        monkeypatch.setattr(KernelClient, "call", lose_response)
        assert main(command) == 1
        error = capsys.readouterr().err
        assert "outcome unknown" in error and "request-status 'lost-cli'" in error
        blind_retry = ["commit", "--manifest", manifest, "--request-id", "new-cli-id", "--at", TS]
        monkeypatch.setattr(KernelClient, "call", original_call)
    with _server(binary, state) as socket:
        monkeypatch.setenv("MOLT_KERNEL_SOCKET", socket)
        assert main(["request-status", "lost-cli"]) == 0
        status = json.loads(capsys.readouterr().out)
        assert status["status"] == "committed" and status["result"]["generation"] == 1
        assert main(blind_retry) == 1
        assert "request_conflict" in capsys.readouterr().err
        audit = _run(binary, "audit", "--state", state)
        assert json.loads(audit.stdout)["log_seq"] == 1
        assert main(command) == 0
        assert json.loads(capsys.readouterr().out) == status["result"]


def test_cli_loads_without_competition_modules(tmp_path):
    import subprocess
    import sys

    import molt

    # An isolated interpreter makes cached imports unable to mask dependencies.
    code = '''
import importlib.abc
import sys
sys.path.insert(0, sys.argv[1])
class RejectCompetition(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {"molt.demo", "molt.engine", "shells"} or fullname.startswith(("molt.adapters", "shells.")):
            raise AssertionError("retired dependency: " + fullname)
sys.meta_path.insert(0, RejectCompetition())
from molt.cli import build_parser, main
commands = build_parser()._subparsers._group_actions[0].choices
for name in ("demo", "search", "propose", "calibrate", "genome", "scenario", "gate", "adopt", "revert"):
    assert name not in commands, name
assert main([]) == 0
'''
    result = subprocess.run([sys.executable, "-I", "-c", code, str(Path(molt.__file__).resolve().parent.parent)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
