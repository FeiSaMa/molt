#!/usr/bin/env python3
"""Run the reproducible TUI version-workspace acceptance matrix.

The runner builds a temporary fault-injection ``molt-kernel`` when needed,
creates a temporary synthetic workspace root, and invokes the ignored Rust
integration test ``crates/molt-tui/tests/tui_acceptance.rs`` against the real
``molt`` CLI and kernel. All temporary state is removed on success or failure.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MOLT = REPO_ROOT / ".venv" / "bin" / "molt"

# Independent of Rust registration so removing a scenario fails the gate.
EXPECTED_SCENARIOS = frozenset({
    "first_connect_status_handshake",
    "state_id_mismatch_rejected",
    "commit_files_tui_save",
    "fixed_reader",
    "file_recovery",
    "history_audit",
    "conflict_stale",
    "input_integrity_refusal",
    "state_permission_refusal",
    "export_permission_refusal",
    "audit_digest_fallback",
    "rollback_fixed_reads",
    "unknown_pending_precommit",
    "unknown_pending_postcommit",
})


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--molt-bin",
        type=Path,
        default=Path(os.environ.get("MOLT_BIN") or DEFAULT_MOLT),
        help="real molt CLI executable (default: repo .venv/bin/molt)",
    )
    parser.add_argument(
        "--kernel-bin",
        type=Path,
        help="kernel binary for normal scenarios (default: temp fault-injection build)",
    )
    parser.add_argument(
        "--fault-kernel-bin",
        type=Path,
        help="kernel binary built with --features fault-injection (default: temp build)",
    )
    return parser.parse_args(argv)


def is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def make_tree_writable(root: Path) -> None:
    for dirpath, _dirnames, filenames in os.walk(root):
        try:
            os.chmod(dirpath, 0o700)
        except OSError:
            pass
        for name in filenames:
            try:
                os.chmod(os.path.join(dirpath, name), 0o600)
            except OSError:
                pass


def stop_stale_kernels(root: Path) -> None:
    pid_file = root / "kernel.pids"
    if not pid_file.is_file():
        return
    try:
        lines = pid_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            pid = int(line.strip())
        except ValueError:
            continue
        if pid <= 1 or pid == os.getpid():
            continue
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            continue
        if str(root).encode() not in cmdline:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def cleanup(root: Path) -> list[str]:
    stop_stale_kernels(root)
    errors: list[str] = []
    if root.exists():
        make_tree_writable(root)
        try:
            shutil.rmtree(root)
        except OSError as exc:
            errors.append(f"remove {root}: {exc}")
    return errors


def build_fault_kernel(root: Path, env: dict[str, str]) -> tuple[Path | None, str | None]:
    target_dir = root / "target"
    command = [
        "cargo",
        "build",
        "--offline",
        "--locked",
        "-q",
        "-p",
        "molt-kernel",
        "--features",
        "fault-injection",
        "--target-dir",
        str(target_dir),
    ]
    print(f"build fault-injection kernel: {' '.join(command)}", flush=True)
    try:
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        return None, detail[-600:]
    kernel = target_dir / "debug" / "molt-kernel"
    if not is_executable(kernel):
        return None, f"build did not produce {kernel}"
    return kernel, None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    molt_bin = args.molt_bin.expanduser().resolve()
    if not is_executable(molt_bin):
        print(f"BLOCKED environment: molt CLI is not executable: {molt_bin}", flush=True)
        return 2

    root = Path(tempfile.mkdtemp(prefix="molt-tui-acc-", dir="/tmp"))
    tmp_dir = root / "tmp"
    tmp_dir.mkdir(mode=0o700)
    exit_code = 1
    try:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["MOLT_NO_TUI"] = "1"
        env["TMPDIR"] = str(tmp_dir)
        env["MOLT_ACCEPTANCE_TMP"] = str(root)
        env.pop("MOLT_KERNEL_PAUSE_AT", None)
        env.pop("MOLT_KERNEL_PAUSE_MARKER", None)

        version = subprocess.run(
            [str(molt_bin), "--version"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if version.returncode != 0:
            detail = (version.stderr or version.stdout).strip()
            print(f"BLOCKED environment: molt --version failed: {detail}", flush=True)
            return 2

        fault_kernel: Path | None = None
        if args.fault_kernel_bin is not None:
            fault_kernel = args.fault_kernel_bin.expanduser().resolve()
            if not is_executable(fault_kernel):
                print(
                    f"BLOCKED fault_kernel_bin: not executable: {fault_kernel}", flush=True
                )
                return 2
        else:
            fault_kernel, build_error = build_fault_kernel(root, env)
            if build_error is not None:
                print(f"BLOCKED fault_kernel_build: {build_error}", flush=True)

        normal_kernel: Path | None = None
        if args.kernel_bin is not None:
            normal_kernel = args.kernel_bin.expanduser().resolve()
            if not is_executable(normal_kernel):
                print(f"BLOCKED kernel_bin: not executable: {normal_kernel}", flush=True)
                return 2
        if normal_kernel is None:
            normal_kernel = fault_kernel
        if normal_kernel is None:
            fallback = REPO_ROOT / "target" / "debug" / "molt-kernel"
            if is_executable(fallback):
                normal_kernel = fallback
                print(f"using existing kernel for normal scenarios: {normal_kernel}", flush=True)
        if normal_kernel is None:
            print(
                "BLOCKED all: no usable molt-kernel (build failed and target/debug/molt-kernel is absent)",
                flush=True,
            )
            return 2

        env["MOLT_BIN"] = str(molt_bin)
        env["MOLT_KERNEL_BIN"] = str(normal_kernel)
        if fault_kernel is not None:
            env["MOLT_FAULT_KERNEL_BIN"] = str(fault_kernel)
        else:
            env.pop("MOLT_FAULT_KERNEL_BIN", None)

        print(f"temp root: {root}", flush=True)
        print(f"molt CLI: {molt_bin}", flush=True)
        print(f"kernel: {normal_kernel}", flush=True)
        print(f"fault kernel: {fault_kernel or 'unavailable'}", flush=True)

        command = [
            "cargo",
            "test",
            "--offline",
            "--locked",
            "-p",
            "molt-tui",
            "--test",
            "tui_acceptance",
            "--",
            "--ignored",
            "--nocapture",
            "--test-threads=1",
        ]
        process = subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        statuses: list[tuple[str, str]] = []
        try:
            assert process.stdout is not None
            for line in process.stdout:
                sys.stdout.write(line)
                sys.stdout.flush()
                match = re.search(r"(?:^|\s)(PASS|FAIL|BLOCKED) ([^:]+):", line)
                if match:
                    statuses.append((match.group(1), match.group(2)))
            cargo_code = process.wait()
        except KeyboardInterrupt:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            cargo_code = 130

        passed = sum(1 for status, _ in statuses if status == "PASS")
        failed = sum(1 for status, _ in statuses if status == "FAIL")
        blocked = sum(1 for status, _ in statuses if status == "BLOCKED")
        print(
            f"TUI acceptance summary: pass={passed} fail={failed} blocked={blocked}",
            flush=True,
        )
        counts = Counter(name for _, name in statuses)
        missing = EXPECTED_SCENARIOS - counts.keys()
        unknown = counts.keys() - EXPECTED_SCENARIOS
        duplicates = {name for name, count in counts.items() if count > 1}
        for issue, names in (("missing", missing), ("unknown", unknown), ("duplicate", duplicates)):
            if names:
                print(f"{issue} scenarios: {', '.join(sorted(names))}", flush=True)
        exit_code = cargo_code
        if missing or unknown or duplicates or failed or blocked:
            exit_code = cargo_code or 1
    finally:
        errors = cleanup(root)
        if errors:
            for error in errors:
                print(f"cleanup error: {error}", flush=True)
            if exit_code == 0:
                exit_code = 1
        elif not root.exists():
            print(f"cleanup: removed {root}", flush=True)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
