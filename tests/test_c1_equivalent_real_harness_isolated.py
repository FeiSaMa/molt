"""Offline launcher and wire coverage plus opt-in isolation on real candidates."""

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest
from test_c1_equivalent_real_harness_probe import FAKE

from tools.c1_equivalent import real_harness_isolated as iso

# Execute the actual worker and fake candidate. Only namespace observations and
# the host launch command are injected. Socket I/O stays on IPv4 loopback.
FAKE_WORKER = r"""
import json
import os
import sys
import time
from pathlib import Path

root, binary, mode = sys.argv[1:4]
sys.path.insert(0, root)
from tools.c1_equivalent import _isolated_harness_worker as w
from tools.c1_equivalent import real_harness_probe as h
from tools.c1_equivalent.real_inference import _group_members

config = json.loads(sys.argv[4])
if mode == 'unavailable':
    print('unshare: Operation not permitted', file=sys.stderr)
    sys.exit(1)
if mode == 'launcher-timeout':
    time.sleep(30)

if mode == 'timeout':
    config['deadline'] = time.monotonic() + 0.35

def attest(c):
    facts = dict(pid=1, env=c['env'], caps_dropped=True, no_new_privs=True,
                 read_only_assets=True, private_tmpfs=True, private_writable=True,
                 private_modes=dict.fromkeys(w.PRIVATE_KEYS, 0o700), runtime_read_only=True,
                 root_read_only=True, open_fds=[0, 1, 2], asset_identities=c['asset_identities'],
                 namespaces={k: v + 1 for k, v in c['host_namespaces'].items()},
                 hidden=dict.fromkeys(c['hidden'], True),
                 links=[{'ifname': 'lo', 'flags': ['UP']}],
                 routes=[{'dev': 'lo', 'dst': '127.0.0.1'}])
    if mode == 'sentinel-visible':
        facts['hidden'][next(p for p in c['hidden'] if p.endswith('/host-sentinel'))] = False
    if mode == 'dri-visible':
        facts['hidden']['/dev/dri'] = False
    w.emit('isolation', facts=facts)
    if not w.isolation_ok(facts, c):
        raise w.ProbeError('isolation_facts_rejected')

w.attest = attest
w.owned_listener = lambda proc, port: h._owned_listener(port, proc.pid)
w._listeners = lambda: h._listeners(config['port'])
original_start = w.Harness.start
original_stop = w.Harness.stop

def start(self):
    env = dict(config['env'])
    for key in w.PRIVATE_KEYS:
        private = Path(binary).parent / key
        private.mkdir(mode=0o700)
        env[key] = str(private)
    self.config = {**self.config, 'env': env,
                   'harness_argv': [binary, *config['harness_argv'][1:]]}
    original_start(self)
    w._namespace_pids = lambda: _group_members(self.proc.pid)

def stop(self):
    receipt = original_stop(self)
    if mode == 'leak':
        receipt['remaining_pids'] = [9]
    if mode == 'cleanup-failed':
        receipt['errors'] = ['simulated reap failure']
    return receipt

w.Harness.start = start
w.Harness.stop = stop
if mode == 'missing-raw':
    artifact = w._artifact
    w._artifact = lambda n, d: None if n == 'http-session.rx.bin' else artifact(n, d)
sys.exit(w.main(config))
"""


