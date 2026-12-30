"""Application-layer Execution Descriptor sidecar records.

This module is a minimal, standard-library-only sidecar for the M4 Run
contract Execution Descriptor slice (R16). It stores immutable per-Run
descriptors in ``<workspace>/run-state/descriptors.jsonl`` as canonical JSON
lines with an internal hash chain, separate from ``bindings.jsonl``.

A descriptor is one-way linked to an already persisted binding record via the
canonical line digest of that binding. Registering a descriptor requires an
existing valid binding for the same ``run_id`` and copies the immutability
fields (``scope``, ``snapshot``, ``generation``, ``content_digest``,
``binding_seq``, ``binding_record_digest``) from it. Binding v1 has no reverse
pointer to a descriptor, so complete file removal, whole-chain rewrite or
suffix truncation of either file cannot be detected locally.

Declared input availability is checked locally from shape rules. Executor,
model and provider require a tagged ``artifact_digest``; ``adapter`` requires
both a ``revision`` and a tagged ``artifact_digest`` because a revision string
alone cannot fixedly identify an input; a missing or null digest is reported
as ``unavailable``. ``config_ref`` entries marked
``mutable``, and ``local_file`` sources or ``external_service`` version
references that look like literal ``latest``/``head`` tokens or mutable
``http(s)/ftp`` URLs, are reported as ``CONFIG_MUTABLE`` even when a
``content_digest`` is present. An ``external_service`` reference is fixed only
when it has a tagged ``content_digest``: ``version_binding_verified`` is a
caller declaration and cannot substitute for a digest or independent
verification, so a missing digest is always
``CONFIG_VERSION_BINDING_UNVERIFIED`` regardless of that boolean. These checks
are lexical only: this slice does not query the real kernel or any external
service, does not verify declared content, and does not implement Dispatch
Intent, dispatch, recovery, lifecycle states, reference release or garbage
collection. It never authorizes execution or dispatch.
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
from molt.run_binding import (
    MAX_PROVENANCE,
    MAX_RUN_ID,
    STATE_NAME,
    RunBindingBusy,
    RunBindingCorrupt,
    RunBindingError,
    RunBindingStore,
)

DESCRIPTORS_NAME = "descriptors.jsonl"
FORMAT = "molt.run-descriptor/1"
KIND = "descriptor"
MAX_RECORDS = 10_000
MAX_STATE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024
MAX_TEXT = 4096
MAX_COMMIT = 64
MIN_COMMIT = 7

STATUS_AVAILABLE = "available"
STATUS_UNAVAILABLE = "unavailable"
STATUS_INDETERMINATE = "indeterminate"

REASON_INPUT_AVAILABLE = "INPUT_AVAILABLE"
REASON_DESCRIPTOR_NOT_FOUND = "DESCRIPTOR_NOT_FOUND"
REASON_DESCRIPTORS_CORRUPT = "DESCRIPTORS_CORRUPT"
REASON_BINDINGS_CORRUPT = "BINDINGS_CORRUPT"
REASON_BINDING_MISMATCH = "BINDING_MISMATCH"
REASON_STORE_BUSY = "STORE_BUSY"
REASON_CONFIG_MISSING = "CONFIG_MISSING"
REASON_CONFIG_MUTABLE = "CONFIG_MUTABLE"
REASON_CONFIG_UNVERIFIABLE = "CONFIG_UNVERIFIABLE"
REASON_CONFIG_VERSION_BINDING_UNVERIFIED = "CONFIG_VERSION_BINDING_UNVERIFIED"
REASON_EXECUTOR_MISSING = "EXECUTOR_MISSING"
REASON_EXECUTOR_ARTIFACT_DIGEST_MISSING = "EXECUTOR_ARTIFACT_DIGEST_MISSING"
REASON_ADAPTER_MISSING = "ADAPTER_MISSING"
REASON_ADAPTER_REVISION_MISSING = "ADAPTER_REVISION_MISSING"
REASON_ADAPTER_ARTIFACT_DIGEST_MISSING = "ADAPTER_ARTIFACT_DIGEST_MISSING"
REASON_MODEL_ARTIFACT_DIGEST_MISSING = "MODEL_ARTIFACT_DIGEST_MISSING"
REASON_PROVIDER_ARTIFACT_DIGEST_MISSING = "PROVIDER_ARTIFACT_DIGEST_MISSING"

_RECORD_KEYS = frozenset({
    "format", "kind", "scope", "run_id",
    "binding_record_digest", "binding_seq", "snapshot", "generation",
    "content_digest", "config_ref", "executor", "adapter", "model",
    "provider", "created_at", "provenance", "seq", "prev",
})
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RW_FLAGS = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK


class RunDescriptorError(RunBindingError):
    """Base class for Run Execution Descriptor sidecar errors."""


class RunDescriptorInvalid(RunDescriptorError):
    """Invalid argument, identity shape, workspace path or store configuration."""


class RunDescriptorConflict(RunDescriptorError):
    """A run_id already has a different descriptor or is missing its binding."""


class RunDescriptorCorrupt(RunDescriptorError):
    """The descriptor sidecar, file, chain or binding association is unsafe,
    corrupt or inconsistent."""


class RunDescriptorLimit(RunDescriptorError):
    """The descriptor store would exceed a record, line or byte limit."""


class _StoreFailure(Exception):
    """Internal fail-closed reason carrier used by evaluate."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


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
    except RunDescriptorCorrupt:
        raise
    except (ValueError, RecursionError, UnicodeEncodeError):
        pass
    raise RunDescriptorCorrupt("run descriptor record is not canonical JSON") from None


