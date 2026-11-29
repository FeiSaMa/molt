from __future__ import annotations

import os
import subprocess
import sys

import molt


def test_module_version_prints_without_kernel_connection(tmp_path) -> None:
    env = os.environ.copy()
    env["MOLT_KERNEL_SOCKET"] = str(tmp_path / "missing.sock")
    result = subprocess.run(
        [sys.executable, "-m", "molt", "--version"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )

    assert result.returncode == 0, result.stderr
    assert f"molt {molt.__version__}" in result.stdout
    assert result.stderr == ""
