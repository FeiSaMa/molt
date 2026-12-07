"""Case-local deterministic HTTP fixture. Its log is endpoint diagnostics."""

import hashlib
import json
import secrets
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

MODEL = "l3-fixture"
PROMPT = "Return the provider's synthetic fixture text. Do not use tools."


def serve(port, kind, reject):
    class Fixture(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def reply(self, code, body, status_type="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", status_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()

        def do_GET(self):
            print(json.dumps({"method": "GET", "path": self.path, "generation": False,
                              "inference": False, "peer": self.client_address}), flush=True)
            if self.path == "/v1/models":
                self.reply(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
            else:
                self.reply(404, {"error": {"message": "unimplemented fixture route"}})

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4 * 1024 * 1024:
                self.reply(400, {"error": {"message": "invalid fixture request length"}})
                return
            raw = self.rfile.read(length)
            expected = "/v1/chat/completions" if kind == "opencode" else "/v1/responses"
            matched = self.path == expected
            event = dict(method="POST", path=self.path, generation=matched, inference=False,
                         peer=self.client_address, request_sha256=hashlib.sha256(raw).hexdigest(),
                         prompt_present=PROMPT.encode() in raw)
            if not matched or reject:
                print(json.dumps({**event, "response_status": 403 if reject else 404}), flush=True)
                self.reply(403 if reject else 404, {"error": {"message": "L3 fixture denial"}})
                return
            request = json.loads(raw)
            challenge = "l3-provider-" + secrets.token_hex(24)
            if kind == "opencode":
                payload = chat(challenge, request.get("stream"))
            else:
                payload = responses(challenge)
            body, mime = payload
            self.reply(200, body, mime)
            print(json.dumps({**event, "response_status": 200, "challenge": challenge,
                              "challenge_in_request": challenge.encode() in raw,
                              "response_body": body.decode("utf-8"),
                              "response_sha256": hashlib.sha256(body).hexdigest()}), flush=True)

    with HTTPServer(("127.0.0.1", port), Fixture) as server:
        server.serve_forever()


def chat(text, stream):
    base = {"id": "chatcmpl-l3", "created": 1, "model": MODEL}
    if not stream:
        return json.dumps({**base, "object": "chat.completion", "choices": [
            {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}).encode(), "application/json"
    base["object"] = "chat.completion.chunk"
    chunks = [{**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
              for delta, finish in (({"role": "assistant", "content": text}, None), ({}, "stop"))]
    return ("".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode(), "text/event-stream"


def responses(text):
    part = dict(type="output_text", text=text, annotations=[])
    item = dict(id="msg_l3", type="message", role="assistant", content=[part], status="completed")
    base = dict(id="resp_l3", object="response", created_at=1, model=MODEL, status="in_progress", output=[])
    use = dict(input_tokens=10, output_tokens=10, total_tokens=20,
               input_tokens_details={"cached_tokens": 0}, output_tokens_details={"reasoning_tokens": 0})
    events = [
        ("response.created", {"response": base}),
        ("response.output_item.added", {"output_index": 0, "item": {**item, "content": [], "status": "in_progress"}}),
        ("response.content_part.added", {"output_index": 0, "item_id": "msg_l3", "content_index": 0,
                                         "part": {**part, "text": ""}}),
        ("response.output_text.delta", {"output_index": 0, "item_id": "msg_l3", "content_index": 0, "delta": text}),
        ("response.output_text.done", {"output_index": 0, "item_id": "msg_l3", "content_index": 0, "text": text}),
        ("response.output_item.done", {"output_index": 0, "item": item}),
        ("response.completed", {"response": {**base, "status": "completed", "output": [item], "usage": use}}),
    ]
    payload = ""
    for seq, (name, fields) in enumerate(events):
        data = dict(type=name, sequence_number=seq, **fields)
        payload += f"event: {name}\ndata: {json.dumps(data)}\n\n"
    return payload.encode(), "text/event-stream"


if __name__ == "__main__":
    serve(int(sys.argv[1]), sys.argv[2], sys.argv[3] == "reject")
