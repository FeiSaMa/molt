import json
import os
import socket
from concurrent.futures import ThreadPoolExecutor

import pytest

from molt import bounded_run as b
from molt.execution_receipt import list_receipts


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("external access")

    get = os._Environ.__getitem__

    def guard(self, key):
        if key == b.REFERENCE.split(":")[1]:
            forbidden()
        return get(self, key)

    monkeypatch.setattr(os._Environ, "__getitem__", guard)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    tmp_path.chmod(0o700)
    snap = tmp_path / "snapshot"
    snap.mkdir()
    (snap / "input.json").write_bytes(b.INPUT)
    return snap, tmp_path / "bounded-mock-v1"


def test_arrays():
    assert b.verify(b"[]", b"[]")
    assert b.verify(b"[2,-1,2]", b"[-1,2,2]")
    assert not b.verify(b.INPUT, b.INPUT)


@pytest.mark.parametrize(
    "raw",
    [b"[[1]]", b"[false]", b"[1.0]", b'["1"]', b"[null]", b"{}", b"[", b"[1, 2]", b" " * 1025],
)
def test_invalid(raw, isolated):
    with pytest.raises(ValueError):
        b.expected(raw)
    with pytest.raises(ValueError):
        b.verify(b.INPUT, raw)
    snap, run = isolated
    (snap / "input.json").write_bytes(raw)
    with pytest.raises(ValueError):
        b.rehearse(snap, run)
    assert not run.exists()


def test_paths(isolated):
    snap, run = isolated
    with pytest.raises(ValueError):
        b.snapshot(snap / ".." / "snapshot")
    link = run.parent / "alias"
    link.symlink_to(snap)
    with pytest.raises(ValueError):
        b.snapshot(link)
    (snap / "other").touch()
    with pytest.raises(ValueError):
        b.snapshot(snap)


@pytest.mark.parametrize(
    "target",
    [
        ("http://api.deepseek.com:443", *b.TARGET[1:]),
        ("https://evil.test:443", *b.TARGET[1:]),
        ("https://api.deepseek.com:444", *b.TARGET[1:]),
        (b.TARGET[0], "GET", b.TARGET[2]),
        (*b.TARGET[:2], "/other"),
    ],
)
def test_target(target):
    with pytest.raises(ValueError):
        b.validate(target, b._encode(b.request()))


def test_context():
    body = b.request()
    for patch in [
        {"stream": True},
        {"max_tokens": 129},
        {"thinking": {"type": "enabled"}},
        {"model": "other"},
        {"messages": body["messages"] * 2},
        *[{key: []} for key in ("tools", "history", "telemetry", "extra")],
    ]:
        with pytest.raises(ValueError):
            b.validate(b.TARGET, b._encode(body | patch))
    for n in (1025, 8193):
        with pytest.raises(ValueError):
            b.validate(b.TARGET, b"x" * n)


@pytest.mark.parametrize("fault", b.FAULTS)
def test_run(fault, isolated, capsys, caplog):
    snap, run = isolated
    secret = b"synthetic-private-marker"
    row = b.rehearse(snap, run, credential=secret, fault=fault, price_fen=100)
    denied = fault in ("wrong_endpoint", "missing_credential", "thinking", "extra_context")
    unknown = fault in ("timeout", "unknown", "cost_unavailable")
    status = "denied" if denied else "unknown" if unknown else "failed"
    assert row["status"] == ("mock_verified" if fault == "none" else status)
    assert row["attempts"] == int(not denied)
    assert row["reserved_fen"] == (100 if row["status"] in ("unknown", "failed") else 0)
    assert row["retries"] == 0 and not row["real_entry_enabled"]
    assert row["model_version_pinning"] == "unverified"
    assert row["alias_drift_risk"] == "high"
    assert "actual_model_version" in row["unknown"]
    assert row["request_bytes"] <= 1024 and row["input_token_estimate"] == row["request_bytes"]
    if fault == "none":
        assert row["verified"] and row["expected_hash"] == row["actual_hash"]
        assert row["actual_cost"] == "unknown" and not row["real_hard_budget_guaranteed"]
    path = run / "evidence.json"
    assert path.stat().st_mode & 0o777 == 0o600
    before = path.stat()
    assert b.review(run) == row and path.stat() == before
    with pytest.raises(FileExistsError) as exc:
        b.rehearse(snap, run, credential=secret)
    with pytest.raises(PermissionError) as closed:
        b.real_run(secret, transport=socket.socket)
    for data in (
        path.read_bytes(),
        b._encode(b.request()),
        b.snapshot(snap),
        str((exc.value, closed.value, capsys.readouterr(), caplog.text)).encode(),
    ):
        assert secret not in data
    del row["usage"]
    path.write_text(json.dumps(row))
    with pytest.raises(ValueError):
        b.review(run)


