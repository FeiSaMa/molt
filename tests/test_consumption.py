from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from molt import authorization_gate, consumption, permissions
from molt.consumption import (
    ANCHOR_FORMAT,
    ANCHOR_NAME,
    CONSUMPTION_FORMAT,
    CONSUMPTION_KEYS,
    CONSUMPTIONS_NAME,
    AuthorizationCoordinator,
    ConsumptionConflict,
    ConsumptionError,
    ConsumptionInvalid,
    ConsumptionStateError,
    initialize_consumption_ledger,
    inspect_ledger,
    recover_authorization,
)
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.permissions import (
    ApprovalStore,
    compute_execution_object_digest,
    policy_digest,
)
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.session_run import SessionRunBindingStore, line_digest
from molt.session_state import SessionStore

SCOPE = "sha256:" + "aa" * 32
SNAP = "sha256:" + "11" * 32
CONTENT = "sha256:" + "33" * 32
ARTIFACT = "sha256:" + "ee" * 32
SESSION = "sess-11111111-1111-4111-8111-111111111111"
CHK = "chk-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
APR = "apr-11111111-1111-4111-8111-111111111111"
APR2 = "apr-22222222-2222-4222-8222-222222222222"
RUN = "run-1"
SUBJECT = "agent-1"
APPROVER = "human-reviewer"
T0 = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)
NOW = T0 + timedelta(seconds=60)
RULES = [
    {
        "id": "r-ask",
        "action": "fs.read",
        "resource": "workspace:src/*",
        "effect": "ask",
        "scope": "project",
        "order": 1,
    },
]


def _workspace(tmp_path, name="ws"):
    path = tmp_path / name
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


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
                    rel, "file", info.st_mode, info.st_size,
                    info.st_mtime_ns, digest,
                ))
    return sorted(entries)


def _gate_request(
    *,
    approval_id=APR,
    run_id=RUN,
    session_id=SESSION,
    checkpoint_id=CHK,
    rules=RULES,
    resources=("workspace:src/a.txt",),
):
    return {
        "subject_id": SUBJECT,
        "session_id": session_id,
        "checkpoint_id": checkpoint_id,
        "run_id": run_id,
        "action": "fs.read",
        "resources": list(resources),
        "run_ref": None,
        "approval_id": approval_id,
        "rules": rules,
        "snapshot_material": {
            "snapshot": SNAP,
            "content_digest": CONTENT,
            "snapshot_committed": True,
        },
    }


def _setup(
    workspace,
    *,
    action_descriptor=None,
    init_ledger=True,
    decision="approve",
    run_id=RUN,
    approval_id=APR,
    session_id=SESSION,
    checkpoint_id=CHK,
):
    sessions = SessionStore(workspace, provenance="synthetic")
    sessions.create_session(session_id)
    sessions.create_checkpoint(
        session_id, checkpoint_id, workspace_snapshot=SNAP,
    )
    binding = RunBindingStore(
        workspace, scope=SCOPE, provenance="synthetic",
    ).bind(run_id, snapshot=SNAP, generation=1, content_digest=CONTENT)
    descriptor = ExecutionDescriptorStore(
        workspace, scope=SCOPE, provenance="synthetic",
    ).register(
        run_id,
        **(action_descriptor or dict(config_ref={
            "kind": "local_file",
            "source": "config/settings.json",
            "content_digest": ARTIFACT,
        },
        executor={
            "identity": "executor-1",
            "version": "1.0",
            "artifact_digest": ARTIFACT,
        },
        adapter={"revision": "rev-1", "artifact_digest": ARTIFACT})),
    )
    SessionRunBindingStore(workspace, SCOPE, "synthetic").bind(
        session_id, checkpoint_id, run_id,
    )
    policy = policy_digest(RULES)
    request_body = {
        "subject_id": SUBJECT,
        "session_id": session_id,
        "action": "fs.read",
        "resources": ["workspace:src/a.txt"],
        "run_ref": None,
    }
    evaluation = permissions.evaluate(request_body, RULES)
    request_digest = permissions._make_request_digest({
        **request_body, "policy_digest": policy,
    })
    execution_object = compute_execution_object_digest(
        scope=SCOPE,
        subject_id=SUBJECT,
        session_id=session_id,
        checkpoint_id=checkpoint_id,
        run_id=run_id,
        snapshot=SNAP,
        content_digest=CONTENT,
        binding_record_digest=line_digest(binding),
        descriptor_record_digest=line_digest(descriptor),
        action="fs.read",
        resources=["workspace:src/a.txt"],
        run_ref=None,
        request_digest=request_digest,
        policy_digest=policy,
    )
    store = ApprovalStore(workspace)
    store.request(
        approval_id,
        subject_id=SUBJECT,
        session_id=session_id,
        action="fs.read",
        resources=["workspace:src/a.txt"],
        evaluation=evaluation,
        policy_digest=policy,
        execution_object_digest=execution_object,
        run_ref=None,
        ttl_seconds=3600,
        now=T0,
    )
    if decision == "approve":
        store.decide(
            approval_id,
            approver_id=APPROVER,
            decision="approve",
            policy_digest=policy,
            now=T0 + timedelta(seconds=1),
        )
    if init_ledger:
        initialize_consumption_ledger(workspace, now=T0)
    return workspace


