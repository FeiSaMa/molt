"""Identity domains and the frozen v0 conformance catalog."""

import json
from collections import Counter
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import Path
from typing import Any


class Verdict(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"
    NOT_APPLICABLE = "not_applicable"
    NOT_IMPLEMENTED = "not_implemented"


class Layer(StrEnum):
    L1 = "L1"
    L2 = "L2"
    L3 = "L3"
    L4 = "L4"


class ProvenanceLabel(StrEnum):
    REAL_BINARY_NO_TURN_ZERO_PROVIDER_REQUESTS = "real_binary_no_turn_zero_provider_requests"
    REAL_HARNESS_SYNTHETIC_FIXTURE_TURN_ZERO_MODEL = (
        "real_harness_synthetic_fixture_turn_zero_model"
    )
    SYNTHETIC_HARNESS_REAL_KERNEL = "synthetic_harness_real_kernel"
    UNIT_NO_KERNEL_NO_HARNESS = "unit_no_kernel_no_harness"
    HISTORICAL_INVESTIGATION_NOT_CURRENT_REVISION = "historical_investigation_not_current_revision"
    CALLER_MEDIATED = "caller_mediated"
    DOCUMENTATION_ONLY = "documentation_only"


class CapabilityStatus(StrEnum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    UNVERIFIED = "unverified"
    NOT_APPLICABLE = "not_applicable"


class IdentityError(ValueError):
    """An identity is invalid for its designated domain."""


class CatalogError(ValueError):
    """The catalog violates the frozen contract."""


class ProvenanceError(CatalogError):
    """A primary provenance label is absent or invalid."""


class ClaimError(RuntimeError):
    """A dispatch claim could not be acquired, verified or advanced."""


@dataclass(frozen=True, slots=True)
class IdentityRef:
    """An identity with its originating field attached for transfer between records."""

    field: str
    value: str


@dataclass(frozen=True, slots=True)
class IdentityRecord:
    adapter_record_id: str | IdentityRef
    molt_state_id: str | IdentityRef
    molt_snapshot_id: str | IdentityRef
    caller_correlation_ref: str | IdentityRef | None = None
    molt_kernel_request_id: str | IdentityRef | None = None
    harness_request_id: str | IdentityRef | None = None
    opencode_session_id: str | IdentityRef | None = None
    opencode_user_item_id: str | IdentityRef | None = None
    opencode_assistant_result_id: str | IdentityRef | None = None
    codex_thread_id: str | IdentityRef | None = None
    codex_turn_id: str | IdentityRef | None = None
    harness_request_id_null_reason: str | None = None
    molt_execution_id: None = None


_NON_IDENTITY_FIELDS = {"harness_request_id_null_reason", "molt_execution_id"}
_IDENTITY_FIELDS = {field.name for field in fields(IdentityRecord)} - _NON_IDENTITY_FIELDS
_REQUIRED_IDENTITIES = {"adapter_record_id", "molt_state_id", "molt_snapshot_id"}
HARNESSES_NULL_REASONS = {
    "opencode": "no_verified_original_request_identity",
    "codex": "original_request_identity_unverified",
}


def reject_substitution(a_field: str, a_value: str, b_field: str, b_value: str) -> None:
    """Check source and destination domains without treating equal values as authority."""
    if a_field not in _IDENTITY_FIELDS or b_field not in _IDENTITY_FIELDS or a_field != b_field:
        raise IdentityError("identity domain substitution")
    if not _nonblank(a_value) or not _nonblank(b_value):
        raise IdentityError("empty identity")


def validate_identity_domains(record: IdentityRecord) -> None:
    if record.molt_execution_id is not None:
        raise IdentityError("molt_execution_id must be null in a compatibility envelope")
    for field in sorted(_IDENTITY_FIELDS):
        value = getattr(record, field)
        if isinstance(value, IdentityRef):
            reject_substitution(value.field, value.value, field, value.value)
            value = value.value
        if value is None and field not in _REQUIRED_IDENTITIES:
            continue
        if not _nonblank(value):
            raise IdentityError(f"{field} must be a nonblank identity")

    harnesses = [
        harness
        for harness in HARNESSES_NULL_REASONS
        if any(
            field.startswith(harness + "_") and getattr(record, field) is not None
            for field in _IDENTITY_FIELDS
        )
    ]
    if len(harnesses) > 1:
        raise IdentityError("an identity record cannot mix native harness domains")
    reason = record.harness_request_id_null_reason
    if record.harness_request_id is not None:
        if reason is not None:
            raise IdentityError("an identified harness request cannot have a null reason")
    elif harnesses and reason != HARNESSES_NULL_REASONS[harnesses[0]]:
        raise IdentityError("wrong or missing null reason for harness request identity")
    elif reason is not None and reason not in HARNESSES_NULL_REASONS.values():
        raise IdentityError("unknown harness request identity null reason")


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_provenance(label: object) -> ProvenanceLabel:
    """Return the single primary label or fail closed."""
    try:
        return ProvenanceLabel(label)
    except ValueError:
        raise ProvenanceError("missing or unknown primary provenance label") from None


_DEFAULT_CATALOG = Path(__file__).with_name("scenarios.json")
_L2_DISTRIBUTION = {"reads": 3, "writes": 5, "dispatch": 7, "result": 5}
_FROZEN_COUNTS = {
    "scenarios": 13,
    "l1_groups_per_adapter": 7,
    "required_l2_cases_per_adapter": 20,
    "l1_groups_total": 14,
    "required_l2_cases_total": 40,
    "required_l2_distribution": _L2_DISTRIBUTION,
}


@dataclass(frozen=True, slots=True)
class CatalogReport:
    scenario_count: int
    l1_group_count: int
    required_l2_count: int
    optional_l2_count: int
    l2_distribution: dict[str, int]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for field, value in pairs:
        if field in result:
            raise CatalogError("duplicate JSON field in catalog")
        result[field] = value
    return result


def load_catalog(path: str | Path = _DEFAULT_CATALOG) -> dict[str, Any]:
    """Read the catalog. Use validate_catalog to check its contract."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except (OSError, ValueError) as exc:
        raise CatalogError("cannot read catalog JSON") from exc
    if not isinstance(data, dict):
        raise CatalogError("catalog must be a JSON object")
    return data


def _rows(catalog: dict[str, Any], section: str) -> list[dict[str, Any]]:
    rows = catalog.get(section)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise CatalogError(f"{section} must be a list of objects")
    return rows


def _closed_list(catalog: dict[str, Any], field: str, values: type[StrEnum]) -> None:
    entries = catalog.get(field)
    expected = {member.value for member in values}
    if (
        not isinstance(entries, list)
        or len(entries) != len(expected)
        or not all(isinstance(entry, str) for entry in entries)
        or set(entries) != expected
    ):
        error = ProvenanceError if field == "provenance_labels" else CatalogError
        raise error(f"{field} must list each allowed value exactly once")


def _validate_row(row: dict[str, Any], id_field: str, seen: set[str]) -> None:
    row_id = row.get(id_field)
    if not _nonblank(row_id) or row_id in seen:
        raise CatalogError(f"missing or duplicate {id_field}")
    seen.add(row_id)
    if not _nonblank(row.get("expected_invariant")):
        raise CatalogError(f"missing expected_invariant for {row_id}")
    if "verdict" in row:
        try:
            verdict = Verdict(row["verdict"])
        except ValueError:
            raise CatalogError(f"unknown verdict for {row_id}") from None
        if verdict == Verdict.NOT_APPLICABLE and not _nonblank(row.get("reason")):
            raise CatalogError(f"not_applicable requires a reason for {row_id}")
    if "provenance_label" in row:
        validate_provenance(row["provenance_label"])


def validate_catalog(catalog: dict[str, Any] | None = None) -> CatalogReport:
    """Validate catalog shape, verdicts, provenance, and frozen coverage counts."""
    if catalog is None:
        catalog = load_catalog()
    if catalog.get("frozen_counts") != _FROZEN_COUNTS:
        raise CatalogError("frozen_counts differ from the v0 contract")
    _closed_list(catalog, "layers", Layer)
    _closed_list(catalog, "verdicts", Verdict)
    _closed_list(catalog, "provenance_labels", ProvenanceLabel)

    scenarios = _rows(catalog, "scenarios")
    groups = _rows(catalog, "l1_groups")
    cases = _rows(catalog, "l2_cases")
    seen: set[str] = set()
    for row in scenarios:
        _validate_row(row, "scenario_id", seen)
    scenario_ids = seen.copy()
    for row in groups:
        _validate_row(row, "case_id", seen)
        if row.get("layer") != Layer.L1 or row.get("required") is not True:
            raise CatalogError("every L1 group must be required and use layer L1")

    distribution: Counter[str] = Counter()
    optional = 0
    for row in cases:
        _validate_row(row, "case_id", seen)
        scenario_id, separator, case_name = row["case_id"].partition(".")
        if not separator or not case_name or scenario_id not in scenario_ids:
            raise CatalogError("each L2 case must name a catalog scenario")
        if row.get("layer") != Layer.L2 or type(row.get("required")) is not bool:
            raise CatalogError("every L2 case must use layer L2 and set required to a boolean")
        category = row.get("category")
        if not isinstance(category, str) or category not in _L2_DISTRIBUTION:
            raise CatalogError("unknown L2 case category")
        if row["required"]:
            distribution[category] += 1
        else:
            optional += 1

    if (
        len(scenarios) != _FROZEN_COUNTS["scenarios"]
        or len(groups) != _FROZEN_COUNTS["l1_groups_per_adapter"]
        or distribution != _L2_DISTRIBUTION
    ):
        raise CatalogError("catalog coverage differs from the frozen counts")
    return CatalogReport(
        len(scenarios), len(groups), sum(distribution.values()), optional, dict(distribution)
    )
