"""Offline F02 controls; neither OpenCode nor llama is needed."""

import argparse
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from adapters.l3_support.evidence import Blocked, Evidence, Failure, digest
from adapters.l3_support.scenarios import Workspace
from adapters.opencode import orchestrator as orch
from adapters.opencode.l3 import local_model as trial
from adapters.opencode.l3 import transport as http

LEAK = "SENTINEL_SECRET_F02"


class Interrupted(BaseException):
    pass


class Clock:
    def __init__(self):
        self.now = 10.0

    def monotonic(self):
        return self.now

    def sleep(self, value):
        self.now += value


class Native(http.LocalTransport):
    def __init__(self, ev, tree, mode, clock, record):
        super().__init__(ev, None, project=tree, before_prompt=lambda: None)
        self.mode, self.clock, self.record = mode, clock, record
        self.posted = []

    def wire(self, method, suffix, body=None, *, client="adapter", deadline=None, prompt=False):
        self.ev.event("raw_native", uri=suffix, body=body, value=LEAK)
        if suffix == "/session":
            if self.mode == "session-down":
                raise Blocked(LEAK)
            if self.mode == "session-interrupt":
                raise Interrupted
            return {"id": body["id"], "model": self.selection}
        if prompt:
            if self.mode == "pre-send-down":
                raise OSError(LEAK)
            self.possible_send = True
            self.dispatches += 1
            self.posted.append(body)
            assert orch.inspect(self.record)["facts"]["dispatch"]["state"] == "sent_unknown"
            if self.mode == "send-interrupt":
                raise Interrupted
            if self.mode in {"deliver-down", "read-ack", "generic-ack"}:
                if self.mode == "deliver-down":
                    raise Blocked(LEAK)
                return {"ok": True}
            return {"type": "user", "sessionID": self.sid if self.mode != "wrong-ack" else "ses_other", "id": self.user,
                    "payload": {"text": http.LOCAL_PROMPT}}
        if self.mode in {"deliver-down", "status-down"} or (client == "independent" and self.mode == "reread-down"):
            raise Blocked(LEAK)
        if self.mode in {"generic-ack", "wrong-ack"}:
            return [{"type": "user", "id": "msg_wrong", "text": http.LOCAL_PROMPT}]
        if self.mode == "accepted-interrupt":
            raise Interrupted
        user = {"id": self.user, "type": "user", "text": http.LOCAL_PROMPT}
        if self.mode == "still-running" or (self.mode in {"slow", "read-ack"} and self.clock.now < 35):
            # Readback for acceptance can observe the user before terminal completion.
            return [user]
        if self.mode == "malformed-terminal":
            return [user, {"type": "idle", "outcome": {"outcome": "succeeded"}}]
        if self.mode == "failed":
            return [user, {"type": "idle", "outcome": "failed"}]
        assistant = {"type": "assistant", "id": "msg_exactAssistant", "time": {"completed": 60},
                     "model": dict(self.selection), "content": [{"type": "text", "text": LEAK}]}
        if self.mode == "malformed-result":
            assistant["content"] = [None, {"type": "text"}]
        if self.mode == "empty":
            assistant["content"] = [{"type": "reasoning", "text": LEAK}, {"type": "text", "text": "  "}]
        if self.mode == "partial-result":
            del assistant["time"]
        if self.mode == "bad-result-id":
            assistant["id"] = None
        malformed_read = "reread" if client == "independent" else "initial"
        if self.mode == f"part-list-{malformed_read}":
            assistant["content"][0]["type"] = []
        if self.mode == f"part-object-{malformed_read}":
            assistant["content"][0]["type"] = {}
        terminal = {"type": "idle", "outcome": "succeeded"}
        if client == "independent":
            assert orch.inspect(self.record)["outcome"] == "result_unavailable"
            if self.mode == "terminal-interrupt":
                raise Interrupted
            if self.mode == "wrong-result-id":
                assistant["id"] = "msg_otherResult"
            if self.mode == "divergent-text":
                assistant["content"][0]["text"] = "not the same bytes"
            if self.mode == "wrong-model":
                assistant["model"]["id"] = LEAK
            if self.mode == "wrong-user-read":
                user["id"] = "msg_otherUser"
            if self.mode == "divergent-terminal":
                terminal["outcome"] = "failed"
        return [user, assistant, terminal]


def prepare_fake(path):
    project = path / "pin"
    project.mkdir()
    config = trial.canonical_json(http.provider_config(12345, local=True)) + "\n"
    (project / "opencode.json").write_text(config)
    (project / "keep.txt").write_text("synthetic\n")
    return {"state_id": "sha256:" + "1" * 64, "branch": "main", "generation": 1, "head": "2" * 64,
            "snapshot": "2" * 64, "head_files": ["keep.txt", "opencode.json"], "export_path": str(project),
            "digests": orch._inventory(project)}


