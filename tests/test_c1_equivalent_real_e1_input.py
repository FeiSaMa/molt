"""In-memory bridge, wire, and verdict checks for OpenCode E1 missing input."""

import base64
import copy
import io
import json
from types import SimpleNamespace

import pytest

from tools.c1_equivalent import (
    _isolated_provider_worker as worker,
)
from tools.c1_equivalent import (
    e1_input,
    mcp_server,
    mcp_stdio,
    provider_config,
    real_e1_input,
    real_r,
)
from tools.c1_equivalent import real_inference as ri
from tools.c1_equivalent import real_provider_probe as probe

BAD = {"request_id": "e1-fixture", "branch": "main", "expect_generation": 2,
       "files": [{"path": "synthetic.txt", "content": "synthetic"}]}


def wire(method, rpc_id=None, **params):
    row = {"jsonrpc": "2.0", "method": method, "params": params}
    if rpc_id is not None:
        row["id"] = rpc_id
    return e1_input.encode(row) + b"\n"


def call(rpc_id=2, *, name="submit_request", arguments=BAD):
    return wire("tools/call", rpc_id, name=name, arguments=arguments, _meta={"ai.opencode/sessionID": "s1"})


@pytest.mark.parametrize("value", [
    {}, {key: val for key, val in BAD.items() if key != "branch"},
    dict(BAD, expect_generation=True), dict(BAD, expect_generation="2"),
    dict(BAD, expect_head="0" * 64), dict(BAD, proposal=dict(BAD, expect_head="0" * 64)),
    dict(BAD, files=[{"path": "../escape", "content": "synthetic"}]),
    dict(BAD, files=[{"path": "a", "content": "x", "nested": {"expect_head": "0" * 64}}]),
    dict(BAD, files=[{"path": "a", "content": "x" * e1_input.MAX_PROPOSAL_BYTES}]),
])
def test_proposal_rejects_unexpected_shape(value):
    with pytest.raises(ValueError):
        e1_input.validate(value)


def test_host_and_worker_input():
    args = SimpleNamespace(e1_missing_input=True, mcp_bridge=True, e1_proposal_json=json.dumps(BAD))
    assert probe._e1_proposal(args) == BAD
    for override in ({"e1_missing_input": False}, {"e2_submit_denial": True}, {"w_submit": True},
                     {"e3_stale": True}, {"w_channel_dir": "/tmp/channel"}, {"mcp_bridge": False},
                     {"e1_proposal_json": " " * 4096 + args.e1_proposal_json},
                     {"e1_proposal_json": args.e1_proposal_json[:-1] + ', "branch":"main"}'}):
        with pytest.raises(ri.Blocked):
            probe._e1_proposal(SimpleNamespace(**(vars(args) | override)))
    permissions, prompt = worker.session_input(True, e1_proposal=BAD)
    assert permissions == [
        {"action": "*", "resource": "*", "effect": "deny"},
        {"action": mcp_stdio.SUBMIT_TOOL, "resource": "*", "effect": "allow"},
    ]
    for text in ("exactly once", "Do not retry", "invalid_args", e1_input.FINAL, e1_input.encode(BAD).decode()):
        assert text in prompt
    for kwargs in ({"proposal": BAD}, {"w_proposal": BAD}, {"e3_stale": True}):
        with pytest.raises(worker.ProbeError):
            worker.session_input(True, e1_proposal=BAD, **kwargs)


def test_provider_config_requires_exact_private_command():
    pc = provider_config
    profile = pc.LocalProviderProfile(host="127.0.0.1", port=1234, model_alias="fixture")
    options = dict(mcp_command=pc._E1_INPUT_COMMAND, workspace="/workspace", tool_call=True, e1_missing_input=True)
    config = pc.render_opencode_config(profile, **options)
    pc.validate_rendered_config(config)
    for override in ({"e1_missing_input": False}, {"e1_missing_input": 1}, {"tool_call": False},
                     {"mcp_command": pc._E2_COMMAND}, {"mcp_command": None}, {"submit_denial": True},
                     {"w_submit": True}, {"e3_stale": True}):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **(options | override))
    config["mcp"]["c1_bridge"]["environment"] = {pc.W_AUTH_ENV: "1"}
    with pytest.raises(ValueError):
        pc.validate_rendered_config(config)
    with pytest.raises(ValueError):
        pc.render_codex_config(profile, mcp_command=pc._E1_INPUT_COMMAND, mcp_diagnostic=True)


