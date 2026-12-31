"""Strict loaders and validators for dispatch-policy evaluation inputs.

All inputs are closed-schema JSON / JSONL.  Validation fails closed with
``ValidationError`` listing every problem found; callers must not fall back to
partial data.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

TASK_CATEGORIES = (
    "dispatch_decomposition",
    "remote_maintenance",
    "web_information_retrieval",
    "complex_code_review",
    "long_toolchain_background",
)

PROVENANCE_VALUES = ("synthetic", "desensitized")
POLICY_KINDS = ("static", "dynamic_quota")

THRESHOLD_KEYS = (
    "min_success_rate",
    "max_manual_correction_rate",
    "max_p95_latency_ms",
    "max_avg_cost_usd",
    "max_learning_buffer_violations",
    "min_success_rate_margin",
)


class ValidationError(Exception):
    """Raised when any input fails strict validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = tuple(errors)
        super().__init__("; ".join(self.errors))


@dataclass(frozen=True)
class Task:
    task_id: str
    category: str
    title: str
    prompt_ref: str
    input_refs: tuple[str, ...]
    acceptance: str
    min_repeats: int
    provenance: str
    notes: str | None = None


@dataclass(frozen=True)
class Suite:
    suite_id: str
    snapshot_id: str
    generation: str
    tasks: tuple[Task, ...]
    description: str | None = None


@dataclass(frozen=True)
class Policy:
    id: str
    kind: str
    description: str
    params: dict[str, Any]


@dataclass(frozen=True)
class PolicySet:
    snapshot_id: str
    generation: str
    baseline_policy_id: str
    thresholds: dict[str, Any]
    policies: tuple[Policy, ...]
    description: str | None = None


@dataclass(frozen=True)
class Observation:
    task_id: str
    policy_id: str
    run_id: str
    attempt: int
    success: bool
    manual_correction: bool
    latency_ms: float | int
    input_tokens: int
    output_tokens: int
    cost_usd: float | int
    learning_buffer_violation: bool
    evidence_ref: str | None = None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _check_keys(
    obj: dict[str, Any],
    required: tuple[str, ...],
    optional: tuple[str, ...],
    where: str,
    errors: list[str],
) -> None:
    allowed = set(required) | set(optional)
    for key in sorted(required):
        if key not in obj:
            errors.append(f"{where}: missing field '{key}'")
    for key in sorted(obj):
        if key not in allowed:
            errors.append(f"{where}: unknown field '{key}'")


def _read_json_object(path: Path, where: str, errors: list[str]) -> dict[str, Any] | None:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        errors.append(f"{where}: cannot read file: {exc}")
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        errors.append(f"{where}: invalid JSON: {exc}")
        return None
    if not isinstance(data, dict):
        errors.append(f"{where}: top-level value must be an object")
        return None
    return data


def _check_identifiers(obj: dict[str, Any], where: str, errors: list[str]) -> None:
    for key in ("snapshot_id", "generation"):
        if key in obj and not _is_nonempty_str(obj[key]):
            errors.append(f"{where}: '{key}' must be a non-empty string")