def test_fixed_profile_and_alias():
    config = http.provider_config(12345, local=True)
    assert set(config["providers"]) == {"local"}
    local = config["providers"]["local"]
    assert local["settings"] == {"baseURL": "http://127.0.0.1:12345/v1", "timeout": 120000, "chunkTimeout": 60000}
    assert local["models"][http.LOCAL_MODEL]["modelID"] == http.LOCAL_MODEL
    assert local["models"][http.LOCAL_MODEL]["capabilities"]["tools"] is False
    assert not trial.exact_alias({"data": [{"id": "/home/secret/" + http.LOCAL_MODEL}]})
    assert trial.exact_alias({"data": [{"id": http.LOCAL_MODEL}]})
    with pytest.raises(ValueError):
        http.provider_config("https://not-loopback", local=True)
    effective = {**config, "model": {"providerID": "local", "model": http.LOCAL_MODEL}}
    entry = {"type": "document", "path": "/project/opencode.json", "info": effective}
    trial.verify_effective([entry], config)
    with pytest.raises(Failure):
        trial.verify_effective([{**entry, "info": {**effective, "plugins": [LEAK]}}], config)
    with pytest.raises(Failure):
        trial.verify_effective([{**entry, "info": {**effective, "providers": {}}}], config)


@pytest.mark.parametrize(("mode", "expected", "dispatch", "posts", "terminal", "contradiction"), [
    ("session-down", "dispatch_not_sent", "not_sent", 0, None, False),
    ("pre-send-down", "dispatch_not_sent", "not_sent", 0, None, False),
    ("deliver-down", "dispatch_unknown", "sent_unknown", 1, None, False),
    ("wrong-ack", "dispatch_unknown", "sent_unknown", 1, None, False),
    ("generic-ack", "dispatch_unknown", "sent_unknown", 1, None, False),
    ("status-down", "execution_unknown", "accepted", 1, None, False),
    ("still-running", "execution_unknown", "accepted", 1, None, False),
    ("malformed-terminal", "execution_unknown", "accepted", 1, None, False),
    ("failed", "execution_failed", "accepted", 1, "failed", False),
    ("slow", "complete", "accepted", 1, "completed", False),
    ("read-ack", "complete", "accepted", 1, "completed", False),
    ("reread-down", "result_unavailable", "accepted", 1, "completed", False),
    ("empty", "result_unavailable", "accepted", 1, "completed", False),
    ("partial-result", "result_unavailable", "accepted", 1, "completed", False),
    ("malformed-result", "result_unavailable", "accepted", 1, "completed", False),
    ("part-list-initial", "result_unavailable", "accepted", 1, "completed", False),
    ("part-list-reread", "result_unavailable", "accepted", 1, "completed", False),
    ("part-object-initial", "result_unavailable", "accepted", 1, "completed", False),
    ("part-object-reread", "result_unavailable", "accepted", 1, "completed", False),
    ("bad-result-id", "result_unavailable", "accepted", 1, "completed", False),
    ("wrong-result-id", "result_unavailable", "accepted", 1, "completed", True),
    ("divergent-text", "result_unavailable", "accepted", 1, "completed", True),
    ("wrong-model", "result_unavailable", "accepted", 1, "completed", True),
    ("wrong-user-read", "result_unavailable", "accepted", 1, "completed", True),
    ("divergent-terminal", "result_unavailable", "accepted", 1, "completed", True),
    ("session-interrupt", "dispatch_unknown", "intent", 0, None, False),
    ("send-interrupt", "dispatch_unknown", "sent_unknown", 1, None, False),
    ("accepted-interrupt", "execution_unknown", "accepted", 1, None, False),
    ("terminal-interrupt", "result_unavailable", "accepted", 1, "completed", False),
])
def test_durable_native_dispositions(tmp_path, monkeypatch, mode, expected, dispatch, posts, terminal, contradiction):
    prepared = prepare_fake(tmp_path)
    clock = Clock()
    monkeypatch.setattr(http, "time", clock)
    record = tmp_path / "record.json"
    live = Native(Evidence(tmp_path), Path(prepared["export_path"]), mode, clock, record)
    claim = tmp_path / "attempt.claim"
    if expected == "complete":
        data = orch.execute(prepared, record, claim, live, "offline", caller_mediated=True)
        assert data["result"]["result_digest"] == digest(LEAK)
        assert 35 <= clock.now < 10 + http.TURN_SECONDS
    else:
        with pytest.raises((orch.AdapterError, Interrupted)) as error:
            orch.execute(prepared, record, claim, live, "offline", caller_mediated=True)
        if isinstance(error.value, orch.AdapterError):
            assert error.value.code == expected
    view = orch.inspect(record)
    assert view["outcome"] == expected and view["facts"]["dispatch"]["state"] == dispatch
    assert view["facts"]["result"].get("terminal") == terminal
    assert view["facts"]["evidence"]["scope"] == "caller_mediated"
    assert live.contradiction is contradiction
    assert len(live.posted) == posts
    retained = {p.name: p.read_bytes() for p in tmp_path.glob("*.claim")}
    for other in (record, tmp_path / "fresh-record.json"):
        with pytest.raises(orch.AdapterError) as blocked:
            orch.execute(prepared, other, tmp_path / "fresh.claim", live, "contender", caller_mediated=True)
        assert blocked.value.code == "dispatch_unknown"
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.claim")} == retained
    assert len(live.posted) == posts
    assert not (tmp_path / "fresh-record.json").exists()


