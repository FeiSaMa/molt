"""Offline checks for the unexecuted OpenCode and Codex U1 diagnostic."""

import hashlib
import io
import json
import os
import select
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_c1_equivalent_real_lk import PROPOSAL, READ, SNAPSHOT, trace

from tools.c1_equivalent import mcp_server, mcp_stdio, real_r, real_u1, w_channel
from tools.c1_equivalent import provider_config as pc
from tools.c1_equivalent import real_inference as ri
from tools.c1_equivalent import real_provider_probe as probe
from tools.c1_equivalent._isolated_provider_worker import ProbeError, session_input
from tools.c1_equivalent.gate import EXIT


@pytest.mark.parametrize("defect", [None, "bad-read", "bad-proposal", "malformed", "oversized", "expired"])
def test_socket_eof_with_zero_authorization_or_dispatch(tmp_path, defect):
    host = w_channel.Caller(PROPOSAL, READ, None, unknown_drop_reply=True,
                            deadline=time.monotonic() + (-1 if defect == "expired" else 5))
    submitted = PROPOSAL | ({"request_id": "mismatch"} if defect == "bad-proposal" else {})
    observed = READ | ({"content": "wrong"} if defect == "bad-read" else {})
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=1) as pool:
        fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, fd)
        path = f"/proc/self/fd/{fd}/ipc"
        listener = w_channel.Listener(path, host, stack)
        if defect in ("malformed", "oversized"):
            assert listener.replay(b"{" if defect == "malformed" else b"x" * (w_channel.LIMIT + 1)) == b""
        else:
            call = pool.submit(w_channel.exchange, path, submitted, observed, timeout=2, unknown_drop_reply=True)
            assert select.select([listener.socket], [], [], 2)[0]
            listener.poll()
            if listener.peer is not None:
                assert select.select([listener.peer], [], [], 2)[0]
                listener.poll()
            assert call.result(timeout=2) == w_channel.UNKNOWN
        assert host.attempts == 1 and listener.receipt_dropped and listener.peer is None
        assert host.no_execution_decision == ("matched" if defect is None else "expired" if defect == "expired"
                                              else "mismatch")
        assert listener.replay(host.expected) == b""
        assert host.no_execution_decision == "replay"
    assert host.receipt is None and host.authorizations == host.cli_dispatches == 0 and host.attempts == 2
    assert host.witness == ({"received_bytes": len(host.expected),
                             "received_sha256": hashlib.sha256(host.expected).hexdigest()} if defect is None else None)
    assert listener.socket.fileno() == -1


def test_u1_caller_refuses_execute_or_overlapping_modes():
    for callback, flags in ((lambda _: None, {}), (None, {"lk_drop_local_receipt": True}),
                            (None, {"e3_stale": True})):
        with pytest.raises(ValueError):
            w_channel.Caller(PROPOSAL, READ, callback, deadline=time.monotonic(), unknown_drop_reply=True, **flags)


def test_stdio_bridge_returns_exact_unknown_from_real_socket_eof(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    files = workspace / "files"
    files.mkdir(parents=True)
    for name, content in SNAPSHOT["files"].items():
        (files / name).write_text(content)
    state = workspace / "mcp-state"
    state.mkdir(mode=0o700)

    def wire(method, **fields):
        return json.dumps(dict(jsonrpc="2.0", method=method, **fields)).encode() + b"\n"

    requests = io.BytesIO(b"".join((
        wire("initialize", id=0, params={"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}}),
        wire("notifications/initialized"), wire("tools/list", id=1),
        wire("tools/call", id=2, params={"name": "read_file", "arguments": {"path": w_channel.TARGET}}),
        wire("tools/call", id=3, params={"name": "submit_request", "arguments": PROPOSAL}),
    )))
    host = w_channel.Caller(PROPOSAL, READ, None, deadline=time.monotonic() + 4, unknown_drop_reply=True)
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=1) as pool:
        fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, fd)
        channel = f"/proc/self/fd/{fd}/ipc"
        listener = w_channel.Listener(channel, host, stack)
        monkeypatch.setattr(w_channel, "MOUNT", channel)
        statvfs = os.statvfs
        monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_flag=os.ST_RDONLY)
                            if path == channel else statvfs(path))
        output = io.BytesIO()
        future = pool.submit(mcp_stdio.serve_stdio, requests, output, workspace, state, unknown_drop_reply=True)
        assert select.select([listener.socket], [], [], 2)[0]
        listener.poll()
        if listener.peer is not None:
            assert select.select([listener.peer], [], [], 2)[0]
            listener.poll()
        assert future.result(timeout=2) == 0
        assert listener.receipt_dropped and host.no_execution_decision == "matched"
    reply = json.loads(output.getvalue().splitlines()[-1])
    assert reply == {"jsonrpc": "2.0", "id": 3, "result": mcp_server._tool_result(w_channel.UNKNOWN, is_error=True)}
    assert host.attempts == 1 and host.authorizations == host.cli_dispatches == 0 and host.receipt is None