def load_suite(path: str | Path) -> Suite:
    """Load and strictly validate a task-suite JSON document."""
    errors: list[str] = []
    data = _read_json_object(Path(path), "suite", errors)
    if data is None:
        raise ValidationError(errors)

    _check_keys(
        data,
        required=("schema_version", "suite_id", "snapshot_id", "generation", "tasks"),
        optional=("description",),
        where="suite",
        errors=errors,
    )
    if "schema_version" in data and data["schema_version"] != SCHEMA_VERSION:
        errors.append(f"suite: schema_version must be {SCHEMA_VERSION}")
    for key in ("suite_id", "snapshot_id", "generation"):
        if key in data and not _is_nonempty_str(data[key]):
            errors.append(f"suite: '{key}' must be a non-empty string")
    if "description" in data and not _is_nonempty_str(data["description"]):
        errors.append("suite: 'description' must be a non-empty string")

    tasks: list[Task] = []
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        errors.append("suite: 'tasks' must be a non-empty list")
        raw_tasks = []

    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_tasks):
        where = f"suite.tasks[{index}]"
        if not isinstance(raw, dict):
            errors.append(f"{where}: must be an object")
            continue
        _check_keys(
            raw,
            required=(
                "task_id",
                "category",
                "title",
                "prompt_ref",
                "input_refs",
                "acceptance",
                "min_repeats",
                "provenance",
            ),
            optional=("notes",),
            where=where,
            errors=errors,
        )
        task_id = raw.get("task_id")
        if not _is_nonempty_str(task_id):
            errors.append(f"{where}: 'task_id' must be a non-empty string")
            task_id = ""
        elif task_id in seen_ids:
            errors.append(f"{where}: duplicate task_id '{task_id}'")
        else:
            seen_ids.add(task_id)

        category = raw.get("category")
        if category not in TASK_CATEGORIES:
            errors.append(
                f"{where}: 'category' must be one of {', '.join(TASK_CATEGORIES)}"
            )
        title = raw.get("title")
        if not _is_nonempty_str(title):
            errors.append(f"{where}: 'title' must be a non-empty string")
        prompt_ref = raw.get("prompt_ref")
        if not _is_nonempty_str(prompt_ref):
            errors.append(f"{where}: 'prompt_ref' must be a non-empty string")
        input_refs = raw.get("input_refs")
        if not isinstance(input_refs, list) or not all(
            _is_nonempty_str(item) for item in input_refs
        ):
            errors.append(f"{where}: 'input_refs' must be a list of non-empty strings")
            input_refs = []
        acceptance = raw.get("acceptance")
        if not _is_nonempty_str(acceptance):
            errors.append(f"{where}: 'acceptance' must be a non-empty string")
        min_repeats = raw.get("min_repeats")
        if not _is_int(min_repeats) or min_repeats < 1:
            errors.append(f"{where}: 'min_repeats' must be an integer >= 1")
            min_repeats = 0
        provenance = raw.get("provenance")
        if provenance not in PROVENANCE_VALUES:
            errors.append(
                f"{where}: 'provenance' must be one of {', '.join(PROVENANCE_VALUES)}"
            )
        notes = raw.get("notes")
        if "notes" in raw and not _is_nonempty_str(notes):
            errors.append(f"{where}: 'notes' must be a non-empty string when present")

        if not errors:
            tasks.append(
                Task(
                    task_id=task_id,
                    category=category,
                    title=title,
                    prompt_ref=prompt_ref,
                    input_refs=tuple(input_refs),
                    acceptance=acceptance,
                    min_repeats=min_repeats,
                    provenance=provenance,
                    notes=notes,
                )
            )

    if errors:
        raise ValidationError(errors)
    return Suite(
        suite_id=data["suite_id"],
        snapshot_id=data["snapshot_id"],
        generation=data["generation"],
        tasks=tuple(tasks),
        description=data.get("description"),
    )


