from __future__ import annotations

import ast
import copy
import fcntl
import json
import os
import re
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from molt import permissions
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.permissions import (
    APPROVAL_FORMAT,
    APPROVAL_FORMAT_V1,
    APPROVAL_FORMAT_V2,
    APPROVALS_NAME,
    DEFAULT_TTL_SECONDS,
    STATE_NAME,
    ApprovalStore,
    PermissionBusy,
    PermissionConflict,
    PermissionCorrupt,
    PermissionExpired,
    PermissionInvalid,
    PermissionLimit,
    PermissionNotFound,
    PermissionPolicyMismatch,
    compute_execution_object_digest,
    evaluate,
    normalize_resource,
    policy_digest,
)

# P-06 (shell/exec parsing), P-08 (net deny) and P-09 (bwrap sandbox
# availability) are not applicable to this fs-only slice: only fs.read and
# fs.write with workspace:<rel> resources are implemented.  P-01..P-05, P-07,
# P-10, P-11 and P-12 are mapped onto fs semantics below.

APR = "apr-11111111-1111-4111-8111-111111111111"
APR2 = "apr-22222222-2222-4222-8222-222222222222"
APR3 = "apr-33333333-3333-4333-8333-333333333333"
SUBJECT = "agent-1"
SESSION = "sess-1"
DIGEST = "sha256:" + "ab" * 32
DIGEST2 = "sha256:" + "cd" * 32
EXECUTION_OBJECT = "sha256:" + "ef" * 32
EXECUTION_OBJECT2 = "sha256:" + "12" * 32
T0 = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)


def _rule(
    rule_id,
    *,
    action="fs.read",
    resource="workspace:a.txt",
    effect="allow",
    scope="global",
    order=1,
):
    return {
        "id": rule_id,
        "action": action,
        "resource": resource,
        "effect": effect,
        "scope": scope,
        "order": order,
    }


def _request(*resources, **overrides):
    body = {
        "subject_id": SUBJECT,
        "session_id": SESSION,
        "action": "fs.read",
        "resources": list(resources) if resources else ["workspace:a.txt"],
        "run_ref": None,
    }
    body.update(overrides)
    return body


def _store(workspace):
    return ApprovalStore(workspace)


_UNSET = object()


def _evaluation(
    *,
    action="fs.read",
    resources=("workspace:a.txt",),
    digest=DIGEST,
    decision="ask",
):
    return {
        "action": action,
        "decision": decision,
        "reason": "rule_ask",
        "resources": [
            {
                "resource": resource,
                "decision": decision,
                "reason": "rule_ask",
                "matched_rule_id": None,
                "matched_scope": None,
                "matched_order": None,
            }
            for resource in resources
        ],
        "policy_digest": digest,
        "execution_authorized": False,
        "dispatch_authorized": False,
        "execution_proof": False,
    }


def _request_kwargs(**overrides):
    body = {
        "subject_id": SUBJECT,
        "session_id": SESSION,
        "action": "fs.read",
        "resources": ["workspace:a.txt"],
        "policy_digest": DIGEST,
        "execution_object_digest": EXECUTION_OBJECT,
        "run_ref": None,
        "ttl_seconds": 60,
        "now": T0,
    }
    custom_evaluation = overrides.pop("evaluation", _UNSET)
    body.update(overrides)
    if custom_evaluation is not _UNSET:
        body["evaluation"] = custom_evaluation
    else:
        resources = body["resources"]
        if not isinstance(resources, (list, tuple)):
            resources = []
        action = body["action"]
        if not isinstance(action, str):
            action = "fs.read"
        body["evaluation"] = _evaluation(
            action=action,
            resources=resources,
            digest=body["policy_digest"],
        )
    return body


def _make_sidecar(workspace, raw):
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    sidecar.chmod(0o700)
    path = sidecar / APPROVALS_NAME
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


def _encode_records(records):
    previous = None
    lines = []
    for index, record in enumerate(records, 1):
        value = copy.deepcopy(record)
        value["seq"] = index
        value["prev"] = previous
        line = canonical_json_bytes(value) + b"\n"
        lines.append(line)
        previous = sha256_bytes(line)
    return b"".join(lines)


def _pair_records(base_workspace):
    store = _store(base_workspace)
    store.request(APR, **_request_kwargs())
    store.decide(
        APR,
        approver_id="human-reviewer",
        decision="approve",
        policy_digest=DIGEST,
        now=T0 + timedelta(seconds=10),
    )
    raw = store.approvals_path.read_bytes()
    return [json.loads(line) for line in raw.split(b"\n")[:-1]]


def test_evaluate_deny_first_default_deny_and_matrix_mapping():
    # P-01 (ADR-0040 change): empty rules / no match default to deny, not ask.
    empty = evaluate(_request("workspace:a.txt"), [])
    assert empty["decision"] == "deny"
    assert empty["reason"] == "default_deny"
    assert empty["resources"] == [{
        "resource": "workspace:a.txt",
        "decision": "deny",
        "reason": "default_deny",
        "matched_rule_id": None,
        "matched_scope": None,
        "matched_order": None,
    }]
    assert set(empty) == {
        "action", "decision", "reason", "resources", "policy_digest",
        "execution_authorized", "dispatch_authorized", "execution_proof",
    }
    assert empty["action"] == "fs.read"
    assert empty["execution_authorized"] is False
    assert empty["dispatch_authorized"] is False
    assert empty["execution_proof"] is False

    # P-02: allow rule allows, but never marks execution authorization.
    allow_rules = [_rule("allow-a", resource="workspace:a.txt", order=5)]
    allowed = evaluate(_request("workspace:a.txt"), allow_rules)
    assert allowed["decision"] == "allow"
    assert allowed["reason"] == "rule_allow"
    assert allowed["resources"][0]["matched_rule_id"] == "allow-a"
    assert allowed["resources"][0]["matched_scope"] == "global"
    assert allowed["resources"][0]["matched_order"] == 5
    assert allowed["execution_authorized"] is False
    assert allowed["dispatch_authorized"] is False
    assert allowed["execution_proof"] is False

    # P-03: allow all + explicit deny .env -> deny, even with lower order.
    rules = [
        _rule("allow-src", resource="workspace:src/*", effect="allow", order=50),
        _rule("deny-env", resource="workspace:src/.env", effect="deny", order=1),
    ]
    denied = evaluate(_request("workspace:src/.env"), rules)
    assert denied["decision"] == "deny"
    assert denied["reason"] == "explicit_deny"
    assert denied["resources"][0]["matched_rule_id"] == "deny-env"
    other = evaluate(_request("workspace:src/main.py"), rules)
    assert other["decision"] == "allow"

    # P-04: saved "always" (session allow) cannot override an explicit deny.
    rules = [
        _rule("saved-always", resource="workspace:.env", effect="allow",
              scope="session", order=100),
        _rule("global-deny", resource="workspace:.env", effect="deny",
              scope="global", order=1),
    ]
    assert evaluate(_request("workspace:.env"), rules)["decision"] == "deny"

    # P-05: ask all + allow one path -> that path is allowed, others ask.
    rules = [
        _rule("ask-all", resource="workspace:*", effect="ask", order=1),
        _rule("allow-git-status", resource="workspace:git/status.txt",
              effect="allow", order=2),
    ]
    assert evaluate(
        _request("workspace:git/status.txt"), rules,
    )["decision"] == "allow"
    ask = evaluate(_request("workspace:other.txt"), rules)
    assert ask["decision"] == "ask"
    assert ask["reason"] == "rule_ask"
    assert ask["resources"][0]["matched_rule_id"] == "ask-all"

    # P-10: session rules are supplied per session; a new session without them
    # falls back to default deny under ADR-0040.
    session_rules = [
        _rule("session-ask", resource="workspace:secret.txt", effect="ask",
              scope="session", order=1),
    ]
    assert evaluate(_request("workspace:secret.txt", session_id="sess-new"),
                    session_rules)["decision"] == "ask"
    new_session = evaluate(_request("workspace:secret.txt", session_id="sess-2"), [])
    assert new_session["decision"] == "deny"
    assert new_session["reason"] == "default_deny"

    # P-11: global deny wins regardless of higher layers and orders.
    rules = [
        _rule("global-deny", resource="workspace:src/*", effect="deny",
              scope="global", order=0),
        _rule("project-allow", resource="workspace:src/a.txt", effect="allow",
              scope="project", order=99),
        _rule("session-allow", resource="workspace:src/a.txt", effect="allow",
              scope="session", order=1000),
    ]
    result = evaluate(_request("workspace:src/a.txt"), rules)
    assert result["decision"] == "deny"
    assert result["resources"][0]["matched_rule_id"] == "global-deny"