def generation(alias=http.LOCAL_MODEL, tokens=4, *, finish="stop"):
    chunk = {"object": "chat.completion.chunk", "model": alias, "id": "chatcmpl-abc", "choices": [{"finish_reason": finish}]}
    return ("slot launch_slot_: id  0 | task 0 | processing task, is_child = 0\n"
            f"slot print_timing: id  0 | task 0 |        eval time =   789.10 ms /   {tokens} tokens\n"
            "slot      release: id  0 | task 0 | stop processing: n_tokens = 156, truncated = 0\n"
            "srv log: http: streamed chunk: " + json.dumps(chunk) + "\n")


def test_scoped_witness():
    inputs = {"isolated_sole_client": True, "accepted": True, "selected": http.LocalTransport.selection}
    assert trial.generation_witness(generation(), **inputs)["tokens_generated"] == 4
    for unavailable in ("startup warm-up: 109 tokens\n", 'GET /v1/models 200\n', generation(tokens=0),
                        generation(finish=None), generation() * 2, "\n".join(generation().split("\n")[1:])):
        with pytest.raises(Blocked):
            trial.generation_witness(unavailable, **inputs)
    for change in ({"accepted": False}, {"isolated_sole_client": False}, {"selected": {"id": LEAK}}):
        with pytest.raises(Blocked):
            trial.generation_witness(generation(), **(inputs | change))
    with pytest.raises(Failure):
        trial.generation_witness(generation(alias=LEAK), **inputs)


def assert_public(root):
    assert {p.name for p in root.iterdir()} == trial.ROSTER
    assert all(p.is_file() and LEAK not in p.read_text() for p in root.iterdir())
    assert "finalized: true" in (root / "SUMMARY.md").read_text()
    assert all(row.split()[-1] in trial.ROSTER for row in (root / "test-results.txt").read_text().splitlines())


def test_early_private_failure_is_finalized(tmp_path, monkeypatch):
    root = tmp_path / LEAK
    monkeypatch.setattr(sys, "argv", [LEAK, "--model", "/secret/" + LEAK])

    def unavailable(_root):
        raise Blocked("credential " + LEAK)

    monkeypatch.setattr(trial, "containment", unavailable)
    assert trial.main(argparse.Namespace(evidence=root)) == 3
    assert_public(root / "bundle")
    assert LEAK in (root / "private/events.jsonl").read_text()
    assert LEAK in (root / "private/invocation.json").read_text()
    assert not (root / "private/worker-entered").exists()
    assert trial.main(argparse.Namespace(evidence=root)) == 2


def test_publication_after_dispatch_and_incomplete(tmp_path, monkeypatch):
    root = tmp_path / LEAK
    private = trial.create_private(root)
    ev = Evidence(private)
    clock = Clock()
    monkeypatch.setattr(http, "time", clock)
    prepared = prepare_fake(private)
    record = private / "adapter-record.json"
    live = Native(ev, Path(prepared["export_path"]), "wrong-model", clock, record)
    report = trial.Report()

    monkeypatch.setattr(trial, "guarded_writes", lambda *_: pytest.fail("uncertain stage authorized a write"))

    def action():
        trial.execute_turn(ev, report, None, private, prepared, live, lambda: generation())
        raise Blocked("late observer loss " + LEAK)

    trial.observe(ev, report, action)
    assert not (root / "bundle").exists()
    assert report.finalize(root) == 1
    assert_public(root / "bundle")
    assert LEAK in (private / "events.jsonl").read_text()
    assert json.loads((root / "bundle/result.json").read_text())["result_sha256"] is None
    assert not (private / "state/writes").exists()


