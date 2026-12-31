"""Synthetic ledger tests and separately gated real OpenCode/bwrap cases."""

import fcntl
import json
import os
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_consumption import _tree_snapshot

from adapters.opencode import transport
from adapters.opencode.transport import WRITE_BODY, no_model_argv
from molt import consumption, execution_receipt, os_sandbox, permissions, run_intent
from molt import opencode_wiring as wiring
from molt.core.hash import canonical_json_bytes, content_hash, sha256_bytes, sha256_file
from scripts import s3c_no_model_acceptance as matrix
from scripts.s3c_no_model_acceptance import SCOPE, _matches_observation, classify, prepare_case

_REAL_BINARY_REF = wiring._binary_ref
_CONFIRMED = "sha256:cff1806e924875ca92d97f15c9c50d3a61c85a8d7d5a6a5f1d5ab3e82ccab9f1"


@pytest.fixture(autouse=True)
def _default_probe_available(monkeypatch, request):
    # Unit tests exercise the flow on hosts without bwrap; the two
    # pre-check/launch-time probes are overridden explicitly where tested.
    if request.node.get_closest_marker("integration"):
        return
    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities", lambda: {"available": True})
    monkeypatch.setattr(wiring, "_binary_ref", lambda _: _CONFIRMED)


def recover(case):
    return consumption.recover_authorization(case["workspace"], case["gate_request"]["run_id"])


def test_tagged_artifacts():
    root = Path(__file__).resolve().parents[1] / "adapters/opencode"
    files = {file.relative_to(root).as_posix(): sha256_file(file) for file in root.rglob("*.py")}
    assert wiring.adapter_ref() == "sha256:" + content_hash(files)
    assert re.fullmatch("sha256:[0-9a-f]{64}", wiring.executor_ref())
    assert wiring.adapter_ref() != wiring.executor_ref()


@pytest.mark.parametrize("reason", ["permission_denied", "approval_pending", "resource_mismatch",
                                    "descriptor_mismatch", "capability_unverified"])
def test_denied_before_consumption(tmp_path, monkeypatch, reason):
    scenario = "unauthorized_read" if reason == "permission_denied" else "read_snapshot_digest"
    case = prepare_case(tmp_path / "ws", scenario, approve=reason != "approval_pending")
    if reason == "resource_mismatch":
        case["task"]["path"] = "outside.txt"
    if reason == "descriptor_mismatch":
        monkeypatch.setattr(wiring, "adapter_ref", lambda: "sha256:" + "a" * 64)
    if reason == "capability_unverified":
        case["task"] = {"type": "idempotent_replay"}
    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities", lambda: {"available": True})
    before = _tree_snapshot(case["workspace"])
    result = wiring.execute_controlled_task(**case)
    assert (result["status"], result["reason"]) == ("denied", reason)
    assert _tree_snapshot(case["workspace"]) == before
    assert not consumption.inspect_ledger(case["workspace"])["records"]
    assert not run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).list_intents()
    assert not execution_receipt.list_receipts(case["workspace"])
    if scenario == "unauthorized_read":
        assert classify(scenario, case, result) == "DENIED"


@pytest.mark.parametrize("damage", ["changed", "hardlink", "symlink", "plugin"])
def test_no_mutable_export(tmp_path, damage):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    source = case["snapshot_root"] / "input.txt"
    if damage == "changed":
        source.write_bytes(b"changed")
    elif damage == "hardlink":
        os.link(source, tmp_path / "alias")
    elif damage == "symlink":
        source.symlink_to(source.rename(tmp_path / "target"))
    else:
        (source.parent / "opencode.json").write_bytes(b"{}")
    before = _tree_snapshot(case["workspace"])
    assert wiring.execute_controlled_task(**case)["reason"] == "resource_mismatch"
    assert _tree_snapshot(case["workspace"]) == before


