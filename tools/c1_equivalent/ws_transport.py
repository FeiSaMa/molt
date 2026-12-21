"""Offline RFC6455 client WebSocket transport skeleton for C1-IA/1 S5.

Implements only pure encoding/parsing: opening handshake (key/accept SHA1
GUID), client masked frames, server unmasked frame parsing, fragmentation and
control frame validation, plus JSON-RPC 2.0 builders/parsers/correlation for
Codex app-server style messages. Every byte exchange goes through an injected
byte transport callable; no socket/ssl/http client module is imported and no
real connection is opened. Requests (in particular ``turn/start``) are never
retried automatically.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from adapters.c1_equivalent import codex as codex_adapter

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_HANDSHAKE_BYTES = 16384
DEFAULT_MAX_BYTES = 1024 * 1024
MAX_CONTROL_PAYLOAD = 125
OP_CONTINUATION = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA
DATA_OPCODES = frozenset({OP_CONTINUATION, OP_TEXT, OP_BINARY})
CONTROL_OPCODES = frozenset({OP_CLOSE, OP_PING, OP_PONG})
ALL_OPCODES = DATA_OPCODES | CONTROL_OPCODES
RETRY_FORBIDDEN_METHODS = frozenset({"turn/start"})
HOST_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-:[]"
)


class WsError(Exception):
    """Classified fail-closed WebSocket/JSON-RPC transport error."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        rpc_code: int | None = None,
        rpc_data: Any = None,
    ) -> None:
        self.code = code
        self.category = code
        self.message = message
        self.rpc_code = rpc_code
        self.rpc_data = rpc_data
        super().__init__(f"{code}: {message}")


def _is_int(value: object) -> bool:
    return type(value) is int


def _validate_key(key: object) -> str:
    if not isinstance(key, str) or not key:
        raise WsError("invalid_key", "Sec-WebSocket-Key must be non-empty")
    try:
        encoded = key.encode("ascii")
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise WsError("invalid_key", "Sec-WebSocket-Key must be base64") from exc
    if len(raw) != 16 or base64.b64encode(raw).decode("ascii") != key:
        raise WsError("invalid_key", "Sec-WebSocket-Key must encode 16 bytes")
    return key


