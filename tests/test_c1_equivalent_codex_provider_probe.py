"""Exercise the real supervisor and loopback protocol with synthetic services."""

import base64
import hashlib
import io
import json
import os
import socket
import struct
import sys
import tomllib
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.c1_equivalent import e1_input, mcp_server, mcp_stdio, provider_config, w_channel
from tools.c1_equivalent import real_codex_provider_probe as probe
from tools.c1_equivalent._harness_wire import WireError
from tools.c1_equivalent._isolated_codex_provider_worker import (
    CodexClient,
    _e1_prompt,
    _e3_prompt,
    _lk_prompt,
    _submit_denial_prompt,
    _thread_start_request,
    _u1_prompt,
    _u2_prompt,
    inspect_turn,
    parse_codex_event,
)
from tools.c1_equivalent._isolated_inference_worker import ProbeError
from tools.c1_equivalent.ws_transport import WsError

FAKE_SERVICE = r"""
import json
import os
import struct
import sys
import time
import tomllib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, REPO)
from tools.c1_equivalent.ws_transport import websocket_accept_key

mode = MODE
role, port = sys.argv[1:3]
if role == 'server' and mode == 'early' or role == 'codex' and mode == 'codex-early':
    print('startup refused', file=sys.stderr)
    sys.exit(23)
if role == 'codex':
    cfg = tomllib.loads((Path(os.environ['CODEX_HOME']) / 'config.toml').read_text())
    assert cfg['model'] == 'demo' and cfg['model_provider'] == 'local'
    assert cfg['model_providers']['local']['base_url'] == f'http://127.0.0.1:{sys.argv[3]}/v1'
    assert cfg['model_providers']['local']['wire_api'] == 'responses'
    assert not (Path(os.environ['CODEX_HOME']) / 'auth.json').exists()

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def data(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def frame(self, obj, opcode=0x81):
        raw = json.dumps(obj).encode() if isinstance(obj, dict) else obj
        if len(raw) < 126:
            return bytes((opcode, len(raw))) + raw
        return bytes((opcode, 126)) + struct.pack('!H', len(raw)) + raw

    def rpc(self, method, request_id=None):
        first, length = self.rfile.read(2)
        assert first == 0x81 and length & 128
        length &= 127
        if length == 126:
            length = struct.unpack('!H', self.rfile.read(2))[0]
        mask = self.rfile.read(4)
        raw = self.rfile.read(length)
        req = json.loads(bytes(x ^ mask[i % 4] for i, x in enumerate(raw)))
        assert req['method'] == method and req.get('id') == request_id, req
        return req.get('params')

    def do_POST(self):
        assert role == 'server' and self.path == '/v1/responses'
        req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert req == {'model': 'demo', 'input': 'Reply with exactly: OK'}
        self.data({'output_text': ' OK ' if mode == 'wrong' else 'OK'})

    def do_GET(self):
        if role == 'server':
            if self.path == '/health':
                self.data({'status': 'bad' if mode == 'health' else 'ok'})
            elif self.path == '/v1/models':
                self.data({'data': [{'id': 'wrong' if mode == 'alias' else 'demo'}]})
            return
        assert self.path == '/'
        if mode == 'bad-ws':
            self.send_error(404)
            return
        self.send_response(101)
        self.send_header('Upgrade', 'websocket')
        self.send_header('Connection', 'Upgrade')
        self.send_header('Sec-WebSocket-Accept', websocket_accept_key(self.headers['Sec-WebSocket-Key']))
        self.end_headers()
        self.rpc('initialize', 1)
        self.wfile.write(self.frame({'id': 1, 'result': {'userAgent': 'codex/0.179.0 fake'}}))
        self.rpc('initialized')
        self.wfile.write(self.frame({'method': 'configWarning', 'params': {
            'summary': 'Codex could not find bubblewrap on PATH.', 'details': None},
            'emittedAtMs': 1797940671786}))
        self.wfile.write(self.frame({'method': 'remoteControl/status/changed', 'params': {
            'status': 'disabled', 'serverName': 'sandbox', 'installationId': 'synthetic',
            'environmentId': None}, 'emittedAtMs': 1797940671786}))
        params = self.rpc('thread/start', 2)
        expected = {'model': 'demo', 'modelProvider': 'local', 'sandbox': 'read-only',
                    'approvalPolicy': 'never', 'cwd': os.environ['HOME']}
        if EXPECT_EMPTY:
            expected['baseInstructions'] = ''
        assert params == expected, params
        if mode == 'rpc-error':
            self.wfile.write(self.frame({'id': 2, 'error': {'code': -32000, 'message': 'requires auth'}}))
            return
        thread = {'id': 'th1', 'modelProvider': 'local', 'turns': []}
        self.wfile.write(self.frame({'id': 2, 'result': {'thread': thread,
            'model': 'wrong' if mode == 'wrong-thread-model' else 'demo', 'modelProvider': 'local'}}))
        if mode == 'wrong-thread-model':
            return
        params = self.rpc('turn/start', 3)
        assert params == {'threadId': 'th1', 'input': [
            {'type': 'text', 'text': 'Reply with exactly: OK', 'text_elements': []}]}
        start = {'id': 'turn1', 'status': 'inProgress', 'error': None, 'items': []}
        done = {**start, 'status': 'completed'}
        result = self.frame({'id': 3, 'result': {'turn': start}})
        self.wfile.write(result)
        if mode == 'timeout':
            time.sleep(10)
            return
        provider = HTTPConnection('127.0.0.1', int(sys.argv[3]), timeout=2)
        try:
            provider.request('POST', '/v1/responses', json.dumps({
                'model': cfg['model'], 'input': params['input'][0]['text']}))
            reply = provider.getresponse()
            assert reply.status == 200
            output = json.loads(reply.read())['output_text']
        finally:
            provider.close()
        notice = {'method': 'turn/completed', 'emittedAtMs': 1797940671790, 'params': {'threadId': 'th1',
            'turn': {**done, 'id': 'other' if mode == 'wrong-turn' else 'turn1'}}}
        # Send a fragmented notification to exercise the production assembler.
        raw = json.dumps(notice).encode()
        self.wfile.write(self.frame(raw[:20], opcode=0x01) + self.frame(raw[20:], opcode=0x80))
        if mode == 'wrong-turn':
            return
        assert self.rpc('thread/read', 4) == {'threadId': 'th1', 'includeTurns': True}
        done['items'] = [
            {'type': 'userMessage', 'id': 'user1', 'content': params['input']},
            {'type': 'agentMessage', 'id': 'msg1', 'text': output,
             'phase': 'final_answer'},
        ]
        if mode == 'missing-id':
            del done['items'][-1]['id']
        self.wfile.write(self.frame({'id': 4, 'result': {'thread': {**thread, 'turns': [done]}}}))

HTTPServer(('127.0.0.1', int(port)), Handler).serve_forever()
"""

# Replace isolation setup in the worker only. Both executable groups, HTTP sockets,
# wire capture, deadline, cleanup and the outer supervisor use their real logic.
FAKE_SANDBOX = r"""
import json
import sys
import time
from pathlib import Path

repo, root, binary, mode, config = sys.argv[1:]
sys.path.insert(0, repo)
from tools.c1_equivalent import _isolated_codex_provider_worker as w
from tools.c1_equivalent import _isolated_provider_worker as shared
from tools.c1_equivalent._isolated_harness_worker import PRIVATE_KEYS
from tools.c1_equivalent.real_inference import _group_members

c = json.loads(config)
if mode == 'sandbox':
    print('unshare: Operation not permitted', file=sys.stderr)
    sys.exit(1)

def attest(cfg):
    facts = dict(pid=1, env=cfg['env'], caps_dropped=True, no_new_privs=True,
                 read_only_assets=True, private_tmpfs=True, private_writable=True,
                 private_modes=dict.fromkeys(PRIVATE_KEYS, 0o700), runtime_read_only=True,
                 root_read_only=True, open_fds=[0, 1, 2], asset_identities=cfg['asset_identities'],
                 namespaces={k: v + 1 for k, v in cfg['host_namespaces'].items()},
                 hidden=dict.fromkeys(cfg['hidden'], True),
                 links=[{'ifname': 'lo', 'flags': ['UP']}], routes=[])
    w.emit('isolation', facts=facts)
    cfg['env'] = dict(cfg['env'])
    for key in PRIVATE_KEYS:
        new = Path(root) / key
        new.mkdir(mode=0o700)
        cfg['env'][key] = str(new)

w.attest = attest
roles = []
start = w.Services.start

def start_proc(self, role):
    service = start(self, role)
    roles.append(service.proc.pid)
    return service

w.Services.start = start_proc
shared._namespace_pids = lambda: sorted({pid for pgid in roles for pid in _group_members(pgid)})
listeners = shared._listeners
ports = set(c['ports'].values())
shared._listeners = lambda: [row for row in listeners() if int(row.split()[1].split(':')[1], 16) in ports]
for role in c['argv']:
    c['argv'][role] = [binary, role, str(c['ports'][role]), str(c['ports']['server'])]
if mode == 'timeout':
    c['deadline'] = time.monotonic() + 1.5
if mode == 'leak':
    stop = w.Services.stop
    def report(self):
        facts = stop(self)
        facts['remaining_pids'] = [999999]
        return facts
    w.Services.stop = report
if mode == 'missing':
    artifact = w._artifact
    w._artifact = lambda name, data: None if name == 'ws.rx.bin' else artifact(name, data)
sys.exit(w.main(c))
"""


