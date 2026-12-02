"""Private local records for project decisions and captured drafts."""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import unicodedata
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes
from molt.version_files import validate_paths, validate_sizes

STATE_NAME = "project-state"
RECORD_FORMAT = "molt.project-state/1"
DRAFT_FORMAT = "molt.project-draft/1"
MODE_FORMAT = "molt.project-mode/1"
MODE_NAME = "mode.json"
TREES_NAME = "trees.jsonl"
TREE_META_FORMAT = "molt.tree-meta/1"
TREE_INDEX_FORMAT = "molt.tree-index/1"
TREE_ROLES = ("begin", "read-tree", "opencode")
PROJECT_MODES = ("off", "draft", "auto", "on")
MAX_RECORDS = 10_000
MAX_DRAFTS = 1_000
MAX_TREE_RECORDS = 10_000
MAX_STATE_BYTES = 64 * 1024 * 1024
# A canonical record or metadata object fits within this with 64 managed paths.
MAX_JSON_BYTES = 64 * 1024

_COMMON = {"format", "kind", "id", "created_at", "provenance", "policy", "reason", "files", "prev"}
_EXTRA = {
    "skipped": {"decision"},
    "draft": {"base", "draft_sha256"},
    "promoted": {"draft_id", "base", "snapshot", "event", "generation", "changed"},
    "off_override": {"mode"},
}
_ID_PREFIX = {"skipped": "skip", "draft": "draft", "promoted": "promote", "off_override": "override"}
_TREE_META_KEYS = frozenset({
    "format", "role", "snapshot", "generation", "branch", "label",
    "task_sha256", "session", "created_at", "writer", "pinned", "retention_until",
})
_TREE_INDEX_KEYS = _TREE_META_KEYS | {"tree", "meta"}
_TREE_WRITERS = ("synthetic", "local")
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_AUDIT = "audit.jsonl"


class ProjectStateCorrupt(ValueError):
    def __init__(self):
        super().__init__("project-state is corrupt or unsafe")


def is_reserved_project_path(path: str) -> bool:
    return path.split("/", 1)[0] == STATE_NAME


def _keys(value, keys: set[str]) -> bool:
    return isinstance(value, dict) and value.keys() == keys


def _short_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 400


def _digest(value) -> bool:
    return isinstance(value, str) and is_sha256_hex(value)


def _tagged_digest(value) -> bool:
    return isinstance(value, str) and value.startswith("sha256:") and _digest(value[7:])


def _id(value, prefix: str) -> bool:
    return (
        isinstance(value, str) and value.startswith(prefix + "-")
        and _UUID.fullmatch(value[len(prefix) + 1:]) is not None
    )


def _policy(value) -> bool:
    return (
        _keys(value, {"source", "sha256", "mode"}) and value["source"] in ("builtin", "file")
        and _tagged_digest(value["sha256"]) and value["mode"] in ("off", "draft", "auto", "on")
    )


def _reason(value) -> bool:
    return _keys(value, {"text", "source"}) and all(_short_text(item) for item in value.values())


def _base(value) -> bool:
    return (
        _keys(value, {"generation", "head", "branch"})
        and type(value["generation"]) is int and value["generation"] >= 0
        and isinstance(value["branch"], str) and _BRANCH.fullmatch(value["branch"]) is not None
        and (
            _digest(value["head"]) if value["generation"]
            else value["head"] is None and value["branch"] == "main"
        )
    )


def _utc(value) -> bool:
    if not isinstance(value, str) or "T" not in value:
        return False
    try:
        return datetime.fromisoformat(value).utcoffset() == timedelta(0)
    except ValueError:
        return False


def _tree_text(value, limit: int) -> bool:
    if not isinstance(value, str) or len(value) > limit:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _tree_path(value) -> bool:
    return _tree_text(value, 4096) and bool(value) and os.path.isabs(value)


def _validate_tree(record: dict, keys: frozenset[str], fmt: str) -> None:
    if (
        not _keys(record, keys) or record["format"] != fmt
        or record["role"] not in TREE_ROLES
        or not (record["snapshot"] is None or _tagged_digest(record["snapshot"]))
        or type(record["generation"]) is not int or record["generation"] < 0
        or not (
            record["branch"] is None
            or isinstance(record["branch"], str) and _BRANCH.fullmatch(record["branch"]) is not None
        )
        or not (record["label"] is None or _tree_text(record["label"], 80))
        or not (
            record["task_sha256"] is None
            or isinstance(record["task_sha256"], str)
            and record["task_sha256"].startswith("sha256:")
            and _digest(record["task_sha256"][7:])
        )
        or not (record["session"] is None or _tree_text(record["session"], 120))
        or not _utc(record["created_at"])
        or record["writer"] not in _TREE_WRITERS
        or record["pinned"] is not False
        or record["retention_until"] is not None
    ):
        raise ProjectStateCorrupt()
    if record["role"] in {"read-tree", "opencode"}:
        if record["snapshot"] is None or record["branch"] is not None:
            raise ProjectStateCorrupt()
    elif record["branch"] is None:
        raise ProjectStateCorrupt()


