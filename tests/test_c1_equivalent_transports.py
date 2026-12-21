"""Offline S5 tests for HTTP/WS transports and harness launch skeleton.

Non-root, offline: no real socket/network connection, no subprocess, no real
harness/model. All byte transports, spawners, probes and cleanup facts are
injected in-process test doubles.
"""

from __future__ import annotations

import ast
import base64
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.c1_equivalent import opencode as opencode_adapter  # noqa: E402
from tools.c1_equivalent import harness_runtime as hr  # noqa: E402
from tools.c1_equivalent import http_transport as ht  # noqa: E402
from tools.c1_equivalent import ws_transport as wt  # noqa: E402

WS_KEY = base64.b64encode(b"0123456789abcdef").decode("ascii")
RFC_KEY = "dGhlIHNhbXBsZSBub25jZQ=="
RFC_ACCEPT = "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
NETWORK_ROOTS = frozenset(
    {
        "socket",
        "ssl",
        "http",
        "urllib",
        "asyncio",
        "requests",
        "httpx",
        "aiohttp",
        "websocket",
        "websockets",
        "subprocess",
        "multiprocessing",
        "telnetlib",
        "ftplib",
        "smtplib",
        "xmlrpc",
        "webbrowser",
    }
)


# --- HTTP transport -------------------------------------------------------


def http_request(body: bytes = b'{"a":1}') -> ht.HttpRequest:
    headers = (("Host", "127.0.0.1:18080"), ("Content-Type", "application/json"))
    return ht.HttpRequest("POST", "/api/session", headers, body)


def response_bytes(status: str, headers: list[tuple[str, str]], body: bytes = b"") -> bytes:
    head = f"HTTP/1.1 {status}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers) + "\r\n"
    return head.encode("latin-1") + body


def test_serialize_request_basic_and_validation() -> None:
    raw = ht.serialize_request(http_request())
    assert raw.startswith(b"POST /api/session HTTP/1.1\r\n")
    assert b"Host: 127.0.0.1:18080\r\n" in raw
    assert b"Content-Length: 7\r\n" in raw
    assert raw.endswith(b'\r\n\r\n{"a":1}')
    with pytest.raises(ht.HttpError) as exc:
        ht.serialize_request(ht.HttpRequest("POST", "/x", (), b"x"))
    assert exc.value.category == "protocol_error"
    with pytest.raises(ht.HttpError):
        ht.serialize_request(ht.HttpRequest("POST", "/x", (("Host", "h"), ("X", "a\r\nb")), b""))
    with pytest.raises(ht.HttpError):
        ht.serialize_request(
            ht.HttpRequest("POST", "/x", (("Host", "h"), ("Content-Length", "5")), b"x")
        )
    with pytest.raises(ht.HttpError):
        ht.serialize_request(ht.HttpRequest("BOGUS", "/x", (("Host", "h"),)))


def test_parse_response_content_length_and_headers() -> None:
    raw = response_bytes(
        "200 OK",
        [
            ("Content-Type", "application/json"),
            ("X-Dup", "a"),
            ("x-dup", "b"),
            ("Content-Length", "2"),
            ("content-length", "2"),
        ],
        b"{}",
    )
    resp = ht.parse_response_bytes(raw)
    assert resp.status == 200 and resp.reason == "OK"
    assert resp.body == b"{}"
    assert resp.header_values("x-dup") == ("a", "b")
    assert resp.header("Content-Type") == "application/json"
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(
            response_bytes("200 OK", [("Content-Length", "1"), ("Content-Length", "2")], b"x")
        )
    assert exc.value.category == "protocol_error"


def test_parse_response_chunked_and_errors() -> None:
    chunked = b"4\r\nWiki\r\n5;ext=1\r\npedia\r\n0\r\nX-Trailer: t\r\n\r\n"
    raw = response_bytes("200 OK", [("Transfer-Encoding", "chunked")], chunked)
    assert ht.parse_response_bytes(raw).body == b"Wikipedia"
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(
            response_bytes("200 OK", [("Transfer-Encoding", "chunked")], b"zz\r\nx\r\n0\r\n\r\n")
        )
    assert exc.value.category == "protocol_error"
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(
            response_bytes("200 OK", [("Transfer-Encoding", "chunked")], b"4\r\nab")
        )
    assert exc.value.category == "truncated"
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(
            response_bytes(
                "200 OK", [("Transfer-Encoding", "chunked"), ("Content-Length", "3")], b"3\r\nabc\r\n0\r\n\r\n"
            )
        )
    assert exc.value.category == "protocol_error"


