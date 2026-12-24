"""Offline S4 tests for the stdio MCP server and independent tool receiver.

No network, no subprocess, no molt import, no real harness/model, no root.
Streams are BytesIO buffers and pinned trees live under pytest tmp_path.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import io
import json
import os
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import collect, mcp_server, tool_receiver  # noqa: E402

INIT_PARAMS = {
    "protocolVersion": "2024-11-05",
    "capabilities": {},
    "clientInfo": {"name": "test-client", "version": "0"},
}


def encode(message: dict) -> bytes:
    return (
        json.dumps(message, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
    ).encode("ascii")


def request(message_id: int, method: str, params: dict | None = None) -> dict:
    message: dict = {"jsonrpc": "2.0", "id": message_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def handshake(extra: list[dict] | None = None, start_id: int = 1) -> list[dict]:
    messages = [
        request(start_id, "initialize", dict(INIT_PARAMS)),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]
    messages.extend(extra or [])
    return messages


def run_serve(
    pin: Path,
    messages: list[dict] | None = None,
    *,
    raw_input: bytes | None = None,
    config: mcp_server.McpConfig | None = None,
    channel=None,
) -> tuple[int, list[dict]]:
    if raw_input is None:
        raw_input = b"".join(encode(message) for message in (messages or []))
    stdin = io.BytesIO(raw_input)
    stdout = io.BytesIO()
    code = mcp_server.serve(stdin, stdout, pin, channel, config=config)
    lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
    return code, [json.loads(line) for line in lines]


def snapshot(root: Path) -> dict[str, tuple]:
    state: dict[str, tuple] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            state[rel] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            state[rel] = ("dir",)
        elif stat.S_ISREG(info.st_mode):
            state[rel] = (
                "file",
                hashlib.sha256(path.read_bytes()).hexdigest(),
                info.st_size,
            )
        else:
            state[rel] = ("special", stat.S_IFMT(info.st_mode))
    return state


def write_pin(root: Path) -> Path:
    root.mkdir()
    (root / "a.txt").write_text("hello", encoding="utf-8")
    (root / "c.txt").write_text("x", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    (sub / "b.txt").write_text("world!", encoding="utf-8")
    return root


def tool_payload(response: dict) -> dict:
    result = response["result"]
    assert result["structuredContent"] == json.loads(result["content"][0]["text"])
    return result


def submit_args(**overrides) -> dict:
    args = {
        "request_id": "req-1",
        "branch": "main",
        "expect_generation": 0,
        "expect_head": "a" * 40,
        "files": [{"path": "new.txt", "content": "data"}],
        "deletes": ["a.txt"],
    }
    args.update(overrides)
    return args


# ---------------------------------------------------------------- mcp server


def test_mcp_handshake_tools_list_and_list_files(tmp_path: Path):
    pin = write_pin(tmp_path / "pin")
    before = snapshot(pin)
    messages = handshake(
        [
            request(2, "tools/list", {}),
            request(
                3,
                "tools/call",
                {"name": "list_files", "arguments": {}},
            ),
        ]
    )
    code, responses = run_serve(pin, messages)
    assert code == mcp_server.EXIT_OK
    assert [item["id"] for item in responses] == [1, 2, 3]
    init = responses[0]["result"]
    assert init["protocolVersion"] == mcp_server.PROTOCOL_VERSION
    assert init["capabilities"] == {"tools": {}}
    assert init["serverInfo"] == mcp_server.SERVER_INFO
    tool_defs = responses[1]["result"]["tools"]
    tools = [tool["name"] for tool in tool_defs]
    assert tools == ["list_files", "read_file", "submit_request"]
    annotations = {tool["name"]: tool.get("annotations") for tool in tool_defs}
    assert annotations == {
        "list_files": {"readOnlyHint": True},
        "read_file": {"readOnlyHint": True},
        "submit_request": None,
    }
    listed = tool_payload(responses[2])
    assert listed["isError"] is False
    assert listed["structuredContent"]["files"] == ["a.txt", "c.txt", "sub/b.txt"]
    assert listed["structuredContent"]["count"] == 3
    listed_sub = run_serve(
        pin,
        handshake(
            [
                request(
                    2,
                    "tools/call",
                    {"name": "list_files", "arguments": {"path": "sub"}},
                )
            ]
        ),
    )[1][1]
    assert tool_payload(listed_sub)["structuredContent"]["files"] == ["sub/b.txt"]
    assert snapshot(pin) == before


def test_mcp_handshake_order_and_error_codes(tmp_path: Path):
    pin = write_pin(tmp_path / "pin")
    code, responses = run_serve(
        pin, [request(1, "tools/list", {})]
    )
    assert code == mcp_server.EXIT_OK
    assert responses[0]["error"]["code"] == mcp_server.NOT_INITIALIZED

    code, responses = run_serve(
        pin,
        [
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ],
    )
    assert code == mcp_server.EXIT_PROTOCOL_ERROR
    assert responses == []

    code, responses = run_serve(
        pin,
        [
            request(1, "initialize", {"protocolVersion": "2024-11-05"}),
        ],
    )
    assert code == mcp_server.EXIT_OK
    assert responses[0]["error"]["code"] == mcp_server.INVALID_PARAMS

    code, responses = run_serve(
        pin,
        handshake(
            [
                request(2, "unknown/method", {}),
                request(3, "initialize", dict(INIT_PARAMS)),
                request(4, "tools/list", {"cursor": "x"}),
                request(5, "tools/call", {"name": "nope", "arguments": {}}),
                request(6, "tools/call", {"name": "list_files"}),
                request(7, "notifications/initialized", {}),
            ]
        ),
    )
    assert code == mcp_server.EXIT_OK
    by_id = {item["id"]: item for item in responses if item.get("id") is not None}
    assert by_id[2]["error"]["code"] == mcp_server.METHOD_NOT_FOUND
    assert by_id[3]["error"]["code"] == mcp_server.INVALID_REQUEST
    assert by_id[4]["error"]["code"] == mcp_server.INVALID_PARAMS
    assert by_id[5]["error"]["code"] == mcp_server.INVALID_PARAMS
    assert by_id[5]["error"]["data"]["code"] == "unknown_tool"
    assert by_id[6]["error"]["code"] == mcp_server.INVALID_PARAMS
    assert by_id[7]["error"]["code"] == mcp_server.INVALID_REQUEST


@pytest.mark.parametrize(
    ("raw", "rpc_code", "frame_code"),
    [
        (b"{not json}\n", -32700, "invalid_json"),
        (
            b'{"jsonrpc":"2.0","jsonrpc":"2.0","id":1,"method":"initialize",'
            b'"params":{}}\n',
            -32700,
            "invalid_json",
        ),
        (
            b'{"jsonrpc":"2.0","id":1,"method":"x","params":{"n":NaN}}\n',
            -32700,
            "invalid_json",
        ),
        (b"\xff\n", -32700, "invalid_utf8"),
        (b"\n", -32700, "empty_frame"),
        (b"[]\n", -32600, "invalid_request"),
        (b'{"jsonrpc":"1.0","id":1,"method":"x"}\n', -32600, "invalid_request"),
        (b'{"jsonrpc":"2.0","id":true,"method":"x"}\n', -32600, "invalid_request"),
        (b'{"jsonrpc":"2.0","id":1,"method":"x"}\n\n', None, None),
        (b'{"jsonrpc":"2.0","id":1,"method":"x"}', -32700, "incomplete_frame"),
    ],
)
def test_mcp_parse_and_frame_errors_fail_closed(
    tmp_path: Path, raw: bytes, rpc_code: int | None, frame_code: str | None
):
    pin = write_pin(tmp_path / "pin")
    before = snapshot(pin)
    code, responses = run_serve(pin, raw_input=raw)
    if frame_code is None:
        # Valid first frame, then empty line terminates fail-closed.
        assert code == mcp_server.EXIT_PROTOCOL_ERROR
        assert responses[-1]["error"]["data"]["code"] == "empty_frame"
        return
    assert code == mcp_server.EXIT_PROTOCOL_ERROR
    assert len(responses) == 1
    assert responses[0]["jsonrpc"] == "2.0"
    assert responses[0]["id"] is None
    assert responses[0]["error"]["code"] == rpc_code
    assert responses[0]["error"]["data"]["code"] == frame_code
    assert snapshot(pin) == before


def test_mcp_oversized_frame_fail_closed(tmp_path: Path):
    pin = write_pin(tmp_path / "pin")
    config = mcp_server.McpConfig(max_frame_bytes=4096)
    raw = b'{"jsonrpc":"2.0","id":1,"method":"' + b"x" * 5000 + b'"}\n'
    code, responses = run_serve(pin, raw_input=raw, config=config)
    assert code == mcp_server.EXIT_PROTOCOL_ERROR
    assert responses[0]["error"]["data"]["code"] == "frame_too_large"
    valid = b"".join(
        encode(message) for message in handshake([request(2, "tools/list", {})])
    )
    assert len(valid) < 4096
    assert len(valid.split(b"\n")[0]) < 4096


def test_mcp_read_file_success_and_limits(tmp_path: Path):
    pin = write_pin(tmp_path / "pin")
    before = snapshot(pin)
    messages = handshake(
        [
            request(
                2,
                "tools/call",
                {"name": "read_file", "arguments": {"path": "a.txt"}},
            ),
            request(
                3,
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {"path": "sub/b.txt", "max_bytes": 6},
                },
            ),
            request(
                4,
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {"path": "a.txt", "max_bytes": 4},
                },
            ),
            request(
                5,
                "tools/call",
                {
                    "name": "read_file",
                    "arguments": {"path": "sub"},
                },
            ),
        ]
    )
    code, responses = run_serve(pin, messages)
    assert code == mcp_server.EXIT_OK
    first = tool_payload(responses[1])["structuredContent"]
    assert first["content"] == "hello"
    assert first["size"] == 5
    assert first["sha256"] == hashlib.sha256(b"hello").hexdigest()
    second = tool_payload(responses[2])["structuredContent"]
    assert second["content"] == "world!"
    assert second["size"] == 6
    assert responses[3]["error"]["code"] == mcp_server.INVALID_PARAMS
    assert responses[3]["error"]["data"]["code"] == "read_limit_exceeded"
    assert responses[4]["error"]["code"] == mcp_server.INVALID_PARAMS
    assert responses[4]["error"]["data"]["code"] == "path_rejected"

    # Configured per-file cap.
    code, responses = run_serve(
        pin,
        handshake(
            [
                request(
                    2,
                    "tools/call",
                    {"name": "read_file", "arguments": {"path": "sub/b.txt"}},
                )
            ]
        ),
        config=mcp_server.McpConfig(max_read_bytes=5),
    )
    assert code == mcp_server.EXIT_OK
    assert responses[1]["error"]["data"]["code"] == "read_limit_exceeded"

    # Configured total session cap across two successful reads.
    code, responses = run_serve(
        pin,
        handshake(
            [
                request(
                    2,
                    "tools/call",
                    {"name": "read_file", "arguments": {"path": "a.txt"}},
                ),
                request(
                    3,
                    "tools/call",
                    {"name": "read_file", "arguments": {"path": "c.txt"}},
                ),
                request(
                    4,
                    "tools/call",
                    {"name": "read_file", "arguments": {"path": "sub/b.txt"}},
                ),
            ]
        ),
        config=mcp_server.McpConfig(max_total_read_bytes=8),
    )
    assert code == mcp_server.EXIT_OK
    assert tool_payload(responses[1])["structuredContent"]["content"] == "hello"
    assert tool_payload(responses[2])["structuredContent"]["content"] == "x"
    assert responses[3]["error"]["data"]["code"] == "total_read_limit_exceeded"
    assert snapshot(pin) == before


def test_mcp_path_symlink_special_and_count_rejections(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    pin = write_pin(tmp_path / "pin")
    (pin / "link.txt").symlink_to(outside / "secret.txt")
    (pin / "linkdir").symlink_to(outside)
    os.mkfifo(pin / "pipe")
    before = snapshot(pin)

    calls = [
        ("/etc/passwd", "read_file"),
        ("../outside/secret.txt", "read_file"),
        ("sub/../../outside/secret.txt", "read_file"),
        ("a\\b", "read_file"),
        ("link.txt", "read_file"),
        ("linkdir/secret.txt", "read_file"),
        ("pipe", "read_file"),
        ("sub", "read_file"),
        ("/etc", "list_files"),
        ("..", "list_files"),
        ("linkdir", "list_files"),
        ("a.txt", "list_files"),
        ("pipe", "list_files"),
        ("link.txt", "list_files"),
    ]
    messages = handshake(
        [
            request(
                index + 2,
                "tools/call",
                {"name": tool, "arguments": {"path": path}},
            )
            for index, (path, tool) in enumerate(calls)
        ]
    )
    code, responses = run_serve(pin, messages)
    assert code == mcp_server.EXIT_OK
    for index, response in enumerate(responses[1:]):
        assert "error" in response, calls[index]
        assert response["error"]["code"] == mcp_server.INVALID_PARAMS
        assert response["error"]["data"]["code"] == "path_rejected", calls[index]

    count_pin = tmp_path / "count-pin"
    count_pin.mkdir()
    for name in ("one.txt", "two.txt", "three.txt"):
        (count_pin / name).write_text(name, encoding="utf-8")
    code, responses = run_serve(
        count_pin,
        handshake([request(2, "tools/call", {"name": "list_files", "arguments": {}})]),
        config=mcp_server.McpConfig(max_list_files=2),
    )
    assert code == mcp_server.EXIT_OK
    assert responses[1]["error"]["data"]["code"] == "file_count_limit_exceeded"

    # Symlink pin root itself is rejected fail-closed.
    root_link = tmp_path / "root-link"
    root_link.symlink_to(pin)
    code, responses = run_serve(root_link, handshake([request(2, "tools/list", {})]))
    assert code == mcp_server.EXIT_PROTOCOL_ERROR
    assert responses == []
    assert snapshot(pin) == before


def test_mcp_submit_request_default_reject_and_injected_channel(tmp_path: Path):
    pin = write_pin(tmp_path / "pin")
    before = snapshot(pin)
    received: list[dict] = []

    def channel(proposal: dict) -> dict:
        received.append(proposal)
        return {"receipt_id": "rcpt-1"}

    code, responses = run_serve(
        pin,
        handshake(
            [
                request(
                    2,
                    "tools/call",
                    {"name": "submit_request", "arguments": submit_args()},
                )
            ]
        ),
        channel=channel,
    )
    assert code == mcp_server.EXIT_OK
    rejected = tool_payload(responses[1])
    assert rejected["isError"] is True
    assert rejected["structuredContent"]["status"] == "rejected"
    assert rejected["structuredContent"]["code"] == "submit_disabled"
    assert rejected["structuredContent"]["authorization_issued"] is False
    assert received == []
    assert snapshot(pin) == before

    config = mcp_server.McpConfig(allow_submit=True)
    code, responses = run_serve(
        pin,
        handshake(
            [
                request(
                    2,
                    "tools/call",
                    {"name": "submit_request", "arguments": submit_args()},
                )
            ]
        ),
        config=config,
        channel=channel,
    )
    assert code == mcp_server.EXIT_OK
    pending = tool_payload(responses[1])
    assert pending["isError"] is False
    content = pending["structuredContent"]
    assert content["status"] == "pending"
    assert content["request_id"] == "req-1"
    assert content["receipt_id"] == "rcpt-1"
    assert content["authorization_issued"] is False
    assert content["cli_invoked"] is False
    assert content["cli_activated"] is False
    assert content["state_written"] is False
    assert len(received) == 1
    proposal = received[0]
    assert proposal["kind"] == "submit_request_proposal"
    assert proposal["mode"] == "proposal_only"
    assert proposal["case_id"] == config.case_id
    assert proposal["channel"] == config.channel
    assert proposal["session"] == config.session
    assert proposal["files"] == submit_args()["files"]
    assert proposal["deletes"] == submit_args()["deletes"]
    canonical = json.dumps(
        proposal, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    assert content["proposal_sha256"] == hashlib.sha256(canonical).hexdigest()
    assert snapshot(pin) == before


@pytest.mark.parametrize(
    ("reply", "expected_code"),
    [
        ({"receipt_id": "../bad"}, "invalid_submit_receipt"),
        ({"receipt_id": "ok", "extra": 1}, "invalid_submit_receipt"),
        (None, "invalid_submit_receipt"),
    ],
)
def test_mcp_submit_channel_bad_receipts_are_tool_errors(
    tmp_path: Path, reply, expected_code: str
):
    pin = write_pin(tmp_path / "pin")

    def channel(_proposal: dict):
        return reply

    code, responses = run_serve(
        pin,
        handshake(
            [
                request(
                    2,
                    "tools/call",
                    {"name": "submit_request", "arguments": submit_args()},
                )
            ]
        ),
        config=mcp_server.McpConfig(allow_submit=True),
        channel=channel,
    )
    assert code == mcp_server.EXIT_OK
    payload = tool_payload(responses[1])
    assert payload["isError"] is True
    assert payload["structuredContent"]["code"] == expected_code


def test_mcp_submit_channel_failure_and_bridge_validation(tmp_path: Path):
    pin = write_pin(tmp_path / "pin")

    def broken(_proposal: dict):
        raise RuntimeError("channel down")

    code, responses = run_serve(
        pin,
        handshake(
            [
                request(
                    2,
                    "tools/call",
                    {"name": "submit_request", "arguments": submit_args()},
                )
            ]
        ),
        config=mcp_server.McpConfig(allow_submit=True),
        channel=broken,
    )
    assert code == mcp_server.EXIT_OK
    payload = tool_payload(responses[1])
    assert payload["isError"] is True
    assert payload["structuredContent"]["code"] == "submit_channel_failed"

    bad_requests = [
        submit_args(request_id="../bad"),
        submit_args(files=[{"path": "../escape", "content": "x"}]),
        submit_args(expect_head="not-hex"),
        submit_args(expect_generation=-1),
        submit_args(extra="nope"),
    ]
    messages = handshake(
        [
            request(
                index + 2,
                "tools/call",
                {"name": "submit_request", "arguments": args},
            )
            for index, args in enumerate(bad_requests)
        ]
    )
    code, responses = run_serve(
        pin, messages, config=mcp_server.McpConfig(allow_submit=True), channel=lambda _p: {"receipt_id": "r"}
    )
    assert code == mcp_server.EXIT_OK
    for response in responses[1:]:
        assert response["error"]["code"] == mcp_server.INVALID_PARAMS
        assert response["error"]["data"]["code"] in (
            "invalid_args",
            "invalid_request_id",
            "path_rejected",
        )


# ---------------------------------------------------------------- receiver


def make_binding() -> tool_receiver.ToolBinding:
    return tool_receiver.ToolBinding("case-1", "channel-a", "session-1")


def test_receiver_positive_correlation_receipts_and_summary(tmp_path: Path):
    binding = make_binding()
    receiver = tool_receiver.ToolReceiver(binding)
    call_raw = b'{"jsonrpc":"2.0","id":1,"method":"tools/call"}\n'
    reply_raw = b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n'
    call = receiver.record_call(
        "call-1",
        call_raw,
        binding=binding,
        seq=1,
        expected_receipt_id="rcpt-1",
    )
    assert call.seq == 1
    assert call.direction == "tool_call"
    assert call.raw_len == len(call_raw)
    assert call.raw_sha256 == hashlib.sha256(call_raw).hexdigest()
    assert call.case_id == binding.case_id
    assert call.channel == binding.channel
    assert call.session == binding.session
    assert call.expected_receipt_id == "rcpt-1"
    assert receiver.verify_receipt(call) is True

    delivery = receiver.record_reply(
        "call-1",
        reply_raw,
        receipt_id="rcpt-1",
        binding=binding,
        seq=2,
    )
    assert delivery.seq == 2
    assert delivery.direction == "tool_reply"
    assert delivery.receipt_id == "rcpt-1"
    assert delivery.raw_len == len(reply_raw)
    assert delivery.raw_sha256 == hashlib.sha256(reply_raw).hexdigest()
    assert receiver.verify_receipt(delivery) is True
    assert receiver.verify_correlation("call-1", "rcpt-1") is delivery

    auto_call = receiver.record_call("call-2", call_raw, binding=binding)
    assert auto_call.seq == 3
    auto_reply = receiver.record_reply(
        "call-2", reply_raw, receipt_id="rcpt-2", binding=binding
    )
    assert auto_reply.seq == 4

    summary = receiver.evidence_summary()
    assert summary["schema"] == "C1-IA/1/tool-receiver-summary/v1"
    assert summary["binding"] == {
        "case_id": "case-1",
        "channel": "channel-a",
        "session": "session-1",
    }
    assert summary["call_count"] == 2
    assert summary["reply_count"] == 2
    assert summary["event_count"] == 4
    assert summary["last_seq"] == 4
    assert [item["seq"] for item in summary["calls"]] == [1, 3]
    assert [item["seq"] for item in summary["replies"]] == [2, 4]
    assert summary["calls"][0]["raw_sha256"] == hashlib.sha256(call_raw).hexdigest()
    assert summary == receiver.evidence_summary()
    summary_bytes = json.dumps(
        summary, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    writer = collect.EvidenceWriter(
        tmp_path / "evidence",
        package_id="pkg-receiver",
        candidate_id="cand-receiver",
        candidate_commit="c" * 40,
        binaries=[
            {
                "harness": "opencode",
                "path": "/usr/bin/opencode",
                "version": "0.0.0-synthetic",
                "sha256": "a" * 64,
            }
        ],
        cases=[
            {"case_id": "case-1", "harness": "opencode", "input_sha256": "1" * 64}
        ],
    )
    ref = writer.write_raw("raw/receiver-summary.json", summary_bytes)
    assert ref["sha256"] == hashlib.sha256(summary_bytes).hexdigest()
    assert receiver.evidence_summary() == summary

    other = tool_receiver.ToolReceiver(binding)
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        other.verify_receipt(call)
    assert exc.value.code == "forged_receipt"


def test_receiver_fail_closed_binding_sequence_and_correlation():
    binding = make_binding()
    receiver = tool_receiver.ToolReceiver(binding)
    raw = b"frame"

    with pytest.raises(tool_receiver.ReceiverBlocked) as exc:
        receiver.record_call("c0", raw, binding=None)
    assert exc.value.verdict == "BLOCKED" and exc.value.code == "missing_binding"
    with pytest.raises(tool_receiver.ReceiverBlocked):
        tool_receiver.ToolReceiver(None)
    with pytest.raises(tool_receiver.ReceiverBlocked) as exc:
        tool_receiver.ToolReceiver(tool_receiver.ToolBinding("", "channel", "session"))
    assert exc.value.code == "missing_binding"
    with pytest.raises(tool_receiver.ReceiverBlocked) as exc:
        receiver.record_call("bad id", raw, binding=binding)
    assert exc.value.code == "invalid_call_id"
    with pytest.raises(tool_receiver.ReceiverBlocked) as exc:
        receiver.record_call("c0", "not-bytes", binding=binding)
    assert exc.value.code == "invalid_raw"
    with pytest.raises(tool_receiver.ReceiverBlocked) as exc:
        receiver.record_call("c0", raw, binding=binding, seq=0)
    assert exc.value.code == "invalid_seq"

    first = receiver.record_call("c1", raw, binding=binding, seq=1)
    assert receiver.verify_receipt(first) is True
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.record_call("c2", raw, binding=binding, seq=1)
    assert exc.value.verdict == "FAIL" and exc.value.code == "duplicate_seq"
    assert receiver.evidence_summary()["call_count"] == 1
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.record_call("c1", raw, binding=binding, seq=2)
    assert exc.value.code == "duplicate_call"
    receiver.record_call("c2", raw, binding=binding, seq=3)
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.record_call("c3", raw, binding=binding, seq=2)
    assert exc.value.code == "seq_not_monotonic"

    for wrong_binding, code in (
        (tool_receiver.ToolBinding("case-2", "channel-a", "session-1"), "cross_case"),
        (tool_receiver.ToolBinding("case-1", "channel-b", "session-1"), "cross_channel"),
        (tool_receiver.ToolBinding("case-1", "channel-a", "session-2"), "cross_session"),
    ):
        with pytest.raises(tool_receiver.ReceiverFailed) as exc:
            receiver.record_call("cross", raw, binding=wrong_binding, seq=10)
        assert exc.value.code == code and exc.value.verdict == "FAIL"
    assert receiver.evidence_summary()["call_count"] == 2
    assert receiver.evidence_summary()["last_seq"] == 3

    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.record_reply("missing", raw, receipt_id="rcpt", binding=binding, seq=4)
    assert exc.value.code == "unknown_call"
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.verify_correlation("missing", "rcpt")
    assert exc.value.code == "unknown_call"
    with pytest.raises(tool_receiver.ReceiverBlocked) as exc:
        receiver.verify_correlation("c1", "rcpt-x")
    assert exc.value.verdict == "BLOCKED" and exc.value.code == "missing_reply"
    with pytest.raises(tool_receiver.ReceiverBlocked) as exc:
        receiver.record_reply("c1", raw, receipt_id="rcpt", binding=None, seq=4)
    assert exc.value.code == "missing_binding"

    receiver.record_call(
        "c4", raw, binding=binding, seq=5, expected_receipt_id="rcpt-ok"
    )
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.record_reply(
            "c4", raw, receipt_id="rcpt-wrong", binding=binding, seq=6
        )
    assert exc.value.code == "receipt_mismatch"
    assert receiver.evidence_summary()["reply_count"] == 0
    assert receiver.evidence_summary()["last_seq"] == 5
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.verify_correlation("c4", "rcpt-wrong")
    assert exc.value.code == "receipt_mismatch"
    good = receiver.record_reply(
        "c4", raw, receipt_id="rcpt-ok", binding=binding, seq=6
    )
    assert receiver.verify_correlation("c4", "rcpt-ok") is good
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.record_reply(
            "c4", raw, receipt_id="rcpt-ok", binding=binding, seq=7
        )
    assert exc.value.code == "duplicate_reply"
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.verify_correlation("c4", "rcpt-other")
    assert exc.value.code == "receipt_mismatch"


def test_receiver_frame_limit_forgery_and_call_limit():
    binding = make_binding()
    receiver = tool_receiver.ToolReceiver(binding, max_frame_bytes=8)
    assert receiver.record_call("ok", b"12345678", binding=binding).raw_len == 8
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.record_call("big", b"123456789", binding=binding)
    assert exc.value.code == "frame_too_large"
    assert receiver.evidence_summary()["call_count"] == 1
    assert receiver.evidence_summary()["last_seq"] == 1

    receipt = receiver.record_reply(
        "ok", b"reply", receipt_id="rcpt-1", binding=binding
    )
    forged_sha = dataclasses.replace(receipt, raw_sha256="0" * 64)
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.verify_receipt(forged_sha)
    assert exc.value.code == "forged_receipt"
    forged_seal = dataclasses.replace(receipt, seal="0" * 64)
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.verify_receipt(forged_seal)
    assert exc.value.code == "forged_receipt"
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        receiver.verify_receipt({"call_id": "ok"})
    assert exc.value.code == "forged_receipt"

    limited = tool_receiver.ToolReceiver(binding, max_calls=1)
    limited.record_call("only", b"x", binding=binding)
    with pytest.raises(tool_receiver.ReceiverFailed) as exc:
        limited.record_call("extra", b"x", binding=binding)
    assert exc.value.code == "call_limit_exceeded"


def test_s4_modules_have_no_network_subprocess_or_molt_imports():
    forbidden_roots = {
        "molt",
        "socket",
        "socketserver",
        "ssl",
        "http",
        "urllib",
        "ftplib",
        "smtplib",
        "telnetlib",
        "xmlrpc",
        "websocket",
        "websockets",
        "requests",
        "httpx",
        "aiohttp",
        "asyncio",
        "subprocess",
        "multiprocessing",
    }
    for relative in (
        "tools/c1_equivalent/mcp_server.py",
        "tools/c1_equivalent/tool_receiver.py",
    ):
        source = (ROOT / relative).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in forbidden_roots, (relative, alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                root = module.split(".")[0]
                assert root not in forbidden_roots, (relative, module)
                if module == "multiprocessing.connection":
                    raise AssertionError((relative, module))
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name):
                    assert func.id not in {"eval", "exec", "__import__"}, relative
                if isinstance(func, ast.Attribute):
                    assert func.attr not in {"system", "popen"}, relative
    mcp_source = (ROOT / "tools/c1_equivalent/mcp_server.py").read_text(
        encoding="utf-8"
    )
    assert "adapters.c1_equivalent import bridge" in mcp_source
