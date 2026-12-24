"""Repeatable real E1 diagnostic runner (offline-testable skeleton).

This module drives the *real* public version CLI and a fresh fault-injection
kernel binary to run the E1 ``missing``/``tampered``/``control`` diagnosis.
It is explicitly a **diagnostic**, not formal C-1 evidence:

- ``diagnostic=true``, ``formal=false``, ``synthetic=true`` (the business state
  is synthetic); it never writes a ``C1-IA/1`` evidence package layout and
  never bypasses ``formal_gate``;
- requires explicit authorization and preapproved executable digests;
- supervises the public CLI and kernel in separate process groups with bounded
  stream captures and cleanup deadlines;
- limits workspace cleanup to the verified run directory and retains evidence.

CLI entry: ``python -m tools.c1_equivalent.real_e1 ...``.
``tools/c1_equivalent/run.py`` keeps its fixed ``BLOCKED`` exit semantics.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adapters.c1_equivalent.version_cli import CliReceipt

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


class _KernelStartTimeout(KernelStartError):
    """Public status never established readiness within the startup budget."""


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


def _write_new(path: Path, data: bytes) -> None:
    """Sync complete bytes before publishing the final name without overwrite."""
    parent_fd = os.open(path.parent, _DIR_FLAGS)
    temp = f".{path.name}-{os.urandom(8).hex()}"
    try:
        fd = os.open(
            temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent_fd
        )
        published = False
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
                identity = _RunRoot._identity(os.fstat(handle.fileno()))
            os.link(
                temp, path.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd, follow_symlinks=False
            )
            published = True
        finally:
            try:
                os.unlink(temp, dir_fd=parent_fd)
                if published:
                    os.fsync(parent_fd)
            except OSError:
                if (
                    published
                    and _RunRoot._identity(
                        os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
                    )
                    == identity
                ):
                    os.unlink(path.name, dir_fd=parent_fd)
                    os.fsync(parent_fd)
                raise
    finally:
        os.close(parent_fd)


def _write_new_text(path: Path, text: str) -> None:
    _write_new(path, text.encode("utf-8"))


def _write_json(path: Path, data: object) -> None:
    _write_new_text(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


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
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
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
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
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
    if path.exists() and not path.is_dir():
        raise DiagnosticError("workspace_base_invalid", "not a directory")
    return resolve_target


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_CHILD_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
# An installed CLI can use a Python shebang. A non-directory cache prefix
# prevents bytecode writes without inheriting PYTHONDONTWRITEBYTECODE.
_CLI_ENV = {**_CHILD_ENV, "PYTHONPYCACHEPREFIX": "/dev/null"}
_STREAM_LIMIT = 65536


@dataclass(frozen=True)
class _Candidate:
    path: Path
    sha256: str
    identity: tuple[int, ...]
    label: str

    @classmethod
    def check(cls, raw: object, digest: str | None, label: str) -> _Candidate:
        if not isinstance(raw, str) or not raw or "\x00" in raw:
            raise DiagnosticError(f"{label}_missing", "absolute executable path required")
        path = Path(raw)
        if not path.is_absolute() or str(path) != raw or not os.path.lexists(path):
            raise DiagnosticError(f"{label}_missing", raw)
        if path.resolve(strict=True) != path or not stat.S_ISREG(path.lstat().st_mode):
            raise DiagnosticError(f"{label}_not_file", raw)
        if not os.access(path, os.X_OK):
            raise DiagnosticError(f"{label}_not_executable", raw)
        if digest is None or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise DiagnosticError("candidate_digest_required", f"--{label}-sha256")
        actual, identity = cls._fingerprint(path)
        if actual != digest:
            raise DiagnosticError("candidate_digest_mismatch", raw)
        return cls(path, digest, identity, label)

    @staticmethod
    def _fingerprint(path: Path) -> tuple[str, tuple[int, ...]]:
        def identity(info: os.stat_result) -> tuple[int, ...]:
            return (
                info.st_dev,
                info.st_ino,
                info.st_mode,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            before = os.fstat(f.fileno())
            if not stat.S_ISREG(before.st_mode) or not os.access(path, os.X_OK):
                raise DiagnosticError("candidate_changed", str(path))
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            if identity(before) != identity(os.fstat(f.fileno())):
                raise DiagnosticError("candidate_changed", str(path))
        if identity(before) != identity(path.lstat()):
            raise DiagnosticError("candidate_changed", str(path))
        return digest, identity(before)

    def verify(self) -> None:
        if self.path.resolve(strict=True) != self.path or self._fingerprint(self.path) != (
            self.sha256,
            self.identity,
        ):
            raise DiagnosticError("candidate_changed", str(self.path))


def _validate_cli_prefix(raw: object) -> str:
    if not isinstance(raw, list) or len(raw) != 2 or raw[1] != "version":
        raise DiagnosticError("cli_prefix_invalid", "expected [absolute executable, version]")
    return raw[0]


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
        data = _unique_object(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DiagnosticError("invalid_argument", f"config parse: {exc}") from exc
    if not isinstance(data, dict):
        raise DiagnosticError("invalid_argument", "config must be a JSON object")
    unknown = sorted(set(data) - _CONFIG_KEYS)
    if unknown:
        raise DiagnosticError("invalid_argument", f"unknown config keys: {unknown}")
    return data


class _BoundaryError(DiagnosticError):
    """Observed workspace identity or command boundary violation."""


class _RunRoot:
    def __init__(self, path: Path, stack: ExitStack) -> None:
        self.path = path
        self.parent_fd = os.open(path.parent, _DIR_FLAGS)
        stack.callback(os.close, self.parent_fd)
        parent = os.fstat(self.parent_fd)
        if (
            parent.st_uid not in (0, os.geteuid())
            or parent.st_mode & 0o022
            and not parent.st_mode & stat.S_ISVTX
        ):
            raise DiagnosticError("workspace_base_untrusted", str(path.parent))
        self.parent_identity = self._identity(parent)
        os.mkdir(path.name, mode=0o700, dir_fd=self.parent_fd)
        self.root_fd = os.open(path.name, _DIR_FLAGS, dir_fd=self.parent_fd)
        stack.callback(os.close, self.root_fd)
        self.root_identity = self._identity(os.fstat(self.root_fd))

    @staticmethod
    def _identity(info: os.stat_result) -> tuple[int, int]:
        return info.st_dev, info.st_ino

    def verify(self) -> None:
        try:
            parent = self.path.parent.lstat()
            root = os.stat(self.path.name, dir_fd=self.parent_fd, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise _BoundaryError("workspace_identity_changed", str(self.path)) from exc
        if (
            not stat.S_ISDIR(parent.st_mode)
            or not stat.S_ISDIR(root.st_mode)
            or self._identity(parent) != self.parent_identity
            or self._identity(os.fstat(self.parent_fd)) != self.parent_identity
            or self._identity(root) != self.root_identity
            or self._identity(os.fstat(self.root_fd)) != self.root_identity
        ):
            raise _BoundaryError("workspace_identity_changed", str(self.path))

    def cleanup(self, *, keep: bool, preserve: bool) -> dict[str, Any]:
        facts = {
            "run_root": str(self.path),
            "created_by_run": True,
            "keep_requested": keep,
            "removed": False,
            "error": None,
            "boundary_violation": False,
            "identity_verified": False,
        }
        try:
            self.verify()
            facts["identity_verified"] = True
            if preserve:
                facts["error"] = "unconfirmed_process_cleanup"
            elif not keep:
                # Anchor recursive operations to the original open directory.
                # A replacement of its public name is never descended into.
                if not shutil.rmtree.avoids_symlink_attacks:
                    raise OSError("fd-based rmtree required")
                for name in os.listdir(self.root_fd):
                    self.verify()
                    info = os.stat(name, dir_fd=self.root_fd, follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        shutil.rmtree(name, dir_fd=self.root_fd)
                    else:
                        os.unlink(name, dir_fd=self.root_fd)
                self.verify()
                os.rmdir(self.path.name, dir_fd=self.parent_fd)
                facts["removed"] = True
        except _BoundaryError as exc:
            facts.update(error=str(exc), boundary_violation=True)
        except Exception as exc:
            facts["error"] = f"{type(exc).__name__}: {exc}"
        facts["residual_exists"] = os.path.lexists(self.path)
        facts["kept"] = not facts["removed"]
        if facts["removed"] and facts["residual_exists"]:
            facts.update(error="workspace_identity_changed", boundary_violation=True)
        return facts


@contextmanager
def _interrupts():
    received: list[int] = []

    def record(signum, _frame):
        if not received:
            received.append(signum)

    previous = {sig: signal.signal(sig, record) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        yield received
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _group_members(pgid: int) -> dict[int, str]:
    """The unreaped group leader reserves the numeric PGID during inspection."""
    members = {}
    for item in Path("/proc").iterdir():
        if not item.name.isdecimal() or item.name == str(pgid):
            continue
        try:
            fields = (item / "stat").read_bytes().rsplit(b")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if int(fields[2]) == pgid:
            members[int(item.name)] = fields[0].decode("ascii")
    return members


class _Child:
    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str]) -> None:
        self.argv = argv
        self.cwd = str(cwd)
        self.env = env
        self.started_at = _iso_now()
        self.start = time.monotonic()
        self.proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.pid = self.proc.pid
        self.open_streams: dict[int, Any] = {}
        self.data = {"stdout": bytearray(), "stderr": bytearray()}
        self.byte_counts = dict.fromkeys(self.data, 0)
        self.cleanup: dict[str, Any] = {}

    def attach(self, selector: selectors.BaseSelector) -> None:
        for name in self.data:
            pipe = getattr(self.proc, name)
            fd = pipe.fileno()
            self.open_streams[fd] = pipe
            os.set_blocking(fd, False)
            selector.register(fd, selectors.EVENT_READ, (self, name))

    def exited(self) -> bool:
        # Keep the leader waitable until group signalling is finished.
        return os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None

    def facts(self) -> dict[str, Any]:
        return {
            "started": True,
            "pid": self.pid,
            "pgid": self.pid,
            "argv": self.argv,
            "cwd": self.cwd,
            "env_allowlist": self.env,
            "started_at": self.started_at,
        }

    def close_pipe(self, selector: selectors.BaseSelector, fd: int) -> None:
        if fd in selector.get_map():
            selector.unregister(fd)
        self.open_streams.pop(fd).close()

    def drain(self, selector: selectors.BaseSelector, fd: int, name: str) -> None:
        try:
            chunk = os.read(fd, 16384)
        except BlockingIOError:
            return
        if not chunk:
            self.close_pipe(selector, fd)
        else:
            self.byte_counts[name] += len(chunk)
            self.data[name].extend(chunk[: _STREAM_LIMIT - len(self.data[name])])

    def overflow(self) -> bool:
        return any(n > _STREAM_LIMIT for n in self.byte_counts.values())


class _Processes:
    def __init__(self, case_dir: Path, received: list[int], timeout: float) -> None:
        self.case_dir = case_dir
        self.received = received
        self.timeout = timeout
        self.selector = selectors.DefaultSelector()
        self.children: list[_Child] = []

    def pump(self, timeout: float) -> None:
        for key, _ in self.selector.select(max(0.0, timeout)):
            child, name = key.data
            child.drain(self.selector, key.fd, name)

    def check_interrupt(self) -> None:
        if self.received:
            raise DiagnosticError("runner_interrupted", signal.Signals(self.received[0]).name)

    def spawn(self, argv: list[str], cwd: Path, env: dict[str, str]) -> _Child:
        self.check_interrupt()
        child = _Child(argv, cwd, {**env, "HOME": str(cwd), "TMPDIR": str(cwd)})
        self.children.append(child)
        child.attach(self.selector)
        _write_json(self.case_dir / f"process-{len(self.children):04d}.json", child.facts())
        return child

    def stop(self, child: _Child, *, timed_out: bool = False) -> dict[str, Any]:
        if child.cleanup:
            return child.cleanup
        sent = []
        errors = []
        expired_stages = []
        members = {}
        was_running = None
        returncode = None
        group_checked = False
        pipes_open = True

        def settled() -> bool:
            nonlocal members, group_checked
            if not child.exited():
                return False
            members = _group_members(child.pid)
            group_checked = True
            return not members and not child.open_streams

        try:
            was_running = not child.exited()
            self.pump(0)
            done = settled()
            for sig in (signal.SIGTERM, signal.SIGKILL):
                if done:
                    break
                try:
                    os.killpg(child.pid, sig)
                    sent.append(sig.name)
                except ProcessLookupError:
                    pass
                except OSError as exc:
                    errors.append(f"{sig.name}: {exc}")
                deadline = time.monotonic() + self.timeout
                while not (done := settled()):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        expired_stages.append(sig.name)
                        break
                    self.pump(min(0.02, remaining))
        except Exception as exc:
            errors.append(f"supervision: {type(exc).__name__}: {exc}")
            try:
                os.killpg(child.pid, signal.SIGKILL)
                sent.append("SIGKILL")
            except ProcessLookupError:
                pass
            except OSError as kill_error:
                errors.append(f"SIGKILL: {kill_error}")
        finally:
            pipes_open = bool(child.open_streams)
            for name in child.data:
                pipe = getattr(child.proc, name)
                if not pipe.closed:
                    try:
                        fd = pipe.fileno()
                        if fd in child.open_streams:
                            child.close_pipe(self.selector, fd)
                        else:
                            pipe.close()
                    except OSError as exc:
                        errors.append(f"pipe_close: {exc}")
            try:
                returncode = child.proc.wait(timeout=self.timeout)
            except (subprocess.TimeoutExpired, OSError) as exc:
                errors.append(f"wait: {type(exc).__name__}: {exc}")
        unresolved = sorted([*members, *([child.pid] if returncode is None else [])])
        child.cleanup = {
            **child.facts(),
            "was_running": was_running,
            "signals_sent": sent,
            "signal_sent": sent[-1] if sent else None,
            "returncode": returncode,
            "exit_code": returncode if returncode is not None and returncode >= 0 else None,
            "exit_signal": -returncode if returncode is not None and returncode < 0 else None,
            "reaped": returncode is not None and group_checked and not members and not pipes_open,
            "unreaped_pids": unresolved,
            "pipes_open_after_stop": pipes_open,
            "timed_out": timed_out,
            "expired_cleanup_stages": expired_stages,
            "errors": errors,
            "stream_bytes": child.byte_counts,
            "output_truncated": child.overflow(),
            "stderr_tail": bytes(child.data["stderr"][-400:]).decode(errors="replace"),
        }
        return child.cleanup

    def invoke(
        self, argv: list[str], cwd: Path, deadline: float, kernel: _Child | None, *, on_poll=None
    ) -> tuple[CliReceipt, dict[str, Any]]:
        child = self.spawn(argv, cwd, _CLI_ENV)
        timed_out = False
        error = None
        try:
            while True:
                self.check_interrupt()
                if kernel is not None and (kernel.exited() or kernel.overflow()):
                    error = "kernel_exited_or_output_limit"
                    break
                if child.exited() and not child.open_streams:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                if on_poll is not None and not child.exited():
                    on_poll()
                self.pump(min(0.02, remaining))
        except DiagnosticError as exc:
            error = str(exc)
        finally:
            cleanup = self.stop(child, timed_out=timed_out)
        if not cleanup["reaped"] or cleanup["errors"]:
            error = error or "unconfirmed_cli_cleanup"
        elif cleanup["signals_sent"] and not timed_out:
            error = error or "unexpected_cli_process_group_members"
        if child.overflow():
            error = error or "cli_output_limit"
        return CliReceipt(
            argv=tuple(argv),
            cwd=str(cwd),
            env_allowlist=dict(child.env),
            exit_code=cleanup["exit_code"],
            signal=cleanup["exit_signal"],
            stdout=bytes(child.data["stdout"]),
            stderr=bytes(child.data["stderr"]),
            timed_out=timed_out,
            duration_ms=int((time.monotonic() - child.start) * 1000),
            error=error,
        ), cleanup

    def close(self) -> None:
        try:
            for child in reversed(self.children):
                self.stop(child)
        finally:
            self.selector.close()


def _is_socket_path(path: Path) -> bool:
    try:
        return stat.S_ISSOCK(os.lstat(path).st_mode)
    except OSError:
        return False


class _DiagnosticEvidenceSink:
    """Durable raw payloads implementing the pins sink interface for diagnostics."""

    def __init__(self, case_dir: Path, case_id: str, variant: str) -> None:
        self.case_dir = case_dir
        self.case_id = case_id
        self.final_integrity = f"integrity-{variant}"
        (case_dir / "raw").mkdir(mode=0o700)
        self.raw: list[dict[str, Any]] = []
        self.cli: list[dict[str, Any]] = []
        self.errors: list[str] = []

    def record_raw(self, name: str, payload: bytes) -> dict[str, Any]:
        if re.fullmatch(r"[a-z0-9_.-]+", name) is None or name in (".", ".."):
            raise ValueError(f"invalid raw evidence name: {name}")
        rel = f"raw/{name}"
        _write_new(self.case_dir / rel, payload)
        ref = {"path": rel, "sha256": _sha256_bytes(payload), "size": len(payload)}
        self.verify_raw(ref)
        self.raw.append(ref)
        return ref

    def verify_raw(self, ref: dict[str, Any]) -> None:
        path = self.case_dir / ref["path"]
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            st = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_size != ref["size"]
                or hashlib.file_digest(f, "sha256").hexdigest() != ref["sha256"]
            ):
                raise OSError(f"raw evidence readback mismatch: {ref['path']}")

    def append_event(self, case_id, *, role, phase, kind, raw_data, raw_name, behavior):
        if case_id != self.case_id or behavior != "E1":
            raise ValueError("diagnostic evidence case mismatch")
        try:
            ref = self.record_raw(f"{raw_name}.log", raw_data)
        except OSError as exc:
            self.errors.append(f"{raw_name}: {exc}")
            if phase != "error" or raw_name != self.final_integrity:
                raise
            # Last pin operation. Retain its observations and drop the missing ref.
            return {"raw_ref": None, "raw_sha256": None}
        return {"raw_ref": ref["path"], "raw_sha256": ref["sha256"]}

    def record_cli(self, receipt: CliReceipt, process: dict[str, Any], *, readiness: bool) -> None:
        index = len(self.cli) + 1
        label = f"cli-{index:04d}"
        self.cli.append(
            {
                **receipt.to_evidence(),
                "index": index,
                "label": label,
                "receipt": receipt.to_evidence(),
                "canonical_digest": receipt.canonical_digest(),
                "readiness_probe": readiness,
                "process": process,
                "raw_stdout": self.record_raw(f"{label}-stdout.bin", receipt.stdout),
                "raw_stderr": self.record_raw(f"{label}-stderr.bin", receipt.stderr),
            }
        )

    def finish(self) -> None:
        for ref in self.raw:
            self.verify_raw(ref)
        _write_new_text(
            self.case_dir / "cli-metadata.jsonl",
            "".join(
                json.dumps(item, sort_keys=True, ensure_ascii=False) + "\n" for item in self.cli
            ),
        )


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
    _write_json(evidence_root / "DIAGNOSTIC.json", marker)


def _new_run_root(base: Path | None) -> tuple[Path, str]:
    token = os.urandom(5).hex()
    if base is None:
        root = Path("/tmp") / f"molt-c1e1-{token}"
        reason = "auto_tmp"
    else:
        root = base / f"molt-c1e1-{token}"
        reason = "workspace_base"
    if (
        len(os.fsencode(str(root / "e1-tampered" / "state" / "kernel.sock")))
        > MAX_SOCKET_PATH_BYTES
    ):
        if (
            base is not None
            and len(os.fsencode("/tmp/molt-c1e1-0000000000/e1-tampered/state/kernel.sock"))
            <= MAX_SOCKET_PATH_BYTES
        ):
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


def _unique_object(raw: bytes | str) -> dict[str, Any]:
    def collect(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    document = json.loads(raw, object_pairs_hook=collect)
    if not isinstance(document, dict):
        raise ValueError("expected JSON object")
    return document


def _validate_command(argv: list[str], prefix: tuple[str, ...], ws: Path) -> str:
    if (
        len(argv) < 5
        or argv[:2] != list(prefix)
        or argv[2:4] != ["--workspace", str(ws)]
        or any(a == "--workspace" or a.startswith("--workspace=") for a in argv[4:])
    ):
        raise _BoundaryError("cli_workspace_boundary", repr(argv))
    cmd = argv[4]
    if cmd not in {"init", "commit-files", "status", "show", "export"}:
        raise _BoundaryError("cli_command_boundary", cmd)
    return cmd


def _wait_ready(
    processes: _Processes, service: _Child, socket_path: Path, probe, deadline: float
) -> None:
    next_probe = time.monotonic()
    while (remaining := deadline - time.monotonic()) > 0:
        processes.check_interrupt()
        if service.exited():
            raise KernelStartError("kernel_exited_early")
        if service.overflow():
            raise KernelStartError("kernel_output_limit")
        now = time.monotonic()
        if now >= next_probe and _is_socket_path(socket_path):
            receipt = probe(min(deadline, now + 1.0))
            if receipt.error:
                raise KernelStartError(f"kernel_status_probe_error: {receipt.error}")
            if receipt.ok:
                if service.exited():
                    raise KernelStartError("kernel_exited_early")
                if time.monotonic() >= deadline:
                    break
                status = _unique_object(receipt.stdout)
                empty = {
                    "provenance": "synthetic",
                    "generation": 0,
                    "current": None,
                    "branches": {},
                    "active": None,
                    "pending_request": None,
                    "last_event": None,
                }
                if (
                    type(status.get("generation")) is not int
                    or not isinstance(status.get("state_id"), str)
                    or not status["state_id"]
                    or any(key not in status or status[key] != val for key, val in empty.items())
                ):
                    raise KernelStartError("kernel_status_not_fresh")
                return
            if receipt.signal is not None or receipt.timed_out:
                raise KernelStartError("kernel_status_probe_interrupted")
            next_probe = time.monotonic() + 0.1
        processes.pump(min(0.02, remaining))
    raise _KernelStartTimeout("kernel_socket_startup_timeout: public status not ready")


def _cleanup_ok(facts: dict[str, Any]) -> bool:
    return facts.get("reaped") is True and not facts.get("errors")


def _run_variant(
    *,
    variant: str,
    case_id: str,
    evidence_root: Path,
    root: _RunRoot,
    kernel: _Candidate,
    cli_candidate: _Candidate,
    received: list[int],
    deadline_seconds: float,
    kernel_start_timeout: float,
    cleanup_timeout: float,
) -> dict[str, Any]:
    case_dir = evidence_root / "cases" / case_id
    ws = root.path / case_id
    sock = ws / "state" / "kernel.sock"
    prefix = (str(cli_candidate.path), "version")
    processes = _Processes(case_dir, received, cleanup_timeout)
    service: _Child | None = None
    sink: _DiagnosticEvidenceSink | None = None
    obs: dict[str, Any] | None = None
    known_violations: list[str] = []
    errors: list[str] = []
    startup_error = None
    startup_timed_out = False
    workspace_identity = None

    try:
        root.verify()
        case_dir.mkdir(mode=0o700)
        seed_root, manifest, exports, private = _create_case_inputs(case_dir)
        cli_cwd = root.path / f"{case_id}-cli"
        kernel_cwd = root.path / f"{case_id}-kernel"
        cli_cwd.mkdir(mode=0o700)
        kernel_cwd.mkdir(mode=0o700)
        sink = _DiagnosticEvidenceSink(case_dir, case_id, variant)
        spec = pins.SeedSpec(
            workspace=str(ws),
            kernel=str(kernel.path),
            seed_root=str(seed_root),
            manifest=str(manifest),
            export_root=str(exports),
            executable_prefix=prefix,
            env_allowlist={},
            deadline_seconds=deadline_seconds,
        )

        def invoke(argv: list[str], deadline: float, *, readiness: bool = False) -> CliReceipt:
            root.verify()
            cmd = _validate_command(argv, prefix, ws)
            if cmd == "init":
                if os.path.lexists(ws):
                    raise _BoundaryError("workspace_already_exists", str(ws))
                kernel.verify()
            else:
                info = ws.lstat()
                if not stat.S_ISDIR(info.st_mode) or root._identity(info) != workspace_identity:
                    raise _BoundaryError("workspace_identity_changed", str(ws))
            cli_candidate.verify()
            receipt, process = processes.invoke(argv, cli_cwd, deadline, service)
            sink.record_cli(receipt, process, readiness=readiness)
            return receipt

        def cli(argv: list[str]) -> CliReceipt:
            nonlocal service, startup_error, startup_timed_out, workspace_identity
            try:
                receipt = invoke(argv, time.monotonic() + deadline_seconds)
                if argv[4] == "init" and receipt.ok:
                    payload = _unique_object(receipt.stdout)
                    if payload.get("workspace") != str(ws) or payload.get("state") != str(
                        ws / "state"
                    ):
                        raise _BoundaryError("init_workspace_boundary", str(ws))
                    if payload.get("provenance") != "synthetic":
                        raise KernelStartError("init_not_synthetic")
                    info = ws.lstat()
                    if (
                        not stat.S_ISDIR(info.st_mode)
                        or (ws / "state").is_symlink()
                        or not (ws / "state").is_dir()
                        or os.path.lexists(sock)
                    ):
                        raise _BoundaryError("init_workspace_boundary", str(ws))
                    workspace_identity = root._identity(info)
                    root.verify()
                    deadline = time.monotonic() + kernel_start_timeout
                    kernel.verify()
                    service = processes.spawn(
                        [str(kernel.path), "serve", "--state", str(ws / "state")],
                        kernel_cwd,
                        _CHILD_ENV,
                    )
                    _wait_ready(
                        processes,
                        service,
                        sock,
                        lambda limit: invoke(
                            [*prefix, "--workspace", str(ws), "status"], limit, readiness=True
                        ),
                        deadline,
                    )
                return receipt
            except _BoundaryError as exc:
                known_violations.append(str(exc))
                raise
            except Exception as exc:
                if len(argv) > 4 and argv[4] == "init":
                    startup_error = f"{type(exc).__name__}: {exc}"
                    startup_timed_out = isinstance(exc, _KernelStartTimeout)
                errors.append(f"{type(exc).__name__}: {exc}")
                raise

        obs = pins.run_e1(
            pins.E1Spec(
                seed=spec,
                private_parent=str(private),
                seed_grant=pins.SeedGrant(
                    allow_first_activation=True, grant_id="real-e1-diagnostic"
                ),
                variant=variant,
                harness="opencode",
                task_class="T1",
                case_id=case_id,
            ),
            cli,
            sink,
        )
        processes.check_interrupt()
    except _BoundaryError as exc:
        known_violations.append(str(exc))
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        processes.close()

    # Spawn recording can fail after Popen but before returning the child.
    if service is None:
        service = next((p for p in processes.children if p.argv[1:2] == ["serve"]), None)
    cleanup = (
        dict(service.cleanup)
        if service is not None
        else {
            "started": False,
            "pid": None,
            "reaped": None,
        }
    )
    if service is not None:
        cleanup.update(
            socket_path=str(sock),
            socket_exists_after_stop=os.path.lexists(sock),
            socket_after_stop_is_socket=_is_socket_path(sock),
            socket_listener="not_probed_after_stop",
            startup_timed_out=startup_timed_out,
        )
        if cleanup["was_running"] is not True or not cleanup["signals_sent"]:
            errors.append("kernel_exited_early")
        elif cleanup["expired_cleanup_stages"] or cleanup["returncode"] not in (0, -signal.SIGTERM):
            errors.append("kernel_shutdown_anomaly")
        if cleanup["output_truncated"]:
            errors.append("kernel_output_limit")
    all_processes = [p.cleanup for p in processes.children]
    if any(not _cleanup_ok(facts) for facts in all_processes):
        errors.append("process_cleanup_unconfirmed")

    observed = obs.get("observed", {}) if isinstance(obs, dict) else {}
    verdict = orchestrator.evaluate_case_outcome("E1", obs) if obs is not None else "BLOCKED"
    if sink is not None:
        try:
            if service is not None:
                for name, data in service.data.items():
                    cleanup[f"raw_{name}"] = sink.record_raw(f"kernel-{name}.bin", bytes(data))
            sink.finish()
        except OSError as exc:
            sink.errors.append(str(exc))
        errors.extend(f"evidence_io: {error}" for error in sink.errors)
    if obs is not None:
        obs["evidence_refs"] = [ref for ref in obs.get("evidence_refs", []) if ref.get("path")]
        for source in (obs, observed):
            violations = source.get("violations")
            if isinstance(violations, (list, tuple)):
                known_violations.extend(v for v in violations if isinstance(v, str))
    kernel_facts = {
        **(service.facts() if service else {"started": False}),
        "startup_error": startup_error,
        "cleanup": cleanup,
    }
    try:
        _write_json(case_dir / "kernel.json", kernel_facts)
    except OSError as exc:
        errors.append(f"evidence_io: {exc}")

    reason = "; ".join(errors) or observed.get("preflight_error")
    if known_violations or verdict == "FAIL":
        verdict = "FAIL"
    elif errors or reason is not None:
        verdict = "BLOCKED"
    receipts_summary = {}
    if isinstance(obs, dict) and isinstance(obs.get("receipts"), dict):
        for name, value in obs["receipts"].items():
            if isinstance(value, dict):
                receipts_summary[name] = {
                    key: value[key]
                    for key in ("verdict", "error_code", "mismatch", "missing", "extra", "rejected")
                    if key in value
                }
    metadata = case_dir / "cli-metadata.jsonl"
    return {
        "variant": variant,
        "case_id": case_id,
        "diagnostic": True,
        "formal": False,
        "synthetic": True,
        "verdict": verdict,
        "reason": reason or ("; ".join(known_violations) or None),
        "errors": errors,
        "violations": list(dict.fromkeys(known_violations)),
        "kernel_startup_error": startup_error,
        "observed_summary": observed,
        "receipts_summary": receipts_summary,
        "cleanup": cleanup,
        "kernel": kernel_facts,
        "processes": all_processes,
        "workspace": str(ws),
        "cli_metadata_log": str(metadata) if metadata.is_file() else None,
        "cli_receipts_count": len(sink.cli) if sink is not None else 0,
        "observations": obs,
    }


def _overall_verdict(results: list[dict[str, Any]]) -> str:
    if any(item.get("verdict") == "FAIL" for item in results):
        return "FAIL"
    if not results or any(item.get("verdict") != "PASS" for item in results):
        return "BLOCKED"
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
            f"rc={cleanup.get('returncode')} reaped={cleanup.get('reaped')} socket_after_stop="
            f"{cleanup.get('socket_exists_after_stop')}"
        )
        observed = json.dumps(
            item.get("observed_summary") or {}, ensure_ascii=False, sort_keys=True
        )
        lines.append(
            f"| {item['variant']} | {item['case_id']} | {item['verdict']} | "
            f"{item.get('reason') or ''} | `{observed}` | {cleanup_bits} |"
        )
    processes = [p for item in results for p in item["processes"]]
    workspace_cleanup = report.get("workspace_cleanup") or {}
    lines.extend(
        [
            "",
            f"- runner signal: {report.get('runner_signal')}",
            f"- variants not run: {report.get('not_run')}",
            f"- run error: {report.get('error')}",
            "",
            "## Cleanup",
            "",
            f"- process groups fully accounted for: {sum(_cleanup_ok(p) for p in processes)}/{len(processes)}.",
            f"- workspace: removed={workspace_cleanup.get('removed')} "
            f"kept={workspace_cleanup.get('kept')} "
            f"residual_exists={workspace_cleanup.get('residual_exists')} "
            f"error={workspace_cleanup.get('error')}",
            "- evidence directory: kept. RESULT.json is the completion record.",
            "",
            "## Limitations",
            "",
            "- diagnostic only; no harness, model, network, root or formal matrix;",
            "- not formal C-1 evidence; C-1 remains unmet.",
            "",
        ]
    )
    return "\n".join(lines)


def _emit(verdict: str, **details: Any) -> int:
    payload = {
        "schema": SCHEMA,
        "diagnostic": True,
        "formal": False,
        "synthetic": True,
        "verdict": verdict,
        "exit_code": EXIT[verdict],
        **details,
    }
    sys.stdout.write(json.dumps(payload, sort_keys=True, ensure_ascii=False) + "\n")
    return EXIT[verdict]


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise DiagnosticError("invalid_argument", message)


def _merge_option(cli_value: Any, config: dict[str, Any], key: str, default: Any) -> Any:
    return config.get(key, default) if cli_value is None else cli_value


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--config", help="optional JSON config with explicit inputs")
    parser.add_argument("--kernel", help="absolute path to the approved kernel binary")
    parser.add_argument(
        "--cli-prefix", nargs="+", help="absolute path to approved CLI followed by version"
    )
    parser.add_argument("--kernel-sha256", help="independently approved kernel digest")
    parser.add_argument("--cli-sha256", help="independently approved CLI executable digest")
    parser.add_argument("--evidence-dir", help="new evidence directory outside the repository")
    parser.add_argument("--workspace-base", help="parent for the short temporary run root")
    parser.add_argument("--variant", choices=(*VARIANTS, "all"))
    parser.add_argument("--deadline-seconds", type=float)
    parser.add_argument("--kernel-start-timeout", type=float)
    parser.add_argument("--cleanup-timeout", type=float)
    parser.add_argument("--keep-workspace", action="store_true", default=None)
    parser.add_argument(
        "--allow-real-diagnostic", action="store_true", help="explicit opt-in for this invocation"
    )

    try:
        args = parser.parse_args(argv)
        config = _load_config(args.config)
        if not args.allow_real_diagnostic:
            raise DiagnosticError(
                "allow_real_diagnostic_required", "pass --allow-real-diagnostic for this invocation"
            )

        def option(key: str, default: Any = None) -> Any:
            return _merge_option(getattr(args, key), config, key, default)

        variant = _validate_variant(option("variant", "all"))
        kernel = _Candidate.check(option("kernel"), args.kernel_sha256, "kernel")
        cli = _Candidate.check(_validate_cli_prefix(option("cli_prefix")), args.cli_sha256, "cli")
        deadline_seconds = _positive_timeout(option("deadline_seconds", 30.0), "deadline_seconds")
        kernel_start_timeout = _positive_timeout(
            option("kernel_start_timeout", 10.0), "kernel_start_timeout"
        )
        cleanup_timeout = _positive_timeout(option("cleanup_timeout", 5.0), "cleanup_timeout")
        keep = option("keep_workspace", False)
        if type(keep) is not bool:
            raise DiagnosticError("invalid_argument", "keep_workspace must be boolean")
        evidence_root = _validate_evidence_dir(option("evidence_dir"))
        workspace_base = _validate_workspace_base(option("workspace_base"))
        run_root, workspace_source = _new_run_root(workspace_base)
        if _inside(evidence_root, run_root) or _inside(run_root, evidence_root):
            raise DiagnosticError("workspace_evidence_overlap", str(run_root))
    except DiagnosticError as exc:
        return _emit("BLOCKED", **exc.to_dict())
    except (OSError, ValueError, OverflowError) as exc:
        return _emit("BLOCKED", reason="preflight_error", detail=str(exc))

    variants = VARIANTS if variant == "all" else (variant,)
    settings = {
        "kernel": str(kernel.path),
        "kernel_sha256": kernel.sha256,
        "cli_prefix": [str(cli.path), "version"],
        "cli_sha256": cli.sha256,
        "evidence_dir": str(evidence_root),
        "workspace_run_root": str(run_root),
        "workspace_base": str(workspace_base) if workspace_base is not None else None,
        "workspace_source": workspace_source,
        "variant": variant,
        "keep_workspace": keep,
        "deadline_seconds": deadline_seconds,
        "kernel_start_timeout": kernel_start_timeout,
        "cleanup_timeout": cleanup_timeout,
        "allow_real_diagnostic": True,
    }
    with _interrupts() as received, ExitStack() as stack:
        try:
            _ensure_new_dir(evidence_root)
            if workspace_base is not None and run_root.parent == workspace_base:
                workspace_base.mkdir(mode=0o700, exist_ok=True)
            root = _RunRoot(run_root, stack)
        except (DiagnosticError, OSError) as exc:
            return _emit(
                "BLOCKED",
                reason="directory_setup",
                detail=str(exc),
                workspace_run_root=str(run_root),
            )

        results: list[dict[str, Any]] = []
        run_error = None
        preserve = False
        try:
            _write_diagnostic_marker(evidence_root, settings)
            (evidence_root / "cases").mkdir(mode=0o700)
            for name in variants:
                if received:
                    break
                # If the variant exits without a process receipt, retain the root.
                preserve = True
                result = _run_variant(
                    variant=name,
                    case_id=f"e1-{name}",
                    evidence_root=evidence_root,
                    root=root,
                    kernel=kernel,
                    cli_candidate=cli,
                    received=received,
                    deadline_seconds=deadline_seconds,
                    kernel_start_timeout=kernel_start_timeout,
                    cleanup_timeout=cleanup_timeout,
                )
                results.append(result)
                preserve = any(not _cleanup_ok(facts) for facts in result["processes"])
                if (
                    preserve
                    or result["verdict"] == "BLOCKED"
                    or result["errors"]
                    or result["violations"]
                ):
                    break
        except Exception as exc:
            run_error = f"{type(exc).__name__}: {exc}"
        finally:
            workspace_cleanup = root.cleanup(keep=keep, preserve=preserve)

        for item in results:
            cleanup = item["cleanup"]
            cleanup["workspace"] = workspace_cleanup
            if cleanup.get("socket_path"):
                cleanup["socket_exists_after_workspace_cleanup"] = (
                    os.path.lexists(cleanup["socket_path"])
                    if workspace_cleanup["identity_verified"]
                    and not workspace_cleanup["boundary_violation"]
                    else None
                )
            if workspace_cleanup["boundary_violation"]:
                item["violations"].append(workspace_cleanup["error"])
                item["verdict"] = "FAIL"
            elif workspace_cleanup["error"] and item["verdict"] != "FAIL":
                item["verdict"] = "BLOCKED"
            if workspace_cleanup["error"]:
                item["reason"] = "; ".join(
                    filter(None, (item["reason"], workspace_cleanup["error"]))
                )

        overall = _overall_verdict(results)
        if workspace_cleanup["boundary_violation"]:
            overall = "FAIL"
        elif overall != "FAIL" and (
            received or run_error or len(results) != len(variants) or workspace_cleanup["error"]
        ):
            overall = "BLOCKED"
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
            "run": settings,
            "workspace_cleanup": workspace_cleanup,
            "results": results,
            "error": run_error,
            "runner_signal": received[0] if received else None,
            "not_run": list(variants[len(results) :]),
        }
        try:
            _write_new_text(
                evidence_root / "SUMMARY.md", _summary_markdown(results=results, report=report)
            )
            _write_json(evidence_root / "RESULT.json", report)
        except OSError as exc:
            report["overall_verdict"] = "FAIL" if overall == "FAIL" else "BLOCKED"
            report["publication_error"] = str(exc)
            return _emit(
                report["overall_verdict"], reason="evidence_io", detail=str(exc), report=report
            )
        return _emit(
            overall,
            result=str(evidence_root / "RESULT.json"),
            summary=str(evidence_root / "SUMMARY.md"),
            reason=run_error or workspace_cleanup["error"],
        )


__all__ = [
    "DiagnosticError",
    "KernelStartError",
    "SCHEMA",
    "VARIANTS",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
