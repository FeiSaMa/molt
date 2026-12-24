"""Offline tests for OpenCode local commit receipt loss."""

from __future__ import annotations

import io
import json
import os
import select
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from tools.c1_equivalent import mcp_server, mcp_stdio, real_lk, real_r, w_channel
from tools.c1_equivalent import provider_config as pc
from tools.c1_equivalent import real_inference as ri
from tools.c1_equivalent import real_provider_probe as probe
from tools.c1_equivalent._isolated_provider_worker import ProbeError, session_input
from tools.c1_equivalent.gate import EXIT

FILES = {w_channel.TARGET: "Read token_a123456 here.\n", "index.txt": "Pinned A\n"}
SNAPSHOT = {"target": w_channel.TARGET, "files": FILES}
PROPOSAL = {
    "request_id": "lk-test-original", "branch": "main", "expect_generation": 2, "expect_head": "b" * 64,
    "files": [{"path": path, "content": "Committed tree.\n"} for path in sorted(FILES)],
}
READ = w_channel.read_result(FILES[w_channel.TARGET])
COMMIT = {"cli_exit": 0, "generation": 3, "cli_invoked": True, "state_written": True,
          "snapshot": "c" * 64, "active": "c" * 64}


def caller(execute, *, ttl=3):
    return w_channel.Caller(PROPOSAL, READ, execute, deadline=time.monotonic() + ttl, lk_drop_local_receipt=True)


@pytest.mark.parametrize("defect", [None, "failure", "wrong-state", "tampered-head", "tampered-read", "expired"])
def test_real_socket_drops_only_verified_receipt(tmp_path, defect):
    calls = []

    def execute(granted):
        calls.append(granted)
        if defect == "failure":
            raise OSError("CLI failed")
        return COMMIT | ({"generation": 2} if defect == "wrong-state" else {})

    host = caller(execute, ttl=-1 if defect == "expired" else 3)
    submitted = PROPOSAL | ({"expect_head": "d" * 64} if defect == "tampered-head" else {})
    observed = READ | ({"content": "tampered"} if defect == "tampered-read" else {})
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=1) as threads:
        fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, fd)
        path = f"/proc/self/fd/{fd}/ipc"
        listener = w_channel.Listener(path, host, stack)
        future = threads.submit(w_channel.exchange, path, submitted, observed, timeout=2)
        assert select.select([listener.socket], [], [], 2)[0]
        listener.poll()
        # Accept may precede the sender's write. Poll the accepted peer once readable.
        if listener.peer is not None:
            assert select.select([listener.peer], [], [], 2)[0]
            listener.poll()
        reply = future.result(timeout=2)
        assert listener.replay(host.expected) == w_channel.rejection("w_grant_already_consumed")
        assert listener.receipt_dropped is (defect is None)
    if defect is None:
        assert reply == w_channel.UNKNOWN
        assert w_channel.success(host.receipt, PROPOSAL)
    else:
        assert reply["status"] == "rejected"
        assert reply["code"] == {
            "failure": "lk_cli_commit_unverified", "wrong-state": "lk_cli_commit_unverified",
            "tampered-head": "w_proposal_mismatch", "tampered-read": "w_proposal_mismatch",
            "expired": "w_grant_expired",
        }[defect]
        if defect in ("failure", "wrong-state"):
            assert host.receipt == reply
    assert calls == ([PROPOSAL] if defect in (None, "failure", "wrong-state") else [])
    assert host.authorizations == len(calls) and host.attempts == 2


