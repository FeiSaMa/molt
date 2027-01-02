import io
import json
import ssl
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from molt import bounded_gate as gate
from molt import bounded_transport as transport
from molt.bounded_wire import INPUT, normalize
from scripts import bounded_host_preflight as host
from scripts.bounded_approve import FIX, expected

SECRET = b"synthetic-token-123456"
RAW = expected(date.today())
BODY, WIRE = normalize(RAW, date.today())
RESULT = (FIX / "completion.json").read_bytes()


def test_closed():
    with pytest.raises(transport.TransportDisabled):
        transport.DeepSeekTransport()
    with pytest.raises(transport.TransportDisabled):
        transport.ControlledEgress()


@pytest.fixture
def link(monkeypatch):
    connector = MagicMock()
    sock = connector.return_value.__enter__.return_value

    sock.__enter__.return_value = sock

    def wrap(context, stream, server_hostname):
        assert stream is sock and server_hostname == "api.deepseek.com"
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        return sock

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", wrap)
    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", lambda *a, **kw: None)
    provider = MagicMock(return_value=SECRET)
    peer = transport.DeepSeekTransport(connector=connector, credential_provider=provider)
    return transport.ControlledEgress(peer=peer), connector, sock, provider


def reply(sock, data=RESULT, status=200):
    head = f"HTTP/1.1 {status} test\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n".encode()
    sock.recv.side_effect = [head + data, b""]


