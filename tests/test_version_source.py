from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

import molt

ROOT = Path(__file__).resolve().parents[1]


def test_project_version_is_dynamic_from_package_module() -> None:
    project_file = ROOT / "pyproject.toml"
    project_data = tomllib.loads(project_file.read_text(encoding="utf-8"))

    assert "version" in project_data["project"]["dynamic"]
    assert "version" not in project_data["project"]
    assert project_data["tool"]["hatch"]["version"]["path"] == "molt/__init__.py"


def test_build_scripts_extract_package_module_version() -> None:
    pattern = r's/^__version__ = "\([^"]*\)"$/\1/p'
    source_file = ROOT / "molt" / "__init__.py"
    for relative_script in (
        "packaging/native/build-deb-rpm.sh",
        "packaging/release/build-linux-x86_64.sh",
    ):
        script = (ROOT / relative_script).read_text(encoding="utf-8")
        assert pattern in script
        assert '"$repo_root/molt/__init__.py"' in script
        result = subprocess.run(
            ["sed", "-n", pattern, str(source_file)],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == molt.__version__