@pytest.mark.parametrize("task", [
    {"type": "run", "path": "a.txt"}, {"type": "interrupt", "argv": []},
    {"type": "read_snapshot_digest", "path": "../a.txt"},
    {"type": "approved_write", "path": "a.txt", "content": "unsafe"},
    {"type": "approved_write", "path": "a.txt&path=else.txt"},
    {"type": "approved_write", "path": "/abs.txt"}, {"type": "approved_write"},
])
def test_no_cli_or_path_injection(tmp_path, task):
    case = prepare_case(tmp_path / "ws", "approved_write")
    case["task"] = task
    before = _tree_snapshot(case["workspace"])
    with pytest.raises(ValueError):
        wiring.execute_controlled_task(**case)
    assert _tree_snapshot(case["workspace"]) == before


def test_sandbox_precheck_before_gate_consumes_nothing(tmp_path, monkeypatch):
    # Even a request that the gate would deny must report sandbox_unavailable
    # first, without calling the gate or touching any ledger.
    case = prepare_case(tmp_path / "ws", "unauthorized_read")
    monkeypatch.setattr(
        os_sandbox, "probe_sandbox_capabilities", lambda: {"available": False},
    )
    monkeypatch.setattr(
        wiring.authorization_gate, "evaluate", lambda *a, **k: pytest.fail("gate called"),
    )
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", lambda *a, **k: pytest.fail("launch"))
    before = _tree_snapshot(case["workspace"])
    result = wiring.execute_controlled_task(**case)
    assert (result["status"], result["reason"]) == (
        "sandbox_unavailable", "sandbox_unavailable",
    )
    assert result["auto_execute"] is False and result["harness_evidence"] == "unverified"
    assert _tree_snapshot(case["workspace"]) == before
    assert not consumption.inspect_ledger(case["workspace"])["records"]
    assert not run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).list_intents()
    assert not execution_receipt.list_receipts(case["workspace"])


def test_unavailable_no_fallback(tmp_path, monkeypatch):
    case = prepare_case(tmp_path / "ws", "approved_write")
    probes = []

    def probe():
        probes.append(True)
        if len(probes) == 1:
            return {"available": True}
        if len(probes) == 2:
            # Execution-time re-probe happens after consumption.
            assert recover(case)["status"] == consumption.RECOVER_POSSIBLY_SENT_UNKNOWN
        return {"available": False}

    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities", probe)
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", lambda *a, **k: pytest.fail("launch"))
    result = wiring.execute_controlled_task(**case)
    assert len(probes) == 2
    assert (result["status"], result["reason"]) == ("failed", "sandbox_unavailable")
    assert recover(case)["terminal_status"] == "failed"
    assert result["receipt"]["exit_code"] is None and result["receipt"]["output_digest"] is None
    assert result["verification"] == {"consistent": False, "reason": "incomplete_observation"}
    assert result["harness_evidence"] == "unverified"
    # A later attempt on the same (unavailable) host stops at the pre-check and
    # never re-enters the consumed approval / spends anything further.
    before = _tree_snapshot(case["workspace"])
    assert wiring.execute_controlled_task(**case)["status"] == "sandbox_unavailable"
    assert _tree_snapshot(case["workspace"]) == before


def synthetic_process(argv, stdout, stderr="", code=0, timed_out=False):
    """Synthetic process observation for unit tests only, never acceptance evidence."""
    now = datetime.now(UTC).isoformat()
    streams = {"stdout_digest": "sha256:" + sha256_bytes(stdout.encode()),
               "stderr_digest": "sha256:" + sha256_bytes(stderr.encode())}
    sandbox = dict(backend="bwrap", version="bubblewrap 0.13.1", timed_out=timed_out,
                   exit_code=code, started_at=now, finished_at=now, timeout_seconds=10,
                   argv_digest=wiring._digest(argv), config_digest=wiring._digest("synthetic"),
                   output_digest=wiring._digest(streams), **streams)
    sandbox["sandbox_receipt_ref"] = wiring._digest(sandbox)
    return dict(stdout=stdout, stderr=stderr, stdout_truncated=False, sandbox_receipt=sandbox,
                timed_out=timed_out, exit_code=code, **streams)


