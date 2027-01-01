"""ADR-0049 synthetic rehearsal. Only trusted local, private parent directories."""

import json
import os
import stat
import tempfile
from pathlib import Path

from molt.core.hash import sha256_bytes, tree_hash_from_files

INPUT = b"[4,-1,2,4,0]"
MODEL = "deepseek-flash"
REFERENCE = "tp-env:DEEPSEEK_API_TEST_KEY"
TARGET = ("https://api.deepseek.com:443", "POST", "/chat/completions")
FAULTS = (
    "none",
    "timeout",
    "429",
    "500",
    "redirect",
    "wrong_endpoint",
    "invalid_json",
    "model_mismatch",
    "excess_usage",
    "long_output",
    "wrong_answer",
    "missing_usage",
    "unknown",
    "cost_unavailable",
    "missing_credential",
    "thinking",
    "extra_context",
    "finish_reason",
    "extra_field",
    "missing_choice",
    "bad_role",
    "prompt_tokens",
)


def _require(condition):
    if not condition:
        raise ValueError("bounded rehearsal rejected")


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _numbers(raw, limit):
    _require(type(raw) is bytes and len(raw) <= limit)
    try:
        values = json.loads(raw.decode("ascii"))
        _require(type(values) is list and all(type(x) is int for x in values))
        _require(_encode(values) == raw)
        return values
    except (ValueError, RecursionError):
        pass
    raise ValueError("invalid synthetic array")


def expected(raw):
    return _encode(sorted(_numbers(raw, 1024)))


def verify(raw, answer):
    return _encode(_numbers(answer, 128)) == expected(raw)


def _file(path, limit, private=False):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        if private:
            _require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600)
        return f.read(limit + 1)


def snapshot(directory: Path):
    _require(directory.is_absolute() and directory.resolve() == directory)
    _require(list(directory.iterdir()) == [directory / "input.json"])
    raw = _file(directory / "input.json", 1024)
    _require(raw == INPUT)
    return raw


def request():
    return {
        "model": MODEL,
        "thinking": {"type": "disabled"},
        "stream": False,
        "max_tokens": 128,
        "messages": [
            {"role": "system", "content": "Return only compact JSON."},
            {"role": "user", "content": "Sort ascending: " + INPUT.decode()},
        ],
    }


def validate(target, body):
    _require(target == TARGET and type(body) is bytes and len(body) <= 8192)
    _require(len(body) <= 1024 and body == _encode(request()))


def real_run(*args, **kwargs):
    raise PermissionError("real entry closed")


