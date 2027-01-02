"""Linux single-root service. One frame per half-closed stream."""

import os
import socket
import stat
import struct
import time
import uuid
from datetime import UTC, date, datetime, timedelta

from molt import bounded_custody as custody
from molt import bounded_gate as gate
from molt.bounded_mock import LocalProvider
from molt.bounded_run import INPUT, _encode, _private, _require
from molt.bounded_transport import TransportDisabled
from molt.bounded_wire import decode, normalize, to_sse
from molt.offline_actions import _create
from scripts.bounded_approve import FIX, confirm, expected, preview

SOCKET = "/run/molt-egress/control"


def receive(sock, limit, *, timeout=5):
    deadline = time.monotonic() + timeout
    data = bytearray()
    while True:
        sock.settimeout(deadline - time.monotonic())
        part = sock.recv(8192)
        if not part:
            break
        data.extend(part)
        if len(data) >= 4:
            size = int.from_bytes(data[:4], "big")
            _require(0 < size <= limit and len(data) <= size + 4)
    _require(len(data) > 4 and len(data) == size + 4)
    return bytes(data[4:])


def send(sock, data):
    sock.settimeout(5)
    sock.sendall(struct.pack("!I", len(data)) + data)
    sock.shutdown(socket.SHUT_WR)


def call(path, request):
    _require(0 < len(request) <= 4097)
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(5)
        client.connect(str(path))
        send(client, request)
        reply = receive(client, custody.LIMIT + 8192, timeout=15)
        _require(reply.startswith(b"+"))
        return reply[1:]


def peer_uid(conn):
    return struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


class Host:
    def __init__(self, base, *, sandbox, reviewer, keeper, mock=False, production=None):
        _private(base)
        _require(len({os.getuid(), sandbox, reviewer}) == 3)
        _require(keeper != os.getuid())
        self.roles = {
            b"P": sandbox,
            b"D": sandbox,
            b"A": reviewer,
            b"R": reviewer,
            b"V": reviewer,
            b"E": keeper,
        }
        self.base = base
        self.root = base / "run"
        _require(production is None or not mock)
        self.production = production
        self.mock = mock is True
        self.fixture = (FIX / "completion.json").read_bytes() if production is None else None
        self.observed = []
        identity = base / "identity"
        if not identity.exists():
            self.root.mkdir(mode=0o700)
            snap = self.root / "snapshot"
            snap.mkdir(mode=0o700)
            (snap / "input.json").write_bytes(INPUT)
            if production is not None:
                _create(self.root / "production", True)
            _create(
                identity,
                dict(
                    day=date.today().isoformat(),
                    key=uuid.uuid4().hex,
                    roles=[sandbox, reviewer, keeper],
                ),
            )
        state = decode(identity.read_bytes())
        _require(state["roles"] == [sandbox, reviewer, keeper])
        _require((self.root / "production").exists() == (production is not None))
        self.day = date.fromisoformat(state["day"])
        self.key = state["key"]
        self.raw = expected(self.day)
        if (base / "observed").exists():
            self.observed = decode((base / "observed").read_bytes())

    def handle(self, uid, frame):
        op, data = frame[:1], frame[1:]
        _require(self.roles[op] == uid)
        args = self.root, self.raw, self.day, self.key
        if op == b"D":
            if not self.mock and self.production is None:
                raise TransportDisabled("transport_disabled")
            _require(data == self.raw and date.today() == self.day)
            gate._approval(*args)
            _require(not (self.base / "observed").exists())
            if self.production is not None:
                start = time.monotonic()
                try:
                    gate.dispatch(*args, None, transport=self.production)
                except Exception:
                    self.observed = dict(
                        elapsed_ms=int((time.monotonic() - start) * 1000),
                        http=self.production.http_status,
                    )
                    rejection = self.production.rejection
                    if rejection is not None:
                        self.observed.update(
                            rejection_reason=rejection["reason"],
                            validator_version=rejection["validator_version"],
                            rejected_response_retained=(self.root / "response-rejected").exists(),
                        )
                    if rejection is not None or os.path.lexists(
                        self.root / gate.SLOT / "after_provider_attempt"
                    ):
                        _create(self.base / "observed", self.observed)
                    raise
                else:
                    self.observed = dict(
                        elapsed_ms=int((time.monotonic() - start) * 1000),
                        http=self.production.http_status,
                    )
                    rejection = self.production.rejection
                    if rejection is not None:
                        self.observed.update(
                            rejection_reason=rejection["reason"],
                            validator_version=rejection["validator_version"],
                            rejected_response_retained=(self.root / "response-rejected").exists(),
                        )
                    _create(self.base / "observed", self.observed)
                return to_sse(gate.stored_response(self.root))
            peer = LocalProvider(normalize(data, self.day)[0], self.fixture, "normal")
            try:
                try:
                    gate.dispatch(*args, self.fixture, mock=peer)
                except Exception:
                    self.observed = peer.observed
                    if os.path.lexists(self.root / gate.SLOT / "after_provider_attempt"):
                        _create(self.base / "observed", self.observed)
                    raise
                else:
                    self.observed = peer.observed
                    _create(self.base / "observed", self.observed)
            finally:
                peer.close()
            return to_sse(self.fixture)
        if op == b"A":
            if data.startswith(b"{"):
                request = decode(data, limit=4096)
                _require(
                    type(request) is dict
                    and set(request) == {"confirm", "window"}
                    and isinstance(request["confirm"], str)
                )
                confirm(
                    self.root,
                    self.day,
                    self.key,
                    "reviewer",
                    request["confirm"],
                    window=request["window"],
                )
            else:
                confirm(self.root, self.day, self.key, "reviewer", data.decode("ascii"))
        else:
            if op in (b"P", b"V"):
                window = None
                if data:
                    request = decode(data, limit=4096)
                    _require(type(request) is dict and set(request) == {"window"})
                    window = gate.normalize_window(request["window"])
                return _encode(preview(self.root, self.day, self.key, "reviewer", window))
            _require(not data)
            if op == b"R":
                gate.revoke(*args, actor="reviewer", reason="stop")
            elif op == b"E":
                if self.production is not None:
                    _require((self.root / "revoked").exists())
                path = self.base / ("final" if (self.root / "revoked").exists() else "manifest")
                if not path.exists():
                    custody.export(*args, self.fixture, self.observed, path)
                return path.read_bytes()
        return b"ok"

    def serve_one(self, server):
        conn, _ = server.accept()
        with conn:
            try:
                uid = peer_uid(conn)
                _require(uid in self.roles.values())
                result = self.handle(uid, receive(conn, 4097))
            except Exception:
                result = None
            try:
                send(conn, b"-" if result is None else b"+" + result)
            except OSError:
                pass


def listen(path):
    directory = path.parent
    info = directory.stat()
    _require(directory.resolve() == directory and info.st_uid == os.getuid())
    _require(stat.S_IMODE(info.st_mode) in (0o700, 0o710))
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    path.chmod(0o660)
    server.listen(4)
    return server


def collect(path, vault):
    _private(vault)
    data = call(path, b"E")
    anchor = custody.sha256_bytes(data)
    target = vault / anchor
    if not target.exists():
        with target.open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
    custody.verify_copy(target, anchor)
    marker = vault / (anchor + ".review")
    if not marker.exists():
        _create(
            marker, dict(anchor=anchor, review=(datetime.now(UTC) + timedelta(days=30)).isoformat())
        )
    return anchor
