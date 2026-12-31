"""Read-only bridge between M4 Run sidecars and real Kernel snapshots.

This module is a small, standard-library-only bridge used to verify the M4
closed loop against a real kernel. It normalizes deterministic Snapshot
digests, derives content material from a kernel ``show`` result, verifies
bindings and exported trees against that material, and builds Execution
Descriptor inputs for ``ExecutionDescriptorStore.register``.

The module is purely read-only: it persists no records, creates no files,
calls no adapter, sends no request, and adds no CLI command. It does not
import the kernel client, versioning layer or adapters; callers supply any
object exposing the minimal ``show`` or ``export_tree`` method. Every failure
is reported as ``RunIntegrationError``. A verified Snapshot material is still
only evidence about the pinned input; it is never execution authorization,
dispatch authorization or proof that an execution occurred.
"""

from __future__ import annotations

import hashlib
import os
import stat
import unicodedata
from pathlib import Path

from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes
from molt.version_files import MAX_FILE_BYTES, MAX_TREE_BYTES, validate_paths, validate_sizes

SNAPSHOT_CONTENT_DOMAIN = "molt.snapshot-content/1"
DIGEST_PREFIX = "sha256:"

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


class RunIntegrationError(ValueError):
    """A snapshot, binding, descriptor input or export tree check failed."""


def _tagged_digest(value) -> bool:
    return (
        isinstance(value, str)
        and value.startswith(DIGEST_PREFIX)
        and is_sha256_hex(value[len(DIGEST_PREFIX):])
    )


def _safe_text(value) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def normalize_snapshot(snapshot: str) -> str:
    """Return a deterministic Snapshot digest as ``sha256:<64 lowercase hex>``.

    Bare 64-character lowercase hex and tagged ``sha256:<64 hex>`` inputs are
    accepted. Mutable selectors such as ``latest``, ``active``, ``HEAD``,
    branch names, empty text and invalid hex are rejected.
    """
    if isinstance(snapshot, str):
        hex_value = (
            snapshot[len(DIGEST_PREFIX):]
            if snapshot.startswith(DIGEST_PREFIX)
            else snapshot
        )
        if is_sha256_hex(hex_value):
            return DIGEST_PREFIX + hex_value
    raise RunIntegrationError("snapshot must be a deterministic sha256:<64 hex> digest")


def bare_snapshot(snapshot: str) -> str:
    """Return the bare 64-character lowercase hex form of a Snapshot digest."""
    return normalize_snapshot(snapshot)[len(DIGEST_PREFIX):]


def scope_from_status(status: dict) -> str:
    """Return the workspace ``state_id`` as the Run binding scope unchanged.

    The kernel state identity is itself a deterministic ``sha256:<64 hex>``
    digest and is used verbatim; it is never re-hashed or normalized from a
    bare hex form.
    """
    if not isinstance(status, dict):
        raise RunIntegrationError("workspace status must be a mapping")
    state_id = status.get("state_id")
    if not _tagged_digest(state_id):
        raise RunIntegrationError(
            "workspace status state_id must already be a sha256:<64 hex> digest",
        )
    return state_id


def _normalize_files(entries) -> dict[str, dict]:
    if not isinstance(entries, dict):
        raise RunIntegrationError("snapshot files must be a mapping of managed paths")
    paths = list(entries)
    try:
        validate_paths(paths)
    except (ValueError, TypeError):
        raise RunIntegrationError("snapshot files contain unsafe managed paths") from None
    normalized: dict[str, dict] = {}
    for path in sorted(paths):
        entry = entries[path]
        if not isinstance(entry, dict) or set(entry) != {"sha256", "size"}:
            raise RunIntegrationError(f"snapshot file entry is invalid: {path}")
        digest = entry["sha256"]
        size = entry["size"]
        if not _tagged_digest(digest):
            raise RunIntegrationError(
                f"snapshot file sha256 must be sha256:<64 hex>: {path}",
            )
        if type(size) is not int or size < 0:
            raise RunIntegrationError(
                f"snapshot file size must be a non-negative integer: {path}",
            )
        normalized[path] = {"sha256": digest, "size": size}
    try:
        validate_sizes([entry["size"] for entry in normalized.values()])
    except (ValueError, TypeError):
        raise RunIntegrationError("snapshot files exceed the size limit") from None
    return normalized


