"""Tests for the deterministic dispatch-policy evaluation prototype."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools.dispatch_eval import (
    ValidationError,
    evaluate,
    load_observations,
    load_policies,
    load_suite,
    validate_pair,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = REPO_ROOT / "evals" / "dispatch-policy-2026-12-29"

TASK_IDS = ("T1", "T2")
MIN_REPEATS = 2

THRESHOLDS: dict[str, Any] = {
    "min_success_rate": 0.75,
    "max_manual_correction_rate": 0.25,
    "max_p95_latency_ms": 2000,
    "max_avg_cost_usd": 0.5,
    "max_learning_buffer_violations": 0,
    "min_success_rate_margin": 0.1,
}


def _write_json(path: Path, payload: Any) -> Path:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    text = "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows
    )
    path.write_text(text, encoding="utf-8")
    return path


def _suite_payload(tasks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if tasks is None:
        tasks = [
            {
                "task_id": "T1",
                "category": "dispatch_decomposition",
                "title": "合成任务一",
                "prompt_ref": "prompts/T1.md",
                "input_refs": ["inputs/dispatch.md"],
                "acceptance": "合成验收一",
                "min_repeats": MIN_REPEATS,
                "provenance": "synthetic",
            },
            {
                "task_id": "T2",
                "category": "complex_code_review",
                "title": "合成任务二",
                "prompt_ref": "prompts/T2.md",
                "input_refs": ["inputs/review.md"],
                "acceptance": "合成验收二",
                "min_repeats": MIN_REPEATS,
                "provenance": "desensitized",
            },
        ]
    return {
        "schema_version": 1,
        "suite_id": "test-suite",
        "snapshot_id": "test-snapshot",
        "generation": "test-generation",
        "tasks": tasks,
    }


def _policies_payload(
    thresholds: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "snapshot_id": "test-snapshot",
        "generation": "test-generation",
        "baseline_policy_id": "A",
        "thresholds": dict(THRESHOLDS) if thresholds is None else thresholds,
        "policies": [
            {
                "id": "A",
                "kind": "static",
                "description": "baseline",
                "params": {"plus_daily_enabled": False, "plus_learning_enabled": True},
            },
            {
                "id": "B",
                "kind": "static",
                "description": "fixed learning buffer",
                "params": {
                    "plus_daily_enabled": True,
                    "plus_learning_enabled": True,
                    "learning_buffer_reserve_ratio": 0.2,
                },
            },
            {
                "id": "C",
                "kind": "dynamic_quota",
                "description": "dynamic quota",
                "params": {
                    "plus_daily_enabled": True,
                    "plus_learning_enabled": True,
                    "learning_buffer_min_ratio": 0.15,
                },
            },
        ],
    }


def _obs(
    task_id: str,
    policy_id: str,
    run_id: str,
    attempt: int,
    **overrides: Any,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "task_id": task_id,
        "policy_id": policy_id,
        "run_id": run_id,
        "attempt": attempt,
        "success": True,
        "manual_correction": False,
        "latency_ms": 1000,
        "input_tokens": 100,
        "output_tokens": 50,
        "cost_usd": 0.1,
        "learning_buffer_violation": False,
    }
    row.update(overrides)
    return row


def _full_rows() -> list[dict[str, Any]]:
    """Complete observations: A=0.5 success, B=1.0, C=0.75."""
    rows: list[dict[str, Any]] = []
    # Baseline A: 2 successes of 4, manual correction on 2 runs.
    for task_id in TASK_IDS:
        for attempt in (1, 2):
            rows.append(
                _obs(
                    task_id,
                    "A",
                    f"a-{task_id}",
                    attempt,
                    success=(task_id == "T2"),
                    manual_correction=(task_id == "T1"),
                    latency_ms=1000,
                )
            )
    # Candidate B: all succeed; distinct latencies to verify nearest-rank p50/p95.
    latencies = [1000, 1100, 1200, 1300]
    index = 0
    for task_id in TASK_IDS:
        for attempt in (1, 2):
            rows.append(
                _obs(
                    task_id,
                    "B",
                    f"b-{task_id}",
                    attempt,
                    latency_ms=latencies[index],
                )
            )
            index += 1
    # Candidate C: 3 of 4 succeed.
    for task_id in TASK_IDS:
        for attempt in (1, 2):
            rows.append(
                _obs(
                    task_id,
                    "C",
                    f"c-{task_id}",
                    attempt,
                    success=not (task_id == "T1" and attempt == 1),
                    latency_ms=1000,
                )
            )
    return rows


def _load_all(
    tmp_path: Path,
    rows: list[dict[str, Any]] | None = None,
    *,
    thresholds: dict[str, Any] | None = None,
    observations_text: str | None = None,
):
    suite_path = _write_json(tmp_path / "suite.json", _suite_payload())
    policies_path = _write_json(
        tmp_path / "policies.json", _policies_payload(thresholds)
    )
    obs_path = tmp_path / "observations.jsonl"
    if observations_text is not None:
        obs_path.write_text(observations_text, encoding="utf-8")
    else:
        _write_jsonl(obs_path, _full_rows() if rows is None else rows)
    suite = load_suite(suite_path)
    policy_set = load_policies(policies_path)
    validate_pair(suite, policy_set)
    observations = load_observations(
        obs_path,
        policy_ids={p.id for p in policy_set.policies},
        task_ids={t.task_id for t in suite.tasks},
    )
    return suite, policy_set, observations, suite_path, policies_path, obs_path


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "tools.dispatch_eval", *args],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_example_dataset_validates_and_cli_validate() -> None:
    suite = load_suite(EXAMPLE_DIR / "suite.json")
    policy_set = load_policies(EXAMPLE_DIR / "policies.json")
    validate_pair(suite, policy_set)
    assert len(suite.tasks) == 12
    assert {task.category for task in suite.tasks} == {
        "dispatch_decomposition",
        "remote_maintenance",
        "web_information_retrieval",
        "complex_code_review",
        "long_toolchain_background",
    }
    assert {task.provenance for task in suite.tasks} <= {"synthetic", "desensitized"}
    assert [policy.id for policy in policy_set.policies] == ["A", "B", "C"]
    assert policy_set.baseline_policy_id == "A"
    # No fabricated observations are shipped in the example directory.
    assert not list(EXAMPLE_DIR.glob("*.jsonl"))

    result = _run_cli(
        "validate",
        "--suite",
        str(EXAMPLE_DIR / "suite.json"),
        "--policies",
        str(EXAMPLE_DIR / "policies.json"),
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "ok"
    assert payload["task_count"] == 12
    assert payload["policy_ids"] == ["A", "B", "C"]
    assert payload["baseline_policy_id"] == "A"
    assert len(payload["category_counts"]) == 5


def test_promote_candidate_meeting_preregistered_thresholds(
    tmp_path: Path,
) -> None:
    suite, policy_set, observations, *_ = _load_all(tmp_path)
    report = evaluate(suite, policy_set, observations)
    decision = report["decision"]
    assert decision["status"] == "promote"
    assert decision["promoted_policy_id"] == "B"
    assert decision["auto_merge"] is False
    assert decision["requires_human_review"] is True

    b_metrics = report["policies"]["B"]["metrics"]
    assert b_metrics["total_runs"] == 4
    assert b_metrics["success_rate"] == 1.0
    assert b_metrics["p50_latency_ms"] == 1100
    assert b_metrics["p95_latency_ms"] == 1300
    assert b_metrics["total_cost_usd"] == 0.4
    assert b_metrics["avg_cost_usd"] == 0.1
    assert b_metrics["total_tokens"] == 600
    assert b_metrics["learning_buffer_violation_count"] == 0
    assert report["policies"]["A"]["metrics"]["success_rate"] == 0.5
    assert report["policies"]["A"]["metrics"]["manual_correction_rate"] == 0.5
    assert report["policies"]["C"]["eligibility"]["status"] == "eligible"


def test_missing_observation_is_inconclusive(tmp_path: Path) -> None:
    rows = _full_rows()
    # Drop one required repeat for candidate C: coverage becomes incomplete.
    rows = [
        row
        for row in rows
        if not (
            row["policy_id"] == "C"
            and row["task_id"] == "T2"
            and row["attempt"] == 2
        )
    ]
    suite, policy_set, observations, *_ = _load_all(tmp_path, rows)
    report = evaluate(suite, policy_set, observations)
    assert report["decision"]["status"] == "inconclusive"
    assert report["decision"]["promoted_policy_id"] is None
    reasons = " ".join(report["decision"]["reasons"])
    assert "candidate C" in reasons
    assert "insufficient_coverage" in reasons
    assert report["policies"]["C"]["coverage"]["complete"] is False
    assert report["policies"]["C"]["eligibility"]["status"] == "inconclusive"


def test_empty_observations_are_inconclusive(tmp_path: Path) -> None:
    suite, policy_set, observations, *_ = _load_all(
        tmp_path, observations_text=""
    )
    report = evaluate(suite, policy_set, observations)
    assert report["decision"]["status"] == "inconclusive"
    assert "baseline_incomplete" in report["decision"]["reasons"]
    assert report["policies"]["A"]["metrics"]["total_runs"] == 0


def test_loader_rejects_duplicate_unknown_and_empty_items(tmp_path: Path) -> None:
    # Duplicate task id.
    suite_payload = _suite_payload()
    suite_payload["tasks"].append(dict(suite_payload["tasks"][0]))
    path = _write_json(tmp_path / "dup_suite.json", suite_payload)
    with pytest.raises(ValidationError, match="duplicate task_id"):
        load_suite(path)

    # Empty task list and missing acceptance.
    path = _write_json(
        tmp_path / "empty_suite.json",
        _suite_payload(tasks=[]),
    )
    with pytest.raises(ValidationError, match="non-empty list"):
        load_suite(path)
    incomplete_task = _suite_payload()["tasks"][0]
    incomplete_task.pop("acceptance")
    path = _write_json(
        tmp_path / "incomplete_suite.json",
        _suite_payload(tasks=[incomplete_task]),
    )
    with pytest.raises(ValidationError, match="missing field 'acceptance'"):
        load_suite(path)

    # Unknown field in policy definition.
    policy_payload = _policies_payload()
    policy_payload["policies"][0]["extra_field"] = "not allowed"
    path = _write_json(tmp_path / "bad_policies.json", policy_payload)
    with pytest.raises(ValidationError, match="unknown field 'extra_field'"):
        load_policies(path)

    # Duplicate policy id.
    policy_payload = _policies_payload()
    policy_payload["policies"].append(dict(policy_payload["policies"][1]))
    path = _write_json(tmp_path / "dup_policies.json", policy_payload)
    with pytest.raises(ValidationError, match="duplicate policy id"):
        load_policies(path)

    # Unknown observation task/policy and duplicate run key.
    suite = load_suite(_write_json(tmp_path / "suite.json", _suite_payload()))
    policy_set = load_policies(
        _write_json(tmp_path / "policies.json", _policies_payload())
    )
    base = _obs("T1", "A", "r1", 1)
    unknown_task = dict(base, task_id="NOPE")
    path = _write_jsonl(tmp_path / "unknown_task.jsonl", [unknown_task])
    with pytest.raises(ValidationError, match="unknown task_id"):
        load_observations(
            path,
            policy_ids={p.id for p in policy_set.policies},
            task_ids={t.task_id for t in suite.tasks},
        )
    unknown_policy = dict(base, policy_id="Z")
    path = _write_jsonl(tmp_path / "unknown_policy.jsonl", [unknown_policy])
    with pytest.raises(ValidationError, match="unknown policy_id"):
        load_observations(
            path,
            policy_ids={p.id for p in policy_set.policies},
            task_ids={t.task_id for t in suite.tasks},
        )
    path = _write_jsonl(tmp_path / "dup_run.jsonl", [base, dict(base)])
    with pytest.raises(ValidationError, match="duplicate run key"):
        load_observations(
            path,
            policy_ids={p.id for p in policy_set.policies},
            task_ids={t.task_id for t in suite.tasks},
        )
    # Invalid numeric/enum fields fail closed.
    bad_value = dict(base, latency_ms=-1)
    path = _write_jsonl(tmp_path / "bad_value.jsonl", [bad_value])
    with pytest.raises(ValidationError, match="latency_ms"):
        load_observations(
            path,
            policy_ids={p.id for p in policy_set.policies},
            task_ids={t.task_id for t in suite.tasks},
        )
    extra_field = dict(base, extra="nope")
    path = _write_jsonl(tmp_path / "extra_field.jsonl", [extra_field])
    with pytest.raises(ValidationError, match="unknown field 'extra'"):
        load_observations(
            path,
            policy_ids={p.id for p in policy_set.policies},
            task_ids={t.task_id for t in suite.tasks},
        )

    # Snapshot/generation mismatch fails closed.
    mismatched = _policies_payload()
    mismatched["generation"] = "other-generation"
    path = _write_json(tmp_path / "mismatch.json", mismatched)
    with pytest.raises(ValidationError, match="generation mismatch"):
        validate_pair(suite, load_policies(path))


def test_learning_buffer_violation_prevents_promotion(tmp_path: Path) -> None:
    rows = _full_rows()
    for row in rows:
        if row["policy_id"] == "B" and row["task_id"] == "T1" and row["attempt"] == 1:
            row["learning_buffer_violation"] = True
        # Make C fail to beat baseline so the overall decision is reject.
        if row["policy_id"] == "C":
            row["success"] = row["task_id"] == "T2"
    suite, policy_set, observations, *_ = _load_all(tmp_path, rows)
    report = evaluate(suite, policy_set, observations)
    assert report["decision"]["status"] == "reject"
    assert report["decision"]["promoted_policy_id"] is None
    assert report["policies"]["B"]["metrics"]["learning_buffer_violation_count"] == 1
    assert report["policies"]["B"]["eligibility"]["status"] == "ineligible"
    reasons = " ".join(report["decision"]["reasons"])
    assert "learning_buffer_violations" in reasons


def test_threshold_failure_is_reject(tmp_path: Path) -> None:
    rows = _full_rows()
    for row in rows:
        if row["policy_id"] in {"B", "C"}:
            row["latency_ms"] = 5000
    suite, policy_set, observations, *_ = _load_all(tmp_path, rows)
    report = evaluate(suite, policy_set, observations)
    assert report["decision"]["status"] == "reject"
    assert report["decision"]["promoted_policy_id"] is None
    assert report["policies"]["B"]["eligibility"]["status"] == "ineligible"
    reasons = " ".join(report["decision"]["reasons"])
    assert "p95_latency_above_threshold" in reasons


def test_tie_between_candidates_is_inconclusive(tmp_path: Path) -> None:
    rows = _full_rows()
    for row in rows:
        if row["policy_id"] in {"B", "C"}:
            row["success"] = True
    suite, policy_set, observations, *_ = _load_all(tmp_path, rows)
    report = evaluate(suite, policy_set, observations)
    assert report["decision"]["status"] == "inconclusive"
    assert report["decision"]["promoted_policy_id"] is None
    reasons = " ".join(report["decision"]["reasons"])
    assert "tie_among_eligible_candidates: B, C" in reasons


def test_undefined_threshold_is_inconclusive(tmp_path: Path) -> None:
    thresholds = dict(THRESHOLDS)
    thresholds.pop("min_success_rate")
    suite, policy_set, observations, *_ = _load_all(
        tmp_path, thresholds=thresholds
    )
    report = evaluate(suite, policy_set, observations)
    assert report["decision"]["status"] == "inconclusive"
    assert report["missing_thresholds"] == ["min_success_rate"]
    reasons = " ".join(report["decision"]["reasons"])
    assert "undefined_threshold: min_success_rate" in reasons


def test_deterministic_cli_output_and_summary(tmp_path: Path) -> None:
    suite_path = _write_json(tmp_path / "suite.json", _suite_payload())
    policies_path = _write_json(tmp_path / "policies.json", _policies_payload())
    obs_path = _write_jsonl(tmp_path / "observations.jsonl", _full_rows())

    outputs = []
    summaries = []
    for index in range(2):
        out_path = tmp_path / f"report-{index}.json"
        summary_path = tmp_path / f"summary-{index}.md"
        result = _run_cli(
            "evaluate",
            "--suite",
            str(suite_path),
            "--policies",
            str(policies_path),
            "--observations",
            str(obs_path),
            "--out",
            str(out_path),
            "--summary",
            str(summary_path),
        )
        assert result.returncode == 0, result.stderr
        assert out_path.read_text(encoding="utf-8") == result.stdout
        outputs.append(out_path.read_bytes())
        summaries.append(summary_path.read_bytes())

    assert outputs[0] == outputs[1]
    assert summaries[0] == summaries[1]
    report = json.loads(outputs[0].decode("utf-8"))
    assert report["decision"]["status"] == "promote"
    summary_text = summaries[0].decode("utf-8")
    assert "Decision: `promote`" in summary_text
    assert "not an automatic merge" in summary_text
    assert "not an M6/M7" in summary_text

    # Reordering observations does not change the deterministic report.
    shuffled = list(reversed(_full_rows()))
    shuffled_path = _write_jsonl(tmp_path / "shuffled.jsonl", shuffled)
    out_shuffled = tmp_path / "report-shuffled.json"
    result = _run_cli(
        "evaluate",
        "--suite",
        str(suite_path),
        "--policies",
        str(policies_path),
        "--observations",
        str(shuffled_path),
        "--out",
        str(out_shuffled),
    )
    assert result.returncode == 0, result.stderr
    assert out_shuffled.read_bytes() == outputs[0]


def test_cli_evaluate_fails_closed_on_invalid_input(tmp_path: Path) -> None:
    suite_path = _write_json(tmp_path / "suite.json", _suite_payload())
    policies_path = _write_json(tmp_path / "policies.json", _policies_payload())
    bad_rows = _full_rows()
    bad_rows[0]["task_id"] = "UNKNOWN"
    obs_path = _write_jsonl(tmp_path / "bad.jsonl", bad_rows)
    out_path = tmp_path / "should-not-exist.json"
    summary_path = tmp_path / "should-not-exist.md"

    result = _run_cli(
        "evaluate",
        "--suite",
        str(suite_path),
        "--policies",
        str(policies_path),
        "--observations",
        str(obs_path),
        "--out",
        str(out_path),
        "--summary",
        str(summary_path),
    )
    assert result.returncode == 1
    payload = json.loads(result.stderr)
    assert payload["status"] == "invalid"
    assert any("unknown task_id" in error for error in payload["errors"])
    assert not out_path.exists()
    assert not summary_path.exists()
