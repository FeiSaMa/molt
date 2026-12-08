"""Direct OpenCode V2 HTTP transport for the opt-in probe."""

import base64
import http.client
import json
import re
import secrets
import socket
import threading
import time
from pathlib import Path

from adapters.l3_support.evidence import Blocked, digest, require
from adapters.l3_support.provider import MODEL, PROMPT
from adapters.l3_support.sandbox import LO, wait_for

from ..transport import TransportError

PASSWORD = "synthetic-l3-loopback"

LOCAL_MODEL = "Qwen3.5-35B-A3B-UD-IQ4_XS.gguf"
LOCAL_PROMPT = "Translate 'good morning' into French. Return only the translation. Do not use tools."
WIRE_SECONDS, ACK_SECONDS, TURN_SECONDS, REREAD_SECONDS = 5, 25, 160, 12
ROLE_ENV = {"OPENCODE_DISABLE_AUTOUPDATE": "true", "OPENCODE_DISABLE_MODELS_FETCH": "true"}


def provider_config(port, *, local=False):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("numeric loopback port required")
    name, model_id = ("local", LOCAL_MODEL) if local else ("fixture", MODEL)
    model = {"modelID": model_id, "name": model_id,
             "capabilities": {"tools": False, "input": ["text"], "output": ["text"]},
             "limit": {"context": 8192, "output": 128}}
    settings = {"baseURL": f"http://127.0.0.1:{port}/v1", "timeout": 5000}
    if local:
        settings.update(timeout=120000, chunkTimeout=60000)
    profile = {
        "model": f"{name}/{model_id}", "providers": {name: {
            "name": "L3 llama" if local else "L3 fixture", "package": "@opencode/ai/providers/openai-compatible",
            "settings": settings, "models": {model_id: model},
        }},
    }
    if local:
        profile["permissions"] = [{"action": "*", "resource": "*", "effect": "deny"}]
    return profile


def configure(_project, private, provider_port):
    (private / "opencode.json").write_text(json.dumps(provider_config(provider_port)))
    return {**ROLE_ENV, "OPENCODE_SERVER_PASSWORD": PASSWORD, "OPENCODE_CONFIG": "/private/opencode.json"}


def command(binary, port):
    return [binary, "serve", "--hostname", LO, "--port", str(port)]


class Transport:
    @staticmethod
    def send_request(session_id, message_ref, message_digest):
        return dict(op="send", session_id=session_id, message_ref=message_ref, message_digest=message_digest)

    def __init__(self, ev, binding, *, project, withheld=False):
        self.ev, self.binding, self.withheld = ev, binding, withheld
        self.project = project
        self.dispatches = 0
        self.answer = None
        self.rejection = False

    def wire(self, method, suffix, body=None, *, client="adapter"):
        path = "/api/session" + suffix
        self.binding.verify()
        try:
            with_http = http.client.HTTPConnection(LO, self.binding.port, timeout=8)
            try:
                headers = {"Content-Type": "application/json", "Connection": "keep-alive"}
                headers["Authorization"] = "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode()
                with_http.connect()
                peer = with_http.sock.getsockname()[1]
                wait_for(lambda: self.binding.verify(peer, pending=True), "OpenCode accept unavailable", timeout=2)
                with_http.request(method, path, json.dumps(body) if body is not None else None, headers)
                self.ev.event("http_request", client=client, method=method, path=path, body=body, peer_port=peer)
                response = with_http.getresponse()
                self.binding.verify(peer)
                raw = response.read(4 * 1024 * 1024 + 1)
                if len(raw) > 4 * 1024 * 1024:
                    raise Blocked("OpenCode response exceeds probe bound")
                self.ev.event("http_response", client=client, status=response.status,
                              path=path, peer_port=peer, body=raw.decode("utf-8", errors="replace"))
                if response.status != 200:
                    raise Blocked(f"OpenCode wire returned HTTP {response.status} for {path}")
                parsed = json.loads(raw)
                return parsed["data"]
            finally:
                with_http.close()
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
            raise Blocked(f"OpenCode wire unavailable: {method} {path}: {type(exc).__name__}") from exc

    def start_session(self, tree: Path, home: Path):
        require(tree == self.project, "OpenCode adapter pin differs from read-only project mount")
        sid = "ses_" + secrets.token_hex(8)
        data = self.wire("POST", "", {"id": sid, "title": "Molt L3", "model": {"providerID": "fixture", "id": MODEL}})
        if not isinstance(data, dict) or data.get("id") != sid:
            raise Blocked("OpenCode session creation shape or identity unavailable")
        return sid

    def reread_session(self, sid):
        value = self.wire("GET", "/" + sid, client="independent")
        if not isinstance(value, dict) or value.get("id") != sid:
            raise Blocked("OpenCode independent session read did not return the native id")

    def send(self, request):
        self.dispatches += 1
        self.sid = request["session_id"]
        self.user = "msg_" + secrets.token_hex(8)
        self.ev.event("dispatch_attempt", request=request, user=self.user)
        self.wire("POST", f"/{self.sid}/prompt", {"id": self.user, "text": PROMPT})
        self.ev.event("dispatch_witnessed", native_user=self.user, native_session=self.sid)
        if self.withheld:
            self.status(self.sid)
            raise TransportError("dispatch_unknown", "native reply withheld after dispatch")
        return self.user

    def messages(self, session_id, client):
        rows = self.wire("GET", f"/{session_id}/message?limit=100&order=asc", client=client)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise Blocked("OpenCode native message list shape unavailable")
        return rows

    def assistant(self, session_id, client):
        rows = self.messages(session_id, client)
        for index, user in enumerate(rows):
            if user.get("type") != "user" or user.get("id") != self.user:
                continue
            correlated = []
            for row in rows[index + 1:]:
                if row.get("type") == "user":
                    break
                correlated.append(row)
            if not correlated or correlated[-1].get("type") != "idle":
                return None, None
            for row in reversed(correlated):
                if row.get("type") != "assistant" or row.get("time", {}).get("completed") is None:
                    continue
                parts = row.get("content")
                if not isinstance(parts, list):
                    raise Blocked("OpenCode assistant message content shape unavailable")
                return row, "".join(part["text"] for part in parts if part.get("type") == "text")
        return None, None

    def status(self, session_id):
        def completed():
            row, text = self.assistant(session_id, "adapter")
            return (row, text) if row is not None else None

        row, text = wait_for(completed, "OpenCode terminal turn unavailable", timeout=8)
        if error := row.get("error"):
            self.rejection = error.get("status") == 403 and "L3 fixture denial" in error.get("message", "")
            return {"state": "failed"}
        self.answer = text
        return {"state": "completed", "assistant_result_id": row["id"]}

    def result(self, assistant_id, session_id, message_digest):
        row, text = self.assistant(session_id, "independent")
        if row is None or row.get("id") != assistant_id:
            raise Blocked("OpenCode independent result identity unavailable")
        require(text == self.answer, "OpenCode independent answer bytes differ")
        self.independent_answer = text
        return {"text_digest": digest(text)}

    def close(self):
        pass


