"""Command-line interface for the dispatch-policy evaluation prototype."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .evaluator import evaluate, render_markdown
from .loader import (
    ValidationError,
    load_observations,
    load_policies,
    load_suite,
    validate_pair,
)


def dump_json(payload: Any) -> str:
    """Serialize deterministic JSON: sorted keys, no timestamps or random IDs."""
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


def _emit_error(errors: tuple[str, ...] | list[str]) -> int:
    payload = {"status": "invalid", "errors": sorted(set(errors))}
    sys.stderr.write(dump_json(payload))
    return 1


def _cmd_validate(args: argparse.Namespace) -> int:
    try:
        suite = load_suite(args.suite)
        policy_set = load_policies(args.policies)
        validate_pair(suite, policy_set)
    except ValidationError as exc:
        return _emit_error(exc.errors)

    category_counts: dict[str, int] = {}
    for task in suite.tasks:
        category_counts[task.category] = category_counts.get(task.category, 0) + 1
    payload = {
        "status": "ok",
        "suite_id": suite.suite_id,
        "snapshot_id": suite.snapshot_id,
        "generation": suite.generation,
        "task_count": len(suite.tasks),
        "category_counts": category_counts,
        "policy_ids": sorted(policy.id for policy in policy_set.policies),
        "baseline_policy_id": policy_set.baseline_policy_id,
    }
    sys.stdout.write(dump_json(payload))
    return 0


def _cmd_evaluate(args: argparse.Namespace) -> int:
    try:
        suite = load_suite(args.suite)
        policy_set = load_policies(args.policies)
        validate_pair(suite, policy_set)
        observations = load_observations(
            args.observations,
            policy_ids={policy.id for policy in policy_set.policies},
            task_ids={task.task_id for task in suite.tasks},
        )
    except ValidationError as exc:
        return _emit_error(exc.errors)

    report = evaluate(suite, policy_set, observations)
    report_text = dump_json(report)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report_text, encoding="utf-8")
    if args.summary:
        summary_path = Path(args.summary)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(render_markdown(report), encoding="utf-8")
    sys.stdout.write(report_text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.dispatch_eval",
        description=(
            "Validate and evaluate dispatch-policy observation sets. "
            "Prototype only: no model/provider calls, no automatic merges."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser(
        "validate", help="strictly validate a task suite and policy definitions"
    )
    validate_parser.add_argument("--suite", required=True, type=Path)
    validate_parser.add_argument("--policies", required=True, type=Path)
    validate_parser.set_defaults(func=_cmd_validate)

    evaluate_parser = subparsers.add_parser(
        "evaluate",
        help="evaluate observations JSONL and write deterministic report output",
    )
    evaluate_parser.add_argument("--suite", required=True, type=Path)
    evaluate_parser.add_argument("--policies", required=True, type=Path)
    evaluate_parser.add_argument("--observations", required=True, type=Path)
    evaluate_parser.add_argument("--out", required=True, type=Path)
    evaluate_parser.add_argument("--summary", type=Path)
    evaluate_parser.set_defaults(func=_cmd_evaluate)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)