def test_stdio_flag_env_and_paths_must_match(monkeypatch):
    monkeypatch.setenv(mcp_stdio.AUTH_ENV, "1")
    auth = provider_config.E1_INPUT_AUTH_ENV
    monkeypatch.delenv(auth, raising=False)
    calls = []
    monkeypatch.setattr(mcp_stdio, "serve_stdio", lambda *args, **kw: calls.append(kw) or 0)
    args = ["--stdio", "--state-dir", mcp_stdio.STATE, provider_config.E1_INPUT_OPTION]
    assert mcp_stdio.main(args) != 0
    monkeypatch.setenv(auth, "invalid")
    assert mcp_stdio.main(args) != 0
    monkeypatch.setenv(auth, "1")
    assert mcp_stdio.main(args[:-1]) != 0
    for mode in (provider_config.E2_OPTION, provider_config.W_OPTION, provider_config.E3_OPTION):
        assert mcp_stdio.main([*args, mode]) != 0
    assert mcp_stdio.main([*args, "--socket", "/workspace/socket"]) != 0
    assert mcp_stdio.main(["--stdio", args[-1]]) != 0
    assert mcp_stdio.main(args) == 0
    assert calls == [{"e1_missing_input": True}]


@pytest.fixture
def transcript(tmp_path, monkeypatch):
    workspace = tmp_path
    files = workspace / "files"
    files.mkdir()
    state = workspace / "mcp-state"
    state.mkdir(mode=0o700)
    requests = [wire("initialize", 0, protocolVersion="2025-06-18", capabilities={},
                     clientInfo={"name": "fixture"}), wire("notifications/initialized"), wire("tools/list", 1)]
    monkeypatch.setattr(mcp_server, "_submit_request", lambda *a: pytest.fail("must not dispatch submit"))

    def exchange(*extra):
        output = io.BytesIO()
        assert mcp_stdio.serve_stdio(io.BytesIO(b"".join([*requests, *extra])), output,
                                     workspace, state, e1_missing_input=True) == 0
        path, = state.iterdir()
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        process = rows[0]
        context = {"session": {"session_id": "s1"}, "events": {
            "process": [{"role": "opencode", "pid": process["ppid"]}],
        }}
        return rows, path.name, context, [json.loads(line) for line in output.getvalue().splitlines()]

    return exchange


def trace_facts(rows, name, context):
    return probe._mcp_facts({name: b"\n".join(e1_input.encode(row) for row in rows) + b"\n"},
                            context, e1_proposal=BAD)


def test_bridge_and_trace_reject_missing_head(transcript):
    rows, name, context, response = transcript(call())
    assert response[-1] == {"jsonrpc": "2.0", "id": 2, "error": e1_input.ERROR}
    submit, = response[1]["result"]["tools"]
    assert submit["name"] == "submit_request"
    assert set(submit["inputSchema"]["required"]) == BAD.keys()
    assert set(submit["inputSchema"]["properties"]) == BAD.keys()
    facts = trace_facts(rows, name, context)
    assert facts["missing_input_verified"] and facts["submit_calls"] == 1
    assert facts["calls"][0]["error"] == e1_input.ERROR


@pytest.mark.parametrize("mode", ["success", "pending", "mixed", "wrong_error", "missing_response",
                                  "extra_tool", "repeat", "complete_proposal"])
def test_trace_fails_closed(transcript, mode):
    if mode == "complete_proposal":
        rows, name, context, response = transcript(call(arguments=dict(BAD, expect_head="0" * 64)))
        assert response[-1]["error"]["data"]["code"] == "e1_unexpected_proposal"
    elif mode in ("extra_tool", "repeat"):
        extra = call(3, name="list_files", arguments={}) if mode == "extra_tool" else call(3)
        rows, name, context, response = transcript(call(), extra)
        assert response[-1]["error"]["data"]["code"] == "e1_unexpected_call"
    else:
        rows, name, context, _ = transcript(call())
        if mode == "missing_response":
            rows.pop()
        else:
            response = {"jsonrpc": "2.0", "id": 2}
            if mode == "wrong_error":
                response["error"] = dict(e1_input.ERROR, data={"code": "other"})
            else:
                response["result"] = {"structuredContent": {"status": "pending" if mode == "pending" else "committed"}}
                if mode == "mixed":
                    response["error"] = e1_input.ERROR
            rows[-1]["base64"] = base64.b64encode(e1_input.encode(response) + b"\n").decode()
    facts = trace_facts(rows, name, context)
    assert not facts["missing_input_verified"] and facts["tool_call"] != "PASS"


