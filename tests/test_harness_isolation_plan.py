"""Synthetic unit tests for the real harness shield/remount plan (B2 C1).

The plan decides which host paths the bubblewrap boundary shadows with tmpfs
and which carve-outs are re-mounted afterwards.  These tests build synthetic
trees under pytest's one-time ``tmp_path`` only; they never create, write or
remove anything under the real host HOME, XDG directories, ``/run``,
``/tmp``, ``/var/tmp`` or ``/dev/shm``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from isolation_plan import (
    BlockedPrerequisite,
    Remount,
    path_expectations,
    plan_mounts,
)


def test_protected_ancestor_is_shadowed_then_checkout_re_exposed(tmp_path: Path) -> None:
    """Checkout below a protected path: shield first, carve-out last."""
    home = (tmp_path / "home").resolve()
    checkout = home / "dev/checkout"
    checkout.mkdir(parents=True)
    plan = plan_mounts((home,), (Remount(checkout, readonly=True),))

    assert plan.shields == (home,)
    sequence = plan.sequence()
    assert sequence == (
        ("tmpfs", home),
        ("ro-bind", checkout),
    )
    assert sequence.index(("tmpfs", home)) < sequence.index(("ro-bind", checkout))

    expectations = path_expectations((home,), (Remount(checkout, readonly=True),))
    assert len(expectations) == 1
    case = expectations[0]
    assert case.path == home
    assert case.entries == frozenset({"dev"})
    assert case.children == ((home / "dev", frozenset({"checkout"})),)


def test_protected_path_inside_remount_is_rejected(tmp_path: Path) -> None:
    """A protected path inside the checkout would be re-exposed by the remount."""
    checkout = (tmp_path / "checkout").resolve()
    protected = checkout / ".config"
    protected.mkdir(parents=True)

    with pytest.raises(BlockedPrerequisite, match="BLOCKED prerequisite.*re-exposed"):
        plan_mounts((protected,), (Remount(checkout, readonly=True),))


def test_protected_file_cannot_be_shadowed(tmp_path: Path) -> None:
    """A file cannot carry a tmpfs shield, so startup must stop."""
    secret = (tmp_path / "secret").resolve()
    secret.write_text("host-only\n", encoding="utf-8")

    with pytest.raises(BlockedPrerequisite, match="BLOCKED prerequisite.*cannot be shadowed"):
        plan_mounts((secret,), (Remount(tmp_path / "checkout", readonly=True),))


def test_missing_protected_path_needs_no_shield(tmp_path: Path) -> None:
    missing = (tmp_path / "missing").resolve()
    plan = plan_mounts((missing,), ())
    assert plan.shields == ()
    assert path_expectations((missing,), ())[0].entries == frozenset()


def test_nested_protected_paths_use_only_the_topmost_shield(tmp_path: Path) -> None:
    home = (tmp_path / "home").resolve()
    config = home / ".config"
    config.mkdir(parents=True)
    plan = plan_mounts((home, config), ())
    assert plan.shields == (home,)


def test_protected_root_is_rejected() -> None:
    with pytest.raises(BlockedPrerequisite, match="cannot be shadowed"):
        plan_mounts((Path("/"),), ())