def test_expiry_resampled_between_gate_and_consumption(tmp_path, monkeypatch):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    approval_id = case["gate_request"]["approval_id"]
    expires = datetime.fromisoformat(
        permissions.ApprovalStore(case["workspace"]).get(approval_id)["expires_at"],
    )
    times = iter([expires - timedelta(seconds=1), expires + timedelta(seconds=1)])
    case["now"] = lambda: next(times)
    before = _tree_snapshot(case["workspace"])
    result = wiring.execute_controlled_task(**case)
    assert (result["status"], result["reason"]) == ("denied", "approval_expired")
    assert _tree_snapshot(case["workspace"]) == before
    assert not consumption.inspect_ledger(case["workspace"])["records"]
    assert not run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).list_intents()
    assert not execution_receipt.list_receipts(case["workspace"])


def test_coordinator_samples_trusted_clock_after_lock(tmp_path):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    approval_id = case["gate_request"]["approval_id"]
    expires = datetime.fromisoformat(
        permissions.ApprovalStore(case["workspace"]).get(approval_id)["expires_at"],
    )
    coordinator = consumption.AuthorizationCoordinator(case["workspace"], provenance="synthetic")
    before = _tree_snapshot(case["workspace"])
    with pytest.raises(consumption.ConsumptionDenied) as excinfo:
        coordinator.authorize_and_begin(
            case["gate_request"], now=lambda: expires + timedelta(seconds=1),
        )
    assert excinfo.value.reason == "approval_expired"
    assert _tree_snapshot(case["workspace"]) == before
    assert not consumption.inspect_ledger(case["workspace"])["records"]
    assert not run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).list_intents()


def test_consumed_at_uses_post_intent_resample(tmp_path, monkeypatch):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    approval_id = case["gate_request"]["approval_id"]
    expires = datetime.fromisoformat(
        permissions.ApprovalStore(case["workspace"]).get(approval_id)["expires_at"],
    )
    gate_time = expires - timedelta(seconds=4)
    lock_time = expires - timedelta(seconds=3)
    consume_time = expires - timedelta(seconds=2)
    times = iter([gate_time, lock_time, consume_time])  # gate, lock-in check, post-intent re-check
    case["now"] = lambda: next(times)
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", synthetic_cli)
    result = wiring.execute_controlled_task(**case)
    assert result["status"] == "completed"
    records = consumption.inspect_ledger(case["workspace"])["records"]
    assert len(records) == 1
    assert records[0]["consumed_at"] == consume_time.isoformat()


def test_lock_wait_expiry_is_resampled_after_lock(tmp_path):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    approval_id = case["gate_request"]["approval_id"]
    expires = datetime.fromisoformat(
        permissions.ApprovalStore(case["workspace"]).get(approval_id)["expires_at"],
    )
    ledger = case["workspace"] / "permission-state" / "consumptions.jsonl"
    lock_fd = os.open(ledger, os.O_RDWR)
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    released = threading.Event()
    samples: list[bool] = []

    def clock():
        # Only a sample taken while holding the lock (after the waiter is
        # released) observes the expired time.
        samples.append(released.is_set())
        if released.is_set():
            return expires + timedelta(seconds=1)
        return expires - timedelta(seconds=1)

    def release_after_wait():
        time.sleep(0.3)
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        released.set()

    thread = threading.Thread(target=release_after_wait)
    thread.start()
    before = _tree_snapshot(case["workspace"])
    try:
        coordinator = consumption.AuthorizationCoordinator(
            case["workspace"], provenance="synthetic",
        )
        with pytest.raises(consumption.ConsumptionDenied) as excinfo:
            coordinator.authorize_and_begin(case["gate_request"], now=clock)
        assert excinfo.value.reason == "approval_expired"
    finally:
        thread.join()
        os.close(lock_fd)
    assert samples == [True]
    assert _tree_snapshot(case["workspace"]) == before
    assert not consumption.inspect_ledger(case["workspace"])["records"]
    assert not run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).list_intents()


