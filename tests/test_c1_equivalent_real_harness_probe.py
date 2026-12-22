"""Offline calibration tests using executable loopback-only fakes."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from tools.c1_equivalent import real_harness_probe as probe

FAKE = r"""
import base64
import hashlib
import json
import os
import signal
import socket
import sys
import time
from pathlib import Path

mode = MODE
if mode == "early":
    os.write(2, b"early error\n")
    sys.exit(19)
if mode == "timeout":
    time.sleep(60)
    sys.exit(91)
if mode == "flood":
    os.write(1, b"O" * (80 * 1024))
    os.write(2, b"E" * (80 * 1024) + b"last stderr\n")
    time.sleep(60)
    sys.exit(91)

if mode == "kill":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == "group":
    member = os.fork()
    if not member:
        print("group member", flush=True)
        time.sleep(60)
        sys.exit(91)

    def stop_group(_sig, _frame):
        _, status = os.waitpid(member, 0)
        print(f"group member reaped: {os.waitstatus_to_exitcode(status)}", flush=True)
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop_group)

private = {
    k: {"mode": Path(v).stat().st_mode & 0o777, "exists": Path(v).is_dir()}
    for k, v in os.environ.items() if k.endswith("HOME") or k in {"XDG_RUNTIME_DIR", "TMPDIR"}
}
print(json.dumps({"env": sorted(os.environ), "private": private, "cwd": os.getcwd(),
                  "cwd_mode": Path.cwd().stat().st_mode & 0o777,
                  "pgid": os.getpgid(0), "sid": os.getsid(0)}), flush=True)
print("fake stderr", file=sys.stderr, flush=True)
if mode == "residue":
    unix = socket.socket(socket.AF_UNIX)
    unix.bind(os.environ["XDG_RUNTIME_DIR"] + "/left.sock")

args = sys.argv[1:]
if args[0] == "serve":
    assert args[:4] == ["serve", "--hostname", "127.0.0.1", "--port"], args
    assert len(args) == 5
    port = int(args[4])
else:
    assert args[:2] == ["app-server", "--listen"], args
    assert len(args) == 3 and args[2].startswith("ws://127.0.0.1:")
    port = int(args[2].rsplit(":", 1)[1])

server = socket.socket()
server.bind(("127.0.0.2" if mode == "other-address" else "127.0.0.1", port))
server.listen()

def read_exact(conn, length):
    data = b""
    while len(data) < length:
        chunk = conn.recv(length - len(data))
        assert chunk
        data += chunk
    return data

def frame(opcode, payload, fin=True):
    assert len(payload) < 126
    return bytes([(128 if fin else 0) | opcode, len(payload)]) + payload

while True:
    conn, _ = server.accept()
    with conn:
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            byte = conn.recv(1)
            if not byte:
                break
            head += byte
        if not head:
            continue
        if mode == "stall":
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\np")
            time.sleep(60)
        if mode == "wire-limit":
            conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * (1024 * 1024 + 1))
        if args[0] == "serve":
            assert b"Connection: close\r\n" in head
            if head.startswith(b"GET / HTTP/1.1\r\n"):
                conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 4\r\n\r\nno\x00\xff")
            else:
                assert head.startswith(b"GET /api/session HTTP/1.1\r\n"), head
                if mode == "eof-http":
                    conn.sendall(b"HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\ngone")
                else:
                    conn.sendall(b"HTTP/1.1 404 Not Found\r\nTransfer-Encoding: chunked\r\n\r\n"
                                 b"4\r\ngone\r\n0\r\n\r\n")
            continue
        key = next(line.split(b": ", 1)[1] for line in head.split(b"\r\n")
                   if line.startswith(b"Sec-WebSocket-Key: "))
        accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        if mode == "bad-handshake":
            accept = b"invalid"
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                     b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        if mode == "bad-handshake":
            continue
        first, length = read_exact(conn, 2)
        assert first == 129 and length & 128
        length &= 127
        if length == 126:
            length = int.from_bytes(read_exact(conn, 2), "big")
        mask = read_exact(conn, 4)
        payload = bytes(x ^ mask[i % 4] for i, x in enumerate(read_exact(conn, length)))
        request = json.loads(payload)
        assert request["method"] == "initialize" and request["jsonrpc"] == "2.0"
        if mode == "bad-json":
            reply = b"{not-json"
        elif mode == "dup-json":
            reply = b'{"jsonrpc":"2.0","id":9,"id":1,"result":{}}'
        elif mode == "rpc-error":
            reply = b'{"jsonrpc":"2.0","id":1,"error":{"code":-32000,"message":"denied"}}'
        elif mode == "wrong-id":
            reply = b'{"jsonrpc":"2.0","id":2,"result":{}}'
        else:
            reply = b'{"jsonrpc":"2.0","id":1,"result":{"server":"fake"}}'
        conn.sendall(frame(1, reply[:7], False) + frame(9, b"ping") + frame(0, reply[7:]))
        assert read_exact(conn, 2) == bytes([0x8A, 0x84])
        mask = read_exact(conn, 4)
        assert bytes(x ^ mask[i] for i, x in enumerate(read_exact(conn, 4))) == b"ping"
        assert conn.recv(1) == b"", "probe sent another request"
