"""Linux isolation primitives for ADR-0043 D1. No authorization or dispatch here."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, suppress
from datetime import UTC, datetime
from pathlib import Path

from molt.core.hash import content_hash

BACKEND = "bwrap"
OUTPUT_LIMIT = 64 * 1024
_HOST_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
_PRIVATE = {
    "HOME": "/tmp/home", "XDG_CONFIG_HOME": "/tmp/config", "XDG_CACHE_HOME": "/tmp/cache",
    "XDG_STATE_HOME": "/tmp/state", "XDG_DATA_HOME": "/tmp/data",
    "XDG_RUNTIME_DIR": "/tmp/runtime", "TMPDIR": "/tmp/temp",
}
_OPTIONAL_ENV = {
    "TERM": ("dumb", "xterm", "xterm-256color"), "TZ": ("UTC",),
    "OPENCODE_DISABLE_MODELS_FETCH": ("1",), "OPENCODE_DISABLE_AUTOUPDATE": ("1",),
    "OPENCODE_DISABLE_DEFAULT_PLUGINS": ("1",),
}


class SandboxUnavailable(RuntimeError):
    reason = reason_code = "sandbox_unavailable"

    def __init__(self, detail: str, *, possibly_sent: bool = False):
        self.detail = detail
        self.possibly_sent = possibly_sent
        super().__init__(f"{self.reason}: {detail}")


def _digest(value) -> str:
    return "sha256:" + content_hash(value)


def _open_dir(stack: ExitStack, path: Path) -> int:
    if not path.is_absolute() or ".." in path.parts or len(path.parts) < 2:
        raise SandboxUnavailable("unsafe_directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    stack.callback(os.close, fd)
    for component in path.parts[1:]:
        fd = os.open(component, flags, dir_fd=fd)
        stack.callback(os.close, fd)
    return fd


def _bwrap_options(snapshot_fd: str, work_fd: str, env_extra: dict) -> list[str]:
    if any(k not in _OPTIONAL_ENV or v not in _OPTIONAL_ENV[k] for k, v in env_extra.items()):
        raise ValueError("unsupported sandbox environment")
    options = [
        "--die-with-parent", "--new-session", "--unshare-user", "--disable-userns",
        "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup",
        "--unshare-net", "--cap-drop", "ALL",
    ]
    # Do not expose /etc wholesale: it may contain host authentication material.
    for path in ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache"):
        if os.path.exists(path):
            options.extend(["--ro-bind", path, path])
    options.extend([
        "--dev", "/dev", "--proc", "/proc", "--size", str(64 << 20), "--tmpfs", "/tmp",
        "--ro-bind-fd", snapshot_fd, "/snapshot", "--bind-fd", work_fd, "/workspace",
        "--chdir", "/workspace", "--clearenv",
    ])
    for directory in _PRIVATE.values():
        options.extend(["--perms", "0700", "--dir", directory])
    for key, value in sorted((_HOST_ENV | _PRIVATE | env_extra).items()):
        options.extend(["--setenv", key, value])
    return [*options, "--remount-ro", "/"]


def _capture(process: subprocess.Popen, timeout: float) -> dict:
    """Drain both pipes concurrently. Hash all bytes, retaining only a prefix."""
    deadline = time.monotonic() + timeout
    buffers = {key: bytearray() for key in ("stdout", "stderr")}
    hashes = {key: hashlib.sha256() for key in buffers}
    sizes = dict.fromkeys(buffers, 0)
    timed_out = False
    try:
        with selectors.DefaultSelector() as selector:
            for key in buffers:
                selector.register(getattr(process, key), selectors.EVENT_READ, key)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(BACKEND, timeout)
                for ready, _ in selector.select(remaining):
                    chunk = os.read(ready.fd, 65536)
                    if not chunk:
                        selector.unregister(ready.fd)
                        continue
                    key = ready.data
                    hashes[key].update(chunk)
                    sizes[key] += len(chunk)
                    buffers[key].extend(chunk[:OUTPUT_LIMIT - len(buffers[key])])
            process.wait(timeout=max(0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    digests = {key + "_digest": "sha256:" + h.hexdigest() for key, h in hashes.items()}
    result = {"exit_code": process.returncode, "timed_out": timed_out, **digests,
              "output_digest": _digest(digests)}
    for key, data in buffers.items():
        result[key] = data.decode("utf-8", errors="replace")
        result[key + "_truncated"] = sizes[key] > len(data)
    return result


def _launch(binary, argv, snapshot, work, timeout, extra):
    if snapshot.is_relative_to(work) or work.is_relative_to(snapshot):
        raise SandboxUnavailable("overlapping_directories")
    with ExitStack() as stack:
        snap_fd = _open_dir(stack, snapshot)
        work_fd = _open_dir(stack, work)
        info = os.fstat(work_fd)
        if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700
                or os.listdir(work_fd) or os.path.samestat(info, os.fstat(snap_fd))):
            raise SandboxUnavailable("unsafe_workdir")
        options = _bwrap_options("snapshot", "workdir", extra)
        # Stable configuration identity independent of transient fd numbers.
        config_digest = _digest({
            "options": options,
            "snapshot_root": str(snapshot), "workdir": str(work), "timeout_seconds": timeout,
        })
        options[options.index("--ro-bind-fd") + 1] = str(snap_fd)
        options[options.index("--bind-fd") + 1] = str(work_fd)
        reader, writer = os.pipe2(os.O_NONBLOCK)
        stack.callback(os.close, reader)
        stack.callback(os.close, writer)
        command = [binary, "--json-status-fd", str(writer), *options, "--", *argv]
        started = datetime.now(UTC).isoformat()
        with subprocess.Popen(
            command, env=_HOST_ENV, cwd="/", start_new_session=True,
            pass_fds=(snap_fd, work_fd, writer), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) as process:
            try:
                result = _capture(process, timeout)
            except OSError as exc:
                raise SandboxUnavailable("sandbox_io_failed", possibly_sent=True) from exc
        finished = datetime.now(UTC).isoformat()
        try:
            status = [json.loads(line) for line in os.read(reader, 65536).splitlines()]
        except BlockingIOError:
            status = []
        except (OSError, ValueError, RecursionError) as exc:
            raise SandboxUnavailable("backend_setup_failed", possibly_sent=True) from exc
        if not all(isinstance(entry, dict) for entry in status):
            raise SandboxUnavailable("backend_setup_failed", possibly_sent=True)
        # Killing bwrap on timeout can prevent its final status write.
        if not result["timed_out"] and (
            not any(type(e.get("child-pid")) is int and e["child-pid"] > 0 for e in status)
            or not any(type(e.get("exit-code")) is int and e["exit-code"] == result["exit_code"]
                       for e in status)
        ):
            raise SandboxUnavailable("backend_setup_failed", possibly_sent=True)
        return dict(result, started_at=started, finished_at=finished, config_digest=config_digest)


def _backend():
    if sys.platform != "linux" or os.geteuid() == 0:
        raise SandboxUnavailable("requires_unprivileged_linux")
    binary = shutil.which(BACKEND, path=_HOST_ENV["PATH"])
    if not binary:
        raise SandboxUnavailable("backend_missing")
    version = subprocess.run([binary, "--version"], env=_HOST_ENV, check=True,
                             capture_output=True, text=True, timeout=5).stdout.strip()
    if not re.fullmatch(r"bubblewrap [0-9]+(?:\.[0-9]+)+", version):
        raise SandboxUnavailable("invalid_version")
    return binary, version


def probe_sandbox_capabilities() -> dict:
    """Run the actual isolation profile before allowing any caller command."""
    result = {"backend": BACKEND, "available": False, "reason_code": SandboxUnavailable.reason,
              "user_namespace": False, "self_test": False, "child_isolation": False}
    try:
        binary, version = _backend()
        result.update(version=version, executable=binary)
        namespace = subprocess.run(["unshare", "--user", "/usr/bin/true"], env=_HOST_ENV,
                                   capture_output=True, timeout=5, check=False)
        result["user_namespace"] = namespace.returncode == 0
        with tempfile.TemporaryDirectory() as directory:
            snapshot, work = Path(directory) / "snapshot", Path(directory) / "work"
            snapshot.mkdir(mode=0o700)
            work.mkdir(mode=0o700)
            test = _launch(binary, ["/usr/bin/true"], snapshot, work, 5, {})
            result["self_test"] = not test["timed_out"] and test["exit_code"] == 0
            if not result["user_namespace"] or not result["self_test"]:
                return dict(result, detail="isolation_check_failed")
            try:
                child = probe_child_isolation(snapshot_root=snapshot, workdir=work)
                result["child_isolation"] = child["passed"] is True
                result["child_checks"] = child.get("checks", {})
            except Exception:
                return dict(result, detail="child_probe_failed")
            if not result["child_isolation"]:
                return dict(result, detail="child_isolation_failed")
    except SandboxUnavailable as exc:
        return dict(result, detail=exc.detail)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return dict(result, detail="probe_failed")
    return dict(result, available=True, reason_code=None)


def run_in_sandbox(argv, *, snapshot_root, workdir, timeout_seconds=30, env_extra=None) -> dict:
    """Run a command only inside an available backend. Never replay on failure."""
    if (not isinstance(argv, (tuple, list)) or not argv
            or any(not isinstance(a, str) or "\0" in a for a in argv) or not argv[0]):
        raise ValueError("invalid command")
    argv = list(argv)
    if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0):
        raise ValueError("invalid timeout")
    capabilities = probe_sandbox_capabilities()
    if not capabilities["available"]:
        raise SandboxUnavailable(capabilities.get("detail", "probe_failed"))
    return _run(capabilities["executable"], capabilities["version"], argv, snapshot_root, workdir,
                timeout_seconds, dict(env_extra or {}))


def _run(binary, version, argv, snapshot_root, workdir, timeout_seconds, env_extra):
    try:
        result = _launch(binary, argv, Path(snapshot_root), Path(workdir), timeout_seconds, env_extra)
    except OSError as exc:
        raise SandboxUnavailable("sandbox_io_failed") from exc
    receipt = {key: result[key] for key in (
        "config_digest", "started_at", "finished_at", "exit_code", "timed_out", "output_digest",
        "stdout_digest", "stderr_digest",
    )}
    receipt.update(backend=BACKEND, version=version, argv_digest=_digest(argv),
                   timeout_seconds=timeout_seconds)
    receipt["sandbox_receipt_ref"] = _digest(receipt)
    return dict(result, sandbox_receipt=receipt)


# Both interpreters run inside bwrap. The host supplies only namespace IDs.
_PARENT = """
import json, os, subprocess, sys
host = json.loads(sys.argv[1])
parent = {k: os.readlink('/proc/self/ns/' + k) for k in host}
sys.exit(subprocess.call([sys.executable, '-I', '-c', sys.argv[2], sys.argv[1], json.dumps(parent)]))
"""
_CHILD = """
import errno, json, os, socket, stat, sys, tempfile
host, parent = map(json.loads, sys.argv[1:])
child = {k: os.readlink('/proc/self/ns/' + k) for k in host}
def blocked(path):
    try:
        with tempfile.NamedTemporaryFile(dir=path):
            return False
    except OSError as exc:
        return (exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM)
                and bool(os.statvfs(path).f_flag & os.ST_RDONLY))
