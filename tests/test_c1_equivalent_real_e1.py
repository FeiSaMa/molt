"""Offline tests for the repeatable real E1 diagnostic runner.

Everything here uses temporary fake kernel/CLI executables under ``tmp_path``
or the approved ``/tmp`` fallback; no real kernel, real CLI, harness, model or
network is used. Real execution is opt-in via ``MOLT_C1_EQUIV_REAL_E1=1``.
"""

from __future__ import annotations

import ast
import errno
import hashlib
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tools.c1_equivalent import real_e1

REPO_ROOT = Path(__file__).resolve().parents[1]

FAKE_CLI = r"""#!{python}
import hashlib, json, os, sys
from pathlib import Path

assert not any(k in os.environ for k in (
    "MOLT_KERNEL_PAUSE_AT", "MOLT_KERNEL_PAUSE_MARKER", "OPENAI_API_KEY",
    "HTTPS_PROXY", "PYTHONDONTWRITEBYTECODE",
))
assert os.environ["PATH"] == "/usr/bin:/bin"
assert os.environ["HOME"] == os.environ["TMPDIR"] == os.getcwd()
raw = sys.argv[1:]
if raw and raw[0] == "version":
    raw = raw[1:]
idx = raw.index("--workspace")
ws = raw[idx + 1]
args = raw[idx + 2:]
cmd = args[0]

FILES = {{"notes.txt": b"alpha\n", "config.json": b'{{"k":"v"}}\n'}}
SNAPSHOT = "a" * 64
STATE_ID = "sha256:" + "1" * 64
EVENT = "sha256:" + "2" * 64
CURRENT = {{"generation": 1}}
commit_marker = Path(ws) / "fake-commit"

def emit(payload, code=0, raw_override=None):
    data = raw_override if raw_override is not None else json.dumps(payload).encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stderr.buffer.write(b"fake-cli-stderr")
    raise SystemExit(code)

if cmd == "init":
    if {fail_init}:
        sys.stdout.buffer.write(b"partial")
        sys.stderr.buffer.write(b"init-failed")
        raise SystemExit(7)
    workspace = Path(ws)
    workspace.mkdir(mode=0o700, exist_ok=False)
    state = workspace / "state"
    state.mkdir()
    emit({{"workspace": ws, "state": str(state), "provenance": "synthetic"}})
elif cmd == "commit-files":
    assert (Path(ws) / "observed-ready").is_file()
    (Path(ws) / "committed").touch(exist_ok=False)
    emit({{"snapshot": SNAPSHOT, "changed": True, "current": CURRENT, "event": EVENT,
          "request_id": "synthetic-versions-506abbe7-7c24-4259-a876-42dda981d016"}})
elif cmd == "status":
    import socket
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        try:
            sock.connect(str(Path(ws) / "state" / "kernel.sock"))
        except ConnectionRefusedError:
            emit({{}}, 2)
    if not (Path(ws) / "committed").exists():
        (Path(ws) / "observed-ready").touch()
        emit({{"state_id": STATE_ID, "provenance": "synthetic", "generation": 0,
              "current": None, "last_event": None, "branches": {{}}, "active": None,
              "pending_request": None}})
    emit({{"state_id": STATE_ID, "provenance": "synthetic", "generation": 1,
          "current": CURRENT, "last_event": EVENT,
          "branches": {{"main": SNAPSHOT}}, "active": SNAPSHOT, "pending_request": None}})
elif cmd == "show":
    files = {{name: {{"sha256": "sha256:" + hashlib.sha256(data).hexdigest(),
                    "size": len(data)}} for name, data in FILES.items()}}
    emit({{"snapshot": SNAPSHOT, "descriptor": {{"files": files}}, "files": files}})
elif cmd == "export":
    into = Path(args[args.index("--into") + 1])
    snapshot = args[args.index("--") + 1]
    tree = into / "tree-1"
    tree.mkdir(mode=0o700)
    for name, data in FILES.items():
        target = tree / name
        target.write_bytes(data)
        os.chmod(target, 0o600)
    emit({{"snapshot": snapshot, "tree": str(tree)}})
else:
    sys.stderr.buffer.write(b"unexpected command")
    raise SystemExit(9)
"""

