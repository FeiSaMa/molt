import json
from datetime import UTC, date, datetime, timedelta

import pytest

from molt import bounded_gate as gate
from molt import bounded_wire as wire
from molt.bounded_host import Host
from scripts.bounded_approve import FIX, expected, preview

DAY = date.today()
RAW = expected(DAY)
RESPONSE = (FIX / "completion.json").read_bytes()
T0 = datetime(DAY.year, DAY.month, DAY.day, 12, 0, tzinfo=UTC)


def clock(monkeypatch, box):
    class FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return box[0]

    monkeypatch.setattr(gate, "datetime", FakeDateTime)


def make_root(tmp_path):
    root = tmp_path / "run"
    root.mkdir(mode=0o700)
    (root / "snapshot").mkdir()
    (root / "snapshot/input.json").write_bytes(wire.INPUT)
    return root


def window(start, end):
    return {"start": start.isoformat(), "end": end.isoformat()}


def test_normalize_window_canonical_and_invalid():
    w = gate.normalize_window({
        "start": "2027-01-02T12:35Z",
        "end": "2027-01-02T12:50Z",
    })
    assert w == {
        "start": "2027-01-02T12:35:00+00:00",
        "end": "2027-01-02T12:50:00+00:00",
    }
    for bad in (
        None,
        {},
        {"start": "2027-01-02T12:35Z"},
        {"start": "2027-01-02T12:35Z", "end": "2027-01-02T12:35Z"},
        {"start": "2027-01-02T12:50Z", "end": "2027-01-02T12:35Z"},
        {"start": "2027-01-02T12:35", "end": "2027-01-02T12:50Z"},
        {"start": "2027-01-02T12:35+08:00", "end": "2027-01-02T12:50Z"},
        {"start": "2027-01-02T12:35Z", "end": "2027-01-02T12:50Z", "extra": 1},
    ):
        if bad is None:
            assert gate.normalize_window(bad) is None
        else:
            with pytest.raises(ValueError):
                gate.normalize_window(bad)


def test_window_is_bound_into_preview_confirm_and_approval(tmp_path, monkeypatch):
    box = [T0]
    clock(monkeypatch, box)
    root = make_root(tmp_path)
    key = "1" * 32
    w = window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    view = preview(root, DAY, key, "reviewer", w)
    assert view["window"] == w
    assert view["decision"]["window"] == w
    other = preview(
        root, DAY, key, "reviewer",
        window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=16)),
    )
    assert other["confirm"] != view["confirm"]
    with pytest.raises(ValueError):
        from scripts.bounded_approve import confirm

        confirm(root, DAY, key, "reviewer", view["confirm"], other["window"])
    from scripts.bounded_approve import confirm

    confirm(root, DAY, key, "reviewer", view["confirm"], w)
    assert gate._stored_window(root) == w


@pytest.mark.parametrize(
    "now_offset,allowed",
    [
        (timedelta(minutes=4, seconds=59), False),
        (timedelta(minutes=5), True),
        (timedelta(minutes=14, seconds=59), True),
        (timedelta(minutes=15), False),
    ],
)
def test_dispatch_enforces_window_bounds_before_reserve(tmp_path, monkeypatch, now_offset, allowed):
    box = [T0]
    clock(monkeypatch, box)
    root = make_root(tmp_path)
    key = "2" * 32
    w = window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    from scripts.bounded_approve import confirm, preview

    view = preview(root, DAY, key, "reviewer", w)
    confirm(root, DAY, key, "reviewer", view["confirm"], w)
    box[0] = T0 + now_offset
    if allowed:
        gate.dispatch(root, RAW, DAY, key, RESPONSE)
        assert (root / gate.SLOT / "after_receipt").exists()
    else:
        with pytest.raises(ValueError):
            gate.dispatch(root, RAW, DAY, key, RESPONSE)
        assert not (root / gate.SLOT / "reserved").exists()
        assert not (root / gate.SLOT / "after_intent").exists()


def test_approval_rejects_window_outside_ttl_or_expired(tmp_path, monkeypatch):
    box = [T0]
    clock(monkeypatch, box)
    root = make_root(tmp_path)
    key = "3" * 32
    from scripts.bounded_approve import confirm, preview

    expired = window(T0 - timedelta(minutes=10), T0 - timedelta(minutes=1))
    view = preview(root, DAY, key, "reviewer", expired)
    with pytest.raises(ValueError):
        confirm(root, DAY, key, "reviewer", view["confirm"], expired)
    too_long = window(T0 + timedelta(minutes=1), T0 + timedelta(hours=2))
    view = preview(root, DAY, key, "reviewer", too_long)
    with pytest.raises(ValueError):
        confirm(root, DAY, key, "reviewer", view["confirm"], too_long)
    assert not (root / gate.SLOT).exists()