def _material_files(material) -> dict[str, dict]:
    if not isinstance(material, dict) or "files" not in material:
        raise RunIntegrationError("snapshot material must contain files")
    return _normalize_files(material["files"])


def derive_snapshot_material(show: dict, generation: int) -> dict:
    """Derive canonical Snapshot material from one kernel ``show`` result.

    ``show`` must carry a deterministic ``snapshot`` (bare or tagged) and a
    ``files`` mapping from a managed-file snapshot. Echo snapshots without
    ``files`` are rejected. ``generation`` must be the positive integer from
    the committed receipt that pinned the Snapshot.

    The returned ``content_digest`` is::

        sha256:<hex(sha256(canonical_json({
            "domain": "molt.snapshot-content/1",
            "files": {path: {"sha256": tagged, "size": int}, ...},
        })))>
    """
    if type(generation) is not int or generation < 1:
        raise RunIntegrationError("generation must be a positive integer")
    if not isinstance(show, dict):
        raise RunIntegrationError("snapshot show result must be a mapping")
    if "snapshot" not in show or "files" not in show:
        raise RunIntegrationError(
            "snapshot show result requires snapshot and files (managed-file snapshot)",
        )
    snapshot = normalize_snapshot(show["snapshot"])
    files = _normalize_files(show["files"])
    payload = {"domain": SNAPSHOT_CONTENT_DOMAIN, "files": files}
    content_digest = DIGEST_PREFIX + sha256_bytes(canonical_json_bytes(payload))
    return {
        "snapshot": snapshot,
        "generation": generation,
        "content_digest": content_digest,
        "files": files,
    }


def verify_binding_matches_material(binding: dict, material: dict) -> None:
    """Require a Run binding record to match Snapshot material exactly."""
    if not isinstance(binding, dict) or not isinstance(material, dict):
        raise RunIntegrationError("binding and snapshot material must be mappings")
    for key in ("snapshot", "generation", "content_digest"):
        if key not in binding or key not in material:
            raise RunIntegrationError(f"binding or material is missing {key}")
        if type(binding[key]) is not type(material[key]) or binding[key] != material[key]:
            raise RunIntegrationError(f"binding {key} does not match snapshot material")


def _open_show(sandbox, snapshot: str) -> dict:
    show = getattr(sandbox, "show", None)
    if not callable(show):
        raise RunIntegrationError("kernel sandbox must provide a show method")
    bare = bare_snapshot(snapshot)
    try:
        result = show(bare)
    except RunIntegrationError:
        raise
    except Exception as exc:
        raise RunIntegrationError(f"cannot read snapshot from kernel: {exc}") from None
    if not isinstance(result, dict):
        raise RunIntegrationError("kernel show result must be a mapping")
    return result


def read_kernel_material(sandbox, snapshot: str, generation: int) -> dict:
    """Read one Snapshot from ``sandbox.show`` and derive its material."""
    expected = normalize_snapshot(snapshot)
    material = derive_snapshot_material(_open_show(sandbox, snapshot), generation)
    if material["snapshot"] != expected:
        raise RunIntegrationError("kernel show snapshot does not match the requested snapshot")
    return material


def verify_kernel_material(sandbox, material: dict) -> dict:
    """Re-read a Snapshot from the kernel and require material equality.

    This is the real verification gate before creating an intent or recording a
    terminal state. The kernel is asked for the same Snapshot again; the
    freshly derived ``snapshot``/``generation``/``content_digest``/``files``
    must equal the supplied material exactly, otherwise the check fails closed.
    """
    if not isinstance(material, dict):
        raise RunIntegrationError("snapshot material must be a mapping")
    for key in ("snapshot", "generation", "content_digest", "files"):
        if key not in material:
            raise RunIntegrationError(f"snapshot material is missing {key}")
    fresh = derive_snapshot_material(
        _open_show(sandbox, material["snapshot"]), material["generation"],
    )
    for key in ("snapshot", "generation", "content_digest", "files"):
        if type(material[key]) is not type(fresh[key]) or material[key] != fresh[key]:
            raise RunIntegrationError(f"snapshot material {key} does not match kernel")
    return fresh