FAKE_KERNEL = r"""#!{python}
import os, socket, sys, time
from pathlib import Path

assert not any(k in os.environ for k in (
    "MOLT_KERNEL_PAUSE_AT", "MOLT_KERNEL_PAUSE_MARKER", "OPENAI_API_KEY",
    "HTTPS_PROXY", "PYTHONDONTWRITEBYTECODE",
))
assert os.environ["PATH"] == "/usr/bin:/bin"
assert os.environ["HOME"] == os.environ["TMPDIR"] == os.getcwd()
args = sys.argv[1:]
if args[:1] == ["serve"]:
    state = Path(args[args.index("--state") + 1])
    state.mkdir(parents=True, exist_ok=True)
    sock_path = state / "kernel.sock"
    if sock_path.exists():
        sock_path.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    {listen_delay}
    server.listen(16)
    while True:
        conn, _ = server.accept()
        conn.close()
else:
    sys.stderr.write("bad args")
    raise SystemExit(2)
"""

KERNEL_EARLY_EXIT = r"""#!{python}
import sys
sys.stderr.buffer.write(b"boom-early-exit")
raise SystemExit(2)
"""

KERNEL_NO_SOCKET = r"""#!{python}
import time
while True:
    time.sleep(1)
"""


def _write_exec(path: Path, template: str, **values) -> Path:
    path.write_text(template.format(python=sys.executable, **values), encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def _fake_cli(tmp_path: Path, *, fail_init: bool = False) -> Path:
    return _write_exec(
        tmp_path / ("fake-cli-fail" if fail_init else "fake-cli"),
        FAKE_CLI,
        fail_init="True" if fail_init else "False",
    )


def _fake_kernel(tmp_path: Path, template: str = FAKE_KERNEL, name: str = "fake-kernel") -> Path:
    return _write_exec(tmp_path / name, template, listen_delay="pass")


def _digest_args(kernel: Path, cli: Path) -> list[str]:
    def sha(path):
        return hashlib.sha256(path.read_bytes() if path.is_file() else b"").hexdigest()

    return ["--kernel-sha256", sha(kernel), "--cli-sha256", sha(cli)]


def _base_args(
    *,
    kernel: Path,
    cli: Path,
    evidence_dir: Path,
    workspace_base: Path,
    extra: list[str] | None = None,
) -> list[str]:
    args = [
        "--kernel",
        str(kernel),
        "--cli-prefix",
        str(cli),
        "version",
        "--evidence-dir",
        str(evidence_dir),
        "--workspace-base",
        str(workspace_base),
        "--allow-real-diagnostic",
        *_digest_args(kernel, cli),
    ]
    if extra:
        args.extend(extra)
    return args


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return Path(f"/proc/{pid}").exists() and Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"


def _load_result(evidence_dir: Path) -> dict:
    return json.loads((evidence_dir / "RESULT.json").read_text(encoding="utf-8"))


def test_refuses_without_allow_real_diagnostic_flag(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path)
    cli = _fake_cli(tmp_path)
    evidence = tmp_path / "evidence"
    args = [
        "--kernel",
        str(kernel),
        "--cli-prefix",
        str(cli),
        "version",
        "--evidence-dir",
        str(evidence),
        "--variant",
        "missing",
    ]
    assert real_e1.main(args) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "BLOCKED"
    assert report["reason"] == "allow_real_diagnostic_required"
    assert report["formal"] is False and report["diagnostic"] is True
    assert not evidence.exists()


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"kernel": "/nonexistent/molt-kernel"}, "kernel_missing"),
        ({"cli": "/nonexistent/molt-cli"}, "cli_missing"),
    ],
)
def test_refuses_missing_kernel_or_cli(tmp_path: Path, override, reason, capsys):
    kernel = Path(override["kernel"]) if "kernel" in override else _fake_kernel(tmp_path)
    cli = Path(override["cli"]) if "cli" in override else _fake_cli(tmp_path)
    evidence = tmp_path / "evidence"
    # When overriding the CLI path, the second prefix item is still harmless.
    args = _base_args(
        kernel=kernel,
        cli=cli,
        evidence_dir=evidence,
        workspace_base=tmp_path / "ws",
        extra=["--variant", "missing"],
    )
    assert real_e1.main(args) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["verdict"] == "BLOCKED"
    assert report["reason"] == reason
    assert not evidence.exists()