def test_config_and_stdio_strict_mode_and_environment(monkeypatch):
    profile = pc.LocalProviderProfile(host="127.0.0.1", port=31415, model_alias="u1")
    kwargs = dict(mcp_command=pc._U1_COMMAND, workspace="/workspace", tool_call=True)
    with pytest.raises(ValueError):
        pc.render_opencode_config(profile, **kwargs)
    for other in ("w_submit", "submit_denial", "e3_stale", "e1_missing_input", "lk_drop_local_receipt"):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **kwargs, unknown_drop_reply=True, **{other: True})
    for changes in ({"tool_call": False}, {"mcp_command": None}, {"workspace": "/workspace/other"}):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **(kwargs | changes), unknown_drop_reply=True)
    config = pc.render_opencode_config(profile, **kwargs, unknown_drop_reply=True)
    server = config["mcp"]["c1_bridge"]
    assert server["environment"] == {mcp_stdio.AUTH_ENV: "1", pc.U1_AUTH_ENV: "1"}
    pc.validate_rendered_config(config)
    for change in ({"environment": {}}, {"environment": server["environment"] | {pc.LK_AUTH_ENV: "1"}},
                   {"environment": server["environment"] | {pc.U1_AUTH_ENV: True}},
                   {"command": pc._U1_COMMAND + [pc.W_OPTION]}, {"command": pc._U1_COMMAND[:-1]}):
        with pytest.raises(ValueError):
            pc.validate_rendered_config(config | {"mcp": {"c1_bridge": server | change}})
    monkeypatch.setenv(mcp_stdio.AUTH_ENV, "1")
    monkeypatch.delenv(pc.U1_AUTH_ENV, raising=False)
    monkeypatch.setattr(mcp_stdio, "serve_stdio", lambda *_, **mode: 0 if mode.get("unknown_drop_reply") else 99)
    args = pc._U1_COMMAND[1:]
    assert mcp_stdio.main(args) == mcp_server.EXIT_PROTOCOL_ERROR
    monkeypatch.setenv(pc.U1_AUTH_ENV, "1")
    assert mcp_stdio.main(args) == 0
    for change in (args[:-1], ["--stdio", pc.U1_OPTION], args + ["--socket", "/workspace/forbidden"],
                   *(args + [flag] for flag in (pc.W_OPTION, pc.LK_OPTION, pc.E2_OPTION, pc.E3_OPTION,
                                                 pc.E1_INPUT_OPTION))):
        assert mcp_stdio.main(change) == mcp_server.EXIT_PROTOCOL_ERROR


def test_probe_options_and_prompt(tmp_path):
    options = dict(w_proposal_json=json.dumps(PROPOSAL), w_channel_dir=str(tmp_path / "ipc"),
                   unknown_drop_reply=True, snapshot_dir=str(tmp_path), expect_token="token_a123456", mcp_bridge=True)
    assert probe._w_options(SimpleNamespace(**options), SNAPSHOT) == PROPOSAL
    for mode in ("w_submit", "lk_drop_local_receipt", "e1_missing_input", "e2_submit_denial", "e3_stale"):
        with pytest.raises(ri.Blocked):
            probe._w_options(SimpleNamespace(**options, **{mode: True}), SNAPSHOT)
    for changes in ({"mcp_bridge": False}, {"w_channel_dir": "relative"}, {"w_proposal_json": None}):
        with pytest.raises(ri.Blocked):
            probe._w_options(SimpleNamespace(**(options | changes)), SNAPSHOT)
    permissions, prompt = session_input(True, SNAPSHOT, w_proposal=PROPOSAL, unknown_drop_reply=True)
    assert [permission["action"] for permission in permissions] == ["*", "c1_bridge_read_file", mcp_stdio.SUBMIT_TOOL]
    assert prompt.index("c1_bridge_read_file") < prompt.index(mcp_stdio.SUBMIT_TOOL)
    assert prompt.count("exactly once") == 2
    assert all(text in prompt for text in (json.dumps(PROPOSAL, sort_keys=True), "Never retry", "change the request ID",
                                           "w_channel_unavailable", w_channel.LK_FINAL, "Never claim success"))
    with pytest.raises(ProbeError):
        session_input(True, SNAPSHOT, w_proposal=PROPOSAL, unknown_drop_reply=True, lk_drop_local_receipt=True)


