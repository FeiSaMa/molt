import os
from hashlib import sha256
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from socket import create_connection, socket
from threading import Thread
from types import SimpleNamespace

import pytest

from adapters.codex import orchestrator, record
from adapters.codex.errors import AdapterError
from adapters.codex.l3 import wire_admission
from adapters.codex.l3.local_model import PrivateEvidence, challenge, run
from adapters.codex.l3.responses_shim import ACTION, Shim, handler_for, pack, parse
from adapters.codex.l3.transport import LocalTransport
from adapters.conformance.claim import intent_digest
from adapters.l3_support import sandbox
from adapters.l3_support.evidence import Blocked


@pytest.fixture
def lane():
    grant = dict(type="function", name="exec_command", parameters={"type": "object", "default": False})
    profile = dict(roles=["developer", "system", "user"], grant=grant, native_name="functions.exec_command", request=dict(
        model="test", stream=True, parallel_tool_calls=False, tool_choice="auto", tools=[
            dict(type="namespace", name="functions", tools=[grant]), dict(type="web_search"), dict(type="tool_search")]))
    body = {**profile["request"], "input": [dict(type="message", role=role, content=[dict(type="input_text", text=text)])
            for role, text in [("developer", "d"), ("system", "s"), ("user", "TEST-PRIVATE")]]}
    profile["prefix"] = body["input"][:2]
    return profile, body
def stream(*outputs, rid="response"):
    base = dict(id=rid, object="response", status="in_progress")
    entries = [("created", dict(response=base))]
    for n, (item, middle) in enumerate(outputs):
        key = "arguments" if "arguments" in item else "content"
        entries.extend([("output_item.added", dict(output_index=n, item={**item, "status": "in_progress", key: "" if key == "arguments" else []})),
                        *((kind, dict(output_index=n, item_id=item["id"], **fields)) for kind, fields in middle),
                        ("output_item.done", dict(output_index=n, item=item))])
    entries.append(("completed", dict(response={**base, "status": "completed", "output": [i for i, _ in outputs]})))
    return "".join(f"event: response.{kind}\r\ndata: {pack(dict(type='response.' + kind, **fields))}\r\n\r\n"
                   for kind, fields in entries).encode()
def call(action=ACTION, suffix=""):
    args = pack(action).replace(":", ": ")  # Deliberately not canonical argument bytes.
    return dict(type="function_call", name="exec_command", id="i" + suffix, call_id="call" + suffix, arguments=args, status="completed"), [
        ("function_call_arguments.delta", dict(delta=args[:9])), ("function_call_arguments.delta", dict(delta=args[9:])),
        ("function_call_arguments.done", dict(arguments=args))]
def test_two_legs_and_projection(lane):
    profile, body = lane
    shim = Shim(profile)
    wrong = {**body["input"][0], "content": [dict(type="input_text", text="unreviewed")]}
    with pytest.raises(ValueError):
        shim.project({**body, "input": [wrong, *body["input"][1:]]})
    projected, log = shim.project(body)
    assert projected["input"][0]["content"][0]["text"] == "d\n\ns"
    assert projected["tools"][0] is profile["request"]["tools"][0]["tools"][0] and "TEST-PRIVATE" not in pack(log)
    assert log["dropped_web_search"] == log["dropped_tool_search"] == 1
    item, middle = call()
    raw = stream((item, middle))
    with pytest.raises(ValueError):
        shim.release(raw[:-1])
    assert shim.release(raw).count(b'"name":"functions.exec_command"') == 3
    output = dict(type="function_call_output", call_id="call", output="Actual output\n")
    linked = [*body["input"], {**item, "name": shim.native}, output]
    with pytest.raises(ValueError):
        shim.project({**body, "input": [*linked[:-1], {**output, "call_id": "wrong"}]})
    assert shim.project({**body, "input": linked})[0]["input"][-2:] == [item, output]
    answer = dict(type="message", role="assistant", status="completed", id="m", content=[part := dict(type="output_text", text='{"seed":"actual"}')])
    middle = [(kind, dict(content_index=0, **fields)) for kind, fields in [
        ("content_part.added", dict(part={**part, "text": ""})), ("output_text.delta", dict(delta=part["text"])),
        ("output_text.done", dict(text=part["text"])), ("content_part.done", dict(part=part))]]
    with pytest.raises(ValueError):
        shim.release(stream((answer, middle[1:3] + middle[:1] + middle[3:]), rid="follow"))
    shim.release(stream((answer, middle), rid="follow"))
    with pytest.raises(ValueError):
        shim.project(body)
