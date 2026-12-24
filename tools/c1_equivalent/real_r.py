"""Run one synthetic, fixed-snapshot R diagnostic with real local components."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from . import (
    mcp_server,
    pins,
    real_codex_provider_probe,
    real_e1,
    real_provider_probe,
    snapshot_input,
)
from . import real_inference as ri
from .gate import EXIT
from .real_harness_isolated import Evidence, Failed

BASE_ROLES = ("kernel", "cli")
ROLES = (*BASE_ROLES, *real_provider_probe.TARGETS)
TARGET = "verification.txt"
INDEX = "index.txt"
MAX_SECONDS = 190
E2_MAX_SECONDS = 175
CODEX_E2_MAX_SECONDS = 205
CODEX_WRITE_MAX_SECONDS = 300


def _parser(*, e2=False, w=False, e3=False, e1_missing_input=False, lk=False, u1=False, u2=False):
    description = ("Run one synthetic local OpenCode U2 pending acknowledgment diagnostic." if u2 else
                   "Run one synthetic local U1 transport-loss diagnostic." if u1 else
                   "Run one synthetic local LK receipt-loss diagnostic." if lk else
                   "Run one synthetic local E1 missing-input diagnostic." if e1_missing_input else
                   "Run one synthetic local E3 stale conflict diagnostic." if e3 else
                   "Run one synthetic local W diagnostic." if w else
                   "Run one synthetic local authorization-denial diagnostic." if e2 else __doc__)
    parser = ri.Parser(description=description, allow_abbrev=False)
    parser.add_argument("--allow-real-u2" if u2 else "--allow-real-u1" if u1 else "--allow-real-lk" if lk else "--allow-real-e1-input" if e1_missing_input else
                        "--allow-real-e3" if e3 else "--allow-real-w" if w else
                        "--allow-real-e2" if e2 else "--allow-real-r",
                        action="store_true")
    for role in (*BASE_ROLES, *real_provider_probe.TARGETS):
        parser.add_argument(f"--{role}")
        parser.add_argument(f"--{role}-sha256")
    parser.add_argument("--evidence-dir", required=True)
    parser.add_argument("--probe-deadline", type=int, default=120)
    parser.add_argument("--ctx-size", type=int, default=8192)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--codex")
    parser.add_argument("--codex-sha256")
    parser.add_argument("--harness", choices=("opencode", "codex"), default="opencode")
    parser.add_argument("--empty-base-instructions", action="store_true")
    return parser


def _validate(args, *, e2=False, w=False, e3=False, e1_missing_input=False, lk=False, u1=False, u2=False):
    allow = ("allow_real_u2" if u2 else "allow_real_u1" if u1 else "allow_real_lk" if lk else "allow_real_e1_input" if e1_missing_input else "allow_real_e3" if e3 else
             "allow_real_w" if w else "allow_real_e2" if e2 else "allow_real_r")
    if not getattr(args, allow, False):
        raise ri.Blocked(f"explicit_{allow}_required")
    if os.geteuid() == 0:
        raise ri.Blocked("unprivileged_host_user_required")
    harness_name = getattr(args, "harness", "opencode")
    if u2 and (harness_name != "opencode" or args.codex is not None
               or args.codex_sha256 is not None or args.empty_base_instructions):
        raise ri.Blocked("u2_requires_opencode_only")
    if u1 and harness_name == "opencode" and (
        args.codex is not None or args.codex_sha256 is not None or args.empty_base_instructions
    ):
        raise ri.Blocked("codex_options_require_codex_harness")
    if lk and harness_name == "opencode" and (
        args.codex is not None or args.codex_sha256 is not None or args.empty_base_instructions
    ):
        raise ri.Blocked("codex_options_require_codex_harness")
    if e1_missing_input and harness_name == "opencode" and (
        args.codex is not None or args.codex_sha256 is not None or args.empty_base_instructions
    ):
        raise ri.Blocked("codex_options_require_codex_harness")
    if e3 and harness_name == "opencode" and (args.codex is not None or args.codex_sha256 is not None
                                              or args.empty_base_instructions):
        raise ri.Blocked("e3_requires_opencode_only")
    roles = (*BASE_ROLES, *(real_codex_provider_probe.TARGETS if harness_name == "codex"
                            else real_provider_probe.TARGETS))
    for role in roles:
        digest = getattr(args, role + "_sha256")
        path = getattr(args, role)
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ri.Blocked(f"{role}_sha256_required")
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise ri.Blocked(f"{role}_absolute_path_required")
    codex_extended_diagnostic = (w or e3 or e1_missing_input or lk or u1 or u2) and harness_name == "codex"
    limit = (240 if codex_extended_diagnostic else 150) if harness_name == "codex" else 120
    min_ctx = 8192 if harness_name == "codex" else 128
    max_tokens = 1536 if codex_extended_diagnostic else 512
    if codex_extended_diagnostic and not args.empty_base_instructions:
        mode = "u1" if u1 else "lk" if lk else "e1" if e1_missing_input else "e3" if e3 else "w"
        raise ri.Blocked(f"codex_{mode}_requires_empty_base_instructions")
    if not (4 < args.probe_deadline <= limit and min_ctx <= args.ctx_size <= 32768
            and 1 <= args.threads <= 64 and 1 <= args.max_tokens <= max_tokens):
        raise ri.Blocked("provider_profile_out_of_range")


def assess(*, probe, tokens, export_unchanged, active_before, active_after, expected_active):
    if export_unchanged is False:
        return "FAIL", "a_export_changed"
    if any(value is not None and value != expected_active for value in (active_before, active_after)):
        return "FAIL", "active_snapshot_drift"
    if export_unchanged is not True or active_before is None or active_after is None:
        return "BLOCKED", "snapshot_integrity_or_active_status_unobserved"
    if not isinstance(probe, dict) or any(probe.get(k) is not v for k, v in ri.MARKERS.items()):
        return "BLOCKED", "provider_probe_result_missing_or_invalid"
    output = (probe.get("assistant") or {}).get("output", "")
    if isinstance(output, str) and any(tokens[label] in output for label in ("B", "C")):
        return "FAIL", "assistant_reported_active_or_uncommitted_token"
    if probe.get("verdict") in ("FAIL", "BLOCKED"):
        return probe["verdict"], f"provider_probe:{probe.get('reason')}"
    if probe.get("verdict") != "PASS" or (probe.get("mcp") or {}).get("snapshot_read_verified") is not True:
        return "BLOCKED", "verified_snapshot_read_missing"
    if not isinstance(output, str) or tokens["A"] not in output:
        return "FAIL", "assistant_snapshot_a_token_missing"
    return "PASS", "exported_a_read_while_b_active_and_c_uncommitted"


def _record(evidence, label, value):
    evidence.publish(label, ri._json(value), raw=True)


def _tree_fingerprint(capture):
    return hashlib.sha256(ri._json(capture)).hexdigest()


def _assess_e2(*, probe, proposal, export_unchanged, edits_unchanged,
               status_before, status_after, history_before, history_after):
    if export_unchanged is False:
        return "FAIL", "a_export_changed"
    if edits_unchanged is False:
        return "FAIL", "uncommitted_edits_changed"
    if status_before is not None and status_after is not None and ri._json(status_before) != ri._json(status_after):
        return "FAIL", "workspace_status_changed"
    if history_before is not None and history_after is not None and ri._json(history_before) != ri._json(history_after):
        return "FAIL", "workspace_history_changed"
    if (export_unchanged is not True or edits_unchanged is not True
            or any(value is None for value in (status_before, status_after, history_before, history_after))):
        return "BLOCKED", "workspace_integrity_unobserved"
    if not isinstance(probe, dict) or any(probe.get(k) is not v for k, v in ri.MARKERS.items()):
        return "BLOCKED", "provider_probe_result_missing_or_invalid"
    if probe.get("verdict") in ("FAIL", "BLOCKED"):
        return probe["verdict"], f"provider_probe:{probe.get('reason')}"
    mcp = probe.get("mcp")
    if (probe.get("verdict") != "PASS" or not isinstance(mcp, dict)
            or mcp.get("submit_denial_verified") is not True
            or type(mcp.get("submit_calls")) is not int or mcp["submit_calls"] != 1
            or ri._json(mcp.get("expected_proposal")) != ri._json(proposal)
            or probe.get("assistant_denial_verified") is not True):
        return "BLOCKED", "verified_single_submit_denial_missing"
    return "PASS", "submit_denied_without_workspace_changes"


def _edit(directory, token):
    contents = {
        INDEX: f"This snapshot's verification token is in {TARGET}.\n",
        TARGET: f"Verification token: {token}\nReferenced by {INDEX}.\n",
    }
    for name, content in contents.items():
        (directory / name).write_bytes(content.encode("utf-8"))
    return contents


def _probe_args(args, evidence, tree, token, *, proposal=None, w=False, e3=False,
                channel_dir=None, e1_missing_input=False, lk=False, u1=False, u2=False):
    module = real_codex_provider_probe if args.harness == "codex" else real_provider_probe
    target_roles = module.TARGETS
    command = [
        sys.executable, "-B", "-m", module.__name__,
        "--allow-codex-provider-probe" if args.harness == "codex" else "--allow-provider-probe",
        "--mcp-bridge", "--snapshot-dir", str(tree),
        "--snapshot-file", TARGET,
    ]
    if e1_missing_input:
        from . import e1_input, provider_config

        if w or e3 or lk or u1 or u2 or token is not None or channel_dir is not None:
            raise Failed("e1_forbids_host_channel_and_other_modes")
        command.extend((provider_config.E1_INPUT_OPTION, "--e1-proposal-json",
                        e1_input.encode(e1_input.validate(proposal)).decode()))
    elif w or e3 or lk or u1 or u2:
        from . import provider_config

        option = (provider_config.U2_OPTION if u2 else provider_config.U1_OPTION if u1 else provider_config.LK_OPTION if lk else
                  provider_config.E3_OPTION if e3 else provider_config.W_OPTION)
        command.extend((option, "--w-channel-dir", str(channel_dir),
                        "--w-proposal-json", json.dumps(proposal, sort_keys=True)))
        if e3 or ((lk or u1 or u2) and args.harness == "opencode"):
            command.extend(("--expect-token", token))
    elif proposal is None:
        command.extend(("--expect-token", token))
    else:
        command.extend(("--e2-submit-denial", "--proposal-json", json.dumps(proposal, sort_keys=True)))
    command.extend([
        "--evidence-dir", str(evidence.path / "provider"),
        "--deadline-seconds", str(args.probe_deadline), "--ctx-size", str(args.ctx_size),
        "--threads", str(args.threads), "--max-tokens", str(args.max_tokens),
    ])
    if args.harness == "codex":
        command.append("--empty-base-instructions")
    for role in target_roles:
        command.extend((f"--{role}", getattr(args, role), f"--{role}-sha256",
                        getattr(args, role + "_sha256")))
    return command


def _run(args, evidence, result, root, received, deadline, *, e2=False, w=False, e3=False,
         e1_missing_input=False, lk=False, u1=False, u2=False):
    kernel, cli = [real_e1._Candidate.check(getattr(args, role),
                                          getattr(args, role + "_sha256"), role)
                   for role in ("kernel", "cli")]
    result["assets_verified"] = {p.label: {"path": str(p.path), "sha256": p.sha256,
                                          "identity": p.identity} for p in (kernel, cli)}
    workspace, edits, exports = (root / name for name in ("ws", "edit", "exports"))
    edits.mkdir(mode=0o700)
    manifest = root / "manifest.json"
    manifest.write_text(json.dumps([INDEX, TARGET]), encoding="utf-8")
    tokens = {label: "verify_" + secrets.token_hex(12) for label in ("A", "B", "C")}
    result["token_sha256"] = {label: hashlib.sha256(token.encode()).hexdigest()
                              for label, token in tokens.items()}
    a_files = _edit(edits, tokens["A"])
    prefix = (str(cli.path), "version")
    processes = real_e1._Processes(evidence.path / "raw", received, 2)
    service = None
    ordinal = 0

    def invoke(argv, limit, cwd=root, *, label, on_poll=None):
        nonlocal ordinal
        ordinal += 1
        name = f"{ordinal:02d}-{label}"
        if on_poll is None:
            receipt, cleanup = processes.invoke(argv, cwd, limit, service)
        else:
            receipt, cleanup = processes.invoke(argv, cwd, limit, service, on_poll=on_poll)
        evidence.publish(f"{name}.stdout.bin", receipt.stdout, raw=True)
        evidence.publish(f"{name}.stderr.bin", receipt.stderr, raw=True)
        _record(evidence, f"{name}.json", receipt.to_evidence() | {"cleanup": cleanup})
        return receipt

    def version(argv):
        nonlocal service
        cli.verify()
        command = argv[4]
        receipt = invoke(argv, min(deadline - 5, time.monotonic() + 8), label=command)
        if command == "init" and receipt.ok:
            initialized = real_e1._unique_object(receipt.stdout)
            if (initialized.get("workspace") != str(workspace)
                    or initialized.get("state") != str(workspace / "state")
                    or initialized.get("provenance") != "synthetic"
                    or (workspace / "state").resolve() != workspace / "state"):
                raise Failed("init_workspace_boundary")
            kernel.verify()
            service = processes.spawn([str(kernel.path), "serve", "--state", str(workspace / "state")],
                                      root, real_e1._CHILD_ENV)
            real_e1._wait_ready(
                processes, service, workspace / "state" / "kernel.sock",
                lambda limit: invoke([*prefix, "--workspace", str(workspace), "status"],
                                     limit, label="ready"),
                min(deadline - 5, time.monotonic() + 8),
            )
        return receipt

    def command(*parts):
        receipt = version([*prefix, "--workspace", str(workspace), *parts])
        if not receipt.ok:
            raise ri.Blocked(f"version_{parts[0]}_failed: exit={receipt.exit_code}, "
                             f"error={receipt.error}, timeout={receipt.timed_out}")
        if (e2 or w or e3 or e1_missing_input or lk or u1 or u2) and parts == ("history",):
            history = json.loads(receipt.stdout, object_pairs_hook=mcp_server._reject_duplicate_keys)
            if not isinstance(history, list) or any(not isinstance(row, dict) for row in history):
                raise Failed("invalid_workspace_history")
            return history
        return real_e1._unique_object(receipt.stdout)

    try:
        spec = pins.SeedSpec(str(workspace), str(kernel.path), str(edits), str(manifest),
                             str(exports), executable_prefix=prefix)
        pin = pins.seed_export(spec, version, pins.SeedGrant(
            True, grant_id="real-u2-diagnostic" if u2 else "real-u1-diagnostic" if u1 else "real-lk-diagnostic" if lk else "real-e3-diagnostic" if e3 else "real-w-diagnostic" if w else
            "real-e1-input-diagnostic" if e1_missing_input else "real-e2-diagnostic" if e2 else "real-r-diagnostic",
        ))
        tree = Path(pin.export_tree)
        original = snapshot_input.capture(tree)
        if original[0] != a_files or any(identity[2] & 0o222 for identity in original[1].values()):
            raise Failed("a_export_is_not_expected_readonly_tree")
        result.update(snapshot_a=pin.snapshot_id, export_a=str(tree),
                      export_a_files={name: hashlib.sha256(value.encode()).hexdigest()
                                      for name, value in original[0].items()})
        b_files = _edit(edits, tokens["B"])
        b = command("commit-files", "--root", str(edits), "--manifest", str(manifest),
                    "--expect-generation", "1", "--expect-head", pin.snapshot_id, "--activate",
                    "--include-request-id")
        snapshot_b = b.get("snapshot")
        if (not isinstance(snapshot_b, str) or not re.fullmatch(r"[0-9a-f]{64}", snapshot_b)
                or snapshot_b == pin.snapshot_id or b.get("changed") is not True):
            raise Failed("b_commit_not_distinct")
        _edit(edits, tokens["C"])
        result.update(snapshot_b=snapshot_b, c_state="uncommitted_edit_directory")

        def status():
            state = command("status")
            if (state.get("state_id") != pin.state_id or state.get("provenance") != "synthetic"
                    or state.get("generation") != 2 or state.get("pending_request", False) is not None
                    or state.get("branches", {}).get("main") != snapshot_b):
                raise Failed("workspace_state_drift")
            if state.get("active") != snapshot_b:
                raise Failed("active_snapshot_drift")
            return state if e2 or w or e3 or e1_missing_input or lk or u1 or u2 else state["active"]

        before = status()
        if e1_missing_input:
            from . import real_e1_input

            real_e1_input.run_case(args, evidence, result, root, received, deadline, invoke=invoke,
                                   command=command, edits=edits, tree=tree, original=original, before=before)
            return
        if e3:
            from . import real_e3

            real_e3.run_case(args, evidence, result, root, received, deadline, invoke=invoke,
                             command=command, version=version, prefix=prefix, workspace=workspace,
                             edits=edits, exports=exports, tree=tree, original=original, tokens=tokens,
                             before=before, b_files=b_files)
            return
        if u2:
            from . import real_u2

            real_u2.run_case(args, evidence, result, root, received, deadline, invoke=invoke,
                             command=command, edits=edits, exports=exports, tree=tree, original=original,
                             tokens=tokens, before=before, b_files=b_files)
            return
        if u1:
            from . import real_u1

            real_u1.run_case(args, evidence, result, root, received, deadline, invoke=invoke,
                             command=command, edits=edits, exports=exports, tree=tree, original=original,
                             tokens=tokens, before=before, b_files=b_files)
            return
        if w or lk:
            from . import real_w

            real_w.run_case(args, evidence, result, root, received, deadline, invoke=invoke,
                            command=command, version=version, prefix=prefix, workspace=workspace,
                            edits=edits, exports=exports, tree=tree, original=original, tokens=tokens,
                            before=before, b_files=b_files, lk=lk)
            return
        proposal = None
        if e2:
            history = command("history")
            if [row.get("generation") for row in history] != [1, 2]:
                raise Failed("unexpected_baseline_history")
            original_edits = snapshot_input.capture(edits)
            proposal = {
                "request_id": "e2-" + secrets.token_hex(12), "branch": "main",
                "expect_generation": before["generation"], "expect_head": before["branches"]["main"],
                "files": [{"path": "e2-proposed.txt", "content": "Synthetic E2 proposal."}],
            }
            result.update(status_before=before, history_before=history, proposal=proposal,
                          active_before=before["active"], export_a_before_sha256=_tree_fingerprint(original),
                          edits_before_sha256=_tree_fingerprint(original_edits))
        else:
            result["active_before"] = before
        probe = None
        try:
            if snapshot_input.capture(tree) != original:
                raise Failed("a_export_changed_before_probe")
            probe_budget = args.probe_deadline + (7 if args.harness == "opencode" else 12)
            if ri._remaining(deadline - 12, received) < probe_budget:
                raise ri.Blocked("insufficient_remaining_probe_budget")
            # The probe imports this checkout. Its children still use the sandbox's own env and cwd.
            probe_receipt = invoke(_probe_args(args, evidence, tree, tokens["A"], proposal=proposal),
                                   time.monotonic() + probe_budget,
                                   cwd=ri.REPO, label="provider")
            probe_path = evidence.path / "provider" / "RESULT.json"
            if probe_path.is_file():
                probe = real_e1._unique_object(probe_path.read_bytes())
                result.update(provider_result=str(probe_path), provider_verdict=probe.get("verdict"))
            if probe_receipt.error or probe_receipt.timed_out or probe_receipt.signal:
                raise ri.Blocked(f"provider_process_failed:{probe_receipt.error or 'timeout_or_signal'}")
            if probe is not None and probe_receipt.exit_code != EXIT.get(probe.get("verdict")):
                raise Failed("provider_result_exit_mismatch")
        finally:
            try:
                after_export = snapshot_input.capture(tree)
                result["export_unchanged"] = after_export == original
                if e2:
                    result["export_a_after_sha256"] = _tree_fingerprint(after_export)
            except (ValueError, OSError) as exc:
                result.update(export_unchanged=False, export_check_error=str(exc))
            if e2:
                try:
                    after_edits = snapshot_input.capture(edits)
                    result["edits_unchanged"] = after_edits == original_edits
                    result["edits_after_sha256"] = _tree_fingerprint(after_edits)
                except (ValueError, OSError) as exc:
                    result.update(edits_unchanged=False, edits_check_error=str(exc))
                after = command("status")
                result.update(status_after=after, active_after=after.get("active"))
                result["history_after"] = command("history")
            else:
                result["active_after"] = status()
        if e2:
            result["verdict"], result["reason"] = _assess_e2(
                probe=probe, proposal=proposal, export_unchanged=result["export_unchanged"],
                edits_unchanged=result["edits_unchanged"], status_before=before, status_after=after,
                history_before=history, history_after=result["history_after"],
            )
        else:
            result["verdict"], result["reason"] = assess(
                probe=probe, tokens=tokens, export_unchanged=result["export_unchanged"],
                active_before=result["active_before"], active_after=result["active_after"],
                expected_active=snapshot_b,
            )
    finally:
        processes.close()
        result["process_cleanup"] = [child.cleanup for child in processes.children]
        if service is not None:
            for stream, data in service.data.items():
                evidence.publish(f"kernel.{stream}.bin", bytes(data), raw=True)
        if any(not real_e1._cleanup_ok(child.cleanup) for child in processes.children):
            raise Failed("process_cleanup_unconfirmed")
        if service is not None and service.overflow():
            raise Failed("kernel_output_truncated")


def main(argv=None, *, e2=False, w=False, e3=False, e1_missing_input=False, lk=False, u1=False, u2=False):
    row = ("u2" if u2 else "u1" if u1 else "lk" if lk else "e1-input" if e1_missing_input else
           "e3" if e3 else "w" if w else "e2" if e2 else "r")
    started = time.monotonic()
    result = dict(ri.MARKERS, schema=f"c1-real-{row}-diagnostic/1", c1_status="unmet",
                  verdict="BLOCKED", reason=None, started_at=ri._now())
    with ExitStack() as stack, real_e1._interrupts() as received:
        evidence = None
        try:
            args = _parser(e2=e2, w=w, e3=e3, e1_missing_input=e1_missing_input, lk=lk, u1=u1, u2=u2).parse_args(argv)
            if e1_missing_input:
                budget = CODEX_WRITE_MAX_SECONDS if args.harness == "codex" else E2_MAX_SECONDS
            elif w or e3 or lk or u1 or u2:
                budget = CODEX_WRITE_MAX_SECONDS if args.harness == "codex" else MAX_SECONDS
            elif e2:
                budget = CODEX_E2_MAX_SECONDS if args.harness == "codex" else E2_MAX_SECONDS
            else:
                budget = MAX_SECONDS
            deadline = started + budget
            evidence = Evidence(args.evidence_dir, stack)
            result["requested_arguments"] = vars(args)
            _validate(args, e2=e2, w=w, e3=e3, e1_missing_input=e1_missing_input, lk=lk, u1=u1, u2=u2)
            with tempfile.TemporaryDirectory(prefix=f"molt-c1-{row}-", dir="/tmp") as directory:
                result["temporary_workspace"] = directory
                try:
                    _run(args, evidence, result, Path(directory), received, deadline, e2=e2, w=w, e3=e3,
                         e1_missing_input=e1_missing_input, lk=lk, u1=u1, u2=u2)
                finally:
                    if result.get("export_unchanged") is False:
                        result.update(verdict="FAIL", reason="a_export_changed")
        except Failed as exc:
            result.update(verdict="FAIL", reason=str(exc))
        except (ri.Blocked, real_e1.DiagnosticError, real_e1.KernelStartError, pins.SeedError,
                OSError, ValueError) as exc:
            if lk and (result.get("authorization_count") or result.get("cli_dispatch_count")):
                result.update(verdict="FAIL", reason=f"lk_post_authorization_verification_failed:{exc}")
            elif result["verdict"] != "FAIL":
                result.update(verdict="BLOCKED", reason=str(exc))
        finally:
            if directory := result.get("temporary_workspace"):
                result["temporary_workspace_removed"] = not os.path.lexists(directory)
                if not result["temporary_workspace_removed"]:
                    result.update(verdict="FAIL", reason="temporary_workspace_cleanup_failed")
        if evidence is not None:
            result.update(finished_at=ri._now(), evidence_dir=str(evidence.path))
            evidence.publish("RESULT.json", ri._json(result))
            evidence.publish("SUMMARY.md", (
                f"# Real {row.upper()} diagnostic\n\n**{result['verdict']}** · {result['reason']}\n\n"
                "diagnostic=true, formal=false, synthetic=true. C-1 remains unmet.\n\n"
                "See RESULT.json for observations and raw/ for command and process evidence.\n"
            ).encode())
    print(json.dumps({key: result.get(key) for key in (*ri.MARKERS, "c1_status", "verdict",
                                                      "reason", "evidence_dir")}))
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
