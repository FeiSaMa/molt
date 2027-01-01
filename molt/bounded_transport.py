"""Closed production boundary. Only a pinned fixture or a local synthetic peer."""

from datetime import date
from threading import Lock

from molt.bounded_mock import HOST, LocalProvider
from molt.bounded_run import REFERENCE, TARGET, _require
from molt.bounded_wire import normalize
from molt.core.hash import sha256_bytes


class TransportDisabled(PermissionError):
    pass


class ControlledEgress:
    def __init__(self, *, peer=None, target=TARGET, credential=REFERENCE):
        if peer is None:
            raise TransportDisabled("real egress disabled")
        _require(type(peer) is LocalProvider and target == TARGET and credential == REFERENCE)
        _require(peer.server.server_address == (HOST, peer.server.server_port))
        self._peer = peer
        self._port = peer.server.server_port
        self._lock = Lock()
        self._used = False

    def _send(self, raw, day, proposal, grant, dispatch):
        with self._lock:
            _require(not self._used)
            self._used = True
        body, wire = normalize(raw, day)
        _require(day == date.today() and wire == proposal["wire"])
        _require(self._peer.server.server_address == (HOST, self._port))
        _require(self._peer.server.server_port == self._port)
        _require(grant["attempt_limit"] == 1)
        _require(grant["grant"] == dispatch and grant["stage"] == "after_provider_attempt")
        result = LocalProvider.send(self._peer, body)
        _require(self._peer.observed == [sha256_bytes(body)])
        return result
