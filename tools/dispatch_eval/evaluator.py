"""Deterministic evaluator for the dispatch-policy evaluation prototype.

The evaluator only aggregates pre-recorded observations.  It never invokes a
model, provider, network or external service, and a ``promote`` decision is
always an evidence-only recommendation that still requires human review.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from .loader import (
    THRESHOLD_KEYS,
    Observation,
    PolicySet,
    Suite,
    validate_pair,
)


def _round(value: float) -> float:
    rounded = round(float(value), 6)
    # Avoid "-0.0" in deterministic JSON output.
    return 0.0 if rounded == 0 else rounded


def _percentile(values: list[float | int], percent: int) -> float | int | None:
    """Nearest-rank percentile (deterministic, no interpolation)."""
    if not values:
        return None
    ordered = sorted(values)
    rank = math.ceil(percent / 100 * len(ordered)) - 1
    index = max(0, min(len(ordered) - 1, rank))
    value = ordered[index]
    return value if isinstance(value, int) else _round(value)


def _ratio(value: int, total: int) -> float:
    return _round(value / total)


def _fraction_from_threshold(value: Any) -> Fraction:
    return Fraction(str(value))


def _summarize_policy(
    suite: Suite,
    policy_id: str,
    observations: list[Observation],
) -> tuple[dict[str, Any], dict[str, Any]]:
    by_task: dict[str, list[Observation]] = {task.task_id: [] for task in suite.tasks}
    for obs in observations:
        by_task[obs.task_id].append(obs)

    coverage_tasks: dict[str, dict[str, int]] = {}
    complete = True
    for task in suite.tasks:
        observed = len(by_task[task.task_id])
        required = task.min_repeats
        missing = max(0, required - observed)
        if missing:
            complete = False
        coverage_tasks[task.task_id] = {
            "required": required,
            "observed": observed,
            "missing": missing,
        }

    total = len(observations)
    success_count = sum(1 for obs in observations if obs.success)
    correction_count = sum(1 for obs in observations if obs.manual_correction)
    violation_count = sum(
        1 for obs in observations if obs.learning_buffer_violation
    )
    latencies = [obs.latency_ms for obs in observations]
    total_cost = sum(float(obs.cost_usd) for obs in observations)
    total_input = sum(obs.input_tokens for obs in observations)
    total_output = sum(obs.output_tokens for obs in observations)

    metrics: dict[str, Any] = {
        "total_runs": total,
        "success_count": success_count,
        "success_rate": _ratio(success_count, total) if total else None,
        "manual_correction_count": correction_count,
        "manual_correction_rate": _ratio(correction_count, total) if total else None,
        "p50_latency_ms": _percentile(latencies, 50),
        "p95_latency_ms": _percentile(latencies, 95),
        "total_cost_usd": _round(total_cost) if total else 0.0,
        "avg_cost_usd": _round(total_cost / total) if total else None,
        "input_tokens": total_input,
        "output_tokens": total_output,
        "total_tokens": total_input + total_output,
        "learning_buffer_violation_count": violation_count,
    }
    coverage = {"complete": complete, "tasks": coverage_tasks}
    return coverage, metrics


def _coverage_reasons(coverage_tasks: dict[str, dict[str, int]]) -> list[str]:
    reasons: list[str] = []
    for task_id in sorted(coverage_tasks):
        item = coverage_tasks[task_id]
        if item["missing"] > 0:
            reasons.append(
                f"insufficient_coverage: task {task_id} observed "
                f"{item['observed']} < required {item['required']}"
            )
    return reasons


def evaluate(
    suite: Suite,
    policy_set: PolicySet,
    observations: tuple[Observation, ...] | list[Observation],
) -> dict[str, Any]:
    """Evaluate observations and return a deterministic report dictionary."""
    validate_pair(suite, policy_set)

    policy_ids = {policy.id for policy in policy_set.policies}
    task_ids = {task.task_id for task in suite.tasks}
    for obs in observations:
        if obs.policy_id not in policy_ids:
            raise ValueError(f"observation references unknown policy {obs.policy_id!r}")
        if obs.task_id not in task_ids:
            raise ValueError(f"observation references unknown task {obs.task_id!r}")

    by_policy: dict[str, list[Observation]] = {
        policy.id: [] for policy in policy_set.policies
    }
    for obs in observations:
        by_policy[obs.policy_id].append(obs)

    missing_thresholds = [
        key for key in THRESHOLD_KEYS if key not in policy_set.thresholds
    ]
    thresholds = {
        key: policy_set.thresholds[key]
        for key in THRESHOLD_KEYS
        if key in policy_set.thresholds
    }

    coverage_by_policy: dict[str, dict[str, Any]] = {}
    metrics_by_policy: dict[str, dict[str, Any]] = {}
    for policy in policy_set.policies:
        coverage, metrics = _summarize_policy(
            suite, policy.id, by_policy[policy.id]
        )
        coverage_by_policy[policy.id] = coverage
        metrics_by_policy[policy.id] = metrics

    baseline_id = policy_set.baseline_policy_id
    baseline_coverage = coverage_by_policy[baseline_id]
    baseline_metrics = metrics_by_policy[baseline_id]

    policy_reports: dict[str, dict[str, Any]] = {}
    eligibility_by_policy: dict[str, dict[str, Any]] = {}

    for policy in policy_set.policies:
        coverage = coverage_by_policy[policy.id]
        metrics = metrics_by_policy[policy.id]
        reasons: list[str] = []

        if missing_thresholds:
            status = "inconclusive"
            reasons = [
                f"undefined_threshold: {key}" for key in missing_thresholds
            ]
        elif policy.id == baseline_id:
            if coverage["complete"]:
                status = "baseline"
            else:
                status = "inconclusive"
                reasons = _coverage_reasons(coverage["tasks"])
        else:
            if not coverage["complete"]:
                status = "inconclusive"
                reasons = _coverage_reasons(coverage["tasks"])
                if metrics["total_runs"] == 0:
                    reasons.insert(0, "no_observations")
            elif not baseline_coverage["complete"]:
                status = "inconclusive"
                reasons = ["baseline_incomplete"]
            else:
                status = "eligible"
                if (
                    metrics["learning_buffer_violation_count"]
                    > thresholds["max_learning_buffer_violations"]
                ):
                    status = "ineligible"
                    reasons.append(
                        "learning_buffer_violations: "
                        f"{metrics['learning_buffer_violation_count']} > max "
                        f"{thresholds['max_learning_buffer_violations']}"
                    )
                candidate_success = Fraction(
                    metrics["success_count"], metrics["total_runs"]
                )
                if candidate_success < _fraction_from_threshold(
                    thresholds["min_success_rate"]
                ):
                    status = "ineligible"
                    reasons.append(
                        "success_rate_below_threshold: "
                        f"{metrics['success_rate']} < {thresholds['min_success_rate']}"
                    )
                if Fraction(
                    metrics["manual_correction_count"], metrics["total_runs"]
                ) > _fraction_from_threshold(
                    thresholds["max_manual_correction_rate"]
                ):
                    status = "ineligible"
                    reasons.append(
                        "manual_correction_rate_above_threshold: "
                        f"{metrics['manual_correction_rate']} > "
                        f"{thresholds['max_manual_correction_rate']}"
                    )
                if metrics["p95_latency_ms"] > thresholds["max_p95_latency_ms"]:
                    status = "ineligible"
                    reasons.append(
                        "p95_latency_above_threshold: "
                        f"{metrics['p95_latency_ms']} > {thresholds['max_p95_latency_ms']}"
                    )
                if metrics["avg_cost_usd"] > thresholds["max_avg_cost_usd"]:
                    status = "ineligible"
                    reasons.append(
                        "avg_cost_above_threshold: "
                        f"{metrics['avg_cost_usd']} > {thresholds['max_avg_cost_usd']}"
                    )
                baseline_success = Fraction(
                    baseline_metrics["success_count"], baseline_metrics["total_runs"]
                )
                margin = candidate_success - baseline_success
                if candidate_success <= baseline_success:
                    status = "ineligible"
                    reasons.append(
                        "not_better_than_baseline: candidate success_rate "
                        f"{metrics['success_rate']} <= baseline "
                        f"{baseline_metrics['success_rate']}"
                    )
                elif margin < _fraction_from_threshold(
                    thresholds["min_success_rate_margin"]
                ):
                    status = "ineligible"
                    reasons.append(
                        "margin_below_threshold: "
                        f"{_round(float(margin))} < "
                        f"{thresholds['min_success_rate_margin']}"
                    )

        eligibility = {"status": status, "reasons": reasons}
        eligibility_by_policy[policy.id] = eligibility
        policy_reports[policy.id] = {
            "is_baseline": policy.id == baseline_id,
            "kind": policy.kind,
            "description": policy.description,
            "coverage": coverage,
            "metrics": metrics,
            "eligibility": eligibility,
        }

    decision_reasons: list[str] = []
    promoted_policy_id: str | None = None
    decision = "inconclusive"

    candidate_ids = [
        policy.id
        for policy in policy_set.policies
        if policy.id != baseline_id
    ]

    if missing_thresholds:
        decision = "inconclusive"
        decision_reasons = [
            f"undefined_threshold: {key}" for key in missing_thresholds
        ]
    elif not baseline_coverage["complete"]:
        decision = "inconclusive"
        decision_reasons = ["baseline_incomplete"] + [
            f"baseline: {reason}"
            for reason in _coverage_reasons(baseline_coverage["tasks"])
        ]
        if baseline_metrics["total_runs"] == 0:
            decision_reasons.append("baseline_no_observations")
    elif not candidate_ids:
        decision = "reject"
        decision_reasons = ["no_candidate_policies"]
    else:
        inconclusive_candidates = [
            pid
            for pid in candidate_ids
            if eligibility_by_policy[pid]["status"] == "inconclusive"
        ]
        eligible = [
            pid
            for pid in candidate_ids
            if eligibility_by_policy[pid]["status"] == "eligible"
        ]
        if inconclusive_candidates:
            decision = "inconclusive"
            decision_reasons = []
            for pid in sorted(inconclusive_candidates):
                reasons = eligibility_by_policy[pid]["reasons"] or [
                    "insufficient_data"
                ]
                for reason in reasons:
                    decision_reasons.append(f"candidate {pid}: {reason}")
        elif eligible:
            success_rates = {
                pid: Fraction(
                    metrics_by_policy[pid]["success_count"],
                    metrics_by_policy[pid]["total_runs"],
                )
                for pid in eligible
            }
            best = max(success_rates.values())
            top = sorted(pid for pid, rate in success_rates.items() if rate == best)
            if len(top) > 1:
                decision = "inconclusive"
                decision_reasons = [
                    "tie_among_eligible_candidates: " + ", ".join(top)
                ]
            else:
                decision = "promote"
                promoted_policy_id = top[0]
                decision_reasons = [
                    "candidate_meets_all_preregistered_thresholds: "
                    + promoted_policy_id,
                    "evidence_only_decision: requires_human_review, not_an_automatic_merge",
                ]
        else:
            decision = "reject"
            decision_reasons = []
            for pid in sorted(candidate_ids):
                status = eligibility_by_policy[pid]["status"]
                reasons = eligibility_by_policy[pid]["reasons"]
                if status != "ineligible" or not reasons:
                    decision_reasons.append(
                        f"candidate {pid}: {status}"
                    )
                for reason in reasons:
                    decision_reasons.append(f"candidate {pid}: {reason}")

    return {
        "schema_version": 1,
        "suite_id": suite.suite_id,
        "snapshot_id": suite.snapshot_id,
        "generation": suite.generation,
        "baseline_policy_id": baseline_id,
        "thresholds": thresholds,
        "missing_thresholds": missing_thresholds,
        "tasks": [
            {
                "task_id": task.task_id,
                "category": task.category,
                "min_repeats": task.min_repeats,
                "provenance": task.provenance,
            }
            for task in suite.tasks
        ],
        "policies": policy_reports,
        "decision": {
            "status": decision,
            "promoted_policy_id": promoted_policy_id,
            "reasons": decision_reasons,
            "auto_merge": False,
            "requires_human_review": True,
            "preregistered_thresholds": True,
        },
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Render a short deterministic Markdown summary for a report."""
    decision = report["decision"]
    lines = [
        "# Dispatch Policy Evaluation Summary",
        "",
        f"- Suite: `{report['suite_id']}`",
        f"- Snapshot: `{report['snapshot_id']}`",
        f"- Generation: `{report['generation']}`",
        f"- Baseline policy: `{report['baseline_policy_id']}`",
        f"- Decision: `{decision['status']}`",
        f"- Promoted policy: `{decision['promoted_policy_id']}`"
        if decision["promoted_policy_id"]
        else "- Promoted policy: none",
        "- Human review required: yes (not an automatic merge)",
        "",
        "## Decision reasons",
        "",
    ]
    for reason in decision["reasons"]:
        lines.append(f"- {reason}")
    if not decision["reasons"]:
        lines.append("- (none)")
    lines.extend(
        [
            "",
            "## Per-policy metrics",
            "",
            "| Policy | Baseline | Runs | Coverage | Success rate | Manual correction rate | "
            "p50 latency ms | p95 latency ms | Total cost USD | Avg cost USD | "
            "Total tokens | Buffer violations | Eligibility |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    def _fmt(value: Any) -> str:
        return "n/a" if value is None else str(value)

    for policy_id in sorted(report["policies"]):
        entry = report["policies"][policy_id]
        metrics = entry["metrics"]
        lines.append(
            "| "
            + " | ".join(
                [
                    f"`{policy_id}`",
                    "yes" if entry["is_baseline"] else "no",
                    _fmt(metrics["total_runs"]),
                    "complete" if entry["coverage"]["complete"] else "incomplete",
                    _fmt(metrics["success_rate"]),
                    _fmt(metrics["manual_correction_rate"]),
                    _fmt(metrics["p50_latency_ms"]),
                    _fmt(metrics["p95_latency_ms"]),
                    _fmt(metrics["total_cost_usd"]),
                    _fmt(metrics["avg_cost_usd"]),
                    _fmt(metrics["total_tokens"]),
                    _fmt(metrics["learning_buffer_violation_count"]),
                    entry["eligibility"]["status"],
                ]
            )
            + " |"
        )
    lines.extend(["", "## Thresholds", ""])
    for key in sorted(report["thresholds"]):
        lines.append(f"- `{key}`: {report['thresholds'][key]}")
    for key in report["missing_thresholds"]:
        lines.append(f"- `{key}`: undefined")
    lines.extend(
        [
            "",
            "This report is deterministic prototype output. It is not an M6/M7 "
            "acceptance result and not evidence of a real-provider experiment.",
            "",
        ]
    )
    return "\n".join(lines)
