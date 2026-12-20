"""Persistent single-intent claim store for C1-IA/1 P3 preparation.

One intent id maps to at most one claim file under ``state_dir/claims``. The
first claim is created with ``O_CREAT | O_EXCL | O_NOFOLLOW`` so duplicate
attempts cannot overwrite or bypass it. Transitions are atomic replace with
fsync. Any unreadable, malformed or non-regular claim file fails closed as
``ClaimCorrupt``. A caller or record mismatch is rejected, and an occupied
claim (including ``sent_unknown`` and ``resolved``) never allows a blind
re-dispatch.

Pure standard library only; no molt import and no network use.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CLAIM_SCHEMA_VERSION = 1
STATES = ("intent", "sent", "sent_unknown", "resolved")
RESOLVE_OUTCOMES = ("committed", "not_found", "rejected")
INTENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
RECORD_KEYS = frozenset(
    ("v", "intent_id", "caller", "record", "state", "outcome")
)


class ClaimError(Exception):
    """Base class for claim store failures."""


class ClaimInvalid(ClaimError):
    """Raised for malformed inputs or illegal transitions."""


class ClaimExists(ClaimError):
    """Raised on duplicate claim creation for an already-claimed intent."""


class ClaimMismatch(ClaimError):
    """Raised when caller or authorization record does not match the claim."""


class ClaimCorrupt(ClaimError):
    """Raised when a claim file cannot be trusted; fail closed."""


class ClaimNotFound(ClaimError):
    """Raised when a transition targets a missing claim."""


@dataclass(frozen=True)
class ClaimRecord:
    intent_id: str
    caller: str
    record: str
    state: str
    outcome: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": CLAIM_SCHEMA_VERSION,
            "intent_id": self.intent_id,
            "caller": self.caller,
            "record": self.record,
            "state": self.state,
            "outcome": self.outcome,
        }


def _validate_intent_id(intent_id: str) -> str:
    if not isinstance(intent_id, str) or not INTENT_ID.fullmatch(intent_id):
        raise ClaimInvalid(f"invalid intent id: {intent_id!r}")
    return intent_id


def _canonical_record(record: object) -> str:
    if isinstance(record, str):
        if not record:
            raise ClaimInvalid("record must be non-empty")
        return record
    if isinstance(record, Mapping):
        try:
            encoded = json.dumps(
                record, sort_keys=True, separators=(",", ":"), ensure_ascii=True
            )
        except (TypeError, ValueError) as exc:
            raise ClaimInvalid("record is not JSON serializable") from exc
        return "json:" + encoded
    raise ClaimInvalid("record must be a non-empty string or mapping")


def _validate_caller(caller: str) -> str:
    if not isinstance(caller, str) or not caller.strip():
        raise ClaimInvalid("caller must be a non-empty string")
    return caller


def _encode(record: ClaimRecord) -> bytes:
    return (
        json.dumps(
            record.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        + "\n"
    ).encode("utf-8")


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


class ClaimStore:
    """File-backed single-intent claims rooted at a caller-supplied state_dir."""

    def __init__(self, state_dir: Path) -> None:
        self._state_dir = Path(state_dir)
        self._claims_dir = self._state_dir / "claims"

    @property
    def state_dir(self) -> Path:
        return self._state_dir

    @property
    def claims_dir(self) -> Path:
        return self._claims_dir

    def _ensure_dir(self) -> None:
        if self._claims_dir.is_symlink():
            raise ClaimCorrupt("claims directory must not be a symlink")
        self._claims_dir.mkdir(parents=True, exist_ok=True)
        if not self._claims_dir.is_dir():
            raise ClaimCorrupt("claims path is not a directory")

    def _path(self, intent_id: str) -> Path:
        _validate_intent_id(intent_id)
        return self._claims_dir / f"{intent_id}.json"

    def _read(self, intent_id: str) -> ClaimRecord:
        path = self._path(intent_id)
        try:
            info = os.lstat(path)
        except FileNotFoundError as exc:
            raise ClaimNotFound(intent_id) from exc
        except OSError as exc:
            raise ClaimCorrupt(f"cannot stat claim {intent_id}") from exc
        if not stat.S_ISREG(info.st_mode):
            raise ClaimCorrupt(f"claim {intent_id} is not a regular file")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ClaimCorrupt(f"cannot read claim {intent_id}") from exc
        return self._decode(intent_id, raw)

    def _decode(self, intent_id: str, raw: bytes) -> ClaimRecord:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ClaimCorrupt(f"claim {intent_id} is not valid JSON") from exc
        if not isinstance(data, dict) or set(data) != RECORD_KEYS:
            raise ClaimCorrupt(f"claim {intent_id} has invalid fields")
        if data["v"] != CLAIM_SCHEMA_VERSION:
            raise ClaimCorrupt(f"claim {intent_id} has unsupported version")
        if data["intent_id"] != intent_id:
            raise ClaimCorrupt(f"claim {intent_id} id mismatch")
        caller = data["caller"]
        record = data["record"]
        state = data["state"]
        outcome = data["outcome"]
        if not isinstance(caller, str) or not caller.strip():
            raise ClaimCorrupt(f"claim {intent_id} caller invalid")
        if not isinstance(record, str) or not record:
            raise ClaimCorrupt(f"claim {intent_id} record invalid")
        if state not in STATES:
            raise ClaimCorrupt(f"claim {intent_id} state invalid")
        if outcome is not None and (
            not isinstance(outcome, str) or outcome not in RESOLVE_OUTCOMES
        ):
            raise ClaimCorrupt(f"claim {intent_id} outcome invalid")
        if state == "resolved" and outcome is None:
            raise ClaimCorrupt(f"claim {intent_id} resolved without outcome")
        if state != "resolved" and outcome is not None:
            raise ClaimCorrupt(f"claim {intent_id} outcome before resolve")
        return ClaimRecord(intent_id, caller, record, state, outcome)

    def _check_identity(
        self, claim: ClaimRecord, caller: str, record: str
    ) -> None:
        if claim.caller != caller or claim.record != record:
            raise ClaimMismatch(
                f"claim {claim.intent_id} belongs to a different caller or record"
            )

    def _replace(self, record: ClaimRecord) -> None:
        path = self._path(record.intent_id)
        data = _encode(record)
        tmp = self._claims_dir / (
            f".{record.intent_id}.{os.getpid()}.{os.urandom(8).hex()}.tmp"
        )
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            _write_all(fd, data)
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        os.close(fd)
        try:
            os.replace(tmp, path)
            _fsync_dir(self._claims_dir)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def acquire(self, intent_id: str, caller: str, record: object) -> ClaimRecord:
        """Create the single claim for ``intent_id`` in state ``intent``."""

        _validate_intent_id(intent_id)
        caller = _validate_caller(caller)
        record_key = _canonical_record(record)
        self._ensure_dir()
        path = self._path(intent_id)
        claim = ClaimRecord(intent_id, caller, record_key, "intent")
        try:
            fd = os.open(
                path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
        except FileExistsError as exc:
            # Never overwrite or fall through: inspect only to classify denial.
            try:
                existing = self._read(intent_id)
            except ClaimCorrupt:
                raise ClaimCorrupt(
                    f"existing claim {intent_id} is corrupt; refusing"
                ) from exc
            if existing.caller != caller or existing.record != record_key:
                raise ClaimMismatch(
                    f"claim {intent_id} exists for another caller or record"
                ) from exc
            raise ClaimExists(
                f"claim {intent_id} already exists in state {existing.state}"
            ) from exc
        except OSError as exc:
            raise ClaimError(f"cannot create claim {intent_id}: {exc}") from exc
        try:
            _write_all(fd, _encode(claim))
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
        os.close(fd)
        _fsync_dir(self._claims_dir)
        return claim

    def _transition(
        self,
        intent_id: str,
        caller: str,
        record: object,
        allowed_from: tuple[str, ...],
        new_state: str,
        outcome: str | None = None,
    ) -> ClaimRecord:
        _validate_intent_id(intent_id)
        caller = _validate_caller(caller)
        record_key = _canonical_record(record)
        current = self._read(intent_id)
        self._check_identity(current, caller, record_key)
        if current.state not in allowed_from:
            raise ClaimInvalid(
                f"claim {intent_id} state {current.state} cannot become {new_state}"
            )
        if new_state == "resolved":
            if outcome not in RESOLVE_OUTCOMES:
                raise ClaimInvalid(f"invalid resolve outcome: {outcome!r}")
        elif outcome is not None:
            raise ClaimInvalid("outcome is only valid on resolve")
        updated = ClaimRecord(
            intent_id, caller, record_key, new_state, outcome
        )
        self._replace(updated)
        return updated

    def record_sent(self, intent_id: str, caller: str, record: object) -> ClaimRecord:
        """Mark the authorized intent as dispatched (native receipt)."""

        return self._transition(
            intent_id, caller, record, ("intent",), "sent"
        )

    def mark_unknown(
        self, intent_id: str, caller: str, record: object
    ) -> ClaimRecord:
        """Mark a sent intent as having an unknown external outcome."""

        return self._transition(
            intent_id, caller, record, ("sent",), "sent_unknown"
        )

    def resolve(
        self,
        intent_id: str,
        caller: str,
        record: object,
        outcome: str,
    ) -> ClaimRecord:
        """Resolve a sent or unknown intent with an externally verified outcome."""

        return self._transition(
            intent_id,
            caller,
            record,
            ("sent", "sent_unknown"),
            "resolved",
            outcome,
        )

    def get(self, intent_id: str) -> ClaimRecord:
        _validate_intent_id(intent_id)
        return self._read(intent_id)

    def dispatch_allowed(self, intent_id: str) -> bool:
        """Return True only for a fresh intent id with no claim entry at all."""

        _validate_intent_id(intent_id)
        path = self._path(intent_id)
        try:
            os.lstat(path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False

    def retry_blocked_reason(self, intent_id: str) -> str:
        """Describe why a re-dispatch is refused; never returns allowed for occupied."""

        _validate_intent_id(intent_id)
        path = self._path(intent_id)
        try:
            os.lstat(path)
        except FileNotFoundError:
            return "fresh"
        except OSError:
            return "corrupt"
        try:
            claim = self._read(intent_id)
        except ClaimError:
            return "corrupt"
        return f"occupied:{claim.state}"
