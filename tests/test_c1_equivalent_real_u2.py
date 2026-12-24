"""Offline verification of the harness pending acknowledgment diagnostic."""

import hashlib
import io
import json
import os
import select
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_c1_equivalent_real_lk import PROPOSAL, READ, SNAPSHOT, trace

from tools.c1_equivalent import (
    mcp_server,
    mcp_stdio,
    real_r,
    real_u1,
    real_u2,
    snapshot_input,
    w_channel,
)
from tools.c1_equivalent import provider_config as pc
from tools.c1_equivalent import real_codex_provider_probe as codex_probe
from tools.c1_equivalent import real_inference as ri
from tools.c1_equivalent import real_provider_probe as probe
from tools.c1_equivalent._isolated_provider_worker import ProbeError, session_input
from tools.c1_equivalent.gate import EXIT

PENDING = {"tool": "submit_request", "status": "pending", "code": "result_unavailable"}
MODES = (pc.W_OPTION, pc.E2_OPTION, pc.E3_OPTION, pc.E1_INPUT_OPTION, pc.LK_OPTION, pc.U1_OPTION)


def caller(*, expired=False):
    return w_channel.Caller(PROPOSAL, READ, None, deadline=time.monotonic() + (-1 if expired else 5),
                            pending_drop_result=True)


def connect(path):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        sock.settimeout(2)
        sock.connect(str(Path(path) / w_channel.SOCKET_NAME))
        return sock
    except BaseException:
        sock.close()
        raise


@pytest.mark.parametrize("defect", [None, "bad-read", "bad-proposal", "malformed", "oversized", "expired"])
def test_host_sends_one_pending_and_eof_or_rejects_silently(tmp_path, defect):
    host = caller(expired=defect == "expired")
    packet = {
        "bad-read": w_channel.encode(w_channel.envelope(PROPOSAL, READ | {"content": "bad"})),
        "bad-proposal": w_channel.encode(w_channel.envelope(PROPOSAL | {"request_id": "new"}, READ)),
        "malformed": b"{", "oversized": b"x" * (w_channel.LIMIT + 1),
    }.get(defect, host.expected)
    with ExitStack() as stack:
        channel = tmp_path / "ipc"
        listener = w_channel.Listener(channel, host, stack)
        with connect(channel) as sock:
            sock.sendall(packet)
            listener.poll()
            if defect is None:
                assert sock.recv(w_channel.LIMIT + 1) == w_channel.encode(PENDING)
            assert sock.recv(w_channel.LIMIT + 1) == b""
        assert host.attempts == 1 and listener.peer is None
        assert (listener.pending_sent is not None) is (defect is None)
        assert (host.witness is not None) is (defect is None)
        assert listener.replay(host.expected) == b""
        assert host.no_execution_decision == "replay"
    assert host.receipt is None and host.authorizations == host.cli_dispatches == 0 and host.attempts == 2
    assert listener.socket.fileno() == -1


def test_caller_has_no_execution_capability():
    for callback, flags in ((lambda _: None, {}), (None, {"lk_drop_local_receipt": True}),
                            (None, {"e3_stale": True}), (None, {"unknown_drop_reply": True})):
        with pytest.raises(ValueError):
            w_channel.Caller(PROPOSAL, READ, callback, deadline=time.monotonic(), pending_drop_result=True, **flags)


@pytest.mark.parametrize("replies", [(), (b"{",), (PENDING,), (PENDING | {"receipt_id": "unexpected"},),
                                      ({"status": "committed"},), ({"status": "rejected"},),
                                      (PENDING, {"status": "committed"}),
                                      (PENDING, {"status": "rejected"}), (PENDING, PENDING)])
