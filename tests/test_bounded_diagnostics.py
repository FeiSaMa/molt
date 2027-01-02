import io
import json
import ssl
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from molt import bounded_gate as gate
from molt import bounded_transport as transport
from molt import bounded_wire as wire
from molt.bounded_host import Host
from scripts import bounded_diagnose
from scripts.bounded_approve import FIX, expected

SECRET = b"synthetic-token-123456"
RAW = expected(date.today())
BODY, WIRE = wire.normalize(RAW, date.today())
RESULT = (FIX / "completion.json").read_bytes()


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
    head = (
        f"HTTP/1.1 {status} test\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(data)}\r\n\r\n"
    ).encode()
    sock.recv.side_effect = [head + data, b""]


def production_host(tmp_path, channel):
    tmp_path.chmod(0o700)
    service = Host(tmp_path, sandbox=10101, reviewer=10102, keeper=10101, production=channel)
    now = datetime.now(UTC)
    window = {
        "start": (now - timedelta(minutes=1)).isoformat(),
        "end": (now + timedelta(minutes=10)).isoformat(),
    }
    payload = json.dumps({"window": window}, separators=(",", ":")).encode()
    plan = json.loads(service.handle(10102, b"V" + payload))
    approval = json.dumps(
        {"confirm": plan["confirm"], "window": window}, separators=(",", ":")
    ).encode()
    service.handle(10102, b"A" + approval)
    return service, plan


def changed_result(**changes):
    obj = json.loads(RESULT)
    for path, value in changes.items():
        target = obj
        *parents, key = path.split(".")
        for item in parents:
            target = target[0] if item == "0" else target[item]
        target[key] = value
    return json.dumps(obj).encode()


def diagnostic(service):
    return json.loads((service.root / "diagnostic").read_bytes())


def test_reason_codes_and_version_are_stable():
    assert wire.VALIDATOR_VERSION == "bounded-wire-validator/2"
    values = [member.value for member in wire.RejectionCode]
    assert len(values) == len(set(values)) and all(v.isascii() for v in values)
    cases = [
        (lambda: wire.decode(b"{" ), wire.RejectionCode.JSON_SYNTAX),
        (lambda: wire.decode(b'{"a":1,"a":2}'), wire.RejectionCode.JSON_DUPLICATE_KEY),
        (
            lambda: wire.completion(changed_result(**{"model": "other"})),
            wire.RejectionCode.COMPLETION_MODEL_MISMATCH,
        ),
        (
            lambda: wire.completion(changed_result(**{"usage.total_tokens": 1})),
            wire.RejectionCode.COMPLETION_TOKENS_SUM,
        ),
        (
            lambda: wire.completion(changed_result(**{"choices.0.message.content": "[]"})),
            wire.RejectionCode.COMPLETION_CONTENT_INVALID,
        ),
    ]
    for fn, expected_reason in cases:
        with pytest.raises(wire.ValidationFailure) as err:
            fn()
        assert err.value.reason is expected_reason
        assert str(err.value) == expected_reason.value
        assert SECRET.decode() not in str(err.value)

    with pytest.raises(wire.ValidationFailure) as err:
        transport._read_json(
            io.BytesIO(b"HTTP/1.1 502 Bad\r\nContent-Length: 0\r\n\r\n")
        )
    assert err.value.reason is wire.RejectionCode.HTTP_STATUS_NOT_200