def _read_regular_digest(name: str, directory_fd: int, relative: str) -> tuple[str, int]:
    try:
        fd = os.open(name, _READ_FLAGS, dir_fd=directory_fd)
    except OSError:
        raise RunIntegrationError(f"cannot open export file safely: {relative}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise RunIntegrationError(f"export entry is not a regular file: {relative}")
        if info.st_size > MAX_FILE_BYTES:
            raise RunIntegrationError(f"export file exceeds the size limit: {relative}")
        digest = hashlib.sha256()
        size = 0
        while True:
            try:
                chunk = os.read(fd, 1 << 20)
            except OSError:
                raise RunIntegrationError(f"cannot read export file: {relative}") from None
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_FILE_BYTES:
                raise RunIntegrationError(
                    f"export file exceeds the size limit: {relative}",
                )
            digest.update(chunk)
        try:
            after = os.fstat(fd)
        except OSError:
            raise RunIntegrationError(f"cannot recheck export file: {relative}") from None
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
            info.st_size, info.st_mtime_ns, info.st_ctime_ns,
        ) or size != info.st_size:
            raise RunIntegrationError(f"export file changed during the check: {relative}")
        return DIGEST_PREFIX + digest.hexdigest(), size
    finally:
        os.close(fd)


def _walk_export(
    directory_fd: int,
    prefix: str,
    found: dict[str, dict],
    dirs: set[str],
    expected: dict[str, dict],
) -> None:
    try:
        with os.scandir(directory_fd) as iterator:
            names = sorted(entry.name for entry in iterator)
    except OSError:
        raise RunIntegrationError("cannot list the export tree directory") from None
    for name in names:
        relative = f"{prefix}/{name}" if prefix else name
        try:
            info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        except OSError:
            raise RunIntegrationError(f"cannot inspect export entry: {relative}") from None
        if stat.S_ISLNK(info.st_mode):
            raise RunIntegrationError(f"export tree contains a symlink: {relative}")
        if stat.S_ISDIR(info.st_mode):
            dirs.add(relative)
            try:
                child_fd = os.open(name, _DIR_FLAGS, dir_fd=directory_fd)
            except OSError:
                raise RunIntegrationError(
                    f"cannot open export directory safely: {relative}",
                ) from None
            try:
                if not os.path.samestat(
                    os.fstat(child_fd),
                    os.stat(name, dir_fd=directory_fd, follow_symlinks=False),
                ):
                    raise RunIntegrationError(f"export directory changed: {relative}")
                _walk_export(child_fd, relative, found, dirs, expected)
            finally:
                os.close(child_fd)
            continue
        if not stat.S_ISREG(info.st_mode):
            raise RunIntegrationError(f"export tree contains a special file: {relative}")
        digest, size = _read_regular_digest(name, directory_fd, relative)
        found[relative] = {"sha256": digest, "size": size}
        if len(found) > len(expected):
            raise RunIntegrationError("export tree contains extra files")
        if sum(entry["size"] for entry in found.values()) > MAX_TREE_BYTES:
            raise RunIntegrationError("export tree exceeds the size limit")


def _expected_directories(expected: dict[str, dict]) -> set[str]:
    directories: set[str] = set()
    for path in expected:
        parts = path.split("/")[:-1]
        for index in range(1, len(parts) + 1):
            directories.add("/".join(parts[:index]))
    return directories


def verify_export_tree(material: dict, tree: Path) -> None:
    """Require an exported tree to contain exactly the material's files.

    The tree root must be a real directory and not a symlink. Symlinks,
    special files and non-regular entries anywhere in the tree are rejected.
    Relative path sets (including directories) tagged SHA-256 digests and
    file sizes must match the material exactly; missing, extra, empty extra
    directories or tampered entries fail closed.
    """
    expected = _material_files(material)
    try:
        root = Path(tree)
        directory_fd = os.open(root, _DIR_FLAGS)
    except (OSError, TypeError, ValueError):
        raise RunIntegrationError("export tree must be a real, readable directory") from None
    found: dict[str, dict] = {}
    dirs: set[str] = set()
    try:
        _walk_export(directory_fd, "", found, dirs, expected)
    finally:
        os.close(directory_fd)
    expected_dirs = _expected_directories(expected)
    if dirs != expected_dirs:
        missing_dirs = sorted(expected_dirs - dirs)
        extra_dirs = sorted(dirs - expected_dirs)
        detail = []
        if missing_dirs:
            detail.append(f"missing_dirs={missing_dirs}")
        if extra_dirs:
            detail.append(f"extra_dirs={extra_dirs}")
        raise RunIntegrationError(
            "export tree directories do not match snapshot material: " + ", ".join(detail),
        )
    if found.keys() != expected.keys():
        missing = sorted(expected.keys() - found.keys())
        extra = sorted(found.keys() - expected.keys())
        detail = []
        if missing:
            detail.append(f"missing={missing}")
        if extra:
            detail.append(f"extra={extra}")
        raise RunIntegrationError(
            "export tree paths do not match snapshot material: " + ", ".join(detail),
        )
    for path in sorted(expected):
        if found[path] != expected[path]:
            raise RunIntegrationError(
                f"export file does not match snapshot material: {path}",
            )


