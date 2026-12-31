"""Narrow synthetic execution boundary for M5-S3b (ADR-0042 D5).

Only fixed, trusted synthetic task handlers are supported:

- ``read_files``: read declared files from a read-only export of the fixed
  Snapshot tree and return their content digests;
- ``write_file``: write one declared file inside the isolated temporary work
  directory and return its digest.

No arbitrary shell command, user Python code, external adapter or real
Harness call is accepted. Task schema is exact: unknown types or fields are
rejected.

Isolation primitives used here:

- the Snapshot tree is exported into a private temporary directory and made
  read-only (``0400`` files, ``0500`` directories);
- an independent temporary work directory with private ``HOME``/``XDG_*``
  (``0700``, cleaned up afterwards);
- a minimal environment whitelist that never inherits credentials or
  ``*_KEY``/``*_TOKEN`` variables;
- no network access path in any handler;
- ``rlimit`` (CPU, FSIZE, NOFILE, CORE, AS) applied in the child plus a wall
  clock timeout;
- resource access constrained by directory fds and stepwise
  ``openat(..., O_NOFOLLOW)`` with identity (``st_dev/st_ino/type/nlink``)
  and content-digest verification against the plan; symlinks, hard links,
  path replacement, intermediate directory replacement and declaration/
  action mismatches are rejected as ``resource_mismatch``.

Capability statement: ``rlimit`` does not provide filesystem permission
isolation and does not provide network isolation; directory fds only
constrain operations that go through this access path. This is **not** a
general sandbox for untrusted programs or external Harnesses; those require
the OS-level isolation planned for S3c. If a required primitive is missing
the executor reports ``sandbox_unavailable`` and never falls back to direct
host execution.
"""

from __future__ import annotations

import hashlib
import json
import os
import select
import shutil
import signal
import stat
import tempfile
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from molt import permissions
from molt.consumption import AuthorizedExecution, ConsumptionConflict
from molt.core.hash import canonical_json_bytes, sha256_bytes

RECEIPT_FORMAT = "molt.isolated-execution-receipt/1"
SNAPSHOT_TREE_DOMAIN = "molt.synthetic-snapshot-tree/1"
OUTPUT_DOMAIN = "molt.synthetic-output/1"
EXECUTOR_REF = "molt.synthetic-handler/1"

TASK_READ_FILES = "read_files"
TASK_WRITE_FILE = "write_file"
TASK_TYPES = (TASK_READ_FILES, TASK_WRITE_FILE)

MAX_RESOURCES = permissions.MAX_RESOURCES
MAX_CONTENT_BYTES = 512 * 1024
MAX_SNAPSHOT_FILE_BYTES = 16 * 1024 * 1024
MAX_RESULT_BYTES = 256 * 1024
DEFAULT_TIMEOUT_SECONDS = 5.0
MAX_TIMEOUT_SECONDS = 30.0

DEFAULT_LIMITS = {
    "RLIMIT_CPU": 2,
    "RLIMIT_FSIZE": 1024 * 1024,
    "RLIMIT_NOFILE": 64,
    "RLIMIT_CORE": 0,
    "RLIMIT_AS": 256 * 1024 * 1024,
}

REASON_COMPLETED = "completed"
REASON_FAILED = "failed"
REASON_TIMEOUT = "wall_timeout"
REASON_RESOURCE_MISMATCH = "resource_mismatch"
REASON_SANDBOX_UNAVAILABLE = "sandbox_unavailable"
REASON_TASK_INVALID = "task_invalid"
REASON_HANDLER_ERROR = "handler_error"

CAPABILITIES = {
    "synthetic_tasks_only": True,
    "arbitrary_code": False,
    "real_adapter": False,
    "os_level_isolation": False,
    "filesystem_permission_isolation": False,
    "network_isolation": False,
    "directory_fd_constrained": True,
    "rlimit_enforced": True,
    "read_only_snapshot_view": True,
    "env_whitelist": True,
    "notes": (
        "rlimit does not isolate filesystem or network; directory fds only "
        "constrain operations that go through this access interface; not a "
        "general sandbox for untrusted programs"
    ),
}

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_FILE_WRITE_FLAGS = (
    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
)

try:  # pragma: no cover - platform availability probe
    import resource as _resource
except ImportError:  # pragma: no cover
    _resource = None


class IsolatedExecutorError(ValueError):
    """Base class for isolated executor errors."""


class IsolatedTaskInvalid(IsolatedExecutorError):
    """Task schema or handler request is invalid."""


class _InvalidResource(IsolatedTaskInvalid):
    """Malformed or escaping workspace resource."""


class SandboxUnavailable(IsolatedExecutorError):
    """A required isolation primitive is unavailable; never degrade."""


class ResourceMismatch(IsolatedExecutorError):
    """Declared resources differ from actual verified resources."""

    def __init__(self, evidence: dict | None = None):
        self.evidence = evidence or {}
        super().__init__(
            f"resource_mismatch: {self.evidence.get('reason', 'mismatch')}",
        )


class _Mismatch(Exception):
    def __init__(self, reason: str, **details):
        self.reason = reason
        self.details = details
        super().__init__(reason)


class _SandboxPrimitiveError(RuntimeError):
    pass