def _validate_run_id(run_id) -> str:
    if not _valid_run_id(run_id):
        raise RunDescriptorInvalid("run_id must be non-empty text without control characters")
    return run_id


def _require_text(value, field: str) -> str:
    if not _safe_text(value, MAX_TEXT):
        raise RunDescriptorInvalid(
            f"{field} must be non-empty text without control characters",
        )
    return value


def _require_tagged(value, field: str) -> str:
    if not _tagged_digest(value):
        raise RunDescriptorInvalid(f"{field} must be a sha256:<64 hex> digest")
    return value


def _require_shape(value, required: frozenset, optional: frozenset, field: str) -> dict:
    if not isinstance(value, dict):
        raise RunDescriptorInvalid(f"{field} must be a JSON object")
    keys = set(value)
    if any(not isinstance(key, str) for key in keys):
        raise RunDescriptorInvalid(f"{field} keys must be strings")
    allowed = required | optional
    if not required.issubset(keys) or not keys.issubset(allowed):
        raise RunDescriptorInvalid(f"{field} has an invalid key set")
    return value


def _validate_config_ref(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise RunDescriptorInvalid("config_ref must be null or a JSON object")
    kind = value.get("kind")
    if not isinstance(kind, str):
        raise RunDescriptorInvalid("config_ref.kind must be a string")
    if kind == "local_file":
        _require_shape(value, frozenset({"kind", "source", "content_digest"}), frozenset(), "config_ref")
        _require_text(value["source"], "config_ref.source")
        _require_tagged(value["content_digest"], "config_ref.content_digest")
        return value
    if kind == "git":
        _require_shape(
            value,
            frozenset({"kind", "repository", "commit", "path"}),
            frozenset({"content_digest"}),
            "config_ref",
        )
        _require_text(value["repository"], "config_ref.repository")
        commit = value["commit"]
        if (
            not isinstance(commit, str)
            or not (MIN_COMMIT <= len(commit) <= MAX_COMMIT)
            or any(char not in "0123456789abcdef" for char in commit)
        ):
            raise RunDescriptorInvalid(
                "config_ref.commit must be 7-64 lowercase hex characters",
            )
        _require_text(value["path"], "config_ref.path")
        if "content_digest" in value:
            _require_tagged(value["content_digest"], "config_ref.content_digest")
        return value
    if kind == "external_service":
        _require_shape(
            value,
            frozenset({"kind", "service", "resource", "version_scope", "version_id"}),
            frozenset({"content_digest", "version_binding_verified"}),
            "config_ref",
        )
        for field in ("service", "resource", "version_scope", "version_id"):
            _require_text(value[field], f"config_ref.{field}")
        if "content_digest" in value:
            _require_tagged(value["content_digest"], "config_ref.content_digest")
        if "version_binding_verified" in value and type(value["version_binding_verified"]) is not bool:
            raise RunDescriptorInvalid(
                "config_ref.version_binding_verified must be a boolean",
            )
        return value
    if kind == "mutable":
        _require_shape(value, frozenset({"kind", "reference"}), frozenset(), "config_ref")
        _require_text(value["reference"], "config_ref.reference")
        return value
    if kind == "unverifiable":
        _require_shape(value, frozenset({"kind", "note"}), frozenset(), "config_ref")
        _require_text(value["note"], "config_ref.note")
        return value
    raise RunDescriptorInvalid("config_ref.kind is not supported")


def _validate_executor_like(value, field: str):
    if value is None:
        return None
    _require_shape(
        value,
        frozenset({"identity", "version"}),
        frozenset({"artifact_digest"}),
        field,
    )
    _require_text(value["identity"], f"{field}.identity")
    _require_text(value["version"], f"{field}.version")
    if "artifact_digest" in value and value["artifact_digest"] is not None:
        _require_tagged(value["artifact_digest"], f"{field}.artifact_digest")
    return value


def _validate_executor(value):
    return _validate_executor_like(value, "executor")


def _validate_model(value):
    return _validate_executor_like(value, "model")


def _validate_adapter(value):
    if value is None:
        return None
    _require_shape(
        value,
        frozenset(),
        frozenset({"revision", "artifact_digest"}),
        "adapter",
    )
    if "revision" in value:
        _require_text(value["revision"], "adapter.revision")
    if "artifact_digest" in value and value["artifact_digest"] is not None:
        _require_tagged(value["artifact_digest"], "adapter.artifact_digest")
    return value


def _validate_provider(value):
    return _validate_executor_like(value, "provider")


def _is_mutable_reference(text: str) -> bool:
    lowered = text.strip().lower()
    if lowered.startswith(("http://", "https://", "ftp://")):
        return True
    normalized = lowered
    for separator in ("/", ":", "@", "?", "#", "&", "="):
        normalized = normalized.replace(separator, "/")
    return any(token in ("latest", "head") for token in normalized.split("/"))


def _validate_descriptor_record(record) -> dict:
    if not isinstance(record, dict) or record.keys() != _RECORD_KEYS:
        raise RunDescriptorCorrupt("run descriptor record is invalid")
    if (
        record["format"] != FORMAT
        or record["kind"] != KIND
        or not _tagged_digest(record["scope"])
        or not _valid_run_id(record["run_id"])
        or not _tagged_digest(record["binding_record_digest"])
        or type(record["binding_seq"]) is not int
        or record["binding_seq"] < 1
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
        raise RunDescriptorCorrupt("run descriptor record is invalid")
    try:
        _validate_config_ref(record["config_ref"])
        _validate_executor(record["executor"])
        _validate_adapter(record["adapter"])
        _validate_model(record["model"])
        _validate_provider(record["provider"])
    except RunDescriptorInvalid:
        raise RunDescriptorCorrupt("run descriptor record is invalid") from None
    return record


def _parse_descriptor_records(raw: bytes, scope: str) -> list[dict]:
    if len(raw) > MAX_STATE_BYTES:
        raise RunDescriptorCorrupt("run descriptor chain exceeds the byte limit")
    if raw and not raw.endswith(b"\n"):
        raise RunDescriptorCorrupt("run descriptor chain is truncated")
    records: list[dict] = []
    seen: set[str] = set()
    prev: str | None = None
    for seq, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            raise RunDescriptorCorrupt("run descriptor chain contains an invalid line")
        if len(records) >= MAX_RECORDS:
            raise RunDescriptorCorrupt("run descriptor chain exceeds the record limit")
        record = _validate_descriptor_record(_decode(line))
        if record["scope"] != scope:
            raise RunDescriptorCorrupt("run descriptor record has a different scope")
        if record["seq"] != seq:
            raise RunDescriptorCorrupt("run descriptor sequence is not contiguous")
        if record["prev"] != prev:
            raise RunDescriptorCorrupt("run descriptor chain link does not match")
        if record["run_id"] in seen:
            raise RunDescriptorCorrupt("run descriptor chain duplicates a run_id")
        seen.add(record["run_id"])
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
        record["scope"],
        record["binding_record_digest"],
        record["binding_seq"],
        record["snapshot"],
        record["generation"],
        record["content_digest"],
        record["config_ref"],
        record["executor"],
        record["adapter"],
        record["model"],
        record["provider"],
    )


def _binding_line_digest(binding: dict) -> str:
    return "sha256:" + sha256_bytes(canonical_json_bytes(binding) + b"\n")


def _matches_binding(record: dict, binding: dict) -> bool:
    return (
        record["scope"] == binding["scope"]
        and record["binding_record_digest"] == _binding_line_digest(binding)
        and record["binding_seq"] == binding["seq"]
        and record["snapshot"] == binding["snapshot"]
        and record["generation"] == binding["generation"]
        and record["content_digest"] == binding["content_digest"]
    )


def _descriptor_issues(record: dict) -> list[dict]:
    issues: list[dict] = []
    config = record["config_ref"]
    if config is None:
        issues.append({"category": "config", "reason_code": REASON_CONFIG_MISSING})
    elif config["kind"] == "mutable":
        issues.append({"category": "config", "reason_code": REASON_CONFIG_MUTABLE})
    elif config["kind"] == "unverifiable":
        issues.append({"category": "config", "reason_code": REASON_CONFIG_UNVERIFIABLE})
    elif config["kind"] == "local_file":
        if _is_mutable_reference(config["source"]):
            issues.append({"category": "config", "reason_code": REASON_CONFIG_MUTABLE})
    elif config["kind"] == "external_service":
        if (
            _is_mutable_reference(config["version_id"])
            or _is_mutable_reference(config["version_scope"])
        ):
            issues.append({"category": "config", "reason_code": REASON_CONFIG_MUTABLE})
        elif "content_digest" not in config:
            issues.append({
                "category": "config",
                "reason_code": REASON_CONFIG_VERSION_BINDING_UNVERIFIED,
            })
    executor = record["executor"]
    if executor is None:
        issues.append({"category": "executor", "reason_code": REASON_EXECUTOR_MISSING})
    elif executor.get("artifact_digest") is None:
        issues.append({
            "category": "executor",
            "reason_code": REASON_EXECUTOR_ARTIFACT_DIGEST_MISSING,
        })
    adapter = record["adapter"]
    if adapter is None:
        issues.append({"category": "adapter", "reason_code": REASON_ADAPTER_MISSING})
    elif adapter.get("revision") is None:
        issues.append({
            "category": "adapter",
            "reason_code": REASON_ADAPTER_REVISION_MISSING,
        })
    elif adapter.get("artifact_digest") is None:
        issues.append({
            "category": "adapter",
            "reason_code": REASON_ADAPTER_ARTIFACT_DIGEST_MISSING,
        })
    model = record["model"]
    if model is not None and model.get("artifact_digest") is None:
        issues.append({
            "category": "model",
            "reason_code": REASON_MODEL_ARTIFACT_DIGEST_MISSING,
        })
    provider = record["provider"]
    if provider is not None and provider.get("artifact_digest") is None:
        issues.append({
            "category": "provider",
            "reason_code": REASON_PROVIDER_ARTIFACT_DIGEST_MISSING,
        })
    return issues


def _evaluate_result(
    run_id: str,
    status: str,
    issues: list[dict],
    descriptor: dict | None,
) -> dict:
    return {
        "run_id": run_id,
        "input_status": status,
        "issues": issues,
        "descriptor": descriptor,
        "execution_authorized": False,
        "dispatch_authorized": False,
        "execution_proof": False,
    }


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
        raise RunDescriptorCorrupt("run descriptor path is unsafe") from None
    if not os.path.samestat(named, opened):
        raise RunDescriptorCorrupt("run descriptor path is unsafe")


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        try:
            chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        except OSError:
            raise RunDescriptorCorrupt("run descriptor file cannot be read") from None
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
        raise RunBindingBusy("run descriptor store is busy") from None
    except OSError:
        raise RunDescriptorCorrupt("run descriptor store cannot be locked") from None


def _open_descriptors_read(sidecar_fd: int) -> int | None:
    try:
        fd = os.open(DESCRIPTORS_NAME, _READ_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise RunDescriptorCorrupt("run descriptor file is unsafe") from None
    try:
        if not _check_regular(os.fstat(fd)):
            raise RunDescriptorCorrupt("run descriptor file is unsafe")
        _check_name(sidecar_fd, DESCRIPTORS_NAME, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_descriptors_write(sidecar_fd: int) -> tuple[int, bool]:
    created = False
    try:
        fd = os.open(DESCRIPTORS_NAME, _RW_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        try:
            fd = os.open(
                DESCRIPTORS_NAME,
                _RW_FLAGS | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=sidecar_fd,
            )
            created = True
        except FileExistsError:
            try:
                fd = os.open(DESCRIPTORS_NAME, _RW_FLAGS, dir_fd=sidecar_fd)
            except OSError:
                raise RunDescriptorCorrupt("run descriptor file is unsafe") from None
        except OSError:
            raise RunDescriptorCorrupt("run descriptor file is unsafe") from None
    except OSError:
        raise RunDescriptorCorrupt("run descriptor file is unsafe") from None
    try:
        if created:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                raise RunDescriptorCorrupt("run descriptor file is unsafe") from None
        if not _check_regular(os.fstat(fd)):
            raise RunDescriptorCorrupt("run descriptor file is unsafe")
        _check_name(sidecar_fd, DESCRIPTORS_NAME, fd)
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


class ExecutionDescriptorStore:
    """Local Execution Descriptor sidecar for one workspace and scope.

    The store requires an existing valid binding in
    ``RunBindingStore(workspace, scope=scope)`` before a descriptor may be
    registered. Descriptor records are immutable and idempotent per
    ``run_id``; reads validate the full descriptor chain and cross-check every
    descriptor against the current binding records, failing closed on any
    corruption or inconsistency. Queries never create ``run-state/``.

    ``evaluate`` reports declared input availability only. It is neither
    execution nor dispatch authorization and never proves execution.
    """

    def __init__(self, workspace: Path | str, *, scope: str, provenance: str = "local"):
        workspace_path = Path(workspace)
        if not workspace_path.is_absolute():
            raise RunDescriptorInvalid("run descriptor workspace must be an absolute path")
        if not _tagged_digest(scope):
            raise RunDescriptorInvalid("scope must be a sha256:<64 hex> digest")
        if not _safe_text(provenance, MAX_PROVENANCE):
            raise RunDescriptorInvalid(
                "provenance must be non-empty text without control characters",
            )
        # Validate shared binding-store configuration eagerly without I/O.
        RunBindingStore(workspace_path, scope=scope, provenance=provenance)
        self.workspace = workspace_path
        self.scope = scope
        self.provenance = provenance

    @property
    def descriptors_path(self) -> Path:
        return self.workspace / STATE_NAME / DESCRIPTORS_NAME

    def _open_workspace(self) -> int:
        try:
            fd = os.open(self.workspace, _DIR_FLAGS)
        except OSError:
            raise RunDescriptorCorrupt("run descriptor workspace is missing or unsafe") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise RunDescriptorCorrupt("run descriptor workspace is missing or unsafe")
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
                raise RunDescriptorCorrupt("run descriptor sidecar is unsafe") from None
        try:
            fd = os.open(STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd)
        except FileNotFoundError:
            if create:
                raise RunDescriptorCorrupt("run descriptor sidecar is missing") from None
            return None
        except OSError:
            raise RunDescriptorCorrupt("run descriptor sidecar is unsafe") from None
        try:
            if created:
                try:
                    os.fchmod(fd, 0o700)
                except OSError:
                    raise RunDescriptorCorrupt("run descriptor sidecar is unsafe") from None
            if not _check_dir(os.fstat(fd)):
                raise RunDescriptorCorrupt("run descriptor sidecar is unsafe")
            _check_name(workspace_fd, STATE_NAME, fd)
            if created:
                _fsync(workspace_fd)
        except BaseException:
            os.close(fd)
            raise
        return fd, created

    def _load_bindings(self) -> list[dict]:
        store = RunBindingStore(self.workspace, scope=self.scope)
        try:
            return store.list_bindings()
        except RunBindingBusy:
            raise _StoreFailure(REASON_STORE_BUSY) from None
        except RunBindingCorrupt:
            raise _StoreFailure(REASON_BINDINGS_CORRUPT) from None

    def _load_bindings_or_raise(self) -> list[dict]:
        try:
            return self._load_bindings()
        except _StoreFailure as failure:
            if failure.reason_code == REASON_STORE_BUSY:
                raise RunBindingBusy("run descriptor store is busy") from None
            raise RunDescriptorCorrupt(
                f"run descriptor binding store is corrupt: {failure.reason_code}",
            ) from None

    def _load_descriptor_records(self) -> list[dict]:
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=False)
            if sidecar is None:
                return []
            sidecar_fd = sidecar[0]
            try:
                return self._load_descriptor_records_from_sidecar(sidecar_fd)
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def _load_descriptor_records_from_sidecar(self, sidecar_fd: int) -> list[dict]:
        fd = _open_descriptors_read(sidecar_fd)
        if fd is None:
            return []
        try:
            _flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            try:
                info = os.fstat(fd)
            except OSError:
                raise RunDescriptorCorrupt("run descriptor file is unsafe") from None
            if not _check_regular(info):
                raise RunDescriptorCorrupt("run descriptor file is unsafe")
            _check_name(sidecar_fd, DESCRIPTORS_NAME, fd)
            raw = _read_fd(fd, MAX_STATE_BYTES)
            try:
                after = os.fstat(fd)
            except OSError:
                raise RunDescriptorCorrupt("run descriptor file is unsafe") from None
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            ):
                raise RunDescriptorCorrupt("run descriptor file changed during the read")
            _check_name(sidecar_fd, DESCRIPTORS_NAME, fd)
            return _parse_descriptor_records(raw, self.scope)
        finally:
            os.close(fd)

    def _load_validated(self) -> list[dict]:
        # Bindings and descriptors are separate sidecar files without a shared
        # lock, so a concurrent committed run can be read as a torn pair. Retry
        # the full reload a bounded number of times on transient cross-file
        # BINDING_MISMATCH; structural corruption and lock contention fail
        # immediately as before.
        for attempt in range(3):
            bindings = self._load_bindings()
            try:
                records = self._load_descriptor_records()
            except RunBindingBusy:
                raise _StoreFailure(REASON_STORE_BUSY) from None
            except RunDescriptorCorrupt:
                raise _StoreFailure(REASON_DESCRIPTORS_CORRUPT) from None
            by_run = {binding["run_id"]: binding for binding in bindings}
            mismatch = False
            for record in records:
                binding = by_run.get(record["run_id"])
                if binding is None or not _matches_binding(record, binding):
                    mismatch = True
                    break
            if not mismatch:
                return records
            if attempt == 2:
                raise _StoreFailure(REASON_BINDING_MISMATCH)
        raise _StoreFailure(REASON_BINDING_MISMATCH)

    def _load_or_raise(self) -> list[dict]:
        try:
            return self._load_validated()
        except _StoreFailure as failure:
            if failure.reason_code == REASON_STORE_BUSY:
                raise RunBindingBusy("run descriptor store is busy") from None
            raise RunDescriptorCorrupt(
                f"run descriptor store is corrupt or inconsistent: {failure.reason_code}",
            ) from None

    def _register_in_sidecar(
        self,
        sidecar_fd: int,
        run_id: str,
        *,
        config_ref,
        executor,
        adapter,
        model,
        provider,
    ) -> dict:
        fd, created = _open_descriptors_write(sidecar_fd)
        written = False
        start: int | None = None
        try:
            _flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                info = os.fstat(fd)
            except OSError:
                raise RunDescriptorCorrupt("run descriptor file is unsafe") from None
            if not _check_regular(info):
                raise RunDescriptorCorrupt("run descriptor file is unsafe")
            _check_name(sidecar_fd, DESCRIPTORS_NAME, fd)
            # Re-read bindings under the descriptor exclusive lock so that a
            # concurrent committed run cannot be validated against a stale
            # lock-outside binding snapshot.
            bindings = self._load_bindings_or_raise()
            bindings_by_run = {item["run_id"]: item for item in bindings}
            binding = bindings_by_run.get(run_id)
            if binding is None:
                raise RunDescriptorConflict(
                    f"cannot register a descriptor without a run binding for run_id {run_id!r}",
                )
            raw = _read_fd(fd, MAX_STATE_BYTES)
            records = _parse_descriptor_records(raw, self.scope)
            for record in records:
                existing_binding = bindings_by_run.get(record["run_id"])
                if existing_binding is None or not _matches_binding(record, existing_binding):
                    raise RunDescriptorCorrupt(
                        "run descriptor does not match the current run binding",
                    )
            record = {
                "format": FORMAT,
                "kind": KIND,
                "scope": self.scope,
                "run_id": run_id,
                "binding_record_digest": _binding_line_digest(binding),
                "binding_seq": binding["seq"],
                "snapshot": binding["snapshot"],
                "generation": binding["generation"],
                "content_digest": binding["content_digest"],
                "config_ref": config_ref,
                "executor": executor,
                "adapter": adapter,
                "model": model,
                "provider": provider,
                "created_at": datetime.now(UTC).isoformat(),
                "provenance": self.provenance,
                "seq": len(records) + 1,
                "prev": _chain_prev(raw),
            }
            _validate_descriptor_record(record)
            existing = next(
                (item for item in records if item["run_id"] == run_id),
                None,
            )
            if existing is not None:
                if _payload(existing) == _payload(record):
                    return existing
                raise RunDescriptorConflict(
                    f"run descriptor conflict for run_id {run_id!r}",
                )
            if len(records) >= MAX_RECORDS:
                raise RunDescriptorLimit("run descriptor record limit exceeded")
            line = canonical_json_bytes(record) + b"\n"
            if len(line) > MAX_JSON_BYTES:
                raise RunDescriptorLimit("run descriptor record exceeds the line size limit")
            if len(raw) + len(line) > MAX_STATE_BYTES:
                raise RunDescriptorLimit("run descriptor chain exceeds the byte limit")
            start = len(raw)
            if os.write(fd, line) != len(line):
                raise OSError("short append")
            _fsync(fd)
            _fsync(sidecar_fd)
            expected = raw + line
            readback = _read_fd(fd, MAX_STATE_BYTES)
            if readback != expected:
                raise RunDescriptorCorrupt(
                    "run descriptor append readback does not match the written record",
                )
            written = True
            return record
        finally:
            try:
                if not written and start is not None:
                    _rollback(fd, sidecar_fd, created, start)
            finally:
                os.close(fd)

    def register(
        self,
        run_id: str,
        *,
        config_ref=None,
        executor=None,
        adapter=None,
        model=None,
        provider=None,
    ) -> dict:
        """Register one immutable Execution Descriptor for a bound ``run_id``.

        The ``run_id`` must already have a valid binding in the shared
        ``RunBindingStore(workspace, scope=scope)``; missing or mismatched
        bindings reject the write before any sidecar file is created. Binding
        fields (``binding_record_digest``, ``binding_seq``, ``snapshot``,
        ``generation``, ``content_digest``) are copied automatically.

        The same ``run_id`` with the same payload is idempotent and returns
        the original record without appending; a different payload raises
        ``RunDescriptorConflict`` and never overwrites. Invalid identity shapes
        raise ``RunDescriptorInvalid``. Under concurrency at most one valid
        descriptor per ``run_id`` is stored; contenders may raise
        ``RunBindingBusy`` or observe the existing record.
        """
        _validate_run_id(run_id)
        config_ref = _validate_config_ref(config_ref)
        executor = _validate_executor(executor)
        adapter = _validate_adapter(adapter)
        model = _validate_model(model)
        provider = _validate_provider(provider)
        bindings = self._load_bindings_or_raise()
        binding = next(
            (item for item in bindings if item["run_id"] == run_id),
            None,
        )
        if binding is None:
            raise RunDescriptorConflict(
                f"cannot register a descriptor without a run binding for run_id {run_id!r}",
            )
        workspace_fd = self._open_workspace()
        try:
            sidecar = self._open_sidecar(workspace_fd, create=True)
            assert sidecar is not None
            sidecar_fd = sidecar[0]
            try:
                return self._register_in_sidecar(
                    sidecar_fd,
                    run_id,
                    config_ref=config_ref,
                    executor=executor,
                    adapter=adapter,
                    model=model,
                    provider=provider,
                )
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def get(self, run_id: str) -> dict | None:
        """Return the validated descriptor for ``run_id`` or ``None``.

        The descriptor chain and its association with the current bindings
        are fully validated before returning. Corruption or binding/
        descriptor inconsistency raises ``RunDescriptorCorrupt``; lock
        contention raises ``RunBindingBusy``. Queries never create
        ``run-state/`` or ``descriptors.jsonl``.
        """
        _validate_run_id(run_id)
        for record in self._load_or_raise():
            if record["run_id"] == run_id:
                return record
        return None

    def list_descriptors(self) -> list[dict]:
        """Return all validated descriptor records in append order.

        Fail closed on corruption, unsafe storage, binding inconsistency or
        lock contention; no partial result is returned.
        """
        return self._load_or_raise()

    def evaluate(self, run_id: str) -> dict:
        """Report declared input availability for one bound Run.

        Returns ``input_status`` as ``available``, ``unavailable`` or
        ``indeterminate`` with a stable ``issues`` list of ``{category,
        reason_code}`` entries. Store corruption, unsafe storage, lock
        contention or binding/descriptor inconsistency yield ``indeterminate``
        (``DESCRIPTORS_CORRUPT``, ``BINDINGS_CORRUPT``, ``BINDING_MISMATCH`` or
        ``STORE_BUSY``). A missing descriptor yields ``unavailable`` with
        category ``descriptor`` / ``DESCRIPTOR_NOT_FOUND``. All declared
        inputs fixed and verifiable yield ``available`` with category
        ``input`` / ``INPUT_AVAILABLE``. Any other issue yields
        ``unavailable`` and lists all issues in stable category order.

        This method is strictly read-only and never creates ``run-state/``
        or ``descriptors.jsonl``. It never authorizes execution or dispatch;
        ``execution_authorized``, ``dispatch_authorized`` and
        ``execution_proof`` are always ``False``.
        """
        _validate_run_id(run_id)
        try:
            records = self._load_validated()
        except _StoreFailure as failure:
            return _evaluate_result(
                run_id,
                STATUS_INDETERMINATE,
                [{"category": "store", "reason_code": failure.reason_code}],
                None,
            )
        descriptor = next(
            (record for record in records if record["run_id"] == run_id),
            None,
        )
        if descriptor is None:
            return _evaluate_result(
                run_id,
                STATUS_UNAVAILABLE,
                [{"category": "descriptor", "reason_code": REASON_DESCRIPTOR_NOT_FOUND}],
                None,
            )
        issues = _descriptor_issues(descriptor)
        if issues:
            return _evaluate_result(
                run_id,
                STATUS_UNAVAILABLE,
                issues,
                dict(descriptor),
            )
        return _evaluate_result(
            run_id,
            STATUS_AVAILABLE,
            [{"category": "input", "reason_code": REASON_INPUT_AVAILABLE}],
            dict(descriptor),
        )


__all__ = [
    "DESCRIPTORS_NAME",
    "FORMAT",
    "KIND",
    "MAX_COMMIT",
    "MAX_JSON_BYTES",
    "MAX_PROVENANCE",
    "MAX_RECORDS",
    "MAX_RUN_ID",
    "MAX_STATE_BYTES",
    "MAX_TEXT",
    "MIN_COMMIT",
    "REASON_ADAPTER_ARTIFACT_DIGEST_MISSING",
    "REASON_ADAPTER_MISSING",
    "REASON_ADAPTER_REVISION_MISSING",
    "REASON_BINDINGS_CORRUPT",
    "REASON_BINDING_MISMATCH",
    "REASON_CONFIG_MISSING",
    "REASON_CONFIG_MUTABLE",
    "REASON_CONFIG_UNVERIFIABLE",
    "REASON_CONFIG_VERSION_BINDING_UNVERIFIED",
    "REASON_DESCRIPTOR_NOT_FOUND",
    "REASON_DESCRIPTORS_CORRUPT",
    "REASON_EXECUTOR_ARTIFACT_DIGEST_MISSING",
    "REASON_EXECUTOR_MISSING",
    "REASON_INPUT_AVAILABLE",
    "REASON_MODEL_ARTIFACT_DIGEST_MISSING",
    "REASON_PROVIDER_ARTIFACT_DIGEST_MISSING",
    "REASON_STORE_BUSY",
    "STATUS_AVAILABLE",
    "STATUS_INDETERMINATE",
    "STATUS_UNAVAILABLE",
    "ExecutionDescriptorStore",
    "RunDescriptorConflict",
    "RunDescriptorCorrupt",
    "RunDescriptorError",
    "RunDescriptorInvalid",
    "RunDescriptorLimit",
]
