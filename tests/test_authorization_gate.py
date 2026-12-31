from __future__ import annotations

import ast
import fcntl
import hashlib
import inspect
import json
import os
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from molt import (
    authorization_gate,
    consumption,
    permissions,
    run_intent,
    session_run,
)
from molt.authorization_gate import (
    CONSUMPTION_FORMAT,
    REASON_GATE_PASSED,
    GateInvalid,
    evaluate,
)
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.permissions import (
    ApprovalStore,
    compute_execution_object_digest,
    policy_digest,
)
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.session_state import SessionStore

SCOPE = "sha256:" + "aa" * 32
SNAP = "sha256:" + "11" * 32
SNAP2 = "sha256:" + "22" * 32
CONTENT = "sha256:" + "33" * 32
CONTENT2 = "sha256:" + "44" * 32
ARTIFACT = "sha256:" + "ee" * 32
SESSION_ID = "sess-11111111-1111-4111-8111-111111111111"
SESSION2_ID = "sess-22222222-2222-4222-8222-222222222222"
CHECKPOINT_ID = "chk-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CHECKPOINT2_ID = "chk-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
APPROVAL_ID = "apr-11111111-1111-4111-8111-111111111111"
APPROVAL2_ID = "apr-22222222-2222-4222-8222-222222222222"
RUN_ID = "run-1"
SUBJECT = "agent-1"
APPROVER = "human-reviewer"
T0 = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)

ASK_RULES = [
    {
        "id": "r-ask-src",
        "action": "fs.read",
        "resource": "workspace:src/*",
        "effect": "ask",
        "scope": "project",
        "order": 1,
    },
]
DENY_RULES = [
    {
        "id": "r-deny-src",
        "action": "fs.read",
        "resource": "workspace:src/*",
        "effect": "deny",
        "scope": "project",
        "order": 1,
    },
]
ALLOW_RULES = [
    {
        "id": "r-allow-src",
        "action": "fs.read",
        "resource": "workspace:src/*",
        "effect": "allow",
        "scope": "project",
        "order": 1,
    },
]
MIXED_ASK_RULES = [
    {
        "id": "r-ask-read",
        "action": "fs.read",
        "resource": "workspace:src/*",
        "effect": "ask",
        "scope": "project",
        "order": 1,
    },
    {
        "id": "r-ask-write",
        "action": "fs.write",
        "resource": "workspace:src/*",
        "effect": "ask",
        "scope": "project",
        "order": 2,
    },
]


def _make_workspace(tmp_path, name="ws"):
    workspace = tmp_path / name
    workspace.mkdir(mode=0o700)
    workspace.chmod(0o700)
    return workspace


def _permission_request(**overrides):
    body = {
        "subject_id": SUBJECT,
        "session_id": SESSION_ID,
        "action": "fs.read",
        "resources": ["workspace:src/a.txt"],
        "run_ref": None,
    }
    body.update(overrides)
    return body


def _gate_request(**overrides):
    body = {
        "subject_id": SUBJECT,
        "session_id": SESSION_ID,
        "checkpoint_id": CHECKPOINT_ID,
        "run_id": RUN_ID,
        "action": "fs.read",
        "resources": ["workspace:src/a.txt"],
        "run_ref": None,
        "approval_id": APPROVAL_ID,
        "rules": ASK_RULES,
        "snapshot_material": {
            "snapshot": SNAP,
            "content_digest": CONTENT,
            "snapshot_committed": True,
        },
    }
    body.update(overrides)
    return body


def _setup_environment(
    workspace,
    *,
    rules=ASK_RULES,
    snapshot=SNAP,
    content=CONTENT,
    checkpoint_snapshot=SNAP,
    create_descriptor=True,
    descriptor_overrides=None,
    create_approval=True,
    decision="approve",
    ttl_seconds=3600,
    run_ref=None,
):
    sessions = SessionStore(workspace, provenance="synthetic")
    sessions.create_session(SESSION_ID)
    sessions.create_checkpoint(
        SESSION_ID,
        CHECKPOINT_ID,
        workspace_snapshot=checkpoint_snapshot,
    )
    bindings = RunBindingStore(workspace, scope=SCOPE, provenance="synthetic")
    binding_record = bindings.bind(
        RUN_ID,
        snapshot=snapshot,
        generation=1,
        content_digest=content,
    )
    descriptor_record = None
    if create_descriptor:
        descriptors = ExecutionDescriptorStore(
            workspace,
            scope=SCOPE,
            provenance="synthetic",
        )
        kwargs = {
            "config_ref": {
                "kind": "local_file",
                "source": "config/settings.json",
                "content_digest": ARTIFACT,
            },
            "executor": {
                "identity": "executor-1",
                "version": "1.0",
                "artifact_digest": ARTIFACT,
            },
            "adapter": {
                "revision": "rev-1",
                "artifact_digest": ARTIFACT,
            },
            "model": None,
            "provider": None,
        }
        if descriptor_overrides:
            kwargs.update(descriptor_overrides)
        descriptor_record = descriptors.register(RUN_ID, **kwargs)
        if (
            descriptor_overrides is None
            and checkpoint_snapshot == snapshot
        ):
            session_run.SessionRunBindingStore(
                workspace, SCOPE, "synthetic",
            ).bind(SESSION_ID, CHECKPOINT_ID, RUN_ID)
    consumption.initialize_consumption_ledger(workspace, now=T0)
    if create_approval:
        evaluation = permissions.evaluate(
            _permission_request(run_ref=run_ref),
            rules,
        )
        policy = policy_digest(rules)
        request_digest = permissions._make_request_digest({
            "subject_id": SUBJECT,
            "session_id": SESSION_ID,
            "action": "fs.read",
            "resources": ["workspace:src/a.txt"],
            "run_ref": run_ref,
            "policy_digest": policy,
        })
        execution_object = compute_execution_object_digest(
            scope=SCOPE,
            subject_id=SUBJECT,
            session_id=SESSION_ID,
            checkpoint_id=CHECKPOINT_ID,
            run_id=RUN_ID,
            snapshot=snapshot,
            content_digest=content,
            binding_record_digest=_line_digest(binding_record),
            descriptor_record_digest=_line_digest(descriptor_record),
            action="fs.read",
            resources=["workspace:src/a.txt"],
            run_ref=run_ref,
            request_digest=request_digest,
            policy_digest=policy,
        )
        store = ApprovalStore(workspace)
        store.request(
            APPROVAL_ID,
            subject_id=SUBJECT,
            session_id=SESSION_ID,
            action="fs.read",
            resources=["workspace:src/a.txt"],
            evaluation=evaluation,
            policy_digest=policy,
            execution_object_digest=execution_object,
            run_ref=run_ref,
            ttl_seconds=ttl_seconds,
            now=T0,
        )
        if decision == "approve":
            store.decide(
                APPROVAL_ID,
                approver_id=APPROVER,
                decision="approve",
                policy_digest=policy_digest(rules),
                now=T0 + timedelta(seconds=1),
            )
        elif decision == "reject":
            store.decide(
                APPROVAL_ID,
                approver_id=APPROVER,
                decision="reject",
                policy_digest=policy_digest(rules),
                now=T0 + timedelta(seconds=1),
            )
    return workspace


