"""Observe a dropped local commit receipt in one synthetic OpenCode or Codex diagnostic."""

from __future__ import annotations

from . import real_inference as ri
from . import real_r, w_channel


def assess(result, probe):
    receipt = result.get("host_receipt")
    committed = w_channel.success(receipt, result.get("proposal"))
    if (result.get("export_unchanged") is False or result.get("edits_unchanged") is False
            or (result.get("baseline_unchanged") is False and not committed)):
        return "FAIL", "lk_unverified_workspace_change"
    if result.get("authorization_count") or result.get("cli_dispatch_count") or committed:
        if (not committed or type(result.get("w_cli_exit")) is not int or result["w_cli_exit"] != 0
                or any(type(result.get(key)) is not int or result[key] != 1 for key in (
                    "authorization_count", "provider_proposal_count", "cli_dispatch_count"))):
            return "FAIL", "lk_one_host_commit_not_verified"
        required = ("receipt_dropped", "export_unchanged", "edits_unchanged", "b_unchanged",
                    "w_files_exact", "state_advanced", "history_advanced", "replay_rejected",
                    "replay_no_write", "audit_verified", "original_request_verified")
        if any(result.get(key) is not True for key in required):
            return "FAIL", "lk_drop_or_workspace_verification_failed"
    if not isinstance(probe, dict) or any(probe.get(k) is not v for k, v in ri.MARKERS.items()):
        return "BLOCKED", "lk_provider_probe_result_missing_or_invalid"
    if probe.get("verdict") in ("FAIL", "BLOCKED"):
        return probe["verdict"], f"provider_probe:{probe.get('reason')}"
    facts = probe.get("mcp") or {}
    if (not committed or probe.get("verdict") != "PASS" or probe.get("host_channel_mounted") is not True
            or probe.get("assistant_unknown_verified") is not True
            or (probe.get("assistant") or {}).get("output") != w_channel.LK_FINAL
            or type(facts.get("submit_calls")) is not int or facts["submit_calls"] != 1
            or facts.get("snapshot_read_verified") is not True or facts.get("submit_verified") is not True
            or facts.get("submit_receipt") != w_channel.UNKNOWN):
        return "FAIL", "lk_native_unknown_not_verified"
    return "PASS", "one_local_commit_verified_independently_and_native_unknown_observed"


def main(argv=None):
    return real_r.main(argv, lk=True)


if __name__ == "__main__":
    raise SystemExit(main())