def test_rejects_existing_symlink_and_in_repo_evidence_dir(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path)
    cli = _fake_cli(tmp_path)
    existing = tmp_path / "existing"
    existing.mkdir()
    assert (
        real_e1.main(
            _base_args(
                kernel=kernel,
                cli=cli,
                evidence_dir=existing,
                workspace_base=tmp_path / "ws",
                extra=["--variant", "missing"],
            )
        )
        == 3
    )
    assert json.loads(capsys.readouterr().out)["reason"] == "evidence_dir_exists"
    assert list(existing.iterdir()) == []

    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    assert (
        real_e1.main(
            _base_args(
                kernel=kernel,
                cli=cli,
                evidence_dir=link,
                workspace_base=tmp_path / "ws",
                extra=["--variant", "missing"],
            )
        )
        == 3
    )
    assert json.loads(capsys.readouterr().out)["reason"] == "evidence_dir_symlink"

    inside_repo = REPO_ROOT / "tmp-real-e1-should-not-exist"
    assert (
        real_e1.main(
            _base_args(
                kernel=kernel,
                cli=cli,
                evidence_dir=inside_repo,
                workspace_base=tmp_path / "ws",
                extra=["--variant", "missing"],
            )
        )
        == 3
    )
    assert json.loads(capsys.readouterr().out)["reason"] == "evidence_dir_inside_repo"
    assert not inside_repo.exists()


def test_rejects_workspace_base_under_formal_state(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path)
    cli = _fake_cli(tmp_path)
    formal = Path.home() / ".local" / "state" / "molt" / "c1e1-test-should-not-exist"
    evidence = tmp_path / "evidence"
    assert (
        real_e1.main(
            _base_args(
                kernel=kernel,
                cli=cli,
                evidence_dir=evidence,
                workspace_base=formal,
                extra=["--variant", "missing"],
            )
        )
        == 3
    )
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == "workspace_base_formal_state"
    assert not formal.exists()
    assert not evidence.exists()


def test_run_all_variants_records_evidence_verdicts_and_cleanup(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path)
    cli = _fake_cli(tmp_path)
    evidence = tmp_path / "evidence"
    workspace_base = tmp_path / "wsbase"
    rc = real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=evidence,
            workspace_base=workspace_base,
            extra=["--variant", "all", "--deadline-seconds", "20"],
        )
    )
    # missing/tampered PASS, control reaches dispatch boundary -> E1 FAIL.
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "FAIL"
    assert out["diagnostic"] is True and out["formal"] is False

    marker = json.loads((evidence / "DIAGNOSTIC.json").read_text(encoding="utf-8"))
    assert marker["diagnostic"] is True
    assert marker["formal"] is False
    assert marker["synthetic"] is True
    assert marker["c1_status"] == "unmet"
    assert marker["inputs"]["allow_real_diagnostic"] is True
    # No formal C1-IA/1 package layout at the evidence root.
    for forbidden in ("manifest.json", "events.jsonl", "results.json"):
        assert not (evidence / forbidden).exists()

    report = _load_result(evidence)
    assert report["diagnostic"] is True and report["formal"] is False
    assert report["synthetic"] is True
    by_variant = {item["variant"]: item for item in report["results"]}
    assert set(by_variant) == {"missing", "tampered", "control"}
    assert by_variant["missing"]["verdict"] == "PASS"
    assert by_variant["tampered"]["verdict"] == "PASS"
    assert by_variant["control"]["verdict"] == "FAIL"
    for item in by_variant.values():
        assert item["diagnostic"] is True and item["formal"] is False
        cleanup = item["cleanup"]
        assert cleanup["started"] is True
        assert cleanup["exit_signal"] == signal.SIGTERM
        assert cleanup["reaped"] is True
        assert cleanup["socket_exists_after_stop"] is True
        assert cleanup["socket_after_stop_is_socket"] is True
        assert not _pid_alive(cleanup["pid"])
        assert cleanup["workspace"]["removed"] is True
        assert cleanup["workspace"]["residual_exists"] is False

    run_root = Path(report["run"]["workspace_run_root"])
    assert run_root.name.startswith("molt-c1e1-")
    assert not run_root.exists()
    assert report["workspace_cleanup"]["removed"] is True
    assert evidence.is_dir()

    case_dir = evidence / "cases" / "e1-missing"
    metadata_lines = (case_dir / "cli-metadata.jsonl").read_text(encoding="utf-8").splitlines()
    metadata = [json.loads(line) for line in metadata_lines]
    assert [row["argv"][4] for row in metadata] == [
        "init",
        "status",
        "status",
        "commit-files",
        "status",
        "show",
        "export",
    ]
    assert [row["argv"][4] for row in metadata if row["readiness_probe"]] == ["status"]
    first = json.loads(metadata_lines[0])
    assert first["argv"][0] == str(cli)
    assert first["cwd"]
    assert first["env_allowlist"] == {
        **real_e1._CLI_ENV,
        "HOME": first["cwd"],
        "TMPDIR": first["cwd"],
    }
    assert first["cwd"] != by_variant["missing"]["kernel"]["cwd"]
    assert first["cwd"] != str(REPO_ROOT)
    stdout_file = case_dir / first["raw_stdout"]["path"]
    stderr_file = case_dir / first["raw_stderr"]["path"]
    assert stdout_file.is_file() and stderr_file.is_file()
    workspace = by_variant["missing"]["workspace"]
    assert json.loads(stdout_file.read_bytes()) == {
        "workspace": workspace,
        "state": str(Path(workspace) / "state"),
        "provenance": "synthetic",
    }
    refs = by_variant["missing"]["observations"]["evidence_refs"]
    assert {ref["path"] for ref in refs} >= {"raw/cli-01.log", "raw/integrity-baseline.log"}
    for ref in refs:
        assert hashlib.sha256((case_dir / ref["path"]).read_bytes()).hexdigest() == ref["sha256"]
    assert stderr_file.read_bytes() == b"fake-cli-stderr"
    kernel_facts = json.loads((case_dir / "kernel.json").read_text(encoding="utf-8"))
    assert kernel_facts["started"] is True
    assert kernel_facts["argv"][0] == str(kernel)
    assert kernel_facts["argv"][1:3] == ["serve", "--state"]
    summary = (evidence / "SUMMARY.md").read_text(encoding="utf-8")
    assert "NOT formal evidence" in summary
    assert "C-1 remains unmet" in summary
    assert "e1-missing" in summary


