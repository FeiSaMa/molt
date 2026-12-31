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
RUN_STATE_NAME = "run-state"
SESSION_STATE_NAME = "session-state"
PERMISSION_STATE_NAME = "permission-state"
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


class _ProjectEntryChanged(ProjectStateCorrupt):
    """``project/`` changed after it was opened in this observation.

    A subclass keeps the legacy message and exit code for ordinary ``trees``;
    only the strict metadata check reclassifies it as observed drift.
    """


def is_reserved_project_path(path: str) -> bool:
    return path.split("/", 1)[0] in {
        STATE_NAME, RUN_STATE_NAME, SESSION_STATE_NAME, PERMISSION_STATE_NAME,
    }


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
        try:
            _check_name_binding(_TREE_PROJECT_NAME, fd, slot_fd)
            return ("present", _entry_identity(_fstat_entry(fd)))
        except ProjectStateCorrupt:
            raise _ProjectEntryChanged() from None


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


MAX_INVENTORY_ROOT_ENTRIES = 20_000
MAX_INVENTORY_SLOT_ENTRIES = 100_000
_INVENTORY_ROOT_KEYS = ("edits", "exports")
_TREE_PREPARING_NAME = "preparing"
_TREE_DIRECT_NAMES = (_TREE_PROJECT_NAME, _TREE_META_NAME, _TREE_PREPARING_NAME)
_TEMPORARY_META_PREFIX = ".meta-"


class ProjectInventoryError(ValueError):
    """Invalid inventory input, budget or static safety view (CLI exit 2).

    ``line`` is the original 1-based index line for line-local diagnostics and
    ``None`` for index-global failures. ``category`` is one of ``state``
    (global), ``line`` (encoding/schema), ``reference`` (root/slot path),
    ``conflict`` (role conflict) and ``observation`` (per-line observation).
    """

    def __init__(self, message: str, *, line: int | None = None, category: str = "state"):
        super().__init__(message)
        self.line = line
        self.category = category


class ProjectInventoryDrift(Exception):
    """A global binding or the tree index changed during observation (exit 3)."""


def _inventory_attrs(info: os.stat_result) -> tuple[int, int, int, int]:
    return (
        stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode),
        info.st_uid, info.st_nlink,
    )


def _inventory_dir_attrs(info: os.stat_result) -> tuple[int, int, int]:
    # Directory link counts legitimately change when writers add entries.
    return (stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_uid)


def _inventory_text(value: str) -> None:
    if not isinstance(value, str) or not value:
        raise ProjectInventoryError("inventory path is empty", category="state")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ProjectInventoryError(
            "inventory path is not valid UTF-8", category="state",
        ) from None
    if any(unicodedata.category(char) == "Cc" for char in value):
        raise ProjectInventoryError(
            "inventory path contains a control character", category="state",
        )


def _inventory_names(fd: int, limit: int, what: str) -> list[str]:
    """Enumerate at most ``limit`` direct names, stopping at ``limit + 1``.

    The directory is never materialized: as soon as one entry beyond the
    inclusive limit is pulled the scan fails, so an oversized directory costs
    no more enumeration than the bound itself.
    """
    try:
        iterator = os.scandir(fd)
    except OSError:
        raise ProjectInventoryError(f"cannot list {what}", category="state") from None
    names: list[str] = []
    try:
        with iterator:
            for entry in iterator:
                names.append(entry.name)
                if len(names) > limit:
                    raise ProjectInventoryError(
                        f"{what} exceeds the inventory entry budget", category="state",
                    )
    except OSError:
        raise ProjectInventoryError(f"cannot list {what}", category="state") from None
    return names