def _evaluate(workspace, request=None, *, now=T0 + timedelta(seconds=60)):
    return evaluate(
        _gate_request() if request is None else request,
        workspace=workspace,
        now=now,
    )


def _failed(result, name, reason):
    assert result["allowed"] is False
    assert result["reason"] == reason
    assert result["checks"][-1] == {
        "name": name,
        "passed": False,
        "reason": reason,
    }


def _check(result, name):
    matches = [item for item in result["checks"] if item["name"] == name]
    assert len(matches) == 1, matches
    return matches[0]


def _binding_record(workspace):
    path = workspace / "run-state" / "bindings.jsonl"
    return json.loads(path.read_bytes().splitlines()[0])


def _descriptor_record(workspace):
    path = workspace / "run-state" / "descriptors.jsonl"
    return json.loads(path.read_bytes().splitlines()[0])


def _line_digest(record):
    return "sha256:" + sha256_bytes(canonical_json_bytes(record) + b"\n")


def _anchor_path(workspace):
    return workspace / "permission-state" / "consumption-anchor.json"


def _read_anchor(workspace):
    return json.loads(_anchor_path(workspace).read_bytes())


def _write_anchor(workspace, anchor):
    _anchor_path(workspace).write_bytes(canonical_json_bytes(anchor))
    _anchor_path(workspace).chmod(0o600)


def _consumption_chain(approval_ids, *, workspace=None, **overrides):
    if workspace is None:
        policy = policy_digest(ASK_RULES)
        request_digest = "sha256:" + "55" * 32
        binding_digest = "sha256:" + "66" * 32
        execution_object = "sha256:" + "77" * 32
        dispatch = "dreq-" + "11" * 32
        genesis = "aa" * 32
    else:
        result = _evaluate(workspace)
        assert result["allowed"] is True
        policy = result["policy_digest"]
        request_digest = result["request_digest"]
        binding_digest = result["binding_record_digest"]
        execution_object = result["execution_object_digest"]
        dispatch = result["dispatch_request_id"]
        genesis = _read_anchor(workspace)["genesis_digest"]
    records = []
    prev = genesis
    lines = []
    for seq, approval_id in enumerate(approval_ids, 1):
        record = {
            "format": CONSUMPTION_FORMAT,
            "approval_id": approval_id,
            "dispatch_request_id": dispatch,
            "consumed_at": "2026-12-31T12:00:00+00:00",
            "policy_digest": policy,
            "request_digest": request_digest,
            "binding_record_digest": binding_digest,
            "execution_object_digest": execution_object,
            "seq": seq,
            "prev": prev,
        }
        record.update(overrides)
        line = canonical_json_bytes(record) + b"\n"
        lines.append(line)
        records.append(record)
        prev = sha256_bytes(line)
    return b"".join(lines)


def _write_consumptions(workspace, raw, *, update_anchor=True):
    path = workspace / "permission-state" / "consumptions.jsonl"
    path.write_bytes(raw)
    path.chmod(0o600)
    if update_anchor:
        anchor = _read_anchor(workspace)
        lines = raw.split(b"\n")[:-1] if raw.endswith(b"\n") else []
        if lines:
            anchor["last_seq"] = len(lines)
            anchor["last_record_digest"] = sha256_bytes(lines[-1] + b"\n")
        else:
            anchor["last_seq"] = 0
            anchor["last_record_digest"] = anchor["genesis_digest"]
        _write_anchor(workspace, anchor)
    return path


def _rewrite_approval_pair(workspace, mutate):
    path = workspace / "permission-state" / "approvals.jsonl"
    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    for record in records:
        mutate(record)
    raw = b""
    prev = None
    for seq, record in enumerate(records, 1):
        record["seq"] = seq
        record["prev"] = prev
        line = canonical_json_bytes(record) + b"\n"
        raw += line
        prev = sha256_bytes(line)
    path.write_bytes(raw)
    return path


def _rewrite_approvals(workspace, mutate_decided=None):
    path = workspace / "permission-state" / "approvals.jsonl"
    lines = path.read_bytes().splitlines()
    before_last = lines[-1]
    decided = json.loads(before_last)
    if mutate_decided is not None:
        if isinstance(mutate_decided, dict):
            decided.update(mutate_decided)
        else:
            decided = mutate_decided(decided)
    prefix = lines[:-1]
    prev = None
    raw = b""
    out = []
    for line in prefix:
        out.append(line + b"\n")
        prev = sha256_bytes(line + b"\n")
    decided["prev"] = prev
    out.append(canonical_json_bytes(decided) + b"\n")
    raw = b"".join(out)
    path.write_bytes(raw)
    return path


@contextmanager
def _locked_path(path):
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _tree_snapshot(root):
    entries = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for name in [""] + dirnames + filenames:
            path = base if name == "" else base / name
            info = os.lstat(path)
            rel = "." if name == "" else path.relative_to(root).as_posix()
            if path.is_dir():
                entries.append((rel, "dir", info.st_mode, info.st_mtime_ns))
            else:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                entries.append((
                    rel,
                    "file",
                    info.st_mode,
                    info.st_size,
                    info.st_mtime_ns,
                    digest,
                ))
    return sorted(entries)


