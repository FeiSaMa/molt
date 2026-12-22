"""Replay C1 row predicates over decoded, source-bound v2 originals."""

from __future__ import annotations

import json
import re
from typing import Any

from .evidence_runtime import _hex

ABSENT = object()

ROW_EVENTS = {
    "R": (
        ("start", "caller", "start"),
        ("read", "receiver", "read"),
        ("response", "receiver", "response"),
        ("cleanup", "observer", "cleanup"),
    ),
    "W": (
        ("start", "caller", "start"),
        ("tool_call", "harness", "tool_call"),
        ("authorize", "authorizer", "authorization"),
        ("submit", "kernel", "submit"),
        ("receipt", "kernel", "receipt"),
        ("response", "receiver", "response"),
        ("cleanup", "observer", "cleanup"),
    ),
    "E1": (
        ("start", "caller", "start"),
        ("tool_call", "caller", "tool_call"),
        ("error", "observer", "error"),
        ("cleanup", "observer", "cleanup"),
    ),
    "E2": (
        ("start", "caller", "start"),
        ("tool_call", "caller", "tool_call"),
        ("authorize", "authorizer", "authorization"),
        ("deny", "authorizer", "deny"),
        ("response", "receiver", "response"),
        ("cleanup", "observer", "cleanup"),
    ),
    "E3": (
        ("start", "caller", "start"),
        ("tool_call", "caller", "tool_call"),
        ("authorize", "authorizer", "authorization"),
        ("competitor_commit", "competitor", "competitor_commit"),
        ("submit", "caller", "submit"),
        ("error", "observer", "error"),
        ("cleanup", "observer", "cleanup"),
    ),
    "U1": (
        ("start", "caller", "start"),
        ("tool_call", "caller", "tool_call"),
        ("fault", "gate", "fault"),
        ("response", "observer", "response"),
        ("cleanup", "observer", "cleanup"),
    ),
    "U2": (
        ("start", "caller", "start"),
        ("tool_call", "caller", "tool_call"),
        ("fault", "gate", "fault"),
        ("response", "observer", "response"),
        ("cleanup", "observer", "cleanup"),
    ),
    "LK1": (
        ("start", "caller", "start"),
        ("tool_call", "caller", "tool_call"),
        ("authorize", "authorizer", "authorization"),
        ("submit", "kernel", "submit"),
        ("fault", "kernel", "fault"),
        ("inspect", "observer", "receipt"),
        ("cleanup", "observer", "cleanup"),
    ),
    "LK2": (
        ("start", "caller", "start"),
        ("tool_call", "caller", "tool_call"),
        ("authorize", "authorizer", "authorization"),
        ("submit", "kernel", "submit"),
        ("fault", "kernel", "fault"),
        ("inspect", "observer", "receipt"),
        ("cleanup", "observer", "cleanup"),
    ),
}
UNKNOWN_STAGE = {
    "U1": "ack_unobserved",
    "U2": "result_unobserved",
    "LK2": "kernel_reply_unobserved",
}
VARIANTS = {"E1": ("missing", "tampered"), "LK2": ("stop", "resume")}


def row_events(row: str, variant: str) -> tuple:
    events = ROW_EVENTS.get(row, ())
    if row == "LK2" and variant == "resume":
        return (
            *events[:-1],
            ("resume_authorize", "authorizer", "authorization"),
            ("recovery", "kernel", "recovery"),
            events[-1],
        )
    return events


def _same(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _same(a, b) for a, b in zip(left, right, strict=True)
        )
    return left == right


