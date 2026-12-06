"""Durable local observations and allowlisted inspection."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from adapters.conformance.model import (
    HARNESSES_NULL_REASONS,
    IdentityError,
    IdentityRecord,
    ProvenanceError,
    ProvenanceLabel,
    validate_identity_domains,
    validate_provenance,
)
from adapters.conformance.projection import assert_no_forbidden, project

from .errors import AdapterError

_ID_KEYS = (
    "adapter_record_id", "molt_state_id", "molt_snapshot_id", "molt_kernel_request_id",
    "harness_request_id", "harness_request_id_null_reason", "opencode_session_id",
    "opencode_user_item_id", "opencode_assistant_result_id", "caller_correlation_ref",
)
_SECTIONS = ("input", "dispatch", "result", "commit", "evidence")
_REQUIRED = {*_ID_KEYS, *_SECTIONS, "record_version", "adapter_revision"}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate record field")
        result[key] = value
    return result


def _validate(data):
    if (
        not isinstance(data, dict) or not _REQUIRED <= data.keys()
        or type(data["record_version"]) is not int or data["record_version"] != 1
        or not isinstance(data["adapter_revision"], str) or not data["adapter_revision"].strip()
        or any(not isinstance(data[key], dict) for key in _SECTIONS)
        or data["harness_request_id"] is not None
        or data["harness_request_id_null_reason"] != HARNESSES_NULL_REASONS["opencode"]
        or "molt_execution_id" in data
    ):
        raise AdapterError("record_invalid", "invalid record fields")
    try:
        validate_identity_domains(IdentityRecord(**{key: data[key] for key in _ID_KEYS}))
        # File names in the private prepared input are data rather than evidence keys.
        assert_no_forbidden({key: data[key] for key in ("dispatch", "result", "commit", "evidence")})
    except (IdentityError, ValueError, RecursionError):
        raise AdapterError("record_invalid", "invalid record facts") from None
    return data


def atomic_write(path: Path, payload: bytes) -> None:
    """Publish bytes durably and verify the exact published digest."""
    path = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".opencode-", delete=False) as file:
            temporary = Path(file.name)
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        temporary = None
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").digest() != hashlib.sha256(payload).digest():
                raise OSError("readback mismatch")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write(path: Path, record: dict) -> None:
    _validate(record)
    try:
        payload = (json.dumps(record, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        atomic_write(path, payload)
    except (OSError, ValueError, TypeError, RecursionError):
        raise AdapterError("record_invalid", "cannot persist record") from None


def load(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_bytes(), object_pairs_hook=_unique)
        # Reject NaN and infinity even if they occur in an unknown field.
        json.dumps(data, allow_nan=False)
    except FileNotFoundError:
        raise AdapterError("record_invalid", "missing") from None
    except (OSError, ValueError, RecursionError):
        raise AdapterError("record_invalid", "unreadable or corrupt") from None
    return _validate(data)


def outcome_of(record: dict) -> str:
    if record["input"].get("verified") is not True:
        return "input_unavailable"
    dispatch, result, commit = record["dispatch"], record["result"], record["commit"]
    if dispatch.get("state") in (None, "not_sent"):
        return "dispatch_not_sent"
    if dispatch.get("state") != "accepted" or not (
        record["opencode_session_id"] and record["opencode_user_item_id"]
    ):
        return "dispatch_unknown"
    if result.get("terminal") == "failed":
        return "execution_failed"
    if result.get("terminal") != "completed":
        return "execution_unknown"
    digest = result.get("result_digest")
    if (result.get("verified") is not True or not record["opencode_assistant_result_id"]
            or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
        return "result_unavailable"
    if commit.get("state") == "conflict":
        return "commit_conflict"
    if commit.get("state") == "unknown":
        return "commit_unknown"
    return "complete"


_FACT_KEYS = {
    "input": {"verified", "input_digest"},
    "dispatch": {"state", "intent_digest", "request_digest", "diagnostic_code"},
    "result": {"terminal", "verified", "result_digest"},
    "commit": {"state", "diagnostic_code", "request_status"},
    "evidence": {"scope"},
}


def facts_of(data: dict) -> dict:
    facts = project({key: data[key] for key in (*_ID_KEYS, "adapter_revision")})
    for section, keys in _FACT_KEYS.items():
        facts[section] = {
            key: val for key, val in data[section].items()
            if key in keys and type(val) in (str, bool)
        }
    return facts


# Each label authorizes only the corresponding evidence scope. A unit test
# cannot publish a kernel or real-harness verification claim.
_CLAIM_SCOPE = {
    ProvenanceLabel.REAL_BINARY_NO_TURN_ZERO_PROVIDER_REQUESTS: "no_turn_zero_provider_requests",
    ProvenanceLabel.REAL_HARNESS_SYNTHETIC_FIXTURE_TURN_ZERO_MODEL: "fixture_turn_zero_model",
    ProvenanceLabel.SYNTHETIC_HARNESS_REAL_KERNEL: "synthetic_harness_real_kernel",
    ProvenanceLabel.UNIT_NO_KERNEL_NO_HARNESS: "unit",
    ProvenanceLabel.HISTORICAL_INVESTIGATION_NOT_CURRENT_REVISION: "historical",
    ProvenanceLabel.CALLER_MEDIATED: "caller_mediated",
    ProvenanceLabel.DOCUMENTATION_ONLY: "documentation",
}


def publish_evidence(evidence: dict, claim_scope: str) -> dict:
    label = validate_provenance(evidence.get("provenance_label"))
    if _CLAIM_SCOPE[label] != claim_scope or evidence.get("scope", claim_scope) != claim_scope:
        raise ProvenanceError("claim exceeds its primary provenance scope")
    return project({**evidence, "scope": claim_scope})