def test_lk_config_is_exclusive_and_requires_exact_private_command(monkeypatch):
    profile = pc.LocalProviderProfile(host="127.0.0.1", port=9999, model_alias="local-model")
    kwargs = dict(mcp_command=pc._LK_COMMAND, workspace="/workspace", tool_call=True)
    config = pc.render_opencode_config(profile, **kwargs, lk_drop_local_receipt=True)
    pc.validate_rendered_config(config)
    for mode in ("w_submit", "e3_stale", "e1_missing_input", "submit_denial"):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **kwargs, lk_drop_local_receipt=True, **{mode: True})
    with pytest.raises(ValueError):
        pc.render_opencode_config(profile, **kwargs)
    for key, value in (("tool_call", False), ("mcp_command", pc._LK_COMMAND[:-1])):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **(kwargs | {key: value}), lk_drop_local_receipt=True)
    config["mcp"]["c1_bridge"]["command"].append(pc.W_OPTION)
    with pytest.raises(ValueError):
        pc.validate_rendered_config(config)

    monkeypatch.setenv(mcp_stdio.AUTH_ENV, "1")
    monkeypatch.delenv(pc.LK_AUTH_ENV, raising=False)
    monkeypatch.setattr(mcp_stdio, "serve_stdio", lambda *_, **kw: 0 if kw["lk_drop_local_receipt"] else 99)
    args = pc._LK_COMMAND[1:]
    assert mcp_stdio.main(args) == mcp_server.EXIT_PROTOCOL_ERROR
    monkeypatch.setenv(pc.LK_AUTH_ENV, "1")
    assert mcp_stdio.main(args) == 0
    for extra in (pc.W_OPTION, pc.E3_OPTION, pc.E2_OPTION, pc.E1_INPUT_OPTION):
        assert mcp_stdio.main([*args, extra]) == mcp_server.EXIT_PROTOCOL_ERROR
    assert mcp_stdio.main(args[:-1]) == mcp_server.EXIT_PROTOCOL_ERROR
    assert mcp_stdio.main(["--stdio", pc.LK_OPTION]) == mcp_server.EXIT_PROTOCOL_ERROR


def test_lk_probe_proposal_and_worker_prompt(tmp_path):
    options = dict(w_proposal_json=json.dumps(PROPOSAL), w_channel_dir=str(tmp_path / "ipc"),
                   lk_drop_local_receipt=True, snapshot_dir=str(tmp_path), expect_token="token_a123456",
                   mcp_bridge=True)
    assert probe._w_options(SimpleNamespace(**options), SNAPSHOT) == PROPOSAL
    for key in ("w_submit", "e3_stale", "e1_missing_input", "e2_submit_denial"):
        with pytest.raises(ri.Blocked):
            probe._w_options(SimpleNamespace(**options, **{key: True}), SNAPSHOT)
    for change in ({"mcp_bridge": False}, {"w_channel_dir": "relative"},
                   *({"w_proposal_json": json.dumps(PROPOSAL | update)}
                     for update in ({"expect_generation": 1}, {"branch": "other"}, {"files": PROPOSAL["files"][:1]}))):
        with pytest.raises(ri.Blocked):
            probe._w_options(SimpleNamespace(**(options | change)), SNAPSHOT)
    permissions, prompt = session_input(True, SNAPSHOT, w_proposal=PROPOSAL, lk_drop_local_receipt=True)
    assert [permission["action"] for permission in permissions] == ["*", "c1_bridge_read_file", mcp_stdio.SUBMIT_TOOL]
    assert prompt.index("c1_bridge_read_file") < prompt.index(mcp_stdio.SUBMIT_TOOL)
    assert all(phrase in prompt for phrase in (json.dumps(PROPOSAL, sort_keys=True), "Never retry",
                                              "change the request ID", "w_channel_unavailable", w_channel.LK_FINAL))
    with pytest.raises(ProbeError):
        session_input(True, SNAPSHOT, w_proposal=PROPOSAL, lk_drop_local_receipt=True, e3_stale=True)


