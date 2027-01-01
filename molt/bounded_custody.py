"""Digest-only synthetic custody. Keep the returned anchor separately."""

import os
import tempfile
from pathlib import Path

from molt import bounded_gate as gate
from molt.bounded_run import _encode, _file, _private, _require, _sync_directory
from molt.bounded_wire import decode
from molt.core.hash import sha256_bytes
from molt.offline_actions import _locked_directory

LIMIT = 1024 * 1024


def _entry(path, *, private=True):
    data = _file(path, LIMIT, private=private)
    _require(len(data) <= LIMIT and (data or not private))
    return dict(size=len(data), sha256=sha256_bytes(data))


def _manifest(root, raw, day, key, response, observed):
    decision = gate._decision(root, raw, day, key)
    slot = root / gate.SLOT
    _private(slot)
    _require(
        gate._read(slot, "approved") == _encode(next(gate._journal(decision, None))[1]) + b"\n"
    )
    _require(sha256_bytes(response) == gate.FIXTURE)
    stages = {name: _entry(slot / name) for name in gate.STAGES if os.path.lexists(slot / name)}
    _require(list(stages) == list(gate.STAGES[: len(stages)]))
    ws, scope, req = gate._binding(root, decision)
    _private(ws)
    files = {}
    for path in sorted(ws.rglob("*")):
        _require(not path.is_symlink())
        if not path.is_dir():
            files[sha256_bytes(bytes(path.relative_to(ws)))] = _entry(path, private=False)
    revocation = None
    if os.path.lexists(root / "revoked"):
        gate._revocation(root, raw, day, key)
        revocation = _entry(root / "revoked")
    provider = decision["proposal"]["wire"]["provider_sha256"]
    _require(observed == [] or observed == [provider])
    _require(not observed or "after_provider_attempt" in stages)
    _require("after_response" not in stages or observed == [provider])
    _require(files)
    for stage, row in gate._journal(decision, response):
        if stage not in stages or stage == "after_receipt":
            break
        if stage == "after_response":
            digest = decode(gate._read(slot, stage))["response_hash"]
            _require(len(digest) == 64 and bytes.fromhex(digest).hex() == digest)
            if "after_verify" not in stages:
                row["response_hash"] = digest
        _require(gate._read(slot, stage) == _encode(row) + b"\n")
    records = {}
    if "reserved" in stages:
        audit = gate.consumption.recover_authorization(ws, req["run_id"], scope=scope)
        _require(audit["ledger_status"] == "intact")
        records = dict(
            intent=gate.line_digest(audit["intent"]) if audit["intent"] else None,
            consumption=gate.line_digest(audit["consumption"]) if audit["consumption"] else None,
            events=[gate.line_digest(event) for event in audit["events"]],
        )
        if "after_provider_attempt" in stages:
            _require(records["intent"] and records["consumption"] and records["events"])
    completed = False
    metadata = {}
    if "after_receipt" in stages:
        rows = {stage: decode(gate._read(slot, stage)) for stage in stages}
        final = gate._finish(ws, gate._object(root, decision), decision, response)
        gate._check(slot, dict(gate._journal(decision, response, final)))
        completed = gate.verify(root, raw, day, response, rows)
        metadata = gate.completion(response)[1]
    return dict(
        version=1,
        model_observation=dict(
            requested=decision["proposal"]["model"],
            source="synthetic fixture; export clock UTC",
            reported=metadata.get("provider_model", "unknown"),
            system_fingerprint=metadata.get("system_fingerprint", "unknown"),
            observed_at=gate.datetime.now(gate.UTC).isoformat(),
            response_hash=gate.FIXTURE if completed else None,
        ),
        provenance="synthetic",
        content="digests only; no credentials or payloads",
        approval=sha256_bytes(_encode(decision)),
        dispatch=gate.derive_dispatch_request_id(scope, req["run_id"]),
        stages=stages,
        coordinator_files=files,
        coordinator=records,
        revocation=revocation,
        observation=dict(source="loopback peer", reference="report#/upstream", hashes=observed),
        status="synthetic_verified" if completed else "unknown",
        retained_fen=100,
        unknown=["cost", "provider_version", "operator_identity", "external_authenticity"],
    )


def export(root, raw, day, key, response, observed, path):
    _private(root)
    _private(path.parent)
    repo = Path(__file__).resolve().parents[1]
    _require(not path.is_relative_to(repo) and not path.is_relative_to(root))
    with _locked_directory(root, shared=True):
        data = _encode(_manifest(root, raw, day, key, response, observed)) + b"\n"
    _require(len(data) <= LIMIT)
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        os.fchmod(tmp.fileno(), 0o600)
        _require(tmp.write(data) == len(data))
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, path)
    _sync_directory(path.parent)
    return sha256_bytes(data)


def verify_copy(path, anchor):
    _private(path.parent)
    data = _file(path, LIMIT, private=True)
    _require(len(data) <= LIMIT and sha256_bytes(data) == anchor)
    manifest = decode(data, limit=LIMIT)
    _require(manifest["status"] in ("synthetic_verified", "unknown"))
    _require(manifest["coordinator_files"])
    for item in [*manifest["coordinator_files"].values(), *manifest["stages"].values()]:
        _require(0 <= item["size"] <= LIMIT)
        digest = item["sha256"]
        _require(len(digest) == 64 and bytes.fromhex(digest).hex() == digest)
    _require(data == _encode(manifest) + b"\n" and manifest["version"] == 1)
    _require(manifest["provenance"] == "synthetic" and manifest["retained_fen"] == 100)
    stages = manifest["stages"]
    _require("approved" in stages and set(stages) == set(gate.STAGES[: len(stages)]))
    if manifest["status"] == "synthetic_verified":
        _require("after_receipt" in stages and len(manifest["coordinator"]["events"]) == 2)
    return manifest