def test_evaluate_layer_order_last_match_and_multi_resource_aggregation():
    # Same layer: highest order wins (last-match), independent of list order.
    rules = [
        _rule("low", resource="workspace:a.txt", effect="allow", order=1),
        _rule("high", resource="workspace:a.txt", effect="ask", order=7),
    ]
    for ordered in (rules, list(reversed(rules))):
        result = evaluate(_request("workspace:a.txt"), ordered)
        assert result["decision"] == "ask"
        assert result["resources"][0]["matched_rule_id"] == "high"
        assert result["resources"][0]["matched_order"] == 7

    # Layer precedence global -> project -> session overrides order.
    rules = [
        _rule("global-ask", resource="workspace:a.txt", effect="ask",
              scope="global", order=100),
        _rule("project-allow", resource="workspace:a.txt", effect="allow",
              scope="project", order=1),
    ]
    assert evaluate(_request("workspace:a.txt"), rules)["decision"] == "allow"
    rules.append(_rule("session-ask", resource="workspace:a.txt", effect="ask",
                       scope="session", order=0))
    result = evaluate(_request("workspace:a.txt"), rules)
    assert result["decision"] == "ask"
    assert result["resources"][0]["matched_scope"] == "session"

    # Multi-resource aggregation deny > ask > allow.
    rules = [
        _rule("allow-a", resource="workspace:a.txt", effect="allow", order=1),
        _rule("ask-b", resource="workspace:b.txt", effect="ask", order=1),
        _rule("deny-c", resource="workspace:c.txt", effect="deny", order=1),
    ]
    both_allow_ask = evaluate(
        _request("workspace:a.txt", "workspace:b.txt"), rules,
    )
    assert both_allow_ask["decision"] == "ask"
    assert [item["decision"] for item in both_allow_ask["resources"]] == [
        "allow", "ask",
    ]
    aggregated = evaluate(
        _request("workspace:a.txt", "workspace:b.txt", "workspace:c.txt"), rules,
    )
    assert aggregated["decision"] == "deny"
    assert aggregated["reason"] == "explicit_deny"
    assert [item["resource"] for item in aggregated["resources"]] == [
        "workspace:a.txt", "workspace:b.txt", "workspace:c.txt",
    ]
    # P-07: default deny on one resource also denies the whole request.
    rules_no_c = rules[:2]
    default_denied = evaluate(
        _request("workspace:a.txt", "workspace:missing.txt"), rules_no_c,
    )
    assert default_denied["decision"] == "deny"
    assert default_denied["reason"] == "default_deny"

    # Wildcard patterns with * and ?, and action separation.
    rules = [
        _rule("py", resource="workspace:src/*.py", effect="allow", order=1),
        _rule("doc", resource="workspace:docs/?.md", effect="allow", order=1),
        _rule("write-deny", action="fs.write", resource="workspace:src/*",
              effect="deny", order=1),
    ]
    assert evaluate(_request("workspace:src/a.py"), rules)["decision"] == "allow"
    assert evaluate(_request("workspace:docs/a.md"), rules)["decision"] == "allow"
    assert evaluate(_request("workspace:docs/ab.md"), rules)["decision"] == "deny"
    assert evaluate(
        _request("workspace:src/a.py", action="fs.write"), rules,
    )["decision"] == "deny"

    # Wildcards are single-segment: * and ? never cross '/'.
    allow_src = [_rule("allow-src", resource="workspace:src/*", order=1)]
    assert evaluate(_request("workspace:src/x.py"), allow_src)["decision"] == "allow"
    assert evaluate(
        _request("workspace:src/sub/deep/x.py"), allow_src,
    )["decision"] == "deny"
    allow_py = [_rule("allow-py", resource="workspace:src/*.py", order=1)]
    assert evaluate(_request("workspace:src/x.py"), allow_py)["decision"] == "allow"
    assert evaluate(
        _request("workspace:src/sub/x.py"), allow_py,
    )["decision"] == "deny"
    allow_q = [_rule("allow-q", resource="workspace:src/?.py", order=1)]
    assert evaluate(_request("workspace:src/x.py"), allow_q)["decision"] == "allow"
    assert evaluate(
        _request("workspace:src/sub/x.py"), allow_q,
    )["decision"] == "deny"


def test_normalize_resource_and_policy_digest():
    assert normalize_resource("workspace:a.txt") == "workspace:a.txt"
    assert normalize_resource("workspace:src//./main.py") == "workspace:src/main.py"
    assert normalize_resource("workspace:dir/") == "workspace:dir"
    result = evaluate(_request("workspace:src//./a.py"), [
        _rule("allow", resource="workspace:src/a.py", order=1),
    ])
    assert result["decision"] == "allow"
    assert result["resources"][0]["resource"] == "workspace:src/a.py"

    for bad in (
        "", "workspace:", "workspace:.", "workspace:./", "workspace:/etc/passwd",
        "workspace:../x", "workspace:a/../b", "workspace:a\x00b",
        "workspace:a\nb", "workspace:a\\b", "workspace:src\\a.py",
        "fs:/tmp/x", "a.txt", 5, None,
    ):
        with pytest.raises(PermissionInvalid):
            normalize_resource(bad)

    rules = [
        _rule("z-last", resource="workspace:b.txt", effect="ask",
              scope="session", order=2),
        _rule("a-first", resource="workspace:a.txt", effect="allow",
              scope="global", order=1),
    ]
    digest = policy_digest(rules)
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    assert digest == policy_digest(list(reversed(rules)))
    changed = policy_digest([
        *rules,
        _rule("new", resource="workspace:c.txt", effect="deny", order=3),
    ])
    assert changed != digest
    assert evaluate(_request("workspace:a.txt"), rules)["policy_digest"] == digest
    with pytest.raises(PermissionInvalid):
        policy_digest([{"id": "x"}])