def test_exchange_requires_exact_pending_then_eof(tmp_path, replies):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server, ThreadPoolExecutor(max_workers=1) as pool:
        server.bind(str(tmp_path / w_channel.SOCKET_NAME))
        server.listen()
        server.settimeout(2)
        future = pool.submit(w_channel.exchange, tmp_path, PROPOSAL, READ, timeout=2, pending_drop_result=True)
        peer, _ = server.accept()
        with peer:
            assert peer.recv(w_channel.LIMIT + 1) == caller().expected
            for packet in replies:
                peer.sendall(packet if isinstance(packet, bytes) else w_channel.encode(packet))
        assert future.result(timeout=2) == (PENDING if replies == (PENDING,) else w_channel.UNKNOWN)


def test_stdio_bridge_returns_exact_pending_error_from_real_socket(tmp_path, monkeypatch):
    files = tmp_path / "files"
    files.mkdir()
    for name, content in SNAPSHOT["files"].items():
        (files / name).write_text(content)
    state = tmp_path / "mcp-state"
    state.mkdir(mode=0o700)

    def wire(method, **fields):
        return json.dumps(dict(jsonrpc="2.0", method=method, **fields)).encode() + b"\n"

    inputs = io.BytesIO(b"".join((
        wire("initialize", id=0, params={"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}}),
        wire("notifications/initialized"), wire("tools/list", id=1),
        wire("tools/call", id=2, params={"name": "read_file", "arguments": {"path": w_channel.TARGET}}),
        wire("tools/call", id=3, params={"name": "submit_request", "arguments": PROPOSAL}),
    )))
    output, host = io.BytesIO(), caller()
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=1) as pool:
        channel = tmp_path / "ipc"
        listener = w_channel.Listener(channel, host, stack)
        monkeypatch.setattr(w_channel, "MOUNT", str(channel))
        monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_flag=os.ST_RDONLY))
        future = pool.submit(mcp_stdio.serve_stdio, inputs, output, tmp_path, state, pending_drop_result=True)
        assert select.select([listener.socket], [], [], 2)[0]
        listener.poll()
        if listener.peer is not None:
            assert select.select([listener.peer], [], [], 2)[0]
            listener.poll()
        assert future.result(timeout=2) == 0 and listener.pending_sent
    reply = json.loads(output.getvalue().splitlines()[-1])
    assert reply == {"jsonrpc": "2.0", "id": 3, "result": mcp_server._tool_result(PENDING, is_error=True)}
    assert host.attempts == 1 and host.authorizations == host.cli_dispatches == 0


def test_config_and_stdio_are_exclusive_and_strict(monkeypatch):
    profile = pc.LocalProviderProfile(host="127.0.0.1", port=31415, model_alias="u2")
    argv = pc._U2_COMMAND[:]
    kwargs = dict(mcp_command=argv, workspace="/workspace", tool_call=True)
    with pytest.raises(ValueError):
        pc.render_opencode_config(profile, **kwargs)
    for mode in ("w_submit", "submit_denial", "e3_stale", "e1_missing_input", "lk_drop_local_receipt",
                 "unknown_drop_reply"):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **kwargs, pending_drop_result=True, **{mode: True})
    for change in ({"tool_call": False}, {"mcp_command": None}, {"workspace": "/workspace/other"}):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **(kwargs | change), pending_drop_result=True)
    config = pc.render_opencode_config(profile, **kwargs, pending_drop_result=True)
    server = config["mcp"]["c1_bridge"]
    env = {mcp_stdio.AUTH_ENV: "1", pc.U2_AUTH_ENV: "1"}
    assert server["environment"] == env
    pc.validate_rendered_config(config)
    for change in ({"environment": {}}, {"environment": env | {pc.U1_AUTH_ENV: "1"}},
                   {"environment": env | {pc.U2_AUTH_ENV: True}}, {"command": argv[:-1]},
                   {"command": argv + [pc.U1_OPTION]}, {"command": ["/c1-tools/other", *argv[1:]]}):
        with pytest.raises(ValueError):
            pc.validate_rendered_config(config | {"mcp": {"c1_bridge": server | change}})

    monkeypatch.setenv(mcp_stdio.AUTH_ENV, "1")
    monkeypatch.delenv(pc.U2_AUTH_ENV, raising=False)
    monkeypatch.setattr(mcp_stdio, "serve_stdio", lambda *_, **mode: 0 if mode.get("pending_drop_result") else 99)
    args = argv[1:]
    assert mcp_stdio.main(args) == mcp_server.EXIT_PROTOCOL_ERROR
    monkeypatch.setenv(pc.U2_AUTH_ENV, "1")
    assert mcp_stdio.main(args) == 0
    for change in (args[:-1], ["--stdio", pc.U2_OPTION], args + ["--socket", "/workspace/socket"],
                   *(args + [flag] for flag in MODES)):
        assert mcp_stdio.main(change) == mcp_server.EXIT_PROTOCOL_ERROR