@pytest.mark.parametrize("case", ["late", "mixed", "selector", "collision", "grant", "defaults", "escalation"])
def test_denies_unreviewed_wire(lane, case):
    profile, body = lane
    shim = Shim(profile)
    with pytest.raises(ValueError):
        if case == "collision":
            Shim({**profile, "request": {**shim.base, "tools": [*body["tools"], shim.grant]}})
        elif case == "grant":
            Shim({**profile, "grant": {**shim.grant, "parameters": {**shim.grant["parameters"], "default": 0}}})
        elif case in {"late", "mixed", "selector"}:
            if case == "late":
                body["input"].append(body["input"][0])
            if case == "mixed":
                body["input"][0]["content"].append(dict(type="input_image", text="unreviewed"))
            shim.project({**body, **({"tool_choice": "required"} if case == "selector" else {})})
        else:
            action = {k: v for k, v in ACTION.items() if k != "login"} if case == "defaults" else {**ACTION, "sandbox_permissions": "require_escalated"}
            shim.release(stream(call(action)))
    assert shim.leg == 0

@pytest.fixture
def pin(tmp_path):
    (tree := tmp_path / "tree").mkdir()
    (tree / "keep.txt").write_bytes(raw := b"0" * 48)
    return dict(export_path=str(tree), digests={"keep.txt": sha256(raw).hexdigest()}, snapshot="snap", state_id="state",
                branch="main", generation=1, head="snap")
def test_pin_preflight(tmp_path, pin, monkeypatch):
    assert challenge(pin) == sha256(pack({"seed": "0" * 48}).encode()).hexdigest()
    with pytest.raises(Blocked, match="seed_custody"):
        challenge({**pin, "digests": {"keep.txt": "wrong"}})
    monkeypatch.setattr("adapters.codex.l3.local_model.admit", lambda *_: pytest.fail("formal path reached"))
    with pytest.raises(Blocked, match="wire_admission_hold"):
        run({"references": {}}, tmp_path)

