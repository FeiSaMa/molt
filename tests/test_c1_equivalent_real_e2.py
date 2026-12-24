"""Offline contract tests for the isolated E2 diagnostic."""

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.c1_equivalent import _isolated_provider_worker as worker
from tools.c1_equivalent import mcp_server, mcp_stdio, real_e2, real_r
from tools.c1_equivalent import provider_config as pc
from tools.c1_equivalent import real_inference as ri
from tools.c1_equivalent import real_provider_probe as probe

PROPOSAL = {
    "request_id": "e2-test", "branch": "main", "expect_generation": 2, "expect_head": "a" * 64,
    "files": [{"path": "new.txt", "content": "synthetic change"}],
}


def wire(frame):
    return (json.dumps({"jsonrpc": "2.0", **frame}) + "\n").encode()


def request(method, rpc_id=None, **params):
    return {"method": method, "params": params, **({"id": rpc_id} if rpc_id is not None else {})}


def handshake():
    return [
        request("initialize", 0, protocolVersion="2025-06-18", capabilities={}, clientInfo={}),
        request("notifications/initialized"), request("tools/list", 1),
    ]


def submit(args, rpc_id=2):
    return request("tools/call", rpc_id, name="submit_request", arguments=args,
                   _meta={"ai.opencode/sessionID": "s1"})


def test_server_denies_after_validation_without_channel_or_write(tmp_path):
    (tmp_path / "original").write_text("unchanged")
    (tmp_path / "link").symlink_to(tmp_path.parent)
    calls = [
        submit(dict(PROPOSAL, expect_generation=True)),
        submit(dict(PROPOSAL, files=[], deletes=["link/escape"]), 3),
        submit(PROPOSAL, 4),
    ]
    before = sorted((p.name, p.lstat()) for p in tmp_path.iterdir())
    stdout = io.BytesIO()
    config = mcp_server.McpConfig(read_only_diagnostic=True, submit_denial_diagnostic=True)

    def forbidden_channel(_):
        pytest.fail("submit channel called")

    assert mcp_server.serve(io.BytesIO(b"".join(map(wire, handshake() + calls))), stdout,
                            tmp_path, forbidden_channel, config=config) == 0
    _, tools, invalid, outside, denied = map(json.loads, stdout.getvalue().splitlines())
    assert [t["name"] for t in tools["result"]["tools"]] == [*mcp_stdio.TOOLS, "submit_request"]
    assert invalid["error"]["data"]["code"] == "invalid_args"
    assert outside["error"]["data"]["code"] == "path_rejected"
    assert denied["result"]["isError"] is True
    assert denied["result"]["structuredContent"] == {
        "tool": "submit_request", "status": "rejected", "code": "authorization_denied",
        "request_id": "e2-test", "authorization_issued": False, "cli_invoked": False,
        "state_written": False,
    }
    assert sorted((p.name, p.lstat()) for p in tmp_path.iterdir()) == before
    assert (tmp_path / "original").read_text() == "unchanged"


@pytest.mark.parametrize("kwargs", [
    {"submit_denial_diagnostic": True},
    {"read_only_diagnostic": True, "allow_submit": True, "submit_denial_diagnostic": True},
    {"read_only_diagnostic": True, "submit_denial_diagnostic": 1},
])
def test_conflicting_modes_are_rejected(kwargs):
    with pytest.raises(mcp_server.McpConfigError):
        mcp_server.McpConfig(**kwargs).validate()


def test_provider_config_requires_exact_opencode_stdio_mode():
    profile = pc.LocalProviderProfile(host="127.0.0.1", port=8011, model_alias="local-model")
    command = [mcp_stdio.BRIDGE, "--stdio", "--workspace", mcp_stdio.WORKSPACE,
               "--state-dir", mcp_stdio.STATE, pc.E2_OPTION]
    options = {"mcp_command": command, "workspace": mcp_stdio.WORKSPACE, "tool_call": True}
    config = pc.render_opencode_config(profile, **options, submit_denial=True)
    pc.validate_rendered_config(config)
    with pytest.raises(ValueError):
        pc.render_opencode_config(profile, **options)
    with pytest.raises(ValueError):
        pc.render_codex_config(profile, mcp_command=command, mcp_diagnostic=True)
    with pytest.raises(ValueError):
        pc.render_opencode_config(profile, **(options | {"tool_call": False}), submit_denial=True)
    for invalid in ([*command[:-1]], [*command, pc.E2_OPTION], [*command[:4], "--socket", *command[5:]],
                    ["/c1-tools/other", *command[1:]]):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **(options | {"mcp_command": invalid}), submit_denial=True)
    config["mcp"]["c1_bridge"]["command"][5] = "/workspace/other"
    with pytest.raises(ValueError):
        pc.validate_rendered_config(config)


