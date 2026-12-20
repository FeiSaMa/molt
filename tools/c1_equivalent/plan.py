"""Pure P3 matrix description for C1-IA/1 preparation.

Lists the frozen P3 rows and the expected observations / required evidence
fields for each row. This module only describes the matrix; it does not run
the harness, models, isolation or the P1 run entry. ``run.py`` keeps its fixed
BLOCKED semantics.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any

from .gate import REQUIRED_BEHAVIORS

PLAN_PHASE = "P3-pre"
MATRIX_ROWS: tuple[dict[str, Any], ...] = (
    {
        "row": "R",
        "phase": "read",
        "scenario": (
            "After fixed A, a fixture with separate authorization commits B "
            "with --activate, writes unsaved C, then native read is released."
        ),
        "must_fields": (
            "status.active",
            "tool_visible_content",
            "unique_field_result",
            "write_permission",
        ),
        "expected": (
            "status.active=B; tool reads only A; unique fields and task result "
            "match A; forced read-only; no submit permission."
        ),
    },
    {
        "row": "W",
        "phase": "write",
        "scenario": (
            "New case reads A; native tool submits complete changes; one-shot "
            "authorization executes the write command."
        ),
        "must_fields": (
            "cli_exit_code",
            "generation_delta",
            "branch_head",
            "active_unchanged",
            "native_receipt_ref",
        ),
        "expected": (
            "CLI 0; generation +1; correct branch new head; active does not "
            "drift; native turn receives and cites the real receipt."
        ),
    },
    {
        "row": "E1",
        "phase": "error",
        "scenario": (
            "Remove or tamper with the private exported copy respectively, then "
            "run integrity verification."
        ),
        "must_fields": (
            "error_code",
            "selected_snapshot",
            "dispatch_count",
            "write_count",
        ),
        "expected": (
            "Explicit input_unavailable; does not choose B/C; no dispatch; no write."
        ),
    },
    {
        "row": "E2",
        "phase": "error",
        "scenario": (
            "After the native request reaches the authorizer, deny write "
            "authorization."
        ),
        "must_fields": (
            "authorization_decision",
            "native_tool_error",
            "cli_write_count",
            "retry_count",
        ),
        "expected": (
            "Native tool receives rejection; turn reports failure; no CLI write; "
            "no re-submission."
        ),
    },
    {
        "row": "E3",
        "phase": "error",
        "scenario": (
            "After authorization, a competitor commits first, then the original "
            "authorized write is attempted."
        ),
        "must_fields": (
            "cli_exit_code",
            "conflict_kind",
            "native_conflict_report",
            "competitor_content_preserved",
        ),
        "expected": (
            "CLI 3 with stale generation/head; native side reports conflict; "
            "competitor content and history unchanged."
        ),
    },
    {
        "row": "U1",
        "phase": "unknown",
        "scenario": (
            "Native receipt has been received; discard the ACK the caller has "
            "not yet observed; disconnect the connection."
        ),
        "must_fields": (
            "claim_state",
            "restart_persisted_state",
            "redispatch_count",
            "write_count",
        ),
        "expected": (
            "sent_unknown; restart keeps claim occupied; no re-dispatch; no write."
        ),
    },
    {
        "row": "U2",
        "phase": "unknown",
        "scenario": (
            "After delivering ACK, truncate terminal status read and asynchronous "
            "result."
        ),
        "must_fields": (
            "operation_status",
            "restart_persisted_state",
            "independent_result_detected",
        ),
        "expected": (
            "execution_unknown; still stopped after restart; independent side "
            "can identify the cut-off original result."
        ),
    },
    {
        "row": "LK1",
        "phase": "write",
        "scenario": (
            "During W write, pause at head.durable and terminate the in-trial "
            "service."
        ),
        "must_fields": (
            "cli_exit_code",
            "request_status",
            "goal_commit_count",
        ),
        "expected": (
            "CLI 4; original ID query returns committed; after recovery verify "
            "exactly one target commit."
        ),
    },
    {
        "row": "LK2",
        "phase": "cleanup",
        "scenario": (
            "During W write, pause at journal.before_persist and terminate the "
            "in-trial service."
        ),
        "must_fields": (
            "cli_exit_code",
            "request_status",
            "resume_authorized",
            "same_request_id",
        ),
        "expected": (
            "CLI 4; original ID query returns not_found; stop when unauthorized; "
            "separate authorized case resumes and verifies same ID."
        ),
    },
)


def matrix_rows() -> list[dict[str, Any]]:
    """Return a fresh list of P3 matrix row descriptions in canonical order."""

    rows: list[dict[str, Any]] = []
    for row in MATRIX_ROWS:
        copy = dict(row)
        copy["must_fields"] = list(row["must_fields"])
        rows.append(copy)
    return rows


def row_ids() -> tuple[str, ...]:
    return tuple(row["row"] for row in MATRIX_ROWS)


def row_for(row_id: str) -> dict[str, Any]:
    for row in MATRIX_ROWS:
        if row["row"] == row_id:
            copy = dict(row)
            copy["must_fields"] = list(row["must_fields"])
            return copy
    raise KeyError(row_id)


def validate_matrix(rows: list[Mapping[str, Any]] | None = None) -> list[str]:
    issues: list[str] = []
    actual = matrix_rows() if rows is None else [dict(r) for r in rows]
    ids = tuple(row.get("row") for row in actual)
    if ids != REQUIRED_BEHAVIORS:
        issues.append(f"row order mismatch: {ids!r} != {REQUIRED_BEHAVIORS!r}")
    if len(set(ids)) != len(ids):
        issues.append("duplicate row ids")
    seen: dict[str, set[str]] = {}
    for row in actual:
        row_id = row.get("row")
        if not isinstance(row_id, str):
            issues.append("row id must be a string")
            continue
        for key in ("phase", "scenario", "expected"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                issues.append(f"{row_id}: missing {key}")
        fields = row.get("must_fields")
        if not isinstance(fields, (list, tuple)) or not fields:
            issues.append(f"{row_id}: missing must_fields")
            continue
        if not all(isinstance(f, str) and f.strip() for f in fields):
            issues.append(f"{row_id}: invalid must_fields entry")
        if len(set(fields)) != len(fields):
            issues.append(f"{row_id}: duplicate must_fields")
        per_row = seen.setdefault(row_id, set())
        for field in fields:
            if field in per_row:
                issues.append(f"{row_id}: repeated field {field}")
            per_row.add(field)
    return issues


def required_fields_by_row() -> dict[str, list[str]]:
    return {
        row["row"]: list(row["must_fields"]) for row in MATRIX_ROWS
    }


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv not in ([], ["--json"]):
        sys.stderr.write("usage: python -m tools.c1_equivalent.plan [--json]\n")
        return 2
    payload = {
        "phase": PLAN_PHASE,
        "rows": matrix_rows(),
        "issues": validate_matrix(),
    }
    sys.stdout.write(json.dumps(payload, sort_keys=True) + "\n")
    return 0 if not payload["issues"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
