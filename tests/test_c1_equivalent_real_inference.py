"""Offline coverage for the diagnostic runner with a loopback-only fake server."""

import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import time

import pytest

from tools.c1_equivalent import real_inference as ri

FAKE = r"""
import json
import os
import signal
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

mode = sys.argv[1]
args = sys.argv[2:]
assert set(os.environ) == {"PATH", "LANG", "LC_ALL"}, os.environ
assert {"--parallel", "--no-webui", "--jinja", "--no-ui-mcp-proxy"} <= set(args)
assert args[args.index("--host") + 1] == "127.0.0.1"
port = int(args[args.index("--port") + 1])
alias = args[args.index("-a") + 1]
print("fake stdout", flush=True)
print("fake stderr", file=sys.stderr, flush=True)
if mode == "early":
    sys.exit(42)
if mode == "overflow":
    for fd in (1, 2):
        os.write(fd, b"x" * (400 * 1024))
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if os.fork() == 0:
        Path("group-child.pid").write_text(str(os.getpid()))
        time.sleep(20)
        sys.exit(0)

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, value, status=200):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            if mode == "slow":
                self.send_response(200)
                self.send_header("Content-Length", "5000")
                self.end_headers()
                for _ in range(5000):
                    self.wfile.write(b"x")
                    time.sleep(.03)
            elif mode == "loading" or (mode == "load-once" and not Path("loaded").exists()):
                Path("loaded").touch()
                self.reply({"status": "loading"}, 503)
            elif mode == "bad-health":
                self.reply({"status": "bad"})
            else:
                self.reply({"status": "ok"})
        elif self.path == "/v1/models":
            self.reply({"data": [{"id": "wrong" if mode == "models-mismatch" else alias}]})
        else:
            self.reply({}, 404)

    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert request["model"] == alias and request["stream"] is False
        assert request["max_tokens"] == 12 and request["seed"] == 7
        if mode == "missing-chat":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if mode == "truncated-chat":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"{")
            return
        if mode == "huge-chat":
            self.reply({"big": "x" * (2 << 20)})
            return
        if mode in {"tool-chat", "invalid-tool-chat"}:
            arguments = "{}" if mode == "tool-chat" else "[]"
            call = {"type": "function", "id": "call_1",
                    "function": {"name": "example", "arguments": arguments}}
            self.reply({"model": alias, "choices": [{"finish_reason": "tool_calls",
                       "message": {"role": "assistant", "content": None, "tool_calls": [call]}}]})
            return
        self.reply({"model": "wrong" if mode == "chat-mismatch" else alias,
                    "canned": mode == "canned", "choices": [{"finish_reason": "stop",
                       "message": {"role": "assistant", "content": "Blue"}}]})
        if mode == "escaped-listener":
            if os.fork() == 0:
                os.setsid()
                os.close(1)
                os.close(2)
                Path("escaped.pid").write_text(str(os.getpid()))
                time.sleep(20)
                os._exit(0)
            for _ in range(100):
                if Path("escaped.pid").is_file():
                    break
                time.sleep(.01)

with HTTPServer(("127.0.0.1", port), Handler) as server:
    server.serve_forever()
"""


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _setup(tmp_path, mode="ok"):
    server = tmp_path / "llama-server"
    server.write_text(
        f"#!{sys.executable} -E\n"
        + FAKE.replace("mode = sys.argv[1]", f"mode = {mode!r}").replace(
            "args = sys.argv[2:]", "args = sys.argv[1:]"
        )
    )
    server.chmod(0o700)
    model = tmp_path / "stub.gguf"
    model.write_bytes(b"fake gguf")
    evidence = tmp_path / "diagnostic"
    args = [
        "--allow-real-inference",
        "--server",
        str(server),
        "--server-sha256",
        _digest(server),
        "--model",
        str(model),
        "--model-sha256",
        _digest(model),
        "--evidence-dir",
        str(evidence),
        "--model-alias",
        "fake-calibration",
        "--max-tokens",
        "12",
        "--seed",
        "7",
        "--deadline-seconds",
        "4",
    ]
    return args, evidence


def _set(args, flag, value):
    args[args.index(flag) + 1] = str(value)


def _result(evidence):
    result = json.loads((evidence / "RESULT.json").read_bytes())
    assert {key: result[key] for key in ri.MARKERS} == ri.MARKERS
    assert "diagnostic=true, formal=false, synthetic=true" in (evidence / "SUMMARY.md").read_text()
    for name, facts in result["raw_files"].items():
        file = evidence / "raw" / name
        assert facts == {"sha256": _digest(file), "bytes": file.stat().st_size}
        assert file.stat().st_mode & 0o777 == 0o600
    assert result["started_at"] <= result["finished_at"]
    return result