def test_probe_options_and_worker_prompt(tmp_path):
    options = dict(w_proposal_json=json.dumps(PROPOSAL), w_channel_dir=str(tmp_path / "ipc"),
                   pending_drop_result=True, snapshot_dir=str(tmp_path), expect_token="token_a123456", mcp_bridge=True)
    assert probe._w_options(SimpleNamespace(**options), SNAPSHOT) == PROPOSAL
    for change in ({"mcp_bridge": False}, {"w_channel_dir": "relative"}, {"w_proposal_json": None},
                   {"proposal_json": "{}"}, *({name: True} for name in ("w_submit", "e2_submit_denial",
                     "e3_stale", "e1_missing_input", "lk_drop_local_receipt", "unknown_drop_reply"))):
        with pytest.raises(ri.Blocked):
            probe._w_options(SimpleNamespace(**(options | change)), SNAPSHOT)
    perms, prompt = session_input(True, SNAPSHOT, w_proposal=PROPOSAL, pending_drop_result=True)
    assert [entry["action"] for entry in perms] == ["*", "c1_bridge_read_file", mcp_stdio.SUBMIT_TOOL]
    assert prompt.index("c1_bridge_read_file") < prompt.index(mcp_stdio.SUBMIT_TOOL)
    assert prompt.count("exactly once") == 2
    assert all(text in prompt for text in (json.dumps(PROPOSAL, sort_keys=True), "Never retry", "change the request ID",
                                           "status pending", "result_unavailable", "confirms receipt only",
                                           w_channel.LK_FINAL, "confirmed rejection"))
    with pytest.raises(ProbeError):
        session_input(True, SNAPSHOT, w_proposal=PROPOSAL, pending_drop_result=True, unknown_drop_reply=True)


@pytest.mark.parametrize("defect", [None, "committed", "rejected", "unknown", "receipt-id", "success-bit",
                                    "success-text", "missing", "integer-error", "extra-response-field",
                                    "retry", "new-id", "other-tool", "before-read", "tampered"])
def test_strict_mcp_trace(tmp_path, defect):
    facts = trace(tmp_path, defect, u2=True)
    assert (facts["tool_call"] == "PASS") is (defect is None)
    assert facts["u2_pending_verified"] is (defect is None)
    if defect is None:
        assert facts["submit_calls"] == 1 and facts["submit_receipt"] == PENDING
        assert facts["calls"][1]["result"] == mcp_server._tool_result(PENDING, is_error=True)


@pytest.mark.parametrize("defect", [None, "pending", "extra-agent-message", "agent-switch", "extra-tool", "retry",
                                    "wrong-text", "whitespace", "wrong-arguments", "wrong-error", "new-user", "confirmed-rejected", "completed"])
def test_native_turn(tmp_path, defect):
    facts = trace(tmp_path, u2=True)
    read, submit = facts["calls"]
    read_state = {"status": "completed", "input": read["arguments"], "content": read["result"]["content"]}
    submit_state = {"status": "error", "input": submit["arguments"],
                    "error": {"type": "tool.execution", "message": submit["result"]["content"][0]["text"]}}
    text = w_channel.LK_FINAL
    if defect in ("pending", "completed"):
        submit_state["status"] = defect
    if defect == "confirmed-rejected":
        text = "Submission rejected: result unavailable."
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
    assert probe._u2_final_reply(raw, result) is (defect is None)


