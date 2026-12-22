"""Offline wire/process coverage and explicitly opted-in real calibration."""

import hashlib
import json
import os
import socket
import sys
from pathlib import Path

import pytest

from tools.c1_equivalent import real_provider_probe as probe

FAKE_SERVICE = r"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

mode = MODE
role, port = sys.argv[1:]
if role == 'version':
    print('opencode v2.6.4' if mode != 'version' else 'opencode v0.0.0')
    sys.exit(0)
if role == 'server' and mode == 'early':
    sys.exit(23)
if role == 'opencode':
    cfg = json.loads(Path(os.environ['OPENCODE_CONFIG']).read_bytes())
    assert cfg['enabled_providers'] == ['local'] and cfg['model'] == 'local/demo'
    assert list(cfg['provider']) == ['local']
    print('server password testpass', flush=True)

class Handler(BaseHTTPRequestHandler):
    def reply(self, obj=None, status=200, content_type='application/json'):
        raw = b'' if obj is None else obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _auth(self):
        import base64
        expected = 'Basic ' + base64.b64encode(b'opencode:testpass').decode()
        assert self.headers.get('Authorization') == expected

    def do_GET(self):
        if self.path.startswith('/api/'):
            self._auth()
        if self.path == '/health':
            if mode == 'timeout':
                time.sleep(10)
            self.reply({'status': 'bad' if mode == 'health' else 'ok'})
        elif self.path == '/v1/models':
            self.reply({'data': [{'id': 'wrong' if mode == 'alias' else 'demo'}]})
        elif self.path == '/api/session/s1/message?order=asc':
            self.reply({'data': [
                {'id': 'p1', 'type': 'user'},
                {'id': 'a1', 'type': 'assistant', 'model': {'providerID': 'local', 'id': 'demo'},
                 'content': [{'type': 'text', 'text': 'NO' if mode == 'wrong' else 'OK'}],
                 'time': {'completed': 123}, 'finish': 'stop'},
                {'type': 'idle', 'outcome': 'succeeded'},
            ]})
        else:
            self.reply(status=404)

    def do_POST(self):
        self._auth()
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        if self.path == '/api/session':
            assert json.loads(body)['model'] == {'providerID': 'local', 'id': 'demo'}
            self.reply({'data': {'id': 's1'}}, status=201)
        elif self.path == '/api/session/s1/prompt':
            assert json.loads(body) == {'text': 'Reply with exactly: OK', 'resume': True}
            if mode == '404':
                self.reply(status=404)
            elif mode == 'empty':
                self.reply()
            elif mode == 'sse':
                self.reply(b'data: broken\n\n', content_type='text/event-stream')
            else:
                self.reply({'data': {'id': 'p1', 'sessionID': 's1', 'type': 'user'}})
        elif self.path == '/api/experimental/session/s1/wait':
            self.reply(status=204)
        else:
            self.reply(status=404)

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
from tools.c1_equivalent import _isolated_provider_worker as w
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
    cfg['env']['OPENCODE_CONFIG'] = str(Path(cfg['env']['XDG_CONFIG_HOME']) / 'opencode.json')

w.attest = attest
roles = []
start = w.Services.start

def start_proc(self, role):
    service = start(self, role)
    roles.append(service.proc.pid)
    return service

w.Services.start = start_proc
w._namespace_pids = lambda: sorted({pid for pgid in roles for pid in _group_members(pgid)})
listeners = w._listeners
ports = set(c['ports'].values())
w._listeners = lambda: [row for row in listeners() if int(row.split()[1].split(':')[1], 16) in ports]
for role in c['argv']:
    c['argv'][role] = [binary, role, str(c['ports'].get(role, 0))]
if mode == 'timeout':
    c['deadline'] = time.monotonic() + 0.7
if mode == 'leak':
    stop = w.Services.stop
    def report(self):
        facts = stop(self)
        facts['remaining_pids'] = [999999]
        return facts
    w.Services.stop = report
if mode == 'missing':
    artifact = w._artifact
    w._artifact = lambda name, data: None if name == 'prompt.rx.bin' else artifact(name, data)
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
    def run(mode="ok", *, allow=True, pin="ok"):
        fake = tmp_path / "fake"
        fake.write_text(f"#!{sys.executable}\n" + FAKE_SERVICE.replace("MODE", repr(mode), 1))
        fake.chmod(0o700)
        model = tmp_path / "model"
        model.write_bytes(b"GGUFfake")
        if pin == "symlink":
            link = tmp_path / "link"
            link.symlink_to(fake)
        else:
            link = fake
        digest = hashlib.sha256(fake.read_bytes()).hexdigest()
        assets = {
            "server": (link, digest),
            "opencode": (fake, digest),
            "model": (model, hashlib.sha256(model.read_bytes()).hexdigest()),
        }
        if pin == "mismatch":
            assets["opencode"] = (fake, "0" * 64)
        with socket.socket() as s1, socket.socket() as s2:
            for sock in (s1, s2):
                sock.bind(("127.0.0.1", 0))
            ports = {"server": s1.getsockname()[1], "opencode": s2.getsockname()[1]}
        monkeypatch.setattr(probe, "PORTS", ports)
        monkeypatch.setattr(probe.iso, "_runtime", lambda *a, **kw: (Path("/stdlib"), {}))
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
            argv += ["--allow-provider-probe"]
        if pin == "missing":
            i = argv.index("--model-sha256")
            del argv[i : i + 2]
        rc = probe.main(argv)
        return rc, json.loads((evidence / "RESULT.json").read_bytes()), evidence

    return run


