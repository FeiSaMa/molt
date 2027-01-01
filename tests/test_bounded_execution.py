import http.client
import socket

import pytest

from scripts import verify_bounded_execution_mock as harness


@pytest.mark.parametrize("mode", harness.MODES)
def test_loopback(tmp_path, monkeypatch, mode):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(harness, "WORK", work)
    monkeypatch.setattr(harness, "external_probe", lambda: "OSError:101")
    monkeypatch.setattr(socket, "if_nameindex", lambda: [(1, "lo")])
    original = socket.socket.connect
    addresses = []

    def guard(sock, addr):
        addresses.append(addr[0])
        assert addr[0] == "127.0.0.1"
        return original(sock, addr)

    monkeypatch.setattr(socket.socket, "connect", guard)

    def exercise(port, trap):
        raw = harness.expected(harness.date.today())
        statuses = []
        for _ in range(1 if mode in ("normal", "fixture") else 2):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("POST", "/chat/completions", raw)
            response = conn.getresponse()
            statuses.append(response.status)
            data = response.read()
            if response.status == 200:
                from molt.bounded_wire import from_sse

                assert from_sse(data)[0] == b"[-1,0,2,4,4]"
            conn.close()
        assert statuses[1:] == [403] * (len(statuses) - 1)
        return dict(
            rc=0 if mode in ("normal", "fixture") else 1,
            verified=statuses[0] == 200,
            tokens=dict(input=512, output=12, reasoning=0),
        )

    root = tmp_path / "run"
    root.mkdir(mode=0o700)
    out = harness.run(mode, root, exercise)
    assert out["passed"], {
        k: v for k, v in out.items() if k not in ("proposal", "recovery", "observed_wire")
    }
    import json

    exported = json.loads(json.dumps(out))
    assert harness.review_export(exported)
    exported["budget"]["retained_fen"] = 0
    with pytest.raises(ValueError):
        harness.review_export(exported)
    assert len(addresses) == out["requests"] + len(out["upstream"])
    assert set(tmp_path.iterdir()) == {root, work}


def prepared(root):
    root.chmod(0o700)
    gate = harness.gate
    day = harness.date.today()
    raw = harness.expected(day)
    (root / "snapshot").mkdir()
    (root / "snapshot/input.json").write_bytes(harness.INPUT)
    plan = gate.prepare(root, raw, day)
    key = gate.approve(root, raw, day, reviewer="reviewer", decision="approve", reviewed=plan)
    return root, raw, day, key, (harness.FIX / "completion.json").read_bytes()


def test_process_race(tmp_path):
    import multiprocessing

    from molt.bounded_mock import LocalProvider

    args = prepared(tmp_path)

    ctx = multiprocessing.get_context("fork")
    start = ctx.Event()

    count = ctx.Value("i", 0)

    def worker():
        peer = LocalProvider(harness.normalize(args[1], args[2])[0], args[-1], "normal")
        start.wait(5)
        try:
            harness.gate.dispatch(*args, mock=peer)
        except (OSError, ValueError):
            raise SystemExit(2) from None
        finally:
            peer.close()
            with count.get_lock():
                count.value += len(peer.observed)

    children = [ctx.Process(target=worker) for _ in range(3)]
    for child in children:
        child.start()
    start.set()
    for child in children:
        child.join(8)
    assert sorted(c.exitcode for c in children) == [0, 2, 2]
    assert count.value == 1
    assert harness.gate.recover(*args)["status"] == "synthetic_verified"


@pytest.mark.parametrize(
    "stage", ["after_intent", "after_consumed", "after_send_started", "after_terminal"]
)
def test_process_loss(tmp_path, monkeypatch, stage):
    import multiprocessing
    import os

    gate = harness.gate
    args = prepared(tmp_path)
    original = gate.consumption._crash_point

    def interrupt(point):
        if stage == point:
            os._exit(71)
        original(point)

    def worker():
        if stage == "after_terminal":
            monkeypatch.setattr(gate, "_finish", lambda *_: os._exit(71))
        monkeypatch.setattr(gate.consumption, "_crash_point", interrupt)
        gate.dispatch(*args)

    child = multiprocessing.get_context("fork").Process(target=worker)
    child.start()
    child.join(8)
    assert child.exitcode == 71
    assert gate.recover(*args) == dict(status="unknown", frozen_fen=100)
    with pytest.raises((OSError, ValueError)):
        gate.dispatch(*args)


def test_independent_digest_and_ledger(tmp_path):
    gate = harness.gate
    args = prepared(tmp_path)
    receipt = gate.dispatch(*args)
    slot = tmp_path / gate.SLOT
    rows = {name: gate.decode((slot / name).read_bytes()) for name in gate.STAGES}
    raw = args[1]
    assert gate.verify(tmp_path, raw, args[2], args[-1], rows)
    rows["after_receipt"]["receipt"]["result"]["reserved_fen"] = 1
    with pytest.raises(ValueError):
        gate.verify(tmp_path, raw, args[2], args[-1], rows)
    assert receipt["receipt"]["result"]["reserved_fen"] == 100
    (slot / "state" / "ready").write_bytes(b"{")
    assert gate.recover(*args)["status"] == "unknown"


def test_isolation_refusal(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "WORK", tmp_path)
    monkeypatch.setattr(socket, "if_nameindex", lambda: [(1, "lo"), (2, "other")])
    with pytest.raises(ValueError):
        harness.isolated()
    monkeypatch.setattr(socket, "if_nameindex", lambda: [(1, "lo")])
    (tmp_path / "data").touch()
    with pytest.raises(ValueError):
        harness.isolated()


def test_expiry_and_old_store_untouched(tmp_path, monkeypatch):
    from datetime import timedelta

    gate = harness.gate
    old = tmp_path / "permission-state"
    old.mkdir()
    (old / "sentinel").write_bytes(b"original")

    def tree():
        return {
            path: (path.stat().st_mtime_ns, path.read_bytes() if path.is_file() else None)
            for path in [old, *old.rglob("*")]
        }

    before = tree()
    args = prepared(tmp_path)
    clock = gate.datetime

    class Expired(clock):
        @classmethod
        def now(cls, tz=None):
            return clock.now(tz) + timedelta(hours=2)

    monkeypatch.setattr(gate, "datetime", Expired)
    with pytest.raises(ValueError):
        gate.dispatch(*args)
    assert not (tmp_path / gate.SLOT / "reserved").exists()
    assert tree() == before


def test_credential_free_gateway():
    import ast

    from molt import bounded_mock, bounded_run

    for module in (harness, bounded_mock, harness.gate):
        source = harness.Path(module.__file__).read_text()
        names = {
            node.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute)
        }
        assert not names.intersection({"environ", "getenv", "urlopen", "create_connection"})
    with pytest.raises(PermissionError):
        bounded_run.real_run()
