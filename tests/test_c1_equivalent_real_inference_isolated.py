"""Offline process and evidence tests. Real inference requires independent opt-in pins."""

import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools.c1_equivalent import _isolated_inference_worker as worker
from tools.c1_equivalent import real_inference_isolated as iso

FAKE = r"""
import base64
import json
import os
import signal
import sys
import time

mode, config = sys.argv[1], json.loads(sys.argv[2])

def emit(event, **fields):
    print(json.dumps(dict(fields, event=event)), flush=True)

if mode == 'unavailable':
    print('unshare: Operation not permitted', file=sys.stderr)
    sys.exit(1)
if mode == 'overflow':
    os.write(2, b'x' * 400000)
    sys.exit(1)
if mode in {'timeout', 'group-leak'}:
    if os.fork() == 0:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(25)
        sys.exit(0)
    if mode == 'timeout':
        time.sleep(25)
    sys.exit(0)

facts = dict(pid=1, env=config['env'], caps_dropped=True, no_new_privs=True,
             read_only_assets=True, private_tmpfs=True, private_writable=True,
             root_read_only=True, open_fds=[0, 1, 2], asset_identities=config['asset_identities'],
             namespaces={k: v + 1 for k, v in config['host_namespaces'].items()},
             hidden=dict.fromkeys(config['hidden'], True),
             links=[{'ifname': 'lo', 'flags': ['UP']}], routes=[{'dev': 'lo', 'dst': '127.0.0.1'}])
if mode == 'sentinel-visible':
    facts['hidden'][next(path for path in config['hidden'] if path.endswith('/host-sentinel'))] = False
if mode == 'route':
    facts['routes'].append({'dev': 'lo', 'dst': 'default'})
if mode == 'lo-down':
    facts['links'][0]['flags'] = []
if mode == 'dri':
    facts['hidden']['/dev/dri'] = False
emit('isolation', facts=facts)
if mode in {'sentinel-visible', 'route', 'lo-down', 'dri'}:
    emit('error', reason='isolation_facts_rejected')
    sys.exit(1)
emit('server', pid=7)
alias = config['alias']
for label, obj in (
    ('health', {'status': 'bad' if mode == 'bad-health' else 'ok'}),
    ('models', {'data': [{'id': 'wrong' if mode == 'wrong-model' else alias}]}),
    ('chat', {'model': alias, 'choices': [{'finish_reason': 'stop', 'message': {
        'role': 'assistant', 'content': 'Blue'}}], 'usage': {
            'completion_tokens': 99 if mode == 'token-limit' else 1}}),
):
    if mode == 'canned' and label == 'chat':
        obj['canned'] = True
    body = json.dumps(obj).encode()
    raw = f'HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body
    emit('request', label=label)
    emit('response', label=label, base64=base64.b64encode(raw).decode())
    if (mode, label) in {('bad-health', 'health'), ('wrong-model', 'models')}:
        break
emit('cleanup', facts={'ok': mode not in {'leaked-child', 'cleanup-failed'},
                       'returncode': -15 if mode != 'cleanup-failed' else None,
                       'signals_sent': ['SIGTERM'],
                       'remaining_pids': [9] if mode == 'leaked-child' else []})
"""


@pytest.fixture
def inputs(tmp_path):
    server = tmp_path / "server"
    server.write_text(FAKE)
    server.chmod(0o700)
    model = tmp_path / "model"
    model.write_bytes(b"fake model for offline test")
    evidence = tmp_path / "evidence"
    args = [
        "--allow-isolated-inference",
        "--evidence-dir",
        str(evidence),
        "--deadline-seconds",
        "3.3",
    ]
    for label, path in (("server", server), ("model", model)):
        args += [
            f"--{label}",
            str(path),
            f"--{label}-sha256",
            hashlib.sha256(path.read_bytes()).hexdigest(),
        ]
    return server, model, evidence, args