def test_synthetic_approval_cannot_trigger_real_connector(tmp_path, link, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://invalid.invalid")
    channel, connector, sock, provider = link
    reply(sock)
    tmp_path.chmod(0o700)
    (tmp_path / "snapshot").mkdir()
    (tmp_path / "snapshot/input.json").write_bytes(INPUT)
    day = date.today()
    key = gate.approve(
        tmp_path,
        RAW,
        day,
        reviewer="reviewer",
        decision="approve",
        reviewed=gate.proposal(tmp_path, RAW, day),
    )
    with pytest.raises(ValueError):
        gate.dispatch(tmp_path, RAW, day, key, RESULT, transport=channel)
    connector.assert_not_called()
    provider.assert_not_called()
    assert not (tmp_path / gate.SLOT / "after_response").exists()
    assert not (tmp_path / gate.SLOT / "after_receipt").exists()


def test_exchange(tmp_path, link, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://invalid.invalid")
    channel, connector, sock, provider = link
    reply(sock)
    proposal = dict(
        wire=WIRE,
        target=list(transport.TARGET),
        credential_ref=transport.REFERENCE,
        transport="real-explicit",
    )
    grant = dict(attempt_limit=1, grant="x", stage="after_provider_attempt")
    assert channel._send(RAW, date.today(), proposal, grant, "x") == RESULT
    with pytest.raises(ValueError):
        channel._send(RAW, date.today(), proposal, grant, "x")
    connector.assert_called_once()
    assert connector.call_args.args == ("api.deepseek.com", 443)
    assert 0 < connector.call_args.kwargs["timeout"] <= 10
    provider.assert_called_once_with()
    timeouts = [call.args[0] for call in sock.settimeout.call_args_list]
    assert len(timeouts) >= 4 and 0 < min(timeouts) <= max(timeouts) <= 10
    assert timeouts == sorted(timeouts, reverse=True)
    sock.sendall.assert_called_once()
    request = sock.sendall.call_args.args[0]
    head, body = request.split(b"\r\n\r\n")
    assert body == BODY and SECRET not in body and len(request) <= 4096
    assert head.split(b"\r\n") == [
        b"POST /chat/completions HTTP/1.1",
        b"Host: api.deepseek.com:443",
        b"Content-Type: application/json",
        b"Accept: application/json",
        b"Connection: close",
        b"Content-Length: " + str(len(body)).encode(),
        b"Authorization: Bearer " + SECRET,
    ]
    assert all(SECRET not in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())


@pytest.mark.parametrize(
    "fault",
    [
        301,
        429,
        500,
        "timeout",
        "short",
        "json",
        "model",
        "usage",
        "answer",
        "large",
        "echo",
        None,
        42,
        b"",
        b"x" * 257,
        b"x\r\n" * 12,
    ],
)
def test_closed_failure(link, fault):
    channel, connector, sock, provider = link
    if isinstance(fault, int) and fault >= 300:
        reply(sock, status=fault)
    elif fault == "timeout":
        sock.sendall.side_effect = TimeoutError(SECRET)
    elif fault == "short":
        reply(sock)
        sock.recv.side_effect = [b"HTTP/1.1 200 OK\r\n"]
    elif fault in ("usage", "model", "answer"):
        obj = json.loads(RESULT)
        if fault == "answer":
            obj["choices"][0]["message"]["content"] = "[]"
        else:
            del obj[fault]
        reply(sock, json.dumps(obj).encode())
    elif fault in ("large", "json", "echo"):
        reply(
            sock,
            {"json": b"{", "large": b"x" * 8193, "echo": RESULT.replace(b"synthetic-1", SECRET)}[
                fault
            ],
        )
    else:
        provider.return_value = fault
        reply(sock)
    proposal = dict(
        wire=WIRE,
        target=list(transport.TARGET),
        credential_ref=transport.REFERENCE,
        transport="real-explicit",
    )
    grant = dict(attempt_limit=1, grant="x", stage="after_provider_attempt")
    with pytest.raises(transport.TransportDisabled) as err:
        channel._send(RAW, date.today(), proposal, grant, "x")
    assert err.value.__context__ is None and SECRET.decode() not in str(err.value)
    with pytest.raises(ValueError):
        channel._send(RAW, date.today(), proposal, grant, "x")
    if fault in (None, 42, b"", b"x" * 257, b"x\r\n" * 12):
        connector.assert_not_called()
        sock.sendall.assert_not_called()
    else:
        connector.assert_called_once()
        assert sock.sendall.call_count <= 1


def test_inventory(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HTTP_PROXY", "sensitive")
    monkeypatch.setattr(host, "probe", lambda *args: "running")
    monkeypatch.setattr(host, "binary", lambda path: {"package": "local"})
    args = ["--work", str(tmp_path / "work"), "--vault", str(tmp_path / "vault")]
    assert host.main(args) == 1
    assert not list(tmp_path.iterdir())
    for path in args[1::2]:
        host.Path(path).mkdir(mode=0o700)
    before = list(tmp_path.rglob("*"))
    assert host.main(args) == 0
    assert host.main(args + ["--real"]) == 2
    assert before == list(tmp_path.rglob("*"))
    assert "sensitive" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "field", ["target", "credential_ref", "wire", "grant", "stage", "attempt_limit", "transport"]
)
def test_binding(link, field):
    channel, connector, _, provider = link
    proposal = dict(
        wire=WIRE,
        target=list(transport.TARGET),
        credential_ref=transport.REFERENCE,
        transport="real-explicit",
    )
    grant = dict(attempt_limit=1, grant="x", stage="after_provider_attempt")
    if field in proposal:
        proposal[field] = "invalid"
    else:
        grant[field] = "invalid"
    with pytest.raises(ValueError):
        channel._send(RAW, date.today(), proposal, grant, "x")
    connector.assert_not_called()
    provider.assert_not_called()


def test_handshake_failure(link, monkeypatch):
    channel, connector, sock, provider = link

    def reject(*args, **kwargs):
        raise ssl.SSLCertVerificationError()

    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", reject)
    proposal = dict(
        wire=WIRE,
        target=list(transport.TARGET),
        credential_ref=transport.REFERENCE,
        transport="real-explicit",
    )
    grant = dict(attempt_limit=1, grant="x", stage="after_provider_attempt")
    with pytest.raises(transport.TransportDisabled):
        channel._send(RAW, date.today(), proposal, grant, "x")
    connector.assert_called_once()
    provider.assert_called_once()
    sock.sendall.assert_not_called()


def test_private_paths(tmp_path):
    work = tmp_path / "lab"
    work.mkdir(mode=0o700)
    assert host.private(work)
    link = tmp_path / "link"
    link.symlink_to(work)
    assert not host.private(link)
    work.chmod(0o755)
    assert not host.private(work)


def test_listening(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "Path", lambda root, name: type(tmp_path)(tmp_path, name))
    assert host.listening(443) is None
    (tmp_path / "tcp").write_text("header\n0: 00000000:01BB 00000000:0000 0A\n")
    (tmp_path / "tcp6").write_text("header\n")
    assert host.listening(443)
    assert not host.listening(80)


@pytest.mark.parametrize(
    "prefix",
    [
        b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK",
        b"HTTP/1.1 200 OK\r\nContent-Length: 1",
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked",
        b"HTTP/1.1 200 OK\r\nX-Test: " + b"x" * 8192,
    ],
)
def test_framing(prefix):
    with pytest.raises(ValueError):
        transport._read_json(
            io.BytesIO(prefix + b"\r\nContent-Length: 1\r\nContent-Type: application/json\r\n\r\nx")
        )


CHUNK = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n"


def test_capture_chunked(link):
    _, _, sock, _ = link
    assert (len(RAW), len(BODY)) == (1829, 1790)
    obj = json.loads(RESULT)
    obj["choices"][0]["logprobs"] = None
    obj["usage"]["prompt_tokens_details"] = {"cached_tokens": 0}
    payload = json.dumps(obj).encode()
    data = b"\r\n\n" + payload
    sock.recv.side_effect = [
        b"\r\n" + CHUNK,
        b"3\r\n\r\n\n\r\n",
        f"{len(payload):X}\r\n".encode() + payload + b"\r\n0\r\n\r\n",
        b"",
    ]
    assert transport.DeepSeekTransport._exchange(link[0]._peer, BODY) == data
    assert transport.from_sse(transport.to_sse(data)) == transport.completion(data)


@pytest.mark.parametrize(
    "bad",
    [
        b"0\r\n\r\nx",
        b"0\r\nX: y\r\n\r\n",
        b"1;x\r\nx\r\n0\r\n\r\n",
        b"2001\r\n",
        b"1\nx\r\n",
        b"1\r\nx\n",
        b"+1\r\n",
        b"0\r\n",
    ],
)
def test_chunk_rejection(bad):
    with pytest.raises(ValueError):
        transport._read_json(io.BytesIO(CHUNK + bad))


def test_drip(link, monkeypatch):
    channel, _, sock, _ = link
    clock = iter(range(20))
    monkeypatch.setattr(transport, "monotonic", lambda: next(clock))
    sock.recv.return_value = b"x"
    with pytest.raises(transport.TransportDisabled):
        channel._peer._exchange(BODY)
    assert 1 < sock.recv.call_count < 10


@pytest.mark.parametrize(
    "bad",
    [
        b"\r\n" * 5 + CHUNK,
        b"\n" + CHUNK,
        CHUNK.replace(b"200", b"302"),
        CHUNK.replace(b"200", b"204"),
        CHUNK.replace(b"1.1", b"1.0"),
        CHUNK.replace(b"chunked", b"gzip, chunked"),
        CHUNK.replace(b"chunked", b"chunked\r\nContent-Encoding: identity"),
        CHUNK.replace(b"chunked", b"chunked\r\nTransfer-Encoding: chunked"),
        CHUNK.replace(b"chunked", b"chunked\r\nTrailer: Foo"),
        CHUNK.replace(b"Transfer-Encoding: chunked", b"Content-Length: 1") + b"xx",
    ],
)
def test_bad_response(bad):
    with pytest.raises(ValueError):
        transport._read_json(io.BytesIO(bad + b"0\r\n\r\n"))


@pytest.mark.parametrize("status", [200, 502])
def test_production(tmp_path, link, status):
    from molt.bounded_host import Host

    tmp_path.chmod(0o700)
    channel, connector, sock, provider = link
    data = RESULT.replace(b"synthetic-1", b"dynamic-id") + b" "
    reply(sock, data, status)
    service = Host(tmp_path, sandbox=10101, reviewer=10102, keeper=10101, production=channel)
    now = datetime.now(UTC)
    window = {
        "start": (now - timedelta(minutes=1)).isoformat(),
        "end": (now + timedelta(minutes=10)).isoformat(),
    }
    payload = json.dumps({"window": window}, separators=(",", ":")).encode()
    plan = json.loads(service.handle(10102, b"V" + payload))
    assert plan["decision"]["proposal"]["transport"] == "real-explicit"
    approval = json.dumps(
        {"confirm": plan["confirm"], "window": window}, separators=(",", ":")
    ).encode()
    service.handle(10102, b"A" + approval)
    args = service.root, service.raw, service.day, service.key
    if status == 200:
        assert service.handle(10101, b"D" + service.raw) == transport.to_sse(data)
        saved = gate.recover(*args)
        assert saved["status"] == "response_verified"
        assert saved["receipt"]["receipt"]["result"]["response_hash"] == transport.sha256_bytes(
            data
        )
    else:
        with pytest.raises(transport.TransportDisabled):
            service.handle(10101, b"D" + service.raw)
        assert gate.recover(*args, None)["status"] == "unknown"
    with pytest.raises((ValueError, OSError)):
        service.handle(10101, b"D" + service.raw)
    restarted = Host(tmp_path, sandbox=10101, reviewer=10102, keeper=10101, production=channel)
    with pytest.raises(ValueError):
        restarted.handle(10101, b"D" + service.raw)
    service.handle(10102, b"R")
    manifest = service.handle(10101, b"E")
    assert SECRET not in manifest
    assert (
        json.loads(manifest)["observation"]["metrics"]["request"]
        == plan["decision"]["proposal"]["wire"]
    )
    assert service.fixture is None
    if status == 200:
        response_file = service.root / "response"
        assert response_file.stat().st_mode & 0o777 == 0o600
        hex_text = json.loads(response_file.read_text())
        assert bytes.fromhex(hex_text) == data
        assert hex_text.encode() not in manifest and data not in manifest
        assert saved["receipt"]["receipt"]["real_cost"] == "unknown"
        assert json.loads(manifest)["model_observation"]["reported"] == json.loads(data)["model"]
        assert json.loads(manifest)["observation"]["metrics"]["usage"] == json.loads(data)["usage"]
    else:
        assert not (service.root / "response").exists()
    assert SECRET not in (tmp_path / "final").read_bytes()
    assert json.loads(manifest)["observation"]["metrics"]["http"] == status
    assert json.loads(manifest)["status"] == ("response_verified" if status == 200 else "unknown")
    connector.assert_called_once()
    provider.assert_called_once()


def test_credential_stat_forms():
    import stat
    from types import SimpleNamespace

    def info(uid, mode):
        return SimpleNamespace(st_mode=stat.S_IFREG | mode, st_uid=uid, st_nlink=1)

    assert transport.credential_stat_ok(info(0, 0o400), 1000)
    assert transport.credential_stat_ok(info(0, 0o440), 1000)
    assert transport.credential_stat_ok(info(1000, 0o600), 1000)
    assert transport.credential_stat_ok(info(1000, 0o400), 1000)
    assert not transport.credential_stat_ok(info(0, 0o600), 1000)
    assert not transport.credential_stat_ok(info(0, 0o444), 1000)
    assert not transport.credential_stat_ok(info(2000, 0o400), 1000)
    directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o550, st_uid=0)
    assert transport.credential_dir_ok(directory, 1000)
    assert not transport.credential_dir_ok(SimpleNamespace(st_mode=stat.S_IFDIR | 0o770, st_uid=0), 1000)


def test_credential_systemd_acl_end_to_end(tmp_path, monkeypatch):
    import os as real_os
    import stat
    from types import SimpleNamespace

    (tmp_path / "provider").write_bytes(SECRET)
    (tmp_path / "provider").chmod(0o400)
    proxy = SimpleNamespace(
        getuid=real_os.getuid,
        path=real_os.path,
        open=real_os.open,
        fdopen=real_os.fdopen,
        O_NOFOLLOW=real_os.O_NOFOLLOW,
        O_NONBLOCK=real_os.O_NONBLOCK,
        O_RDONLY=real_os.O_RDONLY,
        stat=lambda path: SimpleNamespace(st_mode=stat.S_IFDIR | 0o550, st_uid=0),
        fstat=lambda fd: SimpleNamespace(
            st_mode=stat.S_IFREG | 0o440, st_uid=0, st_nlink=1
        ),
    )
    monkeypatch.setattr(transport, "os", proxy)
    assert transport.credential(str(tmp_path)) == SECRET


def test_bad_credential_before_connect(link):
    channel, connector, sock, provider = link
    provider.return_value = b"bad"
    proposal = dict(
        wire=WIRE,
        target=list(transport.TARGET),
        credential_ref=transport.REFERENCE,
        transport="real-explicit",
    )
    grant = dict(attempt_limit=1, grant="x", stage="after_provider_attempt")
    with pytest.raises(transport.TransportDisabled):
        channel._send(RAW, date.today(), proposal, grant, "x")
    connector.assert_not_called()
    sock.sendall.assert_not_called()


def test_credential(tmp_path):
    path = tmp_path / "provider"
    with pytest.raises(OSError):
        transport.credential(str(tmp_path))
    path.write_bytes(SECRET)
    path.chmod(0o400)
    assert transport.credential(str(tmp_path)) == SECRET
    tmp_path.chmod(0o777)
    with pytest.raises(ValueError):
        transport.credential(str(tmp_path))
    tmp_path.chmod(0o700)
    path.chmod(0o644)
    with pytest.raises(ValueError):
        transport.credential(str(tmp_path))
    path.chmod(0o600)
    other = tmp_path / "alternate"
    other.mkdir()
    (other / "provider").symlink_to(path)
    with pytest.raises(OSError):
        transport.credential(str(other))
    for bad in (b"bad\n", SECRET + b"\n", b"a" * 257):
        path.write_bytes(bad)
        with pytest.raises(ValueError):
            transport.credential(str(tmp_path))


def test_pinned_connector(monkeypatch, tmp_path):
    from scripts.bounded_production import files, main

    address = "8.8.8.8"
    factory = MagicMock()
    monkeypatch.setattr(transport.socket, "socket", factory)
    monkeypatch.setenv("HTTPS_PROXY", "http://invalid.invalid")
    channel = transport.production(address, str(tmp_path))
    channel._peer._connector("api.deepseek.com", 443, timeout=2)
    factory.return_value.connect.assert_called_once_with((address, 443))
    for bad in ["localhost", "0.0.0.0", "127.0.0.1", "::1", "10.0.0.1", "8.8.8.8/0"]:
        with pytest.raises(ValueError):
            files(bad, 1000, 900)
    for name, content in files(address, 1000, 900).items():
        (tmp_path / name).write_text(content)
    monkeypatch.setattr("sys.argv", ["check", address, "1000", "900", "--check", str(tmp_path)])
    main()
    (tmp_path / "molt-production.nft").write_text("accept")
    with pytest.raises(SystemExit):
        main()


def test_source_metadata(monkeypatch):
    import stat
    from pathlib import Path
    from types import SimpleNamespace

    from scripts.bounded_production import check_source

    path = Path("/synthetic-only/provider")
    info = SimpleNamespace(st_mode=stat.S_IFREG | 0o400, st_uid=0, st_nlink=1, st_size=25)
    directory = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=0)
    monkeypatch.setattr(Path, "lstat", lambda item: info if item == path else directory)
    check_source(path)
    info.st_uid = 2000
    with pytest.raises(ValueError):
        check_source(path)

