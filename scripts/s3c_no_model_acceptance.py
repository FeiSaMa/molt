"""Run the four ADR-0043 no-model scenarios in new synthetic workspaces."""

import argparse
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from molt import (  # noqa: E402
    consumption,
    execution_receipt,
    opencode_wiring,
    os_sandbox,
    permissions,
    run_intent,
)
from molt.core.hash import canonical_json_bytes, content_hash, sha256_bytes  # noqa: E402
from molt.isolated_executor import compute_snapshot_tree_digest  # noqa: E402
from molt.run_binding import RunBindingStore  # noqa: E402
from molt.run_descriptor import ExecutionDescriptorStore  # noqa: E402
from molt.session_run import SessionRunBindingStore, line_digest  # noqa: E402
from molt.session_state import SessionStore  # noqa: E402

SCOPE = "sha256:" + content_hash("s3c-synthetic")
SCENARIOS = {
    "read_snapshot_digest": ("PASS", {"type": "read_snapshot_digest", "path": "input.txt"}),
    "unauthorized_read": ("DENIED", {"type": "read_snapshot_digest", "path": "outside.txt"}),
    "approved_write": ("PASS", {"type": "approved_write", "path": "approved.txt"}),
    "interrupt": ("UNKNOWN", {"type": "interrupt"}),
}


