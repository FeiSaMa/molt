import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import pytest

from molt import bounded_gate as gate
from molt import bounded_wire as wire
from scripts import verify_opencode_mock as probe

FIX = Path(__file__).parent / "fixtures/p2-4"
CAP = (FIX / "captured.json").read_bytes()
RAW = CAP.replace(b"/tmp/ocprobe3/workspace", b"/workspace")
DAY = date(2027, 1, 1)
RESPONSE = (FIX / "completion.json").read_bytes()


def test_capture():
    assert len(CAP) == 1855
    body, meta = wire.normalize(RAW, DAY)
    expected = json.loads(CAP)
    for field in ("max_tokens", "model", "thinking"):
        assert json.loads(body)[field] == expected[field]
    assert json.loads(body)["stream"] is False and "stream_options" not in json.loads(body)
    assert meta["opencode_bytes"] == len(RAW)
    with pytest.raises(ValueError):
        wire.normalize(CAP, DAY)


@pytest.mark.parametrize(
    "raw",
    [
        RAW + b" " * 4096,
        RAW.replace(b"2027", b"2026"),
        RAW.replace(b"/workspace", b"/home/private"),
        RAW.replace(b"Sort", b"Read"),
        RAW.replace(b"linux", b"linux SECRET=value"),
        RAW.replace(b"true", b"1"),
        RAW.replace(b"128", b"128.0"),
        RAW.replace(b"disabled", b"enabled"),
        RAW.replace(b"deepseek-flash", b"x"),
        RAW[:-1] + b',"tools":[]}',
        RAW[:-1] + b',"max_tokens":128}',
        RAW.replace(b'{"role":"user"', b'{"role":"user","content":"extra"},{"role":"user"'),
        RAW.replace(b"include_usage", b"unknown"),
    ],
)
def test_wire_reject(raw):
    with pytest.raises(ValueError):
        wire.normalize(raw, DAY)


def test_decode_bounded_limit():
    raw = b'{"x":"' + b"a" * 9000 + b'"}'
    with pytest.raises(ValueError):
        wire.decode(raw)
    assert wire.decode(raw, limit=65536) == {"x": "a" * 9000}
    with pytest.raises(ValueError):
        wire.decode(raw, limit=4 * 1024 * 1024 + 1)


def test_fixture():
    content, meta = wire.completion(RESPONSE)
    assert content == b"[-1,0,2,4,4]" and meta["cost"] == "unknown"
    for stream in (wire.to_sse(RESPONSE), (FIX / "stream.sse").read_bytes()):
        assert wire.from_sse(stream) == (content, meta)
        for bad in (
            stream[:-4],
            stream.replace(b"stop", b"length"),
            stream.replace(b"delta", b"tool"),
        ):
            with pytest.raises(ValueError):
                wire.from_sse(bad)
    obj = json.loads(RESPONSE)
    obj.pop("system_fingerprint")
    obj["choices"][0].pop("logprobs")
    obj["usage"] = {
        k: v
        for k, v in obj["usage"].items()
        if k in ("prompt_tokens", "completion_tokens", "total_tokens")
    }
    assert wire.completion(json.dumps(obj).encode())[0] == content
    # Official example fields are accepted; malformed forms are rejected.
    assert json.loads(RESPONSE)["choices"][0]["logprobs"] is None
    assert json.loads(RESPONSE)["usage"]["prompt_tokens_details"] == {"cached_tokens": 0}


@pytest.mark.parametrize(
    "path,value",
    [
        ("choices", []),
        ("choices.0.index", False),
        ("choices.0.finish_reason", "length"),
        ("choices.0.message.content", "[]"),
        ("choices.0.message.role", "user"),
        ("usage", None),
        ("usage.total_tokens", 1),
        ("usage.prompt_tokens", True),
        ("usage.completion_tokens", 129),
        ("usage.prompt_cache_hit_tokens", 2),
        ("choices.0.logprobs", {}),
        ("usage.prompt_tokens_details", {"cached_tokens": True}),
        ("usage.prompt_tokens_details", {"cached_tokens": 999}),
        ("usage.prompt_tokens_details", {"cached_tokens": 0, "extra": 1}),
        ("usage.prompt_tokens_details", {"cached_tokens": 1}),
        ("extra", 0),
        ("model", "x"),
        ("created", False),
    ],
)
def test_bad_response(path, value):
    obj = json.loads(RESPONSE)
    target = obj
    *parents, key = path.split(".")
    for k in parents:
        target = target[0] if k == "0" else target[k]
    target[key] = value
    with pytest.raises(ValueError):
        wire.to_sse(json.dumps(obj).encode())


