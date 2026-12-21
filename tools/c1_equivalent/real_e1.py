"""Repeatable real E1 diagnostic runner (offline-testable skeleton).

This module drives the *real* public version CLI and a fresh fault-injection
kernel binary to run the E1 ``missing``/``tampered``/``control`` diagnosis.
It is explicitly a **diagnostic**, not formal C-1 evidence:

- ``diagnostic=true``, ``formal=false``, ``synthetic=true`` (the business state
  is synthetic); it never writes a ``C1-IA/1`` evidence package layout and
  never bypasses ``formal_gate``;
- refused unless ``--allow-real-diagnostic`` is given, and refused when the
  kernel or CLI prefix is missing/non-executable;
- only the explicitly supplied kernel ``serve`` process is spawned (never
  ``shell=True``); it is always terminate -> wait -> kill reaped and the
  cleanup facts (including socket residue) are recorded;
- only paths created by this run are removed; the evidence directory and any
  pre-existing path are never deleted or overwritten.

CLI entry: ``python -m tools.c1_equivalent.real_e1 ...``.
``tools/c1_equivalent/run.py`` keeps its fixed ``BLOCKED`` exit semantics.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import orchestrator, pins
from .gate import EXIT

SCHEMA = "c1-e1-diagnostic/1"
VARIANTS = ("missing", "tampered", "control")
MAX_SOCKET_PATH_BYTES = 100
_REPO_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_KEYS = {
    "kernel",
    "cli_prefix",
    "evidence_dir",
    "workspace_base",
    "variant",
    "deadline_seconds",
    "kernel_start_timeout",
    "cleanup_timeout",
    "keep_workspace",
    "allow_real_diagnostic",
}


class DiagnosticError(Exception):
    """Rejected diagnostic configuration; maps to BLOCKED."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        return {"reason": self.reason, "detail": self.detail}