class SyntheticCLI:
    """Deterministic public oracles for the no-kernel test invocation."""

    def __init__(self):
        self.state_id = "sha256:" + "1" * 64
        self.snapshots, self.events, self.requests = {}, [], {}
        self.active = self.current = self.head = None

    def status(self):
        return {"state_id": self.state_id, "provenance": "synthetic", "active": self.active,
                "branches": {"main": self.head} if self.head else {}, "generation": len(self.events),
                "last_event": self.events[-1]["event"] if self.events else None, "pending_request": None,
                "current": self.current}

    def _json(self, _command, _root, root, _manifest, manifest, _expect, _zero, _activate):
        return self._commit(Path(root), Path(manifest), activate=True)

    def _run(self, _argv):
        return argparse.Namespace(stdout=json.dumps(self.events))

    def _commit(self, root, manifest, *, activate=False):
        content = {name: (root / name).read_bytes() for name in json.loads(manifest.read_text())}
        snapshot = trial.fingerprint({k: digest(v.decode()) for k, v in content.items()})
        event = "sha256:" + trial.fingerprint([snapshot, len(self.events)])
        request = "synthetic-versions-" + str(len(self.events) + 1)
        self.snapshots[snapshot] = content
        self.events.append({"event": event, "to": snapshot, "action": "commit", "branch": "main",
                            "activate": activate, "from": self.active, "active_after": snapshot if activate else self.active,
                            "base": self.current, "previous_head": self.head})
        self.head = snapshot
        if activate:
            self.active = snapshot
        self.current = {"generation": len(self.events)}
        self.requests[request] = {"status": "committed", "result": self.current}
        return {"snapshot": snapshot, "current": self.current, "event": event, "request_id": request, "changed": True}

    def show(self, snapshot):
        return {"snapshot": snapshot, "files": {k: {"sha256": digest(v.decode())} for k, v in self.snapshots[snapshot].items()}}

    def export(self, snapshot, directory):
        tree = directory / "exported-tree"
        tree.mkdir(parents=True)
        for name, value in self.snapshots[snapshot].items():
            (tree / name).write_bytes(value)
        return {"snapshot": snapshot, "tree": str(tree)}

    def request_status(self, request):
        return self.requests[request]

    def audit(self, event):
        return {"evidence": next(row for row in self.events if row["event"] == event)}

    def commit_files(self, root, manifest, branch, generation, head):
        assert branch == "main"
        if generation != len(self.events) or head != self.head:
            raise orch.AdapterError("commit_conflict", "test stale guard", {"returncode": 3, "diagnostic": "stale generation"})
        return self._commit(root, manifest)


def test_exact_commit_and_stale(tmp_path, monkeypatch):
    kernel = os.environ.get("MOLT_KERNEL_BIN")
    launcher = Path(sys.executable).parent / "molt"
    (tmp_path / "raw").mkdir()
    ev = Evidence(tmp_path)
    if kernel:
        ws = Workspace(ev, "adapters.opencode", tmp_path, argparse.Namespace(molt_bin=str(launcher), kernel_bin=kernel))
        serving = ws.serve()
    else:
        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        ws = argparse.Namespace(cli=SyntheticCLI(), temp=tmp_path, state=state, workspace=tmp_path / "workspace")
        serving = nullcontext()
    report = trial.Report()
    profile = http.provider_config(12345, local=True)
    with serving:
        prepared = trial.write_pin(ws, profile)
        assert prepared["digests"].keys() == {"keep.txt", "opencode.json"}
        config = Path(prepared["export_path"]) / "opencode.json"
        assert json.loads(config.read_text()) == profile
        assert prepared["digests"]["opencode.json"] == trial.sha(config)
        with monkeypatch.context() as context:
            def unknown(*_, **__):
                raise orch.AdapterError("commit_unknown", LEAK)

            context.setattr(orch, "commit", unknown)
            with pytest.raises(orch.AdapterError, match="commit_unknown"):
                trial.guarded_writes(ev, report, ws, prepared, digest("unknown"))
            assert "O4" not in report.receipt and not (tmp_path / "stage-O4").exists()
        # Keep the failed control's stage and create a distinct caller stage without claiming replay.
        ws.temp = tmp_path / "real-writes"
        ws.temp.mkdir()
        report = trial.Report()
        trial.guarded_writes(ev, report, ws, prepared, digest("synthetic answer"))
        assert [status for status, _ in report.rows[2:4]] == ["PASS", "PASS"]
        o3, o4 = report.receipt["O3"], report.receipt["O4"]
        assert o3["changed"] and o3["request_status"] == "committed"
        assert o3["grant_ref"] != o4["grant_ref"]
        assert o3["guards"] == o4["guards"] and o3["inventory"] == o4["inventory"]
        assert o4["exit"] == 3 and o4["diagnostic"] == "stale generation" and not o4["success_receipt"]
        assert report.audit["before_stale"] == report.audit["after_stale"]