def test_rejected_business_response_retained_privately(tmp_path, link):
    channel, connector, sock, provider = link
    data = changed_result(**{"choices.0.message.content": "[-1, 0, 2, 4, 4]"})
    reply(sock, data)
    service, plan = production_host(tmp_path, channel)
    assert plan["decision"]["proposal"]["transport"] == "real-explicit"
    with pytest.raises(transport.TransportDisabled):
        service.handle(10101, b"D" + service.raw)
    assert connector.call_count == 1
    rejected = service.root / "response-rejected"
    assert rejected.exists()
    assert rejected.stat().st_mode & 0o777 == 0o600
    assert bytes.fromhex(json.loads(rejected.read_text())) == data
    assert not (service.root / "response").exists()
    meta = diagnostic(service)
    assert meta["validator_version"] == wire.VALIDATOR_VERSION
    assert meta["rejection_reason"] == "completion_content_invalid"
    assert meta["response_retained"] is True
    assert meta["response_bytes"] == len(data)
    assert "review_after" in meta
    assert service.root.joinpath("diagnostic").stat().st_mode & 0o777 == 0o600
    assert data not in (service.root / "diagnostic").read_bytes()
    assert SECRET not in rejected.read_bytes() and SECRET not in (service.root / "diagnostic").read_bytes()

    args = service.root, service.raw, service.day, service.key
    assert gate.recover(*args, None)["status"] == "unknown"
    with pytest.raises((ValueError, OSError)):
        service.handle(10101, b"D" + service.raw)
    assert connector.call_count == 1

    service.handle(10102, b"R")
    manifest = service.handle(10101, b"E")
    parsed = json.loads(manifest)
    assert parsed["status"] == "unknown" and parsed["retained_fen"] == 100
    assert "after_response" not in parsed["stages"]
    metrics = parsed["observation"]["metrics"]
    assert metrics["rejection_reason"] == "completion_content_invalid"
    assert metrics["validator_version"] == wire.VALIDATOR_VERSION
    assert metrics["rejected_response_retained"] is True
    assert data not in manifest and SECRET not in manifest
    assert parsed["model_observation"]["response_hash"] is None

    # Offline diagnostics read the private copies only, independently of Run state.
    # direct function check for check list/version
    diag = wire.diagnose_response(data)
    assert diag["valid"] is False
    assert diag["first_rejection"] == "completion_content_invalid"
    assert diag["validator_version"] == wire.VALIDATOR_VERSION
    assert any(not item["ok"] for item in diag["checks"])


@pytest.mark.parametrize(
    "data,reason,retained",
    [
        (b"{", "json_syntax", False),
        (
            RESULT.replace(b"synthetic-1", SECRET),
            "response_contains_credential",
            False,
        ),
        (changed_result(**{"choices.0.message.content": "[]"}), "completion_content_invalid", True),
    ],
)
def test_retention_safety_gate(tmp_path, link, data, reason, retained):
    channel, connector, sock, provider = link
    reply(sock, data)
    service, _ = production_host(tmp_path, channel)
    with pytest.raises(transport.TransportDisabled):
        service.handle(10101, b"D" + service.raw)
    meta = diagnostic(service)
    assert meta["rejection_reason"] == reason
    assert meta["response_retained"] is retained
    if retained:
        assert (service.root / "response-rejected").exists()
    else:
        assert not (service.root / "response-rejected").exists()
        assert SECRET not in (service.root / "diagnostic").read_bytes()
    assert SECRET not in (service.root / "diagnostic").read_bytes()


def test_http_error_keeps_metadata_only(tmp_path, link):
    channel, connector, sock, provider = link
    reply(sock, RESULT, status=502)
    service, _ = production_host(tmp_path, channel)
    with pytest.raises(transport.TransportDisabled):
        service.handle(10101, b"D" + service.raw)
    meta = diagnostic(service)
    assert meta["rejection_reason"] == "http_status_not_200"
    assert meta["response_retained"] is False
    assert not (service.root / "response-rejected").exists()
    assert not (service.root / "response").exists()
    assert gate.recover(service.root, service.raw, service.day, service.key, None)["status"] == "unknown"


def test_offline_diagnose_rejects_valid_and_invalid_without_state(tmp_path, link):
    valid = wire.diagnose_response(RESULT)
    assert valid["valid"] is True and valid["first_rejection"] is None
    assert valid["validator_version"] == wire.VALIDATOR_VERSION
    bad = changed_result(**{"model": "other"})
    out = wire.diagnose_response(bad)
    assert out["valid"] is False and out["first_rejection"] == "completion_model_mismatch"
    # invalid encoding / missing file return error code, not traceback
    missing = tmp_path / "missing"
    assert bounded_diagnose.main([str(missing)]) == 2


def test_rejected_retention_review_is_30_days(tmp_path, link):
    from datetime import UTC, datetime

    channel, connector, sock, provider = link
    reply(sock, changed_result(**{"choices.0.message.content": "[]"}))
    service, _ = production_host(tmp_path, channel)
    with pytest.raises(transport.TransportDisabled):
        service.handle(10101, b"D" + service.raw)
    meta = diagnostic(service)
    review = datetime.fromisoformat(meta["review_after"])
    assert review.tzinfo == UTC
    now = datetime.now(UTC)
    assert timedelta(days=29) < review - now < timedelta(days=31)


