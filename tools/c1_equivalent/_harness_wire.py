"""Bounded public startup probes shared by the two harness diagnostics."""

from __future__ import annotations

import base64
import json
import math
import os
import socket
from typing import Any

from . import http_transport as http
from . import ws_transport as ws

HOST = "127.0.0.1"


class WireError(ValueError):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


class WireProbe:
    wire_limit = 1024 * 1024
    error_type = WireError

    def __init__(self, port: int) -> None:
        self.port = port
        self.evidence: dict[str, bytes | bytearray] = {}

    def check(self) -> float:
        raise NotImplementedError

    def connect(self) -> socket.socket:
        return socket.create_connection((HOST, self.port), timeout=self.check())

    def send(self, sock: socket.socket, data: bytes, sent: bytearray) -> None:
        if len(sent) + len(data) > self.wire_limit:
            raise self.error_type("wire_limit_exceeded")
        while data:
            sock.settimeout(self.check())
            try:
                count = sock.send(data)
            except TimeoutError:
                continue
            if not count:
                raise self.error_type("socket_send_closed")
            sent.extend(data[:count])
            data = data[count:]

    def read(self, sock: socket.socket, received: bytearray) -> bytes:
        while True:
            sock.settimeout(self.check())
            try:
                data = sock.recv(min(8192, self.wire_limit - len(received) + 1))
            except TimeoutError:
                continue
            remaining = self.wire_limit - len(received)
            received.extend(data[:remaining])
            if len(data) > remaining:
                raise self.error_type("wire_limit_exceeded")
            return data

    def capture(self, name: str) -> tuple[bytearray, bytearray]:
        sent, received = bytearray(), bytearray()
        self.evidence[f"{name}.tx.bin"] = sent
        self.evidence[f"{name}.rx.bin"] = received
        return sent, received

    def http_exchange(self, request: http.HttpRequest, name: str) -> http.HttpResponse:
        sent, received = self.capture(name)
        with self.connect() as sock:
            self.send(sock, http.serialize_request(request), sent)
            # The serializer requests Connection: close. Complete framed replies
            # can be parsed before EOF even if the server leaves the socket open.
            while self.read(sock, received):
                try:
                    response = http.parse_response_bytes(received, max_bytes=self.wire_limit)
                except http.HttpError as exc:
                    if exc.code == "truncated" or exc.message == "response without framing":
                        continue
                    raise
                break
            else:
                try:
                    response = http.parse_response_bytes(received, max_bytes=self.wire_limit)
                except http.HttpError as exc:
                    if exc.message != "response without framing":
                        raise
                    # EOF delimits this reply. Preserve the original wire bytes.
                    headers, _, body = received.partition(b"\r\n\r\n")
                    length = f"\r\nContent-Length: {len(body)}\r\n\r\n".encode("ascii")
                    response = http.parse_response_bytes(
                        headers + length + body, max_bytes=self.wire_limit
                    )
        self.evidence[f"{name}.body.bin"] = response.body
        return response

    def http_get(self, path: str, name: str) -> dict[str, Any]:
        request = http.HttpRequest(
            "GET", path, (("Host", f"{HOST}:{self.port}"), ("Connection", "close"))
        )
        response = self.http_exchange(request, name)
        if response.status < 200:
            raise self.error_type("unexpected_http_informational_response", str(response.status))
        return {"path": path, "status": response.status, "body_ref": f"raw/{name}.body.bin"}

    def initialize(self, result: dict[str, Any]) -> None:
        sent, received = self.capture("ws")
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        with self.connect() as sock:
            self.send(sock, ws.build_handshake_request(HOST, self.port, "/", key), sent)
            while True:
                if not self.read(sock, received):
                    raise self.error_type("websocket_handshake_eof")
                try:
                    handshake = ws.verify_handshake_response(received, key)
                except ws.WsError as exc:
                    if exc.code == "truncated":
                        continue
                    raise
                break
            result["websocket_handshake_status"] = handshake.status
            payload = ws.encode_rpc_message(ws.build_initialize_request(1))
            self.send(sock, ws.encode_client_frame(ws.OP_TEXT, payload), sent)
            pending = bytearray(handshake.remaining)
            assembler = ws.MessageAssembler(max_bytes=self.wire_limit)
            while True:
                self.check()
                try:
                    frame = ws.parse_server_frame(pending, max_bytes=self.wire_limit)
                except ws.WsError as exc:
                    if exc.code != "truncated":
                        raise
                    if not (chunk := self.read(sock, received)):
                        raise self.error_type("websocket_response_eof") from exc
                    pending.extend(chunk)
                    continue
                del pending[: frame.consumed]
                for message in assembler.feed(frame):
                    if message.kind == "ping":
                        self.send(sock, ws.encode_client_frame(ws.OP_PONG, message.payload), sent)
                    elif message.kind == "text":
                        self.evidence["ws.message.bin"] = message.payload
                        event = ws.parse_rpc_payload(_strict_json(message.payload))
                        if event.kind == "notification":
                            continue
                        if event.kind != "response" or type(event.id) is not int or event.id != 1:
                            raise self.error_type("unexpected_websocket_rpc_event", event.kind)
                        result["initialize"] = {
                            "id": event.id,
                            "result": event.result,
                            "error": event.error,
                        }
                        if event.error is not None:
                            raise self.error_type("initialize_rpc_error")
                        return
                    elif message.kind != "pong":
                        raise self.error_type("unexpected_websocket_message", message.kind)


def _strict_json(payload: bytes) -> object:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def finite(value: str) -> float:
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("non-finite JSON number")
        return parsed

    return json.loads(
        payload.decode("utf-8"), object_pairs_hook=unique, parse_constant=finite, parse_float=finite
    )
