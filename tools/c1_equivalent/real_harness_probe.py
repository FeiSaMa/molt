"""Explicitly authorized, Linux-only startup calibration for a trusted harness binary."""

from __future__ import annotations

import argparse
import base64
import errno
import json
import math
import os
import secrets
import socket
import stat
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from . import harness_runtime
from . import http_transport as http
from . import ws_transport as ws
from .gate import EXIT
from .real_e1 import (
    _STREAM_LIMIT,
    DiagnosticError,
    _Candidate,
    _Child,
    _ensure_new_dir,
    _group_members,
    _interrupts,
    _Processes,
    _RunRoot,
    _validate_evidence_dir,
    _write_new,
)

HOST = harness_runtime.LOOPBACK_HOST
WIRE_LIMIT = 1024 * 1024
POLL = 0.02
CLEANUP_GRACE = 0.5
MARKERS = {"diagnostic": True, "formal": False, "synthetic": True}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise DiagnosticError("invalid_arguments", message)


def _json(data: object) -> bytes:
    return (json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def _listeners(port: int) -> list[dict[str, str]]:
    # Read both families. A wildcard or second listener is ambiguous and is rejected.
    return [
        {"family": family, "address_hex": fields[1].split(":")[0], "inode": fields[9]}
        for family in ("tcp", "tcp6")
        for line in Path(f"/proc/net/{family}").read_text().splitlines()[1:]
        if (fields := line.split())[3] == "0A" and int(fields[1].split(":")[1], 16) == port
    ]


def _owned_listener(port: int, pid: int) -> dict[str, Any] | None:
    listeners = _listeners(port)
    if not listeners:
        return None
    if len(listeners) != 1 or (listeners[0]["family"], listeners[0]["address_hex"]) != (
        "tcp",
        socket.inet_aton(HOST)[::-1].hex().upper(),
    ):
        raise DiagnosticError("ambiguous_or_non_loopback_listener")
    listener = listeners[0]
    for member in (pid, *_group_members(pid)):
        try:
            for entry in Path(f"/proc/{member}/fd").iterdir():
                try:
                    if os.readlink(entry) == f"socket:[{listener['inode']}]":
                        return {**listener, "owner_pid": member}
                except FileNotFoundError:
                    continue
        except (FileNotFoundError, ProcessLookupError):
            continue
    raise DiagnosticError("listener_not_owned_by_process_group")


def _reserve(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((HOST, port))
        if _listeners(sock.getsockname()[1]):
            raise DiagnosticError("port_already_listening")
    except BaseException:
        sock.close()
        raise
    return sock


class _CapturedChild(_Child):
    stderr_tail = b""

    def drain(self, selector, fd: int, name: str) -> None:
        try:
            chunk = os.read(fd, 16384)
        except BlockingIOError:
            return
        if not chunk:
            self.close_pipe(selector, fd)
            return
        self.byte_counts[name] += len(chunk)
        self.data[name].extend(chunk[: _STREAM_LIMIT - len(self.data[name])])
        if name == "stderr":
            self.stderr_tail = (self.stderr_tail + chunk)[-400:]


class _HarnessProcesses(_Processes):
    def spawn(self, argv: list[str], cwd: Path, env: dict[str, str]) -> _CapturedChild:
        self.check_interrupt()
        child = _CapturedChild(argv, cwd, env)
        self.children.append(child)
        child.attach(self.selector)
        return child


class _Probe:
    def __init__(
        self, processes: _HarnessProcesses, child: _CapturedChild, port: int, deadline: float
    ) -> None:
        self.processes = processes
        self.child = child
        self.port = port
        self.deadline = deadline
        self.listener: dict[str, Any] | None = None
        self.evidence: dict[str, bytes | bytearray] = {}

    def check(self) -> float:
        self.processes.pump(0)
        self.processes.check_interrupt()
        if self.child.overflow():
            raise DiagnosticError("output_limit_exceeded")
        if self.child.exited():
            raise DiagnosticError("process_exited_early")
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise DiagnosticError("deadline_exceeded")
        return min(left, POLL)

    def connect(self) -> socket.socket:
        timeout = self.check()
        if self.listener is not None:
            self.check_listener()
        return socket.create_connection((HOST, self.port), timeout=timeout)

    def check_listener(self) -> None:
        if _owned_listener(self.port, self.child.pid) != self.listener:
            raise DiagnosticError("listener_changed")

    def ready(self) -> dict[str, Any]:
        while True:
            wait = self.check()
            listener = _owned_listener(self.port, self.child.pid)
            if listener is not None:
                try:
                    with self.connect():
                        self.listener = listener
                        return listener
                except OSError as exc:
                    if not isinstance(exc, TimeoutError) and exc.errno != errno.ECONNREFUSED:
                        raise
            self.processes.pump(wait)

    def send(self, sock: socket.socket, data: bytes, sent: bytearray) -> None:
        if len(sent) + len(data) > WIRE_LIMIT:
            raise DiagnosticError("wire_limit_exceeded")
        while data:
            sock.settimeout(self.check())
            try:
                count = sock.send(data)
            except TimeoutError:
                continue
            if not count:
                raise DiagnosticError("socket_send_closed")
            sent.extend(data[:count])
            data = data[count:]

    def read(self, sock: socket.socket, received: bytearray) -> bytes:
        while True:
            sock.settimeout(self.check())
            try:
                data = sock.recv(min(8192, WIRE_LIMIT - len(received) + 1))
            except TimeoutError:
                continue
            remaining = WIRE_LIMIT - len(received)
            received.extend(data[:remaining])
            if len(data) > remaining:
                raise DiagnosticError("wire_limit_exceeded")
            return data

    def capture(self, name: str) -> tuple[bytearray, bytearray]:
        sent, received = bytearray(), bytearray()
        self.evidence[f"{name}.tx.bin"] = sent
        self.evidence[f"{name}.rx.bin"] = received
        return sent, received

    def http_get(self, path: str, name: str) -> dict[str, Any]:
        sent, received = self.capture(name)
        request = http.HttpRequest(
            "GET", path, (("Host", f"{HOST}:{self.port}"), ("Connection", "close"))
        )
        with self.connect() as sock:
            self.send(sock, http.serialize_request(request), sent)
            # The serializer requests Connection: close. Complete framed replies
            # can be parsed before EOF even if the server leaves the socket open.
            while self.read(sock, received):
                try:
                    response = http.parse_response_bytes(received, max_bytes=WIRE_LIMIT)
                except http.HttpError as exc:
                    if exc.code == "truncated" or exc.message == "response without framing":
                        continue
                    raise
                break
            else:
                try:
                    response = http.parse_response_bytes(received, max_bytes=WIRE_LIMIT)
                except http.HttpError as exc:
                    if exc.message != "response without framing":
                        raise
                    # EOF delimits this reply. Preserve the original wire bytes.
                    headers, _, body = received.partition(b"\r\n\r\n")
                    length = f"\r\nContent-Length: {len(body)}\r\n\r\n".encode("ascii")
                    response = http.parse_response_bytes(
                        headers + length + body, max_bytes=WIRE_LIMIT
                    )
        body_ref = f"{name}.body.bin"
        self.evidence[body_ref] = response.body
        if response.status < 200:
            raise DiagnosticError("unexpected_http_informational_response", str(response.status))
        return {"path": path, "status": response.status, "body_ref": f"raw/{body_ref}"}

    def initialize(self, result: dict[str, Any]) -> None:
        sent, received = self.capture("ws")
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        with self.connect() as sock:
            self.send(sock, ws.build_handshake_request(HOST, self.port, "/", key), sent)
            while True:
                if not self.read(sock, received):
                    raise DiagnosticError("websocket_handshake_eof")
                try:
                    handshake = ws.verify_handshake_response(received, key)
                except ws.WsError as exc:
                    if exc.code == "truncated":
                        continue
                    raise
                break
            result["websocket_handshake_status"] = handshake.status
            payload = ws.encode_rpc_message(ws.build_initialize_request(1))
            self.send(sock, ws.encode_client_frame(ws.OP_TEXT, payload), sent)
            pending = bytearray(handshake.remaining)
            assembler = ws.MessageAssembler(max_bytes=WIRE_LIMIT)
            while True:
                self.check()
                try:
                    frame = ws.parse_server_frame(pending, max_bytes=WIRE_LIMIT)
                except ws.WsError as exc:
                    if exc.code != "truncated":
                        raise
                    if not (chunk := self.read(sock, received)):
                        raise DiagnosticError("websocket_response_eof") from exc
                    pending.extend(chunk)
                    continue
                del pending[: frame.consumed]
                for message in assembler.feed(frame):
                    if message.kind == "ping":
                        self.send(sock, ws.encode_client_frame(ws.OP_PONG, message.payload), sent)
                    elif message.kind == "text":
                        self.evidence["ws.message.bin"] = message.payload
                        event = ws.parse_rpc_payload(_strict_json(message.payload))
                        if event.kind == "notification":
                            continue
                        if event.kind != "response" or type(event.id) is not int or event.id != 1:
                            raise DiagnosticError("unexpected_websocket_rpc_event", event.kind)
                        result["initialize"] = {
                            "id": event.id,
                            "result": event.result,
                            "error": event.error,
                        }
                        if event.error is not None:
                            raise DiagnosticError("initialize_rpc_error")
                        return
                    elif message.kind != "pong":
                        raise DiagnosticError("unexpected_websocket_message", message.kind)


def _strict_json(payload: bytes) -> object:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def finite(value: str) -> float:
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("non-finite JSON number")
        return parsed

    return json.loads(
        payload.decode("utf-8"), object_pairs_hook=unique, parse_constant=finite, parse_float=finite
    )


def _socket_paths(root: Path) -> list[str]:
    def propagate(error: OSError) -> None:
        raise error

    found = []
    for base, dirs, files in os.walk(root, onerror=propagate, followlinks=False):
        for name in dirs + files:
            path = Path(base, name)
            if stat.S_ISSOCK(path.lstat().st_mode):
                found.append(str(path.relative_to(root)))
    return sorted(found)


def _record_error(result: dict[str, Any], exc: Exception) -> None:
    result["verdict"] = "BLOCKED"
    result["reason"] = getattr(exc, "reason", getattr(exc, "code", type(exc).__name__))
    result["detail"] = str(exc)


def _run(args: argparse.Namespace, result: dict[str, Any], raw: dict[str, Any]) -> None:
    if not args.allow_real_harness_probe:
        raise DiagnosticError("explicit_authorization_required")
    if args.harness_kind not in harness_runtime.HARNESS_KINDS:
        raise DiagnosticError("unsupported_harness", str(args.harness_kind))
    if not 0 <= args.port <= 65535:
        raise DiagnosticError("invalid_port")
    if not math.isfinite(args.deadline_seconds) or not 0 < args.deadline_seconds <= 120:
        raise DiagnosticError("invalid_deadline", "expected seconds in (0, 120]")
    candidate = _Candidate.check(args.binary, args.binary_sha256, "binary")
    result.update(
        harness_kind=args.harness_kind,
        binary=str(candidate.path),
        binary_sha256=candidate.sha256,
        deadline_seconds=args.deadline_seconds,
    )
    with _interrupts() as received, ExitStack() as stack:
        with _reserve(args.port) as reservation:
            port = reservation.getsockname()[1]
            result.update(
                host=HOST,
                port=port,
                tcp_connected=False,
                public_probe_requested=args.probe_public_service,
            )
            root = _RunRoot(Path("/tmp") / f"molt-c1h-{secrets.token_hex(8)}", stack)
            processes = _HarnessProcesses(root.path, received, CLEANUP_GRACE)
            stack.callback(processes.selector.close)
            child = probe = None
            try:
                plan = harness_runtime.build_launch_plan(
                    args.harness_kind, {"port": port}, root.path
                )
                private = {**dict(plan.private_dirs), "CODEX_HOME": str(root.path / "codex-home")}
                cwd = root.path / "cwd"
                env = {**plan.env, **private}
                for path in [*map(Path, private.values()), cwd]:
                    path.mkdir(mode=0o700)
                argv = [str(candidate.path), *plan.argv[1:]]
                raw["launch.json"] = _json({"argv": argv, "cwd": str(cwd), "env_allowlist": env})
                candidate.verify()
                root.verify()
                deadline = time.monotonic() + args.deadline_seconds
                # A child cannot inherit the reservation; ownership is checked after bind.
                reservation.close()
                child = processes.spawn(argv, cwd, env)
                result["process"] = child.facts()
                probe = _Probe(processes, child, port, deadline)
                listener = probe.ready()
                result.update(tcp_connected=True, listener=listener)
                if args.probe_public_service:
                    if args.harness_kind == "opencode":
                        result["http"] = []
                        for path, name in (("/", "http-root"), ("/api/session", "http-session")):
                            result["http"].append(probe.http_get(path, name))
                    else:
                        probe.initialize(result)
                probe.check_listener()
                probe.check()
                result.update(verdict="PASS", reason="calibration_observed")
            except Exception as exc:
                _record_error(result, exc)
            finally:
                reservation.close()
                if child is None and processes.children:
                    child = processes.children[0]
                cleanup: dict[str, Any] = {}
                result["cleanup"] = cleanup
                if child is not None:
                    result.setdefault("process", child.facts())
                    cleanup.update(
                        processes.stop(child, timed_out=result["reason"] == "deadline_exceeded")
                    )
                    cleanup["stderr_tail"] = child.stderr_tail.decode(errors="replace")
                    raw.update({f"{name}.bin": data for name, data in child.data.items()})
                    if child.overflow() and result["verdict"] == "PASS":
                        _record_error(result, DiagnosticError("output_limit_exceeded"))
                    elif not cleanup["was_running"] and result["verdict"] == "PASS":
                        _record_error(result, DiagnosticError("process_exited_early"))
                if probe is not None:
                    raw.update(probe.evidence)
                try:
                    root.verify()
                    cleanup["socket_paths_before_removal"] = _socket_paths(root.path)
                    cleanup["port_listeners_after_stop"] = _listeners(port)
                except Exception as exc:
                    cleanup["inspection_error"] = str(exc)
                finally:
                    cleanup["private_root"] = root.cleanup(
                        keep=False, preserve=child is not None and not cleanup.get("reaped")
                    )
                if result["verdict"] == "PASS":
                    if received or cleanup.get("inspection_error") or cleanup.get("errors"):
                        _record_error(result, DiagnosticError("cleanup_unconfirmed_or_interrupted"))
                    elif (
                        not cleanup.get("reaped")
                        or not cleanup["private_root"]["removed"]
                        or cleanup["socket_paths_before_removal"]
                        or cleanup["port_listeners_after_stop"]
                    ):
                        result.update(verdict="FAIL", reason="cleanup_residue")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--allow-real-harness-probe", action="store_true")
    parser.add_argument("--harness-kind")
    parser.add_argument("--binary")
    parser.add_argument("--binary-sha256")
    parser.add_argument("--evidence-dir", required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--deadline-seconds", type=float, default=10)
    parser.add_argument("--probe-public-service", action="store_true")
    result: dict[str, Any] = {**MARKERS, "verdict": "BLOCKED"}
    raw: dict[str, Any] = {"stdout.bin": b"", "stderr.bin": b""}
    evidence = None
    try:
        args = parser.parse_args(argv)
        path = _validate_evidence_dir(args.evidence_dir)
        if any(
            parent != parent.parent and os.path.lexists(parent / ".git") for parent in path.parents
        ):
            raise DiagnosticError("evidence_dir_inside_repo", str(path))
        _ensure_new_dir(path)
        evidence = path
        result["evidence_dir"] = str(evidence)
        _ensure_new_dir(evidence / "raw")
        _run(args, result, raw)
    except Exception as exc:
        _record_error(result, exc)
    if evidence is not None:
        try:
            raw["lifecycle.json"] = _json(
                {"process": result.get("process"), "cleanup": result.get("cleanup")}
            )
            for name, data in raw.items():
                _write_new(evidence / "raw" / name, bytes(data))
            result["raw_files"] = [f"raw/{name}" for name in sorted(raw)]
            _write_new(
                evidence / "SUMMARY.md",
                (
                    "# Harness startup calibration\n\n"
                    "diagnostic=true, formal=false, synthetic=true\n\n"
                    f"{result['verdict']} ({result['reason']}). See RESULT.json and raw/.\n"
                    "No session, turn, model or tool invocation is attempted by the probe.\n"
                ).encode(),
            )
            _write_new(evidence / "RESULT.json", _json(result))
        except Exception as exc:
            _record_error(result, exc)
            result["reason"] = "evidence_write_failed"
    print(_json(result).decode(), end="")
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