def validate_tree_meta(record: dict) -> dict:
    _validate_tree(record, _TREE_META_KEYS, TREE_META_FORMAT)
    return record


def validate_tree_index(record: dict) -> dict:
    _validate_tree(record, _TREE_INDEX_KEYS, TREE_INDEX_FORMAT)
    if not _tree_path(record["tree"]) or not _tree_path(record["meta"]):
        raise ProjectStateCorrupt()
    return record


def _validate_paths(paths: list[str]) -> None:
    try:
        validate_paths(paths)
    except ValueError:
        raise ProjectStateCorrupt() from None
    if any(is_reserved_project_path(path) for path in paths):
        raise ProjectStateCorrupt()


def _decode(raw: bytes) -> dict:
    try:
        value = json.loads(raw)
        if isinstance(value, dict) and canonical_json_bytes(value) == raw:
            return value
    except (ValueError, RecursionError):
        pass
    raise ProjectStateCorrupt()


def _check_entry(info: os.stat_result, *, directory: bool = False) -> None:
    mode = stat.S_IMODE(info.st_mode)
    if directory:
        valid = stat.S_ISDIR(info.st_mode) and mode == 0o700
    else:
        valid = stat.S_ISREG(info.st_mode) and mode == 0o600 and info.st_nlink == 1
    if not valid or info.st_uid != os.getuid():
        raise ProjectStateCorrupt()


def _open_file(directory_fd: int, name: str, flags: int = _READ_FLAGS) -> int:
    fd = os.open(name, flags, dir_fd=directory_fd)
    try:
        _check_entry(os.fstat(fd))
    except BaseException:
        with suppress(BaseException):
            os.close(fd)
        raise
    return fd


@contextmanager
def _closing_fd(fd: int):
    try:
        yield
    except BaseException:
        with suppress(BaseException):
            os.close(fd)
        raise
    else:
        os.close(fd)


def _read_bytes(directory_fd: int, name: str, limit: int, *, missing_ok: bool = False) -> bytes | None:
    try:
        with os.fdopen(_open_file(directory_fd, name), "rb") as handle:
            data = handle.read(limit + 1)
    except OSError as exc:
        if missing_ok and isinstance(exc, FileNotFoundError):
            return None
        raise ProjectStateCorrupt() from None
    if len(data) > limit:
        raise ProjectStateCorrupt()
    return data


_TREE_SLOT_PREFIX = "molt-tree-"
_TREE_PROJECT_NAME = "project"
_TREE_META_NAME = "meta.json"
_TREE_ROLE_ROOT = {"begin": "edits", "read-tree": "exports", "opencode": "exports"}


@dataclass(frozen=True)
class _TreeObservation:
    """One read-only view of a record's slot, re-observed before reporting."""

    root: tuple
    slot: tuple | None
    meta: tuple | None
    project: tuple | None

    @property
    def missing(self) -> bool:
        return (
            self.root[0] == "missing" or self.slot == ("missing",)
            or self.project == ("missing",)
        )


def _entry_identity(info: os.stat_result) -> tuple[int, int, int]:
    return (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode))


def _fstat_entry(fd: int) -> os.stat_result:
    try:
        return os.fstat(fd)
    except OSError:
        raise ProjectStateCorrupt() from None


def _open_canonical(path: Path) -> tuple[tuple, int | None]:
    """Open an absolute canonical directory without following symbolic links.

    A missing required component is reported only after every ancestor was
    opened and identified. Any other failure means the binding cannot be
    verified and is not evidence of a missing tree.
    """
    parts = path.parts
    if not path.is_absolute() or not parts:
        raise ProjectStateCorrupt()
    try:
        fd = os.open(parts[0], _DIR_FLAGS)
    except OSError:
        raise ProjectStateCorrupt() from None
    try:
        ancestors = [_entry_identity(_fstat_entry(fd))]
        for index, part in enumerate(parts[1:]):
            if part in ("", ".", ".."):
                raise ProjectStateCorrupt()
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                marker = ("missing", tuple(parts[index + 1:]), tuple(ancestors))
                os.close(fd)
                fd = -1
                return marker, None
            except OSError:
                raise ProjectStateCorrupt() from None
            os.close(fd)
            fd = child
            ancestors.append(_entry_identity(_fstat_entry(fd)))
        return ("present", ancestors[-1]), fd
    except BaseException:
        if fd >= 0:
            with suppress(BaseException):
                os.close(fd)
        raise