def test_evaluate_ambiguity_and_invalid_inputs_fail_closed():
    # Same-layer duplicate order hitting the same resource is ambiguous.
    ambiguous = [
        _rule("one", resource="workspace:a.txt", order=3),
        _rule("two", resource="workspace:a.txt", effect="ask", order=3),
    ]
    with pytest.raises(PermissionInvalid, match="ambiguous"):
        evaluate(_request("workspace:a.txt"), ambiguous)
    # Order ambiguity on one requested resource fails the whole request.
    with pytest.raises(PermissionInvalid):
        evaluate(_request("workspace:other.txt", "workspace:a.txt"), ambiguous)
    # Non-matching duplicate order is not a hit ambiguity.
    globals_rules = [
        _rule("one", resource="workspace:a.txt", order=3),
        _rule("two", resource="workspace:b.txt", effect="ask", order=3),
    ]
    assert evaluate(_request("workspace:a.txt"), globals_rules)["decision"] == "allow"
    # Same order in different layers is allowed.
    layered = [
        _rule("g", resource="workspace:a.txt", scope="global", order=3),
        _rule("p", resource="workspace:a.txt", scope="project", effect="ask", order=3),
    ]
    assert evaluate(_request("workspace:a.txt"), layered)["decision"] == "ask"

    # Duplicate IDs anywhere in the policy fail closed.
    with pytest.raises(PermissionInvalid, match="duplicate rule id"):
        evaluate(_request("workspace:a.txt"), [
            _rule("dup", resource="workspace:a.txt", order=1),
            _rule("dup", resource="workspace:b.txt", order=2),
        ])

    bad_rules = [
        "not-a-list",
        [{"id": "missing-fields"}],
        [dict(_rule("x"), extra=1)],
        [_rule("x", action="proc.exec")],
        [_rule("x", effect="permit")],
        [_rule("x", scope="workspace")],
        [_rule("x", order=True)],
        [_rule("x", order=1.0)],
        [_rule("x", order="1")],
        [_rule("x", resource="fs:/tmp/a")],
        [_rule("x", resource="workspace:/abs")],
        [_rule("x", resource="workspace:../out")],
        [_rule("x", resource="workspace:")],
        [_rule("x", resource="workspace:a//b")],
        [_rule("x", resource="workspace:a\\b")],
        [_rule("")],
        [_rule("bad\nid")],
    ]
    for rules in bad_rules:
        with pytest.raises(PermissionInvalid):
            evaluate(_request("workspace:a.txt"), rules)
        if isinstance(rules, list):
            with pytest.raises(PermissionInvalid):
                policy_digest(rules)

    good_rules = [_rule("allow", resource="workspace:a.txt", order=1)]
    for request in (
        "not-a-dict",
        {},
        _request("workspace:a.txt", extra=True),
        _request("workspace:a.txt", action="net.fetch"),
        _request("workspace:a.txt", action="fs.chmod"),
        _request("workspace:a.txt", subject_id=""),
        _request("workspace:a.txt", subject_id="bad\nsubject"),
        _request("workspace:a.txt", session_id=None),
        _request("workspace:a.txt", run_ref=""),
        _request("workspace:a.txt", resources=[]),
        _request("workspace:a.txt", resources="workspace:a.txt"),
        _request("workspace:a.txt", resources=["workspace:a.txt", "workspace:./a.txt"]),
        _request("workspace:a.txt", resources=["workspace:/abs"]),
    ):
        with pytest.raises(PermissionInvalid):
            evaluate(request, good_rules)


def test_approval_store_format_permissions_and_idempotent_request(tmp_path):
    store = _store(tmp_path)
    assert store.approvals_path == tmp_path / STATE_NAME / APPROVALS_NAME
    with pytest.raises(PermissionInvalid):
        ApprovalStore("relative-workspace")

    created = store.request(APR, **_request_kwargs())
    assert created["format"] == APPROVAL_FORMAT == APPROVAL_FORMAT_V2
    assert created["event"] == "requested"
    assert created["execution_object_digest"] == EXECUTION_OBJECT
    assert created["record_version"] == "2"
    assert created["execution_eligible"] is True
    assert created["approval_id"] == APR
    assert created["subject_id"] == SUBJECT
    assert created["session_id"] == SESSION
    assert created["action"] == "fs.read"
    assert created["resources"] == ["workspace:a.txt"]
    assert created["run_ref"] is None
    assert created["policy_digest"] == DIGEST
    assert created["status"] == "pending"
    assert created["deny_reason"] is None
    assert created["approver_id"] is None
    assert created["ttl_seconds"] == 60
    assert created["created_at"] == T0.isoformat()
    assert created["expires_at"] == (T0 + timedelta(seconds=60)).isoformat()
    assert created["decided_at"] is None
    assert created["execution_authorized"] is False
    assert created["dispatch_authorized"] is False
    assert created["execution_proof"] is False
    assert created["seq"] == 1
    assert created["prev"] is None
    assert created["expired"] is False
    assert created["effective_status"] == "pending"

    sidecar = tmp_path / STATE_NAME
    path = store.approvals_path
    dir_info = sidecar.stat()
    file_info = path.stat()
    assert stat.S_ISDIR(dir_info.st_mode)
    assert stat.S_IMODE(dir_info.st_mode) == 0o700
    assert dir_info.st_uid == os.getuid()
    assert stat.S_ISREG(file_info.st_mode)
    assert stat.S_IMODE(file_info.st_mode) == 0o600
    assert file_info.st_uid == os.getuid()
    assert file_info.st_nlink == 1
    raw = path.read_bytes()
    persisted = json.loads(raw.split(b"\n")[0])
    assert raw == canonical_json_bytes(persisted) + b"\n"

    # Idempotent retry: same payload at a later time and different TTL does not
    # append and does not refresh expires_at.
    size_before = path.stat().st_size
    retried = store.request(
        APR,
        **_request_kwargs(ttl_seconds=5, now=T0 + timedelta(hours=1)),
    )
    assert retried["created_at"] == created["created_at"]
    assert retried["expires_at"] == created["expires_at"]
    assert retried["ttl_seconds"] == 60
    assert path.read_bytes() == raw
    assert path.stat().st_size == size_before

    # Different payload -> conflict and unchanged bytes.
    for overrides in (
        {"subject_id": "agent-2"},
        {"session_id": "sess-2"},
        {"action": "fs.write"},
        {"resources": ["workspace:b.txt"]},
        {"run_ref": "run-1"},
        {"policy_digest": DIGEST2},
        {"execution_object_digest": EXECUTION_OBJECT2},
    ):
        with pytest.raises(PermissionConflict):
            store.request(APR, **_request_kwargs(**overrides))
        assert path.read_bytes() == raw

    # request requires an explicit evaluate() ask conclusion with matching
    # action, normalized resources and policy_digest.
    missing_evaluation = _request_kwargs()
    del missing_evaluation["evaluation"]
    with pytest.raises(PermissionInvalid):
        store.request(APR3, **missing_evaluation)
    for decision in ("allow", "deny", "", None):
        with pytest.raises(PermissionInvalid):
            store.request(
                APR3,
                **_request_kwargs(evaluation=_evaluation(decision=decision)),
            )
    for bad_evaluation in (
        "ask", None, {},
        _evaluation(action="fs.write"),
        _evaluation(resources=["workspace:b.txt"]),
        _evaluation(resources=["workspace:a.txt", "workspace:b.txt"]),
        _evaluation(digest=DIGEST2),
        {"action": "fs.read", "decision": "ask", "policy_digest": DIGEST,
         "resources": [{"resource": "workspace:../x"}]},
    ):
        with pytest.raises(PermissionInvalid):
            store.request(APR3, **_request_kwargs(evaluation=bad_evaluation))
    assert path.read_bytes() == raw

    # TTL validation: default 24h, shorter allowed, longer/non-positive/bool
    # rejected.
    default = store.request(
        "apr-default", **_request_kwargs(
            ttl_seconds=None, now=T0 + timedelta(seconds=1),
        ),
    )
    assert default["ttl_seconds"] == DEFAULT_TTL_SECONDS == 86400
    assert default["expires_at"] == (
        T0 + timedelta(seconds=1 + DEFAULT_TTL_SECONDS)
    ).isoformat()
    short = store.request(
        "apr-short", **_request_kwargs(
            ttl_seconds=30, now=T0 + timedelta(seconds=2),
        ),
    )
    assert short["ttl_seconds"] == 30
    assert short["expires_at"] == (T0 + timedelta(seconds=32)).isoformat()
    raw_before = path.read_bytes()
    for ttl in (86401, 0, -1, True, 1.0, "60"):
        with pytest.raises(PermissionInvalid):
            store.request("apr-bad-ttl", **_request_kwargs(ttl_seconds=ttl))
    assert path.read_bytes() == raw_before

    # Invalid request fields and IDs.
    for bad_id in ("", " ", "bad\nid", None, 5):
        with pytest.raises(PermissionInvalid):
            store.request(bad_id, **_request_kwargs())
    for overrides in (
        {"subject_id": ""},
        {"session_id": "bad\nsession"},
        {"action": "proc.exec"},
        {"resources": []},
        {"resources": ["workspace:/abs"]},
        {"resources": ["workspace:a.txt", "workspace:./a.txt"]},
        {"run_ref": "bad\nref"},
        {"policy_digest": "sha256:abc"},
        {"policy_digest": DIGEST.replace("sha256:", "")},
    ):
        with pytest.raises(PermissionInvalid):
            store.request("apr-invalid", **_request_kwargs(**overrides))
    assert path.read_bytes() == raw_before


