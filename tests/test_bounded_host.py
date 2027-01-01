import http.client
import os
import socket
import tempfile
from pathlib import Path
from threading import Thread

import pytest

from molt import bounded_host as host
from molt.bounded_wire import decode, from_sse
from scripts.bounded_bridge import bridge


def test_service(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    uid = os.getuid()
    with pytest.raises(ValueError):
        host.Host(tmp_path, sandbox=uid, reviewer=uid, keeper=uid)
    roles = dict(sandbox=uid + 1, reviewer=uid + 2, keeper=uid + 1)
    service = host.Host(tmp_path, **roles)
    actual = host.peer_uid
    identity = uid

    def credentials(conn):
        assert actual(conn) == uid
        return identity

    monkeypatch.setattr(host, "peer_uid", credentials)
    vault = tmp_path / "vault"
    vault.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir="/tmp") as runtime:
        path = Path(runtime) / "control"
        with host.listen(path) as server:

            def rpc(frame):
                worker = Thread(target=service.serve_one, args=(server,), daemon=True)
                worker.start()
                try:
                    return host.call(path, frame)
                finally:
                    worker.join(6)
                    assert not worker.is_alive()

            with pytest.raises((ValueError, OSError)):
                rpc(b"P")
            identity = roles["sandbox"]
            plan = decode(rpc(b"P"))
            approval = b"A" + plan["confirm"].encode()
            with pytest.raises(ValueError):
                rpc(approval)
            identity = roles["reviewer"]
            assert decode(rpc(b"V")) == plan
            with pytest.raises(ValueError):
                rpc(b"Awrong")
            assert rpc(approval) == b"ok"
            identity = roles["sandbox"]
            with pytest.raises(ValueError):
                rpc(b"D" + service.raw)
            service = host.Host(tmp_path, **roles, mock=True)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
                worker = Thread(target=service.serve_one, args=(server,), daemon=True)
                worker.start()
                proxy = Thread(target=bridge, args=(listener, path), daemon=True)
                proxy.start()
                client = http.client.HTTPConnection(*listener.getsockname(), timeout=6)
                client.request("POST", "/chat/completions", service.raw)
                response = client.getresponse()
                assert response.status == 200
                assert from_sse(response.read())[0] == b"[-1,0,2,4,4]"
                client.close()
                proxy.join(6)
                worker.join(6)
            assert len(service.observed) == 1
            service = host.Host(tmp_path, **roles, mock=True)
            for frame in (b"R", b"D" + service.raw):
                with pytest.raises(ValueError):
                    rpc(frame)
            identity = roles["reviewer"]
            assert rpc(b"R") == b"ok"
            identity = roles["keeper"]
            worker = Thread(target=service.serve_one, args=(server,), daemon=True)
            worker.start()
            anchor = host.collect(path, vault)
            worker.join(6)
            assert (vault / (anchor + ".review")).exists()
            assert (
                host.custody.verify_copy(vault / anchor, anchor)["status"] == "synthetic_verified"
            )


def test_unknown(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    uid = os.getuid()
    roles = dict(sandbox=uid + 1, reviewer=uid + 2, keeper=uid + 1, mock=True)
    service = host.Host(tmp_path, **roles)
    plan = decode(service.handle(uid + 1, b"P"))
    service.handle(uid + 2, b"A" + plan["confirm"].encode())
    provider = host.LocalProvider

    def disconnect(body, fixture, mode):
        return provider(body, fixture, "close")

    monkeypatch.setattr(host, "LocalProvider", disconnect)
    with pytest.raises((OSError, ValueError, http.client.HTTPException)):
        service.handle(uid + 1, b"D" + service.raw)
    assert len(service.observed) == 1
    restarted = host.Host(tmp_path, **roles)
    with pytest.raises(ValueError):
        restarted.handle(uid + 1, b"D" + service.raw)
    manifest = decode(restarted.handle(uid + 1, b"E"), limit=host.custody.LIMIT)
    assert manifest["status"] == "unknown" and manifest["retained_fen"] == 100


@pytest.mark.parametrize("frame", [b"", b"\0\0\0\x01xx", b"\0\0\0\x02x", b"\0\0\x10\x02"])
def test_bad_frame(frame):
    left, right = socket.socketpair()
    with left, right, pytest.raises(ValueError):
        left.sendall(frame)
        left.shutdown(socket.SHUT_WR)
        host.receive(right, 4097)


def test_setup():
    script = Path("scripts/bounded_host_setup.sh").read_text()
    assert "[[ $EUID == 0 ]]" in script and "apply=false" in script
    for item in (
        "NoNewPrivileges=yes",
        "PrivateNetwork=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "User=molt-egress",
        "MOLT_REAL_TRANSPORT=disabled",
        'install -d -o "$owner" -m 0700',
        "PrivateTmp=yes",
    ):
        assert item in script
    assert "systemctl start" not in script and "systemctl enable" not in script


@pytest.mark.parametrize(
    "bad",
    [
        b"GET /chat/completions HTTP/1.1\r\nContent-Length: 1",
        b"POST /chat/completions?x HTTP/1.1\r\nContent-Length: 1",
        b"POST /chat/completions HTTP/1.1\r\nContent-Length: 4097",
        b"POST /chat/completions HTTP/1.1\r\nContent-Length: 1\r\nContent-Length: 1",
        b"POST /chat/completions HTTP/1.1\r\nContent-Length: 1\r\nTransfer-Encoding: chunked",
    ],
)
def test_bridge_refusal(bad):
    from scripts.bounded_bridge import exchange

    left, right = socket.socketpair()
    with left, right, pytest.raises(ValueError):
        left.sendall(bad + b"\r\n\r\nx")
        exchange(right, None)