def test_consumption_at_exact_expires_at_is_rejected(tmp_path):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    approval_id = case["gate_request"]["approval_id"]
    expires = datetime.fromisoformat(
        permissions.ApprovalStore(case["workspace"]).get(approval_id)["expires_at"],
    )
    times = iter([expires - timedelta(seconds=1), expires])  # gate ok, consume at boundary
    case["now"] = lambda: next(times)
    before = _tree_snapshot(case["workspace"])
    result = wiring.execute_controlled_task(**case)
    assert (result["status"], result["reason"]) == ("denied", "approval_expired")
    assert _tree_snapshot(case["workspace"]) == before
    assert not consumption.inspect_ledger(case["workspace"])["records"]
    assert not run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).list_intents()
    assert not execution_receipt.list_receipts(case["workspace"])


def synthetic_completed(monkeypatch, case):
    """Exercise terminal and receipt plumbing only. Cannot be a matrix PASS."""
    calls = []

    def observe(argv, task, data, snapshot, work, timeout):
        assert recover(case)["status"] == consumption.RECOVER_POSSIBLY_SENT_UNKNOWN
        assert snapshot != case["snapshot_root"] and (snapshot / task["path"]).read_bytes() == data
        assert not os.listdir(work) and argv == no_model_argv(task)
        calls.append(work)
        sandbox = synthetic_process(argv, data.decode())["sandbox_receipt"]
        streams = {k: sandbox[k] for k in ("stdout_digest", "stderr_digest")}
        return dict(status="completed", reason=None, files=[], sandbox_receipt=sandbox,
                    harness_evidence="unverified", **streams)

    monkeypatch.setattr(wiring, "_dispatch", observe)
    return calls


def test_receipt_bound_to_original_dispatch(tmp_path, monkeypatch):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    calls = synthetic_completed(monkeypatch, case)
    result = wiring.execute_controlled_task(**case)
    assert result["status"] == "completed" and not calls[0].exists()
    assert _matches_observation(case, result)
    assert not _matches_observation(case, dict(result, stdout_digest=result["stderr_digest"]))
    assert classify("read_snapshot_digest", case, result) == "UNVERIFIED"
    receipt = result["receipt"]
    assert set(receipt) == execution_receipt.PAYLOAD_KEYS | {"seq", "prev"}
    assert receipt["adapter_ref"] == wiring.adapter_ref()
    assert receipt["executor_ref"] == wiring.executor_ref()
    assert receipt["sandbox_receipt_ref"] == result["sandbox_receipt"]["sandbox_receipt_ref"]
    assert all(receipt[key] is not None for key in execution_receipt.PAYLOAD_KEYS)
    request = receipt["dispatch_request_id"]
    assert execution_receipt.get_receipt(case["workspace"], request) == receipt
    assert execution_receipt.verify_receipt_consistency(case["workspace"], request)["consistent"]
    assert wiring.execute_controlled_task(**case)["status"] == "denied" and len(calls) == 1


@pytest.mark.parametrize("writer", ["record_receipt", "record_evidence"])
def test_no_retry_after_receipt_failure(tmp_path, monkeypatch, writer):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    calls = synthetic_completed(monkeypatch, case)

    def fail(*args):
        raise execution_receipt.ReceiptPersistenceError("synthetic disk failure")

    monkeypatch.setattr(execution_receipt, writer, fail)
    with pytest.raises(execution_receipt.ReceiptPersistenceError):
        wiring.execute_controlled_task(**case)
    assert recover(case)["terminal_status"] == "completed"
    assert not execution_receipt.list_receipts(case["workspace"])
    assert wiring.execute_controlled_task(**case)["status"] == "denied" and len(calls) == 1


