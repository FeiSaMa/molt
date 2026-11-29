"""Contracts for the documentation installed by native packages."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_installed_readme_template_matches_package_layout() -> None:
    template = (ROOT / "packaging/native/README.installed.md").read_text(
        encoding="utf-8"
    )
    version = "1.2.0rc10+git1234567"
    installed_readme = template.replace("@VERSION@", version)

    assert template.startswith("# ")
    assert version in installed_readme
    for forbidden in ("install-user.sh", "tar.gz", "~/.local/bin/molt"):
        assert forbidden not in template
    for required in (
        "/usr/bin/",
        "/usr/lib/molt/molt-python.whl",
        "/usr/lib/systemd/user/molt-kernel.service",
        "/usr/share/doc/molt",
        "/usr/share/licenses/molt",
        'molt-kernel init --state "$HOME/.local/share/molt/kernel"',
        "systemctl --user enable --now molt-kernel.service",
        'export MOLT_KERNEL_SOCKET="$HOME/.local/share/molt/kernel/kernel.sock"',
        "molt inspect",
        "molt audit",
    ):
        assert required in installed_readme


def test_native_package_build_installs_the_installed_readme() -> None:
    build_script = (ROOT / "packaging/native/build-deb-rpm.sh").read_text(
        encoding="utf-8"
    )

    assert "packaging/native/README.installed.md" in build_script
    assert '"$stage/usr/share/doc/molt/README.md"' in build_script
    assert "install -m 0644" in build_script
    assert '"$repo_root/packaging/release/README.md" "$stage/usr/share/doc/molt/"' not in build_script


def test_arch_package_prefers_installed_readme_with_release_fallback() -> None:
    pkgbuild = (ROOT / "PKGBUILD").read_text(encoding="utf-8")

    assert 'if [[ -f packaging/native/README.installed.md ]]' in pkgbuild
    assert 'sed "s/@VERSION@/${pkgver}/g" packaging/native/README.installed.md' in pkgbuild
    assert 'chmod 644 "$pkgdir/usr/share/doc/molt/README.md"' in pkgbuild
    assert 'install -Dm644 packaging/release/README.md "$pkgdir/usr/share/doc/molt/README.md"' in pkgbuild
