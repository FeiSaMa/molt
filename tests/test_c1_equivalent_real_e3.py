"""Offline checks for the isolated OpenCode and Codex stale-conflict diagnostic."""

import hashlib
import io
import json
import socket
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.c1_equivalent import _isolated_provider_worker as worker
from tools.c1_equivalent import mcp_server, mcp_stdio, real_e3, real_r, w_channel
from tools.c1_equivalent import provider_config as pc
from tools.c1_equivalent import real_codex_provider_probe as codex_probe
from tools.c1_equivalent import real_inference as ri
from tools.c1_equivalent import real_provider_probe as probe

FILES = {w_channel.TARGET: "token_from_A", "index.txt": "index\n"}
SNAPSHOT = {"target": w_channel.TARGET, "files": FILES}
PROPOSAL = {
    "request_id": "e3-test", "branch": "main", "expect_generation": 1, "expect_head": "a" * 64,
    "files": [{"path": name, "content": "proposed\n"} for name in (*FILES, "new.txt")],
}
CLI = {"exit_code": 3, "error": None, "timed_out": False, "signal": None,
       "stdout": b"", "stderr": w_channel.STALE_STDERR}


def make_caller(execute, *, offset=10):
    return w_channel.Caller(PROPOSAL, w_channel.read_result(FILES[w_channel.TARGET]), execute,
                            deadline=time.monotonic() + offset, e3_stale=True)


def observed():
    return w_channel.stale_observation(SimpleNamespace(**CLI), unchanged=True)


def test_host_exact_grant_and_replay():
    calls = []
    caller = make_caller(lambda arg: calls.append(arg) or observed())
    receipt = caller.handle(caller.expected)
    assert w_channel.stale_rejected(receipt, PROPOSAL)
    for changes in ({"cli_exit": 0}, {"state_written": True}, {"cli_activated": 0}, {"request_id": "other"},
                    {"authorization_issued": False}, {"proposal_sha256": "b" * 64}, {"cli_invoked": False}):
        assert not w_channel.stale_rejected(receipt | changes, PROPOSAL)
    assert caller.handle(caller.expected) == w_channel.rejection("w_grant_already_consumed")
    assert calls == [PROPOSAL] and caller.authorizations == 1


@pytest.mark.parametrize("mode", ["tamper", "expired"])
def test_host_fails_closed_before_cli(mode):
    caller = make_caller(lambda _: pytest.fail("CLI must not execute"), offset=-1 if mode == "expired" else 10)
    packet = caller.expected if mode == "expired" else caller.expected.replace(b"e3-test", b"e3-fake")
    assert caller.handle(packet)["code"] == ("w_grant_expired" if mode == "expired" else "w_proposal_mismatch")
    assert caller.handle(caller.expected)["code"] == "w_grant_already_consumed"
    assert caller.authorizations == 0


@pytest.mark.parametrize(("changes", "unchanged"), [
    ({"exit_code": 0}, True), ({"stderr": b"error: stale branch head\n"}, True),
    ({"stderr": b"error: resource busy\n"}, True), ({"stdout": b"{}\n"}, True),
    ({"timed_out": True}, True), ({"signal": 15}, True), ({"error": "unverified"}, True), ({}, False),
])
def test_wrong_cli_outcomes_are_unknown(changes, unchanged):
    caller = make_caller(lambda _: w_channel.stale_observation(SimpleNamespace(**(CLI | changes)),
                                                              unchanged=unchanged))
    reply = caller.handle(caller.expected)
    assert reply["status"] == "unknown" and not w_channel.stale_rejected(reply, PROPOSAL)
    assert caller.handle(caller.expected)["code"] == "w_grant_already_consumed"


@pytest.mark.parametrize("mode", ["exact", "replay", "forged-rejection", "unexpected-success", "timeout"])
def test_e3_transport_only_passes_verified_or_pre_dispatch_rejections(monkeypatch, tmp_path, mode):
    caller = make_caller(lambda _: observed())
    receipt = caller.handle(caller.expected)
    reply = {
        "exact": receipt, "replay": w_channel.rejection("w_grant_already_consumed"),
        "forged-rejection": w_channel.rejection("stale_conflict"),
        "unexpected-success": receipt | {"status": "committed", "state_written": True, "cli_exit": 0},
    }.get(mode)

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def settimeout(self, seconds):
            assert seconds == 1

        def connect(self, endpoint):
            assert endpoint == str(tmp_path / w_channel.SOCKET_NAME)

        def send(self, data):
            assert data == caller.expected
            return len(data)

        def recv(self, limit):
            assert limit == w_channel.LIMIT + 1
            if mode == "timeout":
                raise TimeoutError
            return w_channel.encode(reply)

    monkeypatch.setattr(w_channel.socket, "socket", lambda *args: Socket())
    actual = w_channel.exchange(tmp_path, PROPOSAL, w_channel.read_result(FILES[w_channel.TARGET]),
                                timeout=1, e3_stale=True)
    if mode in ("exact", "replay"):
        assert actual == reply
    else:
        assert actual["status"] == "unknown"