"""


def _candidate(tmp_path, mode):
    path = tmp_path / "harness"
    path.write_text(f"#!{sys.executable}\n" + FAKE.replace("MODE", repr(mode), 1))
    path.chmod(0o700)
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def _args(tmp_path, path, digest, kind="opencode", *, public=True, deadline=3):
    args = [
        "--allow-real-harness-probe",
        "--harness-kind",
        kind,
        "--binary",
        str(path),
        "--binary-sha256",
        digest,
        "--evidence-dir",
        str(tmp_path / "evidence"),
        "--deadline-seconds",
        str(deadline),
    ]
    return [*args, "--probe-public-service"] if public else args


def _run(args, capsys, code):
    assert probe.main(args) == code
    result = json.loads(capsys.readouterr().out)
    assert {key: result[key] for key in probe.MARKERS} == {
        "diagnostic": True,
        "formal": False,
        "synthetic": True,
    }
    evidence = Path(result["evidence_dir"])
    assert json.loads((evidence / "RESULT.json").read_bytes()) == result
    assert "diagnostic=true, formal=false, synthetic=true" in (evidence / "SUMMARY.md").read_text()
    assert all((evidence / ref).is_file() for ref in result["raw_files"])
    return result, evidence / "raw"


def _assert_clean(result):
    cleanup = result["cleanup"]
    assert cleanup["reaped"] and cleanup["unreaped_pids"] == []
    assert cleanup["port_listeners_after_stop"] == []
    assert cleanup["private_root"]["removed"] and not cleanup["private_root"]["residual_exists"]
    assert not Path(cleanup["private_root"]["run_root"]).exists()


@pytest.mark.parametrize("mode", ["http", "eof-http"])
def test_opencode_http_and_private_environment(tmp_path, capsys, monkeypatch, mode):
    for name in (
        "OPENAI_API_KEY",
        "HTTPS_PROXY",
        "MOLT_KERNEL_PAUSE_TEST",
        "PYTHONDONTWRITEBYTECODE",
    ):
        monkeypatch.setenv(name, "must-not-inherit")
    result, raw = _run(_args(tmp_path, *_candidate(tmp_path, mode)), capsys, 0)
    assert result["tcp_connected"] and result["listener"]["owner_pid"] == result["process"]["pid"]
    assert [item["status"] for item in result["http"]] == [401, 404]
    assert (raw / "http-root.body.bin").read_bytes() == b"no\x00\xff"
    assert (raw / "http-session.body.bin").read_bytes() == b"gone"
    assert (raw / "http-root.rx.bin").read_bytes().startswith(b"HTTP/1.1 401")
    assert (raw / "stderr.bin").read_bytes() == b"fake stderr\n"
    observed = json.loads((raw / "stdout.bin").read_bytes())
    assert set(observed["env"]) == {
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
        "TMPDIR",
        "CODEX_HOME",
        "PATH",
        "LANG",
        "LC_ALL",
        "NO_COLOR",
    }
    assert len(observed["private"]) == 8
    assert all(value == {"exists": True, "mode": 0o700} for value in observed["private"].values())
    assert observed["cwd_mode"] == 0o700
    assert observed["cwd"] != result["process"]["env_allowlist"]["HOME"]
    assert observed["pgid"] == observed["sid"] == result["process"]["pid"]
    assert result["cleanup"]["signals_sent"] == ["SIGTERM"]
    _assert_clean(result)


@pytest.mark.parametrize(
    ("mode", "code", "reason"),
    [
        ("ws", 0, "calibration_observed"),
        ("bad-handshake", 3, "bad_accept_key"),
        ("bad-json", 3, "JSONDecodeError"),
        ("dup-json", 3, "ValueError"),
        ("rpc-error", 3, "initialize_rpc_error"),
        ("wrong-id", 3, "unexpected_websocket_rpc_event"),
    ],
)
def test_codex_ws(tmp_path, capsys, mode, code, reason):
    result, raw = _run(_args(tmp_path, *_candidate(tmp_path, mode), "codex"), capsys, code)
    assert result["reason"] == reason
    assert (raw / "ws.rx.bin").read_bytes().startswith(b"HTTP/1.1 101")
    tx = (raw / "ws.tx.bin").read_bytes().split(b"\r\n\r\n", 1)[1]
    if mode == "bad-handshake":
        assert tx == b""
    else:
        assert tx[0] == 0x81 and tx[1] & 128
        assert result["websocket_handshake_status"] == 101
    if mode == "ws":
        assert result["initialize"] == {"id": 1, "result": {"server": "fake"}, "error": None}
    if mode == "rpc-error":
        assert result["initialize"]["error"]["message"] == "denied"
    _assert_clean(result)


@pytest.mark.parametrize(
    ("mode", "code", "reason"),
    [
        ("early", 3, "process_exited_early"),
        ("timeout", 3, "deadline_exceeded"),
        ("flood", 3, "output_limit_exceeded"),
        ("kill", 0, "calibration_observed"),
        ("group", 0, "calibration_observed"),
        ("residue", 1, "cleanup_residue"),
        ("other-address", 3, "ambiguous_or_non_loopback_listener"),
        ("stall", 3, "deadline_exceeded"),
        ("wire-limit", 3, "wire_limit_exceeded"),
    ],
)
def test_lifecycle(tmp_path, capsys, mode, code, reason):
    public = mode in {"stall", "wire-limit"}
    deadline = 0.6 if mode in {"timeout", "stall"} else 3
    result, raw = _run(
        _args(tmp_path, *_candidate(tmp_path, mode), public=public, deadline=deadline), capsys, code
    )
    assert result["reason"] == reason
    cleanup = result["cleanup"]
    _assert_clean(result)
    if mode == "early":
        assert cleanup["returncode"] == 19 and "early error" in cleanup["stderr_tail"]
    if mode == "flood":
        assert cleanup["output_truncated"] and (raw / "stdout.bin").stat().st_size == 65536
    if mode == "kill":
        assert cleanup["signals_sent"] == ["SIGTERM", "SIGKILL"]
        assert cleanup["returncode"] == -9
        assert not list(raw.glob("http-*"))
    if mode == "group":
        assert cleanup["signals_sent"] == ["SIGTERM"]
        assert b"group member reaped: -15" in (raw / "stdout.bin").read_bytes()
    if mode == "residue":
        assert cleanup["socket_paths_before_removal"] == ["runtime/left.sock"]
    if public:
        assert (raw / "http-root.rx.bin").read_bytes().startswith(b"HTTP/1.1 200")


@pytest.mark.parametrize(
    ("option", "value", "reason"),
    [
        ("--allow-real-harness-probe", None, "explicit_authorization_required"),
        ("--binary-sha256", None, "candidate_digest_required"),
        ("--binary-sha256", "0" * 64, "candidate_digest_mismatch"),
        ("--harness-kind", "unknown", "unsupported_harness"),
        ("--deadline-seconds", "nan", "invalid_deadline"),
        ("--port", "65536", "invalid_port"),
        ("--binary", "relative", "binary_missing"),
    ],
)
def test_reject_without_spawn(tmp_path, capsys, option, value, reason):
    args = _args(tmp_path, *_candidate(tmp_path, "early"))
    if value is None:
        index = args.index(option)
        del args[index : index + (1 if option.startswith("--allow") else 2)]
    elif option not in args:
        args.extend([option, value])
    else:
        args[args.index(option) + 1] = value
    result, raw = _run(args, capsys, 3)
    assert result["reason"] == reason and "process" not in result
    assert (raw / "stderr.bin").read_bytes() == b""


def test_reject_non_regular(tmp_path, capsys):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    result, _ = _run(_args(tmp_path, fifo, "0" * 64), capsys, 3)
    assert result["reason"] == "binary_not_file" and "process" not in result


def test_other_listener_is_untouched(tmp_path, capsys):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        result, _ = _run(
            [*_args(tmp_path, *_candidate(tmp_path, "early")), "--port", str(port)], capsys, 3
        )
        assert "process" not in result
        listener.setblocking(False)
        with pytest.raises(BlockingIOError):
            listener.accept()


def test_listener_ownership_is_required(monkeypatch):
    monkeypatch.setattr(probe, "_group_members", lambda _pid: {})
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with pytest.raises(probe.DiagnosticError, match="listener_not_owned_by_process_group"):
            probe._owned_listener(listener.getsockname()[1], 2**31 - 1)


def test_cli_module_rejects_existing_dir(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tools.c1_equivalent.real_harness_probe",
            "--evidence-dir",
            str(tmp_path),
        ],
        capture_output=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 3
    assert json.loads(result.stdout)["reason"] == "evidence_dir_exists"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(
    os.environ.get("MOLT_C1_EQUIV_REAL_HARNESS") != "1",
    reason="real harness calibration requires explicit opt-in",
)
@pytest.mark.parametrize("kind", ["opencode", "codex"])
def test_real_harness_opt_in(tmp_path, capsys, kind):
    prefix = f"MOLT_C1_EQUIV_{kind.upper()}"
    path = os.environ.get(prefix + "_BINARY")
    digest = os.environ.get(prefix + "_SHA256")
    if not path or not digest:
        pytest.skip(f"set {prefix}_BINARY and {prefix}_SHA256 for the approved candidate")
    result, _ = _run(_args(tmp_path, path, digest, kind, deadline=20), capsys, 0)
    _assert_clean(result)