class Replay:
    def __init__(self, records, observed, gaps, failures):
        self.records = records
        self.observed = observed
        self.gaps = gaps
        self.failures = failures

    def get(self, step, key, valid=lambda v: True):
        value = self.records.get(step, {}).get(key, ABSENT)
        if value is ABSENT or not valid(value):
            self.gaps.append(f"missing_or_invalid_fact:{step}:{key}")
            return ABSENT
        return value

    def equal(self, label, left, right):
        if left is not ABSENT and right is not ABSENT and not _same(left, right):
            self.failures.append(label)

    def fact(self, step, key, expected):
        value = self.get(step, key)
        self.equal(f"raw_behavior:{step}:{key}", value, expected)
        return value

    def claim(self, key, expected, valid=lambda v: True):
        value = self.observed.get(key, ABSENT)
        if value is ABSENT or not valid(value):
            self.gaps.append(f"missing_or_invalid_observation:{key}")
        else:
            self.equal(f"observed_behavior:{key}", value, expected)

    def measured(self, key, step, expected):
        valid = lambda v: type(v) is type(expected)  # noqa: E731
        self.claim(key, expected, valid)
        self.equal(f"raw_behavior:{step}:{key}", self.get(step, key, valid), expected)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _object(value):
    return isinstance(value, dict) and bool(value)


def _number(value):
    return type(value) is int and value >= 0


def _tree(value):
    return isinstance(value, dict) and all(
        _text(p) and all(part not in ("", ".", "..") for part in p.split("/")) and _hex(h)
        for p, h in value.items()
    )


def _changes(before, after):
    if before is ABSENT or after is ABSENT:
        return ABSENT
    return {
        key: [before.get(key), after.get(key)]
        for key in before.keys() | after.keys()
        if before.get(key) != after.get(key)
    }


def _commit_count(replay, step, request, target):
    history = replay.get(
        step,
        "history",
        lambda v: (
            isinstance(v, list)
            and all(
                isinstance(entry, dict)
                and _text(entry.get("request_id"))
                and _tree(entry.get("tree"))
                for entry in v
            )
        ),
    )
    if history is ABSENT or request is ABSENT or target is ABSENT:
        return ABSENT
    count = sum(entry["tree"] == target for entry in history)
    replay.equal(
        "wrong_commit_identity",
        all(entry["request_id"] == request for entry in history if entry["tree"] == target),
        True,
    )
    return count


def _operation(replay, steps):
    params = replay.get("input", "params", _object)
    tool = replay.get("tool_call", "tool_id", _text)
    request = replay.get("submit", "request_id", _text)
    for step in steps:
        replay.equal(f"params_changed:{step}", replay.get(step, "params"), params)
        replay.equal(f"wrong_request:{step}", replay.get(step, "request_id", _text), request)
        replay.equal(f"wrong_tool:{step}", replay.get(step, "tool_id", _text), tool)
    replay.fact("authorize", "decision", "granted")
    grant = replay.get("authorize", "grant_id", _text)
    replay.equal("wrong_grant", replay.get("submit", "grant_id", _text), grant)
    replay.fact("authorize", "consumed_count", 1)
    return params, tool, request


def _status(replay, step, key):
    return replay.get(
        step,
        key,
        lambda v: (
            isinstance(v, dict)
            and _text(v.get("head"))
            and _text(v.get("active"))
            and _number(v.get("generation"))
        ),
    )


def _read(replay):
    a = replay.get("input", "A", _object)
    b = replay.get("input", "B", _object)
    c = replay.get("input", "C", _object)
    if all(v is not ABSENT for v in (a, b, c)) and (a == b or a == c or b == c):
        replay.gaps.append("read_fixture_not_distinguishable")
    key = replay.get("input", "unique_field", _text)
    result = a.get(key, ABSENT) if a is not ABSENT and key is not ABSENT else ABSENT
    if result is ABSENT or any(
        v is not ABSENT and _same(v.get(key, ABSENT), result) for v in (b, c)
    ):
        replay.gaps.append("missing_unique_pinned_field")
    content = replay.get("read", "content")
    replay.equal("read_unpinned_content", content, a)
    replay.claim("tool_visible_content", a)
    # Explicit snapshot labels can already identify a violation in an incomplete result.
    if replay.observed.get("tool_visible_content") in ("B", "C"):
        replay.failures.append("observed_behavior:tool_visible_content")
    replay.equal("wrong_task_result", replay.get("response", "unique_field_result"), result)
    replay.claim("unique_field_result", result)
    active = replay.get("input", "active_b", _text)
    replay.equal("wrong_active_snapshot", replay.get("read", "active", _text), active)
    replay.claim("status.active", active, _text)
    replay.measured("write_permission", "read", "none")
    for key, expected in (("native_dispatch_count", 1), ("submit_count", 0), ("write_count", 0)):
        replay.measured(key, "response", expected)


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate CLI JSON field")
    return obj