@pytest.fixture
def launch(tmp_path, monkeypatch):
    def run(kind="opencode", mode="normal", *, allow=True, digest=True, public=True):
        binary = tmp_path / "fake"
        src = FAKE.replace("mode = MODE", f"mode = {mode!r}")
        src = src.replace(
            '{"jsonrpc":"2.0","id":1,"result":{"server":"fake"}}',
            '{"id":1,"result":{"server":"fake"}}',
        )
        if mode == "bad-http":
            src = src.replace("401 Unauthorized", "BAD Unauthorized")
        binary.write_text(f"#!{sys.executable}\n" + src)
        binary.chmod(0o700)
        evidence = tmp_path / "evidence"
        # Reserve only to choose a fresh port, never pass an open socket to the child.
        from tools.c1_equivalent.real_harness_probe import _reserve

        with _reserve(0) as port:
            monkeypatch.setattr(iso, "PORT", port.getsockname()[1])
        monkeypatch.setattr(iso, "_runtime", lambda *_: (Path("/stdlib"), {}, None))
        monkeypatch.setattr(
            iso,
            "_command",
            lambda cfg, *_: [
                sys.executable,
                "-I",
                "-B",
                "-c",
                FAKE_WORKER,
                str(iso.ri.REPO),
                str(binary),
                mode,
                json.dumps(cfg),
            ],
        )
        expected = hashlib.sha256(binary.read_bytes()).hexdigest() if digest else "0" * 64
        args = [
            "--harness-kind",
            kind,
            "--binary",
            str(binary),
            "--binary-sha256",
            expected,
            "--evidence-dir",
            str(evidence),
            "--deadline-seconds",
            "4.0",
        ]
        if allow:
            args += ["--allow-isolated-harness"]
        if public:
            args += ["--probe-public-service"]
        rc = iso.main(args)
        return rc, json.loads((evidence / "RESULT.json").read_text()), evidence

    return run


