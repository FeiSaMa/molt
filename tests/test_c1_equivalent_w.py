"""Offline tests for the synthetic W caller-mediated commit diagnostic."""

from __future__ import annotations

import time
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from tools.c1_equivalent import mcp_server, provider_config, real_r, real_w, w_channel
from tools.c1_equivalent import real_inference as ri


def _proposal(expect_generation=2, head="b" * 64):
    return w_channel.proposal_args({
        "request_id": "w-proposal-test",
        "branch": "main",
        "expect_generation": expect_generation,
        "expect_head": head,
        "files": [{"path": "w-submitted.txt", "content": "Synthetic W change.\n"}],
    })


def _observed(proposal, snapshot="c" * 64):
    return {
        "cli_exit": 0,
        "generation": proposal["expect_generation"] + 1,
        "cli_invoked": True,
        "state_written": True,
        "snapshot": snapshot,
        "active": snapshot,
    }


def _receipt(proposal, snapshot="c" * 64):
    return {
        "tool": "submit_request",
        "status": "committed",
        "receipt_id": "w-" + "a" * 32,
        "request_id": proposal["request_id"],
        "proposal_sha256": w_channel.digest(proposal),
        "authorization_issued": True,
        "cli_invoked": True,
        "state_written": True,
        "cli_exit": 0,
        "generation": proposal["expect_generation"] + 1,
        "snapshot": snapshot,
        "active": snapshot,
    }


def _packet(proposal):
    return w_channel.encode(w_channel.envelope(proposal, w_channel.read_result("Verification token: A\\n")))


def test_proposal_requires_canonical_nonempty_tree_without_deletes():
    with pytest.raises(ValueError):
        w_channel.proposal_args({"request_id": "x", "branch": "main", "expect_generation": 0,
                                 "expect_head": "0" * 64, "files": []})
    with pytest.raises(ValueError):
        w_channel.proposal_args({"request_id": "x", "branch": "main", "expect_generation": 0,
                                 "expect_head": "0" * 64, "files": [{"path": "a", "content": "x"}],
                                 "deletes": ["b"]})


def test_caller_commits_once_and_rejects_replay_or_mismatch():
    proposal = _proposal()
    calls = []
    caller = w_channel.Caller(proposal, w_channel.read_result("Verification token: A\\n"),
                              lambda granted: calls.append(granted) or _observed(proposal),
                              deadline=time.monotonic() + 10)
    first = caller.handle(_packet(proposal))
    assert w_channel.success(first, proposal)
    assert caller.authorizations == 1 and len(calls) == 1
    second = caller.handle(_packet(proposal))
    assert second == w_channel.rejection("w_grant_already_consumed")
    assert caller.authorizations == 1 and len(calls) == 1

    other = _proposal(head="d" * 64)
    caller2 = w_channel.Caller(other, w_channel.read_result("Verification token: A\\n"),
                               lambda granted: pytest.fail("mismatch must not execute"),
                               deadline=time.monotonic() + 10)
    denied = caller2.handle(_packet(proposal))
    assert denied == w_channel.rejection("w_proposal_mismatch")
    assert caller2.authorizations == 0


def test_caller_rejects_expired_grant_before_execution():
    proposal = _proposal()
    caller = w_channel.Caller(proposal, w_channel.read_result("Verification token: A\\n"),
                              lambda granted: pytest.fail("expired grant must not execute"),
                              deadline=time.monotonic() - 1)
    reply = caller.handle(_packet(proposal))
    assert reply == w_channel.rejection("w_grant_expired")
    assert caller.authorizations == 0


def test_listener_exchange_and_single_replay(tmp_path):
    proposal = _proposal()
    caller = w_channel.Caller(proposal, w_channel.read_result("Verification token: A\\n"),
                              lambda granted: _observed(proposal),
                              deadline=time.monotonic() + 10)
    with ExitStack() as stack:
        listener = w_channel.Listener(tmp_path / "channel", caller, stack)
        reply = listener.replay(_packet(proposal))
        assert w_channel.success(reply, proposal)
        assert listener.replay(_packet(proposal)) == w_channel.rejection("w_grant_already_consumed")
    assert caller.authorizations == 1


def test_mcp_config_w_mode_is_exclusive_and_requires_read_only():
    mcp_server.McpConfig(read_only_diagnostic=True, w_diagnostic=True).validate()
    with pytest.raises(mcp_server.McpConfigError):
        mcp_server.McpConfig(read_only_diagnostic=False, w_diagnostic=True).validate()
    with pytest.raises(mcp_server.McpConfigError):
        mcp_server.McpConfig(read_only_diagnostic=True, w_diagnostic=True,
                             submit_denial_diagnostic=True).validate()


def test_provider_config_renders_and_validates_w_command():
    profile = provider_config._profile("http://127.0.0.1:18080/v1", "local-model")
    data = provider_config.render_opencode_config(
        profile, mcp_command=provider_config._W_COMMAND, workspace="/workspace",
        tool_call=True, w_submit=True,
    )
    assert "--w-submit" in data["mcp"]["c1_bridge"]["command"]
    assert provider_config._validated_data(data) == data
    with pytest.raises(ValueError):
        provider_config.render_opencode_config(
            profile, mcp_command=provider_config._W_COMMAND, workspace="/workspace",
            tool_call=True, w_submit=True, submit_denial=True,
        )
    with pytest.raises(ValueError):
        provider_config.render_opencode_config(
            profile, mcp_command=provider_config._W_COMMAND, workspace="/workspace",
            tool_call=False, w_submit=True,
        )