def _check_name_binding(name: str, fd: int, parent_fd: int) -> None:
    try:
        named = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except OSError:
        raise ProjectStateCorrupt() from None
    if not os.path.samestat(named, _fstat_entry(fd)):
        raise ProjectStateCorrupt()


def _check_name_absent(name: str, parent_fd: int) -> None:
    """Require ``name`` to remain absent under a stably bound parent."""
    try:
        os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError:
        raise ProjectStateCorrupt() from None
    raise ProjectStateCorrupt()


def _recheck_canonical(path: Path, binding: tuple) -> None:
    """Re-open the canonical root and require the same binding at round end."""
    again, fd = _open_canonical(path)
    try:
        if again != binding:
            raise ProjectStateCorrupt()
    finally:
        if fd is not None:
            os.close(fd)


def _slot_name(record: dict, root: Path) -> str:
    tree, meta = record["tree"], record["meta"]
    slot_dir = os.path.dirname(tree)
    slot = os.path.basename(slot_dir)
    root_text = str(root)
    if (
        not slot.startswith(_TREE_SLOT_PREFIX) or len(slot) == len(_TREE_SLOT_PREFIX)
        or os.path.dirname(slot_dir) != root_text
        or tree != os.path.join(root_text, slot, _TREE_PROJECT_NAME)
        or meta != os.path.join(root_text, slot, _TREE_META_NAME)
    ):
        raise ProjectStateCorrupt()
    return slot


def _observe_project(slot_fd: int) -> tuple:
    try:
        fd = os.open(_TREE_PROJECT_NAME, _DIR_FLAGS, dir_fd=slot_fd)
    except FileNotFoundError:
        return ("missing",)
    except OSError:
        raise ProjectStateCorrupt() from None
    with _closing_fd(fd):
        _check_name_binding(_TREE_PROJECT_NAME, fd, slot_fd)
        return ("present", _entry_identity(_fstat_entry(fd)))


def _check_root_binding(canonical: Path, configured: Path) -> None:
    """Verify the configured root path still binds to the canonical root.

    The final component may legitimately be absent: a stable, strictly
    resolved parent then confirms that the configured path names the same
    location as the canonical root. Only the parent is resolved strictly, so
    plain ``..`` paths and valid ancestor aliases still report a missing tree
    instead of corruption. A dangling or circular alias, an alias re-pointed
    during the read, or a final object whose identity differs from the
    canonical root is corruption.
    """
    if configured == canonical:
        return
    try:
        parent = configured.parent.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ProjectStateCorrupt() from None
    candidate = parent / configured.name
    if candidate == canonical:
        return
    try:
        info = os.stat(candidate)
    except FileNotFoundError:
        raise ProjectStateCorrupt() from None
    except OSError:
        raise ProjectStateCorrupt() from None
    try:
        canonical_info = os.stat(canonical)
    except OSError:
        raise ProjectStateCorrupt() from None
    if not os.path.samestat(info, canonical_info):
        raise ProjectStateCorrupt()


def _observe_tree(record: dict, roots: tuple[Path, Path]) -> _TreeObservation:
    canonical, configured = roots
    _check_root_binding(canonical, configured)
    observation = _observe_tree_at(record, canonical)
    _check_root_binding(canonical, configured)
    return observation


def _observe_tree_at(record: dict, root: Path) -> _TreeObservation:
    slot = _slot_name(record, root)
    root_binding, root_fd = _open_canonical(root)
    if root_fd is None:
        _recheck_canonical(root, root_binding)
        return _TreeObservation(root_binding, None, None, None)
    with _closing_fd(root_fd):
        _check_entry(_fstat_entry(root_fd), directory=True)
        try:
            slot_fd = os.open(slot, _DIR_FLAGS, dir_fd=root_fd)
        except FileNotFoundError:
            # A stable parent must confirm the absent slot at round end too.
            _recheck_canonical(root, root_binding)
            _check_name_absent(slot, root_fd)
            # The absence probe ran on the pinned descriptor. If the root path
            # was swapped for another root that does carry the slot after the
            # probe, the old descriptor alone cannot tell; require the parent
            # path to still bind to the same root before keeping the missing
            # conclusion.
            _recheck_canonical(root, root_binding)
            return _TreeObservation(root_binding, ("missing",), None, None)
        except OSError:
            raise ProjectStateCorrupt() from None
        with _closing_fd(slot_fd):
            _check_entry(_fstat_entry(slot_fd), directory=True)
            _check_name_binding(slot, slot_fd, root_fd)
            slot_binding = ("present", _entry_identity(_fstat_entry(slot_fd)))
            try:
                meta_fd = _open_file(slot_fd, _TREE_META_NAME)
            except FileNotFoundError:
                raise ProjectStateCorrupt() from None
            except OSError:
                raise ProjectStateCorrupt() from None
            with _closing_fd(meta_fd):
                _check_name_binding(_TREE_META_NAME, meta_fd, slot_fd)
                meta_binding = ("present", _entry_identity(_fstat_entry(meta_fd)))
                project_binding = _observe_project(slot_fd)
                # Every round re-checks the full chain after the deepest read.
                # All reads happen first; the slot name is re-bound after the
                # metadata and project observations, so an old descriptor
                # cannot hide a moved slot.
                _recheck_canonical(root, root_binding)
                _check_entry(_fstat_entry(root_fd), directory=True)
                _check_entry(_fstat_entry(slot_fd), directory=True)
                if _observe_project(slot_fd) != project_binding:
                    raise ProjectStateCorrupt()
                _check_entry(_fstat_entry(meta_fd))
                _check_name_binding(_TREE_META_NAME, meta_fd, slot_fd)
                _check_name_binding(slot, slot_fd, root_fd)
                _recheck_canonical(root, root_binding)
        return _TreeObservation(root_binding, slot_binding, meta_binding, project_binding)


