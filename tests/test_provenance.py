"""Contracts tying native package provenance to the checked-out source."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_native_package_jobs_install_git_before_checkout() -> None:
    workflow = (ROOT / ".github/workflows/native-packages.yml").read_text(
        encoding="utf-8"
    )

    for job_name, next_job, install_command in (
        ("build-deb-rpm", "build-arch", "dnf install -y git"),
        ("build-arch", "install-upgrade-remove", "pacman -Syu --noconfirm --needed git"),
    ):
        job = workflow.split(f"  {job_name}:", maxsplit=1)[1].split(
            f"  {next_job}:", maxsplit=1
        )[0]
        install_index = job.index(install_command)
        checkout_index = job.index("uses: actions/checkout@v4")

        assert install_index < checkout_index


def test_native_package_build_jobs_trust_checkout_directory() -> None:
    workflow = (ROOT / ".github/workflows/native-packages.yml").read_text(
        encoding="utf-8"
    )

    for job_name, next_job in (
        ("build-deb-rpm", "build-arch"),
        ("build-arch", "install-upgrade-remove"),
    ):
        job = workflow.split(f"  {job_name}:", maxsplit=1)[1].split(
            f"  {next_job}:", maxsplit=1
        )[0]
        safe_directory_index = job.index(
            'git config --global --add safe.directory "$GITHUB_WORKSPACE"'
        )
        build_step_index = job.index("- name: Build baseline and candidate packages")

        if safe_directory_index > build_step_index:
            assert safe_directory_index < job.index("git -C", build_step_index)


def test_native_package_workflow_uses_head_version_for_candidate() -> None:
    workflow = (ROOT / ".github/workflows/native-packages.yml").read_text(
        encoding="utf-8"
    )

    assert "+git3e7d01b" not in workflow
    assert "VERSION=1.2.0rc9 bash packaging/native/build-deb-rpm.sh" in workflow
    candidate_section = workflow.split(
        '"$RUNNER_TEMP/packages/candidate"', maxsplit=1
    )[0].rsplit('"$RUNNER_TEMP/packages/baseline"', maxsplit=1)[-1]
    assert "VERSION=" not in candidate_section


def test_arch_package_workflow_uses_head_source_for_baseline_and_candidate() -> None:
    workflow = (ROOT / ".github/workflows/native-packages.yml").read_text(
        encoding="utf-8"
    )
    arch_section = workflow.split("  build-arch:", maxsplit=1)[1].split(
        "  install-upgrade-remove:", maxsplit=1
    )[0]

    assert 'rev-parse HEAD' in arch_section
    assert 'git -C "$GITHUB_WORKSPACE" archive' in arch_section
    assert '--format=tar.gz' in arch_section
    assert '--prefix="molt-$commit/"' in arch_section
    assert '-o "$RUNNER_TEMP/molt-src.tar.gz"' in arch_section
    assert 'sha256sum "$RUNNER_TEMP/molt-src.tar.gz"' in arch_section
    assert 'chmod 0644 "$RUNNER_TEMP/molt-src.tar.gz"' in arch_section
    assert 's/^_commit=.*/_commit=$commit/' in arch_section
    assert 'file://$RUNNER_TEMP/molt-src.tar.gz' in arch_section
    assert 's/^sha256sums=.*/sha256sums=' in arch_section
    assert "pkgver='1.2.0rc9'" in arch_section
    assert 'candidate_version="${app_version}+git${short_commit}"' in arch_section
    assert "3e7d01b" not in arch_section


def test_native_package_records_full_source_commit() -> None:
    build_script = (ROOT / "packaging/native/build-deb-rpm.sh").read_text(
        encoding="utf-8"
    )

    assert 'git -C "$repo_root" rev-parse HEAD >"$stage/usr/share/doc/molt/SOURCE_COMMIT"' in build_script
    assert 'chmod 0644 "$stage/usr/share/doc/molt/SOURCE_COMMIT"' in build_script


def test_default_native_package_version_uses_current_head() -> None:
    build_script = (ROOT / "packaging/native/build-deb-rpm.sh").read_text(
        encoding="utf-8"
    )
    assert 'version=${VERSION:-$app_version+git$(git -C "$repo_root" rev-parse --short=7 HEAD)}' in build_script

    full_commit = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    short_commit = subprocess.run(
        ["git", "rev-parse", "--short=7", "HEAD"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    default_version = subprocess.run(
        [
            "bash",
            "-c",
            'app_version=1.2.0rc10; version=${VERSION:-$app_version+git$(git -C "$repo_root" rev-parse --short=7 HEAD)}; printf \'%s\\n\' "$version"',
        ],
        cwd=ROOT,
        env={"PATH": "/usr/bin:/bin", "repo_root": str(ROOT)},
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    assert len(full_commit) == 40
    assert default_version == f"1.2.0rc10+git{short_commit}"


def test_nfpm_includes_staged_documentation_directory() -> None:
    nfpm_config = (ROOT / "packaging/native/nfpm.yaml").read_text(encoding="utf-8")

    assert "${STAGE}/usr/share/doc/molt/" in nfpm_config