def test_parse_response_truncated_oversize_bad_framing() -> None:
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nab")
    assert exc.value.category == "truncated"
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(
            response_bytes("200 OK", [("Content-Length", "10")], b"0123456789"), max_bytes=4
        )
    assert exc.value.category == "oversize"
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(response_bytes("200 OK", [], b"x"))
    assert exc.value.category == "protocol_error"
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(b"HTTP/1.1 999 X\r\nContent-Length: 0\r\n\r\n")
    assert exc.value.category == "protocol_error"
    with pytest.raises(ht.HttpError) as exc:
        ht.parse_response_bytes(b"HTTP/1.1 200 OK\r\n")
    assert exc.value.category == "truncated"


def test_send_blocked_timeout_and_no_retry() -> None:
    req = http_request()
    ok = response_bytes("200 OK", [("Content-Length", "0")])
    calls: list[bytes] = []

    def transport(payload: bytes) -> bytes:
        calls.append(payload)
        return ok

    resp = ht.send(req, transport, 5, 1024)
    assert resp.status == 200 and len(calls) == 1
    with pytest.raises(ht.HttpError) as exc:
        ht.send(req, None, 5)
    assert exc.value.category == "blocked"
    with pytest.raises(ht.HttpError) as exc:
        ht.send(req, lambda _p: b"", 0)
    assert exc.value.category == "protocol_error"
    with pytest.raises(ht.HttpError) as exc:
        ht.send(req, lambda _p: (_ for _ in ()).throw(TimeoutError()), 5)
    assert exc.value.category == "timeout"

    failing_calls = 0

    def failing(_payload: bytes) -> bytes:
        nonlocal failing_calls
        failing_calls += 1
        return b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nab"

    with pytest.raises(ht.HttpError) as exc:
        ht.send(req, failing, 10)
    assert exc.value.category == "truncated"
    assert failing_calls == 1

    ticks = iter([0.0, 99.0])
    with pytest.raises(ht.HttpError) as exc:
        ht.send(req, lambda _p: ok, 1, clock=lambda: next(ticks))
    assert exc.value.category == "timeout"


def test_opencode_http_client_no_real_network() -> None:
    seen: list[bytes] = []

    def transport(payload: bytes) -> bytes:
        seen.append(payload)
        first_line = payload.split(b"\r\n", 1)[0]
        if first_line.startswith(b"POST /api/session "):
            body = b'{"id":"ses_1"}'
        elif b"/prompt " in first_line:
            body = b'{"ok":true}'
        else:
            body = b'[{"id":"m1"}]'
        return response_bytes("200 OK", [("Content-Length", str(len(body)))], body)

    client = ht.OpenCodeHttpClient("127.0.0.1", 18080, transport, auth_token="tok")
    assert client.create_session() == "ses_1"
    assert client.send_prompt("ses_1", "hello", request_id="req_1") == {"ok": True}
    assert client.fetch_messages("ses_1") == [{"id": "m1"}]
    assert len(seen) == 3
    assert all(b"Authorization: Bearer tok\r\n" in payload for payload in seen)
    assert b"Connection: close\r\n" in seen[0]
    assert b'"parts":[{"text":"hello","type":"text"}]' in seen[1]

    count = 0

    def bad_transport(_payload: bytes) -> bytes:
        nonlocal count
        count += 1
        return response_bytes("500 Oops", [("Content-Length", "0")])

    bad_client = ht.OpenCodeHttpClient("127.0.0.1", 18080, bad_transport)
    with pytest.raises(opencode_adapter.OpenCodeProtocolError):
        bad_client.create_session()
    assert count == 1
    blocked = ht.OpenCodeHttpClient("127.0.0.1", 18080, None)
    with pytest.raises(ht.HttpError) as exc:
        blocked.create_session()
    assert exc.value.category == "blocked"


# --- WebSocket transport --------------------------------------------------