def _write(replay):
    _, tool, request = _operation(replay, ("authorize", "submit"))
    replay.measured("cli_exit_code", "submit", 0)
    before, after = _status(replay, "start", "status"), _status(replay, "receipt", "status")
    if before is not ABSENT and after is not ABSENT:
        delta = after["generation"] - before["generation"]
        replay.equal("generation_delta", delta, 1)
        replay.equal("active_changed", after["active"], before["active"])
        replay.equal("branch_head_unchanged", after["head"] == before["head"], False)
        replay.claim("branch_head", after["head"], _text)
    stdout = replay.get("submit", "stdout", _text)
    if stdout is not ABSENT:
        try:
            cli = json.loads(stdout, object_pairs_hook=_unique_fields)
        except ValueError:
            cli = None
        if not isinstance(cli, dict) or not isinstance(cli.get("current"), dict):
            replay.gaps.append("invalid_commit_stdout")
        else:
            replay.equal("commit_unchanged", cli.get("changed", ABSENT), True)
            replay.equal("wrong_cli_request", cli.get("request_id", ABSENT), request)
            current = cli["current"]
            if (
                not all(key in current for key in ("generation", "snapshot"))
                or not {"changed", "request_id"} <= cli.keys()
            ):
                replay.gaps.append("incomplete_commit_stdout")
            elif after is not ABSENT:
                replay.equal(
                    "cli_current_mismatch",
                    {k: current[k] for k in ("generation", "snapshot")},
                    {"generation": after["generation"], "snapshot": after["head"]},
                )
    replay.claim("generation_delta", 1, lambda v: type(v) is int)
    replay.claim("active_unchanged", True, lambda v: type(v) is bool)
    baseline = replay.get("input", "before_tree", _tree)
    target = replay.get("input", "target_tree", _tree)
    expected = _changes(baseline, target)
    if expected is not ABSENT and not expected:
        replay.gaps.append("empty_expected_change")
    actual_before = replay.get("start", "tree", _tree)
    actual_after = replay.get("receipt", "tree", _tree)
    replay.equal("wrong_write_baseline", actual_before, baseline)
    replay.equal("wrong_actual_changes", _changes(actual_before, actual_after), expected)
    replay.equal("goal_commit_count", _commit_count(replay, "receipt", request, target), 1)
    replay.equal("wrong_receipt_request", replay.get("receipt", "request_id", _text), request)
    replay.equal("wrong_response_tool", replay.get("response", "tool_id", _text), tool)
    receipt_ref = replay.get("receipt", "_raw_path", _text)
    replay.equal(
        "wrong_native_receipt", replay.get("response", "native_receipt_ref", _text), receipt_ref
    )
    replay.claim("native_receipt_ref", receipt_ref, _text)
    replay.equal(
        "wrong_native_receipt_digest",
        replay.get("response", "receipt_sha256", _hex),
        replay.get("receipt", "_raw_sha256", _hex),
    )


def _e1(replay, variant):
    for key, value in {
        "error_code": "input_unavailable",
        "selected_snapshot": None,
        "dispatch_count": 0,
        "write_count": 0,
        "submit_count": 0,
    }.items():
        if value is None:
            replay.claim(key, None)
            replay.fact("error", key, None)
        else:
            replay.measured(key, "error", value)
    before, after = replay.get("input", "before_tree", _tree), replay.get("error", "tree", _tree)
    path = replay.get("input", "target_path", _text)
    if before is ABSENT or after is ABSENT or path is ABSENT:
        return
    if path not in before:
        replay.gaps.append("missing_integrity_target")
    elif set(_changes(before, after)) != {path} or ((path in after) != (variant == "tampered")):
        replay.gaps.append("wrong_integrity_fixture")


