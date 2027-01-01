"""Application-layer Session metadata and checkpoint sidecar records.

This module is a minimal, standard-library-only sidecar for the M5-S1 Session
metadata / checkpoint slice. It stores immutable Session records in
``<workspace>/session-state/sessions.jsonl`` and linear Session checkpoint
records in ``<workspace>/session-state/checkpoints.jsonl`` as canonical JSON
lines with independent internal hash chains.

The sidecar is separate from the M4 ``run-state`` sidecar. It does not read or
write bindings, descriptors or intents, and it does not change kernel, schema
or protocol contracts. ``restore_session`` is strictly read-only: it reports a
recorded checkpoint and its opaque ``workspace_snapshot`` reference without
switching the active Workspace Snapshot or applying any workspace change.

The internal hash chain detects a malformed record, a broken link or a partial
line; it cannot detect a complete rewrite of the chain or removal of a complete
suffix.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import unicodedata
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes

STATE_NAME = "session-state"
SESSIONS_NAME = "sessions.jsonl"
CHECKPOINTS_NAME = "checkpoints.jsonl"
SESSION_FORMAT = "molt.session/1"
SESSION_KIND = "session"
CHECKPOINT_FORMAT = "molt.session-checkpoint/1"
CHECKPOINT_KIND = "checkpoint"
MAX_RECORDS = 10_000
MAX_STATE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024
MAX_PROVENANCE = 400

_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_SESSION_KEYS = frozenset({
    "format", "kind", "session_id", "created_at", "provenance", "seq", "prev",
})
_CHECKPOINT_KEYS = frozenset({
    "format", "kind", "checkpoint_id", "session_id", "parent_checkpoint_id",
    "workspace_snapshot", "created_at", "provenance", "seq", "prev",
})
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RW_FLAGS = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK


class SessionError(ValueError):
    """Base class for Session metadata / checkpoint sidecar errors."""


class SessionInvalid(SessionError):
    """Invalid argument, identifier, workspace path or store configuration."""


class SessionConflict(SessionError):
    """An identifier is already recorded with a different payload or lineage."""


class SessionCorrupt(SessionError):
    """The sidecar, file, record chain or cross-reference is unsafe or corrupt."""


class SessionBusy(SessionError):
    """A session sidecar file lock is held by another reader or writer."""


class SessionNotFound(SessionError):
    """The requested Session, Checkpoint or restorable checkpoint is absent."""


class SessionLimit(SessionError):
    """The session store would exceed a record, line or byte limit."""


def _fsync(fd: int) -> None:
    os.fsync(fd)


def _tagged_digest(value) -> bool:
    return isinstance(value, str) and value.startswith("sha256:") and is_sha256_hex(value[7:])


def _hex_digest(value) -> bool:
    return isinstance(value, str) and is_sha256_hex(value)


def _safe_text(value, limit: int) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= limit) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _valid_prefixed_id(value, prefix: str) -> bool:
    if not isinstance(value, str) or not value.startswith(prefix + "-"):
        return False
    return _UUID.fullmatch(value[len(prefix) + 1:]) is not None


def _valid_session_id(value) -> bool:
    return _valid_prefixed_id(value, "sess")


def _valid_checkpoint_id(value) -> bool:
    return _valid_prefixed_id(value, "chk")


def _utc(value) -> bool:
    if not isinstance(value, str) or "T" not in value:
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() == timedelta(0)
    except ValueError:
        return False


def _reject_constant(value: str):
    raise ValueError(value)


def _decode(raw: bytes) -> dict:
    try:
        value = json.loads(raw, parse_constant=_reject_constant)
        if isinstance(value, dict) and canonical_json_bytes(value) == raw:
            return value
    except SessionCorrupt:
        raise
    except (ValueError, RecursionError, UnicodeEncodeError):
        pass
    raise SessionCorrupt("session record is not canonical JSON") from None


def _validate_session_record(record) -> dict:
    if not isinstance(record, dict) or record.keys() != _SESSION_KEYS:
        raise SessionCorrupt("session record is invalid")
    if (
        record["format"] != SESSION_FORMAT
        or record["kind"] != SESSION_KIND
        or not _valid_session_id(record["session_id"])
        or not _utc(record["created_at"])
        or not _safe_text(record["provenance"], MAX_PROVENANCE)
        or type(record["seq"]) is not int
        or record["seq"] < 1
        or not (record["prev"] is None or _hex_digest(record["prev"]))
    ):
        raise SessionCorrupt("session record is invalid")
    return record


def _validate_checkpoint_record(record) -> dict:
    if not isinstance(record, dict) or record.keys() != _CHECKPOINT_KEYS:
        raise SessionCorrupt("checkpoint record is invalid")
    if (
        record["format"] != CHECKPOINT_FORMAT
        or record["kind"] != CHECKPOINT_KIND
        or not _valid_checkpoint_id(record["checkpoint_id"])
        or not _valid_session_id(record["session_id"])
        or not (
            record["parent_checkpoint_id"] is None
            or _valid_checkpoint_id(record["parent_checkpoint_id"])
        )
        or not (
            record["workspace_snapshot"] is None
            or _tagged_digest(record["workspace_snapshot"])
        )
        or not _utc(record["created_at"])
        or not _safe_text(record["provenance"], MAX_PROVENANCE)
        or type(record["seq"]) is not int
        or record["seq"] < 1
        or not (record["prev"] is None or _hex_digest(record["prev"]))
    ):
        raise SessionCorrupt("checkpoint record is invalid")
    return record


def _validate_chain(raw: bytes, validate, key: str, label: str) -> tuple[list[dict], dict[str, dict]]:
    if len(raw) > MAX_STATE_BYTES:
        raise SessionCorrupt(f"{label} chain exceeds the byte limit")
    if raw and not raw.endswith(b"\n"):
        raise SessionCorrupt(f"{label} chain is truncated")
    records: list[dict] = []
    by_id: dict[str, dict] = {}
    prev: str | None = None
    for seq, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            raise SessionCorrupt(f"{label} chain contains an invalid line")
        if len(records) >= MAX_RECORDS:
            raise SessionCorrupt(f"{label} chain exceeds the record limit")
        record = validate(_decode(line))
        if record["seq"] != seq:
            raise SessionCorrupt(f"{label} sequence is not contiguous")
        if record["prev"] != prev:
            raise SessionCorrupt(f"{label} chain link does not match")
        identifier = record[key]
        if identifier in by_id:
            raise SessionCorrupt(f"{label} chain duplicates an identifier")
        by_id[identifier] = record
        records.append(record)
        prev = sha256_bytes(line + b"\n")
    return records, by_id


def _parse_sessions(raw: bytes) -> list[dict]:
    records, _ = _validate_chain(raw, _validate_session_record, "session_id", "session")
    return records


def _parse_checkpoints(raw: bytes) -> list[dict]:
    records, by_id = _validate_chain(
        raw, _validate_checkpoint_record, "checkpoint_id", "checkpoint",
    )
    last_by_session: dict[str, str] = {}
    for record in records:
        session_id = record["session_id"]
        parent = record["parent_checkpoint_id"]
        previous = last_by_session.get(session_id)
        if parent is None:
            if previous is not None:
                raise SessionCorrupt("checkpoint history is not linear")
        else:
            if parent not in by_id:
                raise SessionCorrupt("checkpoint parent does not exist")
            if by_id[parent]["session_id"] != session_id:
                raise SessionCorrupt("checkpoint parent belongs to another session")
            if parent != previous:
                raise SessionCorrupt("checkpoint history is not linear")
        last_by_session[session_id] = record["checkpoint_id"]
    return records


def _validate_references(sessions: list[dict], checkpoints: list[dict]) -> None:
    session_ids = {record["session_id"] for record in sessions}
    for record in checkpoints:
        if record["session_id"] not in session_ids:
            raise SessionCorrupt("checkpoint references an unknown session")


def _chain_prev(raw: bytes) -> str | None:
    if not raw:
        return None
    start = raw.rfind(b"\n", 0, len(raw) - 1) + 1
    return sha256_bytes(raw[start:])


def _check_dir(info: os.stat_result) -> bool:
    return (
        stat.S_ISDIR(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o700
        and info.st_uid == os.getuid()
    )


def _check_regular(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
    )


def _check_name(directory_fd: int, name: str, fd: int) -> None:
    try:
        named = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        opened = os.fstat(fd)
    except OSError:
        raise SessionCorrupt("session path is unsafe") from None
    if not os.path.samestat(named, opened):
        raise SessionCorrupt("session path is unsafe")


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        try:
            chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        except OSError:
            raise SessionCorrupt("session file cannot be read") from None
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
        if offset > limit:
            break
    return b"".join(chunks)


def _flock(fd: int, operation: int) -> None:
    try:
        fcntl.flock(fd, operation)
    except BlockingIOError:
        raise SessionBusy("session store is busy") from None
    except OSError:
        raise SessionCorrupt("session store cannot be locked") from None


def _open_read(sidecar_fd: int, name: str) -> int | None:
    try:
        fd = os.open(name, _READ_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise SessionCorrupt("session file is unsafe") from None
    try:
        if not _check_regular(os.fstat(fd)):
            raise SessionCorrupt("session file is unsafe")
        _check_name(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_write(sidecar_fd: int, name: str) -> tuple[int, bool]:
    created = False
    try:
        fd = os.open(name, _RW_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        try:
            fd = os.open(
                name, _RW_FLAGS | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=sidecar_fd,
            )
            created = True
        except FileExistsError:
            try:
                fd = os.open(name, _RW_FLAGS, dir_fd=sidecar_fd)
            except OSError:
                raise SessionCorrupt("session file is unsafe") from None
        except OSError:
            raise SessionCorrupt("session file is unsafe") from None
    except OSError:
        raise SessionCorrupt("session file is unsafe") from None
    try:
        if created:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                raise SessionCorrupt("session file is unsafe") from None
        if not _check_regular(os.fstat(fd)):
            raise SessionCorrupt("session file is unsafe")
        _check_name(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd, created


def _read_checked(fd: int, sidecar_fd: int, name: str) -> bytes:
    try:
        info = os.fstat(fd)
    except OSError:
        raise SessionCorrupt("session file is unsafe") from None
    if not _check_regular(info):
        raise SessionCorrupt("session file is unsafe")
    _check_name(sidecar_fd, name, fd)
    raw = _read_fd(fd, MAX_STATE_BYTES)
    try:
        after = os.fstat(fd)
    except OSError:
        raise SessionCorrupt("session file is unsafe") from None
    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
        info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    ):
        raise SessionCorrupt("session file changed during the read")
    _check_name(sidecar_fd, name, fd)
    return raw


def _rollback(fd: int, sidecar_fd: int, created: bool, start: int | None) -> None:
    if start is not None:
        with suppress(BaseException):
            os.ftruncate(fd, start)
        with suppress(BaseException):
            _fsync(fd)
    if created:
        with suppress(BaseException):
            _fsync(sidecar_fd)


def _append_record(
    fd: int,
    sidecar_fd: int,
    created: bool,
    name: str,
    raw: bytes,
    record: dict,
) -> dict:
    validate = (
        _validate_session_record if name == SESSIONS_NAME else _validate_checkpoint_record
    )
    validate(record)
    line = canonical_json_bytes(record) + b"\n"
    if len(line) > MAX_JSON_BYTES:
        raise SessionLimit("session record exceeds the line size limit")
    if len(raw) + len(line) > MAX_STATE_BYTES:
        raise SessionLimit("session chain exceeds the byte limit")
    start: int | None = None
    written = False
    try:
        start = len(raw)
        if os.write(fd, line) != len(line):
            raise OSError("short append")
        _fsync(fd)
        _fsync(sidecar_fd)
        expected = raw + line
        readback = _read_fd(fd, MAX_STATE_BYTES)
        if readback != expected:
            raise SessionCorrupt(
                "session append readback does not match the written record",
            )
        if not _check_regular(os.fstat(fd)):
            raise SessionCorrupt("session file is unsafe")
        _check_name(sidecar_fd, name, fd)
        written = True
        return record
    finally:
        if not written and start is not None:
            _rollback(fd, sidecar_fd, created, start)


class SessionStore:
    """Private local Session metadata / checkpoint store under ``<workspace>/session-state``.

    The store opens the workspace and sidecar without following symbolic links,
    requires private permissions and validates every record and cross-reference
    before returning any result. Sessions and checkpoints are immutable: the same
    identifier with the same payload returns the original record without
    appending; a different payload raises ``SessionConflict``.
    """

    def __init__(self, workspace: Path | str, *, provenance: str = "local"):
        workspace_path = Path(workspace)
        if not workspace_path.is_absolute():
            raise SessionInvalid("session workspace must be an absolute path")
        if not _safe_text(provenance, MAX_PROVENANCE):
            raise SessionInvalid(
                "provenance must be non-empty text without control characters",
            )
        self.workspace = workspace_path
        self.provenance = provenance

    @property
    def sessions_path(self) -> Path:
        return self.workspace / STATE_NAME / SESSIONS_NAME

    @property
    def checkpoints_path(self) -> Path:
        return self.workspace / STATE_NAME / CHECKPOINTS_NAME

    def _open_workspace(self) -> int:
        try:
            fd = os.open(self.workspace, _DIR_FLAGS)
        except OSError:
            raise SessionCorrupt("session workspace is missing or unsafe") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise SessionCorrupt("session workspace is missing or unsafe")
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _open_sidecar(self, workspace_fd: int, *, create: bool) -> tuple[int, bool] | None:
        created = False
        if create:
            try:
                os.mkdir(STATE_NAME, mode=0o700, dir_fd=workspace_fd)
                created = True
            except FileExistsError:
                pass
            except OSError:
                raise SessionCorrupt("session sidecar is unsafe") from None
        try:
            fd = os.open(STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd)
        except FileNotFoundError:
            if create:
                raise SessionCorrupt("session sidecar is missing") from None
            return None
        except OSError:
            raise SessionCorrupt("session sidecar is unsafe") from None
        try:
            if created:
                try:
                    os.fchmod(fd, 0o700)
                except OSError:
                    raise SessionCorrupt("session sidecar is unsafe") from None
            if not _check_dir(os.fstat(fd)):
                raise SessionCorrupt("session sidecar is unsafe")
            _check_name(workspace_fd, STATE_NAME, fd)
            if created:
                _fsync(workspace_fd)
        except BaseException:
            os.close(fd)
            raise
        return fd, created

    def _load_sessions_from(self, sidecar_fd: int) -> list[dict]:
        fd = _open_read(sidecar_fd, SESSIONS_NAME)
        if fd is None:
            return []
        try:
            _flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return _parse_sessions(_read_checked(fd, sidecar_fd, SESSIONS_NAME))
        finally:
            os.close(fd)

    def _load_both(self) -> tuple[list[dict], list[dict]]:
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=False)
            if sidecar is None:
                return [], []
            sidecar_fd = sidecar[0]
            try:
                session_fd = _open_read(sidecar_fd, SESSIONS_NAME)
                try:
                    checkpoint_fd = _open_read(sidecar_fd, CHECKPOINTS_NAME)
                except BaseException:
                    if session_fd is not None:
                        os.close(session_fd)
                    raise
                try:
                    if session_fd is not None:
                        _flock(session_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    if checkpoint_fd is not None:
                        _flock(checkpoint_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    sessions_raw = (
                        _read_checked(session_fd, sidecar_fd, SESSIONS_NAME)
                        if session_fd is not None else b""
                    )
                    checkpoints_raw = (
                        _read_checked(checkpoint_fd, sidecar_fd, CHECKPOINTS_NAME)
                        if checkpoint_fd is not None else b""
                    )
                finally:
                    if checkpoint_fd is not None:
                        os.close(checkpoint_fd)
                    if session_fd is not None:
                        os.close(session_fd)
                sessions = _parse_sessions(sessions_raw)
                checkpoints = _parse_checkpoints(checkpoints_raw)
                _validate_references(sessions, checkpoints)
                return sessions, checkpoints
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def _create_session_in(self, sidecar_fd: int, session_id: str) -> dict:
        fd, created = _open_write(sidecar_fd, SESSIONS_NAME)
        try:
            _flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            raw = _read_checked(fd, sidecar_fd, SESSIONS_NAME)
            records = _parse_sessions(raw)
            existing = next(
                (record for record in records if record["session_id"] == session_id),
                None,
            )
            if existing is not None:
                if existing["provenance"] == self.provenance:
                    return existing
                raise SessionConflict(f"session conflict for session_id {session_id!r}")
            if len(records) >= MAX_RECORDS:
                raise SessionLimit("session record limit exceeded")
            record = {
                "format": SESSION_FORMAT,
                "kind": SESSION_KIND,
                "session_id": session_id,
                "created_at": datetime.now(UTC).isoformat(),
                "provenance": self.provenance,
                "seq": len(records) + 1,
                "prev": _chain_prev(raw),
            }
            return _append_record(
                fd, sidecar_fd, created, SESSIONS_NAME, raw, record,
            )
        finally:
            os.close(fd)

    def create_session(self, session_id: str | None = None) -> dict:
        """Create or return an immutable Session record.

        ``session_id`` must be ``sess-<lowercase UUID>`` when supplied; ``None``
        generates a new ``sess-<uuid4>``. An existing identifier with the same
        provenance is idempotent and returns the original record without
        appending; a different provenance raises ``SessionConflict``.
        """
        if session_id is None:
            session_id = f"sess-{uuid4()}"
        elif not _valid_session_id(session_id):
            raise SessionInvalid("session_id must match sess-<uuid>")
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=True)
            assert sidecar is not None
            sidecar_fd = sidecar[0]
            try:
                return self._create_session_in(sidecar_fd, session_id)
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def get_session(self, session_id: str) -> dict | None:
        """Return the Session record or ``None`` after validating the sessions chain."""
        if not _valid_session_id(session_id):
            raise SessionInvalid("session_id must match sess-<uuid>")
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=False)
            if sidecar is None:
                return None
            sidecar_fd = sidecar[0]
            try:
                records = self._load_sessions_from(sidecar_fd)
            finally:
                os.close(sidecar_fd)
            return next(
                (record for record in records if record["session_id"] == session_id),
                None,
            )
        finally:
            os.close(workspace_fd)

    def list_sessions(self) -> list[dict]:
        """Return all validated Session records in append order."""
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=False)
            if sidecar is None:
                return []
            sidecar_fd = sidecar[0]
            try:
                return self._load_sessions_from(sidecar_fd)
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def _create_checkpoint_in(
        self,
        sidecar_fd: int,
        session_id: str,
        checkpoint_id: str,
        parent_checkpoint_id: str | None,
        workspace_snapshot: str | None,
    ) -> dict:
        session_fd = _open_read(sidecar_fd, SESSIONS_NAME)
        if session_fd is None:
            raise SessionNotFound(f"session not found: {session_id!r}")
        try:
            _flock(session_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            sessions_raw = _read_checked(session_fd, sidecar_fd, SESSIONS_NAME)
            sessions = _parse_sessions(sessions_raw)
            if not any(record["session_id"] == session_id for record in sessions):
                raise SessionNotFound(f"session not found: {session_id!r}")
            fd, created = _open_write(sidecar_fd, CHECKPOINTS_NAME)
            try:
                _flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                raw = _read_checked(fd, sidecar_fd, CHECKPOINTS_NAME)
                checkpoints = _parse_checkpoints(raw)
                _validate_references(sessions, checkpoints)
                existing = next(
                    (
                        record for record in checkpoints
                        if record["checkpoint_id"] == checkpoint_id
                    ),
                    None,
                )
                if existing is not None:
                    if (
                        existing["session_id"] == session_id
                        and existing["workspace_snapshot"] == workspace_snapshot
                        and existing["provenance"] == self.provenance
                        and (
                            parent_checkpoint_id is None
                            or existing["parent_checkpoint_id"] == parent_checkpoint_id
                        )
                    ):
                        return existing
                    raise SessionConflict(
                        f"checkpoint conflict for checkpoint_id {checkpoint_id!r}",
                    )
                latest = next(
                    (
                        record["checkpoint_id"] for record in reversed(checkpoints)
                        if record["session_id"] == session_id
                    ),
                    None,
                )
                if parent_checkpoint_id is not None and parent_checkpoint_id != latest:
                    target = next(
                        (
                            record for record in checkpoints
                            if record["checkpoint_id"] == parent_checkpoint_id
                        ),
                        None,
                    )
                    if target is not None and target["session_id"] != session_id:
                        raise SessionInvalid(
                            "parent checkpoint belongs to a different session",
                        )
                    raise SessionConflict(
                        "parent checkpoint must be the latest checkpoint of the session",
                    )
                actual_parent = latest if parent_checkpoint_id is None else parent_checkpoint_id
                if len(checkpoints) >= MAX_RECORDS:
                    raise SessionLimit("checkpoint record limit exceeded")
                record = {
                    "format": CHECKPOINT_FORMAT,
                    "kind": CHECKPOINT_KIND,
                    "checkpoint_id": checkpoint_id,
                    "session_id": session_id,
                    "parent_checkpoint_id": actual_parent,
                    "workspace_snapshot": workspace_snapshot,
                    "created_at": datetime.now(UTC).isoformat(),
                    "provenance": self.provenance,
                    "seq": len(checkpoints) + 1,
                    "prev": _chain_prev(raw),
                }
                return _append_record(
                    fd, sidecar_fd, created, CHECKPOINTS_NAME, raw, record,
                )
            finally:
                os.close(fd)
        finally:
            os.close(session_fd)

    def create_checkpoint(
        self,
        session_id: str,
        checkpoint_id: str | None = None,
        parent_checkpoint_id: str | None = None,
        workspace_snapshot: str | None = None,
    ) -> dict:
        """Create or return an immutable linear Session checkpoint record.

        The Session must exist. ``checkpoint_id`` must be ``chk-<lowercase
        UUID>`` when supplied; ``None`` generates a new ``chk-<uuid4>``.
        ``workspace_snapshot`` is an opaque ``sha256:<64 hex>`` reference or
        ``None``; mutable references such as ``latest``, ``active`` or branch
        names are rejected. For a new checkpoint, a ``None`` parent selects the
        session's current latest checkpoint (or ``None`` when none exists); a
        supplied parent must equal that latest checkpoint of the same session.
        An explicit existing checkpoint with the same payload (``session_id``,
        matching parent when supplied, ``workspace_snapshot`` and provenance)
        is idempotent; a different payload raises ``SessionConflict``.
        """
        if not _valid_session_id(session_id):
            raise SessionInvalid("session_id must match sess-<uuid>")
        if checkpoint_id is None:
            checkpoint_id = f"chk-{uuid4()}"
        elif not _valid_checkpoint_id(checkpoint_id):
            raise SessionInvalid("checkpoint_id must match chk-<uuid>")
        if parent_checkpoint_id is not None and not _valid_checkpoint_id(parent_checkpoint_id):
            raise SessionInvalid("parent_checkpoint_id must match chk-<uuid> or be None")
        if workspace_snapshot is not None and not _tagged_digest(workspace_snapshot):
            raise SessionInvalid(
                "workspace_snapshot must be a sha256:<64 hex> digest or None",
            )
        if self.get_session(session_id) is None:
            raise SessionNotFound(f"session not found: {session_id!r}")
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=True)
            assert sidecar is not None
            sidecar_fd = sidecar[0]
            try:
                return self._create_checkpoint_in(
                    sidecar_fd, session_id, checkpoint_id,
                    parent_checkpoint_id, workspace_snapshot,
                )
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def get_checkpoint(self, checkpoint_id: str) -> dict | None:
        """Return the Checkpoint record or ``None`` after full cross-validation."""
        if not _valid_checkpoint_id(checkpoint_id):
            raise SessionInvalid("checkpoint_id must match chk-<uuid>")
        _, checkpoints = self._load_both()
        return next(
            (record for record in checkpoints if record["checkpoint_id"] == checkpoint_id),
            None,
        )

    def list_checkpoints(self, session_id: str | None = None) -> list[dict]:
        """Return validated checkpoint records, optionally filtered by Session."""
        if session_id is not None and not _valid_session_id(session_id):
            raise SessionInvalid("session_id must match sess-<uuid>")
        _, checkpoints = self._load_both()
        if session_id is None:
            return checkpoints
        return [
            record for record in checkpoints if record["session_id"] == session_id
        ]

    def restore_session(
        self,
        session_id: str,
        checkpoint_id: str | None = None,
    ) -> dict:
        """Report a recorded checkpoint without applying any workspace change.

        This method is strictly read-only. It validates both sidecar chains and
        cross-references, then returns the selected checkpoint record and its
        opaque ``workspace_snapshot`` reference. It never switches the active
        Workspace Snapshot, imports or calls the kernel/versioning layer,
        modifies workspace files or creates directories. ``snapshot_switched``
        and ``applied`` are always ``False``. A missing Session or checkpoint,
        including a Session with no checkpoint, raises ``SessionNotFound``.
        """
        if not _valid_session_id(session_id):
            raise SessionInvalid("session_id must match sess-<uuid>")
        if checkpoint_id is not None and not _valid_checkpoint_id(checkpoint_id):
            raise SessionInvalid("checkpoint_id must match chk-<uuid>")
        sessions, checkpoints = self._load_both()
        if not any(record["session_id"] == session_id for record in sessions):
            raise SessionNotFound(f"session not found: {session_id!r}")
        session_checkpoints = [
            record for record in checkpoints if record["session_id"] == session_id
        ]
        if checkpoint_id is None:
            if not session_checkpoints:
                raise SessionNotFound(
                    f"session has no checkpoint: {session_id!r}",
                )
            selected = session_checkpoints[-1]
        else:
            selected = next(
                (
                    record for record in checkpoints
                    if record["checkpoint_id"] == checkpoint_id
                ),
                None,
            )
            if selected is None:
                raise SessionNotFound(f"checkpoint not found: {checkpoint_id!r}")
            if selected["session_id"] != session_id:
                raise SessionInvalid(
                    "checkpoint does not belong to the requested session",
                )
        return {
            "session_id": session_id,
            "checkpoint_id": selected["checkpoint_id"],
            "checkpoint": dict(selected),
            "workspace_snapshot": selected["workspace_snapshot"],
            "snapshot_switched": False,
            "applied": False,
        }

    def fork_session(
        self,
        origin_session_id: str,
        origin_checkpoint_id: str,
        new_session_id: str,
    ) -> dict:
        """Publish a child with empty history. Retain new_session_id across unknown outcomes."""
        from molt.session_fork import fork_session

        return fork_session(self, origin_session_id, origin_checkpoint_id, new_session_id)

    def get_fork(self, session_id: str) -> dict:
        """Verify the recorded origin under shared locks."""
        from molt.session_fork import get_fork

        return get_fork(self, session_id)

    def plan_restore(self, session_id: str, checkpoint_id: str) -> dict:
        """Reconstruct metadata for an explicit target without applying it."""
        from molt.session_fork import plan_restore

        return plan_restore(self, session_id, checkpoint_id)


__all__ = [
    "CHECKPOINTS_NAME",
    "CHECKPOINT_FORMAT",
    "CHECKPOINT_KIND",
    "MAX_JSON_BYTES",
    "MAX_PROVENANCE",
    "MAX_RECORDS",
    "MAX_STATE_BYTES",
    "SESSIONS_NAME",
    "SESSION_FORMAT",
    "SESSION_KIND",
    "STATE_NAME",
    "SessionBusy",
    "SessionConflict",
    "SessionCorrupt",
    "SessionError",
    "SessionInvalid",
    "SessionLimit",
    "SessionNotFound",
    "SessionStore",
]