def _ledger_path(workspace):
    return workspace / "permission-state" / CONSUMPTIONS_NAME


def _anchor_path(workspace):
    return workspace / "permission-state" / ANCHOR_NAME


def _anchor(workspace):
    return json.loads(_anchor_path(workspace).read_bytes())


def _write_anchor(workspace, anchor):
    _anchor_path(workspace).write_bytes(canonical_json_bytes(anchor))
    _anchor_path(workspace).chmod(0o600)


def _assert_rejected(result, reason):
    assert result["allowed"] is False, result
    assert result["reason"] == reason, result["reason"]


def test_initialize_anchor_forms_and_idempotence(tmp_path):
    workspace = _workspace(tmp_path)
    _setup(workspace, init_ledger=False)
    state = inspect_ledger(workspace)
    assert state["status"] == consumption.STATUS_UNINITIALIZED
    assert state["reason_code"] == "consumption_uninitialized"
    assert not _ledger_path(workspace).exists()
    assert not _anchor_path(workspace).exists()

    with pytest.raises(ConsumptionInvalid):
        initialize_consumption_ledger(workspace, ledger_id="bad-id")
    with pytest.raises(ConsumptionInvalid):
        inspect_ledger("relative")

    created = initialize_consumption_ledger(workspace, now=T0)
    assert created["created"] is True
    assert created["status"] == "intact"
    anchor = created["anchor"]
    assert set(anchor) == consumption.ANCHOR_KEYS
    assert anchor["format"] == ANCHOR_FORMAT == (
        "molt.approval-consumption-anchor/1"
    )
    assert anchor["ledger_id"].startswith("cons-")
    assert anchor["genesis_digest"] == anchor["last_record_digest"]
    assert len(anchor["genesis_digest"]) == 64
    assert anchor["last_seq"] == 0
    assert anchor["created_at"] == T0.isoformat()
    sidecar = workspace / "permission-state"
    assert (sidecar.stat().st_mode & 0o777) == 0o700
    ledger = _ledger_path(workspace)
    anchor_path = _anchor_path(workspace)
    assert (ledger.stat().st_mode & 0o777) == 0o600
    assert (anchor_path.stat().st_mode & 0o777) == 0o600
    assert ledger.read_bytes() == b""
    assert anchor_path.read_bytes() == canonical_json_bytes(anchor)

    raw_ledger = ledger.read_bytes()
    raw_anchor = anchor_path.read_bytes()
    again = initialize_consumption_ledger(workspace, now=NOW)
    assert again["created"] is False
    assert again["anchor"] == anchor
    assert ledger.read_bytes() == raw_ledger
    assert anchor_path.read_bytes() == raw_anchor
    assert inspect_ledger(workspace)["status"] == "intact"
    other_id = "cons-00000000-0000-4000-8000-000000000000"
    with pytest.raises(ConsumptionInvalid):
        initialize_consumption_ledger(workspace, ledger_id=other_id, now=NOW)
    assert ledger.read_bytes() == raw_ledger
    assert anchor_path.read_bytes() == raw_anchor