@pytest.mark.parametrize("price", [-1, 101, True, 0.5])
def test_budget(price, isolated):
    if type(price) is int:
        assert b.rehearse(*isolated, price_fen=price)["attempts"] == 0
    else:
        with pytest.raises(ValueError):
            b.rehearse(*isolated, price_fen=price)
        assert not isolated[1].exists()


def test_invalid_fault_does_not_consume(isolated):
    with pytest.raises(ValueError):
        b.rehearse(*isolated, fault="not-a-fault")
    assert not isolated[1].exists()


def test_denied_does_not_dispatch(isolated, monkeypatch):
    calls = []
    monkeypatch.setattr(b, "_mock", lambda *args: calls.append(1) or (200, b"{}"))
    row = b.rehearse(*isolated, fault="thinking")
    assert row["status"] == "denied" and row["attempts"] == 0 and row["reserved_fen"] == 0
    assert calls == []


def test_concurrent(isolated):
    def attempt(_):
        try:
            return b.rehearse(*isolated, fault="timeout")["attempts"]
        except FileExistsError:
            return 0

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(attempt, range(8))) == 1
    assert b.review(isolated[1])["reserved_fen"] == 100


def test_publish_failure(isolated, monkeypatch):
    def fail(*args):
        raise OSError

    monkeypatch.setattr(os, "link", fail)
    with pytest.raises(OSError):
        b.rehearse(*isolated)
    assert not (isolated[1] / "evidence.json").exists()
    assert len(list(isolated[1].iterdir())) == 1
    with pytest.raises(FileExistsError):
        b.rehearse(*isolated)


def test_old_reader(isolated):
    snap, run = isolated
    state = run.parent / "run-state"
    state.mkdir(mode=0o700)
    (state / "offline-actions-v1.jsonl").write_bytes(b"synthetic sentinel")

    def tree():
        return [(p, p.stat(), p.read_bytes() if p.is_file() else None) for p in state.rglob("*")]

    before = tree()
    assert b.rehearse(snap, run, credential=None)["status"] == "denied"
    second = run.parent / "bounded-mock-v1-2"
    assert b.rehearse(snap, second, fault="none")["status"] == "mock_verified"
    assert b.review(second)["status"] == "mock_verified"
    assert list_receipts(run.parent) == []
    assert before == tree()


def test_one_dispatch(isolated, monkeypatch):
    calls = []
    original = b._mock

    def counted(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(b, "_mock", counted)
    b.rehearse(*isolated)
    b.review(isolated[1])
    assert calls == [1]


def test_symlink_file(isolated):
    snap, run = isolated
    source = snap / "input.json"
    alias = run.parent / "source"
    alias.write_bytes(b.INPUT)
    source.unlink()
    source.symlink_to(alias)
    with pytest.raises(OSError):
        b.snapshot(snap)


@pytest.mark.parametrize("raw", [b"[1", b"[true]", b'{"answer":[]}', b"[]{}", b"[[]]"])
def test_answer_contract(raw):
    with pytest.raises(ValueError):
        b.verify(b"[]", raw)


def test_evidence_permission(isolated):
    b.rehearse(*isolated)
    path = isolated[1] / "evidence.json"
    path.chmod(0o644)
    with pytest.raises(ValueError):
        b.review(isolated[1])


def test_extra_files_rejected(isolated):
    b.rehearse(*isolated)
    (isolated[1] / "stray").write_bytes(b"x")
    with pytest.raises(ValueError):
        b.review(isolated[1])