def tree_missing_flags(
    records: list[dict], *, roots: dict[str, tuple[Path, Path]],
) -> list[bool]:
    """Validate every index record against its role root and report missing trees.

    ``roots`` maps ``edits`` and ``exports`` to ``(canonical, configured)``
    path pairs. The whole index is checked before the caller applies any filter
    or prints output. A record that does not belong to the current canonical
    roots, a configured root that no longer binds to its canonical root, a slot
    or metadata object with an unexpected owner, type, mode or link count, and
    any drift between the first and the closing observation raise
    ``ProjectStateCorrupt``. Only a required component, slot or ``project/``
    that a stable parent directory confirms absent counts as missing.
    """
    flags = []
    for record in records:
        root = roots[_TREE_ROLE_ROOT[record["role"]]]
        first = _observe_tree(record, root)
        if first != _observe_tree(record, root):
            raise ProjectStateCorrupt()
        flags.append(first.missing)
    return flags


@dataclass
class _Ledger:
    records: dict[str, dict]
    prev: str | None
    sizes: dict[str, int]

    def check_capacity(self, growth: int, *, new_draft: bool = False) -> None:
        if len(self.records) >= MAX_RECORDS or sum(self.sizes.values()) + growth > MAX_STATE_BYTES:
            raise ValueError("project-state capacity exceeded")
        if new_draft and sum(key.startswith("drafts/") for key in self.sizes) >= MAX_DRAFTS:
            raise ValueError("project-state draft limit exceeded")


