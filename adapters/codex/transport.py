"""Synthetic JSON-lines transport and an opt-in version-only probe."""

import json
import os
import selectors
import subprocess
import time
from pathlib import Path

from .errors import AdapterError


class TransportError(AdapterError):
    pass


def _nonblank(value):
    return isinstance(value, str) and bool(value.strip())


class StubCodexTransport:
    """Talk to a trusted local fixture command. It receives a private HOME."""

    def __init__(self, cmd: list[str], ingress_counter: Path | None = None, *, timeout: float = 2):
        if not isinstance(cmd, list) or not cmd or not all(_nonblank(arg) for arg in cmd):
            raise TransportError("session_create_failed", "expected stub argv list")
        self.cmd = [*cmd]
        if ingress_counter is not None:
            self.cmd.extend(["--ingress-counter", str(Path(ingress_counter).absolute())])
        self.instance_id = None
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

    def connect(self, home: Path) -> str:
        if self._process is not None:
            if self._process.poll() is None and self.instance_id:
                return self.instance_id
            raise TransportError("session_create_failed", "fixture already closed")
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
        ready = self._read(time.monotonic() + self.timeout, "session_create_unknown")
        if ready.get("event") != "ready" or not _nonblank(ready.get("instance_id")):
            raise TransportError("session_create_unknown", "fixture instance unavailable")
        self.instance_id = ready["instance_id"]
        return self.instance_id

    def start_thread(self, tree: Path, home: Path) -> str:
        self.connect(home)
        reply = self._exchange({"op": "thread/start", "cwd": str(tree)}, "session_create_unknown")
        if reply.get("ok") is False:
            raise TransportError("session_create_failed", "fixture rejected thread creation")
        if not _nonblank(reply.get("thread_id")):
            raise TransportError("session_create_unknown", "thread identity unavailable")
        return reply["thread_id"]

    @staticmethod
    def send_request(thread_id: str, message_ref: str, message_digest: str) -> dict:
        return {"op": "turn/start", "thread_id": thread_id, "message_ref": message_ref,
                "message_digest": message_digest}

    def send(self, request: dict) -> str:
        if self._sent:
            raise TransportError("dispatch_unknown", "fixture send already attempted")
        self._sent = True
        reply = self._exchange(request, "dispatch_unknown")
        correlated = (reply.get("thread_id") == request["thread_id"]
                      and reply.get("message_digest") == request["message_digest"])
        if correlated and reply.get("accepted") is False:
            raise TransportError("turn_rejected", "fixture rejected before acceptance")
        if not (correlated and reply.get("accepted") is True and _nonblank(reply.get("turn_id"))):
            raise TransportError("dispatch_unknown", "acceptance not attributable to this turn")
        return reply["turn_id"]

    def status(self, thread_id: str, turn_id: str) -> dict:
        reply = self._exchange({"op": "thread/read", "thread_id": thread_id, "turn_id": turn_id},
                               "execution_unknown")
        if (reply.get("thread_id") != thread_id or reply.get("turn_id") != turn_id
                or reply.get("state") not in ("running", "completed", "failed")):
            raise TransportError("execution_unknown", "invalid turn status")
        return reply

    def resume(self, thread_id: str) -> dict:
        return self._exchange({"op": "thread/resume", "thread_id": thread_id}, "reattach_unverified")

    def list_turns(self, thread_id: str) -> dict:
        return self._exchange({"op": "thread/turns/list", "thread_id": thread_id}, "execution_unknown")

    def interrupt(self, thread_id: str, turn_id: str) -> bool:
        return self._exchange({"op": "turn/interrupt", "thread_id": thread_id, "turn_id": turn_id},
                              "execution_unknown").get("ack") is True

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


def ProbeNoModel(CODEX_BIN: str) -> dict:  # noqa: N802 - v0 public entry point
    if os.environ.get("MOLT_CODEX_PROBE") != "1":
        return {"status": "blocked", "reason": "l3_opt_in_not_implemented_in_v0"}
    try:
        proc = subprocess.run([CODEX_BIN, "--version"], capture_output=True,
                              text=True, timeout=5, check=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"status": "blocked", "reason": "codex_version_unavailable"}
    version = proc.stdout.strip()
    if not version or len(version) > 200 or len(version.splitlines()) != 1:
        return {"status": "blocked", "reason": "codex_version_unavailable"}
    return {"status": "observed", "version": version, "provider_requests": "not_measured"}
