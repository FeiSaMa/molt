"""One-shot dispatch claims in a private, adapter-owned directory.

Owner death leaves the claim spent, even in the intent state. A partial or
corrupt file also occupies the claim path. There is no release or reopen API.
"""

import fcntl
import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, TextIO

from .model import ClaimError


class ClaimMissing(ClaimError):
    """No claim file exists. This is not evidence that dispatch never occurred."""


class ClaimCorrupt(ClaimError):
    """The claim cannot be trusted."""


class ClaimHeld(ClaimError):
    """The claim already exists or cannot be advanced by this owner."""


_VERSION = 1
_FIELDS = {"version", "owner_token", "state", "intent_digest"}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def intent_digest(intent: Any) -> str:
    """Return the SHA-256 of the canonical UTF-8 JSON intent."""
    return hashlib.sha256(_canonical_json(intent).encode("utf-8")).hexdigest()


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in pairs:
        if key in fields:
            raise ClaimCorrupt("duplicate field in dispatch claim")
        fields[key] = value
    return fields


def _read(file: TextIO) -> dict[str, Any]:
    try:
        data = json.load(file, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise ClaimCorrupt("invalid dispatch claim JSON") from None
    if (
        not isinstance(data, dict)
        or data.keys() != _FIELDS
        or type(data["version"]) is not int
        or data["version"] != _VERSION
        or not isinstance(data["owner_token"], str)
        or not data["owner_token"].strip()
        or data["state"] not in ("intent", "sent")
        or not isinstance(data["intent_digest"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", data["intent_digest"])
    ):
        raise ClaimCorrupt("invalid dispatch claim fields")
    return data


def _write(file: TextIO, claim: dict[str, Any]) -> None:
    file.seek(0)
    file.write(_canonical_json(claim) + "\n")
    file.truncate()
    file.flush()
    os.fsync(file.fileno())


def _sync_parent(path: Path) -> None:
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _basename(path: str | Path) -> str:
    name = os.fspath(path)
    if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\x00" in name:
        raise ClaimCorrupt("descriptor-relative claim requires a basename")
    return name


def acquire(claim_path: str | Path, owner_token: str, intent: Any, *, dir_fd: int | None = None) -> None:
    """Persist and verify a new claim before the owner may proceed to dispatch."""
    if not isinstance(owner_token, str) or not owner_token.strip():
        raise ClaimError("owner token must be nonblank")
    try:
        digest = intent_digest(intent)
    except (TypeError, ValueError):
        raise ClaimError("intent must be canonicalizable JSON") from None
    path = Path(claim_path) if dir_fd is None else _basename(claim_path)
    claim = {
        "version": _VERSION,
        "owner_token": owner_token,
        "state": "intent",
        "intent_digest": digest,
    }
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if dir_fd is None:
            fd = os.open(path, flags, 0o600)
        else:
            fd = os.open(path, flags | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    except FileExistsError:
        raise ClaimHeld("dispatch claim already exists") from None
    except OSError as exc:
        raise ClaimError("cannot create dispatch claim") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            fcntl.flock(file.fileno(), fcntl.LOCK_EX)
            _write(file, claim)
            if dir_fd is not None:
                os.fsync(dir_fd)
                if _load_relative(path, dir_fd, expected=os.fstat(fd)) != claim:
                    raise ClaimCorrupt("dispatch claim readback mismatch")
                return
        _sync_parent(path)
    except OSError as exc:
        raise ClaimError("cannot persist dispatch claim") from exc
    if load(path) != claim:
        raise ClaimCorrupt("dispatch claim readback mismatch")


def _load_relative(name: str, dir_fd: int, *, sync: bool = False,
                   expected: os.stat_result | None = None) -> dict[str, Any]:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    try:
        identity = os.fstat(fd)
        if not stat.S_ISREG(identity.st_mode) or (expected is not None and not os.path.samestat(expected, identity)):
            raise ClaimCorrupt("invalid dispatch claim file or readback identity")
        with open(fd, encoding="utf-8", closefd=False) as file:
            # acquire already holds the exclusive lock on this inode.
            if expected is None:
                fcntl.flock(fd, fcntl.LOCK_SH)
            data = _read(file)
            if sync:
                os.fsync(fd)
            if not os.path.samestat(identity, os.stat(name, dir_fd=dir_fd, follow_symlinks=False)):
                raise ClaimCorrupt("dispatch claim entry changed")
            return data
    finally:
        os.close(fd)


def load(claim_path: str | Path, *, dir_fd: int | None = None, sync: bool = False) -> dict[str, Any]:
    """Read and validate the persisted claim, including its dispatch state."""
    try:
        if dir_fd is not None:
            return _load_relative(_basename(claim_path), dir_fd, sync=sync)
        with Path(claim_path).open(encoding="utf-8") as file:
            fcntl.flock(file.fileno(), fcntl.LOCK_SH)
            data = _read(file)
            if sync:
                os.fsync(file.fileno())
            return data
    except FileNotFoundError:
        raise ClaimMissing("dispatch claim is missing") from None
    except OSError as exc:
        raise ClaimCorrupt("cannot read dispatch claim") from exc


def mark_sent(claim_path: str | Path, owner_token: str) -> None:
    """Advance the original owner's claim once. This is not a harness receipt."""
    try:
        with Path(claim_path).open("r+", encoding="utf-8") as file:
            fcntl.flock(file.fileno(), fcntl.LOCK_EX)
            claim = _read(file)
            if claim["owner_token"] != owner_token or claim["state"] != "intent":
                raise ClaimHeld("dispatch claim is spent or belongs to a different owner")
            claim["state"] = "sent"
            # Keep the exclusively created directory entry. An interrupted update
            # leaves either a spent claim or a corrupt file that still denies dispatch.
            _write(file, claim)
            file.seek(0)
            if _read(file) != claim:
                raise ClaimCorrupt("dispatch claim readback mismatch")
    except FileNotFoundError:
        raise ClaimMissing("dispatch claim is missing") from None
    except OSError as exc:
        raise ClaimError("cannot advance dispatch claim") from exc