def args_for(assets, path):
    return [
        "--evidence-dir",
        str(path),
        *(
            arg
            for role, (file, digest) in assets.items()
            for arg in ("--" + role, str(file), "--" + role + "-sha256", digest)
        ),
    ]


@pytest.fixture
def launch(tmp_path, monkeypatch):
    def run(mode="ok", *, allow=True, pin="ok", occupied=False, empty_base=False):
        fake = tmp_path / "fake"
        fake.write_text(
            f"#!{sys.executable} -B\n"
            + FAKE_SERVICE.replace("MODE", repr(mode), 1)
            .replace("REPO", repr(str(probe.ri.REPO)), 1)
            .replace("EXPECT_EMPTY", repr(empty_base), 1)
        )
        fake.chmod(0o700)
        model = tmp_path / "model"
        model.write_bytes(b"GGUFfake")
        digest = hashlib.sha256(fake.read_bytes()).hexdigest()
        assets = {
            "server": (fake, digest),
            "codex": (fake, digest),
            "model": (model, hashlib.sha256(model.read_bytes()).hexdigest()),
        }
        if pin == "mismatch":
            assets["codex"] = (fake, "0" * 64)
        elif pin == "symlink":
            link = tmp_path / "link"
            link.symlink_to(fake)
            assets["codex"] = (link, digest)
        with socket.socket() as s1, socket.socket() as s2:
            for sock in (s1, s2):
                sock.bind(("127.0.0.1", 0))
            ports = {"server": s1.getsockname()[1], "codex": s2.getsockname()[1]}
        monkeypatch.setattr(probe, "PORTS", ports)
        monkeypatch.setattr(probe.iso, "_runtime", lambda *a, **kw: (Path("/stdlib"), {}))

        # Keep the real supervisor, but replace the namespaced launcher in offline tests.
        def fake_runtime(_kind, _fd, _deadline, _received, stack):
            fd = os.open(tmp_path, os.O_RDONLY)
            stack.callback(os.close, fd)
            return Path("/stdlib"), {}, fd

        monkeypatch.setattr(probe.harness, "_runtime", fake_runtime)
        monkeypatch.setattr(
            probe.harness,
            "_command",
            lambda cfg, *a, **kw: [
                sys.executable,
                "-I",
                "-B",
                "-c",
                FAKE_SANDBOX,
                str(probe.ri.REPO),
                str(tmp_path),
                str(fake),
                mode,
                json.dumps(cfg),
            ],
        )
        evidence = tmp_path / "evidence"
        argv = args_for(assets, evidence) + ["--model-alias", "demo", "--deadline-seconds", "9"]
        if allow:
            argv += ["--allow-codex-provider-probe"]
        if empty_base:
            argv += ["--empty-base-instructions"]
        if pin == "missing":
            i = argv.index("--codex-sha256")
            del argv[i : i + 2]
        if occupied:
            evidence.mkdir()
            (evidence / "sentinel").write_text("keep")
        rc = probe.main(argv)
        if occupied:
            return rc, None, evidence
        return rc, json.loads((evidence / "RESULT.json").read_bytes()), evidence

    return run


@pytest.mark.parametrize("empty_base", [False, True], ids=["default", "empty"])
def test_fake_provider_flow(launch, empty_base):
    rc, result, path = launch(empty_base=empty_base)
    assert rc == 0, result
    assert {key: result[key] for key in probe.ri.MARKERS} == probe.ri.MARKERS
    assert result["thread"]["model"] == "demo"
    assert result["assistant"] == {
        "event": "assistant",
        "thread_id": "th1",
        "turn_id": "turn1",
        "message_id": "msg1",
        "user_message_id": "user1",
        "output": "OK",
    }
    assert result["isolation"]["hidden"]["/dev/dri"]
    assert result["cleanup"]["remaining_pids"] == result["cleanup"]["remaining_listeners"] == []
    assert result["launcher_cleanup"]["ok"]
    for receipt in result["cleanup"]["roles"].values():
        assert receipt["signals_sent"] == ["SIGTERM"]
    raw = path / "raw"
    assert (raw / "ws.tx.bin").read_bytes().startswith(b"GET / HTTP/1.1\r\n")
    assert (raw / "ws.rx.bin").read_bytes().startswith(b"HTTP/1.1 101")
    assert b'"text": "OK"' in (raw / "ws.rx.bin").read_bytes()
    assert b"POST /v1/responses" in (raw / "server.stderr.bin").read_bytes()
    assert tomllib.loads((raw / "codex.config.toml").read_text())["model"] == "demo"
    launch_config = json.loads((raw / "launch.json").read_bytes())["config"]
    assert "/usr/bin/codex" in launch_config["asset_identities"]
    assert "--device" in launch_config["argv"]["server"]
    assert launch_config["argv"]["server"][-2:] == ["--n-predict", "64"]
    for name, meta in result["raw_files"].items():
        assert hashlib.sha256((path / name).read_bytes()).hexdigest() == meta["sha256"]
    mode = "empty" if empty_base else "default"
    summary = (path / "SUMMARY.md").read_text()
    assert result["base_instructions_mode"] == mode
    assert f"base_instructions_mode={mode}" in summary
    assert "diagnostic=true, formal=false" in summary
    if empty_base:
        limitation = result["base_instructions_limitation"]
        assert limitation in summary
        for phrase in ("default coding instructions are removed", "skipped tools", "single-turn"):
            assert phrase in limitation
    else:
        assert "base_instructions_limitation" not in result


@pytest.mark.parametrize(
    "override",
    [
        {"empty_base_instructions": value} for value in (None, 0, 1, "", "false", "true", [])
    ] + [{"baseInstructions": "custom"}],
)
def test_invalid_worker_base_instructions_config(override):
    config = {"alias": "demo", "env": {"HOME": "/private-home"}, **override}
    with pytest.raises(ProbeError, match="^invalid_empty_base_instructions_config$"):
        _thread_start_request(config)


def test_mcp_config_is_opt_in_and_role_bounded():
    profile = provider_config.LocalProviderProfile(host="127.0.0.1", port=9000, model_alias="demo")
    plain = tomllib.loads(provider_config.render_codex_config(profile))
    assert "mcp_servers" not in plain
    configured = tomllib.loads(provider_config.render_codex_config(
        profile, mcp_command=[mcp_stdio.BRIDGE, "--stdio", "--workspace", "/workspace",
                             "--state-dir", "/workspace/mcp-state"]
    ))
    bridge = configured["mcp_servers"]["c1_bridge"]
    assert bridge == {"command": mcp_stdio.BRIDGE, "args": ["--stdio", "--workspace",
            "/workspace", "--state-dir", "/workspace/mcp-state"], "env": {}}
    diagnostic_text = provider_config.render_codex_config(
        profile, mcp_command=[mcp_stdio.BRIDGE, "--stdio", "--workspace", "/workspace",
                             "--state-dir", "/workspace/mcp-state"], mcp_diagnostic=True
    )
    diagnostic = tomllib.loads(diagnostic_text)
    assert diagnostic["mcp_servers"]["c1_bridge"]["env"] == {mcp_stdio.AUTH_ENV: "1"}
    assert diagnostic["mcp_servers"]["c1_bridge"]["default_tools_approval_mode"] == "approve"
    assert "default_tools_approval_mode" not in bridge
    tampered = diagnostic_text.replace(
        'default_tools_approval_mode = "approve"', 'default_tools_approval_mode = "prompt"'
    )
    with pytest.raises(ValueError):
        provider_config.validate_rendered_config(tampered)
    with pytest.raises(ValueError):
        provider_config.render_codex_config(profile, mcp_diagnostic=True)
    with pytest.raises(ValueError):
        provider_config.render_codex_config(
            profile, mcp_command=[mcp_stdio.BRIDGE, "--stdio"], mcp_diagnostic="yes"
        )
    assert "--mcp-bridge" in probe._parser()._option_string_actions
    assert probe._worker_env(False) == probe.harness.ROLE_ENV
    assert probe._worker_env(True)[mcp_stdio.AUTH_ENV] == "1"
    assert set(probe._worker_env(True)) - set(probe.harness.ROLE_ENV) == {mcp_stdio.AUTH_ENV}