with tempfile.NamedTemporaryFile(dir='/workspace') as output:
    writable = output.write(b'synthetic') == 9
private = ['HOME', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR', 'XDG_CACHE_HOME',
           'XDG_DATA_HOME', 'XDG_STATE_HOME']
checks = {
    'same_namespaces': child == parent,
    'isolated_namespaces': all(child[k] != host[k] for k in host),
    'network_isolated': {name for _, name in socket.if_nameindex()} == {'lo'},
    'snapshot_read_only': blocked('/snapshot'),
    'system_read_only': blocked('/usr'),
    'root_read_only': blocked('/'),
    'work_writable': writable,
    'private_dirs': all(stat.S_IMODE(os.stat(os.environ[k]).st_mode) == 0o700 for k in private),
    'no_credentials': set(os.environ) <= set(private + ['LANG','PATH','PWD','LC_CTYPE']),
}
print(json.dumps(checks))
sys.exit(0 if all(checks.values()) else 1)
"""


def probe_child_isolation(*, snapshot_root, workdir) -> dict:
    """Check a sandbox-born child against both its parent and the host."""
    try:
        host = {k: os.readlink("/proc/self/ns/" + k)
                for k in ("pid", "net", "ipc", "uts", "mnt", "user", "cgroup")}
    except OSError as exc:
        raise SandboxUnavailable("namespace_ids_unavailable") from exc
    # Fixed probe only. The public command entry point requires this check to pass.
    result = _run(
        *_backend(),
        ["/usr/bin/python3", "-I", "-c", _PARENT, json.dumps(host), _CHILD],
        snapshot_root, workdir, 10, {},
    )
    try:
        checks = json.loads(result["stdout"])
    except ValueError:
        checks = {}
    expected = {"same_namespaces", "isolated_namespaces", "network_isolated", "snapshot_read_only",
                "system_read_only", "root_read_only", "work_writable", "private_dirs", "no_credentials"}
    if (not isinstance(checks, dict) or checks.keys() != expected
            or not all(type(v) is bool for v in checks.values())):
        checks = {}
    passed = (not result["timed_out"] and result["exit_code"] == 0
              and bool(checks) and all(checks.values()))
    return {"passed": passed, "checks": checks, "sandbox_receipt": result["sandbox_receipt"]}