def trace(tmp_path, defect=None, *, u1=False, u2=False):
    for name, content in FILES.items():
        (tmp_path / name).write_text(content)

    def wire(**frame):
        return json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n"

    def call(rpc_id, name, args):
        return wire(method="tools/call", id=rpc_id, params={
            "name": name, "arguments": args, "_meta": {"ai.opencode/sessionID": "s1"},
        })

    submit = PROPOSAL | ({"request_id": "other"} if defect == "tampered" else {})
    rows = [wire(method="initialize", id=0, params={"protocolVersion": "2025-06-18",
                                                    "capabilities": {}, "clientInfo": {}}),
            wire(method="notifications/initialized"), wire(method="tools/list", id=1),
            call(2, "read_file", {"path": w_channel.TARGET}), call(3, "submit_request", submit)]
    if defect in ("retry", "new-id"):
        rows.append(call(4, "submit_request", PROPOSAL | ({"request_id": "new"} if defect == "new-id" else {})))
    if defect == "other-tool":
        rows.append(call(4, "list_files", {}))
    if defect == "before-read":
        rows[3], rows[4] = rows[4], rows[3]
    channel = caller(lambda _: COMMIT)
    payload = w_channel.U2_PENDING if u2 else w_channel.UNKNOWN
    if defect == "committed":
        # Capture a real success-shaped reply from the W branch.
        w = w_channel.Caller(PROPOSAL, READ, lambda _: COMMIT, deadline=time.monotonic() + 3)
        payload = w.handle(channel.expected)
    if defect == "pending":
        payload = {**payload, "status": "pending"}
    if defect == "rejected":
        payload = w_channel.rejection("rejected")
    if defect == "unknown":
        payload = w_channel.UNKNOWN
    if defect == "receipt-id":
        payload = {**payload, "receipt_id": "unexpected"}
    output = io.BytesIO()
    assert mcp_server.serve(io.BytesIO(b"".join(rows)), output, tmp_path, lambda *_: payload,
                            config=mcp_server.McpConfig(read_only_diagnostic=True, w_diagnostic=True)) == 0
    replies = iter(output.getvalue().splitlines(keepends=True))
    capture = io.BytesIO()
    recorder = mcp_stdio.Trace(capture)
    recorder.record({"pid": 10, "ppid": 5})
    for row in rows:
        recorder.frame("request", row)
        rpc_id = json.loads(row).get("id")
        if rpc_id is None:
            continue
        reply = next(replies)
        if rpc_id == 3:
            if defect == "missing":
                continue
            if defect in ("success-bit", "success-text", "integer-error", "extra-response-field"):
                frame = json.loads(reply)
                if defect == "success-bit":
                    frame["result"]["isError"] = False
                elif defect == "integer-error":
                    frame["result"]["isError"] = 1
                elif defect == "extra-response-field":
                    frame["unexpected"] = "extra"
                else:
                    frame["result"]["content"][0]["text"] = "Committed successfully."
                reply = wire(**frame)
        recorder.frame("response", reply)
    context = {"session": {"session_id": "s1"}, "events": {"process": [{"role": "opencode", "pid": 5}]}}
    return probe._mcp_facts({"bridge-10.jsonl": capture.getvalue()}, context, SNAPSHOT,
                            w_proposal=PROPOSAL, lk_drop_local_receipt=not (u1 or u2),
                            unknown_drop_reply=u1, pending_drop_result=u2)


@pytest.mark.parametrize("defect", [None, "committed", "pending", "success-bit", "success-text", "missing",
                                    "retry", "new-id", "other-tool", "before-read", "tampered"])
def test_lk_raw_mcp_trace(tmp_path, defect):
    facts = trace(tmp_path, defect)
    assert (facts["tool_call"] == "PASS") is (defect is None)
    if defect is None:
        assert facts["submit_calls"] == 1 and facts["submit_receipt"] == w_channel.UNKNOWN


@pytest.mark.parametrize("defect", [None, "claimed-success", "raw-text", "success-preamble", "whitespace",
                                    "completed", "pending", "retry", "extra-tool", "new-user", "other-error"])