def test_multiple_missing():
    obj = json.loads(RESPONSE)
    obj["choices"] *= 2
    with pytest.raises(ValueError):
        wire.completion(json.dumps(obj).encode())
    del obj["usage"]
    obj["choices"].pop()
    with pytest.raises(ValueError):
        wire.completion(json.dumps(obj).encode())


def test_official_optional_fields_absent():
    obj = json.loads(RESPONSE)
    obj["choices"][0].pop("logprobs")
    obj["usage"].pop("prompt_tokens_details")
    assert wire.completion(json.dumps(obj).encode())[0] == b"[-1,0,2,4,4]"


@pytest.fixture
def root(tmp_path):
    tmp_path.chmod(0o700)
    (tmp_path / "snapshot").mkdir()
    (tmp_path / "snapshot/input.json").write_bytes(wire.INPUT)
    return tmp_path


def approve(root, **kwargs):
    args = dict(reviewer="reviewer", decision="approve", reviewed=gate.proposal(root, RAW, DAY))
    return gate.approve(root, RAW, DAY, **(args | kwargs))


def tree(root):
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("stage", gate.STAGES)
def test_crash(root, stage):
    if stage == "approved":
        with pytest.raises(InterruptedError):
            approve(root, crash=stage)
        key = "0" * 32
    else:
        key = approve(root)
        with pytest.raises(InterruptedError):
            gate.dispatch(root, RAW, DAY, key, RESPONSE, crash=stage)
    before = tree(root)
    result = gate.recover(root, RAW, DAY, key, RESPONSE)
    assert result["status"] == ("synthetic_verified" if stage == "after_receipt" else "unknown")
    if stage != "after_receipt":
        assert result["frozen_fen"] == 100
    assert tree(root) == before
    with pytest.raises((ValueError, OSError)):
        approve(root)
    if stage == "approved":
        approved = json.loads((root / gate.SLOT / stage).read_bytes())["approval"]
        assert approved["decision"] == "approve" and approved["reviewer"] == "reviewer"
    if stage != "approved":
        with pytest.raises((ValueError, OSError)):
            gate.dispatch(root, RAW, DAY, key, RESPONSE)


def test_conflict(root):
    for overrides in (
        dict(reviewer="harness"),
        dict(decision="deny"),
        dict(reviewed={"action": "proc.exec"}),
    ):
        with pytest.raises(ValueError):
            approve(root, **overrides)
    key = approve(root)
    for stale in ("old-file-approval", "0" * 32):
        with pytest.raises(ValueError):
            gate.dispatch(root, RAW, DAY, stale, RESPONSE)

    def attempt(_):
        try:
            return gate.dispatch(root, RAW, DAY, key, RESPONSE)
        except (ValueError, OSError):
            return None

    with ThreadPoolExecutor(4) as pool:
        assert sum(bool(x) for x in pool.map(attempt, range(4))) == 1
    assert gate.recover(root, RAW, DAY, key, RESPONSE)["receipt"]["retained_fen"] == 100
    assert all(b"[-1,0" not in data for data in tree(root).values())
    (root / gate.SLOT / "after_consumed").write_bytes(b"{}")
    assert gate.recover(root, RAW, DAY, key, RESPONSE)["status"] == "unknown"


def test_approve_crash_validation(root):
    with pytest.raises(ValueError):
        approve(root, crash="reserved")
    assert not root.joinpath(gate.SLOT).exists()


def test_approve_slot_only_crash(root, monkeypatch):
    def fail(*args):
        raise InterruptedError

    monkeypatch.setattr(gate, "_create", fail)
    with pytest.raises(InterruptedError):
        approve(root)
    assert list((root / gate.SLOT).iterdir()) == []
    assert gate.recover(root, RAW, DAY, "0" * 32, RESPONSE) == {
        "status": "unknown",
        "frozen_fen": 100,
    }