def test_p12_expiry_computed_decision_and_explicit_expire(tmp_path):
    store = _store(tmp_path)
    record = store.request(APR, **_request_kwargs(ttl_seconds=86400))
    path = store.approvals_path
    raw = path.read_bytes()

    before = T0 + timedelta(seconds=86399)
    assert store.get(APR, now=before)["expired"] is False
    assert store.get(APR, now=before)["effective_status"] == "pending"
    assert store.check_approval(
        APR, policy_digest=DIGEST, now=before,
    ) == {"usable": False, "reason": "pending"}

    due = T0 + timedelta(seconds=86400)
    expired_view = store.get(APR, now=due)
    assert expired_view["status"] == "pending"
    assert expired_view["expired"] is True
    assert expired_view["effective_status"] == "denied"
    assert store.list_pending(now=due)[0]["expired"] is True
    assert store.check_approval(
        APR, policy_digest=DIGEST, now=due,
    ) == {"usable": False, "reason": "expired"}
    # P-12: after the 24h timeout it is not approved; queries do not write.
    with pytest.raises(PermissionExpired):
        store.decide(
            APR, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST, now=due,
        )
    with pytest.raises(PermissionExpired):
        store.cancel(APR, now=due)
    assert path.read_bytes() == raw

    with pytest.raises(PermissionInvalid):
        store.expire(APR, now=before)
    assert path.read_bytes() == raw

    persisted = store.expire(APR, now=due)
    assert persisted["status"] == "denied"
    assert persisted["deny_reason"] == "expire"
    assert persisted["approver_id"] is None
    assert persisted["decided_at"] == due.isoformat()
    assert persisted["event"] == "decided"
    assert persisted["seq"] == 2
    lines = path.read_bytes().split(b"\n")[:-1]
    assert len(lines) == 2
    first = lines[0] + b"\n"
    second_record = json.loads(lines[1])
    assert second_record["prev"] == sha256_bytes(first)
    assert second_record["decided_at"] == due.isoformat()
    assert line_valid(second_record)

    assert store.get(APR, now=due)["status"] == "denied"
    assert store.get(APR, now=due)["expired"] is False
    assert store.check_approval(
        APR, policy_digest=DIGEST, now=due,
    ) == {"usable": False, "reason": "expired"}
    assert store.list_pending(now=due) == []
    for call in (
        lambda: store.expire(APR, now=due),
        lambda: store.cancel(APR, now=due),
        lambda: store.decide(
            APR, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST, now=due,
        ),
    ):
        with pytest.raises(PermissionConflict):
            call()
    assert record["status"] == "pending"


def line_valid(record):
    assert record["execution_authorized"] is False
    assert record["dispatch_authorized"] is False
    assert record["execution_proof"] is False
    return True