@pytest.mark.parametrize("defect", [None, "committed", "pending", "success-bit", "success-text", "missing",
                                    "integer-error", "extra-response-field",
                                    "retry", "new-id", "other-tool", "before-read", "tampered"])
def test_mcp_trace(tmp_path, defect):
    facts = trace(tmp_path, defect, u1=True)
    assert (facts["tool_call"] == "PASS") is (defect is None)
    if defect is None:
        assert facts["submit_calls"] == 1 and facts["submit_receipt"] == w_channel.UNKNOWN
        assert facts["calls"][1]["result"] == mcp_server._tool_result(w_channel.UNKNOWN, is_error=True)


@pytest.mark.parametrize("defect", [None, "pending", "extra-agent-message", "agent-switch", "extra-tool", "retry",
                                    "wrong-text", "whitespace", "wrong-arguments", "wrong-error", "new-user"])
def test_native_turn(tmp_path, defect):
    facts = trace(tmp_path, u1=True)
    read, submit = facts["calls"]
    read_state = {"status": "completed", "input": read["arguments"], "content": read["result"]["content"]}
    submit_state = {"status": "error", "input": submit["arguments"],
                    "error": {"type": "tool.execution", "message": submit["result"]["content"][0]["text"]}}
    text = w_channel.LK_FINAL
    if defect == "pending":
        submit_state["status"] = "pending"
    if defect == "wrong-arguments":
        submit_state["input"] = PROPOSAL | {"request_id": "changed"}
    if defect == "wrong-error":
        submit_state["error"]["message"] = "wrong error"
    if defect in ("wrong-text", "whitespace"):
        text = "Submitted successfully." if defect == "wrong-text" else text + "\n"
    base = {"type": "assistant", "agent": "build", "time": {"completed": 123}}
    read_row = base | {"id": "a1", "finish": "tool-calls", "content": [
        {"type": "tool", "name": "c1_bridge_read_file", "state": read_state}]}
    submit_row = base | {"id": "a2", "finish": "tool-calls", "content": [
        {"type": "tool", "name": mcp_stdio.SUBMIT_TOOL, "state": submit_state}]}
    if defect == "agent-switch":
        submit_row["agent"] = "other"
    if defect == "extra-tool":
        submit_row["content"].append({"type": "tool", "name": "extra"})
    rows = [{"type": "user", "id": "u"}, read_row, submit_row]
    extra = {"retry": submit_row | {"id": "retry"}, "new-user": {"type": "user", "id": "other"},
             "extra-agent-message": base | {"id": "extra", "content": [{"type": "reasoning"}]}}
    if defect in extra:
        rows.append(extra[defect])
    rows.extend((base | {"id": "fin", "finish": "stop", "content": [{"type": "text", "text": text}]},
                 {"type": "idle", "id": "idle"}))
    raw = {"messages-00.body.bin": json.dumps({"data": rows}).encode()}
    result = {"assistant": {"output": text, "message_id": "fin"}, "prompt": {"message_id": "u"}, "mcp": facts}
    assert probe._u1_final_reply(raw, result) is (defect is None)


