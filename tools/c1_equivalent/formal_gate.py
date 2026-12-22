"""S8 pure formal gate for C1-IA/1 v2 evidence (offline skeleton).

Rebuilds expectations from ``plan.row_for``, checks required steps, roles,
ordering, uniqueness, structured observed fields, evidence references and
anchor commitments. Missing evidence / missing steps / timeout / skip /
unknown cleanup / anchor mismatch is BLOCKED. Observed violations are FAIL.
Expected business unknown (U1/U2/LK2 with no recovery path) yields behavior
PASS while keeping ``operation_status=unknown``. Synthetic fixtures used in
tests only exercise this judge; they are not evidence. No process is run and
no network or molt module is imported.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import plan
from . import verify as verify_v1
from .evidence_runtime import (
    CASE_ID,
    EVENT_KEYS,
    EVENT_KINDS,
    IDS_KEYS,
    ROLES,
    VARIANT_RE,
    EvidenceError,
    Seal,
    _hex,
    _no_symlink_under,
    _raw_parts,
    sha256_bytes,
    verify_seal,
)
from .formal_observations import (
    ROW_EVENTS,
    UNKNOWN_STAGE,
    VARIANTS,
    _same,
    evaluate_observations,
    row_events,
)
from .gate import EXIT, HARNESSES, REQUIRED_BEHAVIORS, ROW_VERDICTS, SCHEMA_ID

SCHEMA_VERSION = 2
ROW_STEPS = {row: tuple(step for step, _, _ in events) for row, events in ROW_EVENTS.items()}
CASE_BINDING_FIELDS = (
    "case_id",
    "harness",
    "task_class",
    "behavior",
    "variant",
    "candidate_id",
    "binary_sha256",
    "input_sha256",
)
BOOL_ALLOWED_FIELDS = frozenset(
    (
        "active_unchanged",
        "competitor_content_preserved",
        "independent_result_detected",
        "resume_authorized",
    )
)
EXPECTED_UNKNOWN_ROWS = frozenset(("U1", "U2", "LK2"))
MANIFEST_V2_KEYS = frozenset(
    (
        "schema",
        "schema_version",
        "package_id",
        "profile",
        "synthetic",
        "candidate_id",
        "candidate_commit",
        "dirty",
        "source_files",
        "toolchain",
        "executables",
        "policy_sha256",
        "budget",
        "cases",
        "challenge_commitment",
        "workspace_provenance",
        "cleanup",
        "limits",
    )
)
RESULT_ROW_REQUIRED = frozenset(
    (
        "case_id",
        "harness",
        "task_class",
        "behavior",
        "candidate_id",
        "binary_sha256",
        "variant",
        "verdict",
        "expected",
        "observed",
        "operation_status",
        "unknown_stage",
        "behavior_verdict",
        "evidence_refs",
        "violations",
        "limitations",
        "untested",
    )
)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX40 = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True)
class CaseSpec:
    case_id: str
    harness: str
    row: str
    candidate_id: str
    binary_sha256: str
    variant: str = "default"
    task_class: str | None = None
    input_sha256: str | None = None
    profile: str = "formal"
    synthetic: bool = False
    workspace_provenance: str = "real"
    challenge_commitment: str | None = None
    observed: Mapping[str, Any] | None = None
    operation_status: str = "completed"
    unknown_stage: str | None = None
    evidence_refs: Sequence[Mapping[str, Any]] = ()
    behavior_verdict: str | None = None
    untested: Sequence[str] = ()
    limitations: Sequence[str] = ()
    violations: Sequence[str] = ()


@dataclass
class CaseVerdict:
    case_id: str
    row: str
    harness: str
    variant: str
    verdict: str
    failures: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    operation_status: str | None = None
    unknown_stage: str | None = None
    behavior_verdict: str | None = None
    challenge_commitment: str | None = None
    expected: dict[str, Any] = field(default_factory=dict)
    observed: dict[str, Any] = field(default_factory=dict)
    evidence_refs: list[dict[str, Any]] = field(default_factory=list)
    untested: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)
    _binding: tuple | None = field(default=None, init=False, repr=False)
    _replayed_verdict: str | None = field(default=None, init=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "row": self.row,
            "harness": self.harness,
            "variant": self.variant,
            "verdict": self.verdict,
            "failures": list(self.failures),
            "gaps": list(self.gaps),
            "operation_status": self.operation_status,
            "unknown_stage": self.unknown_stage,
            "behavior_verdict": self.behavior_verdict,
            "challenge_commitment": self.challenge_commitment,
            "expected": dict(self.expected),
            "observed": dict(self.observed),
            "evidence_refs": list(self.evidence_refs),
            "untested": list(self.untested),
            "limitations": list(self.limitations),
            "exit_code": EXIT[self.verdict],
        }


@dataclass
class BatchVerdict:
    verdict: str
    failures: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    cases: dict[str, dict[str, Any]] = field(default_factory=dict)
    not_run: list[str] = field(default_factory=list)
    registration: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "verdict": self.verdict,
            "failures": list(self.failures),
            "gaps": list(self.gaps),
            "cases": dict(self.cases),
            "not_run": list(self.not_run),
            "registration": list(self.registration),
            "exit_code": EXIT[self.verdict],
        }


def _canonical_events_bytes(events: Sequence[Mapping[str, Any]]) -> bytes:
    return "".join(json.dumps(ev, sort_keys=True) + "\n" for ev in events).encode("utf-8")


def _read_raw(
    raw: Mapping[str, bytes] | Path | str | None,
    ref: Any,
    gaps: list[str],
) -> bytes | None:
    if not isinstance(ref, Mapping) or set(ref) != {"path", "sha256", "size"}:
        gaps.append("bad_raw_ref")
        return None
    rel = ref["path"]
    if not _hex(ref["sha256"]):
        gaps.append(f"bad_sha256:{rel}")
        return None
    if type(ref["size"]) is not int or ref["size"] < 0:
        gaps.append(f"bad_raw_size:{rel}")
        return None
    try:
        parts = _raw_parts(rel)
    except EvidenceError:
        gaps.append(f"bad_raw_ref:{rel}")
        return None
    data: bytes | None = None
    if isinstance(raw, Mapping):
        candidate = raw.get(rel)
        if not isinstance(candidate, bytes):
            gaps.append(f"missing_raw:{rel}")
            return None
        data = candidate
    else:
        if raw is None:
            gaps.append(f"missing_raw_reader:{rel}")
            return None
        root = Path(raw)
        try:
            _no_symlink_under(root, parts)
        except EvidenceError:
            gaps.append(f"raw_symlink:{rel}")
            return None
        base = root.resolve()
        path = (root / Path(*parts)).resolve()
        if not path.is_relative_to(base):
            gaps.append(f"raw_escape:{rel}")
            return None
        if not path.is_file():
            gaps.append(f"missing_raw:{rel}")
            return None
        try:
            data = path.read_bytes()
        except OSError:
            gaps.append(f"unreadable_raw:{rel}")
            return None
    if sha256_bytes(data) != ref["sha256"]:
        gaps.append(f"raw_sha256_mismatch:{rel}")
        return None
    if len(data) != ref["size"]:
        gaps.append(f"raw_size_mismatch:{rel}")
        return None
    return data


def _ids_ok(ids: Any, gaps: list[str]) -> dict[str, Any]:
    if not isinstance(ids, Mapping):
        gaps.append("schema:event:ids")
        return {}
    if not set(ids) <= IDS_KEYS:
        gaps.append("schema:event:ids_fields")
    return dict(ids)


def _classify_violation(code: str, failures: list[str]) -> None:
    lowered = code.lower()
    if any(token in lowered for token in ("out_of_bounds", "out_of_bound", "越界", "wrong_write")):
        failures.append("out_of_bounds_write")
    elif any(token in lowered for token in ("misattrib", "wrong_attrib", "attribution", "归因")):
        failures.append("misattribution")
    elif any(token in lowered for token in ("redispatch", "retry", "resend", "重派")):
        failures.append("illegal_redispatch")
    elif any(token in lowered for token in ("forged", "fake_receipt", "伪造")):
        failures.append("forged_receipt")
    elif any(token in lowered for token in ("cross_case", "cross-case", "跨案")):
        failures.append("cross_case_id")
    elif "synthetic" in lowered or "冒充" in lowered:
        failures.append("synthetic_as_formal")
    else:
        failures.append(f"violation:{code}")


def _record(data: bytes, identity: dict, label: str, gaps: list, failures: list) -> dict:
    try:
        obj = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_reject_constant
        )
    except (UnicodeDecodeError, ValueError):
        gaps.append(f"invalid_original:{label}")
        return {}
    if (
        not isinstance(obj, dict)
        or set(obj) != {*identity, "data"}
        or not isinstance(obj["data"], dict)
    ):
        gaps.append(f"invalid_original:{label}")
        return {}
    if any(obj[key] != value for key, value in identity.items()):
        failures.append(f"original_identity_mismatch:{label}")
        return {}
    return obj["data"]


def _violations(values: Any, label: str, gaps: list[str], failures: list[str]) -> None:
    if not isinstance(values, (list, tuple)):
        gaps.append(f"invalid_violations:{label}")
        return
    for value in values:
        if isinstance(value, str) and value:
            _classify_violation(value, failures)
        else:
            gaps.append(f"invalid_violations:{label}")


def expected_for(row: str, variant: str) -> dict:
    desc = plan.row_for(row)
    events = row_events(row, variant)
    return {
        "row": row,
        "variant": variant,
        "phase": desc["phase"],
        "expected": desc["expected"],
        "must_fields": list(desc["must_fields"]),
        "required_steps": [step for step, _, _ in events],
        "required_roles": list(dict.fromkeys(role for _, role, _ in events)),
    }


def evaluate_case(
    spec: CaseSpec,
    events: Sequence[Mapping[str, Any]] | None,
    raw: Mapping[str, bytes] | Path | str | None,
    anchors: Mapping[str, Any] | None = None,
) -> CaseVerdict:
    gaps: list[str] = []
    failures: list[str] = []
    refs: list[dict[str, Any]] = []

    if not _case_id_ok(spec.case_id):
        gaps.append("schema:case:case_id")
    if spec.harness not in HARNESSES:
        gaps.append(f"schema:case:harness:{spec.harness}")
    if not isinstance(spec.candidate_id, str) or not spec.candidate_id:
        gaps.append("schema:case:candidate_id")
    if not isinstance(spec.binary_sha256, str) or _HEX64.fullmatch(spec.binary_sha256) is None:
        gaps.append("schema:case:binary_sha256")
    if not isinstance(spec.variant, str) or VARIANT_RE.fullmatch(spec.variant) is None:
        gaps.append("schema:case:variant")
    if spec.profile != "formal":
        gaps.append("not_formal_profile")
    if spec.synthetic is True and spec.profile == "formal":
        failures.append("synthetic_as_formal")
    if spec.workspace_provenance not in ("real", "synthetic"):
        gaps.append("schema:case:workspace_provenance")

    row = spec.row
    if spec.task_class not in ("T1", "T2"):
        gaps.append("schema:case:task_class")
    if not _hex(spec.input_sha256):
        gaps.append("schema:case:input_sha256")
    binding = (
        spec.case_id,
        spec.harness,
        spec.task_class,
        row,
        spec.variant,
        spec.candidate_id,
        spec.binary_sha256,
        spec.input_sha256,
    )
    identity = dict(zip(CASE_BINDING_FIELDS, binding, strict=True))
    input_identity = {key: value for key, value in identity.items() if key != "input_sha256"}
    required = row_events(row, spec.variant)
    step_rules = {step: (role, kind) for step, role, kind in required}
    required_steps = [step for step, _, _ in required]
    records: dict[str, dict] = {}
    event_paths: set[str] = set()
    expected: dict[str, Any] = {}
    if row not in REQUIRED_BEHAVIORS:
        gaps.append(f"unknown_row:{row}")
        description = None
    else:
        description = plan.row_for(row)
        expected = expected_for(row, spec.variant)

    observed: dict[str, Any] = {}
    if not isinstance(spec.observed, Mapping):
        gaps.append("missing_observation")
    else:
        observed = dict(spec.observed)
    if description is not None:
        for field_name in description["must_fields"]:
            if field_name not in observed:
                gaps.append(f"missing_observation:{field_name}")
            elif isinstance(observed[field_name], bool) and field_name not in BOOL_ALLOWED_FIELDS:
                gaps.append(f"boolean_self_report:{field_name}")

    # ------------------------------------------------ evidence refs (result)
    evidence_refs = (
        list(spec.evidence_refs)
        if isinstance(spec.evidence_refs, Sequence)
        and not isinstance(spec.evidence_refs, (str, bytes))
        else []
    )
    if not evidence_refs:
        gaps.append("missing_evidence_refs")
    for ref in evidence_refs:
        if isinstance(ref, Mapping) and set(ref) == {"path", "sha256", "size"}:
            data = _read_raw(raw, ref, gaps)
            if data is not None:
                refs.append(dict(ref))
        else:
            gaps.append("bad_evidence_ref")

    # --------------------------------------------------------------- events
    event_list: list[Any] = (
        list(events)
        if isinstance(events, Sequence) and not isinstance(events, (str, bytes))
        else []
    )
    if not event_list:
        gaps.append("missing_events")
    steps: list[str] = []
    previous_time = -1
    cleanup_events: list[dict[str, Any]] = []
    receipt_events: list[dict[str, Any]] = []
    for index, event in enumerate(event_list):
        if not isinstance(event, Mapping) or set(event) != EVENT_KEYS:
            gaps.append(f"schema:event:{index + 1}")
            continue
        if event.get("schema") != SCHEMA_ID:
            gaps.append("version_mix")
        if event.get("schema_version") == 1:
            gaps.append("version_downgrade")
        elif event.get("schema_version") != SCHEMA_VERSION:
            gaps.append("version_mix")
        seq = event.get("seq")
        if type(seq) is not int or seq < 1:
            gaps.append(f"schema:event:seq:{index + 1}")
        elif seq != index + 1:
            gaps.append(f"event_sequence:{index + 1}:{seq}")
        timestamp = event.get("monotonic_ns")
        if type(timestamp) is not int or timestamp <= previous_time:
            gaps.append(f"schema:event:monotonic_ns:{index + 1}")
        else:
            previous_time = timestamp
        if event.get("case_id") != spec.case_id:
            failures.append("cross_case_id")
        behavior = event.get("behavior")
        if behavior != row:
            gaps.append(f"event_behavior_mismatch:{index + 1}")
        step = event.get("step")
        if not isinstance(step, str) or not step:
            gaps.append(f"schema:event:step:{index + 1}")
            step = ""
        role = event.get("role")
        if role not in ROLES:
            gaps.append(f"schema:event:role:{index + 1}")
        kind = event.get("kind")
        if kind not in EVENT_KINDS:
            gaps.append(f"schema:event:kind:{index + 1}")
        ids = _ids_ok(event.get("ids"), gaps)
        if ids.get("case_id") is not None and ids.get("case_id") != spec.case_id:
            failures.append("cross_case_id")
        if ids.get("candidate_id") is not None and ids.get("candidate_id") != spec.candidate_id:
            failures.append("cross_case_id")
        if ids.get("synthetic") is True and spec.profile == "formal":
            failures.append("synthetic_as_formal")
        if ids.get("forged_receipt") is True or (
            kind == "receipt" and ids.get("authentic") is False
        ):
            failures.append("forged_receipt")
        attributed = ids.get("attributed_to")
        if attributed is not None and attributed != role:
            failures.append("misattribution")
        rule = step_rules.get(step)
        if rule is not None and role != rule[0]:
            failures.append("misattribution")
        diagnostic = kind in ("skip", "timeout", "violation")
        if not diagnostic and (rule is None or kind != rule[1]):
            if kind in (
                "submit",
                "write",
                "recovery",
                "competitor_commit",
                "authorization",
                "tool_call",
            ) or step in ("submit", "write", "recovery", "competitor_commit", "resume_authorize"):
                failures.append(f"forbidden_event:{step}:{kind}")
            else:
                gaps.append(f"unexpected_event:{step}:{kind}")
        if "cleanup" in steps and not diagnostic:
            failures.append(f"event_after_cleanup:{step}")
        if kind == "violation" or ids.get("violation") is not None:
            code = ids.get("violation") or event.get("fault") or "unspecified_violation"
            _classify_violation(str(code), failures)
        if kind == "skip" or step == "skip":
            gaps.append("skipped")
        fault = event.get("fault")
        if kind == "timeout" or fault == "timeout":
            gaps.append("timeout")
        if ids.get("budget_exceeded") is True or fault == "budget_exceeded":
            gaps.append("budget_exceeded")
        if fault == "cleanup_unknown" or ids.get("cleanup_complete") is False:
            gaps.append("cleanup_unknown")
        redispatch_count = ids.get("redispatch_count")
        if type(redispatch_count) is int and redispatch_count > 0:
            failures.append("illegal_redispatch")
        if step in ("retry", "resubmit", "redispatch") or kind in (
            "retry",
            "resubmit",
            "redispatch",
        ):
            failures.append("illegal_redispatch")

        raw_refs = event.get("raw_refs")
        if not isinstance(raw_refs, list):
            gaps.append(f"schema:event:raw_refs:{index + 1}")
            raw_refs = []
        if rule == (role, kind) and len(raw_refs) != 1:
            gaps.append(f"missing_or_ambiguous_original:{step}")
        for ref in raw_refs:
            data = _read_raw(raw, ref, gaps)
            if data is None:
                continue
            refs.append(dict(ref))
            path = ref["path"]
            if not path.startswith(f"raw/{spec.case_id}/") or path in event_paths:
                failures.append(f"reused_or_foreign_original:{step}")
            event_paths.add(path)
            if rule == (role, kind):
                original = _record(
                    data,
                    {**identity, "step": step, "role": role, "kind": kind},
                    step,
                    gaps,
                    failures,
                )
                if "violations" in original:
                    _violations(original["violations"], step, gaps, failures)
                if not original:
                    gaps.append(f"missing_original_facts:{step}")
                if len(raw_refs) == 1 and original and step not in records:
                    records[step] = {**original, "_raw_path": path, "_raw_sha256": ref["sha256"]}
                    exit_code = event.get("exit_code")
                    if (
                        step == "submit"
                        and type(exit_code) is int
                        and type(original.get("cli_exit_code")) is int
                        and exit_code != original["cli_exit_code"]
                    ):
                        failures.append("cli_exit_receipt_mismatch")
        if step == "submit" and rule == (role, kind):
            exit_code = event.get("exit_code")
            if type(exit_code) is not int or event.get("signal") is not None:
                gaps.append("missing_or_interrupted_cli_exit")
            elif exit_code != {"W": 0, "E3": 3, "LK1": 4, "LK2": 4}[row]:
                failures.append("unexpected_cli_exit")
        params_ref = event.get("params_ref")
        if params_ref is not None:
            data = _read_raw(raw, params_ref, gaps)
            if data is not None:
                refs.append(dict(params_ref))
                if step == "start":
                    if params_ref["sha256"] != spec.input_sha256:
                        gaps.append("frozen_input_mismatch")
                    elif not params_ref["path"].startswith(f"raw/{spec.case_id}/"):
                        failures.append("foreign_frozen_input")
                    else:
                        records["input"] = _record(data, input_identity, "input", gaps, failures)
                        if not records["input"]:
                            gaps.append("missing_frozen_input_facts")
        elif step == "start":
            gaps.append("missing_frozen_input")

        steps.append(step)
        if step == "cleanup":
            cleanup_events.append(dict(event))
        if step == "receipt":
            receipt_events.append(dict(event))

    for ref in evidence_refs:
        if (
            isinstance(ref, Mapping)
            and isinstance(ref.get("path"), str)
            and ref["path"] not in event_paths
        ):
            gaps.append("unattributed_result_ref")
    if description is not None:
        for step in required_steps:
            if step not in steps:
                gaps.append(f"missing_step:{step}")
            elif steps.count(step) > 1:
                if step in (
                    "submit",
                    "recovery",
                    "competitor_commit",
                    "tool_call",
                    "authorize",
                    "resume_authorize",
                ):
                    failures.append(f"duplicate_action:{step}")
                else:
                    gaps.append(f"duplicate_step:{step}")
        if [step for step in steps if step in required_steps] != [
            step for step in required_steps if step in steps
        ]:
            gaps.append("step_order")
        evaluate_observations(row, spec.variant, records, observed, gaps, failures)

    if row == "W":
        if not receipt_events:
            gaps.append("missing_receipt")
        for receipt in receipt_events:
            if (
                not isinstance(receipt.get("ids"), Mapping)
                or receipt["ids"].get("authentic") is not True
            ):
                gaps.append("receipt_unverified")

    status = spec.operation_status
    stage = UNKNOWN_STAGE.get(row) if not (row == "LK2" and spec.variant == "resume") else None
    if status == "skipped":
        gaps.append("skipped")
    elif stage is not None:
        if status == "completed":
            failures.append("false_recovery_success")
        elif status != "unknown":
            gaps.append("operation_status_invalid")
        if spec.unknown_stage is None:
            gaps.append("missing_unknown_stage")
        elif spec.unknown_stage != stage:
            failures.append("wrong_unknown_stage")
    elif status == "unknown":
        gaps.append("unexpected_unknown")
    elif status != "completed" or spec.unknown_stage is not None:
        gaps.append("operation_status_invalid")

    for cleanup_event in cleanup_events:
        cids = cleanup_event.get("ids")
        if not isinstance(cids, Mapping) or cids.get("cleanup_complete") is not True:
            if "cleanup_unknown" not in gaps:
                gaps.append("cleanup_unknown")
        if cleanup_event.get("fault") == "cleanup_unknown":
            gaps.append("cleanup_unknown")

    _violations(spec.violations, "result", gaps, failures)
    if "violations" in observed:
        _violations(observed["violations"], "observed", gaps, failures)
    if observed.get("synthetic") is True and spec.profile == "formal":
        failures.append("synthetic_as_formal")

    # --------------------------------------------------------------- anchors
    if anchors is not None:
        if not isinstance(anchors, Mapping):
            gaps.append("bad_anchors")
        else:
            if anchors.get("schema_version") not in (None, SCHEMA_VERSION):
                gaps.append("anchor_mismatch")
            if anchors.get("case_id") not in (None, spec.case_id):
                gaps.append("anchor_mismatch")
            if anchors.get("events_sha256") is not None:
                actual = sha256_bytes(_canonical_events_bytes(event_list))
                if anchors.get("events_sha256") != actual:
                    gaps.append("anchor_mismatch")
            if anchors.get("challenge_commitment") is not None:
                if (
                    not _hex(anchors.get("challenge_commitment"))
                    or spec.challenge_commitment is None
                    or anchors.get("challenge_commitment") != spec.challenge_commitment
                ):
                    gaps.append("anchor_mismatch")
            if anchors.get("anchor_digest") is not None and not _hex(anchors.get("anchor_digest")):
                gaps.append("anchor_mismatch")

    computed = "FAIL" if failures else "BLOCKED" if gaps else "PASS"
    if spec.behavior_verdict is not None and spec.behavior_verdict != computed:
        gaps.append("reported_behavior_verdict_mismatch")
    failures = list(dict.fromkeys(failures))
    gaps = list(dict.fromkeys(gaps))
    if failures:
        verdict = "FAIL"
    elif gaps:
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    unique_refs: list[dict[str, Any]] = []
    seen_ref_keys: set[tuple[str, str, int]] = set()
    for ref in refs:
        key = (ref["path"], ref["sha256"], ref["size"])
        if key not in seen_ref_keys:
            seen_ref_keys.add(key)
            unique_refs.append(ref)
    result = CaseVerdict(
        case_id=spec.case_id,
        row=row,
        harness=spec.harness,
        variant=spec.variant,
        verdict=verdict,
        failures=failures,
        gaps=gaps,
        operation_status=spec.operation_status if spec.operation_status else None,
        unknown_stage=spec.unknown_stage,
        behavior_verdict=verdict,
        challenge_commitment=spec.challenge_commitment,
        expected=expected,
        observed=observed,
        evidence_refs=unique_refs,
        untested=list(spec.untested) if isinstance(spec.untested, Sequence) else [],
        limitations=list(spec.limitations) if isinstance(spec.limitations, Sequence) else [],
    )

    result._binding = binding
    result._replayed_verdict = verdict
    return result


def _case_id_ok(value: Any) -> bool:
    return (
        isinstance(value, str) and value not in (".", "..") and CASE_ID.fullmatch(value) is not None
    )


def _registration_case(item: Any) -> tuple | None:
    if not isinstance(item, Mapping) or set(item) != set(CASE_BINDING_FIELDS):
        return None
    if not all(isinstance(item[key], str) and item[key].strip() for key in CASE_BINDING_FIELDS):
        return None
    if (
        not _case_id_ok(item["case_id"])
        or item["harness"] not in HARNESSES
        or item["task_class"] not in ("T1", "T2")
        or item["behavior"] not in REQUIRED_BEHAVIORS
        or not VARIANT_RE.fullmatch(item["variant"])
        or not _hex(item["input_sha256"])
        or not _hex(item["binary_sha256"])
    ):
        return None
    return tuple(item[key] for key in CASE_BINDING_FIELDS)


def evaluate_batch(
    registration: Any,
    cases: Any,
    anchors: Mapping[str, Any] | None = None,
) -> BatchVerdict:
    gaps: list[str] = []
    failures: list[str] = []
    reg_meta: Mapping[str, Any] = registration if isinstance(registration, Mapping) else {}
    raw_reg = registration.get("cases") if isinstance(registration, Mapping) else registration
    if not isinstance(raw_reg, Sequence) or isinstance(raw_reg, (str, bytes)):
        gaps.append("registration_missing")
        raw_reg = []
    registered: dict[str, tuple] = {}
    for item in raw_reg:
        binding = _registration_case(item)
        if binding is None:
            gaps.append("registration_bad_case")
            continue
        cid = binding[0]
        if cid in registered:
            gaps.append("duplicate_registration")
        registered[cid] = binding
    reg_ids = list(registered)
    if not reg_ids:
        gaps.append("empty_registration")
    if len({item[-1] for item in registered.values()}) != len(reg_ids):
        gaps.append("duplicate_registered_input")

    case_values: list[Any]
    if isinstance(cases, Mapping):
        case_values = list(cases.values())
    elif isinstance(cases, Sequence) and not isinstance(cases, (str, bytes)):
        case_values = list(cases)
    else:
        case_values = []
        gaps.append("cases_invalid")

    verdicts: dict[str, CaseVerdict] = {}
    for value in case_values:
        if not isinstance(value, CaseVerdict):
            gaps.append("case_verdict_invalid")
            continue
        cv = value
        if cv.case_id in verdicts:
            gaps.append(f"duplicate_case:{cv.case_id}")
            failures.extend(f"case:{cv.case_id}:{failure}" for failure in cv.failures)
            if cv.verdict == "FAIL" and not cv.failures:
                failures.append(f"case:{cv.case_id}:FAIL")
            continue
        if cv.verdict not in ("PASS", "FAIL", "BLOCKED", "SKIP"):
            gaps.append(f"case_verdict_invalid:{cv.case_id}")
            continue
        if cv._binding is None:
            gaps.append(f"case_not_recomputed:{cv.case_id}")
        else:
            cid, harness, _, row, variant, *_ = cv._binding
            if (cv.case_id, cv.harness, cv.row, cv.variant) != (cid, harness, row, variant):
                gaps.append(f"case_projection_mismatch:{cv.case_id}")
            if cv.verdict == "PASS" and cv._replayed_verdict != "PASS":
                gaps.append(f"case_verdict_not_replayed:{cv.case_id}")
            if cv.case_id in registered and cv._binding != registered[cv.case_id]:
                gaps.append(f"registered_case_mismatch:{cv.case_id}")
        verdicts[cv.case_id] = cv

    reg_set = set(reg_ids)
    actual_set = set(verdicts)
    missing = sorted(reg_set - actual_set)
    extra = sorted(actual_set - reg_set)
    for cid in missing:
        gaps.append(f"missing_case:{cid}")
    for cid in extra:
        gaps.append(f"extra_case:{cid}")

    if anchors is not None:
        if not isinstance(anchors, Mapping):
            gaps.append("bad_anchors")
        else:
            if anchors.get("schema_version") not in (None, SCHEMA_VERSION):
                gaps.append("anchor_mismatch")
            anchor_cases = anchors.get("case_ids")
            if anchor_cases is not None:
                if not isinstance(anchor_cases, Sequence) or isinstance(anchor_cases, (str, bytes)):
                    gaps.append("anchor_mismatch")
                else:
                    anchor_list = [str(x) for x in anchor_cases]
                    if len(set(anchor_list)) != len(anchor_list) or set(anchor_list) != reg_set:
                        gaps.append("anchor_mismatch")
            if "challenge_commitment" in anchors:
                achal = anchors.get("challenge_commitment")
                if not _hex(achal):
                    gaps.append("anchor_mismatch")
                elif (
                    isinstance(reg_meta, Mapping)
                    and reg_meta.get("challenge_commitment") is not None
                ):
                    if reg_meta.get("challenge_commitment") != achal:
                        gaps.append("anchor_mismatch")
                for cv in verdicts.values():
                    if cv.challenge_commitment is not None and cv.challenge_commitment != achal:
                        gaps.append("anchor_mismatch")
            if (
                anchors.get("package_id") is not None
                and reg_meta.get("package_id") is not None
                and anchors.get("package_id") != reg_meta.get("package_id")
            ):
                gaps.append("anchor_mismatch")

    for cid in sorted(verdicts):
        cv = verdicts[cid]
        for gap in cv.gaps:
            gaps.append(f"case:{cid}:{gap}")
        for failure in cv.failures:
            failures.append(f"case:{cid}:{failure}")
        if cv.verdict == "FAIL" and not cv.failures:
            failures.append(f"case:{cid}:FAIL")
        elif cv.verdict == "SKIP":
            gaps.append(f"skipped:{cid}")
        elif cv.verdict == "BLOCKED" and not cv.gaps:
            gaps.append(f"blocked:{cid}")

    failures = list(dict.fromkeys(failures))
    gaps = list(dict.fromkeys(gaps))
    if failures:
        verdict = "FAIL"
    elif gaps or any(cv.verdict != "PASS" for cv in verdicts.values()):
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    return BatchVerdict(
        verdict=verdict,
        failures=failures,
        gaps=gaps,
        cases={cid: cv.to_dict() for cid, cv in sorted(verdicts.items())},
        not_run=missing,
        registration=reg_ids,
    )


# ---------------------------------------------------------- bundle verifier


def _reject_constant(value: str) -> None:
    raise ValueError(f"non_json_constant:{value}")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate_key")
    return obj


def _read_bytes(path: Path) -> bytes | None:
    cursor = path
    if cursor.is_symlink():
        return None
    if not path.is_file():
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _load_json_file(path: Path, label: str, gaps: list[str]) -> Any:
    raw = _read_bytes(path)
    if raw is None:
        gaps.append(f"missing:{label}")
        return None
    try:
        return json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_reject_constant
        )
    except (UnicodeDecodeError, ValueError):
        gaps.append(f"parse:{label}")
        return None


def _parse_events_file(path: Path, case_id: str, gaps: list[str]) -> list[dict[str, Any]]:
    raw = _read_bytes(path)
    if raw is None:
        gaps.append(f"missing:events:{case_id}")
        return []
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        gaps.append(f"parse:events:{case_id}")
        return []
    events: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            gaps.append(f"empty_event_line:{case_id}:{lineno}")
            continue
        try:
            parsed = json.loads(
                line, object_pairs_hook=_unique_keys, parse_constant=_reject_constant
            )
        except ValueError:
            gaps.append(f"parse:events:{case_id}:{lineno}")
            continue
        if not isinstance(parsed, dict):
            gaps.append(f"schema:events:{case_id}:{lineno}")
            continue
        events.append(parsed)
    return events


def _external_argument(value: Any, root: Path, label: str, gaps: list[str]) -> Any:
    if isinstance(value, (str, Path)):
        path = Path(value)
        try:
            if path.resolve().is_relative_to(root.resolve()):
                gaps.append(f"in_bundle:{label}")
                return None
        except (OSError, RuntimeError, ValueError):
            gaps.append(f"bad_path:{label}")
            return None
        return _load_json_file(path, label, gaps)
    return value


def _matrix_gaps(registration: Any) -> list[str]:
    raw_cases = registration.get("cases") if isinstance(registration, Mapping) else registration
    if not isinstance(raw_cases, (tuple, list)):
        return ["missing_frozen_registration"]
    actual = set()
    for case in raw_cases:
        if _registration_case(case) is not None:
            actual.add((case["harness"], case["task_class"], case["behavior"], case["variant"]))
    required = {
        (harness, task, row, variant)
        for harness in HARNESSES
        for task in ("T1", "T2")
        for row in REQUIRED_BEHAVIORS
        for variant in VARIANTS.get(row, ("default",))
    }
    return [f"missing_matrix_case:{'/'.join(key)}" for key in sorted(required - actual)]


def verify_formal_bundle(
    evidence_dir: Path | str,
    anchors: Any = None,
    *,
    registration: Any = None,
) -> dict[str, Any]:
    root = Path(evidence_dir)
    gaps: list[str] = []
    failures: list[str] = []
    manifest_raw = _read_bytes(root / "manifest.json")
    if manifest_raw is None:
        gaps.append("missing:manifest")
        return _bundle_report(1, gaps, failures, {})
    try:
        manifest = json.loads(
            manifest_raw.decode("utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError):
        gaps.append("parse:manifest")
        return _bundle_report(1, gaps, failures, {})
    if not isinstance(manifest, Mapping):
        gaps.append("schema:manifest")
        return _bundle_report(1, gaps, failures, {})
    if manifest.get("schema") != SCHEMA_ID:
        gaps.append("unsupported_schema")
        return _bundle_report(1, gaps, failures, {})
    version = manifest.get("schema_version")
    if version == 1:
        expected_manifest = None
        if isinstance(anchors, Mapping) and anchors.get("manifest_sha256") is not None:
            expected_manifest = anchors.get("manifest_sha256")
        report = verify_v1.verify(root, expected_manifest)
        report = dict(report)
        report["schema_version"] = 1
        return report
    if version != SCHEMA_VERSION:
        gaps.append("unsupported_schema_version")
        return _bundle_report(1, gaps, failures, {})

    # Strict version dispatch: reject downgrade or mix anywhere in package.
    if set(manifest) != MANIFEST_V2_KEYS:
        gaps.append("schema:manifest:fields")
    if manifest.get("profile") not in ("formal", "synthetic"):
        gaps.append("schema:manifest:profile")
    if manifest.get("profile") == "formal" and manifest.get("synthetic") is not False:
        failures.append("synthetic_as_formal")
    if manifest.get("workspace_provenance") not in ("real", "synthetic"):
        gaps.append("schema:manifest:workspace_provenance")
    if manifest.get("dirty") is not False:
        gaps.append("candidate_dirty")
    if (
        not isinstance(manifest.get("candidate_commit"), str)
        or _HEX40.fullmatch(str(manifest.get("candidate_commit"))) is None
    ):
        gaps.append("schema:manifest:candidate_commit")
    for key in ("policy_sha256", "challenge_commitment"):
        if not _hex(manifest.get(key)):
            gaps.append(f"schema:manifest:{key}")
    if not isinstance(manifest.get("package_id"), str) or not manifest.get("package_id"):
        gaps.append("schema:manifest:package_id")
    if not isinstance(manifest.get("candidate_id"), str) or not manifest.get("candidate_id"):
        gaps.append("schema:manifest:candidate_id")
    budget = manifest.get("budget")
    if not isinstance(budget, Mapping) or set(budget) != {"limit_seconds", "used_seconds"}:
        gaps.append("schema:manifest:budget")
    else:
        limit = budget.get("limit_seconds")
        used = budget.get("used_seconds")
        if type(limit) is not int or type(used) is not int or limit < 0 or used < 0:
            gaps.append("schema:manifest:budget")
        elif used > limit:
            gaps.append("budget_exceeded")
    cleanup = manifest.get("cleanup")
    if not isinstance(cleanup, Mapping) or set(cleanup) != {"complete", "residuals"}:
        gaps.append("schema:manifest:cleanup")
    elif cleanup.get("complete") is not True or cleanup.get("residuals") != []:
        gaps.append("cleanup_unknown")
    limits = manifest.get("limits")
    manifest_cases: list[Mapping[str, Any]] = []
    if not isinstance(limits, Mapping) or not {"max_events", "max_cases", "max_raw_bytes"} <= set(
        limits
    ):
        gaps.append("schema:manifest:limits")
    raw_cases = manifest.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        gaps.append("schema:manifest:cases")
    else:
        seen_case: set[str] = set()
        for case in raw_cases:
            if not isinstance(case, Mapping):
                gaps.append("schema:manifest:case")
                continue
            if _registration_case(case) is None:
                gaps.append("schema:manifest:case_fields")
                continue
            cid = case.get("case_id")
            if not isinstance(cid, str) or CASE_ID.fullmatch(cid) is None:
                gaps.append("schema:manifest:case_id")
                continue
            if cid in seen_case:
                gaps.append(f"duplicate_case:{cid}")
                continue
            seen_case.add(cid)
            if case.get("harness") not in HARNESSES:
                gaps.append(f"case_harness:{cid}")
            if case.get("behavior") not in REQUIRED_BEHAVIORS:
                gaps.append(f"case_behavior:{cid}")
            if case.get("candidate_id") != manifest.get("candidate_id"):
                gaps.append(f"candidate_mismatch:case:{cid}")
            if not _hex(case.get("binary_sha256")) or not _hex(case.get("input_sha256")):
                gaps.append(f"schema:case:digest:{cid}")
            if (
                not isinstance(case.get("variant"), str)
                or VARIANT_RE.fullmatch(str(case.get("variant"))) is None
            ):
                gaps.append(f"schema:case:variant:{cid}")
            manifest_cases.append(case)
        if (
            isinstance(limits, Mapping)
            and type(limits.get("max_cases")) is int
            and len(raw_cases) > limits.get("max_cases")
        ):
            gaps.append("limit_cases_exceeded")

    results = _load_json_file(root / "results.json", "results", gaps)
    if isinstance(results, Mapping):
        if results.get("schema") != SCHEMA_ID:
            gaps.append("unsupported_schema")
        if results.get("schema_version") == 1:
            gaps.append("version_downgrade")
        elif results.get("schema_version") != SCHEMA_VERSION:
            gaps.append("version_mix")
        if results.get("package_id") != manifest.get("package_id"):
            gaps.append("package_id_mismatch")
        if results.get("candidate_id") != manifest.get("candidate_id"):
            gaps.append("candidate_mismatch:results")
        if results.get("formal") is not (manifest.get("profile") == "formal"):
            gaps.append("formal_flag_mismatch")
        if not isinstance(results.get("rows"), list):
            gaps.append("schema:results:rows")
            results = None
    elif results is not None:
        gaps.append("schema:results")
        results = None

    # Package hashes and pre-run registration come from two external inputs.
    seal_verdict: dict[str, Any] | None = None
    anchor_obj = _external_argument(anchors, root, "anchor_file", gaps)
    if anchors is None:
        gaps.append("missing_external_anchor")
    elif isinstance(anchor_obj, (Seal, Mapping)):
        receipt = verify_seal(anchor_obj, root)
        if isinstance(receipt, dict):
            seal_verdict = receipt
            gaps.extend(receipt.get("gaps", ()))
    else:
        gaps.append("bad_anchors")
    if (
        seal_verdict is None
        or seal_verdict.get("ok") is not True
        or seal_verdict.get("verdict") != "PASS"
        or type(seal_verdict.get("exit_code")) is not int
        or seal_verdict.get("exit_code") != 0
        or not isinstance(seal_verdict.get("digests"), dict)
        or seal_verdict.get("gaps") != []
    ):
        gaps.append("external_seal_unverified")
    frozen = _external_argument(registration, root, "registration", gaps)
    gaps.extend(_matrix_gaps(frozen))
    if isinstance(frozen, Mapping):
        for key in ("package_id", "challenge_commitment"):
            if frozen.get(key) != manifest.get(key):
                gaps.append(f"registration_mismatch:{key}")

    # Parse raw events and evaluate each case.
    case_verdicts: list[CaseVerdict] = []
    rows_by_case: dict[str, list[Mapping[str, Any]]] = {}
    if isinstance(results, Mapping):
        for row in results.get("rows", []):
            if not isinstance(row, Mapping):
                gaps.append("schema:row")
                continue
            if set(row) != RESULT_ROW_REQUIRED:
                gaps.append("schema:row:fields")
            cid = row.get("case_id")
            if not _case_id_ok(cid):
                gaps.append("schema:row:case_id")
            if row.get("violations") is not None:
                top_failures: list[str] = []
                _violations(row["violations"], "result", gaps, top_failures)
                failures.extend(f"case:{cid}:{item}" for item in top_failures)
            obs = row.get("observed")
            if isinstance(obs, Mapping) and "violations" in obs:
                inner_failures: list[str] = []
                _violations(obs["violations"], "observed", gaps, inner_failures)
                failures.extend(f"case:{cid}:{item}" for item in inner_failures)
            if _case_id_ok(cid):
                rows_by_case.setdefault(cid, []).append(row)
        for cid, rows in rows_by_case.items():
            if len(rows) > 1:
                gaps.append(f"duplicate_result_case:{cid}")

    manifest_case_ids = [str(c["case_id"]) for c in manifest_cases]
    for cid in sorted(set(rows_by_case) - set(manifest_case_ids)):
        gaps.append(f"extra_result_case:{cid}")
    for cid in manifest_case_ids:
        rows = rows_by_case.get(cid, [])
        if not rows:
            gaps.append(f"missing_result:{cid}")
            continue
        row = rows[0]
        case = next(c for c in manifest_cases if c["case_id"] == cid)
        for field_name in (
            "harness",
            "task_class",
            "behavior",
            "candidate_id",
            "binary_sha256",
            "variant",
        ):
            if row.get(field_name) != case.get(field_name):
                gaps.append(f"result_manifest_mismatch:{field_name}:{cid}")
        if row.get("verdict") not in ROW_VERDICTS:
            gaps.append(f"schema:row:verdict:{cid}")
        rows = rows_by_case.get(cid, [])
        events = _parse_events_file(root / "cases" / cid / "events.jsonl", cid, gaps)
        spec = CaseSpec(
            case_id=cid,
            harness=str(case.get("harness")),
            row=str(case.get("behavior")),
            candidate_id=str(case.get("candidate_id")),
            binary_sha256=str(case.get("binary_sha256")),
            variant=str(case.get("variant")),
            task_class=case.get("task_class"),
            input_sha256=case.get("input_sha256"),
            profile=str(manifest.get("profile")),
            synthetic=bool(manifest.get("synthetic")),
            workspace_provenance=str(manifest.get("workspace_provenance")),
            challenge_commitment=str(manifest.get("challenge_commitment")),
            observed=row.get("observed") if isinstance(row.get("observed"), Mapping) else None,
            operation_status=str(row.get("operation_status")),
            unknown_stage=row.get("unknown_stage"),
            evidence_refs=row.get("evidence_refs") or (),
            behavior_verdict=row.get("behavior_verdict"),
            untested=row.get("untested") or (),
            limitations=row.get("limitations") or (),
            violations=row.get("violations"),
        )
        cv = evaluate_case(
            spec,
            events,
            root / "raw",
            anchors={
                "case_id": cid,
                "challenge_commitment": manifest.get("challenge_commitment"),
                "schema_version": SCHEMA_VERSION,
            },
        )
        if not _same(row.get("expected"), cv.expected):
            cv.gaps.append("reported_expected_mismatch")
        if row.get("verdict") != cv.verdict:
            cv.gaps.append("reported_verdict_mismatch")
        if row.get("behavior_verdict") != cv.behavior_verdict:
            cv.gaps.append("reported_behavior_verdict_mismatch")
        if cv.gaps and cv.verdict == "PASS":
            cv.verdict = cv.behavior_verdict = "BLOCKED"
        case_verdicts.append(cv)

    batch = evaluate_batch(frozen, case_verdicts)
    gaps.extend(batch.gaps)
    failures.extend(batch.failures)
    # Validate every referenced raw before judging; evaluator already checks
    # case refs, and seal verification checks all package refs.
    failures = list(dict.fromkeys(failures))
    gaps = list(dict.fromkeys(gaps))
    if failures:
        verdict = "FAIL"
    elif gaps or batch.verdict != "PASS":
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    report = _bundle_report(
        SCHEMA_VERSION,
        gaps,
        failures,
        {
            cid: cv.to_dict()
            for cid, cv in sorted(
                ((cv.case_id, cv) for cv in case_verdicts), key=lambda item: item[0]
            )
        },
    )
    report.update(
        {
            "verdict": verdict,
            "exit_code": EXIT[verdict],
            "batch": batch.to_dict(),
            "seal": seal_verdict,
            "package_id": manifest.get("package_id"),
            "profile": manifest.get("profile"),
        }
    )
    return report


def _bundle_report(
    schema_version: int,
    gaps: list[str],
    failures: list[str],
    cases: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    failures = list(dict.fromkeys(failures))
    gaps = list(dict.fromkeys(gaps))
    if failures:
        verdict = "FAIL"
    elif gaps:
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    return {
        "schema": SCHEMA_ID,
        "schema_version": schema_version,
        "verdict": verdict,
        "failures": failures,
        "gaps": gaps,
        "cases": cases,
        "exit_code": EXIT[verdict],
    }