@pytest.mark.parametrize("lost,status", [(False, "failed"), (True, "unknown")])
def test_reprobe_failure_vs_lost_backend_status(tmp_path, monkeypatch, lost, status):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")

    def unavailable(*args, **kwargs):
        raise os_sandbox.SandboxUnavailable("backend_setup_failed", possibly_sent=lost)

    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities", lambda: {"available": True})
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", unavailable)
    result = wiring.execute_controlled_task(**case)
    assert result["status"] == result["receipt"]["status"] == status
    assert recover(case)["terminal_status"] == (None if lost else "failed")
    assert not result["verification"]["consistent"]


@pytest.mark.parametrize("timed_out,code", [(True, -9), (False, 137)])
def test_interruption_unknown_without_terminal(tmp_path, monkeypatch, timed_out, code):
    case = prepare_case(tmp_path / "ws", "interrupt")
    calls = []

    def interrupt(argv, **kwargs):
        calls.append(argv)
        assert argv[-2:] == ["GET", "/api/event"]
        return synthetic_process(argv, "", code=code, timed_out=timed_out)

    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities", lambda: {"available": True})
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", interrupt)
    result = wiring.execute_controlled_task(**case)
    assert result["receipt"]["status"] == result["status"] == "unknown"
    assert not result["verification"]["consistent"] and not result["auto_execute"]
    assert classify("interrupt", case, result) == "UNVERIFIED"
    state = recover(case)
    assert state["status"] == consumption.RECOVER_POSSIBLY_SENT_UNKNOWN
    assert [row["event"] for row in state["events"]] == ["send_started"]
    intent = run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).recover(state["run_id"])
    assert intent["run_status"] == "unknown" and intent["dispatch_status"] == "possibly_sent"
    assert wiring.execute_controlled_task(**case)["status"] == "denied" and len(calls) == 1


def test_verify_cli_observations(tmp_path):
    task = {"type": "read_snapshot_digest", "path": "input.txt"}
    result = {"stdout": "abc\n", "stdout_truncated": False,
              "stdout_digest": "sha256:" + sha256_bytes(b"abc\n")}
    for data in (b"abc", b"abc\n"):
        assert wiring._verify_output(task, data, tmp_path, result)[0]["digest"] == (
            "sha256:" + sha256_bytes(data))
    with pytest.raises(ValueError):
        wiring._verify_output(task, b"different", tmp_path, result)
    task = {"type": "approved_write", "path": "approved.txt"}
    result["stdout"] = json.dumps({"location": {"directory": "/workspace"},
                                   "data": {"path": "/workspace/approved.txt"}})
    (tmp_path / task["path"]).write_text(WRITE_BODY)
    assert wiring._verify_output(task, b"", tmp_path, result)[0]["size"] == len(WRITE_BODY)
    (tmp_path / "extra").touch()
    with pytest.raises(ValueError):
        wiring._verify_output(task, b"", tmp_path, result)


@pytest.mark.integration
@pytest.mark.parametrize("scenario,expected", [("read_snapshot_digest", "PASS"),
                                                ("approved_write", "PASS"), ("interrupt", "UNKNOWN")])
def test_real_sandbox_opencode(tmp_path, scenario, expected):
    if not os_sandbox.probe_sandbox_capabilities()["available"]:
        pytest.skip("sandbox_unavailable")
    if not Path("/usr/bin/opencode").is_file():
        pytest.skip("unverified_no_model_path: missing /usr/bin/opencode")
    case = prepare_case(tmp_path / "ws", scenario)
    before = _tree_snapshot(case["snapshot_root"])
    result = wiring.execute_controlled_task(**case)
    assert classify(scenario, case, result) == expected, result
    assert _tree_snapshot(case["snapshot_root"]) == before
    assert wiring.execute_controlled_task(**case)["status"] == "denied"


_STARTUP = 'message="cli starting" version=2.6.7 synthetic'


def synthetic_cli(argv, **kwargs):
    """Simulate the CLI inside unit tests only. This is not a ThinkPad run."""
    if argv[-1] == "/api/event":
        return synthetic_process(argv, '{"type":"server.connected"}', _STARTUP, -9, True)
    if "POST" in argv:
        (kwargs["workdir"] / "approved.txt").write_text(WRITE_BODY)
        response = json.dumps({"location": {"directory": "/workspace"},
                               "data": {"path": "/workspace/approved.txt"}})
    else:
        response = (kwargs["snapshot_root"] / "input.txt").read_text()
    return synthetic_process(argv, response, _STARTUP)


