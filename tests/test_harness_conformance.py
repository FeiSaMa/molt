from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _setup
from test_version_cli import _cli

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.integration
@pytest.mark.parametrize("harness,command", [("bash", "bash"), ("node", "node")])
def test_synthetic_harness_conformance(tmp_path: Path, harness: str, command: str) -> None:
    if harness == "bash" and shutil.which("jq") is None:
        pytest.skip("jq is required for the Bash harness")
    if command == "node" and shutil.which("node") is None:
        pytest.skip("node is required for the Node harness")

    kernel = _binary()
    workspace, config = _setup(tmp_path, kernel)
    project = json.loads(config.read_text())
    project["files"] = ["harness-state.json"]
    config.write_text(json.dumps(project))

    wrapper = tmp_path / "molt-wrapper"
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m molt "$@"\n')
    wrapper.chmod(0o700)

    extension = "sh" if harness == "bash" else "mjs"
    script = ROOT / "examples" / f"harness-conformance.{extension}"
    with _server(kernel, workspace / "state"):
        result = subprocess.run(
            [command, str(script), str(wrapper), str(config)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        assert result.returncode == 0, result.stderr
        record = json.loads(result.stdout)
        assert record["harness"] == harness
        assert record["contract"] == "molt.workspace-reader/1"
        assert record["molt_version"].startswith("molt ")
        assert record["read_snapshot"] == record["commit_snapshot"]
        assert record["read_content"] == "synthetic harness state\n"
        assert record["commit_generation"] == 1
        assert record["commit_event"]
        assert record["stale_exit"] == 3
        assert "stale generation" in record["stale_diagnostic"]
        assert record["recover_generation"] >= 2
        audit = _cli(workspace, "audit", record["commit_event"])
        assert audit["evidence"]["reason"]["text"] == "synthetic harness state"