def fake_launch(monkeypatch, server, mode):
    monkeypatch.setattr(iso, "_runtime", lambda *_: (Path("/usr/lib/python3.14"), {}))
    monkeypatch.setattr(
        iso,
        "_command",
        lambda config, *_: [
            sys.executable,
            "-I",
            "-S",
            "-B",
            str(server),
            mode,
            json.dumps(config),
        ],
    )


@pytest.mark.parametrize(
    ("mode", "code", "reason"),
    [
        ("normal", 0, None),
        ("unavailable", 3, "sandbox_unavailable_or_no_attestation"),
        ("sentinel-visible", 3, "isolation_facts_rejected"),
        ("route", 3, "isolation_facts_rejected"),
        ("lo-down", 3, "isolation_facts_rejected"),
        ("dri", 3, "isolation_facts_rejected"),
        ("timeout", 3, "deadline_exceeded"),
        ("group-leak", 1, "sandbox_descendants_held_pipes"),
        ("overflow", 1, "sandbox_output_limit_exceeded"),
        ("bad-health", 1, "health_not_ok"),
        ("wrong-model", 1, "models_alias_mismatch"),
        ("canned", 1, "canned_response"),
        ("token-limit", 1, "completion_tokens_missing_or_out_of_budget"),
        ("leaked-child", 1, "server_cleanup_unconfirmed"),
        ("cleanup-failed", 1, "server_cleanup_unconfirmed"),
    ],
)
def test_fake_diagnostic(inputs, capsys, monkeypatch, mode, code, reason):
    server, _, evidence, args = inputs
    fake_launch(monkeypatch, server, mode)
    monkeypatch.setenv("OPENAI_API_KEY", "secret-never-in-evidence")
    assert iso.main(args) == code
    summary = json.loads(capsys.readouterr().out)
    result = json.loads((evidence / "RESULT.json").read_bytes())
    assert summary["reason"] == result["reason"] == reason
    assert result["diagnostic"] and not result["formal"] and result["synthetic"]
    assert result["launcher_cleanup"]["reaped"]
    assert result["launcher_cleanup"]["remaining_pids"] == []
    assert result["launcher_cleanup"]["pipes_drained"]
    assert not iso.ri._group_members(result["launcher_cleanup"]["pgid"])
    assert "secret-never-in-evidence" not in json.dumps(result)
    assert all(file.is_file() for file in evidence.iterdir())
    for filename, receipt in result["artifacts"].items():
        raw = (evidence / filename).read_bytes()
        assert (len(raw), hashlib.sha256(raw).hexdigest()) == (receipt["bytes"], receipt["sha256"])
    if mode in {"timeout", "group-leak"}:
        assert "SIGKILL" in result["launcher_cleanup"]["signals_sent"]
    if mode == "normal":
        assert result["server_cleanup"]["ok"]
        assert result["probes"]["chat"]["completion_tokens"] == 1
        assert result["server_argv"][-4:] == ["--device", "none", "--jinja", "--no-ui-mcp-proxy"]
        assert (
            (evidence / "chat.request.http").read_bytes().startswith(b"POST /v1/chat/completions ")
        )
    if mode in {"sentinel-visible", "route", "lo-down", "dri"}:
        assert "server_pid_in_namespace" not in result
    if mode == "bad-health":
        assert (evidence / "health.response.http").is_file()
        assert not (evidence / "models.request.http").exists()


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("no-allow", "explicit_allow_isolated_inference_required"),
        ("digest", "model_sha256_mismatch"),
        ("symlink", "model_not_regular"),
        ("fifo", "model_not_regular"),
    ],
)
def test_reject_before_launch(inputs, capsys, monkeypatch, mode, reason):
    _, model, evidence, args = inputs
    monkeypatch.setattr(
        iso, "_runtime", lambda *_: pytest.fail("runtime constructed before authorization")
    )
    if mode == "no-allow":
        args.remove("--allow-isolated-inference")
        monkeypatch.setenv("MOLT_C1_EQUIV_ISOLATED_INFERENCE", "1")
    if mode == "digest":
        args[-1] = "0" * 64
    if mode in {"symlink", "fifo"}:
        model.unlink()
        if mode == "symlink":
            model.symlink_to("server")
        else:
            os.mkfifo(model)
    assert iso.main(args) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == reason
    assert sorted(file.name for file in evidence.iterdir()) == ["RESULT.json"]


