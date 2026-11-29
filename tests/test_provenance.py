"""Contracts tying native package provenance to the checked-out source."""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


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
