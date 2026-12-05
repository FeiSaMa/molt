from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _setup, _trace_records, _trace_wrapper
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

    trace = tmp_path / "trace.jsonl"
    wrapper = _trace_wrapper(tmp_path)

    extension = "sh" if harness == "bash" else "mjs"
    script = ROOT / "examples" / f"harness-conformance.{extension}"
    with _server(kernel, workspace / "state"):
        result = subprocess.run(
            [command, str(script), str(wrapper), str(config)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            env={
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "MOLT_TRACE_FILE": str(trace),
            },
        )
        assert result.returncode == 0, result.stderr
        record = json.loads(result.stdout)
        assert set(record) == {
            "harness", "molt_version", "contract", "read_snapshot", "read_content",
            "commit_snapshot", "commit_generation", "commit_event", "stale_exit",
            "stale_diagnostic", "recover_generation",
        }
        assert record["harness"] == harness
        assert record["contract"] == "molt.workspace-reader/1"
        assert record["molt_version"].startswith("molt ")
        assert record["read_snapshot"] == record["commit_snapshot"]
        assert record["read_content"] == "synthetic harness state\n"
        assert record["commit_generation"] == 1
        assert record["commit_event"]
        assert record["stale_exit"] == 3
        assert "stale generation" in record["stale_diagnostic"]
        assert record["recover_generation"] == 2
        # Exactly the initial save and the version branch committed; the stale
        # save and the no-pending recovery did not add a transaction.
        assert len(_cli(workspace, "history")) == 2
        session = json.loads((workspace / "project-session.json").read_text())
        broker = json.loads((workspace / "broker.json").read_text())
        assert "pending" not in session
        assert "pending" not in broker
        audit = _cli(workspace, "audit", record["commit_event"])
        assert audit["evidence"]["reason"]["text"] == "synthetic harness state"

    records = _trace_records(trace)
    saves = [item for item in records if item["argv"][:1] == ["project"] and "save" in item["argv"]]
    assert len(saves) == 2
    assert saves[0]["calls"].count("generation.commit") == 1
    assert saves[1]["calls"].count("generation.commit") == 0
    branch = [item for item in records if item["argv"][:1] == ["version"] and "branch" in item["argv"]]
    assert len(branch) == 1
    assert branch[0]["calls"].count("generation.commit") == 1
    recover = [item for item in records if item["argv"][:1] == ["project"] and "recover" in item["argv"]]
    assert len(recover) == 1
    assert recover[0]["calls"].count("generation.commit") == 0
    assert sum(item["calls"].count("generation.commit") for item in records) == 2
