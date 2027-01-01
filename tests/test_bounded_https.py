import io
import json
import ssl
from datetime import date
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
    provider.assert_not_called()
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