class ProjectState:
    """Requires the workspace session lock except for read_mode_file() and trees()."""

    def __init__(self, workspace_fd: int, provenance: str):
        self.workspace_fd = workspace_fd
        self.provenance = provenance

    @staticmethod
    def _sync_dir(fd: int) -> None:
        os.fsync(fd)

    def _sync_parent(self, fd: int) -> None:
        try:
            self._sync_dir(fd)
        except OSError:
            raise OSError("cannot sync project-state directory") from None

    def _open_root(self, *, create: bool = False):
        return self._open_subdir(self.workspace_fd, STATE_NAME, create=create, missing_ok=not create)

    def _writable_root(self, root_fd: int | None, stack: ExitStack) -> int:
        if root_fd is None:
            return stack.enter_context(self._open_root(create=True))
        # Retry the parent sync if an earlier operation only reached mkdir.
        self._sync_parent(self.workspace_fd)
        return root_fd

    @contextmanager
    def _open_subdir(self, parent_fd: int, name: str, *, create: bool = False, missing_ok: bool = False):
        if create:
            try:
                os.mkdir(name, mode=0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
            except OSError:
                raise OSError("cannot create project-state directory") from None
        try:
            fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
        except FileNotFoundError:
            if not missing_ok:
                raise ProjectStateCorrupt() from None
            yield None
            return
        except OSError:
            raise ProjectStateCorrupt() from None
        with _closing_fd(fd):
            _check_entry(os.fstat(fd), directory=True)
            # Cover a directory left present by a failed parent sync on a prior write.
            if create:
                self._sync_parent(parent_fd)
            yield fd

    def _inventory(self, root_fd: int | None) -> dict[str, int]:
        if root_fd is None:
            return {}
        sizes = {}
        for child in os.listdir(root_fd):
            if child in (_AUDIT, MODE_NAME, TREES_NAME):
                info = os.stat(child, dir_fd=root_fd, follow_symlinks=False)
                _check_entry(info)
                sizes[child] = info.st_size
                continue
            if child not in ("drafts", "blobs"):
                raise ProjectStateCorrupt()
            with self._open_subdir(root_fd, child) as directory_fd:
                for name in os.listdir(directory_fd):
                    if child == "drafts":
                        valid_name = name.endswith(".json") and _id(name[:-5], "draft")
                    else:
                        valid_name = _digest(name)
                    if not valid_name:
                        raise ProjectStateCorrupt()
                    info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                    _check_entry(info)
                    sizes[f"{child}/{name}"] = info.st_size
        return sizes

    @staticmethod
    def _validate_mode(record: dict) -> dict:
        if (
            not _keys(record, {"format", "mode", "updated_at", "actor"})
            or record["format"] != MODE_FORMAT
            or record["mode"] not in PROJECT_MODES
            or not _utc(record["updated_at"])
            or record["actor"] not in ("human", "agent")
        ):
            raise ProjectStateCorrupt()
        return record

    def _read_mode(self, root_fd: int, sizes: dict[str, int]) -> dict | None:
        if MODE_NAME not in sizes:
            return None
        return self._validate_mode(_decode(_read_bytes(root_fd, MODE_NAME, MAX_JSON_BYTES)))

    def read_mode(self) -> dict | None:
        with self._open_root() as root_fd:
            if root_fd is None:
                return None
            sizes = self._inventory(root_fd)
            return self._read_mode(root_fd, sizes)

    def read_mode_file(self) -> dict | None:
        """Read the mode file without inspecting other state entries."""
        with self._open_root() as root_fd:
            if root_fd is None:
                return None
            try:
                raw = _read_bytes(root_fd, MODE_NAME, MAX_JSON_BYTES, missing_ok=True)
            except ProjectStateCorrupt:
                raw = _read_bytes(root_fd, MODE_NAME, MAX_JSON_BYTES, missing_ok=True)
            if raw is None:
                return None
            return self._validate_mode(_decode(raw))

    def set_mode(self, mode: str, actor: str) -> dict:
        if mode not in PROJECT_MODES or actor not in ("human", "agent"):
            raise ValueError("invalid project mode or actor")
        with self._open_root(create=True) as root_fd:
            ledger = self._load(root_fd)
            self._read_mode(root_fd, ledger.sizes)
            record = {
                "format": MODE_FORMAT,
                "mode": mode,
                "updated_at": datetime.now(UTC).isoformat(),
                "actor": actor,
            }
            raw = canonical_json_bytes(record)
            previous_size = ledger.sizes.get(MODE_NAME, 0)
            if sum(ledger.sizes.values()) - previous_size + len(raw) > MAX_STATE_BYTES:
                raise ValueError("project-state capacity exceeded")
            try:
                self._write_private(root_fd, MODE_NAME, raw)
                self._sync_dir(root_fd)
            except OSError:
                raise OSError("cannot write project mode") from None
            return record

    def clear_mode(self) -> bool:
        with self._open_root() as root_fd:
            if root_fd is None:
                return False
            ledger = self._load(root_fd)
            if self._read_mode(root_fd, ledger.sizes) is None:
                return False
            try:
                os.unlink(MODE_NAME, dir_fd=root_fd)
                self._sync_dir(root_fd)
            except OSError:
                raise OSError("cannot clear project mode") from None
            return True

    def _load(self, root_fd: int | None) -> _Ledger:
        try:
            sizes = self._inventory(root_fd)
            ledger = _Ledger({}, None, sizes)
            if root_fd is None or _AUDIT not in sizes:
                return ledger
            if sizes[_AUDIT] > MAX_STATE_BYTES:
                raise ProjectStateCorrupt()
            with os.fdopen(_open_file(root_fd, _AUDIT), "rb") as handle:
                while line := handle.readline(MAX_JSON_BYTES + 1):
                    if len(line) > MAX_JSON_BYTES or not line.endswith(b"\n"):
                        raise ProjectStateCorrupt()
                    if len(ledger.records) >= MAX_RECORDS:
                        raise ProjectStateCorrupt()
                    record = _decode(line[:-1])
                    self._validate_record(record, ledger)
                    ledger.records[record["id"]] = record
                    ledger.prev = sha256_bytes(line)
            return ledger
        except OSError:
            raise ProjectStateCorrupt() from None

    def _validate_record(self, record: dict, ledger: _Ledger) -> None:
        kind = record.get("kind")
        if (
            not isinstance(kind, str) or kind not in _EXTRA
            or record.keys() != _COMMON | _EXTRA[kind] or record["format"] != RECORD_FORMAT
            or not _id(record["id"], _ID_PREFIX[kind]) or record["id"] in ledger.records
            or not _utc(record["created_at"]) or record["provenance"] != self.provenance
            or not _policy(record["policy"]) or not _reason(record["reason"])
            or record["prev"] != ledger.prev or not isinstance(record["files"], list)
        ):
            raise ProjectStateCorrupt()
        _validate_paths(record["files"])
        if kind == "skipped":
            if record["decision"] != "skip":
                raise ProjectStateCorrupt()
            return
        if kind == "off_override":
            if record["mode"] != "on" or not record["files"]:
                raise ProjectStateCorrupt()
            return
        if not _base(record["base"]) or not record["files"]:
            raise ProjectStateCorrupt()
        if kind == "draft":
            if not _digest(record["draft_sha256"]):
                raise ProjectStateCorrupt()
            return
        self._validate_promotion(record, ledger)

    def _validate_promotion(self, record: dict, ledger: _Ledger) -> None:
        if not _id(record["draft_id"], "draft"):
            raise ProjectStateCorrupt()
        draft = ledger.records.get(record["draft_id"])
        if (
            draft is None or any(record[key] != draft[key] for key in ("base", "files", "reason"))
            or type(record["changed"]) is not bool or type(record["generation"]) is not int
            or not _digest(record["snapshot"])
            or record["generation"] != draft["base"]["generation"] + record["changed"]
        ):
            raise ProjectStateCorrupt()
        if record["changed"]:
            if not _tagged_digest(record["event"]):
                raise ProjectStateCorrupt()
        elif record["event"] is not None or record["snapshot"] != draft["base"]["head"]:
            raise ProjectStateCorrupt()

    def _record(self, ledger: _Ledger, kind: str, policy: dict, reason: dict, files: list[str]) -> dict:
        return {
            "format": RECORD_FORMAT,
            "kind": kind,
            "id": f"{_ID_PREFIX[kind]}-{uuid4()}",
            "created_at": datetime.now(UTC).isoformat(),
            "provenance": self.provenance,
            "policy": policy,
            "reason": reason,
            "files": files,
            "prev": ledger.prev,
        }

    def _line(self, ledger: _Ledger, record: dict) -> bytes:
        self._validate_record(record, ledger)
        return canonical_json_bytes(record) + b"\n"

    def _append(self, root_fd: int, ledger: _Ledger, line: bytes) -> None:
        try:
            flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
            new = _AUDIT not in ledger.sizes
            if new:
                fd = os.open(_AUDIT, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=root_fd)
            else:
                # Open the file promised by the validated chain without recreating it.
                fd = _open_file(root_fd, _AUDIT, flags)
            try:
                if new:
                    os.fchmod(fd, 0o600)
                elif os.fstat(fd).st_size != ledger.sizes[_AUDIT]:
                    raise ProjectStateCorrupt()
                if os.write(fd, line) != len(line):
                    raise OSError("short append")
                os.fsync(fd)
                self._sync_dir(root_fd)
            finally:
                os.close(fd)
        except OSError:
            raise OSError("cannot write project-state audit") from None

    def _write_private(self, directory_fd: int, name: str, data: bytes) -> None:
        temporary = f".tmp-{uuid4()}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(temporary, flags, 0o600, dir_fd=directory_fd)
        try:
            try:
                os.fchmod(fd, 0o600)
                if os.write(fd, data) != len(data):
                    raise OSError("short write")
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        except BaseException:
            with suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=directory_fd)
            raise
        self._sync_dir(directory_fd)

    @staticmethod
    def _checked_reason(text: str, source: str) -> dict:
        reason = {"text": text, "source": source}
        if not _reason(reason):
            raise ValueError("project-state reason and source must each contain 1 to 400 characters")
        return reason

    def skip(self, policy: dict, text: str, source: str, files: list[str]) -> dict:
        reason = self._checked_reason(text, source)
        with ExitStack() as stack:
            root_fd = stack.enter_context(self._open_root())
            ledger = self._load(root_fd)
            record = self._record(ledger, "skipped", policy, reason, files) | {"decision": "skip"}
            line = self._line(ledger, record)
            ledger.check_capacity(len(line))
            root_fd = self._writable_root(root_fd, stack)
            self._append(root_fd, ledger, line)
            return record

    def off_override(self, policy: dict, text: str, source: str, files: list[str], mode: str) -> dict:
        if mode != "on":
            raise ValueError("project-state off override mode must be on")
        reason = self._checked_reason(text, source)
        files = sorted(files)
        if not files:
            raise ValueError("project-state off override requires at least one managed file")
        _validate_paths(files)
        with ExitStack() as stack:
            root_fd = stack.enter_context(self._open_root())
            ledger = self._load(root_fd)
            record = self._record(ledger, "off_override", policy, reason, files) | {"mode": mode}
            line = self._line(ledger, record)
            ledger.check_capacity(len(line))
            root_fd = self._writable_root(root_fd, stack)
            self._append(root_fd, ledger, line)
            return record

    def draft(self, policy: dict, text: str, source: str, base: dict, contents: dict[str, bytes]) -> dict:
        reason = self._checked_reason(text, source)
        if not contents:
            raise ValueError("project-state draft requires at least one managed file")
        _validate_paths(list(contents))
        validate_sizes([len(data) for data in contents.values()])
        with ExitStack() as stack:
            root_fd = stack.enter_context(self._open_root())
            ledger = self._load(root_fd)
            files, blobs = {}, {}
            for path, data in contents.items():
                digest = sha256_bytes(data)
                files[path] = {"sha256": digest, "size": len(data)}
                if f"blobs/{digest}" in ledger.sizes:
                    with self._open_subdir(root_fd, "blobs") as blob_fd:
                        existing = _read_bytes(blob_fd, digest, len(data))
                    if existing != data:
                        raise ProjectStateCorrupt()
                else:
                    blobs[digest] = data
            meta = {
                "format": DRAFT_FORMAT, "base": base, "policy": policy, "reason": reason,
                "files": files, "provenance": self.provenance,
            }
            raw = canonical_json_bytes(meta)
            record = self._record(ledger, "draft", policy, reason, sorted(files)) | {
                "base": base, "draft_sha256": sha256_bytes(raw),
            }
            line = self._line(ledger, record)
            name = f"{record['id']}.json"
            if f"drafts/{name}" in ledger.sizes:
                raise ProjectStateCorrupt()
            ledger.check_capacity(len(line) + len(raw) + sum(map(len, blobs.values())), new_draft=True)
            try:
                root_fd = self._writable_root(root_fd, stack)
                with (
                    self._open_subdir(root_fd, "drafts", create=True) as drafts_fd,
                    self._open_subdir(root_fd, "blobs", create=True) as blobs_fd,
                ):
                    for digest, data in blobs.items():
                        self._write_private(blobs_fd, digest, data)
                    # A previous write may have renamed a reused blob before its sync failed.
                    if not blobs:
                        self._sync_dir(blobs_fd)
                    self._write_private(drafts_fd, name, raw)
            except OSError:
                raise OSError("cannot write project-state draft") from None
            self._append(root_fd, ledger, line)
            return record

    def _read_meta(self, root_fd: int, record: dict) -> dict:
        with self._open_subdir(root_fd, "drafts") as drafts_fd:
            raw = _read_bytes(drafts_fd, f"{record['id']}.json", MAX_JSON_BYTES)
        if sha256_bytes(raw) != record["draft_sha256"]:
            raise ProjectStateCorrupt()
        meta = _decode(raw)
        if (
            not _keys(meta, {"format", "base", "policy", "reason", "files", "provenance"})
            or meta["format"] != DRAFT_FORMAT
            or any(meta[key] != record[key] for key in ("base", "policy", "reason", "provenance"))
            or not isinstance(meta["files"], dict) or sorted(meta["files"]) != sorted(record["files"])
            or not _base(meta["base"])
        ):
            raise ProjectStateCorrupt()
        sizes = []
        for entry in meta["files"].values():
            if not _keys(entry, {"sha256", "size"}) or not _digest(entry["sha256"]) or type(entry["size"]) is not int:
                raise ProjectStateCorrupt()
            sizes.append(entry["size"])
        try:
            validate_sizes(sizes)
        except ValueError:
            raise ProjectStateCorrupt() from None
        return meta

    @staticmethod
    def _read_blob(blobs_fd: int, digest: str, size: int) -> bytes:
        data = _read_bytes(blobs_fd, digest, size)
        if len(data) != size or sha256_bytes(data) != digest:
            raise ProjectStateCorrupt()
        return data

    def drafts(self) -> list[dict]:
        with self._open_root() as root_fd:
            records = [record for record in self._load(root_fd).records.values() if record["kind"] == "draft"]
            for record in records:
                self._read_meta(root_fd, record)
            return records

    def append_tree(self, record: dict) -> dict | None:
        """Append a validated tree index record unless the index is busy or full."""
        validate_tree_index(record)
        line = canonical_json_bytes(record) + b"\n"
        if len(line) > MAX_JSON_BYTES:
            raise ProjectStateCorrupt()
        with self._open_root(create=True) as root_fd:
            sizes = self._inventory(root_fd)
            if sum(sizes.values()) + len(line) > MAX_STATE_BYTES:
                return None
            new = TREES_NAME not in sizes
            flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = None
            start = None
            appended = False
            try:
                if new:
                    fd = os.open(TREES_NAME, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=root_fd)
                else:
                    fd = _open_file(root_fd, TREES_NAME, flags)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return None
                if new:
                    os.fchmod(fd, 0o600)
                else:
                    raw = _read_bytes(root_fd, TREES_NAME, MAX_STATE_BYTES)
                    if raw and not raw.endswith(b"\n"):
                        raise ProjectStateCorrupt()
                    if raw.count(b"\n") >= MAX_TREE_RECORDS:
                        return None
                start = os.lseek(fd, 0, os.SEEK_END)
                if os.write(fd, line) != len(line):
                    raise OSError("short append")
                os.fsync(fd)
                self._sync_dir(root_fd)
                appended = True
            except OSError:
                raise OSError("cannot write project tree index") from None
            finally:
                if fd is not None:
                    if appended:
                        os.close(fd)
                    else:
                        try:
                            if new:
                                with suppress(BaseException):
                                    os.unlink(TREES_NAME, dir_fd=root_fd)
                            elif start is not None:
                                with suppress(BaseException):
                                    os.ftruncate(fd, start)
                                with suppress(BaseException):
                                    os.fsync(fd)
                        finally:
                            with suppress(BaseException):
                                os.close(fd)
            return record

    def trees(self) -> list[dict]:
        """Read the append-only tree index without requiring an audit file."""
        with self._open_root() as root_fd:
            if root_fd is None:
                return []
            for attempt in range(2):
                try:
                    fd = os.open(TREES_NAME, _READ_FLAGS, dir_fd=root_fd)
                except FileNotFoundError:
                    return []
                except OSError:
                    raise ProjectStateCorrupt() from None
                with _closing_fd(fd):
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        raise BlockingIOError("project tree index is busy") from None
                    except OSError:
                        raise ProjectStateCorrupt() from None

                    try:
                        try:
                            # A first append can unlink its index during rollback.
                            current = os.stat(TREES_NAME, dir_fd=root_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            return []
                        info = os.fstat(fd)
                        if not os.path.samestat(current, info):
                            if attempt == 0:
                                continue
                            raise ProjectStateCorrupt()
                        _check_entry(info)
                        with os.fdopen(fd, "rb", closefd=False) as handle:
                            raw = handle.read(MAX_STATE_BYTES + 1)
                    except OSError:
                        raise ProjectStateCorrupt() from None

                    if len(raw) > MAX_STATE_BYTES:
                        raise ProjectStateCorrupt()
                    if raw and not raw.endswith(b"\n"):
                        raise ProjectStateCorrupt()
                    if raw.count(b"\n") > MAX_TREE_RECORDS:
                        raise ProjectStateCorrupt()
                    records = []
                    for line in raw.split(b"\n")[:-1]:
                        if not line or len(line) + 1 > MAX_JSON_BYTES:
                            raise ProjectStateCorrupt()
                        records.append(validate_tree_index(_decode(line)))
                    if len(records) > MAX_TREE_RECORDS:
                        raise ProjectStateCorrupt()
                    return records

    def why(self, *, last: bool, record_id: str | None, event: str | None) -> dict:
        with self._open_root() as root_fd:
            records = self._load(root_fd).records
            if last:
                record = records[next(reversed(records))] if records else None
            elif record_id is not None:
                record = records.get(record_id)
            else:
                record = next(
                    (item for item in records.values() if item["kind"] == "promoted" and item["event"] == event),
                    None,
                )
            if record is None:
                raise ValueError("project-state record not found")
            result = {"record": record}
            if record["kind"] == "draft":
                result["draft"] = self._read_meta(root_fd, record)
            elif record["kind"] == "promoted":
                result["draft"] = self._read_meta(root_fd, records[record["draft_id"]])
            return result

    def promote(self, draft_id: str, policy: dict, *, check_files, check_base, commit) -> dict:
        with self._open_root() as root_fd:
            ledger = self._load(root_fd)
            draft = ledger.records.get(draft_id)
            if root_fd is None or draft is None or draft["kind"] != "draft":
                raise ValueError("project-state draft not found")
            check_files(draft["files"])
            meta = self._read_meta(root_fd, draft)
            base = meta["base"]
            check_base(base)
            contents = {}
            with self._open_subdir(root_fd, "blobs") as blobs_fd:
                for path, item in meta["files"].items():
                    contents[path] = self._read_blob(blobs_fd, item["sha256"], item["size"])
            reason = meta["reason"]
            record = self._record(ledger, "promoted", policy, reason, draft["files"]) | {
                "draft_id": draft_id, "base": base,
            }
            # Reserve enough for a changed commit before calling the kernel. A no-op
            # has a shorter event field and leaves generation unchanged.
            reserved = record | {
                "snapshot": "0" * 64, "event": "sha256:" + "0" * 64,
                "generation": base["generation"] + 1, "changed": True,
            }
            ledger.check_capacity(len(self._line(ledger, reserved)))
            result = commit(
                base["branch"], contents, expected=base["generation"], expected_head=base["head"],
                activate=True, reason=reason["text"], source=reason["source"],
            )
            record |= {
                "snapshot": result["snapshot"], "event": result["event"],
                "generation": result["current"]["generation"], "changed": result["changed"],
            }
            try:
                self._append(root_fd, ledger, self._line(ledger, record))
            except (OSError, ProjectStateCorrupt):
                raise RuntimeError("kernel result received but project-state promotion audit failed") from None
            return record
