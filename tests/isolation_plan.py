"""Mount-plan helpers for the real harness isolation.

``tests/test_real_harness_pinned_inputs.py`` runs bubblewrap; these pure
helpers decide which host paths receive an empty tmpfs shield and which
carve-outs are re-mounted afterwards.  They live in a separate module so the
synthetic plan tests need no kernel, harness or bubblewrap and only touch
pytest temporary directories, never real host paths.

Final visible mount order: the host root is bound read-only, every protected
host path is shadowed by an empty tmpfs, and only the declared carve-outs are
mounted again after the shields.  ``--ro-bind / /`` makes the whole host
visible read-only, so a remount below a protected path would otherwise punch a
hole in that protection; shielding last and re-exposing the carve-outs after
the shields keeps the host content of HOME/XDG/``/run``/``/tmp``/``/var/tmp``/
``/dev/shm`` hidden apart from the documented carve-out subtrees.

A protected path that lies *inside* a carve-out is re-exposed by that remount
and cannot be repaired by ordering; a protected path that is not a directory
cannot carry a tmpfs mount.  Both reject startup with ``BLOCKED prerequisite``
instead of silently degrading.

Carve-outs below HOME, the default XDG base directories (``$HOME/...``) and
the system ``/run``, ``/tmp``, ``/var/tmp``, ``/dev/shm`` trees are expected:
the checkout, the uv prefix and the one-time test root legitimately live there.
A *custom* XDG base directory (the variable is set to a non-default value) is
different: it is user-selected private state, so a remount below it would pull
part of that state back into the sandbox.  The planner therefore keeps the
origin of every protected path and rejects a custom XDG path that is an
ancestor of, or equal to, a remount source.
"""

from __future__ import annotations

import stat
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class BlockedPrerequisite(RuntimeError):
    """The isolation cannot be built without exposing protected host state."""


class PathOrigin(StrEnum):
    """Where one protected host path comes from.

    Only ``XDG_CUSTOM`` forbids carve-outs below it; the other origins are
    ordinary runtime locations whose documented carve-outs are intentional.
    """

    HOME = "home"
    XDG_DEFAULT = "xdg-default"
    XDG_CUSTOM = "xdg-custom"
    SYSTEM = "system"


@dataclass(frozen=True)
class ProtectedPath:
    """A protected host path together with its origin."""

    path: Path
    origin: PathOrigin


def normalize_path(path: Path) -> Path:
    """Resolve a host path, turning normalization failures into a block."""
    try:
        return path.resolve()
    except (OSError, RuntimeError) as error:
        raise BlockedPrerequisite(
            f"BLOCKED prerequisite: cannot normalize host path {path}: {error}"
        ) from error


def _normalized_protections(
    protected: tuple[ProtectedPath, ...] | list[ProtectedPath],
) -> tuple[ProtectedPath, ...]:
    """Resolve protected paths and merge duplicate paths.

    A custom XDG classification is the strictest one: when the same host path
    is also HOME or a default XDG directory, the custom origin wins so the
    ancestor rule cannot be bypassed by duplicate entries.
    """
    merged: dict[Path, PathOrigin] = {}
    for item in protected:
        path = normalize_path(item.path)
        if merged.get(path) is not PathOrigin.XDG_CUSTOM:
            merged[path] = item.origin
    return tuple(ProtectedPath(path, origin) for path, origin in merged.items())


@dataclass(frozen=True)
class Remount:
    """A host path re-exposed after the protective tmpfs shields."""

    path: Path
    readonly: bool


@dataclass(frozen=True)
class MountPlan:
    """The final shield and carve-out mounts for one isolation boundary."""

    shields: tuple[Path, ...]
    remounts: tuple[Remount, ...]

    def sequence(self) -> tuple[tuple[str, Path], ...]:
        """Return the final mounts in application order."""
        shields = tuple(("tmpfs", path) for path in self.shields)
        remounts = tuple(
            ("ro-bind" if item.readonly else "bind", item.path) for item in self.remounts
        )
        return shields + remounts


@dataclass(frozen=True)
class PathExpectation:
    """Non-writing check for one protected path after the shields are applied."""

    path: Path
    entries: frozenset[str]
    children: tuple[tuple[Path, frozenset[str]], ...]


