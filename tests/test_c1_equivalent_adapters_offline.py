"""Offline tests for the C1-IA/1 P3 adapter protocol and claims skeleton.

No harness, no model, no network, no root. All transports are fakes and all
state lives under pytest tmp_path. This is preparation-only, not evidence.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.c1_equivalent import bridge, claims, codex, opencode  # noqa: E402
from tools.c1_equivalent import gate, plan, run  # noqa: E402

# ---------------------------------------------------------------- claims


def test_claims_exclusive_duplicate_and_mismatch(tmp_path: Path):
    store = claims.ClaimStore(tmp_path / "state")
    assert store.dispatch_allowed("intent-1")
    claim = store.acquire("intent-1", "caller-a", "record-1")
    assert claim.state == "intent"
    assert not store.dispatch_allowed("intent-1")
    assert store.retry_blocked_reason("intent-1") == "occupied:intent"
    with pytest.raises(claims.ClaimExists):
        store.acquire("intent-1", "caller-a", "record-1")
    with pytest.raises(claims.ClaimMismatch):
        store.acquire("intent-1", "caller-b", "record-1")
    with pytest.raises(claims.ClaimMismatch):
        store.acquire("intent-1", "caller-a", "record-2")
    with pytest.raises(claims.ClaimMismatch):
        store.record_sent("intent-1", "caller-b", "record-1")
    with pytest.raises(claims.ClaimMismatch):
        store.record_sent("intent-1", "caller-a", "record-2")
    with pytest.raises(claims.ClaimInvalid):
        store.mark_unknown("intent-1", "caller-a", "record-1")
    with pytest.raises(claims.ClaimInvalid):
        store.resolve("intent-1", "caller-a", "record-1", "committed")
    sent = store.record_sent("intent-1", "caller-a", "record-1")
    assert sent.state == "sent"
    assert store.get("intent-1").state == "sent"


def test_claims_unknown_stays_occupied_then_resolved_no_retry(tmp_path: Path):
    store = claims.ClaimStore(tmp_path / "state")
    store.acquire("i2", "caller", {"a": 1, "b": 2})
    store.record_sent("i2", "caller", {"b": 2, "a": 1})
    unknown = store.mark_unknown("i2", "caller", {"a": 1, "b": 2})
    assert unknown.state == "sent_unknown"
    assert not store.dispatch_allowed("i2")
    assert store.retry_blocked_reason("i2") == "occupied:sent_unknown"
    with pytest.raises(claims.ClaimExists):
        store.acquire("i2", "caller", {"a": 1, "b": 2})
    with pytest.raises(claims.ClaimInvalid):
        store.record_sent("i2", "caller", {"a": 1, "b": 2})
    resolved = store.resolve("i2", "caller", {"a": 1, "b": 2}, "committed")
    assert resolved.state == "resolved"
    assert resolved.outcome == "committed"
    assert not store.dispatch_allowed("i2")
    assert store.retry_blocked_reason("i2") == "occupied:resolved"
    with pytest.raises(claims.ClaimInvalid):
        store.resolve("i2", "caller", {"a": 1, "b": 2}, "bogus")


def test_claims_corrupt_and_symlink_fail_closed(tmp_path: Path):
    store = claims.ClaimStore(tmp_path / "state")
    store.acquire("bad", "caller", "rec")
    path = store.claims_dir / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(claims.ClaimCorrupt):
        store.acquire("bad", "caller", "rec")
    assert not store.dispatch_allowed("bad")
    assert store.retry_blocked_reason("bad") == "corrupt"
    with pytest.raises(claims.ClaimCorrupt):
        store.record_sent("bad", "caller", "rec")

    store2 = claims.ClaimStore(tmp_path / "state2")
    store2.claims_dir.mkdir(parents=True)
    target = tmp_path / "outside.json"
    target.write_text(
        json.dumps(
            {
                "v": 1,
                "intent_id": "link",
                "caller": "c",
                "record": "r",
                "state": "intent",
                "outcome": None,
            }
        ),
        encoding="utf-8",
    )
    (store2.claims_dir / "link.json").symlink_to(target)
    with pytest.raises(claims.ClaimCorrupt):
        store2.acquire("link", "c", "r")
    assert not store2.dispatch_allowed("link")


def test_claims_closed_fields_and_id_validation(tmp_path: Path):
    store = claims.ClaimStore(tmp_path / "state")
    for bad_id in ("", "../x", ".hidden", "a/b", "x" * 80):
        with pytest.raises(claims.ClaimInvalid):
            store.acquire(bad_id, "caller", "rec")
    store.acquire("tamper", "caller", "rec")
    path = store.claims_dir / "tamper.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["extra"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(claims.ClaimCorrupt):
        store.get("tamper")


# ---------------------------------------------------------------- bridge


def test_bridge_path_validation_rejects_escapes(tmp_path: Path):
    root = tmp_path / "pinned"
    root.mkdir()
    (root / "a.txt").write_text("ok", encoding="utf-8")
    for bad in (
        "/etc/passwd",
        "../escape",
        "a/../../escape",
        "a\\b",
        "~/secret",
        "C:/windows",
        "a\x00b",
        "",
    ):
        with pytest.raises(bridge.BridgeError):
            bridge.normalize_relative_path(bad)
    assert bridge.normalize_relative_path("./a/./b") == "a/b"
    assert bridge.normalize_relative_path(".", allow_root=True) == ""
    rel, resolved = bridge.resolve_under_root("a.txt", root, must_exist=True)
    assert rel == "a.txt" and resolved == (root / "a.txt").resolve()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("no", encoding="utf-8")
    (root / "link").symlink_to(outside)
    with pytest.raises(bridge.PathRejected):
        bridge.resolve_under_root("link/secret.txt", root, must_exist=True)
    with pytest.raises(bridge.PathRejected):
        bridge.build_request(
            "req-1", "read_file", {"path": "../x"}, root=root
        )


def test_bridge_request_receipt_roundtrip_and_correlation(tmp_path: Path):
    root = tmp_path / "pinned"
    root.mkdir()
    (root / "doc.txt").write_text("hello", encoding="utf-8")
    req = bridge.build_request(
        "req-1", "read_file", {"path": "doc.txt", "max_bytes": 16}, root=root
    )
    line = bridge.encode_message(req)
    parsed = bridge.parse_request(line, root=root)
    assert parsed.request_id == "req-1"
    assert parsed.tool == "read_file"
    assert parsed.args == {"path": "doc.txt", "max_bytes": 16}

    files_req = bridge.build_request(
        "submit-1",
        "submit_request",
        {
            "request_id": "submit-1",
            "branch": "main",
            "expect_generation": 0,
            "expect_head": "a" * 40,
            "files": [{"path": "new.txt", "content": "data"}],
            "deletes": ["old.txt"],
        },
    )
    submit = bridge.parse_request(files_req)
    assert submit.tool == "submit_request"
    assert submit.args["files"][0]["path"] == "new.txt"
    # submission is only a request envelope; builder performs no writes
    assert not (root / "new.txt").exists()
    with pytest.raises(bridge.BridgeError):
        bridge.parse_request(
            {
                **files_req,
                "args": {**files_req["args"], "deletes": ["new.txt"]},
            }
        )

    receipt = bridge.build_submit_receipt("submit-1", "receipt-9")
    response = bridge.build_response("submit-1", receipt)
    parsed_resp = bridge.parse_response(bridge.encode_message(response))
    assert parsed_resp.ok and parsed_resp.result == receipt
    assert bridge.correlate(parsed_resp, "submit-1").request_id == "submit-1"
    with pytest.raises(bridge.CorrelationError):
        bridge.correlate(parsed_resp, "submit-2")
    assert bridge.parse_submit_receipt(receipt, "submit-1") == receipt
    with pytest.raises(bridge.CorrelationError):
        bridge.parse_submit_receipt(receipt, "other")
    err_line = bridge.encode_message(bridge.build_error_response("x", "e", "m"))
    err_parsed = bridge.parse_response(err_line)
    assert not err_parsed.ok and err_parsed.error_code == "e"
    assert err_parsed.request_id == "x"


def test_bridge_error_and_malformed_messages():
    err = bridge.build_error_response("r1", "invalid_args", "bad")
    parsed = bridge.parse_response(err)
    assert not parsed.ok and parsed.error_code == "invalid_args"
    with pytest.raises(bridge.BridgeError) as exc:
        bridge.parse_request("{broken")
    assert exc.value.code == "invalid_json"
    with pytest.raises(bridge.BridgeError) as exc:
        bridge.parse_request(
            {"v": 1, "kind": "request", "id": "r", "tool": "nope", "args": {}}
        )
    assert exc.value.code == "unknown_tool"
    with pytest.raises(bridge.BridgeError):
        bridge.parse_response({"v": 1, "kind": "response", "id": "r", "ok": True})


# ---------------------------------------------------------------- opencode


def test_opencode_builders_and_fake_transport():
    calls: list[opencode.HttpRequest] = []

    def fake_transport(req: opencode.HttpRequest):
        calls.append(req)
        if req.path == "/api/session":
            return 200, {"id": "ses_1"}
        if req.path == "/api/session/ses_1/prompt":
            return opencode.HttpResponse(200, json.dumps({"id": "m1", "status": "ok"}))
        if req.path == "/api/session/ses_1/message":
            return 200, {"messages": [{"id": "m1", "role": "user"}]}
        return 404, {"error": "not found"}

    assert opencode.create_session(fake_transport) == "ses_1"
    prompt = opencode.send_prompt(fake_transport, "ses_1", "hello", request_id="rid-1")
    assert prompt["id"] == "m1"
    messages = opencode.fetch_messages(fake_transport, "ses_1")
    assert messages == [{"id": "m1", "role": "user"}]
    assert [c.method for c in calls] == ["POST", "POST", "GET"]
    assert calls[1].body == {
        "parts": [{"type": "text", "text": "hello"}],
        "requestID": "rid-1",
    }
    with pytest.raises(opencode.OpenCodeProtocolError) as exc:
        opencode.build_prompt_request("../bad", "x")
    assert exc.value.code == "invalid_session_id"


def test_opencode_error_classification():
    def forbidden(_req):
        return 403, {"error": "denied"}

    with pytest.raises(opencode.OpenCodeProtocolError) as exc:
        opencode.create_session(forbidden)
    assert exc.value.code == "forbidden" and exc.value.status == 403

    with pytest.raises(opencode.OpenCodeProtocolError) as exc:
        opencode.parse_create_session_response(opencode.HttpResponse(500, "oops"))
    assert exc.value.code == "server_error"

    with pytest.raises(opencode.OpenCodeProtocolError) as exc:
        opencode.parse_messages_response(opencode.HttpResponse(200, "not json"))
    assert exc.value.code == "malformed_json"

    with pytest.raises(opencode.OpenCodeProtocolError) as exc:
        opencode.parse_create_session_response(opencode.HttpResponse(200, {"no": 1}))
    assert exc.value.code == "invalid_response"


# ---------------------------------------------------------------- codex


def test_codex_builders_and_fake_transport():
    calls: list[dict] = []

    def fake_transport(msg: dict):
        calls.append(msg)
        if msg.get("method") == "initialized":
            return None
        method = msg.get("method")
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": True}}
        if method == "thread/start":
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {"threadId": "th1"}}
        if method == "turn/start":
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {"turnId": "tu1"}}
        if method == "thread/read":
            return {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "result": {"thread": {"id": "th1"}, "turns": []},
            }
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "no"}}

    assert codex.initialize(fake_transport, request_id=1) == {"ok": True}
    assert codex.start_thread(fake_transport, request_id=2) == {"threadId": "th1"}
    assert codex.start_turn(
        fake_transport, request_id=3, thread_id="th1", input_text="do it"
    ) == {"turnId": "tu1"}
    thread = codex.read_thread(fake_transport, request_id=4, thread_id="th1")
    assert thread["thread"]["id"] == "th1"
    methods = [c.get("method") for c in calls]
    assert methods == [
        "initialize",
        "initialized",
        "thread/start",
        "turn/start",
        "thread/read",
    ]
    assert "id" not in calls[1]
    assert calls[3]["params"] == {
        "threadId": "th1",
        "input": [{"type": "text", "text": "do it"}],
    }
    assert calls[4]["params"] == {"threadId": "th1", "includeTurns": True}


def test_codex_error_and_parse_classification():
    def error_transport(msg: dict):
        return {
            "jsonrpc": "2.0",
            "id": msg["id"],
            "error": {"code": -32602, "message": "bad params"},
        }

    with pytest.raises(codex.RpcRemoteError) as exc:
        codex.start_thread(error_transport, request_id=9)
    assert exc.value.code == "invalid_params"
    assert exc.value.rpc_code == -32602

    def mismatch_transport(_msg: dict):
        return {"jsonrpc": "2.0", "id": 999, "result": {}}

    with pytest.raises(codex.RpcProtocolError) as exc:
        codex.start_thread(mismatch_transport, request_id=10)
    assert exc.value.code == "id_mismatch"

    notification = codex.parse_message(
        {"jsonrpc": "2.0", "method": "thread/updated", "params": {"id": "th1"}}
    )
    assert notification.kind == "notification" and notification.method == "thread/updated"
    with pytest.raises(codex.RpcProtocolError) as exc:
        codex.parse_message({"jsonrpc": "2.0", "id": 1, "result": {}, "error": {}})
    assert exc.value.code == "malformed_message"
    with pytest.raises(codex.RpcProtocolError) as exc:
        codex.parse_message("{not json")
    assert exc.value.code == "malformed_json"


# ---------------------------------------------------------------- matrix


def test_p3_matrix_rows_complete_and_plan_only():
    rows = plan.matrix_rows()
    assert tuple(row["row"] for row in rows) == gate.REQUIRED_BEHAVIORS
    assert tuple(row["row"] for row in rows) == (
        "R",
        "W",
        "E1",
        "E2",
        "E3",
        "U1",
        "U2",
        "LK1",
        "LK2",
    )
    assert plan.validate_matrix() == []
    for row in rows:
        assert row["phase"] in gate.PHASES
        assert row["scenario"] and row["expected"]
        assert row["must_fields"]
    assert set(plan.required_fields_by_row()) == set(gate.REQUIRED_BEHAVIORS)
    assert plan.row_for("U1")["must_fields"] == list(
        plan.required_fields_by_row()["U1"]
    )
    with pytest.raises(KeyError):
        plan.row_for("ZZ")
    broken = plan.matrix_rows()
    broken[0] = {**broken[0], "must_fields": []}
    assert any("R: missing must_fields" in issue for issue in plan.validate_matrix(broken))
    # P1 run entry keeps its fixed BLOCKED semantics.
    assert run.main([]) == 3


def test_new_adapters_pass_import_isolation_scan():
    sys.path.insert(0, str(ROOT / "tests"))
    import test_adapter_import_isolation as iso

    scanned = iso._scan()
    for kind, findings in scanned.items():
        assert findings == [], f"{kind} findings: {findings}"
    rel = {
        path.relative_to(ROOT).as_posix() for path in iso._sources()
    }
    for expected in (
        "adapters/c1_equivalent/__init__.py",
        "adapters/c1_equivalent/claims.py",
        "adapters/c1_equivalent/bridge.py",
        "adapters/c1_equivalent/opencode.py",
        "adapters/c1_equivalent/codex.py",
    ):
        assert expected in rel


def test_codex_accepts_observed_dialect_without_jsonrpc_marker():
    # Codex app-server 0.179.0 omits "jsonrpc" on WebSocket messages.
    response = codex.parse_message({"id": 1, "result": {"userAgent": "codex 0.179.0"}})
    assert response.kind == "response" and response.id == 1
    assert response.result == {"userAgent": "codex 0.179.0"}
    notification = codex.parse_message({"method": "thread/updated", "params": {"id": "th1"}})
    assert notification.kind == "notification" and notification.method == "thread/updated"
    with pytest.raises(codex.RpcProtocolError) as exc:
        codex.parse_message({"jsonrpc": "1.0", "id": 1, "result": {}})
    assert exc.value.code == "malformed_message"