def write_private(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(data)


def prepare_case(workspace, scenario, *, approve=True):
    """Only for fresh synthetic fixtures. No caller-provided rules or approval material."""
    workspace.mkdir(mode=0o700)
    task = SCENARIOS[scenario][1].copy()
    write_private(workspace / "task.json", canonical_json_bytes(task))
    source = workspace / "snapshot"
    source.mkdir(mode=0o700)
    if task["type"] == "read_snapshot_digest":
        write_private(source / "input.txt", b"Molt S3c synthetic input\n")
    content = compute_snapshot_tree_digest(source)
    snapshot = "sha256:" + content_hash({"synthetic": content})
    sessions = SessionStore(workspace, provenance="synthetic")
    session = sessions.create_session()["session_id"]
    checkpoint = sessions.create_checkpoint(session, workspace_snapshot=snapshot)["checkpoint_id"]
    run = f"run-{uuid4()}"
    binding = RunBindingStore(workspace, scope=SCOPE, provenance="synthetic").bind(
        run, snapshot=snapshot, generation=1, content_digest=content,
    )
    descriptor = ExecutionDescriptorStore(workspace, scope=SCOPE, provenance="synthetic").register(
        run, **opencode_wiring.descriptor_inputs(task),
    )
    SessionRunBindingStore(workspace, SCOPE, "synthetic").bind(session, checkpoint, run)
    action = "fs.write" if scenario == "approved_write" else "fs.read"
    body = {"subject_id": "synthetic-agent", "session_id": session, "action": action,
            "resources": ["workspace:" + task.get("path", "events")], "run_ref": None}
    allowed = {"approved_write": "approved.txt", "interrupt": "events"}.get(scenario, "input.txt")
    rules = [{"id": "synthetic-ask", "action": action, "resource": "workspace:" + allowed,
              "effect": "ask", "scope": "project", "order": 1}]
    policy = permissions.policy_digest(rules)
    approval = f"apr-{uuid4()}"
    now = datetime.now(UTC)
    consumption.initialize_consumption_ledger(workspace, now=now)
    if scenario != "unauthorized_read":
        digest = permissions.compute_execution_object_digest(
            **body, scope=SCOPE, checkpoint_id=checkpoint, run_id=run, snapshot=snapshot,
            content_digest=content, binding_record_digest=line_digest(binding),
            descriptor_record_digest=line_digest(descriptor), policy_digest=policy,
            request_digest=permissions.compute_request_digest(body, policy_digest=policy),
        )
        store = permissions.ApprovalStore(workspace)
        store.request(approval, **body, evaluation=permissions.evaluate(body, rules),
                      policy_digest=policy, execution_object_digest=digest, now=now)
        if approve:
            store.decide(approval, approver_id="synthetic-reviewer", decision="approve",
                         policy_digest=policy, now=datetime.now(UTC))
    request = {**body, "checkpoint_id": checkpoint, "run_id": run, "approval_id": approval,
               "rules": rules, "snapshot_material": {"snapshot": snapshot, "content_digest": content,
                                                     "snapshot_committed": True}}
    return {"workspace": workspace, "gate_request": request, "task": task,
            "now": lambda: datetime.now(UTC), "snapshot_root": source,
            "timeout_seconds": 4 if scenario == "interrupt" else 15}


def _matches_observation(case, result):
    receipt = result["receipt"]
    request = receipt["dispatch_request_id"]
    evidence = execution_receipt.get_evidence(case["workspace"], request)
    sandbox = result["sandbox_receipt"].copy()
    ref = sandbox.pop("sandbox_receipt_ref")
    streams = {key: result[key] for key in ("stdout_digest", "stderr_digest")}
    observation = {k: v for k, v in result.items()
                   if k not in ("receipt", "verification", "recovery", "auto_execute")}
    return (
        evidence is not None and evidence["sandbox_receipt"] == result["sandbox_receipt"]
        and receipt == execution_receipt.get_receipt(case["workspace"], request)
        and receipt["run_id"] == case["gate_request"]["run_id"]
        and receipt["status"] == result["status"]
        and compute_snapshot_tree_digest(case["snapshot_root"]) == receipt["content_digest"]
        and ref == receipt["sandbox_receipt_ref"] == "sha256:" + content_hash(sandbox)
        and receipt["output_digest"] == sandbox["output_digest"] == "sha256:" + content_hash(streams)
        and "sha256:" + content_hash(case["task"]) in receipt["evidence_refs"]
        and "sha256:" + content_hash(observation) == evidence["observation_digest"]
        and evidence["observation_digest"] in receipt["evidence_refs"]
    )


def classify(scenario, case, result):
    workspace = case["workspace"]
    intents = run_intent.DispatchIntentStore(workspace, scope=SCOPE)
    if result["status"] == "denied" and result["reason"] == "permission_denied":
        ledger = consumption.inspect_ledger(workspace)
        if (scenario == "unauthorized_read" and ledger["initialized"] and not ledger["records"]
                and not intents.list_intents() and not execution_receipt.list_receipts(workspace)):
            return "DENIED"
    if result["reason"] == "sandbox_unavailable":
        return "SANDBOX_UNAVAILABLE"
    if (result["harness_evidence"] == "real_opencode" and not result["auto_execute"]
            and opencode_wiring.verified_harness(scenario, result)
            and _matches_observation(case, result)):
        if (scenario in ("read_snapshot_digest", "approved_write") and result["status"] == "completed"
                and result["verification"]["consistent"] and result["files"]):
            data = (b"Molt S3c synthetic input\n" if scenario == "read_snapshot_digest"
                    else b"molt-s3c-synthetic")
            if result["files"] == [{"path": case["task"]["path"], "size": len(data),
                                    "digest": "sha256:" + sha256_bytes(data)}]:
                return "PASS"
        if scenario == "interrupt" and result["status"] == "unknown" and result.get("connected"):
            report = intents.recover(case["gate_request"]["run_id"])
            if (report["run_status"] == "unknown" and report["dispatch_status"] == "possibly_sent"
                    and result["recovery"] == consumption.RECOVER_POSSIBLY_SENT_UNKNOWN):
                return "UNKNOWN"
    return "UNVERIFIED"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path(tempfile.gettempdir()),
                        help="existing external test directory for a NEW private evidence subdirectory")
    args = parser.parse_args()
    parent = args.workspace.resolve(strict=True)
    if parent.is_relative_to(ROOT) or not parent.is_dir():
        parser.error("use a test directory outside this worktree")
    root = Path(tempfile.mkdtemp(prefix="molt-s3c-matrix-", dir=parent))
    tempfile.tempdir = str(root)
    sandbox = os_sandbox.probe_sandbox_capabilities()
    rows = []
    for scenario, (expected, _) in SCENARIOS.items():
        try:
            case = prepare_case(root / scenario, scenario)
            evidence = opencode_wiring.execute_controlled_task(**case)
            status = classify(scenario, case, evidence)
            observed = evidence["reason"] or evidence["status"]
        except Exception as exc:
            # Never echo argv, output, environment or credentials. No retry.
            observed, status = type(exc).__name__, "UNVERIFIED"
            evidence = {"harness_evidence": "unverified", "auto_execute": False}
        rows.append(dict(scenario=scenario, expected=expected, observed=observed,
                         status=status, evidence=evidence))
    report = {"provenance": "synthetic", "workspace": str(root), "sandbox": sandbox, "matrix": rows}
    (root / "matrix.json").write_bytes(canonical_json_bytes(report) + b"\n")
    print(json.dumps(report, indent=2))
    return int(sandbox.get("available") is not True or sandbox.get("child_isolation") is not True
               or any(row["status"] != row["expected"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