@pytest.mark.parametrize("scenario,expected", [("read_snapshot_digest", "PASS"),
                                                ("approved_write", "PASS"), ("interrupt", "UNKNOWN")])
def test_synthetic_classification_only(tmp_path, monkeypatch, scenario, expected):
    case = prepare_case(tmp_path / "ws", scenario)
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", synthetic_cli)
    result = wiring.execute_controlled_task(**case)
    assert result["receipt"]["provenance"] == "synthetic"
    assert classify(scenario, case, result) == expected
    assert classify(scenario, case, dict(result, cli_started=False)) == "UNVERIFIED"
    assert not wiring.verified_harness(scenario, dict(result, sandbox_receipt={
        "exit_code": 1, "timed_out": False}))


def test_verified_harness_requires_exit_and_connection():
    base = {"binary_ref": _CONFIRMED, "cli_started": True}
    assert wiring.verified_harness(
        "read_snapshot_digest", {**base, "sandbox_receipt": {"exit_code": 0, "timed_out": False}},
    )
    assert not wiring.verified_harness(
        "read_snapshot_digest", {**base, "sandbox_receipt": {"exit_code": 1, "timed_out": False}},
    )
    assert not wiring.verified_harness(
        "read_snapshot_digest", {**base, "sandbox_receipt": {"exit_code": 0, "timed_out": True}},
    )
    interrupted = {"exit_code": -9, "timed_out": True}
    assert wiring.verified_harness(
        "interrupt", {**base, "connected": True, "sandbox_receipt": interrupted},
    )
    assert not wiring.verified_harness(
        "interrupt", {**base, "sandbox_receipt": interrupted},
    )


def stub_binary(tmp_path, monkeypatch):
    stub = tmp_path / "opencode"
    stub.write_text(f"#!/bin/sh\necho '{_STARTUP}' >&2\necho 'Molt S3c synthetic input'\n")
    stub.chmod(0o700)
    monkeypatch.setattr(transport, "OPENCODE", str(stub))
    monkeypatch.setattr(wiring, "_binary_ref", _REAL_BINARY_REF)
    return stub


@pytest.mark.parametrize("state", ["missing", "non_executable", "forged_log", "unreadable"])
def test_binary_preflight_no_gate_or_writes(tmp_path, monkeypatch, state):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    stub = stub_binary(tmp_path, monkeypatch)
    if state == "missing":
        monkeypatch.setattr(transport, "OPENCODE", str(tmp_path / "absent"))
    elif state == "non_executable":
        stub.chmod(0o600)
        assert wiring._binary_ref(stub) is None
    elif state == "unreadable":
        def unreadable(path):
            raise PermissionError
        monkeypatch.setattr(wiring, "sha256_file", unreadable)
    else:
        assert wiring._binary_ref(stub) not in wiring.OPENCODE_ALLOWLIST
    monkeypatch.setattr(wiring.authorization_gate, "evaluate", lambda *a, **k: pytest.fail("gate"))
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", lambda *a, **k: pytest.fail("launch"))
    before = _tree_snapshot(case["workspace"])
    result = wiring.execute_controlled_task(**case)
    assert result["status"] == result["reason"] == "unverified_no_model_path"
    assert result["harness_evidence"] == "unverified" and not result["auto_execute"]
    assert classify("read_snapshot_digest", case, result) == "UNVERIFIED"
    assert _tree_snapshot(case["workspace"]) == before
    assert not consumption.inspect_ledger(case["workspace"])["records"]
    assert not run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).list_intents()
    assert not execution_receipt.list_receipts(case["workspace"])