def test_ws_handshake_accept_vector_and_validation() -> None:
    assert wt.websocket_accept_key(RFC_KEY) == RFC_ACCEPT
    with pytest.raises(wt.WsError):
        wt.websocket_accept_key("not-base64!!")

    request = wt.build_handshake_request("127.0.0.1", 18080, "/ws", WS_KEY)
    assert request.startswith(b"GET /ws HTTP/1.1\r\n")
    assert b"Host: 127.0.0.1:18080\r\n" in request
    assert b"Upgrade: websocket\r\n" in request
    assert b"Sec-WebSocket-Version: 13\r\n" in request
    with pytest.raises(wt.WsError):
        wt.build_handshake_request("127.0.0.1", 0, "/ws", WS_KEY)
    with pytest.raises(wt.WsError):
        wt.build_handshake_request("bad host", 18080, "/ws", WS_KEY)
    with pytest.raises(wt.WsError):
        wt.build_handshake_request("127.0.0.1", 18080, "ws", WS_KEY)

    accept = wt.websocket_accept_key(WS_KEY)
    raw = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: keep-alive, Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n"
        "\r\n"
    ).encode("ascii")
    parsed = wt.verify_handshake_response(raw + b"tail", WS_KEY)
    assert parsed.status == 101
    assert parsed.remaining == b"tail"
    assert parsed.header("sec-websocket-accept") == accept

    bad_cases = [
        raw.replace(accept.encode(), b"wrong"),
        raw.replace(b"HTTP/1.1 101", b"HTTP/1.1 200"),
        raw.replace(b"Upgrade: websocket", b"Upgrade: h2c"),
        raw.replace(b"Connection: keep-alive, Upgrade", b"Connection: close"),
        raw.replace(b"\r\n\r\n", b"\r\nSec-WebSocket-Extensions: permessage-deflate\r\n\r\n"),
        raw[:20],
    ]
    for payload in bad_cases:
        with pytest.raises(wt.WsError):
            wt.verify_handshake_response(payload, WS_KEY)


def test_ws_client_frame_masking_lengths_and_controls() -> None:
    frame = wt.encode_client_frame(wt.OP_TEXT, b"hi", mask=b"\x01\x02\x03\x04")
    assert frame[0] == 0x81
    assert frame[1] == 0x82  # masked + length 2
    assert frame[2:6] == b"\x01\x02\x03\x04"
    assert bytes(b ^ b"\x01\x02\x03\x04"[i % 4] for i, b in enumerate(frame[6:])) == b"hi"

    medium = wt.encode_client_frame(wt.OP_BINARY, b"x" * 200, mask=b"\x00\x00\x00\x00")
    assert medium[1] == 0x80 | 126
    assert int.from_bytes(medium[2:4], "big") == 200
    large = wt.encode_client_frame(wt.OP_TEXT, b"y" * 70000, mask=b"\x00\x00\x00\x00")
    assert large[1] == 0x80 | 127
    assert int.from_bytes(large[2:10], "big") == 70000
    assert wt.encode_client_frame(wt.OP_PING, b"", mask=b"\x00\x00\x00\x00")[0] == 0x89
    assert wt.encode_client_frame(wt.OP_PONG, b"", mask=b"\x00\x00\x00\x00")[0] == 0x8A
    assert wt.encode_client_frame(wt.OP_CLOSE, b"", mask=b"\x00\x00\x00\x00")[0] == 0x88

    with pytest.raises(wt.WsError):
        wt.encode_client_frame(wt.OP_PING, b"x", fin=False)
    with pytest.raises(wt.WsError):
        wt.encode_client_frame(wt.OP_PING, b"x" * 126)
    with pytest.raises(wt.WsError):
        wt.encode_client_frame(wt.OP_TEXT, b"x", rsv=1)
    with pytest.raises(wt.WsError):
        wt.encode_client_frame(0x3, b"x")
    with pytest.raises(wt.WsError):
        wt.encode_client_frame(wt.OP_TEXT, b"x", mask=b"abc")


def server_frame(
    opcode: int,
    payload: bytes = b"",
    *,
    fin: bool = True,
    mask: bool = False,
    rsv: int = 0,
    force_length: int | None = None,
) -> bytes:
    first = (0x80 if fin else 0) | (rsv << 4) | opcode
    length = len(payload) if force_length is None else force_length
    mask_bit = 0x80 if mask else 0
    if length < 126:
        header = bytes([first, mask_bit | length])
    elif length <= 0xFFFF:
        header = bytes([first, mask_bit | 126]) + length.to_bytes(2, "big")
    else:
        header = bytes([first, mask_bit | 127]) + length.to_bytes(8, "big")
    body = payload if not mask else bytes([0]) * len(payload)
    return header + (b"\x00\x00\x00\x00" if mask else b"") + body


