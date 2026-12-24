"""Run one synthetic caller-mediated W diagnostic with real local components."""

from __future__ import annotations

import secrets
import time
from contextlib import ExitStack
from pathlib import Path

from . import real_e1, real_r, snapshot_input, w_channel
from . import real_inference as ri
from .gate import EXIT
from .real_harness_isolated import Failed


def assess(result, probe):
    receipt = result.get("host_receipt")
    if result.get("export_unchanged") is False or result.get("edits_unchanged") is False:
        return "FAIL", "pinned_export_or_uncommitted_edits_changed"
    if result.get("baseline_unchanged") is False and not w_channel.success(receipt, result.get("proposal")):
        return "FAIL", "workspace_changed_without_verified_commit"
    if not isinstance(probe, dict) or any(probe.get(k) is not v for k, v in ri.MARKERS.items()):
        return "BLOCKED", "provider_probe_result_missing_or_invalid"
    if probe.get("verdict") in ("BLOCKED", "FAIL"):
        return probe["verdict"], f"provider_probe:{probe.get('reason')}"
    if (probe.get("verdict") != "PASS" or not w_channel.success(receipt, result.get("proposal"))
            or result.get("authorization_count") != 1 or result.get("provider_proposal_count") != 1):
        return "FAIL", "one_host_commit_not_verified"
    facts = probe.get("mcp") or {}
    if (facts.get("submit_calls") != 1 or facts.get("submit_verified") is not True
            or facts.get("snapshot_read_verified") is not True
            or w_channel.encode(facts.get("submit_receipt")) != w_channel.encode(receipt)
            or probe.get("assistant_commit_verified") is not True):
        return "FAIL", "native_receipt_does_not_match_host_commit"
    required = ("export_unchanged", "edits_unchanged", "b_unchanged", "w_files_exact",
                "state_advanced", "history_advanced", "replay_rejected", "replay_no_write",
                "audit_verified")
    if any(result.get(key) is not True for key in required):
        return "FAIL", "workspace_or_replay_verification_failed"
    return "PASS", "native_pinned_read_and_one_caller_authorized_commit_observed"