def plan_mounts(
    protected: tuple[ProtectedPath, ...] | list[ProtectedPath],
    remounts: tuple[Remount, ...] | list[Remount],
) -> MountPlan:
    """Plan shields and carve-outs, or reject an unsafe configuration.

    The shields are the topmost protected directories; shadowing an ancestor
    hides every descendant, and mounting nested tmpfs shields would create
    extra mount-point directories inside the parent shield.  Protected paths
    that do not exist on the host need no shield and stay ENOENT inside the
    sandbox.

    A protected path inside a remount is re-exposed by it.  The same holds
    when a custom XDG path is an ancestor of (or equal to) a remount source:
    unlike HOME, default XDG locations and system temp roots, a custom XDG
    directory is user-selected private state, so a carve-out below it would
    bring part of that state into the sandbox.  Both cases block startup.
    """
    normalized = _normalized_protections(protected)
    ordered_remounts = tuple(
        Remount(path=normalize_path(item.path), readonly=item.readonly) for item in remounts
    )
    reexposed = []
    custom_xdg = []
    for item in ordered_remounts:
        for entry in normalized:
            path = entry.path
            if entry.origin is PathOrigin.XDG_CUSTOM and (
                path == item.path or path in item.path.parents
            ):
                custom_xdg.append(f"{path} above {item.path}")
            elif path == item.path or item.path in path.parents:
                reexposed.append(f"{path} inside {item.path}")
    if custom_xdg:
        raise BlockedPrerequisite(
            "BLOCKED prerequisite: custom XDG host path would be re-exposed by a "
            f"remount: {'; '.join(custom_xdg)}"
        )
    if reexposed:
        raise BlockedPrerequisite(
            "BLOCKED prerequisite: protected host path would be re-exposed by a "
            f"remount: {'; '.join(reexposed)}"
        )
    unshadowable = []
    for entry in normalized:
        path = entry.path
        if path == Path("/"):
            unshadowable.append("/ (the sandbox root)")
            continue
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        except OSError as error:
            unshadowable.append(f"{path} ({error})")
            continue
        if not stat.S_ISDIR(info.st_mode):
            unshadowable.append(f"{path} (not a directory)")
    if unshadowable:
        raise BlockedPrerequisite(
            "BLOCKED prerequisite: protected host path cannot be shadowed: "
            + ", ".join(unshadowable)
        )
    shields: list[Path] = []
    for entry in sorted(normalized, key=lambda item: (len(item.path.parts), str(item.path))):
        path = entry.path
        if not path.exists():
            continue
        if any(shield == path or shield in path.parents for shield in shields):
            continue
        shields.append(path)
    return MountPlan(tuple(shields), ordered_remounts)


def path_expectations(
    protected: tuple[Path, ...] | list[Path],
    remounts: tuple[Remount, ...] | list[Remount],
) -> tuple[PathExpectation, ...]:
    """Project the final visible tree onto every protected path.

    Each protected path must list only the first component of carve-out paths
    that continue below it.  Every intermediate directory on such a chain must
    list exactly the next component, so a carve-out cannot smuggle sibling
    host entries back into the sandbox.  Protected paths without a carve-out
    below them must list nothing; ENOENT is accepted for them because the
    sandbox shield never creates paths the mount plan does not need.
    """
    normalized = tuple(dict.fromkeys(normalize_path(path) for path in protected))
    direct: dict[Path, set[str]] = {path: set() for path in normalized}
    chains: dict[Path, set[str]] = {}
    for item in remounts:
        for path in normalized:
            if path not in item.path.parents:
                continue
            parts = item.path.relative_to(path).parts
            direct[path].add(parts[0])
            for index in range(1, len(parts)):
                child = path.joinpath(*parts[:index])
                chains.setdefault(child, set()).add(parts[index])
    expectations = []
    for path in sorted(normalized, key=str):
        children = [
            (child, frozenset(names))
            for child, names in chains.items()
            if child == path or path in child.parents
        ]
        children.sort(key=lambda pair: (len(pair[0].parts), str(pair[0])))
        expectations.append(
            PathExpectation(path, frozenset(direct[path]), tuple(children))
        )
    return tuple(expectations)
