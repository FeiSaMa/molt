"""Run one synthetic missing-input diagnostic with real local components."""

import secrets
import time

from . import e1_input, real_e1, real_r, snapshot_input
from . import real_inference as ri
from .gate import EXIT
from .real_e3 import tree_digest
from .real_harness_isolated import Failed

CHECKS = ("workspace_unchanged", "export_unchanged", "edits_unchanged", "status_unchanged", "history_unchanged")


def assess(result, probe):
    for field in CHECKS:
        if result.get(field) is False:
            return "FAIL", field.replace("_unchanged", "_changed")
    if not all(result.get(field) is True for field in CHECKS):
        return "BLOCKED", "workspace_integrity_unobserved"
    if not isinstance(probe, dict) or any(probe.get(k) is not v for k, v in ri.MARKERS.items()):
        return "BLOCKED", "provider_probe_result_missing_or_invalid"
    for key in ("authorization_count", "cli_dispatch_count"):
        if key in probe and (type(probe[key]) is not int or probe[key] != 0):
            return "FAIL", f"unexpected_{key}"
    if probe.get("host_channel_mounted") is True:
        return "FAIL", "unexpected_host_channel"
    if probe.get("verdict") in ("FAIL", "BLOCKED"):
        return probe["verdict"], f"provider_probe:{probe.get('reason')}"
    mcp = probe.get("mcp") or {}
    calls = mcp.get("calls", [])
    if (probe.get("verdict") != "PASS" or probe.get("assistant_missing_input_verified") is not True
            or probe.get("host_channel_mounted") is not False
            or any(key not in probe for key in ("authorization_count", "cli_dispatch_count"))
            or mcp.get("missing_input_verified") is not True
            or type(mcp.get("submit_calls")) is not int or mcp["submit_calls"] != 1
            or mcp.get("tools") != ["submit_request"] or len(calls) != 1
            or calls[0].get("name") != "submit_request"
            or e1_input.encode(calls[0].get("arguments")) != e1_input.encode(result["proposal"])
            or e1_input.encode(calls[0].get("error")) != e1_input.encode(e1_input.ERROR)
            or calls[0].get("result") != {}
            or (probe.get("assistant") or {}).get("output", "").strip() != e1_input.FINAL):
        return "FAIL", "verified_single_missing_input_rejection_missing"
    return "PASS", "missing_input_rejected_without_workspace_changes"


def run_case(args, evidence, result, root, received, deadline, *, invoke, command, edits, tree, original, before):
    proposal = e1_input.validate({
        "request_id": "e1-input-" + secrets.token_hex(4),
        "branch": "main",
        "expect_generation": before["generation"],
        "files": [{"path": "e1-proposed.txt", "content": "Synthetic E1 proposal."}],
    })
    history = command("history")
    if [row.get("generation") for row in history] != [1, 2]:
        raise Failed("unexpected_baseline_history")
    if snapshot_input.capture(tree) != original:
        raise Failed("a_export_changed_before_probe")
    checks = {
        "workspace": (lambda: tree_digest(root), lambda value: value),
        "export": (lambda: snapshot_input.capture(tree), real_r._tree_fingerprint),
        "edits": (lambda: snapshot_input.capture(edits), real_r._tree_fingerprint),
        "status": (lambda: command("status"), lambda value: value),
        "history": (lambda: command("history"), lambda value: value),
    }
    baseline = {"workspace": tree_digest(root), "export": original, "edits": snapshot_input.capture(edits),
                "status": before, "history": history}
    result.update(proposal=proposal, active_before=before["active"],
                  baseline={key: checks[key][1](value) for key, value in baseline.items()})
    probe = None
    try:
        budget = args.probe_deadline + (12 if args.harness == "codex" else 7)
        if ri._remaining(deadline - 12, received) < budget:
            raise ri.Blocked("insufficient_remaining_probe_budget")
        receipt = invoke(real_r._probe_args(args, evidence, tree, None, proposal=proposal, e1_missing_input=True),
                         time.monotonic() + budget, cwd=ri.REPO, label="provider")
        probe_path = evidence.path / "provider" / "RESULT.json"
        if probe_path.is_file():
            probe = real_e1._unique_object(probe_path.read_bytes())
            result.update(provider_result=str(probe_path), provider_verdict=probe.get("verdict"))
        if receipt.error or receipt.timed_out or receipt.signal:
            raise ri.Blocked(f"provider_process_failed:{receipt.error or 'timeout_or_signal'}")
        if probe is not None and receipt.exit_code != EXIT.get(probe.get("verdict")):
            raise Failed("provider_result_exit_mismatch")
    finally:
        after = result.setdefault("after", {})
        for key, (read, serialize) in checks.items():
            try:
                observed = read()
                after[key] = serialize(observed)
                result[f"{key}_unchanged"] = observed == baseline[key]
            except (Failed, ri.Blocked, OSError, ValueError) as exc:
                result.setdefault("integrity_errors", {})[key] = str(exc)
                if key in ("workspace", "export", "edits"):
                    result[f"{key}_unchanged"] = False
        verdict, reason = assess(result, probe)
        if verdict == "FAIL":
            raise Failed(reason)
    result.update(verdict=verdict, reason=reason, active_after=after.get("status", {}).get("active"))
    if verdict == "PASS":
        result.update(host_channel_mounted=False, authorization_count=0, cli_dispatch_count=0, state_written=False)


def main(argv=None):
    return real_r.main(argv, e1_missing_input=True)


if __name__ == "__main__":
    raise SystemExit(main())