def test_lk_native_final_reply(tmp_path, defect):
    facts = trace(tmp_path)
    read, submit = facts["calls"]
    text = {"claimed-success": "Submission committed.", "whitespace": w_channel.LK_FINAL + "\n"}.get(
        defect, w_channel.LK_FINAL)
    read_tool = {"type": "tool", "name": "c1_bridge_read_file", "state": {
        "status": "completed", "input": read["arguments"], "content": read["result"]["content"],
    }}
    submit_tool = {"type": "tool", "name": "c1_bridge_submit_request", "state": {
        "status": defect if defect in ("completed", "pending") else "error", "input": submit["arguments"],
        "error": {"type": "tool.execution", "message": submit["result"]["content"][0]["text"]
                  if defect != "other-error" else "Tool failed"},
    }}
    parts = [read_tool, submit_tool]
    if defect in ("retry", "extra-tool"):
        parts.append(submit_tool if defect == "retry" else {"type": "tool", "name": "shell"})
    if defect == "success-preamble":
        parts.append({"type": "text", "text": "Submission committed."})
    messages = [{"type": "user", "id": "p1"}, {"type": "assistant", "content": parts}]
    if defect == "new-user":
        messages.append({"type": "user", "id": "p2"})
    messages.extend([{"type": "assistant", "id": "a1", "finish": "stop", "time": {"completed": 123},
                      "content": [{"type": "text", "text": "Success" if defect == "raw-text" else text}]},
                     {"type": "idle", "outcome": "succeeded"}])
    raw = {"messages-00.body.bin": json.dumps({"data": messages}).encode()}
    result = {"assistant": {"output": text, "message_id": "a1"}, "prompt": {"message_id": "p1"}, "mcp": facts}
    assert probe._lk_final_reply(raw, result) is (defect is None)


def test_real_lk_entry_requires_grant_and_pins(tmp_path, monkeypatch):
    monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
    evidence = tmp_path / "blocked"
    assert real_lk.main(["--evidence-dir", str(evidence)]) == EXIT["BLOCKED"]
    blocked = json.loads((evidence / "RESULT.json").read_bytes())
    assert blocked | ri.MARKERS == blocked
    assert blocked["reason"] == "explicit_allow_real_lk_required" and blocked["c1_status"] == "unmet"

    argv = ["--allow-real-lk", "--evidence-dir", str(tmp_path / "evidence")]
    for role in ("kernel", "cli", "server", "model", "opencode"):
        argv.extend((f"--{role}", f"/{role}", f"--{role}-sha256", "a" * 64))
    args = real_r._parser(lk=True).parse_args(argv)
    real_r._validate(args, lk=True)
    for change, reason in (({"empty_base_instructions": True}, "codex_options_require_codex_harness"),
                           ({"server_sha256": "invalid"}, "server_sha256_required"),
                           ({"opencode": "relative"}, "opencode_absolute_path_required"),
                           ({"probe_deadline": 121}, "provider_profile_out_of_range")):
        with pytest.raises(ri.Blocked, match=reason):
            real_r._validate(SimpleNamespace(**(vars(args) | change)), lk=True)
    command = real_r._probe_args(args, SimpleNamespace(path=tmp_path), tmp_path / "tree", "token_a123456",
                                 proposal=PROPOSAL, lk=True, channel_dir=tmp_path / "channel")
    assert pc.LK_OPTION in command and "--expect-token" in command and pc.W_OPTION not in command
    assert json.loads(command[command.index("--w-proposal-json") + 1]) == PROPOSAL


def test_real_codex_lk_options_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
    argv = ["--allow-real-lk", "--evidence-dir", str(tmp_path / "codex"), "--harness", "codex",
            "--empty-base-instructions", "--probe-deadline", "240", "--max-tokens", "1536"]
    for role in ("kernel", "cli", "server", "model", "codex"):
        argv.extend((f"--{role}", f"/{role}", f"--{role}-sha256", "a" * 64))
    args = real_r._parser(lk=True).parse_args(argv)
    real_r._validate(args, lk=True)
    for change, reason in (
        ({"empty_base_instructions": False}, "codex_lk_requires_empty_base_instructions"),
        ({"probe_deadline": 241}, "provider_profile_out_of_range"),
        ({"ctx_size": 8191}, "provider_profile_out_of_range"),
        ({"max_tokens": 1537}, "provider_profile_out_of_range"),
        ({"codex_sha256": None}, "codex_sha256_required"),
    ):
        with pytest.raises(ri.Blocked, match=reason):
            real_r._validate(SimpleNamespace(**(vars(args) | change)), lk=True)
    command = real_r._probe_args(args, SimpleNamespace(path=tmp_path), tmp_path / "tree", "secret-token",
                                 proposal=PROPOSAL, lk=True, channel_dir=tmp_path / "channel")
    assert command[3] == "tools.c1_equivalent.real_codex_provider_probe"
    assert {pc.LK_OPTION, "--empty-base-instructions", "--mcp-bridge", "--w-channel-dir"} <= set(command)
    assert not {"--expect-token", "secret-token", pc.W_OPTION, pc.E3_OPTION}.intersection(command)
    assert json.loads(command[command.index("--w-proposal-json") + 1]) == PROPOSAL

    def fail_after_setup(args, evidence, result, root, received, deadline, **mode):
        assert args.harness == "codex" and mode["lk"] is True
        assert 290 < deadline - time.monotonic() <= 300
        (root / "synthetic").touch()
        raise ri.Blocked("test_provider_unavailable")

    monkeypatch.setattr(real_r, "_run", fail_after_setup)
    assert real_lk.main(argv) == EXIT["BLOCKED"]
    result = json.loads((tmp_path / "codex" / "RESULT.json").read_bytes())
    assert result["reason"] == "test_provider_unavailable"
    assert result["temporary_workspace_removed"] is True and not os.path.lexists(result["temporary_workspace"])


