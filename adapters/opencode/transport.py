"""Synthetic transport, version probe and fixed standalone CLI requests."""

import json
import os
import re
import selectors
import subprocess
import time
from pathlib import Path

from .errors import AdapterError


class TransportError(AdapterError):
    pass


OPENCODE = "/usr/bin/opencode"
WRITE_BODY = "molt-s3c-synthetic"


def no_model_argv(task: dict) -> list[str]:
    """Build only local OpenCode 2.6.7 API requests. Never launch a process here."""
    prefix = [OPENCODE, "--standalone", "--print-logs", "api"]
    if task == {"type": "interrupt"}:
        return [*prefix, "GET", "/api/event"]
    if (type(task) is not dict or task.keys() != {"type", "path"}
            or type(task["path"]) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.txt", task["path"])):
        raise ValueError("invalid controlled task")
    path = task["path"]
    if task["type"] == "read_snapshot_digest":
        return [*prefix, "GET", f"/api/fs/read/{path}?location[directory]=/snapshot"]
    if task["type"] == "approved_write":
        return [*prefix, "POST",
                f"/api/experimental/fs/write?location[directory]=/workspace&path={path}",
                "-H", "Content-Type:application/octet-stream", "-d", WRITE_BODY]
    raise ValueError("unsupported controlled task")


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


class StubTransport:
    """Talk to a trusted local fixture command. It receives a private HOME."""

    def __init__(self, cmd: list[str], ingress_counter: Path, *, timeout: float = 2):
        if not isinstance(cmd, list) or not cmd or not all(_nonblank(arg) for arg in cmd):
            raise TransportError("session_create_failed", "expected stub argv list")
        self.cmd = [*cmd, "--ingress-counter", str(Path(ingress_counter).absolute())]
        self.timeout = timeout
        self._process = None
        self._buffer = bytearray()
        self._events = []
        self._sent = False

    def _read(self, deadline: float, code: str) -> dict:
        stream = self._process.stdout
        with selectors.DefaultSelector() as selector:
            selector.register(stream, selectors.EVENT_READ)
            while b"\n" not in self._buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise TransportError(code, "fixture response deadline expired")
                try:
                    chunk = os.read(stream.fileno(), 4096)
                except OSError:
                    chunk = b""
                if not chunk or len(self._buffer) + len(chunk) > 65536:
                    raise TransportError(code, "fixture response unavailable")
                self._buffer.extend(chunk)
        line, _, self._buffer = self._buffer.partition(b"\n")
        try:
            response = json.loads(line)
        except (ValueError, RecursionError):
            response = None
        if not isinstance(response, dict):
            raise TransportError(code, "invalid fixture response")
        return response

    def _write(self, request: dict, code: str) -> None:
        payload = (json.dumps(request, sort_keys=True, separators=(",", ":")) + "\n").encode()
        try:
            # Pipes are nonblocking. Any partial write is ambiguous and never retried.
            if os.write(self._process.stdin.fileno(), payload) == len(payload):
                return
        except OSError:
            pass
        raise TransportError(code, "fixture request delivery unknown")

    def _exchange(self, request: dict, code: str) -> dict:
        self._write(request, code)
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            response = self._read(deadline, code)
            if "event" not in response:
                return response
            self._events.append(response)
            if len(self._events) > 64:
                break
        raise TransportError(code, "fixture response unavailable")

    def start_session(self, tree: Path, home: Path) -> str:
        if self._process is not None:
            raise TransportError("session_create_failed", "fixture already started")
        env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
        env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
        try:
            self._process = subprocess.Popen(
                self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, env=env,
            )
            os.set_blocking(self._process.stdin.fileno(), False)
        except (OSError, ValueError):
            raise TransportError("session_create_failed", "cannot start fixture") from None
        reply = self._exchange(
            {"op": "start_session", "tree": str(tree), "home": str(home)},
            "session_create_unknown",
        )
        if reply.get("ok") is False:
            raise TransportError("session_create_failed", "fixture rejected session creation")
        if reply.get("ok") is not True or not _nonblank(reply.get("session_id")):
            raise TransportError("session_create_unknown", "session identity unavailable")
        return reply["session_id"]

    @staticmethod
    def send_request(session_id: str, message_ref: str, message_digest: str) -> dict:
        return {"op": "send", "session_id": session_id, "message_ref": message_ref,
                "message_digest": message_digest}

    def send(self, request: dict) -> str:
        if self._sent:
            raise TransportError("dispatch_unknown", "fixture send already attempted")
        self._sent = True
        reply = self._exchange(request, "dispatch_unknown")
        correlated = (
            reply.get("session_id") == request["session_id"]
            and reply.get("message_digest") == request["message_digest"]
        )
        if correlated and reply.get("ok") is False and reply.get("accepted") is False:
            raise TransportError("dispatch_not_sent", "fixture rejected before acceptance")
        if not (correlated and reply.get("ok") is True and reply.get("accepted") is True
                and _nonblank(reply.get("user_item_id"))):
            raise TransportError("dispatch_unknown", "acceptance not attributable to this send")
        return reply["user_item_id"]

    def status(self, session_id: str) -> dict:
        reply = self._exchange({"op": "status", "session_id": session_id}, "execution_unknown")
        if reply.get("session_id") != session_id or reply.get("state") not in (
            "running", "completed", "failed",
        ):
            raise TransportError("execution_unknown", "invalid session status")
        return reply

    def result(self, assistant_id: str, session_id: str, message_digest: str) -> dict:
        events = [item for item in self._events if item.get("event") == "assistant_result"
                  and item.get("assistant_result_id") == assistant_id]
        if len(events) != 1 or (events[0].get("session_id"), events[0].get("message_digest")) != (
            session_id, message_digest,
        ):
            raise TransportError("result_unavailable", "assistant event missing or uncorrelated")
        return events[0]

    def interrupt(self, session_id: str) -> bool:
        """Fixture ACK only. This does not establish effective cancellation."""
        return self._exchange(
            {"op": "interrupt", "session_id": session_id}, "execution_unknown",
        ).get("ack") is True

    def close(self) -> None:
        proc = self._process
        if proc is None:
            return
        try:
            try:
                self._write({"op": "shutdown"}, "execution_unknown")
            except TransportError:
                pass
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        finally:
            proc.stdin.close()
            proc.stdout.close()


def ProbeNoModel(OPENCODE_BIN: str) -> dict:  # noqa: N802 - v0 public entry point
    if os.environ.get("MOLT_OPENCODE_PROBE") != "1":
        return {"status": "blocked", "reason": "l3_opt_in_not_implemented_in_v0"}
    try:
        proc = subprocess.run([OPENCODE_BIN, "--version"], capture_output=True,
                              text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"status": "blocked", "reason": "opencode_version_unavailable"}
    version = proc.stdout.strip()
    if not version or len(version) > 200 or len(version.splitlines()) != 1:
        return {"status": "blocked", "reason": "opencode_version_unavailable"}
    return {"status": "observed", "version": version, "provider_requests": "not_measured"}
