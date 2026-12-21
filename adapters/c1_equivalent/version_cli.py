"""Public-CLI adapter for C1-IA/1 S1 offline diagnosis.

Invokes an explicitly supplied ``version`` CLI executable prefix as a
subprocess, capturing raw stdout/stderr bytes, exit status or signal, timeout
state, duration, argv, cwd and an allowlisted environment. Pure standard
library: no in-process import of the target project, no network modules and
no direct transaction endpoint access.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

DEFAULT_PREFIX = ("molt", "version")
FIXED_ENV_KEYS = ("PATH", "LANG", "LC_ALL")
DEFAULT_PATH = "/usr/bin:/bin"


class CliArgumentError(ValueError):
    """Rejected argv, workspace or environment input."""


def _check_str(value: object, label: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise CliArgumentError(f"{label} must be a string")
    if not allow_empty and not value:
        raise CliArgumentError(f"{label} must not be empty")
    if "\x00" in value:
        raise CliArgumentError(f"{label} must not contain NUL")
    return value


def _check_workspace(workspace: str) -> str:
    value = _check_str(workspace, "workspace")
    if value.strip() != value or not value.strip():
        raise CliArgumentError("workspace must be a non-empty path without outer whitespace")
    return value


def _normalize_prefix(prefix: Sequence[str] | None) -> tuple[str, ...]:
    if prefix is None:
        return DEFAULT_PREFIX
    if isinstance(prefix, (str, bytes)) or not isinstance(prefix, Sequence):
        raise CliArgumentError("executable_prefix must be a sequence of strings")
    items: list[str] = []
    for index, item in enumerate(prefix):
        items.append(_check_str(item, f"executable_prefix[{index}]"))
    if not items:
        raise CliArgumentError("executable_prefix must not be empty")
    return tuple(items)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class CliReceipt:
    """Immutable capture of one public CLI invocation."""

    argv: tuple[str, ...]
    cwd: str
    env_allowlist: dict[str, str]
    exit_code: int | None
    signal: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool
    duration_ms: int
    error: str | None = None

    @property
    def ok(self) -> bool:
        return (
            self.exit_code == 0
            and self.signal is None
            and not self.timed_out
            and self.error is None
        )

    def to_evidence(self) -> dict[str, Any]:
        payload = {
            "argv": list(self.argv),
            "cwd": self.cwd,
            "env_allowlist": dict(sorted(self.env_allowlist.items())),
            "exit_code": self.exit_code,
            "signal": self.signal,
            "stdout_sha256": _sha256(self.stdout),
            "stderr_sha256": _sha256(self.stderr),
            "stdout_size": len(self.stdout),
            "stderr_size": len(self.stderr),
            "timed_out": self.timed_out,
            "duration_ms": self.duration_ms,
            "ok": self.ok,
            "error": self.error,
        }
        return payload

    def canonical_bytes(self) -> bytes:
        return json.dumps(
            self.to_evidence(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("ascii")

    def canonical_digest(self) -> str:
        return _sha256(self.canonical_bytes())


def build_version_argv(
    workspace: str,
    *args: str,
    executable_prefix: Sequence[str] | None = None,
) -> list[str]:
    """Build ``<prefix> --workspace W <args...>`` without shell parsing.

    ``executable_prefix`` defaults to ``("molt", "version")``. Callers may pass
    an explicit executable path or e.g. ``(sys.executable, "-m", "molt",
    "version")`` for offline tests; the first element is the executable.
    """

    workspace_value = _check_workspace(workspace)
    prefix = _normalize_prefix(executable_prefix)
    argv = [*prefix, "--workspace", workspace_value]
    for index, arg in enumerate(args):
        argv.append(_check_str(arg, f"argument[{index}]"))
    return argv


def _build_env(env_allowlist: Mapping[str, str] | None) -> dict[str, str]:
    env: dict[str, str] = {
        "PATH": os.environ.get("PATH") or DEFAULT_PATH,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    if env_allowlist is None:
        return env
    if not isinstance(env_allowlist, Mapping):
        raise CliArgumentError("env_allowlist must be a mapping")
    for key, value in env_allowlist.items():
        _check_str(key, "env key")
        _check_str(value, f"env[{key}]", allow_empty=True)
        if "=" in key:
            raise CliArgumentError("env key must not contain '='")
        env[key] = value
    return env


def _as_signal(returncode: int | None) -> tuple[int | None, int | None]:
    if returncode is None:
        return None, None
    if returncode < 0:
        return None, -returncode
    return returncode, None


def invoke(
    workspace: str,
    argv: Sequence[str],
    deadline_seconds: float | None = None,
    env_allowlist: Mapping[str, str] | None = None,
    executable_prefix: Sequence[str] | None = None,
) -> CliReceipt:
    """Run one public CLI argv and return a receipt instead of raising.

    Timeouts kill the child and still return a receipt (``timed_out=True``).
    Launch failures are captured in ``error`` rather than propagated.
    """

    _check_workspace(workspace)
    if isinstance(argv, (str, bytes)) or not isinstance(argv, Sequence):
        raise CliArgumentError("argv must be a list of strings")
    command = [_check_str(item, f"argv[{index}]") for index, item in enumerate(argv)]
    if not command:
        raise CliArgumentError("argv must not be empty")
    if os.sep in command[0] and not os.path.isabs(command[0]):
        raise CliArgumentError("argv[0] executable path must be absolute")
    if executable_prefix is not None:
        prefix = _normalize_prefix(executable_prefix)
        if tuple(command[: len(prefix)]) != prefix:
            raise CliArgumentError("argv does not start with executable_prefix")
    if deadline_seconds is not None:
        if isinstance(deadline_seconds, bool) or not isinstance(
            deadline_seconds, (int, float)
        ):
            raise CliArgumentError("deadline_seconds must be a number")
        if deadline_seconds <= 0:
            raise CliArgumentError("deadline_seconds must be positive")

    env = _build_env(env_allowlist)
    cwd = os.getcwd()
    started = time.monotonic()
    timed_out = False
    error: str | None = None
    stdout = b""
    stderr = b""
    returncode: int | None = None
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            close_fds=True,
        )
    except OSError as exc:
        error = f"{type(exc).__name__}: {exc}"
    else:
        try:
            stdout, stderr = process.communicate(timeout=deadline_seconds)
            returncode = process.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            try:
                stdout, stderr = process.communicate()
            except OSError as exc:  # pragma: no cover - defensive
                error = f"{type(exc).__name__}: {exc}"
            returncode = None
    duration_ms = int((time.monotonic() - started) * 1000)
    if timed_out:
        exit_code, signal = None, None
    else:
        exit_code, signal = _as_signal(returncode)
    return CliReceipt(
        argv=tuple(command),
        cwd=cwd,
        env_allowlist=dict(sorted(env.items())),
        exit_code=exit_code,
        signal=signal,
        stdout=bytes(stdout or b""),
        stderr=bytes(stderr or b""),
        timed_out=timed_out,
        duration_ms=duration_ms,
        error=error,
    )


__all__ = [
    "CliArgumentError",
    "CliReceipt",
    "DEFAULT_PREFIX",
    "build_version_argv",
    "invoke",
]