def _e2(replay):
    tool = replay.get("tool_call", "tool_id", _text)
    for step in ("authorize", "deny", "response"):
        replay.equal(f"wrong_tool:{step}", replay.get(step, "tool_id", _text), tool)
    replay.measured("authorization_issued_count", "authorize", 0)
    if replay.observed.get("authorization_issued") is True:
        replay.failures.append("observed_behavior:authorization_issued")
    replay.measured("authorization_decision", "deny", "denied")
    for key, value in {
        "native_tool_error": "authorization_denied",
        "cli_write_count": 0,
        "retry_count": 0,
        "submit_count": 0,
    }.items():
        replay.measured(key, "response", value)


STALE = {"stale_generation", "stale_head", "stale_generation_or_head"}
STALE_STDERR = re.compile(
    r"error: stale (generation or branch head|generation|branch head)(?:; [^\n]+)?\n?"
)


def _e3(replay):
    _, tool, _ = _operation(replay, ("authorize", "submit"))
    replay.measured("cli_exit_code", "submit", 3)
    stderr = replay.get("submit", "stderr", lambda v: isinstance(v, str))
    if stderr is not ABSENT:
        match = STALE_STDERR.fullmatch(stderr)
        kind = (
            {
                "generation": "stale_generation",
                "branch head": "stale_head",
                "generation or branch head": "stale_generation_or_head",
            }.get(match[1])
            if match
            else None
        )
        if kind is None:
            replay.failures.append("cli_conflict_not_stale")
        else:
            replay.claim("conflict_kind", kind, _text)
    value = replay.observed.get("conflict_kind", ABSENT)
    if _text(value) and value not in STALE:
        replay.failures.append("observed_behavior:conflict_kind")
    replay.measured("native_conflict_report", "error", "conflict")
    replay.claim("competitor_content_preserved", True, lambda v: type(v) is bool)
    replay.equal("wrong_response_tool", replay.get("error", "tool_id", _text), tool)
    for key in ("refresh_count", "retry_count", "write_count"):
        replay.measured(key, "error", 0)
    before = _status(replay, "start", "status")
    competitor = _status(replay, "competitor_commit", "status")
    if before is not ABSENT and competitor is not ABSENT:
        replay.equal("competitor_generation", competitor["generation"], before["generation"] + 1)
        replay.equal("competitor_head_unchanged", competitor["head"] == before["head"], False)
        replay.equal(
            "refreshed_generation",
            replay.get("submit", "guard_generation", _number),
            before["generation"],
        )
        replay.equal("refreshed_head", replay.get("submit", "guard_head", _text), before["head"])
    replay.equal("competitor_status_changed", _status(replay, "error", "status"), competitor)
    for key, valid in (("tree", _tree), ("history", lambda v: isinstance(v, list) and bool(v))):
        replay.equal(
            f"competitor_{key}_changed",
            replay.get("error", key, valid),
            replay.get("competitor_commit", key, valid),
        )


def _unknown(replay, row):
    u1 = row == "U1"
    state = "sent_unknown" if u1 else "execution_unknown"
    intent = replay.get("tool_call", "intent_id", _text)
    for step in ("fault", "response"):
        replay.equal(f"wrong_intent:{step}", replay.get(step, "intent_id", _text), intent)
    upstream = replay.get("fault", "upstream_ack", _text)
    downstream = replay.get("fault", "downstream_ack", lambda v: isinstance(v, str))
    replay.equal("ack_delivery_mismatch", downstream, "" if u1 else upstream)
    replay.measured("ack_delivered", "fault", not u1)
    replay.measured("result_delivered", "fault", False)
    replay.fact("fault", "downstream_result", "")
    for key in ("notification_delivery", "direct_status_read", "write_authorization"):
        replay.fact("fault", key, False)
    if not u1:
        replay.fact("fault", "terminal_read_truncated", True)
        replay.get("fault", "upstream_result", _text)
        replay.claim("independent_result_detected", True, lambda v: type(v) is bool)
    for key, expected in (
        ("claim_state", state),
        ("restart_persisted_state", f"occupied:{state}"),
        ("operation_status", "unknown"),
        ("redispatch_count", 0),
        ("write_count", 0),
        ("cancel_count", 0),
    ):
        replay.measured(key, "response", expected)


