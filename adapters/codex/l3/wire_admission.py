"""F03 HTTP entity evidence; admission and custody remain outer-operator gates."""

import http.client
import re
from hashlib import sha256

LIMIT = 1024 * 1024
HEADER_LIMIT = 16 * 1024
CHANNEL_LIMIT = 16 * LIMIT
TARGET = "/v1/responses"

# Do not retain unknown header values (including credential-bearing traffic).
HEADERS = frozenset("""
accept accept-encoding cache-control connection content-encoding content-length content-type
date host originator server transfer-encoding user-agent x-request-id
""".split())


class WireError(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise WireError(code)


def envelope(version, headers, *, method=None, target=None, status=None):
    pairs = []
    size = 0
    for name, value in headers:
        require(name.lower() in HEADERS and re.fullmatch(r"[ -~]*", value), "unreviewed_header")
        size += len(name) + len(value) + 4
        require(size <= HEADER_LIMIT, "header_limit")
        pairs.append([name, value])
    return dict(version=version, method=method, target=target, status=status, headers=pairs)


def values(meta, name):
    return [value for key, value in meta["headers"] if key.lower() == name]


def framing(meta, *, ingress):
    require(meta["version"] in ("HTTP/1.0", "HTTP/1.1"), "http_version")
    length, coding, transfer = (values(meta, k) for k in ("content-length", "content-encoding", "transfer-encoding"))
    require(not coding or list(map(str.lower, coding)) == ["identity"], "content_encoding")
    require(not transfer or (not ingress and not length and meta["version"] == "HTTP/1.1"
                             and list(map(str.lower, transfer)) == ["chunked"]), "transfer_encoding")
    if length:
        require(len(length) == 1 and re.fullmatch(r"[0-9]{1,7}", length[0]), "content_length")
        require((size := int(length[0])) <= LIMIT, "body_limit")
        return "length", size
    require(not ingress, "content_length")
    return ("chunked" if transfer else "close"), None


def ingress_fields(meta):
    require(values(meta, "content-type") == ["application/json"], "content_type")
    require(len(hosts := values(meta, "host")) == 1 and re.fullmatch(r"127\.0\.0\.1:[0-9]{1,5}", hosts[0])
            and 0 < int(hosts[0].split(":")[1]) <= 65535, "ingress_host")
    require(list(map(str.lower, values(meta, "connection"))) in ([], ["close"], ["keep-alive"]), "ingress_connection")


def replay_packet(reviewed, body, digest, *, port=None):
    """Build a replay from an independently reviewed envelope and original octets."""
    meta = envelope(reviewed["version"], reviewed["headers"], method=reviewed["method"],
                    target=reviewed["target"], status=reviewed["status"])
    _, size = framing(meta, ingress=True)
    require(meta["method"] == "POST" and meta["target"] == TARGET and meta["status"] is None
            and size == len(body) and size > 0 and sha256(body).hexdigest() == digest, "replay_entity")
    ingress_fields(meta)
    require(port is None or type(port) is int and 0 < port <= 65535, "replay_host")
    fields = "".join(f"{k}: {f'127.0.0.1:{port}' if port and k.lower() == 'host' else v}\r\n"
                     for k, v in meta["headers"])
    return f"POST {TARGET} {meta['version']}\r\n{fields}\r\n".encode("ascii") + body


class WireResponse(http.client.HTTPResponse):
    def _read_status(self):
        version, status, reason = super()._read_status()
        self.wire_version = version
        require(status != 100, "interim_response")
        return version, status, reason


def receive_entity(reader, mode, size):
    """Return bounded original entity bytes and framing outcome, including partials."""
    data = bytearray()

    def take(count):
        while count:
            chunk = reader.read1(min(count, 65536))
            if not chunk:
                return False
            data.extend(chunk)
            count -= len(chunk)
        return True

    try:
        if mode == "length":
            end = "complete" if take(size) else "eof"
        elif mode == "close":
            end = "overflow" if take(LIMIT + 1) else "close_eof"
        else:
            while True:
                line = reader.readline(16)
                if not line.endswith(b"\r\n") or not re.fullmatch(rb"[0-9a-fA-F]{1,8}\r\n", line):
                    end = "eof" if len(line) < 16 and not line.endswith(b"\n") else "invalid_chunk"
                    break
                count = int(line, 16)
                if count == 0:
                    trailer = reader.read(2)
                    end = "complete" if trailer == b"\r\n" else "eof" if len(trailer) < 2 else "invalid_chunk"
                    break
                if count > LIMIT - len(data):
                    end = "overflow"
                    break
                if not take(count):
                    end = "eof"
                    break
                separator = reader.read(2)
                if separator != b"\r\n":
                    end = "eof" if len(separator) < 2 else "invalid_chunk"
                    break
    except OSError:
        end = "read_error"
    return (b"" if end == "overflow" else bytes(data)), end


class Capture:
    """One bounded append-only stream; caller supplies the write-only role channel."""

    def __init__(self, write, encode):
        self.write, self.encode, self.total = write, encode, 0

    def __call__(self, stage, meta, body, end):
        require(len(body) <= LIMIT, "capture_limit")
        entry = self.encode(dict(stage=stage, envelope=meta, end=end, size=len(body), sha256=sha256(body).hexdigest())) + b"\n"
        require(self.total + len(entry) + len(body) <= CHANNEL_LIMIT, "capture_limit")
        try:
            record = entry + body
            require(self.write(record) == len(record), "capture_failed")
        except OSError:
            raise WireError("capture_failed") from None
        self.total += len(record)
