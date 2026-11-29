"""Installed native CLI wrapper preserves the Python CLI exit status."""

from __future__ import annotations

import os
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