def websocket_accept_key(key: object) -> str:
    """Compute Sec-WebSocket-Accept per RFC6455 (SHA1 + GUID, base64)."""

    validated = _validate_key(key)
    digest = hashlib.sha1((validated + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _host_header(host: str, port: int) -> str:
    if ":" in host and not (host.startswith("[") and host.endswith("]")):
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def build_handshake_request(host: str, port: int, path: str, key: str) -> bytes:
    """Build a client RFC6455 opening handshake request."""

    if (
        not isinstance(host, str)
        or not host
        or len(host) > 255
        or any(ch not in HOST_CHARS for ch in host)
    ):
        raise WsError("invalid_host", f"bad host: {host!r}")
    if not _is_int(port) or port < 1 or port > 65535:
        raise WsError("invalid_port", f"bad port: {port!r}")
    if not isinstance(path, str) or not path.startswith("/") or len(path) > 2048:
        raise WsError("invalid_path", "path must start with / and be bounded")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ord(ch) > 0x7E for ch in path):
        raise WsError("invalid_path", "path contains invalid characters")
    accept = websocket_accept_key(key)
    del accept  # key validity is checked; accept is only needed for response verification
    lines = (
        f"GET {path} HTTP/1.1",
        f"Host: {_host_header(host, port)}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
        "",
        "",
    )
    return "\r\n".join(lines).encode("ascii")


@dataclass(frozen=True)
class HandshakeResponse:
    status: int
    headers: tuple[tuple[str, str], ...]
    remaining: bytes

    def header_values(self, name: str) -> tuple[str, ...]:
        key = name.lower()
        return tuple(value for hname, value in self.headers if hname == key)

    def header(self, name: str, default: str | None = None) -> str | None:
        values = self.header_values(name)
        if not values:
            return default
        return ", ".join(values)


def _split_request_tokens(values: list[str]) -> list[str]:
    return [
        token.strip().lower()
        for value in values
        for token in value.split(",")
        if token.strip()
    ]


def verify_handshake_response(data: object, key: object) -> HandshakeResponse:
    """Validate a 101 handshake response against the client key; fail closed."""

    if isinstance(data, bytearray):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise WsError("protocol_error", "handshake response must be bytes")
    expected_accept = websocket_accept_key(key)
    split = data.find(b"\r\n\r\n")
    if split < 0:
        if len(data) > MAX_HANDSHAKE_BYTES:
            raise WsError("oversize", "handshake response too large")
        raise WsError("truncated", "incomplete handshake response")
    head = data[:split]
    remaining = data[split + 4 :]
    if len(head) > MAX_HANDSHAKE_BYTES:
        raise WsError("oversize", "handshake response too large")
    try:
        text = head.decode("latin-1")
    except UnicodeDecodeError as exc:  # pragma: no cover
        raise WsError("protocol_error", "invalid handshake encoding") from exc
    lines = text.split("\r\n")
    if not lines or not lines[0]:
        raise WsError("protocol_error", "missing status line")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or parts[0] != "HTTP/1.1":
        raise WsError("protocol_error", "handshake must be HTTP/1.1")
    if parts[1] != "101":
        raise WsError("bad_status", f"expected 101, got {parts[1]!r}")
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if "\r" in line or "\n" in line:
            raise WsError("protocol_error", "invalid line ending")
        if line[:1] in (" ", "\t"):
            raise WsError("protocol_error", "obsolete header folding is rejected")
        if ":" not in line:
            raise WsError("protocol_error", "malformed handshake header")
        name, _, value = line.partition(":")
        if not name or any(not (ch.isalnum() or ch in "!#$%&'*+-.^_`|~") for ch in name):
            raise WsError("protocol_error", f"invalid header name: {name!r}")
        if any(ord(ch) < 0x20 and ch != "\t" for ch in value) or "\x7f" in value:
            raise WsError("protocol_error", f"invalid header value for {name}")
        headers.append((name.lower(), value.strip(" \t")))
    if len(headers) > 128:
        raise WsError("oversize", "too many handshake headers")

    def values(name: str) -> list[str]:
        return [value for hname, value in headers if hname == name]

    upgrades = _split_request_tokens(values("upgrade"))
    if upgrades != ["websocket"]:
        raise WsError("protocol_error", "Upgrade must be websocket")
    connection = _split_request_tokens(values("connection"))
    if "upgrade" not in connection:
        raise WsError("protocol_error", "Connection must include Upgrade")
    accepts = values("sec-websocket-accept")
    if len(accepts) != 1:
        raise WsError("protocol_error", "Sec-WebSocket-Accept must appear once")
    if accepts[0] != expected_accept:
        raise WsError("bad_accept_key", "Sec-WebSocket-Accept mismatch")
    if values("sec-websocket-extensions"):
        raise WsError("unexpected_extension", "unrequested extension in handshake")
    if values("sec-websocket-protocol"):
        raise WsError("unexpected_subprotocol", "unrequested subprotocol in handshake")
    if values("content-length") or values("transfer-encoding"):
        raise WsError("protocol_error", "handshake response must not carry body framing")
    return HandshakeResponse(status=101, headers=tuple(headers), remaining=remaining)


@dataclass(frozen=True)
class WsFrame:
    fin: bool
    opcode: int
    payload: bytes
    consumed: int

    @property
    def is_control(self) -> bool:
        return self.opcode in CONTROL_OPCODES


@dataclass(frozen=True)
class WsMessage:
    kind: str
    opcode: int
    payload: bytes

    def text(self) -> str:
        if self.kind != "text":
            raise WsError("protocol_error", "message is not text")
        return self.payload.decode("utf-8")


def _encode_length(length: int) -> bytes:
    if length < 126:
        return bytes([0x80 | length])
    if length <= 0xFFFF:
        return bytes([0x80 | 126]) + struct.pack("!H", length)
    if length >= 1 << 63:
        raise WsError("oversize", "frame payload too large for 64-bit length")
    return bytes([0x80 | 127]) + struct.pack("!Q", length)


def encode_client_frame(
    opcode: int,
    payload: bytes = b"",
    *,
    fin: bool = True,
    mask: bytes | None = None,
    rsv: int = 0,
    max_bytes: int | None = None,
) -> bytes:
    """Encode a masked client-to-server frame."""

    if not _is_int(opcode) or opcode not in ALL_OPCODES:
        raise WsError("bad_opcode", f"invalid opcode: {opcode!r}")
    if type(fin) is not bool:
        raise WsError("protocol_error", "fin must be boolean")
    if not _is_int(rsv) or rsv != 0:
        raise WsError("bad_rsv", "RSV bits must be zero")
    if isinstance(payload, bytearray):
        payload = bytes(payload)
    if not isinstance(payload, bytes):
        raise WsError("protocol_error", "payload must be bytes")
    if max_bytes is not None and (not _is_int(max_bytes) or max_bytes < 0):
        raise WsError("protocol_error", "max_bytes must be a non-negative integer")
    if max_bytes is not None and len(payload) > max_bytes:
        raise WsError("oversize", "frame payload exceeds max_bytes")
    if opcode in CONTROL_OPCODES:
        if not fin:
            raise WsError("protocol_error", "control frames must not be fragmented")
        if len(payload) > MAX_CONTROL_PAYLOAD:
            raise WsError("protocol_error", "control frame payload exceeds 125 bytes")
    if mask is None:
        mask = os.urandom(4)
    if isinstance(mask, bytearray):
        mask = bytes(mask)
    if not isinstance(mask, bytes) or len(mask) != 4:
        raise WsError("bad_mask", "mask must be 4 bytes")
    first = (0x80 if fin else 0x00) | (rsv << 4) | opcode
    header = bytes([first]) + _encode_length(len(payload))
    masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
    return header + mask + masked


def _validate_close_payload(payload: bytes) -> None:
    if len(payload) == 1:
        raise WsError("protocol_error", "close payload must be empty or >= 2 bytes")
    if len(payload) >= 2:
        code = struct.unpack("!H", payload[:2])[0]
        if code < 1000 or code >= 5000 or code in (1004, 1005, 1006, 1015):
            raise WsError("protocol_error", f"invalid close code: {code}")


def parse_server_frame(data: object, *, max_bytes: int | None = DEFAULT_MAX_BYTES) -> WsFrame:
    """Parse one unmasked server-to-client frame from the start of ``data``."""

    if isinstance(data, bytearray):
        data = bytes(data)
    if not isinstance(data, bytes):
        raise WsError("protocol_error", "frame data must be bytes")
    if max_bytes is not None and (not _is_int(max_bytes) or max_bytes < 0):
        raise WsError("protocol_error", "max_bytes must be a non-negative integer")
    if len(data) < 2:
        raise WsError("truncated", "incomplete frame header")
    first, second = data[0], data[1]
    fin = bool(first & 0x80)
    rsv = (first >> 4) & 0x07
    if rsv != 0:
        raise WsError("bad_rsv", "RSV bits must be zero")
    opcode = first & 0x0F
    if opcode not in ALL_OPCODES:
        raise WsError("bad_opcode", f"invalid opcode: {opcode:#x}")
    if second & 0x80:
        raise WsError("masked_server_frame", "server frames must not be masked")
    length_marker = second & 0x7F
    offset = 2
    if length_marker == 126:
        if len(data) < offset + 2:
            raise WsError("truncated", "incomplete 16-bit length")
        length = struct.unpack("!H", data[offset : offset + 2])[0]
        offset += 2
        if length < 126:
            raise WsError("non_minimal_length", "length must use minimal encoding")
    elif length_marker == 127:
        if len(data) < offset + 8:
            raise WsError("truncated", "incomplete 64-bit length")
        length = struct.unpack("!Q", data[offset : offset + 8])[0]
        offset += 8
        if length & (1 << 63):
            raise WsError("protocol_error", "64-bit length MSB must be zero")
        if length < 65536:
            raise WsError("non_minimal_length", "length must use minimal encoding")
    else:
        length = length_marker
    if opcode in CONTROL_OPCODES:
        if not fin:
            raise WsError("protocol_error", "control frames must not be fragmented")
        if length > MAX_CONTROL_PAYLOAD:
            raise WsError("protocol_error", "control frame payload exceeds 125 bytes")
    if max_bytes is not None and length > max_bytes:
        raise WsError("oversize", "frame payload exceeds max_bytes")
    if len(data) < offset + length:
        raise WsError("truncated", "incomplete frame payload")
    payload = data[offset : offset + length]
    if opcode == OP_CLOSE:
        _validate_close_payload(payload)
    return WsFrame(fin=fin, opcode=opcode, payload=payload, consumed=offset + length)


class MessageAssembler:
    """Reassemble fragmented data frames; surface control frames immediately."""

    def __init__(self, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        if not _is_int(max_bytes) or max_bytes <= 0:
            raise WsError("protocol_error", "max_bytes must be a positive integer")
        self.max_bytes = max_bytes
        self._fragment_opcode: int | None = None
        self._fragment_chunks: list[bytes] = []
        self._fragment_size = 0

    def feed(self, frame: object) -> list[WsMessage]:
        if not isinstance(frame, WsFrame):
            raise WsError("protocol_error", "frame must be WsFrame")
        opcode = frame.opcode
        if opcode in CONTROL_OPCODES:
            if not frame.fin or len(frame.payload) > MAX_CONTROL_PAYLOAD:
                raise WsError("protocol_error", "invalid control frame")
            if opcode == OP_CLOSE:
                _validate_close_payload(frame.payload)
            kind = {OP_CLOSE: "close", OP_PING: "ping", OP_PONG: "pong"}[opcode]
            return [WsMessage(kind=kind, opcode=opcode, payload=frame.payload)]
        if opcode == OP_CONTINUATION:
            if self._fragment_opcode is None:
                raise WsError("protocol_error", "unexpected continuation frame")
            if self._fragment_size + len(frame.payload) > self.max_bytes:
                raise WsError("oversize", "reassembled message exceeds max_bytes")
            self._fragment_size += len(frame.payload)
            self._fragment_chunks.append(frame.payload)
            if not frame.fin:
                return []
            full = b"".join(self._fragment_chunks)
            message_opcode = self._fragment_opcode
            self._fragment_opcode = None
            self._fragment_chunks = []
            self._fragment_size = 0
            return [self._complete(message_opcode, full)]
        if opcode in (OP_TEXT, OP_BINARY):
            if self._fragment_opcode is not None:
                raise WsError("protocol_error", "new data frame during fragmentation")
            if len(frame.payload) > self.max_bytes:
                raise WsError("oversize", "message exceeds max_bytes")
            if frame.fin:
                return [self._complete(opcode, frame.payload)]
            self._fragment_opcode = opcode
            self._fragment_chunks = [frame.payload]
            self._fragment_size = len(frame.payload)
            return []
        raise WsError("bad_opcode", f"invalid opcode: {opcode!r}")

    def _complete(self, opcode: int, payload: bytes) -> WsMessage:
        if opcode == OP_TEXT:
            try:
                payload.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise WsError("protocol_error", "text message is not valid UTF-8") from exc
            return WsMessage(kind="text", opcode=opcode, payload=payload)
        return WsMessage(kind="binary", opcode=opcode, payload=payload)

    @property
    def fragmenting(self) -> bool:
        return self._fragment_opcode is not None


# --- JSON-RPC 2.0 helpers (Codex app-server messages) ---------------------


def build_initialize_request(
    request_id: int | str = 1,
    *,
    client_name: str = "molt-c1-equivalent",
    client_version: str = "0",
    capabilities: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return codex_adapter.build_initialize_request(
        request_id,
        client_name=client_name,
        client_version=client_version,
        capabilities=capabilities,
    )


def build_initialized_notification() -> dict[str, Any]:
    return codex_adapter.build_initialized_notification()


def build_thread_start_request(
    request_id: int | str, params: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    return codex_adapter.build_thread_start_request(request_id, params)


def build_turn_start_request(
    request_id: int | str, thread_id: str, input_text: str
) -> dict[str, Any]:
    return codex_adapter.build_turn_start_request(request_id, thread_id, input_text)


def build_thread_read_request(
    request_id: int | str, thread_id: str, *, include_turns: bool = True
) -> dict[str, Any]:
    return codex_adapter.build_thread_read_request(
        request_id, thread_id, include_turns=include_turns
    )


@dataclass(frozen=True)
class RpcEvent:
    kind: str
    id: int | str | None = None
    method: str | None = None
    params: Any = None
    result: Any = None
    error: dict[str, Any] | None = None
    raw: bytes | None = None


def _as_codex_error(exc: codex_adapter.RpcProtocolError) -> WsError:
    return WsError(exc.code, exc.message)


def parse_rpc_payload(payload: object) -> RpcEvent:
    """Parse a JSON-RPC 2.0 payload, distinguishing response/notification/request."""

    raw: bytes | None = None
    if isinstance(payload, (bytes, bytearray)):
        raw = bytes(payload)
        try:
            payload = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WsError("malformed_json", "non-utf8 JSON-RPC payload") from exc
    try:
        message = codex_adapter.parse_message(payload)
    except codex_adapter.RpcProtocolError as exc:
        raise _as_codex_error(exc) from exc
    kind = {"response": "response", "notification": "notification", "request": "server_request"}[
        message.kind
    ]
    return RpcEvent(
        kind=kind,
        id=message.id,
        method=message.method,
        params=message.params,
        result=message.result,
        error=message.error,
        raw=raw,
    )


def encode_rpc_message(message: Mapping[str, Any]) -> bytes:
    if not isinstance(message, Mapping):
        raise WsError("malformed_message", "JSON-RPC message must be an object")
    try:
        codex_adapter.parse_message(message)
    except codex_adapter.RpcProtocolError as exc:
        raise _as_codex_error(exc) from exc
    return json.dumps(
        dict(message), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def exchange_via_transport(
    transport: Callable[[bytes], object] | None,
    message: Mapping[str, Any],
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> RpcEvent:
    """Send one JSON-RPC message through an injected byte transport (no retry)."""

    if not _is_int(max_bytes) or max_bytes <= 0:
        raise WsError("protocol_error", "max_bytes must be a positive integer")
    if not isinstance(message, Mapping):
        raise WsError("malformed_message", "JSON-RPC message must be an object")
    try:
        parsed = codex_adapter.parse_message(message)
    except codex_adapter.RpcProtocolError as exc:
        raise _as_codex_error(exc) from exc
    if transport is None:
        raise WsError("blocked", "transport_not_injected")
    if not callable(transport):
        raise WsError("blocked", "transport_not_callable")
    payload = encode_rpc_message(message)
    try:
        reply = transport(payload)
    except TimeoutError as exc:
        raise WsError("timeout", "transport timed out") from exc
    except WsError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail closed on injected transport
        raise WsError("transport_error", f"transport raised {type(exc).__name__}") from exc

    if parsed.kind == "notification":
        if reply is None or reply == b"" or reply == "":
            return RpcEvent(
                kind="notification",
                method=parsed.method,
                params=parsed.params,
            )
        if not isinstance(reply, (bytes, bytearray, str)):
            raise WsError("protocol_error", "transport result must be bytes")
        event = parse_rpc_payload(reply)
        if event.kind == "response":
            raise WsError("unexpected_response", "notification must not receive response")
        return event

    if reply is None:
        raise WsError("missing_response", "transport returned no response")
    if isinstance(reply, str):
        reply = reply.encode("utf-8")
    if not isinstance(reply, (bytes, bytearray)):
        raise WsError("protocol_error", "transport result must be bytes")
    if len(reply) > max_bytes:
        raise WsError("oversize", "response exceeds max_bytes")
    event = parse_rpc_payload(bytes(reply))
    if event.kind != "response":
        raise WsError("unexpected_message", f"expected response, got {event.kind}")
    if event.id != parsed.id:
        raise WsError("id_mismatch", f"response id {event.id!r} does not match {parsed.id!r}")
    if event.error is not None:
        raise WsError(
            "rpc_error",
            str(event.error.get("message", "remote error")),
            rpc_code=event.error.get("code"),
            rpc_data=event.error.get("data"),
        )
    return event


class RpcSession:
    """Correlate responses by id; never auto-retry ``turn/start``."""

    def __init__(self) -> None:
        self._next_id = 1
        self._pending: dict[int | str, str] = {}
        self._used_ids: set[int | str] = set()
        self.events: list[RpcEvent] = []
        self.notifications: list[RpcEvent] = []
        self.server_requests: list[RpcEvent] = []

    def new_request_id(self) -> int:
        request_id = self._next_id
        self._next_id += 1
        return request_id

    def can_retry(self, method: str) -> bool:
        return method not in RETRY_FORBIDDEN_METHODS

    @property
    def pending(self) -> dict[int | str, str]:
        return dict(self._pending)

    def register(self, message: Mapping[str, Any]) -> RpcEvent:
        try:
            parsed = codex_adapter.parse_message(message)
        except codex_adapter.RpcProtocolError as exc:
            raise _as_codex_error(exc) from exc
        if parsed.kind == "request":
            assert parsed.id is not None
            if parsed.id in self._used_ids:
                raise WsError("duplicate_request_id", f"request id {parsed.id!r} reused")
            self._used_ids.add(parsed.id)
            self._pending[parsed.id] = parsed.method or ""
        return RpcEvent(
            kind=parsed.kind,
            id=parsed.id,
            method=parsed.method,
            params=parsed.params,
        )

    def handle_incoming(self, payload: object) -> RpcEvent:
        event = parse_rpc_payload(payload)
        if event.kind == "response":
            if event.id not in self._pending:
                raise WsError("unexpected_response_id", f"unexpected response id {event.id!r}")
            self._pending.pop(event.id)
            self.events.append(event)
            return event
        if event.kind == "notification":
            self.notifications.append(event)
            return event
        self.server_requests.append(event)
        return event

    def send(
        self,
        transport: Callable[[bytes], object] | None,
        message: Mapping[str, Any],
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> RpcEvent:
        """Register, send once and correlate; failures never trigger a resend."""

        parsed = self.register(message)
        try:
            event = exchange_via_transport(transport, message, max_bytes=max_bytes)
        except WsError:
            if parsed.id is not None:
                self._pending.pop(parsed.id, None)
            raise
        if parsed.kind == "request":
            self._pending.pop(event.id, None)
            self.events.append(event)
        return event