def test_fake_provider_flow(launch):
    rc, result, path = launch()
    assert rc == 0, result
    assert {key: result[key] for key in probe.ri.MARKERS} == probe.ri.MARKERS
    assert result["session"]["session_id"] == "s1" and result["prompt"]["message_id"] == "p1"
    assert result["assistant"]["message_id"] == "a1" and result["assistant"]["output"] == "OK"
    assert result["isolation"]["hidden"]["/dev/dri"]
    assert result["cleanup"]["remaining_pids"] == result["cleanup"]["remaining_listeners"] == []
    assert result["launcher_cleanup"]["ok"]
    for role in ("server", "opencode"):
        assert result["cleanup"]["roles"][role]["signals_sent"] == ["SIGTERM"]
    raw = path / "raw"
    assert (raw / "prompt.tx.bin").read_bytes().startswith(b"POST /api/session/s1/prompt HTTP/1.1")
    assert (raw / "messages-00.rx.bin").read_bytes().startswith(b"HTTP/1.0 200")
    assert (raw / "wait.body.bin").read_bytes() == b""
    assert json.loads((raw / "launch.json").read_bytes())["config"]["argv"]["server"][-2:] == [
        "--n-predict",
        "64",
    ]
    for name, meta in result["raw_files"].items():
        assert hashlib.sha256((path / name).read_bytes()).hexdigest() == meta["sha256"]
    assert "formal=false" in (path / "SUMMARY.md").read_text()


@pytest.mark.parametrize(
    ("mode", "reason", "exit_code", "artifact"),
    [
        ("sandbox", "sandbox_setup_or_worker_failed", 3, "sandbox.stderr.bin"),
        ("early", "server_early_exit", 3, "server.stderr.bin"),
        ("timeout", "deadline_exceeded", 3, "health-00.tx.bin"),
        ("health", "health_not_ok", 3, "health-00.rx.bin"),
        ("alias", "models_alias_mismatch", 3, "models.rx.bin"),
        ("404", "prompt_http_status:404", 3, "prompt.rx.bin"),
        ("empty", "prompt_empty_response", 3, "prompt.rx.bin"),
        ("sse", "prompt_sse_unsupported", 3, "prompt.rx.bin"),
        ("wrong", "assistant_output_mismatch", 3, "messages-00.rx.bin"),
        ("version", "opencode_version_mismatch", 3, "version.stdout.bin"),
        ("leak", "namespace_cleanup_unconfirmed", 1, "sandbox.events.jsonl"),
        ("missing", "http_bytes_missing:prompt", 1, "prompt.tx.bin"),
    ],
)
def test_fail_closed(launch, mode, reason, exit_code, artifact):
    rc, result, path = launch(mode)
    assert rc == exit_code, result
    assert result["reason"] == reason
    assert result["launcher_cleanup"]["ok"]
    assert (path / "raw" / artifact).exists()
    if mode not in {"sandbox", "leak"}:
        assert result["cleanup"]["ok"]
    if mode == "wrong":
        assert result["assistant"]["output"] == "NO"
    if mode == "404":
        assert result["events"]["response"][-1]["status"] == 404


@pytest.mark.parametrize(
    ("allow", "pin", "reason"),
    [
        (False, "ok", "explicit_allow_provider_probe_required"),
        (True, "missing", "model_sha256_required"),
        (True, "mismatch", "opencode_sha256_mismatch"),
        (True, "symlink", "server_not_regular"),
    ],
)
def test_authorization_and_pins(launch, monkeypatch, allow, pin, reason):
    monkeypatch.setenv("MOLT_C1_EQUIV_PROVIDER_PROBE", "1")
    rc, result, path = launch(allow=allow, pin=pin)
    assert rc == 3 and result["reason"] == reason
    assert not (path / "raw/launch.json").exists()


def test_existing_evidence_is_untouched(launch):
    first = launch(allow=False)[1]
    rc, second, _ = launch(allow=False)
    assert rc == 3 and second == first


def test_sandbox_command_boundary():
    argv = probe.harness._command(
        {"kind": "opencode", "env": probe.ENV},
        3,
        4,
        (Path("/stdlib"), {}, None),
        extra_binds=((5, probe.iso.SERVER), (6, probe.iso.MODEL)),
        worker="_isolated_provider_worker",
    )
    assert argv[0] == "/usr/bin/unshare"
    assert {
        "--user",
        "--net",
        "--kill-child",
        "--die-with-parent",
        "--unshare-pid",
        "--as-pid-1",
        "--disable-userns",
        "--cap-drop",
        "--clearenv",
        "--remount-ro",
    } <= set(argv)
    assert f"--ro-bind-fd 5 {probe.iso.SERVER}" in " ".join(argv)
    assert f"--ro-bind-fd 6 {probe.iso.MODEL}" in " ".join(argv)
    assert "--ro-bind-fd 3 /usr/bin/opencode" in " ".join(argv)
    assert not {"/dev/dri", str(Path.home()), "sudo", "pkexec"}.intersection(argv)


@pytest.mark.skipif(
    os.environ.get("MOLT_C1_EQUIV_PROVIDER_PROBE") != "1", reason="real probe opt-in"
)
def test_real_provider_opt_in(tmp_path):
    assets = {
        role: (os.environ[f"MOLT_C1_{role.upper()}"], os.environ[f"MOLT_C1_{role.upper()}_SHA256"])
        for role in probe.TARGETS
    }
    evidence = tmp_path / "real-provider"
    rc = probe.main(
        args_for(assets, evidence) + ["--allow-provider-probe", "--deadline-seconds", "110"]
    )
    assert rc == 0, (evidence / "RESULT.json").read_text()
