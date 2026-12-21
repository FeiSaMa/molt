"""Offline HTTP/1.1 transport skeleton for C1-IA/1 S5.

Pure HTTP/1.1 request serialization and response parsing plus a single-shot
``send`` over an injected byte transport. No socket/ssl/http client module is
imported and no real network connection is ever opened. A missing transport
fails closed as ``blocked``. Requests are sent at most once: failures are never
retried automatically (in particular POST prompts are never re-sent).
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from adapters.c1_equivalent import opencode as opencode_adapter

MAX_HEADER_BYTES = 65536
MAX_HEADERS = 128
DEFAULT_MAX_BYTES = 1024 * 1024
METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
STATUS_LINE = re.compile(r"^HTTP/(1\.[01]) ([0-9]{3})(?: (.*))?$")
CHUNK_SIZE = re.compile(r"^[0-9A-Fa-f]+$")
HEX_DIGITS = re.compile(r"^[0-9]+$")
BODY_FORBIDDEN_STATUS = frozenset({204, 304})


class HttpError(Exception):
    """Classified fail-closed HTTP transport error."""

    def __init__(self, category: str, message: str, *, status: int | None = None) -> None:
        self.category = category
        self.code = category
        self.message = message
        self.status = status
        super().__init__(f"{category}: {message}")


@dataclass(frozen=True)
class HttpRequest:
    method: str
    path: str
    headers: tuple[tuple[str, str], ...] = ()
    body: bytes = b""

    def header_values(self, name: str) -> tuple[str, ...]:
        key = name.lower()
        return tuple(value for hname, value in self.headers if hname.lower() == key)

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "path": self.path,
            "headers": [list(item) for item in self.headers],
            "body_length": len(self.body),
        }


@dataclass(frozen=True)
class HttpResponse:
    status: int
    reason: str
    headers: tuple[tuple[str, str], ...]
    body: bytes

    def header_values(self, name: str) -> tuple[str, ...]:
        key = name.lower()
        return tuple(value for hname, value in self.headers if hname == key)

    def header(self, name: str, default: str | None = None) -> str | None:
        values = self.header_values(name)
        if not values:
            return default
        return ", ".join(values)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "headers": [list(item) for item in self.headers],
            "body_length": len(self.body),
        }


def _is_int(value: object) -> bool:
    return type(value) is int


def _validate_header(name: object, value: object) -> tuple[str, str]:
    if not isinstance(name, str) or not TOKEN.fullmatch(name):
        raise HttpError("protocol_error", f"invalid header name: {name!r}")
    if not isinstance(value, str):
        raise HttpError("protocol_error", f"invalid header value for {name}")
    if "\r" in value or "\n" in value or "\x00" in value:
        raise HttpError("protocol_error", f"invalid header value for {name}")
    if any(ord(ch) < 0x20 and ch != "\t" for ch in value) or "\x7f" in value:
        raise HttpError("protocol_error", f"invalid header value for {name}")
    return name, value.strip(" \t")


def serialize_request(request: object) -> bytes:
    """Serialize an ``HttpRequest`` to HTTP/1.1 bytes (no I/O)."""

    if not isinstance(request, HttpRequest):
        raise HttpError("protocol_error", "request must be HttpRequest")
    if not isinstance(request.method, str) or request.method not in METHODS:
        raise HttpError("protocol_error", f"invalid method: {request.method!r}")
    path = request.path
    if not isinstance(path, str) or not path.startswith("/"):
        raise HttpError("protocol_error", "path must start with /")
    if len(path) > 2048:
        raise HttpError("protocol_error", "path too long")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ord(ch) > 0x7E for ch in path):
        raise HttpError("protocol_error", "path contains invalid characters")
    body = request.body
    if isinstance(body, bytearray):
        body = bytes(body)
    if not isinstance(body, bytes):
        raise HttpError("protocol_error", "body must be bytes")

    pairs: list[tuple[str, str]] = []
    seen_names: set[str] = set()
    for item in request.headers:
        if not isinstance(item, tuple) or len(item) != 2:
            raise HttpError("protocol_error", "headers must be (name, value) pairs")
        name, value = _validate_header(item[0], item[1])
        pairs.append((name, value))
        seen_names.add(name.lower())
    if len(pairs) > MAX_HEADERS:
        raise HttpError("oversize", "too many request headers")
    hosts = [value for name, value in pairs if name.lower() == "host"]
    if len(hosts) != 1 or not hosts[0]:
        raise HttpError("protocol_error", "exactly one Host header is required")
    if "transfer-encoding" in seen_names:
        raise HttpError("protocol_error", "request transfer-encoding is not supported")

    lengths = [value for name, value in pairs if name.lower() == "content-length"]
    if lengths:
        if len(lengths) != 1 or not HEX_DIGITS.fullmatch(lengths[0]):
            raise HttpError("protocol_error", "invalid request Content-Length")
        if int(lengths[0]) != len(body):
            raise HttpError("protocol_error", "Content-Length does not match body")
    elif body or request.method in ("POST", "PUT", "PATCH"):
        pairs.append(("Content-Length", str(len(body))))

    head = f"{request.method} {path} HTTP/1.1\r\n"
    head += "".join(f"{name}: {value}\r\n" for name, value in pairs)
    head += "\r\n"
    return head.encode("latin-1") + body


def _parse_header_block(block: bytes) -> list[tuple[str, str]]:
    try:
        text = block.decode("latin-1")
    except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 is total
        raise HttpError("protocol_error", "invalid header encoding") from exc
    lines = text.split("\r\n")
    pairs: list[tuple[str, str]] = []
    for line in lines:
        if "\n" in line or "\r" in line:
            raise HttpError("protocol_error", "invalid line ending")
        if line[:1] in (" ", "\t"):
            raise HttpError("protocol_error", "obsolete header folding is rejected")
        if ":" not in line:
            raise HttpError("protocol_error", "malformed header line")
        name, _, value = line.partition(":")
        if not TOKEN.fullmatch(name):
            raise HttpError("protocol_error", f"invalid header name: {name!r}")
        if any(ord(ch) < 0x20 and ch != "\t" for ch in value) or "\x7f" in value:
            raise HttpError("protocol_error", f"invalid header value for {name}")
        pairs.append((name.lower(), value.strip(" \t")))
    if len(pairs) > MAX_HEADERS:
        raise HttpError("oversize", "too many response headers")
    return pairs


def _parse_chunked(rest: bytes, max_bytes: int) -> bytes:
    body = bytearray()
    data = rest
    while True:
        idx = data.find(b"\r\n")
        if idx < 0:
            raise HttpError("truncated", "incomplete chunk size line")
        line = data[:idx]
        data = data[idx + 2 :]
        try:
            size_text = line.decode("ascii")
        except UnicodeDecodeError as exc:
            raise HttpError("protocol_error", "non-ascii chunk size") from exc
        size_token = size_text.split(";", 1)[0].strip()
        if not size_token or not CHUNK_SIZE.fullmatch(size_token):
            raise HttpError("protocol_error", "bad chunk size")
        size = int(size_token, 16)
        if size > max_bytes or len(body) + size > max_bytes:
            raise HttpError("oversize", "chunked body exceeds max_bytes")
        if size == 0:
            while True:
                idx = data.find(b"\r\n")
                if idx < 0:
                    raise HttpError("truncated", "incomplete chunked trailer")
                trailer = data[:idx]
                data = data[idx + 2 :]
                if trailer == b"":
                    if data:
                        raise HttpError("protocol_error", "trailing bytes after chunked body")
                    return bytes(body)
                _parse_header_block(trailer)
        if len(data) < size + 2:
            raise HttpError("truncated", "incomplete chunk payload")
        body.extend(data[:size])
        if data[size : size + 2] != b"\r\n":
            raise HttpError("protocol_error", "bad chunk terminator")
        data = data[size + 2 :]


def parse_response_bytes(data: object, *, max_bytes: int = DEFAULT_MAX_BYTES) -> HttpResponse:
    """Parse one HTTP/1.1 response; reject truncated/oversize/malformed input."""

    if isinstance(data, bytearray):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise HttpError("protocol_error", "response must be bytes")
    if not _is_int(max_bytes) or max_bytes <= 0:
        raise HttpError("protocol_error", "max_bytes must be a positive integer")
    if len(data) > max_bytes + MAX_HEADER_BYTES:
        raise HttpError("oversize", "response exceeds max_bytes")
    split = data.find(b"\r\n\r\n")
    if split < 0:
        if len(data) > MAX_HEADER_BYTES:
            raise HttpError("oversize", "response header block too large")
        raise HttpError("truncated", "incomplete response headers")
    head = data[:split]
    rest = data[split + 4 :]
    if len(head) > MAX_HEADER_BYTES:
        raise HttpError("oversize", "response header block too large")
    lines = head.split(b"\r\n")
    if not lines or not lines[0]:
        raise HttpError("protocol_error", "missing status line")
    try:
        status_line = lines[0].decode("ascii")
    except UnicodeDecodeError as exc:
        raise HttpError("protocol_error", "non-ascii status line") from exc
    match = STATUS_LINE.match(status_line)
    if not match:
        raise HttpError("protocol_error", "malformed status line")
    status = int(match.group(2))
    if status < 100 or status > 599:
        raise HttpError("protocol_error", "status out of range")
    reason = match.group(3) or ""
    header_block = b"\r\n".join(lines[1:])
    headers = _parse_header_block(header_block) if lines[1:] else []

    content_lengths = [v for k, v in headers if k == "content-length"]
    if len(set(content_lengths)) > 1:
        raise HttpError("protocol_error", "conflicting Content-Length headers")
    te_values = [v for k, v in headers if k == "transfer-encoding"]
    chunked = False
    if te_values:
        tokens = [
            token.strip().lower()
            for value in te_values
            for token in value.split(",")
            if token.strip()
        ]
        if not tokens or tokens[-1] != "chunked" or any(t != "chunked" for t in tokens):
            raise HttpError("protocol_error", "unsupported Transfer-Encoding")
        if content_lengths:
            raise HttpError("protocol_error", "conflicting Content-Length and chunked")
        chunked = True
    if len(content_lengths) > 1 and len(set(content_lengths)) == 1:
        content_lengths = content_lengths[:1]

    if chunked:
        body = _parse_chunked(rest, max_bytes)
    elif content_lengths:
        raw_length = content_lengths[0]
        if not HEX_DIGITS.fullmatch(raw_length):
            raise HttpError("protocol_error", "invalid Content-Length")
        length = int(raw_length)
        if length > max_bytes:
            raise HttpError("oversize", "body exceeds max_bytes")
        if len(rest) < length:
            raise HttpError("truncated", "body shorter than Content-Length")
        if len(rest) > length:
            raise HttpError("protocol_error", "trailing bytes after body")
        body = rest[:length]
    elif status in BODY_FORBIDDEN_STATUS or 100 <= status < 200:
        if rest:
            raise HttpError("protocol_error", "body not allowed for status")
        body = b""
    else:
        raise HttpError("protocol_error", "response without framing")

    return HttpResponse(status=status, reason=reason, headers=tuple(headers), body=body)


def send(
    request: HttpRequest,
    transport_callable: Callable[[bytes], object] | None,
    deadline_seconds: float,
    max_bytes: int = DEFAULT_MAX_BYTES,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> HttpResponse:
    """Send exactly once via the injected transport and parse the response."""

    if isinstance(deadline_seconds, bool) or not isinstance(deadline_seconds, (int, float)):
        raise HttpError("protocol_error", "deadline_seconds must be a positive number")
    deadline = float(deadline_seconds)
    if not math.isfinite(deadline) or deadline <= 0:
        raise HttpError("protocol_error", "deadline_seconds must be a positive finite number")
    if transport_callable is None:
        raise HttpError("blocked", "transport_not_injected")
    if not callable(transport_callable):
        raise HttpError("blocked", "transport_not_callable")
    payload = serialize_request(request)
    started = clock()
    try:
        raw = transport_callable(payload)
    except TimeoutError as exc:
        raise HttpError("timeout", "transport timed out") from exc
    except HttpError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed on injected transport
        raise HttpError("transport_error", f"transport raised {type(exc).__name__}") from exc
    elapsed = clock() - started
    if elapsed > deadline:
        raise HttpError("timeout", "deadline exceeded")
    if not isinstance(raw, (bytes, bytearray)):
        raise HttpError("protocol_error", "transport result must be bytes")
    return parse_response_bytes(raw, max_bytes=max_bytes)


class OpenCodeHttpClient:
    """Thin OpenCode public API client over an injected HTTP byte transport.

    Each call performs one independent request/response exchange (Connection:
    close marker). Failures raise ``HttpError`` or the adapter protocol error
    and are never retried automatically.
    """

    def __init__(
        self,
        host: str,
        port: int,
        transport: Callable[[bytes], object] | None,
        *,
        deadline_seconds: float = 5.0,
        max_bytes: int = DEFAULT_MAX_BYTES,
        auth_token: str | None = None,
    ) -> None:
        if (
            not isinstance(host, str)
            or not host
            or any(ord(ch) <= 0x20 or ord(ch) > 0x7E or ch in "/@" for ch in host)
        ):
            raise HttpError("protocol_error", "invalid host")
        if not _is_int(port) or port < 1 or port > 65535:
            raise HttpError("protocol_error", "invalid port")
        if transport is not None and not callable(transport):
            raise HttpError("protocol_error", "transport must be callable")
        if isinstance(deadline_seconds, bool) or not isinstance(deadline_seconds, (int, float)):
            raise HttpError("protocol_error", "invalid deadline_seconds")
        if not math.isfinite(float(deadline_seconds)) or float(deadline_seconds) <= 0:
            raise HttpError("protocol_error", "invalid deadline_seconds")
        if not _is_int(max_bytes) or max_bytes <= 0:
            raise HttpError("protocol_error", "invalid max_bytes")
        if auth_token is not None:
            if (
                not isinstance(auth_token, str)
                or not auth_token
                or any(ch in auth_token for ch in "\r\n\x00")
            ):
                raise HttpError("protocol_error", "invalid auth token")
        self.host = host
        self.port = port
        self.transport = transport
        self.deadline_seconds = float(deadline_seconds)
        self.max_bytes = max_bytes
        self._auth_token = auth_token

    def _headers(self, has_body: bool) -> tuple[tuple[str, str], ...]:
        host = f"[{self.host}]:{self.port}" if ":" in self.host else f"{self.host}:{self.port}"
        headers: list[tuple[str, str]] = [
            ("Host", host),
            ("Connection", "close"),
            ("Accept", "application/json"),
        ]
        if has_body:
            headers.append(("Content-Type", "application/json"))
        if self._auth_token is not None:
            headers.append(("Authorization", f"Bearer {self._auth_token}"))
        return tuple(headers)

    def _send_adapter_request(
        self, adapter_request: opencode_adapter.HttpRequest
    ) -> opencode_adapter.HttpResponse:
        body = b""
        if adapter_request.body is not None:
            if not isinstance(adapter_request.body, Mapping):
                raise HttpError("protocol_error", "adapter body must be an object")
            body = json.dumps(
                dict(adapter_request.body),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
            ).encode("utf-8")
        request = HttpRequest(
            method=adapter_request.method,
            path=adapter_request.path,
            headers=self._headers(bool(body)),
            body=body,
        )
        response = send(
            request,
            self.transport,
            self.deadline_seconds,
            self.max_bytes,
        )
        return opencode_adapter.HttpResponse(status=response.status, body=response.body)

    def create_session(self, body: Mapping[str, Any] | None = None) -> str:
        adapter_request = opencode_adapter.build_create_session_request(body)
        response = self._send_adapter_request(adapter_request)
        return opencode_adapter.parse_create_session_response(response)

    def send_prompt(
        self,
        session_id: str,
        text: str,
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        adapter_request = opencode_adapter.build_prompt_request(
            session_id, text, request_id=request_id
        )
        response = self._send_adapter_request(adapter_request)
        return opencode_adapter.parse_prompt_response(response)

    def fetch_messages(self, session_id: str) -> list[dict[str, Any]]:
        adapter_request = opencode_adapter.build_messages_request(session_id)
        response = self._send_adapter_request(adapter_request)
        return opencode_adapter.parse_messages_response(response)