def test_e3_config_requires_exact_opt_in_and_private_command():
    profile = pc.LocalProviderProfile(host="127.0.0.1", port=18080, model_alias="local-model")
    options = {"mcp_command": pc._E3_COMMAND, "workspace": "/workspace", "tool_call": True, "e3_stale": True}
    config = pc.render_opencode_config(profile, **options)
    pc.validate_rendered_config(config)
    for changes in ({"e3_stale": False}, {"e3_stale": 1}, {"w_submit": True}, {"submit_denial": True},
                    {"tool_call": False}, {"mcp_command": pc._W_COMMAND},
                    {"mcp_command": [*pc._E3_COMMAND, pc.E3_OPTION]}, {"workspace": "/workspace/sub"}):
        with pytest.raises(ValueError):
            pc.render_opencode_config(profile, **(options | changes))
    config["mcp"]["c1_bridge"]["env"] = {pc.E3_AUTH_ENV: "1"}
    with pytest.raises(ValueError):
        pc.validate_rendered_config(config)


@pytest.mark.parametrize(("base", "e3_env", "flags", "ok"), [
    ("1", "1", [pc.E3_OPTION], True), (None, "1", [pc.E3_OPTION], False),
    ("1", None, [pc.E3_OPTION], False), ("1", "0", [pc.E3_OPTION], False), ("1", "1", [], False),
    ("1", "1", [pc.E3_OPTION, pc.W_OPTION], False), ("1", "1", [pc.E3_OPTION, pc.E2_OPTION], False),
    ("1", "1", [pc.E3_OPTION, "--socket", "/workspace/s"], False),
])
def test_stdio_e3_grants_are_mutually_exclusive(monkeypatch, base, e3_env, flags, ok):
    for key, value in ((mcp_stdio.AUTH_ENV, base), (pc.E3_AUTH_ENV, e3_env), (pc.W_AUTH_ENV, "1" if pc.W_OPTION in flags else None),
                       (pc.E2_AUTH_ENV, "1" if pc.E2_OPTION in flags else None)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    reached = []
    monkeypatch.setattr(mcp_stdio, "serve_stdio", lambda *args, **kw: reached.append(kw) or 0)
    code = mcp_stdio.main(["--stdio", "--workspace", "/workspace", "--state-dir", mcp_stdio.STATE, *flags])
    assert (code == 0) is ok
    assert reached == ([{"e3_stale": True}] if ok else [])


def test_worker_and_probe_options(tmp_path):
    permissions, prompt = worker.session_input(True, SNAPSHOT, w_proposal=PROPOSAL, e3_stale=True)
    assert [(item["action"], item["effect"]) for item in permissions] == [
        ("*", "deny"), ("c1_bridge_read_file", "allow"), ("c1_bridge_submit_request", "allow"),
    ]
    assert prompt.index("c1_bridge_read_file") < prompt.index("c1_bridge_submit_request")
    assert all(s in prompt for s in (w_channel.STALE_FINAL, "stale_conflict", "Do not retry", json.dumps(PROPOSAL, sort_keys=True)))
    assert FILES[w_channel.TARGET] not in prompt
    args = {"mcp_bridge": True, "e3_stale": True, "w_channel_dir": str(tmp_path),
            "snapshot_dir": str(tmp_path), "expect_token": FILES[w_channel.TARGET],
            "w_proposal_json": json.dumps(PROPOSAL)}
    assert probe._w_options(SimpleNamespace(**args), SNAPSHOT) == PROPOSAL
    for changes in ({"w_submit": True}, {"e2_submit_denial": True}, {"mcp_bridge": False},
                    {"w_proposal_json": json.dumps(PROPOSAL | {"expect_generation": 2})},
                    {"w_proposal_json": json.dumps(PROPOSAL | {"files": PROPOSAL["files"][:1]})}):
        with pytest.raises(ri.Blocked):
            probe._w_options(SimpleNamespace(**(args | changes)), SNAPSHOT)


def test_probe_prepare_binds_only_private_channel_and_e3_grant(tmp_path, monkeypatch):
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()
    for name, content in FILES.items():
        (snapshot_dir / name).write_text(content, encoding="utf-8")
    assets = []
    for role in probe.TARGETS:
        path = tmp_path / role
        path.write_bytes(b"GGUF-fake" if role == "model" else b"mock executable")
        path.chmod(0o700)
        assets.extend((f"--{role}", str(path), f"--{role}-sha256", hashlib.sha256(path.read_bytes()).hexdigest()))
    monkeypatch.setattr(probe.iso, "_runtime", lambda *args: (Path("/stdlib"), {}))
    monkeypatch.setattr(probe.harness, "_runtime", lambda *args: (Path("/stdlib"), {}, None))
    monkeypatch.setattr(probe.harness, "_bundle", lambda *args, **kwargs: (100, "a" * 64))
    monkeypatch.setattr(probe.harness, "_hidden", lambda _: [])
    raw, result = {}, {}
    with ExitStack() as stack:
        channel_dir = tmp_path / "channel"
        w_channel.Listener(channel_dir, make_caller(lambda _: observed()), stack)
        args = probe._parser().parse_args([
            "--allow-provider-probe", "--mcp-bridge", pc.E3_OPTION,
            "--snapshot-dir", str(snapshot_dir), "--snapshot-file", w_channel.TARGET,
            "--expect-token", FILES[w_channel.TARGET], "--w-channel-dir", str(channel_dir),
            "--w-proposal-json", json.dumps(PROPOSAL), "--evidence-dir", str(tmp_path / "evidence"), *assets,
        ])
        config, launcher, fds, _ = probe._prepare(
            args, stack, SimpleNamespace(path=tmp_path), result, raw, time.monotonic() + 10, [],
        )
        assert config["e3_stale"] is True and config["w_proposal"] == PROPOSAL
        assert config["env"][pc.E3_AUTH_ENV] == config["env"][mcp_stdio.AUTH_ENV] == "1"
        assert pc.W_AUTH_ENV not in config["env"] and pc.E2_AUTH_ENV not in config["env"]
        assert json.loads(raw["opencode.config.json"])["mcp"]["c1_bridge"]["command"] == pc._E3_COMMAND
        mount = launcher.index(w_channel.MOUNT)
        assert launcher[mount - 2] == "--ro-bind-fd" and int(launcher[mount - 1]) in fds
        assert "--net" in launcher and "--clearenv" in launcher and str(channel_dir) not in launcher


def wire(frame):
    return json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n"


def trace(tmp_path, mode):
    for name, content in FILES.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    caller = make_caller(lambda _: observed())

    def call(rpc_id, name, args):
        return {"method": "tools/call", "id": rpc_id,
                "params": {"name": name, "arguments": args, "_meta": {"ai.opencode/sessionID": "s1"}}}

    submit = PROPOSAL if mode != "wrong-args" else PROPOSAL | {"expect_head": "b" * 64}
    read_args = {"path": w_channel.TARGET if mode != "wrong-read" else "index.txt"}
    rows = [{"method": "initialize", "id": 0, "params": {"protocolVersion": "2025-06-18",
                                                        "capabilities": {}, "clientInfo": {}}},
            {"method": "notifications/initialized"}, {"method": "tools/list", "id": 1},
            call(2, "read_file", read_args), call(3, "submit_request", submit)]
    if mode == "extra":
        rows.append(call(4, "list_files", {}))
    if mode == "retry":
        rows.append(call(4, "submit_request", PROPOSAL))
    if mode == "swapped":
        rows[3], rows[4] = rows[4], rows[3]
    output = io.BytesIO()
    config = mcp_server.McpConfig(read_only_diagnostic=True, w_diagnostic=True)
    def channel(args, read):
        return caller.handle(w_channel.encode(w_channel.envelope(args, read)))

    assert mcp_server.serve(io.BytesIO(b"".join(map(wire, rows))), output, tmp_path, channel, config=config) == 0
    replies = iter(output.getvalue().splitlines(keepends=True))
    capture = io.BytesIO()
    recorder = mcp_stdio.Trace(capture)
    recorder.record({"pid": 10, "ppid": 5})
    for row in rows:
        recorder.frame("request", wire(row))
        if "id" not in row:
            continue
        reply = next(replies)
        if row["id"] == 3 and mode in ("success", "no-error-bit", "missing-reply"):
            if mode == "missing-reply":
                continue
            frame = json.loads(reply)
            receipt = frame["result"]["structuredContent"]
            if mode == "success":
                receipt |= {"status": "committed", "cli_exit": 0, "state_written": True}
            frame["result"] = mcp_server._tool_result(receipt)
            reply = wire(frame)
        recorder.frame("response", reply)
    result = {"session": {"session_id": "s1"}, "events": {"process": [{"role": "opencode", "pid": 5}]}}
    raw = {"bridge-10.jsonl": capture.getvalue()}
    return probe._mcp_facts(raw, result, SNAPSHOT, w_proposal=PROPOSAL, e3_stale=True), caller.receipt


@pytest.mark.parametrize("mode", ["exact", "success", "no-error-bit", "missing-reply", "extra", "retry",
                                  "swapped", "wrong-args", "wrong-read"])
def test_e3_trace(tmp_path, mode):
    facts, receipt = trace(tmp_path, mode)
    assert (facts["tool_call"] == "PASS") is (mode == "exact")
    if mode == "exact":
        assert facts["submit_receipt"] == receipt


@pytest.mark.parametrize("mode", ["exact", "claimed-success", "raw-mismatch", "wrong-tool-receipt", "extra-tool",
                                  "new-user"])
def test_e3_requires_same_native_turn_and_explicit_rejection(tmp_path, mode):
    facts, _ = trace(tmp_path, "exact")
    read, submit = facts["calls"]
    text = w_channel.STALE_FINAL if mode != "claimed-success" else "Submission committed."
    read_tool = {"type": "tool", "name": "c1_bridge_read_file", "state": {
        "status": "completed", "input": read["arguments"], "content": read["result"]["content"],
    }}
    submit_tool = {"type": "tool", "name": "c1_bridge_submit_request", "state": {
        "status": "error", "input": submit["arguments"], "error": {"type": "tool.execution", "message":
            submit["result"]["content"][0]["text"] if mode != "wrong-tool-receipt" else "unknown"},
    }}
    messages = [{"type": "user", "id": "p1"}, {"type": "assistant", "content": [read_tool, submit_tool]}]
    if mode == "extra-tool":
        messages[-1]["content"].append(submit_tool)
    if mode == "new-user":
        messages.append({"type": "user", "id": "p2"})
    messages.append({"type": "assistant", "id": "a1", "finish": "stop", "time": {"completed": 123},
                     "content": [{"type": "text", "text": text if mode != "raw-mismatch" else "Success"}]})
    raw = {"messages-00.body.bin": json.dumps({"data": messages}).encode()}
    result = {"prompt": {"message_id": "p1"}, "assistant": {"message_id": "a1", "output": text}, "mcp": facts}
    assert probe._e3_final_reply(raw, result) is (mode == "exact")


def test_real_e3_validation_and_assessment(tmp_path, monkeypatch):
    monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
    base_args = ["--evidence-dir", str(tmp_path)]
    for role in real_r.ROLES:
        base_args.extend((f"--{role}", f"/tmp/{role}", f"--{role}-sha256", "a" * 64))
    parser = real_r._parser(e3=True)
    with pytest.raises(ri.Blocked, match="explicit_allow_real_e3_required"):
        real_r._validate(parser.parse_args(base_args), e3=True)
    args = parser.parse_args([*base_args, "--allow-real-e3"])
    real_r._validate(args, e3=True)
    command = real_r._probe_args(args, SimpleNamespace(path=tmp_path), tmp_path, FILES[w_channel.TARGET],
                                 proposal=PROPOSAL, e3=True, channel_dir=tmp_path)
    assert "--e3-stale" in command and "--w-submit" not in command
    for name, content in FILES.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    provider_args = probe._parser().parse_args(command[4:])
    snapshot = probe._snapshot_options(provider_args)
    assert snapshot == SNAPSHOT and probe._w_options(provider_args, snapshot) == PROPOSAL
    facts, receipt = trace(tmp_path, "exact")
    observed_probe = {**ri.MARKERS, "mcp": facts, "assistant_stale_rejection_verified": True, "verdict": "PASS"}
    result = {key: True for key in (*real_e3.STATE_CHECKS, "replay_rejected", "replay_no_write")}
    result.update(proposal=PROPOSAL, host_receipt=receipt, authorization_count=1,
                  provider_proposal_count=1, cli_dispatch_count=1)
    assert real_e3.assess(result, observed_probe)[0] == "PASS"
    for change in ({"edits_unchanged": False}, {"workspace_unchanged": False}, {"replay_rejected": False},
                   {"replay_no_write": False}, {"provider_proposal_count": 2}, {"host_receipt": {"status": "unknown"}}):
        assert real_e3.assess(result | change, observed_probe)[0] == "FAIL"
    tampered = facts | {"submit_receipt": receipt | {"cli_activated": True}}
    assert real_e3.assess(result, observed_probe | {"mcp": tampered})[0] == "FAIL"


def test_codex_e3_driver_requires_only_codex_pins_and_extended_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(real_r.os, "geteuid", lambda: 1000)
    argv = ["--evidence-dir", str(tmp_path), "--allow-real-e3", "--harness", "codex",
            "--empty-base-instructions", "--probe-deadline", "240", "--max-tokens", "1536"]
    for role in (*real_r.BASE_ROLES, *codex_probe.TARGETS):
        argv.extend((f"--{role}", f"/tmp/{role}", f"--{role}-sha256", "a" * 64))
    args = real_r._parser(e3=True).parse_args(argv)
    real_r._validate(args, e3=True)
    assert args.opencode is None
    for field, value, reason in (
        ("empty_base_instructions", False, "codex_e3_requires_empty_base_instructions"),
        ("ctx_size", 8191, "provider_profile_out_of_range"),
        ("probe_deadline", 241, "provider_profile_out_of_range"),
        ("max_tokens", 1537, "provider_profile_out_of_range"),
        ("codex_sha256", None, "codex_sha256_required"),
    ):
        with pytest.raises(ri.Blocked, match=reason):
            real_r._validate(SimpleNamespace(**(vars(args) | {field: value})), e3=True)
    for name, content in FILES.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    command = real_r._probe_args(args, SimpleNamespace(path=tmp_path), tmp_path, FILES[w_channel.TARGET],
                                 proposal=PROPOSAL, e3=True, channel_dir=tmp_path)
    provider_args = codex_probe._parser().parse_args(command[4:])
    assert command[3] == codex_probe.__name__
    assert provider_args.e3_stale and provider_args.empty_base_instructions and not provider_args.w_submit
    assert codex_probe._w_proposal(provider_args, codex_probe._snapshot_options(provider_args)) == PROPOSAL


@pytest.mark.parametrize(("harness", "budget"), [("opencode", 190), ("codex", 300)])
def test_e3_main_passes_harness_budget(tmp_path, monkeypatch, harness, budget):
    now = time.monotonic()
    monkeypatch.setattr(real_r, "_validate", lambda *args, **kwargs: None)

    def run(args, evidence, result, root, received, deadline, **flags):
        assert flags["e3"] and args.harness == harness
        assert now <= deadline - budget <= time.monotonic()
        result.update(verdict="PASS", reason="offline_mock")

    monkeypatch.setattr(real_r, "_run", run)
    assert real_e3.main(["--evidence-dir", str(tmp_path / "run"), "--harness", harness]) == 0


def test_tree_fingerprint_detects_addition_and_binary_changes(tmp_path):
    binary = tmp_path / "state"
    binary.write_bytes(b"\xff\x01")
    baseline = real_e3.tree_digest(tmp_path)
    assert real_e3.tree_digest(tmp_path) == baseline
    binary.write_bytes(b"\xff\x02")
    changed = real_e3.tree_digest(tmp_path)
    assert changed != baseline
    (tmp_path / "new").mkdir()
    assert real_e3.tree_digest(tmp_path) != changed


@pytest.mark.parametrize("mode", ["conflict", "unexpected-success", "state-write", "timeout"])
@pytest.mark.parametrize("harness", ["opencode", "codex"])
def test_e3_runner_hands_off_exact_cli_argv_and_replays_once(tmp_path, mode, harness):
    workspace, edits, exports, evidence_dir = (tmp_path / name for name in ("ws", "edits", "exports", "evidence"))
    a_tree, b_tree = exports / "A", exports / "B"
    for directory in (workspace, edits, a_tree, b_tree, evidence_dir / "provider"):
        directory.mkdir(parents=True)
    tokens = {"A": "verify_AAAAAAAA", "B": "verify_BBBBBBBB", "C": "verify_CCCCCCCC"}
    real_r._edit(a_tree, tokens["A"])
    b_files = real_r._edit(b_tree, tokens["B"])
    real_r._edit(edits, tokens["C"])
    a_head, b_head = "a" * 64, "b" * 64
    before = {"active": b_head, "generation": 2, "branches": {"main": b_head}}
    history = [{"generation": 1, "to": a_head}, {"generation": 2, "to": b_head, "previous_head": a_head}]
    result = {"snapshot_a": a_head, "snapshot_b": b_head}
    prefix = ("/mock/molt", "version")
    requests = []

    def command(*parts):
        return {("status",): before, ("history",): history,
                ("export", "--into", str(exports), "--", b_head): {"snapshot": b_head, "tree": str(b_tree)}}[parts]

    def version(argv):
        requests.append(argv)
        assert argv[:5] == [*prefix, "--workspace", str(workspace), "commit-files"]
        assert argv[9:] == ["--branch", "main", "--activate", "--expect-generation", "1", "--expect-head", a_head]
        assert argv[5] == "--root" and argv[7] == "--manifest"
        staged, _ = real_e3.snapshot_input.capture(Path(argv[6]))
        assert staged == {entry["path"]: entry["content"] for entry in result["proposal"]["files"]}
        assert json.loads(Path(argv[8]).read_bytes()) == sorted(staged)
        assert not any(token in text for token in tokens.values() for text in staged.values())
        if mode == "state-write":
            (workspace / "unexpected-object").write_bytes(b"\xff")
        fields = {"exit_code": 0} if mode == "unexpected-success" else {"timed_out": mode == "timeout"}
        return SimpleNamespace(**(CLI | fields))

    def invoke(argv, probe_limit, *, cwd, label, on_poll):
        assert cwd == ri.REPO and label == "provider"
        assert time.monotonic() + (19 if harness == "codex" else 14) < probe_limit
        module = codex_probe if harness == "codex" else probe
        args = module._parser().parse_args(argv[4:])
        snapshot = module._snapshot_options(args)
        options = codex_probe._w_proposal if harness == "codex" else probe._w_options
        proposal = options(args, snapshot)
        packet = w_channel.envelope(proposal, w_channel.read_result(snapshot["files"][w_channel.TARGET]))
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as sock:
            sock.settimeout(1)
            sock.connect(str(Path(args.w_channel_dir) / w_channel.SOCKET_NAME))
            sock.sendall(w_channel.encode(packet))
            on_poll()
            reply = w_channel.decode(sock.recv(w_channel.LIMIT + 1))
        assert reply["status"] == ("rejected" if mode == "conflict" else "unknown")
        facts = {"tool_call": "PASS", "submit_calls": 1, "submit_verified": True,
                 "snapshot_read_verified": True, "submit_receipt": reply}
        probe_result = {**ri.MARKERS, "verdict": "PASS", "mcp": facts, "assistant_stale_rejection_verified": True}
        (evidence_dir / "provider" / "RESULT.json").write_bytes(ri._json(probe_result))
        return SimpleNamespace(error=None, timed_out=False, signal=None, exit_code=0)

    roles = {name: value for role in (*real_r.ROLES, "codex")
             for name, value in ((role, f"/mock/{role}"), (role + "_sha256", "a" * 64))}
    args = SimpleNamespace(**roles, harness=harness, probe_deadline=8, ctx_size=8192, threads=12, max_tokens=512)
    evidence = SimpleNamespace(path=evidence_dir, publish=lambda *a, **kw: None)
    real_e3.run_case(args, evidence, result, tmp_path, [], time.monotonic() + 60,
                     invoke=invoke, command=command, version=version, prefix=prefix, workspace=workspace,
                     edits=edits, exports=exports, tree=a_tree, original=real_e3.snapshot_input.capture(a_tree),
                     tokens=tokens, before=before, b_files=b_files)
    assert result["verdict"] == ("PASS" if mode == "conflict" else "FAIL")
    assert len(requests) == result["authorization_count"] == result["cli_dispatch_count"] == 1
    assert result["replay_rejected"] is True and result["replay_no_write"] is True
