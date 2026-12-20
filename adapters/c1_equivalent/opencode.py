"""Pure OpenCode public-API protocol client skeleton for C1-IA/1 P3.

Builds HTTP request descriptors (``POST /api/session``,
``POST /api/session/{sid}/prompt``, ``GET /api/session/{sid}/message``) and
parses responses with explicit error classification. No network module is
imported; the caller injects a transport callable that accepts an
``HttpRequest`` and returns an ``HttpResponse`` (or a ``(status, body)`` pair).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

PROTOCOL = "/api/session"
SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")

STATUS_CATEGORIES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "unprocessable",
    429: "rate_limited",
}


class OpenCodeProtocolError(Exception):
    def __init__(self, code: str, message: str, *, status: int | None = None) -> None:
        self.code = code
        self.message = message
        self.status = status
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class HttpRequest:
    method: str
    path: str
    body: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"method": self.method, "path": self.path, "body": self.body}


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: Any = None


Transport = Callable[[HttpRequest], HttpResponse | tuple[int, Any]]


def _validate_session_id(session_id: object) -> str:
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        raise OpenCodeProtocolError("invalid_session_id", f"bad session id: {session_id!r}")
    if session_id in (".", ".."):
        raise OpenCodeProtocolError("invalid_session_id", "bad session id")
    return session_id


def build_create_session_request(body: Mapping[str, Any] | None = None) -> HttpRequest:
    payload = dict(body) if body is not None else {}
    if not isinstance(payload, dict):
        raise OpenCodeProtocolError("invalid_request", "body must be an object")
    return HttpRequest("POST", PROTOCOL, payload)


def build_prompt_request(
    session_id: str,
    text: str,
    *,
    request_id: str | None = None,
) -> HttpRequest:
    sid = _validate_session_id(session_id)
    if not isinstance(text, str):
        raise OpenCodeProtocolError("invalid_request", "prompt text must be a string")
    body: dict[str, Any] = {"parts": [{"type": "text", "text": text}]}
    if request_id is not None:
        if not isinstance(request_id, str) or not SESSION_ID.fullmatch(request_id):
            raise OpenCodeProtocolError("invalid_request_id", "bad request id")
        body["requestID"] = request_id
    return HttpRequest("POST", f"{PROTOCOL}/{sid}/prompt", body)


def build_messages_request(session_id: str) -> HttpRequest:
    sid = _validate_session_id(session_id)
    return HttpRequest("GET", f"{PROTOCOL}/{sid}/message", None)


def _normalize_response(response: object) -> HttpResponse:
    if isinstance(response, HttpResponse):
        return response
    if isinstance(response, tuple) and len(response) == 2:
        status, body = response
        return HttpResponse(status, body)
    raise OpenCodeProtocolError("invalid_transport_response", "bad transport result")


def status_category(status: object) -> str:
    if type(status) is not int or status < 100 or status > 599:
        return "invalid_status"
    if 200 <= status < 300:
        return "ok"
    if status in STATUS_CATEGORIES:
        return STATUS_CATEGORIES[status]
    if 400 <= status < 500:
        return "client_error"
    if 500 <= status < 600:
        return "server_error"
    return "invalid_status"


def parse_json_body(body: object) -> Any:
    if isinstance(body, (bytes, bytearray)):
        try:
            body = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise OpenCodeProtocolError("malformed_json", "non-utf8 body") from exc
    if isinstance(body, str):
        if not body.strip():
            raise OpenCodeProtocolError("malformed_json", "empty body")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise OpenCodeProtocolError("malformed_json", "invalid JSON body") from exc
    if isinstance(body, (Mapping, list)):
        return body
    raise OpenCodeProtocolError("malformed_json", "unsupported body type")


def _require_ok(response: HttpResponse) -> Any:
    category = status_category(response.status)
    if category != "ok":
        raise OpenCodeProtocolError(
            category,
            f"HTTP {response.status}",
            status=response.status if type(response.status) is int else None,
        )
    return parse_json_body(response.body)


def parse_create_session_response(response: HttpResponse) -> str:
    data = _require_ok(response)
    if not isinstance(data, Mapping):
        raise OpenCodeProtocolError("invalid_response", "session response must be an object")
    for key in ("id", "sessionID", "session_id", "session"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return _validate_session_id(value)
    raise OpenCodeProtocolError("invalid_response", "missing session id")


def parse_prompt_response(response: HttpResponse) -> dict[str, Any]:
    data = _require_ok(response)
    if not isinstance(data, Mapping):
        raise OpenCodeProtocolError("invalid_response", "prompt response must be an object")
    return dict(data)


def parse_messages_response(response: HttpResponse) -> list[dict[str, Any]]:
    data = _require_ok(response)
    if isinstance(data, Mapping):
        found = None
        for key in ("messages", "data", "items"):
            candidate = data.get(key)
            if isinstance(candidate, list):
                found = candidate
                break
        if found is None:
            raise OpenCodeProtocolError("invalid_response", "missing messages list")
        items = found
    elif isinstance(data, list):
        items = data
    else:
        raise OpenCodeProtocolError("invalid_response", "invalid messages payload")
    if not all(isinstance(item, Mapping) for item in items):
        raise OpenCodeProtocolError("invalid_response", "message entries must be objects")
    return [dict(item) for item in items]


def _send(transport: Transport, request: HttpRequest) -> HttpResponse:
    if not callable(transport):
        raise OpenCodeProtocolError("invalid_transport", "transport must be callable")
    return _normalize_response(transport(request))


def create_session(
    transport: Transport, *, body: Mapping[str, Any] | None = None
) -> str:
    request = build_create_session_request(body)
    return parse_create_session_response(_send(transport, request))


def send_prompt(
    transport: Transport,
    session_id: str,
    text: str,
    *,
    request_id: str | None = None,
) -> dict[str, Any]:
    request = build_prompt_request(session_id, text, request_id=request_id)
    return parse_prompt_response(_send(transport, request))


def fetch_messages(transport: Transport, session_id: str) -> list[dict[str, Any]]:
    request = build_messages_request(session_id)
    return parse_messages_response(_send(transport, request))