def _identity(info: os.stat_result) -> dict:
    return {
        "dev": info.st_dev,
        "ino": info.st_ino,
        "mode": info.st_mode,
        "type": (
            "file" if stat.S_ISREG(info.st_mode)
            else "dir" if stat.S_ISDIR(info.st_mode)
            else "other"
        ),
        "nlink": info.st_nlink,
        "size": info.st_size if stat.S_ISREG(info.st_mode) else None,
    }


def _identity_matches(expected: dict, info: os.stat_result, kind: str) -> bool:
    current = _identity(info)
    if current["type"] != kind or expected.get("type") != kind:
        return False
    for key in ("dev", "ino", "mode", "nlink"):
        if expected.get(key) != current[key]:
            return False
    if kind == "file" and expected.get("size") != current["size"]:
        return False
    return True


def check_sandbox_primitives() -> list[str]:
    """Return the list of missing required isolation primitives (empty = ok)."""
    missing: list[str] = []
    if not os.path.isdir("/proc/self/fd"):
        missing.append("/proc/self/fd")
    if not hasattr(os, "fork"):
        missing.append("os.fork")
    if not hasattr(os, "open"):
        missing.append("os.open")
    else:
        supports = getattr(os, "supports_dir_fd", set())
        if os.open not in supports:
            missing.append("openat(dir_fd)")
    for name in ("O_NOFOLLOW", "O_DIRECTORY", "O_CLOEXEC"):
        if not hasattr(os, name):
            missing.append(name)
    if (os.stat not in os.supports_dir_fd or os.mkdir not in os.supports_dir_fd
            or os.stat not in os.supports_follow_symlinks or os.listdir not in os.supports_fd):
        missing.append("fd-relative filesystem operations")
    if not hasattr(os, "fchdir"):
        missing.append("os.fchdir")
    if not hasattr(os, "waitpid") or not hasattr(os, "kill"):
        missing.append("waitpid/kill")
    if _resource is None:
        missing.append("resource")
    else:
        for name in DEFAULT_LIMITS:
            if not hasattr(_resource, name):
                missing.append(name)
        if not hasattr(_resource, "getrlimit") or not hasattr(
            _resource, "setrlimit",
        ):
            missing.append("setrlimit")
    return missing


def _validate_timeout(value) -> float:
    if value is None:
        return DEFAULT_TIMEOUT_SECONDS
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise IsolatedExecutorError("timeout_seconds must be a number")
    timeout = float(value)
    if not (0.05 <= timeout <= MAX_TIMEOUT_SECONDS):
        raise IsolatedExecutorError(
            f"timeout_seconds must be between 0.05 and {MAX_TIMEOUT_SECONDS}",
        )
    return timeout


def validate_task(task) -> dict:
    """Strictly validate one fixed synthetic task schema."""
    if not isinstance(task, dict):
        raise IsolatedTaskInvalid("task must be a mapping")
    if any(not isinstance(key, str) for key in task):
        raise IsolatedTaskInvalid("task keys must be strings")
    task_type = task.get("type")
    if not isinstance(task_type, str) or task_type not in TASK_TYPES:
        raise IsolatedTaskInvalid("unknown task type")
    if task_type == TASK_READ_FILES:
        if set(task) != {"type", "files"}:
            raise IsolatedTaskInvalid("read_files accepts only type and files")
        raw_files = task["files"]
        if not isinstance(raw_files, (list, tuple)) or not (
            1 <= len(raw_files) <= MAX_RESOURCES
        ):
            raise IsolatedTaskInvalid("files must be a non-empty bounded list")
        resources: list[str] = []
        seen: set[str] = set()
        for item in raw_files:
            try:
                normalized = permissions.normalize_resource(item)
            except permissions.PermissionInvalid:
                raise _InvalidResource("files contains an invalid resource") from None
            if normalized in seen:
                raise IsolatedTaskInvalid("files must not contain duplicates")
            seen.add(normalized)
            resources.append(normalized)
        resources.sort()
        return {"type": TASK_READ_FILES, "resources": resources, "files": resources}
    if set(task) != {"type", "path", "content"}:
        raise IsolatedTaskInvalid("write_file accepts only type, path and content")
    path = task["path"]
    try:
        normalized_path = permissions.normalize_resource(path)
    except permissions.PermissionInvalid:
        raise _InvalidResource("path is not a valid workspace resource") from None
    content = task["content"]
    if not isinstance(content, str):
        raise IsolatedTaskInvalid("content must be a string")
    try:
        encoded = content.encode("utf-8")
    except UnicodeEncodeError:
        raise IsolatedTaskInvalid("content is not valid UTF-8") from None
    if len(encoded) > MAX_CONTENT_BYTES:
        raise IsolatedTaskInvalid("content exceeds the size limit")
    return {
        "type": TASK_WRITE_FILE,
        "resources": [normalized_path],
        "path": normalized_path,
        "content": content,
    }


def _resource_parts(resource: str) -> list[str]:
    try:
        normalized = permissions.normalize_resource(resource)
    except permissions.PermissionInvalid:
        raise _Mismatch("invalid_resource", resource=resource) from None
    return normalized[len("workspace:"):].split("/")