def test_invalid_cli_run_is_private(tmp_path):
    env = {**os.environ, "MOLT_OPENCODE_PROBE": "1", "MOLT_OPENCODE_LOCAL_MODEL": "1"}
    result = subprocess.run([sys.executable, "-m", "adapters.opencode.l3", "--mode", "local-model",
                             "--unknown", LEAK], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 2 and LEAK not in result.stderr


def test_wire_deadline_is_total_not_socket_idle(tmp_path, monkeypatch):
    """A response that keeps sending bytes must not extend the stage budget."""
    monkeypatch.setattr(http, "WIRE_SECONDS", 0.35)

    class SlowHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            try:
                for _ in range(40):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.04)
            except OSError:
                pass

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), SlowHandler) as server:
        serving = Thread(target=server.handle_request, daemon=True)
        serving.start()
        binding = argparse.Namespace(port=server.server_port, verify=lambda *_a, **_kw: True)
        live = http.LocalTransport(Evidence(tmp_path), binding, project=tmp_path, before_prompt=lambda: None)
        started = time.monotonic()
        with pytest.raises(Blocked):
            live.wire("GET", "/session")
        assert time.monotonic() - started < 1
        serving.join(timeout=2)
        assert not serving.is_alive()


@pytest.mark.parametrize("observation", ["missing-witness", "pre-send-down", "deliver-down", "status-down", "reread-down",
                                         "part-list-initial", "part-list-reread", "part-object-initial", "part-object-reread"])
def test_no_grant_under_uncertainty(tmp_path, monkeypatch, observation):
    prepared = prepare_fake(tmp_path)
    clock = Clock()
    monkeypatch.setattr(http, "time", clock)
    ev = Evidence(tmp_path)
    report = trial.Report()
    target = tmp_path / "adapter-record.json"
    live = Native(ev, Path(prepared["export_path"]), "slow" if observation == "missing-witness" else observation, clock, target)
    monkeypatch.setattr(trial, "guarded_writes", lambda *_: pytest.fail("partial O1/O2 authorized a write"))
    trial.execute_turn(ev, report, None, tmp_path, prepared, live, lambda: "" if observation == "missing-witness" else generation())
    assert report.rows[2:4] == [("BLOCKED", "not_attempted")] * 2
    assert not report.receipt
    assert target.is_file()


CPU_LOAD = ("0.00.013.811 I load_backend: loaded CPU backend from "
            "/usr/lib/llama.cpp-vulkan/libggml-cpu-alderlake.so")
VULKAN_LOAD = ("0.00.009.026 I load_backend: loaded Vulkan backend from "
               "/usr/lib/llama.cpp-vulkan/libggml-vulkan.so")


def test_dynamic_backend_package_missing_vs_present(tmp_path):
    package = tmp_path / "llama.cpp-vulkan"
    with pytest.raises(Blocked, match="backend directory incomplete"):
        trial.package_runtime_mount(package)
    package.mkdir()
    (package / "libggml-vulkan.so").touch()
    with pytest.raises(Blocked, match="backend directory incomplete"):
        trial.package_runtime_mount(package)
    (package / "libggml-cpu-x64.so").touch()
    assert trial.package_runtime_mount(package) == (package, str(package))


@pytest.mark.parametrize(("missing", "remaining"), [("CPU backend", VULKAN_LOAD), ("Vulkan backend", CPU_LOAD)])
def test_backend_marker_is_required_even_with_offload(tmp_path, monkeypatch, missing, remaining):
    clock = Clock()
    log = tmp_path / "startup.log"
    log.write_text(remaining + "\n0.00.050.000 I llama_prepare_model_devices: using device Vulkan0 (Intel)\n"
                   "0.00.100.000 I load_tensors: offloaded 41/41 layers to GPU\n"
                   "0.00.110.000 I load_tensors: Vulkan0 model buffer size = 16150.32 MiB\n"
                   "0.00.200.000 I srv  server_run_i: model loaded\n")
    monkeypatch.setattr(trial, "time", clock)
    monkeypatch.setattr(trial, "provider_read", lambda *_, **__: pytest.fail("health cannot substitute for backend"))
    with pytest.raises(Blocked, match="missing " + missing):
        trial.wait_llama_ready(argparse.Namespace(poll=lambda: None), object(), log, deadline=11)
    assert clock.now == 11