def export_verified_tree(sandbox, material: dict, parent: Path) -> Path:
    """Export one Snapshot through the kernel and verify the materialized tree."""
    if not isinstance(material, dict) or "snapshot" not in material:
        raise RunIntegrationError("snapshot material must be a mapping with snapshot")
    bare = bare_snapshot(material["snapshot"])
    export_tree = getattr(sandbox, "export_tree", None)
    if not callable(export_tree):
        raise RunIntegrationError("kernel sandbox must provide an export_tree method")
    try:
        exported = export_tree(Path(parent), snapshot=bare)
    except RunIntegrationError:
        raise
    except Exception as exc:
        raise RunIntegrationError(f"cannot export snapshot tree: {exc}") from None
    if not isinstance(exported, dict):
        raise RunIntegrationError("kernel export result must be a mapping")
    if exported.get("snapshot") != bare:
        raise RunIntegrationError(
            "kernel export snapshot does not match the requested snapshot",
        )
    tree_value = exported.get("tree")
    if not isinstance(tree_value, str) or not tree_value:
        raise RunIntegrationError("kernel export result is missing a tree path")
    tree = Path(tree_value)
    if not tree.exists():
        raise RunIntegrationError("exported tree path does not exist")
    verify_export_tree(material, tree)
    return tree


def descriptor_inputs(
    material: dict,
    *,
    executor_identity: str,
    executor_version: str,
    executor_artifact_digest: str,
    adapter_revision: str,
    adapter_artifact_digest: str,
    config_path: str = "opencode.json",
) -> dict:
    """Return keyword inputs for ``ExecutionDescriptorStore.register``.

    The pinned config is taken from the managed Snapshot files: its
    ``local_file`` content digest is the file's tagged SHA-256 from the
    material. The adapter is described by both ``adapter_revision`` text and
    a tagged ``adapter_artifact_digest``; a revision string alone does not
    fixedly identify the adapter input. ``model`` and ``provider`` are not
    declared by this slice.
    """
    files = _material_files(material)
    if not isinstance(config_path, str):
        raise RunIntegrationError("config_path must be a managed relative path")
    try:
        validate_paths([config_path])
    except (ValueError, TypeError):
        raise RunIntegrationError("config_path must be a managed relative path") from None
    if config_path not in files:
        raise RunIntegrationError(f"snapshot does not contain config_path: {config_path}")
    if not _tagged_digest(executor_artifact_digest):
        raise RunIntegrationError(
            "executor_artifact_digest must be a sha256:<64 hex> digest",
        )
    if not _tagged_digest(adapter_artifact_digest):
        raise RunIntegrationError(
            "adapter_artifact_digest must be a sha256:<64 hex> digest",
        )
    for field, value in (
        ("executor_identity", executor_identity),
        ("executor_version", executor_version),
        ("adapter_revision", adapter_revision),
    ):
        if not _safe_text(value):
            raise RunIntegrationError(
                f"{field} must be non-empty text without control characters",
            )
    return {
        "config_ref": {
            "kind": "local_file",
            "source": config_path,
            "content_digest": files[config_path]["sha256"],
        },
        "executor": {
            "identity": executor_identity,
            "version": executor_version,
            "artifact_digest": executor_artifact_digest,
        },
        "adapter": {
            "revision": adapter_revision,
            "artifact_digest": adapter_artifact_digest,
        },
        "model": None,
        "provider": None,
    }


__all__ = [
    "DIGEST_PREFIX",
    "SNAPSHOT_CONTENT_DOMAIN",
    "RunIntegrationError",
    "bare_snapshot",
    "derive_snapshot_material",
    "descriptor_inputs",
    "export_verified_tree",
    "normalize_snapshot",
    "read_kernel_material",
    "scope_from_status",
    "verify_binding_matches_material",
    "verify_export_tree",
    "verify_kernel_material",
]
