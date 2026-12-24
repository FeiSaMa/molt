"""Observe one synthetic local harness transport disconnect without a submit grant."""

from __future__ import annotations

import hashlib
import secrets
import time
from contextlib import ExitStack
from pathlib import Path

from . import mcp_server, real_e1, real_r, snapshot_input, w_channel
from . import real_inference as ri
from .gate import EXIT
from .real_e3 import tree_digest
from .real_harness_isolated import Failed

CHECKS = ("workspace_unchanged", "export_unchanged", "b_export_unchanged", "edits_unchanged",
          "status_unchanged", "history_unchanged", "replay_no_write", "listener_closed")


def assess(result, probe, *, pending_drop_result=False):
    mode = "u2" if pending_drop_result else "u1"
    expected_reply = w_channel.U2_PENDING if pending_drop_result else w_channel.UNKNOWN
    if (any(result.get(key) is False for key in CHECKS) or result.get("host_receipt") is not None
            or any(type(result.get(key)) is not int or result[key] != 0
                   for key in ("authorization_count", "cli_dispatch_count"))):
        return "FAIL", f"{mode}_workspace_changed_or_unexpected_execution"
    if not all(result.get(key) is True for key in CHECKS):
        return "BLOCKED", f"{mode}_workspace_integrity_unobserved"
    if not isinstance(probe, dict) or any(probe.get(key) is not value for key, value in ri.MARKERS.items()):
        return "BLOCKED", f"{mode}_provider_probe_result_missing_or_invalid"
    if probe.get("verdict") in ("FAIL", "BLOCKED"):
        return probe["verdict"], f"provider_probe:{probe.get('reason')}"
    host_checks = ("proposal_matched", "replay_rejected", "replay_eof")
    if pending_drop_result:
        packet = w_channel.encode(expected_reply)
        if result.get("pending_sent") != {"sent_bytes": len(packet),
                                          "sent_sha256": hashlib.sha256(packet).hexdigest()}:
            return "FAIL", "u2_exact_pending_ack_not_sent"
        baseline = result.get("baseline", {}).get("status", {})
        after = result.get("after", {}).get("status", {})
        if (not result.get("snapshot_b") or result.get("active_before") != result["snapshot_b"]
                or any(state.get("active") != result["snapshot_b"] or state.get("generation") != 2
                       or state.get("pending_request", False) is not None for state in (baseline, after))):
            return "FAIL", "u2_b_generation_or_pending_state_invalid"
    else:
        host_checks += ("receipt_dropped",)
    count = result.get("provider_proposal_count")
    if (type(count) is not int or count != 1 or not all(result.get(key) is True for key in host_checks)
            or result.get("witness") != result.get("expected_witness") or not result.get("witness")):
        return "FAIL", f"{mode}_exact_unexecuted_proposal_or_transport_drop_missing"
    facts = probe.get("mcp")
    assistant = probe.get("assistant")
    if not isinstance(facts, dict) or not isinstance(assistant, dict):
        return "FAIL", f"{mode}_native_unknown_not_verified"
    calls = facts.get("calls", [])
    if not isinstance(calls, list) or not all(isinstance(call, dict) for call in calls):
        return "FAIL", f"{mode}_native_unknown_not_verified"
    if (probe.get("verdict") != "PASS" or probe.get("host_channel_mounted") is not True
            or probe.get("assistant_unknown_verified") is not True
            or assistant.get("output") != w_channel.LK_FINAL
            or type(facts.get("submit_calls")) is not int or facts["submit_calls"] != 1
            or facts.get("snapshot_read_verified") is not True or facts.get("submit_verified") is not True
            or facts.get("submit_receipt") != expected_reply
            or pending_drop_result and (probe.get("u2_pending_verified") is not True
                                        or facts.get("u2_pending_verified") is not True)
            or [call.get("name") for call in calls] != ["read_file", "submit_request"]
            or w_channel.encode(calls[1].get("arguments")) != w_channel.encode(result["proposal"])
            or calls[1].get("result") != mcp_server._tool_result(expected_reply, is_error=True)):
        return "FAIL", f"{mode}_native_unknown_not_verified"
    if pending_drop_result:
        return "PASS", "exact_proposal_acknowledged_without_execution_and_native_unknown_observed"
    return "PASS", "exact_proposal_dropped_without_authorization_or_execution_and_native_unknown_observed"


