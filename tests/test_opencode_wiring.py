"""Synthetic ledger tests and separately gated real OpenCode/bwrap cases."""

import json
import os
import re
from pathlib import Path

import pytest
from test_consumption import _tree_snapshot

from adapters.opencode.transport import WRITE_BODY, no_model_argv
from molt import consumption, execution_receipt, os_sandbox, run_intent
from molt import opencode_wiring as wiring
from molt.core.hash import content_hash, sha256_bytes, sha256_file
from scripts.s3c_no_model_acceptance import SCOPE, _matches_observation, classify, prepare_case


@pytest.fixture(autouse=True)
def _default_probe_available(monkeypatch, request):
    # Unit tests exercise the flow on hosts without bwrap; the two
    # pre-check/launch-time probes are overridden explicitly where tested.
    if request.node.get_closest_marker("integration"):
        return
    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities", lambda: {"available": True})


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


def synthetic_completed(monkeypatch, case):
    """Exercise terminal and receipt plumbing only. Cannot be a matrix PASS."""
    calls = []

    def observe(argv, task, data, snapshot, work, timeout):
        assert recover(case)["status"] == consumption.RECOVER_POSSIBLY_SENT_UNKNOWN
        assert snapshot != case["snapshot_root"] and (snapshot / task["path"]).read_bytes() == data
        assert not os.listdir(work) and argv == no_model_argv(task)
        calls.append(work)
        now = case["now"].isoformat()
        streams = {"stdout_digest": "sha256:" + sha256_bytes(data),
                   "stderr_digest": "sha256:" + sha256_bytes(b"")}
        sandbox = {"exit_code": 0, "started_at": now, "finished_at": now,
                   "output_digest": "sha256:" + content_hash(streams)}
        sandbox["sandbox_receipt_ref"] = "sha256:" + content_hash(sandbox)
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


def test_no_retry_after_receipt_failure(tmp_path, monkeypatch):
    case = prepare_case(tmp_path / "ws", "read_snapshot_digest")
    calls = synthetic_completed(monkeypatch, case)

    def fail(*args):
        raise execution_receipt.ReceiptPersistenceError("synthetic disk failure")

    monkeypatch.setattr(execution_receipt, "record_receipt", fail)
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

    monkeypatch.setattr(wiring, "_binary_ref", lambda _: "sha256:" + content_hash("synthetic"))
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
        return dict(timed_out=timed_out, exit_code=code, stdout="", stderr="",
                    stdout_digest="", stderr_digest="", sandbox_receipt={
                        "sandbox_receipt_ref": "sha256:" + content_hash("synthetic"),
                        "exit_code": code,
                    })

    monkeypatch.setattr(wiring, "_binary_ref", lambda _: "sha256:" + content_hash("synthetic"))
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