def test_decide_cancel_self_approval_and_policy_mismatch(tmp_path):
    store = _store(tmp_path)
    path = store.approvals_path
    store.request(APR, **_request_kwargs())
    raw = path.read_bytes()

    # Self-approval and invalid approver/decision inputs are rejected.
    for approver in (
        SUBJECT,
        f" {SUBJECT}",
        f"{SUBJECT} ",
        "ａｇｅｎｔ-1",  # NFKC normalizes to SUBJECT
        " human-reviewer",
        "human-reviewer ",
        "",
        " ",
        "bad\nid",
        None,
    ):
        with pytest.raises(PermissionInvalid):
            store.decide(
                APR, approver_id=approver, decision="approve",
                policy_digest=DIGEST, now=T0 + timedelta(seconds=1),
            )
    for decision in ("allow", "approved", "", None):
        with pytest.raises(PermissionInvalid):
            store.decide(
                APR, approver_id="human-reviewer", decision=decision,
                policy_digest=DIGEST, now=T0 + timedelta(seconds=1),
            )
    # Policy digest mismatch at decide time is rejected.
    with pytest.raises(PermissionPolicyMismatch):
        store.decide(
            APR, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST2, now=T0 + timedelta(seconds=1),
        )
    assert path.read_bytes() == raw

    # now earlier than created_at is an invalid argument, not corruption.
    for early_call in (
        lambda: store.decide(
            APR, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST, now=T0 - timedelta(seconds=1),
        ),
        lambda: store.cancel(APR, now=T0 - timedelta(seconds=1)),
    ):
        with pytest.raises(PermissionInvalid):
            early_call()
    assert path.read_bytes() == raw

    approved = store.decide(
        APR, approver_id="human-reviewer", decision="approve",
        policy_digest=DIGEST, now=T0 + timedelta(seconds=1),
    )
    assert approved["status"] == "approved"
    assert approved["deny_reason"] is None
    assert approved["approver_id"] == "human-reviewer"
    assert approved["decided_at"] == (T0 + timedelta(seconds=1)).isoformat()
    assert approved["seq"] == 2
    assert approved["execution_authorized"] is False
    assert approved["dispatch_authorized"] is False
    assert approved["execution_proof"] is False
    assert store.check_approval(
        APR, policy_digest=DIGEST, now=T0 + timedelta(seconds=2),
    ) == {"usable": True, "reason": "approved"}
    # APPROVED is terminal and does not flip after expires_at.
    after_expiry = T0 + timedelta(days=10)
    approved_view = store.get(APR, now=after_expiry)
    assert approved_view["status"] == "approved"
    assert approved_view["expired"] is False
    assert approved_view["effective_status"] == "approved"
    assert store.check_approval(
        APR, policy_digest=DIGEST, now=after_expiry,
    ) == {"usable": True, "reason": "approved"}
    assert all(
        item["approval_id"] != APR
        for item in store.list_pending(now=after_expiry)
    )
    # Policy changes invalidate old approvals.
    assert store.check_approval(
        APR, policy_digest=DIGEST2, now=T0 + timedelta(seconds=2),
    ) == {"usable": False, "reason": "policy_mismatch"}
    raw_after_approve = path.read_bytes()

    # Terminal state cannot flip in any direction.
    for call in (
        lambda: store.decide(
            APR, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST, now=T0 + timedelta(seconds=3),
        ),
        lambda: store.decide(
            APR, approver_id="human-reviewer", decision="reject",
            policy_digest=DIGEST, now=T0 + timedelta(seconds=3),
        ),
        lambda: store.cancel(APR, now=T0 + timedelta(seconds=3)),
        lambda: store.expire(APR, now=T0 + timedelta(seconds=100)),
    ):
        with pytest.raises(PermissionConflict):
            call()
    assert path.read_bytes() == raw_after_approve

    # Reject -> DENIED(reject) terminal; cancel -> DENIED(cancel).
    store.request(APR2, **_request_kwargs())
    rejected = store.decide(
        APR2, approver_id="human-reviewer", decision="reject",
        policy_digest=DIGEST, now=T0 + timedelta(seconds=5),
    )
    assert rejected["status"] == "denied"
    assert rejected["deny_reason"] == "reject"
    assert rejected["approver_id"] == "human-reviewer"
    assert store.check_approval(
        APR2, policy_digest=DIGEST, now=T0 + timedelta(seconds=6),
    ) == {"usable": False, "reason": "rejected"}
    raw_after_reject = path.read_bytes()
    with pytest.raises(PermissionConflict):
        store.decide(
            APR2, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST, now=T0 + timedelta(seconds=7),
        )
    assert path.read_bytes() == raw_after_reject

    store.request(APR3, **_request_kwargs())
    cancelled = store.cancel(APR3, now=T0 + timedelta(seconds=8))
    assert cancelled["status"] == "denied"
    assert cancelled["deny_reason"] == "cancel"
    assert cancelled["approver_id"] is None
    assert cancelled["decided_at"] == (T0 + timedelta(seconds=8)).isoformat()
    assert store.check_approval(
        APR3, policy_digest=DIGEST, now=T0 + timedelta(seconds=9),
    ) == {"usable": False, "reason": "cancelled"}
    raw_after_cancel = path.read_bytes()
    with pytest.raises(PermissionConflict):
        store.cancel(APR3, now=T0 + timedelta(seconds=10))
    with pytest.raises(PermissionConflict):
        store.expire(APR3, now=T0 + timedelta(seconds=100))
    assert path.read_bytes() == raw_after_cancel

    # Unknown approvals fail closed without creating sidecars in fresh dirs.
    for call in (
        lambda: store.decide(
            "apr-unknown", approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST, now=T0,
        ),
        lambda: store.cancel("apr-unknown", now=T0),
        lambda: store.expire("apr-unknown", now=T0 + timedelta(hours=25)),
    ):
        with pytest.raises(PermissionNotFound):
            call()
    assert store.get("apr-unknown") is None
    for bad_digest in ("sha256:abc", DIGEST.replace("sha256:", ""), None):
        with pytest.raises(PermissionInvalid):
            store.check_approval(APR, policy_digest=bad_digest)
        with pytest.raises(PermissionInvalid):
            store.decide(
                APR, approver_id="human-reviewer", decision="approve",
                policy_digest=bad_digest,
            )