def test_real_w_assess_requires_matching_receipt_and_all_invariants():
    proposal = _proposal()
    receipt = _receipt(proposal)
    result = {
        "host_receipt": receipt, "proposal": proposal,
        "authorization_count": 1, "provider_proposal_count": 1,
        "export_unchanged": True, "edits_unchanged": True,
        "b_unchanged": True, "w_files_exact": True, "state_advanced": True,
        "history_advanced": True, "replay_rejected": True, "replay_no_write": True,
        "audit_verified": True,
    }
    probe = dict(ri.MARKERS, verdict="PASS", reason="ok", assistant_commit_verified=True,
                 mcp={"submit_calls": 1, "submit_verified": True, "snapshot_read_verified": True,
                      "submit_receipt": receipt})
    assert real_w.assess(result, probe) == (
        "PASS", "native_pinned_read_and_one_caller_authorized_commit_observed")
    bad = dict(result, replay_rejected=False)
    assert real_w.assess(bad, probe)[0] == "FAIL"
    bad_probe = dict(probe, mcp=dict(probe["mcp"], submit_receipt=dict(receipt, cli_exit=1)))
    assert real_w.assess(result, bad_probe) == ("FAIL", "native_receipt_does_not_match_host_commit")
    assert real_w.assess(dict(result, export_unchanged=False), probe)[0] == "FAIL"


def test_real_w_parser_accepts_codex_and_requires_explicit_grant():
    parser = real_r._parser(w=True)
    args = parser.parse_args(["--allow-real-w", "--evidence-dir", "/tmp/e"])
    assert args.allow_real_w is True and args.harness == "opencode"
    codex_args = parser.parse_args(["--allow-real-w", "--harness", "codex", "--empty-base-instructions", "--evidence-dir", "/tmp/e"])
    assert codex_args.harness == "codex" and codex_args.empty_base_instructions
    with pytest.raises(ri.Blocked, match="explicit_allow_real_w_required"):
        real_r._validate(SimpleNamespace(allow_real_w=False, harness="opencode"), w=True)


def test_codex_w_config_renders_strict_private_mode():
    import tomllib

    from tools.c1_equivalent import real_codex_provider_probe as cprobe
    profile = provider_config._profile("http://127.0.0.1:18080/v1", "local-model")
    text = provider_config.render_codex_config(
        profile, mcp_command=provider_config._W_COMMAND, mcp_diagnostic=True, w_submit=True)
    data = tomllib.loads(text)
    server = data["mcp_servers"]["c1_bridge"]
    assert "--w-submit" in server["args"]
    assert server["env"] == {"MOLT_C1_MCP_DIAGNOSTIC": "1", "MOLT_C1_MCP_W_DIAGNOSTIC": "1"}
    assert server["default_tools_approval_mode"] == "approve"
    assert provider_config._validated_data(text) == data
    with pytest.raises(ValueError):
        provider_config.render_codex_config(
            profile, mcp_command=provider_config._W_COMMAND, mcp_diagnostic=True,
            submit_denial=True, w_submit=True)
    with pytest.raises(ValueError):
        provider_config.render_codex_config(
            profile, mcp_command=provider_config._W_COMMAND, mcp_diagnostic=True,
            e1_missing_input=True, w_submit=True)
    assert cprobe._w_proposal(SimpleNamespace(w_submit=False, w_proposal_json=None,
                                              w_channel_dir=None)) is None


def test_codex_w_proposal_and_snapshot_options(tmp_path):
    from tools.c1_equivalent import real_codex_provider_probe as cprobe
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "verification.txt").write_text("Verification token: A\\n", encoding="utf-8")
    proposal = _proposal()
    import json
    args = SimpleNamespace(w_submit=True, e2_submit_denial=False, mcp_bridge=True,
                           w_channel_dir=str(tmp_path / "channel"),
                           w_proposal_json=json.dumps(proposal))
    assert cprobe._w_proposal(args) == proposal
    with pytest.raises(ri.Blocked, match="w_and_e3_are_exclusive"):
        cprobe._w_proposal(SimpleNamespace(**(vars(args) | {"e3_stale": True})))
    with pytest.raises(ri.Blocked):
        cprobe._w_proposal(SimpleNamespace(w_submit=True, e2_submit_denial=False, mcp_bridge=True,
                                           w_channel_dir=str(tmp_path / "channel"),
                                           w_proposal_json=None))
    snap_args = SimpleNamespace(w_submit=True, e2_submit_denial=False,
                                snapshot_dir=str(snapshot), snapshot_file="verification.txt",
                                expect_token=None)
    assert cprobe._snapshot_options(snap_args)["target"] == "verification.txt"


def test_codex_w_validate_allows_extended_budget_and_requires_empty_base():
    args = SimpleNamespace(
        allow_real_w=True, harness="codex", kernel="/kernel", cli="/cli",
        server="/server", model="/model", codex="/codex",
        probe_deadline=240, ctx_size=8192, threads=12, max_tokens=1024,
        empty_base_instructions=True,
    )
    for role in ("kernel", "cli", *real_r.real_codex_provider_probe.TARGETS):
        setattr(args, role + "_sha256", "a" * 64)
    real_r._validate(args, w=True)
    args.empty_base_instructions = False
    with pytest.raises(ri.Blocked, match="empty_base_instructions"):
        real_r._validate(args, w=True)
    args.empty_base_instructions = True
    args.max_tokens = 1537
    with pytest.raises(ri.Blocked, match="provider_profile_out_of_range"):
        real_r._validate(args, w=True)