def test_real_explicit_requires_window_and_host_binds_it(tmp_path, monkeypatch):
    box = [T0]
    clock(monkeypatch, box)
    root = make_root(tmp_path)
    (root / "production").write_bytes(b"true\n")
    (root / "production").chmod(0o600)
    key = "4" * 32
    from scripts.bounded_approve import confirm, preview

    w = window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    view = preview(root, DAY, key, "reviewer")
    with pytest.raises(ValueError):
        confirm(root, DAY, key, "reviewer", view["confirm"])
    view = preview(root, DAY, key, "reviewer", w)
    confirm(root, DAY, key, "reviewer", view["confirm"], w)

    host_root = tmp_path / "host"
    host_root.mkdir(mode=0o700)
    service = Host(host_root, sandbox=10101, reviewer=10102, keeper=10101, production=object())
    payload = json.dumps({"window": w}, separators=(",", ":")).encode()
    plan = json.loads(service.handle(10102, b"V" + payload))
    assert plan["window"] == w
    with pytest.raises(ValueError):
        service.handle(10102, b"A" + plan["confirm"].encode())
    approval = json.dumps({"confirm": plan["confirm"], "window": w}, separators=(",", ":")).encode()
    assert service.handle(10102, b"A" + approval) == b"ok"


def test_cross_stage_window_advance_blocks_before_consumption(tmp_path, monkeypatch):
    box = [T0]
    clock(monkeypatch, box)
    root = make_root(tmp_path)
    key = "5" * 32
    w = window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    from scripts.bounded_approve import confirm, preview

    view = preview(root, DAY, key, "reviewer", w)
    confirm(root, DAY, key, "reviewer", view["confirm"], w)
    box[0] = T0 + timedelta(minutes=5)

    def advance(point):
        if point == "after_intent":
            box[0] = T0 + timedelta(minutes=16)

    monkeypatch.setattr(gate.consumption, "_crash_point", advance)
    with pytest.raises(ValueError):
        gate.dispatch(root, RAW, DAY, key, RESPONSE)
    assert not (root / gate.SLOT / "after_intent").exists()
    assert not (root / gate.SLOT / "after_consumed").exists()
    assert not (root / gate.SLOT / "after_provider_attempt").exists()
    ws, scope, request = gate._binding(root, view["decision"])
    report = gate.consumption.recover_authorization(ws, request["run_id"], scope=scope)
    assert report.get("consumption") is None


def test_transport_checks_window_immediately_before_send(tmp_path, monkeypatch):
    from molt import bounded_transport as transport
    from molt.bounded_mock import LocalProvider

    body = wire.normalize(RAW, DAY)[0]
    peer = LocalProvider(body, RESPONSE, "normal")
    channel = transport.ControlledEgress(peer=peer)
    proposal = {
        "wire": wire.normalize(RAW, DAY)[1],
        "target": list(transport.TARGET),
        "credential_ref": transport.REFERENCE,
        "transport": "synthetic-only",
    }
    grant = {"attempt_limit": 1, "grant": "x", "stage": "after_provider_attempt"}
    calls = []

    def check():
        calls.append(1)
        if len(calls) >= 2:
            raise transport.WindowClosed("closed")

    try:
        with pytest.raises(transport.WindowClosed):
            channel._send(RAW, DAY, proposal, grant, "x", check_window=check)
        assert peer.observed == []
    finally:
        peer.close()


def test_host_rejects_malformed_window_frames_and_binds_preview(tmp_path, monkeypatch):
    box = [T0]
    clock(monkeypatch, box)
    host_root = tmp_path / "host"
    host_root.mkdir(mode=0o700)
    service = Host(host_root, sandbox=10101, reviewer=10102, keeper=10101, production=object())
    for bad in (b"V{", b"V" + json.dumps({"window": {}}).encode(),
                b"V" + json.dumps({"window": {"start": "x", "end": "y"}}).encode(),
                b"A{", b"A" + json.dumps({"confirm": "x"}).encode(),
                b"A" + json.dumps({"confirm": "x", "window": {}}).encode(),
                b"A" + json.dumps({"confirm": "x", "window": {
                    "start": (T0 + timedelta(minutes=5)).isoformat(),
                    "end": (T0 + timedelta(minutes=15)).isoformat(),
                }, "extra": 1}).encode()):
        with pytest.raises(ValueError):
            service.handle(10102, bad)
    w = window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    payload = json.dumps({"window": w}, separators=(",", ":")).encode()
    plan = json.loads(service.handle(10102, b"V" + payload))
    assert plan["window"] == w
    assert service.handle(10102, b"A" + json.dumps({"confirm": plan["confirm"], "window": w}, separators=(",", ":")).encode()) == b"ok"


