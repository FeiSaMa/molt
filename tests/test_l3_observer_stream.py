"""M3a stream verifier unit tests + optional compile smoke + root E2E."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
OBS = REPO / "tools" / "l3_observer"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("verify_stream", OBS / "verify_stream.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


verify_stream = _load_verifier()


def _jsonl_bytes(records: list[dict]) -> bytes:
    return b"".join((json.dumps(r, sort_keys=True) + "\n").encode() for r in records)


def _write_fixture(
    tmp_path: Path,
    *,
    mode: str = "single",
    port: int = 18080,
    socket_records: list[dict] | None = None,
    receiver_records: list[dict] | None = None,
    omit: set[str] | None = None,
    socket_counter_overrides: dict | None = None,
    receiver_counter_overrides: dict | None = None,
    socket_event_read_error: bool = False,
    bad_socket_seal_sha: bool = False,
    bad_receiver_seal_complete: bool = False,
) -> Path:
    omit = omit or set()
    out = tmp_path / "out"
    out.mkdir(parents=True, exist_ok=True)

    request_len = 100
    if socket_records is None:
        connect = {
            "schema": 3, "kind": "connect", "cpu": 0, "seq": 1,
            "pid": 100, "tgid": 100, "comm": "producer",
            "sock": 1234, "file": 1, "sk": 2, "sk_cookie": 3,
            "len": 0, "ret": 0, "family": 2, "type": 1,
            "peer_family": 2, "peer_port": port, "peer_addr": "127.0.0.1",
            "local_port": 40000, "remote_port": port, "sockaddr_len": 16,
            "read_error_bits": 0,
        }
        submit = {
            "schema": 3, "kind": "submit", "cpu": 0, "seq": 2,
            "pid": 100, "tgid": 100, "comm": "producer",
            "sock": 1234, "file": 1, "sk": 2, "sk_cookie": 3,
            "len": request_len, "ret": request_len, "family": 2, "type": 1,
            "peer_family": 2, "peer_port": port, "peer_addr": "127.0.0.1",
            "local_port": 40000, "remote_port": port, "sockaddr_len": 16,
            "read_error_bits": 0,
        }
        if mode == "refused":
            connect["ret"] = -111
            socket_records = [connect]
        else:
            socket_records = [connect, submit]
    if socket_event_read_error and socket_records:
        socket_records[0]["read_error_bits"] = 1

    if receiver_records is None:
        if mode == "refused":
            receiver_records = []
        else:
            receiver_records = [
                {"schema": 1, "kind": "accept", "conn_id": 1,
                 "client_port": 40000, "server_port": port},
                {"schema": 1, "kind": "recv", "conn_id": 1, "seq": 0,
                 "offset": 0, "len": request_len,
                 "sha256": hashlib.sha256(b"x" * request_len).hexdigest()},
                {"schema": 1, "kind": "request", "conn_id": 1, "request_seq": 0,
                 "offset": 0, "len": request_len, "method": "POST", "path": "/l3",
                 "sha256": hashlib.sha256(b"x" * request_len).hexdigest()},
            ]

    sock_bytes = _jsonl_bytes(socket_records)
    rx_bytes = _jsonl_bytes(receiver_records)
    (out / "socket_events.jsonl").write_bytes(sock_bytes)
    (out / "receiver.jsonl").write_bytes(rx_bytes)

    counters = {
        "eligible": len(socket_records), "submitted": len(socket_records),
        "reserve_fail": 0, "read_err": 0, "map_err": 0, "discard": 0,
        "consumed": len(socket_records), "bad_records": 0, "stable": True,
        "lost": 0, "per_cpu": [],
    }
    if socket_counter_overrides:
        counters.update(socket_counter_overrides)
    sock_seal = {
        "schema": 3, "complete": True, "collector": "socket_collector",
        "stop_reason": "stdin", "cpus": [0], "counters": counters,
        "events": {
            "file": "socket_events.jsonl", "bytes": len(sock_bytes),
            "sha256": ("0" * 64) if bad_socket_seal_sha else hashlib.sha256(sock_bytes).hexdigest(),
        },
    }
    rx_counters = {
        "accepts": sum(1 for r in receiver_records if r.get("kind") == "accept"),
        "recv_events": sum(1 for r in receiver_records if r.get("kind") == "recv"),
        "requests": sum(1 for r in receiver_records if r.get("kind") == "request"),
        "parse_errors": 0,
    }
    if receiver_counter_overrides:
        rx_counters.update(receiver_counter_overrides)
    rx_seal = {
        "schema": 1, "complete": not bad_receiver_seal_complete,
        "exit_reason": "signal", "server_port": port,
        "files": {"receiver.jsonl": {"bytes": len(rx_bytes),
                                     "sha256": hashlib.sha256(rx_bytes).hexdigest()}},
        "counters": rx_counters, "started_ns": 0, "ended_ns": 1,
    }
    if "socket_seal" not in omit:
        (out / "socket_seal.json").write_text(json.dumps(sock_seal), encoding="utf-8")
    if "receiver_seal" not in omit:
        (out / "receiver_seal.json").write_text(json.dumps(rx_seal), encoding="utf-8")
    if "socket_events" in omit:
        (out / "socket_events.jsonl").unlink()
    if "receiver_events" in omit:
        (out / "receiver.jsonl").unlink()
    return out


def test_positive_single(tmp_path):
    out = _write_fixture(tmp_path, mode="single")
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "PASS", res
    assert res["exit_code"] == 0


def test_positive_refused(tmp_path):
    out = _write_fixture(tmp_path, mode="refused")
    res = verify_stream.verify(out, "refused", 18080)
    assert res["verdict"] == "PASS", res
    assert res["exit_code"] == 0


def test_missing_socket_seal_blocked(tmp_path):
    out = _write_fixture(tmp_path, omit={"socket_seal"})
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "BLOCKED"
    assert "missing:socket_seal.json" in res["gaps"]


def test_missing_receiver_seal_blocked(tmp_path):
    out = _write_fixture(tmp_path, omit={"receiver_seal"})
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "BLOCKED"


def test_reserve_fail_blocked(tmp_path):
    out = _write_fixture(
        tmp_path,
        socket_counter_overrides={"eligible": 3, "reserve_fail": 1, "lost": 1},
    )
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "BLOCKED"
    assert any("reserve_fail" in g for g in res["gaps"])


def test_seal_sha_mismatch_blocked(tmp_path):
    out = _write_fixture(tmp_path, bad_socket_seal_sha=True)
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "BLOCKED"


def test_read_error_blocked(tmp_path):
    out = _write_fixture(tmp_path, socket_event_read_error=True)
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "BLOCKED"


def test_receiver_incomplete_blocked(tmp_path):
    out = _write_fixture(tmp_path, bad_receiver_seal_complete=True)
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "BLOCKED"


def test_missing_request_blocked(tmp_path):
    records = [
        {"schema": 1, "kind": "accept", "conn_id": 1,
         "client_port": 40000, "server_port": 18080},
        {"schema": 1, "kind": "recv", "conn_id": 1, "seq": 0, "offset": 0,
         "len": 100, "sha256": "0" * 64},
    ]
    out = _write_fixture(tmp_path, receiver_records=records)
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "BLOCKED"
    assert "missing_request_boundary" in res["gaps"]


def test_ingress_without_submit_fail(tmp_path):
    connect_only = [{
        "schema": 3, "kind": "connect", "cpu": 0, "seq": 1,
        "pid": 100, "tgid": 100, "comm": "producer",
        "sock": 1234, "file": 1, "sk": 2, "sk_cookie": 3, "len": 0,
        "ret": 0, "family": 2, "type": 1, "peer_family": 2,
        "peer_port": 18080, "peer_addr": "127.0.0.1", "local_port": 40000,
        "remote_port": 18080, "sockaddr_len": 16, "read_error_bits": 0,
    }]
    out = _write_fixture(tmp_path, socket_records=connect_only)
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "FAIL"
    assert "ingress_without_submit" in res["failures"]


def test_len_mismatch_fail(tmp_path):
    port = 18080
    sock = [
        {"schema": 3, "kind": "connect", "sock": 1234, "peer_port": port,
         "local_port": 40000, "remote_port": port, "ret": 0, "len": 0,
         "read_error_bits": 0},
        {"schema": 3, "kind": "submit", "sock": 1234, "peer_port": port,
         "local_port": 40000, "remote_port": port, "ret": 99, "len": 99,
         "read_error_bits": 0},
    ]
    out = _write_fixture(tmp_path, socket_records=sock)
    res = verify_stream.verify(out, "single", port)
    assert res["verdict"] == "FAIL"
    assert "len_mismatch" in res["failures"]


def test_offset_hole_fail(tmp_path):
    rx = [
        {"schema": 1, "kind": "accept", "conn_id": 1,
         "client_port": 40000, "server_port": 18080},
        {"schema": 1, "kind": "recv", "conn_id": 1, "seq": 0,
         "offset": 0, "len": 40, "sha256": "0" * 64},
        {"schema": 1, "kind": "recv", "conn_id": 1, "seq": 1,
         "offset": 50, "len": 60, "sha256": "0" * 64},
        {"schema": 1, "kind": "request", "conn_id": 1, "request_seq": 0,
         "offset": 0, "len": 100, "method": "POST", "path": "/l3",
         "sha256": "0" * 64},
    ]
    out = _write_fixture(tmp_path, receiver_records=rx)
    res = verify_stream.verify(out, "single", 18080)
    assert res["verdict"] == "FAIL"
    assert "offset_gap" in res["failures"]


def test_refused_with_ingress_fail(tmp_path):
    rx = [
        {"schema": 1, "kind": "accept", "conn_id": 1,
         "client_port": 40000, "server_port": 18080},
    ]
    out = _write_fixture(tmp_path, mode="refused", receiver_records=rx)
    res = verify_stream.verify(out, "refused", 18080)
    assert res["verdict"] == "FAIL"
    assert "unexpected_ingress" in res["failures"]


def test_refused_wrong_errno_fail(tmp_path):
    port = 18080
    sock = [{"schema": 3, "kind": "connect", "sock": 1234, "peer_port": port,
             "local_port": 40000, "remote_port": port, "ret": -13, "len": 0,
             "read_error_bits": 0}]
    out = _write_fixture(tmp_path, mode="refused", socket_records=sock)
    res = verify_stream.verify(out, "refused", port)
    assert res["verdict"] == "FAIL"


def _multi_records(
    port: int,
    n: int,
    *,
    same_identity: bool = False,
    pid: int = 100,
    submit_pid: int | None = None,
    start_client_port: int = 40000,
    sock_base: int = 1234,
    request_len: int = 100,
) -> tuple[list[dict], list[dict]]:
    socket_records: list[dict] = []
    receiver_records: list[dict] = []
    for i in range(n):
        cp = start_client_port if same_identity else start_client_port + i
        sock = sock_base if same_identity else sock_base + i
        fid = 1 if same_identity else 1 + i
        seq = 1 + 2 * i
        spid = pid if submit_pid is None else submit_pid
        base = {
            "schema": 3, "cpu": 0, "comm": "producer",
            "sock": sock, "file": fid, "sk": 2, "sk_cookie": 3,
            "family": 2, "type": 1, "peer_family": 2,
            "peer_port": port, "peer_addr": "127.0.0.1",
            "local_port": cp, "remote_port": port,
            "sockaddr_len": 16, "read_error_bits": 0,
        }
        connect = {
            **base, "kind": "connect", "seq": seq, "pid": pid,
            "tgid": pid, "len": 0, "ret": 0,
        }
        submit = {
            **base, "kind": "submit", "seq": seq + 1, "pid": spid,
            "tgid": spid, "len": request_len, "ret": request_len,
        }
        socket_records.extend([connect, submit])
        cid = i + 1
        digest = hashlib.sha256(f"req-{i}".encode()).hexdigest()
        receiver_records.extend([
            {"schema": 1, "kind": "accept", "conn_id": cid,
             "client_port": cp, "server_port": port},
            {"schema": 1, "kind": "recv", "conn_id": cid, "seq": 0,
             "offset": 0, "len": request_len, "sha256": digest},
            {"schema": 1, "kind": "request", "conn_id": cid, "request_seq": 0,
             "offset": 0, "len": request_len, "method": "POST", "path": "/l3",
             "sha256": digest},
        ])
    return socket_records, receiver_records


@pytest.mark.parametrize("mode", ["reuse", "aba"])
def test_positive_multi_connections(tmp_path, mode):
    port = 18080
    sock, rx = _multi_records(port, 3)
    out = _write_fixture(tmp_path, mode=mode, port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, mode, port)
    assert res["verdict"] == "PASS", res
    assert res["checks"]["attributable_connections"] == 3


def test_positive_aba_reused_identity(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 3, same_identity=True)
    out = _write_fixture(tmp_path, mode="aba", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "aba", port)
    assert res["verdict"] == "PASS", res
    assert res["checks"]["attributable_connections"] == 3


def test_positive_dup2_single_ofd(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 1)
    out = _write_fixture(tmp_path, mode="dup2", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "dup2", port)
    assert res["verdict"] == "PASS", res


def test_positive_cross_process_pid_diff(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 1, pid=100, submit_pid=200)
    out = _write_fixture(tmp_path, mode="cross_process", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "cross_process", port)
    assert res["verdict"] == "PASS", res


def test_pid_mismatch_non_cross_process_fail(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 1, pid=100, submit_pid=200)
    out = _write_fixture(tmp_path, mode="reuse", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "reuse", port)
    assert res["verdict"] == "FAIL"
    assert "pid_mismatch" in res["failures"]


def test_submit_replay_duplicate_seq_fail(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 1)
    sock.append(dict(sock[1]))
    out = _write_fixture(tmp_path, mode="reuse", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "reuse", port)
    assert res["verdict"] == "FAIL"
    assert "submit_replay" in res["failures"]
    assert "duplicate_socket_seq" in res["failures"]


def test_submit_matched_two_conns_fail(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 2, same_identity=True)
    # drop second submit: one submit cannot attribute two connections
    sock = [sock[0], sock[1], sock[2]]
    out = _write_fixture(tmp_path, mode="aba", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "aba", port)
    assert res["verdict"] == "FAIL"
    assert "submit_shared_by_multiple_conns" in res["failures"]


def test_multi_missing_request_blocked(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 2)
    rx = [r for r in rx if not (r.get("conn_id") == 2 and r.get("kind") == "request")]
    out = _write_fixture(tmp_path, mode="reuse", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "reuse", port)
    assert res["verdict"] == "BLOCKED"
    assert "missing_request_boundary" in res["gaps"]


def test_multi_missing_recv_fail(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 2)
    rx = [r for r in rx if not (r.get("conn_id") == 2 and r.get("kind") == "recv")]
    out = _write_fixture(tmp_path, mode="reuse", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "reuse", port)
    assert res["verdict"] == "FAIL"
    assert "recv_missing" in res["failures"]


def test_multi_seal_counter_mismatch_blocked(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 2)
    out = _write_fixture(tmp_path, mode="reuse", port=port,
                         socket_records=sock, receiver_records=rx,
                         receiver_counter_overrides={"accepts": 1})
    res = verify_stream.verify(out, "reuse", port)
    assert res["verdict"] == "BLOCKED"
    assert "receiver_seal:accept_count_mismatch" in res["gaps"]


def test_multi_duplicate_recv_seq_fail(tmp_path):
    port = 18080
    sock, rx = _multi_records(port, 1)
    dup = dict(next(r for r in rx if r.get("kind") == "recv"))
    rx.insert(2, dup)
    out = _write_fixture(tmp_path, mode="dup2", port=port,
                         socket_records=sock, receiver_records=rx)
    res = verify_stream.verify(out, "dup2", port)
    assert res["verdict"] == "FAIL"
    assert "duplicate_recv_seq" in res["failures"]


def test_compile_smoke(tmp_path):
    if not shutil.which("clang") or not shutil.which("bpftool") or not Path("/sys/kernel/btf/vmlinux").is_file():
        pytest.skip("clang/bpftool/kernel BTF unavailable")
    if not Path("/usr/include/bpf/bpf_helpers.h").is_file():
        pytest.skip("missing libbpf headers")
    build = tmp_path / "build"
    p = subprocess.run(["bash", str(OBS / "build.sh"), str(build)],
                       capture_output=True, text=True, timeout=180)
    assert p.returncode == 0, p.stderr[-2000:]
    for name in ("socket.bpf.o", "socket_collector", "synth/producer"):
        assert (build / name).is_file()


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
    os.environ.get("MOLT_L3_OBSERVER_E2E") != "1" or not hasattr(os, "geteuid") or os.geteuid() != 0,
    reason="root E2E gated by MOLT_L3_OBSERVER_E2E=1 (requires root)",
)
def test_root_e2e_single_and_refused(tmp_path):
    build = Path(os.environ.get("MOLT_L3_OBSERVER_BUILD", str(tmp_path / "build")))
    if not (build / "socket.bpf.o").is_file():
        p = subprocess.run(["bash", str(OBS / "build.sh"), str(build)],
                           capture_output=True, text=True, timeout=180)
        assert p.returncode == 0, p.stderr[-2000:]

    def run_case(mode: str) -> None:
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
            server_port = int(port_file.read_text().strip())
            collector = subprocess.Popen(
                [str(build / "socket_collector"), "--object", str(build / "socket.bpf.o"),
                 "--out", str(out), "--duration-ms", "10000",
                 "--ready-file", str(ready_col)],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            try:
                _wait_file(ready_col)
                if mode == "single":
                    target = server_port
                    p = subprocess.run(
                        [str(build / "synth/producer"), "single", "--port", str(target)],
                        capture_output=True, text=True, timeout=10)
                    assert p.returncode == 0, p.stdout + p.stderr
                    summary = json.loads(p.stdout)
                    assert summary["ok"] is True
                else:
                    s = socket.socket()
                    s.bind(("127.0.0.1", 0))
                    target = s.getsockname()[1]
                    s.close()
                    p = subprocess.run(
                        [str(build / "synth/producer"), "refused", "--port", str(target)],
                        capture_output=True, text=True, timeout=10)
                    assert p.returncode == 0, p.stdout + p.stderr
                assert collector.stdin is not None
                collector.stdin.write(b"x\n")
                collector.stdin.flush()
                collector.wait(timeout=15)
                assert collector.returncode == 0, collector.stderr.read().decode(errors="replace")
            finally:
                _stop(collector if collector.poll() is None else collector)
            receiver.terminate()
            receiver.wait(timeout=10)
            assert receiver.returncode == 0
            v = subprocess.run(
                [sys.executable, str(OBS / "verify_stream.py"), str(out),
                 "--mode", mode, "--port", str(target)],
                capture_output=True, text=True, timeout=20)
            assert v.returncode == 0, v.stdout + v.stderr
            assert json.loads(v.stdout)["verdict"] == "PASS"
        finally:
            _stop(receiver)

    run_case("single")
    run_case("refused")


@pytest.mark.skipif(
    os.environ.get("MOLT_L3_OBSERVER_E2E") != "1" or not hasattr(os, "geteuid") or os.geteuid() != 0,
    reason="root E2E gated by MOLT_L3_OBSERVER_E2E=1 (requires root)",
)
@pytest.mark.parametrize("mode", ["dup2", "reuse", "cross_process", "aba"])
def test_root_e2e_shared_reuse_replay_modes(tmp_path, mode):
    build = Path(os.environ.get("MOLT_L3_OBSERVER_BUILD", str(tmp_path / "build")))
    if not (build / "socket.bpf.o").is_file():
        p = subprocess.run(["bash", str(OBS / "build.sh"), str(build)],
                           capture_output=True, text=True, timeout=180)
        assert p.returncode == 0, p.stderr[-2000:]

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
            [str(build / "socket_collector"), "--object", str(build / "socket.bpf.o"),
             "--out", str(out), "--duration-ms", "10000",
             "--ready-file", str(ready_col)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            _wait_file(ready_col)
            p = subprocess.run(
                [str(build / "synth/producer"), mode, "--port", str(target)],
                capture_output=True, text=True, timeout=20)
            assert p.returncode == 0, p.stdout + p.stderr
            summary = json.loads(p.stdout)
            assert summary["ok"] is True
            assert summary["mode"] == mode
            assert collector.stdin is not None
            collector.stdin.write(b"x\n")
            collector.stdin.flush()
            collector.wait(timeout=15)
            assert collector.returncode == 0, collector.stderr.read().decode(errors="replace")
        finally:
            _stop(collector if collector.poll() is None else collector)
        receiver.terminate()
        receiver.wait(timeout=10)
        assert receiver.returncode == 0
        v = subprocess.run(
            [sys.executable, str(OBS / "verify_stream.py"), str(out),
             "--mode", mode, "--port", str(target)],
            capture_output=True, text=True, timeout=20)
        assert v.returncode == 0, v.stdout + v.stderr
        assert json.loads(v.stdout)["verdict"] == "PASS"
    finally:
        _stop(receiver)