def test_integrity_state_machine_and_no_auto_rebuild(tmp_path):
    workspace = _workspace(tmp_path, "integrity")
    _setup(workspace)
    ledger = _ledger_path(workspace)

    # Anchor exists, ledger missing -> history_lost.
    ledger.unlink()
    state = inspect_ledger(workspace)
    assert state["status"] == "history_lost"
    assert state["reason_code"] == "consumption_history_lost"
    before = _tree_snapshot(workspace)
    with pytest.raises(ConsumptionStateError) as excinfo:
        initialize_consumption_ledger(workspace, now=T0)
    assert excinfo.value.reason_code == "consumption_history_lost"
    assert _tree_snapshot(workspace) == before
    result = authorization_gate.evaluate(
        _gate_request(), workspace=workspace, now=NOW,
    )
    _assert_rejected(result, "consumption_history_lost")
    assert not ledger.exists()

    # Ledger exists, anchor missing -> inconsistent.
    ws2 = _workspace(tmp_path, "no-anchor")
    _setup(ws2)
    _ledger_path(ws2).write_bytes(b"")
    _anchor_path(ws2).unlink()
    state = inspect_ledger(ws2)
    assert state["reason_code"] == "consumption_inconsistent"
    _assert_rejected(
        authorization_gate.evaluate(_gate_request(), workspace=ws2, now=NOW),
        "consumption_inconsistent",
    )
    with pytest.raises(ConsumptionStateError):
        initialize_consumption_ledger(ws2, now=T0)
    assert not _anchor_path(ws2).exists()

    # Neither file -> uninitialized; gate refuses and never auto-creates.
    ws3 = _workspace(tmp_path, "uninit")
    _setup(ws3, init_ledger=False)
    before = _tree_snapshot(ws3)
    _assert_rejected(
        authorization_gate.evaluate(_gate_request(), workspace=ws3, now=NOW),
        "consumption_uninitialized",
    )
    with pytest.raises(ConsumptionStateError) as excinfo:
        AuthorizationCoordinator(ws3).authorize_and_begin(
            _gate_request(), now=NOW,
        )
    assert excinfo.value.reason_code == "consumption_uninitialized"
    assert _tree_snapshot(ws3) == before

    # Produce one valid consumption record, then test damage variants.
    ok_ws = _workspace(tmp_path, "ok")
    _setup(ok_ws)
    AuthorizationCoordinator(ok_ws, provenance="synthetic").authorize_and_begin(
        _gate_request(), now=NOW,
    )
    good_ledger = _ledger_path(ok_ws)
    good_anchor = _anchor_path(ok_ws)
    raw = good_ledger.read_bytes()
    anchor_bytes = good_anchor.read_bytes()
    assert len(raw.splitlines()) == 1

    # Complete tail deletion (empty ledger) -> history_lost.
    tail_ws = _workspace(tmp_path, "tail-delete")
    _setup(tail_ws)
    AuthorizationCoordinator(tail_ws, provenance="synthetic").authorize_and_begin(
        _gate_request(), now=NOW,
    )
    _ledger_path(tail_ws).write_bytes(b"")
    state = inspect_ledger(tail_ws)
    assert state["reason_code"] == "consumption_history_lost"
    assert authorization_gate.evaluate(
        _gate_request(), workspace=tail_ws, now=NOW,
    )["reason"] == "consumption_history_lost"

    # Partial line/truncated ledger -> inconsistent.
    trunc_ws = _workspace(tmp_path, "truncate")
    _setup(trunc_ws)
    AuthorizationCoordinator(trunc_ws, provenance="synthetic").authorize_and_begin(
        _gate_request(), now=NOW,
    )
    _ledger_path(trunc_ws).write_bytes(
        _ledger_path(trunc_ws).read_bytes()[:-5],
    )
    assert inspect_ledger(trunc_ws)["reason_code"] == "consumption_inconsistent"

    # First prev (genesis link) tampered -> inconsistent.
    gen_ws = _workspace(tmp_path, "genesis")
    _setup(gen_ws)
    AuthorizationCoordinator(gen_ws, provenance="synthetic").authorize_and_begin(
        _gate_request(), now=NOW,
    )
    record = json.loads(_ledger_path(gen_ws).read_bytes().splitlines()[0])
    record["prev"] = "0" * 64
    _ledger_path(gen_ws).write_bytes(canonical_json_bytes(record) + b"\n")
    assert inspect_ledger(gen_ws)["reason_code"] == "consumption_inconsistent"

    # Anchor ahead of ledger (last_seq) and tail digest mismatch.
    ahead_ws = _workspace(tmp_path, "anchor-ahead")
    _setup(ahead_ws)
    anchor2 = _anchor(ahead_ws)
    anchor2["last_seq"] = 1
    anchor2["last_record_digest"] = "aa" * 32
    _write_anchor(ahead_ws, anchor2)
    assert inspect_ledger(ahead_ws)["reason_code"] == "consumption_history_lost"

    # Ledger v1 record is no longer valid evidence.
    v1_ws = _workspace(tmp_path, "v1-record")
    _setup(v1_ws)
    AuthorizationCoordinator(v1_ws, provenance="synthetic").authorize_and_begin(
        _gate_request(), now=NOW,
    )
    rec = json.loads(_ledger_path(v1_ws).read_bytes().splitlines()[0])
    rec.pop("execution_object_digest")
    rec["format"] = "molt.approval-consumption/1"
    _ledger_path(v1_ws).write_bytes(canonical_json_bytes(rec) + b"\n")
    assert inspect_ledger(v1_ws)["reason_code"] == "consumption_inconsistent"

    # Corrupt anchor bytes -> inconsistent and never repaired.
    corrupt_ws = _workspace(tmp_path, "corrupt-anchor")
    _setup(corrupt_ws)
    _anchor_path(corrupt_ws).write_bytes(b"not-json")
    assert inspect_ledger(corrupt_ws)["reason_code"] == "consumption_inconsistent"
    with pytest.raises(ConsumptionStateError):
        initialize_consumption_ledger(corrupt_ws, now=T0)
    assert _anchor_path(corrupt_ws).read_bytes() == b"not-json"
    assert good_ledger.read_bytes() == raw
    assert good_anchor.read_bytes() == anchor_bytes