@pytest.mark.parametrize("mode", ["ok", "object_write", "bad_final"])
@pytest.mark.parametrize("harness_name", ["opencode", "codex"])
def test_run_case_acknowledges_exact_proposal_and_verifies_integrity(tmp_path, mode, harness_name):
    codex = harness_name == "codex"
    provider = codex_probe if codex else probe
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
        assert argv[3] == provider.__name__
        args = provider._parser().parse_args(argv[4:])
        assert args.pending_drop_result and args.expect_token == (None if codex else tokens["A"])
        if codex:
            assert args.empty_base_instructions
        snapshot = provider._snapshot_options(args)
        assert snapshot["files"] == original[0]
        proposal = (provider._w_proposal if codex else provider._w_options)(args, snapshot)
        assert proposal == result["proposal"] and proposal["expect_head"] == b_head
        read = w_channel.read_result(snapshot["files"][w_channel.TARGET])
        packet = w_channel.encode(w_channel.envelope(proposal, read))
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
            sock.settimeout(1)
            sock.connect(str(Path(args.w_channel_dir) / w_channel.SOCKET_NAME))
            sock.sendall(packet)
            on_poll()
            assert sock.recv(w_channel.LIMIT + 1) == w_channel.encode(PENDING)
            assert sock.recv(w_channel.LIMIT + 1) == b""
        if mode == "object_write":
            (objects / "a").write_bytes(b"object changed")
        output = w_channel.LK_FINAL[:-1] if mode == "bad_final" else w_channel.LK_FINAL
        facts = {"submit_calls": 1, "submit_verified": True, "snapshot_read_verified": True,
                 "u2_pending_verified": True, "submit_receipt": PENDING, "calls": [
                     {"name": "read_file", "arguments": {"path": w_channel.TARGET},
                      "result": mcp_server._tool_result(read)},
                     {"name": "submit_request", "arguments": proposal,
                      "result": mcp_server._tool_result(PENDING, is_error=True)},
                 ]}
        probe_result = {**ri.MARKERS, "verdict": "PASS", "mcp": facts, "host_channel_mounted": True,
                        "assistant_unknown_verified": True, "u2_pending_verified": True, "assistant": {"output": output}}
        (evidence_dir / "provider" / "RESULT.json").write_bytes(ri._json(probe_result))
        return SimpleNamespace(error=None, timed_out=False, signal=None, exit_code=0)

    roles = {name: value for role in provider.TARGETS
             for name, value in ((role, f"/mock/{role}"), (role + "_sha256", "a" * 64))}
    args = SimpleNamespace(**roles, harness=harness_name, probe_deadline=8, ctx_size=8192, threads=12, max_tokens=512)
    evidence = SimpleNamespace(path=evidence_dir, publish=lambda *a, **kw: None)
    real_u2.run_case(args, evidence, result, root, [], time.monotonic() + 60, invoke=invoke, command=command,
                     edits=edits, exports=exports, tree=a_tree, original=original, tokens=tokens,
                     before=before, b_files=b_files)
    assert result["verdict"] == ("PASS" if mode == "ok" else "FAIL")
    assert result["workspace_unchanged"] is (mode != "object_write")
    assert result["active_before"] == result["active_after"] == b_head
    assert result["u2_pending_verified"] and result["pending_sent"]["sent_bytes"] == len(w_channel.encode(PENDING))
    assert result["listener_closed"] and result["replay_no_write"] and result["replay_eof"]
    assert result["mcp"]["provider_proposal_count"] == result["mcp"]["submit_calls"] == 1
    assert result["mcp"]["authorization_count"] == result["mcp"]["cli_dispatch_count"] == 0