def _open_dir_child(parent_fd: int, name: str, *, expected: dict | None = None) -> int:
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise _Mismatch("directory_open_failed", name=name, errno=exc.errno) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise _Mismatch("directory_unsafe", name=name)
        if expected is not None and not _identity_matches(expected, info, "dir"):
            raise _Mismatch("directory_identity_mismatch", name=name)
        try:
            named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError:
            raise _Mismatch("directory_name_unsafe", name=name) from None
        if not os.path.samestat(named, info):
            raise _Mismatch("directory_replaced", name=name)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_file_in(parent_fd: int, name: str, *, expected: dict | None = None) -> int:
    try:
        fd = os.open(name, _FILE_READ_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise _Mismatch("file_open_failed", name=name, errno=exc.errno) from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
        ):
            raise _Mismatch("file_unsafe", name=name, nlink=info.st_nlink)
        if expected is not None and not _identity_matches(expected, info, "file"):
            raise _Mismatch("file_identity_mismatch", name=name)
        try:
            named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError:
            raise _Mismatch("file_name_unsafe", name=name) from None
        if not os.path.samestat(named, info):
            raise _Mismatch("file_replaced", name=name)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_fd_bytes(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
        if offset > limit:
            raise _Mismatch("file_too_large", offset=offset)
    return b"".join(chunks)


def _plan_read_entry(root_fd: int, resource: str) -> dict:
    parts = _resource_parts(resource)
    current = root_fd
    opened: list[int] = []
    dir_identities: list[dict] = []
    try:
        for segment in parts[:-1]:
            try:
                fd = _open_dir_child(current, segment)
            except _Mismatch as exc:
                raise _Mismatch(
                    f"path_{exc.reason}", resource=resource, details=exc.details,
                ) from None
            if current != root_fd:
                opened.append(current)
            dir_identities.append(_identity(os.fstat(fd)))
            current = fd
        file_fd = _open_file_in(current, parts[-1])
        try:
            info = os.fstat(file_fd)
            content = _read_fd_bytes(file_fd, MAX_SNAPSHOT_FILE_BYTES)
        finally:
            os.close(file_fd)
        return {
            "resource": resource,
            "parts": parts,
            "dir_identities": dir_identities,
            "file_identity": _identity(info),
            "content_digest": "sha256:" + hashlib.sha256(content).hexdigest(),
            "size": len(content),
        }
    finally:
        for fd in opened:
            if fd != root_fd:
                os.close(fd)
        if current != root_fd:
            os.close(current)


def _verify_read_entry(root_fd: int, entry: dict) -> dict:
    parts = entry["parts"]
    current = root_fd
    opened: list[int] = []
    try:
        for index, segment in enumerate(parts[:-1]):
            expected = entry["dir_identities"][index]
            fd = _open_dir_child(current, segment, expected=expected)
            if current != root_fd:
                opened.append(current)
            current = fd
        file_fd = _open_file_in(
            current, parts[-1], expected=entry["file_identity"],
        )
        try:
            content = _read_fd_bytes(file_fd, MAX_SNAPSHOT_FILE_BYTES)
            if len(content) != entry["size"]:
                raise _Mismatch("file_size_changed", resource=entry["resource"])
            digest = "sha256:" + hashlib.sha256(content).hexdigest()
            if digest != entry["content_digest"]:
                raise _Mismatch("file_content_changed", resource=entry["resource"])
            # Check the name and every parent again after reading the pinned fd.
            if _plan_read_entry(root_fd, entry["resource"]) != entry:
                raise _Mismatch("path_changed_during_read", resource=entry["resource"])
            return {
                "resource": entry["resource"],
                "digest": digest,
                "size": len(content),
            }
        finally:
            os.close(file_fd)
    finally:
        for fd in opened:
            if fd != root_fd:
                os.close(fd)
        if current != root_fd:
            os.close(current)


def _walk_snapshot_entries(root_fd: int, identities: dict | None = None) -> list[list]:
    entries: list[list] = []
    total_bytes = 0

    def walk(dfd: int, prefix: str) -> None:
        nonlocal total_bytes
        if prefix.count("/") >= 48:
            raise _Mismatch("snapshot_too_deep")
        try:
            names = sorted(os.listdir(dfd))
        except OSError:
            raise _Mismatch("snapshot_list_failed", path=prefix or ".") from None
        if len(names) > 4096:
            raise _Mismatch("snapshot_too_many_entries", path=prefix or ".")
        for name in names:
            if len(entries) >= 4096:
                raise _Mismatch("snapshot_too_many_entries")
            rel = f"{prefix}/{name}" if prefix else name
            try:
                info = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                raise _Mismatch("snapshot_stat_failed", path=rel) from None
            expected = _identity(info)
            if identities is not None:
                identities[rel] = expected
            if stat.S_ISDIR(info.st_mode):
                child = _open_dir_child(dfd, name, expected=expected)
                try:
                    entries.append([rel, "dir", 0, ""])
                    walk(child, rel)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink != 1:
                    raise _Mismatch("snapshot_hardlink", path=rel)
                fd = _open_file_in(dfd, name, expected=expected)
                try:
                    content = _read_fd_bytes(fd, MAX_SNAPSHOT_FILE_BYTES)
                finally:
                    os.close(fd)
                total_bytes += len(content)
                if total_bytes > 64 * 1024 * 1024:
                    raise _Mismatch("snapshot_too_large")
                entries.append([
                    rel, "file", len(content),
                    hashlib.sha256(content).hexdigest(),
                ])
            else:
                raise _Mismatch(
                    "snapshot_non_regular", path=rel,
                    mode=stat.S_IFMT(info.st_mode),
                )

    walk(root_fd, "")
    return entries


def _open_snapshot_root(path: Path) -> int:
    # NOFOLLOW on an absolute pathname protects only its last component.
    if not path.is_absolute() or ".." in path.parts:
        raise OSError("unsafe snapshot path")
    fd = os.open(path.anchor, _DIR_FLAGS)
    try:
        for segment in path.parts[1:]:
            child = os.open(segment, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        if os.fstat(fd).st_uid != os.getuid():
            raise OSError("unsafe snapshot owner")
        return fd
    except BaseException:
        os.close(fd)
        raise


def compute_snapshot_tree_digest(root: Path | str) -> str:
    """Return the canonical digest of one exported Snapshot tree.

    Symlinks, hard links and non-regular entries are rejected with
    ``ResourceMismatch``. The digest covers relative paths, entry types and
    file content hashes/sizes.
    """
    root_path = Path(root)
    try:
        root_fd = _open_snapshot_root(root_path)
    except (OSError, ValueError):
        raise ResourceMismatch({"reason": "snapshot_root_missing"}) from None
    try:
        if not stat.S_ISDIR(os.fstat(root_fd).st_mode):
            raise ResourceMismatch({"reason": "snapshot_root_not_directory"})
        try:
            entries = _walk_snapshot_entries(root_fd)
        except _Mismatch as exc:
            raise ResourceMismatch({"reason": exc.reason, **exc.details}) from None
    finally:
        os.close(root_fd)
    payload = {"format": SNAPSHOT_TREE_DOMAIN, "entries": entries}
    return "sha256:" + sha256_bytes(canonical_json_bytes(payload))


def _export_snapshot(source_fd: int, dest_parent_fd: int, name: str) -> int:
    """Copy a validated snapshot tree into ``dest_parent_fd/name`` (0700)."""
    os.mkdir(name, mode=0o700, dir_fd=dest_parent_fd)
    dest_fd = _open_dir_child(dest_parent_fd, name)

    remaining = 4096
    budget = 64 * 1024 * 1024

    def copy(dfd_src: int, dfd_dst: int, depth: int = 0) -> None:
        nonlocal remaining, budget
        if depth > 48:
            raise _Mismatch("snapshot_too_deep")
        names = sorted(os.listdir(dfd_src))
        remaining -= len(names)
        if remaining < 0:
            raise _Mismatch("snapshot_too_many_entries")
        for entry_name in names:
            try:
                info = os.stat(
                    entry_name, dir_fd=dfd_src, follow_symlinks=False,
                )
            except OSError:
                raise _Mismatch("snapshot_stat_failed", path=entry_name) from None
            if stat.S_ISDIR(info.st_mode):
                child_src = _open_dir_child(dfd_src, entry_name)
                try:
                    os.mkdir(entry_name, mode=0o700, dir_fd=dfd_dst)
                    child_dst = _open_dir_child(dfd_dst, entry_name)
                    try:
                        copy(child_src, child_dst, depth + 1)
                    finally:
                        os.close(child_dst)
                finally:
                    os.close(child_src)
            elif stat.S_ISREG(info.st_mode):
                if info.st_nlink != 1:
                    raise _Mismatch("snapshot_hardlink", path=entry_name)
                src_fd = _open_file_in(dfd_src, entry_name)
                try:
                    content = _read_fd_bytes(src_fd, MAX_SNAPSHOT_FILE_BYTES)
                finally:
                    os.close(src_fd)
                budget -= len(content)
                if budget < 0:
                    raise _Mismatch("snapshot_too_large")
                dst_fd = os.open(
                    entry_name,
                    _FILE_WRITE_FLAGS,
                    0o600,
                    dir_fd=dfd_dst,
                )
                try:
                    view = memoryview(content)
                    written = 0
                    while written < len(view):
                        written += os.write(dst_fd, view[written:])
                    os.fchmod(dst_fd, 0o400)
                finally:
                    os.close(dst_fd)
            else:
                raise _Mismatch(
                    "snapshot_non_regular", path=entry_name,
                    mode=stat.S_IFMT(info.st_mode),
                )

    try:
        copy(source_fd, dest_fd)
    except BaseException:
        os.close(dest_fd)
        raise
    return dest_fd


def _harden_snapshot_permissions(snapshot_fd: int) -> None:
    """Set directories 0500 and files 0400 bottom-up after the copy."""

    def harden(dfd: int) -> None:
        for name in sorted(os.listdir(dfd)):
            info = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = _open_dir_child(dfd, name)
                try:
                    harden(child)
                    os.fchmod(child, 0o500)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                fd = _open_file_in(dfd, name)
                try:
                    os.fchmod(fd, 0o400)
                finally:
                    os.close(fd)
            else:
                raise _Mismatch("snapshot_non_regular", path=name)

    harden(snapshot_fd)
    os.fchmod(snapshot_fd, 0o500)


def _digest_dir_fd(root_fd: int, identities: dict | None = None) -> str:
    entries = _walk_snapshot_entries(root_fd, identities)
    payload = {"format": SNAPSHOT_TREE_DOMAIN, "entries": entries}
    return "sha256:" + sha256_bytes(canonical_json_bytes(payload))


def _plan_write_entry(work_fd: int, resource: str, content: bytes) -> dict:
    parts = _resource_parts(resource)
    # Prepare the private directories now so the child never has to accept
    # an unplanned directory that appeared between planning and execution.
    current = os.dup(work_fd)
    try:
        for segment in parts[:-1]:
            os.mkdir(segment, mode=0o700, dir_fd=current)
            child = _open_dir_child(current, segment)
            os.close(current)
            current = child
    except OSError as exc:
        raise _Mismatch("write_parent_unsafe", resource=resource) from exc
    finally:
        os.close(current)
    current = os.dup(work_fd)
    identities = []
    try:
        for segment in parts[:-1]:
            child = _open_dir_child(current, segment)
            os.close(current)
            current = child
            identities.append(_identity(os.fstat(current)))
    finally:
        os.close(current)
    return {
        "resource": resource, "parts": parts,
        "work_root_identity": _identity(os.fstat(work_fd)),
        "dir_identities": identities,
        "content_digest": "sha256:" + hashlib.sha256(content).hexdigest(),
        "size": len(content),
    }


def _execute_write_entry(work_fd: int, entry: dict, content: bytes) -> dict:
    if not _identity_matches(entry["work_root_identity"], os.fstat(work_fd), "dir"):
        raise _Mismatch("work_root_changed")
    parts = entry["parts"]
    current = os.dup(work_fd)
    try:
        for segment, expected in zip(parts[:-1], entry["dir_identities"], strict=True):
            child = _open_dir_child(current, segment, expected=expected)
            os.close(current)
            current = child
        target = os.open(parts[-1], _FILE_WRITE_FLAGS, 0o600, dir_fd=current)
        try:
            if os.write(target, content) != len(content):
                raise _Mismatch("write_short")
            os.fsync(target)
            identity = _identity(os.fstat(target))
        finally:
            os.close(target)
    except OSError as exc:
        raise _Mismatch("write_target_unsafe", resource=entry["resource"]) from exc
    finally:
        os.close(current)
    plan = dict(entry, file_identity=identity)
    del plan["work_root_identity"]
    return _verify_read_entry(work_fd, plan)


def _child_environment(base_dir: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": str(base_dir / "home"),
        "TMPDIR": str(base_dir / "tmp"),
        "XDG_CONFIG_HOME": str(base_dir / "xdg-config"),
        "XDG_CACHE_HOME": str(base_dir / "xdg-cache"),
        "XDG_DATA_HOME": str(base_dir / "xdg-data"),
        "XDG_STATE_HOME": str(base_dir / "xdg-state"),
        "XDG_RUNTIME_DIR": str(base_dir / "xdg-runtime"),
    }


def _apply_child_limits() -> None:
    if _resource is None:
        raise RuntimeError("resource module unavailable")
    for name, value in DEFAULT_LIMITS.items():
        if not hasattr(_resource, name):
            raise RuntimeError(f"missing {name}")
        limit = getattr(_resource, name)
        soft, hard = _resource.getrlimit(limit)
        if soft != _resource.RLIM_INFINITY:
            value = min(value, soft)
        if hard != _resource.RLIM_INFINITY:
            value = min(value, hard)
        _resource.setrlimit(limit, (value, value))


def _child_handler(
    task: dict,
    snapshot_fd: int,
    work_fd: int,
    read_plans: list[dict],
    write_plan: dict | None,
    write_content: bytes | None,
    base_dir: Path,
) -> dict:
    env = _child_environment(base_dir)
    os.environ.clear()
    os.environ.update(env)
    try:
        _apply_child_limits()
    except Exception as exc:  # noqa: BLE001 - fail closed, never degrade
        raise _SandboxPrimitiveError(str(exc)) from exc
    os.fchdir(work_fd)
    try:
        if task["type"] == TASK_READ_FILES:
            results = [
                _verify_read_entry(snapshot_fd, entry) for entry in read_plans
            ]
            return {"status": "completed", "payload": {"files": results}}
        if write_plan is None or write_content is None:
            raise _Mismatch("write_plan_missing")
        result = _execute_write_entry(work_fd, write_plan, write_content)
        return {"status": "completed", "payload": {"file": result}}
    except _Mismatch as exc:
        return {
            "status": "resource_mismatch",
            "reason": exc.reason,
            "evidence": exc.details,
        }


def _write_child_result(fd: int, payload: dict) -> None:
    raw = canonical_json_bytes(payload) + b"\n"
    if len(raw) > MAX_RESULT_BYTES + 1:
        raise ValueError("child result too large")
    view = memoryview(raw)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


def _run_child(
    task: dict,
    snapshot_fd: int,
    work_fd: int,
    read_plans: list[dict],
    write_plan: dict | None,
    write_content: bytes | None,
    base_dir: Path,
    timeout: float,
) -> dict:
    read_fd, write_fd = os.pipe()
    try:
        pid = os.fork()
    except BaseException:
        os.close(read_fd)
        os.close(write_fd)
        raise
    if pid == 0:  # pragma: no cover - exercised through parent assertions
        outcome: dict = {"status": "failed", "reason": REASON_HANDLER_ERROR}
        try:
            # fork inherits even CLOEXEC descriptors. Keep only private roots
            # and the result pipe, including when the caller redirected stdio.
            try:
                try:
                    for name in os.listdir("/proc/self/fd"):
                        fd = int(name)
                        if fd not in (snapshot_fd, work_fd, write_fd):
                            with suppress(OSError):
                                os.close(fd)
                except OSError as exc:
                    raise _SandboxPrimitiveError("descriptor enumeration unavailable") from exc
                outcome = _child_handler(
                    task, snapshot_fd, work_fd, read_plans, write_plan,
                    write_content, base_dir,
                )
            except _Mismatch as exc:
                outcome = {
                    "status": "resource_mismatch",
                    "reason": exc.reason,
                    "evidence": exc.details,
                }
            except _SandboxPrimitiveError as exc:
                outcome = {
                    "status": "sandbox_unavailable",
                    "reason": REASON_SANDBOX_UNAVAILABLE,
                    "evidence": {"error": type(exc).__name__},
                }
            except BaseException as exc:  # noqa: BLE001
                outcome = {
                    "status": "failed",
                    "reason": REASON_HANDLER_ERROR,
                    "evidence": {"error_type": type(exc).__name__},
                }
            try:
                _write_child_result(write_fd, outcome)
            except BaseException:
                pass
        finally:
            os._exit(0 if outcome.get("status") == "completed" else 3)
    os.close(write_fd)
    chunks: list[bytes] = []
    deadline = time.monotonic() + timeout
    timed_out = False
    status = None
    try:
        while status is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            ready, _, _ = select.select([read_fd], [], [], min(remaining, 0.05))
            if ready:
                chunk = os.read(read_fd, 65536)
                if chunk:
                    chunks.append(chunk)
                    if sum(map(len, chunks)) > MAX_RESULT_BYTES + 1:
                        break
                    continue
            done, observed = os.waitpid(pid, os.WNOHANG)
            if done == pid:
                status = observed
                # A concurrent fork can temporarily retain another write end.
                os.set_blocking(read_fd, False)
                with suppress(BlockingIOError):
                    while chunk := os.read(read_fd, 65536):
                        chunks.append(chunk)
    finally:
        os.close(read_fd)
        if status is None:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
            _, status = os.waitpid(pid, 0)
    raw = b"".join(chunks)
    if timed_out:
        return {
            "status": "timeout",
            "reason": REASON_TIMEOUT,
            "exit_code": None,
        }
    try:
        exit_code = os.waitstatus_to_exitcode(status)
    except Exception:  # noqa: BLE001
        exit_code = None
    payload = None
    try:
        if raw.endswith(b"\n"):
            payload = json.loads(raw.split(b"\n", 1)[0])
    except (ValueError, UnicodeDecodeError):
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("status"), str):
        return {
            "status": "failed",
            "reason": "child_protocol_invalid",
            "exit_code": exit_code,
            "evidence": {"result_bytes": len(raw)},
        }
    if payload["status"] == "completed" and exit_code != 0:
        return {"status": "failed", "reason": REASON_HANDLER_ERROR, "exit_code": exit_code}
    payload = dict(payload)
    payload["exit_code"] = exit_code
    return payload


def _cleanup_tree(path: Path) -> None:
    for dirpath, _dirnames, _filenames in os.walk(path, topdown=True):
        try:
            os.chmod(dirpath, 0o700)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


def _output_digest(task_type: str, payload: dict) -> str:
    body = {
        "format": OUTPUT_DOMAIN,
        "task_type": task_type,
        "payload": payload,
    }
    return "sha256:" + sha256_bytes(canonical_json_bytes(body))


def _receipt(
    authorized: AuthorizedExecution,
    *,
    status: str,
    reason: str | None,
    exit_code,
    output_digest: str | None,
    started_at: datetime,
    finished_at: datetime,
    evidence: dict,
    terminal_status: str | None,
    terminal_error: str | None = None,
) -> dict:
    sandbox_receipt_payload = {
        "format": RECEIPT_FORMAT,
        "run_id": authorized.run_id,
        "dispatch_request_id": authorized.dispatch_request_id,
        "execution_object_digest": authorized.execution_object_digest,
        "status": status,
        "reason": reason,
        "evidence": evidence,
    }
    sandbox_receipt_ref = (
        "sha256:" + sha256_bytes(canonical_json_bytes(sandbox_receipt_payload))
    )
    return {
        "format": RECEIPT_FORMAT,
        "run_id": authorized.run_id,
        "session_id": authorized.session_id,
        "checkpoint_id": authorized.checkpoint_id,
        "dispatch_request_id": authorized.dispatch_request_id,
        "approval_id": authorized.approval_id,
        "snapshot": authorized.snapshot,
        "snapshot_id": authorized.snapshot,
        "content_digest": authorized.content_digest,
        "descriptor_digest": authorized.descriptor_record_digest,
        "binding_digest": authorized.binding_record_digest,
        "session_binding_record_digest": authorized.session_binding_record_digest,
        "policy_digest": authorized.policy_digest,
        "request_digest": authorized.request_digest,
        "execution_object_digest": authorized.execution_object_digest,
        "executor_ref": EXECUTOR_REF,
        "adapter_ref": None,
        "sandbox_receipt_ref": sandbox_receipt_ref,
        "status": status,
        "reason": reason,
        "exit_code": exit_code,
        "output_digest": output_digest,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "evidence": evidence,
        "evidence_refs": [
            "execution_object_digest:" + authorized.execution_object_digest,
            "consumption_record_digest:" + authorized.consumption_record_digest,
            "intent_record_digest:" + authorized.intent_record_digest,
            "dispatch_request_id:" + authorized.dispatch_request_id,
            "sandbox_receipt_ref:" + sandbox_receipt_ref,
        ],
        "evidence_details": {
            "consumption_record_digest": authorized.consumption_record_digest,
            "intent_record_digest": authorized.intent_record_digest,
        },
        "capabilities": dict(CAPABILITIES),
        "missing_semantics": {
            "adapter_ref": "null means no real adapter was used",
            "exit_code": "null means the exit code was not observed",
            "output_digest": "null means no output was produced/receipt lacks it",
        },
        "synthetic": True,
        "terminal_status": terminal_status,
        "terminal_error": terminal_error,
        "dispatch_authorized": False,
        "execution_authorized": False,
        "execution_proof": False,
    }


def execute_authorized(
    authorized: AuthorizedExecution,
    task,
    *,
    snapshot_root: Path | str,
    timeout_seconds: float | None = None,
) -> dict:
    """Execute one fixed synthetic task against a claimed authorization.

    The authorization is claimed exactly once; a second call conflicts. The
    execution verifies the exported Snapshot digest, builds and verifies a
    directory-fd resource plan and runs the fixed handler in a forked child
    with rlimit, wall timeout, private temp directories and a minimal
    environment. It records one terminal dispatch status and returns a
    receipt. Rejections (``task_invalid``, ``resource_mismatch``,
    ``sandbox_unavailable``) never execute the handler and never fall back to
    direct host execution.
    """
    if type(authorized) is not AuthorizedExecution:
        raise IsolatedExecutorError("authorized must be an AuthorizedExecution")
    timeout = _validate_timeout(timeout_seconds)
    started_at = datetime.now(UTC)
    authorized.claim_execution()
    evidence: dict = {
        "task_type": None,
        "timeout_seconds": timeout,
        "capabilities": dict(CAPABILITIES),
    }

    def finish(
        *,
        status: str,
        reason: str | None,
        exit_code=None,
        output_digest: str | None = None,
        terminal_status: str = "failed",
    ) -> dict:
        terminal_error = None
        try:
            authorized.record_terminal(terminal_status)
        except ConsumptionConflict:
            raise
        except Exception as exc:  # noqa: BLE001 - report terminal failures
            terminal_error = str(exc)
            terminal_status = None
            status = "unknown"
            reason = "terminal_record_failed"
        finished_at = datetime.now(UTC)
        return _receipt(
            authorized,
            status=status,
            reason=reason,
            exit_code=exit_code,
            output_digest=output_digest,
            started_at=started_at,
            finished_at=finished_at,
            evidence=evidence,
            terminal_status=terminal_status,
            terminal_error=terminal_error,
        )

    missing = check_sandbox_primitives()
    if missing:
        evidence["missing_primitives"] = missing
        return finish(
            status="sandbox_unavailable",
            reason=REASON_SANDBOX_UNAVAILABLE,
        )
    try:
        normalized_task = validate_task(task)
    except _InvalidResource as exc:
        evidence["reason"] = str(exc)
        return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)
    except IsolatedTaskInvalid as exc:
        evidence["reason"] = str(exc)
        return finish(status="rejected", reason=REASON_TASK_INVALID)
    evidence["task_type"] = normalized_task["type"]
    expected_resources = (
        tuple(normalized_task["resources"])
        if normalized_task["type"] == TASK_READ_FILES
        else (normalized_task["path"],)
    )
    if normalized_task["type"] == TASK_READ_FILES:
        if authorized.action != "fs.read" or expected_resources != authorized.resources:
            evidence["declared_resources"] = list(expected_resources)
            evidence["authorized_resources"] = list(authorized.resources)
            return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)
    else:
        if authorized.action != "fs.write" or expected_resources != authorized.resources:
            evidence["declared_resources"] = list(expected_resources)
            evidence["authorized_resources"] = list(authorized.resources)
            return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)

    if normalized_task["type"] == TASK_WRITE_FILE:
        payload_digest = "sha256:" + sha256_bytes(normalized_task["content"].encode("utf-8"))
        if payload_digest != authorized.run_ref:
            evidence["reason"] = "write_content_not_approved"
            return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)
    snapshot_path = Path(snapshot_root)
    try:
        base_dir = Path(tempfile.mkdtemp(prefix="molt-iso-"))
    except OSError:
        return finish(status="sandbox_unavailable", reason=REASON_SANDBOX_UNAVAILABLE)
    snapshot_fd = -1
    work_fd = -1
    try:
        os.chmod(base_dir, 0o700)
        for name in (
            "home", "tmp", "xdg-config", "xdg-cache", "xdg-data",
            "xdg-state", "xdg-runtime", "work",
        ):
            target = base_dir / name
            target.mkdir(mode=0o700)
            os.chmod(target, 0o700)
        try:
            source_fd = _open_snapshot_root(snapshot_path)
        except (OSError, ValueError):
            evidence["reason"] = "snapshot_root_unavailable"
            return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)
        try:
            try:
                source_plan = {"": _identity(os.fstat(source_fd))}
                source_digest = _digest_dir_fd(source_fd, source_plan)
            except _Mismatch as exc:
                evidence["reason"] = f"snapshot_{exc.reason}"
                evidence.update(exc.details)
                return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)
            if source_digest != authorized.content_digest:
                evidence["reason"] = "snapshot_content_mismatch"
                evidence["actual_content_digest"] = source_digest
                evidence["authorized_content_digest"] = authorized.content_digest
                return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)
            base_fd = os.open(base_dir, _DIR_FLAGS)
            try:
                try:
                    snapshot_fd = _export_snapshot(source_fd, base_fd, "snapshot")
                    exported_digest = _digest_dir_fd(snapshot_fd)
                    if exported_digest != authorized.content_digest:
                        evidence["reason"] = "snapshot_export_mismatch"
                        return finish(
                            status="rejected", reason=REASON_RESOURCE_MISMATCH,
                        )
                    _harden_snapshot_permissions(snapshot_fd)
                    work_fd = _open_dir_child(base_fd, "work")
                except _Mismatch as exc:
                    evidence["reason"] = f"snapshot_export_{exc.reason}"
                    evidence.update(exc.details)
                    return finish(
                        status="rejected", reason=REASON_RESOURCE_MISMATCH,
                    )
            finally:
                os.close(base_fd)
        finally:
            os.close(source_fd)

        read_plans: list[dict] = []
        write_plan: dict | None = None
        write_content: bytes | None = None
        try:
            if normalized_task["type"] == TASK_READ_FILES:
                read_plans = [
                    _plan_read_entry(snapshot_fd, resource)
                    for resource in normalized_task["resources"]
                ]
            else:
                write_content = normalized_task["content"].encode("utf-8")
                write_plan = _plan_write_entry(
                    work_fd, normalized_task["path"], write_content,
                )
        except _Mismatch as exc:
            evidence["reason"] = f"plan_{exc.reason}"
            evidence.update(exc.details)
            return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)

        if _digest_dir_fd(snapshot_fd) != authorized.content_digest:
            raise _Mismatch("snapshot_changed_during_planning")
        evidence["env_keys"] = sorted(_child_environment(base_dir).keys())
        evidence["resource_count"] = len(read_plans) or 1
        outcome = _run_child(
            normalized_task,
            snapshot_fd,
            work_fd,
            read_plans,
            write_plan,
            write_content,
            base_dir,
            timeout,
        )
        # Pinned descriptors constrain the actual read. Reopen the declared
        # source to detect replacement even by a byte-identical tree.
        if outcome.get("status") == "completed":
            try:
                reopened = _open_snapshot_root(snapshot_path)
                try:
                    actual = {"": _identity(os.fstat(reopened))}
                    if (_digest_dir_fd(reopened, actual) != source_digest
                            or actual != source_plan):
                        raise _Mismatch("snapshot_replaced")
                finally:
                    os.close(reopened)
            except OSError as exc:
                raise _Mismatch("snapshot_replaced") from exc
        status = outcome.get("status")
        if status == "completed":
            payload = outcome.get("payload")
            if not isinstance(payload, dict):
                evidence["reason"] = "payload_invalid"
                return finish(status="failed", reason=REASON_HANDLER_ERROR)
            evidence["payload"] = payload
            output_digest = _output_digest(
                normalized_task["type"], payload,
            )
            return finish(
                status="completed",
                reason=REASON_COMPLETED,
                exit_code=outcome.get("exit_code"),
                output_digest=output_digest,
                terminal_status="completed",
            )
        if status == "resource_mismatch":
            evidence["reason"] = outcome.get("reason")
            evidence["details"] = outcome.get("evidence") or {}
            return finish(
                status="rejected",
                reason=REASON_RESOURCE_MISMATCH,
                exit_code=outcome.get("exit_code"),
            )
        if status == "sandbox_unavailable":
            evidence["details"] = outcome.get("evidence") or {}
            return finish(
                status="sandbox_unavailable",
                reason=REASON_SANDBOX_UNAVAILABLE,
                exit_code=outcome.get("exit_code"),
            )
        if status == "timeout":
            return finish(
                status="timeout",
                reason=REASON_TIMEOUT,
                exit_code=outcome.get("exit_code"),
            )
        evidence["reason"] = outcome.get("reason")
        if outcome.get("evidence"):
            evidence["details"] = outcome["evidence"]
        return finish(
            status="failed",
            reason=outcome.get("reason") or REASON_FAILED,
            exit_code=outcome.get("exit_code"),
        )
    except (_Mismatch, UnicodeError) as exc:
        evidence["reason"] = getattr(exc, "reason", "snapshot_filename_invalid")
        return finish(status="rejected", reason=REASON_RESOURCE_MISMATCH)
    except OSError as exc:
        evidence["errno"] = exc.errno
        return finish(status="sandbox_unavailable", reason=REASON_SANDBOX_UNAVAILABLE)
    finally:
        if work_fd >= 0:
            with suppress(OSError):
                os.close(work_fd)
        if snapshot_fd >= 0:
            with suppress(OSError):
                os.close(snapshot_fd)
        _cleanup_tree(base_dir)


__all__ = [
    "CAPABILITIES",
    "DEFAULT_LIMITS",
    "EXECUTOR_REF",
    "IsolatedExecutorError",
    "IsolatedTaskInvalid",
    "MAX_CONTENT_BYTES",
    "OUTPUT_DOMAIN",
    "RECEIPT_FORMAT",
    "REASON_COMPLETED",
    "REASON_FAILED",
    "REASON_HANDLER_ERROR",
    "REASON_RESOURCE_MISMATCH",
    "REASON_SANDBOX_UNAVAILABLE",
    "REASON_TASK_INVALID",
    "REASON_TIMEOUT",
    "ResourceMismatch",
    "SNAPSHOT_TREE_DOMAIN",
    "SandboxUnavailable",
    "TASK_READ_FILES",
    "TASK_TYPES",
    "TASK_WRITE_FILE",
    "check_sandbox_primitives",
    "compute_snapshot_tree_digest",
    "execute_authorized",
    "validate_task",
]
