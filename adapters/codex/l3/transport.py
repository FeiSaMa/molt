"""Direct JSON-RPC over supervisor-bound WebSocket connections."""

import base64
import hashlib
import json
import os
import socket
import time
from contextlib import contextmanager

from adapters.l3_support.evidence import Blocked, digest, require
from adapters.l3_support.provider import MODEL, PROMPT
from adapters.l3_support.sandbox import LO, wait_for

from ..transport import TransportError

MAX_WIRE = 4 * 1024 * 1024


def configure(_project, private, provider_port):
    (private / "codex" / "config.toml").write_text(f'''model = "{MODEL}"
model_provider = "local"
approval_policy = "never"
sandbox_mode = "read-only"
model_context_window = 16384

[model_providers.local]
name = "local"
base_url = "http://127.0.0.1:{provider_port}/v1"
wire_api = "responses"
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
''')
    return {}


def command(binary, port):
    return [binary, "app-server", "--listen", f"ws://{LO}:{port}"]


class WebSocket:
    def __init__(self, ev, binding, client):
        self.ev, self.binding, self.client = ev, binding, client
        self.next_id = 0
        self.buffer = bytearray()
        self.socket = None

    def open(self):
        self.binding.verify()
        self.socket = socket.create_connection((LO, self.binding.port), timeout=5)
        self.peer = self.socket.getsockname()[1]
        wait_for(lambda: self.binding.verify(self.peer, pending=True), "Codex accept unavailable", timeout=2)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (f"GET / HTTP/1.1\r\nHost: {LO}:{self.binding.port}\r\nConnection: Upgrade\r\n"
                   f"Upgrade: websocket\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.socket.sendall(request.encode())
        self.ev.event("ws_upgrade_request", client=self.client, peer_port=self.peer, request=request)
        header = bytearray()
        while not header.endswith(b"\r\n\r\n") and len(header) < 16384:
            header.extend(self.exact(1))
        self.binding.verify(self.peer)
        expected = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        status, *fields = bytes(header).split(b"\r\n")
        headers = {k.lower(): v.strip() for line in fields if b":" in line for k, v in (line.split(b":", 1),)}
        self.ev.event("ws_upgrade_response", client=self.client, peer_port=self.peer, response=header.decode())
        if not status.startswith(b"HTTP/1.1 101 ") or headers.get(b"sec-websocket-accept") != expected:
            raise Blocked("Codex WebSocket upgrade incomplete or invalid")
        self.rpc("initialize", {"clientInfo": {"name": "molt-l3", "version": "0.1.0"}})
        self.transmit({"method": "initialized"})

    def exact(self, length):
        while len(self.buffer) < length:
            chunk = self.socket.recv(65536)
            if not chunk:
                raise Blocked("Codex WebSocket closed")
            self.buffer.extend(chunk)
        data = bytes(self.buffer[:length])
        del self.buffer[:length]
        return data

    def frame(self, opcode, payload):
        n = len(payload)
        size = bytes([128 | n]) if n < 126 else b"\xfe" + n.to_bytes(2, "big") if n < 65536 else b"\xff" + n.to_bytes(8, "big")
        mask = os.urandom(4)
        self.socket.sendall(bytes([128 | opcode]) + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def transmit(self, message):
        self.binding.verify(self.peer)
        self.ev.event("ws_send", client=self.client, peer_port=self.peer, message=message)
        self.frame(1, json.dumps(message).encode())

    def receive(self):
        payload = bytearray()
        first = True
        while True:
            op, size = self.exact(2)
            if op & 112 or size & 128:
                raise Blocked("unsupported Codex WebSocket frame flags")
            length = int.from_bytes(self.exact(2 if size == 126 else 8), "big") if size >= 126 else size
            if length + len(payload) > MAX_WIRE:
                raise Blocked("Codex WebSocket payload exceeds probe bound")
            data = self.exact(length)
            opcode = op & 15
            if opcode == 9:
                self.frame(10, data)
                continue
            if opcode == 10:
                continue
            if opcode != (1 if first else 0):
                raise Blocked("unexpected Codex WebSocket frame type")
            first = False
            payload.extend(data)
            if op & 128:
                response = json.loads(payload)
                if not isinstance(response, dict):
                    raise Blocked("Codex JSON-RPC message is not an object")
                self.ev.event("ws_receive", client=self.client, peer_port=self.peer, message=response)
                return response

    def rpc(self, method, params):
        self.next_id += 1
        message_id = self.next_id
        self.transmit(dict(id=message_id, method=method, params=params))
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            message = self.receive()
            if message.get("id") != message_id or "method" in message:
                continue
            self.binding.verify(self.peer)
            if not isinstance(message.get("result"), dict):
                raise Blocked(f"Codex RPC {method} response unavailable: {message.get('error')!r}")
            return message["result"]
        raise Blocked(f"Codex RPC {method} response timed out")

    def close(self):
        if self.socket is not None:
            self.socket.close()
            self.socket = None


class Transport:
    @staticmethod
    def send_request(thread_id, message_ref, message_digest):
        return dict(op="turn/start", thread_id=thread_id, message_ref=message_ref, message_digest=message_digest)

    def __init__(self, ev, binding, *, project, withheld=False):
        self.ev, self.binding, self.withheld = ev, binding, withheld
        self.main = WebSocket(ev, binding, "adapter")
        self.instance_id = f"pid:{binding.ident['pid']}:{binding.ident['start_ticks']}"
        self.project = project
        self.dispatches = 0
        self.answer = None
        self.rejection = False

    @contextmanager
    def reader(self):
        wire = WebSocket(self.ev, self.binding, "independent")
        try:
            wire.open()
            require(wire.peer != self.main.peer, "independent Codex connection not distinct")
            yield wire
        finally:
            wire.close()

    def start_thread(self, tree, _home):
        require(tree == self.project, "Codex adapter pin differs from read-only project mount")
        self.main.open()
        result = self.main.rpc("thread/start", {"cwd": "/project", "model": MODEL, "modelProvider": "local",
                                               "approvalPolicy": "never", "sandbox": "read-only"})
        if not isinstance(result.get("thread", {}).get("id"), str):
            raise Blocked("Codex thread identity unavailable")
        return result["thread"]["id"]

    @staticmethod
    def thread(wire, sid, include_turns=False):
        result = wire.rpc("thread/read", {"threadId": sid, "includeTurns": include_turns})
        thread = result.get("thread")
        if not isinstance(thread, dict) or thread.get("id") != sid:
            raise Blocked("Codex thread identity mismatch")
        return thread

    def reread_session(self, sid):
        with self.reader() as wire:
            self.thread(wire, sid)

    def send(self, request):
        self.dispatches += 1
        sid = request["thread_id"]
        self.ev.event("dispatch_attempt", request=request)
        result = self.main.rpc("turn/start", {"threadId": sid, "input": [{"type": "text", "text": PROMPT}],
                                              "model": MODEL, "cwd": "/project"})
        turn = result.get("turn", {}).get("id")
        if not isinstance(turn, str) or not turn:
            raise Blocked("Codex turn acceptance unavailable")
        self.ev.event("dispatch_witnessed", native_thread=sid, native_turn=turn)
        if self.withheld:
            # Record generation before tearing down the dispatch connection.
            self.status(sid, turn)
            raise TransportError("dispatch_unknown", "native acceptance withheld after dispatch")
        return turn

    def read_turn(self, wire, sid, turn_id):
        thread = self.thread(wire, sid, True)
        for turn in thread.get("turns", []):
            if turn.get("id") == turn_id and turn.get("status") != "inProgress":
                return turn
        return None

    def status(self, sid, turn_id):
        turn = wait_for(lambda: self.read_turn(self.main, sid, turn_id), "Codex terminal turn unavailable", timeout=10)
        if turn.get("status") == "failed":
            error = turn.get("error") or {}
            http = (error.get("codexErrorInfo") or {}).get("httpConnectionFailed") or {}
            self.rejection = http.get("httpStatusCode") == 403 and "L3 fixture denial" in error.get("message", "")
            return {"state": "failed"}
        items = [item for item in turn.get("items", []) if item.get("type") == "agentMessage"]
        if turn.get("status") != "completed" or len(items) != 1:
            raise Blocked("Codex completed answer unavailable")
        answer = items[0]["text"]
        with self.reader() as wire:
            independent = self.read_turn(wire, sid, turn_id)
        if independent is None:
            raise Blocked("Codex independent terminal turn unavailable")
        require(independent.get("items") == turn.get("items"), "Codex independent assistant item differs")
        self.answer = self.independent_answer = answer
        return {"state": "completed", "assistant_result_id": items[0]["id"], "text_digest": digest(answer)}

    def close(self):
        self.main.close()