def test_production_injected_file(tmp_path, monkeypatch, link):
    _, _, tls, _ = link
    source = tmp_path / "provider"
    source.write_bytes(SECRET)
    source.chmod(0o400)
    factory = MagicMock(return_value=tls)
    monkeypatch.setattr(transport.socket, "socket", factory)
    reply(tls)
    channel = transport.production("8.8.8.8", str(tmp_path))
    assert channel._peer._exchange(BODY) == RESULT
    tls.connect.assert_called_once_with(("8.8.8.8", 443))
    request = tls.sendall.call_args[0][0]
    assert request.count(SECRET) == 1
    assert b"Authorization: Bearer " + SECRET + b"\r\n" in request
    assert request.endswith(BODY)
    with pytest.raises(ValueError):
        channel._peer._exchange(BODY)
    tls.sendall.assert_called_once()


def test_window_check_blocks_before_tls_send(tmp_path, link):
    channel, connector, sock, provider = link
    reply(sock)
    calls = []

    def check():
        calls.append(1)
        if len(calls) >= 3:
            raise transport.WindowClosed("closed")

    proposal = dict(
        wire=WIRE,
        target=list(transport.TARGET),
        credential_ref=transport.REFERENCE,
        transport="real-explicit",
    )
    grant = dict(attempt_limit=1, grant="x", stage="after_provider_attempt")
    with pytest.raises(transport.WindowClosed):
        channel._send(RAW, date.today(), proposal, grant, "x", check_window=check)
    connector.assert_called_once()
    provider.assert_called_once()
    sock.sendall.assert_not_called()
    assert len(calls) == 3


def test_deadline_blocks_connector(tmp_path, link, monkeypatch):
    from time import monotonic

    channel, connector, sock, provider = link
    reply(sock)
    proposal = dict(
        wire=WIRE,
        target=list(transport.TARGET),
        credential_ref=transport.REFERENCE,
        transport="real-explicit",
    )
    grant = dict(attempt_limit=1, grant="x", stage="after_provider_attempt")
    with pytest.raises(transport.TransportDisabled):
        channel._send(RAW, date.today(), proposal, grant, "x", deadline=monotonic() - 1)
    assert channel.rejection and channel.rejection["reason"] == "transport_timeout"
    connector.assert_not_called()
    sock.sendall.assert_not_called()
