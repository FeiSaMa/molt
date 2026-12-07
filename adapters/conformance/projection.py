"""A6 projection of source-reviewed evidence into public conformance records."""

import re
from collections.abc import Mapping
from dataclasses import fields

from .model import IdentityRecord, IdentityRef, Verdict, reject_substitution, validate_provenance

FORBIDDEN_KEYS = frozenset(
    {
        "prompt",
        "messages",
        "content",
        "credential",
        "token",
        "api_key",
        "stderr",
        "stdout_raw",
        "body",
    }
)
_IDENTITY_KEYS = frozenset(field.name for field in fields(IdentityRecord)) - {
    "harness_request_id_null_reason",
    "molt_execution_id",
}
_STRING_KEYS = _IDENTITY_KEYS | {
    "harness_request_id_null_reason",
    "adapter_revision",
    "authorization_ref",
    "capability_id",
    "case_id",
    "diagnostic_code",
    "evidence_ref",
    "evidence_test_id",
    "harness",
    "harness_version",
    "input_digest",
    "intent_digest",
    "manifest_digest",
    "output_digest",
    "result_digest",
    "scenario_id",
    "scope",
    "scope_limitation",
    "staged_bytes_digest",
    "deletions_digest",
    "verdict",
    "provenance_label",
    "reason",
}
_STRING_LIST_KEYS = {"capability_ids", "evidence_refs", "diagnostic_codes"}
ALLOWLIST = frozenset(_STRING_KEYS | _STRING_LIST_KEYS | {"diagnostic", "diagnostics"})


def assert_no_forbidden(record: object) -> None:
    """Reject forbidden keys, including inside nested objects and arrays."""
    if isinstance(record, Mapping):
        for key, value in record.items():
            if isinstance(key, str) and key.casefold() in FORBIDDEN_KEYS:
                raise ValueError(f"forbidden evidence key: {key.casefold()}")
            assert_no_forbidden(value)
    elif isinstance(record, (list, tuple)):
        for value in record:
            assert_no_forbidden(value)


def _code(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value):
        raise ValueError("diagnostic code must be normalized lowercase ASCII")
    return value


def diagnostic(code: str, message: str) -> dict[str, str]:
    """Bound a caller-redacted diagnostic. Never pass raw subprocess output here."""
    return {"code": _code(code), "message": "".join(message.splitlines())[:200]}


def _project_diagnostic(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping) or not isinstance(value.get("message"), str):
        raise ValueError("invalid diagnostic shape")
    return diagnostic(value.get("code"), value["message"])


def project(record: Mapping[str, object]) -> dict[str, object]:
    """Keep allowed fields and prevent nested data from entering scalar slots.

    Callers must supply typed references and source-reviewed, already redacted
    strings. The allowlist cannot identify a secret embedded in a string.
    """
    result = {}
    for key, value in record.items():
        if key not in ALLOWLIST:
            continue
        assert_no_forbidden(value)
        if key == "diagnostic":
            value = _project_diagnostic(value)
        elif key == "diagnostics":
            if not isinstance(value, (list, tuple)):
                raise ValueError("diagnostics must be a list")
            value = [_project_diagnostic(item) for item in value]
        elif key in _STRING_LIST_KEYS:
            if not isinstance(value, (list, tuple)) or not all(isinstance(x, str) for x in value):
                raise ValueError(f"{key} must contain strings only")
            value = [_code(item) for item in value] if key == "diagnostic_codes" else list(value)
        elif key == "diagnostic_code":
            value = _code(value)
        elif key == "provenance_label":
            value = validate_provenance(value).value
        elif key == "verdict":
            value = Verdict(value).value
        elif key in _IDENTITY_KEYS and isinstance(value, IdentityRef):
            reject_substitution(value.field, value.value, key, value.value)
            value = value.value
        elif value is not None and not isinstance(value, str):
            raise ValueError(f"{key} must be a string or null")
        result[key] = value
    return result
