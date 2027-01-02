import json
from datetime import UTC, date, datetime, timedelta

import pytest

from molt import bounded_gate as gate
from molt import bounded_wire as wire
from molt.bounded_host import Host
from scripts.bounded_approve import FIX, expected, preview

DAY = date(2027, 1, 2)
RAW = expected(DAY)
RESPONSE = (FIX / "completion.json").read_bytes()
T0 = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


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