def run_case(args, evidence, result, root, received, deadline, *, invoke, command, edits, exports,
             tree, original, tokens, before, b_files, pending_drop_result=False):
    mode = "u2" if pending_drop_result else "u1"
    b_head = before["active"]
    history = command("history")
    if [row.get("generation") for row in history] != [1, 2]:
        raise Failed("unexpected_baseline_history")
    b_export = command("export", "--into", str(exports), "--", b_head)
    b_tree = Path(b_export["tree"])
    original_b = snapshot_input.capture(b_tree)
    if b_export.get("snapshot") != b_head or original_b[0] != b_files:
        raise Failed(f"{mode}_b_export_invalid")
    if snapshot_input.capture(tree) != original:
        raise Failed("a_export_changed_before_probe")
    proposal = w_channel.proposal_args({
        "request_id": f"{mode}-proposal-" + secrets.token_hex(12), "branch": "main",
        "expect_generation": 2, "expect_head": b_head,
        "files": [{"path": name, "content": text} for name, text in (
            (real_r.INDEX, f"Synthetic {mode.upper()} proposal.\n"), (real_r.TARGET, f"Synthetic {mode.upper()} change.\n"),
        )],
    })
    result.update(proposal=proposal, active_before=b_head)
    budget = args.probe_deadline + (12 if getattr(args, "harness", "opencode") == "codex" else 7)
    if ri._remaining(deadline - 12, received) < budget:
        raise ri.Blocked("insufficient_remaining_probe_budget")
    probe_limit = time.monotonic() + budget
    caller = w_channel.Caller(proposal, w_channel.read_result(original[0][real_r.TARGET]), None,
                              deadline=probe_limit, unknown_drop_reply=not pending_drop_result,
                              pending_drop_result=pending_drop_result)
    expected = {"received_bytes": len(caller.expected),
                "received_sha256": hashlib.sha256(caller.expected).hexdigest()}
    channel = root / "w-channel"
    probe = None
    listener = None
    try:
        with ExitStack() as stack:
            listener = w_channel.Listener(channel, caller, stack)
            checks = {
                "status": (lambda: command("status"), lambda value: value),
                "history": (lambda: command("history"), lambda value: value),
                "workspace": (lambda: tree_digest(root), lambda value: value),
                "export": (lambda: snapshot_input.capture(tree), real_r._tree_fingerprint),
                "b_export": (lambda: snapshot_input.capture(b_tree), real_r._tree_fingerprint),
                "edits": (lambda: snapshot_input.capture(edits), real_r._tree_fingerprint),
            }
            baseline = {"workspace": tree_digest(root), "export": original, "b_export": original_b,
                        "edits": snapshot_input.capture(edits), "status": before, "history": history}
            result["baseline"] = {key: checks[key][1](value) for key, value in baseline.items()}
            try:
                argv = real_r._probe_args(args, evidence, tree, tokens["A"], proposal=proposal,
                                          u1=not pending_drop_result, u2=pending_drop_result, channel_dir=channel)
                receipt = invoke(argv, probe_limit, cwd=ri.REPO, label="provider", on_poll=listener.poll)
                probe_path = evidence.path / "provider" / "RESULT.json"
                if probe_path.is_file():
                    probe = real_e1._unique_object(probe_path.read_bytes())
                    result.update(provider_result=str(probe_path), provider_verdict=probe.get("verdict"))
                if receipt.error or receipt.timed_out or receipt.signal:
                    result["provider_process_error"] = receipt.error or "timeout_or_signal"
                    probe = None
                if probe is not None and receipt.exit_code != EXIT.get(probe.get("verdict")):
                    raise Failed("provider_result_exit_mismatch")
            finally:
                listener.close_peer()
                host = dict(host_receipt=caller.receipt, authorization_count=caller.authorizations,
                            cli_dispatch_count=caller.cli_dispatches, provider_proposal_count=caller.attempts,
                            proposal_matched=caller.no_execution_decision == "matched", witness=caller.witness,
                            expected_witness=expected, receipt_dropped=listener.receipt_dropped)
                if pending_drop_result:
                    host.update(pending_sent=listener.pending_sent,
                                proposal_sha256=w_channel.digest(proposal) if caller.witness else None,
                                proposal_bytes=len(w_channel.encode(proposal)) if caller.witness else None)
                result.update(host)
                if caller.witness is not None:
                    try:
                        pre_replay = tree_digest(root)
                        replay = listener.replay(caller.expected)
                        result.update(replay_eof=replay == b"",
                                      replay_rejected=caller.no_execution_decision == "replay",
                                      replay_no_write=(caller.authorizations == caller.cli_dispatches == 0
                                                       and caller.attempts == host["provider_proposal_count"] + 1
                                                       and tree_digest(root) == pre_replay))
                    except (Failed, OSError, ValueError) as exc:
                        result.update(replay_no_write=False, replay_error=str(exc))
                else:
                    # Unobserved replay cannot pass, but still verify the workspace below.
                    result["replay_no_write"] = None
                after = result.setdefault("after", {})
                for key, (read, serialize) in checks.items():
                    try:
                        observed = read()
                        after[key] = serialize(observed)
                        result[f"{key}_unchanged"] = observed == baseline[key]
                    except (Failed, ri.Blocked, OSError, ValueError) as exc:
                        result.setdefault("integrity_errors", {})[key] = str(exc)
                        if key in ("workspace", "export", "b_export", "edits"):
                            result[f"{key}_unchanged"] = False
                real_r._record(evidence, f"{mode}-host.json", host | {key: result.get(key) for key in (
                    "replay_eof", "replay_rejected", "replay_no_write",
                )})
    finally:
        if listener is not None:
            result["listener_closed"] = listener.socket.fileno() == -1 and listener.peer is None
    facts = (probe or {}).get("mcp") or {}
    result.update(host_channel_mounted=(probe or {}).get("host_channel_mounted"), mcp=facts | {
        key: result.get(key) for key in ("authorization_count", "cli_dispatch_count", "provider_proposal_count")
    }, active_after=result.get("after", {}).get("status", {}).get("active"),
        assistant_unknown_verified=(probe or {}).get("assistant_unknown_verified"))
    if pending_drop_result:
        result.update(submit_calls=facts.get("submit_calls"), u2_pending_verified=facts.get("u2_pending_verified"))
    result["verdict"], result["reason"] = assess(result, probe, pending_drop_result=pending_drop_result)
    if result["verdict"] == "PASS":
        result["state_written"] = False


def main(argv=None):
    return real_r.main(argv, u1=True)


if __name__ == "__main__":
    raise SystemExit(main())