def _clean(result):
    cleanup = result["cleanup"]
    assert cleanup["reaped"] and cleanup["pipes_drained"]
    assert cleanup["remaining_pids"] == [] and cleanup["port_listening"] is False
    assert cleanup["errors"] == []


def test_cli_pass_has_raw_bytes_and_minimal_environment(tmp_path, monkeypatch):
    args, evidence = _setup(tmp_path, "load-once")
    for key in (
        "HTTP_PROXY",
        "OPENAI_API_KEY",
        "MOLT_KERNEL_PAUSE_TEST",
        "PYTHONDONTWRITEBYTECODE",
    ):
        monkeypatch.setenv(key, "not-for-the-child")
    command = [sys.executable, "-B", "-m", "tools.c1_equivalent.real_inference", *args]
    run = subprocess.run(command, capture_output=True, timeout=10, check=True)
    result = _result(evidence)
    assert json.loads(run.stdout)["verdict"] == result["verdict"] == "PASS"
    assert result["env_allowlist"] == ri.ENV
    assert result["cwd"] == str(evidence / "cwd")
    assert result["health_attempts"] >= 2
    assert result["health"] == {"ok": True, "status": "ok", "model": None}
    assert result["models"] == ["fake-calibration"]
    assert {"health", "chat", "models"} == set(result["http_status"])
    assert result["pid"] == result["pgid"]
    assert result["cleanup"]["exit_signal"] == signal.SIGTERM
    assert (
        (evidence / "raw" / "chat.request").read_bytes().startswith(b"POST /v1/chat/completions ")
    )
    assert b"fake stdout" in (evidence / "raw" / "server.stdout").read_bytes()
    assert b"fake stderr" in (evidence / "raw" / "server.stderr").read_bytes()
    assert (
        json.loads((evidence / "raw" / "chat.response_body").read_bytes())["model"]
        == "fake-calibration"
    )
    _clean(result)


@pytest.mark.parametrize(
    ("mode", "code", "reason"),
    [
        ("early", 3, "server_early_exit"),
        ("loading", 3, "deadline_exceeded"),
        ("slow", 3, "deadline_exceeded"),
        ("overflow", 3, "server_log_limit_exceeded"),
        ("bad-health", 1, "health_not_ok"),
        ("models-mismatch", 1, "models_alias_missing"),
        ("chat-mismatch", 1, "response_model_mismatch"),
        ("canned", 1, "canned_response"),
        ("missing-chat", 3, "response_body_missing"),
        ("truncated-chat", 3, "http_truncated"),
        ("huge-chat", 3, "response_byte_limit_exceeded"),
    ],
)
def test_probe_rejects_and_cleans(tmp_path, mode, code, reason):
    args, evidence = _setup(tmp_path, mode)
    if mode in ("loading", "slow"):
        _set(args, "--deadline-seconds", 1)
    assert ri.main(args) == code
    result = _result(evidence)
    assert result["reason"] == reason
    _clean(result)
    if mode == "early":
        assert result["cleanup"]["returncode"] == 42
    if mode == "truncated-chat":
        assert (evidence / "raw" / "chat.response").read_bytes().endswith(b"\r\n\r\n{")
    if mode == "overflow":
        assert result["raw_files"]["server.stdout"]["bytes"] == ri.STREAM_LIMIT


def test_kill_escalates_to_entire_group(tmp_path):
    args, evidence = _setup(tmp_path, "stubborn")
    assert ri.main(args) == 0
    result = _result(evidence)
    assert (evidence / "cwd" / "group-child.pid").is_file()
    assert result["cleanup"]["signals_sent"] == ["SIGTERM", "SIGKILL"]
    assert result["cleanup"]["exit_signal"] == signal.SIGKILL
    _clean(result)


@pytest.mark.parametrize(("mode", "code"), [("tool-chat", 0), ("invalid-tool-chat", 1)])
def test_chat_tool_call_structure(tmp_path, mode, code):
    args, evidence = _setup(tmp_path, mode)
    assert ri.main(args) == code
    result = _result(evidence)
    if code == 0:
        assert result["chat"]["tool_call_count"] == 1
        assert result["chat"]["content_present"] is False
    _clean(result)


def test_escaped_listener_fails_cleanup(tmp_path):
    args, evidence = _setup(tmp_path, "escaped-listener")
    pid_file = evidence / "cwd" / "escaped.pid"
    try:
        assert ri.main(args) == 1
        result = _result(evidence)
        assert result["reason"] == "cleanup_residue"
        assert result["cleanup"]["port_listening"] is True
        assert result["cleanup"]["reaped"] is True
    finally:
        if pid_file.is_file():
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


