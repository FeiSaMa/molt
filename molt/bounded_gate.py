"""One fixed synthetic slot per trusted experiment root. No transport."""

import uuid
from pathlib import Path

from molt.bounded_run import INPUT, _encode, _file, _private, _require, _sync_directory, snapshot
from molt.bounded_wire import MODEL, TASK, completion, normalize
from molt.core.hash import sha256_bytes, tree_hash_from_files
from molt.offline_actions import _create, _locked_directory
from molt.permissions import _same_actor

SLOT = "p2-4.synthetic.model.invoke"
STAGES = (
    "approved",
    "reserved",
    "after_intent",
    "after_consumed",
    "after_send_started",
    "after_provider_attempt",
    "after_response",
    "after_verify",
    "after_terminal",
    "after_receipt",
)
FIXTURE = "fbbefa2a4e6094f2c950e4d2932dc6ad550d0c440bf58198e8ac09ec908b66bf"


def proposal(root: Path, raw, day):
    _private(root)
    snapshot(root / "snapshot")
    _, wire = normalize(raw, day)
    return dict(
        action=SLOT,
        root_hash=sha256_bytes(bytes(root)),
        task_hash=sha256_bytes(TASK.encode()),
        snapshot_hash=tree_hash_from_files({"input.json": sha256_bytes(INPUT)}),
        provider="deepseek",
        model=MODEL,
        wire=wire,
        fen=100,
        attempts=1,
        retries=0,
        actor="harness",
        fixture_hash=FIXTURE,
    )


def _journal(approval, response):
    identity = sha256_bytes(_encode(approval))
    anchor = identity
    for stage in STAGES:
        row = dict(stage=stage, previous=anchor, consumption_id=identity)
        if stage == "approved":
            row["approval"] = approval
        if stage == "reserved":
            row["reserved_fen"] = 100
        if stage == "after_provider_attempt":
            row["synthetic_attempts"] = 1
        if stage == "after_response":
            row["response_hash"] = sha256_bytes(response)
        if stage == "after_verify":
            _, row["verification"] = completion(response)
        if stage == "after_terminal":
            row["status"] = "synthetic_verified"
        if stage == "after_receipt":
            row.update(retained_fen=100, cost="unknown", retries=0)
        anchor = sha256_bytes(_encode(row))
        yield stage, row


def _read(slot, stage):
    return _file(slot / stage, 16384, private=True)


def _approval(root, raw, day, key):
    slot = root / SLOT
    _private(slot)
    _require(type(key) is str and uuid.UUID(key).hex == key)
    return dict(
        proposal=proposal(root, raw, day),
        approval_hash=sha256_bytes(key.encode()),
        reviewer="reviewer",
        decision="approve",
    )


def approve(root, raw, day, *, reviewer, decision, reviewed, crash=None):
    _require(crash in (None, "approved"))
    obj = proposal(root, raw, day)
    _require(
        reviewer == "reviewer" and not _same_actor(reviewer, obj["actor"]) and decision == "approve"
    )
    _require(_encode(reviewed) == _encode(obj))
    with _locked_directory(root):
        slot = root / SLOT
        slot.mkdir(mode=0o700)
        _sync_directory(root)
        key = uuid.uuid4().hex
        approval = _approval(root, raw, day, key)
        _create(slot / "approved", next(_journal(approval, None))[1])
        if crash == "approved":
            raise InterruptedError
        return key


def _check(slot, rows):
    _require(set(slot.iterdir()) == {slot / name for name in rows})
    for stage, row in rows.items():
        _require(_read(slot, stage) == _encode(row) + b"\n")


def dispatch(root, raw, day, key, response, *, crash=None):
    _private(root)
    with _locked_directory(root):
        approval = _approval(root, raw, day, key)
        slot = root / SLOT
        _require(crash is None or crash in STAGES[1:])
        _require(type(response) is bytes and sha256_bytes(response) == FIXTURE)
        rows = {}
        for stage, row in _journal(approval, response):
            if stage != "approved":
                _check(slot, rows)
                _create(slot / stage, row)
            rows[stage] = row
            _check(slot, rows)
            if crash == stage:
                raise InterruptedError
        return rows["after_receipt"]


def recover(root, raw, day, key, response):
    try:
        _private(root)
        with _locked_directory(root, shared=True):
            approval = _approval(root, raw, day, key)
            _require(type(response) is bytes and sha256_bytes(response) == FIXTURE)
            rows = dict(_journal(approval, response))
            _check(root / SLOT, rows)
            return dict(status="synthetic_verified", receipt=rows["after_receipt"])
    except (OSError, ValueError, TypeError):
        return dict(status="unknown", frozen_fen=100)