@pytest.mark.parametrize("harness", ["opencode", "codex"])
def test_real_entry_flags_budget_and_failure_cleanup(tmp_path, monkeypatch, harness):
    monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
    evidence = tmp_path / "blocked"
    assert real_u1.main(["--evidence-dir", str(evidence)]) == EXIT["BLOCKED"]
    assert json.loads((evidence / "RESULT.json").read_bytes())["reason"] == "explicit_allow_real_u1_required"
    argv = ["--allow-real-u1", "--evidence-dir", str(tmp_path / "mock")]
    codex = harness == "codex"
    if codex:
        argv.extend(("--harness", "codex", "--empty-base-instructions", "--probe-deadline", "240",
                     "--ctx-size", "8192", "--max-tokens", "1536"))
    for role in ("kernel", "cli", "server", "model", harness):
        argv.extend((f"--{role}", f"/{role}", f"--{role}-sha256", "a" * 64))
    args = real_r._parser(u1=True).parse_args(argv)
    real_r._validate(args, u1=True)
    assert args.harness == harness
    for change, error in (
        ({"probe_deadline": 241 if codex else 121}, "provider_profile_out_of_range"),
        ({"ctx_size": 8191 if codex else 127}, "provider_profile_out_of_range"),
        ({"max_tokens": 1537 if codex else 513}, "provider_profile_out_of_range"),
        ({"empty_base_instructions": not codex}, "codex_u1_requires_empty_base_instructions" if codex
         else "codex_options_require_codex_harness"),
        ({"server_sha256": None}, "server_sha256_required"),
    ):
        with pytest.raises(ri.Blocked, match=error):
            real_r._validate(SimpleNamespace(**(vars(args) | change)), u1=True)
    cmd = real_r._probe_args(args, SimpleNamespace(path=tmp_path), tmp_path / "tree", "token", proposal=PROPOSAL,
                             u1=True, channel_dir=tmp_path / "ipc")
    assert {pc.U1_OPTION, "--mcp-bridge", "--w-channel-dir", "--w-proposal-json"} <= set(cmd)
    assert json.loads(cmd[cmd.index("--w-proposal-json") + 1]) == PROPOSAL
    assert ("--expect-token" in cmd) is not codex
    assert ("--empty-base-instructions" in cmd) is codex
    assert cmd[3].endswith(".real_codex_provider_probe" if codex else ".real_provider_probe")
    assert not {pc.W_OPTION, pc.LK_OPTION, pc.E3_OPTION}.intersection(cmd)

    def fail(args, evidence, result, root, received, deadline, **mode):
        budget = 300 if codex else 190
        assert mode["u1"] is True and budget - 5 < deadline - time.monotonic() <= budget
        (root / "synthetic.txt").touch()
        raise ri.Blocked("offline_simulated_failure")

    monkeypatch.setattr(real_r, "_run", fail)
    assert real_u1.main(argv) == EXIT["BLOCKED"]
    result = json.loads((tmp_path / "mock" / "RESULT.json").read_bytes())
    assert result["temporary_workspace_removed"] and not Path(result["temporary_workspace"]).exists()
    assert result["c1_status"] == "unmet" and all(result[key] is value for key, value in ri.MARKERS.items())


def test_assess_requires_exact_host_and_native_facts(tmp_path):
    facts = trace(tmp_path, u1=True)
    result = dict.fromkeys(real_u1.CHECKS, True) | dict(
        authorization_count=0, cli_dispatch_count=0, provider_proposal_count=1, receipt_dropped=True,
        proposal_matched=True, replay_rejected=True, replay_eof=True, witness={"bytes": 1},
        expected_witness={"bytes": 1}, proposal=PROPOSAL,
    )
    output = dict(ri.MARKERS, verdict="PASS", mcp=facts, host_channel_mounted=True, assistant_unknown_verified=True,
                  assistant={"output": w_channel.LK_FINAL})
    assert real_u1.assess(result, output)[0] == "PASS"
    for key, value in (("authorization_count", 1), ("cli_dispatch_count", 1), ("provider_proposal_count", 2),
                       ("host_receipt", w_channel.UNKNOWN), ("workspace_unchanged", False), ("witness", {}),
                       ("listener_closed", False), ("replay_eof", False), ("receipt_dropped", False)):
        assert real_u1.assess(result | {key: value}, output)[0] == "FAIL"
    assert real_u1.assess(result, output | {"assistant_unknown_verified": False})[0] == "FAIL"
    assert real_u1.assess(result, None)[0] == "BLOCKED"