def _fixture(fault):
    if fault in ("timeout", "unknown"):
        return None, b""
    if fault in ("429", "500", "redirect"):
        return {"429": 429, "500": 500, "redirect": 307}[fault], b""
    if fault == "invalid_json":
        return 200, b"{"
    answer = "[-1,0,2,4,4]"
    if fault == "long_output":
        answer += " " * 128
    if fault == "wrong_answer":
        answer = "[]"
    response = {
        "model": MODEL if fault != "model_mismatch" else "other",
        "choices": [
            {
                "message": {"role": "user" if fault == "bad_role" else "assistant", "content": answer},
                "finish_reason": "length" if fault == "finish_reason" else "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 1025 if fault == "prompt_tokens" else 64,
            "completion_tokens": 129 if fault == "excess_usage" else 12,
        },
    }
    if fault == "missing_choice":
        response["choices"] = []
    if fault == "extra_field":
        response["extra"] = True
    if fault == "missing_usage":
        del response["usage"]
    return 200, _encode(response)


def _mock(target, body, fault):
    validate(target, body)
    return _fixture(fault)


def _simulate(fault, price, present, replay):
    payload = request()
    target = TARGET
    if fault == "thinking":
        payload["thinking"]["type"] = "enabled"
    if fault == "extra_context":
        payload["messages"].append({"role": "user", "content": "extra"})
    if fault == "wrong_endpoint":
        target = ("https://invalid.invalid", *TARGET[1:])
    body = _encode(payload)
    digest = sha256_bytes(INPUT)
    row = dict(
        namespace="bounded-mock-v1",
        synthetic=True,
        task="integer-sort/v1",
        input_hash=digest,
        snapshot_hash=tree_hash_from_files({"input.json": digest}),
        request_hash=sha256_bytes(body),
        request_bytes=len(body),
        input_token_estimate=len(body),
        target=list(target),
        credential_ref=REFERENCE,
        credential_present=present,
        requested_model=MODEL,
        reported_model=None,
        model_version_pinning="unverified",
        alias_drift_risk="high",
        real_entry_enabled=False,
        local_budget_cap_cny=1,
        real_hard_budget_guaranteed=False,
        actual_cost="unknown",
        mock_price_fen=price,
        reserved_fen=0,
        attempts=0,
        retries=0,
        usage=None,
        usage_source=None,
        expected_hash=sha256_bytes(expected(INPUT)),
        actual_hash=None,
        verified=False,
        fault=fault,
        status="denied",
        stage="credential",
        unknown=["actual_model_version", "actual_cost", "remote_requests", "input_consumption"],
    )
    if fault == "missing_credential":
        _require(not present)
        return row
    if not present:
        _require(fault == "missing_credential")
        return row
    row["stage"] = "budget"
    if not 0 <= price <= 100:
        return row
    row["stage"] = "request"
    try:
        validate(target, body)
    except ValueError:
        return row
    row.update(attempts=1, reserved_fen=100, status="unknown", stage="dispatch")
    status, raw = _fixture(fault) if replay else _mock(target, body, fault)
    row["http_status"] = status
    if status is None:
        row["unknown"].append("mock_delivery")
        return row
    row.update(status="failed", stage="http")
    if status != 200:
        return row
    row["stage"] = "response"
    try:
        reply = json.loads(raw)
        _require(reply["model"] in (MODEL, "other"))
        row["reported_model"] = reply["model"]
        _require(reply["model"] == MODEL)
        row["stage"] = "usage"
        usage = reply["usage"]
        _require(set(usage) == {"prompt_tokens", "completion_tokens"})
        row.update(usage=usage, usage_source="provider_self_report")
        for key, limit in (("prompt_tokens", 1024), ("completion_tokens", 128)):
            _require(type(usage[key]) is int and 0 < usage[key] <= limit)
        row["stage"] = "verification"
        (choice,) = reply["choices"]
        _require(choice["finish_reason"] == "stop")
        _require(set(reply) == {"model", "choices", "usage"})
        _require(set(choice) == {"message", "finish_reason"})
        message = choice["message"]
        _require(set(message) == {"role", "content"} and message["role"] == "assistant")
        _require(type(message["content"]) is str)
        answer = message["content"].encode()
        row["actual_hash"] = sha256_bytes(answer)
        _require(verify(INPUT, answer))
    except (ValueError, KeyError, TypeError):
        return row
    row["verified"] = True
    if fault == "cost_unavailable":
        row.update(status="unknown", stage="cost")
        row["unknown"].append("mock_cost")
    else:
        row.update(status="mock_verified", stage="complete", reserved_fen=0, mock_cost_fen=price)
    return row


def _canonical(fault, price, present, *, replay=False):
    _require(type(fault) is str and fault in FAULTS)
    _require(type(price) is int and type(present) is bool)
    _require((fault == "missing_credential") == (not present))
    return _encode(_simulate(fault, price, present, replay))


def _private(path):
    _require(path.is_absolute() and path.resolve() == path)
    info = path.stat()
    _require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700)


def review(run: Path):
    _private(run)
    _require(list(run.iterdir()) == [run / "evidence.json"])
    raw = _file(run / "evidence.json", 8192, True)
    row = json.loads(raw)
    _require(
        raw
        == _canonical(row["fault"], row["mock_price_fen"], row["credential_present"], replay=True)
    )
    return row


def _sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def rehearse(snapshot_dir: Path, run: Path, *, credential=REFERENCE, fault="none", price_fen=1):
    """A fresh directory name identifies one Run. Never reuse a claimed directory."""
    snapshot(snapshot_dir)
    _private(run.parent)
    _require(run.is_absolute() and run.name not in ("", ".."))
    _require(type(fault) is str and fault in FAULTS)
    _require(type(price_fen) is int)
    present = (type(credential) is bytes and bool(credential)) or (
        type(credential) is str and credential == REFERENCE
    )
    if not present:
        fault = "missing_credential"
    run.mkdir(mode=0o700)
    _sync_directory(run.parent)
    _private(run)
    raw = _canonical(fault, price_fen, present and fault != "missing_credential")
    with tempfile.NamedTemporaryFile(dir=run, delete=False) as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.link(f.name, run / "evidence.json")
    os.unlink(f.name)
    _sync_directory(run)
    return review(run)