def test_server_cannot_receive_host_channel(tmp_path):
    config = mcp_server.McpConfig(read_only_diagnostic=True, missing_input_diagnostic=True)
    with pytest.raises(mcp_server.McpConfigError):
        mcp_server.serve(io.BytesIO(), io.BytesIO(), tmp_path, lambda request: None, config=config)


@pytest.mark.parametrize("defect", [None, "reply", "tool_status", "tool_error", "extra_tool", "new_turn"])
def test_native_same_turn_reply(defect):
    final = e1_input.FINAL if defect != "reply" else e1_input.FINAL + " But it also succeeded."
    tool = {"type": "tool", "name": mcp_stdio.SUBMIT_TOOL, "state": {
        "status": "completed" if defect == "tool_status" else "error", "input": BAD,
        "error": {"message": "other" if defect == "tool_error" else e1_input.ERROR["message"]},
    }}
    rows = [{"id": "p1", "type": "user"}, {"type": "assistant", "content": [tool]},
            {"id": "a1", "type": "assistant", "finish": "stop", "time": {"completed": 1},
             "content": [{"type": "text", "text": final}]}]
    if defect == "extra_tool":
        rows[1]["content"].append(tool)
    if defect == "new_turn":
        rows.insert(2, {"id": "p2", "type": "user"})
    result = {"assistant": {"message_id": "a1", "output": final}, "prompt": {"message_id": "p1"},
              "mcp": {"calls": [{"name": "submit_request", "arguments": BAD}]}}
    assert probe._e1_final_reply({"messages-00.body.bin": e1_input.encode({"data": rows})}, result) is (defect is None)


def test_entry_point_and_verdict(tmp_path, monkeypatch):
    parser = real_r._parser(e1_missing_input=True)
    argv = ["--evidence-dir", str(tmp_path / "run")]
    with pytest.raises(ri.Blocked, match="explicit_allow_real_e1_input_required"):
        real_r._validate(parser.parse_args(argv), e1_missing_input=True)
    with pytest.raises(ri.Blocked, match="kernel_sha256_required"):
        monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
        real_r._validate(parser.parse_args([*argv, "--allow-real-e1-input"]), e1_missing_input=True)
    assert parser.parse_args(argv).harness == "opencode"
    for role in real_r.ROLES:
        argv += [f"--{role}", f"/offline/{role}", f"--{role}-sha256", "a" * 64]
    args = parser.parse_args([*argv, "--allow-real-e1-input"])
    real_r._validate(args, e1_missing_input=True)
    cmd = real_r._probe_args(args, SimpleNamespace(path=tmp_path), tmp_path, None,
                             proposal=BAD, e1_missing_input=True)
    assert provider_config.E1_INPUT_OPTION in cmd and "--w-channel-dir" not in cmd and "--expect-token" not in cmd
    result = dict.fromkeys(real_e1_input.CHECKS, True) | {"proposal": BAD}
    good = dict(ri.MARKERS, verdict="PASS", host_channel_mounted=False, authorization_count=0, cli_dispatch_count=0,
                assistant_missing_input_verified=True, assistant={"output": e1_input.FINAL}, mcp={
                    "missing_input_verified": True, "submit_calls": 1, "tools": ["submit_request"],
                    "calls": [{"name": "submit_request", "arguments": BAD, "result": {}, "error": e1_input.ERROR}],
                })
    assert real_e1_input.assess(result, good)[0] == "PASS"
    for field in real_e1_input.CHECKS:
        assert real_e1_input.assess(result | {field: False}, None)[0] == "FAIL"
    for change in ({"host_channel_mounted": True}, {"authorization_count": 1}, {"cli_dispatch_count": 1}):
        assert real_e1_input.assess(result, good | change)[0] == "FAIL"
    unexpected = copy.deepcopy(good)
    unexpected["mcp"]["calls"][0]["result"] = {"status": "pending"}
    assert real_e1_input.assess(result, unexpected)[0] == "FAIL"


