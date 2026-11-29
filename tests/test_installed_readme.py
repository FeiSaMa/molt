"""Contracts for the documentation installed by native packages."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_README_TERMS = ("install-user.sh", "tar.gz", "~/.local/bin/molt")
KERNEL_SETUP_AND_CHECK_COMMANDS = (
    'molt-kernel init --state "$HOME/.local/share/molt/kernel"',
    "systemctl --user enable --now molt-kernel.service",
    'export MOLT_KERNEL_SOCKET="$HOME/.local/share/molt/kernel/kernel.sock"',
    "molt inspect",
    "molt audit",
)


def test_installed_readme_template_matches_package_layout() -> None:
    template = (ROOT / "packaging/native/README.installed.md").read_text(
        encoding="utf-8"
    )
    version = "1.2.0rc10+git1234567"
    installed_readme = template.replace("@VERSION@", version)

    assert template.startswith("# ")
    assert "Arch Linux" in template
    assert version in installed_readme
    for forbidden in FORBIDDEN_README_TERMS:
        assert forbidden not in template
    for required in (
        "/usr/bin/",
        "/usr/lib/molt/molt-python.whl",
        "/usr/lib/systemd/user/molt-kernel.service",
        "/usr/share/doc/molt",
        "/usr/share/licenses/molt",
        *KERNEL_SETUP_AND_CHECK_COMMANDS,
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


def test_arch_package_prefers_installed_readme_with_installed_package_fallback() -> None:
    pkgbuild = (ROOT / "PKGBUILD").read_text(encoding="utf-8")

    assert 'if [[ -f packaging/native/README.installed.md ]]' in pkgbuild
    assert 'sed "s/@VERSION@/${pkgver}/g" packaging/native/README.installed.md' in pkgbuild
    assert 'chmod 644 "$pkgdir/usr/share/doc/molt/README.md"' in pkgbuild
    assert "packaging/release/README.md" not in pkgbuild

    _, heredoc_start, fallback = pkgbuild.partition(
        "\n  else\n"
        '    cat >"$pkgdir/usr/share/doc/molt/README.md" '
        "<<'README'\n"
    )
    assert heredoc_start
    readme, heredoc_end, after_heredoc = fallback.partition("\nREADME\n")
    assert heredoc_end
    fallback_commands, branch_end, _ = after_heredoc.partition("\n  fi\n")
    assert branch_end
    assert 'sed -i "s/@VERSION@/${pkgver}/g" "$pkgdir/usr/share/doc/molt/README.md"' in fallback_commands

    readme_lines = readme.splitlines()
    assert readme.startswith("# ")
    assert "Package version: `@VERSION@`" in readme_lines
    for forbidden in FORBIDDEN_README_TERMS:
        assert forbidden not in readme
    for path in (
        "/usr/bin/molt",
        "/usr/bin/molt-kernel",
        "/usr/lib/molt/molt-python.whl",
        "/usr/lib/systemd/user/molt-kernel.service",
    ):
        assert f"`{path}`" in readme
    for command in KERNEL_SETUP_AND_CHECK_COMMANDS:
        assert command in readme_lines