def _validate_thresholds(raw: Any, errors: list[str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        errors.append("policies: 'thresholds' must be an object")
        return {}
    for key in sorted(raw):
        if key not in THRESHOLD_KEYS:
            errors.append(f"policies.thresholds: unknown field '{key}'")
    clean: dict[str, Any] = {}
    for key in THRESHOLD_KEYS:
        if key not in raw:
            # Missing thresholds are reported by the evaluator as inconclusive.
            continue
        value = raw[key]
        if key == "max_learning_buffer_violations":
            if not _is_int(value) or value < 0:
                errors.append(f"policies.thresholds: '{key}' must be an integer >= 0")
                continue
        elif key in ("min_success_rate", "max_manual_correction_rate", "min_success_rate_margin"):
            if not _is_number(value) or not 0 <= value <= 1:
                errors.append(f"policies.thresholds: '{key}' must be a number in [0, 1]")
                continue
        else:
            if not _is_number(value) or value < 0:
                errors.append(f"policies.thresholds: '{key}' must be a number >= 0")
                continue
        clean[key] = value
    return clean


def load_policies(path: str | Path) -> PolicySet:
    """Load and strictly validate a policy-set JSON document."""
    errors: list[str] = []
    data = _read_json_object(Path(path), "policies", errors)
    if data is None:
        raise ValidationError(errors)

    _check_keys(
        data,
        required=(
            "schema_version",
            "snapshot_id",
            "generation",
            "baseline_policy_id",
            "thresholds",
            "policies",
        ),
        optional=("description",),
        where="policies",
        errors=errors,
    )
    if "schema_version" in data and data["schema_version"] != SCHEMA_VERSION:
        errors.append(f"policies: schema_version must be {SCHEMA_VERSION}")
    _check_identifiers(data, "policies", errors)
    if "description" in data and not _is_nonempty_str(data["description"]):
        errors.append("policies: 'description' must be a non-empty string")
    baseline = data.get("baseline_policy_id")
    if not _is_nonempty_str(baseline):
        errors.append("policies: 'baseline_policy_id' must be a non-empty string")
        baseline = ""
    thresholds = _validate_thresholds(data.get("thresholds"), errors)

    policies: list[Policy] = []
    raw_policies = data.get("policies")
    if not isinstance(raw_policies, list) or not raw_policies:
        errors.append("policies: 'policies' must be a non-empty list")
        raw_policies = []

    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_policies):
        where = f"policies.policies[{index}]"
        if not isinstance(raw, dict):
            errors.append(f"{where}: must be an object")
            continue
        _check_keys(
            raw,
            required=("id", "kind", "description", "params"),
            optional=("snapshot_id", "generation"),
            where=where,
            errors=errors,
        )
        policy_id = raw.get("id")
        if not _is_nonempty_str(policy_id):
            errors.append(f"{where}: 'id' must be a non-empty string")
            policy_id = ""
        elif policy_id in seen_ids:
            errors.append(f"{where}: duplicate policy id '{policy_id}'")
        else:
            seen_ids.add(policy_id)
        kind = raw.get("kind")
        if kind not in POLICY_KINDS:
            errors.append(f"{where}: 'kind' must be one of {', '.join(POLICY_KINDS)}")
        description = raw.get("description")
        if not _is_nonempty_str(description):
            errors.append(f"{where}: 'description' must be a non-empty string")
        params = raw.get("params")
        if not isinstance(params, dict):
            errors.append(f"{where}: 'params' must be an object")
            params = {}
        else:
            for key in params:
                if not _is_nonempty_str(key):
                    errors.append(f"{where}: 'params' keys must be non-empty strings")
                try:
                    json.dumps(params[key], allow_nan=False)
                except (TypeError, ValueError):
                    errors.append(f"{where}: 'params.{key}' must be JSON-serializable")
        for key in ("snapshot_id", "generation"):
            if key in raw and not _is_nonempty_str(raw[key]):
                errors.append(f"{where}: '{key}' must be a non-empty string")
            elif key in raw and key in data and raw[key] != data[key]:
                errors.append(f"{where}: '{key}' must match top-level policies.{key}")
        if not errors:
            policies.append(
                Policy(
                    id=policy_id,
                    kind=kind,
                    description=description,
                    params=dict(params),
                )
            )

    if baseline and seen_ids and baseline not in seen_ids:
        errors.append(f"policies: baseline_policy_id '{baseline}' is not a defined policy")

    if errors:
        raise ValidationError(errors)
    return PolicySet(
        snapshot_id=data["snapshot_id"],
        generation=data["generation"],
        baseline_policy_id=baseline,
        thresholds=thresholds,
        policies=tuple(policies),
        description=data.get("description"),
    )


def load_observations(
    path: str | Path,
    *,
    policy_ids: set[str] | frozenset[str],
    task_ids: set[str] | frozenset[str],
) -> tuple[Observation, ...]:
    """Load and validate observation JSONL against known policies and tasks."""
    errors: list[str] = []
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError([f"observations: cannot read file: {exc}"]) from None

    observations: list[Observation] = []
    seen_keys: set[tuple[str, str, str, int]] = set()
    if text.strip() == "":
        return ()

    for line_number, line in enumerate(text.splitlines(), start=1):
        where = f"observations line {line_number}"
        if line.strip() == "":
            errors.append(f"{where}: blank line is not allowed")
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            errors.append(f"{where}: invalid JSON: {exc}")
            continue
        if not isinstance(raw, dict):
            errors.append(f"{where}: value must be an object")
            continue
        before = len(errors)
        _check_keys(
            raw,
            required=(
                "task_id",
                "policy_id",
                "run_id",
                "attempt",
                "success",
                "manual_correction",
                "latency_ms",
                "input_tokens",
                "output_tokens",
                "cost_usd",
                "learning_buffer_violation",
            ),
            optional=("evidence_ref",),
            where=where,
            errors=errors,
        )
        task_id = raw.get("task_id")
        if not _is_nonempty_str(task_id):
            errors.append(f"{where}: 'task_id' must be a non-empty string")
            task_id = ""
        elif task_id not in task_ids:
            errors.append(f"{where}: unknown task_id '{task_id}'")
        policy_id = raw.get("policy_id")
        if not _is_nonempty_str(policy_id):
            errors.append(f"{where}: 'policy_id' must be a non-empty string")
            policy_id = ""
        elif policy_id not in policy_ids:
            errors.append(f"{where}: unknown policy_id '{policy_id}'")
        run_id = raw.get("run_id")
        if not _is_nonempty_str(run_id):
            errors.append(f"{where}: 'run_id' must be a non-empty string")
            run_id = ""
        attempt = raw.get("attempt")
        if not _is_int(attempt) or attempt < 1:
            errors.append(f"{where}: 'attempt' must be an integer >= 1")
            attempt = 0
        for key in ("success", "manual_correction", "learning_buffer_violation"):
            if not isinstance(raw.get(key), bool):
                errors.append(f"{where}: '{key}' must be a boolean")
        latency = raw.get("latency_ms")
        if not _is_number(latency) or latency < 0:
            errors.append(f"{where}: 'latency_ms' must be a finite number >= 0")
        for key in ("input_tokens", "output_tokens"):
            value = raw.get(key)
            if not _is_int(value) or value < 0:
                errors.append(f"{where}: '{key}' must be an integer >= 0")
        cost = raw.get("cost_usd")
        if not _is_number(cost) or cost < 0:
            errors.append(f"{where}: 'cost_usd' must be a finite number >= 0")
        evidence_ref = raw.get("evidence_ref")
        if "evidence_ref" in raw and not _is_nonempty_str(evidence_ref):
            errors.append(f"{where}: 'evidence_ref' must be a non-empty string when present")

        if len(errors) != before:
            continue
        key = (policy_id, task_id, run_id, attempt)
        if key in seen_keys:
            errors.append(
                f"{where}: duplicate run key policy_id={policy_id} task_id={task_id} "
                f"run_id={run_id} attempt={attempt}"
            )
            continue
        seen_keys.add(key)
        observations.append(
            Observation(
                task_id=task_id,
                policy_id=policy_id,
                run_id=run_id,
                attempt=attempt,
                success=raw["success"],
                manual_correction=raw["manual_correction"],
                latency_ms=latency,
                input_tokens=raw["input_tokens"],
                output_tokens=raw["output_tokens"],
                cost_usd=cost,
                learning_buffer_violation=raw["learning_buffer_violation"],
                evidence_ref=evidence_ref,
            )
        )

    if errors:
        raise ValidationError(errors)
    return tuple(observations)


def validate_pair(suite: Suite, policy_set: PolicySet) -> None:
    """Require suite and policy set to share snapshot/generation identifiers."""
    errors: list[str] = []
    if suite.snapshot_id != policy_set.snapshot_id:
        errors.append(
            "suite/policies snapshot_id mismatch: "
            f"suite={suite.snapshot_id!r} policies={policy_set.snapshot_id!r}"
        )
    if suite.generation != policy_set.generation:
        errors.append(
            "suite/policies generation mismatch: "
            f"suite={suite.generation!r} policies={policy_set.generation!r}"
        )
    if errors:
        raise ValidationError(errors)
