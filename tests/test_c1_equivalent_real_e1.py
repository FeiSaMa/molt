"""Offline tests for the repeatable real E1 diagnostic runner.

Everything here uses temporary fake kernel/CLI executables under ``tmp_path``
or the approved ``/tmp`` fallback; no real kernel, real CLI, harness, model or
network is used. Real execution is opt-in via ``MOLT_C1_EQUIV_REAL_E1=1``.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import signal
import sys
import time
from pathlib import Path

import pytest

from tools.c1_equivalent import real_e1

REPO_ROOT = Path(__file__).resolve().parents[1]

FAKE_CLI = r'''#!{python}
import hashlib, json, os, sys
from pathlib import Path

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
    emit({{"workspace": ws, "state": str(Path(ws) / "state"), "provenance": "synthetic"}})
elif cmd == "commit-files":
    commit_marker.touch(exist_ok=False)
    emit({{"snapshot": SNAPSHOT, "changed": True, "current": CURRENT, "event": EVENT,
          "request_id": "synthetic-versions-506abbe7-7c24-4259-a876-42dda981d016"}})
elif cmd == "status":
    committed = commit_marker.exists()
    emit({{"state_id": STATE_ID, "provenance": "synthetic", "generation": int(committed),
          "current": CURRENT if committed else None, "last_event": EVENT if committed else None,
          "branches": {{"main": SNAPSHOT}} if committed else {{}},
          "active": SNAPSHOT if committed else None, "pending_request": None}})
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
'''

FAKE_KERNEL = r'''#!{python}
import os, socket, sys, time
from pathlib import Path

args = sys.argv[1:]
if args[:1] == ["serve"]:
    state = Path(args[args.index("--state") + 1])
    state.mkdir(parents=True, exist_ok=True)
    sock_path = state / "kernel.sock"
    if sock_path.exists():
        sock_path.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen(4)
    while True:
        time.sleep(1)
else:
    sys.stderr.write("bad args")
    raise SystemExit(2)
'''

KERNEL_EARLY_EXIT = r'''#!{python}
import sys
sys.stderr.buffer.write(b"boom-early-exit")
raise SystemExit(2)
'''

KERNEL_NO_SOCKET = r'''#!{python}
import time
while True:
    time.sleep(1)
'''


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
    return _write_exec(tmp_path / name, template)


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
    assert real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=existing,
            workspace_base=tmp_path / "ws",
            extra=["--variant", "missing"],
        )
    ) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "evidence_dir_exists"
    assert list(existing.iterdir()) == []

    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    assert real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=link,
            workspace_base=tmp_path / "ws",
            extra=["--variant", "missing"],
        )
    ) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "evidence_dir_symlink"

    inside_repo = REPO_ROOT / "tmp-real-e1-should-not-exist"
    assert real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=inside_repo,
            workspace_base=tmp_path / "ws",
            extra=["--variant", "missing"],
        )
    ) == 3
    assert json.loads(capsys.readouterr().out)["reason"] == "evidence_dir_inside_repo"
    assert not inside_repo.exists()


def test_rejects_workspace_base_under_formal_state(tmp_path: Path, capsys):
    kernel = _fake_kernel(tmp_path)
    cli = _fake_cli(tmp_path)
    formal = Path.home() / ".local" / "state" / "molt" / "c1e1-test-should-not-exist"
    evidence = tmp_path / "evidence"
    assert real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=evidence,
            workspace_base=formal,
            extra=["--variant", "missing"],
        )
    ) == 3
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
    assert len(metadata_lines) == 6
    first = json.loads(metadata_lines[0])
    assert first["argv"][0] == str(cli)
    assert first["cwd"]
    assert set(first["env_allowlist"]) <= {"PATH", "LANG", "LC_ALL"}
    stdout_file = case_dir / first["raw_stdout"]["path"]
    stderr_file = case_dir / first["raw_stderr"]["path"]
    assert stdout_file.is_file() and stderr_file.is_file()
    workspace = by_variant["missing"]["workspace"]
    assert json.loads(stdout_file.read_bytes()) == {
        "workspace": workspace,
        "state": str(Path(workspace) / "state"),
        "provenance": "synthetic",
    }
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
    assert "init-failed" not in metadata  # raw bytes live in raw files, not metadata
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
    assert real_e1.main(["--config", str(config)]) == 0
    capsys.readouterr()
    assert _load_result(evidence)["results"][0]["verdict"] == "PASS"

    bad = tmp_path / "bad-evil"
    assert real_e1.main(
        _base_args(
            kernel=kernel,
            cli=cli,
            evidence_dir=bad,
            workspace_base=tmp_path / "ws",
            extra=["--variant", "missing", "--deadline-seconds", "0"],
        )
    ) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == "invalid_argument"
    assert not bad.exists()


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
    if not kernel or not cli:
        pytest.skip(
            "real E1 opt-in requires MOLT_C1_EQUIV_KERNEL and MOLT_C1_EQUIV_CLI env vars"
        )
    evidence = tmp_path / "evidence"
    cli_parts = cli.split()
    rc = real_e1.main(
        [
            "--kernel",
            kernel,
            "--cli-prefix",
            *cli_parts,
            "--evidence-dir",
            str(evidence),
            "--variant",
            "missing",
            "--allow-real-diagnostic",
        ]
    )
    assert rc in (0, 1, 3)
    assert (evidence / "RESULT.json").is_file()
    capsys.readouterr()
