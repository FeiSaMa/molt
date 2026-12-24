"""Run one synthetic OpenCode stale-generation diagnostic with real local components."""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
import time
from contextlib import ExitStack
from pathlib import Path

from . import real_e1, real_r, snapshot_input, w_channel
from . import real_inference as ri
from .gate import EXIT
from .real_harness_isolated import Failed

STATE_CHECKS = ("status_unchanged", "history_unchanged", "workspace_unchanged",
                "export_unchanged", "edits_unchanged")


def tree_digest(root):
    """Fingerprint the private tree, including CAS files, journal and entry identity."""
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise Failed("e3_tree_root_not_directory")
    entries = {".": (info.st_mode, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)}
    for directory, names, files in os.walk(root, onerror=_raise_walk_error):
        for name in sorted(names + files):
            path = Path(directory) / name
            info = path.lstat()
            kind = stat.S_IFMT(info.st_mode)
            if kind not in (stat.S_IFDIR, stat.S_IFREG, stat.S_IFSOCK):
                raise Failed("e3_unexpected_filesystem_entry")
            content = None
            if kind == stat.S_IFREG:
                with path.open("rb") as stream:
                    content = hashlib.file_digest(stream, "sha256").hexdigest()
            entries[path.relative_to(root).as_posix()] = (
                info.st_mode, info.st_dev, info.st_ino, info.st_nlink, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns, content,
            )
    return w_channel.digest(entries)


def _raise_walk_error(exc):
    raise exc


def assess(result, probe):
    receipt, proposal = result.get("host_receipt"), result.get("proposal")
    if any(result.get(key) is False for key in (*STATE_CHECKS, "replay_no_write")):
        return "FAIL", "e3_isolated_workspace_or_tree_changed"
    if result.get("cli_dispatch_count", 0) and not w_channel.stale_rejected(receipt, proposal):
        return "FAIL", "e3_cli_stale_rejection_unverified"
    if not isinstance(probe, dict) or any(probe.get(k) is not v for k, v in ri.MARKERS.items()):
        return "BLOCKED", "provider_probe_result_missing_or_invalid"
    if probe.get("verdict") in ("BLOCKED", "FAIL"):
        return probe["verdict"], f"provider_probe:{probe.get('reason')}"
    facts = probe.get("mcp")
    if (probe.get("verdict") != "PASS" or not isinstance(facts, dict)
            or not w_channel.stale_rejected(receipt, proposal)
            or any(type(result.get(key)) is not int or result[key] != 1 for key in (
                "authorization_count", "provider_proposal_count", "cli_dispatch_count",
            )) or type(facts.get("submit_calls")) is not int or facts["submit_calls"] != 1
            or facts.get("tool_call") != "PASS" or facts.get("submit_verified") is not True
            or facts.get("snapshot_read_verified") is not True
            or not w_channel.stale_rejected(facts.get("submit_receipt"), proposal)
            or w_channel.encode(facts["submit_receipt"]) != w_channel.encode(receipt)
            or probe.get("assistant_stale_rejection_verified") is not True):
        return "FAIL", "e3_native_rejection_does_not_match_host_observation"
    if any(result.get(key) is not True for key in (*STATE_CHECKS, "replay_rejected", "replay_no_write")):
        return "FAIL", "e3_workspace_or_replay_verification_missing"
    return "PASS", "native_stale_conflict_rejected_without_workspace_changes"


