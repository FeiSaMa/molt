"""M4a bypass-slice tests: coverage table, verifier fail-closed modes, and
root-gated E2E for writev/sendmmsg/nonblock/scm_rights/clone_files."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
OBS = REPO / "tools" / "l3_observer"
COVERAGE = OBS / "coverage_table.md"


def _load_verifier():
    spec = importlib.util.spec_from_file_location(
        "verify_stream_m4", OBS / "verify_stream.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


verify_stream = _load_verifier()


def _jsonl_bytes(records: list[dict]) -> bytes:
    return b"".join((json.dumps(r, sort_keys=True) + "\n").encode()
                    for r in records)


def _connect_event(port: int, **over) -> dict:
    ev = {
        "schema": 3, "kind": "connect", "cpu": 0, "seq": 1,
        "pid": 100, "tgid": 100, "comm": "producer",
        "sock": 1234, "file": 1, "sk": 2, "sk_cookie": 3,
        "len": 0, "ret": 0, "family": 2, "type": 1,
        "peer_family": 2, "peer_port": port, "peer_addr": "127.0.0.1",
        "local_port": 40000, "remote_port": port, "sockaddr_len": 16,
        "read_error_bits": 0,
    }
    ev.update(over)
    return ev


def _submit_event(port: int, length: int, **over) -> dict:
    ev = {
        "schema": 3, "kind": "submit", "cpu": 0, "seq": 2,
        "pid": 100, "tgid": 100, "comm": "producer",
        "sock": 1234, "file": 1, "sk": 2, "sk_cookie": 3,
        "len": length, "ret": length, "family": 2, "type": 1,
        "peer_family": 2, "peer_port": port, "peer_addr": "127.0.0.1",
        "local_port": 40000, "remote_port": port, "sockaddr_len": 16,
        "read_error_bits": 0,
    }
    ev.update(over)
    return ev


def _write_fixture(tmp_path: Path, port: int, sock_records: list[dict],
                   request_len: int = 100) -> Path:
    out = tmp_path / "out"
    out.mkdir(parents=True, exist_ok=True)
    rx_records = [
        {"schema": 1, "kind": "accept", "conn_id": 1,
         "client_port": 40000, "server_port": port},
        {"schema": 1, "kind": "recv", "conn_id": 1, "seq": 0,
         "offset": 0, "len": request_len,
         "sha256": hashlib.sha256(b"x" * request_len).hexdigest()},
        {"schema": 1, "kind": "request", "conn_id": 1, "request_seq": 0,
         "offset": 0, "len": request_len, "method": "POST", "path": "/l3",
         "sha256": hashlib.sha256(b"x" * request_len).hexdigest()},
    ]
    sock_bytes = _jsonl_bytes(sock_records)
    rx_bytes = _jsonl_bytes(rx_records)
    (out / "socket_events.jsonl").write_bytes(sock_bytes)
    (out / "receiver.jsonl").write_bytes(rx_bytes)
    counters = {
        "eligible": len(sock_records), "submitted": len(sock_records),
        "reserve_fail": 0, "read_err": 0, "map_err": 0, "discard": 0,
        "consumed": len(sock_records), "bad_records": 0, "stable": True,
        "lost": 0, "per_cpu": [],
    }
    sock_seal = {
        "schema": 3, "complete": True, "collector": "socket_collector",
        "stop_reason": "stdin", "cpus": [0], "counters": counters,
        "events": {
            "file": "socket_events.jsonl", "bytes": len(sock_bytes),
            "sha256": hashlib.sha256(sock_bytes).hexdigest(),
        },
    }
    rx_seal = {
        "schema": 1, "complete": True, "exit_reason": "signal",
        "server_port": port,
        "files": {"receiver.jsonl": {
            "bytes": len(rx_bytes),
            "sha256": hashlib.sha256(rx_bytes).hexdigest(),
        }},
        "counters": {"accepts": 1, "recv_events": 1, "requests": 1,
                     "parse_errors": 0},
        "started_ns": 0, "ended_ns": 1,
    }
    (out / "socket_seal.json").write_text(json.dumps(sock_seal), encoding="utf-8")
    (out / "receiver_seal.json").write_text(json.dumps(rx_seal), encoding="utf-8")
    return out


def _clean_dir(tmp_path: Path, name: str) -> Path:
    d = tmp_path / name
    d.mkdir(parents=True, exist_ok=True)
    return d


# --- coverage table contract (non-root) ------------------------------------

def test_coverage_table_exists_and_lists_required_paths():
    assert COVERAGE.is_file(), COVERAGE
    text = COVERAGE.read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| ")]
    assert rows, "coverage table must contain markdown rows"
    required = [
        "writev", "sendmmsg", "nonblock", "dup2", "reuse",
        "fork", "clone_files", "scm_rights", "io_uring", "SQPOLL",
        "sendfile", "splice", "IPv6", "Unix", "UDP",
        "write/send", "CLONE_FILES", "SCM_RIGHTS",
    ]
    for key in required:
        assert key.lower() in text.lower(), f"missing coverage row: {key}"


def test_coverage_table_marks_unverified_paths_unknown_or_unverified():
    text = COVERAGE.read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| ")]
    for key in ("io_uring", "SQPOLL", "sendfile/splice"):
        matched = [r for r in rows if key.lower() in r.lower()]
        assert matched, f"missing row for {key}"
        # Every matching path row must be UNKNOWN/UNVERIFIED (or still mention
        # UNKNOWN/UNVERIFIED for combined sendfile/splice rows).
        for row in matched:
            cells = [c.strip() for c in row.strip("|").split("|")]
            status = cells[-1].upper()
            assert ("UNKNOWN" in status or "UNVERIFIED" in status), (key, row)
            assert "OBSERVED" not in status, (key, row)
            assert "EXCLUDED_BY_DESIGN" not in status, (key, row)
    # IPv6 must also be unknown (not claimed observed/excluded as safe)
    ipv6_rows = [r for r in rows if "ipv6" in r.lower()]
    assert ipv6_rows
    assert all("UNKNOWN" in r.upper() or "UNVERIFIED" in r.upper()
               for r in ipv6_rows)


def test_coverage_table_fail_closed_wording():
    text = COVERAGE.read_text(encoding="utf-8").lower()
    assert "fail-closed" in text
    assert "unknown" in text and "native eligibility" in text
    # M4a must not be presented as req5 completion
    assert "req5" in text
    assert "not equal" in text or "not an exclusion" in text or "open coverage gap" in text


# --- verifier unit tests (non-root) ----------------------------------------

def test_verify_writev_positive(tmp_path):
    port = 18080
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port), _submit_event(port, 100)])
    res = verify_stream.verify(out, "writev", port)
    assert res["verdict"] == "PASS", res


def test_verify_sendmmsg_positive(tmp_path):
    port = 18080
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port), _submit_event(port, 100)])
    res = verify_stream.verify(out, "sendmmsg", port)
    assert res["verdict"] == "PASS", res


def test_verify_nonblock_einprogress_positive(tmp_path):
    port = 18080
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port, ret=-115),
                          _submit_event(port, 100)])
    res = verify_stream.verify(out, "nonblock", port)
    assert res["verdict"] == "PASS", res
    assert res["checks"]["connect_ret"] == -115


def test_verify_nonblock_bad_ret_fail(tmp_path):
    port = 18080
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port, ret=-22),
                          _submit_event(port, 100)])
    res = verify_stream.verify(out, "nonblock", port)
    assert res["verdict"] == "FAIL", res
    assert "connect_async_result" in res["failures"]


def test_verify_scm_rights_child_submit_positive(tmp_path):
    port = 18080
    # child pid differs, same sock/file/local_port
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port),
                          _submit_event(port, 100, pid=200, tgid=200)])
    res = verify_stream.verify(out, "scm_rights", port)
    assert res["verdict"] == "PASS", res


def test_verify_scm_rights_file_identity_fail(tmp_path):
    port = 18080
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port),
                          _submit_event(port, 100, pid=200, tgid=200,
                                        file=99)])
    res = verify_stream.verify(out, "scm_rights", port)
    assert res["verdict"] == "FAIL", res
    assert "file_identity_mismatch" in res["failures"]


def test_verify_scm_rights_sock_identity_fail(tmp_path):
    port = 18080
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port),
                          _submit_event(port, 100, pid=200, tgid=200,
                                        sock=9999)])
    res = verify_stream.verify(out, "scm_rights", port)
    assert res["verdict"] == "FAIL", res
    assert "socket_identity_mismatch" in res["failures"]


def test_verify_clone_files_thread_submit_positive(tmp_path):
    port = 18080
    # same tgid, different pid (thread), same sock/file/local_port
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port),
                          _submit_event(port, 100, pid=101, tgid=100)])
    res = verify_stream.verify(out, "clone_files", port)
    assert res["verdict"] == "PASS", res


def test_verify_ambiguous_submit_fail(tmp_path):
    port = 18080
    # two submits both attribute to the same connect -> must FAIL, never PASS
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port),
                          _submit_event(port, 100),
                          _submit_event(port, 100, seq=3)])
    res = verify_stream.verify(out, "writev", port)
    assert res["verdict"] == "FAIL", res
    assert "multiple_submit" in res["failures"]
    assert "ambiguous_submit" in res["failures"]


def test_verify_unattributable_submit_fail(tmp_path):
    port = 18080
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port),
                          _submit_event(port, 100, sock=4444,
                                        local_port=40001)])
    res = verify_stream.verify(out, "scm_rights", port)
    assert res["verdict"] == "FAIL", res
    assert "ingress_without_submit" in res["failures"]


def test_verify_clone_files_local_port_mismatch_fail(tmp_path):
    port = 18080
    out = _write_fixture(tmp_path, port,
                         [_connect_event(port),
                          _submit_event(port, 100, pid=101, tgid=100,
                                        local_port=40002)])
    res = verify_stream.verify(out, "clone_files", port)
    assert res["verdict"] == "FAIL", res
    assert "submit_local_port_mismatch" in res["failures"]


def test_compile_bypass_usage(tmp_path):
    if not shutil.which("cc"):
        pytest.skip("C compiler unavailable")
    binary = tmp_path / "bypass"
    p = subprocess.run(
        ["cc", "-O2", "-Wall", "-Wextra", "-std=gnu11", "-pthread",
         str(OBS / "synth" / "bypass.c"), "-o", str(binary)],
        capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr[-2000:]
    assert binary.is_file()
    u = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10)
    assert u.returncode == 2
    assert "writev" in u.stderr and "clone_files" in u.stderr


# --- optional root E2E (gated) ---------------------------------------------

def _wait_file(path: Path, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.is_file() and path.stat().st_size > 0:
            return
        time.sleep(0.05)
    raise AssertionError(f"timeout waiting for {path}")


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.mark.skipif(
    os.environ.get("MOLT_L3_OBSERVER_E2E") != "1"
    or not hasattr(os, "geteuid") or os.geteuid() != 0,
    reason="root E2E gated by MOLT_L3_OBSERVER_E2E=1 (requires root)",
)
@pytest.mark.parametrize(
    "mode", ["writev", "sendmmsg", "nonblock", "scm_rights", "clone_files"])
def test_root_e2e_bypass_modes(tmp_path, mode):
    build = Path(os.environ.get("MOLT_L3_OBSERVER_BUILD",
                                str(tmp_path / "build")))
    if not (build / "socket.bpf.o").is_file():
        p = subprocess.run(["bash", str(OBS / "build.sh"), str(build)],
                           capture_output=True, text=True, timeout=180)
        assert p.returncode == 0, p.stderr[-2000:]
    assert (build / "synth" / "bypass").is_file()

    out = tmp_path / mode
    out.mkdir()
    port_file = out / "receiver.port"
    ready_rx = out / "receiver.ready"
    ready_col = out / "collector.ready"
    receiver = subprocess.Popen([
        sys.executable, str(OBS / "receiver.py"),
        "--out", str(out), "--port-file", str(port_file),
        "--ready-file", str(ready_rx), "--duration-ms", "15000",
    ])
    try:
        _wait_file(ready_rx)
        target = int(port_file.read_text().strip())
        collector = subprocess.Popen(
            [str(build / "socket_collector"),
             "--object", str(build / "socket.bpf.o"),
             "--out", str(out), "--duration-ms", "10000",
             "--ready-file", str(ready_col)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            _wait_file(ready_col)
            p = subprocess.run(
                [str(build / "synth" / "bypass"), mode,
                 "--port", str(target)],
                capture_output=True, text=True, timeout=20)
            assert p.returncode == 0, p.stdout + p.stderr
            summary = json.loads(p.stdout)
            assert summary["ok"] is True
            assert summary["mode"] == mode
            assert summary["bytes"] > 0
            if mode == "scm_rights":
                assert summary["child_pid"] != summary["parent_pid"]
            if mode == "clone_files":
                assert summary["send_tid"] != summary["connect_tid"]
            if mode == "nonblock":
                assert summary["eainprogress"] is True
                assert summary["so_error"] == 0
            assert collector.stdin is not None
            collector.stdin.write(b"x\n")
            collector.stdin.flush()
            collector.wait(timeout=15)
            assert collector.returncode == 0, \
                collector.stderr.read().decode(errors="replace")
        finally:
            _stop(collector if collector.poll() is None else collector)
        receiver.terminate()
        receiver.wait(timeout=10)
        assert receiver.returncode == 0
        v = subprocess.run(
            [sys.executable, str(OBS / "verify_stream.py"), str(out),
             "--mode", mode, "--port", str(target)],
            capture_output=True, text=True, timeout=20)
        res = json.loads(v.stdout)
        # fail-closed: any ambiguity must surface as FAIL/BLOCKED, not PASS
        assert res["verdict"] in ("PASS", "FAIL", "BLOCKED")
        if res["verdict"] != "PASS":
            assert any(f in res["failures"] for f in
                       ("ambiguous_submit", "multiple_submit",
                        "ingress_without_submit", "submit_count",
                        "socket_identity_mismatch", "file_identity_mismatch"))
        else:
            assert v.returncode == 0
        # E2E assertions require actual coverage of each bypass mode
        assert res["verdict"] == "PASS", res
    finally:
        _stop(receiver)