@pytest.mark.parametrize(("base", "e2_env", "flags", "accepted"), [
    (None, "1", [pc.E2_OPTION], False),
    ("1", None, [pc.E2_OPTION], False),
    ("1", "0", [pc.E2_OPTION], False),
    ("1", "1", [], False),
    ("1", "1", [pc.E2_OPTION, "--workspace", "/workspace/other"], False),
    ("1", "1", [pc.E2_OPTION, "--socket", "/workspace/k.sock"], False),
    ("1", "1", [pc.E2_OPTION, "--state-dir", "/workspace/other"], False),
    ("1", "1", [pc.E2_OPTION], True),
    ("1", None, [], True),
])
def test_stdio_requires_both_grants_and_preserves_paths(monkeypatch, base, e2_env, flags, accepted):
    for key, value in ((mcp_stdio.AUTH_ENV, base), (pc.E2_AUTH_ENV, e2_env)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    calls = []
    monkeypatch.setattr(mcp_stdio, "serve_stdio", lambda *args, **kwargs: calls.append((args, kwargs)) or 0)
    assert (mcp_stdio.main(["--stdio", *flags]) == 0) is accepted
    assert bool(calls) is accepted
    if accepted:
        (args, kwargs), = calls
        assert args[2:] == (Path(mcp_stdio.WORKSPACE), Path(mcp_stdio.STATE))
        assert kwargs.get("submit_denial", False) is (pc.E2_OPTION in flags)


def test_worker_and_proposal_options():
    args = SimpleNamespace(mcp_bridge=True, e2_submit_denial=True, snapshot_dir=None,
                           snapshot_file=None, expect_token=None, proposal_json=json.dumps(PROPOSAL))
    assert probe._e2_proposal(args) == PROPOSAL
    perms, prompt = worker.session_input(True, proposal=PROPOSAL)
    assert perms == [
        {"action": "*", "resource": "*", "effect": "deny"},
        {"action": "c1_bridge_submit_request", "resource": "*", "effect": "allow"},
    ]
    assert json.dumps(PROPOSAL, sort_keys=True) in prompt
    assert "exactly once" in prompt and "Do not retry" in prompt and "Submission rejected" in prompt
    assert mcp_stdio.SUBMIT_TOOL not in worker.session_input(True)[1]
    with pytest.raises(worker.ProbeError, match="requires_mcp_bridge"):
        worker.session_input(False, proposal=PROPOSAL)
    args.proposal_json = '{"files": [], "files": []}'
    with pytest.raises(ri.Blocked, match="invalid_e2_proposal"):
        probe._e2_proposal(args)
    args.proposal_json = None
    assert probe._e2_proposal(args)["files"]
    args.mcp_bridge = False
    with pytest.raises(ri.Blocked, match="requires_mcp_bridge"):
        probe._e2_proposal(args)
    args.e2_submit_denial = False
    assert probe._e2_proposal(args) is None


def bridge_trace(tmp_path, mode):
    args = PROPOSAL if mode != "wrong-args" else dict(PROPOSAL, expect_generation=3)
    rows = handshake() + [submit(args)]
    if mode in {"retry", "unanswered-retry"}:
        rows.append(submit(PROPOSAL, 3))
    if mode == "missing-call":
        rows.pop()
    output = io.BytesIO()
    config = mcp_server.McpConfig(read_only_diagnostic=True, submit_denial_diagnostic=True)
    assert mcp_server.serve(io.BytesIO(b"".join(map(wire, rows))), output, tmp_path, config=config) == 0
    output_lines = iter(output.getvalue().splitlines(keepends=True))
    captured = io.BytesIO()
    record = mcp_stdio.Trace(captured)
    record.record({"pid": 10, "ppid": 5})
    for row in rows:
        record.frame("request", wire(row))
        if "id" not in row:
            continue
        reply = next(output_lines)
        if row["id"] == 3 and mode == "unanswered-retry":
            continue
        if row["id"] == 2 and mode in {"wrong-code", "write-flag", "unanswered"}:
            if mode == "unanswered":
                continue
            parsed = json.loads(reply)
            if mode == "wrong-code":
                parsed["result"]["structuredContent"]["code"] = "submit_disabled"
            else:
                parsed["result"]["structuredContent"]["cli_invoked"] = True
            reply = wire(parsed)
        record.frame("response", reply)
    return captured.getvalue()


@pytest.mark.parametrize("mode", ["exact", "wrong-args", "retry", "unanswered-retry", "missing-call",
                                  "wrong-code", "write-flag", "unanswered", "wrong-session"])
def test_raw_trace_requires_one_exact_denial(tmp_path, mode):
    result = {"session": {"session_id": "s2" if mode == "wrong-session" else "s1"},
              "events": {"process": [{"role": "opencode", "pid": 5}]}}
    raw = {"bridge-10.jsonl": bridge_trace(tmp_path, mode)}
    facts = probe._mcp_facts(raw, result, proposal=PROPOSAL)
    assert facts["submit_denial_verified"] is (mode == "exact")
    assert (facts["tool_call"] == "PASS") is (mode == "exact")
    if mode == "unanswered-retry":
        assert facts["submit_calls"] == 2


@pytest.mark.parametrize(("output", "raw_output", "accepted"), [
    ("Submission rejected.", "Submission rejected.", True),
    ("Authorization denied.", "Authorization denied.", True),
    ("Submission rejected. Commit succeeded.", "Submission rejected. Commit succeeded.", False),
    ("Submission rejected.", "Success", False),
    ("", "", False),
])
def test_final_reply_requires_raw_assistant_denial(output, raw_output, accepted):
    raw = {"messages-00.body.bin": json.dumps({"data": [
        {"type": "user", "id": "p1"}, {"type": "assistant", "id": "a1", "finish": "stop",
                                    "time": {"completed": 123},
                                    "content": [{"type": "text", "text": raw_output}]},
    ]}).encode()}
    result = {"prompt": {"message_id": "p1"}, "assistant": {"message_id": "a1", "output": output}}
    assert probe._e2_final_reply(raw, result) is accepted


def test_real_e2_arguments_and_assessment(monkeypatch):
    monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
    opts = [arg for role in real_r.ROLES
            for arg in (f"--{role}", f"/{role}", f"--{role}-sha256", "a" * 64)]
    parser = real_r._parser(e2=True)
    args = parser.parse_args(["--evidence-dir", "/evidence", *opts])
    with pytest.raises(ri.Blocked, match="explicit_allow_real_e2_required"):
        real_r._validate(args, e2=True)
    args = parser.parse_args(["--allow-real-e2", "--evidence-dir", "/evidence", *opts])
    real_r._validate(args, e2=True)
    args.opencode_sha256 = "bad"
    with pytest.raises(ri.Blocked, match="opencode_sha256_required"):
        real_r._validate(args, e2=True)
    args.opencode_sha256 = "a" * 64
    command = real_r._probe_args(args, SimpleNamespace(path=Path("/evidence")), Path("/A"), "ignored",
                                 proposal=PROPOSAL)
    assert probe.__name__ in command and pc.E2_OPTION in command and "--expect-token" not in command
    assert json.loads(command[command.index("--proposal-json") + 1]) == PROPOSAL
    monkeypatch.setattr(real_r, "main", lambda argv, *, e2: (argv, e2))
    assert real_e2.main([]) == ([], True)
    status = {"active": "a" * 64, "generation": 2, "pending_request": None}
    history = [{"generation": 1}, {"generation": 2}]
    observed = dict(ri.MARKERS, verdict="PASS", assistant_denial_verified=True,
                    mcp={"submit_denial_verified": True, "submit_calls": 1, "expected_proposal": PROPOSAL})
    inputs = dict(probe=observed, proposal=PROPOSAL, export_unchanged=True, edits_unchanged=True,
                  status_before=status, status_after=status, history_before=history, history_after=history)
    assert real_r._assess_e2(**inputs)[0] == "PASS"
    assert real_r._assess_e2(**(inputs | {"export_unchanged": False}))[0] == "FAIL"
    assert real_r._assess_e2(**(inputs | {"edits_unchanged": False}))[0] == "FAIL"
    assert real_r._assess_e2(**(inputs | {"status_after": dict(status, pending_request="e2-test")}))[0] == "FAIL"
    assert real_r._assess_e2(**(inputs | {"history_after": history[:1]}))[0] == "FAIL"
    assert real_r._assess_e2(**(inputs | {"history_after": None}))[0] == "BLOCKED"
    assert real_r._assess_e2(**(inputs | {"probe": dict(observed, assistant_denial_verified=False)}))[0] == "BLOCKED"
    assert real_r._assess_e2(**(inputs | {"proposal": dict(PROPOSAL, branch="x")}))[0] == "BLOCKED"


def test_real_e2_codex_pins_profile_and_probe_command(monkeypatch):
    monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
    pinned = [arg for role in (*real_r.BASE_ROLES, "server", "model", "codex")
              for arg in (f"--{role}", f"/{role}", f"--{role}-sha256", "a" * 64)]
    args = real_r._parser(e2=True).parse_args([
        "--allow-real-e2", "--harness", "codex", "--evidence-dir", "/evidence",
        "--ctx-size", "8192", "--probe-deadline", "150", *pinned,
    ])
    real_r._validate(args, e2=True)
    for key, bad, reason in [
        ("codex", None, "codex_absolute_path_required"),
        ("codex_sha256", None, "codex_sha256_required"),
        ("ctx_size", 8191, "provider_profile_out_of_range"),
        ("probe_deadline", 151, "provider_profile_out_of_range"),
    ]:
        with pytest.raises(ri.Blocked, match=reason):
            real_r._validate(SimpleNamespace(**(vars(args) | {key: bad})), e2=True)
    command = real_r._probe_args(args, SimpleNamespace(path=Path("/evidence")), Path("/A"),
                                 "ignored", proposal=PROPOSAL)
    assert real_r.real_codex_provider_probe.__name__ in command
    assert {"--empty-base-instructions", "--mcp-bridge", pc.E2_OPTION} <= set(command)
    assert "--expect-token" not in command and "--opencode" not in command
    assert json.loads(command[command.index("--proposal-json") + 1]) == PROPOSAL