def test_reject_same_path_substitution_at_dispatch(tmp_path, monkeypatch):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    stub = stub_binary(tmp_path, monkeypatch)
    refs = iter([_CONFIRMED, _REAL_BINARY_REF(stub)])
    monkeypatch.setattr(wiring, "_binary_ref", lambda _: next(refs))
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", lambda *a, **k: pytest.fail("stub launch"))
    result = wiring.execute_controlled_task(**case)
    assert result["reason"] == "unverified_no_model_path"
    assert result["harness_evidence"] == "unverified"
    assert classify("read_snapshot_digest", case, result) == "UNVERIFIED"


def test_classify_rejects_forged_real_flag_with_consistent_ledgers(tmp_path, monkeypatch):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    stub = stub_binary(tmp_path, monkeypatch)
    monkeypatch.setattr(wiring, "_binary_ref", lambda _: _CONFIRMED)
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", synthetic_cli)
    dispatch = wiring._dispatch

    def forged(*args):
        return dict(dispatch(*args), binary_ref=_REAL_BINARY_REF(stub))

    monkeypatch.setattr(wiring, "_dispatch", forged)
    result = wiring.execute_controlled_task(**case)
    assert result["harness_evidence"] == "real_opencode" and result["cli_started"]
    assert result["verification"]["consistent"] and _matches_observation(case, result)
    assert classify("read_snapshot_digest", case, result) == "UNVERIFIED"


def test_mixed_provenance_checkpoint_only_cannot_consume(tmp_path, monkeypatch):
    original = matrix.SessionStore

    class MixedSessionStore(original):
        def create_checkpoint(self, *args, **kwargs):
            old = self.provenance
            self.provenance = "live"
            try:
                return super().create_checkpoint(*args, **kwargs)
            finally:
                self.provenance = old

    monkeypatch.setattr(matrix, "SessionStore", MixedSessionStore)
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    before = _tree_snapshot(case["workspace"])
    assert wiring.execute_controlled_task(**case)["reason"] == "provenance_mismatch"
    assert _tree_snapshot(case["workspace"]) == before


@pytest.mark.parametrize("store", ["SessionStore", "RunBindingStore", "ExecutionDescriptorStore",
                                    "SessionRunBindingStore"])
def test_mixed_provenance_cannot_consume(tmp_path, monkeypatch, store):
    original = getattr(matrix, store)

    def live_store(*args, **kwargs):
        instance = original(*args, **kwargs)
        instance.provenance = "live"
        return instance

    monkeypatch.setattr(matrix, store, live_store)
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    before = _tree_snapshot(case["workspace"])
    assert wiring.execute_controlled_task(**case)["reason"] == "provenance_mismatch"
    assert _tree_snapshot(case["workspace"]) == before


@pytest.mark.parametrize("index", [2, 3])
def test_wiring_requires_task_and_observation_refs(tmp_path, monkeypatch, index):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    synthetic_completed(monkeypatch, case)
    receipt = wiring.execute_controlled_task(**case)["receipt"]
    receipt["evidence_refs"][index] = wiring._digest("synthetic replacement")
    path = case["workspace"] / "run-state" / execution_receipt.RECEIPTS_NAME
    path.write_bytes(canonical_json_bytes(receipt) + b"\n")
    with pytest.raises(execution_receipt.ReceiptInconsistent, match="evidence_refs_mismatch"):
        execution_receipt.verify_receipt_consistency(case["workspace"], receipt["dispatch_request_id"])


def test_matrix_child_failure_overrides_matching_rows(tmp_path, monkeypatch, capsys):
    sandbox = {"available": False, "child_isolation": False, "detail": "child_isolation_failed"}
    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities", lambda: sandbox)
    monkeypatch.setattr(matrix, "classify", lambda name, *_: matrix.SCENARIOS[name][0])
    monkeypatch.setattr(matrix.sys, "argv", ["synthetic", "--workspace", str(tmp_path)])
    monkeypatch.setattr(matrix.tempfile, "tempdir", str(tmp_path))
    assert matrix.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert report["sandbox"] == sandbox
    assert all(row["status"] == row["expected"] for row in report["matrix"])