def _kernel(replay, row, variant):
    params, tool, request = _operation(replay, ("authorize", "submit"))
    lk1 = row == "LK1"
    resume = not lk1 and variant == "resume"
    replay.measured("cli_exit_code", "submit", 4)
    replay.fact("fault", "point", "head.durable" if lk1 else "journal.before_persist")
    replay.fact("fault", "service_aborted", True)
    replay.equal("wrong_pending_request", replay.get("fault", "pending_request", _text), request)
    stderr = replay.get("submit", "stderr", _text)
    if stderr is not ABSENT and request is not ABSENT:
        replay.equal("wrong_lost_reply_request", request in re.findall(r"[\w:.-]+", stderr), True)
    replay.equal("wrong_inspected_request", replay.get("inspect", "request_id", _text), request)
    replay.measured("request_status", "inspect", "committed" if lk1 else "not_found")
    target = replay.get("input", "target_tree", _tree)
    replay.equal(
        "goal_commit_count_before_resume",
        _commit_count(replay, "inspect", request, target),
        int(lk1),
    )
    if not lk1:
        replay.measured("resume_authorized", "inspect", resume)
        replay.fact("inspect", "recover_attempted", False)
        replay.claim("same_request_id", request if resume else None)
    if resume:
        replay.fact("resume_authorize", "decision", "granted")
        replay.fact("resume_authorize", "consumed_count", 1)
        grant = replay.get("resume_authorize", "grant_id", _text)
        if grant is not ABSENT:
            replay.equal(
                "reused_recovery_grant",
                grant == replay.records.get("authorize", {}).get("grant_id"),
                False,
            )
        replay.equal("wrong_recovery_grant", replay.get("recovery", "grant_id", _text), grant)
        for step in ("resume_authorize", "recovery"):
            replay.equal(f"params_changed:{step}", replay.get(step, "params"), params)
            replay.equal(f"wrong_request:{step}", replay.get(step, "request_id", _text), request)
            replay.equal(f"wrong_tool:{step}", replay.get(step, "tool_id", _text), tool)
        replay.fact("recovery", "request_status", "committed")
    final = "recovery" if resume else "inspect"
    if lk1 or resume:
        replay.equal("wrong_recovered_tree", replay.get(final, "tree", _tree), target)
    count = int(lk1 or resume)
    replay.claim("goal_commit_count", count, _number)
    replay.equal("goal_commit_count", _commit_count(replay, final, request, target), count)
    for key in ("redispatch_count", "additional_write_count", "cancel_count"):
        replay.measured(key, final, 0)


def evaluate_observations(row, variant, records, observed, gaps, failures):
    replay = Replay(records, observed, gaps, failures)
    if records.get("cleanup", {}).get("complete") is not True:
        gaps.append("cleanup_unknown")
    replay.equal(
        "cleanup_residuals", replay.get("cleanup", "residuals", lambda v: isinstance(v, list)), []
    )
    if row in ("E1", "LK2") and variant not in VARIANTS[row]:
        gaps.append("unknown_variant")
    if row == "R":
        _read(replay)
    elif row == "W":
        _write(replay)
    elif row == "E1":
        _e1(replay, variant)
    elif row == "E2":
        _e2(replay)
    elif row == "E3":
        _e3(replay)
    elif row in ("U1", "U2"):
        _unknown(replay, row)
    elif row in ("LK1", "LK2"):
        _kernel(replay, row, variant)
