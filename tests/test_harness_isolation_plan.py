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
    PathOrigin,
    ProtectedPath,
    Remount,
    path_expectations,
    plan_mounts,
)


def _protected(path: Path, origin: PathOrigin = PathOrigin.HOME) -> ProtectedPath:
    return ProtectedPath(path, origin)


def test_protected_ancestor_is_shadowed_then_checkout_re_exposed(tmp_path: Path) -> None:
    """Checkout below a protected path: shield first, carve-out last."""
    home = (tmp_path / "home").resolve()
    checkout = home / "dev/checkout"
    checkout.mkdir(parents=True)
    plan = plan_mounts((_protected(home),), (Remount(checkout, readonly=True),))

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
        plan_mounts((_protected(protected),), (Remount(checkout, readonly=True),))


def test_protected_file_cannot_be_shadowed(tmp_path: Path) -> None:
    """A file cannot carry a tmpfs shield, so startup must stop."""
    secret = (tmp_path / "secret").resolve()
    secret.write_text("host-only\n", encoding="utf-8")

    with pytest.raises(BlockedPrerequisite, match="BLOCKED prerequisite.*cannot be shadowed"):
        plan_mounts((_protected(secret),), (Remount(tmp_path / "checkout", readonly=True),))


def test_missing_protected_path_needs_no_shield(tmp_path: Path) -> None:
    missing = (tmp_path / "missing").resolve()
    plan = plan_mounts((_protected(missing),), ())
    assert plan.shields == ()
    assert path_expectations((missing,), ())[0].entries == frozenset()


def test_nested_protected_paths_use_only_the_topmost_shield(tmp_path: Path) -> None:
    home = (tmp_path / "home").resolve()
    config = home / ".config"
    config.mkdir(parents=True)
    plan = plan_mounts((_protected(home), _protected(config)), ())
    assert plan.shields == (home,)


def test_protected_root_is_rejected() -> None:
    with pytest.raises(BlockedPrerequisite, match="cannot be shadowed"):
        plan_mounts((_protected(Path("/"), PathOrigin.SYSTEM),), ())


def test_custom_xdg_ancestor_of_remount_is_rejected(tmp_path: Path) -> None:
    """A custom XDG above a carve-out would pull private state into the sandbox."""
    custom = (tmp_path / "custom-config").resolve()
    checkout = custom / "dev/checkout"
    checkout.mkdir(parents=True)

    with pytest.raises(BlockedPrerequisite, match="BLOCKED prerequisite.*custom XDG"):
        plan_mounts(
            (_protected(custom, PathOrigin.XDG_CUSTOM),),
            (Remount(checkout, readonly=True),),
        )


def test_custom_xdg_equal_to_remount_is_rejected(tmp_path: Path) -> None:
    custom = (tmp_path / "custom-data").resolve()
    custom.mkdir()

    with pytest.raises(BlockedPrerequisite, match="BLOCKED prerequisite.*custom XDG"):
        plan_mounts(
            (_protected(custom, PathOrigin.XDG_CUSTOM),),
            (Remount(custom, readonly=True),),
        )


def test_custom_xdg_outside_remounts_is_allowed(tmp_path: Path) -> None:
    home = (tmp_path / "home").resolve()
    checkout = home / "checkout"
    checkout.mkdir(parents=True)
    custom = (tmp_path / "custom-cache").resolve()
    custom.mkdir()

    plan = plan_mounts(
        (_protected(home), _protected(custom, PathOrigin.XDG_CUSTOM)),
        (Remount(checkout, readonly=True),),
    )
    assert set(plan.shields) == {home, custom}
    assert plan.remounts == (Remount(checkout, readonly=True),)


def test_home_and_default_xdg_carve_outs_are_allowed(tmp_path: Path) -> None:
    """The documented checkout, uv prefix and one-time root stay allowed."""
    home = (tmp_path / "home").resolve()
    data = home / ".local/share"
    checkout = home / "dev/checkout"
    uv_prefix = data / "uv/python"
    test_root = (tmp_path / "tmp-root").resolve()
    for directory in (checkout, uv_prefix, test_root):
        directory.mkdir(parents=True)

    plan = plan_mounts(
        (
            _protected(home),
            _protected(data, PathOrigin.XDG_DEFAULT),
        ),
        (
            Remount(test_root, readonly=False),
            Remount(checkout, readonly=True),
            Remount(uv_prefix, readonly=True),
        ),
    )
    assert plan.shields == (home,)
    assert plan.sequence() == (
        ("tmpfs", home),
        ("bind", test_root),
        ("ro-bind", checkout),
        ("ro-bind", uv_prefix),
    )