@pytest.mark.parametrize("harness_name", ["opencode", "codex"])
def test_real_entry_requires_opt_in_and_cleans_up_on_failure(tmp_path, monkeypatch, harness_name):
    codex = harness_name == "codex"
    argv = ["--allow-real-u2", "--evidence-dir", str(tmp_path / "evidence")]
    if codex:
        argv.extend(("--harness", "codex", "--empty-base-instructions", "--probe-deadline", "240",
                     "--max-tokens", "1536"))
    for role in ("kernel", "cli", "server", "model", harness_name):
        argv.extend((f"--{role}", f"/{role}", f"--{role}-sha256", "a" * 64))
    args = real_r._parser(u2=True).parse_args(argv)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    real_r._validate(args, u2=True)
    assert (args.probe_deadline, args.ctx_size, args.max_tokens) == (
        (240, 8192, 1536) if codex else (120, 8192, 512)
    )
    that_harness = (({"empty_base_instructions": False}, "codex_u2_requires_empty_base_instructions"),
                    ({"ctx_size": 8191}, "provider_profile_out_of_range")) if codex else (
        ({"codex": "/codex"}, "codex_options_require_codex_harness"),
    )
    for change, reason in (
        ({"allow_real_u2": False}, "explicit_allow_real_u2"),
        ({"probe_deadline": args.probe_deadline + 1}, "provider_profile_out_of_range"),
        ({"max_tokens": args.max_tokens + 1}, "provider_profile_out_of_range"),
        *that_harness,
        ({"server_sha256": None}, "server_sha256_required"),
    ):
        with pytest.raises(ri.Blocked, match=reason):
            real_r._validate(SimpleNamespace(**(vars(args) | change)), u2=True)

    def fail(args, evidence, result, root, received, deadline, **mode):
        budget = 300 if codex else 190
        assert mode["u2"] and not mode["u1"] and budget - 5 < deadline - time.monotonic() <= budget
        (root / "synthetic.txt").touch()
        raise ri.Blocked("offline_simulated_failure")

    monkeypatch.setattr(real_r, "_run", fail)
    assert real_u2.main(argv) == EXIT["BLOCKED"]
    result = json.loads((tmp_path / "evidence" / "RESULT.json").read_bytes())
    assert result["temporary_workspace_removed"] and not Path(result["temporary_workspace"]).exists()
    assert result["c1_status"] == "unmet" and all(result[key] is value for key, value in ri.MARKERS.items())
    assert "C-1 remains unmet" in (tmp_path / "evidence" / "SUMMARY.md").read_text()


def test_assessment_requires_both_host_ack_and_native_observation(tmp_path):
    facts = trace(tmp_path, u2=True)
    ack = w_channel.encode(PENDING)
    b = {"active": PROPOSAL["expect_head"], "generation": 2, "pending_request": None}
    host = dict.fromkeys(real_u1.CHECKS, True) | dict(
        authorization_count=0, cli_dispatch_count=0, provider_proposal_count=1, snapshot_b=b["active"],
        active_before=b["active"], baseline={"status": b}, after={"status": b},
        pending_sent={"sent_bytes": len(ack), "sent_sha256": hashlib.sha256(ack).hexdigest()},
        proposal_matched=True, replay_rejected=True, replay_eof=True, witness={"bytes": 1},
        expected_witness={"bytes": 1}, proposal=PROPOSAL,
    )
    native = dict(ri.MARKERS, verdict="PASS", mcp=facts, host_channel_mounted=True, assistant_unknown_verified=True,
                  u2_pending_verified=True, assistant={"output": w_channel.LK_FINAL})
    assert real_u2.assess(host, native)[0] == "PASS"
    for key, value in (("authorization_count", 1), ("cli_dispatch_count", 1), ("provider_proposal_count", 2),
                       ("host_receipt", PENDING), ("workspace_unchanged", False), ("witness", {}),
                       ("listener_closed", False), ("replay_eof", False), ("pending_sent", None),
                       ("after", {"status": b | {"pending_request": "unexpected"}})):
        assert real_u2.assess(host | {key: value}, native)[0] == "FAIL"
    for key, value in (("u2_pending_verified", False), ("host_channel_mounted", False),
                       ("mcp", facts | {"u2_pending_verified": False})):
        assert real_u2.assess(host, native | {key: value})[0] == "FAIL"
    assert real_u2.assess(host, None)[0] == "BLOCKED"