def test_happy_path_ask_with_valid_approval_allowed(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    result = _evaluate(workspace)
    assert result["allowed"] is True
    assert result["reason"] == REASON_GATE_PASSED == "gate_passed_ready_for_s3b"
    assert [item["name"] for item in result["checks"]] == [
        "request",
        "session",
        "run_binding",
        "checkpoint_snapshot",
        "snapshot_reference",
        "descriptor",
        "session_run_binding",
        "permission",
        "approval",
        "consumption",
    ]
    assert all(item["passed"] for item in result["checks"])
    assert _check(result, "permission")["reason"] == "permission_ask"
    assert _check(result, "checkpoint_snapshot")["reason"] == "checkpoint_snapshot_match"
    assert _check(result, "consumption")["reason"] == "consumption_clear"
    assert result["subject_id"] == SUBJECT
    assert result["session_id"] == SESSION_ID
    assert result["run_id"] == RUN_ID
    assert result["approval_id"] == APPROVAL_ID
    assert result["snapshot"] == SNAP
    assert result["scope"] == SCOPE
    assert result["binding_record_digest"] == _line_digest(
        _binding_record(workspace),
    )
    assert result["descriptor_record_digest"] == _line_digest(
        _descriptor_record(workspace),
    )
    assert result["dispatch_request_id"] == run_intent.derive_dispatch_request_id(
        SCOPE,
        RUN_ID,
    )
    record = ApprovalStore(workspace).get(APPROVAL_ID)
    assert result["policy_digest"] == policy_digest(ASK_RULES) == record["policy_digest"]
    assert result["request_digest"] == record["request_digest"]
    assert result["execution_authorized"] is False
    assert result["dispatch_authorized"] is False
    assert result["execution_proof"] is False


def test_checkpoint_without_snapshot_is_rejected(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace, checkpoint_snapshot=None)
    result = _evaluate(workspace)
    _failed(result, "checkpoint_snapshot", "checkpoint_snapshot_missing")


def test_d2_deny_rules_denied(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(
        workspace,
        rules=DENY_RULES,
        create_approval=False,
    )
    result = _evaluate(workspace, _gate_request(rules=DENY_RULES))
    _failed(result, "permission", "permission_denied")
    assert result["checks"][-1]["name"] == "permission"


def test_d2_allow_rules_not_authorized(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(
        workspace,
        rules=ALLOW_RULES,
        create_approval=False,
    )
    result = _evaluate(workspace, _gate_request(rules=ALLOW_RULES))
    _failed(result, "permission", "permission_allow_not_authorized")
    assert result["checks"][-1]["name"] == "permission"


def test_d2_ask_without_approval_denied(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace, create_approval=False)
    result = _evaluate(workspace)
    _failed(result, "approval", "approval_not_found")


def test_d2_ask_pending_approval_denied(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace, decision=None)
    result = _evaluate(workspace)
    _failed(result, "approval", "approval_pending")


def test_d2_ask_denied_approval_denied(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace, decision="reject")
    result = _evaluate(workspace)
    _failed(result, "approval", "approval_denied")


def test_approval_expiry_boundary_denied_without_rewriting_record(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace, ttl_seconds=60)
    approvals_path = workspace / "permission-state" / "approvals.jsonl"
    before_bytes = approvals_path.read_bytes()
    before_info = os.stat(approvals_path)
    expires_at = T0 + timedelta(seconds=60)

    result = _evaluate(workspace, now=expires_at)
    _failed(result, "approval", "approval_expired")
    assert approvals_path.read_bytes() == before_bytes
    after_info = os.stat(approvals_path)
    assert (after_info.st_mtime_ns, after_info.st_size) == (
        before_info.st_mtime_ns,
        before_info.st_size,
    )
    record = ApprovalStore(workspace).get(APPROVAL_ID)
    assert record["status"] == "approved"
    assert record["deny_reason"] is None

    allowed = _evaluate(workspace, now=expires_at - timedelta(microseconds=1))
    assert allowed["allowed"] is True


def test_stored_pending_past_expiry_reports_expired(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace, decision=None, ttl_seconds=60)
    pending_now = T0 + timedelta(seconds=30)
    _failed(_evaluate(workspace, now=pending_now), "approval", "approval_pending")
    _failed(
        _evaluate(workspace, now=T0 + timedelta(seconds=60)),
        "approval",
        "approval_expired",
    )


def test_stored_denied_expire_reports_expired(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace, decision=None, ttl_seconds=60)
    store = ApprovalStore(workspace)
    expired = store.expire(APPROVAL_ID, now=T0 + timedelta(seconds=60))
    assert expired["status"] == "denied"
    assert expired["deny_reason"] == "expire"
    _failed(
        _evaluate(workspace, now=T0 + timedelta(seconds=90)),
        "approval",
        "approval_expired",
    )


def test_d2_ask_consumed_denied(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    consumption.AuthorizationCoordinator(workspace).authorize_and_begin(
        _gate_request(), now=T0 + timedelta(seconds=60),
    )
    result = _evaluate(workspace)
    _failed(result, "consumption", "approval_consumed")


def test_consumption_for_another_approval_does_not_block(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    _write_consumptions(
        workspace,
        _consumption_chain([APPROVAL2_ID], workspace=workspace,
                           dispatch_request_id="dreq-" + "1" * 64),
    )
    result = _evaluate(workspace)
    assert result["allowed"] is True


def test_policy_digest_change_invalidates_old_approval(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    changed_rules = [dict(ASK_RULES[0], order=7)]
    result = _evaluate(workspace, _gate_request(rules=changed_rules))
    _failed(result, "approval", "approval_policy_mismatch")
    assert result["policy_digest"] == policy_digest(changed_rules)
    assert result["policy_digest"] != policy_digest(ASK_RULES)


def test_request_digest_mismatch_denied(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    other_subject = _evaluate(workspace, _gate_request(subject_id="agent-2"))
    _failed(other_subject, "approval", "approval_request_mismatch")
    other_resource = _evaluate(
        workspace,
        _gate_request(resources=["workspace:src/b.txt"]),
    )
    _failed(other_resource, "approval", "approval_request_mismatch")
    action_ws = _make_workspace(tmp_path, "action-mismatch")
    _setup_environment(action_ws, rules=MIXED_ASK_RULES)
    other_action = _evaluate(
        action_ws,
        _gate_request(action="fs.write", rules=MIXED_ASK_RULES),
    )
    _failed(other_action, "approval", "approval_request_mismatch")


def test_self_approver_cannot_be_constructed_and_tamper_is_denied(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace, decision=None)
    store = ApprovalStore(workspace)
    with pytest.raises(permissions.PermissionInvalid):
        store.decide(
            APPROVAL_ID,
            approver_id=SUBJECT,
            decision="approve",
            policy_digest=policy_digest(ASK_RULES),
            now=T0 + timedelta(seconds=1),
        )
    # Approve legitimately, then tamper the decided record as self-approved.
    store.decide(
        APPROVAL_ID,
        approver_id=APPROVER,
        decision="approve",
        policy_digest=policy_digest(ASK_RULES),
        now=T0 + timedelta(seconds=1),
    )
    _rewrite_approvals(workspace, {"approver_id": SUBJECT})
    result = _evaluate(workspace)
    assert result["allowed"] is False
    assert result["reason"] in ("approval_corrupt", "approval_self_approved")


@pytest.mark.parametrize(
    ("approver_id", "reason"),
    [
        (" agent-1", "approval_approver_invalid"),  # leading/trailing whitespace
        ("ａｇｅｎｔ-1", "approval_self_approved"),  # fullwidth NFKC confusable
        ("human-reviewer ", "approval_approver_invalid"),  # trailing space
        (" human-reviewer", "approval_approver_invalid"),
    ],
)
def test_tampered_approver_whitespace_or_confusable_denied(
    tmp_path,
    approver_id,
    reason,
):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    _rewrite_approvals(workspace, {"approver_id": approver_id})
    result = _evaluate(workspace)
    assert result["allowed"] is False
    assert result["reason"] in (reason, "approval_corrupt")


def test_expired_approved_takes_precedence_over_policy_mismatch(tmp_path):
    workspace = _make_workspace(tmp_path, "expired-policy")
    _setup_environment(workspace)
    # Same ask decision on the requested resource, but a different rule set so
    # the approval's policy_digest no longer matches the current policy.
    other_rules = ASK_RULES + [
        {
            "id": "r-extra-allow",
            "action": "fs.write",
            "resource": "workspace:other.txt",
            "effect": "allow",
            "scope": "global",
            "order": 5,
        },
    ]
    mismatch = _evaluate(
        workspace, _gate_request(rules=other_rules), now=T0 + timedelta(seconds=60),
    )
    assert mismatch["allowed"] is False
    assert mismatch["reason"] == "approval_policy_mismatch"
    expired = _evaluate(
        workspace, _gate_request(rules=other_rules), now=T0 + timedelta(seconds=3600),
    )
    assert expired["allowed"] is False
    assert expired["reason"] == "approval_expired"


def test_explicit_null_policy_digest_is_invalid(tmp_path):
    workspace = _make_workspace(tmp_path, "null-policy")
    _setup_environment(workspace)
    result = _evaluate(workspace, _gate_request(policy_digest=None))
    assert result["allowed"] is False
    assert result["reason"] == "request_invalid"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("dispatch_request_id", "not-a-request-id"),
        ("dispatch_request_id", "dreq-" + "77" * 32),
        ("policy_digest", "sha256:" + "12" * 32),
        ("request_digest", "sha256:" + "34" * 32),
        ("binding_record_digest", "sha256:" + "56" * 32),
    ],
)
def test_consumption_record_contradicting_current_gate_is_inconsistent(tmp_path, field, value):
    workspace = _make_workspace(tmp_path, f"contradict-{field}")
    _setup_environment(workspace)
    raw = _consumption_chain([APPROVAL_ID], workspace=workspace, **{field: value})
    _write_consumptions(workspace, raw)
    result = _evaluate(workspace)
    _failed(result, "consumption", "consumption_inconsistent")


def test_invalid_dispatch_request_id_on_other_approval_is_inconsistent(tmp_path):
    workspace = _make_workspace(tmp_path, "other-bad-dreq")
    _setup_environment(workspace)
    raw = _consumption_chain(
        [APPROVAL2_ID], workspace=workspace, dispatch_request_id="not-a-request-id",
    )
    _write_consumptions(workspace, raw)
    result = _evaluate(workspace)
    _failed(result, "consumption", "consumption_inconsistent")


def test_expired_approved_takes_precedence_over_request_mismatch(tmp_path):
    workspace = _make_workspace(tmp_path, "expired-request")
    _setup_environment(workspace)
    other_resource = _gate_request(resources=["workspace:src/b.txt"])
    mismatch = _evaluate(workspace, other_resource, now=T0 + timedelta(seconds=60))
    assert mismatch["allowed"] is False
    assert mismatch["reason"] == "approval_request_mismatch"
    expired = _evaluate(workspace, other_resource, now=T0 + timedelta(seconds=3600))
    assert expired["allowed"] is False
    assert expired["reason"] == "approval_expired"


def test_session_missing_or_corrupt_denied(tmp_path):
    workspace = _make_workspace(tmp_path, "missing")
    _setup_environment(workspace)
    result = _evaluate(workspace, _gate_request(session_id=SESSION2_ID))
    _failed(result, "session", "session_not_found")

    corrupt_ws = _make_workspace(tmp_path, "corrupt")
    _setup_environment(corrupt_ws)
    sessions_path = corrupt_ws / "session-state" / "sessions.jsonl"
    sessions_path.write_bytes(sessions_path.read_bytes() + b"garbage\n")
    result = _evaluate(corrupt_ws)
    _failed(result, "session", "session_corrupt")


def test_checkpoint_missing_belongs_to_other_session_or_snapshot_mismatch(tmp_path):
    workspace = _make_workspace(tmp_path, "missing-chk")
    _setup_environment(workspace)
    result = _evaluate(workspace, _gate_request(checkpoint_id=CHECKPOINT2_ID))
    _failed(result, "session", "checkpoint_not_found")

    other_ws = _make_workspace(tmp_path, "other-session")
    _setup_environment(other_ws)
    sessions = SessionStore(other_ws, provenance="synthetic")
    sessions.create_session(SESSION2_ID)
    sessions.create_checkpoint(
        SESSION2_ID,
        CHECKPOINT2_ID,
        workspace_snapshot=SNAP,
    )
    result = _evaluate(other_ws, _gate_request(checkpoint_id=CHECKPOINT2_ID))
    _failed(result, "session", "checkpoint_session_mismatch")

    mismatch_ws = _make_workspace(tmp_path, "snap-mismatch")
    _setup_environment(mismatch_ws, checkpoint_snapshot=SNAP2)
    result = _evaluate(mismatch_ws)
    _failed(result, "checkpoint_snapshot", "checkpoint_snapshot_mismatch")


def test_binding_missing_corrupt_and_material_mismatch(tmp_path):
    missing_ws = _make_workspace(tmp_path, "no-run-state")
    sessions = SessionStore(missing_ws, provenance="synthetic")
    sessions.create_session(SESSION_ID)
    sessions.create_checkpoint(SESSION_ID, CHECKPOINT_ID, workspace_snapshot=SNAP)
    result = _evaluate(missing_ws)
    _failed(result, "run_binding", "binding_not_found")

    unknown_run_ws = _make_workspace(tmp_path, "unknown-run")
    _setup_environment(unknown_run_ws)
    result = _evaluate(unknown_run_ws, _gate_request(run_id="run-missing"))
    _failed(result, "run_binding", "binding_not_found")

    corrupt_ws = _make_workspace(tmp_path, "corrupt-binding")
    _setup_environment(corrupt_ws)
    bindings_path = corrupt_ws / "run-state" / "bindings.jsonl"
    bindings_path.write_bytes(b"not-canonical\n")
    result = _evaluate(corrupt_ws)
    _failed(result, "run_binding", "binding_corrupt")

    material_ws = _make_workspace(tmp_path, "material")
    _setup_environment(material_ws)
    full = {
        "snapshot": SNAP,
        "content_digest": CONTENT,
        "snapshot_committed": True,
    }
    result = _evaluate(
        material_ws,
        _gate_request(snapshot_material={**full, "snapshot": SNAP2}),
    )
    _failed(result, "run_binding", "binding_snapshot_mismatch")
    result = _evaluate(
        material_ws,
        _gate_request(snapshot_material={**full, "content_digest": CONTENT2}),
    )
    _failed(result, "run_binding", "binding_content_digest_mismatch")
    result = _evaluate(
        material_ws,
        _gate_request(snapshot_material={**full, "snapshot_committed": False}),
    )
    _failed(result, "run_binding", "binding_snapshot_not_committed")
    result = _evaluate(
        material_ws,
        _gate_request(snapshot_material={"snapshot": SNAP}),
    )
    _failed(result, "run_binding", "binding_material_incomplete")
    result = _evaluate(
        material_ws,
        _gate_request(snapshot_material={"snapshot": SNAP, "content_digest": CONTENT}),
    )
    _failed(result, "run_binding", "binding_material_incomplete")
    result = _evaluate(material_ws, _gate_request(snapshot_material={}))
    _failed(result, "run_binding", "binding_material_incomplete")
    request_without_material = _gate_request()
    del request_without_material["snapshot_material"]
    result = _evaluate(material_ws, request_without_material)
    _failed(result, "run_binding", "binding_material_missing")
    result = _evaluate(material_ws, _gate_request(snapshot_material=None))
    _failed(result, "run_binding", "binding_material_missing")
    for bad_material in (
        "bad",
        {**full, "snapshot": "sha256:bad"},
        {**full, "content_digest": "nope"},
        {**full, "snapshot_committed": "yes"},
        {**full, "unknown": SNAP},
    ):
        result = _evaluate(
            material_ws,
            _gate_request(snapshot_material=bad_material),
        )
        _failed(result, "run_binding", "binding_material_invalid")


def test_descriptor_missing_unavailable_and_binding_conflict(tmp_path):
    missing_ws = _make_workspace(tmp_path, "no-descriptor")
    _setup_environment(
        missing_ws,
        create_descriptor=False,
        create_approval=False,
    )
    result = _evaluate(missing_ws)
    _failed(result, "descriptor", "descriptor_not_found")

    unavailable_ws = _make_workspace(tmp_path, "unavailable-descriptor")
    _setup_environment(
        unavailable_ws,
        create_approval=False,
        descriptor_overrides={
            "config_ref": {"kind": "mutable", "reference": "latest"},
        },
    )
    result = _evaluate(unavailable_ws)
    _failed(result, "descriptor", "descriptor_unavailable")

    conflict_ws = _make_workspace(tmp_path, "conflict-descriptor")
    _setup_environment(conflict_ws)
    bindings_path = conflict_ws / "run-state" / "bindings.jsonl"
    binding = json.loads(bindings_path.read_bytes().splitlines()[0])
    binding["provenance"] = "rewritten"
    bindings_path.write_bytes(canonical_json_bytes(binding) + b"\n")
    result = _evaluate(conflict_ws)
    _failed(result, "descriptor", "descriptor_binding_mismatch")


def test_descriptor_corrupt_and_indeterminate_denied(tmp_path, monkeypatch):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    descriptors_path = workspace / "run-state" / "descriptors.jsonl"
    descriptors_path.write_bytes(descriptors_path.read_bytes() + b"garbage\n")
    result = _evaluate(workspace)
    _failed(result, "descriptor", "descriptor_corrupt")

    other = _make_workspace(tmp_path, "indeterminate")
    _setup_environment(other)

    def fake_evaluate(self, run_id):
        return {
            "run_id": run_id,
            "input_status": "indeterminate",
            "issues": [{"category": "store", "reason_code": "FUTURE_INDETERMINATE"}],
            "descriptor": None,
            "execution_authorized": False,
            "dispatch_authorized": False,
            "execution_proof": False,
        }

    monkeypatch.setattr(
        authorization_gate.run_descriptor.ExecutionDescriptorStore,
        "evaluate",
        fake_evaluate,
    )
    result = _evaluate(other)
    _failed(result, "descriptor", "descriptor_indeterminate")


def test_run_ref_mismatch_and_match(tmp_path):
    workspace = _make_workspace(tmp_path, "run-ref-match")
    _setup_environment(workspace, run_ref="ref-1")
    allowed = _evaluate(workspace, _gate_request(run_ref="ref-1"))
    assert allowed["allowed"] is True
    mismatch = _evaluate(workspace, _gate_request(run_ref="ref-2"))
    _failed(mismatch, "approval", "approval_request_mismatch")
    missing = _evaluate(workspace, _gate_request(run_ref=None))
    _failed(missing, "approval", "approval_request_mismatch")


def test_request_policy_digest_is_optional_assertion(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    matching = _evaluate(
        workspace,
        _gate_request(policy_digest=policy_digest(ASK_RULES)),
    )
    assert matching["allowed"] is True
    mismatch = _evaluate(
        workspace,
        _gate_request(policy_digest=policy_digest(DENY_RULES)),
    )
    _failed(mismatch, "permission", "policy_digest_mismatch")
    assert mismatch["policy_digest"] == policy_digest(ASK_RULES)
    invalid = _evaluate(workspace, _gate_request(policy_digest="sha256:bad"))
    _failed(invalid, "request", "request_invalid")


@pytest.mark.parametrize(
    "variant",
    [
        "truncated",
        "bad_json",
        "bad_field",
        "missing_binding_digest",
        "bad_binding_digest",
        "broken_chain",
        "duplicate_approval",
    ],
)
def test_corrupt_or_ambiguous_consumption_ledger_is_inconsistent(tmp_path, variant):
    workspace = _make_workspace(tmp_path, f"consumption-{variant}")
    _setup_environment(workspace)
    base = _consumption_chain([APPROVAL_ID], workspace=workspace)
    if variant == "truncated":
        raw = base[:-1]
    elif variant == "bad_json":
        raw = b"not-json\n"
    elif variant == "bad_field":
        record = json.loads(base.splitlines()[0])
        record["format"] = "molt.approval-consumption/0"
        raw = canonical_json_bytes(record) + b"\n"
    elif variant == "missing_binding_digest":
        record = json.loads(base.splitlines()[0])
        del record["binding_record_digest"]
        record["prev"] = None
        raw = canonical_json_bytes(record) + b"\n"
    elif variant == "bad_binding_digest":
        record = json.loads(base.splitlines()[0])
        record["binding_record_digest"] = "sha256:bad"
        record["prev"] = None
        raw = canonical_json_bytes(record) + b"\n"
    elif variant == "broken_chain":
        record = json.loads(base.splitlines()[0])
        record["prev"] = "0" * 64
        raw = canonical_json_bytes(record) + b"\n"
    else:
        raw = _consumption_chain([APPROVAL_ID, APPROVAL_ID], workspace=workspace)
    _write_consumptions(workspace, raw)
    result = _evaluate(workspace)
    _failed(result, "consumption", "consumption_inconsistent")


def test_request_invalid_fields_unknown_and_embedded_now(tmp_path):
    workspace = _make_workspace(tmp_path)
    base = _gate_request()
    cases = []
    for field in ("subject_id", "session_id", "checkpoint_id", "run_id",
                  "action", "resources", "approval_id", "rules"):
        body = dict(base)
        del body[field]
        cases.append(body)
    cases.extend([
        {**base, "unknown_field": 1},
        {**base, "now": T0.isoformat()},
        {**base, "policy_digest": "sha256:bad"},
        {**base, "action": "proc.exec"},
        {**base, "resources": []},
        {**base, "resources": ["workspace:../escape"]},
        {**base, "resources": ["workspace:/absolute"]},
        {**base, "resources": ["workspace:src/a.txt", "workspace:./src/a.txt"]},
        {**base, "rules": "not-a-list"},
        {**base, "checkpoint_id": 7},
        {**base, "run_ref": 7},
        {**base, "subject_id": "   "},
        {**base, "subject_id": " agent-1"},
        {**base, "subject_id": "agent-1 "},
        {**base, "run_id": " run-1"},
    ])
    for request in cases:
        result = evaluate(request, workspace=workspace, now=T0)
        _failed(result, "request", "request_invalid")
        assert result["checks"] == [{
            "name": "request",
            "passed": False,
            "reason": "request_invalid",
        }]
        assert result["subject_id"] is None
        assert result["policy_digest"] is None
    for bad_request in ([], "request", None):
        result = evaluate(bad_request, workspace=workspace, now=T0)
        _failed(result, "request", "request_invalid")


def test_trusted_now_and_workspace_arguments_raise_gate_invalid(tmp_path):
    signature = inspect.signature(evaluate)
    now_param = signature.parameters["now"]
    assert now_param.default is inspect.Parameter.empty
    assert now_param.kind is inspect.Parameter.KEYWORD_ONLY
    workspace = _make_workspace(tmp_path)
    with pytest.raises(GateInvalid):
        evaluate(_gate_request(), workspace=workspace, now=None)
    with pytest.raises(GateInvalid):
        evaluate(_gate_request(), workspace=workspace, now=T0.replace(tzinfo=None))
    with pytest.raises(GateInvalid):
        evaluate(_gate_request(), workspace=workspace, now=T0.isoformat())
    with pytest.raises(GateInvalid):
        evaluate(_gate_request(), workspace="relative/workspace", now=T0)
    missing_workspace = tmp_path / "absent-workspace"
    result = evaluate(_gate_request(), workspace=missing_workspace, now=T0)
    assert result["allowed"] is False
    assert result["reason"] == "session_corrupt"


@pytest.mark.parametrize(
    ("path_rel", "check_name", "reason"),
    [
        ("session-state/sessions.jsonl", "session", "session_busy"),
        ("run-state/bindings.jsonl", "run_binding", "binding_busy"),
        ("run-state/descriptors.jsonl", "descriptor", "descriptor_busy"),
        ("permission-state/approvals.jsonl", "approval", "approval_busy"),
        (
            "run-state/session-bindings.jsonl",
            "session_run_binding",
            "session_run_binding_busy",
        ),
        ("permission-state/consumptions.jsonl", "consumption", "consumption_busy"),
    ],
)
def test_sidecar_lock_busy_paths(tmp_path, path_rel, check_name, reason):
    workspace = _make_workspace(tmp_path, f"busy-{reason}")
    _setup_environment(workspace)
    if path_rel.endswith("consumptions.jsonl"):
        _write_consumptions(workspace, b"")
    path = workspace / path_rel
    before = _tree_snapshot(workspace)
    with _locked_path(path):
        result = _evaluate(workspace)
    _failed(result, check_name, reason)
    assert _tree_snapshot(workspace) == before


def test_sidecar_symlink_permission_and_nlink_rejections(tmp_path):
    # Symlinked sidecar directory.
    for state_name, reason in (
        ("session-state", "session_corrupt"),
        ("run-state", "binding_corrupt"),
        ("permission-state", "approval_corrupt"),
    ):
        workspace = _make_workspace(tmp_path, f"dir-symlink-{state_name}")
        _setup_environment(workspace)
        outside = tmp_path / f"outside-{state_name}"
        outside.mkdir(mode=0o700)
        sidecar = workspace / state_name
        sidecar.rename(workspace / f"{state_name}-real")
        sidecar.symlink_to(outside, target_is_directory=True)
        result = _evaluate(workspace)
        assert result["allowed"] is False
        assert result["reason"] == reason

    # Wrong file permissions and hardlink (nlink > 1).
    safety_cases = [
        ("session-state/sessions.jsonl", "session_corrupt"),
        ("run-state/bindings.jsonl", "binding_corrupt"),
        ("permission-state/approvals.jsonl", "approval_corrupt"),
    ]
    for rel, reason in safety_cases:
        workspace = _make_workspace(tmp_path, f"perm-{rel.replace('/', '-')}")
        _setup_environment(workspace)
        path = workspace / rel
        path.chmod(0o644)
        result = _evaluate(workspace)
        assert result["allowed"] is False
        assert result["reason"] == reason

        other = _make_workspace(tmp_path, f"nlink-{rel.replace('/', '-')}")
        _setup_environment(other)
        path = other / rel
        os.link(path, other / "alias.jsonl")
        result = _evaluate(other)
        assert result["allowed"] is False
        assert result["reason"] == reason

    # Consumption ledger unsafe entries fail closed as consumption_inconsistent.
    for mode in ("symlink", "perm", "nlink"):
        workspace = _make_workspace(tmp_path, f"consumption-{mode}")
        _setup_environment(workspace)
        path = _write_consumptions(workspace, b"")
        if mode == "symlink":
            outside = tmp_path / f"outside-consumptions-{mode}"
            outside.write_bytes(b"")
            outside.chmod(0o600)
            path.unlink()
            path.symlink_to(outside)
        elif mode == "perm":
            path.chmod(0o644)
        else:
            os.link(path, workspace / "alias-consumptions.jsonl")
        result = _evaluate(workspace)
        _failed(result, "consumption", "consumption_inconsistent")


def test_non_utc_timezone_aware_now_is_normalized(tmp_path):
    workspace = _make_workspace(tmp_path, "tz-ok")
    _setup_environment(workspace)
    plus_eight = timezone(timedelta(hours=8))
    allowed = _evaluate(
        workspace,
        now=datetime(2026, 12, 31, 20, 1, 0, tzinfo=plus_eight),
    )
    assert allowed["allowed"] is True

    expiring = _make_workspace(tmp_path, "tz-expired")
    _setup_environment(expiring, ttl_seconds=60)
    boundary = _evaluate(
        expiring,
        now=datetime(2026, 12, 31, 20, 1, 0, tzinfo=plus_eight),
    )
    _failed(boundary, "approval", "approval_expired")


def test_multiple_failure_paths_are_zero_write(tmp_path):
    scenarios = [
        (
            "request",
            lambda ws: _gate_request(unknown_field=1),
            T0 + timedelta(seconds=60),
            "request_invalid",
        ),
        (
            "permission",
            lambda ws: _gate_request(rules=DENY_RULES),
            T0 + timedelta(seconds=60),
            "permission_denied",
        ),
        (
            "pending",
            lambda ws: _gate_request(),
            T0 + timedelta(seconds=60),
            "approval_pending",
        ),
        (
            "expired",
            lambda ws: _gate_request(),
            T0 + timedelta(seconds=60),
            "approval_expired",
        ),
    ]
    for index, (name, _request, now, reason) in enumerate(scenarios):
        workspace = _make_workspace(tmp_path, f"fail-{index}-{name}")
        if name == "permission":
            _setup_environment(workspace, rules=DENY_RULES, create_approval=False)
        elif name == "pending":
            _setup_environment(workspace, decision=None)
        elif name == "expired":
            _setup_environment(workspace, ttl_seconds=60)
        else:
            _setup_environment(workspace)
        before = _tree_snapshot(workspace)
        request = _request(workspace)
        result = _evaluate(workspace, request, now=now)
        assert result["allowed"] is False
        assert result["reason"] == reason
        assert _tree_snapshot(workspace) == before

    # Corrupt consumption ledger and descriptor corruption are also zero-write.
    for name, corrupt in (
        ("consumption", lambda ws: _write_consumptions(ws, b"garbage\n")),
        (
            "descriptor",
            lambda ws: (
                ws / "run-state" / "descriptors.jsonl"
            ).write_bytes(b"garbage\n"),
        ),
    ):
        workspace = _make_workspace(tmp_path, f"fail-corrupt-{name}")
        _setup_environment(workspace)
        corrupt(workspace)
        before = _tree_snapshot(workspace)
        result = _evaluate(workspace)
        assert result["allowed"] is False
        assert _tree_snapshot(workspace) == before

    # Locked (busy) state is also zero-write.
    workspace = _make_workspace(tmp_path, "fail-busy")
    _setup_environment(workspace)
    before = _tree_snapshot(workspace)
    with _locked_path(workspace / "permission-state" / "approvals.jsonl"):
        result = _evaluate(workspace)
    _failed(result, "approval", "approval_busy")
    assert _tree_snapshot(workspace) == before


def test_gate_is_zero_write_and_does_not_create_sidecars(tmp_path):
    workspace = _make_workspace(tmp_path, "happy")
    _setup_environment(workspace)
    before = _tree_snapshot(workspace)
    assert _evaluate(workspace)["allowed"] is True
    assert _tree_snapshot(workspace) == before

    expires_at = T0 + timedelta(seconds=3600)
    assert _evaluate(workspace, now=expires_at)["reason"] == "approval_expired"
    assert _tree_snapshot(workspace) == before

    empty = _make_workspace(tmp_path, "empty")
    empty_before = _tree_snapshot(empty)
    result = _evaluate(empty)
    assert result["allowed"] is False
    assert result["reason"] == "session_not_found"
    assert _tree_snapshot(empty) == empty_before


def test_authorization_gate_module_imports_and_write_calls_are_restricted():
    source = Path(authorization_gate.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            module = node.module or ""
            imported.add(module)
            if module == "molt":
                for alias in node.names:
                    if alias.name != "*":
                        imported.add(f"molt.{alias.name}")
    assert imported
    forbidden_names = {
        "subprocess", "socket", "http", "urllib", "requests", "asyncio", "ssl",
        "ftplib", "molt.kernel_client", "molt.versioning", "molt.project_cli",
        "molt.cli",
    }
    for name in imported:
        assert name not in forbidden_names
        assert not name.startswith(("adapters", "molt.adapter"))
    allowed_molt = {
        "molt",
        "molt.consumption",
        "molt.core.hash",
        "molt.permissions",
        "molt.run_binding",
        "molt.run_descriptor",
        "molt.run_intent",
        "molt.run_reference",
        "molt.session_run",
        "molt.session_state",
    }
    molt_imports = {
        name for name in imported if name == "molt" or name.startswith("molt.")
    }
    assert molt_imports <= allowed_molt
    roots = {name.split(".", 1)[0] for name in imported}
    assert roots <= (set(sys.stdlib_module_names) | {"molt"})
    write_attrs = {
        "write", "write_bytes", "write_text", "pwrite", "writev",
        "mkdir", "makedirs", "remove", "removedirs", "rmdir", "unlink",
        "rename", "replace", "truncate", "ftruncate", "fchmod", "chmod",
        "fsync", "utime", "lutimes", "touch", "symlink", "symlink_to",
        "link", "hardlink_to",
    }
    forbidden_open_flags = {
        "O_WRONLY", "O_RDWR", "O_CREAT", "O_APPEND", "O_TRUNC", "O_EXCL",
        "O_TMPFILE",
    }
    module_constants: dict[str, ast.expr] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            module_constants[node.targets[0].id] = node.value

    def resolve_flags(expr, seen=()):
        if isinstance(expr, ast.Attribute):
            return {expr.attr}
        if isinstance(expr, ast.Name):
            assert expr.id in module_constants, expr.id
            assert expr.id not in seen, expr.id
            return resolve_flags(module_constants[expr.id], (*seen, expr.id))
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.BitOr):
            return resolve_flags(expr.left, seen) | resolve_flags(expr.right, seen)
        if isinstance(expr, ast.Constant) and isinstance(expr.value, int):
            return set()
        raise AssertionError(ast.dump(expr))

    open_calls = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            assert attr not in write_attrs, attr
            if attr == "open":
                assert isinstance(node.func.value, ast.Name)
                assert node.func.value.id == "os", attr
                flags_expr = (
                    node.args[1]
                    if len(node.args) > 1
                    else next(
                        kw.value for kw in node.keywords if kw.arg == "flags"
                    )
                )
                flags = resolve_flags(flags_expr)
                assert not (flags & forbidden_open_flags), flags
                assert flags <= {
                    "O_RDONLY", "O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK",
                }, flags
                open_calls += 1
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"open", "exec", "eval", "compile", "__import__"}
        if isinstance(node, ast.Attribute):
            assert node.attr not in forbidden_open_flags, node.attr
    assert open_calls > 0


def _session_binding_path(workspace):
    return workspace / "run-state" / "session-bindings.jsonl"


def _rewrite_session_binding(workspace, mutate):
    path = _session_binding_path(workspace)
    lines = path.read_bytes().splitlines()
    record = json.loads(lines[0])
    mutate(record)
    path.write_bytes(canonical_json_bytes(record) + b"\n")


def test_session_run_binding_missing_corrupt_and_mismatch(tmp_path):
    workspace = _make_workspace(tmp_path, "no-session-binding")
    _setup_environment(workspace)
    _session_binding_path(workspace).unlink()
    _failed(
        _evaluate(workspace),
        "session_run_binding",
        "session_run_binding_missing",
    )

    corrupt_ws = _make_workspace(tmp_path, "corrupt-session-binding")
    _setup_environment(corrupt_ws)
    _session_binding_path(corrupt_ws).write_bytes(b"not-canonical\n")
    result = _evaluate(corrupt_ws)
    _failed(result, "session_run_binding", "session_run_binding_corrupt")

    for index, (field, value) in enumerate((
        ("session_id", SESSION2_ID),
        ("checkpoint_id", CHECKPOINT2_ID),
        ("run_id", "run-2"),
        ("scope", "sha256:" + "bb" * 32),
        ("snapshot", SNAP2),
        ("content_digest", CONTENT2),
        ("binding_record_digest", "sha256:" + "77" * 32),
        ("descriptor_record_digest", "sha256:" + "88" * 32),
    )):
        mismatch_ws = _make_workspace(tmp_path, f"mismatch-binding-{index}")
        _setup_environment(mismatch_ws)
        _rewrite_session_binding(
            mismatch_ws, lambda record, f=field, v=value: record.__setitem__(f, v),
        )
        result = _evaluate(mismatch_ws)
        assert result["allowed"] is False
        assert result["checks"][-1]["name"] == "session_run_binding"
        assert result["checks"][-1]["reason"] in (
            "session_run_binding_mismatch",
            "session_run_binding_corrupt",
            "session_run_binding_missing",
        )


def test_v1_approval_is_queryable_but_not_executable(tmp_path):
    workspace = _make_workspace(tmp_path, "v1-approval")
    _setup_environment(workspace)
    path = workspace / "permission-state" / "approvals.jsonl"
    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    for record in records:
        record.pop("execution_object_digest", None)
        record["format"] = permissions.APPROVAL_FORMAT_V1
    raw = b""
    prev = None
    for seq, record in enumerate(records, 1):
        record["seq"] = seq
        record["prev"] = prev
        line = canonical_json_bytes(record) + b"\n"
        raw += line
        prev = sha256_bytes(line)
    path.write_bytes(raw)
    view = ApprovalStore(workspace).get(APPROVAL_ID)
    assert view["format"] == permissions.APPROVAL_FORMAT_V1
    assert view["record_version"] == "1"
    assert view["execution_eligible"] is False
    result = _evaluate(workspace)
    _failed(result, "approval", "approval_version_not_executable")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("execution_object_digest", "sha256:" + "99" * 32),
        ("execution_object_digest", "sha256:bad"),
    ],
)
def test_approval_execution_object_digest_mismatch_or_corrupt(
    tmp_path, field, value,
):
    workspace = _make_workspace(tmp_path, f"eod-{value[-4:]}")
    _setup_environment(workspace)
    _rewrite_approval_pair(workspace, lambda record: record.update({field: value}))
    result = _evaluate(workspace)
    assert result["allowed"] is False
    assert result["reason"] in (
        "approval_corrupt", "execution_object_mismatch",
    )


def test_execution_object_mismatch_when_materials_change(tmp_path):
    # Changing request-level material that is not itself rejected earlier
    # must still fail the recomputed execution object digest comparison.
    workspace = _make_workspace(tmp_path, "eod-mismatch")
    _setup_environment(workspace)
    _rewrite_approval_pair(
        workspace,
        lambda record: record.update({
            "execution_object_digest": "sha256:" + "99" * 32,
        }),
    )
    _failed(_evaluate(workspace), "approval", "execution_object_mismatch")


def test_consumption_ledger_integrity_states_fail_closed(tmp_path):
    # Uninitialized: no anchor and no ledger.
    ws_uninit = _make_workspace(tmp_path, "consumption-uninit")
    _setup_environment(ws_uninit)
    ledger = ws_uninit / "permission-state" / "consumptions.jsonl"
    anchor = ws_uninit / "permission-state" / "consumption-anchor.json"
    ledger.unlink()
    anchor.unlink()
    _failed(_evaluate(ws_uninit), "consumption", "consumption_uninitialized")

    # Anchor exists but ledger missing -> history lost.
    ws_lost = _make_workspace(tmp_path, "consumption-lost")
    _setup_environment(ws_lost)
    (ws_lost / "permission-state" / "consumptions.jsonl").unlink()
    _failed(_evaluate(ws_lost), "consumption", "consumption_history_lost")

    # Ledger exists but anchor missing -> inconsistent.
    ws_inconsistent = _make_workspace(tmp_path, "consumption-noanchor")
    _setup_environment(ws_inconsistent)
    (ws_inconsistent / "permission-state" / "consumption-anchor.json").unlink()
    _failed(
        _evaluate(ws_inconsistent),
        "consumption",
        "consumption_inconsistent",
    )

    # Complete tail record deletion is detected by the anchor.
    ws_tail = _make_workspace(tmp_path, "consumption-tail")
    _setup_environment(ws_tail)
    raw = _consumption_chain([APPROVAL2_ID], workspace=ws_tail)
    _write_consumptions(ws_tail, raw)
    ledger_path = ws_tail / "permission-state" / "consumptions.jsonl"
    ledger_path.write_bytes(b"")
    _failed(_evaluate(ws_tail), "consumption", "consumption_history_lost")

    # Tampering the first prev (genesis link) is inconsistent.
    ws_genesis = _make_workspace(tmp_path, "consumption-genesis")
    _setup_environment(ws_genesis)
    raw = _consumption_chain([APPROVAL2_ID], workspace=ws_genesis)
    record = json.loads(raw.splitlines()[0])
    record["prev"] = "0" * 64
    tampered = canonical_json_bytes(record) + b"\n"
    _write_consumptions(ws_genesis, tampered)
    _failed(
        _evaluate(ws_genesis),
        "consumption",
        "consumption_inconsistent",
    )


def test_different_approval_cannot_reopen_same_dispatch(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    _write_consumptions(workspace, _consumption_chain([APPROVAL2_ID], workspace=workspace))
    _failed(_evaluate(workspace), "consumption", "authorization_inconsistent")


def test_consumption_without_intent_cannot_pass_cross_file_check(tmp_path):
    workspace = _make_workspace(tmp_path)
    _setup_environment(workspace)
    _write_consumptions(workspace, _consumption_chain([APPROVAL_ID], workspace=workspace))
    _failed(_evaluate(workspace), "consumption", "authorization_inconsistent")