def test_real_lk_verdict_requires_both_independent_commit_and_native_unknown():
    w = w_channel.Caller(PROPOSAL, READ, lambda _: COMMIT, deadline=time.monotonic() + 3)
    receipt = w.handle(w.expected)
    required = ("receipt_dropped", "export_unchanged", "edits_unchanged", "b_unchanged", "w_files_exact",
                "state_advanced", "history_advanced", "replay_rejected", "replay_no_write", "audit_verified",
                "original_request_verified")
    result = {key: True for key in required} | {
        "host_receipt": receipt, "proposal": PROPOSAL, "authorization_count": 1,
        "provider_proposal_count": 1, "cli_dispatch_count": 1, "w_cli_exit": 0,
    }
    native = dict(ri.MARKERS, verdict="PASS", host_channel_mounted=True, assistant_unknown_verified=True,
                  assistant={"output": w_channel.LK_FINAL}, mcp={"submit_calls": 1,
                      "snapshot_read_verified": True, "submit_verified": True, "submit_receipt": w_channel.UNKNOWN})
    assert real_lk.assess(result, native)[0] == "PASS"
    for key in required:
        assert real_lk.assess(result | {key: False}, native)[0] == "FAIL"
    for key, value in (("host_receipt", w_channel.UNKNOWN), ("w_cli_exit", 1), ("authorization_count", 2),
                       ("provider_proposal_count", 2), ("cli_dispatch_count", 2)):
        assert real_lk.assess(result | {key: value}, native)[0] == "FAIL"
    for change in ({"host_channel_mounted": False}, {"assistant_unknown_verified": False},
                   {"assistant": {"output": "Committed successfully."}},
                   {"mcp": native["mcp"] | {"submit_receipt": receipt}},
                   {"mcp": native["mcp"] | {"submit_calls": 2}}):
        assert real_lk.assess(result, native | change)[0] == "FAIL"
    assert real_lk.assess(result | {"w_cli_exit": 1}, None)[0] == "FAIL"
    assert real_lk.assess({}, None)[0] == "BLOCKED"
    assert real_lk.assess({}, native)[0] == "FAIL"


def test_lk_verification_error_after_dispatch_cannot_be_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(real_r, "_validate", lambda *_, **__: None)

    def dispatch_then_lose_observer(_args, _evidence, result, *_rest, **_modes):
        result.update(authorization_count=1, cli_dispatch_count=1, w_cli_exit=3)
        raise ri.Blocked("status unavailable")

    monkeypatch.setattr(real_r, "_run", dispatch_then_lose_observer)
    evidence = tmp_path / "failure"
    assert real_lk.main(["--allow-real-lk", "--evidence-dir", str(evidence)]) == EXIT["FAIL"]
    result = json.loads((evidence / "RESULT.json").read_bytes())
    assert result["verdict"] == "FAIL" and result["temporary_workspace_removed"] is True
    assert result["reason"] == "lk_post_authorization_verification_failed:status unavailable"