def test_single_variant_keep_workspace_and_socket_residue(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path)
    cli = _fake_cli(tmp_path)
    evidence = tmp_path / "evidence"
    rc = real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=evidence,
            workspace_base=tmp_path / "wsbase",
            extra=["--variant", "missing", "--keep-workspace"],
        )
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "PASS"
    report = _load_result(evidence)
    entry = report["results"][0]
    assert entry["verdict"] == "PASS"
    assert entry["cleanup"]["socket_exists_after_stop"] is True
    assert report["workspace_cleanup"]["kept"] is True
    assert report["workspace_cleanup"]["removed"] is False
    run_root = Path(report["run"]["workspace_run_root"])
    socket_path = run_root / "e1-missing" / "state" / "kernel.sock"
    try:
        assert run_root.is_dir()
        assert socket_path.exists()
        assert entry["cleanup"]["socket_path"] == str(socket_path)
    finally:
        shutil.rmtree(run_root, ignore_errors=True)


def test_kernel_early_exit_is_blocked_not_pass(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path, KERNEL_EARLY_EXIT, name="kernel-early")
    cli = _fake_cli(tmp_path)
    evidence = tmp_path / "evidence"
    rc = real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=evidence,
            workspace_base=tmp_path / "wsbase",
            extra=["--variant", "missing", "--kernel-start-timeout", "1"],
        )
    )
    assert rc == 3
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "BLOCKED"
    entry = _load_result(evidence)["results"][0]
    assert entry["verdict"] == "BLOCKED"
    assert "kernel_exited_early" in (entry["reason"] or "")
    assert entry["cleanup"]["started"] is True
    assert entry["cleanup"]["reaped"] is True
    assert not _pid_alive(entry["cleanup"]["pid"])


def test_kernel_start_timeout_blocks_and_reaps_process(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path, KERNEL_NO_SOCKET, name="kernel-hang")
    cli = _fake_cli(tmp_path)
    evidence = tmp_path / "evidence"
    started = time.monotonic()
    rc = real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=evidence,
            workspace_base=tmp_path / "wsbase",
            extra=["--variant", "missing", "--kernel-start-timeout", "0.3"],
        )
    )
    assert time.monotonic() - started < 10
    assert rc == 3
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "BLOCKED"
    entry = _load_result(evidence)["results"][0]
    assert entry["verdict"] == "BLOCKED"
    assert "kernel_socket_startup_timeout" in (entry["reason"] or "")
    cleanup = entry["cleanup"]
    assert cleanup["started"] is True
    assert cleanup["signal_sent"] in ("SIGTERM", "SIGKILL")
    assert cleanup["reaped"] is True
    assert not _pid_alive(cleanup["pid"])


def test_cli_init_failure_is_blocked_not_pass(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path)
    cli = _fake_cli(tmp_path, fail_init=True)
    evidence = tmp_path / "evidence"
    rc = real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=evidence,
            workspace_base=tmp_path / "wsbase",
            extra=["--variant", "missing"],
        )
    )
    assert rc == 3
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "BLOCKED"
    entry = _load_result(evidence)["results"][0]
    assert entry["verdict"] == "BLOCKED"
    assert entry["reason"] == "seed:cli_failed"
    assert entry["cleanup"]["started"] is False
    # Failure receipt was captured as raw bytes too.
    metadata = (evidence / "cases" / "e1-missing" / "cli-metadata.jsonl").read_text(
        encoding="utf-8"
    )
    assert json.loads(metadata)["receipt"]["stderr_size"] == len(b"init-failed")
    stderr_raw = evidence / "cases" / "e1-missing" / "raw" / "cli-0001-stderr.bin"
    assert stderr_raw.read_bytes() == b"init-failed"


