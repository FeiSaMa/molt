"""Pure Codex app-server JSON-RPC protocol skeleton for C1-IA/1 P3.

Builds JSON-RPC 2.0 messages for ``initialize`` / ``initialized``,
``thread/start``, ``turn/start`` and ``thread/read`` (includeTurns) and parses
responses, notifications and requests with error classification. No network
module is imported; the caller injects a transport callable taking a message
mapping and returning a JSON-RPC payload (mapping, str or bytes).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

JSONRPC = "2.0"
MESSAGE_KEYS = frozenset(("jsonrpc", "id", "method", "params", "result", "error"))
RPC_ERROR_CATEGORIES = {
    -32700: "parse_error",
    -32600: "invalid_request",
    -32601: "method_not_found",
    -32602: "invalid_params",
    -32603: "internal_error",
}


class RpcProtocolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class RpcRemoteError(RpcProtocolError):
    def __init__(self, rpc_code: int, message: str, data: Any = None) -> None:
        self.rpc_code = rpc_code
        self.data = data
        category = classify_rpc_error(rpc_code)
        super().__init__(category, message)


@dataclass(frozen=True)
class RpcMessage:
    kind: str
    id: int | str | None = None
    method: str | None = None
    params: Any = None
    result: Any = None
    error: dict[str, Any] | None = None


Transport = Callable[[dict[str, Any]], Any]


def _validate_id(request_id: object) -> int | str:
    if type(request_id) is int:
        if request_id < 0:
            raise RpcProtocolError("invalid_id", "numeric id must be non-negative")
        return request_id
    if isinstance(request_id, str) and request_id and len(request_id) <= 64:
        return request_id
    raise RpcProtocolError("invalid_id", f"bad request id: {request_id!r}")


def _validate_thread_id(thread_id: object) -> str:
    if not isinstance(thread_id, str) or not thread_id.strip():
        raise RpcProtocolError("invalid_thread_id", "thread id must be non-empty")
    return thread_id


def _base(request_id: int | str | None, method: str) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": JSONRPC, "method": method}
    if request_id is not None:
        msg["id"] = _validate_id(request_id)
    return msg


def build_initialize_request(
    request_id: int | str,
    *,
    client_name: str = "molt-c1-equivalent",
    client_version: str = "0",
    capabilities: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(client_name, str) or not client_name:
        raise RpcProtocolError("invalid_params", "client_name must be non-empty")
    if not isinstance(client_version, str) or not client_version:
        raise RpcProtocolError("invalid_params", "client_version must be non-empty")
    params: dict[str, Any] = {
        "clientInfo": {"name": client_name, "version": client_version},
        "capabilities": dict(capabilities) if capabilities is not None else {},
    }
    msg = _base(request_id, "initialize")
    msg["params"] = params
    return msg


def build_initialized_notification() -> dict[str, Any]:
    msg = _base(None, "initialized")
    msg["params"] = {}
    return msg


def build_thread_start_request(
    request_id: int | str, params: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    if params is not None and not isinstance(params, Mapping):
        raise RpcProtocolError("invalid_params", "params must be an object")
    msg = _base(request_id, "thread/start")
    msg["params"] = dict(params) if params is not None else {}
    return msg


def build_turn_start_request(
    request_id: int | str,
    thread_id: str,
    input_text: str,
) -> dict[str, Any]:
    tid = _validate_thread_id(thread_id)
    if not isinstance(input_text, str):
        raise RpcProtocolError("invalid_params", "input_text must be a string")
    msg = _base(request_id, "turn/start")
    msg["params"] = {
        "threadId": tid,
        "input": [{"type": "text", "text": input_text}],
    }
    return msg


def build_thread_read_request(
    request_id: int | str,
    thread_id: str,
    *,
    include_turns: bool = True,
) -> dict[str, Any]:
    tid = _validate_thread_id(thread_id)
    if type(include_turns) is not bool:
        raise RpcProtocolError("invalid_params", "include_turns must be boolean")
    msg = _base(request_id, "thread/read")
    msg["params"] = {"threadId": tid, "includeTurns": include_turns}
    return msg


def classify_rpc_error(code: object) -> str:
    if type(code) is int and code in RPC_ERROR_CATEGORIES:
        return RPC_ERROR_CATEGORIES[code]
    return "rpc_error"


def _decode_payload(payload: object) -> Mapping[str, Any]:
    if isinstance(payload, (bytes, bytearray)):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RpcProtocolError("malformed_json", "non-utf8 payload") from exc
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise RpcProtocolError("malformed_json", "invalid JSON payload") from exc
    if not isinstance(payload, Mapping):
        raise RpcProtocolError("malformed_message", "message must be an object")
    return payload


def parse_message(payload: object) -> RpcMessage:
    data = _decode_payload(payload)
    if not set(data) <= MESSAGE_KEYS:
        raise RpcProtocolError("malformed_message", "unexpected message fields")
    # Codex app-server 0.179.0 omits the JSON-RPC "jsonrpc" field on its
    # WebSocket messages (observed: {"id":1,"result":{...}}). Accept that
    # dialect but still reject any explicit non-2.0 version marker.
    if "jsonrpc" in data and data["jsonrpc"] != JSONRPC:
        raise RpcProtocolError("malformed_message", "jsonrpc must be 2.0")
    has_method = "method" in data
    has_id = "id" in data
    has_result = "result" in data
    has_error = "error" in data
    if has_method:
        method = data["method"]
        if not isinstance(method, str) or not method:
            raise RpcProtocolError("malformed_message", "method must be non-empty")
        if has_result or has_error:
            raise RpcProtocolError("malformed_message", "method messages carry no result/error")
        msg_id = _validate_id(data["id"]) if has_id else None
        if has_id and msg_id is None:
            raise RpcProtocolError("malformed_message", "invalid id")
        kind = "request" if has_id else "notification"
        return RpcMessage(
            kind=kind,
            id=msg_id,
            method=method,
            params=data.get("params"),
        )
    if not has_id:
        raise RpcProtocolError("malformed_message", "message has neither method nor id")
    msg_id = _validate_id(data["id"])
    if has_result == has_error:
        raise RpcProtocolError("malformed_message", "response needs exactly one of result/error")
    if "params" in data:
        raise RpcProtocolError("malformed_message", "response must not carry params")
    if has_result:
        return RpcMessage(kind="response", id=msg_id, result=data["result"])
    error = data["error"]
    if not isinstance(error, Mapping):
        raise RpcProtocolError("malformed_message", "error must be an object")
    code = error.get("code")
    message = error.get("message")
    if type(code) is not int or not isinstance(message, str):
        raise RpcProtocolError("malformed_message", "error needs integer code and message")
    clean_error = {"code": code, "message": message}
    if "data" in error:
        clean_error["data"] = error["data"]
    return RpcMessage(kind="response", id=msg_id, error=clean_error)


def send(transport: Transport, message: Mapping[str, Any]) -> object:
    if not callable(transport):
        raise RpcProtocolError("invalid_transport", "transport must be callable")
    return transport(dict(message))


def call(transport: Transport, request: Mapping[str, Any]) -> Any:
    """Send a request and return its correlating result or raise classified error."""

    parsed = parse_message(request)
    if parsed.kind != "request":
        raise RpcProtocolError("invalid_request", "call requires a request message")
    payload = send(transport, request)
    if payload is None:
        raise RpcProtocolError("missing_response", "transport returned no response")
    reply = parse_message(payload)
    if reply.kind != "response":
        raise RpcProtocolError("unexpected_message", f"expected response, got {reply.kind}")
    if reply.id != parsed.id:
        raise RpcProtocolError(
            "id_mismatch", f"response id {reply.id!r} does not match {parsed.id!r}"
        )
    if reply.error is not None:
        raise RpcRemoteError(
            reply.error["code"],
            reply.error["message"],
            reply.error.get("data"),
        )
    return reply.result


def notify(transport: Transport, message: Mapping[str, Any]) -> None:
    parsed = parse_message(message)
    if parsed.kind != "notification":
        raise RpcProtocolError("invalid_notification", "expected notification message")
    send(transport, message)


def initialize(
    transport: Transport,
    *,
    request_id: int | str = 1,
    params: Mapping[str, Any] | None = None,
) -> Any:
    if params is not None:
        if not isinstance(params, Mapping):
            raise RpcProtocolError("invalid_params", "params must be an object")
        request = _base(request_id, "initialize")
        request["params"] = dict(params)
    else:
        request = build_initialize_request(request_id)
    result = call(transport, request)
    notify(transport, build_initialized_notification())
    return result


def start_thread(
    transport: Transport,
    *,
    request_id: int | str,
    params: Mapping[str, Any] | None = None,
) -> Any:
    return call(transport, build_thread_start_request(request_id, params))


def start_turn(
    transport: Transport,
    *,
    request_id: int | str,
    thread_id: str,
    input_text: str,
) -> Any:
    return call(
        transport,
        build_turn_start_request(request_id, thread_id, input_text),
    )


def read_thread(
    transport: Transport,
    *,
    request_id: int | str,
    thread_id: str,
    include_turns: bool = True,
) -> Any:
    return call(
        transport,
        build_thread_read_request(
            request_id, thread_id, include_turns=include_turns
        ),
    )
