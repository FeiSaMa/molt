"""One loopback HTTP request inside an isolated network namespace."""

import argparse
import re
import socket
import time

from molt.bounded_host import SOCKET, call
from molt.bounded_run import _require


def exchange(conn, path):
    deadline = time.monotonic() + 5
    request = bytearray()
    while b"\r\n\r\n" not in request:
        conn.settimeout(deadline - time.monotonic())
        part = conn.recv(4096)
        _require(part and len(request) + len(part) <= 12288)
        request.extend(part)
    head, body = request.split(b"\r\n\r\n", 1)
    _require(len(head) <= 8192)
    first, *lines = head.split(b"\r\n")
    _require(first == b"POST /chat/completions HTTP/1.1")
    sizes = []
    for line in lines:
        _require(re.fullmatch(rb"[a-zA-Z0-9_-]+:[ -~]*", line))
        key, value = line.lower().split(b":", 1)
        _require(key not in (b"transfer-encoding", b"content-encoding", b"expect"))
        if key == b"content-length":
            sizes.append(value.strip())
    _require(len(sizes) == 1 and re.fullmatch(rb"[1-9][0-9]{0,3}", sizes[0]))
    size = int(sizes[0])
    _require(len(body) <= size <= 4096)
    while len(body) < size:
        conn.settimeout(deadline - time.monotonic())
        part = conn.recv(size - len(body))
        _require(part)
        body.extend(part)
    return call(path, b"D" + body)


def bridge(server, path):
    server.settimeout(60)
    conn, _ = server.accept()
    with conn:
        try:
            stream = exchange(conn, path)
            reply = b"200 OK\r\nContent-Type: text/event-stream\r\n\r\n" + stream
        except Exception:
            reply = b"403 Forbidden\r\nContent-Length: 0\r\n\r\n"
        conn.settimeout(2)
        conn.sendall(b"HTTP/1.0 " + reply)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    with socket.socket() as server:
        server.bind(("127.0.0.1", args.port))
        server.listen(1)
        bridge(server, SOCKET)