@pytest.mark.parametrize(("fault", "outcome"), [
    ("presend", "dispatch_unknown"), ("no_reply", "dispatch_unknown"), ("unmatched", "execution_unknown"),
    ("failed", "execution_failed"), ("sink", "result_unavailable"), ("early_claim", "result_unavailable"),
    ("reread", "result_unavailable"), ("early_sink", "result_unavailable"), ("reply_sink", "result_unavailable"),
    ("binding_sink", "result_unavailable"), ("bad_peer", "dispatch_unknown"), ("wrong_reply", "dispatch_unknown"),
])
def test_terminal_durability_at_websocket_boundary(tmp_path, pin, monkeypatch, fault, outcome):
    path, claim_path, sends, ev = tmp_path / "record", tmp_path / "claim", [], PrivateEvidence(tmp_path)
    terminal = dict(method="turn/completed", params=dict(threadId="thread", turn=dict(
        id="unmatched" if fault == "unmatched" else "turn", status="failed" if fault == "failed" else "completed")))
    reply = dict(id=True if fault == "wrong_reply" else 1, result=dict(turn=dict(id="turn")))
    (fd := tmp_path / "fd").mkdir()
    ident = dict(pid=1, start_ticks=2, sha256="image")
    listener, peer = ("tcp", address := sandbox.local_address(2), "", "0A", "1"), ("tcp", address, sandbox.local_address(1), "01", "2")
    for *_, inode in (listener, peer):
        (fd / inode).symlink_to(f"socket:[{inode}]")
    monkeypatch.setattr(sandbox, "proc", lambda _: tmp_path)
    monkeypatch.setattr(sandbox, "identity", lambda _: ident)
    monkeypatch.setattr(sandbox, "endpoints", lambda _: [listener] if fault == "bad_peer" and sends else [listener, peer])
    wire = LocalTransport(ev, sandbox.Binding(ev, ident, 2), project=tmp_path / "tree", model="test", prompt="test", answer_digest="unused")
    def start(*_):
        assert record.load(path)["evidence"]["scope"] == "caller_mediated"
        wire.main.peer = 1
        wire.main.socket = SimpleNamespace(recv=lambda _: b"", settimeout=lambda _: None, close=lambda: None, sendall=sends.append)
        return "thread"
    def event(name, **fields):
        if name == "ws_send":
            assert record.load(path)["dispatch"]["request_digest"] == intent_digest(fields["message"])
        if ((fault in {"sink", "early_sink"} and fields.get("message") == terminal)
                or (fault == "reply_sink" and fields.get("message") == reply)
                or (fault == "binding_sink" and name == "connection_bound" and sends)):
            saved = record.load(path)
            assert (saved["dispatch"]["state"], saved["codex_turn_id"], saved["result"]["terminal"]) == ("accepted", "turn", "completed")
            ev.path = tmp_path / "missing"
        PrivateEvidence.append(ev, name, **fields)
    def fail(*_):
        if fault == "early_claim":
            assert record.outcome_of(record.load(path)) == "result_unavailable"
        raise OSError("synthetic write failure")
    def verify(*_):
        assert fault == "reread" and record.outcome_of(record.load(path)) == "result_unavailable"
        raise AdapterError("result_unavailable", "independent reread missing")
    wire.start_thread, wire.verify_result, ev.append = start, verify, event
    early = {"early_claim", "early_sink", "reply_sink", "binding_sink", "bad_peer", "wrong_reply"}
    for message in ([terminal] if fault == "no_reply" else [terminal, reply] if fault in early else [reply, terminal]):
        payload = pack(message).encode()
        wire.main.buffer.extend(b"\x81\x7e" + len(payload).to_bytes(2, "big") + payload)
    if fault == "early_claim":
        monkeypatch.setattr(orchestrator.claim, "mark_sent", fail)
    if fault == "presend":
        monkeypatch.setattr(record, "atomic_write", lambda p, b, atomic=record.atomic_write: fail() if b'"sent_unknown"' in b and not sends else atomic(p, b))
    with pytest.raises(Blocked if fault == "unmatched" else AdapterError):
        orchestrator.execute(pin, path, claim_path, wire, "owner")
    assert record.outcome_of(saved := record.load(path)) == outcome
    if outcome == "dispatch_unknown":
        assert (saved["dispatch"]["state"], saved["codex_turn_id"], saved["result"]) == ("intent" if fault == "presend" else "sent_unknown", None, {})
    with pytest.raises(AdapterError, match="original attempt"):
        orchestrator.execute(pin, path, claim_path, wire, "owner")
    assert len(sends) == (0 if fault == "presend" else 1)