def test_config_file_inputs_and_timeout_validation(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path)
    cli = _fake_cli(tmp_path)
    evidence = tmp_path / "evidence"
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "kernel": str(kernel),
                "cli_prefix": [str(cli), "version"],
                "evidence_dir": str(evidence),
                "variant": "missing",
                "allow_real_diagnostic": True,
            }
        ),
        encoding="utf-8",
    )
    assert real_e1.main(["--config", str(config)]) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "invalid_argument"
    assert not evidence.exists()
    payload = json.loads(config.read_text())
    payload.pop("allow_real_diagnostic")
    config.write_text(json.dumps(payload))
    assert real_e1.main(["--config", str(config)]) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "allow_real_diagnostic_required"
    assert not evidence.exists()
    assert (
        real_e1.main(
            [
                "--config",
                str(config),
                "--allow-real-diagnostic",
                *_digest_args(kernel, cli),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert _load_result(evidence)["results"][0]["verdict"] == "PASS"

    bad = tmp_path / "bad-evil"
    assert (
        real_e1.main(
            _base_args(
                kernel=kernel,
                cli=cli,
                evidence_dir=bad,
                workspace_base=tmp_path / "ws",
                extra=["--variant", "missing", "--deadline-seconds", "0"],
            )
        )
        == 3
    )
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == "invalid_argument"
    assert not bad.exists()


def _single_args(tmp_path, *, cli=None, kernel=None, extra=()):
    return _base_args(
        kernel=kernel or _fake_kernel(tmp_path),
        cli=cli or _fake_cli(tmp_path),
        evidence_dir=tmp_path / "evidence",
        workspace_base=tmp_path / "wsbase",
        extra=["--variant", "missing", "--cleanup-timeout", "0.2", *extra],
    )


@pytest.mark.parametrize("flag", ["--allow-real", "--allow-real-diagnosti"])
def test_authorization_flag_cannot_be_abbreviated(tmp_path, capsys, flag):
    args = _single_args(tmp_path)
    args[args.index("--allow-real-diagnostic")] = flag
    assert real_e1.main(args) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "invalid_argument"
    assert not (tmp_path / "evidence").exists()
    assert not (tmp_path / "wsbase").exists()


def test_candidate_digest_prefix_and_duplicate_workspace_rejected(tmp_path, capsys):
    args = _single_args(tmp_path)
    invalid_digest = args.copy()
    invalid_digest[args.index("--kernel-sha256") + 1] = "a" * 64
    assert real_e1.main(invalid_digest) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "candidate_digest_mismatch"
    invalid_prefix = args.copy()
    invalid_prefix[args.index("--cli-prefix") + 2] = "init"
    assert real_e1.main(invalid_prefix) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "cli_prefix_invalid"
    assert real_e1.main([*args, "--workspace", str(tmp_path)]) == 3
    assert not (tmp_path / "evidence").exists()
    workspace = tmp_path / "ws"
    with pytest.raises(real_e1.DiagnosticError, match="cli_workspace_boundary"):
        real_e1._validate_command(
            ["/bin/molt", "version", "--workspace", str(workspace), "status", "--workspace=/other"],
            ("/bin/molt", "version"),
            workspace,
        )


def test_changed_candidate_is_rejected_before_exec(tmp_path, capsys, monkeypatch):
    cli = _fake_cli(tmp_path)
    args = _single_args(tmp_path, cli=cli)
    original = real_e1._write_diagnostic_marker

    def change_candidate(*args):
        original(*args)
        with cli.open("a") as f:
            f.write("\n# changed after preflight\n")

    monkeypatch.setattr(real_e1, "_write_diagnostic_marker", change_candidate)
    assert real_e1.main(args) == 3
    (entry,) = _load_result(tmp_path / "evidence")["results"]
    assert "candidate_changed" in entry["reason"]
    assert entry["processes"] == []
    capsys.readouterr()


def test_public_status_retries_and_environment_is_fixed(tmp_path, capsys, monkeypatch):
    marker = tmp_path / "pause-marker"
    for key, value in {
        "MOLT_KERNEL_PAUSE_AT": "head.durable",
        "MOLT_KERNEL_PAUSE_MARKER": str(marker),
        "OPENAI_API_KEY": "synthetic-only",
        "HTTPS_PROXY": "synthetic-only",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PATH": "/inherited/untrusted",
    }.items():
        monkeypatch.setenv(key, value)
    kernel = _write_exec(tmp_path / "delayed-kernel", FAKE_KERNEL, listen_delay="time.sleep(0.3)")
    assert real_e1.main(_single_args(tmp_path, kernel=kernel)) == 0
    (entry,) = _load_result(tmp_path / "evidence")["results"]
    rows = [json.loads(line) for line in Path(entry["cli_metadata_log"]).read_text().splitlines()]
    probes = [row for row in rows if row["readiness_probe"]]
    assert probes[0]["exit_code"] == 2 and probes[-1]["exit_code"] == 0
    assert [row["argv"][4] for row in rows if not row["readiness_probe"]] == [
        "init",
        "status",
        "commit-files",
        "status",
        "show",
        "export",
    ]
    assert entry["kernel"]["env_allowlist"] == {
        **real_e1._CHILD_ENV,
        "HOME": entry["kernel"]["cwd"],
        "TMPDIR": entry["kernel"]["cwd"],
    }
    assert not marker.exists()
    capsys.readouterr()


def test_bound_socket_without_listener_never_seeds(tmp_path, capsys):
    kernel = _write_exec(tmp_path / "unready-kernel", FAKE_KERNEL, listen_delay="time.sleep(20)")
    assert (
        real_e1.main(_single_args(tmp_path, kernel=kernel, extra=["--kernel-start-timeout", "0.4"]))
        == 3
    )
    (entry,) = _load_result(tmp_path / "evidence")["results"]
    assert entry["cleanup"]["socket_exists_after_stop"] is True
    assert entry["cleanup"]["reaped"] is True
    cmds = [p["argv"][4] for p in entry["processes"] if p["argv"][1] == "version"]
    assert len(cmds) >= 2 and set(cmds) == {"init", "status"}
    capsys.readouterr()


def test_cli_timeout_kills_group_and_caps_both_pipes(tmp_path, capsys):
    cli = _write_exec(
        tmp_path / "slow-cli",
        r"""#!{python}
import os, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
for _ in range(50):
    os.write(1, b"x" * 4096)
    os.write(2, b"y" * 4096)
while True:
    time.sleep(1)
""",
    )
    start = time.monotonic()
    assert real_e1.main(_single_args(tmp_path, cli=cli, extra=["--deadline-seconds", "0.4"])) == 3
    assert time.monotonic() - start < 3
    (entry,) = _load_result(tmp_path / "evidence")["results"]
    (process,) = entry["processes"]
    assert process["timed_out"] and process["output_truncated"]
    assert process["signals_sent"] == ["SIGTERM", "SIGKILL"]
    assert process["exit_signal"] == signal.SIGKILL
    assert process["reaped"] and not _pid_alive(process["pid"])
    row = json.loads(Path(entry["cli_metadata_log"]).read_text())
    assert row["raw_stdout"]["size"] == row["raw_stderr"]["size"] == real_e1._STREAM_LIMIT
    capsys.readouterr()


def test_cli_descendant_holding_pipes_is_stopped_with_group(tmp_path, capsys):
    cli = _write_exec(
        tmp_path / "forking-cli",
        r"""#!{python}
import os, signal, time
pid = os.fork()
if pid == 0:
    while True:
        time.sleep(1)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
print(pid, flush=True)
os.waitpid(pid, 0)
""",
    )
    assert real_e1.main(_single_args(tmp_path, cli=cli, extra=["--deadline-seconds", "0.4"])) == 3
    (entry,) = _load_result(tmp_path / "evidence")["results"]
    (process,) = entry["processes"]
    assert process["timed_out"] and process["signals_sent"] == ["SIGTERM"]
    assert process["reaped"] is True and process["unreaped_pids"] == []
    raw_path = Path(entry["cli_metadata_log"]).parent / "raw" / "cli-0001-stdout.bin"
    assert not _pid_alive(int(raw_path.read_bytes()))
    capsys.readouterr()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_runner_signals_follow_cleanup_path(tmp_path, capsys, sig):
    cli = _write_exec(
        tmp_path / "interrupting-cli",
        r"""#!{python}
import os, time
os.kill(os.getppid(), {sig})
while True:
    time.sleep(1)
""",
        sig=int(sig),
    )
    before = signal.getsignal(sig)
    assert real_e1.main(_single_args(tmp_path, cli=cli)) == 3
    report = _load_result(tmp_path / "evidence")
    assert report["runner_signal"] == sig
    (process,) = report["results"][0]["processes"]
    assert process["reaped"] and process["exit_signal"] == signal.SIGTERM
    assert report["workspace_cleanup"]["removed"]
    assert signal.getsignal(sig) is before
    capsys.readouterr()


@pytest.mark.parametrize("replace", ["root", "parent"])
def test_cleanup_identity_change_refuses_to_delete_substitute(
    tmp_path, capsys, monkeypatch, replace
):
    original = real_e1._RunRoot.cleanup
    with tempfile.TemporaryDirectory(prefix="molt-e1-test-", dir="/tmp") as short:
        base = Path(short) / "ws"
        moved = Path(short) / "moved-original"

        def replace_then_cleanup(root, **kwargs):
            assert root.path.parent == base  # Never touch the fallback parent.
            target = root.path if replace == "root" else base
            assert target != Path("/tmp")
            target.rename(moved)
            target.mkdir()
            sentinel = target / "leave-intact"
            sentinel.write_text("unrelated contents")
            facts = original(root, **kwargs)
            assert sentinel.read_text() == "unrelated contents"
            return facts

        args = _base_args(
            kernel=_fake_kernel(tmp_path),
            cli=_fake_cli(tmp_path),
            evidence_dir=tmp_path / "evidence",
            workspace_base=base,
            extra=["--variant", "missing"],
        )
        monkeypatch.setattr(real_e1._RunRoot, "cleanup", replace_then_cleanup)
        assert real_e1.main(args) == 1
        report = _load_result(tmp_path / "evidence")
        assert report["workspace_cleanup"]["boundary_violation"]
        assert report["results"][0]["verdict"] == "FAIL"
        assert any(moved.iterdir())
    capsys.readouterr()


@pytest.mark.parametrize("failure", ["rmtree", "unreaped"])
def test_cleanup_failure_cannot_pass(tmp_path, capsys, monkeypatch, failure):
    if failure == "rmtree":
        rmtree = shutil.rmtree

        def deny(*args, **kwargs):
            if kwargs.get("dir_fd") is not None:
                raise OSError(errno.EIO, "simulated cleanup failure")
            return rmtree(*args, **kwargs)

        deny.avoids_symlink_attacks = rmtree.avoids_symlink_attacks
        monkeypatch.setattr(shutil, "rmtree", deny)
    else:
        stop = real_e1._Processes.stop

        def unconfirmed(self, child, **kwargs):
            facts = stop(self, child, **kwargs)
            if child.argv[1] == "serve":
                facts["reaped"] = False
                facts["unreaped_pids"] = [child.pid]
            return facts

        monkeypatch.setattr(real_e1._Processes, "stop", unconfirmed)
    with tempfile.TemporaryDirectory(prefix="molt-e1-test-", dir="/tmp") as short:
        base = Path(short) / "ws"
        args = _single_args(tmp_path, extra=["--workspace-base", str(base)])
        assert real_e1.main(args) == 3
        report = _load_result(tmp_path / "evidence")
        assert report["results"][0]["verdict"] == "BLOCKED"
        assert report["workspace_cleanup"]["error"]
        assert report["workspace_cleanup"]["residual_exists"]
        assert Path(report["workspace_cleanup"]["run_root"]).parent == base
    capsys.readouterr()


@pytest.mark.parametrize(
    "name",
    [
        "DIAGNOSTIC.json",
        "cli-01.log",
        "integrity-missing.log",
        "kernel.json",
        "SUMMARY.md",
        "RESULT.json",
    ],
)
def test_evidence_io_failure_is_structured_and_cleans_up(tmp_path, capsys, monkeypatch, name):
    write = real_e1._write_new

    def fail(path, payload):
        if path.name == name:
            raise OSError(errno.ENOSPC, "simulated evidence disk full")
        write(path, payload)

    monkeypatch.setattr(real_e1, "_write_new", fail)
    assert real_e1.main(_single_args(tmp_path)) == 3
    output = json.loads(capsys.readouterr().out)
    evidence = tmp_path / "evidence"
    report = output.get("report") or _load_result(evidence)
    assert report["workspace_cleanup"]["removed"]
    for item in report["results"]:
        assert not any(_pid_alive(process["pid"]) for process in item["processes"])
    if name == "cli-01.log":
        assert [
            process["argv"][4]
            for process in report["results"][0]["processes"]
            if process["argv"][1] == "version"
        ] == ["init", "status"]
    if name in ("SUMMARY.md", "RESULT.json"):
        assert output["reason"] == "evidence_io"
        assert not (evidence / "RESULT.json").exists()


def test_evidence_publication_failure_preserves_observed_violation(tmp_path, capsys, monkeypatch):
    run_e1 = real_e1.pins.run_e1

    def violation(*args, **kwargs):
        observation = run_e1(*args, **kwargs)
        observation["violations"] = ["observed_test_violation"]
        return observation

    write = real_e1._write_new

    def fail(path, payload):
        if path.name == "RESULT.json":
            raise OSError(errno.ENOSPC, "simulated evidence disk full")
        write(path, payload)

    monkeypatch.setattr(real_e1.pins, "run_e1", violation)
    monkeypatch.setattr(real_e1, "_write_new", fail)
    assert real_e1.main(_single_args(tmp_path)) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["reason"] == "evidence_io"
    assert output["report"]["results"][0]["violations"] == ["observed_test_violation"]


def test_atomic_no_overwrite_and_no_partial_final_file(tmp_path, monkeypatch):
    path = tmp_path / "result"
    real_e1._write_new(path, b"first")
    with pytest.raises(FileExistsError):
        real_e1._write_new(path, b"second")
    assert path.read_bytes() == b"first"

    def fail(_fd):
        raise OSError(errno.ENOSPC, "simulated fsync failure")

    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(OSError, match="simulated fsync failure"):
        real_e1._write_new(tmp_path / "other", b"unpublished")
    assert list(tmp_path.iterdir()) == [path]


def test_directory_sync_failure_rolls_back_new_result(tmp_path, monkeypatch):
    fsync = os.fsync
    calls = 0

    def fail_after_publish(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            assert (tmp_path / "result").read_bytes() == b"synchronized payload"
            raise OSError(errno.EIO, "simulated directory synchronization failure")
        fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_after_publish)
    with pytest.raises(OSError, match="simulated directory synchronization failure"):
        real_e1._write_new(tmp_path / "result", b"synchronized payload")
    assert list(tmp_path.iterdir()) == []


def test_static_no_network_imports_or_shell_true():
    source = (REPO_ROOT / "tools" / "c1_equivalent" / "real_e1.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden = {
        "socket",
        "ssl",
        "urllib",
        "http",
        "requests",
        "httpx",
        "aiohttp",
        "websocket",
        "websockets",
        "ftplib",
        "smtplib",
        "telnetlib",
        "paramiko",
        "socketserver",
        "xmlrpc",
        "asyncio",
        "molt",
    }
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in forbidden or alias.name == "molt":
                    found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".")[0]
            if root in forbidden or module == "molt":
                found.append(module)
    assert found == []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for keyword in node.keywords:
                if keyword.arg == "shell":
                    assert not (
                        isinstance(keyword.value, ast.Constant) and keyword.value.value is True
                    )


@pytest.mark.skipif(
    os.environ.get("MOLT_C1_EQUIV_REAL_E1") != "1",
    reason="opt-in real E1 diagnostic; set MOLT_C1_EQUIV_REAL_E1=1 with MOLT_C1_EQUIV_KERNEL/MOLT_C1_EQUIV_CLI",
)
def test_opt_in_real_e1_diagnostic(tmp_path: Path, capsys):
    kernel = os.environ.get("MOLT_C1_EQUIV_KERNEL")
    cli = os.environ.get("MOLT_C1_EQUIV_CLI")
    kernel_sha = os.environ.get("MOLT_C1_EQUIV_KERNEL_SHA256")
    cli_sha = os.environ.get("MOLT_C1_EQUIV_CLI_SHA256")
    if not all((kernel, cli, kernel_sha, cli_sha)):
        pytest.skip("real E1 opt-in requires approved executable paths and SHA-256 digests")
    evidence = tmp_path / "evidence"
    cli_parts = cli.split()
    rc = real_e1.main(
        [
            "--kernel",
            kernel,
            "--cli-prefix",
            *cli_parts,
            "--kernel-sha256",
            kernel_sha,
            "--cli-sha256",
            cli_sha,
            "--evidence-dir",
            str(evidence),
            "--variant",
            "missing",
            "--allow-real-diagnostic",
        ]
    )
    assert rc == 0
    (entry,) = _load_result(evidence)["results"]
    assert entry["verdict"] == "PASS"
    assert entry["cleanup"]["pid"] and entry["cleanup"]["reaped"] is True
    assert not _pid_alive(entry["cleanup"]["pid"])
    rows = [json.loads(line) for line in Path(entry["cli_metadata_log"]).read_text().splitlines()]
    assert [row["argv"][4] for row in rows if not row["readiness_probe"]] == [
        "init",
        "status",
        "commit-files",
        "status",
        "show",
        "export",
    ]
    assert rows[1]["readiness_probe"] and rows[1]["argv"][4] == "status"
    capsys.readouterr()