class KernelStartError(RuntimeError):
    """Kernel serve process failed to reach socket readiness."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _ensure_new_dir(path: Path, *, mode: int = 0o700) -> None:
    if path.is_symlink():
        raise DiagnosticError("evidence_dir_symlink", str(path))
    if os.path.lexists(path):
        raise DiagnosticError("evidence_dir_exists", str(path))
    try:
        path.mkdir(mode=mode)
    except OSError as exc:
        raise DiagnosticError("workspace_base_invalid", str(exc)) from exc
    os.chmod(path, mode)


def _write_new(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    if path.is_symlink():
        raise OSError(f"refusing symlink target: {path}")
    with open(path, "xb") as handle:
        handle.write(data)
    os.chmod(path, mode)


def _write_new_text(path: Path, text: str, *, mode: int = 0o600) -> None:
    _write_new(path, text.encode("utf-8"), mode=mode)


def _atomic_replace_new(path: Path, text: str) -> None:
    """Write a result file that must not pre-exist, then fsync it."""

    _write_new_text(path, text)
    with open(path, "rb") as handle:
        os.fsync(handle.fileno())


def _formal_state_roots() -> tuple[Path, ...]:
    home = Path.home()
    return (
        home / ".local" / "state" / "molt",
        home / ".local" / "share" / "molt",
        home / ".config" / "molt",
    )


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _validate_evidence_dir(raw: object) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise DiagnosticError("evidence_dir_required", "evidence directory required")
    path = Path(raw)
    if path.is_symlink():
        raise DiagnosticError("evidence_dir_symlink", str(path))
    if os.path.lexists(path):
        raise DiagnosticError("evidence_dir_exists", str(path))
    parent = path.parent
    try:
        resolved_parent = parent.resolve(strict=True)
    except OSError as exc:
        raise DiagnosticError("evidence_dir_required", f"parent: {exc}") from exc
    if not resolved_parent.is_dir():
        raise DiagnosticError("evidence_dir_required", f"parent not directory: {parent}")
    resolved = resolved_parent / path.name
    repo = _REPO_ROOT.resolve()
    if _inside(resolved, repo):
        raise DiagnosticError("evidence_dir_inside_repo", str(resolved))
    return resolved


def _validate_workspace_base(raw: object) -> Path | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise DiagnosticError("workspace_base_invalid", "empty workspace base")
    path = Path(raw)
    if path.is_symlink():
        raise DiagnosticError("workspace_base_invalid", "workspace base symlink")
    resolve_target = path.resolve() if path.exists() else path.parent.resolve() / path.name
    repo = _REPO_ROOT.resolve()
    if _inside(resolve_target, repo):
        raise DiagnosticError("workspace_base_inside_repo", str(resolve_target))
    for root in _formal_state_roots():
        try:
            resolved_root = root.resolve()
        except OSError:
            resolved_root = root
        if _inside(resolve_target, resolved_root) or resolve_target == resolved_root:
            raise DiagnosticError("workspace_base_formal_state", str(resolve_target))
    if path.exists():
        if not path.is_dir():
            raise DiagnosticError("workspace_base_invalid", "not a directory")
    else:
        try:
            path.mkdir(mode=0o700)
        except OSError as exc:
            raise DiagnosticError("workspace_base_invalid", str(exc)) from exc
    return path.resolve()


def _validate_kernel(raw: object) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise DiagnosticError("kernel_missing", "kernel path required")
    path = Path(raw)
    if not path.is_absolute():
        raise DiagnosticError("kernel_missing", "kernel path must be absolute")
    if not os.path.lexists(path):
        raise DiagnosticError("kernel_missing", str(path))
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        raise DiagnosticError("kernel_not_file", str(path))
    if not os.access(path, os.X_OK):
        raise DiagnosticError("kernel_not_executable", str(path))
    return path


def _validate_cli_prefix(raw: object) -> tuple[str, ...]:
    if isinstance(raw, (str, bytes)) or not isinstance(raw, list) or not raw:
        raise DiagnosticError("cli_missing", "CLI prefix must be a non-empty list")
    items: list[str] = []
    for index, item in enumerate(raw):
        if not isinstance(item, str) or not item or "\x00" in item:
            raise DiagnosticError("invalid_argument", f"cli_prefix[{index}] invalid")
        items.append(item)
    first = items[0]
    if os.sep in first:
        if not os.path.isabs(first):
            raise DiagnosticError("cli_missing", "executable path must be absolute")
        if not os.path.lexists(first):
            raise DiagnosticError("cli_missing", first)
        info = os.lstat(first)
        if not stat.S_ISREG(info.st_mode):
            raise DiagnosticError("cli_missing", f"not a regular file: {first}")
        if not os.access(first, os.X_OK):
            raise DiagnosticError("cli_not_executable", first)
    else:
        found = shutil.which(first)
        if found is None:
            raise DiagnosticError("cli_missing", first)
    return tuple(items)


def _positive_timeout(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DiagnosticError("invalid_argument", f"{label} must be a number")
    if not (value > 0) or value != value or value == float("inf"):
        raise DiagnosticError("invalid_argument", f"{label} must be positive finite")
    return float(value)


def _validate_variant(value: object) -> str:
    if not isinstance(value, str) or value not in (*VARIANTS, "all"):
        raise DiagnosticError("invalid_argument", f"unknown variant: {value!r}")
    return value


def _load_config(path_text: str | None) -> dict[str, Any]:
    if path_text is None:
        return {}
    path = Path(path_text)
    if not path.is_file() or path.is_symlink():
        raise DiagnosticError("invalid_argument", f"config unreadable: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DiagnosticError("invalid_argument", f"config parse: {exc}") from exc
    if not isinstance(data, dict):
        raise DiagnosticError("invalid_argument", "config must be a JSON object")
    unknown = sorted(set(data) - _CONFIG_KEYS)
    if unknown:
        raise DiagnosticError("invalid_argument", f"unknown config keys: {unknown}")
    return data


def _args_after_workspace(argv: list[str] | tuple[str, ...]) -> list[str]:
    try:
        index = list(argv).index("--workspace")
    except ValueError:
        return []
    return list(argv)[index + 2 :]


class _KernelProcess:
    """Owns the single real child process spawned by this diagnostic."""

    def __init__(
        self,
        kernel: Path,
        workspace: Path,
        *,
        start_timeout: float,
        cleanup_timeout: float,
    ) -> None:
        self.kernel = kernel
        self.workspace = workspace
        self.state_dir = workspace / "state"
        self.socket_path = workspace / "state" / "kernel.sock"
        self.start_timeout = start_timeout
        self.cleanup_timeout = cleanup_timeout
        self.argv = [str(kernel), "serve", "--state", str(self.state_dir)]
        self.cwd = str(workspace)
        self.proc: subprocess.Popen[bytes] | None = None
        self.pid: int | None = None
        self.started_at: str | None = None
        self.startup_error: str | None = None
        self.cleanup: dict[str, Any] | None = None

    def _stderr_tail(self, limit: int = 1000) -> str:
        if self.proc is None or self.proc.stderr is None:
            return ""
        try:
            data = self.proc.stderr.read()
        except (OSError, ValueError):
            return ""
        if isinstance(data, str):  # pragma: no cover - Popen[bytes] returns bytes
            return data[-limit:]
        return data[-limit:].decode("utf-8", errors="replace")

    def start(self) -> None:
        if self.proc is not None:
            return
        self.started_at = _iso_now()
        try:
            self.proc = subprocess.Popen(
                self.argv,
                cwd=self.cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                shell=False,
                close_fds=True,
            )
        except OSError as exc:
            raise KernelStartError(f"kernel_spawn_failed: {type(exc).__name__}: {exc}") from exc
        self.pid = self.proc.pid
        deadline = time.monotonic() + self.start_timeout
        while True:
            returncode = self.proc.poll()
            if returncode is not None:
                tail = self._stderr_tail()
                raise KernelStartError(
                    f"kernel_exited_early: returncode={returncode} stderr={tail[:300]!r}"
                )
            try:
                info = os.lstat(self.socket_path)
            except FileNotFoundError:
                info = None
            except OSError as exc:
                info = None
                self.startup_error = f"socket_stat:{type(exc).__name__}: {exc}"
            if info is not None and stat.S_ISSOCK(info.st_mode):
                # The socket node is present; give the listener a brief settle
                # window before the first CLI command connects.
                time.sleep(0.05)
                return
            if time.monotonic() >= deadline:
                raise KernelStartError(
                    f"kernel_socket_startup_timeout: {self.start_timeout}s"
                )
            time.sleep(0.02)

    def stop(self) -> dict[str, Any]:
        if self.cleanup is not None:
            return dict(self.cleanup)
        proc = self.proc
        if proc is None:
            self.cleanup = {
                "started": False,
                "pid": None,
                "argv": list(self.argv),
                "cwd": self.cwd,
                "was_running": False,
                "signal_sent": None,
                "returncode": None,
                "exit_code": None,
                "exit_signal": None,
                "stderr_tail": "",
                "socket_path": str(self.socket_path),
                "socket_exists_after_stop": os.path.lexists(self.socket_path),
            }
            return dict(self.cleanup)
        was_running = proc.poll() is None
        signal_sent: str | None = None
        if was_running:
            try:
                proc.terminate()
                signal_sent = "SIGTERM"
            except OSError:
                was_running = False
        try:
            proc.wait(timeout=self.cleanup_timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                signal_sent = "SIGKILL"
            except OSError:
                pass
            try:
                proc.wait(timeout=self.cleanup_timeout)
            except subprocess.TimeoutExpired:
                pass
        returncode = proc.poll()
        tail = self._stderr_tail()
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except OSError:
                pass
        socket_exists = os.path.lexists(self.socket_path)
        self.cleanup = {
            "started": True,
            "pid": self.pid,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "started_at": self.started_at,
            "was_running": was_running,
            "signal_sent": signal_sent,
            "reaped": returncode is not None,
            "returncode": returncode,
            "exit_code": returncode if returncode is not None and returncode >= 0 else None,
            "exit_signal": -returncode if returncode is not None and returncode < 0 else None,
            "stderr_tail": tail[-400:],
            "socket_path": str(self.socket_path),
            "socket_exists_after_stop": socket_exists,
            "socket_after_stop_is_socket": _is_socket_path(self.socket_path),
        }
        self.proc = None
        return dict(self.cleanup)

    def facts(self) -> dict[str, Any]:
        return {
            "started": bool(self.pid is not None),
            "pid": self.pid,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "started_at": self.started_at,
            "socket_path": str(self.socket_path),
            "socket_path_bytes": len(os.fsencode(str(self.socket_path))),
            "startup_error": self.startup_error,
            "cleanup": self.cleanup,
        }


def _is_socket_path(path: Path) -> bool:
    try:
        return stat.S_ISSOCK(os.lstat(path).st_mode)
    except OSError:
        return False


class _ReceiptRecorder:
    """Appends every CLI receipt (metadata + raw bytes) under the case dir."""

    def __init__(self, case_dir: Path) -> None:
        self.case_dir = case_dir
        self.raw_dir = case_dir / "raw"
        self.raw_dir.mkdir(mode=0o700)
        self.metadata_path = case_dir / "cli-metadata.jsonl"
        self.metadata_handle = open(self.metadata_path, "xb")
        os.chmod(self.metadata_path, 0o600)
        self.index = 0
        self.refs: list[dict[str, Any]] = []

    def record(self, receipt: Any) -> None:
        self.index += 1
        label = f"cli-{self.index:04d}"
        stdout = bytes(getattr(receipt, "stdout", b""))
        stderr = bytes(getattr(receipt, "stderr", b""))
        stdout_path = self.raw_dir / f"{label}-stdout.bin"
        stderr_path = self.raw_dir / f"{label}-stderr.bin"
        _write_new(stdout_path, stdout)
        _write_new(stderr_path, stderr)
        to_evidence = getattr(receipt, "to_evidence", None)
        metadata = to_evidence() if callable(to_evidence) else {}
        canonical_digest = None
        digest_fn = getattr(receipt, "canonical_digest", None)
        if callable(digest_fn):
            canonical_digest = digest_fn()
        entry = {
            "index": self.index,
            "label": label,
            "receipt": metadata,
            "argv": list(getattr(receipt, "argv", ())),
            "cwd": getattr(receipt, "cwd", None),
            "env_allowlist": dict(getattr(receipt, "env_allowlist", {}) or {}),
            "exit_code": getattr(receipt, "exit_code", None),
            "signal": getattr(receipt, "signal", None),
            "timed_out": bool(getattr(receipt, "timed_out", False)),
            "duration_ms": getattr(receipt, "duration_ms", None),
            "error": getattr(receipt, "error", None),
            "canonical_digest": canonical_digest,
            "raw_stdout": {
                "path": f"raw/{stdout_path.name}",
                "sha256": _sha256_bytes(stdout),
                "size": len(stdout),
            },
            "raw_stderr": {
                "path": f"raw/{stderr_path.name}",
                "sha256": _sha256_bytes(stderr),
                "size": len(stderr),
            },
        }
        line = json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n"
        self.metadata_handle.write(line.encode("utf-8"))
        self.metadata_handle.flush()
        os.fsync(self.metadata_handle.fileno())
        self.refs.append(entry)

    def close(self) -> None:
        try:
            self.metadata_handle.close()
        except OSError:
            pass


def _write_diagnostic_marker(evidence_root: Path, config: dict[str, Any]) -> None:
    marker = {
        "schema": SCHEMA,
        "kind": "c1-equivalent-real-e1-diagnostic",
        "diagnostic": True,
        "formal": False,
        "synthetic": True,
        "formal_evidence": False,
        "c1_status": "unmet",
        "created_at": _iso_now(),
        "warning": (
            "diagnostic run only; not C1-IA/1 formal evidence; does not bypass "
            "formal_gate; business state is synthetic"
        ),
        "inputs": config,
    }
    _write_new_text(
        evidence_root / "DIAGNOSTIC.json",
        json.dumps(marker, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
    )


def _new_run_root(base: Path | None) -> tuple[Path, str]:
    token = os.urandom(5).hex()
    if base is None:
        root = Path("/tmp") / f"molt-c1e1-{token}"
        reason = "auto_tmp"
    else:
        root = base / f"molt-c1e1-{token}"
        reason = "workspace_base"
    if len(os.fsencode(str(root / "e1-tampered" / "state" / "kernel.sock"))) > MAX_SOCKET_PATH_BYTES:
        if base is not None and len(os.fsencode("/tmp/molt-c1e1-0000000000/e1-tampered/state/kernel.sock")) <= MAX_SOCKET_PATH_BYTES:
            fallback_token = os.urandom(5).hex()
            return (
                Path("/tmp") / f"molt-c1e1-{fallback_token}",
                "auto_tmp_fallback_path_too_long",
            )
        raise DiagnosticError("workspace_base_invalid", "unix socket path too long")
    return root, reason


def _create_case_inputs(case_dir: Path) -> tuple[Path, Path, Path, Path]:
    seed_root = case_dir / "seed-root"
    seed_root.mkdir(mode=0o700)
    (seed_root / "notes.txt").write_text("alpha\n", encoding="utf-8")
    (seed_root / "config.json").write_text('{"k":"v"}\n', encoding="utf-8")
    for entry in seed_root.iterdir():
        os.chmod(entry, 0o600)
    manifest = case_dir / "manifest.json"
    manifest.write_text(json.dumps(["notes.txt", "config.json"]), encoding="utf-8")
    os.chmod(manifest, 0o600)
    exports = case_dir / "exports"
    exports.mkdir(mode=0o700)
    private = case_dir / "private"
    private.mkdir(mode=0o700)
    return seed_root, manifest, exports, private


def _run_variant(
    *,
    variant: str,
    case_id: str,
    evidence_root: Path,
    run_root: Path,
    kernel: Path,
    cli_prefix: tuple[str, ...],
    deadline_seconds: float,
    kernel_start_timeout: float,
    cleanup_timeout: float,
) -> dict[str, Any]:
    case_dir = evidence_root / "cases" / case_id
    case_dir.mkdir(parents=True, mode=0o700)
    os.chmod(evidence_root / "cases", 0o700)
    ws = run_root / case_id
    obs: dict[str, Any] | None = None
    error: str | None = None
    startup_error: str | None = None
    kernel_proc: _KernelProcess | None = None
    recorder: _ReceiptRecorder | None = None
    cleanup: dict[str, Any]

    try:
        ws.mkdir(mode=0o700)
        seed_root, manifest, exports, private = _create_case_inputs(case_dir)
        recorder = _ReceiptRecorder(case_dir)
        spec = pins.SeedSpec(
            workspace=str(ws),
            kernel=str(kernel),
            seed_root=str(seed_root),
            manifest=str(manifest),
            export_root=str(exports),
            executable_prefix=cli_prefix,
            env_allowlist={},
            deadline_seconds=deadline_seconds,
        )
        base_cli = pins.default_cli(spec)
        kernel_proc = _KernelProcess(
            kernel,
            ws,
            start_timeout=kernel_start_timeout,
            cleanup_timeout=cleanup_timeout,
        )

        def cli(argv: list[str]) -> Any:
            nonlocal startup_error
            receipt = base_cli(argv)
            if recorder is not None:
                recorder.record(receipt)
            args = _args_after_workspace(argv)
            if (
                args
                and args[0] == "init"
                and bool(getattr(receipt, "ok", False))
                and kernel_proc is not None
                and kernel_proc.proc is None
                and kernel_proc.pid is None
            ):
                try:
                    kernel_proc.start()
                except KernelStartError as exc:
                    startup_error = str(exc)
                    pending = kernel_proc.startup_error
                    kernel_proc.startup_error = startup_error if pending is None else f"{pending}; {startup_error}"
                    raise
            return receipt

        e1 = pins.E1Spec(
            seed=spec,
            private_parent=str(private),
            seed_grant=pins.SeedGrant(
                allow_first_activation=True,
                grant_id="real-e1-diagnostic",
            ),
            variant=variant,
            harness="opencode",
            task_class="T1",
            case_id=case_id,
        )
        try:
            obs = pins.run_e1(e1, cli, None)
        except Exception as exc:  # fail-closed: never a PASS
            error = f"{type(exc).__name__}: {exc}"
        finally:
            if kernel_proc is not None:
                cleanup = kernel_proc.stop()
            else:
                cleanup = {"started": False, "pid": None}
            if recorder is not None:
                recorder.close()
    except Exception as exc:
        error = error or f"{type(exc).__name__}: {exc}"
        if kernel_proc is not None:
            cleanup = kernel_proc.stop()
        else:
            cleanup = cleanup if "cleanup" in locals() else {"started": False, "pid": None}
        if recorder is not None:
            recorder.close()

    verdict = "BLOCKED"
    reason: str | None = None
    if error is not None:
        reason = f"exception:{error}"
    elif startup_error is not None:
        reason = f"kernel_start:{startup_error}"
    elif obs is None:
        reason = "no_observations"
    else:
        observed = obs.get("observed")
        preflight = observed.get("preflight_error") if isinstance(observed, dict) else None
        if preflight is not None:
            reason = str(preflight)
            if startup_error is not None:
                reason = f"{reason}; kernel_start:{startup_error}"
        else:
            verdict = orchestrator.evaluate_case_outcome("E1", obs)
    if error is not None or startup_error is not None or obs is None or reason is not None:
        verdict = "BLOCKED"

    observed = obs.get("observed", {}) if isinstance(obs, dict) else {}
    observed_summary = {
        key: observed.get(key)
        for key in (
            "error_code",
            "selected_snapshot",
            "dispatch_count",
            "write_count",
            "variant",
            "integrity_verdict",
            "boundary_marker",
            "preflight_error",
        )
        if key in observed
    }
    receipts_summary = {}
    if isinstance(obs, dict) and isinstance(obs.get("receipts"), dict):
        for name, value in obs["receipts"].items():
            if isinstance(value, dict):
                receipts_summary[name] = {
                    key: value[key]
                    for key in (
                        "verdict",
                        "error_code",
                        "mismatch",
                        "missing",
                        "extra",
                        "rejected",
                    )
                    if key in value
                }
    kernel_facts = kernel_proc.facts() if kernel_proc is not None else {"started": False}
    if kernel_facts.get("cleanup") is None and cleanup is not None:
        kernel_facts["cleanup"] = cleanup
    _write_new_text(
        case_dir / "kernel.json",
        json.dumps(kernel_facts, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
    )
    entry: dict[str, Any] = {
        "variant": variant,
        "case_id": case_id,
        "diagnostic": True,
        "formal": False,
        "synthetic": True,
        "verdict": verdict,
        "reason": reason,
        "error": error,
        "kernel_startup_error": startup_error,
        "observed_summary": observed_summary,
        "receipts_summary": receipts_summary,
        "cleanup": cleanup,
        "kernel": kernel_facts,
        "workspace": str(ws),
        "cli_metadata_log": str(case_dir / "cli-metadata.jsonl"),
        "cli_receipts_count": len(recorder.refs) if recorder is not None else 0,
        "observations": obs,
    }
    return entry


def _cleanup_workspace(
    run_root: Path, *, keep: bool, error: str | None = None
) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "run_root": str(run_root),
        "created_by_run": True,
        "keep_requested": keep,
        "removed": False,
        "kept": bool(keep),
        "residual_exists": os.path.lexists(run_root),
        "error": error,
    }
    if keep:
        return facts
    safe = (
        run_root.name.startswith("molt-c1e1-")
        and not run_root.is_symlink()
        and run_root.is_dir()
    )
    if not safe:
        facts["error"] = "refused_unsafe_workspace_root"
        facts["residual_exists"] = os.path.lexists(run_root)
        return facts
    try:
        shutil.rmtree(run_root)
    except OSError as exc:
        facts["error"] = f"{type(exc).__name__}: {exc}"
    facts["removed"] = not os.path.lexists(run_root)
    facts["kept"] = os.path.lexists(run_root)
    facts["residual_exists"] = os.path.lexists(run_root)
    return facts


def _overall_verdict(results: list[dict[str, Any]]) -> str:
    verdicts = [str(item.get("verdict")) for item in results]
    if not verdicts or any(v == "BLOCKED" for v in verdicts):
        return "BLOCKED"
    if any(v == "FAIL" for v in verdicts):
        return "FAIL"
    return "PASS"


def _summary_markdown(
    *,
    results: list[dict[str, Any]],
    report: dict[str, Any],
) -> str:
    lines = [
        "# C1-IA/1 real E1 diagnostic (NOT formal evidence)",
        "",
        "- kind: diagnostic; `diagnostic=true`, `formal=false`, `synthetic=true` "
        "(business state synthetic)",
        "- C-1 status: unmet; not a C1-IA/1 evidence package; does not bypass `formal_gate`",
        f"- overall verdict: **{report['overall_verdict']}**",
        f"- kernel: `{report['run']['kernel']}` (sha256 `{report['run'].get('kernel_sha256')}`)",
        f"- cli_prefix: `{report['run']['cli_prefix']}`",
        f"- evidence dir: `{report['run']['evidence_dir']}`",
        f"- workspace run root: `{report['run']['workspace_run_root']}` "
        f"(source: {report['run']['workspace_source']})",
        "",
        "| variant | case_id | verdict | reason | observed | kernel cleanup |",
        "|---|---|---|---|---|---|",
    ]
    for item in results:
        cleanup = item.get("cleanup") or {}
        cleanup_bits = (
            f"pid={cleanup.get('pid')} signal={cleanup.get('exit_signal')} "
            f"rc={cleanup.get('returncode')} socket_after_stop="
            f"{cleanup.get('socket_exists_after_stop')}"
        )
        observed = json.dumps(item.get("observed_summary") or {}, ensure_ascii=False, sort_keys=True)
        lines.append(
            f"| {item['variant']} | {item['case_id']} | {item['verdict']} | "
            f"{item.get('reason') or ''} | `{observed}` | {cleanup_bits} |"
        )
    workspace_cleanup = report.get("workspace_cleanup") or {}
    lines.extend(
        [
            "",
            "## Cleanup",
            "",
            "- kernel: every spawned `kernel serve` was terminate -> wait -> kill reaped; "
            "see per-case `kernel.json` and `cleanup`.",
            f"- workspace: removed={workspace_cleanup.get('removed')} "
            f"kept={workspace_cleanup.get('kept')} "
            f"residual_exists={workspace_cleanup.get('residual_exists')} "
            f"error={workspace_cleanup.get('error')}",
            "- evidence directory: kept (never removed by workspace cleanup).",
            "",
            "## Limitations",
            "",
            "- diagnostic only; no harness, model, network, root or formal matrix;",
            "- not formal C-1 evidence; C-1 remains unmet.",
            "",
        ]
    )
    return "\n".join(lines)


def _blocked_report(reason: str, detail: str = "") -> int:
    payload = {
        "schema": SCHEMA,
        "diagnostic": True,
        "formal": False,
        "synthetic": True,
        "verdict": "BLOCKED",
        "reason": reason,
        "detail": detail,
        "exit_code": EXIT["BLOCKED"],
    }
    sys.stdout.write(json.dumps(payload, sort_keys=True, ensure_ascii=False) + "\n")
    sys.stderr.write(f"BLOCKED: {reason}" + (f" ({detail})" if detail else "") + "\n")
    return EXIT["BLOCKED"]


def _merge_option(cli_value: Any, config: dict[str, Any], key: str, default: Any) -> Any:
    if cli_value is not None:
        return cli_value
    if key in config:
        return config[key]
    return default


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="optional JSON config with explicit inputs")
    parser.add_argument("--kernel", help="absolute path to the fault-injection kernel binary")
    parser.add_argument("--cli-prefix", nargs="+", help="explicit public CLI executable prefix")
    parser.add_argument("--evidence-dir", help="new evidence directory outside the repository")
    parser.add_argument("--workspace-base", help="parent for the short temporary run root")
    parser.add_argument(
        "--variant",
        choices=(*VARIANTS, "all"),
        default=None,
        help="E1 variant to run (default: all)",
    )
    parser.add_argument("--deadline-seconds", type=float, default=None)
    parser.add_argument("--kernel-start-timeout", type=float, default=None)
    parser.add_argument("--cleanup-timeout", type=float, default=None)
    parser.add_argument("--keep-workspace", action="store_true", default=None)
    parser.add_argument(
        "--allow-real-diagnostic",
        action="store_true",
        default=None,
        help="explicit opt-in required to spawn the real kernel serve process",
    )
    args = parser.parse_args(argv)

    try:
        config = _load_config(args.config)
        allow = _merge_option(args.allow_real_diagnostic, config, "allow_real_diagnostic", False)
        if allow is not True:
            raise DiagnosticError(
                "allow_real_diagnostic_required",
                "pass --allow-real-diagnostic to run the real E1 diagnostic",
            )
        variant = _validate_variant(_merge_option(args.variant, config, "variant", "all"))
        kernel = _validate_kernel(_merge_option(args.kernel, config, "kernel", None))
        cli_prefix = _validate_cli_prefix(
            _merge_option(args.cli_prefix, config, "cli_prefix", None)
        )
        deadline_seconds = _positive_timeout(
            _merge_option(args.deadline_seconds, config, "deadline_seconds", 30.0),
            "deadline_seconds",
        )
        kernel_start_timeout = _positive_timeout(
            _merge_option(args.kernel_start_timeout, config, "kernel_start_timeout", 10.0),
            "kernel_start_timeout",
        )
        cleanup_timeout = _positive_timeout(
            _merge_option(args.cleanup_timeout, config, "cleanup_timeout", 5.0),
            "cleanup_timeout",
        )
        keep_workspace = bool(
            _merge_option(args.keep_workspace, config, "keep_workspace", False)
        )
        evidence_root = _validate_evidence_dir(
            _merge_option(args.evidence_dir, config, "evidence_dir", None)
        )
        base_raw = _merge_option(args.workspace_base, config, "workspace_base", None)
        workspace_base = _validate_workspace_base(base_raw)
    except DiagnosticError as exc:
        return _blocked_report(exc.reason, exc.detail)

    if variant == "all":
        variants = list(VARIANTS)
    else:
        variants = [variant]

    try:
        run_root, workspace_source = _new_run_root(workspace_base)
    except DiagnosticError as exc:
        return _blocked_report(exc.reason, exc.detail)
    if os.path.lexists(run_root):
        return _blocked_report("workspace_base_invalid", f"run root exists: {run_root}")
    try:
        _ensure_new_dir(evidence_root)
    except DiagnosticError as exc:
        return _blocked_report(exc.reason, exc.detail)
    try:
        run_root.mkdir(mode=0o700)
    except OSError as exc:
        return _blocked_report("workspace_base_invalid", str(exc))

    marker_config = {
        "kernel": str(kernel),
        "cli_prefix": list(cli_prefix),
        "variant": variant,
        "keep_workspace": keep_workspace,
        "workspace_base": str(workspace_base) if workspace_base is not None else None,
        "deadline_seconds": deadline_seconds,
        "kernel_start_timeout": kernel_start_timeout,
        "cleanup_timeout": cleanup_timeout,
        "allow_real_diagnostic": True,
    }
    _write_diagnostic_marker(evidence_root, marker_config)
    try:
        kernel_sha = _sha256_bytes(kernel.read_bytes())
    except OSError:
        kernel_sha = None

    results: list[dict[str, Any]] = []
    workspace_cleanup: dict[str, Any] | None = None
    try:
        for name in variants:
            results.append(
                _run_variant(
                    variant=name,
                    case_id=f"e1-{name}",
                    evidence_root=evidence_root,
                    run_root=run_root,
                    kernel=kernel,
                    cli_prefix=cli_prefix,
                    deadline_seconds=deadline_seconds,
                    kernel_start_timeout=kernel_start_timeout,
                    cleanup_timeout=cleanup_timeout,
                )
            )
    finally:
        workspace_cleanup = _cleanup_workspace(run_root, keep=keep_workspace)
        for item in results:
            cleanup = item.setdefault("cleanup", {})
            if isinstance(cleanup, dict):
                cleanup["workspace"] = workspace_cleanup

    overall = _overall_verdict(results)
    report: dict[str, Any] = {
        "schema": SCHEMA,
        "kind": "c1-equivalent-real-e1-diagnostic",
        "diagnostic": True,
        "formal": False,
        "synthetic": True,
        "formal_evidence": False,
        "c1_status": "unmet",
        "created_at": _iso_now(),
        "overall_verdict": overall,
        "run": {
            "kernel": str(kernel),
            "kernel_sha256": kernel_sha,
            "cli_prefix": list(cli_prefix),
            "evidence_dir": str(evidence_root),
            "workspace_run_root": str(run_root),
            "workspace_base": str(workspace_base) if workspace_base is not None else None,
            "workspace_source": workspace_source,
            "variant": variant,
            "keep_workspace": keep_workspace,
            "deadline_seconds": deadline_seconds,
            "kernel_start_timeout": kernel_start_timeout,
            "cleanup_timeout": cleanup_timeout,
        },
        "workspace_cleanup": workspace_cleanup,
        "results": results,
    }
    _atomic_replace_new(
        evidence_root / "RESULT.json",
        json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, default=str) + "\n",
    )
    _atomic_replace_new(evidence_root / "SUMMARY.md", _summary_markdown(results=results, report=report))
    sys.stdout.write(
        json.dumps(
            {
                "schema": SCHEMA,
                "diagnostic": True,
                "formal": False,
                "synthetic": True,
                "verdict": overall,
                "result": str(evidence_root / "RESULT.json"),
                "summary": str(evidence_root / "SUMMARY.md"),
                "exit_code": EXIT[overall],
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        + "\n"
    )
    return EXIT[overall]


__all__ = [
    "DiagnosticError",
    "KernelStartError",
    "SCHEMA",
    "VARIANTS",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
