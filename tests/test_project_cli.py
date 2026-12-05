from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _manifest, _server
from test_version_cli import _cli

from molt.cli import main
from molt.kernel_client import KernelClient
from molt.versioning import VersionSandbox

pytestmark = pytest.mark.integration

_TRACE_RUNNER = """\
import json
import os
import sys

from molt.kernel_client import KernelClient

calls = []
original = KernelClient.call


def traced(self, method, params=None):
    calls.append(method)
    return original(self, method, params)


KernelClient.call = traced

from molt.cli import main

code = 1
try:
    code = main(sys.argv[1:])
finally:
    with open(os.environ["MOLT_TRACE_FILE"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": sys.argv[1:], "calls": calls}) + "\\n")
sys.exit(code)
"""


def _trace_wrapper(root: Path) -> Path:
    """Build a public-CLI shim that records KernelClient.call method names.

    The shim runs the real CLI and the real kernel; it only observes the
    method names dispatched by each invocation and appends one JSON line per
    process. It does not synthesize results.
    """
    tracer = root / "molt-trace.py"
    tracer.write_text(_TRACE_RUNNER)
    wrapper = root / "molt-trace"
    wrapper.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(tracer))} "$@"\n'
    )
    wrapper.chmod(0o700)
    return wrapper


def _trace_records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _traced_run(wrapper: Path, trace: Path, *args, expected: int = 0, env=None):
    environment = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "MOLT_TRACE_FILE": str(trace),
    }
    if env:
        environment.update({key: str(value) for key, value in env.items()})
    process = subprocess.run(
        [str(wrapper), *map(str, args)],
        capture_output=True, text=True, timeout=30, env=environment,
    )
    assert process.returncode == expected, process.stderr
    return process


def _cut_project_save_before_broker(monkeypatch, config: Path, reason: str) -> dict:
    original_save = VersionSandbox._save
    intercepted = []

    def cut(self, journal):
        if not intercepted:
            intercepted.append(dict(journal))
            raise KeyboardInterrupt("synthetic cut after the project pending, before the broker intent")
        return original_save(self, journal)

    with monkeypatch.context() as patch:
        patch.setattr(VersionSandbox, "_save", cut)
        with pytest.raises(KeyboardInterrupt):
            main(["project", "--config", str(config), "save", "--reason", reason])
    assert len(intercepted) == 1
    return intercepted[0]


def _cut_project_save_before_dispatch(monkeypatch, config: Path, reason: str) -> dict:
    original_commit = VersionSandbox._commit
    intercepted = []

    def cut(self, client, journal):
        if not intercepted:
            intercepted.append(dict(journal))
            raise KeyboardInterrupt("synthetic cut after the broker intent, before generation.commit")
        return original_commit(self, client, journal)

    with monkeypatch.context() as patch:
        patch.setattr(VersionSandbox, "_commit", cut)
        with pytest.raises(KeyboardInterrupt):
            main(["project", "--config", str(config), "save", "--reason", reason])
    assert len(intercepted) == 1
    return intercepted[0]


