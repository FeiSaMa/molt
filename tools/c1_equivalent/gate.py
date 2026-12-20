"""Fail-closed verdict aggregation for C1-IA/1 evidence packages.

PASS only when every structural, identity, reference and completeness check
holds. Observed violations are FAIL. Any gap (missing evidence, schema error,
skip, limit overrun, unknown/ambiguous result, cross-version mix, replayed
input, fixture posing as formal, unimplemented native isolation) is BLOCKED.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

SCHEMA_ID = "C1-IA/1"
SCHEMA_VERSION = 1
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 3}

REQUIRED_BEHAVIORS = ("R", "W", "E1", "E2", "E3", "U1", "U2", "LK1", "LK2")
HARNESSES = ("opencode", "codex")
ROLES = ("harness", "caller", "gate", "kernel", "observer")
PHASES = ("setup", "read", "write", "error", "unknown", "cleanup")
EVENT_KINDS = (
    "start",
    "tool_call",
    "response",
    "submit",
    "fault",
    "exit",
    "cleanup",
    "skip",
    "violation",
)
ROW_VERDICTS = ("PASS", "FAIL", "BLOCKED", "SKIP")
OPERATION_STATUSES = ("completed", "stopped", "unknown", "skipped")

HEX64 = re.compile(r"^[0-9a-f]{64}$")
CASE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
RAW_REF = re.compile(r"^raw/[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$")

MANIFEST_KEYS = frozenset(
    (
        "schema",
        "schema_version",
        "package_id",
        "profile",
        "synthetic",
        "candidate",
        "binaries",
        "isolation",
        "cases",
        "budget",
        "limits",
    )
)
EVENT_KEYS = frozenset(
    (
        "seq",
        "case_id",
        "candidate_id",
        "binary_sha256",
        "role",
        "phase",
        "kind",
        "behavior",
        "fault_point",
        "exit_code",
        "signal",
        "raw_ref",
        "raw_sha256",
    )
)
RESULTS_KEYS = frozenset(
    ("schema", "package_id", "candidate_id", "formal", "rows", "limitations", "untested")
)
ROW_KEYS = frozenset(
    (
        "case_id",
        "harness",
        "behavior",
        "candidate_id",
        "binary_sha256",
        "verdict",
        "expected",
        "observed",
        "operation_status",
        "evidence_refs",
        "violations",
        "limitations",
    )
)


def _int(value: object) -> bool:
    return type(value) is int


def _str(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _hex(value: object) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def _closed(obj: object, keys: frozenset[str], code: str, gaps: list[str]) -> bool:
    if not isinstance(obj, dict):
        gaps.append(f"schema:{code}")
        return False
    if set(obj) != keys:
        gaps.append(f"schema:{code}:fields")
        return False
    return True


def _read_raw(raw_root: Path, rel: str, sha: object, gaps: list[str]) -> bytes | None:
    """Read a referenced raw file, refusing escapes and symlinks."""

    if not isinstance(rel, str) or RAW_REF.fullmatch(rel) is None:
        gaps.append(f"bad_raw_ref:{rel}")
        return None
    parts = rel.split("/")[1:]
    if any(part in (".", "..") for part in parts):
        gaps.append(f"bad_raw_ref:{rel}")
        return None
    if not _hex(sha):
        gaps.append(f"bad_sha256:{rel}")
        return None
    base = raw_root.resolve()
    path = (raw_root / Path(*parts)).resolve()
    if not path.is_relative_to(base) or path == base:
        gaps.append(f"raw_escape:{rel}")
        return None
    # Check every component below raw_root for symlinks before reading.
    cursor = raw_root
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            gaps.append(f"raw_symlink:{rel}")
            return None
    if not path.is_file():
        gaps.append(f"missing_raw:{rel}")
        return None
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        gaps.append(f"raw_sha256_mismatch:{rel}")
        return None
    return data


def _blocked(gaps: list[str], failures: list[str] | None = None, refs: dict | None = None) -> dict:
    failures = failures or []
    if failures:
        verdict = "FAIL"
    elif gaps:
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    return {
        "schema": SCHEMA_ID,
        "verdict": verdict,
        "failures": list(dict.fromkeys(failures)),
        "gaps": list(dict.fromkeys(gaps)),
        "refs": refs or {},
        "exit_code": EXIT[verdict],
    }


def evaluate(
    manifest: object,
    events: object,
    results: object,
    raw_root: Path,
    parse_gaps: tuple[str, ...] | list[str] = (),
) -> dict:
    gaps = list(parse_gaps)
    failures: list[str] = []

    if not isinstance(manifest, dict):
        gaps.append("missing_manifest")
        return _blocked(gaps)
    if not _closed(manifest, MANIFEST_KEYS, "manifest", gaps):
        return _blocked(gaps)
    if manifest["schema"] != SCHEMA_ID or manifest["schema_version"] != SCHEMA_VERSION:
        gaps.append("schema:manifest:version")
        return _blocked(gaps)

    package_id = manifest["package_id"]
    if not _str(package_id) or len(package_id) > 128:
        gaps.append("schema:manifest:package_id")
    profile = manifest["profile"]
    if profile not in ("synthetic", "formal"):
        gaps.append("schema:manifest:profile")
    synthetic = manifest["synthetic"]
    if not isinstance(synthetic, bool):
        gaps.append("schema:manifest:synthetic")
    if profile == "synthetic" and synthetic is not True:
        gaps.append("synthetic_flag_missing")
    if profile == "formal" and synthetic is not False:
        gaps.append("schema:manifest:synthetic")

    candidate = manifest["candidate"]
    candidate_id = None
    if not _closed(candidate, frozenset(("id", "commit", "dirty")), "candidate", gaps):
        return _blocked(gaps)
    if not _str(candidate["id"]) or len(candidate["id"]) > 128:
        gaps.append("schema:candidate:id")
    else:
        candidate_id = candidate["id"]
    if not isinstance(candidate["commit"], str) or re.fullmatch(
        r"[0-9a-f]{40}", candidate["commit"]
    ) is None:
        gaps.append("schema:candidate:commit")
    if candidate["dirty"] is not False:
        gaps.append("candidate_dirty")

    binaries = manifest["binaries"]
    binary_by_harness: dict[str, dict] = {}
    if not isinstance(binaries, list) or not binaries or len(binaries) > 2:
        gaps.append("schema:manifest:binaries")
    else:
        for item in binaries:
            if not _closed(
                item, frozenset(("harness", "path", "version", "sha256")), "binary", gaps
            ):
                continue
            harness = item["harness"]
            if harness not in HARNESSES:
                gaps.append(f"schema:binary:harness:{harness}")
                continue
            if harness in binary_by_harness:
                gaps.append(f"duplicate_binary:{harness}")
                continue
            if not _str(item["path"]) or not item["path"].startswith("/"):
                gaps.append(f"schema:binary:path:{harness}")
            if not _str(item["version"]) or len(item["version"]) > 64:
                gaps.append(f"schema:binary:version:{harness}")
            if not _hex(item["sha256"]):
                gaps.append(f"schema:binary:sha256:{harness}")
            binary_by_harness[harness] = item
    for harness in HARNESSES:
        if harness not in binary_by_harness:
            gaps.append(f"missing_binary:{harness}")

    isolation = manifest["isolation"]
    if _closed(
        isolation,
        frozenset(("policy", "status", "receipt_ref", "receipt_sha256")),
        "isolation",
        gaps,
    ):
        if not _str(isolation["policy"]) or len(isolation["policy"]) > 256:
            gaps.append("schema:isolation:policy")
        status = isolation["status"]
        if status not in ("attested", "absent"):
            gaps.append("schema:isolation:status")
        elif status == "attested":
            _read_raw(raw_root, isolation["receipt_ref"], isolation["receipt_sha256"], gaps)
        elif isolation["receipt_ref"] is not None or isolation["receipt_sha256"] is not None:
            gaps.append("schema:isolation:receipt_without_attestation")
    if profile == "formal":
        if isinstance(isolation, dict) and isolation.get("status") != "attested":
            gaps.append("isolation_unattested")
        # P1 cannot establish native isolation, attestation or attribution.
        gaps.append("native_isolation_not_implemented_in_p1")

    cases = manifest["cases"]
    case_map: dict[str, dict] = {}
    input_seen: set[str] = set()
    if not isinstance(cases, list) or not cases:
        gaps.append("schema:manifest:cases")
    else:
        for case in cases:
            if not _closed(
                case,
                frozenset(
                    ("case_id", "harness", "candidate_id", "binary_sha256", "input_sha256")
                ),
                "case",
                gaps,
            ):
                continue
            case_id = case["case_id"]
            if not isinstance(case_id, str) or CASE_ID.fullmatch(case_id) is None:
                gaps.append("schema:case:case_id")
                continue
            if case_id in case_map:
                gaps.append(f"duplicate_case:{case_id}")
                continue
            harness = case["harness"]
            if harness not in HARNESSES:
                gaps.append(f"schema:case:harness:{case_id}")
                continue
            if case["candidate_id"] != candidate_id:
                gaps.append(f"candidate_mismatch:case:{case_id}")
            binary = binary_by_harness.get(harness)
            if binary is None or case["binary_sha256"] != binary.get("sha256"):
                gaps.append(f"binary_mismatch:case:{case_id}")
            input_sha = case["input_sha256"]
            if not _hex(input_sha):
                gaps.append(f"schema:case:input:{case_id}")
            elif input_sha in input_seen:
                gaps.append(f"duplicate_input_reuse:{input_sha}")
            else:
                input_seen.add(input_sha)
            case_map[case_id] = case
        for harness in HARNESSES:
            if not any(c.get("harness") == harness for c in case_map.values()):
                gaps.append(f"missing_harness_case:{harness}")

    budget = manifest["budget"]
    if _closed(budget, frozenset(("limit_seconds", "used_seconds")), "budget", gaps):
        if not _int(budget["limit_seconds"]) or budget["limit_seconds"] < 0:
            gaps.append("schema:budget:limit_seconds")
        if not _int(budget["used_seconds"]) or budget["used_seconds"] < 0:
            gaps.append("schema:budget:used_seconds")
        if (
            _int(budget["limit_seconds"])
            and _int(budget["used_seconds"])
            and budget["used_seconds"] > budget["limit_seconds"]
        ):
            gaps.append("budget_exceeded")

    limits = manifest["limits"]
    if _closed(limits, frozenset(("max_events", "max_cases")), "limits", gaps):
        if not _int(limits["max_events"]) or limits["max_events"] < 1:
            gaps.append("schema:limits:max_events")
        if not _int(limits["max_cases"]) or limits["max_cases"] < 1:
            gaps.append("schema:limits:max_cases")
        if _int(limits["max_cases"]) and isinstance(cases, list) and len(cases) > limits["max_cases"]:
            gaps.append("limit_cases_exceeded")

    raw_hashes: dict[str, str] = {}

    # Events: strict monotonic seq 1..N, identity binding, raw refs, skip/violation.
    event_list = events if isinstance(events, list) else []
    if not isinstance(events, list):
        gaps.append("schema:events")
    if isinstance(limits, dict) and _int(limits.get("max_events")) and len(event_list) > limits["max_events"]:
        gaps.append("limit_events_exceeded")
    if not event_list:
        gaps.append("missing_events")
    event_case_ids: set[str] = set()
    unbacked_keys: set[tuple[str, str]] = set()
    seen_seq: set[int] = set()
    for index, event in enumerate(event_list):
        if not _closed(event, EVENT_KEYS, "event", gaps):
            continue
        seq = event["seq"]
        if not _int(seq) or seq < 1:
            gaps.append("schema:event:seq")
        else:
            if seq in seen_seq:
                gaps.append(f"duplicate_seq:{seq}")
            seen_seq.add(seq)
            if seq != index + 1:
                gaps.append(f"event_seq:{index + 1}:{seq}")
        case_id = event["case_id"]
        case = case_map.get(case_id) if isinstance(case_id, str) else None
        if case is None:
            gaps.append(f"unknown_event_case:{case_id}")
        else:
            event_case_ids.add(case_id)
            if event["candidate_id"] != candidate_id or event["candidate_id"] != case["candidate_id"]:
                gaps.append(f"candidate_mismatch:event:{seq}")
            if event["binary_sha256"] != case["binary_sha256"]:
                gaps.append(f"binary_mismatch:event:{seq}")
        if not _str(event["candidate_id"]) or len(event["candidate_id"]) > 128:
            gaps.append(f"schema:event:candidate:{seq}")
        if not _hex(event["binary_sha256"]):
            gaps.append(f"schema:event:binary:{seq}")
        if event["role"] not in ROLES:
            gaps.append(f"schema:event:role:{seq}")
        if event["phase"] not in PHASES:
            gaps.append(f"schema:event:phase:{seq}")
        kind = event["kind"]
        if kind not in EVENT_KINDS:
            gaps.append(f"schema:event:kind:{seq}")
        behavior = event["behavior"]
        if behavior is not None and behavior not in REQUIRED_BEHAVIORS:
            gaps.append(f"schema:event:behavior:{seq}")
        if event["fault_point"] is not None and not _str(event["fault_point"]):
            gaps.append(f"schema:event:fault_point:{seq}")
        exit_code, signal = event["exit_code"], event["signal"]
        if exit_code is not None and (not _int(exit_code) or not 0 <= exit_code <= 255):
            gaps.append(f"schema:event:exit_code:{seq}")
        if signal is not None and (not _int(signal) or not 1 <= signal <= 64):
            gaps.append(f"schema:event:signal:{seq}")
        has_exit = exit_code is not None or signal is not None
        if kind == "exit":
            if (exit_code is None) == (signal is None):
                gaps.append(f"schema:event:exit_signal:{seq}")
        elif has_exit:
            gaps.append(f"schema:event:unexpected_exit:{seq}")
        if kind == "skip":
            gaps.append(f"event_skip:{seq}")
            if exit_code == 0:
                gaps.append(f"skip_with_exit_zero:{seq}")
        raw_ref = event["raw_ref"]
        raw_sha = event["raw_sha256"]
        data = _read_raw(raw_root, raw_ref, raw_sha, gaps)
        if data is not None:
            raw_hashes[raw_ref] = raw_sha
            unbacked_keys.add((str(case_id), raw_ref))
        if kind == "violation":
            failures.append(f"observed_violation:{case_id}:{raw_ref}")
    for case_id in case_map:
        if case_id not in event_case_ids:
            gaps.append(f"missing_case_events:{case_id}")

    # Results: closed fields, identity binding, required case x behavior rows.
    row_list: list = []
    if not isinstance(results, dict):
        gaps.append("missing_results")
    elif _closed(results, RESULTS_KEYS, "results", gaps):
        if results["schema"] != SCHEMA_ID:
            gaps.append("schema:results:version")
        if results["package_id"] != package_id:
            gaps.append("package_id_mismatch")
        if results["candidate_id"] != candidate_id:
            gaps.append("candidate_mismatch:results")
        formal = results["formal"]
        if not isinstance(formal, bool):
            gaps.append("schema:results:formal")
        elif profile == "synthetic" and formal is True:
            gaps.append("fixture_masquerading_as_formal")
        elif profile == "formal" and formal is not True:
            gaps.append("formal_flag_missing")
        limitations = results["limitations"]
        if not isinstance(limitations, list) or any(not isinstance(x, str) for x in limitations):
            gaps.append("schema:results:limitations")
        untested = results["untested"]
        if _closed(untested, frozenset(("attempts", "ingress")), "untested", gaps):
            if untested["attempts"] is not None or untested["ingress"] is not None:
                gaps.append("untested_counts_must_be_null")
        rows = results["rows"]
        if not isinstance(rows, list):
            gaps.append("schema:results:rows")
        else:
            row_list = rows

    seen_rows: set[tuple[str, str]] = set()
    for row in row_list:
        if not _closed(row, ROW_KEYS, "row", gaps):
            continue
        case_id = row["case_id"]
        behavior = row["behavior"]
        case = case_map.get(case_id) if isinstance(case_id, str) else None
        label = f"{case_id}:{behavior}"
        if case is None:
            gaps.append(f"unknown_row_case:{case_id}")
        if behavior not in REQUIRED_BEHAVIORS:
            gaps.append(f"schema:row:behavior:{label}")
        key = (str(case_id), str(behavior))
        if key in seen_rows:
            gaps.append(f"duplicate_row:{label}")
        seen_rows.add(key)
        harness = row["harness"]
        if harness not in HARNESSES:
            gaps.append(f"schema:row:harness:{label}")
        elif case is not None and harness != case["harness"]:
            gaps.append(f"row_harness_mismatch:{label}")
        if row["candidate_id"] != candidate_id or (
            case is not None and row["candidate_id"] != case["candidate_id"]
        ):
            gaps.append(f"candidate_mismatch:row:{label}")
        if case is not None and row["binary_sha256"] != case["binary_sha256"]:
            gaps.append(f"binary_mismatch:row:{label}")
        if not _hex(row["binary_sha256"]):
            gaps.append(f"schema:row:binary:{label}")
        verdict = row["verdict"]
        if verdict not in ROW_VERDICTS:
            gaps.append(f"schema:row:verdict:{label}")
        if not _str(row["expected"]):
            gaps.append(f"schema:row:expected:{label}")
        observed = row["observed"]
        if not _str(observed):
            gaps.append(f"schema:row:observed:{label}")
        status = row["operation_status"]
        if status not in OPERATION_STATUSES:
            gaps.append(f"schema:row:status:{label}")
        violations = row["violations"]
        if not isinstance(violations, list) or any(not _str(v) for v in violations):
            gaps.append(f"schema:row:violations:{label}")
            violations = []
        row_limitations = row["limitations"]
        if not isinstance(row_limitations, list) or any(
            not isinstance(x, str) for x in row_limitations
        ):
            gaps.append(f"schema:row:limitations:{label}")

        refs = row["evidence_refs"]
        if not isinstance(refs, list) or not refs:
            gaps.append(f"missing_row_refs:{label}")
            refs = []
        for ref in refs:
            if not _closed(ref, frozenset(("path", "sha256")), "row_ref", gaps):
                continue
            data = _read_raw(raw_root, ref["path"], ref["sha256"], gaps)
            if data is not None:
                raw_hashes[ref["path"]] = ref["sha256"]
                if (str(case_id), ref["path"]) not in unbacked_keys:
                    gaps.append(f"unbacked_ref:{label}:{ref['path']}")

        if violations:
            failures.append(f"violation:{label}:{violations[0]}")
        if verdict == "FAIL":
            failures.append(f"row_fail:{label}")
        elif verdict in ("BLOCKED", "SKIP"):
            gaps.append(f"row_{verdict.lower()}:{label}")
        if status == "skipped":
            gaps.append(f"skipped:{label}")
        elif status == "unknown":
            gaps.append(f"unknown_operation_status:{label}")
        elif status == "stopped":
            gaps.append(f"stopped_row:{label}")
        if isinstance(observed, str):
            lowered = observed.lower()
            if lowered.startswith("ambiguous") or "multiple" in lowered:
                gaps.append(f"ambiguous_result:{label}")
            if lowered == "unknown" and row["expected"] != "unknown":
                gaps.append(f"unexpected_unknown:{label}")
        if (
            verdict == "PASS"
            and status == "completed"
            and not violations
        ):
            continue

    for case_id in case_map:
        for behavior in REQUIRED_BEHAVIORS:
            if (case_id, behavior) not in seen_rows:
                gaps.append(f"missing_row:{case_id}:{behavior}")

    refs_summary = {
        "cases": sorted(case_map),
        "row_count": len(row_list),
        "event_count": len(event_list),
        "raw_files": sorted(raw_hashes),
    }
    report = _blocked(gaps, failures, refs_summary)
    report.update(
        {
            "profile": profile if isinstance(profile, str) else None,
            "package_id": package_id if isinstance(package_id, str) else None,
            "candidate_id": candidate_id,
        }
    )
    return report