def test_ws_parse_server_frames_and_rejections() -> None:
    assert wt.parse_server_frame(server_frame(wt.OP_TEXT, b"ok")).payload == b"ok"
    frame = wt.parse_server_frame(server_frame(wt.OP_BINARY, b"z" * 200))
    assert frame.opcode == wt.OP_BINARY and len(frame.payload) == 200
    big = wt.parse_server_frame(server_frame(wt.OP_BINARY, b"q" * 70000))
    assert len(big.payload) == 70000 and big.consumed == len(server_frame(wt.OP_BINARY, b"q" * 70000))

    with pytest.raises(wt.WsError) as exc:
        wt.parse_server_frame(server_frame(wt.OP_TEXT, b"x", mask=True))
    assert exc.value.code == "masked_server_frame"
    for bad in (
        server_frame(wt.OP_TEXT, b"x", rsv=1),
        server_frame(0x3, b""),
        bytes([0x09, 0x00]),
        server_frame(wt.OP_PING, b"x" * 126),
        server_frame(wt.OP_CLOSE, b"\x03"),
        server_frame(wt.OP_CLOSE, b"\x03\xed"),
    ):
        with pytest.raises(wt.WsError):
            wt.parse_server_frame(bad)
    with pytest.raises(wt.WsError) as exc:
        wt.parse_server_frame(server_frame(wt.OP_TEXT, b"abc")[:-1])
    assert exc.value.code == "truncated"
    with pytest.raises(wt.WsError) as exc:
        wt.parse_server_frame(server_frame(wt.OP_TEXT, b"abcd"), max_bytes=3)
    assert exc.value.code == "oversize"
    with pytest.raises(wt.WsError) as exc:
        wt.parse_server_frame(bytes([0x81, 126, 0x00, 0x05]) + b"hello")
    assert exc.value.code == "non_minimal_length"


def test_ws_message_reassembly_and_controls() -> None:
    assembler = wt.MessageAssembler(max_bytes=16)
    assert assembler.feed(wt.parse_server_frame(server_frame(wt.OP_TEXT, b"he", fin=False))) == []
    controls = assembler.feed(wt.parse_server_frame(server_frame(wt.OP_PING, b"p")))
    assert controls[0].kind == "ping" and controls[0].payload == b"p"
    pong = assembler.feed(wt.parse_server_frame(server_frame(wt.OP_PONG, b"")))
    assert pong[0].kind == "pong"
    done = assembler.feed(
        wt.parse_server_frame(server_frame(wt.OP_CONTINUATION, b"llo", fin=True))
    )
    assert len(done) == 1 and done[0].kind == "text" and done[0].text() == "hello"
    binary = wt.MessageAssembler()
    assert binary.feed(wt.parse_server_frame(server_frame(wt.OP_BINARY, b"\xff")))[0].kind == "binary"

    with pytest.raises(wt.WsError):
        wt.MessageAssembler().feed(wt.parse_server_frame(server_frame(wt.OP_CONTINUATION, b"x")))
    frag = wt.MessageAssembler()
    frag.feed(wt.parse_server_frame(server_frame(wt.OP_TEXT, b"a", fin=False)))
    with pytest.raises(wt.WsError):
        frag.feed(wt.parse_server_frame(server_frame(wt.OP_TEXT, b"b")))
    with pytest.raises(wt.WsError):
        wt.MessageAssembler().feed(wt.parse_server_frame(server_frame(wt.OP_TEXT, b"\xff")))
    limited = wt.MessageAssembler(max_bytes=3)
    limited.feed(wt.parse_server_frame(server_frame(wt.OP_TEXT, b"ab", fin=False)))
    with pytest.raises(wt.WsError) as exc:
        limited.feed(wt.parse_server_frame(server_frame(wt.OP_CONTINUATION, b"cd")))
    assert exc.value.code == "oversize"
    close = wt.MessageAssembler().feed(
        wt.parse_server_frame(server_frame(wt.OP_CLOSE, b"\x03\xe8"))
    )
    assert close[0].kind == "close"