def _wait_for(predicate, *processes, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "synthetic readiness timed out"
        for process in processes:
            assert process.poll() is None, "synthetic process exited before readiness"
        time.sleep(0.01)


def _wait_ping(kernel: Path, state: Path, *processes) -> None:
    _wait_for(
        lambda: subprocess.run(
            [kernel, "ping", "--socket", state / "kernel.sock"],
            capture_output=True, timeout=1,
        ).returncode == 0,
        *processes,
    )


def _wait_marker(marker: Path, expected: str, *processes) -> None:
    def ready() -> bool:
        if not marker.exists():
            return False
        try:
            return marker.read_text().strip() == expected
        except OSError:
            return False

    _wait_for(ready, *processes)


def _project(config, *args, expected=0):
    process = subprocess.run(
        [sys.executable, "-m", "molt", "project", "--config", config, *map(str, args)],
        capture_output=True, text=True, timeout=15,
    )
    assert process.returncode == expected, process.stderr
    return process.stderr if expected else json.loads(process.stdout)


def _setup(root, kernel):
    workspace = root / "v"
    _cli(workspace, "init", "--kernel", kernel, "--synthetic")
    for name in ("edit", "export"):
        (root / name).mkdir(mode=0o700)
    config = root / "project.json"
    config.write_text(json.dumps({
        "workspace": "v", "edits": "edit", "exports": "export",
        "files": ["opencode.json", ".opencode/agents/demo.md"],
    }))
    return workspace, config


def test_project_workflow_preserves_dirty_edits_and_pins(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        first = _project(config, "begin")
        edit = Path(first["edit"]) / "opencode.json"
        assert first["generation"] == 0 and first["head"] is None
        assert _project(config, "save", "--reason", "empty")["changed"] is False
        edit.write_text("first")
        assert _project(config, "preview")["changes"] == [{"path": edit.name, "operation": "add"}]
        initial = _project(config, "save", "--reason", "initial")
        pinned = Path(_project(config, "read-tree")["tree"]) / edit.name
        assert not pinned.stat().st_mode & 0o222
        assert _project(config, "save", "--reason", "unchanged")["changed"] is False
        _cli(workspace, "branch", "trial", initial["snapshot"], "--expect-generation", 1)

        fresh = _project(config, "begin")
        edit = Path(fresh["edit"]) / edit.name
        edit.write_text("second")
        assert "未保存" in _project(config, "switch", "trial", expected=3)
        assert "未保存" in _project(config, "begin", expected=3)
        assert _project(config, "preview")["changes"] == [{"path": edit.name, "operation": "modify"}]
        second = _project(config, "save", "--reason", "second", "--reason-source", "test")
        evidence = _cli(workspace, "audit", second["event"])["evidence"]
        assert evidence["reason"] == {"text": "second", "source": "test"}
        newer = Path(_project(config, "read-tree")["tree"]) / edit.name
        _project(config, "switch", "trial")
        switched = Path(_project(config, "read-tree")["tree"]) / edit.name
        assert switched.read_text() == pinned.read_text() == "first"
        assert newer.read_text() == edit.read_text() == "second"

        edit.write_text("uncommitted")
        assert "stale generation" in _project(config, "save", "--reason", "stale", expected=3)
        assert edit.read_text() == "uncommitted"
        trial = _project(config, "begin", "--branch", "trial", "--keep-old")
        assert trial["previous_edit"] == str(edit.parent)
        assert (Path(trial["edit"]) / edit.name).read_text() == "first"
        assert edit.read_text() == "uncommitted"
        _project(config, "rollback", second["snapshot"])
        rolled_back = Path(_project(config, "read-tree")["tree"]) / edit.name
        assert rolled_back.read_text() == "second"
        assert pinned.read_text() == "first"
        assert "不支持" in _project(config, "opencode", "--", "run", "--server=example", expected=2)


def test_generic_reader_pins_three_files_and_audits_after_restore(tmp_path):
    kernel = _binary()
    original = tmp_path / "original"
    original.mkdir()
    workspace, config = _setup(original, kernel)
    files = ("config.json", "prompt.txt", "tools.json")
    config.write_text(json.dumps(json.loads(config.read_text()) | {"files": files}))
    versions = [
        dict(zip(files, (b'{"mode":"short"}\n', b"A prompt\n", b'{"tools":["echo"]}\n'), strict=True)),
        dict(zip(files, (b'{"mode":"full"}\n', b"B prompt\n", b'{"tools":["echo","count"]}\n'), strict=True)),
    ]

    def read(pin):
        return {name: (Path(pin["tree"]) / name).read_bytes() for name in files}

    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"])
        receipts = []
        for content, reason in zip(versions, ("baseline", "enable counting"), strict=True):
            for name, value in content.items():
                (edit / name).write_bytes(value)
            receipts.append(_project(config, "save", "--reason", reason, "--reason-source", "synthetic-reader"))
        a, b = receipts
        pinned_b = _project(config, "read-tree")
        assert pinned_b["snapshot"] == b["snapshot"]
        _project(config, "rollback", a["snapshot"])
        pinned_a = _project(config, "read-tree")
        assert pinned_a["snapshot"] == a["snapshot"]
        assert read(pinned_b) == versions[1]
        assert read(pinned_a) == versions[0]
        audited = _cli(workspace, "audit", b["event"])
        assert audited["evidence"]["reason"] == {"text": "enable counting", "source": "synthetic-reader"}
        (edit / "prompt.txt").write_bytes(b"unsaved draft\n")

    backup = tmp_path / "backup"
    original.rename(backup)
    assert not original.exists()
    restored = tmp_path / "restored"
    shutil.copytree(backup, restored, ignore=shutil.ignore_patterns("kernel.sock"))
    restored_workspace, restored_config = restored / "v", restored / "project.json"
    session = restored_workspace / "project-session.json"
    before = session.read_bytes()
    with _server(kernel, restored_workspace / "state"):
        assert "项目配置与已有编辑会话不符" in _project(restored_config, "preview", expected=2)
        assert session.read_bytes() == before
        assert _cli(restored_workspace, "audit", b["event"]) == audited
        retained_edit = restored / edit.relative_to(original) / "prompt.txt"
        assert retained_edit.read_bytes() == b"unsaved draft\n"
        retained_export = restored / Path(pinned_b["tree"]).relative_to(original)
        assert read({"tree": retained_export}) == versions[1]

    # Make a fresh project binding on a working copy. Keep the complete backup.
    working = tmp_path / "working"
    shutil.copytree(restored, working, ignore=shutil.ignore_patterns("kernel.sock", "project-session.json"))
    with _server(kernel, working / "v" / "state"):
        current = _project(working / "project.json", "read-tree")
        assert current["snapshot"] == a["snapshot"] and read(current) == versions[0]
        fresh = Path(_project(working / "project.json", "begin")["edit"])
        (fresh / "prompt.txt").write_bytes(retained_edit.read_bytes())
        assert _project(working / "project.json", "preview")["changes"] == [
            {"path": "prompt.txt", "operation": "modify"},
        ]
    assert (backup / "v" / "project-session.json").read_bytes() == before


def test_project_recovers_lost_reply_with_release_kernel(tmp_path, monkeypatch, capsys):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_bytes(b"captured")
        call = KernelClient.call
        observed = []

        def lose_reply(client, method, params=None):
            result = call(client, method, params)
            if method == "generation.commit":
                observed.append(params["request_id"])
                raise ConnectionResetError("synthetic lost commit reply")
            return result

        with monkeypatch.context() as patch:
            patch.setattr(KernelClient, "call", lose_reply)
            assert main(["project", "--config", str(config), "save", "--reason", "retained reason"]) == 4
        request_id, = observed
        assert request_id in capsys.readouterr().err
        receipt = _project(config, "recover")
        assert receipt["request_id"] == request_id
        assert receipt["status"] == "committed"
        assert _cli(workspace, "request-status", request_id)["result"] == receipt["current"]
        assert len(_cli(workspace, "history")) == 1
        assert _cli(workspace, "audit", receipt["event"])["evidence"]["reason"]["text"] == "retained reason"


@pytest.mark.parametrize("point", ["log.fsynced", "head.durable"])
@pytest.mark.parametrize("relocate", [False, True], ids=["same-path", "old-path-unavailable"])
def test_project_recovers_exact_request_and_retains_later_edits(tmp_path, point, relocate):
    kernel = _binary()
    original = tmp_path / "original"
    original.mkdir()
    workspace, config = _setup(original, kernel)
    state = workspace / "state"
    marker = tmp_path / "pause"
    env = {**os.environ, "MOLT_KERNEL_PAUSE_AT": point, "MOLT_KERNEL_PAUSE_MARKER": str(marker)}

    with subprocess.Popen(
        [kernel, "serve", "--state", state], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as server, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            deadline = time.monotonic() + 5
            while subprocess.run(
                [kernel, "ping", "--socket", state / "kernel.sock"], capture_output=True, timeout=1,
            ).returncode:
                assert server.poll() is None and time.monotonic() < deadline
                time.sleep(.02)
            edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
            edit.write_text("captured")
            save = pool.submit(_project, config, "save", "--reason", "durable", expected=4)
            while not marker.exists():
                assert not save.done() and time.monotonic() < deadline
                time.sleep(.01)
            session = json.loads((workspace / "project-session.json").read_text())
            request_id = session["pending"]["request_id"]
            broker = json.loads((workspace / "broker.json").read_text())
            assert broker["pending"]["params"]["request_id"] == request_id
        finally:
            server.kill()
            server.wait(timeout=5)
        assert request_id in save.result(timeout=5)

    edit.write_text("edited during recovery")
    agent = edit.parent / ".opencode/agents/demo.md"
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text("edited agent during recovery")
    if relocate:
        backup = tmp_path / "backup"
        original.rename(backup)
        restored = tmp_path / "restored"
        shutil.copytree(backup, restored, ignore=shutil.ignore_patterns("kernel.sock"))
        workspace = restored / "v"
        config = restored / "project.json"
        saved_session = (workspace / "project-session.json").read_bytes()
        saved_intent = (workspace / "broker.json").read_bytes()
        assert not original.exists()
        with _server(kernel, workspace / "state"):
            assert "项目配置与已有编辑会话不符" in _project(config, "recover", expected=2)
            assert (workspace / "project-session.json").read_bytes() == saved_session
            assert (workspace / "broker.json").read_bytes() == saved_intent
            committed = _cli(workspace, "recover")
            assert _cli(workspace, "request-status", request_id)["result"] == committed
            assert _cli(workspace, "recover") == committed
            assert len(_cli(workspace, "history")) == 1
            evidence = _cli(workspace, "audit", session["pending"]["event"])["evidence"]
            assert evidence["reason"]["text"] == "durable"
        working = tmp_path / "working"
        shutil.copytree(restored, working, ignore=shutil.ignore_patterns("kernel.sock", "project-session.json"))
        with _server(kernel, working / "v" / "state"):
            new_config = working / "project.json"
            pinned = Path(_project(new_config, "read-tree")["tree"]) / edit.name
            assert pinned.read_text() == "captured"
            copied_edit = backup / edit.relative_to(original)
            copied_agent = backup / agent.relative_to(original)
            fresh_dir = Path(_project(new_config, "begin")["edit"])
            fresh = fresh_dir / edit.name
            fresh.write_bytes(copied_edit.read_bytes())
            fresh_agent = fresh_dir / agent.relative_to(edit.parent)
            fresh_agent.parent.mkdir(parents=True, exist_ok=True)
            fresh_agent.write_bytes(copied_agent.read_bytes())
            assert _project(new_config, "preview")["changes"] == [
                {"path": ".opencode/agents/demo.md", "operation": "add"},
                {"path": edit.name, "operation": "modify"},
            ]
            assert copied_edit.read_text() == "edited during recovery"
            assert copied_agent.read_text() == "edited agent during recovery"
        assert (backup / "v" / "broker.json").read_bytes() == saved_intent
        assert (backup / "v" / "project-session.json").read_bytes() == saved_session
        return

    with _server(kernel, state):
        assert request_id in _project(config, "save", "--reason", "retry", expected=4)
        recovery = _project(config, "recover")
        assert recovery["request_id"] == request_id
        assert recovery["status"] == "committed"
        assert _cli(workspace, "request-status", request_id)["result"] == recovery["current"]
        assert _project(config, "preview")["changes"] == [
            {"path": ".opencode/agents/demo.md", "operation": "add"},
            {"path": edit.name, "operation": "modify"},
        ]
        tree = Path(_project(config, "read-tree")["tree"])
        assert (tree / edit.name).read_text() == "captured"
        assert edit.read_text() == "edited during recovery"
        assert agent.read_text() == "edited agent during recovery"
        assert _project(config, "recover")["current"]["generation"] == 1
        assert len(_cli(workspace, "history")) == 1


def _candidate_preflight(preserved: dict, candidate: dict) -> str:
    """Caller-side comparison documented for same-ID replay, not a kernel check."""
    if candidate["request_id"] != preserved["request_id"]:
        return "new request ID; not a replay"
    if candidate != preserved:
        return "refuse: same request ID with changed parameters"
    return "replay with the original parameters"


def test_replay_preflight_not_found_rejects_same_id_changed_params(tmp_path, monkeypatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_text("captured")
        _cut_project_save_before_dispatch(monkeypatch, config, "original")
        broker_path = workspace / "broker.json"
        broker_before = broker_path.read_bytes()
        original = dict(json.loads(broker_before)["pending"]["params"])
        preserved = tmp_path / "caller-original-params.json"
        preserved.write_text(json.dumps(original))
        request_id = original["request_id"]

        trace = tmp_path / "trace.jsonl"
        wrapper = _trace_wrapper(tmp_path)
        query = _traced_run(
            wrapper, trace, "version", "--workspace", workspace, "request-status", request_id,
        )
        assert json.loads(query.stdout) == {
            "status": "not_found", "retry_with_same_request_id": True,
        }

        with KernelClient(str(workspace / "state" / "kernel.sock")) as client:
            manifest, _ = _manifest(client, b'{"provenance":"synthetic","candidate":1}\n')
        candidate = {
            **original,
            "manifest_hash": manifest,
            "ts": datetime.now(UTC).isoformat(),
        }
        decision = _candidate_preflight(json.loads(preserved.read_text()), candidate)
        assert decision == "refuse: same request ID with changed parameters"
        # Caller preflight stopped before replay: no kernel conflict, no new commit.
        assert broker_path.read_bytes() == broker_before
        assert json.loads(broker_before)["pending"]["params"]["request_id"] == request_id
        assert _cli(workspace, "history") == []
        assert _cli(workspace, "status")["generation"] == 0
        assert _cli(workspace, "request-status", request_id) == {
            "status": "not_found", "retry_with_same_request_id": True,
        }
        records = _trace_records(trace)
        assert len(records) == 1
        assert "generation.commit" not in records[0]["calls"]
        assert "request_conflict" not in query.stderr


def test_project_recover_not_found_without_broker_intent(tmp_path, monkeypatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_text("captured")
        _cut_project_save_before_broker(monkeypatch, config, "cut before broker intent")
        session_path = workspace / "project-session.json"
        session = json.loads(session_path.read_text())
        request_id = session["pending"]["request_id"]
        broker_path = workspace / "broker.json"
        broker_before = broker_path.read_bytes()
        assert "pending" not in json.loads(broker_before)

        trace = tmp_path / "trace.jsonl"
        wrapper = _trace_wrapper(tmp_path)
        result = _traced_run(wrapper, trace, "project", "--config", config, "recover")
        assert json.loads(result.stdout) == {"request_id": request_id, "status": "not_found"}
        assert "pending" not in json.loads(session_path.read_text())
        assert broker_path.read_bytes() == broker_before
        assert _cli(workspace, "history") == []
        assert _cli(workspace, "status")["generation"] == 0
        assert _cli(workspace, "request-status", request_id) == {
            "status": "not_found", "retry_with_same_request_id": True,
        }
        records = _trace_records(trace)
        assert len(records) == 1
        assert records[0]["calls"].count("generation.commit") == 0
        # No auto-save: the edit directory keeps the captured bytes.
        assert edit.read_text() == "captured"


def test_project_recover_not_found_with_mismatched_broker_intent(tmp_path, monkeypatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    with _server(kernel, workspace / "state"):
        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_text("captured")
        _cut_project_save_before_broker(monkeypatch, config, "interrupted A")
        session_path = workspace / "project-session.json"
        session = json.loads(session_path.read_text())
        request_a = session["pending"]["request_id"]

        config_file = tmp_path / "echo-config.json"
        config_file.write_text(json.dumps({"reply_format": "plain"}))
        tool_file = tmp_path / "echo-tool.json"
        tool_file.write_text(json.dumps({"tool": "echo", "output_format": "plain"}))
        original_commit = VersionSandbox._commit
        intercepted = []

        def cut_commit(self, client, journal):
            if not intercepted:
                intercepted.append(dict(journal))
                raise KeyboardInterrupt("synthetic cut after B broker intent")
            return original_commit(self, client, journal)

        with monkeypatch.context() as patch:
            patch.setattr(VersionSandbox, "_commit", cut_commit)
            with pytest.raises(KeyboardInterrupt):
                main([
                    "version", "--workspace", str(workspace), "commit",
                    "--config", str(config_file), "--tool", str(tool_file),
                    "--expect-generation", "0",
                ])
        assert len(intercepted) == 1
        broker_path = workspace / "broker.json"
        broker_before = broker_path.read_bytes()
        broker = json.loads(broker_before)
        request_b = broker["pending"]["params"]["request_id"]
        assert request_a != request_b
        assert json.loads(session_path.read_text())["pending"]["request_id"] == request_a

        trace = tmp_path / "trace.jsonl"
        wrapper = _trace_wrapper(tmp_path)
        result = _traced_run(wrapper, trace, "project", "--config", config, "recover")
        assert json.loads(result.stdout) == {"request_id": request_a, "status": "not_found"}
        assert "pending" not in json.loads(session_path.read_text())
        # The unrelated B intent is byte-identical; no fall-through recovered it.
        assert broker_path.read_bytes() == broker_before
        assert json.loads(broker_path.read_text())["pending"]["params"]["request_id"] == request_b
        assert _cli(workspace, "history") == []
        records = _trace_records(trace)
        assert len(records) == 1
        assert "generation.commit" not in records[0]["calls"]
        assert edit.read_text() == "captured"


def test_project_recover_not_found_refuses_advanced_base(tmp_path, monkeypatch):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    state = workspace / "state"
    with _server(kernel, state):
        # Confirm G1 before staging A against it.
        first = Path(_project(config, "begin")["edit"]) / "opencode.json"
        first.write_text("G1")
        g1 = _project(config, "save", "--reason", "confirmed G1")
        assert g1["changed"] is True
        assert g1["current"]["generation"] == 1

        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_text("staged A")
        _cut_project_save_before_dispatch(monkeypatch, config, "interrupted A")
        session_path = workspace / "project-session.json"
        broker_path = workspace / "broker.json"
        session_before = session_path.read_bytes()
        broker_before = broker_path.read_bytes()
        broker_intent = json.loads(broker_before)["pending"]
        request_a = broker_intent["params"]["request_id"]
        assert broker_intent["expected"] == g1["current"]

        request_g2 = "generic-g2"
        ts_g2 = datetime.now(UTC).isoformat()
        environment = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "MOLT_KERNEL_SOCKET": str(state / "kernel.sock"),
        }
        g2 = subprocess.run(
            [
                sys.executable, "-m", "molt", "commit",
                "--manifest", g1["current"]["manifest_hash"],
                "--request-id", request_g2, "--at", ts_g2,
            ],
            capture_output=True, text=True, timeout=15, env=environment,
        )
        assert g2.returncode == 0, g2.stderr
        g2_receipt = json.loads(g2.stdout)
        assert g2_receipt["generation"] == 2

        # Pre-recovery: the skipped G1 request is not found and G2 is confirmed.
        with KernelClient(str(state / "kernel.sock")) as client:
            confirmed_before = client.current()
            assert confirmed_before == g2_receipt
            assert client.request_status(request_a) == {
                "status": "not_found", "retry_with_same_request_id": True,
            }
            g2_status_before = client.request_status(request_g2)
            assert g2_status_before == {"status": "committed", "result": g2_receipt}

        trace = tmp_path / "trace.jsonl"
        wrapper = _trace_wrapper(tmp_path)
        result = _traced_run(wrapper, trace, "project", "--config", config, "recover", expected=4)
        assert "stale base" in result.stderr
        assert "intent retained" in result.stderr
        assert session_path.read_bytes() == session_before
        assert broker_path.read_bytes() == broker_before
        assert json.loads(broker_before)["pending"]["params"]["request_id"] == request_a
        records = _trace_records(trace)
        assert len(records) == 1
        assert "generation.commit" not in records[0]["calls"]

        # Recovery did not advance or rewrite the confirmed G2 history.
        with KernelClient(str(state / "kernel.sock")) as client:
            assert client.current() == confirmed_before == g2_receipt
            assert client.request_status(request_g2) == g2_status_before
            assert client.request_status(request_a) == {
                "status": "not_found", "retry_with_same_request_id": True,
            }
        assert edit.read_text() == "staged A"

    audit = json.loads(subprocess.run(
        [kernel, "audit", "--state", state], check=True, capture_output=True, text=True, timeout=15,
    ).stdout)
    assert audit["generation"] == 2
    assert audit["log_seq"] == 2
    assert audit["current"] == g2_receipt


def test_project_recovery_interrupted_at_current_durable(tmp_path):
    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    state = workspace / "state"
    head_marker = tmp_path / "head.durable.marker"
    current_marker = tmp_path / "current.durable.marker"
    save = None

    env1 = {
        **os.environ,
        "MOLT_KERNEL_PAUSE_AT": "head.durable",
        "MOLT_KERNEL_PAUSE_MARKER": str(head_marker),
    }
    server = subprocess.Popen(
        [kernel, "serve", "--state", state], env=env1,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        _wait_ping(kernel, state, server)
        edit = Path(_project(config, "begin")["edit"]) / "opencode.json"
        edit.write_text("captured")
        save = subprocess.Popen(
            [
                sys.executable, "-m", "molt", "project", "--config", str(config),
                "save", "--reason", "durable",
            ],
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        _wait_marker(head_marker, "head.durable", save, server)
        session = json.loads((workspace / "project-session.json").read_text())
        request_id = session["pending"]["request_id"]
        broker = json.loads((workspace / "broker.json").read_text())
        assert broker["pending"]["params"]["request_id"] == request_id
    finally:
        if save is not None:
            save.kill()
            save.wait(timeout=5)
        server.kill()
        server.wait(timeout=5)
    assert head_marker.read_text().strip() == "head.durable"

    # Pre-recovery snapshot before any recovery-capable call: the durable HEAD
    # exists, the journal remains, and the visible current pointer was not replaced.
    head = json.loads((state / "log" / "HEAD").read_text())
    assert head["seq"] == 1
    segment = (state / "log" / "0000000000000001.seg").read_text()
    assert len(segment.splitlines()) == 1
    journal = json.loads((state / "tx" / "journal.json").read_text())
    assert journal["request_id"] == request_id
    assert not (state / "refs" / "current.json").exists()

    # Later edits made after the interrupted save must survive recovery.
    edit.write_text("edited during recovery")

    # Dead socket only: a liveness probe, no project/version recovery calls.
    with pytest.raises(OSError):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            probe.connect(str(state / "kernel.sock"))

    env2 = {
        **os.environ,
        "MOLT_KERNEL_PAUSE_AT": "current.durable",
        "MOLT_KERNEL_PAUSE_MARKER": str(current_marker),
    }
    server = subprocess.Popen(
        [kernel, "serve", "--state", state], env=env2,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    recover = None
    try:
        # Handshake-only readiness: ping never runs kernel recovery.
        _wait_ping(kernel, state, server)
        assert not current_marker.exists()
        recover = subprocess.Popen(
            [sys.executable, "-m", "molt", "project", "--config", str(config), "recover"],
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        _wait_marker(current_marker, "current.durable", recover, server)
        assert current_marker.read_text().strip() == "current.durable"
        current = json.loads((state / "refs" / "current.json").read_text())
        assert current["generation"] == 1
        assert (state / "tx" / "journal.json").exists()
    finally:
        if recover is not None:
            recover.kill()
            recover.wait(timeout=5)
        server.kill()
        server.wait(timeout=5)

    with _server(kernel, state):
        recovery = _project(config, "recover")
        assert recovery["request_id"] == request_id
        assert recovery["status"] == "committed"
        assert recovery["current"]["generation"] == 1
        assert _cli(workspace, "request-status", request_id)["result"] == recovery["current"]
        assert _cli(workspace, "history")[0]["reason"]["text"] == "durable"
        assert len(_cli(workspace, "history")) == 1
        assert _cli(workspace, "audit", recovery["event"])["evidence"]["reason"]["text"] == "durable"
        assert not (state / "tx" / "journal.json").exists()
        assert edit.read_text() == "edited during recovery"
        assert _project(config, "preview")["changes"] == [{"path": edit.name, "operation": "modify"}]

    report = json.loads(subprocess.run(
        [kernel, "audit", "--state", state], check=True, capture_output=True, text=True, timeout=15,
    ).stdout)
    assert report["generation"] == 1
    assert report["log_seq"] == 1
    assert report["current"] == recovery["current"]