def test_read_only_queries_and_missing_store_do_not_create_files(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    assert store.get(APR) is None
    assert store.list_pending() == []
    assert store.check_approval(APR, policy_digest=DIGEST) == {
        "usable": False, "reason": "not_found",
    }
    with pytest.raises(PermissionNotFound):
        store.decide(
            APR, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST,
        )
    with pytest.raises(PermissionNotFound):
        store.cancel(APR)
    with pytest.raises(PermissionNotFound):
        store.expire(APR)
    with pytest.raises(PermissionInvalid):
        store.request(
            APR, **_request_kwargs(evaluation=_evaluation(decision="allow")),
        )
    assert not (workspace / STATE_NAME).exists()

    store.request(APR, **_request_kwargs())
    store.request(APR2, **_request_kwargs(subject_id="agent-2"))
    store.decide(
        APR2, approver_id="human-reviewer", decision="approve",
        policy_digest=DIGEST, now=T0 + timedelta(seconds=1),
    )
    raw = store.approvals_path.read_bytes()
    pending = store.list_pending(now=T0 + timedelta(seconds=120))
    assert [item["approval_id"] for item in pending] == [APR]
    assert pending[0]["expired"] is True
    assert store.get(APR, now=T0)["expired"] is False
    assert store.check_approval(APR, policy_digest=DIGEST, now=T0) == {
        "usable": False, "reason": "pending",
    }
    assert store.approvals_path.read_bytes() == raw

    # Read-only queries on a missing workspace entry never create directories.
    missing = tmp_path / "missing-workspace"
    with pytest.raises(PermissionCorrupt):
        _store(missing).get(APR)


def test_corrupt_chain_record_and_filesystem_entries_fail_closed(tmp_path, monkeypatch):
    base = tmp_path / "_base"
    base.mkdir(mode=0o700)
    base_store = _store(base)
    base_store.request(APR, **_request_kwargs())
    base_store.decide(
        APR, approver_id="human-reviewer", decision="approve",
        policy_digest=DIGEST, now=T0 + timedelta(seconds=10),
    )
    base_raw = base_store.approvals_path.read_bytes()
    pair_dir = tmp_path / "_pair"
    pair_dir.mkdir(mode=0o700)
    base_records = _pair_records(pair_dir)
    base_lines = base_raw.split(b"\n")[:-1]

    byte_cases = {
        "truncated": base_raw[:-5],
        "partial_line": base_raw + b'{"format":',
        "bad_json": b"{not json}\n",
        "noncanonical": base_raw.replace(
            b'"format":"molt.approval/2"', b'"format": "molt.approval/2"', 1,
        ),
        "empty_line": base_raw + b"\n",
        "seq_gap": base_raw.replace(b'"seq":2', b'"seq":3', 1),
        "seq_wrong_type": base_raw.replace(b'"seq":1', b'"seq":"1"', 1),
        "prev_wrong": base_raw.replace(
            sha256_bytes(base_lines[0] + b"\n").encode(), b"0" * 64, 1,
        ),
        "prev_uppercase": base_raw.replace(
            sha256_bytes(base_lines[0] + b"\n").encode(), b"A" * 64, 1,
        ),
    }
    corrupt_variants = []

    def add_case(name, records, raw=None):
        corrupt_variants.append((name, raw if raw is not None else _encode_records(records)))

    for name, raw in byte_cases.items():
        add_case(name, None, raw)

    first = copy.deepcopy(base_records[0])
    second = copy.deepcopy(base_records[1])

    def mutated(index, **changes):
        records = copy.deepcopy(base_records)
        records[index].update(changes)
        return records

    add_case("wrong_format", mutated(0, format="molt.approval/3"))
    add_case("wrong_event", mutated(0, event="other"))
    add_case("request_status_approved", mutated(0, status="approved"))
    add_case("request_deny_reason", mutated(0, deny_reason="reject"))
    add_case("request_approver", mutated(0, approver_id="human-reviewer"))
    add_case("request_decided_at", mutated(0, decided_at=T0.isoformat()))
    add_case("extra_key", mutated(0, extra=True))
    missing_key = copy.deepcopy(base_records)
    del missing_key[0]["run_ref"]
    add_case("missing_key", missing_key)
    add_case("execution_flag_true", mutated(0, execution_authorized=True))
    add_case("dispatch_flag_true", mutated(1, dispatch_authorized=True))
    add_case("proof_flag_not_false", mutated(0, execution_proof=1))
    add_case("ttl_zero", mutated(0, ttl_seconds=0))
    add_case("ttl_too_long", mutated(0, ttl_seconds=86401))
    add_case("ttl_bool", mutated(0, ttl_seconds=True))
    add_case(
        "expiry_mismatch",
        mutated(0, expires_at=(T0 + timedelta(seconds=61)).isoformat()),
    )
    add_case("non_utc", mutated(0, created_at="2026-12-31T00:00:00+08:00"))
    add_case("bad_action", mutated(0, action="proc.exec"))
    add_case("bad_resource_abs", mutated(0, resources=["workspace:/etc/passwd"]))
    add_case("bad_resource_dotdot", mutated(0, resources=["workspace:../x"]))
    add_case("unsorted_resources", mutated(0, resources=["workspace:b", "workspace:a"]))
    add_case("duplicate_resources", mutated(0, resources=[
        "workspace:a.txt", "workspace:a.txt",
    ]))
    add_case("bad_request_digest", mutated(0, request_digest="sha256:" + "0" * 64))
    add_case("approved_with_deny_reason", mutated(1, deny_reason="reject"))
    add_case("approved_without_approver", mutated(1, approver_id=None))
    add_case("approved_self", mutated(1, approver_id=SUBJECT))
    add_case(
        "approved_approver_whitespace",
        mutated(1, approver_id=" human-reviewer"),
    )
    add_case(
        "approved_approver_confusable_self",
        mutated(1, approver_id="ａｇｅｎｔ-1"),
    )
    add_case(
        "denied_reject_approver_whitespace",
        mutated(1, status="denied", deny_reason="reject", approver_id="human-reviewer "),
    )
    add_case("decided_without_decided_at", mutated(1, decided_at=None))
    add_case(
        "decided_before_created",
        mutated(1, decided_at=(T0 - timedelta(seconds=1)).isoformat()),
    )
    add_case("denied_without_reason", mutated(1, status="denied", deny_reason=None))
    add_case(
        "denied_cancel_with_approver",
        mutated(1, status="denied", deny_reason="cancel", approver_id="human-reviewer"),
    )
    add_case(
        "denied_expire_with_approver",
        mutated(1, status="denied", deny_reason="expire", approver_id="human-reviewer"),
    )
    add_case(
        "changed_immutable",
        mutated(
            1,
            ttl_seconds=30,
            expires_at=(T0 + timedelta(seconds=30)).isoformat(),
        ),
    )
    duplicate_request = [copy.deepcopy(first), copy.deepcopy(first)]
    add_case("duplicate_request", duplicate_request)
    add_case("decided_without_request", [second])
    terminal_again = copy.deepcopy(base_records)
    terminal_again.append(copy.deepcopy(second))
    add_case("decided_after_terminal", terminal_again)
    add_case(
        "decided_pending_cancel",
        mutated(1, status="pending", deny_reason="cancel", approver_id=None),
    )
    add_case(
        "decided_pending_reject",
        mutated(1, status="pending", deny_reason="reject", approver_id="human-reviewer"),
    )
    add_case(
        "approved_at_expiry",
        mutated(1, decided_at=(T0 + timedelta(seconds=60)).isoformat()),
    )
    add_case(
        "reject_at_expiry",
        mutated(
            1, status="denied", deny_reason="reject",
            approver_id="human-reviewer",
            decided_at=(T0 + timedelta(seconds=60)).isoformat(),
        ),
    )
    add_case(
        "cancel_at_expiry",
        mutated(
            1, status="denied", deny_reason="cancel", approver_id=None,
            decided_at=(T0 + timedelta(seconds=60)).isoformat(),
        ),
    )
    add_case(
        "expire_before_expiry",
        mutated(
            1, status="denied", deny_reason="expire", approver_id=None,
            decided_at=(T0 + timedelta(seconds=10)).isoformat(),
        ),
    )

    for name, raw in corrupt_variants:
        workspace = tmp_path / name
        workspace.mkdir(mode=0o700)
        path = _make_sidecar(workspace, raw)
        store = _store(workspace)
        calls = {
            "get": lambda s=store: s.get(APR),
            "list_pending": lambda s=store: s.list_pending(),
            "check_approval": lambda s=store: s.check_approval(
                APR, policy_digest=DIGEST,
            ),
            "request": lambda s=store: s.request("apr-new", **_request_kwargs()),
            "decide": lambda s=store: s.decide(
                APR, approver_id="human-reviewer", decision="approve",
                policy_digest=DIGEST, now=T0 + timedelta(seconds=11),
            ),
            "cancel": lambda s=store: s.cancel(APR, now=T0 + timedelta(seconds=11)),
            "expire": lambda s=store: s.expire(APR, now=T0 + timedelta(days=2)),
        }
        for label, call in calls.items():
            try:
                call()
            except PermissionCorrupt:
                pass
            except Exception as exc:  # pragma: no cover - diagnostic aid
                raise AssertionError(
                    f"{name}/{label} raised {exc!r} instead of PermissionCorrupt",
                ) from exc
            else:
                raise AssertionError(
                    f"{name}/{label} did not raise PermissionCorrupt",
                )
        assert path.read_bytes() == raw, name

    # Unsafe filesystem entries: wrong dir/file modes, symlinks, hardlinks,
    # wrong type and symlinked workspace.
    workspace = tmp_path / "wrong-dir-mode"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.request(APR, **_request_kwargs())
    (workspace / STATE_NAME).chmod(0o755)
    with pytest.raises(PermissionCorrupt):
        store.get(APR)
    with pytest.raises(PermissionCorrupt):
        store.request(APR2, **_request_kwargs())

    workspace = tmp_path / "wrong-file-mode"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.request(APR, **_request_kwargs())
    store.approvals_path.chmod(0o644)
    with pytest.raises(PermissionCorrupt):
        store.get(APR)
    with pytest.raises(PermissionCorrupt):
        store.request(APR2, **_request_kwargs())

    workspace = tmp_path / "symlink-sidecar"
    workspace.mkdir(mode=0o700)
    target = tmp_path / "outside-dir"
    target.mkdir(mode=0o700)
    (workspace / STATE_NAME).symlink_to(target, target_is_directory=True)
    with pytest.raises(PermissionCorrupt):
        _store(workspace).list_pending()
    with pytest.raises(PermissionCorrupt):
        _store(workspace).request(APR, **_request_kwargs())

    workspace = tmp_path / "symlink-file"
    workspace.mkdir(mode=0o700)
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    outside = tmp_path / "outside-approvals.jsonl"
    outside.write_bytes(base_raw)
    outside.chmod(0o600)
    (sidecar / APPROVALS_NAME).symlink_to(outside)
    with pytest.raises(PermissionCorrupt):
        _store(workspace).get(APR)

    workspace = tmp_path / "hardlink-file"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.request(APR, **_request_kwargs())
    os.link(store.approvals_path, workspace / "alias.jsonl")
    with pytest.raises(PermissionCorrupt):
        store.get(APR)
    with pytest.raises(PermissionCorrupt):
        store.request(APR2, **_request_kwargs())

    workspace = tmp_path / "file-is-directory"
    workspace.mkdir(mode=0o700)
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700)
    (sidecar / APPROVALS_NAME).mkdir(mode=0o700)
    with pytest.raises(PermissionCorrupt):
        _store(workspace).list_pending()
    with pytest.raises(PermissionCorrupt):
        _store(workspace).request(APR, **_request_kwargs())

    workspace = tmp_path / "symlink-workspace"
    real_workspace = tmp_path / "real-workspace"
    real_workspace.mkdir(mode=0o700)
    workspace.symlink_to(real_workspace, target_is_directory=True)
    with pytest.raises(PermissionCorrupt):
        _store(workspace).get(APR)

    # Wrong owner: replace the stat result uid for the approvals file inode.
    workspace = tmp_path / "wrong-owner"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    store.request(APR, **_request_kwargs())
    target_info = store.approvals_path.stat()
    real_fstat = os.fstat

    def fake_fstat(fd):
        info = real_fstat(fd)
        if (info.st_dev, info.st_ino) == (target_info.st_dev, target_info.st_ino):
            values = list(info)
            values[4] = os.getuid() + 1
            return os.stat_result(values)
        return info

    with monkeypatch.context() as patch:
        patch.setattr(permissions.os, "fstat", fake_fstat)
        with pytest.raises(PermissionCorrupt):
            store.get(APR)
        with pytest.raises(PermissionCorrupt):
            store.request(APR2, **_request_kwargs())