def test_cli_approve_window_pairing_and_frames(tmp_path, monkeypatch, capsys):
    import sys

    from scripts import bounded_approve as approve_cli
    from scripts import bounded_egress_service as service_cli

    root = make_root(tmp_path)
    key = "6" * 32
    day = date.today()
    now = datetime.now(UTC)
    w = window(now + timedelta(minutes=1), now + timedelta(minutes=10))
    monkeypatch.setattr(sys, "argv", ["prog", "preview", str(root), day.isoformat(), key,
                                      "--reviewer", "reviewer", "--window-start", w["start"],
                                      "--window-end", w["end"]])
    approve_cli.main()
    plan = json.loads(capsys.readouterr().out)
    assert plan["window"] == w
    monkeypatch.setattr(sys, "argv", ["prog", "approve", str(root), day.isoformat(), key,
                                      "--reviewer", "reviewer", "--confirm", plan["confirm"],
                                      "--window-start", w["start"], "--window-end", w["end"]])
    approve_cli.main()
    capsys.readouterr()
    assert (root / gate.SLOT / "approved").exists()
    monkeypatch.setattr(sys, "argv", ["prog", "preview", str(root), day.isoformat(), key,
                                      "--reviewer", "reviewer", "--window-start", w["start"]])
    with pytest.raises(SystemExit):
        approve_cli.main()

    frames = []
    monkeypatch.setattr(service_cli, "call", lambda socket, frame: frames.append(frame) or b"ok")
    monkeypatch.setattr(sys, "argv", ["prog", "preview", "--window-start", w["start"],
                                      "--window-end", w["end"]])
    service_cli.main()
    assert frames[-1].startswith(b"V{")
    monkeypatch.setattr(sys, "argv", ["prog", "approve", "--confirm", "abc",
                                      "--window-start", w["start"], "--window-end", w["end"]])
    service_cli.main()
    assert frames[-1].startswith(b"A{")
    monkeypatch.setattr(sys, "argv", ["prog", "preview"])
    service_cli.main()
    assert frames[-1] == b"V"


def test_host_window_rejection_does_not_create_observed(tmp_path, monkeypatch):
    from molt import bounded_transport as transport

    box = [T0]
    clock(monkeypatch, box)
    host_root = tmp_path / "host-prod"
    host_root.mkdir(mode=0o700)
    peer = transport.DeepSeekTransport(
        connector=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network")),
        credential_provider=lambda: b"synthetic-token-123456",
    )
    channel = transport.ControlledEgress(peer=peer)
    service = Host(host_root, sandbox=10101, reviewer=10102, keeper=10101, production=channel)
    w = window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    payload = json.dumps({"window": w}, separators=(",", ":")).encode()
    plan = json.loads(service.handle(10102, b"V" + payload))
    approval = json.dumps({"confirm": plan["confirm"], "window": w}, separators=(",", ":")).encode()
    service.handle(10102, b"A" + approval)
    # Before window: reject, no provider request and no Host observed marker.
    box[0] = T0 + timedelta(minutes=4)
    with pytest.raises(ValueError):
        service.handle(10101, b"D" + service.raw)
    assert not (host_root / "observed").exists()


def test_after_consumed_window_advance_blocks_send_and_freezes(tmp_path, monkeypatch):
    box = [T0]
    clock(monkeypatch, box)
    root = make_root(tmp_path)
    key = "7" * 32
    w = window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    from scripts.bounded_approve import confirm, preview

    view = preview(root, DAY, key, "reviewer", w)
    confirm(root, DAY, key, "reviewer", view["confirm"], w)
    box[0] = T0 + timedelta(minutes=5)

    def advance(point):
        if point == "after_consumed":
            box[0] = T0 + timedelta(minutes=16)

    monkeypatch.setattr(gate.consumption, "_crash_point", advance)
    with pytest.raises(ValueError):
        gate.dispatch(root, RAW, DAY, key, RESPONSE)
    assert (root / gate.SLOT / "after_intent").exists()
    assert (root / gate.SLOT / "after_consumed").exists()
    assert not (root / gate.SLOT / "after_provider_attempt").exists()
    ws, scope, request = gate._binding(root, view["decision"])
    report = gate.consumption.recover_authorization(ws, request["run_id"], scope=scope)
    assert report.get("consumption") is not None
    assert gate.recover(root, RAW, DAY, key, RESPONSE)["status"] == "unknown"


def test_verify_rejects_explicit_null_window():
    with pytest.raises(ValueError):
        gate._validate_decision_window({"window": None})
    with pytest.raises(ValueError):
        gate._validate_decision_window({"window": {"start": "2027-01-02T12:00Z"}})


def test_mock_host_window_rejection_does_not_create_observed(tmp_path, monkeypatch):
    box = [T0]
    clock(monkeypatch, box)
    host_root = tmp_path / "host-mock"
    host_root.mkdir(mode=0o700)
    service = Host(host_root, sandbox=10101, reviewer=10102, keeper=10101, mock=True)
    w = window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=15))
    payload = json.dumps({"window": w}, separators=(",", ":")).encode()
    plan = json.loads(service.handle(10102, b"V" + payload))
    approval = json.dumps({"confirm": plan["confirm"], "window": w}, separators=(",", ":")).encode()
    service.handle(10102, b"A" + approval)
    box[0] = T0 + timedelta(minutes=4)
    with pytest.raises(ValueError):
        service.handle(10101, b"D" + service.raw)
    assert not (host_root / "observed").exists()
