"""Installed native CLI wrapper preserves the Python CLI exit status."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_native_cli_wrapper_returns_kernel_connection_failure(tmp_path: Path) -> None:
    wrapper = tmp_path / "molt"
    shutil.copy2(ROOT / "packaging/native/molt", wrapper)
    wrapper_text = wrapper.read_text(encoding="utf-8")
    assert "/usr/bin/python3" in wrapper_text
    wrapper.write_text(wrapper_text.replace("/usr/bin/python3", sys.executable), encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | 0o111)

    env = os.environ.copy()
    env["MOLT_KERNEL_SOCKET"] = str(tmp_path / "does-not-exist.sock")
    result = subprocess.run(
        [str(wrapper), "inspect"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 1, result.stderr
    assert "error:" in result.stderr
    assert "No such file" in result.stderr


def test_arch_package_cli_wrapper_returns_kernel_connection_failure(tmp_path: Path) -> None:
    pkgbuild = (ROOT / "PKGBUILD").read_text(encoding="utf-8")
    match = re.search(
        r'cat >"\$pkgdir/usr/bin/molt" <<\x27EOF\x27\n(.*?)\nEOF',
        pkgbuild,
        re.DOTALL,
    )
    assert match is not None
    wrapper = tmp_path / "molt"
    wrapper.write_text(
        match.group(1).replace("/usr/bin/python3", sys.executable),
        encoding="utf-8",
    )
    wrapper.chmod(0o755)

    env = os.environ.copy()
    env["MOLT_KERNEL_SOCKET"] = str(tmp_path / "does-not-exist.sock")
    result = subprocess.run(
        [str(wrapper), "inspect"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 1, result.stderr
    assert "error:" in result.stderr
    assert "No such file" in result.stderr
    assert "sys.exit(main())" in match.group(1)