def run_case(args, evidence, result, root, received, deadline, *, invoke, command, version,
             prefix, workspace, edits, exports, tree, original, tokens, before, b_files, lk=False):
    history = command("history")
    if [row.get("generation") for row in history] != [1, 2]:
        raise Failed("unexpected_baseline_history")
    original_edits = snapshot_input.capture(edits)
    b_head = before["active"]
    # commit-files installs the entire listed tree. Keep B's unrelated files and
    # add the W file explicitly; the independent C directory is never a write input.
    w_files = b_files | {"w-submitted.txt": "Synthetic W change.\n"}
    # Avoid disclosing the live B token in the model prompt. Replace that file
    # explicitly as part of the complete new tree.
    w_files[real_r.TARGET] = "Synthetic W verification content.\n"
    request_id = "lk-" + secrets.token_hex(4) if lk and args.harness == "codex" else (
        "w-proposal-" + secrets.token_hex(12)
    )
    proposal = w_channel.proposal_args({
        "request_id": request_id, "branch": "main",
        "expect_generation": 2, "expect_head": b_head,
        "files": [{"path": name, "content": data} for name, data in sorted(w_files.items())],
    })
    result.update(status_before=before, history_before=history, proposal=proposal,
                  proposal_sha256=w_channel.digest(proposal), active_before=b_head)
    if snapshot_input.capture(tree) != original:
        raise Failed("a_export_changed_before_probe")
    probe_budget = args.probe_deadline + (12 if args.harness == "codex" else 7)
    if ri._remaining(deadline - 17, received) < probe_budget:
        raise ri.Blocked("insufficient_remaining_probe_budget")
    probe_limit = time.monotonic() + probe_budget

    if lk:
        result["cli_dispatch_count"] = 0

    def execute(granted):
        if command("status") != before:
            raise Failed("w_write_baseline_changed")
        staging = root / "w-edits"
        staging.mkdir(mode=0o700)
        files = {item["path"]: item["content"] for item in granted["files"]}
        manifest = root / "w-manifest.json"
        for name, content in files.items():
            path = staging.joinpath(*snapshot_input.checked_path(name))
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(content.encode("utf-8"))
        manifest.write_bytes(w_channel.encode(sorted(files)))
        result["w_cli_dispatch_attempted"] = True
        if lk:
            result["cli_dispatch_count"] += 1
        cli_receipt = version([*prefix, "--workspace", str(workspace), "commit-files",
                               "--root", str(staging), "--manifest", str(manifest),
                               "--branch", granted["branch"], "--activate", "--include-request-id",
                               "--expect-generation", str(granted["expect_generation"]),
                               "--expect-head", granted["expect_head"]])
        result["w_cli_exit"] = cli_receipt.exit_code
        if not cli_receipt.ok:
            raise Failed("w_cli_commit_exit_unverified")
        committed = real_e1._unique_object(cli_receipt.stdout)
        result["w_cli_result"] = committed
        snapshot = committed["snapshot"]
        state = command("status")
        if (committed.get("changed") is not True or state.get("state_id") != before["state_id"]
                or state.get("active") != snapshot or state.get("branches") != {"main": snapshot}
                or state.get("current") != committed.get("current")
                or state.get("pending_request", False) is not None):
            raise Failed("w_cli_state_receipt_mismatch")
        return {"cli_exit": cli_receipt.exit_code, "generation": state["generation"],
                "cli_invoked": True, "state_written": True, "snapshot": snapshot, "active": state["active"]}

    def guarded_execute(granted):
        try:
            return execute(granted)
        except (real_e1.DiagnosticError, KeyError, TypeError) as exc:
            raise Failed(str(exc)) from exc

    caller = w_channel.Caller(proposal, w_channel.read_result(original[0][real_r.TARGET]),
                              guarded_execute, deadline=probe_limit - 12, lk_drop_local_receipt=lk)
    probe = None
    channel = root / "w-channel"
    with ExitStack() as stack:
        listener = w_channel.Listener(channel, caller, stack)
        argv = real_r._probe_args(args, evidence, tree, tokens["A"], proposal=proposal,
                                  w=not lk, lk=lk, channel_dir=channel)
        try:
            provider = invoke(argv, probe_limit, cwd=ri.REPO, label="provider", on_poll=listener.poll)
            probe_path = evidence.path / "provider" / "RESULT.json"
            if probe_path.is_file():
                probe = real_e1._unique_object(probe_path.read_bytes())
                result.update(provider_result=str(probe_path), provider_verdict=probe.get("verdict"))
            if provider.error or provider.timed_out or provider.signal:
                if lk:
                    result["provider_process_error"] = provider.error or "timeout_or_signal"
                    probe = None
                else:
                    raise ri.Blocked(f"provider_process_failed:{provider.error or 'timeout_or_signal'}")
            if probe is not None and provider.exit_code != EXIT.get(probe.get("verdict")):
                raise Failed("provider_result_exit_mismatch")
        finally:
            listener.close_peer()
            result.update(host_receipt=caller.receipt, authorization_count=caller.authorizations,
                          provider_proposal_count=caller.attempts, authorization_error=getattr(caller, "error", None))
            if lk:
                result.update(receipt_dropped=listener.receipt_dropped,
                              host_channel_mounted=(probe or {}).get("host_channel_mounted"),
                              submit_calls=((probe or {}).get("mcp") or {}).get("submit_calls"),
                              assistant_unknown_verified=(probe or {}).get("assistant_unknown_verified"))
                if args.harness == "codex":
                    result["mcp"] = dict((probe or {}).get("mcp") or {},
                                         authorization_count=caller.authorizations,
                                         provider_proposal_count=caller.attempts,
                                         cli_dispatch_count=result["cli_dispatch_count"])
            real_r._record(evidence, "w-host.json", {"proposal": proposal, "host_receipt": caller.receipt,
                                                   "authorization_count": caller.authorizations})
            result["export_unchanged"] = snapshot_input.capture(tree) == original
            result["edits_unchanged"] = snapshot_input.capture(edits) == original_edits
            after = command("status")
            after_history = command("history")
            result.update(status_after=after, history_after=after_history, active_after=after.get("active"),
                          baseline_unchanged=after == before and after_history == history)
            if caller.authorizations:
                try:
                    replay = listener.replay(caller.expected)
                    result.update(replay_receipt=replay, replay_rejected=replay == w_channel.rejection(
                        "w_grant_already_consumed"))
                except (OSError, ValueError) as exc:
                    result.update(replay_rejected=False, replay_error=str(exc))
                result["replay_no_write"] = (caller.authorizations == 1 and command("status") == after
                                             and command("history") == after_history)
    if w_channel.success(caller.receipt, proposal):
        snapshot = caller.receipt["snapshot"]
        result["state_advanced"] = (after.get("state_id") == before["state_id"]
                                     and after.get("generation") == 3 and after.get("active") == snapshot
                                     and after.get("branches") == {"main": snapshot})
        event = result["w_cli_result"]["event"]
        result["history_advanced"] = (len(after_history) == 3 and after_history[:2] == history
                                       and after_history[-1].get("generation") == 3
                                       and after_history[-1].get("previous_head") == b_head
                                       and after_history[-1].get("to") == snapshot
                                       and after_history[-1].get("event") == event)
        if lk:
            receipt = result["w_cli_result"]
            request_id = receipt.get("request_id")
            if not isinstance(request_id, str) or not request_id:
                raise Failed("lk_original_kernel_request_id_missing")
            result["molt_kernel_request_id"] = request_id
            result["original_request_status"] = command("request-status", request_id)
            result["original_request_verified"] = (
                result["original_request_status"] == {"status": "committed", "result": receipt["current"]}
            )
        audit = command("audit", event)
        audited = audit.get("evidence") if isinstance(audit, dict) else None
        result["audit_verified"] = (isinstance(audited, dict) and audited.get("action") == "commit"
                                    and audited.get("from") == b_head and audited.get("to") == snapshot
                                    and audited.get("active_after") == snapshot)
        for label, head, expected in (("b_unchanged", b_head, b_files), ("w_files_exact", snapshot, w_files)):
            exported = command("export", "--into", str(exports), "--", head)
            result[label] = (exported.get("snapshot") == head
                             and snapshot_input.capture(Path(exported["tree"]))[0] == expected)
    if lk:
        from . import real_lk

        result["verdict"], result["reason"] = real_lk.assess(result, probe)
    else:
        result["verdict"], result["reason"] = assess(result, probe)


def main(argv=None):
    return real_r.main(argv, w=True)


if __name__ == "__main__":
    raise SystemExit(main())
