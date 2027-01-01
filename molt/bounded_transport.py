"""Single-use controlled transport. No production connector is installed."""

import http.client
import io
import re
import ssl
from datetime import date
from threading import Lock
from time import monotonic

from molt.bounded_mock import HOST, LocalProvider
from molt.bounded_run import REFERENCE, TARGET, _require
from molt.bounded_wire import completion, from_sse, normalize, to_sse
from molt.core.hash import sha256_bytes


class TransportDisabled(PermissionError):
    pass


class ControlledEgress:
    def __init__(self, *, peer=None, target=TARGET, credential=REFERENCE):
        if peer is None:
            raise TransportDisabled("real egress disabled")
        _require(target == TARGET and credential == REFERENCE)
        _require(type(peer) in (DeepSeekTransport, LocalProvider))
        self._peer = peer
        self._port = peer.server.server_port if type(peer) is LocalProvider else None
        if self._port is not None:
            _require(peer.server.server_address == (HOST, self._port))
        self._lock = Lock()
        self._used = False

    def _send(self, raw, day, proposal, grant, dispatch):
        if type(self._peer) is DeepSeekTransport:
            _require(
                type(proposal) is dict and proposal.get("transport") == "real-explicit"
            )
        with self._lock:
            _require(not self._used)
            self._used = True
        body, wire = normalize(raw, day)
        _require(day == date.today() and wire == proposal["wire"])
        _require(grant["attempt_limit"] == 1)
        _require(grant["grant"] == dispatch and grant["stage"] == "after_provider_attempt")
        _require(tuple(proposal["target"]) == TARGET and proposal["credential_ref"] == REFERENCE)
        if type(self._peer) is DeepSeekTransport:
            return self._peer._exchange(body)
        _require(self._peer.server.server_address == (HOST, self._port))
        _require(self._peer.server.server_port == self._port)
        result = LocalProvider.send(self._peer, body)
        _require(self._peer.observed == [sha256_bytes(body)])
        return result


class DeepSeekTransport:
    """Trusted injection only. Connector returns one direct TCP stream, without TLS."""

    def __init__(self, *, connector=None, credential_provider=None):
        if not callable(connector) or not callable(credential_provider):
            raise TransportDisabled("connector and credential provider required")
        self._connector = connector
        self._credential = credential_provider
        self._lock = Lock()
        self._used = False

    def _exchange(self, body):
        with self._lock:
            _require(not self._used)
            self._used = True
        try:
            return self._request(body)
        except Exception:
            pass
        # Leave the exception handler before raising to discard sensitive context.
        raise TransportDisabled("upstream unavailable or invalid")

    def _request(self, body):
        host = "api.deepseek.com"
        _require(TARGET == (f"https://{host}:443", "POST", "/chat/completions"))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
        _require(context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED)
        deadline = monotonic() + 10

        def remaining():
            seconds = deadline - monotonic()
            if seconds <= 0:
                raise TimeoutError
            return seconds

        with self._connector(host, 443, timeout=remaining()) as sock:
            sock.settimeout(remaining())
            with context.wrap_socket(sock, server_hostname=host) as tls:
                secret = self._credential()
                _require(type(secret) is bytes and re.fullmatch(rb"[A-Za-z0-9_-]{16,256}", secret))
                headers = (
                    b"POST /chat/completions HTTP/1.1\r\nHost: api.deepseek.com:443\r\n"
                    b"Content-Type: application/json\r\nAccept: application/json\r\n"
                    b"Connection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Authorization: Bearer " + secret + b"\r\n\r\n"
                )
                _require(len(headers) + len(body) <= 4096)
                tls.settimeout(remaining())
                tls.sendall(headers + body)
                # A buffered readline can perform many socket reads per timeout.
                data = bytearray()
                while True:
                    tls.settimeout(remaining())
                    part = tls.recv(4096)
                    if not part:
                        break
                    data.extend(part)
                    _require(len(data) <= 65536)
                remaining()
                raw = _read_json(io.BytesIO(data))
                _require(secret not in raw)
                stream = to_sse(raw)
                _require(secret not in stream and from_sse(stream) == completion(raw))
                return raw


def _read_json(source):
    # Bound the entire header section and reject interim responses.
    status = source.readline(8193)
    for _ in range(4):
        if status != b"\r\n":
            break
        status = source.readline(8193)
    _require(re.fullmatch(rb"HTTP/1\.[01] 200 [ -~]*\r\n", status))
    block = bytearray()
    while True:
        line = source.readline(8193 - len(block))
        _require(line.endswith(b"\r\n") and len(block) + len(line) <= 8192)
        block.extend(line)
        if line == b"\r\n":
            break
        _require(re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+:[\t -~]*\r\n", line))
    headers = http.client.parse_headers(io.BytesIO(block))
    _require(not headers.defects)
    _require(not headers.get_all("Content-Encoding"))
    _require(not headers.get_all("Trailer"))
    _require(len(headers.get_all("Content-Type", [])) == 1)
    _require(headers.get_content_type() == "application/json")
    lengths = headers.get_all("Content-Length", [])
    transfer = headers.get_all("Transfer-Encoding", [])
    if transfer:
        _require(status.startswith(b"HTTP/1.1 ") and not lengths)
        _require(len(transfer) == 1 and transfer[0].lower() == "chunked")
        decoded = bytearray()
        while True:
            line = source.readline(11)
            _require(re.fullmatch(rb"[0-9a-fA-F]{1,8}\r\n", line))
            size = int(line, 16)
            _require(len(decoded) + size <= 8192)
            decoded.extend(source.read(size))
            _require(source.read(2) == b"\r\n")
            if not size:
                _require(source.read(1) == b"")
                return bytes(decoded)
    _require(len(lengths) == 1 and re.fullmatch("[1-9][0-9]{0,3}", lengths[0]))
    size = int(lengths[0])
    _require(size <= 8192)
    raw = source.read(size)
    _require(len(raw) == size and source.read(1) == b"")
    return raw