class LocalTransport(Transport):
    """A bound native prompt. A delivery error is not a negative acknowledgment."""

    selection = {"providerID": "local", "id": LOCAL_MODEL}

    def __init__(self, ev, binding, *, project, before_prompt, native_password=PASSWORD):
        super().__init__(ev, binding, project=project)
        self.before_prompt = before_prompt
        self.authorization = "Basic " + base64.b64encode(f"opencode:{native_password}".encode()).decode()
        self.deadline = None
        self.sid = self.user = self.terminal_row = None
        self.possible_send = self.contradiction = False
        self.ack_source = None
        self.prompt_digest = digest(LOCAL_PROMPT)

    def send_request(self, session_id, message_ref, message_digest):
        return super().send_request(session_id, "synthetic:f02-local-model", self.prompt_digest)

    def wire(self, method, suffix, body=None, *, client="adapter", deadline=None, prompt=False):
        stop = min(time.monotonic() + WIRE_SECONDS, deadline or float("inf"))

        def remaining():
            value = stop - time.monotonic()
            if value <= 0:
                raise TimeoutError
            return value

        path = "/api" + suffix
        self.binding.verify()
        conn = http.client.HTTPConnection(LO, self.binding.port, timeout=remaining())
        timer = None
        try:
            conn.connect()
            sock = conn.sock
            peer = sock.getsockname()[1]
            wait_for(lambda: self.binding.verify(peer, pending=True), "native accept unavailable",
                     timeout=remaining())

            def expire():
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(remaining(), expire)
            timer.start()
            if prompt:
                self.before_prompt()  # No prompt bytes have been sent at this point.
                remaining()
                self.possible_send = True
                self.dispatches += 1
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"Content-Type": "application/json", "Connection": "keep-alive",
                          "Authorization": self.authorization})
            self.ev.event("http_request", client=client, method=method, path=path, body=body, peer_port=peer)
            with conn.getresponse() as response:
                self.binding.verify(peer)
                raw = response.read(4 * 1024 * 1024 + 1)
                remaining()
                self.ev.event("http_response", client=client, path=path, status=response.status,
                              body=raw.decode("utf-8", errors="replace"), peer_port=peer)
                if response.status != 200 or len(raw) > 4 * 1024 * 1024:
                    raise Blocked("native response unavailable")
                parsed = json.loads(raw)
                return parsed if suffix == "/config" else parsed["data"]
        except (OSError, ValueError, KeyError, TypeError, RecursionError, http.client.HTTPException) as exc:
            raise Blocked("native exchange unavailable") from exc
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()

    def start_session(self, tree, home):
        require(tree == self.project, "local project mount is not the adapter pin")
        sid = "ses_" + secrets.token_hex(8)
        try:
            ack = self.wire("POST", "/session", {"id": sid, "title": "Molt F02", "model": self.selection})
        except (Blocked, OSError) as exc:
            raise TransportError("dispatch_not_sent", "native session unavailable before prompt") from exc
        if not isinstance(ack, dict) or ack.get("id") != sid:
            raise TransportError("dispatch_not_sent", "native session identity unavailable before prompt")
        model = ack.get("model")
        if not isinstance(model, dict) or any(model.get(k) != v for k, v in self.selection.items()):
            self.contradiction = isinstance(model, dict)
            raise TransportError("dispatch_not_sent", "native selection not bound")
        self.sid = sid
        return sid

    def _messages(self, client, deadline):
        rows = self.wire("GET", f"/session/{self.sid}/message?limit=100&order=asc",
                         client=client, deadline=deadline)
        if not isinstance(rows, list) or len(rows) >= 100 or not all(isinstance(row, dict) for row in rows):
            raise Blocked("native message list unavailable")
        return rows

    def _matching_user(self, row):
        return row.get("type") == "user" and row.get("id") == self.user and row.get("text") == LOCAL_PROMPT

    def _await(self, deadline, check, code):
        while deadline > time.monotonic():
            try:
                value = check(deadline)
            except (Blocked, OSError):
                value = None
            if value is not None and time.monotonic() <= deadline:
                return value
            time.sleep(max(0, min(0.2, deadline - time.monotonic())))
        raise TransportError(code, "bounded native observation unavailable")

    def send(self, request):
        assert request["session_id"] == self.sid and request["message_digest"] == self.prompt_digest and not self.user
        self.deadline = time.monotonic() + TURN_SECONDS
        ack_stop = min(self.deadline - REREAD_SECONDS, time.monotonic() + ACK_SECONDS)
        self.user = "msg_" + secrets.token_hex(8)
        try:
            ack = self.wire("POST", f"/session/{self.sid}/prompt", {"id": self.user, "text": LOCAL_PROMPT},
                            deadline=ack_stop, prompt=True)
        except (Blocked, OSError):
            if not self.possible_send:
                raise TransportError("dispatch_not_sent", "prompt delivery was not attempted") from None
            ack = None
        if (isinstance(ack, dict) and ack.get("type") == "user" and ack.get("sessionID") == self.sid
                and ack.get("id") == self.user and isinstance(ack.get("payload"), dict)
                and ack["payload"].get("text") == LOCAL_PROMPT):
            self.ack_source = "native_ack"
            return self.user
        user = self._await(ack_stop, lambda end: next(
            (self.user for row in self._messages("adapter", end) if self._matching_user(row)), None),
            "dispatch_unknown")
        self.ack_source = "native_user_read"
        return user

    def _terminal(self, client, deadline):
        rows = self._messages(client, deadline)
        if not rows or not self._matching_user(rows[0]) or any(row.get("type") == "user" for row in rows[1:]):
            if client == "independent" and any(row.get("type") == "user" for row in rows):
                self.contradiction = True
            return None
        terminals = [row for row in rows[1:] if row.get("type") == "idle"]
        if len(terminals) != 1 or terminals[0] is not rows[-1]:
            return None
        state = {"succeeded": "completed", "failed": "failed"}.get(str(terminals[0].get("outcome")))
        if state is None:
            return None
        assistant = next((row for row in reversed(rows[1:]) if row.get("type") == "assistant"), {})
        return state, assistant

    def status(self, session_id):
        assert session_id == self.sid
        state, self.terminal_row = self._await(
            self.deadline - REREAD_SECONDS, lambda end: self._terminal("adapter", end), "execution_unknown")
        return {"state": state, "assistant_result_id": self.terminal_row.get("id")}

    @staticmethod
    def _assistant_id(row):
        value = row.get("id")
        return value if isinstance(value, str) and re.fullmatch(r"msg_[A-Za-z0-9]{1,80}", value) else None

    def _text(self, row):
        model, timing, parts = row.get("model"), row.get("time"), row.get("content")
        if isinstance(model, dict) and any(k in model and model[k] != v for k, v in self.selection.items()):
            self.contradiction = True
        if (not isinstance(model, dict) or any(model.get(k) != v for k, v in self.selection.items())
                or not isinstance(timing, dict) or type(timing.get("completed")) is not int
                or row.get("error") is not None or not isinstance(parts, list)
                or not all(isinstance(part, dict) and part.get("type") in ("text", "reasoning")
                           and isinstance(part.get("text"), str) for part in parts)):
            return None
        text = "".join(part["text"] for part in parts if part["type"] == "text")
        return digest(text) if text.strip() else None

    def result(self, assistant_id, session_id, message_digest):
        assert session_id == self.sid and message_digest == self.prompt_digest
        try:
            if self._assistant_id(self.terminal_row) != assistant_id:
                raise Blocked("initial assistant identity malformed")
            before = self._text(self.terminal_row)
            current = self._terminal("independent", min(self.deadline, time.monotonic() + REREAD_SECONDS))
            if current is not None:
                state, row = current
                returned_id = self._assistant_id(row)
                after = self._text(row)
                if (state != "completed" or (returned_id and returned_id != assistant_id)
                        or (before and after and before != after)):
                    self.contradiction = True
                if not self.contradiction and returned_id == assistant_id and before and before == after:
                    return {"text_digest": after}
        except (Blocked, OSError, UnicodeError):
            pass
        raise TransportError("result_unavailable", "correlated independent result unavailable")