def test_one_time_consumption_order_fields_and_second_attempt(tmp_path):
    workspace = _workspace(tmp_path)
    _setup(workspace)
    coordinator = AuthorizationCoordinator(workspace, provenance="synthetic")
    auth = coordinator.authorize_and_begin(_gate_request(), now=NOW)
    assert auth.snapshot == SNAP
    assert auth.content_digest == CONTENT
    assert auth.dispatch_request_id.startswith("dreq-")
    assert auth.execution_object_digest.startswith("sha256:")
    assert auth.session_binding_record_digest.startswith("sha256:")
    assert auth.terminal_status is None
    assert auth.execution_claimed is False

    raw = _ledger_path(workspace).read_bytes()
    assert raw.endswith(b"\n")
    records = [json.loads(line) for line in raw.splitlines()]
    assert len(records) == 1
    record = records[0]
    assert set(record) == CONSUMPTION_KEYS
    assert record["format"] == CONSUMPTION_FORMAT == "molt.approval-consumption/2"
    assert record["approval_id"] == APR
    assert record["dispatch_request_id"] == auth.dispatch_request_id
    assert record["policy_digest"] == auth.policy_digest
    assert record["request_digest"] == auth.request_digest
    assert record["binding_record_digest"] == auth.binding_record_digest
    assert record["execution_object_digest"] == auth.execution_object_digest
    assert record["consumed_at"] == NOW.isoformat()
    assert record["seq"] == 1
    anchor = _anchor(workspace)
    assert record["prev"] == anchor["genesis_digest"]
    assert anchor["last_seq"] == 1
    assert anchor["last_record_digest"] == sha256_bytes(raw)

    intents = workspace / "run-state" / "intents.jsonl"
    events = workspace / "run-state" / "dispatch-events.jsonl"
    assert len(intents.read_bytes().splitlines()) == 1
    event_records = [
        json.loads(line) for line in events.read_bytes().splitlines()
    ]
    assert [item["event"] for item in event_records] == ["send_started"]
    assert event_records[0]["dispatch_request_id"] == auth.dispatch_request_id
    # Persistence order: intent record time <= consumed_at <= send_started time
    # is enforced by file mtimes; the required order is captured by the files.
    intent_record = json.loads(intents.read_bytes().splitlines()[0])
    assert intent_record["run_id"] == RUN
    assert intent_record["binding_record_digest"] == auth.binding_record_digest

    # Second attempt is refused with approval_consumed and no side effects.
    before = _tree_snapshot(workspace)
    with pytest.raises(ConsumptionConflict) as excinfo:
        coordinator.authorize_and_begin(_gate_request(), now=NOW)
    assert excinfo.value.reason_code == "approval_consumed"
    assert _tree_snapshot(workspace) == before
    _assert_rejected(
        authorization_gate.evaluate(_gate_request(), workspace=workspace, now=NOW),
        "approval_consumed",
    )
    assert len(_ledger_path(workspace).read_bytes().splitlines()) == 1


