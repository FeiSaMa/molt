"""Persistent namespaces for one-shot local write approvals."""

import fcntl
import os
import re
import stat
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import claim
from .model import ClaimError

_WRITES = "writes"
_MARKER = ".namespace.claim"
_INTENT = {"kind": "adapter-v0-write-namespace"}
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _canonical(state_dir: str | Path) -> Path:
    root = Path(state_dir)
    if not root.is_absolute() or os.fspath(state_dir) != str(root.resolve(strict=True)):
        raise ClaimError("state directory must be a canonical absolute path")
    return root


def _check_directory(fd: int, path: str | Path, *, dir_fd: int | None = None) -> None:
    opened = os.fstat(fd)
    entry = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    if (not os.path.samestat(opened, entry) or not stat.S_ISDIR(entry.st_mode)
            or entry.st_uid != os.geteuid() or stat.S_IMODE(entry.st_mode) != 0o700):
        raise ClaimError("write namespace directory changed or is not private")


def _marker_id(writes_fd: int, *, sync: bool = False) -> str:
    marker = claim.load(_MARKER, dir_fd=writes_fd, sync=sync)
    namespace_id = marker["owner_token"]
    if (marker["state"] != "intent" or marker["intent_digest"] != claim.intent_digest(_INTENT)
            or not re.fullmatch(r"[0-9a-f]{32}", namespace_id)):
        raise claim.ClaimCorrupt("invalid write namespace marker")
    return namespace_id


@dataclass(frozen=True)
class WriteNamespace:
    root: Path
    namespace_id: str
    root_fd: int
    writes_fd: int

    def _check_entries(self) -> None:
        _canonical(self.root)
        _check_directory(self.root_fd, self.root)
        _check_directory(self.writes_fd, _WRITES, dir_fd=self.root_fd)

    def revalidate(self) -> None:
        """Check the live namespace and confirm its marker through writes_fd."""
        try:
            self._check_entries()
            if _marker_id(self.writes_fd) != self.namespace_id:
                raise claim.ClaimCorrupt("write namespace ID changed")
            self._check_entries()
        except ClaimError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            raise ClaimError("cannot revalidate write namespace") from exc


@contextmanager
def _namespace(state_dir: str | Path, namespace_id: str | None, *, prepare: bool) -> Iterator[WriteNamespace]:
    with ExitStack() as descriptors:
        try:
            root = _canonical(state_dir)
            root_fd = os.open(root, _DIR_FLAGS)
            descriptors.callback(os.close, root_fd)
            _check_directory(root_fd, root)
            if prepare:
                fcntl.flock(root_fd, fcntl.LOCK_EX)
                _canonical(root)
                _check_directory(root_fd, root)
            created = False
            if prepare:
                try:
                    os.mkdir(_WRITES, mode=0o700, dir_fd=root_fd)
                    created = True
                except FileExistsError:
                    pass
            writes_fd = os.open(_WRITES, _DIR_FLAGS, dir_fd=root_fd)
            descriptors.callback(os.close, writes_fd)
            _check_directory(writes_fd, _WRITES, dir_fd=root_fd)
            if created:
                claim.acquire(_MARKER, uuid.uuid4().hex, _INTENT, dir_fd=writes_fd)
            stored_id = _marker_id(writes_fd, sync=prepare)
            if not prepare and stored_id != namespace_id:
                raise claim.ClaimCorrupt("write namespace ID does not match approval")
            namespace = WriteNamespace(root, stored_id, root_fd, writes_fd)
            if prepare:
                # Even an initializer that found an existing marker must persist
                # the file and both directory entries before issuing a proposal.
                os.fsync(writes_fd)
                os.fsync(root_fd)
            namespace.revalidate()
            if prepare:
                fcntl.flock(root_fd, fcntl.LOCK_UN)
        except ClaimError:
            raise
        except (OSError, TypeError, ValueError, RuntimeError) as exc:
            raise ClaimError("cannot validate write namespace storage") from exc
        yield namespace


@contextmanager
def prepare_namespace(state_dir: str | Path) -> Iterator[WriteNamespace]:
    """Initialize or validate a durable namespace in a caller-provisioned root."""
    with _namespace(state_dir, None, prepare=True) as namespace:
        yield namespace


@contextmanager
def open_namespace(state_dir: str | Path, namespace_id: str) -> Iterator[WriteNamespace]:
    """Open a bound namespace without creating or repairing storage."""
    with _namespace(state_dir, namespace_id, prepare=False) as namespace:
        yield namespace
