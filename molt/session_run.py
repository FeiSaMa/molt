"""Explicit Session-Run identity binding sidecar for M5-S3b.

ADR-0042 D1 requires an explicit, persisted Session <-> Run identity
association: matching snapshots do not identify a Session. This module stores
immutable binding records under ``<workspace>/run-state/session-bindings.jsonl``
(format ``molt.session-run-binding/1``) as canonical JSON lines with an
independent internal SHA-256 hash chain, private ``0700/0600`` permissions,
non-blocking ``flock``, fsync/readback and append rollback.

``bind`` performs read-only validation against the existing stores before
writing anything:

- the Session exists and the Checkpoint exists and belongs to that Session;
- the Checkpoint ``workspace_snapshot`` is non-empty and equals the current
  Run Binding ``snapshot``;
- the Run Binding is valid (full ``RunBindingStore`` validation) and belongs
  to ``scope``;
- the Execution Descriptor is valid, associated with that Binding and
  ``evaluate`` reports every input ``available``;
- ``content_digest`` agrees across Binding and Descriptor.

Within one workspace/scope a ``run_id`` has exactly one immutable owner record;
one Session/Checkpoint may own multiple Runs. Repeating the same payload is
idempotent; any different payload (including a rebind to another Session or
Checkpoint) raises ``SessionRunConflict`` and leaves the existing record
intact. Queries are strictly read-only and never create ``run-state/``.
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

from molt import run_binding, run_descriptor, session_state
from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes

STATE_NAME = run_binding.STATE_NAME
SESSION_BINDINGS_NAME = "session-bindings.jsonl"
FORMAT = "molt.session-run-binding/1"
EVENT_BOUND = "bound"

MAX_RECORDS = run_binding.MAX_RECORDS
MAX_STATE_BYTES = run_binding.MAX_STATE_BYTES
MAX_JSON_BYTES = run_binding.MAX_JSON_BYTES
MAX_RUN_ID = run_binding.MAX_RUN_ID
MAX_PROVENANCE = run_binding.MAX_PROVENANCE

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_INDETERMINATE = "INDETERMINATE"

REASON_VERIFIED = "SESSION_RUN_BINDING_VERIFIED"
REASON_NOT_FOUND = "SESSION_RUN_BINDING_NOT_FOUND"
REASON_MISMATCH = "SESSION_RUN_BINDING_MISMATCH"
REASON_CORRUPT = "SESSION_RUN_BINDINGS_CORRUPT"
REASON_STORE_BUSY = "STORE_BUSY"

_RECORD_KEYS = frozenset({
    "format", "event", "session_id", "checkpoint_id", "run_id", "scope",
    "snapshot", "content_digest", "binding_record_digest",
    "descriptor_record_digest", "created_at", "provenance", "seq", "prev",
})
_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_SESSION_ID_RE = re.compile(rf"sess-{_UUID}")
_CHECKPOINT_ID_RE = re.compile(rf"chk-{_UUID}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RW_FLAGS = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK


class SessionRunError(ValueError):
    """Base class for Session-Run identity binding errors."""


class SessionRunInvalid(SessionRunError):
    """Invalid argument, identifier, workspace path or store configuration."""


class SessionRunConflict(SessionRunError):
    """A run_id already has a different Session-Run binding payload."""


class SessionRunCorrupt(SessionRunError):
    """The binding sidecar, chain, record or referenced material is unsafe,
    missing, corrupt or inconsistent."""


class SessionRunBusy(SessionRunError):
    """A sidecar lock is held by another reader or writer."""


class SessionRunLimit(SessionRunError):
    """The binding store would exceed a record, line or byte limit."""


def _fsync(fd: int) -> None:
    os.fsync(fd)


def _tagged_digest(value) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("sha256:")
        and is_sha256_hex(value[7:])
    )


def _hex_digest(value) -> bool:
    return isinstance(value, str) and is_sha256_hex(value)


def _safe_text(value, limit: int = MAX_PROVENANCE) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= limit) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _valid_session_id(value) -> bool:
    return isinstance(value, str) and _SESSION_ID_RE.fullmatch(value) is not None


def _valid_checkpoint_id(value) -> bool:
    return isinstance(value, str) and _CHECKPOINT_ID_RE.fullmatch(value) is not None


def _valid_run_id(value) -> bool:
    if not isinstance(value, str) or not (1 <= len(value) <= MAX_RUN_ID):
        return False
    if value != value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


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
    except SessionRunCorrupt:
        raise
    except (ValueError, RecursionError, UnicodeEncodeError):
        pass
    raise SessionRunCorrupt("session-run binding record is not canonical JSON") from None


def line_digest(record: dict) -> str:
    """Return the canonical tagged line digest used for binding records."""
    return "sha256:" + sha256_bytes(canonical_json_bytes(record) + b"\n")


def _validate_record(record) -> dict:
    if not isinstance(record, dict) or record.keys() != _RECORD_KEYS:
        raise SessionRunCorrupt("session-run binding record is invalid")
    if (
        record["format"] != FORMAT
        or record["event"] != EVENT_BOUND
        or not _valid_session_id(record["session_id"])
        or not _valid_checkpoint_id(record["checkpoint_id"])
        or not _valid_run_id(record["run_id"])
        or not _tagged_digest(record["scope"])
        or not _tagged_digest(record["snapshot"])
        or not _tagged_digest(record["content_digest"])
        or not _tagged_digest(record["binding_record_digest"])
        or not _tagged_digest(record["descriptor_record_digest"])
        or not _utc(record["created_at"])
        or not _safe_text(record["provenance"], MAX_PROVENANCE)
        or type(record["seq"]) is not int
        or record["seq"] < 1
        or not (record["prev"] is None or _hex_digest(record["prev"]))
    ):
        raise SessionRunCorrupt("session-run binding record is invalid")
    return record


def _parse_records(raw: bytes, scope: str) -> list[dict]:
    if len(raw) > MAX_STATE_BYTES:
        raise SessionRunCorrupt("session-run binding chain exceeds the byte limit")
    if raw and not raw.endswith(b"\n"):
        raise SessionRunCorrupt("session-run binding chain is truncated")
    records: list[dict] = []
    seen: set[str] = set()
    prev: str | None = None
    for seq, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            raise SessionRunCorrupt(
                "session-run binding chain contains an invalid line",
            )
        if len(records) >= MAX_RECORDS:
            raise SessionRunCorrupt(
                "session-run binding chain exceeds the record limit",
            )
        record = _validate_record(_decode(line))
        if record["scope"] != scope:
            raise SessionRunCorrupt("session-run binding record has a different scope")
        if record["seq"] != seq:
            raise SessionRunCorrupt(
                "session-run binding sequence is not contiguous",
            )
        if record["prev"] != prev:
            raise SessionRunCorrupt("session-run binding chain link does not match")
        if record["run_id"] in seen:
            raise SessionRunCorrupt("session-run binding chain duplicates a run_id")
        seen.add(record["run_id"])
        records.append(record)
        prev = sha256_bytes(line + b"\n")
    return records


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
        raise SessionRunCorrupt("session-run binding path is unsafe") from None
    if not os.path.samestat(named, opened):
        raise SessionRunCorrupt("session-run binding path is unsafe")


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        try:
            chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        except OSError:
            raise SessionRunCorrupt(
                "session-run binding file cannot be read",
            ) from None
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
        raise SessionRunBusy("session-run binding store is busy") from None
    except OSError:
        raise SessionRunCorrupt(
            "session-run binding store cannot be locked",
        ) from None


def _open_read(sidecar_fd: int, name: str) -> int | None:
    try:
        fd = os.open(name, _READ_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise SessionRunCorrupt("session-run binding file is unsafe") from None
    try:
        if not _check_regular(os.fstat(fd)):
            raise SessionRunCorrupt("session-run binding file is unsafe")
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
                name, _RW_FLAGS | os.O_CREAT | os.O_EXCL, 0o600,
                dir_fd=sidecar_fd,
            )
            created = True
        except FileExistsError:
            try:
                fd = os.open(name, _RW_FLAGS, dir_fd=sidecar_fd)
            except OSError:
                raise SessionRunCorrupt(
                    "session-run binding file is unsafe",
                ) from None
        except OSError:
            raise SessionRunCorrupt("session-run binding file is unsafe") from None
    except OSError:
        raise SessionRunCorrupt("session-run binding file is unsafe") from None
    try:
        if created:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                raise SessionRunCorrupt(
                    "session-run binding file is unsafe",
                ) from None
        if not _check_regular(os.fstat(fd)):
            raise SessionRunCorrupt("session-run binding file is unsafe")
        _check_name(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd, created


def _rollback(fd: int, sidecar_fd: int, created: bool, start: int | None) -> None:
    if start is not None:
        with suppress(BaseException):
            os.ftruncate(fd, start)
        with suppress(BaseException):
            _fsync(fd)
    if created:
        with suppress(BaseException):
            _fsync(sidecar_fd)


def _payload(record: dict) -> tuple:
    return (
        record["session_id"],
        record["checkpoint_id"],
        record["run_id"],
        record["scope"],
        record["snapshot"],
        record["content_digest"],
        record["binding_record_digest"],
        record["descriptor_record_digest"],
    )


def _verify_result(
    verdict: str,
    reason_code: str,
    *,
    record: dict | None = None,
    message: str | None = None,
) -> dict:
    return {
        "verdict": verdict,
        "reason_code": reason_code,
        "record": None if record is None else dict(record),
        "record_digest": None if record is None else line_digest(record),
        "session_binding_record_digest": None if record is None else line_digest(record),
        "binding_record_digest": (
            None if record is None else record["binding_record_digest"]
        ),
        "descriptor_record_digest": (
            None if record is None else record["descriptor_record_digest"]
        ),
        "message": message,
        "execution_authorized": False,
        "dispatch_authorized": False,
        "execution_proof": False,
    }


class SessionRunBindingStore:
    """Private local Session-Run binding store for one workspace and scope."""

    def __init__(
        self,
        workspace: Path | str,
        scope: str,
        provenance: str = "local",
    ):
        workspace_path = Path(workspace)
        if not workspace_path.is_absolute():
            raise SessionRunInvalid(
                "session-run binding workspace must be an absolute path",
            )
        if not _tagged_digest(scope):
            raise SessionRunInvalid("scope must be a sha256:<64 hex> digest")
        if not _safe_text(provenance, MAX_PROVENANCE):
            raise SessionRunInvalid(
                "provenance must be non-empty text without control characters",
            )
        self.workspace = workspace_path
        self.scope = scope
        self.provenance = provenance

    @property
    def bindings_path(self) -> Path:
        return self.workspace / STATE_NAME / SESSION_BINDINGS_NAME

    def _open_workspace(self) -> int:
        try:
            fd = os.open(self.workspace, _DIR_FLAGS)
        except OSError:
            raise SessionRunCorrupt(
                "session-run binding workspace is missing or unsafe",
            ) from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise SessionRunCorrupt(
                    "session-run binding workspace is missing or unsafe",
                )
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _open_sidecar(
        self, workspace_fd: int, *, create: bool,
    ) -> tuple[int, bool] | None:
        created = False
        if create:
            try:
                os.mkdir(STATE_NAME, mode=0o700, dir_fd=workspace_fd)
                created = True
            except FileExistsError:
                pass
            except OSError:
                raise SessionRunCorrupt(
                    "session-run binding sidecar is unsafe",
                ) from None
        try:
            fd = os.open(STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd)
        except FileNotFoundError:
            if create:
                raise SessionRunCorrupt(
                    "session-run binding sidecar is missing",
                ) from None
            return None
        except OSError:
            raise SessionRunCorrupt(
                "session-run binding sidecar is unsafe",
            ) from None
        try:
            if created:
                try:
                    os.fchmod(fd, 0o700)
                except OSError:
                    raise SessionRunCorrupt(
                        "session-run binding sidecar is unsafe",
                    ) from None
            if not _check_dir(os.fstat(fd)):
                raise SessionRunCorrupt(
                    "session-run binding sidecar is unsafe",
                )
            _check_name(workspace_fd, STATE_NAME, fd)
            if created:
                _fsync(workspace_fd)
        except BaseException:
            os.close(fd)
            raise
        return fd, created

    def _load(self) -> list[dict]:
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=False)
            if sidecar is None:
                return []
            sidecar_fd = sidecar[0]
            try:
                return self._load_from_sidecar(sidecar_fd)
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def _load_from_sidecar(self, sidecar_fd: int) -> list[dict]:
        fd = _open_read(sidecar_fd, SESSION_BINDINGS_NAME)
        if fd is None:
            return []
        try:
            _flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            try:
                info = os.fstat(fd)
            except OSError:
                raise SessionRunCorrupt(
                    "session-run binding file is unsafe",
                ) from None
            if not _check_regular(info):
                raise SessionRunCorrupt("session-run binding file is unsafe")
            _check_name(sidecar_fd, SESSION_BINDINGS_NAME, fd)
            raw = _read_fd(fd, MAX_STATE_BYTES)
            try:
                after = os.fstat(fd)
            except OSError:
                raise SessionRunCorrupt(
                    "session-run binding file is unsafe",
                ) from None
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            ):
                raise SessionRunCorrupt(
                    "session-run binding file changed during the read",
                )
            _check_name(sidecar_fd, SESSION_BINDINGS_NAME, fd)
            return _parse_records(raw, self.scope)
        finally:
            os.close(fd)

    # ------------------------------------------------------------------ queries

    def get(self, run_id: str) -> dict | None:
        """Return the validated Session-Run binding for ``run_id`` or ``None``."""
        if not _valid_run_id(run_id):
            raise SessionRunInvalid(
                "run_id must be non-empty text without control characters",
            )
        for record in self._load():
            if record["run_id"] == run_id:
                return dict(record)
        return None

    def list_bindings(self) -> list[dict]:
        """Return all validated Session-Run bindings in append order."""
        return [dict(record) for record in self._load()]

    def verify(
        self,
        session_id: str,
        checkpoint_id: str,
        run_id: str,
    ) -> dict:
        """Read-only verification that ``run_id`` is bound to the exact pair.

        Only the Session-Run identity association is checked here; callers
        must still compare the returned digests/snapshot against their own
        verified Binding/Descriptor materials.
        """
        if not _valid_session_id(session_id):
            raise SessionRunInvalid("session_id must match sess-<uuid>")
        if not _valid_checkpoint_id(checkpoint_id):
            raise SessionRunInvalid("checkpoint_id must match chk-<uuid>")
        if not _valid_run_id(run_id):
            raise SessionRunInvalid(
                "run_id must be non-empty text without control characters",
            )
        try:
            records = self._load()
        except SessionRunBusy as failure:
            return _verify_result(
                VERDICT_INDETERMINATE,
                REASON_STORE_BUSY,
                message=str(failure),
            )
        except SessionRunCorrupt as failure:
            return _verify_result(
                VERDICT_FAIL,
                REASON_CORRUPT,
                message=str(failure),
            )
        record = next((item for item in records if item["run_id"] == run_id), None)
        if record is None:
            return _verify_result(VERDICT_FAIL, REASON_NOT_FOUND)
        if (
            record["session_id"] != session_id
            or record["checkpoint_id"] != checkpoint_id
            or record["scope"] != self.scope
        ):
            return _verify_result(
                VERDICT_FAIL,
                REASON_MISMATCH,
                record=record,
                message="session-run binding identity does not match",
            )
        return _verify_result(VERDICT_PASS, REASON_VERIFIED, record=record)

    # ------------------------------------------------------------------- writes

    def _validate_materials(
        self,
        session_id: str,
        checkpoint_id: str,
        run_id: str,
    ) -> tuple[dict, dict, dict]:
        """Validate sessions/checkpoint/binding/descriptor read-only."""
        sessions = session_state.SessionStore(
            self.workspace, provenance=self.provenance,
        )
        try:
            session = sessions.get_session(session_id)
        except session_state.SessionBusy as failure:
            raise SessionRunBusy(str(failure)) from None
        except session_state.SessionInvalid as failure:
            raise SessionRunInvalid(str(failure)) from None
        except session_state.SessionError as failure:
            raise SessionRunCorrupt(f"session state is corrupt: {failure}") from None
        if session is None:
            raise SessionRunCorrupt(f"session not found: {session_id!r}")
        try:
            checkpoint = sessions.get_checkpoint(checkpoint_id)
        except session_state.SessionBusy as failure:
            raise SessionRunBusy(str(failure)) from None
        except session_state.SessionInvalid as failure:
            raise SessionRunInvalid(str(failure)) from None
        except session_state.SessionError as failure:
            raise SessionRunCorrupt(f"session state is corrupt: {failure}") from None
        if checkpoint is None:
            raise SessionRunCorrupt(f"checkpoint not found: {checkpoint_id!r}")
        if checkpoint["session_id"] != session_id:
            raise SessionRunCorrupt(
                "checkpoint does not belong to the requested session",
            )
        checkpoint_snapshot = checkpoint.get("workspace_snapshot")
        if not _tagged_digest(checkpoint_snapshot):
            raise SessionRunCorrupt("checkpoint workspace_snapshot is missing")

        store = run_binding.RunBindingStore(
            self.workspace, scope=self.scope, provenance=self.provenance,
        )
        try:
            binding = store.get(run_id)
        except run_binding.RunBindingBusy as failure:
            raise SessionRunBusy(str(failure)) from None
        except run_binding.RunBindingInvalid as failure:
            raise SessionRunInvalid(str(failure)) from None
        except run_binding.RunBindingError as failure:
            raise SessionRunCorrupt(f"run binding is corrupt: {failure}") from None
        if binding is None:
            raise SessionRunCorrupt(f"run binding not found: {run_id!r}")
        if binding["scope"] != self.scope:
            raise SessionRunCorrupt("run binding has a different scope")
        if checkpoint_snapshot != binding["snapshot"]:
            raise SessionRunCorrupt(
                "checkpoint workspace_snapshot does not match binding snapshot",
            )

        descriptors = run_descriptor.ExecutionDescriptorStore(
            self.workspace, scope=self.scope, provenance=self.provenance,
        )
        try:
            evaluation = descriptors.evaluate(run_id)
        except run_binding.RunBindingBusy as failure:
            raise SessionRunBusy(str(failure)) from None
        except run_binding.RunBindingInvalid as failure:
            raise SessionRunInvalid(str(failure)) from None
        except run_binding.RunBindingError as failure:
            raise SessionRunCorrupt(
                f"execution descriptor is corrupt: {failure}",
            ) from None
        if evaluation.get("input_status") != run_descriptor.STATUS_AVAILABLE:
            raise SessionRunCorrupt(
                f"execution descriptor input is not available: "
                f"{evaluation.get('issues')}",
            )
        descriptor = evaluation.get("descriptor")
        if not isinstance(descriptor, dict):
            raise SessionRunCorrupt("execution descriptor is missing")
        if (
            descriptor.get("scope") != self.scope
            or descriptor.get("run_id") != run_id
            or descriptor.get("binding_record_digest") != line_digest(binding)
            or descriptor.get("snapshot") != binding["snapshot"]
            or descriptor.get("content_digest") != binding["content_digest"]
        ):
            raise SessionRunCorrupt(
                "execution descriptor is not associated with the run binding",
            )
        return session, binding, descriptor

    def _bind_in_sidecar(
        self,
        sidecar_fd: int,
        session_id: str,
        checkpoint_id: str,
        run_id: str,
        binding: dict,
        descriptor: dict,
    ) -> dict:
        fd, created = _open_write(sidecar_fd, SESSION_BINDINGS_NAME)
        written = False
        start: int | None = None
        try:
            _flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                info = os.fstat(fd)
            except OSError:
                raise SessionRunCorrupt(
                    "session-run binding file is unsafe",
                ) from None
            if not _check_regular(info):
                raise SessionRunCorrupt("session-run binding file is unsafe")
            _check_name(sidecar_fd, SESSION_BINDINGS_NAME, fd)
            raw = _read_fd(fd, MAX_STATE_BYTES)
            records = _parse_records(raw, self.scope)
            expected = {
                "session_id": session_id,
                "checkpoint_id": checkpoint_id,
                "run_id": run_id,
                "scope": self.scope,
                "snapshot": binding["snapshot"],
                "content_digest": binding["content_digest"],
                "binding_record_digest": line_digest(binding),
                "descriptor_record_digest": line_digest(descriptor),
            }
            existing = next(
                (item for item in records if item["run_id"] == run_id), None,
            )
            if existing is not None:
                if _payload(existing) == _payload(expected):
                    return dict(existing)
                raise SessionRunConflict(
                    f"session-run binding conflict for run_id {run_id!r}",
                )
            if len(records) >= MAX_RECORDS:
                raise SessionRunLimit(
                    "session-run binding record limit exceeded",
                )
            record = {
                "format": FORMAT,
                "event": EVENT_BOUND,
                **expected,
                "created_at": datetime.now(UTC).isoformat(),
                "provenance": self.provenance,
                "seq": len(records) + 1,
                "prev": _chain_prev(raw),
            }
            _validate_record(record)
            line = canonical_json_bytes(record) + b"\n"
            if len(line) > MAX_JSON_BYTES:
                raise SessionRunLimit(
                    "session-run binding record exceeds the line size limit",
                )
            if len(raw) + len(line) > MAX_STATE_BYTES:
                raise SessionRunLimit(
                    "session-run binding chain exceeds the byte limit",
                )
            start = len(raw)
            if os.write(fd, line) != len(line):
                raise OSError("short append")
            _fsync(fd)
            _fsync(sidecar_fd)
            expected_raw = raw + line
            readback = _read_fd(fd, MAX_STATE_BYTES)
            if readback != expected_raw:
                raise SessionRunCorrupt(
                    "session-run binding append readback does not match "
                    "the written record",
                )
            _check_name(sidecar_fd, SESSION_BINDINGS_NAME, fd)
            written = True
            return dict(record)
        finally:
            try:
                if not written:
                    _rollback(fd, sidecar_fd, created, start)
            finally:
                os.close(fd)

    def bind(
        self,
        session_id: str,
        checkpoint_id: str,
        run_id: str,
    ) -> dict:
        """Bind ``run_id`` to ``(session_id, checkpoint_id)`` with validation.

        Raises ``SessionRunInvalid`` for malformed identifiers,
        ``SessionRunCorrupt`` when referenced Session/Checkpoint/Binding/
        Descriptor state is missing, corrupt, inconsistent or not available,
        ``SessionRunConflict`` when the Run already has a different payload
        (including a rebind to another Session or Checkpoint),
        ``SessionRunBusy`` on lock contention and ``SessionRunLimit`` on
        store limits. The same payload is idempotent and returns the original
        record without appending.
        """
        if not _valid_session_id(session_id):
            raise SessionRunInvalid("session_id must match sess-<uuid>")
        if not _valid_checkpoint_id(checkpoint_id):
            raise SessionRunInvalid("checkpoint_id must match chk-<uuid>")
        if not _valid_run_id(run_id):
            raise SessionRunInvalid(
                "run_id must be non-empty text without control characters",
            )
        _, binding, descriptor = self._validate_materials(
            session_id, checkpoint_id, run_id,
        )
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=True)
            assert sidecar is not None
            sidecar_fd = sidecar[0]
            try:
                return self._bind_in_sidecar(
                    sidecar_fd, session_id, checkpoint_id, run_id,
                    binding, descriptor,
                )
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)


__all__ = [
    "EVENT_BOUND",
    "FORMAT",
    "MAX_JSON_BYTES",
    "MAX_PROVENANCE",
    "MAX_RECORDS",
    "MAX_RUN_ID",
    "MAX_STATE_BYTES",
    "REASON_CORRUPT",
    "REASON_MISMATCH",
    "REASON_NOT_FOUND",
    "REASON_STORE_BUSY",
    "REASON_VERIFIED",
    "SESSION_BINDINGS_NAME",
    "STATE_NAME",
    "VERDICT_FAIL",
    "VERDICT_INDETERMINATE",
    "VERDICT_PASS",
    "SessionRunBindingStore",
    "SessionRunBusy",
    "SessionRunConflict",
    "SessionRunCorrupt",
    "SessionRunError",
    "SessionRunInvalid",
    "SessionRunLimit",
    "line_digest",
]