def test_codex_mcp_trace_negative_and_unbound_process():
    result = {"events": {"process": [{"role": "codex", "pid": 22}]}}
    raw = {"bridge-11.jsonl": (json.dumps({"pid": 11, "ppid": 99}) + "\n").encode()}
    facts = probe._mcp_facts(raw, result)
    assert facts["tool_call"] == "BLOCKED"
    assert facts["reason"].startswith("mcp_trace_invalid:")


def test_codex_snapshot_options_require_bridge_and_unique_token(tmp_path):
    snapshot = tmp_path / "snapshot"
    snapshot.mkdir()
    (snapshot / "verification.txt").write_text("token verify_aaaaaaaaaaaaaaaaaaaaaaaa\n", encoding="utf-8")
    args = probe._parser().parse_args([
        "--server", "/server", "--model", "/model", "--codex", "/codex",
        "--evidence-dir", str(tmp_path / "evidence"), "--mcp-bridge",
        "--snapshot-dir", str(snapshot), "--snapshot-file", "verification.txt",
        "--expect-token", "verify_aaaaaaaaaaaaaaaaaaaaaaaa",
    ])
    assert probe._snapshot_options(args)["target"] == "verification.txt"
    args.mcp_bridge = False
    with pytest.raises(probe.ri.Blocked, match="snapshot_requires_mcp_bridge"):
        probe._snapshot_options(args)


@pytest.mark.parametrize(("path", "content", "valid"), [
    ("verification.txt", "token verify_aaaaaaaaaaaaaaaaaaaaaaaa\n", True),
    ("other.txt", "token verify_aaaaaaaaaaaaaaaaaaaaaaaa\n", False),
    ("verification.txt", "token verify_bbbbbbbbbbbbbbbbbbbbbbbb\n", False),
])
def test_codex_snapshot_read_trace(path, content, valid):
    token = "verify_aaaaaaaaaaaaaaaaaaaaaaaa"
    files = {"verification.txt": "token " + token + "\n"}
    data = content.encode()
    result_payload = {
        "isError": False,
        "structuredContent": {
            "tool": "read_file", "path": path, "content": content,
            "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
        },
    }
    frames = [
        ("request", {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        ("response", {"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": mcp_stdio.SERVER_NAME}, "protocolVersion": "2025-03-26"}}),
        ("request", {"jsonrpc": "2.0", "method": "notifications/initialized"}),
        ("request", {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "read_file", "arguments": {"path": path}}}),
        ("response", {"jsonrpc": "2.0", "id": 2, "result": result_payload}),
    ]
    trace = [{"pid": 11, "ppid": 22}]
    trace.extend({"direction": direction, "base64": base64.b64encode((json.dumps(frame) + "\n").encode()).decode()} for direction, frame in frames)
    facts = probe._mcp_facts(
        {"bridge-11.jsonl": ("\n".join(json.dumps(row) for row in trace) + "\n").encode()},
        {"events": {"process": [{"role": "codex", "pid": 22}]}},
        {"files": files, "target": "verification.txt", "expect_token": token},
    )
    assert facts.get("snapshot_read_verified", False) is valid


E2_PROPOSAL = {
    "request_id": "e2-codex-test", "branch": "main", "expect_generation": 2,
    "expect_head": "a" * 64, "files": [{"path": "new.txt", "content": "Synthetic E2"}],
}


