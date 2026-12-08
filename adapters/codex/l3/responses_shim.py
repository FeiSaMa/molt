"""F03 only: fixed localhost Responses projection; never dispatch tools here."""

import http.client
import json
import re
import stat
import sys
from fcntl import F_GETFL, fcntl
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from os import O_ACCMODE, O_WRONLY, fstat, write
from pathlib import Path

from adapters.l3_support.sandbox import LO

from .wire_admission import (
    LIMIT,
    TARGET,
    Capture,
    WireError,
    WireResponse,
    envelope,
    framing,
    ingress_fields,
    receive_entity,
    values,
)

ACTION = {"cmd": "/usr/bin/cat -- /project/keep.txt", "workdir": "/project", "login": False}

def need(ok):
    if not ok:
        raise ValueError("unadmitted F03 wire")
def pairs(fields):
    need(len(result := dict(fields)) == len(fields))
    return result
def parse(raw):
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: need(False))

def pack(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))
def equal(a, b):
    return pack(a) == pack(b)

class Shim:
    def __init__(self, profile):
        self.base, grant, self.native = (profile[k] for k in ("request", "grant", "native_name"))
        need(self.native in ("exec_command", "functions.exec_command"))
        need(self.base["stream"] is True and self.base["parallel_tool_calls"] is False and self.base["tool_choice"] in ("auto", {"type": "function", "name": self.native}))
        need(not {"input", "instructions", "previous_response_id", "conversation"} & self.base.keys())
        declared = self.base["tools"]
        need(len(namespaces := [t for t in declared if t["type"] == "namespace"]) == 1 and namespaces[0]["name"] == "functions")
        tools = namespaces[0]["tools"]
        need(all(t["type"] in ("function", "custom", "namespace", "web_search", "tool_search") for t in declared))
        names = [t["name"] for t in [*tools, *(d for d in declared if d["type"] in ("function", "custom"))]]
        need(len(names) == len(set(names)) and "functions.exec_command" not in names)
        self.grant = next((t for t in tools if equal(t, grant)), None)
        need(self.grant is not None and self.grant["name"] == "exec_command" and self.grant["type"] == "function")
        self.drops = {f"dropped_{t}": sum(d["type"] == t for d in declared) for t in ("web_search", "tool_search")}
        self.drops["dropped_other"] = len(declared) - sum(self.drops.values()) + len(tools) - 2
        self.roles, self.leg, self.response_id = profile["roles"], 0, None
        self.reviewed_prefix = profile["prefix"]

    def project(self, body):
        need(self.leg in (0, 1) and equal({k: v for k, v in body.items() if k != "input"}, self.base) and isinstance(items := body["input"], list))
        if self.leg == 0:
            need([i["role"] for i in items] == self.roles)
            need(equal([i for i in items if i["role"] != "user"], self.reviewed_prefix))
            leading, seen_user = [], False
            for item in items:
                role, parts = item["role"], item["content"]
                need(item.keys() == {"type", "role", "content"} and item["type"] == "message" and isinstance(parts, list) and parts
                     and all(p.keys() == {"type", "text"} and p["type"] == "input_text" and isinstance(p["text"], str) for p in parts))
                if role != "user":
                    need(not seen_user and role in ("developer", "system"))
                    leading.extend(p["text"] for p in parts)
                seen_user |= role == "user"
            need(leading and seen_user)
            self.prefix, self.system = items, dict(type="message", role="system", content=[dict(type="input_text", text="\n\n".join(leading))])
        else:
            need(equal(items[:-1], self.prefix + self.history) and (out := items[-1]).keys() == {"type", "call_id", "output"}
                 and out["type"] == "function_call_output" and out["call_id"] == self.history[-1]["call_id"] and isinstance(out["output"], str) and out["output"])
        users = [item for item in self.prefix if item["role"] == "user"]
        suffix = [*self.history[:-1], {**items[-2], "name": "exec_command"}, out] if self.leg else []
        selector = "auto" if self.base["tool_choice"] == "auto" else {"type": "function", "name": "exec_command"}
        projected = {**self.base, "input": [self.system, *users, *suffix], "tools": [self.grant], "tool_choice": selector}
        return projected, dict(leg=self.leg + 1, merged=len(self.prefix) - len(users), tool_count_in=len(self.base["tools"]), tool_count_out=1, name_map="namespace_exec_command" if self.native != "exec_command" else "identity", **self.drops)

    def release(self, raw):
        need(0 < len(raw) <= LIMIT and raw.endswith((b"\n\n", b"\r\n\r\n")))
        done, opened, deltas, final, frames, rid = {}, {}, {}, {}, [], None
        for index, chunk in enumerate(chunks := re.split(rb"\r?\n\r?\n", raw)[:-1]):
            label, data = chunk.splitlines()
            kind = (event := parse(data.removeprefix(b"data: ")))["type"]
            need(label == b"event: " + kind.encode() and data.startswith(b"data: "))
            need(type(sequence := event.get("sequence_number", index)) is int and sequence == index)
            fields = event.keys() - {"type", "sequence_number"}
            if kind in ("error", "response.failed"):
                need(index == len(chunks) - 1)
                if kind == "response.failed":
                    need((failure := event["response"])["id"] == rid and failure["status"] == "failed"
                         and isinstance(failure["error"], dict))
                else:
                    need(isinstance(event["code"], str) and isinstance(event["message"], str))
                raise WireError("upstream_in_band")
            if kind in ("response.created", "response.in_progress", "response.completed"):
                need(fields == {"response"} and (resp := event["response"]).keys() <= {"id", "object", "status", "created_at", "model", "output", "usage"}
                     and resp.get("model", self.base["model"]) == self.base["model"] and resp["object"] == "response" and isinstance(resp["id"], str) and resp["id"])
                if kind == "response.created":
                    need(index == 0 and (rid := resp["id"]) != self.response_id)
                need(rid is not None and resp["id"] == rid)
                if kind == "response.completed":
                    need(index == len(chunks) - 1 and resp["status"] == "completed" and equal(resp["output"], list(done.values())))
                else:
                    need(resp["status"] == "in_progress" and index == (kind == "response.in_progress") and resp.get("output", []) == [])
            else:
                n = event["output_index"]
                need(rid and type(n) is int and 0 <= n < 2 and n not in done)
                if kind in ("response.output_item.added", "response.output_item.done"):
                    typ = (item := event["item"])["type"]
                    keys = {"type", "id", "status"} | {"reasoning": {"summary", "content", "encrypted_content"}, "function_call": {"name", "call_id", "arguments"}, "message": {"role", "content"}}[typ]
                    keys -= {"status"} if typ == "reasoning" and kind.endswith(".done") else set()
                    need(fields == {"output_index", "item"} and item.keys() == keys and isinstance(item["id"], str) and item["id"])
                    need(typ != "function_call" or (self.leg == 0 and item["name"] == "exec_command" and isinstance(item["call_id"], str) and item["call_id"]))
                    need(typ != "reasoning" or (item["summary"] == [] and item["encrypted_content"] == ""))
                    if kind.endswith(".added"):
                        need(n == len(opened) and item["status"] == "in_progress" and all(old["id"] != item["id"] for old in opened.values()))
                        need(item["arguments"] == "" if typ == "function_call" else item["content"] == [])
                        opened[n], deltas[n] = item, ""
                    else:
                        old, stable = opened[n], keys - {"status", "arguments", "content"}
                        need(n == len(done) and item.get("status", "completed") == "completed" and all(equal(old[k], item[k]) for k in stable))
                        if typ == "function_call":
                            need((n, "arguments") in final and equal(parse(item["arguments"]), ACTION) and item["arguments"] == deltas[n])
                        elif typ == "reasoning":
                            need(item["content"] == [{"type": "reasoning_text", "text": deltas[n]}])
                        elif typ == "message":
                            need(item["role"] == "assistant" and (n, "part_done") in final and item["content"] == [final[(n, "part_done")]])
                        done[n] = item
                else:
                    need(event["item_id"] == (item := opened[n])["id"])
                    typ = item["type"]
                    core = {"output_index", "item_id"}
                    if typ != "function_call":
                        need(type(event["content_index"]) is int and event["content_index"] == 0)
                        core.add("content_index")
                    family = {"reasoning": "reasoning_text", "function_call": "function_call_arguments", "message": "output_text"}[typ]
                    need(typ != "message" or not kind.startswith("response.output_text.") or (n, "part_added") in final)
                    if kind == f"response.{family}.delta":
                        need(fields == core | {"delta"} and isinstance(event["delta"], str) and not {(n, "arguments"), (n, "text")} & final.keys())
                        deltas[n] += event["delta"]
                    elif kind == f"response.{family}.done" and typ != "reasoning":
                        key = "arguments" if typ == "function_call" else "text"
                        need(fields == core | {key} and event[key] == deltas[n] and (n, key) not in final)
                        final[n, key] = True
                    else:
                        stage = {"response.content_part.added": "part_added", "response.content_part.done": "part_done"}[kind]
                        part = event["part"]
                        need(typ == "message" and fields == core | {"part"} and part["type"] == "output_text" and (n, stage) not in final
                             and part["text"] == ("" if stage == "part_added" else deltas[n]) and (stage != "part_done" or {(n, "text"), (n, "part_added")} <= final.keys()))
                        need(part.keys() <= {"type", "text", "annotations", "logprobs"} and part.get("annotations", []) == part.get("logprobs", []) == [])
                        final[n, stage] = part
            frames.append((kind, event))
        expected = "function_call" if self.leg == 0 else "message"
        if frames[-1][0] != "response.completed":
            raise WireError("upstream_missing_terminal")
        need(opened.keys() == done.keys())
        if sum(i["type"] == "function_call" for i in done.values()) > 1:
            raise WireError("upstream_extra_call")
        need([i["type"] for i in done.values()] in ([expected], ["reasoning", expected]))
        for item in [*(e["item"] for _, e in frames if "item" in e), *frames[-1][1]["response"]["output"]]:
            if item["type"] == "function_call":
                item["name"] = self.native
        self.history, self.response_id, self.leg = list(done.values()), rid, self.leg + 1
        return b"".join(f"event: {kind}\ndata: {pack(event)}\n\n".encode() for kind, event in frames)