def test_reject_evidence_reuse_and_symlink(inputs, capsys):
    _, _, path, args = inputs
    path.mkdir()
    receipt = path / "RESULT.json"
    receipt.write_text("original")
    assert iso.main(args) == 3
    assert receipt.read_text() == "original"
    link = path.parent / "link"
    link.symlink_to(path, target_is_directory=True)
    args[2] = str(link / "new")
    assert iso.main(args) == 3
    assert not (path / "new").exists()
    assert all(
        json.loads(line)["verdict"] == "BLOCKED" for line in capsys.readouterr().out.splitlines()
    )


def test_launcher_cleanup_failure_overrides_pass(inputs, capsys, monkeypatch):
    server, _, _, args = inputs
    fake_launch(monkeypatch, server, "normal")
    cleanup = iso.Launcher.cleanup
    monkeypatch.setattr(iso.Launcher, "cleanup", lambda self: cleanup(self) | {"ok": False})
    assert iso.main(args) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "sandbox_cleanup_unconfirmed"


def test_static_boundary():
    stdlib = Path("/usr/lib/python3.14")
    command = iso._command({}, 3, 4, 5, (stdlib, {"/usr/bin/python3": Path("/usr/bin/python3")}))
    assert command[:7] == [
        "/usr/bin/unshare",
        "--user",
        "--map-root-user",
        "--net",
        "--fork",
        "--kill-child",
        "--",
    ]
    assert command.count("--ro-bind-fd") == 2
    assert {"--tmpfs", "--cap-drop", "--disable-userns", "--as-pid-1", "--clearenv"} <= set(command)
    assert not {"--bind", "/dev/dri", "/home", "sudo", "pkexec"} & set(command)
    mount_sources = [command[i + 1] for i, arg in enumerate(command) if arg == "--ro-bind"]
    assert mount_sources == [str(stdlib), "/usr/bin/python3"]
    assert set(iso.ROLE_ENV) == {"PATH", "LANG", "LC_ALL", "HOME", "TMPDIR"}
    tree = ast.parse(Path(worker.__file__).read_text())
    endpoints = [
        node.args[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"connect", "bind"}
    ]
    assert len(endpoints) == 2
    assert all(
        isinstance(arg, ast.Tuple) and ast.literal_eval(arg.elts[0]) == "127.0.0.1"
        for arg in endpoints
    )


def test_worker_emits_no_start_if_attestation_fails(monkeypatch, capsys):
    def reject(_config):
        raise worker.ProbeError("isolation_facts_rejected")

    monkeypatch.setattr(worker, "attest", reject)
    monkeypatch.setattr(
        worker.subprocess, "Popen", lambda *_a, **_kw: pytest.fail("server launched")
    )
    assert worker.main({}) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "isolation_facts_rejected"


@pytest.mark.skipif(
    os.environ.get("MOLT_C1_EQUIV_ISOLATED_INFERENCE") != "1",
    reason="real isolated CPU inference requires explicit opt-in and candidate pins",
)
def test_real_isolated_inference(tmp_path):
    args = [
        "--allow-isolated-inference",
        "--deadline-seconds",
        "115",
        "--evidence-dir",
        str(tmp_path / "real-evidence"),
    ]
    for name in ("server", "server-sha256", "model", "model-sha256"):
        value = os.environ.get("MOLT_C1_ISOLATED_" + name.upper().replace("-", "_"))
        assert value, f"missing independently approved {name}"
        args += [f"--{name}", value]
    run = subprocess.run(
        [sys.executable, "-m", iso.__name__, *args], capture_output=True, timeout=120, check=False
    )
    assert run.returncode == 0, (run.stdout, run.stderr)