@pytest.fixture
def bridge(lane):
    """Scripted no-model peer on a disposable loopback port. The real handler uses real HTTP."""
    profile, _ = lane
    replies, received, captured = [], [], []

    class Upstream(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_POST(self):
            received.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            status, media, headers, payload = replies.pop(0)
            self.send_response_only(status)
            self.send_header("Content-Type", media)
            self.send_header("Connection", "close")
            for key, val in headers.items():
                self.send_header(key, str(val))
            self.end_headers()
            self.wfile.write(payload)
            self.close_connection = True

    with HTTPServer(("127.0.0.1", 0), Upstream) as upstream:
        thread = Thread(target=upstream.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield upstream.server_port, replies, received, captured
        finally:
            upstream.shutdown()
            thread.join()


def transact(handler, payload, *, headers=()):
    data = f"POST /v1/responses HTTP/1.1\r\nHost: 127.0.0.1:38032\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
    data += "".join(f"{k}: {v}\r\n" for k, v in headers)
    sent = BytesIO((data + "\r\n").encode() + payload)
    received = bytearray()
    handler(SimpleNamespace(makefile=lambda *_: sent, settimeout=lambda _: None, sendall=received.extend), ("127.0.0.1", 1), None)
    response = HTTPResponse(SimpleNamespace(makefile=lambda *_: BytesIO(received)))
    response.begin()
    return response.status, response.headers["Content-Type"], response.read()


def scripted(payload, *, status=200, media="text/event-stream", headers=None):
    return status, media, {"Content-Length": len(payload)} if headers is None else headers, payload


@pytest.mark.parametrize(("scenario", "code", "end"), [
    ("http", "upstream_http", "complete"), ("eof", "upstream_eof", "eof"),
    ("closed", "upstream_missing_terminal", "close_eof"), ("in-band", "upstream_in_band", "complete"),
    ("late", "upstream_extra_call", "complete"), ("ok", None, "complete"),
])
def test_http_actual_upstream_release_or_buffered_rejection(lane, bridge, scenario, code, end):
    upstream, replies, received, captured = bridge
    shim = handler_for(upstream, lane[0], lambda *record: captured.append(record))
    _, request = lane
    first = stream(call())
    partial = first[:first.rindex(b"event: response.completed")]
    if scenario == "http":
        reply = scripted(b'{"error":{"type":"invalid_request_error","message":"PRIVATE"}}', status=400, media="application/json")
    elif scenario == "eof":
        reply = scripted(partial, headers={"Content-Length": len(first)})
    elif scenario == "closed":
        reply = scripted(partial, headers={})
    elif scenario == "in-band":
        reply = scripted(partial + b'event: error\ndata: {"type":"error","code":"test_error","message":"PRIVATE"}\n\n')
    elif scenario == "late":
        reply = scripted(stream(call(), call(suffix="2")))
    else:
        reply = scripted(first)
    replies.append(reply)
    raw = b" \n" + pack(request).encode() + b"\t"
    status, media, payload = transact(shim, raw)
    assert len(received) == 1 and received[0] == ("/v1/responses", captured[1][2])
    assert [r[0] for r in captured] == ["ingress", "forward", "upstream", "release"]
    assert [r[2] for r in captured[::2]] == [raw, reply[-1]] and captured[2][3] == end
    assert captured[3][1]["status"] == status and captured[3][2] == payload
    if code is not None:
        assert (status, media) == (422, "application/json") and parse(payload)["error"]["code"] == code
        assert not any(mark in payload for mark in (b"PRIVATE", b"event:", b"exec_command", b"arguments"))
        assert transact(shim, raw)[0] == 422 and len(received) == 1  # Shim does not resend; not a native retry claim.
    else:
        assert (status, media) == (200, "text/event-stream") and payload.count(b'"name":"functions.exec_command"') == 3
        packet = wire_admission.replay_packet(captured[0][1], raw, sha256(raw).hexdigest(), port=38034)
        assert packet.endswith(b"\r\n\r\n" + raw) and b"Host: 127.0.0.1:38034\r\n" in packet
        for changed in (raw + b"\n", raw.replace(b"\t", b" ")):
            with pytest.raises(wire_admission.WireError, match="replay_entity"):
                wire_admission.replay_packet(captured[0][1], changed, sha256(raw).hexdigest())
        replayed = []
        replies.append(scripted(first))
        with HTTPServer(("127.0.0.1", 0), handler_for(upstream, lane[0], lambda *r: replayed.append(r))) as server:
            packet = wire_admission.replay_packet(captured[0][1], raw, sha256(raw).hexdigest(), port=server.server_port)
            with create_connection(server.server_address, timeout=5) as client:
                client.sendall(packet)
                server.handle_request()
                response = HTTPResponse(client)
                response.begin()
                assert response.status == 200 and response.read() == payload
        assert captured[0][2:] == replayed[0][2:] == (raw, "complete")
        assert {**captured[0][1], "headers": [[k, f"127.0.0.1:{server.server_port}" if k == "Host" else v]
                                             for k, v in captured[0][1]["headers"]]} == replayed[0][1]
        assert len(received) == 2 and received[0] == received[1]


@pytest.mark.parametrize(("headers", "malformed", "code"), [
    ((('Transfer-Encoding', 'chunked'),), False, "transfer_encoding"),
    ((('Content-Encoding', 'gzip'),), False, "content_encoding"),
    ((('Content-Length', '1'),), False, "content_length"),
    ((('Authorization', 'PRIVATE'),), False, "unreviewed_header"),
    ((), True, "invalid_ingress"),
])
def test_http_invalid_ingress_forwards_zero(lane, bridge, headers, malformed, code):
    upstream, _, received, captured = bridge
    shim = handler_for(upstream, lane[0], lambda *record: captured.append(record))
    status, media, body = transact(shim, b"{" if malformed else pack(lane[1]).encode(), headers=headers)
    assert (status, media) == (422, "application/json") and parse(body)["error"]["code"] == code
    assert not received and "PRIVATE" not in repr(captured)
    if code == "transfer_encoding":
        assert captured[0][3] == "not_read"
        with pytest.raises(wire_admission.WireError, match=code):
            wire_admission.replay_packet(captured[0][1], b"", sha256(b"").hexdigest())


@pytest.mark.parametrize("change", ["history_id", "history_order", "output_id", "response_link"])
def test_http_invalid_followup_forwards_only_initial(lane, bridge, change):
    upstream, replies, received, captured = bridge
    shim = handler_for(upstream, lane[0], lambda *record: captured.append(record))
    _, initial = lane
    replies.append(scripted(stream(call())))
    assert transact(shim, pack(initial).encode())[0] == 200
    history = {**call()[0], "name": "functions.exec_command"}
    out = dict(type="function_call_output", call_id="call", output=" \r\n\\u2603☃\n")
    followup = {**initial, "input": [*initial["input"], history, out]}
    if change == "history_id":
        history["id"] = "wrong"
    elif change == "output_id":
        out["call_id"] = "wrong"
    elif change == "response_link":
        followup["previous_response_id"] = "invented"
    else:
        followup["input"][-2:] = [out, history]
    status, _, body = transact(shim, pack(followup).encode())
    assert status == 422 and parse(body)["error"]["code"] == "invalid_followup"
    assert [entry[0] for entry in captured].count("forward") == len(received) == 1


@pytest.mark.parametrize(("wire", "data", "end"), [
    (b"3\r\nabc\r\n0\r\n\r\n", b"abc", "complete"), (b"3\r\nab", b"ab", "eof"),
    (b"3\r\nabcXX0\r\n\r\n", b"abc", "invalid_chunk"), (b"3\r\nabc\r\n0\r\n", b"abc", "eof"),
    (b"100001\r\n", b"", "overflow"),
])
def test_chunked_entity_custody(wire, data, end):
    assert wire_admission.receive_entity(BytesIO(wire), "chunked", None) == (data, end)


def test_capture_sink_bounds_and_short_write(monkeypatch):
    sink = BytesIO()
    capture = wire_admission.Capture(sink.write, lambda entry: pack(entry).encode())
    raw = b" \n\xff\x00\n"
    capture("ingress", {}, raw, "complete")
    line, entity = sink.getvalue().split(b"\n", 1)
    assert entity == raw and parse(line)["sha256"] == sha256(raw).hexdigest()
    monkeypatch.setattr(wire_admission, "CHANNEL_LIMIT", len(sink.getvalue()))
    with pytest.raises(wire_admission.WireError, match="capture_limit"):
        capture("upstream", {}, b"", "complete")
    capture = wire_admission.Capture(lambda _record: 1, lambda entry: pack(entry).encode())
    with pytest.raises(wire_admission.WireError, match="capture_failed"):
        capture("upstream", {}, b"", "complete")


def test_http_linked_success_conserves_output(lane, bridge, tmp_path):
    upstream, replies, received, captured = bridge
    sink = BytesIO()
    writer = wire_admission.Capture(sink.write, lambda entry: pack(entry).encode())

    def capture(*record):
        writer(*record)
        captured.append(record)

    shim = handler_for(upstream, lane[0], capture)
    _, initial = lane
    first = stream(call())
    chunked = f"{len(first):x}\r\n".encode() + first + b"\r\n0\r\n\r\n"
    replies.append(scripted(chunked, headers={"Transfer-Encoding": "chunked"}))
    status, _, response = transact(shim, pack(initial).encode())
    assert status == 200 and captured[2][2:] == (first, "complete")
    history = parse(response.strip().splitlines()[-1].removeprefix(b"data: "))["response"]["output"]
    out = dict(type="function_call_output", call_id=history[-1]["call_id"], output=" \r\n\\u2603☃\n")
    text = pack({"seed": out["output"]})
    part = dict(type="output_text", text=text)
    answer = dict(type="message", role="assistant", status="completed", id="m", content=[part])
    middle = [(kind, dict(content_index=0, **fields)) for kind, fields in [
        ("content_part.added", dict(part={**part, "text": ""})), ("output_text.delta", dict(delta=text)),
        ("output_text.done", dict(text=text)), ("content_part.done", dict(part=part))]]
    replies.append(scripted(stream((answer, middle), rid="r2")))
    status, _, response = transact(shim, pack({**initial, "input": [*initial["input"], *history, out]}).encode())
    assert status == 200 and len(received) == 2
    assert parse(received[1][1])["input"][-2:] == [call()[0], out]
    assert parse(parse(response.strip().splitlines()[-1].removeprefix(b"data: "))["response"]["output"][0]["content"][0]["text"]) == {"seed": out["output"]}
    (tmp_path / "synthetic-shim-originals.bin").write_bytes(sink.getvalue())


@pytest.mark.parametrize(("failed_stage", "expected_forwards"), [("ingress", 0), ("release", 1)])
def test_http_capture_loss_prevents_sse_release(lane, bridge, failed_stage, expected_forwards):
    upstream, replies, received, _ = bridge
    replies.append(scripted(stream(call())))
    writer = wire_admission.Capture(BytesIO().write, lambda entry: pack(entry).encode())

    def capture(stage, *data):
        if stage == failed_stage:
            raise wire_admission.WireError("capture_failed")
        writer(stage, *data)

    shim = handler_for(upstream, lane[0], capture)
    status, media, payload = transact(shim, pack(lane[1]).encode())
    assert (status, media) == (422, "application/json") and parse(payload)["error"]["code"] == "capture_failed"
    assert len(received) == expected_forwards


def test_f03a_denial_probe_and_custody(tmp_path):
    source = tmp_path / "keep.txt"
    with socket() as control:
        control.bind((sandbox.LO, 0))
        port = control.getsockname()[1]
        receipt = wire_admission.a_denial_probe(port, source=source)
        source.touch()
        with pytest.raises(wire_admission.WireError, match="a_probe_not_denied"):
            wire_admission.a_denial_probe(port, source=source)
        alias = tmp_path / "alias"
        alias.symlink_to(tmp_path / "missing")
        with pytest.raises(wire_admission.WireError, match="a_probe_not_denied"):
            wire_admission.a_denial_probe(port, source=alias)
        control.listen()
        with pytest.raises(wire_admission.WireError, match="a_probe_not_denied"):
            wire_admission.a_denial_probe(port, source=tmp_path / "missing")
    def channels():
        return {name: BytesIO(receipt) for name in wire_admission.A_DENIAL_ORIGINS}

    assert set(wire_admission.a_denial_receipts(channels()).values()) == {"control_refused_source_missing"}
    missing = channels()
    missing.pop("shim_child")
    with pytest.raises(wire_admission.WireError, match="a_probe_origins"):
        wire_admission.a_denial_receipts(missing)
    sentinel = os.urandom(32)
    for corrupt, code in ((receipt + sentinel, "eof"), (receipt[:-1], "value"), (sentinel, "value")):
        with pytest.raises(wire_admission.WireError, match=f"^a_probe_{code}$"):
            wire_admission.a_denial_receipts({**channels(), "shim_child": BytesIO(corrupt)})

    def lost(_size):
        raise TimeoutError(sentinel)

    with pytest.raises(wire_admission.WireError, match="^a_probe_channel$"):
        wire_admission.a_denial_receipts({**channels(), "shim_child": SimpleNamespace(read=lost)})


def test_f03a_listener_attributed_peer_and_mismatch():
    with socket() as listener:
        listener.bind((sandbox.LO, 0))
        listener.listen()
        with create_connection(listener.getsockname(), timeout=1) as trusted, listener.accept()[0]:
            pid = os.getpid()
            ident = sandbox.identity(pid)
            argv = (sandbox.proc(pid) / "cmdline").read_bytes().split(b"\0")[:-1]
            inode = str(os.fstat(listener.fileno()).st_ino)
            port, peer = listener.getsockname()[1], trusted.getsockname()[1]
            wire_admission.a_listener_snapshot(ident, argv, port, inode, peer_port=peer)
            for changed, command, node, endpoint, code in (
                ({**ident, "start_ticks": "wrong"}, argv, inode, peer, "identity"),
                ({**ident, "sha256": "wrong"}, argv, inode, peer, "identity"),
                (ident, [b"wrong"], inode, peer, "identity"),
                (ident, argv, "0", peer, "socket"),
                (ident, argv, inode, port, "peer"),
            ):
                with pytest.raises(wire_admission.WireError, match=f"a_listener_{code}"):
                    wire_admission.a_listener_snapshot(changed, command, port, node, peer_port=endpoint)
    with pytest.raises(wire_admission.WireError, match="a_listener_socket"):
        wire_admission.a_listener_snapshot(ident, argv, port, inode)


def test_f03a_closure_and_initialize_only():
    census = dict(members=(), listeners=(), sockets=(), namespaces=(), writers=(), eof=True, lost=0)
    assert wire_admission.a_closure_receipt(**census) == b"closed\n"
    for k in ("members", "listeners", "sockets", "namespaces", "writers"):
        for bad in ((1,), None):
            with pytest.raises(wire_admission.WireError, match="a_closure_survivor_or_unknown"):
                wire_admission.a_closure_receipt(**{**census, k: bad})
    for bad in (dict(eof=False), dict(lost=1)):
        with pytest.raises(wire_admission.WireError, match="a_closure_channel"):
            wire_admission.a_closure_receipt(**{**census, **bad})
    sends = []
    for method in ("initialize", "initialized"):
        sends.append(wire_admission.a_control_message(method))
    for method in ("thread/start", "turn/start"):
        with pytest.raises(wire_admission.WireError, match="wire_admission_hold"):
            sends.append(wire_admission.a_control_message(method))
    assert [message["method"] for message in sends] == ["initialize", "initialized"]


def test_f03a_role_domains_reject_shared_namespace(tmp_path, monkeypatch):
    pids = dict(native=-1, shim=-2, shim_child=-3, upstream=-4, upstream_child=-5)
    domains = {os.getpid(): 0, -1: 1, -2: 2, -3: 2, -4: 4, -5: 4}
    def identity(pid):
        return {"namespaces": dict.fromkeys(("mnt", "pid", "net", "user"), domains[pid])}

    for domain in set(domains.values()) | {3}:
        (tmp_path / str(domain) / "root").mkdir(parents=True)
    monkeypatch.setattr(sandbox, "identity", identity)
    monkeypatch.setattr(sandbox, "proc", lambda pid: tmp_path / str(domains[pid]))
    wire_admission.a_role_domains(pids)
    domains[-3] = 3
    with pytest.raises(wire_admission.WireError, match="a_child_domain"):
        wire_admission.a_role_domains(pids)
    domains[-2] = domains[-3] = 1
    with pytest.raises(wire_admission.WireError, match="a_role_domain"):
        wire_admission.a_role_domains(pids)