def test_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "BASE", tmp_path / "isolated")
    env = probe.environment(1234, 5678)
    assert env["HOME"].startswith(str(tmp_path))
    assert all("KEY" not in key for key in env)
    assert probe.summarize(b'{"type":"text","part":{"text":"[-1,0,2,4,4]"}}')["verified"]


@pytest.mark.parametrize("mode", probe.MODES)
def test_mock_no_socket(mode, monkeypatch):
    from io import BytesIO

    report = {"trap": [], "requests": []}
    monkeypatch.setattr(probe, "date", type("Clock", (), {"today": staticmethod(lambda: DAY)}))
    monkeypatch.setattr(probe.time, "sleep", lambda seconds: None)

    def call(trap, method):
        cls = probe.handler(report, mode, wire.to_sse(RESPONSE), trap)
        request = object.__new__(cls)
        request.command = method
        request.path = "/chat/completions"
        request.headers = {"Content-Length": str(len(RAW))}
        request.rfile = BytesIO(RAW)
        request.wfile = BytesIO()
        request.connection = type("Socket", (), {"settimeout": lambda self, n: None})()
        codes = []
        request.send_response = codes.append
        request.send_error = codes.append
        request.send_header = lambda *args: None
        request.end_headers = lambda: None
        getattr(request, "do_" + method)()
        return codes

    assert call(True, "PATCH") == [403]
    assert call(False, "POST") == {
        "error500": [500],
        "error429": [429],
        "timeout": [],
        "close": [],
    }.get(mode, [200])
    assert call(False, "POST") == [403]
    assert [item["accepted"] for item in report["requests"]] == [True, False]


def _report(mode):
    base = {
        "external_interfaces": ["lo"],
        "external_probe": "OSError:101",
        "trap": [],
        "blocked": 0,
        "rc": 0,
    }
    wire_entry = {"post": True, "approved_path": True, "wire": {}, "accepted": True}
    if mode in ("normal", "fixture"):
        return base | {
            "requests": [wire_entry],
            "output": {
                "verified": True,
                "tokens": {"input": 512, "output": 12, "reasoning": 0},
            },
        }
    return base | {
        "requests": [wire_entry, wire_entry | {"accepted": False}],
        "blocked": 1,
        "rc": 1,
        "output": {"verified": False},
    }


def test_passed_contract():
    assert probe.passed(_report("normal"), "normal")
    assert probe.passed(_report("error500"), "error500")
    for key, value in (
        ("external_probe", "connected"),
        ("external_interfaces", ["lo", "eth0"]),
        ("trap", [{"path": 1}]),
    ):
        bad = _report("normal") | {key: value}
        assert not probe.passed(bad, "normal")
    too_many = _report("error500")
    too_many["requests"].append(dict(too_many["requests"][0]))
    too_many["blocked"] = 2
    assert not probe.passed(too_many, "error500")
    bad_tokens = _report("fixture")
    bad_tokens["output"]["tokens"]["output"] = 13
    assert not probe.passed(bad_tokens, "fixture")


def test_snapshot_change(root):
    key = approve(root)
    (root / "snapshot/input.json").write_bytes(b"[]")
    with pytest.raises(ValueError):
        gate.dispatch(root, RAW, DAY, key, RESPONSE)
    assert gate.recover(root, RAW, DAY, key, RESPONSE)["status"] == "unknown"


def test_lost_receipt(root):
    key = approve(root)
    gate.dispatch(root, RAW, DAY, key, RESPONSE)
    slot = root / gate.SLOT
    (slot / "after_receipt").rename(slot / "unrecognized")
    before = tree(root)
    assert gate.recover(root, RAW, DAY, key, RESPONSE) == {"status": "unknown", "frozen_fen": 100}
    with pytest.raises(ValueError):
        gate.dispatch(root, RAW, DAY, key, RESPONSE)
    assert tree(root) == before


def test_binding(root):
    key = approve(root)
    altered = RAW + b" "
    with pytest.raises(ValueError):
        gate.dispatch(root, altered, DAY, key, RESPONSE)
    with pytest.raises(ValueError):
        gate.dispatch(root, RAW, DAY, key, RESPONSE + b" ")
    with pytest.raises(ValueError):
        gate.dispatch(root, RAW, DAY, key, RESPONSE, crash="bad")
    assert not (root / gate.SLOT / "reserved").exists()