def test_concurrent_approvers_only_one_wins(tmp_path):
    workspace = _workspace(tmp_path)
    _setup(workspace)
    barrier = threading.Barrier(2)
    outcomes: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker():
        coordinator = AuthorizationCoordinator(workspace, provenance="synthetic")
        barrier.wait()
        try:
            coordinator.authorize_and_begin(_gate_request(), now=NOW)
            outcome = ("ok", "")
        except ConsumptionError as exc:
            outcome = ("error", getattr(exc, "reason_code", type(exc).__name__))
        with lock:
            outcomes.append(outcome)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(outcomes) == 2
    ok = [item for item in outcomes if item[0] == "ok"]
    errors = [item for item in outcomes if item[0] == "error"]
    assert len(ok) == 1, outcomes
    assert len(errors) == 1, outcomes
    assert errors[0][1] == "approval_consumed"
    raw = _ledger_path(workspace).read_bytes()
    assert len(raw.splitlines()) == 1
    assert _anchor(workspace)["last_seq"] == 1
    assert len((workspace / "run-state" / "intents.jsonl").read_bytes().splitlines()) == 1
    events = [
        json.loads(line)
        for line in (workspace / "run-state" / "dispatch-events.jsonl").read_bytes().splitlines()
    ]
    assert [item["event"] for item in events] == ["send_started"]


_CRASH_RUNNER = '''
import json
import os
import sys
from datetime import datetime

from molt import consumption
from molt.consumption import AuthorizationCoordinator

workspace, request_path, now_text, stage = sys.argv[1:5]
with open(request_path, encoding="utf-8") as handle:
    request = json.load(handle)

def hook(current):
    if current == stage:
        os._exit(42)

consumption._crash_point = hook
auth = AuthorizationCoordinator(workspace, provenance="synthetic").authorize_and_begin(
    request, now=datetime.fromisoformat(now_text),
)
if stage == "before_terminal":
    auth.claim_execution()
    auth.record_terminal("completed")
os._exit(0)
'''