def run_case(args, evidence, result, root, received, deadline, *, invoke, command, version,
             prefix, workspace, edits, exports, tree, original, tokens, before, b_files):
    history = command("history")
    a_head, b_head = result["snapshot_a"], result["snapshot_b"]
    if ([row.get("generation") for row in history] != [1, 2]
            or [row.get("to") for row in history] != [a_head, b_head]
            or history[-1].get("previous_head") != a_head or before["branches"] != {"main": b_head}):
        raise Failed("e3_unexpected_baseline_history")
    exported = command("export", "--into", str(exports), "--", b_head)
    b_tree = Path(exported["tree"])
    if (exported.get("snapshot") != b_head or snapshot_input.capture(b_tree)[0] != b_files
            or snapshot_input.capture(tree) != original
            or tokens["C"] not in snapshot_input.capture(edits)[0][real_r.TARGET]):
        raise Failed("e3_unexpected_baseline_trees")
    proposed = original[0] | {real_r.TARGET: "Synthetic E3 proposed verification content.\n",
                              "e3-proposed.txt": "Synthetic E3 proposed change.\n"}
    proposal = w_channel.proposal_args({
        "request_id": "e3-proposal-" + secrets.token_hex(12), "branch": "main",
        "expect_generation": 1, "expect_head": a_head,
        "files": [{"path": name, "content": data} for name, data in sorted(proposed.items())],
    })
    staging = root / "e3-proposed"
    staging.mkdir(mode=0o700)
    for name, content in proposed.items():
        path = staging.joinpath(*snapshot_input.checked_path(name))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
    manifest = root / "e3-manifest.json"
    manifest.write_bytes(w_channel.encode(sorted(proposed)))

    def observe():
        return {"status": command("status"), "history": command("history"),
                "workspace": tree_digest(workspace), "export": tree_digest(exports),
                "edits": tree_digest(edits)}

    baseline = observe()
    if baseline["status"] != before or baseline["history"] != history:
        raise Failed("e3_baseline_changed")
    result.update(baseline=baseline, active_before=b_head, proposal=proposal,
                  proposal_sha256=w_channel.digest(proposal), cli_dispatch_count=0)
    probe_budget = args.probe_deadline + (12 if args.harness == "codex" else 7)
    if ri._remaining(deadline - 20, received) < probe_budget:
        raise ri.Blocked("insufficient_remaining_probe_budget")
    probe_limit = time.monotonic() + probe_budget

    def execute(granted):
        try:
            if observe() != baseline or w_channel.encode(granted) != w_channel.encode(proposal):
                raise Failed("e3_baseline_or_proposal_changed_before_dispatch")
            if snapshot_input.capture(staging)[0] != proposed or manifest.read_bytes() != w_channel.encode(sorted(proposed)):
                raise Failed("e3_staged_tree_changed")
            result["cli_dispatch_count"] += 1
            cli = version([*prefix, "--workspace", str(workspace), "commit-files",
                           "--root", str(staging), "--manifest", str(manifest),
                           "--branch", granted["branch"], "--activate",
                           "--expect-generation", str(granted["expect_generation"]),
                           "--expect-head", granted["expect_head"]])
            result.update(cli_exit=cli.exit_code, cli_stderr=cli.stderr.decode("utf-8", errors="replace"),
                          cli_error=cli.error, cli_timeout=cli.timed_out, cli_signal=cli.signal)
            result["after_cli"] = observe()
            return w_channel.stale_observation(cli, unchanged=result["after_cli"] == baseline)
        except (real_e1.DiagnosticError, ri.Blocked, TypeError, KeyError) as exc:
            raise Failed(str(exc)) from exc

    grant_deadline = probe_limit - min(15, args.probe_deadline / 2)
    caller = w_channel.Caller(proposal, w_channel.read_result(original[0][real_r.TARGET]),
                              execute, deadline=grant_deadline, e3_stale=True)
    probe = None
    channel = root / "e3-channel"
    with ExitStack() as stack:
        listener = w_channel.Listener(channel, caller, stack)
        argv = real_r._probe_args(args, evidence, tree, tokens["A"], proposal=proposal,
                                  e3=True, channel_dir=channel)
        try:
            provider = invoke(argv, probe_limit, cwd=ri.REPO, label="provider", on_poll=listener.poll)
            probe_path = evidence.path / "provider" / "RESULT.json"
            if probe_path.is_file():
                probe = real_e1._unique_object(probe_path.read_bytes())
                result.update(provider_result=str(probe_path), provider_verdict=probe.get("verdict"))
            if provider.error or provider.timed_out or provider.signal:
                result["provider_process_error"] = provider.error or "timeout_or_signal"
                probe = None
            elif probe is not None and provider.exit_code != EXIT.get(probe.get("verdict")):
                raise Failed("provider_result_exit_mismatch")
        finally:
            listener.close_peer()
            result.update(host_receipt=caller.receipt, authorization_count=caller.authorizations,
                          provider_proposal_count=caller.attempts, authorization_error=getattr(caller, "error", None))
            real_r._record(evidence, "e3-host.json", {"proposal": proposal, "host_receipt": caller.receipt,
                                                    "authorization_count": caller.authorizations})
            try:
                after = observe()
                result.update(after_probe=after, active_after=after["status"].get("active"))
                for name, value in baseline.items():
                    result[f"{name}_unchanged"] = after[name] == value
                if caller.authorizations:
                    replay = listener.replay(caller.expected)
                    after_replay = observe()
                    result.update(after_replay=after_replay, replay_receipt=replay,
                                  replay_rejected=replay == w_channel.rejection("w_grant_already_consumed"),
                                  replay_no_write=(caller.authorizations == 1 and result["cli_dispatch_count"] == 1
                                                   and after_replay == after))
            except (OSError, ValueError, real_e1.DiagnosticError, ri.Blocked, KeyError) as exc:
                raise Failed(f"e3_post_run_verification_failed:{exc}") from exc
    result["verdict"], result["reason"] = assess(result, probe)


def main(argv=None):
    return real_r.main(argv, e3=True)


if __name__ == "__main__":
    raise SystemExit(main())
