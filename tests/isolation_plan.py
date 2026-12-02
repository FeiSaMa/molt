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
"""

from __future__ import annotations

import stat
from dataclasses import dataclass
from pathlib import Path


class BlockedPrerequisite(RuntimeError):
    """The isolation cannot be built without exposing protected host state."""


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
    protected: tuple[Path, ...] | list[Path],
    remounts: tuple[Remount, ...] | list[Remount],
) -> MountPlan:
    """Plan shields and carve-outs, or reject an unsafe configuration.

    The shields are the topmost protected directories; shadowing an ancestor
    hides every descendant, and mounting nested tmpfs shields would create
    extra mount-point directories inside the parent shield.  Protected paths
    that do not exist on the host need no shield and stay ENOENT inside the
    sandbox.
    """
    normalized = tuple(dict.fromkeys(path.resolve() for path in protected))
    ordered_remounts = tuple(
        Remount(path=item.path.resolve(), readonly=item.readonly) for item in remounts
    )
    reexposed = []
    for item in ordered_remounts:
        for path in normalized:
            if path == item.path or item.path in path.parents:
                reexposed.append(f"{path} inside {item.path}")
    if reexposed:
        raise BlockedPrerequisite(
            "BLOCKED prerequisite: protected host path would be re-exposed by a "
            f"remount: {'; '.join(reexposed)}"
        )
    unshadowable = []
    for path in normalized:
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
    for path in sorted(normalized, key=lambda item: (len(item.parts), str(item))):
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
    normalized = tuple(dict.fromkeys(path.resolve() for path in protected))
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
