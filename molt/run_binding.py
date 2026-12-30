"""Application-layer Run binding sidecar records.

This module is a minimal, standard-library-only sidecar for the M4 Run
binding slice. It stores immutable Run -> Snapshot bindings in
``<workspace>/run-state/bindings.jsonl`` as canonical JSON lines with an
internal hash chain.

A local binding record is only a local declaration. It does not prove that
any execution happened, that an executor consumed the bound Snapshot, or that
a verification ``PASS`` authorizes execution. The hash chain detects a
malformed record, a broken link or a partial line; it cannot detect a
complete rewrite of the chain or removal of a complete suffix.

The sidecar does not define or persist Execution Descriptor, Dispatch Intent,
Event History or lifecycle recovery records, and does not change kernel,
schema or protocol contracts.
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import unicodedata
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes

STATE_NAME = "run-state"
BINDINGS_NAME = "bindings.jsonl"
FORMAT = "molt.run-binding/1"
KIND = "binding"
MAX_RECORDS = 10_000
MAX_STATE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024
MAX_RUN_ID = 200
MAX_PROVENANCE = 400

VERDICT_PASS = "PASS"
VERDICT_FAIL = "FAIL"
VERDICT_INDETERMINATE = "INDETERMINATE"

REASON_ALL_CHECKS_PASSED = "ALL_CHECKS_PASSED"
REASON_BINDINGS_CORRUPT = "BINDINGS_CORRUPT"
REASON_BINDING_NOT_FOUND = "BINDING_NOT_FOUND"
REASON_CONTENT_DIGEST_MISSING = "CONTENT_DIGEST_MISSING"
REASON_CONTENT_DIGEST_MISMATCH = "CONTENT_DIGEST_MISMATCH"
REASON_SNAPSHOT_MISMATCH = "SNAPSHOT_MISMATCH"
REASON_SNAPSHOT_MISSING = "SNAPSHOT_MISSING"
REASON_SNAPSHOT_NOT_COMMITTED = "SNAPSHOT_NOT_COMMITTED"
REASON_SNAPSHOT_COMMIT_UNCONFIRMED = "SNAPSHOT_COMMIT_UNCONFIRMED"
REASON_STORE_BUSY = "STORE_BUSY"

_RECORD_KEYS = frozenset({
    "format", "kind", "scope", "run_id", "snapshot", "generation",
    "content_digest", "created_at", "provenance", "seq", "prev",
})
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RW_FLAGS = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK


class RunBindingError(ValueError):
    """Base class for Run binding sidecar errors."""


class RunBindingInvalid(RunBindingError):
    """Invalid argument, workspace path or store configuration."""


class RunBindingConflict(RunBindingError):
    """A run_id is already bound to a different payload."""


class RunBindingCorrupt(RunBindingError):
    """The sidecar, file or record chain is unsafe, corrupt or inconsistent."""


class RunBindingBusy(RunBindingError):
    """The binding file lock is held by another writer or reader."""


class RunBindingLimit(RunBindingError):
    """The binding store would exceed a record, line or byte limit."""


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
    except RunBindingCorrupt:
        raise
    except (ValueError, RecursionError, UnicodeEncodeError):
        pass
    raise RunBindingCorrupt("run binding record is not canonical JSON") from None


def _validate_record(record) -> dict:
    if not isinstance(record, dict) or record.keys() != _RECORD_KEYS:
        raise RunBindingCorrupt("run binding record is invalid")
    if (
        record["format"] != FORMAT
        or record["kind"] != KIND
        or not _tagged_digest(record["scope"])
        or not _valid_run_id(record["run_id"])
        or not _tagged_digest(record["snapshot"])
        or type(record["generation"]) is not int
        or record["generation"] < 1
        or not _tagged_digest(record["content_digest"])
        or not _utc(record["created_at"])
        or not _safe_text(record["provenance"], MAX_PROVENANCE)
        or type(record["seq"]) is not int
        or record["seq"] < 1
        or not (record["prev"] is None or _hex_digest(record["prev"]))
    ):
        raise RunBindingCorrupt("run binding record is invalid")
    return record


def _parse_records(raw: bytes, scope: str) -> list[dict]:
    if len(raw) > MAX_STATE_BYTES:
        raise RunBindingCorrupt("run binding chain exceeds the byte limit")
    if raw and not raw.endswith(b"\n"):
        raise RunBindingCorrupt("run binding chain is truncated")
    records: list[dict] = []
    seen: set[str] = set()
    snapshot_content: dict[str, str] = {}
    prev: str | None = None
    for seq, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            raise RunBindingCorrupt("run binding chain contains an invalid line")
        if len(records) >= MAX_RECORDS:
            raise RunBindingCorrupt("run binding chain exceeds the record limit")
        record = _validate_record(_decode(line))
        if record["scope"] != scope:
            raise RunBindingCorrupt("run binding record has a different scope")
        if record["seq"] != seq:
            raise RunBindingCorrupt("run binding sequence is not contiguous")
        if record["prev"] != prev:
            raise RunBindingCorrupt("run binding chain link does not match")
        if record["run_id"] in seen:
            raise RunBindingCorrupt("run binding chain duplicates a run_id")
        seen.add(record["run_id"])
        known = snapshot_content.get(record["snapshot"])
        if known is not None and known != record["content_digest"]:
            raise RunBindingCorrupt(
                "run binding chain binds a snapshot to different content",
            )
        snapshot_content[record["snapshot"]] = record["content_digest"]
        records.append(record)
        prev = sha256_bytes(line + b"\n")
    return records


def _chain_prev(raw: bytes) -> str | None:
    if not raw:
        return None
    start = raw.rfind(b"\n", 0, len(raw) - 1) + 1
    return sha256_bytes(raw[start:])


def _payload(record: dict) -> tuple:
    return (
        record["scope"], record["snapshot"],
        record["generation"], record["content_digest"],
    )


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
        raise RunBindingCorrupt("run binding path is unsafe") from None
    if not os.path.samestat(named, opened):
        raise RunBindingCorrupt("run binding path is unsafe")


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        try:
            chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        except OSError:
            raise RunBindingCorrupt("run binding file cannot be read") from None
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
        raise RunBindingBusy("run binding store is busy") from None
    except OSError:
        raise RunBindingCorrupt("run binding store cannot be locked") from None


def _open_bindings_read(sidecar_fd: int) -> int | None:
    try:
        fd = os.open(BINDINGS_NAME, _READ_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise RunBindingCorrupt("run binding file is unsafe") from None
    try:
        if not _check_regular(os.fstat(fd)):
            raise RunBindingCorrupt("run binding file is unsafe")
        _check_name(sidecar_fd, BINDINGS_NAME, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_bindings_write(sidecar_fd: int) -> tuple[int, bool]:
    created = False
    try:
        fd = os.open(BINDINGS_NAME, _RW_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        try:
            fd = os.open(
                BINDINGS_NAME, _RW_FLAGS | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=sidecar_fd,
            )
            created = True
        except FileExistsError:
            try:
                fd = os.open(BINDINGS_NAME, _RW_FLAGS, dir_fd=sidecar_fd)
            except OSError:
                raise RunBindingCorrupt("run binding file is unsafe") from None
        except OSError:
            raise RunBindingCorrupt("run binding file is unsafe") from None
    except OSError:
        raise RunBindingCorrupt("run binding file is unsafe") from None
    try:
        if created:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                raise RunBindingCorrupt("run binding file is unsafe") from None
        if not _check_regular(os.fstat(fd)):
            raise RunBindingCorrupt("run binding file is unsafe")
        _check_name(sidecar_fd, BINDINGS_NAME, fd)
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


def _result(
    verdict: str,
    reason_code: str,
    run_id: str,
    binding: dict | None,
) -> dict:
    return {
        "verdict": verdict,
        "reason_code": reason_code,
        "run_id": run_id,
        "binding": binding,
        "execution_authorized": False,
        "execution_proof": False,
    }


class RunBindingStore:
    """Private local binding store for one scope under ``<workspace>/run-state``.

    The store opens the workspace and sidecar without following symbolic links,
    requires private permissions and checks every record before returning any
    result. Bindings are immutable: the same ``run_id`` with the same payload
    returns the original record without appending; a different payload raises
    ``RunBindingConflict`` and leaves the original record intact.
    """

    def __init__(self, workspace: Path | str, *, scope: str, provenance: str = "local"):
        workspace_path = Path(workspace)
        if not workspace_path.is_absolute():
            raise RunBindingInvalid("run binding workspace must be an absolute path")
        if not _tagged_digest(scope):
            raise RunBindingInvalid("scope must be a sha256:<64 hex> digest")
        if not _safe_text(provenance, MAX_PROVENANCE):
            raise RunBindingInvalid("provenance must be non-empty text without control characters")
        self.workspace = workspace_path
        self.scope = scope
        self.provenance = provenance

    @property
    def bindings_path(self) -> Path:
        return self.workspace / STATE_NAME / BINDINGS_NAME

    def _open_workspace(self) -> int:
        try:
            fd = os.open(self.workspace, _DIR_FLAGS)
        except OSError:
            raise RunBindingCorrupt("run binding workspace is missing or unsafe") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise RunBindingCorrupt("run binding workspace is missing or unsafe")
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
                raise RunBindingCorrupt("run binding sidecar is unsafe") from None
        try:
            fd = os.open(STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd)
        except FileNotFoundError:
            if create:
                raise RunBindingCorrupt("run binding sidecar is missing") from None
            return None
        except OSError:
            raise RunBindingCorrupt("run binding sidecar is unsafe") from None
        try:
            if created:
                try:
                    os.fchmod(fd, 0o700)
                except OSError:
                    raise RunBindingCorrupt("run binding sidecar is unsafe") from None
            if not _check_dir(os.fstat(fd)):
                raise RunBindingCorrupt("run binding sidecar is unsafe")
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
        fd = _open_bindings_read(sidecar_fd)
        if fd is None:
            return []
        try:
            _flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            try:
                info = os.fstat(fd)
            except OSError:
                raise RunBindingCorrupt("run binding file is unsafe") from None
            if not _check_regular(info):
                raise RunBindingCorrupt("run binding file is unsafe")
            _check_name(sidecar_fd, BINDINGS_NAME, fd)
            raw = _read_fd(fd, MAX_STATE_BYTES)
            try:
                after = os.fstat(fd)
            except OSError:
                raise RunBindingCorrupt("run binding file is unsafe") from None
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            ):
                raise RunBindingCorrupt("run binding file changed during the read")
            _check_name(sidecar_fd, BINDINGS_NAME, fd)
            return _parse_records(raw, self.scope)
        finally:
            os.close(fd)

    def _bind_in_sidecar(
        self,
        sidecar_fd: int,
        run_id: str,
        snapshot: str,
        generation: int,
        content_digest: str,
    ) -> dict:
        fd, created = _open_bindings_write(sidecar_fd)
        written = False
        start: int | None = None
        try:
            _flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                info = os.fstat(fd)
            except OSError:
                raise RunBindingCorrupt("run binding file is unsafe") from None
            if not _check_regular(info):
                raise RunBindingCorrupt("run binding file is unsafe")
            _check_name(sidecar_fd, BINDINGS_NAME, fd)
            raw = _read_fd(fd, MAX_STATE_BYTES)
            records = _parse_records(raw, self.scope)
            existing = next((record for record in records if record["run_id"] == run_id), None)
            if existing is not None:
                if _payload(existing) == (self.scope, snapshot, generation, content_digest):
                    return existing
                raise RunBindingConflict(f"run binding conflict for run_id {run_id!r}")
            if any(
                record["snapshot"] == snapshot and record["content_digest"] != content_digest
                for record in records
            ):
                raise RunBindingConflict(
                    f"snapshot {snapshot!r} is already bound to different content",
                )
            if len(records) >= MAX_RECORDS:
                raise RunBindingLimit("run binding record limit exceeded")
            record = {
                "format": FORMAT,
                "kind": KIND,
                "scope": self.scope,
                "run_id": run_id,
                "snapshot": snapshot,
                "generation": generation,
                "content_digest": content_digest,
                "created_at": datetime.now(UTC).isoformat(),
                "provenance": self.provenance,
                "seq": len(records) + 1,
                "prev": _chain_prev(raw),
            }
            _validate_record(record)
            line = canonical_json_bytes(record) + b"\n"
            if len(line) > MAX_JSON_BYTES:
                raise RunBindingLimit("run binding record exceeds the line size limit")
            if len(raw) + len(line) > MAX_STATE_BYTES:
                raise RunBindingLimit("run binding chain exceeds the byte limit")
            start = len(raw)
            if os.write(fd, line) != len(line):
                raise OSError("short append")
            _fsync(fd)
            _fsync(sidecar_fd)
            expected = raw + line
            readback = _read_fd(fd, MAX_STATE_BYTES)
            if readback != expected:
                raise RunBindingCorrupt(
                    "run binding append readback does not match the written record",
                )
            written = True
            return record
        finally:
            try:
                if not written and start is not None:
                    _rollback(fd, sidecar_fd, created, start)
            finally:
                os.close(fd)

    def bind(
        self,
        run_id: str,
        *,
        snapshot: str,
        generation: int,
        content_digest: str,
    ) -> dict:
        """Bind ``run_id`` to one deterministic Snapshot declared committed by the caller.

        ``snapshot`` and ``content_digest`` must be ``sha256:<64 lowercase hex>``
        digests; mutable references such as branches, tags and ``latest`` are
        rejected. ``generation`` must be a positive integer. This method only
        validates digest format and trusts the caller's declaration that the
        Snapshot is committed; it does not query kernel commit state. The same
        run_id with the same payload is idempotent and returns the original
        record; a different payload raises ``RunBindingConflict`` without
        overwriting. Binding a Snapshot that is already recorded with a
        different ``content_digest`` also raises ``RunBindingConflict`` even
        for a different ``run_id``.
        """
        if not _valid_run_id(run_id):
            raise RunBindingInvalid("run_id must be non-empty text without control characters")
        if not _tagged_digest(snapshot):
            raise RunBindingInvalid(
                "snapshot must be a deterministic sha256:<64 hex> digest",
            )
        if type(generation) is not int or generation < 1:
            raise RunBindingInvalid("generation must be a positive integer")
        if not _tagged_digest(content_digest):
            raise RunBindingInvalid("content_digest must be a sha256:<64 hex> digest")
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=True)
            assert sidecar is not None
            sidecar_fd = sidecar[0]
            try:
                return self._bind_in_sidecar(
                    sidecar_fd, run_id, snapshot, generation, content_digest,
                )
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def get(self, run_id: str) -> dict | None:
        """Return the binding for ``run_id`` or ``None`` when it is absent.

        Every line and the full chain are validated before any result is
        returned; corruption raises ``RunBindingCorrupt`` and lock contention
        raises ``RunBindingBusy``.
        """
        if not _valid_run_id(run_id):
            raise RunBindingInvalid("run_id must be non-empty text without control characters")
        for record in self._load():
            if record["run_id"] == run_id:
                return record
        return None

    def list_bindings(self) -> list[dict]:
        """Return all validated binding records in append order."""
        return self._load()

    def verify(
        self,
        run_id: str,
        *,
        content_digest: str | None = None,
        snapshot: str | None = None,
        snapshot_committed: bool | None = None,
    ) -> dict:
        """Verify a local binding record against supplied review material.

        Returns a dict with ``verdict`` (``PASS``, ``FAIL`` or
        ``INDETERMINATE``) and ``reason_code``. Corrupt/conflicting store
        records, digest or snapshot mismatches and a confirmed uncommitted
        Snapshot yield ``FAIL``. A missing binding, missing material
        (``content_digest`` or ``snapshot``) or an unconfirmed Snapshot commit
        yield ``INDETERMINATE``. ``snapshot`` may be omitted as a keyword
        argument, but omitting it can never yield ``PASS``. Only matching
        ``content_digest`` and ``snapshot`` material with
        ``snapshot_committed=True`` yields ``PASS``.

        ``snapshot_committed``, ``snapshot`` and ``content_digest`` are
        caller-supplied assertions and material only; this module does not
        independently obtain or verify commit proof or content. ``PASS``
        verifies only the local binding record against the supplied material.
        It is neither execution authorization nor proof that an execution
        occurred or consumed the Snapshot, and is not independent review;
        ``execution_authorized`` and ``execution_proof`` are always false.
        """
        if not _valid_run_id(run_id):
            raise RunBindingInvalid("run_id must be non-empty text without control characters")
        if content_digest is not None and not _tagged_digest(content_digest):
            raise RunBindingInvalid("content_digest must be a sha256:<64 hex> digest")
        if snapshot is not None and not _tagged_digest(snapshot):
            raise RunBindingInvalid("snapshot must be a deterministic sha256:<64 hex> digest")
        if snapshot_committed is not None and type(snapshot_committed) is not bool:
            raise RunBindingInvalid("snapshot_committed must be True, False or None")
        try:
            records = self._load()
        except RunBindingCorrupt:
            return _result(VERDICT_FAIL, REASON_BINDINGS_CORRUPT, run_id, None)
        except RunBindingBusy:
            return _result(VERDICT_INDETERMINATE, REASON_STORE_BUSY, run_id, None)
        record = next((item for item in records if item["run_id"] == run_id), None)
        if record is None:
            return _result(VERDICT_INDETERMINATE, REASON_BINDING_NOT_FOUND, run_id, None)
        binding = dict(record)
        if content_digest is not None and content_digest != binding["content_digest"]:
            return _result(
                VERDICT_FAIL, REASON_CONTENT_DIGEST_MISMATCH, run_id, binding,
            )
        if snapshot is not None and snapshot != binding["snapshot"]:
            return _result(VERDICT_FAIL, REASON_SNAPSHOT_MISMATCH, run_id, binding)
        if snapshot_committed is False:
            return _result(VERDICT_FAIL, REASON_SNAPSHOT_NOT_COMMITTED, run_id, binding)
        if snapshot is None:
            return _result(
                VERDICT_INDETERMINATE, REASON_SNAPSHOT_MISSING, run_id, binding,
            )
        if content_digest is None:
            return _result(
                VERDICT_INDETERMINATE, REASON_CONTENT_DIGEST_MISSING, run_id, binding,
            )
        if snapshot_committed is None:
            return _result(
                VERDICT_INDETERMINATE, REASON_SNAPSHOT_COMMIT_UNCONFIRMED, run_id, binding,
            )
        return _result(VERDICT_PASS, REASON_ALL_CHECKS_PASSED, run_id, binding)


__all__ = [
    "BINDINGS_NAME",
    "FORMAT",
    "KIND",
    "MAX_JSON_BYTES",
    "MAX_PROVENANCE",
    "MAX_RECORDS",
    "MAX_RUN_ID",
    "MAX_STATE_BYTES",
    "REASON_ALL_CHECKS_PASSED",
    "REASON_BINDINGS_CORRUPT",
    "REASON_BINDING_NOT_FOUND",
    "REASON_CONTENT_DIGEST_MISMATCH",
    "REASON_CONTENT_DIGEST_MISSING",
    "REASON_SNAPSHOT_COMMIT_UNCONFIRMED",
    "REASON_SNAPSHOT_MISMATCH",
    "REASON_SNAPSHOT_MISSING",
    "REASON_SNAPSHOT_NOT_COMMITTED",
    "REASON_STORE_BUSY",
    "RunBindingBusy",
    "RunBindingConflict",
    "RunBindingCorrupt",
    "RunBindingError",
    "RunBindingInvalid",
    "RunBindingLimit",
    "RunBindingStore",
    "STATE_NAME",
    "VERDICT_FAIL",
    "VERDICT_INDETERMINATE",
    "VERDICT_PASS",
]