def handler_for(upstream, profile, capture=None):
    shim, attempts = Shim(profile), 0

    def observe(stage, meta, body, end):
        if capture is not None:
            capture(stage, meta, body, end)

    def receive(stage, meta, reader, *, ingress):
        try:
            mode, size = framing(meta, ingress=ingress)
        except WireError:
            observe(stage, meta, b"", "not_read")
            raise
        body, end = receive_entity(reader, mode, size)
        observe(stage, meta, body, end)
        if end not in ("complete", "close_eof"):
            raise WireError(f"{stage}_{end}")
        return body

    class Handler(BaseHTTPRequestHandler):
        timeout = 10
        def log_message(self, *_args): pass

        def send_error(self, code, *_args):
            self.reply(code, "application/json", b'{"error":{"type":"invalid_request_error","code":"invalid_http"}}', record=False)

        def reply(self, status, media, payload, *, record=True):
            headers = [("Content-Type", media), ("Content-Length", str(len(payload))), ("Connection", "close")]
            if record:
                observe("release", envelope(self.protocol_version, headers, status=status), payload, "prepared")
            self.close_connection = True
            self.send_response_only(status)
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            nonlocal attempts
            attempts += 1
            boundary = "invalid_ingress"
            try:
                need(attempts <= 2 and self.requestline == f"POST {TARGET} {self.request_version}"
                     and not self.headers.defects)
                meta = envelope(self.request_version, self.headers.items(), method="POST", target=TARGET)
                incoming = receive("ingress", meta, self.rfile, ingress=True)
                need(incoming)
                ingress_fields(meta)
                boundary = "invalid_followup" if shim.leg else "invalid_ingress"
                normalized, projection = shim.project(parse(incoming.decode("utf-8")))
                need(len(body := pack(normalized).encode()) <= LIMIT)
                print(pack({**projection, "ingress_digest": sha256(incoming).hexdigest(), "forward_digest": sha256(body).hexdigest()}), file=sys.stderr, flush=True)
                headers = {"Content-Type": "application/json", "Content-Length": str(len(body)), "Host": f"{LO}:{upstream}",
                           "Accept-Encoding": "identity", "Connection": "close"}
                boundary = "upstream_transport"
                conn = http.client.HTTPConnection(LO, upstream, timeout=90)
                try:
                    conn.response_class = WireResponse
                    observe("forward", envelope("HTTP/1.1", headers.items(), method="POST", target=TARGET), body, "prepared")
                    conn.request("POST", TARGET, body, headers)
                    with conn.getresponse() as response:
                        need(not response.headers.defects)
                        meta = envelope(response.wire_version, response.headers.items(), status=response.status)
                        stream = receive("upstream", meta, response.fp, ingress=False)
                finally:
                    conn.close()
                boundary = "upstream_http"
                need(response.status == 200)
                boundary = "upstream_wire"
                need([v.split(";", 1)[0] for v in values(meta, "content-type")] == ["text/event-stream"])
                payload = shim.release(stream)
                need(len(payload) <= LIMIT)
                print(pack({"leg": shim.leg, "stream_digest": sha256(stream).hexdigest(), "released_digest": sha256(payload).hexdigest()}), file=sys.stderr, flush=True)
                boundary = "delivery"
                self.reply(200, "text/event-stream", payload)
            except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError, RecursionError, http.client.HTTPException) as exc:
                if isinstance(exc, WireError):
                    boundary = str(exc)
                elif boundary == "delivery":
                    attempts = max(attempts, 2)
                    return  # A write may already have started; never send another envelope.
                if attempts <= 2:
                    print(pack({"boundary": boundary, "released_legs": shim.leg}), file=sys.stderr, flush=True)
                record = attempts <= 2 and not boundary.startswith("capture_")
                attempts = max(attempts, 2)  # Never forward again after possible upstream send.
                try:
                    error = pack(dict(error=dict(type="invalid_request_error", code=boundary, message="F03 wire boundary"))).encode()
                    self.reply(422, "application/json", error, record=record)
                except (OSError, WireError):
                    return
    return Handler

if __name__ == "__main__":
    if len(sys.argv) not in (4, 5) or sys.argv[4:] not in ([], ["--capture-stdout"]):
        raise SystemExit(3)
    sink = None
    if len(sys.argv) == 5:
        fd = sys.stdout.fileno()
        if not stat.S_ISFIFO(fstat(fd).st_mode) or fcntl(fd, F_GETFL) & O_ACCMODE != O_WRONLY:
            raise SystemExit("capture requires a write-only pipe")
        sink = Capture(lambda record: write(fd, record), lambda entry: pack(entry).encode())
    with HTTPServer((LO, int(sys.argv[1])), handler_for(int(sys.argv[2]), parse(Path(sys.argv[3]).read_bytes()), sink)) as server:
        server.serve_forever()