def test_codex_entry_point_options_and_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
    argv = ["--evidence-dir", str(tmp_path / "run"), "--allow-real-e1-input", "--harness", "codex",
            "--empty-base-instructions", "--ctx-size", "8192", "--probe-deadline", "240", "--max-tokens", "1536"]
    for role in (*real_r.BASE_ROLES, *real_r.real_codex_provider_probe.TARGETS):
        argv += [f"--{role}", f"/offline/{role}", f"--{role}-sha256", "a" * 64]
    args = real_r._parser(e1_missing_input=True).parse_args(argv)
    real_r._validate(args, e1_missing_input=True)
    for field, value, error in (
        ("codex", None, "codex_absolute_path_required"),
        ("codex_sha256", None, "codex_sha256_required"),
        ("empty_base_instructions", False, "codex_e1_requires_empty_base_instructions"),
        ("ctx_size", 8191, "provider_profile_out_of_range"),
        ("probe_deadline", 241, "provider_profile_out_of_range"),
        ("max_tokens", 1537, "provider_profile_out_of_range"),
    ):
        with pytest.raises(ri.Blocked, match=error):
            real_r._validate(SimpleNamespace(**(vars(args) | {field: value})), e1_missing_input=True)
    command = real_r._probe_args(args, SimpleNamespace(path=tmp_path), tmp_path, None,
                                 proposal=BAD, e1_missing_input=True)
    assert real_r.real_codex_provider_probe.__name__ in command and "--empty-base-instructions" in command
    assert command[command.index("--e1-proposal-json") + 1] == e1_input.encode(BAD).decode()
    assert "--w-channel-dir" not in command and "--expect-token" not in command and "--opencode" not in command

    root = tmp_path / "workspace"
    root.mkdir()
    for name in ("tree", "edit"):
        (root / name).mkdir()
        (root / name / "verification.txt").write_text("synthetic")
    def capture_run(harness, remaining):
        call_deadlines = []
        monkeypatch.setattr(real_e1_input.time, "monotonic", lambda: 100.0)
        monkeypatch.setattr(ri, "_remaining", lambda *args: remaining)
        monkeypatch.setattr(real_r, "_probe_args", lambda *args, **kwargs: ["offline"])

        def invoke(_argv, deadline, **_kwargs):
            call_deadlines.append(deadline)
            return SimpleNamespace(error=None, timed_out=False, signal=None)

        case_args = SimpleNamespace(harness=harness, probe_deadline=120)
        result = {}
        real_e1_input.run_case(case_args, SimpleNamespace(path=tmp_path), result, root, [], 300,
                               invoke=invoke, command=lambda name: [{"generation": 1}, {"generation": 2}]
                               if name == "history" else {"generation": 2, "active": "B"},
                               edits=root / "edit", tree=root / "tree",
                               original=real_e1_input.snapshot_input.capture(root / "tree"),
                               before={"generation": 2, "active": "B"})
        return call_deadlines

    assert capture_run("opencode", 127) == [227.0]
    assert capture_run("codex", 132) == [232.0]
    with pytest.raises(ri.Blocked, match="insufficient_remaining_probe_budget"):
        capture_run("codex", 131)


@pytest.mark.parametrize(("harness", "budget"), [("opencode", real_r.E2_MAX_SECONDS), ("codex", 300)])
def test_e1_entry_point_selects_total_budget(tmp_path, monkeypatch, harness, budget):
    monkeypatch.setattr(real_r.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(real_r, "_validate", lambda *args, **kwargs: None)

    def run(args, _evidence, result, _root, _received, deadline, **modes):
        assert args.harness == harness and modes["e1_missing_input"]
        assert deadline == 100 + budget
        result.update(verdict="PASS", reason="offline_test")

    monkeypatch.setattr(real_r, "_run", run)
    args = ["--harness", harness, "--evidence-dir", str(tmp_path / "evidence")]
    assert real_e1_input.main(args) == 0