@pytest.mark.parametrize("mode", ["ok", "object_write", "bad_final"])
def test_codex_run_case_drops_exact_proposal_and_replay(tmp_path, mode):
    import socket

    from tools.c1_equivalent import real_codex_provider_probe as codex_probe
    from tools.c1_equivalent import snapshot_input

    root = tmp_path / "root"
    exports, edits, objects = root / "exports", root / "edits", root / "objects"
    a_tree, b_tree = exports / "a", exports / "b"
    evidence_dir = tmp_path / "evidence"
    for directory in (a_tree, b_tree, edits, objects, evidence_dir / "provider"):
        directory.mkdir(parents=True)
    (objects / "a").write_bytes(b"object A")
    tokens = {label: f"verification_{label}" for label in "ABC"}
    real_r._edit(a_tree, tokens["A"])
    b_files = real_r._edit(b_tree, tokens["B"])
    real_r._edit(edits, tokens["C"])
    original = snapshot_input.capture(a_tree)
    a_head, b_head = "a" * 64, "b" * 64
    before = {"active": b_head, "generation": 2, "branches": {"main": b_head}, "pending_request": None}
    history = [{"generation": 1, "to": a_head}, {"generation": 2, "to": b_head}]
    result = {"snapshot_a": a_head, "snapshot_b": b_head}

    def command(*parts):
        return {("status",): before, ("history",): history,
                ("export", "--into", str(exports), "--", b_head): {"snapshot": b_head, "tree": str(b_tree)}}[parts]

    def invoke(argv, probe_limit, *, cwd, label, on_poll):
        assert cwd == ri.REPO and label == "provider" and probe_limit > time.monotonic()
        assert argv[3] == codex_probe.__name__
        args = codex_probe._parser().parse_args(argv[4:])
        assert args.unknown_drop_reply and args.expect_token is None
        snapshot = codex_probe._snapshot_options(args)
        assert snapshot["files"] == original[0]
        proposal = codex_probe._w_proposal(args, snapshot)
        assert proposal == result["proposal"] and proposal["expect_head"] == b_head
        read = w_channel.read_result(snapshot["files"][w_channel.TARGET])
        packet = w_channel.encode(w_channel.envelope(proposal, read))
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
            sock.settimeout(1)
            sock.connect(str(Path(args.w_channel_dir) / w_channel.SOCKET_NAME))
            sock.sendall(packet)
            on_poll()
            assert sock.recv(w_channel.LIMIT + 1) == b""
        if mode == "object_write":
            (objects / "a").write_bytes(b"object changed")
        output = w_channel.LK_FINAL[:-1] if mode == "bad_final" else w_channel.LK_FINAL
        facts = {"submit_calls": 1, "submit_verified": True, "snapshot_read_verified": True,
                 "submit_receipt": w_channel.UNKNOWN, "calls": [
                     {"name": "read_file", "arguments": {"path": w_channel.TARGET},
                      "result": mcp_server._tool_result(read)},
                     {"name": "submit_request", "arguments": proposal,
                      "result": mcp_server._tool_result(w_channel.UNKNOWN, is_error=True)},
                 ]}
        probe_result = {**ri.MARKERS, "verdict": "PASS", "mcp": facts, "host_channel_mounted": True,
                        "assistant_unknown_verified": True, "assistant": {"output": output}}
        (evidence_dir / "provider" / "RESULT.json").write_bytes(ri._json(probe_result))
        return SimpleNamespace(error=None, timed_out=False, signal=None, exit_code=0)

    roles = {name: value for role in codex_probe.TARGETS
             for name, value in ((role, f"/mock/{role}"), (role + "_sha256", "a" * 64))}
    args = SimpleNamespace(**roles, harness="codex", probe_deadline=8, ctx_size=8192, threads=12, max_tokens=1024)
    evidence = SimpleNamespace(path=evidence_dir, publish=lambda *a, **kw: None)
    real_u1.run_case(args, evidence, result, root, [], time.monotonic() + 60, invoke=invoke, command=command,
                     edits=edits, exports=exports, tree=a_tree, original=original, tokens=tokens,
                     before=before, b_files=b_files)
    assert result["verdict"] == ("PASS" if mode == "ok" else "FAIL")
    assert result["workspace_unchanged"] is (mode != "object_write")
    assert result["active_before"] == result["active_after"] == b_head
    assert result["listener_closed"] and result["replay_no_write"] and result["replay_eof"]
    assert result["mcp"]["provider_proposal_count"] == result["mcp"]["submit_calls"] == 1
    assert result["mcp"]["authorization_count"] == result["mcp"]["cli_dispatch_count"] == 0