def test_offline_diagnose_cli_output(tmp_path, link, capsys):
    channel, connector, sock, provider = link
    data = changed_result(**{"model": "other"})
    reply(sock, data)
    service, _ = production_host(tmp_path, channel)
    with pytest.raises(transport.TransportDisabled):
        service.handle(10101, b"D" + service.raw)
    rejected = service.root / "response-rejected"
    assert bounded_diagnose.main([str(rejected)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["validator_version"] == wire.VALIDATOR_VERSION
    assert out["recorded_validator_version"] == wire.VALIDATOR_VERSION
    assert out["validator_version_match"] is True
    assert out["recorded"]["rejection_reason"] == "completion_model_mismatch"
    assert out["recorded"]["response_retained"] is True
    assert out["diagnostic"]["valid"] is False
    assert out["diagnostic"]["first_rejection"] == "completion_model_mismatch"
    assert any(not item["ok"] for item in out["diagnostic"]["checks"])
    assert data.decode() not in json.dumps(out)


def test_read_private_boundaries(tmp_path):
    good = tmp_path / "retained"
    raw = json.loads(RESULT)
    good.write_text(json.dumps(RESULT.hex()) + "\n")
    good.chmod(0o600)
    assert bounded_diagnose.read_retained_response(good) == RESULT
    good.chmod(0o644)
    with pytest.raises(ValueError):
        bounded_diagnose.read_retained_response(good)
    good.chmod(0o600)
    link = tmp_path / "symlink"
    link.symlink_to(good)
    with pytest.raises((OSError, ValueError)):
        bounded_diagnose.read_retained_response(link)
    hard = tmp_path / "hard"
    hard.hardlink_to(good)
    with pytest.raises(ValueError):
        bounded_diagnose.read_retained_response(good)
    hard.unlink()
    assert raw["model"] == "deepseek-flash"


def test_retention_does_not_follow_existing_symlink(tmp_path, link):
    channel, connector, sock, provider = link
    data = changed_result(**{"choices.0.message.content": "[]"})
    reply(sock, data)
    service, _ = production_host(tmp_path, channel)
    outside = tmp_path / "outside"
    (service.root / "response-rejected").symlink_to(outside)
    with pytest.raises(transport.TransportDisabled):
        service.handle(10101, b"D" + service.raw)
    assert not outside.exists()
    meta = diagnostic(service)
    assert meta["response_retained"] is False
    assert meta["rejection_reason"] == "completion_content_invalid"


def test_retention_rejects_json_escaped_credential(tmp_path, link):
    channel, connector, sock, provider = link
    raw = RESULT.replace(b"synthetic-1", b"\\u0073ynthetic-token-123456").replace(
        b"[-1,0,2,4,4]", b"[]"
    )
    assert SECRET not in raw
    reply(sock, raw)
    service, _ = production_host(tmp_path, channel)
    with pytest.raises(transport.TransportDisabled):
        service.handle(10101, b"D" + service.raw)
    meta = diagnostic(service)
    assert meta["rejection_reason"] == "response_contains_credential"
    assert meta["response_retained"] is False
    assert not (service.root / "response-rejected").exists()


def test_mock_dispatch_does_not_write_diagnostic(tmp_path):
    from molt.bounded_wire import INPUT
    from scripts.bounded_approve import expected

    tmp_path.chmod(0o700)
    (tmp_path / "snapshot").mkdir()
    (tmp_path / "snapshot/input.json").write_bytes(INPUT)
    raw = expected(date.today())
    key = gate.approve(
        tmp_path,
        raw,
        date.today(),
        reviewer="reviewer",
        decision="approve",
        reviewed=gate.proposal(tmp_path, raw, date.today()),
    )
    gate.dispatch(tmp_path, raw, date.today(), key, RESULT)
    assert not (tmp_path / "response-rejected").exists()
    assert not (tmp_path / "diagnostic").exists()
    assert gate.recover(tmp_path, raw, date.today(), key, RESULT)["status"] == "synthetic_verified"