@pytest.mark.parametrize("kind", ["opencode", "codex"])
def test_success(launch, monkeypatch, kind):
    monkeypatch.setenv("HTTPS_PROXY", "fake-secret-proxy")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-secret-key")
    monkeypatch.setenv("MOLT_KERNEL_PAUSE_BEFORE", "fake-secret-hook")
    rc, result, path = launch(kind)
    assert rc == 0, result
    assert result["verdict"] == "PASS"
    assert {k: result[k] for k in iso.ri.MARKERS} == iso.ri.MARKERS
    raw = path / "raw"
    info = (raw / "launch.json").read_text()
    assert "fake-secret" not in info
    assert json.loads(info)["env_allowlist"] == iso.ROLE_ENV
    assert result["cleanup"]["remaining_pids"] == []
    assert result["cleanup"]["remaining_listeners"] == []
    assert result["cleanup"]["signals_sent"] == ["SIGTERM"]
    assert result["launcher_cleanup"]["reaped"]
    assert result["isolation"]["hidden"][str(path / "host-sentinel")]
    assert (path / "SUMMARY.md").is_file()
    assert (raw / "stderr.bin").read_bytes() == b"fake stderr\n"
    if kind == "opencode":
        assert [x["status"] for x in result["observed"]["probes"]["http"]] == [401, 404]
        assert (raw / "http-root.body.bin").read_bytes() == b"no\x00\xff"
        assert b"GET /api/session " in (raw / "http-session.tx.bin").read_bytes()
    else:
        assert result["observed"]["probes"]["initialize"]["result"] == {"server": "fake"}
        assert (raw / "ws.rx.bin").read_bytes().startswith(b"HTTP/1.1 101")
        assert b'"jsonrpc"' not in (raw / "ws.message.bin").read_bytes()
    for name, receipt in result["raw_files"].items():
        data = (path / name).read_bytes()
        assert receipt == {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def test_tcp_only(launch):
    rc, result, _ = launch(public=False)
    assert rc == 0, result
    assert result["observed"]["probes"] == {}
    assert not any("http-" in name for name in result["raw_files"])


def test_term_escalates_to_kill(launch):
    rc, result, _ = launch(mode="kill")
    assert rc == 0, result
    cleanup = result["cleanup"]
    assert cleanup["signals_sent"] == ["SIGTERM", "SIGKILL"]
    assert cleanup["exit_signal"] == 9
    assert cleanup["remaining_pids"] == []


@pytest.mark.parametrize(
    ("mode", "kind", "expected", "reason"),
    [
        ("unavailable", "opencode", 3, "sandbox_failed_before_attestation"),
        ("sentinel-visible", "opencode", 3, "isolation_facts_rejected"),
        ("dri-visible", "opencode", 3, "isolation_facts_rejected"),
        ("early", "opencode", 3, "process_exited_early"),
        ("timeout", "opencode", 3, "deadline_exceeded"),
        ("launcher-timeout", "opencode", 3, "deadline_exceeded"),
        ("bad-http", "opencode", 3, "protocol_error"),
        ("bad-handshake", "codex", 3, "bad_accept_key"),
        ("rpc-error", "codex", 3, "initialize_rpc_error"),
        ("missing-raw", "opencode", 3, "evidence_invalid_or_missing"),
        ("leak", "opencode", 1, "harness_cleanup_unconfirmed"),
        ("cleanup-failed", "opencode", 1, "harness_cleanup_unconfirmed"),
    ],
)
def test_failure(launch, mode, kind, expected, reason):
    rc, result, path = launch(kind, mode)
    assert rc == expected, result
    assert result["reason"].startswith(reason), result
    assert (path / "raw/lifecycle.json").is_file()
    assert result["launcher_cleanup"]["reaped"]
    if mode == "early":
        assert (path / "raw/stderr.bin").read_bytes() == b"early error\n"
        assert result["cleanup"]["returncode"] == 19
    if mode == "unavailable":
        assert "Operation not permitted" in result["stderr_tail"]
    if mode.endswith("visible"):
        assert "process" not in result
    if mode == "launcher-timeout":
        assert result["launcher_cleanup"]["signals_sent"] == ["SIGTERM"]


@pytest.mark.parametrize(
    ("allow", "digest", "reason"),
    [
        (False, True, "explicit_allow_isolated_harness_required"),
        (True, False, "server_sha256_mismatch"),
    ],
)
def test_gate_before_launch(launch, monkeypatch, allow, digest, reason):
    monkeypatch.setenv("MOLT_C1_EQUIV_ISOLATED_HARNESS", "1")
    rc, result, path = launch(allow=allow, digest=digest)
    assert rc == 3
    assert result["reason"] == reason
    assert not (path / "raw/launch.json").exists()


def test_no_overwrite(launch):
    first = launch(allow=False)[1:]
    rc, second, _ = launch(allow=False)
    assert rc == 3
    assert second == first[0]


def test_sandbox_command_and_static_boundary():
    cfg = {"kind": "codex"}
    argv = iso._command(cfg, 21, 22, (Path("/usr/lib/python3.14"), {}, 23))
    assert argv[0] == "/usr/bin/unshare"
    for option in {
        "--user",
        "--net",
        "--disable-userns",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--clearenv",
        "--remount-ro",
        "--die-with-parent",
    }:
        assert option in argv
    assert "--ro-bind-fd 23 /opt/openai-codex" in " ".join(argv)
    assert "--ro-bind-fd 21 /opt/openai-codex/bin/codex" in " ".join(argv)
    assert "--ro-bind /usr /usr" not in " ".join(argv)
    assert not {"sudo", "pkexec", "curl", "wget", "/dev/dri"}.intersection(argv)
    assert iso.HOST == "127.0.0.1"
    assert set(iso.ROLE_ENV) == {
        "PATH",
        "LANG",
        "LC_ALL",
        "NO_COLOR",
        "HOME",
        "TMPDIR",
        "CODEX_HOME",
        *iso.isolation.ROLE_PRIVATE_DIRS,
    }


@pytest.mark.skipif(
    os.getenv("MOLT_C1_EQUIV_ISOLATED_HARNESS") != "1", reason="real harness opt-in"
)
@pytest.mark.parametrize("kind", ["opencode", "codex"])
def test_real_opt_in(kind, tmp_path):
    prefix = f"MOLT_C1_EQUIV_{kind.upper()}_"
    binary, digest = (os.getenv(prefix + k) for k in ("BINARY", "SHA256"))
    if not binary or not digest:
        pytest.skip("supply an independently pinned candidate")
    evidence = tmp_path / "diagnostic"
    rc = iso.main(
        [
            "--allow-isolated-harness",
            "--harness-kind",
            kind,
            "--binary",
            binary,
            "--binary-sha256",
            digest,
            "--evidence-dir",
            str(evidence),
            "--deadline-seconds",
            "8",
            "--probe-public-service",
        ]
    )
    facts = json.loads((evidence / "RESULT.json").read_text())
    assert rc == 0, facts