def test_busy_lock_and_limits(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.request(APR, **_request_kwargs())
    path = store.approvals_path

    lock_fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(PermissionBusy):
            store.get(APR)
        with pytest.raises(PermissionBusy):
            store.list_pending()
        with pytest.raises(PermissionBusy):
            store.check_approval(APR, policy_digest=DIGEST)
        with pytest.raises(PermissionBusy):
            store.request(APR2, **_request_kwargs())
        with pytest.raises(PermissionBusy):
            store.decide(
                APR, approver_id="human-reviewer", decision="approve",
                policy_digest=DIGEST, now=T0 + timedelta(seconds=1),
            )
        with pytest.raises(PermissionBusy):
            store.cancel(APR, now=T0 + timedelta(seconds=1))
        with pytest.raises(PermissionBusy):
            store.expire(APR, now=T0 + timedelta(days=2))
    finally:
        os.close(lock_fd)

    shared_fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(shared_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        assert store.get(APR)["approval_id"] == APR
        assert store.list_pending()[0]["approval_id"] == APR
        assert store.check_approval(APR, policy_digest=DIGEST)["usable"] is False
        with pytest.raises(PermissionBusy):
            store.request(APR2, **_request_kwargs())
        with pytest.raises(PermissionBusy):
            store.cancel(APR, now=T0 + timedelta(seconds=1))
    finally:
        os.close(shared_fd)
    assert store.get(APR)["approval_id"] == APR

    workspace = tmp_path / "record-limit"
    workspace.mkdir(mode=0o700)
    limit_store = _store(workspace)
    limit_store.request(APR, **_request_kwargs())
    raw = limit_store.approvals_path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(permissions, "MAX_RECORDS", 1)
        with pytest.raises(PermissionLimit):
            limit_store.request(APR2, **_request_kwargs())
    assert limit_store.approvals_path.read_bytes() == raw
    assert len(limit_store.list_pending()) == 1

    def assert_append_limit(name, call):
        workspace = tmp_path / name
        workspace.mkdir(mode=0o700)
        store = _store(workspace)
        store.request(APR, **_request_kwargs())
        before = store.approvals_path.read_bytes()
        with monkeypatch.context() as patch:
            patch.setattr(permissions, "MAX_RECORDS", 1)
            with pytest.raises(PermissionLimit):
                call(store)
        assert store.approvals_path.read_bytes() == before
        assert store.get(APR)["status"] == "pending"

    assert_append_limit(
        "limit-decide",
        lambda s: s.decide(
            APR, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST, now=T0 + timedelta(seconds=1),
        ),
    )
    assert_append_limit(
        "limit-cancel",
        lambda s: s.cancel(APR, now=T0 + timedelta(seconds=1)),
    )
    assert_append_limit(
        "limit-expire",
        lambda s: s.expire(APR, now=T0 + timedelta(seconds=61)),
    )

    workspace = tmp_path / "line-limit"
    workspace.mkdir(mode=0o700)
    line_store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(permissions, "MAX_JSON_BYTES", 16)
        with pytest.raises(PermissionLimit):
            line_store.request(APR, **_request_kwargs())
    assert line_store.approvals_path.read_bytes() == b""
    assert line_store.get(APR) is None

    workspace = tmp_path / "byte-limit"
    workspace.mkdir(mode=0o700)
    byte_store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(permissions, "MAX_STATE_BYTES", 16)
        with pytest.raises(PermissionLimit):
            byte_store.request(APR, **_request_kwargs())
    assert byte_store.approvals_path.read_bytes() == b""
    assert byte_store.get(APR) is None

    workspace = tmp_path / "read-byte-limit"
    workspace.mkdir(mode=0o700)
    read_store = _store(workspace)
    read_store.request(APR, **_request_kwargs())
    with monkeypatch.context() as patch:
        patch.setattr(permissions, "MAX_STATE_BYTES", 16)
        with pytest.raises(PermissionCorrupt):
            read_store.get(APR)


def test_max_records_boundary_allows_exact_limit_and_rejects_next(
    tmp_path, monkeypatch,
):
    workspace = tmp_path / "boundary-limit"
    workspace.mkdir(mode=0o700)
    store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(permissions, "MAX_RECORDS", 2)
        store.request(APR, **_request_kwargs())
        store.request(APR2, **_request_kwargs())
        raw = store.approvals_path.read_bytes()
        assert len(raw.split(b"\n")[:-1]) == 2
        # Exactly MAX_RECORDS records stay readable and writable only within the limit.
        assert store.get(APR2)["approval_id"] == APR2
        assert {record["approval_id"] for record in store.list_pending()} == {APR, APR2}
        with pytest.raises(PermissionLimit):
            store.request(APR3, **_request_kwargs())
        assert store.approvals_path.read_bytes() == raw
        # Making the second record terminal on a fresh store is the last allowed append.
    other = tmp_path / "boundary-limit-decide"
    other.mkdir(mode=0o700)
    store2 = _store(other)
    with monkeypatch.context() as patch:
        patch.setattr(permissions, "MAX_RECORDS", 2)
        store2.request(APR, **_request_kwargs())
        # The second record (the decision) is the last allowed append.
        decided = store2.decide(
            APR, approver_id="human-reviewer", decision="approve",
            policy_digest=DIGEST, now=T0 + timedelta(seconds=1),
        )
        assert decided["status"] == "approved"
        assert store2.get(APR)["status"] == "approved"
        raw2 = store2.approvals_path.read_bytes()
        with pytest.raises(PermissionLimit):
            store2.request(APR2, **_request_kwargs())
        assert store2.approvals_path.read_bytes() == raw2


def test_short_write_and_readback_failure_roll_back(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.request(APR, **_request_kwargs())
    path = store.approvals_path
    raw = path.read_bytes()
    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[: len(data) // 2])

    with monkeypatch.context() as patch:
        patch.setattr(permissions.os, "write", short_write)
        with pytest.raises(OSError, match="short append"):
            store.request(APR2, **_request_kwargs())
    assert path.read_bytes() == raw
    assert store.get(APR2) is None

    real_fsync = permissions._fsync
    real_read = permissions._read_fd
    armed = {"after_sync": False}

    def tracking_fsync(fd):
        real_fsync(fd)
        armed["after_sync"] = True

    def truncated_readback(fd, limit):
        data = real_read(fd, limit)
        if armed["after_sync"]:
            return data[:-1]
        return data

    with monkeypatch.context() as patch:
        patch.setattr(permissions, "_fsync", tracking_fsync)
        patch.setattr(permissions, "_read_fd", truncated_readback)
        with pytest.raises(PermissionCorrupt):
            store.request(APR2, **_request_kwargs())
    assert path.read_bytes() == raw
    assert store.get(APR2) is None
    assert store.get(APR)["approval_id"] == APR


def test_permissions_module_is_stdlib_only():
    source = Path(permissions.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add(node.module or "")
    assert imported
    forbidden = {
        "molt", "molt.kernel_client", "molt.versioning", "molt.project_cli",
        "molt.run_intent", "molt.session_state",
    }
    assert not (imported & forbidden)
    roots = {name.split(".", 1)[0] for name in imported}
    assert roots <= set(sys.stdlib_module_names)
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("import ") or stripped.startswith("from "):
            for name in forbidden:
                assert name not in stripped


def test_request_rejects_subject_id_outer_whitespace(tmp_path):
    store = _store(tmp_path)
    for bad in (" agent-1", "agent-1 ", " agent-1 "):
        with pytest.raises(PermissionInvalid):
            store.request(APR, **_request_kwargs(subject_id=bad))
    assert store.get(APR) is None


def _v1_pair(records):
    pair = copy.deepcopy(records)
    for record in pair:
        del record["execution_object_digest"]
        record["format"] = APPROVAL_FORMAT_V1
    return pair


def test_request_requires_execution_object_digest_and_refuses_v1_reuse(tmp_path):
    store = _store(tmp_path)
    for bad in (None, "", "sha256:abc", DIGEST.replace("sha256:", ""), 123):
        with pytest.raises(PermissionInvalid):
            store.request(APR, **_request_kwargs(execution_object_digest=bad))
    missing = _request_kwargs()
    del missing["execution_object_digest"]
    with pytest.raises(TypeError):
        store.request(APR, **missing)

    v1src = tmp_path / "v1src"
    v1src.mkdir(mode=0o700)
    pair_records = _pair_records(v1src)
    workspace = tmp_path / "v1ws"
    workspace.mkdir(mode=0o700)
    _make_sidecar(workspace, _encode_records(_v1_pair(pair_records)))
    v1_store = _store(workspace)
    view = v1_store.get(APR)
    assert view["format"] == APPROVAL_FORMAT_V1
    assert view["record_version"] == "1"
    assert view["execution_eligible"] is False
    assert v1_store.check_approval(
        APR, policy_digest=DIGEST, now=T0 + timedelta(seconds=20),
    ) == {"usable": True, "reason": "approved"}
    raw = v1_store.approvals_path.read_bytes()
    with pytest.raises(PermissionConflict):
        v1_store.request(APR, **_request_kwargs())
    assert v1_store.approvals_path.read_bytes() == raw

    # v1 pending approvals can still be decided/cancelled/expired.
    pending_ws = tmp_path / "v1pending"
    pending_ws.mkdir(mode=0o700)
    pending_records = [copy.deepcopy(pair_records[0])]
    del pending_records[0]["execution_object_digest"]
    pending_records[0]["format"] = APPROVAL_FORMAT_V1
    _make_sidecar(pending_ws, _encode_records(pending_records))
    pending_store = _store(pending_ws)
    pending_view = pending_store.get(APR)
    assert pending_view["record_version"] == "1"
    assert pending_view["execution_eligible"] is False
    assert [item["approval_id"] for item in pending_store.list_pending()] == [APR]
    decided = pending_store.decide(
        APR, approver_id="human-reviewer", decision="approve",
        policy_digest=DIGEST, now=T0 + timedelta(seconds=5),
    )
    assert decided["format"] == APPROVAL_FORMAT_V1
    assert decided["status"] == "approved"
    assert "execution_object_digest" not in decided

    # v2 exact key set: missing or extra execution_object_digest is corrupt.
    v2_ws = tmp_path / "v2keys"
    v2_ws.mkdir(mode=0o700)
    mutated_missing = copy.deepcopy(pair_records)
    mutated_missing[0]["format"] = APPROVAL_FORMAT_V1
    del mutated_missing[0]["execution_object_digest"]
    mutated_missing[1].pop("execution_object_digest")
    # mixing v1 request with v2 decision is also rejected by chain validation
    _make_sidecar(v2_ws, _encode_records(mutated_missing))
    with pytest.raises(PermissionCorrupt):
        _store(v2_ws).get(APR)


def test_compute_execution_object_digest_is_canonical_and_field_sensitive():
    base = {
        "scope": "sha256:" + "aa" * 32,
        "subject_id": SUBJECT,
        "session_id": SESSION,
        "checkpoint_id": "chk-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        "run_id": "run-1",
        "snapshot": "sha256:" + "11" * 32,
        "content_digest": "sha256:" + "22" * 32,
        "binding_record_digest": "sha256:" + "33" * 32,
        "descriptor_record_digest": "sha256:" + "44" * 32,
        "action": "fs.read",
        "resources": ["workspace:b.txt", "workspace:a.txt"],
        "run_ref": "ref-1",
        "request_digest": "sha256:" + "55" * 32,
        "policy_digest": DIGEST,
    }
    digest = compute_execution_object_digest(**base)
    assert digest.startswith("sha256:") and len(digest) == 71
    sorted_equivalent = dict(base)
    sorted_equivalent["resources"] = ["./a.txt", "workspace:a.txt", "workspace:b.txt"][1:]
    sorted_equivalent["resources"] = ["workspace:a.txt", "workspace:b.txt"]
    assert compute_execution_object_digest(**sorted_equivalent) == digest
    normalized_equiv = dict(base)
    normalized_equiv["resources"] = ["workspace:a.txt", "workspace:./b.txt"]
    assert compute_execution_object_digest(**normalized_equiv) == digest
    changes = {
        "scope": "sha256:" + "ab" * 32,
        "subject_id": "agent-2",
        "session_id": "sess-2",
        "checkpoint_id": "chk-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        "run_id": "run-2",
        "snapshot": "sha256:" + "12" * 32,
        "content_digest": "sha256:" + "23" * 32,
        "binding_record_digest": "sha256:" + "34" * 32,
        "descriptor_record_digest": "sha256:" + "45" * 32,
        "action": "fs.write",
        "resources": ["workspace:a.txt"],
        "run_ref": None,
        "request_digest": "sha256:" + "56" * 32,
        "policy_digest": DIGEST2,
    }
    for field, value in changes.items():
        changed = dict(base)
        changed[field] = value
        assert compute_execution_object_digest(**changed) != digest, field
    for field in (
        "scope", "snapshot", "content_digest", "binding_record_digest",
        "descriptor_record_digest", "request_digest", "policy_digest",
    ):
        bad = dict(base)
        bad[field] = "sha256:abc"
        with pytest.raises(PermissionInvalid):
            compute_execution_object_digest(**bad)
    for field, value in (
        ("subject_id", " agent-1"),
        ("subject_id", ""),
        ("action", "proc.exec"),
        ("resources", []),
        ("resources", ["workspace:a.txt", "workspace:a.txt"]),
        ("resources", ["workspace:../x"]),
        ("run_ref", "bad\nref"),
    ):
        bad = dict(base)
        bad[field] = value
        with pytest.raises(PermissionInvalid):
            compute_execution_object_digest(**bad)
