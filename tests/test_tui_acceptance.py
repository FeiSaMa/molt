"""Exercise the matrix runner offline with synthetic Rust test output."""

import re
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize(
    "case",
    ["complete", "missing", "duplicate", "unknown", "fail", "blocked", "cargo_failure"],
)
def test_matrix_requires_exactly_one_pass_per_rust_scenario(monkeypatch, case):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "scripts"))
    import tui_acceptance as runner

    rust = (root / "crates/molt-tui/tests/tui_acceptance.rs").read_text()
    table = rust.split("let scenarios:", 1)[1].split("];", 1)[0]
    names = re.findall(r'\(\s*"([^"]+)",\s*scenario_', table)
    assert len(names) == len(set(names)) == 14
    lines = [f"PASS {name}: synthetic\n" for name in names]
    if case == "missing":
        lines.pop()
    elif case == "duplicate":
        lines.append(lines[-1])
    elif case == "unknown":
        lines.append("PASS unexpected-case: synthetic\n")
    elif case in ("fail", "blocked"):
        lines[-1] = f"{case.upper()} {names[-1]}: synthetic\n"
    lines[0] = "test tui_version_acceptance_matrix ... " + lines[0]

    cargo = Mock(stdout=lines)
    cargo.wait.return_value = 101 if case == "cargo_failure" else 0
    monkeypatch.setattr(runner.subprocess, "run", Mock(return_value=Mock(returncode=0)))
    monkeypatch.setattr(runner.subprocess, "Popen", Mock(return_value=cargo))
    result = runner.main(["--molt-bin", sys.executable, "--fault-kernel-bin", sys.executable])
    assert result == {"complete": 0, "cargo_failure": 101}.get(case, 1)