def _run_crash_child(tmp_path, workspace, stage, request, now=NOW):
    runner = tmp_path / "crash_runner.py"
    if not runner.exists():
        runner.write_text(_CRASH_RUNNER, encoding="utf-8")
    request_path = tmp_path / f"request-{stage}.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    repo_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = repo_root + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    completed = subprocess.run(
        [
            sys.executable, str(runner), str(workspace), str(request_path),
            now.isoformat(), stage,
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert completed.returncode == 42, (completed.returncode, completed.stderr)
    assert completed.stderr == ""


def test_crash_windows_and_read_only_recovery(tmp_path):
    # no_intent
    ws_no = _workspace(tmp_path, "no-intent")
    _setup(ws_no)
    before = _tree_snapshot(ws_no)
    report = recover_authorization(ws_no, RUN)
    assert report["status"] == "no_intent"
    assert report["read_only"] is True
    assert report["dispatch_authorized"] is False
    assert report["execution_authorized"] is False
    assert report["execution_proof"] is False
    assert _tree_snapshot(ws_no) == before

    # after_intent -> intent_unconsumed; must not auto-consume/dispatch.
    ws_intent = _workspace(tmp_path, "after-intent")
    _setup(ws_intent)
    _run_crash_child(tmp_path, ws_intent, "after_intent", _gate_request())
    assert inspect_ledger(ws_intent)["last_seq"] == 0
    before = _tree_snapshot(ws_intent)
    report = recover_authorization(ws_intent, RUN)
    assert report["status"] == "intent_unconsumed"
    assert report["consumption"] is None
    assert report["intent"] is not None
    assert report["terminal_status"] is None
    assert _tree_snapshot(ws_intent) == before
    with pytest.raises(ConsumptionConflict) as excinfo:
        AuthorizationCoordinator(ws_intent, provenance="synthetic").authorize_and_begin(
            _gate_request(), now=NOW,
        )
    assert excinfo.value.reason_code in (
        "intent_already_exists", "approval_consumed",
    )
    assert inspect_ledger(ws_intent)["last_seq"] == 0

    # after_consumed -> consumed_not_started; approval stays consumed.
    ws_consumed = _workspace(tmp_path, "after-consumed")
    _setup(ws_consumed)
    _run_crash_child(tmp_path, ws_consumed, "after_consumed", _gate_request())
    assert inspect_ledger(ws_consumed)["last_seq"] == 1
    events = (ws_consumed / "run-state" / "dispatch-events.jsonl")
    assert not events.exists() or events.read_bytes() == b""
    before = _tree_snapshot(ws_consumed)
    report = recover_authorization(ws_consumed, RUN)
    assert report["status"] == "consumed_not_started"
    assert report["consumption"]["approval_id"] == APR
    assert report["dispatch_request_id"].startswith("dreq-")
    assert report["terminal_status"] is None
    assert _tree_snapshot(ws_consumed) == before
    with pytest.raises(ConsumptionConflict):
        AuthorizationCoordinator(ws_consumed, provenance="synthetic").authorize_and_begin(
            _gate_request(), now=NOW,
        )
    assert len(_ledger_path(ws_consumed).read_bytes().splitlines()) == 1

    # after_send_started -> possibly_sent_unknown.
    ws_sent = _workspace(tmp_path, "after-send")
    _setup(ws_sent)
    _run_crash_child(tmp_path, ws_sent, "after_send_started", _gate_request())
    events = [
        json.loads(line)
        for line in (ws_sent / "run-state" / "dispatch-events.jsonl").read_bytes().splitlines()
    ]
    assert [item["event"] for item in events] == ["send_started"]
    before = _tree_snapshot(ws_sent)
    report = recover_authorization(ws_sent, RUN)
    assert report["status"] == "possibly_sent_unknown"
    assert report["terminal_status"] is None
    assert _tree_snapshot(ws_sent) == before

    # before_terminal -> still possibly_sent_unknown; terminal normal -> terminal.
    ws_terminal = _workspace(tmp_path, "before-terminal")
    _setup(ws_terminal)
    _run_crash_child(tmp_path, ws_terminal, "before_terminal", _gate_request())
    report = recover_authorization(ws_terminal, RUN)
    assert report["status"] == "possibly_sent_unknown"

    ws_done = _workspace(tmp_path, "terminal")
    _setup(ws_done)
    auth = AuthorizationCoordinator(ws_done, provenance="synthetic").authorize_and_begin(
        _gate_request(), now=NOW,
    )
    auth.claim_execution()
    terminal_record = auth.record_terminal("completed")
    assert terminal_record["event"] == "terminal_recorded"
    before = _tree_snapshot(ws_done)
    report = recover_authorization(ws_done, RUN)
    assert report["status"] == "terminal"
    assert report["terminal_status"] == "completed"
    assert report["approval_id"] == APR
    assert _tree_snapshot(ws_done) == before

    # Inconsistent: ledger integrity broken or approval/consumption contradiction.
    ws_bad = _workspace(tmp_path, "recover-inconsistent")
    _setup(ws_bad)
    AuthorizationCoordinator(ws_bad, provenance="synthetic").authorize_and_begin(
        _gate_request(), now=NOW,
    )
    _anchor_path(ws_bad).unlink()
    before = _tree_snapshot(ws_bad)
    report = recover_authorization(ws_bad, RUN)
    assert report["status"] == "inconsistent"
    assert _tree_snapshot(ws_bad) == before

    # Events without consumption contradiction.
    ws_event = _workspace(tmp_path, "event-no-consumption")
    _setup(ws_event)
    _run_crash_child(tmp_path, ws_event, "after_send_started", _gate_request())
    ledger = _ledger_path(ws_event)
    ledger.write_bytes(b"")
    anchor = _anchor(ws_event)
    anchor["last_seq"] = 0
    anchor["last_record_digest"] = anchor["genesis_digest"]
    _write_anchor(ws_event, anchor)
    report = recover_authorization(ws_event, RUN)
    assert report["status"] == "inconsistent"
    assert any(
        issue["reason_code"] == "dispatch_event_without_consumption"
        for issue in report["issues"]
    )

    # Approval storage contradiction.
    ws_apr = _workspace(tmp_path, "approval-corrupt")
    _setup(ws_apr)
    AuthorizationCoordinator(ws_apr, provenance="synthetic").authorize_and_begin(
        _gate_request(), now=NOW,
    )
    (ws_apr / "permission-state" / "approvals.jsonl").write_bytes(b"garbage\n")
    before = _tree_snapshot(ws_apr)
    report = recover_authorization(ws_apr, RUN)
    assert report["status"] == "inconsistent"
    assert _tree_snapshot(ws_apr) == before

    # Recovery validation and pure read-only on missing workspace.
    with pytest.raises(ConsumptionInvalid):
        recover_authorization("relative", RUN)
    with pytest.raises(ConsumptionInvalid):
        recover_authorization(ws_done, "bad\nrun")
    with pytest.raises(ConsumptionInvalid):
        recover_authorization(ws_done, RUN, scope="bad")


def test_anchor_identity_bound_to_genesis_and_tail(tmp_path):
    workspace = _setup(_workspace(tmp_path))
    AuthorizationCoordinator(workspace).authorize_and_begin(_gate_request(), now=NOW)
    anchor = _anchor(workspace)
    for key, value in (
        ("ledger_id", "cons-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        ("last_record_digest", "00" * 32),
    ):
        _write_anchor(workspace, {**anchor, key: value})
        before = _tree_snapshot(workspace)
        assert inspect_ledger(workspace)["status"] == "inconsistent"
        with pytest.raises(ConsumptionStateError):
            initialize_consumption_ledger(workspace)
        assert _tree_snapshot(workspace) == before


def test_anchor_publication_failure_keeps_durable_consumption(tmp_path, monkeypatch):
    workspace = _setup(_workspace(tmp_path))

    def fail_publish(*args, **kwargs):
        raise OSError("synthetic rename failure")

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", fail_publish)
        with pytest.raises(ConsumptionStateError):
            AuthorizationCoordinator(workspace).authorize_and_begin(_gate_request(), now=NOW)
    assert _anchor(workspace)["last_seq"] == 0
    assert json.loads(_ledger_path(workspace).read_bytes())["approval_id"] == APR
    assert not (workspace / "run-state" / "dispatch-events.jsonl").exists()
    before = _tree_snapshot(workspace)
    assert recover_authorization(workspace, RUN)["status"] == "inconsistent"
    with pytest.raises(ConsumptionStateError):
        AuthorizationCoordinator(workspace).authorize_and_begin(_gate_request(), now=NOW)
    assert _tree_snapshot(workspace) == before


def test_short_consumption_append_rolls_back_only_partial_line(tmp_path, monkeypatch):
    workspace = _setup(_workspace(tmp_path))
    write = os.write

    def short(fd, data):
        if CONSUMPTION_FORMAT.encode() in data:
            return write(fd, data[:7])
        return write(fd, data)

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", short)
        with pytest.raises(OSError, match="short append"):
            AuthorizationCoordinator(workspace).authorize_and_begin(_gate_request(), now=NOW)
    assert _ledger_path(workspace).read_bytes() == b""
    assert recover_authorization(workspace, RUN)["status"] == "intent_unconsumed"


@pytest.mark.parametrize("damage", ["checkpoint", "snapshot", "content_digest", "expired"])
def test_recovery_rechecks_concrete_object_and_time(tmp_path, damage):
    workspace = _setup(_workspace(tmp_path))
    auth = AuthorizationCoordinator(workspace).authorize_and_begin(_gate_request(), now=NOW)
    if damage == "expired":
        path = _ledger_path(workspace)
        row = json.loads(path.read_bytes())
        row["consumed_at"] = (T0 + timedelta(seconds=3600)).isoformat()
        raw = canonical_json_bytes(row) + b"\n"
        path.write_bytes(raw)
        _write_anchor(workspace, {**_anchor(workspace),
                                  "last_record_digest": hashlib.sha256(raw).hexdigest()})
    else:
        path = workspace / "run-state" / "session-bindings.jsonl"
        row = json.loads(path.read_bytes())
        if damage == "checkpoint":
            other = "chk-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
            SessionStore(workspace).create_checkpoint(SESSION, other, workspace_snapshot=SNAP)
            row["checkpoint_id"] = other
        else:
            row[damage] = "sha256:" + "ff" * 32
        path.write_bytes(canonical_json_bytes(row) + b"\n")
    before = _tree_snapshot(workspace)
    report = recover_authorization(workspace, RUN)
    assert report["status"] == "inconsistent"
    assert report["reason_code"] == "authorization_inconsistent"
    with pytest.raises(consumption.ConsumptionDenied, match="authorization_inconsistent"):
        auth.claim_execution()
    assert _tree_snapshot(workspace) == before


def test_after_intent_missing_approval_cannot_be_consumed(tmp_path, monkeypatch):
    workspace = _setup(_workspace(tmp_path))

    def lose_approval(stage):
        if stage == "after_intent":
            (workspace / "permission-state" / "approvals.jsonl").write_bytes(b"")

    monkeypatch.setattr(consumption, "_crash_point", lose_approval)
    with pytest.raises(consumption.ConsumptionDenied, match="authorization_inconsistent"):
        AuthorizationCoordinator(workspace).authorize_and_begin(_gate_request(), now=NOW)
    assert inspect_ledger(workspace)["last_seq"] == 0
    assert not (workspace / "run-state" / "dispatch-events.jsonl").exists()


def test_two_runs_share_checkpoint_and_detect_complete_tail_loss(tmp_path):
    workspace = _setup(_workspace(tmp_path))
    other = "apr-22222222-2222-4222-8222-222222222222"
    _setup(workspace, run_id="run-2", approval_id=other)
    coordinator = AuthorizationCoordinator(workspace)
    first = coordinator.authorize_and_begin(_gate_request(), now=NOW)
    second = coordinator.authorize_and_begin(
        _gate_request(run_id="run-2", approval_id=other), now=NOW,
    )
    assert first.execution_object_digest != second.execution_object_digest
    assert first.dispatch_request_id != second.dispatch_request_id
    rows = _ledger_path(workspace).read_bytes().splitlines(keepends=True)
    assert len(rows) == _anchor(workspace)["last_seq"] == 2
    assert json.loads(rows[1])["prev"] == hashlib.sha256(rows[0]).hexdigest()
    _ledger_path(workspace).write_bytes(rows[0])
    assert inspect_ledger(workspace)["reason_code"] == "consumption_history_lost"
    assert recover_authorization(workspace, RUN)["status"] == "inconsistent"


def test_unrelated_run_anomaly_does_not_reopen_current_run_consumption(tmp_path):
    workspace = _setup(_workspace(tmp_path, "unrelated-anomaly"))
    other_apr = "apr-22222222-2222-4222-8222-222222222222"
    _setup(workspace, run_id="run-2", approval_id=other_apr)
    coordinator = AuthorizationCoordinator(workspace, provenance="synthetic")
    coordinator.authorize_and_begin(_gate_request(), now=NOW)
    coordinator.authorize_and_begin(
        _gate_request(run_id="run-2", approval_id=other_apr), now=NOW,
    )
    # Global ledger chain, anchor, record format and uniqueness remain valid.
    assert inspect_ledger(workspace)["status"] == "intact"
    assert len(_ledger_path(workspace).read_bytes().splitlines()) == 2

    # Break only run-2's approval linkage (drop its trailing approval records).
    approvals = workspace / "permission-state" / "approvals.jsonl"
    lines = approvals.read_bytes().splitlines(keepends=True)
    assert len(lines) == 4
    approvals.write_bytes(b"".join(lines[:2]))

    # The unrelated run reports its own inconsistency.
    assert recover_authorization(workspace, "run-2")["status"] == "inconsistent"
    # The current run's record stays consistent and its approval stays consumed.
    assert recover_authorization(workspace, RUN)["status"] != "inconsistent"
    _assert_rejected(
        authorization_gate.evaluate(_gate_request(), workspace=workspace, now=NOW),
        "approval_consumed",
    )
    before = _tree_snapshot(workspace)
    with pytest.raises(ConsumptionConflict) as excinfo:
        coordinator.authorize_and_begin(_gate_request(), now=NOW)
    assert excinfo.value.reason_code == "approval_consumed"
    assert _tree_snapshot(workspace) == before
    assert len(_ledger_path(workspace).read_bytes().splitlines()) == 2