def test_path_normalization_failure_is_blocked(tmp_path: Path) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)

    with pytest.raises(BlockedPrerequisite, match="BLOCKED prerequisite.*normalize"):
        plan_mounts((_protected(loop),), ())


def _fake_kernel(tmp_path: Path) -> Path:
    kernel = tmp_path / "fake-kernel"
    kernel.write_bytes(b"synthetic kernel placeholder\n")
    return kernel


def _harness_module():
    return pytest.importorskip("test_real_harness_pinned_inputs")


def test_custom_xdg_ancestor_blocks_before_any_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end planning: custom XDG above the checkout blocks, no Popen."""
    harness = _harness_module()
    home = tmp_path / "home"
    home.mkdir()
    custom = tmp_path / "custom-xdg"
    checkout = custom / "checkout"
    checkout.mkdir(parents=True)
    (tmp_path / "run").mkdir()
    base = tmp_path / "run/isolation"
    kernel = _fake_kernel(tmp_path)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(custom))
    for name in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(harness, "ROOT", checkout)
    monkeypatch.setattr(harness, "_prerequisite", lambda name: Path("/bin/true"))

    starts: list[tuple] = []

    def unexpected_popen(*args, **kwargs):
        starts.append(args)
        raise AssertionError("Popen must not run while planning is blocked")

    monkeypatch.setattr(harness.subprocess, "Popen", unexpected_popen)

    with pytest.raises(pytest.fail.Exception, match="BLOCKED prerequisite.*custom XDG"):
        harness.Isolation(base, kernel)
    assert starts == []


def test_run_launch_failure_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sandbox that cannot start reports BLOCKED, never a raw OSError."""
    harness = _harness_module()
    iso = object.__new__(harness.Isolation)
    iso.base = tmp_path
    iso.repo = tmp_path / "repo"
    iso.kernel = tmp_path / "kernel"
    iso.commands = []
    iso.counter = 0
    iso.plan = harness.MountPlan((), ())

    def denied(*args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(harness.subprocess, "Popen", denied)

    with pytest.raises(BlockedPrerequisite, match="BLOCKED prerequisite.*cannot start"):
        iso.run(["true"])


def test_run_timeout_is_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A timed-out self-check reports BLOCKED, never a skip or raw timeout."""
    harness = _harness_module()
    iso = object.__new__(harness.Isolation)
    iso.base = tmp_path
    iso.repo = tmp_path / "repo"
    iso.kernel = tmp_path / "kernel"
    iso.commands = []
    iso.counter = 0
    iso.plan = harness.MountPlan((), ())

    class FakeProcess:
        pid = 424242
        returncode = -9

        def __init__(self):
            self.communicate_calls = 0

        def communicate(self, timeout=None):
            self.communicate_calls += 1
            if self.communicate_calls == 1:
                raise harness.subprocess.TimeoutExpired(["bwrap"], timeout)
            return "", ""

    process = FakeProcess()
    monkeypatch.setattr(harness.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(harness, "_kill_group", lambda process: None)

    with pytest.raises(BlockedPrerequisite, match="BLOCKED prerequisite.*timed out"):
        iso.run(["true"], timeout=0.01)
    assert process.communicate_calls == 2


def test_default_home_and_xdg_layout_stays_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default HOME/XDG locations keep their documented carve-outs."""
    harness = _harness_module()
    home = tmp_path / "home"
    checkout = home / "dev/checkout"
    checkout.mkdir(parents=True)
    (tmp_path / "run").mkdir()
    base = tmp_path / "run/isolation"
    kernel = _fake_kernel(tmp_path)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local/share"))
    for name in ("XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(harness, "ROOT", checkout)
    monkeypatch.setattr(harness, "_prerequisite", lambda name: Path("/bin/true"))

    starts: list[tuple] = []

    def unexpected_popen(*args, **kwargs):
        starts.append(args)
        raise AssertionError("planning must not start a process")

    monkeypatch.setattr(harness.subprocess, "Popen", unexpected_popen)

    iso = harness.Isolation(base, kernel)
    assert starts == []
    assert any(shield == home or shield in home.parents for shield in iso.plan.shields)
    assert any(item.path == checkout for item in iso.plan.remounts)
    assert iso.xdg_origins["XDG_CONFIG_HOME"] is PathOrigin.XDG_DEFAULT
    assert iso.xdg_origins["XDG_DATA_HOME"] is PathOrigin.XDG_DEFAULT