def test_listener_before_offload_waits_for_full_load_and_health(tmp_path, monkeypatch):
    clock = Clock()
    log = tmp_path / "startup.log"
    selected = "0.00.057.993 I llama_prepare_model_devices: using device Vulkan0 (Intel(R) Graphics (PTL))"
    nonterminal_fit_failure = (
        "0.00.203.493 E llama_model_load: error loading model: make_cpu_buft_list: no CPU backend found\n"
        "0.00.203.498 E llama_model_load_from_file_impl: failed to load model\n"
        "0.00.206.988 E common_fit_params: encountered an error while trying to fit params to free device memory: "
        "failed to load model\n"
    )
    fit_offload = "0.00.193.571 I load_tensors: offloaded 41/41 layers to GPU"
    fit_buffer = "0.00.193.575 I load_tensors: Vulkan0 model buffer size = 0.00 MiB"
    fit_done = "0.00.233.169 I common_fit_params: fitting params to free memory took 0.22 seconds"
    actual_device = "0.00.300.000 I llama_prepare_model_devices: using device Vulkan0 (Intel)"
    full = "0.10.000.000 I load_tensors: offloaded 41/41 layers to GPU"
    buffer = "0.10.000.010 I load_tensors: Vulkan0 model buffer size = 16150.32 MiB"
    loaded = "0.12.000.000 I srv  server_run_i: model loaded"
    # Real low-level fit error plus an incomplete line; neither is terminal or ready.
    initial = "\n".join((VULKAN_LOAD, CPU_LOAD, selected, fit_offload, fit_buffer, "")) + nonterminal_fit_failure
    log.write_text(initial + full)
    health_reads = []
    binding = argparse.Namespace(verify=lambda: None)

    def advance(seconds):
        Clock.sleep(clock, seconds)
        if clock.now >= 11:
            log.write_text(initial + "\n".join((fit_done, actual_device, full, buffer, loaded, "")))

    def health(bound, path, *, deadline):
        assert bound is binding and path == "/health" and deadline == 15
        health_reads.append(clock.now)
        return {"status": "loading" if len(health_reads) == 1 else "ok"}

    monkeypatch.setattr(clock, "sleep", advance)
    monkeypatch.setattr(trial, "time", clock)
    monkeypatch.setattr(trial, "provider_read", health)
    count, model_mib, markers = trial.wait_llama_ready(argparse.Namespace(poll=lambda: None), binding, log, deadline=15)
    assert count == 41 and model_mib == 16150.32
    assert markers == [CPU_LOAD, VULKAN_LOAD, actual_device, full, buffer, loaded]
    assert health_reads == [11, 11.25]


@pytest.mark.parametrize("last_line", ["", "0.00.100.000 I load_tensors: offloaded 40/41 layers to GPU\n"])
def test_listener_without_full_offload_times_out(tmp_path, monkeypatch, last_line):
    clock = Clock()
    log = tmp_path / "startup.log"
    log.write_text(VULKAN_LOAD + "\n" + CPU_LOAD + "\n" +
                   "0.00.050.000 I llama_prepare_model_devices: using device Vulkan0 (Intel)\n" + last_line +
                   "0.00.200.000 I srv  server_run_i: model loaded\n")
    monkeypatch.setattr(trial, "time", clock)
    monkeypatch.setattr(trial, "provider_read", lambda *_, **__: pytest.fail("health cannot substitute for offload"))
    with pytest.raises(Blocked, match="startup deadline expired"):
        trial.wait_llama_ready(argparse.Namespace(poll=lambda: None), object(), log, deadline=11)
    assert clock.now == 11


@pytest.mark.parametrize(("exit_code", "log_tail", "diagnostic"), [
    (1, "", "exited before model readiness"),
    (None, "0.00.100.000 E srv load_model: failed to load model, 'private'\n", "terminal model load error"),
])
def test_readiness_stops_on_terminal_startup_failure(tmp_path, monkeypatch, exit_code, log_tail, diagnostic):
    clock = Clock()
    log = tmp_path / "startup.log"
    log.write_text(log_tail)
    monkeypatch.setattr(trial, "time", clock)
    with pytest.raises(Blocked, match=diagnostic):
        trial.wait_llama_ready(argparse.Namespace(poll=lambda: exit_code), object(), log, deadline=180)
    assert clock.now == 10