@pytest.mark.parametrize(
    "problem",
    [
        "no-allow",
        "mismatch",
        "missing-digest",
        "relative",
        "no-file",
        "fifo",
        "directory",
        "occupied-port",
    ],
)
def test_preflight_blocks_before_any_process(tmp_path, problem):
    args, evidence = _setup(tmp_path)
    with socket.socket() as occupied:
        if problem == "no-allow":
            args.remove("--allow-real-inference")
        elif problem == "mismatch":
            _set(args, "--server-sha256", "0" * 64)
        elif problem == "missing-digest":
            i = args.index("--model-sha256")
            del args[i : i + 2]
        elif problem == "relative":
            _set(args, "--server", "llama-server")
        elif problem == "no-file":
            _set(args, "--server", tmp_path / "missing")
        elif problem == "fifo":
            os.mkfifo(tmp_path / "fifo")
            _set(args, "--model", tmp_path / "fifo")
        elif problem == "directory":
            _set(args, "--model", tmp_path)
        else:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            args += ["--port", str(occupied.getsockname()[1])]
        assert ri.main(args) == 3
    result = _result(evidence)
    assert "pid" not in result
    assert result["cleanup"]["attempted"] is False


def test_evidence_cannot_overwrite_or_follow_symlinks(tmp_path):
    args, evidence = _setup(tmp_path)
    evidence.mkdir()
    sentinel = evidence / "RESULT.json"
    sentinel.write_bytes(b"keep")
    assert ri.main(args) == 3
    assert sentinel.read_bytes() == b"keep"
    link = tmp_path / "link"
    link.symlink_to(evidence, target_is_directory=True)
    _set(args, "--evidence-dir", link)
    assert ri.main(args) == 3
    _set(args, "--evidence-dir", link / "nested")
    assert ri.main(args) == 3
    assert not (evidence / "nested").exists()
    _set(args, "--evidence-dir", ri.REPO / "calibration-test-must-not-be-created")
    assert ri.main(args) == 3
    assert not (ri.REPO / "calibration-test-must-not-be-created").exists()


def test_missing_cleanup_observation_blocks(tmp_path, monkeypatch):
    args, evidence = _setup(tmp_path)
    real_listeners = ri._listeners

    def unavailable_after_chat(port):
        if (evidence / "cwd" / "cleanup-unavailable").exists():
            raise PermissionError("probe missing")
        return real_listeners(port)

    real_stop = ri.Server.stop

    def stop(server, port):
        (evidence / "cwd" / "cleanup-unavailable").touch()
        return real_stop(server, port)

    monkeypatch.setattr(ri, "_listeners", unavailable_after_chat)
    monkeypatch.setattr(ri.Server, "stop", stop)
    assert ri.main(args) == 3
    result = _result(evidence)
    assert result["reason"] == "cleanup_unverified"
    assert result["cleanup"]["reaped"] and result["cleanup"]["port_listening"] is None


def test_evidence_write_failure_cannot_publish_pass(tmp_path, monkeypatch, capsys):
    args, evidence = _setup(tmp_path)
    publish = ri._publish

    def no_chat_response(fd, name, data):
        if name == "chat.response":
            raise OSError("simulated evidence write failure")
        return publish(fd, name, data)

    monkeypatch.setattr(ri, "_publish", no_chat_response)
    assert ri.main(args) == 3
    assert json.loads(capsys.readouterr().out)["verdict"] == "BLOCKED"
    assert not (evidence / "RESULT.json").exists()


def test_interrupted_cli_reaps_server(tmp_path):
    args, evidence = _setup(tmp_path, "loading")
    command = [sys.executable, "-B", "-m", "tools.c1_equivalent.real_inference", *args]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        end = time.monotonic() + 3
        while not (evidence / "cwd" / "loaded").exists() and time.monotonic() < end:
            time.sleep(0.02)
        assert (evidence / "cwd" / "loaded").exists()
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=6)
        assert proc.returncode == 3
    result = _result(evidence)
    assert result["interrupt_signal"] == "SIGTERM"
    _clean(result)


@pytest.mark.skipif(
    os.environ.get("MOLT_C1_EQUIV_REAL_INFERENCE") != "1",
    reason="explicit opt-in and separately authorized assets required",
)
def test_opt_in_real_calibration(tmp_path):
    args = ["--allow-real-inference", "--evidence-dir", str(tmp_path / "diagnostic")]
    for name in ("SERVER", "SERVER_SHA256", "MODEL", "MODEL_SHA256"):
        args += ["--" + name.lower().replace("_", "-"), os.environ[f"MOLT_C1_EQUIV_{name}"]]
    assert ri.main(args) == 0
