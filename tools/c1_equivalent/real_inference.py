"""Run an explicitly authorized loopback inference calibration on Linux."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import math
import os
import selectors
import signal
import socket
import stat
import subprocess
import time
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from . import http_transport as http
from . import local_inference as li
from . import provider_protocol as pp
from .gate import EXIT

MARKERS = {"diagnostic": True, "formal": False, "synthetic": True}
ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
REPO = Path(__file__).resolve().parents[2]
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
STREAM_LIMIT = 256 * 1024  # per stream
WIRE_LIMIT = http.DEFAULT_MAX_BYTES + http.MAX_HEADER_BYTES
TERM_GRACE = 0.5
KILL_GRACE = 1.0


class Blocked(ValueError):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise Blocked(message)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(data: object) -> bytes:
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


def _decode(data: bytes) -> dict:
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise li.ValidationError("duplicate_json_key")
        return result

    def invalid_number(_value):
        raise li.ValidationError("invalid_json_number")

    try:
        obj = json.loads(
            data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_number
        )
    except (ValueError, RecursionError) as exc:
        if isinstance(exc, li.ValidationError):
            raise
        raise li.ValidationError("invalid_response_json") from exc
    if not isinstance(obj, dict):
        raise li.ValidationError("response_not_object")
    return obj


def _publish(directory: int, name: str, data: bytes) -> dict:
    """Publish a synced file atomically with no replacement of the destination."""
    temp = ".pending-" + os.urandom(12).hex()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temp, flags, 0o600, dir_fd=directory)
    published = False
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        published = True
    finally:
        try:
            os.unlink(temp, dir_fd=directory)
            if published:
                os.fsync(directory)
        except OSError:
            if published:
                os.unlink(name, dir_fd=directory)
            raise
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _open_evidence(raw: str | None, stack: ExitStack) -> tuple[Path, int, int]:
    if not raw:
        raise Blocked("evidence_dir_required")
    path = Path(raw).absolute()
    if ".." in path.parts or path.is_relative_to(REPO) or path == Path("/"):
        raise Blocked("evidence_dir_unsafe")
    if any(
        (parent / ".git").is_file() or (parent / ".git" / "HEAD").is_file()
        for parent in path.parents
    ):
        raise Blocked("evidence_dir_inside_repository")
    # Walk from / with directory FDs so no ancestor symlink is followed.
    with ExitStack() as parents:
        fd = os.open("/", DIR_FLAGS)
        parents.callback(os.close, fd)
        for part in path.parts[1:-1]:
            fd = os.open(part, DIR_FLAGS, dir_fd=fd)
            parents.callback(os.close, fd)
        os.mkdir(path.name, 0o700, dir_fd=fd)
        root = os.open(path.name, DIR_FLAGS, dir_fd=fd)
        stack.callback(os.close, root)
        os.fsync(fd)
    for name in ("raw", "cwd"):
        os.mkdir(name, 0o700, dir_fd=root)
    os.fsync(root)
    raw_fd = os.open("raw", DIR_FLAGS, dir_fd=root)
    stack.callback(os.close, raw_fd)
    return path, root, raw_fd


@contextmanager
def _interrupts():
    received = []

    def remember(signum, _frame):
        if not received:
            received.append(signum)

    with ExitStack() as handlers:
        for sig in (signal.SIGTERM, signal.SIGINT):
            handlers.callback(signal.signal, sig, signal.signal(sig, remember))
        yield received


def _remaining(deadline: float, received: list[int]) -> float:
    if received:
        raise Blocked(f"interrupted:{signal.Signals(received[0]).name}")
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise Blocked("deadline_exceeded")
    return seconds


def _asset(role, raw, expected, deadline, received, facts) -> tuple[str, os.stat_result]:
    if not raw or not Path(raw).is_absolute():
        raise Blocked(f"{role}_absolute_path_required")
    if not expected or li.HEX64.fullmatch(expected) is None:
        raise Blocked(f"{role}_sha256_required")
    path = Path(raw).resolve(strict=True)
    facts.update(path=raw, resolved_path=str(path), expected_sha256=expected)
    if not path.is_file():
        raise Blocked(f"{role}_not_regular")
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise Blocked(f"{role}_not_regular")
        digest = hashlib.sha256()
        while chunk := source.read(1024 * 1024):
            _remaining(deadline, received)
            digest.update(chunk)
        if _identity(before) != _identity(os.fstat(source.fileno())):
            raise Blocked(f"{role}_changed_during_verification")
    facts.update(actual_sha256=digest.hexdigest(), bytes=before.st_size)
    if digest.hexdigest() != expected:
        raise Blocked(f"{role}_sha256_mismatch")
    if role == "server" and not os.access(path, os.X_OK):
        raise Blocked("server_not_executable")
    return str(path), before


def _identity(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _reserve_port(port: int) -> socket.socket:
    if not 0 <= port <= 65535:
        raise Blocked("port_out_of_range")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((li.LOOPBACK_HOST, port))
    except OSError:
        sock.close()
        raise
    return sock


def _listeners(port: int) -> dict[str, str]:
    listeners = {}
    for table in ("tcp", "tcp6"):
        lines = Path(f"/proc/net/{table}").read_text().splitlines()[1:]
        for line in lines:
            fields = line.split()
            address, local_port = fields[1].split(":")
            if fields[3] == "0A" and int(local_port, 16) == port:
                listeners[fields[9]] = address
    return listeners


def _owned_listener(pid: int, port: int) -> bool:
    listeners = _listeners(port)
    if not listeners:
        return False
    if len(listeners) != 1 or next(iter(listeners.values())) != "0100007F":
        raise Blocked("listener_not_exclusive_loopback")
    inode = next(iter(listeners))
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            if os.readlink(fd) == f"socket:[{inode}]":
                return True
        except FileNotFoundError:
            continue
    raise Blocked("listener_not_owned_by_server")


def _group_members(pgid: int) -> list[int]:
    members = []
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal() or int(path.name) == pgid:
            continue
        try:
            state, _, group, *_ = (path / "stat").read_bytes().rsplit(b") ", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if int(group) == pgid and state not in (b"Z", b"X"):
            members.append(int(path.name))
    return sorted(members)


class Server:
    def __init__(self, selector: selectors.BaseSelector):
        self.selector = selector
        self.proc = None
        self.data = {"stdout": bytearray(), "stderr": bytearray()}
        self.counts = dict.fromkeys(self.data, 0)

    def start(self, argv: list[str], cwd: Path) -> None:
        self.proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=ENV,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        for name in self.data:
            pipe = getattr(self.proc, name)
            os.set_blocking(pipe.fileno(), False)
            self.selector.register(pipe, selectors.EVENT_READ, name)

    def exited(self) -> bool:
        # Keep the leader waitable until the last group signal to reserve its PGID.
        return os.waitid(os.P_PID, self.proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None

    def drain(self, timeout: float = 0) -> None:
        for key, _ in self.selector.select(timeout):
            chunk = os.read(key.fd, 65536)
            if not chunk:
                self.selector.unregister(key.fileobj)
                key.fileobj.close()
            else:
                self.counts[key.data] += len(chunk)
                target = self.data[key.data]
                target.extend(chunk[: max(0, STREAM_LIMIT - len(target))])

    def overflow(self) -> bool:
        return any(n > STREAM_LIMIT for n in self.counts.values())

    def check(self, deadline: float, received: list[int]) -> float:
        self.drain()
        if self.overflow():
            raise Blocked("server_log_limit_exceeded")
        if self.exited():
            raise Blocked("server_early_exit")
        return _remaining(deadline, received)

    def stop(self, port: int) -> dict:
        proc = self.proc
        facts = {
            "attempted": True,
            "signals_sent": [],
            "errors": [],
            "reaped": False,
            "remaining_pids": None,
            "port_listening": None,
            "pipes_drained": False,
            "returncode": None,
            "exit_signal": None,
        }

        def observe() -> bool:
            self.drain()
            exited = self.exited()
            facts["remaining_pids"] = _group_members(proc.pid)
            facts["pipes_drained"] = not self.selector.get_map()
            return exited and not facts["remaining_pids"] and facts["pipes_drained"]

        def safe_observe() -> bool:
            try:
                return observe()
            except (OSError, ValueError, IndexError) as exc:
                reason = f"observe:{type(exc).__name__}"
                if reason not in facts["errors"]:
                    facts["errors"].append(reason)
                return False

        try:
            done = safe_observe()
            for sig, grace in ((signal.SIGTERM, TERM_GRACE), (signal.SIGKILL, KILL_GRACE)):
                if done:
                    break
                try:
                    os.killpg(proc.pid, sig)
                    facts["signals_sent"].append(sig.name)
                except ProcessLookupError:
                    pass
                except OSError as exc:
                    facts["errors"].append(f"signal:{exc.errno}")
                until = time.monotonic() + grace
                while not (done := safe_observe()) and time.monotonic() < until:
                    time.sleep(0.015)
            rc = proc.wait(timeout=0.1)
            facts.update(reaped=True, returncode=rc, exit_signal=-rc if rc < 0 else None)
        except (OSError, subprocess.TimeoutExpired) as exc:
            facts["errors"].append(f"reap:{type(exc).__name__}")
        finally:
            for pipe in (proc.stdout, proc.stderr):
                pipe.close()
        try:
            facts["port_listening"] = bool(_listeners(port))
        except (OSError, ValueError, IndexError) as exc:
            facts["errors"].append(f"port:{type(exc).__name__}")
        return facts


def _exchange(server, port, route, deadline, received, capture, body=b"") -> http.HttpResponse:
    headers = (("Host", f"{li.LOOPBACK_HOST}:{port}"), ("Connection", "close"))
    if body:
        headers += (("Content-Type", "application/json"),)
    request = http.serialize_request(
        http.HttpRequest("POST" if body else "GET", route, headers, body)
    )
    capture.clear()
    capture.update(request=request, response=bytearray())
    if body:
        capture["request_body"] = body
    wire = capture["response"]
    timeout = min(0.1, server.check(deadline, received))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect((li.LOOPBACK_HOST, port))
        sock.sendall(request)
        while True:
            sock.settimeout(min(0.05, server.check(deadline, received)))
            try:
                chunk = sock.recv(min(65536, WIRE_LIMIT - len(wire) + 1))
            except TimeoutError:
                continue
            if not chunk:
                break
            wire.extend(chunk)
            if len(wire) > WIRE_LIMIT:
                del wire[WIRE_LIMIT:]
                raise Blocked("response_byte_limit_exceeded")
    response = http.parse_response_bytes(wire)
    capture["response_body"] = response.body
    capture["status"] = response.status
    if response.status == 200 and not response.body:
        raise Blocked("response_body_missing")
    return response


def _probe(server, profile, deadline, received, exchanges, result) -> None:
    pid, port = server.proc.pid, profile.port
    result["health_attempts"] = 0
    while True:
        server.check(deadline, received)
        if _owned_listener(pid, port):
            result["health_attempts"] += 1
            try:
                health = _exchange(
                    server, port, "/health", deadline, received, exchanges.setdefault("health", {})
                )
            except OSError as exc:
                if exc.errno not in {errno.ECONNREFUSED, errno.ECONNRESET}:
                    raise
            else:
                if health.status == 200:
                    obj = _decode(health.body)
                    result["health"] = li.validate_health(
                        obj, expected_model=profile.model_alias if "model" in obj else None
                    )
                    break
                if health.status != 503:
                    raise Blocked(f"health_http_status:{health.status}")
        server.drain(min(0.05, _remaining(deadline, received)))

    for label, route, body in (
        ("models", "/v1/models", b""),
        (
            "chat",
            "/v1/chat/completions",
            _json(
                li.build_chat_completions_payload(
                    profile,
                    [
                        {"role": "user", "content": "Name one color in one word."},
                    ],
                )
            ),
        ),
    ):
        if not _owned_listener(pid, port):
            raise Blocked("server_listener_disappeared")
        response = _exchange(
            server, port, route, deadline, received, exchanges.setdefault(label, {}), body
        )
        if response.status != 200:
            raise Blocked(f"{label}_http_status:{response.status}")
        obj = _decode(response.body)
        if label == "models":
            if obj.get("error") or any(obj.get(key) for key in pp.CANNED_MARKERS):
                raise li.ValidationError("models_response_rejected")
            items = obj.get("data")
            if not isinstance(items, list) or not items:
                raise Blocked("models_data_missing")
            ids = [item.get("id") if isinstance(item, dict) else None for item in items]
            if any(not isinstance(value, str) or not value.strip() for value in ids):
                raise li.ValidationError("models_id_invalid")
            if profile.model_alias not in ids:
                raise li.ValidationError("models_alias_missing")
            result["models"] = ids
        else:
            reply = pp.normalize_reply(pp.CHAT_ROUTE, obj, profile)
            if bool(reply.tool_calls) != (reply.finish == "tool_calls"):
                raise li.ValidationError("finish_reason_tool_mismatch")
            result["chat"] = {
                "model": reply.model,
                "finish": reply.finish,
                "content_present": bool(reply.text.strip()),
                "tool_call_count": len(reply.tool_calls),
            }
    server.check(deadline, received)


def _persist(root: int, raw: int, result: dict, server: Server, exchanges: dict) -> None:
    files = result["raw_files"] = {}
    for name, buffer in server.data.items():
        if server.proc is not None:
            filename = f"server.{name}"
            files[filename] = _publish(raw, filename, bytes(buffer))
    result["log_bytes_observed"] = server.counts
    for label, capture in exchanges.items():
        for item in ("request", "response", "request_body", "response_body"):
            if item in capture:
                filename = f"{label}.{item}"
                files[filename] = _publish(raw, filename, bytes(capture[item]))
        if "status" in capture:
            result.setdefault("http_status", {})[label] = capture["status"]
    if result["verdict"] == "PASS":
        expected = {"server.stdout", "server.stderr", "chat.request_body"}
        expected.update(
            f"{label}.{item}"
            for label in ("health", "models", "chat")
            for item in ("request", "response", "response_body")
        )
        if not expected.issubset(files):
            result.update(verdict="BLOCKED", reason="required_evidence_missing")
    result["exit_code"] = EXIT[result["verdict"]]
    summary = (
        "# Local inference calibration\n\n"
        "diagnostic=true, formal=false, synthetic=true\n\n"
        f"Verdict **{result['verdict']}** ({result['reason']}).\n\n"
        "Scope: one loopback calibration without a sandbox or formal C-1 acceptance.\n"
        "See RESULT.json for process, cleanup, and raw-byte facts.\n"
    )
    _publish(root, "SUMMARY.md", summary.encode())
    # Publish the verdict last. A partial bundle cannot have a PASS marker.
    _publish(root, "RESULT.json", _json(result))


def _run(args, result: dict) -> None:
    with ExitStack() as stack:
        received = stack.enter_context(_interrupts())
        path, root, raw = _open_evidence(args.evidence_dir, stack)
        result["evidence_dir"] = str(path)
        selector = stack.enter_context(selectors.DefaultSelector())
        server = Server(selector)
        exchanges = {}
        port = None
        try:
            if not args.allow_real_inference:
                raise Blocked("explicit_allow_real_inference_required")
            if not math.isfinite(args.deadline_seconds) or args.deadline_seconds <= 0:
                raise Blocked("deadline_seconds_must_be_positive_finite")
            deadline = time.monotonic() + args.deadline_seconds
            assets = result["assets"] = {"server": {}, "model": {}}
            server_path, server_stat = _asset(
                "server", args.server, args.server_sha256, deadline, received, assets["server"]
            )
            model_path, model_stat = _asset(
                "model", args.model, args.model_sha256, deadline, received, assets["model"]
            )
            with _reserve_port(args.port) as reserved:
                port = reserved.getsockname()[1]
                profile = li.InferenceProfile(
                    server_path=server_path,
                    server_sha256=args.server_sha256,
                    model_path=model_path,
                    model_sha256=args.model_sha256,
                    model_alias=args.model_alias,
                    ctx_size=args.ctx_size,
                    threads=args.threads,
                    seed=args.seed,
                    port=port,
                    max_tokens=args.max_tokens,
                )
                argv = li.build_server_argv(profile) + ["--jinja", "--no-ui-mcp-proxy"]
                for asset, original in ((server_path, server_stat), (model_path, model_stat)):
                    if _identity(os.stat(asset, follow_symlinks=False)) != _identity(original):
                        raise Blocked("asset_identity_changed_before_launch")
            cwd = path / "cwd"
            result.update(
                argv=argv,
                cwd=str(cwd),
                env_allowlist=ENV,
                port=port,
                deadline_seconds=args.deadline_seconds,
                max_tokens=args.max_tokens,
            )
            _remaining(deadline, received)
            result["launch_at"] = _now()
            server.start(argv, cwd)
            _probe(server, profile, deadline, received, exchanges, result)
            result.update(verdict="PASS", reason="calibration_completed")
        except li.ValidationError as exc:
            result.update(verdict="FAIL", reason=exc.code)
        except http.HttpError as exc:
            result.update(verdict="BLOCKED", reason=f"http_{exc.category}")
        except (Blocked, li.LocalInferenceError, OSError, ValueError, RuntimeError) as exc:
            result.update(verdict="BLOCKED", reason=str(exc))
        finally:
            if server.proc is not None:
                result.update(pid=server.proc.pid, pgid=server.proc.pid)
                cleanup = result["cleanup"] = server.stop(port)
                if cleanup["port_listening"] or cleanup["remaining_pids"]:
                    result.update(
                        verdict="FAIL",
                        reason="cleanup_residue",
                        observation_reason=result["reason"],
                    )
                elif (
                    cleanup["errors"]
                    or not cleanup["reaped"]
                    or not cleanup["pipes_drained"]
                    or cleanup["remaining_pids"] != []
                    or cleanup["port_listening"] is not False
                ):
                    result.update(
                        verdict="BLOCKED",
                        reason="cleanup_unverified",
                        observation_reason=result["reason"],
                    )
                elif server.overflow():
                    result.update(verdict="BLOCKED", reason="server_log_limit_exceeded")
            else:
                result["cleanup"] = {"attempted": False, "reason": "server_not_started"}
            if received:
                result["interrupt_signal"] = signal.Signals(received[0]).name
                if result["verdict"] == "PASS":
                    result.update(verdict="BLOCKED", reason="interrupted")
            result["finished_at"] = _now()
            _persist(root, raw, result, server, exchanges)


def _parser() -> Parser:
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--allow-real-inference", action="store_true")
    for name in ("server", "server-sha256", "model", "model-sha256", "evidence-dir"):
        parser.add_argument(f"--{name}")
    parser.add_argument("--model-alias", default="local-model")
    parser.add_argument("--ctx-size", type=int, default=4096)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--deadline-seconds", type=float, default=120.0)
    parser.add_argument("--max-tokens", type=int, default=64)
    return parser


def main(argv: list[str] | None = None) -> int:
    result = {
        **MARKERS,
        "verdict": "BLOCKED",
        "reason": "calibration_incomplete",
        "started_at": _now(),
    }
    try:
        _run(_parser().parse_args(argv), result)
    except (Blocked, OSError, ValueError, RuntimeError) as exc:
        result.update(verdict="BLOCKED", reason=str(exc), finished_at=_now())
    result["exit_code"] = EXIT[result["verdict"]]
    keys = (*MARKERS, "verdict", "reason", "exit_code", "evidence_dir")
    print(json.dumps({key: result[key] for key in keys if key in result}, sort_keys=True))
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