def test_e2_prompt_and_proposal_options(tmp_path):
    prefix, suffix = _submit_denial_prompt(E2_PROPOSAL).split("\n", 1)
    instruction, payload = prefix.split(": ", 1)
    assert "c1_bridge_submit_request" in instruction and "exactly once" in instruction
    assert json.loads(payload) == E2_PROPOSAL
    assert "Do not call any other tool or retry" in suffix
    assert "stop immediately" in suffix and suffix.endswith("Submission rejected.")
    args = probe._parser().parse_args([
        "--server", "/server", "--model", "/model", "--codex", "/codex",
        "--evidence-dir", "/evidence", "--mcp-bridge", "--e2-submit-denial",
    ])
    with pytest.raises(probe.ri.Blocked, match="submit_denial_requires_proposal_json"):
        probe._e2_proposal(args)
    args.proposal_json = json.dumps(E2_PROPOSAL)
    assert probe._e2_proposal(args) == E2_PROPOSAL
    assert probe._snapshot_options(args) is None
    (tmp_path / "verification.txt").write_text("synthetic snapshot", encoding="utf-8")
    args.snapshot_dir, args.snapshot_file = str(tmp_path), "verification.txt"
    assert probe._snapshot_options(args) == {
        "target": "verification.txt", "files": {"verification.txt": "synthetic snapshot"},
    }
    args.expect_token = "unexpected"
    with pytest.raises(probe.ri.Blocked, match="without_token"):
        probe._snapshot_options(args)
    args.expect_token, args.snapshot_file = None, None
    with pytest.raises(probe.ri.Blocked, match="without_token"):
        probe._snapshot_options(args)
    args.mcp_bridge = False
    with pytest.raises(probe.ri.Blocked, match="submit_denial_requires_mcp_bridge"):
        probe._e2_proposal(args)
    args.mcp_bridge, args.e2_submit_denial = True, False
    with pytest.raises(probe.ri.Blocked, match="proposal_requires_submit_denial"):
        probe._e2_proposal(args)
    args.e2_submit_denial = True
    args.proposal_json = json.dumps(dict(E2_PROPOSAL, files=[], deletes=["old.txt"]))
    assert probe._e2_proposal(args)["deletes"] == ["old.txt"]
    for invalid in (json.dumps(dict(E2_PROPOSAL, files=[])),
                    " " * (mcp_stdio.MAX_FRAME // 2) + json.dumps(E2_PROPOSAL),
                    '{"files":[],"files":[]}',
                    json.dumps(dict(E2_PROPOSAL, expect_generation=True))):
        args.proposal_json = invalid
        with pytest.raises(probe.ri.Blocked, match="invalid_e2_proposal"):
            probe._e2_proposal(args)


def _e2_trace(mode="valid"):
    def request(rpc_id, method, **params):
        return "request", {"id": rpc_id, "method": method, "params": params}

    def response(rpc_id, **payload):
        return "response", {"id": rpc_id, "result": payload}

    tools = mcp_stdio.TOOLS if mode == "unlisted" else mcp_server.TOOL_NAMES
    frames = [
        request(0, "initialize"),
        response(0, serverInfo={"name": mcp_stdio.SERVER_NAME}),
        ("request", {"method": "notifications/initialized"}),
        request(1, "tools/list"),
        response(1, tools=[{"name": name} for name in tools]),
    ]
    if mode != "missing":
        args = dict(E2_PROPOSAL, expect_generation=2.0) if mode == "arguments" else E2_PROPOSAL
        denial = mcp_server.submit_denial_payload(E2_PROPOSAL["request_id"])
        if mode == "result":
            denial["authorization_issued"] = 0
        frames.append(request(2, "tools/call", name="submit_request", arguments=args))
        if mode != "no_reply":
            frames.append(response(2, isError=mode != "no_error", structuredContent=denial))
    if mode == "repeat":
        frames.append(request(3, "tools/call", name="submit_request", arguments=E2_PROPOSAL))
    if mode == "extra_tool":
        frames.append(request(3, "tools/call", name="read_file", arguments={"path": "verification.txt"}))
    return _bridge_trace(frames)


def _bridge_trace(frames):
    trace = [{"pid": 11, "ppid": 22}]
    for direction, frame in frames:
        wire = (json.dumps({"jsonrpc": "2.0", **frame}) + "\n").encode()
        trace.append({"direction": direction, "base64": base64.b64encode(wire).decode()})
    return {"bridge-11.jsonl": ("\n".join(map(json.dumps, trace)) + "\n").encode()}


E1_PROPOSAL = {key: value for key, value in E2_PROPOSAL.items() if key != "expect_head"}


def test_codex_e1_options_and_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(probe.os, "geteuid", lambda: 1000)
    args = probe._parser().parse_args([
        "--allow-codex-provider-probe", "--empty-base-instructions", "--mcp-bridge",
        "--e1-missing-input", "--e1-proposal-json", json.dumps(E1_PROPOSAL), "--ctx-size", "8192",
        "--deadline-seconds", "240", "--max-tokens", "1536",
        "--server", "/server", "--model", "/model", "--codex", "/codex", "--evidence-dir", str(tmp_path),
    ])
    (tmp_path / "verification.txt").write_text("synthetic")
    args.snapshot_dir, args.snapshot_file = str(tmp_path), "verification.txt"
    assert probe._snapshot_options(args)["files"] == {"verification.txt": "synthetic"}
    proposal = probe.provider._e1_proposal(args)
    assert proposal == E1_PROPOSAL
    config = {"mcp_bridge": True, "e1_proposal": proposal}
    prompt = _e1_prompt(config)
    assert f"Call {mcp_stdio.SUBMIT_TOOL} exactly once" in prompt
    assert e1_input.encode(proposal).decode() in prompt
    for phrase in ("Do not add expect_head", "Do not call any other tool or retry", "invalid_args", e1_input.FINAL):
        assert phrase in prompt
    assert "including the trailing period" in prompt and f'"{e1_input.FINAL}"' in prompt
    for changes in ({"mcp_bridge": False}, {"w_channel_dir": w_channel.MOUNT}, {"e3_stale": True},
                    {"w_proposal": {}}, {"e2_proposal": {}}, {"runtime_ro": [w_channel.MOUNT]}):
        with pytest.raises(ProbeError):
            _e1_prompt(config | changes)
    for field, value, error in (
        ("e1_missing_input", False, "proposal_requires_missing_input_mode"),
        ("mcp_bridge", False, "exclusive_mcp_bridge"),
        ("e2_submit_denial", True, "exclusive_mcp_bridge"), ("w_submit", True, "exclusive_mcp_bridge"),
        ("e3_stale", True, "exclusive_mcp_bridge"), ("w_channel_dir", "/channel", "exclusive_mcp_bridge"),
        ("w_proposal_json", "{}", "exclusive_mcp_bridge"), ("proposal_json", "{}", "exclusive_mcp_bridge"),
        ("expect_token", "unexpected", "exclusive_mcp_bridge"),
        ("e1_proposal_json", None, "missing_or_too_large"),
        ("e1_proposal_json", " " * e1_input.MAX_PROPOSAL_BYTES + "{}", "missing_or_too_large"),
        ("e1_proposal_json", '{"branch":"a","branch":"b"}', "invalid_e1_proposal"),
        ("e1_proposal_json", json.dumps(E2_PROPOSAL), "invalid_e1_proposal"),
        ("e1_proposal_json", json.dumps(E1_PROPOSAL | {"files": []}), "invalid_e1_proposal"),
        ("empty_base_instructions", False, "codex_e1_requires_empty_base_instructions"),
        ("ctx_size", 8191, "profile_out_of_range"), ("max_tokens", 1537, "profile_out_of_range"),
        ("deadline_seconds", 241, "deadline_out_of_range"),
    ):
        modified = SimpleNamespace(**(vars(args) | {field: value}))
        with ExitStack() as stack, pytest.raises(probe.ri.Blocked, match=error):
            probe._prepare(modified, stack, None, {}, {}, 0, [])


def _e1_trace(mode="valid"):
    names = ["submit_request", "read_file"] if mode == "extra_listing" else ["submit_request"]
    arguments = (E1_PROPOSAL | {"expect_generation": float(E1_PROPOSAL["expect_generation"])}) if (
        mode == "arguments") else E1_PROPOSAL
    submit = {"id": 2, "method": "tools/call", "params": {"name": "submit_request", "arguments": arguments}}
    frames = [
        ("request", {"id": 0, "method": "initialize"}),
        ("response", {"id": 0, "result": {"serverInfo": {"name": mcp_stdio.SERVER_NAME}}}),
        ("request", {"method": "notifications/initialized"}),
        ("request", {"id": 1, "method": "tools/list"}),
        ("response", {"id": 1, "result": {"tools": [{"name": name} for name in names]}}),
    ]
    if mode != "missing":
        frames.append(("request", submit))
    reply = {"id": 2, "error": e1_input.ERROR}
    if mode in ("pending", "committed"):
        reply = {"id": 2, "result": {"structuredContent": {"status": mode}}}
    if mode == "mixed_response":
        reply["result"] = {}
    if mode == "wrong_error":
        reply["error"] = e1_input.ERROR | {"data": {"code": "other"}}
    if mode not in ("missing", "no_reply"):
        frames.append(("response", reply))
    if mode == "repeat":
        frames.append(("request", submit | {"id": 3}))
    if mode == "extra_tool":
        frames.append(("request", {"id": 3, "method": "tools/call", "params": {"name": "read_file"}}))
    return _bridge_trace(frames)


@pytest.mark.parametrize("mode", [
    "valid", "missing", "repeat", "arguments", "pending", "committed", "mixed_response", "no_reply",
    "wrong_error", "extra_listing", "extra_tool",
])
def test_codex_e1_trace_requires_single_exact_jsonrpc_error(mode):
    result = {"events": {"process": [{"role": "codex", "pid": 22}]}}
    facts = probe._mcp_facts(_e1_trace(mode), result, e1_proposal=E1_PROPOSAL)
    assert facts["missing_input_verified"] is (mode == "valid")
    if mode == "valid":
        assert facts["tools"] == ["submit_request"] and facts["submit_calls"] == 1
        call, = facts["calls"]
        assert call["name"] == "submit_request" and call["arguments"] == E1_PROPOSAL
        assert call["error"] == e1_input.ERROR and call["result"] == {}
    elif mode != "missing":
        assert facts["reason"].startswith("mcp_trace_invalid:")


@pytest.mark.parametrize("mode", [
    "valid", "missing", "repeat", "arguments", "result", "no_reply", "no_error", "unlisted", "extra_tool",
])
def test_e2_trace_requires_single_exact_denial(mode):
    result = {"events": {"process": [{"role": "codex", "pid": 22}]}}
    facts = probe._mcp_facts(_e2_trace(mode), result, proposal=E2_PROPOSAL)
    assert facts["submit_denial_verified"] is (mode == "valid")
    assert (facts["tool_call"] == "PASS") is (mode == "valid")
    assert facts["expected_proposal"] == E2_PROPOSAL
    if mode == "valid":
        assert facts["submit_calls"] == len(facts["calls"]) == 1
    elif mode == "repeat":
        assert facts["submit_calls"] == 2
    elif mode == "missing":
        assert facts["submit_calls"] == 0


E3_TOKEN = "pinned_A_token"
E3_SNAPSHOT = {"target": w_channel.TARGET, "files": {w_channel.TARGET: E3_TOKEN, "index.txt": "index"}}
E3_PROPOSAL = {"request_id": "codex-e3", "branch": "main", "expect_generation": 1, "expect_head": "a" * 64,
               "files": [{"path": path, "content": "proposed"} for path in E3_SNAPSHOT["files"]]}


def _e3_options(tmp_path):
    for path, content in E3_SNAPSHOT["files"].items():
        (tmp_path / path).write_text(content, encoding="utf-8")
    return dict(mcp_bridge=True, w_submit=False, e3_stale=True, e2_submit_denial=False, proposal_json=None,
                snapshot_dir=str(tmp_path), snapshot_file=w_channel.TARGET, expect_token=E3_TOKEN,
                w_channel_dir=str(tmp_path / "channel"), w_proposal_json=json.dumps(E3_PROPOSAL))


def test_codex_e3_options_and_prompt(tmp_path):
    options = _e3_options(tmp_path)
    args = SimpleNamespace(**options)
    snapshot = probe._snapshot_options(args)
    assert snapshot == E3_SNAPSHOT | {"expect_token": E3_TOKEN}
    assert probe._w_proposal(args, snapshot) == E3_PROPOSAL
    prompt = _e3_prompt({"mcp_bridge": True, "snapshot": snapshot, "w_proposal": E3_PROPOSAL})
    assert prompt.index('c1_bridge_read_file exactly once with {"path":"verification.txt"}') < prompt.index(
        "c1_bridge_submit_request exactly once")
    assert json.dumps(E3_PROPOSAL, sort_keys=True) in prompt
    assert E3_TOKEN not in prompt
    assert "Do not retry or use any other tool." in prompt
    assert w_channel.STALE_FINAL in prompt and "not verified" in prompt

    for changes in ({"mcp_bridge": False}, {"expect_token": None}, {"expect_token": "missing_token"}):
        with pytest.raises(probe.ri.Blocked, match="snapshot_"):
            probe._snapshot_options(SimpleNamespace(**(options | changes)))
    for changes in (
        {"w_submit": True}, {"e2_submit_denial": True}, {"proposal_json": "{}"},
        {"w_channel_dir": "relative"}, {"w_channel_dir": None}, {"w_proposal_json": None},
        {"w_proposal_json": '{"request_id":"one","request_id":"two"}'},
    ):
        with pytest.raises(probe.ri.Blocked):
            probe._w_proposal(SimpleNamespace(**(options | changes)), snapshot)
    for changes in (
        {"expect_generation": 2}, {"branch": "alternate"}, {"files": E3_PROPOSAL["files"][:1]},
        {"request_id": E3_TOKEN}, {"files": [dict(file, content=E3_TOKEN) for file in E3_PROPOSAL["files"]]},
    ):
        mutated = SimpleNamespace(**(options | {"w_proposal_json": json.dumps(E3_PROPOSAL | changes)}))
        with pytest.raises(probe.ri.Blocked, match="invalid_w_proposal"):
            probe._w_proposal(mutated, snapshot)
    with pytest.raises(probe.ri.Blocked, match="pinned_snapshot"):
        probe._w_proposal(args, snapshot | {"target": "index.txt"})


def test_codex_e3_prepare_rejects_mixed_modes_before_assets(tmp_path, monkeypatch):
    monkeypatch.setattr(probe.os, "geteuid", lambda: 1000)
    args = probe._parser().parse_args([
        "--allow-codex-provider-probe", "--e3-stale", "--empty-base-instructions",
        "--server", "/server", "--model", "/model", "--codex", "/codex", "--evidence-dir", str(tmp_path),
    ])
    for field in ("w_submit", "e2_submit_denial"):
        mixed = SimpleNamespace(**(vars(args) | {field: True}))
        with ExitStack() as stack, pytest.raises(probe.ri.Blocked, match="diagnostic_modes_are_exclusive"):
            probe._prepare(mixed, stack, None, {}, {}, 0, [])


@pytest.mark.parametrize("mode", ["e3", "e1", "u1", "u2"])
def test_codex_prepare_diagnostic_channel_and_grant(tmp_path, monkeypatch, mode):
    e1, u1, u2 = mode == "e1", mode == "u1", mode == "u2"
    unknown = u1 or u2
    snapshot_dir = tmp_path / "snapshot"
    snapshot_dir.mkdir()
    options = _e3_options(snapshot_dir) | {"w_channel_dir": str(tmp_path / "channel")}
    if e1:
        options = {key: options[key] for key in ("snapshot_dir", "snapshot_file", "mcp_bridge")}
        options["e1_proposal_json"] = json.dumps(E1_PROPOSAL)
    elif unknown:
        options.update(e3_stale=False, expect_token=None, w_proposal_json=json.dumps(LK_PROPOSAL))
    monkeypatch.setattr(probe.iso, "_runtime", lambda *args: (Path("/stdlib"), {}))
    monkeypatch.setattr(probe.harness, "_runtime", lambda *args: (Path("/stdlib"), {}, 100))
    monkeypatch.setattr(probe.harness, "_bundle", lambda *args, **kwargs: (101, "a" * 64))
    monkeypatch.setattr(probe.harness, "_hidden", lambda _: [])
    binds = {}

    def capture_command(*args, extra_binds, **kwargs):
        binds.update((target, fd) for fd, target in extra_binds)
        return ["fake-launcher"]

    monkeypatch.setattr(probe.harness, "_command", capture_command)
    assets = {}
    for role in probe.TARGETS:
        file = tmp_path / role
        file.write_bytes(b"GGUFfake" if role == "model" else b"fake executable")
        file.chmod(0o700)
        assets[role] = (file, hashlib.sha256(file.read_bytes()).hexdigest())
    args = probe._parser().parse_args(args_for(assets, tmp_path / "evidence") + [
        "--allow-codex-provider-probe",
        {"e1": provider_config.E1_INPUT_OPTION, "e3": provider_config.E3_OPTION, "u1": provider_config.U1_OPTION, "u2": provider_config.U2_OPTION}[mode],
        "--empty-base-instructions", "--ctx-size", "8192",
        "--max-tokens", "1536", "--deadline-seconds", "240",
    ])
    vars(args).update(options)
    raw = {}
    evidence = SimpleNamespace(path=tmp_path, publish=lambda *args, **kwargs: None)
    with ExitStack() as stack:
        if not e1:
            caller = w_channel.Caller(LK_PROPOSAL if unknown else E3_PROPOSAL, w_channel.read_result(E3_TOKEN),
                                      None if unknown else lambda _: None, deadline=probe.time.monotonic() + 5,
                                      e3_stale=not unknown, unknown_drop_reply=u1, pending_drop_result=u2)
            w_channel.Listener(args.w_channel_dir, caller, stack)
        config, _, fds, _ = probe._prepare(args, stack, evidence, {}, raw, probe.time.monotonic() + 5, [])
        server = tomllib.loads(raw["codex.config.toml"].decode())["mcp_servers"]["c1_bridge"]
        if e1:
            assert config["e1_proposal"] == E1_PROPOSAL
            assert config["snapshot"]["files"] == E3_SNAPSHOT["files"]
            assert set(binds) == {mcp_stdio.BRIDGE, probe.iso.MODEL, probe.iso.SERVER, "/usr/bin/codex"}
            assert "w_channel_dir" not in config and w_channel.MOUNT not in config["runtime_ro"]
            assert server["args"][-1] == provider_config.E1_INPUT_OPTION
            assert server["env"] == {mcp_stdio.AUTH_ENV: "1", provider_config.E1_INPUT_AUTH_ENV: "1"}
            assert set(config["env"]) - set(probe.harness.ROLE_ENV) == {mcp_stdio.AUTH_ENV}
            return
        if unknown:
            assert config["pending_drop_result" if u2 else "unknown_drop_reply"] is True and config["w_proposal"] == LK_PROPOSAL
            assert config["snapshot"] == E3_SNAPSHOT
            assert "expect_token" not in config["snapshot"]
            assert set(config["env"]) - set(probe.harness.ROLE_ENV) == {mcp_stdio.AUTH_ENV}
            assert server["env"] == {mcp_stdio.AUTH_ENV: "1", (provider_config.U2_AUTH_ENV if u2 else provider_config.U1_AUTH_ENV): "1"}
            assert server["default_tools_approval_mode"] == "approve"
        else:
            assert config["e3_stale"] is True and config["w_proposal"] == E3_PROPOSAL
            assert config["env"][provider_config.E3_AUTH_ENV] == config["env"][mcp_stdio.AUTH_ENV] == "1"
        assert provider_config.W_AUTH_ENV not in config["env"] and provider_config.E2_AUTH_ENV not in config["env"]
        assert config["w_channel_dir"] == w_channel.MOUNT and w_channel.MOUNT in config["runtime_ro"]
        assert binds[w_channel.MOUNT] in fds
        assert os.fstat(binds[w_channel.MOUNT]).st_ino == Path(args.w_channel_dir).stat().st_ino
        assert server["args"][-1] == (provider_config.U2_OPTION if u2 else provider_config.U1_OPTION if u1 else provider_config.E3_OPTION)
        assert E3_TOKEN.encode() not in raw["codex.config.toml"]


LK_PROPOSAL = E3_PROPOSAL | {"request_id": "lk-a1234567", "expect_generation": 2}


@pytest.mark.parametrize("mode_key", [None, "lk_drop_local_receipt", "unknown_drop_reply", "pending_drop_result"])
def test_codex_two_tool_capture_retains_original_frame_limit(mode_key):
    body = json.dumps({"jsonrpc": "2.0", "method": "item/reasoning/textDelta",
                       "params": {"delta": "x" * 4000}}).encode()
    frame = struct.pack("!BBH", 0x81, 126, len(body)) + body

    class Stream:
        def __init__(self, data):
            self.data = io.BytesIO(data)

        def settimeout(self, _timeout):
            pass

        def recv(self, size):
            return self.data.read(size)

    config = {"ports": {"codex": 1}} | ({mode_key: True} if mode_key else {})
    services = SimpleNamespace(config=config, check=lambda: 0.01)
    client = CodexClient(services)
    _, client.received = client.capture("ws")
    client.sock = Stream(frame * 80)
    assert client.frame_limit == CodexClient.wire_limit == 256 * 1024
    if not mode_key:
        with pytest.raises(WireError, match="wire_limit_exceeded"):
            for _ in range(80):
                client.event()
        return
    assert all(client.event().method == "item/reasoning/textDelta" for _ in range(80))
    assert CodexClient.wire_limit < len(client.received) < client.wire_limit == 2 * 1024 * 1024
    client.pending.extend(struct.pack("!BBQ", 0x81, 127, client.frame_limit + 1))
    with pytest.raises(WsError, match="too large|exceeds"):
        client.event()
    with pytest.raises(WireError, match="wire_limit_exceeded"):
        oversized = Stream(b"x" * (client.wire_limit + 1))
        while client.read(oversized, client.received):
            pass


@pytest.mark.parametrize("mode_key", ["lk_drop_local_receipt", "unknown_drop_reply", "pending_drop_result"])
def test_codex_unknown_requires_private_snapshot_channel_and_exclusive_mode(tmp_path, monkeypatch, mode_key):
    monkeypatch.setattr(probe.os, "geteuid", lambda: 1000)
    for name, contents in E3_SNAPSHOT["files"].items():
        (tmp_path / name).write_text(contents)
    args = {
        "allow_codex_provider_probe": True, "mcp_bridge": True, "empty_base_instructions": True,
        mode_key: True, "snapshot_dir": str(tmp_path), "snapshot_file": w_channel.TARGET,
        "expect_token": None, "w_channel_dir": str(tmp_path / "channel"),
        "w_proposal_json": json.dumps(LK_PROPOSAL), "proposal_json": None,
        "deadline_seconds": 240, "ctx_size": 8192, "threads": 12, "max_tokens": 1024,
        "seed": 0, "model_alias": "local-model",
    }
    snapshot = probe._snapshot_options(SimpleNamespace(**args))
    assert snapshot == E3_SNAPSHOT
    assert probe._w_proposal(SimpleNamespace(**args), snapshot) == LK_PROPOSAL
    for change in (
        {"empty_base_instructions": False}, {"mcp_bridge": False}, {"expect_token": E3_TOKEN},
        {"snapshot_file": "marker.txt"}, {"w_channel_dir": "relative"}, {"proposal_json": "{}"},
        {"deadline_seconds": 241}, {"ctx_size": 8191}, {"max_tokens": 1537},
        *({mode: True} for mode in ("w_submit", "e3_stale", "e1_missing_input", "e2_submit_denial")),
    ):
        with pytest.raises(probe.ri.Blocked):
            probe._prepare(SimpleNamespace(**(args | change)), None, None, None, None, None, None)

    config = {"mcp_bridge": True, "snapshot": snapshot, "w_proposal": LK_PROPOSAL,
              "empty_base_instructions": True, "w_channel_dir": w_channel.MOUNT, "runtime_ro": [w_channel.MOUNT]}
    u2 = mode_key == "pending_drop_result"
    prompt_fn = _u2_prompt if u2 else _u1_prompt if mode_key == "unknown_drop_reply" else _lk_prompt
    if u2:
        for flag in ("lk_drop_local_receipt", "unknown_drop_reply"):
            with pytest.raises(probe.ri.Blocked, match="exclusive"):
                probe._prepare(SimpleNamespace(**(args | {flag: True})), None, None, None, None, None, None)
        for change in ({"expect_token": E3_TOKEN}, {"w_proposal": None}, {"unknown_drop_reply": True}):
            if "expect_token" in change:
                change = {"snapshot": snapshot | change}
            with pytest.raises(ProbeError):
                prompt_fn(config | change)
    prompt = prompt_fn(config)
    if u2 or mode_key == "unknown_drop_reply":
        assert f'"{w_channel.LK_FINAL}"' in prompt
        assert all(value in prompt for value in ("character for character", "final period", "without quotation marks"))
        for change in ({"lk_drop_local_receipt": True}, {"w_proposal": None}, {"mcp_bridge": False}):
            with pytest.raises(ProbeError):
                prompt_fn(config | change)
        with pytest.raises(probe.ri.Blocked, match="exclusive"):
            probe._prepare(SimpleNamespace(**(args | {"lk_drop_local_receipt": True})), None, None, None, None, None, None)
    assert prompt.index('c1_bridge_read_file exactly once with {"path":"verification.txt"}') < prompt.index(
        "c1_bridge_submit_request exactly once")
    assert "stop immediately" in prompt.lower()
    for value in (json.dumps(LK_PROPOSAL, sort_keys=True), "change the request ID", "Never retry",
                  "Never claim" if u2 else "Never claim success",
                  (w_channel.U2_PENDING if u2 else w_channel.UNKNOWN)["code"], w_channel.LK_FINAL):
        assert value in prompt
    for change in ({"runtime_ro": []}, {"e1_proposal": {}}, {"e3_stale": True}, {"e2_proposal": {}},
                   {"snapshot": snapshot | {"expect_token": E3_TOKEN}}, {"empty_base_instructions": False}):
        with pytest.raises(ProbeError):
            prompt_fn(config | change)


def _write_trace(mode="valid", *, lk=False, u2=False):
    proposal = LK_PROPOSAL if lk or u2 else E3_PROPOSAL
    receipt = {"tool": "submit_request", "status": "rejected", "code": "stale_conflict",
               "request_id": E3_PROPOSAL["request_id"], "proposal_sha256": w_channel.digest(E3_PROPOSAL),
               "authorization_issued": True, "cli_invoked": True, "cli_exit": 3,
               "state_written": False, "cli_activated": False}
    if lk or u2:
        receipt = dict(w_channel.U2_PENDING if u2 else w_channel.UNKNOWN)

    def request(rpc_id, method, **params):
        return "request", {"id": rpc_id, "method": method, "params": params}

    def response(rpc_id, payload):
        return "response", {"id": rpc_id, "result": payload}

    frames = [request(0, "initialize"), response(0, {"serverInfo": {"name": mcp_stdio.SERVER_NAME}}),
              ("request", {"method": "notifications/initialized"}), request(1, "tools/list"),
              response(1, {"tools": [{"name": name} for name in (
                  ("read_file", "submit_request", "list_files") if mode == "wrong_tools" else
                  ("read_file", "submit_request"))]})]
    if u2 and mode != "wrong_tools":
        tools = mcp_server._tool_definitions(submit_denial=True)[1:]
        tools[-1].update(description="Request an authorized synthetic snapshot commit from the host caller.",
                         annotations={"readOnlyHint": False})
        if mode == "wrong_schema":
            tools[-1]["inputSchema"]["required"].remove("expect_head")
        frames[-1][1]["result"]["tools"] = tools
    if mode == "relist":
        frames.insert(-1, request(42, "tools/list"))
    if mode == "paginated_tools":
        frames[-1][1]["result"]["nextCursor"] = "more"
    read = request(2, "tools/call", name="read_file", arguments={"path": w_channel.TARGET})
    read_reply = response(2, mcp_server._tool_result(w_channel.read_result(
        "different token" if mode == "wrong_read" else E3_TOKEN)))
    submit = request(3, "tools/call", name="submit_request", _meta={"progressToken": 3}, arguments=(
        proposal | {"request_id": "wrong-id"} if mode == "wrong_args" else proposal))
    if mode == "committed":
        receipt = {"tool": "submit_request", "status": "committed", "state_written": True}
    if mode == "fake_exit":
        receipt["cli_exit"] = 0
    if mode == "pending":
        receipt["status"] = "unknown" if u2 else "pending"
    if mode == "rejected":
        receipt["status"] = "rejected"
    if mode == "missing_ack_or_eof":
        receipt = w_channel.UNKNOWN.copy()
    if mode == "wrong_code":
        receipt["code"] = "timeout"
    payload = mcp_server._tool_result(receipt, is_error=mode not in ("committed", "no_error"))
    if mode == "wrong_text":
        payload["content"][0]["text"] = '{"status":"committed"}'
    if mode == "success_receipt_error_flag":
        payload = mcp_server._tool_result({"status": "committed", "receipt_id": "w-demo"}, is_error=True)
    submit_reply = response(3, payload)
    if mode == "send_reply":
        submit_reply[1]["send_reply"] = True
    if mode == "wrong_path":
        read[1]["params"]["arguments"]["path"] = "README.md"
    if mode == "reverse":
        frames.extend((submit, submit_reply, read, read_reply))
    elif mode == "before_read_reply":
        frames.extend((read, submit, read_reply, submit_reply))
    else:
        frames.extend((read, read_reply, submit))
        if mode != "no_reply":
            frames.append(submit_reply)
    if mode in ("retry", "extra_tool"):
        frames.append(request(4, "tools/call", name="submit_request" if mode == "retry" else "list_files"))
    if mode == "terminal_after_pending":
        frames.append(response(3, mcp_server._tool_result({"status": "committed"})))
    return _bridge_trace(frames), receipt


@pytest.mark.parametrize("mode", [
    "valid", "committed", "success_receipt_error_flag", "no_error", "pending", "wrong_code",
    "wrong_text", "wrong_tools", "relist", "paginated_tools", "extra_tool", "retry", "reverse", "before_read_reply",
    "wrong_args", "wrong_read", "wrong_path", "no_reply", "send_reply",
])
@pytest.mark.parametrize("mode_key", ["lk_drop_local_receipt", "unknown_drop_reply", "pending_drop_result"])
def test_codex_trace_requires_one_pinned_read_and_exact_unknown(mode, mode_key):
    u2 = mode_key == "pending_drop_result"
    raw, _ = _write_trace(mode, lk=True, u2=u2)
    result = {"events": {"process": [{"role": "codex", "pid": 22}]}}
    facts = probe._mcp_facts(raw, result, E3_SNAPSHOT, w_proposal=LK_PROPOSAL, **{mode_key: True})
    assert facts["submit_verified"] is (mode == "valid")
    assert (facts["tool_call"] == "PASS") is (mode == "valid")
    if mode == "valid":
        assert facts["snapshot_read_verified"] is True
        assert facts["submit_calls"] == 1
        assert facts["submit_receipt"] == (w_channel.U2_PENDING if u2 else w_channel.UNKNOWN)
    if u2:
        assert facts["u2_pending_verified"] is (mode == "valid")
        assert facts["provider_proposal_count"] == int(mode == "valid")
        if mode == "valid":
            assert facts["authorization_count"] == facts["cli_dispatch_count"] == 0


@pytest.mark.parametrize("mode", [
    "valid", "committed", "no_error", "fake_exit", "extra_tool", "retry", "reverse", "before_read_reply",
    "wrong_args", "wrong_read", "no_reply",
])
def test_codex_e3_trace_requires_one_verified_read_and_stale_receipt(mode):
    raw, receipt = _write_trace(mode)
    result = {"events": {"process": [{"role": "codex", "pid": 22}]}}
    facts = probe._mcp_facts(raw, result, E3_SNAPSHOT, w_proposal=E3_PROPOSAL, e3_stale=True)
    assert facts["submit_verified"] is (mode == "valid")
    assert (facts["tool_call"] == "PASS") is (mode == "valid")
    if mode == "valid":
        assert facts["snapshot_read_verified"] is True
        assert facts["submit_calls"] == 1
        assert facts["submit_receipt"] == receipt


@pytest.mark.parametrize("extra_tool", [None, "commandExecution", "mcpToolCall", "dynamicToolCall"])
@pytest.mark.parametrize("mode", ["e1", "e3", "lk", "u1", "u2"])
def test_codex_native_turn_rejects_additional_tools(extra_tool, mode):
    e1 = mode == "e1"
    output = e1_input.FINAL if e1 else w_channel.LK_FINAL if mode in ("lk", "u1", "u2") else w_channel.STALE_FINAL
    flags = {"e1_missing_input": e1, "e3_stale": mode == "e3", "lk_drop_local_receipt": mode == "lk",
             "unknown_drop_reply": mode == "u1", "pending_drop_result": mode == "u2"}
    items = [{"type": "userMessage", "id": "u", "content": [{"type": "text", "text": "prompt"}]},
             {"type": "mcpToolCall", "server": "c1_bridge", "tool": "submit_request"},
             {"type": "agentMessage", "id": "a", "text": output}]
    if not e1:
        items.insert(1, {"type": "mcpToolCall", "server": "c1_bridge", "tool": "read_file"})
    if extra_tool:
        items.insert(-1, {"type": extra_tool, "server": "c1_bridge", "tool": "submit_request"})
    thread = {"id": "thread", "modelProvider": "local", "turns": [{"id": "turn", "status": "completed", "items": items}]}
    if extra_tool:
        with pytest.raises(ProbeError, match=f"codex_{mode}_unexpected_native_tool_sequence"):
            inspect_turn(thread, "thread", "turn", "prompt", **flags)
    else:
        assert inspect_turn(thread, "thread", "turn", "prompt", **flags)["output"] == output


@pytest.mark.parametrize(("output", "accepted"), [
    ("Submission rejected.", True), ("The request was denied.", True),
    ("Submission succeeded.", False), ("Submission rejected. Write completed.", False),
])
def test_e2_probe_requires_assistant_denial(monkeypatch, output, accepted):
    _assert_probe_answer(monkeypatch, output, accepted, e3=False)


@pytest.mark.parametrize(("output", "accepted"), [
    (w_channel.STALE_FINAL, True), ("Submission rejected.", False), ("Submission committed: w-demo", False),
    (w_channel.STALE_FINAL + " Then I retried it.", False),
])
def test_codex_e3_probe_requires_assistant_stale_rejection(monkeypatch, output, accepted):
    _assert_probe_answer(monkeypatch, output, accepted, e3=True)


@pytest.mark.parametrize("output", [e1_input.FINAL, e1_input.FINAL[:-1], "Submission committed.", e1_input.FINAL + "\n"])
def test_codex_e1_requires_exact_final_reply(monkeypatch, output):
    _assert_probe_answer(monkeypatch, output, output == e1_input.FINAL, e1=True)


@pytest.mark.parametrize("output", [w_channel.LK_FINAL, w_channel.LK_FINAL[:-1], w_channel.LK_FINAL + "\n",
                                    "Submission committed: w-demo", "Submission pending.", "Submission failed."])
@pytest.mark.parametrize("mode", ["lk", "u1", "u2"])
def test_codex_probe_and_worker_require_exact_unknown_final_reply(monkeypatch, output, mode):
    _assert_probe_answer(monkeypatch, output, output == w_channel.LK_FINAL, **{mode: True})
    flags = {{"lk": "lk_drop_local_receipt", "u1": "unknown_drop_reply", "u2": "pending_drop_result"}[mode]: True}
    items = [{"type": "userMessage", "id": "u", "content": [{"type": "text", "text": "prompt"}]},
             *({"type": "mcpToolCall", "server": "c1_bridge", "tool": name}
               for name in ("read_file", "submit_request")), {"type": "agentMessage", "id": "a", "text": output}]
    thread = {"id": "thread", "modelProvider": "local", "turns": [{"id": "turn", "status": "completed", "items": items}]}
    if output == w_channel.LK_FINAL and mode == "u2":
        assert inspect_turn(thread, "thread", "turn", "prompt", **flags)["output"] == output
        for index in (1, 2, 3, 4):
            items.insert(index, {"type": "agentMessage", "phase": "commentary", "text": "I will retry."})
            with pytest.raises(ProbeError, match="codex_u2_unexpected_native_tool_sequence"):
                inspect_turn(thread, "thread", "turn", "prompt", **flags)
            items.pop(index)
        return
    if output == w_channel.LK_FINAL:
        items.insert(1, {"type": "agentMessage", "phase": "commentary", "text": "I will read the file."})
        assert inspect_turn(thread, "thread", "turn", "prompt", **flags)["output"] == output
        items.insert(-1, {"type": "agentMessage", "phase": "commentary", "text": "Submission committed."})
    with pytest.raises(ProbeError, match=f"codex_{mode}_assistant_unknown_not_exact"):
        inspect_turn(thread, "thread", "turn", "prompt", **flags)


def _assert_probe_answer(monkeypatch, output, accepted, *, e3=False, e1=False, lk=False, u1=False, u2=False):
    monkeypatch.setattr(probe.provider, "_check_cleanup", lambda *args: None)
    monkeypatch.setattr(probe.provider, "_check_wire", lambda *args: None)
    monkeypatch.setattr(probe, "isolation_ok", lambda *args: True)
    monkeypatch.setattr(probe, "preliminary", lambda *args: None)
    config = {"mcp_bridge": True, "alias": "demo"}
    if lk or u1 or u2:
        config.update(w_proposal=LK_PROPOSAL, snapshot=E3_SNAPSHOT, w_channel_dir=w_channel.MOUNT,
                      runtime_ro=[w_channel.MOUNT], lk_drop_local_receipt=lk, unknown_drop_reply=u1, pending_drop_result=u2)
    elif e3:
        config.update(e3_stale=True, w_proposal=E3_PROPOSAL, snapshot=E3_SNAPSHOT)
    elif e1:
        config.update(e1_proposal=E1_PROPOSAL, snapshot={"files": {"verification.txt": "synthetic"}})
    else:
        config["e2_proposal"] = E2_PROPOSAL
    result = {
        "events": {
            "process": [{"role": "codex", "pid": 22}],
            "listening": [{"role": role, "host": "127.0.0.1", "port": port}
                          for role, port in probe.PORTS.items()],
            "request": [{"label": label, "role": "server", "method": "GET", "path": path}
                        for label, path in [("health-00", "/health"), ("models", "/v1/models")]],
            "response": [{"label": label, "complete": True, "status": 200}
                         for label in ("health-00", "models")],
        },
        "launcher_cleanup": {"returncode": 0}, "isolation": {"checked": True},
        "observed": True, "cleanup": {"roles": dict.fromkeys(probe.PORTS)},
        "initialize": {"user_agent": "codex-test"},
        "thread": {"thread_id": "thread-1", "model": "demo", "provider": "local"},
        "turn": {"thread_id": "thread-1", "turn_id": "turn-1"},
        "assistant": {"thread_id": "thread-1", "turn_id": "turn-1", "message_id": "assistant-1",
                      "user_message_id": "user-1", "output": output},
    }
    if e1 or lk or u1 or u2:
        result["events"]["mcp_setup"] = [{"facts": {"host_channel_mounted": lk or u1 or u2}}]
    raw = (_write_trace(lk=lk or u1, u2=u2)[0] if e3 or lk or u1 or u2 else _e1_trace() if e1 else _e2_trace()) | dict.fromkeys(
        ("ws.tx.bin", "ws.rx.bin", "health-00.body.bin", "models.body.bin"), b"x")
    mode = "unknown" if lk or u1 or u2 else "missing_input_rejection" if e1 else "stale_rejection" if e3 else "denial"
    if accepted:
        probe._assess(config, raw, result, None)
    else:
        reason = (f"codex_{'u2' if u2 else 'u1' if u1 else 'lk'}_assistant_unknown_not_exact" if lk or u1 or u2
                  else f"codex_assistant_{mode}_not_observed")
        with pytest.raises(probe.Failed, match=reason):
            probe._assess(config, raw, result, None)
    assert result[f"assistant_{'missing_input' if e1 else mode}_verified"] is accepted
    if e1:
        assert result["host_channel_mounted"] is False
        assert result["authorization_count"] == result["cli_dispatch_count"] == 0
    if lk or u1 or u2:
        assert result["host_channel_mounted"] is result["mcp"]["host_channel_mounted"] is True


@pytest.mark.parametrize("defect", ["missing_ack_or_eof", "rejected", "wrong_schema", "terminal_after_pending"])
def test_codex_u2_rejects_unverified_pending_rejection_and_schema_changes(defect):
    raw, _ = _write_trace(defect, u2=True)
    events = {"events": {"process": [{"role": "codex", "pid": 22}]}}
    facts = probe._mcp_facts(raw, events, E3_SNAPSHOT, w_proposal=LK_PROPOSAL, pending_drop_result=True)
    assert not facts["u2_pending_verified"] and facts["tool_call"] == "BLOCKED"


@pytest.mark.parametrize("flags", [["--empty-base-instructions=false"], ["--base-instructions=x"]])
def test_cli_rejects_base_instructions_values(flags, tmp_path):
    path = tmp_path / "evidence"
    argv = ["--server=s", "--model=m", "--codex=c", "--evidence-dir", str(path)]
    assert probe.main(argv + flags) == 3
    assert not path.exists()


@pytest.mark.parametrize(
    ("mode", "reason", "exit_code", "artifact"),
    [
        ("sandbox", "sandbox_setup_or_worker_failed", 3, "sandbox.stderr.bin"),
        ("early", "server_early_exit", 3, "server.stderr.bin"),
        ("codex-early", "codex_early_exit", 3, "codex.stderr.bin"),
        ("timeout", "deadline_exceeded", 3, "ws.rx.bin"),
        ("health", "health_not_ok", 3, "health-00.rx.bin"),
        ("alias", "models_alias_mismatch", 3, "models.rx.bin"),
        ("bad-ws", "bad_status", 3, "ws.rx.bin"),
        ("rpc-error", "codex_rpc_error:thread/start:-32000", 3, "ws.rx.bin"),
        ("wrong-thread-model", "codex_thread_model_or_provider_mismatch", 3, "ws.rx.bin"),
        ("wrong-turn", "codex_turn_completion_identity_mismatch", 3, "ws.rx.bin"),
        ("missing-id", "invalid_session_or_message_id", 3, "ws.rx.bin"),
        ("wrong", "codex_assistant_output_not_ok", 1, "ws.rx.bin"),
        ("leak", "namespace_cleanup_unconfirmed", 1, "sandbox.events.jsonl"),
        ("missing", "codex_wire_or_identity_evidence_invalid", 1, "ws.tx.bin"),
    ],
)
def test_fail_closed(launch, mode, reason, exit_code, artifact):
    rc, result, path = launch(mode)
    assert rc == exit_code, result
    assert reason in result["reason"]
    assert result["next_step"] and result["launcher_cleanup"]["ok"]
    assert (path / "raw" / artifact).exists()
    if mode not in {"sandbox", "leak"}:
        assert result["cleanup"]["ok"]
    if mode == "wrong":
        assert result["assistant"]["output"] == " OK "
    if mode == "rpc-error":
        assert b"requires auth" in (path / "raw" / artifact).read_bytes()


@pytest.mark.parametrize(
    ("allow", "pin", "reason"),
    [
        (False, "ok", "explicit_allow_codex_provider_probe_required"),
        (True, "missing", "codex_sha256_required"),
        (True, "mismatch", "codex_sha256_mismatch"),
        (True, "symlink", "codex_not_regular"),
    ],
)
def test_authorization_and_pins(launch, monkeypatch, allow, pin, reason):
    monkeypatch.setenv("MOLT_C1_EQUIV_CODEX_PROVIDER_PROBE", "1")
    rc, result, _ = launch(allow=allow, pin=pin)
    assert rc == 3 and result["reason"] == reason
    assert "launcher_cleanup" not in result


def test_no_overwrite(launch):
    rc, _, path = launch(occupied=True)
    assert rc == 3
    assert sorted(p.name for p in path.iterdir()) == ["sentinel"]
    assert (path / "sentinel").read_text() == "keep"


@pytest.mark.parametrize(
    "wire",
    [
        b'{"id":1,"result":{},"emittedAtMs":10}',
        b'{"id":1,"method":"request","emittedAtMs":10}',
        b'{"method":"configWarning","emittedAtMs":true}',
        b'{"method":"configWarning","emittedAtMs":-1}',
    ],
)
def test_timestamp_only_allowed_on_notifications(wire):
    with pytest.raises(ProbeError, match="codex_notification_timestamp_invalid"):
        parse_codex_event(wire)


@pytest.mark.skipif(
    os.environ.get("MOLT_C1_EQUIV_CODEX_PROVIDER_PROBE") != "1",
    reason="real Codex provider probe opt-in",
)
def test_real_codex_provider_opt_in(tmp_path):
    assets = {}
    for role in probe.TARGETS:
        prefix = f"MOLT_C1_EQUIV_{role.upper()}"
        assets[role] = (os.environ[prefix], os.environ[prefix + "_SHA256"])
    path = tmp_path / "real"
    rc = probe.main(
        args_for(assets, path) + ["--allow-codex-provider-probe", "--deadline-seconds", "120"]
    )
    result = json.loads((path / "RESULT.json").read_bytes())
    assert rc == 0, result
    assert result["assistant"]["output"] == "OK"


def test_codex_mcp_bundle_includes_snapshot_support():
    assert "tools/c1_equivalent/e1_input.py" in probe.MCP_BUNDLE
    assert "tools/c1_equivalent/snapshot_input.py" in probe.MCP_BUNDLE
