"""Single-use controlled transport. Production requires explicit construction."""

import http.client
import io
import os
import re
import socket
import ssl
import stat
from datetime import date
from ipaddress import IPv4Address
from threading import Lock
from time import monotonic

from molt.bounded_mock import HOST, LocalProvider
from molt.bounded_run import REFERENCE, TARGET, _encode, _require
from molt.bounded_wire import completion, decode, from_sse, normalize, to_sse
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

    @property
    def production(self):
        return type(self._peer) is DeepSeekTransport

    @property
    def http_status(self):
        return self._peer.http_status if self.production else "unknown"

    def _send(self, raw, day, proposal, grant, dispatch):
        if type(self._peer) is DeepSeekTransport:
            _require(type(proposal) is dict and proposal.get("transport") == "real-explicit")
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
        self.http_status = "unknown"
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
        # Validate the protected credential before any socket/TLS attempt.
        secret = self._credential()
        _require(type(secret) is bytes and re.fullmatch(rb"[A-Za-z0-9_-]{16,256}", secret))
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
                headers = (
                    b"POST /chat/completions HTTP/1.1\r\nHost: api.deepseek.com:443\r\n"
                    b"Content-Type: application/json\r\nAccept: application/json\r\n"
                    b"Connection: close\r\nContent-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Authorization: Bearer " + secret + b"\r\n\r\n"
                )
                _require(len(headers) + len(body) <= 4096 and secret not in body)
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
                status = re.match(rb"(?:\r\n){0,4}HTTP/1\.[01] ([1-5][0-9]{2}) ", data)
                if status:
                    self.http_status = int(status[1])
                raw = _read_json(io.BytesIO(data))
                _require(len(raw) <= 4096 and secret not in raw)
                _require(secret not in _encode(decode(raw)))
                stream = to_sse(raw)
                _require(
                    len(stream) <= 4096
                    and secret not in stream
                    and from_sse(stream) == completion(raw)
                )
                remaining()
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


def credential_stat_ok(info, uid):
    """Accept systemd LoadCredential ACL form (root 0440/0400) or service-owned file."""
    if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1):
        return False
    if info.st_uid == uid:
        return stat.S_IMODE(info.st_mode) in (0o400, 0o600)
    # systemd writes root-owned 0400 and applies ACL_READ (mode 0440 on ACL fs).
    return info.st_uid == 0 and stat.S_IMODE(info.st_mode) in (0o400, 0o440)


def credential_dir_ok(info, uid):
    return info.st_uid in (0, uid) and info.st_mode & 0o022 == 0


def credential(directory):
    _require(directory.startswith("/") and os.path.realpath(directory) == directory)
    info = os.stat(directory)
    _require(credential_dir_ok(info, os.getuid()))
    with os.fdopen(
        os.open(os.path.join(directory, "provider"), os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY),
        "rb",
    ) as stream:
        info = os.fstat(stream.fileno())
        _require(credential_stat_ok(info, os.getuid()))
        value = stream.read(257)
        _require(re.fullmatch(rb"[A-Za-z0-9_-]{16,256}", value))
        return value


def pinned_address(address):
    ip = IPv4Address(address)
    _require(ip.is_global and not ip.is_multicast and not ip.is_reserved)
    return str(ip)


def production(address, directory):
    ip = pinned_address(address)

    def connect(host, port, *, timeout):
        _require((host, port) == ("api.deepseek.com", 443))
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(timeout)
            sock.connect((ip, 443))
            return sock
        except BaseException:
            sock.close()
            raise

    return ControlledEgress(
        peer=DeepSeekTransport(connector=connect, credential_provider=lambda: credential(directory))
    )