@pytest.mark.parametrize("mode", ["maps", "fd", "root", "wrong-device", "wrong-inode", "wrong-size", "no-identity"])
def test_live_model_identity_mechanisms_and_private_diagnostics(tmp_path, monkeypatch, mode):
    base = tmp_path / "proc"
    fds = base / "fd"
    fds.mkdir(parents=True)
    model = tmp_path / "source.gguf"
    model.write_bytes(b"approved")
    monkeypatch.setattr(trial, "proc", lambda _: base)
    (base / "mountinfo").write_text(f"1 2 0:1 / {trial.MODEL_MOUNT} ro - btrfs /dev/fake ro\n")
    (base / "cmdline").write_bytes(b"llama-server\0--model\0" + os.fsencode(trial.MODEL_MOUNT) + b"\0")
    mounted = base / "root" / trial.MODEL_MOUNT.lstrip("/")
    mounted.parent.mkdir(parents=True)
    if mode not in {"no-identity", "wrong-inode"}:
        os.link(model, mounted)
    if mode == "wrong-inode":
        mounted.write_bytes(model.read_bytes())
    observed = trial.file_identity(model)
    monkeypatch.setattr(trial, "GGUF_SIZE", observed[2])
    major, minor = os.major(observed[0]), os.minor(observed[0])
    row = f"aa-bb r--p 0000 {major:x}:{minor:x} {observed[1]} /other/namespace/display-name.gguf\n"
    (base / "maps").write_text(row if mode == "maps" else "")
    if mode == "fd":
        (fds / "9").symlink_to(model)
    if mode == "wrong-device":
        (base / "maps").write_text(row.replace(f"{major:x}:{minor:x}", f"{major:x}:{minor ^ 1:x}"))
    if mode == "wrong-size":
        model.write_bytes(b"changed size")
    ev = Evidence(tmp_path)
    if mode in {"maps", "fd", "root"}:
        assert trial.verify_live_model(ev, {"pid": 4321}, model, observed) == mode
        last = json.loads((tmp_path / "events.jsonl").read_text())
        assert last["mechanism"] == mode and last["size"] == observed[2]
    else:
        with pytest.raises(Blocked if mode == "no-identity" else Failure):
            trial.verify_live_model(ev, {"pid": 4321}, model, observed)
        last = json.loads((tmp_path / "events.jsonl").read_text())
        assert last["event"] == "llama_model_identity_unavailable"
        assert set(last) >= {"expected", "mount_stat", "map_rows", "fd_targets"}
        if mode == "wrong-device":
            assert len(last["map_rows"]) == 1
        if mode == "no-identity":
            assert last["mount_stat"] is None and not last["map_rows"] and not last["fd_targets"]


@pytest.mark.parametrize(("buffer", "fit_done"), [("0.00", False), ("0.00", True), ("16150.32", True)])
def test_fit_offload_cannot_supply_loaded_turn(tmp_path, monkeypatch, buffer, fit_done):
    clock = Clock()
    log = tmp_path / "startup.log"
    fit_ended = ("0.00.233.169 I common_fit_params: fitting params to free memory took 0.22 seconds",
                 "0.00.255.000 I loader: using device Vulkan0 (Intel)") if fit_done else ()
    log.write_text("\n".join((CPU_LOAD, VULKAN_LOAD,
                             "0.00.050.000 I loader: using device Vulkan0 (Intel)",
                             "0.00.100.000 I load_tensors: offloaded 41/41 layers to GPU",
                             f"0.00.110.000 I load_tensors: Vulkan0 model buffer size = {buffer} MiB",
                             *fit_ended,
                             "0.00.300.000 I srv  server_run_i: model loaded", "")))
    monkeypatch.setattr(trial, "time", clock)
    health_reads = []

    def healthy(*_, **__):
        health_reads.append(True)
        return {"status": "ok"}

    monkeypatch.setattr(trial, "provider_read", healthy)
    with pytest.raises(Blocked, match="full Vulkan offload"):
        trial.wait_llama_ready(argparse.Namespace(poll=lambda: None), object(), log, deadline=11)
    assert not health_reads


@pytest.mark.parametrize(("disposition", "free", "reason"), [
    (None, trial.MIN_FREE_MIB, "incumbent_release_unavailable"),
    ("confirmed_absent_no_stop", 1, "capacity_unavailable"),
    ("authorized_release_verified", trial.MIN_FREE_MIB - 1, "capacity_unavailable"),
])
def test_outer_prelaunch_blocks_missing_disposition_or_small_budget(tmp_path, monkeypatch, disposition, free, reason):
    root = tmp_path / "trial"
    monkeypatch.setattr(trial, "containment", lambda _: ("a" * 32, disposition, free))
    monkeypatch.setattr(trial, "candidate", lambda: ({"head": "b" * 40}, {}))
    assert trial.main(argparse.Namespace(evidence=root)) == 3
    assert (root / "bundle/test-results.txt").read_text().splitlines()[0].split()[1:3] == ["BLOCKED", reason]
    assert not (root / "private/launch.json").exists()


def test_nested_device_budget_rejects_positive_but_inadequate_memory(tmp_path, monkeypatch):
    @contextmanager
    def fake_role(ev, name, *_args, **_kwargs):
        assert name == "gpu-preflight"
        path = ev.path / "gpu.log"
        path.write_text(CPU_LOAD + "\n" + VULKAN_LOAD + "\n  Vulkan0: Intel(R) Graphics (PTL) (23687 MiB, 32 MiB free)\n")
        yield argparse.Namespace(wait=lambda **_: 0), path.name

    monkeypatch.setattr(trial, "role", fake_role)
    monkeypatch.setattr(trial, "runtime_mounts", lambda _: [])
    monkeypatch.setattr(trial, "gpu_links", lambda: [])
    monkeypatch.setattr(trial, "network_facts", lambda: True)
    monkeypatch.setattr(trial, "listeners", lambda: [])
    monkeypatch.setattr(trial, "workspace", lambda *_: pytest.fail("must not start resident role or temporary kernel"))
    report = trial.Report()
    with pytest.raises(Blocked, match="below fixed startup minimum"):
        trial.run_trial(argparse.Namespace(host_home="/home/test"), tmp_path, Evidence(tmp_path), report,
                        (Path("oc"), Path("llama"), Path("gguf"), ()))
    assert report.env["nested_free_mib"] == 32 and report.rows[0] == ("BLOCKED", "capacity_unavailable")
    assert trial.capacity_sufficient(trial.MIN_FREE_MIB)