def test_ws_jsonrpc_builders_and_exchange() -> None:
    init = wt.build_initialize_request(1, client_name="c", client_version="1")
    assert init["jsonrpc"] == "2.0" and init["method"] == "initialize"
    assert wt.build_initialized_notification() == {
        "jsonrpc": "2.0",
        "method": "initialized",
        "params": {},
    }
    assert wt.build_thread_start_request(2, {"x": 1})["params"] == {"x": 1}
    turn = wt.build_turn_start_request(3, "th_1", "hi")
    assert turn["params"]["threadId"] == "th_1"
    read = wt.build_thread_read_request(4, "th_1")
    assert read["params"] == {"threadId": "th_1", "includeTurns": True}

    calls: list[bytes] = []

    def transport(payload: bytes) -> bytes:
        calls.append(payload)
        msg = json.loads(payload)
        return json.dumps(
            {"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": True}}, separators=(",", ":")
        ).encode("utf-8")

    event = wt.exchange_via_transport(transport, init)
    assert event.kind == "response" and event.id == 1 and event.result == {"ok": True}
    assert event.raw is not None and len(calls) == 1

    notif_calls: list[bytes] = []
    note = wt.exchange_via_transport(
        lambda payload: notif_calls.append(payload) or None,
        wt.build_initialized_notification(),
    )
    assert note.kind == "notification" and len(notif_calls) == 1
    with pytest.raises(wt.WsError) as exc:
        wt.exchange_via_transport(None, init)
    assert exc.value.code == "blocked"
    with pytest.raises(wt.WsError) as exc:
        wt.exchange_via_transport(
            lambda _p: json.dumps({"jsonrpc": "2.0", "id": 99, "result": {}}).encode(),
            init,
        )
    assert exc.value.code == "id_mismatch"
    with pytest.raises(wt.WsError) as exc:
        wt.exchange_via_transport(
            lambda _p: json.dumps(
                {"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "no"}}
            ).encode(),
            init,
        )
    assert exc.value.code == "rpc_error" and exc.value.rpc_code == -32601
    with pytest.raises(wt.WsError) as exc:
        wt.exchange_via_transport(lambda _p: b"{bad", init)
    assert exc.value.code == "malformed_json"

    server_request = wt.parse_rpc_payload(
        json.dumps({"jsonrpc": "2.0", "id": 7, "method": "item/tool", "params": {}}).encode()
    )
    assert server_request.kind == "server_request" and server_request.id == 7
    notification = wt.parse_rpc_payload(
        json.dumps({"jsonrpc": "2.0", "method": "thread/event", "params": {}}).encode()
    )
    assert notification.kind == "notification"


def test_ws_rpc_session_correlation_and_no_auto_retry() -> None:
    session = wt.RpcSession()
    assert session.new_request_id() == 1
    assert session.can_retry("turn/start") is False
    assert session.can_retry("thread/read") is True
    turn = wt.build_turn_start_request(1, "th_1", "do it")
    attempts = 0

    def boom(_payload: bytes) -> bytes:
        nonlocal attempts
        attempts += 1
        raise TimeoutError()

    with pytest.raises(wt.WsError) as exc:
        session.send(boom, turn)
    assert exc.value.code == "timeout" and attempts == 1
    assert 1 not in session.pending
    with pytest.raises(wt.WsError) as exc:
        session.send(boom, turn)
    assert exc.value.code == "duplicate_request_id" and attempts == 1

    session2 = wt.RpcSession()
    pending = wt.build_thread_read_request(5, "th_1")
    session2.register(pending)
    assert session2.pending == {5: "thread/read"}
    event = session2.handle_incoming(
        json.dumps({"jsonrpc": "2.0", "id": 5, "result": {"turns": []}}).encode()
    )
    assert event.kind == "response" and session2.pending == {}
    with pytest.raises(wt.WsError) as exc:
        session2.handle_incoming(json.dumps({"jsonrpc": "2.0", "id": 5, "result": {}}).encode())
    assert exc.value.code == "unexpected_response_id"
    with pytest.raises(wt.WsError) as exc:
        session2.handle_incoming(json.dumps({"jsonrpc": "2.0", "id": 6, "result": {}}).encode())
    assert exc.value.code == "unexpected_response_id"

    session3 = wt.RpcSession()
    request = wt.build_thread_read_request(9, "th_1")
    ok = session3.send(
        lambda _p: json.dumps({"jsonrpc": "2.0", "id": 9, "result": {}}).encode(), request
    )
    assert ok.kind == "response" and ok.id == 9 and len(session3.events) == 1


# --- Harness runtime ------------------------------------------------------


def ok_config(port: int = 18080) -> dict:
    return {"port": port}


def test_launch_plan_both_kinds_and_isolation(tmp_path: Path) -> None:
    opencode_plan = hr.build_launch_plan("opencode", ok_config(), tmp_path / "role")
    assert opencode_plan.argv == (
        "opencode",
        "serve",
        "--hostname",
        "127.0.0.1",
        "--port",
        "18080",
    )
    assert opencode_plan.host == "127.0.0.1" and opencode_plan.port == 18080
    assert opencode_plan.listen_url == "http://127.0.0.1:18080"
    env = opencode_plan.env
    assert env["HOME"] == str(tmp_path / "role" / "home")
    assert env["XDG_CONFIG_HOME"].startswith(str(tmp_path / "role"))
    assert env["XDG_STATE_HOME"].endswith("state")
    assert env["TMPDIR"].endswith("tmp")
    assert "CODEX_HOME" not in env
    assert "PATH" in env and env["PATH"] == hr.DEFAULT_PATH
    for name in env:
        upper = name.upper()
        assert "PROXY" not in upper and "KEY" not in upper and "TOKEN" not in upper

    codex_plan = hr.build_launch_plan("codex", {"port": 18081}, tmp_path / "codex")
    assert codex_plan.argv == (
        "codex",
        "app-server",
        "--listen",
        "ws://127.0.0.1:18081",
    )
    assert codex_plan.listen_url == "ws://127.0.0.1:18081"
    assert codex_plan.env["CODEX_HOME"] == str(tmp_path / "codex" / "codex-home")
    assert codex_plan.plan_sha256 != opencode_plan.plan_sha256
    assert len(codex_plan.plan_sha256) == 64


def test_launch_plan_rejects_bad_host_port_config_env_sandbox(tmp_path: Path) -> None:
    base = tmp_path / "role"
    with pytest.raises(hr.HarnessLaunchError) as exc:
        hr.build_launch_plan("other", ok_config(), base)
    assert exc.value.code == "unsupported_harness"
    for bad_port in (0, 65536, -1, True, "8080", None):
        with pytest.raises(hr.HarnessLaunchError) as exc:
            hr.build_launch_plan("opencode", {"port": bad_port}, base)
        assert exc.value.code == "invalid_port"
    for key, value, code in (
        ("hostname", "0.0.0.0", "non_loopback_host"),
        ("hostname", "localhost", "non_loopback_host"),
        ("host", "::", "non_loopback_host"),
        ("args", [], "unknown_config_key"),
        ("command", "sh", "unknown_config_key"),
        ("env", {"HTTP_PROXY": "http://x"}, "forbidden_env"),
        ("env", {"OPENAI_API_KEY": "secret"}, "forbidden_env"),
        ("env", {"HOME": "/tmp/x"}, "env_not_allowed"),
        ("env", {"RANDOM": "x"}, "env_not_allowed"),
        ("env", {"LANG": "a\nb"}, "invalid_env_value"),
        ("env", [], "invalid_config"),
    ):
        cfg = {"port": 18080, key: value}
        with pytest.raises(hr.HarnessLaunchError) as exc:
            hr.build_launch_plan("opencode", cfg, base)
        assert exc.value.code == code

    good_env = hr.build_launch_plan(
        "opencode", {"port": 18080, "env": {"LANG": "C"}}, base
    )
    assert good_env.env["LANG"] == "C"
    with pytest.raises(hr.HarnessLaunchError) as exc:
        hr.build_launch_plan("opencode", {"port": 18080}, None)
    assert exc.value.code == "missing_sandbox"
    for bad_sandbox in ("relative/dir", "/", "/etc/molt", "/proc/x", "/var/tmp/x"):
        with pytest.raises(hr.HarnessLaunchError) as exc:
            hr.build_launch_plan("opencode", ok_config(), bad_sandbox)
        assert exc.value.code == "invalid_sandbox"
    with pytest.raises(hr.HarnessLaunchError) as exc:
        hr.build_launch_plan(
            "opencode", {"port": 18080, "sandbox_root": str(base)}, base
        )
    assert exc.value.code == "sandbox_conflict"


def test_start_harness_without_spawner_is_fixed_blocked(tmp_path: Path) -> None:
    handle = hr.start_harness("opencode", ok_config(), tmp_path / "role")
    assert handle.verdict == "BLOCKED"
    assert handle.reason == hr.BLOCKED_REASON_UNIMPLEMENTED
    assert handle.gaps == (hr.BLOCKED_REASON_UNIMPLEMENTED,)
    assert handle.spawned is False and handle.pid is None
    assert handle.exit_code == 3
    assert handle.plan is not None and handle.plan.kind == "opencode"
    assert hr.wait_ready(handle, lambda _h: {}).verdict == "BLOCKED"
    assert hr.stop(handle).verdict == "BLOCKED"


def test_start_harness_fake_spawner_binding_semantics(tmp_path: Path) -> None:
    seen: list[hr.HarnessLaunchPlan] = []

    def spawner(plan: hr.HarnessLaunchPlan) -> dict:
        seen.append(plan)
        return {
            "pid": 4242,
            "argv": list(plan.argv),
            "cwd": plan.cwd,
            "env": plan.env,
            "host": plan.host,
            "port": plan.port,
        }

    handle = hr.start_harness("codex", {"port": 18081}, tmp_path / "role", spawner=spawner)
    assert handle.verdict == "PASS" and handle.spawned is True and handle.pid == 4242
    assert handle.lifecycle_state == "spawned" and handle.synthetic is True
    assert len(seen) == 1 and seen[0].kind == "codex"

    bad_spawners = [
        lambda plan: {"pid": 1, "argv": ["evil", str(plan.port)]},
        lambda plan: {"pid": 1, "host": "0.0.0.0"},
        lambda plan: {"pid": 1, "env": {"HOME": "/host/home"}},
        lambda plan: {"pid": 1, "port": 9999},
    ]
    for bad in bad_spawners:
        failed = hr.start_harness("opencode", ok_config(), tmp_path / "r", spawner=bad)
        assert failed.verdict == "FAIL" and failed.spawned is False
        assert failed.failures and failed.failures[0].startswith("binding_mismatch:")
    for bad in (
        lambda _plan: {"pid": 0},
        lambda _plan: {"pid": True},
        lambda _plan: {"pid": 1, "extra": 1},
        lambda _plan: "nope",
    ):
        blocked = hr.start_harness("opencode", ok_config(), tmp_path / "r", spawner=bad)
        assert blocked.verdict == "BLOCKED" and blocked.reason == "binding_invalid"
    crashed = hr.start_harness(
        "opencode", ok_config(), tmp_path / "r", spawner=lambda _p: (_ for _ in ()).throw(RuntimeError("x"))
    )
    assert crashed.verdict == "BLOCKED" and crashed.reason == "spawner_error:RuntimeError"
    invalid = hr.start_harness("opencode", {"port": 0}, tmp_path / "r", spawner=spawner)
    assert invalid.verdict == "BLOCKED" and invalid.reason == "invalid_port"
    assert len(seen) == 1


def make_spawned(tmp_path: Path) -> hr.HarnessHandle:
    return hr.start_harness(
        "opencode", ok_config(), tmp_path / "role", spawner=lambda _p: {"pid": 4242}
    )


def ready_facts(**overrides) -> dict:
    facts = {
        "pid": 4242,
        "host": "127.0.0.1",
        "port": 18080,
        "connected": True,
        "independent_connection": True,
        "connection_id": "conn-1",
        "kind": "opencode",
        "process_alive": True,
    }
    facts.update(overrides)
    return facts


def test_wait_ready_requires_probe_facts(tmp_path: Path) -> None:
    handle = make_spawned(tmp_path)
    missing = hr.wait_ready(handle)
    assert missing.verdict == "BLOCKED" and missing.reason == "probe_missing"
    for probe in (
        lambda _h: {},
        lambda _h: {"pid": 4242},
        lambda _h: "bad",
        lambda _h: (_ for _ in ()).throw(RuntimeError("x")),
    ):
        receipt = hr.wait_ready(handle, probe)
        assert receipt.verdict == "BLOCKED" and receipt.exit_code == 3
    for bad in (
        ready_facts(host="0.0.0.0"),
        ready_facts(port=18081),
        ready_facts(pid=1),
        ready_facts(connected=False),
        ready_facts(independent_connection=False),
        ready_facts(connection_id=""),
        ready_facts(kind="codex"),
        ready_facts(process_alive=False),
        ready_facts(connection_id="has space"),
    ):
        receipt = hr.wait_ready(make_spawned(tmp_path), lambda _h, f=bad: f)
        assert receipt.verdict == "BLOCKED"

    probe_calls = 0

    def good_probe(_handle: hr.HarnessHandle) -> dict:
        nonlocal probe_calls
        probe_calls += 1
        return ready_facts()

    ready = hr.wait_ready(handle, good_probe)
    assert ready.verdict == "PASS" and ready.exit_code == 0
    assert ready.connection_id == "conn-1" and ready.synthetic is True
    assert len(ready.probe_digest or "") == 64
    assert handle.lifecycle_state == "ready"
    again = hr.wait_ready(handle, good_probe)
    assert again is ready and probe_calls == 1


def cleanup_facts(**overrides) -> dict:
    facts = {"pid_alive": False, "port_listening": False, "remaining_pids": []}
    facts.update(overrides)
    return facts


def test_stop_idempotent_blocked_and_residual_fail(tmp_path: Path) -> None:
    handle = make_spawned(tmp_path)
    assert hr.stop(handle).verdict == "BLOCKED"
    assert hr.stop(handle, lambda _h: {}).verdict == "BLOCKED"
    for bad in (
        {"pid_alive": False, "port_listening": False},
        cleanup_facts(pid_alive="no"),
        cleanup_facts(port_listening=0),
        cleanup_facts(remaining_pids="123"),
        cleanup_facts(remaining_pids=[0]),
        "bad",
    ):
        assert hr.stop(handle, lambda _h, f=bad: f).verdict == "BLOCKED"
    for residual in (
        cleanup_facts(pid_alive=True),
        cleanup_facts(port_listening=True),
        cleanup_facts(remaining_pids=[4242]),
    ):
        failed = hr.stop(make_spawned(tmp_path), lambda _h, f=residual: f)
        assert failed.verdict == "FAIL" and failed.exit_code == 1 and failed.failures

    calls = 0

    def cleanup(_handle: hr.HarnessHandle) -> dict:
        nonlocal calls
        calls += 1
        return cleanup_facts()

    first = hr.stop(handle, cleanup)
    assert first.verdict == "PASS" and first.exit_code == 0
    assert handle.lifecycle_state == "stopped" and handle.stop_receipt is first
    second = hr.stop(handle, cleanup)
    assert second is first and calls == 1
    assert hr.wait_ready(handle, lambda _h: ready_facts()).verdict == "BLOCKED"

    blocked_retry = make_spawned(tmp_path)
    assert hr.stop(blocked_retry).verdict == "BLOCKED"
    assert hr.stop(blocked_retry, lambda _h: cleanup_facts()).verdict == "PASS"

    failed_handle = make_spawned(tmp_path)
    failed = hr.stop(failed_handle, lambda _h: cleanup_facts(pid_alive=True))
    assert failed.verdict == "FAIL"
    assert hr.stop(failed_handle, lambda _h: cleanup_facts()).verdict == "FAIL"


# --- Static constraints ---------------------------------------------------


def imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_s5_modules_do_not_import_network_or_process_libraries() -> None:
    modules = [
        ROOT / "tools/c1_equivalent/http_transport.py",
        ROOT / "tools/c1_equivalent/ws_transport.py",
        ROOT / "tools/c1_equivalent/harness_runtime.py",
    ]
    for path in modules:
        roots = imported_roots(path)
        assert roots.isdisjoint(NETWORK_ROOTS), f"{path.name} imports {roots & NETWORK_ROOTS}"
    ws_roots = imported_roots(ROOT / "tools/c1_equivalent/ws_transport.py")
    assert ws_roots <= {
        "__future__",
        "base64",
        "hashlib",
        "json",
        "os",
        "struct",
        "collections",
        "dataclasses",
        "typing",
        "adapters",
    }, ws_roots
    test_roots = imported_roots(Path(__file__))
    assert test_roots.isdisjoint(NETWORK_ROOTS)


def test_s5_offline_entrypoints_are_injectable_only(tmp_path: Path) -> None:
    with pytest.raises(ht.HttpError) as exc:
        ht.send(http_request(), None, 1)
    assert exc.value.category == "blocked"
    with pytest.raises(wt.WsError) as exc:
        wt.exchange_via_transport(None, wt.build_initialize_request(1))
    assert exc.value.code == "blocked"
    handle = hr.start_harness("opencode", {"port": 18080}, tmp_path / "role")
    assert handle.verdict == "BLOCKED"
    assert handle.reason == hr.BLOCKED_REASON_UNIMPLEMENTED
    assert hr.start_harness("opencode", {"port": 18080}, None).reason == "missing_sandbox"