def _inventory_index_signature(info: os.stat_result) -> tuple[int, int, int]:
    return (info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_pinned_regular(fd: int, limit: int = MAX_STATE_BYTES) -> bytes:
    """Read a regular file through its pinned object, never through its name.

    The caller must already have pinned ``fd`` with ``O_PATH|O_NOFOLLOW`` and
    checked that it refers to the expected regular file. Opening the procfs
    descriptor prevents a replaced directory entry or special node from being
    opened as data.
    """
    try:
        reader = os.open(f"/proc/self/fd/{fd}", os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        raise ProjectInventoryError(
            "cannot read the bound regular file", category="state",
        ) from None
    try:
        try:
            info = os.fstat(reader)
        except OSError:
            raise ProjectInventoryError(
                "cannot read the bound regular file", category="state",
            ) from None
        if not stat.S_ISREG(info.st_mode):
            raise ProjectInventoryError(
                "bound object is not a regular file", category="state",
            )
        with os.fdopen(reader, "rb", closefd=False) as handle:
            return handle.read(limit + 1)
    except OSError:
        raise ProjectInventoryError(
            "cannot read the bound regular file", category="state",
        ) from None
    finally:
        with suppress(BaseException):
            os.close(reader)


@dataclass
class _InventoryIndex:
    parent_fd: int | None = None
    parent_attrs: tuple | None = None
    parent_missing: bool = False
    fd: int | None = None
    index_attrs: tuple | None = None
    signature: tuple | None = None
    index_missing: bool = False
    lines: list[int] | None = None
    records: list[dict] | None = None
    refs: dict[str, dict[str, list[dict]]] | None = None
    error: ProjectInventoryError | None = None


def _index_line_error(
    message: str, line: int, category: str = "line",
) -> ProjectInventoryError:
    return ProjectInventoryError(f"{message} (index line {line})", line=line, category=category)


def _open_inventory_index(workspace_fd: int, roots: dict[str, tuple[Path, Path]]) -> _InventoryIndex:
    view = _InventoryIndex()
    try:
        parent_fd = os.open(STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd)
    except FileNotFoundError:
        view.parent_missing = True
        return view
    except OSError:
        view.error = ProjectInventoryError(
            "project-state sidecar cannot be observed", category="state",
        )
        return view
    try:
        info = _fstat_entry(parent_fd)
        view.parent_attrs = _inventory_dir_attrs(info)
        _check_entry(info, directory=True)
        _check_name_binding(STATE_NAME, parent_fd, workspace_fd)
    except ProjectStateCorrupt:
        with suppress(BaseException):
            os.close(parent_fd)
        view.error = ProjectInventoryError(
            "project-state sidecar is unsafe or cannot be verified", category="state",
        )
        return view
    view.parent_fd = parent_fd
    try:
        fd = os.open(TREES_NAME, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent_fd)
    except FileNotFoundError:
        view.index_missing = True
        return view
    except OSError:
        view.error = ProjectInventoryError(
            "project tree index cannot be observed", category="state",
        )
        return view
    view.fd = fd
    try:
        info = _fstat_entry(fd)
        view.index_attrs = _inventory_attrs(info)
        view.signature = _inventory_index_signature(info)
        _check_entry(info)
        _check_name_binding(TREES_NAME, fd, parent_fd)
    except ProjectStateCorrupt:
        view.error = ProjectInventoryError("project tree index is unsafe", category="state")
        return view
    if view.signature[0] > MAX_STATE_BYTES:
        view.error = ProjectInventoryError(
            "project tree index exceeds the byte limit", category="state",
        )
        return view
    try:
        raw = _read_pinned_regular(fd)
    except ProjectInventoryError as exc:
        view.error = exc
        return view
    try:
        after = _inventory_index_signature(_fstat_entry(fd))
    except ProjectStateCorrupt:
        raise ProjectInventoryDrift("project tree index changed during the observation") from None
    if after != view.signature:
        raise ProjectInventoryDrift("project tree index changed during the observation")
    if len(raw) > MAX_STATE_BYTES:
        view.error = ProjectInventoryError(
            "project tree index exceeds the byte limit", category="state",
        )
        return view
    # Index-global limits are decided before any line-local fault so that an
    # oversized index never hides behind a partial trailing line.
    if raw.count(b"\n") > MAX_TREE_RECORDS:
        view.error = ProjectInventoryError(
            "project tree index exceeds the record limit", category="state",
        )
        return view
    lines: list[int] = []
    records: list[dict] = []
    refs: dict[str, dict[str, list[dict]]] = {key: {} for key in _INVENTORY_ROOT_KEYS}
    for line_number, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            view.error = _index_line_error(
                "project tree index contains an invalid line", line_number,
            )
            return view
        try:
            record = validate_tree_index(_decode(line))
        except ProjectStateCorrupt:
            view.error = _index_line_error(
                "project tree index contains an invalid line", line_number,
            )
            return view
        key = _TREE_ROLE_ROOT[record["role"]]
        try:
            slot = _slot_name(record, roots[key][0])
        except ProjectStateCorrupt:
            view.error = _index_line_error(
                "project tree index references a different root or slot",
                line_number, "reference",
            )
            return view
        lines.append(line_number)
        records.append(record)
        refs[key].setdefault(slot, []).append({"line": line_number, "role": record["role"]})
    if raw and not raw.endswith(b"\n"):
        view.error = _index_line_error(
            "project tree index has a partial line", len(lines) + 1,
        )
        return view
    view.lines = lines
    view.records = records
    view.refs = refs
    return view


def _recheck_inventory_index(view: _InventoryIndex, workspace_fd: int) -> None:
    if view.parent_missing:
        try:
            os.stat(STATE_NAME, dir_fd=workspace_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError:
            raise ProjectInventoryDrift("project-state sidecar appeared or became unobservable") from None
        raise ProjectInventoryDrift("project-state sidecar appeared during the observation")
    if view.parent_fd is None:
        return
    try:
        _check_name_binding(STATE_NAME, view.parent_fd, workspace_fd)
        info = _fstat_entry(view.parent_fd)
    except ProjectStateCorrupt:
        raise ProjectInventoryDrift("project-state sidecar binding changed") from None
    if view.parent_attrs is not None and _inventory_dir_attrs(info) != view.parent_attrs:
        raise ProjectInventoryDrift("project-state sidecar attributes changed")
    if view.index_missing:
        try:
            os.stat(TREES_NAME, dir_fd=view.parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError:
            raise ProjectInventoryDrift("project tree index appeared or became unobservable") from None
        raise ProjectInventoryDrift("project tree index appeared during the observation")
    if view.fd is None:
        return
    try:
        named = os.stat(TREES_NAME, dir_fd=view.parent_fd, follow_symlinks=False)
        opened = _fstat_entry(view.fd)
    except (OSError, ProjectStateCorrupt):
        raise ProjectInventoryDrift("project tree index binding changed") from None
    if not os.path.samestat(named, opened):
        raise ProjectInventoryDrift("project tree index was replaced during the observation")
    if view.index_attrs is not None and _inventory_attrs(opened) != view.index_attrs:
        raise ProjectInventoryDrift("project tree index attributes changed")
    if view.signature is not None and _inventory_index_signature(opened) != view.signature:
        raise ProjectInventoryDrift("project tree index changed during the observation")


@dataclass
class _InventoryRoot:
    key: str
    canonical: Path
    configured: Path
    marker: tuple | None = None
    fd: int | None = None
    attrs: tuple | None = None
    binding: bool = False
    entries: list[str] | None = None
    error: str | None = None


def _open_inventory_root(key: str, canonical: Path, configured: Path) -> _InventoryRoot:
    view = _InventoryRoot(key, canonical, configured)
    try:
        _inventory_text(str(canonical))
    except ProjectInventoryError as exc:
        view.error = str(exc)
        return view
    try:
        marker, fd = _open_canonical(canonical)
    except ProjectStateCorrupt:
        view.error = "root binding cannot be verified"
        return view
    view.marker = marker
    view.fd = fd
    if fd is None:
        try:
            _check_root_binding(canonical, configured)
        except ProjectStateCorrupt:
            view.error = "configured root binding cannot be verified"
        else:
            view.binding = True
            view.entries = []
        return view
    try:
        info = _fstat_entry(fd)
        view.attrs = _inventory_dir_attrs(info)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            view.error = "root must be a private directory owned by the current user"
            return view
        _check_root_binding(canonical, configured)
        view.binding = True
        path_info = os.stat(canonical)
        if _entry_identity(path_info) != _entry_identity(info):
            raise ProjectStateCorrupt()
        view.entries = _inventory_names(fd, MAX_INVENTORY_ROOT_ENTRIES, "root")
    except ProjectStateCorrupt:
        view.error = "root binding cannot be verified"
    except OSError:
        view.error = "cannot observe root"
    except ProjectInventoryError as exc:
        view.error = str(exc)
    return view


def _recheck_inventory_root(view: _InventoryRoot) -> None:
    if view.marker is not None:
        try:
            _recheck_canonical(view.canonical, view.marker)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("root binding changed during the observation") from None
    if view.binding:
        try:
            _check_root_binding(view.canonical, view.configured)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("configured root binding changed during the observation") from None
    if view.fd is None:
        return
    try:
        info = _fstat_entry(view.fd)
    except ProjectStateCorrupt:
        raise ProjectInventoryDrift("root cannot be rechecked") from None
    if view.attrs is not None and _inventory_dir_attrs(info) != view.attrs:
        raise ProjectInventoryDrift("root attributes changed during the observation")
    if view.marker is not None and view.marker[0] == "present":
        try:
            current = os.stat(view.canonical)
        except OSError:
            raise ProjectInventoryDrift("root path no longer names the inspected object") from None
        if _entry_identity(current) != view.marker[1]:
            raise ProjectInventoryDrift("root path no longer names the inspected object")


def _inventory_recheck(
    workspace: Path,
    workspace_fd: int,
    workspace_binding: tuple,
    workspace_attrs: tuple,
    index: _InventoryIndex,
    roots: list[_InventoryRoot],
) -> None:
    try:
        _recheck_canonical(workspace, workspace_binding)
    except ProjectStateCorrupt:
        raise ProjectInventoryDrift("workspace binding changed during the observation") from None
    try:
        info = _fstat_entry(workspace_fd)
    except ProjectStateCorrupt:
        raise ProjectInventoryDrift("workspace cannot be rechecked") from None
    if _inventory_dir_attrs(info) != workspace_attrs:
        raise ProjectInventoryDrift("workspace attributes changed during the observation")
    for view in roots:
        _recheck_inventory_root(view)
    _recheck_inventory_index(index, workspace_fd)


@dataclass
class _InventorySlotRound:
    state: str
    identity: tuple | None = None
    attrs: tuple | None = None
    safe: bool = False
    components: dict[str, str] | None = None
    component_identity: dict[str, tuple | None] | None = None
    component_attrs: dict[str, tuple | None] | None = None
    temporary: int | None = None
    unknown: int | None = None


def _inventory_component_safe(name: str, info: os.stat_result) -> bool:
    if name == _TREE_PROJECT_NAME:
        return stat.S_ISDIR(info.st_mode)
    if name == _TREE_META_NAME:
        return (
            stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
        )
    return (
        stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) in (0o700, 0o500)
    )


def _inventory_component(slot_fd: int, name: str, enumerated: bool) -> tuple:
    """Probe one direct slot entry without opening it as data."""
    try:
        info = os.stat(name, dir_fd=slot_fd, follow_symlinks=False)
    except FileNotFoundError:
        return ("changed" if enumerated else "missing", None, None, False)
    except OSError:
        return ("error", None, None, False)
    if not enumerated:
        return ("changed", None, None, False)
    try:
        fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=slot_fd)
    except FileNotFoundError:
        return ("changed", None, None, False)
    except OSError:
        return ("error", None, None, False)
    with _closing_fd(fd):
        try:
            opened = os.fstat(fd)
        except OSError:
            return ("error", None, None, False)
        if _entry_identity(opened) != _entry_identity(info):
            return ("changed", None, None, False)
        try:
            named = os.stat(name, dir_fd=slot_fd, follow_symlinks=False)
        except OSError:
            return ("changed", None, None, False)
        if not os.path.samestat(named, opened):
            return ("changed", None, None, False)
        return (
            "present", _entry_identity(opened), _inventory_attrs(opened),
            _inventory_component_safe(name, opened),
        )


def _inventory_counts(names: list[str]) -> tuple[int, int]:
    temporary = unknown = 0
    for name in names:
        if name.startswith(_TEMPORARY_META_PREFIX) and len(name) > len(_TEMPORARY_META_PREFIX):
            temporary += 1
        elif name not in _TREE_DIRECT_NAMES:
            unknown += 1
    return temporary, unknown


def _inventory_slot_round(root_fd: int, name: str) -> _InventorySlotRound:
    """Observe one slot once without locking, creating or reading any payload."""
    try:
        info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        return _InventorySlotRound("missing")
    except OSError:
        return _InventorySlotRound("error")
    identity = _entry_identity(info)
    attrs = _inventory_attrs(info)
    if (
        not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        return _InventorySlotRound("present", identity=identity, attrs=attrs, safe=False)
    try:
        fd = os.open(name, _DIR_FLAGS, dir_fd=root_fd)
    except FileNotFoundError:
        return _InventorySlotRound("changed")
    except OSError:
        return _InventorySlotRound("error")
    with _closing_fd(fd):
        try:
            opened = _fstat_entry(fd)
        except ProjectStateCorrupt:
            return _InventorySlotRound("error")
        if _entry_identity(opened) != identity:
            return _InventorySlotRound("changed")
        opened_attrs = _inventory_attrs(opened)
        if opened.st_uid != os.getuid() or stat.S_IMODE(opened.st_mode) != 0o700:
            return _InventorySlotRound(
                "present", identity=_entry_identity(opened), attrs=opened_attrs, safe=False,
            )
        try:
            names = _inventory_names(fd, MAX_INVENTORY_SLOT_ENTRIES, "slot")
            named = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except ProjectInventoryError:
            raise
        except FileNotFoundError:
            return _InventorySlotRound("changed")
        except OSError:
            return _InventorySlotRound("error")
        if not os.path.samestat(named, opened):
            return _InventorySlotRound("changed")
        components = {}
        component_identity = {}
        component_attrs = {}
        slot_safe = True
        for component in _TREE_DIRECT_NAMES:
            state, child_identity, child_attrs, safe = _inventory_component(
                fd, component, component in names,
            )
            if state == "changed":
                return _InventorySlotRound("changed")
            if state == "error":
                return _InventorySlotRound("error")
            if state == "present" and not safe:
                slot_safe = False
            components[component] = state
            component_identity[component] = child_identity
            component_attrs[component] = child_attrs
        try:
            final = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
        except OSError:
            return _InventorySlotRound("changed")
        if not os.path.samestat(final, opened):
            return _InventorySlotRound("changed")
        temporary, unknown = _inventory_counts(names)
        return _InventorySlotRound(
            "present", identity=_entry_identity(opened), attrs=opened_attrs, safe=slot_safe,
            components=components, component_identity=component_identity,
            component_attrs=component_attrs, temporary=temporary, unknown=unknown,
        )


def _inventory_layout(components: dict[str, str]) -> str:
    project = components[_TREE_PROJECT_NAME] == "present"
    meta = components[_TREE_META_NAME] == "present"
    preparing = components[_TREE_PREPARING_NAME] == "present"
    if project and meta and not preparing:
        return "project_present"
    if project and not meta and not preparing:
        return "project_without_meta"
    if preparing and not project and not meta:
        return "preparing"
    return "incomplete"


def _inventory_row(
    view: _InventoryRoot, name: str, refs: list[dict], observation: str,
    observed: _InventorySlotRound | None = None,
) -> dict:
    row = {
        "root": view.key,
        "slot": str(view.canonical / name),
        "observation": observation,
        "index_refs": refs,
        "project": None,
        "meta": None,
        "preparing": None,
        "layout": None,
        "temporary_entries": None,
        "unknown_entries": None,
    }
    if observation == "verified" and observed is not None:
        components = observed.components
        row.update({
            "project": components[_TREE_PROJECT_NAME],
            "meta": components[_TREE_META_NAME],
            "preparing": components[_TREE_PREPARING_NAME],
            "layout": _inventory_layout(components),
            "temporary_entries": observed.temporary,
            "unknown_entries": observed.unknown,
        })
    return row


def _inventory_combine(first: _InventorySlotRound, second: _InventorySlotRound, seen: bool) -> str:
    if first.state == "changed" or second.state == "changed":
        return "changed"
    if first.state == "missing" and seen:
        # The slot was present in the first root scan and is already absent
        # at the first slot probe; a later read error cannot undo that.
        return "changed"
    if first.state == "error" or second.state == "error":
        return "unverifiable"
    if first.state == "missing" and second.state == "missing":
        return "changed" if seen else "missing"
    if first.state == "present" and second.state == "present":
        if not seen:
            return "changed"
        if first.identity != second.identity or first.attrs != second.attrs:
            return "changed"
        if first.safe != second.safe:
            return "changed"
        if (
            first.components != second.components
            or first.component_identity != second.component_identity
            or first.component_attrs != second.component_attrs
        ):
            return "changed"
        return "verified" if first.safe else "unsafe"
    return "changed"


def _observe_inventory_slot(
    view: _InventoryRoot, name: str, *, seen: bool, refs: list[dict],
) -> dict:
    first = _inventory_slot_round(view.fd, name)
    second = _inventory_slot_round(view.fd, name)
    observation = _inventory_combine(first, second, seen)
    return _inventory_row(view, name, refs, observation, second)


def _collect_inventory_rows(
    roots: list[_InventoryRoot], index: _InventoryIndex,
) -> list[dict]:
    rows = []
    for view in roots:
        if view.error is not None:
            raise ProjectInventoryError(view.error, category="state")
        if view.entries is None:
            raise ProjectInventoryError("root view is unavailable", category="state")
        refs = {} if index.refs is None else index.refs.get(view.key, {})
        seen = {
            name for name in view.entries
            if name.startswith(_TREE_SLOT_PREFIX) and len(name) > len(_TREE_SLOT_PREFIX)
        }
        for name in seen | set(refs):
            _inventory_text(name)
        for name in sorted(seen | set(refs)):
            if view.fd is None:
                rows.append(_inventory_row(view, name, refs.get(name, []), "missing"))
            else:
                rows.append(_observe_inventory_slot(
                    view, name, seen=name in seen, refs=refs.get(name, []),
                ))
    return rows


def tree_inventory(
    workspace_fd: int, *, workspace: Path, roots: dict[str, tuple[Path, Path]],
) -> list[dict]:
    """Return a bounded read-only inventory of tree slots and index references.

    The observation never locks the index, creates state, or reads payloads
    other than the safely pinned index file. Global binding changes are
    reported as ``ProjectInventoryDrift``; static input and safety failures
    are reported as ``ProjectInventoryError``.
    """
    try:
        workspace_info = _fstat_entry(workspace_fd)
    except ProjectStateCorrupt:
        raise ProjectInventoryError("workspace cannot be observed", category="state") from None
    if (
        not stat.S_ISDIR(workspace_info.st_mode) or workspace_info.st_uid != os.getuid()
        or stat.S_IMODE(workspace_info.st_mode) & 0o077
    ):
        raise ProjectInventoryError(
            "workspace must be a directory owned by the current user without group or other access",
            category="state",
        )
    workspace_binding = ("present", _entry_identity(workspace_info))
    workspace_attrs = _inventory_dir_attrs(workspace_info)
    index = None
    root_views = []
    try:
        index = _open_inventory_index(workspace_fd, roots)
        for key in _INVENTORY_ROOT_KEYS:
            canonical, configured = roots[key]
            root_views.append(_open_inventory_root(key, canonical, configured))
        try:
            if index.error is not None:
                raise index.error
            rows = _collect_inventory_rows(root_views, index)
        except ProjectInventoryError:
            _inventory_recheck(
                workspace, workspace_fd, workspace_binding, workspace_attrs, index, root_views,
            )
            raise
        _inventory_recheck(
            workspace, workspace_fd, workspace_binding, workspace_attrs, index, root_views,
        )
        return rows
    finally:
        for view in root_views:
            if view.fd is not None:
                with suppress(BaseException):
                    os.close(view.fd)
        if index is not None:
            if index.fd is not None:
                with suppress(BaseException):
                    os.close(index.fd)
            if index.parent_fd is not None:
                with suppress(BaseException):
                    os.close(index.parent_fd)


_TREE_META_SHARED_FIELDS = (
    "role", "snapshot", "generation", "branch", "label",
    "task_sha256", "session", "created_at", "writer", "pinned", "retention_until",
)


@dataclass
class _MetaCheckRoot:
    key: str
    canonical: Path
    configured: Path
    marker: tuple | None = None
    fd: int | None = None
    attrs: tuple | None = None
    binding: bool = False
    error: str | None = None


@dataclass
class _MetaCheckSlot:
    key: str
    name: str
    state: str = "unverifiable"
    identity: tuple | None = None
    attrs: tuple | None = None
    meta_state: str | None = None
    meta_identity: tuple | None = None
    meta_attrs: tuple | None = None
    meta_version: tuple | None = None
    meta: dict | None = None
    project: tuple | None = None
    project_error: bool = False


def _open_meta_check_root(key: str, canonical: Path, configured: Path) -> _MetaCheckRoot:
    """Pin one referenced root without enumerating it or taking a lock."""
    view = _MetaCheckRoot(key, canonical, configured)
    try:
        _inventory_text(str(canonical))
    except ProjectInventoryError as exc:
        view.error = str(exc)
        return view
    try:
        marker, fd = _open_canonical(canonical)
    except ProjectStateCorrupt:
        view.error = "referenced tree root binding cannot be verified"
        return view
    view.marker = marker
    if fd is None:
        try:
            _check_root_binding(canonical, configured)
        except ProjectStateCorrupt:
            view.error = "referenced tree root binding cannot be verified"
        else:
            view.binding = True
            view.error = "referenced tree root is missing"
        return view
    view.fd = fd
    try:
        info = _fstat_entry(fd)
        view.attrs = _inventory_dir_attrs(info)
        if (
            not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            view.error = "referenced tree root is unsafe"
            return view
        _check_root_binding(canonical, configured)
        view.binding = True
        path_info = os.stat(canonical)
        if _entry_identity(path_info) != _entry_identity(info):
            raise ProjectStateCorrupt()
    except ProjectStateCorrupt:
        view.error = view.error or "referenced tree root binding cannot be verified"
    except OSError:
        view.error = view.error or "referenced tree root cannot be observed"
    return view


def _recheck_meta_check_root(view: _MetaCheckRoot) -> None:
    if view.marker is not None:
        try:
            _recheck_canonical(view.canonical, view.marker)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("tree root binding changed during the observation") from None
    if view.binding:
        try:
            _check_root_binding(view.canonical, view.configured)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("configured tree root binding changed during the observation") from None
    if view.fd is None:
        return
    try:
        info = _fstat_entry(view.fd)
    except ProjectStateCorrupt:
        raise ProjectInventoryDrift("tree root cannot be rechecked") from None
    if view.attrs is not None and _inventory_dir_attrs(info) != view.attrs:
        raise ProjectInventoryDrift("tree root attributes changed during the observation")
    if view.marker is not None and view.marker[0] == "present":
        try:
            current = os.stat(view.canonical)
        except OSError:
            raise ProjectInventoryDrift("tree root path no longer names the inspected object") from None
        if _entry_identity(current) != view.marker[1]:
            raise ProjectInventoryDrift("tree root path no longer names the inspected object")


def _observe_meta_check_payload(slot: _MetaCheckSlot, slot_fd: int) -> None:
    try:
        info = os.stat(_TREE_META_NAME, dir_fd=slot_fd, follow_symlinks=False)
    except FileNotFoundError:
        slot.meta_state = "missing"
        return
    except OSError:
        slot.meta_state = "unverifiable"
        return
    slot.meta_identity = _entry_identity(info)
    slot.meta_attrs = _inventory_attrs(info)
    slot.meta_version = _inventory_index_signature(info)
    if (
        not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
    ):
        slot.meta_state = "unsafe"
        return
    try:
        meta_fd = os.open(_TREE_META_NAME, os.O_PATH | os.O_NOFOLLOW, dir_fd=slot_fd)
    except FileNotFoundError:
        raise ProjectInventoryDrift("tree metadata changed during the observation") from None
    except OSError:
        slot.meta_state = "unverifiable"
        return
    with _closing_fd(meta_fd):
        try:
            opened = _fstat_entry(meta_fd)
        except ProjectStateCorrupt:
            slot.meta_state = "unverifiable"
            return
        if (
            _entry_identity(opened) != slot.meta_identity
            or _inventory_attrs(opened) != slot.meta_attrs
            or _inventory_index_signature(opened) != slot.meta_version
        ):
            raise ProjectInventoryDrift("tree metadata changed during the observation") from None
        if info.st_size > MAX_JSON_BYTES:
            slot.meta_state = "invalid"
            return
        try:
            raw = _read_pinned_regular(meta_fd, MAX_JSON_BYTES)
        except ProjectInventoryError:
            slot.meta_state = "unreadable"
            return
        try:
            after = _fstat_entry(meta_fd)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("tree metadata changed during the observation") from None
        if (
            _inventory_attrs(after) != slot.meta_attrs
            or _inventory_index_signature(after) != slot.meta_version
        ):
            raise ProjectInventoryDrift("tree metadata changed during the observation") from None
        try:
            _check_name_binding(_TREE_META_NAME, meta_fd, slot_fd)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("tree metadata binding changed during the observation") from None
        if len(raw) > MAX_JSON_BYTES:
            slot.meta_state = "invalid"
            return
        try:
            slot.meta = validate_tree_meta(_decode(raw))
        except ProjectStateCorrupt:
            slot.meta_state = "invalid"
            return
        slot.meta_state = "ok"


def _observe_meta_check_slot(view: _MetaCheckRoot, name: str) -> _MetaCheckSlot:
    """Observe one referenced slot and read only its pinned ``meta.json`` payload."""
    slot = _MetaCheckSlot(view.key, name)
    if view.fd is None:
        return slot
    try:
        info = os.stat(name, dir_fd=view.fd, follow_symlinks=False)
    except FileNotFoundError:
        slot.state = "missing"
        return slot
    except OSError:
        return slot
    slot.identity = _entry_identity(info)
    slot.attrs = _inventory_dir_attrs(info)
    if (
        not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        slot.state = "unsafe"
        return slot
    try:
        slot_fd = os.open(name, _DIR_FLAGS, dir_fd=view.fd)
    except FileNotFoundError:
        raise ProjectInventoryDrift("tree slot changed during the observation") from None
    except OSError:
        return slot
    with _closing_fd(slot_fd):
        try:
            opened = _fstat_entry(slot_fd)
        except ProjectStateCorrupt:
            return slot
        if (
            _entry_identity(opened) != slot.identity
            or _inventory_dir_attrs(opened) != slot.attrs
        ):
            raise ProjectInventoryDrift("tree slot changed during the observation") from None
        try:
            _check_name_binding(name, slot_fd, view.fd)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("tree slot binding changed during the observation") from None
        slot.state = "present"
        _observe_meta_check_payload(slot, slot_fd)
        try:
            slot.project = _observe_project(slot_fd)
        except _ProjectEntryChanged:
            raise ProjectInventoryDrift(
                "tree project entry changed during the observation"
            ) from None
        except ProjectStateCorrupt:
            slot.project = None
            slot.project_error = True
    return slot


def _recheck_meta_check_slot(slot: _MetaCheckSlot, root: _MetaCheckRoot) -> None:
    if root.fd is None:
        return
    if slot.state == "missing":
        try:
            os.stat(slot.name, dir_fd=root.fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError:
            raise ProjectInventoryDrift("tree slot cannot be rechecked") from None
        raise ProjectInventoryDrift("tree slot appeared during the observation") from None
    if slot.identity is None:
        return
    try:
        named = os.stat(slot.name, dir_fd=root.fd, follow_symlinks=False)
    except FileNotFoundError:
        raise ProjectInventoryDrift("tree slot disappeared during the observation") from None
    except OSError:
        raise ProjectInventoryDrift("tree slot cannot be rechecked") from None
    if (
        _entry_identity(named) != slot.identity
        or _inventory_dir_attrs(named) != slot.attrs
    ):
        raise ProjectInventoryDrift("tree slot changed during the observation")
    if slot.state != "present":
        return
    try:
        slot_fd = os.open(slot.name, _DIR_FLAGS, dir_fd=root.fd)
    except OSError:
        raise ProjectInventoryDrift("tree slot binding changed during the observation") from None
    with _closing_fd(slot_fd):
        try:
            info = _fstat_entry(slot_fd)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("tree slot cannot be rechecked") from None
        if (
            _entry_identity(info) != slot.identity
            or _inventory_dir_attrs(info) != slot.attrs
        ):
            raise ProjectInventoryDrift("tree slot changed during the observation") from None
        try:
            _check_name_binding(slot.name, slot_fd, root.fd)
        except ProjectStateCorrupt:
            raise ProjectInventoryDrift("tree slot binding changed during the observation") from None
        if slot.meta_state == "missing":
            try:
                os.stat(_TREE_META_NAME, dir_fd=slot_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            except OSError:
                raise ProjectInventoryDrift("tree metadata cannot be rechecked") from None
            else:
                raise ProjectInventoryDrift(
                    "tree metadata appeared after a trusted absence"
                ) from None
        elif slot.meta_identity is not None:
            try:
                meta_info = os.stat(_TREE_META_NAME, dir_fd=slot_fd, follow_symlinks=False)
            except FileNotFoundError:
                raise ProjectInventoryDrift("tree metadata disappeared during the observation") from None
            except OSError:
                raise ProjectInventoryDrift("tree metadata cannot be rechecked") from None
            if (
                _entry_identity(meta_info) != slot.meta_identity
                or _inventory_attrs(meta_info) != slot.meta_attrs
                or _inventory_index_signature(meta_info) != slot.meta_version
            ):
                raise ProjectInventoryDrift("tree metadata changed during the observation")
        if slot.project is not None:
            try:
                current = _observe_project(slot_fd)
            except ProjectStateCorrupt:
                raise ProjectInventoryDrift("tree project entry cannot be rechecked") from None
            if current != slot.project:
                raise ProjectInventoryDrift("tree project entry changed during the observation")


def _metadata_check_recheck(
    workspace: Path,
    workspace_fd: int,
    workspace_binding: tuple,
    workspace_attrs: tuple,
    index: _InventoryIndex | None,
    roots: list[_MetaCheckRoot],
    slots: list[tuple[_MetaCheckSlot, _MetaCheckRoot]],
) -> None:
    """Close every binding this check established, on success and failure alike."""
    try:
        _recheck_canonical(workspace, workspace_binding)
    except ProjectStateCorrupt:
        raise ProjectInventoryDrift("workspace binding changed during the observation") from None
    try:
        info = _fstat_entry(workspace_fd)
    except ProjectStateCorrupt:
        raise ProjectInventoryDrift("workspace cannot be rechecked") from None
    if _inventory_dir_attrs(info) != workspace_attrs:
        raise ProjectInventoryDrift("workspace attributes changed during the observation")
    for view in roots:
        _recheck_meta_check_root(view)
    if index is not None:
        _recheck_inventory_index(index, workspace_fd)
    for slot, root in slots:
        _recheck_meta_check_slot(slot, root)


def _tree_role_conflict(
    records: list[dict], roots: dict[str, tuple[Path, Path]],
) -> ProjectInventoryError | None:
    roles: dict[tuple[str, str], dict[str, list[int]]] = {}
    for line, record in enumerate(records, 1):
        key = _TREE_ROLE_ROOT[record["role"]]
        slot = _slot_name(record, roots[key][0])
        roles.setdefault((key, slot), {}).setdefault(record["role"], []).append(line)
    for by_role in roles.values():
        if "read-tree" in by_role and "opencode" in by_role:
            # A conflict is a relationship between two lines: no single line
            # number is attributable, and the message keeps both line numbers.
            return ProjectInventoryError(
                "project tree index has a role conflict: "
                f"read-tree at index line {by_role['read-tree'][0]}, "
                f"opencode at index line {by_role['opencode'][0]}",
                line=None,
                category="conflict",
            )
    return None


def _tree_meta_field_mismatch(record: dict, meta: dict) -> str | None:
    for field in _TREE_META_SHARED_FIELDS:
        if record[field] != meta[field]:
            return field
    return None


def _meta_check_line_error(
    root: _MetaCheckRoot, slot: _MetaCheckSlot, record: dict, line: int,
) -> ProjectInventoryError | None:
    def error(message: str) -> ProjectInventoryError:
        return ProjectInventoryError(message, line=line, category="observation")

    if root.error is not None:
        return error(f"{root.error} (index line {line})")
    if slot.state == "missing":
        return error(f"referenced tree slot is missing (index line {line})")
    if slot.state == "unsafe":
        return error(f"referenced tree slot is unsafe (index line {line})")
    if slot.state != "present":
        return error(f"referenced tree slot cannot be verified (index line {line})")
    if slot.project_error:
        return error(f"referenced tree project entry is unsafe (index line {line})")
    if slot.meta_state == "missing":
        return error(f"referenced tree metadata is missing (index line {line})")
    if slot.meta_state == "unsafe":
        return error(f"referenced tree metadata is unsafe (index line {line})")
    if slot.meta_state == "unreadable":
        return error(f"referenced tree metadata cannot be read (index line {line})")
    if slot.meta_state == "invalid":
        return error(f"referenced tree metadata is invalid (index line {line})")
    if slot.meta_state != "ok" or slot.meta is None:
        return error(f"referenced tree metadata cannot be verified (index line {line})")
    field = _tree_meta_field_mismatch(record, slot.meta)
    if field is not None:
        return error(f"tree metadata differs from index line {line} in field {field}")
    return None


def tree_metadata_check(
    workspace_fd: int, *, workspace: Path, roots: dict[str, tuple[Path, Path]],
) -> list[dict]:
    """Validate the whole tree index and every referenced ``meta.json``.

    The index is read without a lock and every valid line is checked before
    any output or filter is applied. Only canonical roots and slots referenced
    by valid index lines are observed; each referenced metadata payload is
    compared field by field with its index line. Established bindings, trusted
    absences and payload versions are closed again before the result, whether
    the check succeeds or stops at a static failure. Global binding or version
    changes are reported as ``ProjectInventoryDrift``.

    Because duplicate index lines for one slot are each compared, a payload is
    re-read per line (worst case ``10,000`` lines x ``64 KiB``); payload memory
    stays O(1). After its line is compared only the compact identity, attribute,
    version, state and ``project/`` evidence is retained, so retained evidence
    is O(lines). Retaining payloads per slot instead would keep up to
    ``distinct slots x 64 KiB`` resident.
    """
    try:
        workspace_info = _fstat_entry(workspace_fd)
    except ProjectStateCorrupt:
        raise ProjectInventoryError("workspace cannot be observed", category="state") from None
    if (
        not stat.S_ISDIR(workspace_info.st_mode) or workspace_info.st_uid != os.getuid()
        or stat.S_IMODE(workspace_info.st_mode) & 0o077
    ):
        raise ProjectInventoryError(
            "workspace must be a directory owned by the current user without group or other access",
            category="state",
        )
    workspace_binding = ("present", _entry_identity(workspace_info))
    workspace_attrs = _inventory_dir_attrs(workspace_info)
    index = None
    root_views: dict[str, _MetaCheckRoot] = {}
    observed_views: list[_MetaCheckSlot] = []
    try:
        try:
            index = _open_inventory_index(workspace_fd, roots)
        except ProjectInventoryDrift:
            _metadata_check_recheck(
                workspace, workspace_fd, workspace_binding, workspace_attrs, None, [], [],
            )
            raise
        if index.error is not None:
            _metadata_check_recheck(
                workspace, workspace_fd, workspace_binding, workspace_attrs,
                index, list(root_views.values()), [],
            )
            raise index.error
        lines = index.lines or []
        records = index.records or []
        try:
            conflict = _tree_role_conflict(records, roots)
        except ProjectStateCorrupt:
            _metadata_check_recheck(
                workspace, workspace_fd, workspace_binding, workspace_attrs,
                index, list(root_views.values()), [],
            )
            raise ProjectInventoryError(
                "project tree index references a different root or slot",
                category="reference",
            ) from None
        if conflict is not None:
            _metadata_check_recheck(
                workspace, workspace_fd, workspace_binding, workspace_attrs,
                index, list(root_views.values()), [],
            )
            raise conflict
        first_error: ProjectInventoryError | None = None
        rows: list[dict] = []
        for line, record in zip(lines, records, strict=False):
            key = _TREE_ROLE_ROOT[record["role"]]
            try:
                slot_name = _slot_name(record, roots[key][0])
            except ProjectStateCorrupt:
                first_error = ProjectInventoryError(
                    "project tree index references a different root or slot",
                    line=line, category="reference",
                )
                break
            canonical, configured = roots[key]
            root = root_views.get(key)
            if root is None:
                root = _open_meta_check_root(key, canonical, configured)
                root_views[key] = root
            if root.error is not None:
                first_error = _meta_check_line_error(
                    root, _MetaCheckSlot(key, slot_name), record, line,
                )
                break
            slot = _observe_meta_check_slot(root, slot_name)
            observed_views.append(slot)
            first_error = _meta_check_line_error(root, slot, record, line)
            if first_error is not None:
                break
            rows.append({**record, "missing": slot.project == ("missing",)})
            # The payload has been compared; retain only compact evidence for
            # the closing recheck and never carry it across lines.
            slot.meta = None
        _metadata_check_recheck(
            workspace, workspace_fd, workspace_binding, workspace_attrs,
            index, list(root_views.values()),
            [(view, root_views[view.key]) for view in observed_views],
        )
        if first_error is not None:
            raise first_error
        return rows
    finally:
        for view in root_views.values():
            if view.fd is not None:
                with suppress(BaseException):
                    os.close(view.fd)
        if index is not None:
            if index.fd is not None:
                with suppress(BaseException):
                    os.close(index.fd)
            if index.parent_fd is not None:
                with suppress(BaseException):
                    os.close(index.parent_fd)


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
