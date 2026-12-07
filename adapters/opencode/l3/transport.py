"""Direct OpenCode V2 HTTP transport for the opt-in probe."""

import base64
import http.client
import json
import secrets
from pathlib import Path

from adapters.l3_support.evidence import Blocked, digest, require
from adapters.l3_support.provider import MODEL, PROMPT
from adapters.l3_support.sandbox import LO, wait_for

from ..transport import TransportError

PASSWORD = "synthetic-l3-loopback"

def configure(_project, private, provider_port):
    model = {"modelID": MODEL, "name": MODEL, "capabilities": {"tools": False, "input": ["text"], "output": ["text"]},
             "limit": {"context": 8192, "output": 128}}
    (private / "opencode.json").write_text(json.dumps({
        "model": f"fixture/{MODEL}", "providers": {"fixture": {
            "name": "L3 fixture", "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{provider_port}/v1", "timeout": 5000},
            "models": {MODEL: model},
        }},
    }))
    return {"OPENCODE_SERVER_PASSWORD": PASSWORD, "OPENCODE_CONFIG": "/private/opencode.json", "OPENCODE_DISABLE_AUTOUPDATE": "true",
            "OPENCODE_DISABLE_MODELS_FETCH": "true"}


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
