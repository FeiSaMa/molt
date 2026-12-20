#!/usr/bin/env python3
"""M3a independent loopback HTTP/1.1 receiver (stdlib only).

Records raw stream chunks before parsing, then records one parsed REQUEST
boundary, replies 200 and writes receiver_seal.json on exit.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import socket
import sys
import time
from pathlib import Path

SCHEMA = 1


class Receiver:
    def __init__(self, out: Path) -> None:
        self.out = out
        self.events_path = out / "receiver.jsonl"
        self.events = self.events_path.open("wb")
        self.sha = hashlib.sha256()
        self.bytes_written = 0
        self.counters = {
            "accepts": 0,
            "recv_events": 0,
            "requests": 0,
            "parse_errors": 0,
        }
        self.io_error = False
        self.conn_id = 0

    def emit(self, obj: dict) -> None:
        line = (json.dumps(obj, separators=(",", ":"), sort_keys=True) + "\n").encode()
        try:
            self.events.write(line)
            self.events.flush()
        except OSError:
            self.io_error = True
            return
        self.sha.update(line)
        self.bytes_written += len(line)

    def close(self) -> None:
        try:
            self.events.flush()
            os.fsync(self.events.fileno())
        except OSError:
            self.io_error = True
        try:
            self.events.close()
        except OSError:
            self.io_error = True


def parse_one_request(buf: bytearray) -> tuple[dict | None, int, str]:
    """Return (info, total_len, err). info has method, path, sha256."""
    idx = buf.find(b"\r\n\r\n")
    if idx < 0:
        return None, 0, "incomplete_headers"
    head_end = idx + 4
    lines = bytes(buf[:idx]).split(b"\r\n")
    try:
        parts = lines[0].decode("ascii").split(" ")
        if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
            return None, 0, "bad_request_line"
        method, path = parts[0], parts[1]
    except (UnicodeDecodeError, IndexError):
        return None, 0, "bad_request_line"
    cl = None
    close_conn = False
    for raw in lines[1:]:
        try:
            line = raw.decode("ascii")
        except UnicodeDecodeError:
            return None, 0, "bad_header"
        if ":" not in line:
            return None, 0, "bad_header"
        name, value = line.split(":", 1)
        lname = name.strip().lower()
        if lname == "content-length":
            try:
                cl = int(value.strip())
            except ValueError:
                return None, 0, "bad_content_length"
            if cl < 0:
                return None, 0, "bad_content_length"
        elif lname == "connection" and value.strip().lower() == "close":
            close_conn = True
    if cl is None:
        return None, 0, "missing_content_length"
    total = head_end + cl
    if len(buf) < total:
        return None, 0, "incomplete_body"
    req = bytes(buf[:total])
    return {
        "method": method,
        "path": path,
        "sha256": hashlib.sha256(req).hexdigest(),
        "close": close_conn,
    }, total, ""


def handle_conn(rx: Receiver, conn: socket.socket, client_port: int, server_port: int, stop_at: float) -> None:
    rx.conn_id += 1
    cid = rx.conn_id
    rx.counters["accepts"] += 1
    rx.emit({
        "schema": SCHEMA,
        "kind": "accept",
        "conn_id": cid,
        "client_port": client_port,
        "server_port": server_port,
    })
    conn.settimeout(0.5)
    buf = bytearray()
    base_offset = 0
    offset = 0
    seq = 0
    request_seq = 0
    done = False
    failed = False
    while not done and not failed:
        if time.monotonic() >= stop_at or rx_stopped():
            break
        try:
            chunk = conn.recv(65536)
        except TimeoutError:
            continue
        except OSError:
            break
        if not chunk:
            break
        start = offset
        offset += len(chunk)
        rx.counters["recv_events"] += 1
        rx.emit({
            "schema": SCHEMA,
            "kind": "recv",
            "conn_id": cid,
            "seq": seq,
            "offset": start,
            "len": len(chunk),
            "sha256": hashlib.sha256(chunk).hexdigest(),
        })
        seq += 1
        buf.extend(chunk)
        while True:
            info, total, err = parse_one_request(buf)
            if info is None:
                if err == "incomplete_headers" or err == "incomplete_body":
                    break
                rx.counters["parse_errors"] += 1
                rx.emit({
                    "schema": SCHEMA,
                    "kind": "error",
                    "conn_id": cid,
                    "reason": err,
                })
                failed = True
                break
            rx.counters["requests"] += 1
            rx.emit({
                "schema": SCHEMA,
                "kind": "request",
                "conn_id": cid,
                "request_seq": request_seq,
                "offset": base_offset,
                "len": total,
                "method": info["method"],
                "path": info["path"],
                "sha256": info["sha256"],
            })
            request_seq += 1
            base_offset += total
            del buf[:total]
            close_conn = bool(info.get("close"))
            try:
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n"
                    b"Connection: " + (b"close" if close_conn else b"keep-alive")
                    + b"\r\n\r\nOK"
                )
            except OSError:
                failed = True
                break
            if close_conn:
                done = True
                break
    if not done and not failed and buf:
        rx.counters["parse_errors"] += 1
        rx.emit({
            "schema": SCHEMA,
            "kind": "error",
            "conn_id": cid,
            "reason": "eof_without_complete_request",
        })
    rx.emit({
        "schema": SCHEMA,
        "kind": "eof",
        "conn_id": cid,
        "total_len": offset,
        "requests": request_seq,
        "complete": done or failed,
    })
    try:
        conn.close()
    except OSError:
        pass


_STOP = False


def rx_stopped() -> bool:
    return _STOP


def on_signal(_sig: int, _frame: object) -> None:
    global _STOP
    _STOP = True


def atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--port-file", required=True)
    ap.add_argument("--ready-file", required=True)
    ap.add_argument("--duration-ms", type=int, required=True)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--family", choices=("inet", "inet6"), default="inet")
    args = ap.parse_args(argv)
    if args.duration_ms <= 0:
        ap.error("--duration-ms must be positive")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    port_file = Path(args.port_file)
    ready_file = Path(args.ready_file)
    port_file.parent.mkdir(parents=True, exist_ok=True)
    ready_file.parent.mkdir(parents=True, exist_ok=True)

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    started = time.monotonic()
    start_mono_ns = time.monotonic_ns()
    stop_at = started + args.duration_ms / 1000.0
    exit_reason = "duration"
    rx = Receiver(out)
    family = socket.AF_INET6 if (args.family == "inet6" or ":" in args.host) else socket.AF_INET
    lsock = socket.socket(family, socket.SOCK_STREAM)
    lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lsock.bind((args.host, 0))
    lsock.listen(16)
    lsock.settimeout(0.1)
    server_port = lsock.getsockname()[1]
    atomic_write(port_file, f"{server_port}\n")
    atomic_write(ready_file, "ready\n")

    try:
        while time.monotonic() < stop_at and not rx_stopped():
            try:
                conn, addr = lsock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            try:
                handle_conn(rx, conn, int(addr[1]), server_port, stop_at)
            except Exception:
                rx.counters["parse_errors"] += 1
                rx.emit({"schema": SCHEMA, "kind": "error", "conn_id": rx.conn_id, "reason": "internal_error"})
        if rx_stopped():
            exit_reason = "signal"
    except Exception:
        exit_reason = "error"
        rx.io_error = True
    finally:
        try:
            lsock.close()
        except OSError:
            pass
    if rx.io_error:
        exit_reason = "error"
    rx.close()

    events_sha = rx.sha.hexdigest()
    seal = {
        "schema": SCHEMA,
        "complete": not rx.io_error,
        "exit_reason": exit_reason,
        "files": {
            "receiver.jsonl": {
                "bytes": rx.bytes_written,
                "sha256": events_sha,
            }
        },
        "counters": rx.counters,
        "server_port": server_port,
        "started_ns": start_mono_ns,
        "ended_ns": time.monotonic_ns(),
    }
    seal_path = out / "receiver_seal.json"
    tmp = seal_path.with_name("receiver_seal.json.tmp")
    tmp.write_text(json.dumps(seal, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(seal_path)
    return 0 if not rx.io_error else 1


if __name__ == "__main__":
    sys.exit(main())
