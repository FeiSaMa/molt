"""Single-use synthetic loopback peer. No configurable address or client credentials."""

import http.client
import json
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread

from molt.bounded_run import _require
from molt.core.hash import sha256_bytes

HOST = "127.0.0.1"


class LocalProvider:
    def __init__(self, expected, fixture, mode):
        self.observed = []
        self.used = False
        self.lock = Lock()

        class Peer(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(handler):
                handler.connection.settimeout(2)
                size = int(handler.headers["Content-Length"])
                _require(0 < size <= 4096)
                data = handler.rfile.read(size)
                self.observed.append(sha256_bytes(data))
                if (
                    data != expected
                    or handler.path != "/chat/completions"
                    or len(self.observed) != 1
                ):
                    handler.send_error(403)
                    return
                if mode == "close":
                    return
                if mode == "timeout":
                    time.sleep(3)
                    return
                if mode.startswith("error"):
                    handler.send_error(int(mode[5:]))
                    return
                if mode == "redirect":
                    handler.send_response(307)
                    handler.send_header("Location", "http://127.0.0.1:1/")
                    handler.end_headers()
                    return
                body = fixture
                if mode in ("wrong_model", "missing_usage", "bad_answer"):
                    obj = json.loads(fixture)
                    if mode == "wrong_model":
                        obj["model"] = "unexpected"
                    if mode == "missing_usage":
                        del obj["usage"]
                    if mode == "bad_answer":
                        obj["choices"][0]["message"]["content"] = "[]"
                    body = json.dumps(obj).encode()
                if mode == "invalid_json":
                    body = b"{"
                handler.send_response(200)
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                handler.wfile.write(body[:-1] if mode == "truncated" else body)

        self.server = ThreadingHTTPServer((HOST, 0), Peer)
        Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def send(self, data, *, check_window=None, deadline=None):
        with self.lock:
            _require(not self.used and type(data) is bytes and len(data) <= 4096)
            self.used = True
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            timeout = 2
            if deadline is not None:
                timeout = max(0.001, min(timeout, deadline - time.monotonic()))
            sock.settimeout(timeout)
            sock.connect((HOST, self.server.server_port))
            if check_window is not None:
                check_window()
            sock.sendall(
                b"POST /chat/completions HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: "
                + str(len(data)).encode()
                + b"\r\n\r\n"
                + data
            )
            with http.client.HTTPResponse(sock) as response:
                response.begin()
                _require(
                    response.status == 200
                    and response.length is not None
                    and 0 < response.length <= 8192
                )
                body = response.read()
                _require(self.observed == [sha256_bytes(data)])
                return body