@pytest.mark.parametrize("kind", ["confirmed_absent_no_stop", "authorized_release_verified"])
def test_incumbent_requires_explicit_disposition_and_bound_evidence(tmp_path, kind):
    receipt = tmp_path / "molt-f02-0000000000000000.service.preflight.json"
    facts = {"incumbent_release_reconciled": True, "host_llama_absent": True, "host_8080_listener_absent": True,
             "run_root": str(tmp_path / "new-run")}
    assert trial.incumbent_disposition(facts, receipt) is None
    facts["incumbent_disposition"] = kind
    facts["incumbent_signalled"] = kind == "authorized_release_verified"
    facts["release_identity_verified"] = facts["incumbent_signalled"]
    facts["authorized_incumbent_exited"] = facts["incumbent_signalled"]
    facts["dated_pid_absent"] = not facts["incumbent_signalled"]
    assert trial.incumbent_disposition(facts, receipt) is None
    for role in ("decision", "observations"):
        artifact = tmp_path / f"molt-f02-0000000000000000.service.incumbent-{role}.txt"
        artifact.write_text(json.dumps({"issuer": "macro", "run_root": facts["run_root"], "disposition": kind})
                            if role == "decision" else "synthetic host observations\n")
        artifact.chmod(0o600)
        facts[f"incumbent_{role}_sha256"] = trial.sha(artifact)
    assert trial.incumbent_disposition(facts, receipt) == kind
    original_root = facts["run_root"]
    facts["run_root"] = str(tmp_path / "wrong-run")
    assert trial.incumbent_disposition(facts, receipt) is None
    facts["run_root"] = original_root
    facts["incumbent_observations_sha256"] = "f" * 64
    assert trial.incumbent_disposition(facts, receipt) is None


@pytest.mark.parametrize(("fault", "exit_code", "expected"), [
    ("none", 3, "verified"), ("head", 3, "unavailable"), ("image-read", 3, "unavailable"),
    ("head-and-image-mismatch", 1, "mismatch"), ("image-read-existing-fail", 1, "unavailable"),
])
def test_worker_finalization_requires_postrun_binding(tmp_path, monkeypatch, fault, exit_code, expected):
    root = tmp_path / LEAK
    private = trial.create_private(root)
    first = {"head": "b" * 40, "working_sources_sha256": "c" * 64, "working_source_count": 1}
    calls = []

    def sources():
        calls.append(True)
        if len(calls) > 1 and fault.startswith("head"):
            raise subprocess.CalledProcessError(128, [LEAK])
        return first, {"source.py": "a" * 64}

    def bind(_args, _ev, report, _images):
        report.binary["observed"] = {"llama": "d" * 64}

    def run(_args, _private, _ev, report, _assets):
        report.rows[:4] = [("PASS", reason) for reason in ("positive_generation", "independent_result_agrees",
                                                            "o3_verified", "o4_verified_stale")]
        report.result = {"terminal": "completed"}
        if fault.endswith("existing-fail"):
            report.rows[1] = ("FAIL", "native_positive_mismatch")

    def rehash(_path):
        if fault.startswith("image-read"):
            raise FileNotFoundError(LEAK)
        return "e" * 64 if fault.endswith("mismatch") else "d" * 64

    monkeypatch.setattr(trial, "candidate", sources)
    monkeypatch.setattr(trial, "candidate_images", lambda _: {"llama": Path("image")})
    monkeypatch.setattr(trial, "bind_assets", bind)
    monkeypatch.setattr(trial, "run_trial", run)
    monkeypatch.setattr(trial, "listeners", lambda: [])
    monkeypatch.setattr(trial, "sha", rehash)
    args = argparse.Namespace(invocation="a" * 32, disposition="confirmed_absent_no_stop", free_mib=trial.MIN_FREE_MIB)
    assert trial.worker(args, private) == exit_code
    bundle = root / "bundle"
    assert_public(bundle)
    rows = [line.split()[1] for line in (bundle / "test-results.txt").read_text().splitlines()]
    assert rows[-2:] == ["BLOCKED", "BLOCKED"]
    assert rows[:4].count("PASS") == (4 if expected == "verified" else 0)
    assert rows[:4].count("FAIL") == (1 if exit_code == 1 else 0)
    assert json.loads((bundle / "binary-identity.json").read_text())["postrun_binding"] == expected
    assert json.loads((bundle / "result.json").read_text())["terminal"] == "completed"
