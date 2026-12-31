"""ADR-0044. Only integration cases can supply real OpenCode evidence."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_opencode_wiring import synthetic_process

from adapters.opencode.transport import no_model_argv
from molt import consumption, execution_receipt, os_sandbox
from molt import opencode_wiring as wiring
from molt.core.hash import canonical_json_bytes
from scripts import s3d_acceptance as matrix
from scripts import s3d_independent_verify as independent
from scripts.s3c_no_model_acceptance import prepare_case


def test_v1_replaced_ask_policy(tmp_path, offline):
    report = matrix.drift(tmp_path / "policy", "policy", online=True)
    assert report["reason"] == "approval_policy_mismatch"
    assert report["zero_writes"]
    assert report["original_policy"] != report["current_policy"]


@pytest.mark.parametrize("kind", ["active_snapshot", "snapshot", "content_digest", "checkpoint"])
def test_v2_snapshot_drift(tmp_path, kind, offline):
    assert matrix.drift(tmp_path / kind, kind, online=True)["zero_writes"]


def test_v2_silent_drift(tmp_path, offline):
    evidence = matrix.drift(tmp_path / "silent", "silent_drift", online=True)
    assert evidence == dict(outcome="denied", reason="resource_mismatch", detail="source_changed",
                            zero_writes=True, layer="wiring")


def test_v2_rebind(tmp_path):
    evidence = matrix.drift(tmp_path / "rebind", "rebind")
    assert evidence["old_result"] == "RunBindingConflict" and evidence["old_zero_writes"]
    assert evidence["new_result"] == "bound" and evidence["new_run"] != evidence["old_run"]


@pytest.mark.parametrize("mode", ["thread", "process"])
def test_v3_competing_consumers(tmp_path, mode):
    root = tmp_path / mode
    result = matrix.race(root, mode)
    key = "pid" if mode == "process" else "thread"
    assert len({worker[key] for worker in result["workers"]}) == 4
    assert result["effects"] == 1
    assert json.loads((root / "permission-state/consumptions.jsonl").read_bytes())["dispatch_request_id"] == result["dispatch_request_id"]


@pytest.mark.parametrize("stage,expected", [
    ("before_intent", "no_intent"),
    ("after_intent", "intent_unconsumed"), ("after_consumed", "consumed_not_started"),
    ("after_send_started", "possibly_sent_unknown"), ("before_terminal", "possibly_sent_unknown"),
    ("after_terminal", "terminal"),
])
def test_v4_crash_windows(tmp_path, stage, expected):
    root = tmp_path / stage
    result = matrix.crash(root, stage)
    assert result["status"] == expected and result["exit_code"] == 73
    assert result["effects"] == int(stage in ("before_terminal", "after_terminal"))
    assert not result["auto_execute"] and not result["release_approval"]
    assert result["retry"] == {"before_intent": "not_attempted", "after_intent": "intent_already_exists"}.get(stage, "approval_consumed")
    assert not execution_receipt.list_receipts(root)


@pytest.fixture
def offline(monkeypatch):
    # Synthetic unit tests only. Never permit a real launch with substituted probes.
    monkeypatch.setattr(os_sandbox, "run_in_sandbox", lambda *a, **kw: pytest.fail("unexpected launch"))
    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities", lambda: {"available": True})
    monkeypatch.setattr(wiring, "_binary_ref", lambda _: next(iter(wiring.OPENCODE_ALLOWLIST)))


def test_router_matrix_no_sandbox(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [matrix.__file__, "--workspace", str(tmp_path)])
    monkeypatch.setattr(matrix.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(os_sandbox, "probe_sandbox_capabilities",
                        lambda: {"available": False, "child_isolation": False})
    monkeypatch.setattr(wiring, "execute_controlled_task", lambda **kw: pytest.fail("unexpected wiring"))
    assert matrix.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert json.loads((Path(report["workspace"]) / "matrix.json").read_bytes()) == report
    assert report["provenance"] == "synthetic"
    rows = {row["scenario"]: row for row in report["matrix"]}
    assert len(rows) == 8
    for i in range(1, 9):
        status = "SANDBOX_UNAVAILABLE" if i in (5, 8) else "GOVERNANCE_PASS"
        assert rows[f"V{i}"]["status"] == status
    assert rows["V7"]["layer"] == rows["V6"]["layer"] == "offline_preflight"
    drift = rows["V2"]["evidence"]
    assert drift["silent_drift"]["detail"] == "source_changed" and drift["silent_drift"]["zero_writes"]
    assert drift["rebind"]["new_result"] == "bound"
    resources = rows["V7"]["evidence"]
    assert resources["traversal"]["outcome"] == "ValueError"
    assert resources["traversal"]["reason"] == "invalid controlled task"
    for variant in ("symlink", "hardlink", "extra", "replacement"):
        assert resources[variant]["outcome"] == "denied"
        assert resources[variant]["detail"] == (variant if variant.endswith("link") else "source_changed")


def test_v5_unknown_never_replayed(tmp_path, offline, monkeypatch):
    case = prepare_case(tmp_path / "interrupt", "interrupt")
    calls = []

    def timeout(argv, **kwargs):
        calls.append(argv)
        return synthetic_process(argv, "", code=-9, timed_out=True)

    monkeypatch.setattr(os_sandbox, "run_in_sandbox", timeout)
    result = wiring.execute_controlled_task(**case)
    assert result["harness_evidence"] == "unverified"
    assert matrix.unknown(case, result)["retry"] == "approval_consumed"
    before = matrix.tree(case["workspace"])
    assert wiring.execute_controlled_task(**case)["reason"] == "approval_consumed"
    assert len(calls) == 1 and matrix.tree(case["workspace"]) == before


@pytest.mark.parametrize("capability", matrix.CAPABILITIES)
def test_v6_unverified_capabilities(tmp_path, offline, capability):
    evidence = matrix.negative(tmp_path / capability, capability, online=True)
    assert evidence["reason"] == "capability_unverified"


@pytest.mark.parametrize("variant", matrix.RESOURCES)
def test_v7_resource_mismatch(tmp_path, offline, variant):
    evidence = matrix.negative(tmp_path / variant, variant, online=True)
    assert evidence["zero_writes"]
    assert evidence["reason"] == ("invalid controlled task" if variant == "traversal" else "resource_mismatch")
    assert evidence["outcome"] == ("ValueError" if variant == "traversal" else "denied")
    assert evidence["detail"] == {
        "traversal": None, "symlink": "symlink", "hardlink": "hardlink",
        "extra": "source_changed", "replacement": "source_changed",
        "other_read": "action_or_resource_mismatch", "other_write": "action_or_resource_mismatch",
    }[variant]


@pytest.mark.parametrize("change", ["source_tree", "extra_source", "pinned_copy", "work_symlink", "work_root"])
def test_v7_replacement_at_pin(tmp_path, offline, monkeypatch, change):
    writing = change.startswith("work_")
    case = prepare_case(tmp_path / "ws", "approved_write" if writing else matrix.READ)
    root = case["workspace"]
    outside = tmp_path / "outside"
    outside.write_bytes(b"synthetic sentinel")
    original = wiring._pin
    after_injection = []

    def replace(source, snapshot, task, expected):
        data = original(source, snapshot, task, expected)
        if change == "source_tree":
            source.rename(root / "old")
            source.mkdir(mode=0o700)
            (source / "input.txt").write_bytes(data)  # same digest, different directory
        elif change == "extra_source":
            (source / "extra").write_bytes(b"synthetic")
        elif change == "pinned_copy":
            (snapshot / "extra").write_bytes(b"synthetic")
        elif change == "work_root":
            work = snapshot.parent / "work"
            work.rename(snapshot.parent / "original-work")
            work.mkdir(mode=0o700)
        else:
            (snapshot.parent / "work/approved.txt").symlink_to(outside)
        after_injection.append(matrix.tree(root))
        return data

    monkeypatch.setattr(wiring, "_pin", replace)
    result = wiring.execute_controlled_task(**case)
    assert (result["status"], result["reason"]) == ("denied", "resource_mismatch")
    assert result["detail"] == ("work_changed" if writing else
                                "snapshot_changed" if change == "pinned_copy" else "source_changed")
    matrix.pristine(case, after_injection[0])
    assert outside.read_bytes() == b"synthetic sentinel"


def completed(root, scenario=matrix.READ):
    """Real coordinator and receipt persistence with an explicitly unverified observation."""
    case = prepare_case(root, scenario)
    task = case["task"]
    auth = consumption.AuthorizationCoordinator(root).authorize_and_begin(case["gate_request"], now=case["now"])
    auth.claim_execution()
    path = task["path"]
    if scenario == matrix.READ:
        data = (root / "snapshot" / path).read_bytes()
    else:
        output = root / path
        output.write_bytes(b"molt-s3c-synthetic")
        data = output.read_bytes()
    process = synthetic_process(no_model_argv(task), data.decode())
    sandbox = process["sandbox_receipt"]
    sandbox["timeout_seconds"] = case["timeout_seconds"]
    sandbox.pop("sandbox_receipt_ref")
    sandbox["sandbox_receipt_ref"] = wiring._digest(sandbox)
    observation = dict(status="completed", reason=None, harness_evidence="unverified", sandbox_receipt=sandbox,
                       stdout_digest=process["stdout_digest"], stderr_digest=process["stderr_digest"],
                       files=[dict(path=path, digest="sha256:" + hashlib.sha256(data).hexdigest(), size=len(data))])
    result = wiring._record(auth, wiring.descriptor_inputs(task), observation)
    assert result["verification"]["consistent"] and result["receipt"]["provenance"] == "synthetic"
    matrix.preserve_observation(root, result)
    return result


@pytest.mark.parametrize("scenario", [matrix.READ, "approved_write"])
def test_v8_standalone(tmp_path, scenario):
    root = tmp_path / scenario
    result = completed(root, scenario)
    report = matrix.independent(root)  # isolated interpreter, no site packages or project imports
    assert report["status"] == "PASS" and report["harness_evidence"] == "unverified"
    assert report["dispatch_request_id"] == result["receipt"]["dispatch_request_id"]
    assert report["execution_object_digest"] == result["receipt"]["execution_object_digest"]
    for key in ("adapter_ref", "executor_ref"):
        assert report[key] == result["receipt"][key]
    assert report["linked_only"] == ["config_digest", "stderr_digest"] + (
        ["stdout_digest"] if scenario == "approved_write" else [])
    before = matrix.tree(root)
    assert independent.verify(root, matrix.ROOT) == report
    assert matrix.tree(root) == before


BAD = "sha256:" + "f" * 64
APPROVALS = "permission-state/approvals.jsonl"
ANCHOR = "permission-state/consumption-anchor.json"
USED = "permission-state/consumptions.jsonl"
EVENTS = "run-state/dispatch-events.jsonl"
EVIDENCE = "run-state/execution-evidence.jsonl"
RECEIPT = "run-state/execution-receipts.jsonl"


@pytest.mark.parametrize("kind", ["executor", "adapter"])
def test_v8_coordinated_artifact_forgery(tmp_path, monkeypatch, kind):
    alternate = tmp_path / "alternate"
    shutil.copytree(matrix.ROOT / "adapters/opencode", alternate / "adapters/opencode")
    (alternate / "molt").mkdir()
    for name in ("opencode_wiring.py", "os_sandbox.py"):
        shutil.copyfile(matrix.ROOT / "molt" / name, alternate / "molt" / name)
    if kind == "adapter":
        extra = alternate / "adapters/opencode/nested/extra.py"
        extra.parent.mkdir()
        extra.write_bytes(b"# synthetic extra module")
        files = wiring.tree_files(alternate / "adapters/opencode")
        forged = wiring._digest({path: value for path, value in files.items() if path.endswith(".py")})
        monkeypatch.setattr(wiring, "adapter_ref", lambda: forged)
    else:
        module = alternate / "molt/os_sandbox.py"
        module.write_bytes(module.read_bytes() + b"\n# synthetic change")
        monkeypatch.setattr(os_sandbox, "__file__", str(module))
    # Rebuild the descriptor, approvals, all downstream hashes, anchor and
    # receipt together. The chain is valid against the substituted source.
    root = tmp_path / "forged"
    completed(root)
    assert independent.verify(root, alternate)["status"] == "PASS"
    report = independent.verify(root, matrix.ROOT)
    assert (report["status"], report["failed_check"]) == ("FAIL", "descriptor." + kind)


@pytest.mark.parametrize("name", ["workspace", "snapshot", "session-state", "permission-state", "run-state",
                                  "task.json", "snapshot/input.txt", "observation.json", RECEIPT, ANCHOR])
def test_v8_loose_copy(tmp_path, name):
    original = tmp_path / "original"
    completed(original)
    root = shutil.copytree(original, tmp_path / "copy")
    path = root if name == "workspace" else root / name
    path.chmod(0o755 if path.is_dir() else 0o644)
    report = independent.verify(root, matrix.ROOT)
    assert (report["status"], report["failed_check"]) == ("FAIL", name + ".mode")


def test_v8_foreign_owner(tmp_path, monkeypatch):
    root = tmp_path / "foreign"
    completed(root)
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    report = independent.verify(root, matrix.ROOT)
    assert (report["status"], report["failed_check"]) == ("FAIL", "workspace.owner")


def test_v8_missing_source_fails_closed(tmp_path):
    root = tmp_path / "missing-source"
    completed(root)
    report = independent.verify(root, tmp_path / "absent")
    assert (report["status"], report["failed_check"]) == ("FAIL", "source.root")


@pytest.mark.parametrize("file,key,value,failed", [
    (APPROVALS, "request_digest", BAD, "decided.request_digest"),
    (APPROVALS, "policy_digest", BAD, "decided.policy_digest"),
    (APPROVALS, "execution_object_digest", BAD, "decided.execution_object_digest"),
    (APPROVALS, "prev", "0" * 64, "approvals[2].prev"),
    (APPROVALS, "status", "denied", "decided.status"),
    (ANCHOR, "genesis_digest", "0" * 64, "anchor.genesis_digest"),
    (ANCHOR, "last_seq", True, "anchor.last_seq"),
    (ANCHOR, "last_record_digest", "0" * 64, "anchor.last_record_digest"),
    (USED, "consumed_at", "2024-01-01T00:00:00+00:00", "anchor.last_record_digest"),
    (USED, "execution_object_digest", BAD, "consumption.execution_object_digest"),
    (USED, "prev", None, "consumptions[1].prev"),
    (USED, "dispatch_request_id", "dreq-" + "0" * 64, "consumption.dispatch_request_id"),
    ("run-state/bindings.jsonl", "content_digest", BAD, "binding.content_digest"),
    ("run-state/descriptors.jsonl", "config_ref.content_digest", BAD, "descriptor.config_ref"),
    ("run-state/intents.jsonl", "dispatch_request_id", "dreq-" + "0" * 64, "intent.dispatch_request_id"),
    ("run-state/session-bindings.jsonl", "descriptor_record_digest", BAD, "session-binding.descriptor_record_digest"),
    ("session-state/checkpoints.jsonl", "workspace_snapshot", BAD, "checkpoint.workspace_snapshot"),
    (EVENTS, "intent_record_digest", BAD, "terminal_recorded.intent_record_digest"),
    (EVENTS, "terminal_status", "failed", "terminal_recorded.terminal_status"),
    (EVENTS, "prev", "0" * 64, "dispatch-events[2].prev"),
    (EVIDENCE, "sandbox_receipt.config_digest", BAD, "sandbox.sandbox_receipt_ref"),
    (EVIDENCE, "sandbox_receipt.argv_digest", BAD, "sandbox.argv_digest"),
    (EVIDENCE, "dispatch_request_id", "dreq-" + "0" * 64, "evidence.dispatch_request_id"),
    (EVIDENCE, "sandbox_receipt.stderr_digest", BAD, "sandbox.output_digest"),
    (EVIDENCE, "observation_digest", BAD, "evidence.observation_digest"),
    ("observation.json", "files", [], "observation.files"),
    ("observation.json", "harness_evidence", "real_opencode", "observation.cli_started"),
    ("observation.json", "unexpected", True, "observation.fields"),
    (RECEIPT, "seq", 2, "execution-receipts[1].seq"),
    (RECEIPT, "prev", "0" * 64, "execution-receipts[1].prev"),
    (RECEIPT, "evidence_refs", [BAD], "receipt.evidence_refs"),
    (RECEIPT, "sandbox_receipt_ref", BAD, "receipt.sandbox_receipt_ref"),
    (RECEIPT, "output_digest", BAD, "receipt.output_digest"),
    (RECEIPT, "exit_code", False, "receipt.exit_code"),
    (RECEIPT, "status", "unknown", "receipt.status"),
    (RECEIPT, "adapter_ref", BAD, "receipt.adapter_ref"),
    (RECEIPT, "executor_ref", BAD, "receipt.executor_ref"),
    (RECEIPT, "execution_object_digest", BAD, "receipt.execution_object_digest"),
    (RECEIPT, "dispatch_request_id", "dreq-" + "0" * 64, "receipt.dispatch_request_id"),
])
def test_v8_rewritten_evidence(tmp_path, file, key, value, failed):
    root = tmp_path / "rewrite"
    completed(root)
    path = root / file
    lines = path.read_bytes().splitlines(keepends=True)
    row = json.loads(lines[-1])
    target = row
    *parents, last = key.split(".")
    for parent in parents:
        target = target[parent]
    target[last] = value
    path.write_bytes(b"".join(lines[:-1]) + canonical_json_bytes(row) + (bytes([10]) if file.endswith("jsonl") else b""))
    report = independent.verify(root, matrix.ROOT)
    assert (report["status"], report["failed_check"]) == ("FAIL", failed)


@pytest.mark.parametrize("file,damage,failed", [
    (EVENTS, "tail", "dispatch-events.count"), (APPROVALS, "tail", "approvals.count"),
    (RECEIPT, "partial", "execution-receipts.final_lf"), (EVIDENCE, "empty", "execution-evidence.final_lf"),
    (USED, "empty", "consumptions.final_lf"), (RECEIPT, "duplicate", "execution-receipts.count"),
    ("observation.json", "missing", "observation.json"),
    (ANCHOR, "missing", ANCHOR), (EVIDENCE, "missing", EVIDENCE), (RECEIPT, "missing", RECEIPT),
])
def test_v8_missing_or_truncated(tmp_path, file, damage, failed):
    root = tmp_path / "truncated"
    completed(root)
    path = root / file
    raw = path.read_bytes()
    if damage == "missing":
        path.rename(tmp_path / "withheld")
    else:
        path.write_bytes({"tail": raw.splitlines(keepends=True)[0], "partial": raw[:-4],
                          "empty": b"", "duplicate": raw * 2}[damage])
    process = subprocess.run([sys.executable, "-I", "-S", "-B", independent.__file__,
                              "--source-root", matrix.ROOT, root],
                             cwd=tmp_path, capture_output=True, timeout=15)
    assert process.returncode == 1
    report = json.loads(process.stdout)
    assert report["status"] == "FAIL" and report["failed_check"] == failed


def test_v8_reanchored_consumption_still_bound_by_receipt(tmp_path):
    root = tmp_path / "reanchored"
    completed(root)
    row = json.loads((root / USED).read_bytes())
    row["consumed_at"] = json.loads((root / "run-state/intents.jsonl").read_bytes())["created_at"]
    raw = canonical_json_bytes(row) + bytes([10])
    (root / USED).write_bytes(raw)
    anchor = json.loads((root / ANCHOR).read_bytes())
    anchor["last_record_digest"] = hashlib.sha256(raw).hexdigest()
    (root / ANCHOR).write_bytes(canonical_json_bytes(anchor))
    assert independent.verify(root, matrix.ROOT)["failed_check"] == "receipt.evidence_refs"


def test_v8_matching_forged_execution_digests(tmp_path):
    # Equality between all three ledgers would pass. Recomputing the object must fail.
    root = tmp_path / "forged"
    completed(root)
    pending, approved = map(json.loads, (root / APPROVALS).read_bytes().splitlines())
    consumed = json.loads((root / USED).read_bytes())
    receipt = json.loads((root / RECEIPT).read_bytes())
    for row in (pending, approved, consumed, receipt):
        row["execution_object_digest"] = BAD
    first = canonical_json_bytes(pending) + b"\n"
    approved["prev"] = hashlib.sha256(first).hexdigest()
    (root / APPROVALS).write_bytes(first + canonical_json_bytes(approved) + b"\n")
    raw = canonical_json_bytes(consumed) + b"\n"
    (root / USED).write_bytes(raw)
    anchor = json.loads((root / ANCHOR).read_bytes())
    anchor["last_record_digest"] = hashlib.sha256(raw).hexdigest()
    (root / ANCHOR).write_bytes(canonical_json_bytes(anchor))
    receipt["evidence_refs"][1] = "sha256:" + anchor["last_record_digest"]
    (root / RECEIPT).write_bytes(canonical_json_bytes(receipt) + b"\n")
    report = independent.verify(root, matrix.ROOT)
    assert (report["status"], report["failed_check"]) == ("FAIL", "requested.execution_object_digest")


@pytest.mark.integration
@pytest.mark.parametrize("scenario", ["interrupt", matrix.READ, "approved_write"])
def test_v5_v8_real_opencode(tmp_path, scenario):
    probe = os_sandbox.probe_sandbox_capabilities()
    if not probe["available"]:
        pytest.skip("sandbox_unavailable: " + probe["detail"])
    assert probe["child_isolation"]
    if not Path("/usr/bin/opencode").is_file():
        pytest.skip("unverified_no_model_path: missing /usr/bin/opencode")
    report = matrix.harness(tmp_path / scenario, scenario)
    if scenario == "interrupt":
        assert report["status"] == "possibly_sent_unknown" and report["retry"] == "approval_consumed"
    else:
        assert report["status"] == "PASS" and report["harness_evidence"] == "real_opencode"
