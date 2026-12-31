"""Real OpenCode pinned read closing the M4 Run binding loop.

The case runs a real ``molt-kernel`` and the published ``opencode`` binary in
``debug agents`` mode inside a temporary HOME/XDG environment with model fetch
and auto-update disabled. It never sends a model request or authorizes a real
dispatch. Missing prerequisites skip explicitly; a skip is not a pass.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup
from test_run_integration import _short_root

from molt.core.hash import sha256_bytes
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.run_integration import (
    descriptor_inputs,
    read_kernel_material,
    scope_from_status,
    verify_binding_matches_material,
    verify_export_tree,
    verify_kernel_material,
)
from molt.run_intent import DispatchIntentStore
from molt.versioning import VersionSandbox

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[1]
DEMO = Path(".opencode/agents/demo.md")
OPENCODE_JSON = '{"instructions": ["synthetic-pinned.json"]}\n'
DEMO_TEXT = "---\ndescription: Synthetic pinned agent\nmode: subagent\n---\nRead the snapshot.\n"
UNSAVED_DEMO_TEXT = DEMO_TEXT.replace("Synthetic pinned agent", "Unsaved edit agent")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _isolated_env(home: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_STATE_HOME": str(home / "state"),
        "OPENCODE_DISABLE_AUTOUPDATE": "true",
        "OPENCODE_DISABLE_MODELS_FETCH": "true",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": os.environ.get("PYTHONPATH", str(ROOT)),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
    }


def test_real_opencode_pinned_read_closes_m4_loop(tmp_path):
    if not os.environ.get("MOLT_KERNEL_BIN"):
        pytest.skip("MOLT_KERNEL_BIN is not set; real kernel closure verification skipped")
    executable = shutil.which("opencode")
    if executable is None:
        pytest.skip("opencode is not installed or not on PATH; real harness pinned read skipped")
    kernel = _binary()

    version_home = tmp_path / "version-home"
    version_home.mkdir(mode=0o700)
    version_env = _isolated_env(version_home)
    try:
        version_result = subprocess.run(
            [str(Path(executable).absolute()), "--version"],
            cwd=version_home, env=version_env,
            capture_output=True, text=True, timeout=15, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(
            f"BLOCKED: opencode --version cannot run safely in this environment: {exc}",
        )
    version = version_result.stdout.strip()
    assert version, version_result.stderr
    binary_digest = "sha256:" + _sha256_file(Path(executable).resolve())

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from adapters.opencode.orchestrator import _revision

    adapter_revision = _revision()
    adapter_artifact_digest = "sha256:" + adapter_revision

    harness_home = tmp_path / "harness-home"
    harness_home.mkdir(mode=0o700)
    env = _isolated_env(harness_home)

    with _short_root(tmp_path) as root:
        workspace, config = _setup(root, kernel)
        run_id = "run-opencode-pinned"
        with _server(kernel, workspace / "state"):
            started = _project(config, "begin")
            edit = Path(started["edit"])
            (edit / "opencode.json").write_text(OPENCODE_JSON, encoding="utf-8")
            demo = edit / DEMO
            demo.parent.mkdir(parents=True)
            demo.write_text(DEMO_TEXT, encoding="utf-8")
            receipt = _project(config, "save", "--reason", "pinned A input")
            assert receipt["changed"] is True
            snapshot = receipt["snapshot"]
            generation = receipt["current"]["generation"]
            # An unsaved edit must not leak into the pinned tree read by opencode.
            demo.write_text(UNSAVED_DEMO_TEXT, encoding="utf-8")

            sandbox = VersionSandbox(workspace)
            scope = scope_from_status(sandbox.workspace_status())
            material = read_kernel_material(sandbox, snapshot, generation)
            assert material["snapshot"] == "sha256:" + snapshot
            assert verify_kernel_material(sandbox, material) == material

            binding = RunBindingStore(
                workspace, scope=scope, provenance="synthetic",
            ).bind(
                run_id,
                snapshot=material["snapshot"],
                generation=material["generation"],
                content_digest=material["content_digest"],
            )
            verify_binding_matches_material(binding, material)

            inputs = descriptor_inputs(
                material,
                executor_identity="opencode",
                executor_version=version,
                executor_artifact_digest=binary_digest,
                adapter_revision=adapter_revision,
                adapter_artifact_digest=adapter_artifact_digest,
                config_path="opencode.json",
            )
            assert inputs["config_ref"]["content_digest"] == (
                "sha256:" + sha256_bytes(OPENCODE_JSON.encode())
            )
            descriptors = ExecutionDescriptorStore(
                workspace, scope=scope, provenance="synthetic",
            )
            descriptor = descriptors.register(run_id, **inputs)
            assert descriptor["snapshot"] == material["snapshot"]
            assert descriptor["executor"]["identity"] == "opencode"
            assert descriptor["adapter"] == {
                "revision": adapter_revision,
                "artifact_digest": adapter_artifact_digest,
            }
            assert descriptors.evaluate(run_id)["input_status"] == "available"

            intents = DispatchIntentStore(workspace, scope=scope, provenance="synthetic")
            creation = intents.create_intent(run_id)
            assert creation.created is True
            assert creation.handle is not None
            request_id = creation.record["dispatch_request_id"]
            intents.mark_send_started(creation.handle)

            # Real opencode inspection of the pinned tree; no model is called.
            result = subprocess.run(
                [
                    sys.executable, "-B", "-m", "molt", "project", "--config",
                    str(config), "opencode", "--", "debug", "agents",
                ],
                cwd=config.parent, env=env,
                capture_output=True, text=True, timeout=60, check=False,
            )
            assert result.returncode == 0, (
                f"opencode {version} debug agents failed ({result.returncode}): "
                f"{result.stderr}"
            )
            agents = json.loads(result.stdout)
            assert isinstance(agents, list)
            assert any(
                agent.get("id") == "demo"
                and agent.get("description") == "Synthetic pinned agent"
                for agent in agents
            ), agents
            assert "Unsaved edit agent" not in result.stdout
            pin = json.loads(result.stderr.splitlines()[0])
            assert pin["snapshot"] == snapshot
            tree = Path(pin["tree"])
            assert tree.is_dir()
            verify_export_tree(material, tree)
            for relative, entry in material["files"].items():
                data = (tree / relative).read_bytes()
                assert "sha256:" + sha256_bytes(data) == entry["sha256"]
                assert len(data) == entry["size"]
            assert verify_kernel_material(sandbox, material) == material

            terminal = intents.record_terminal(run_id, "completed")
            assert terminal["terminal_status"] == "completed"
            final = DispatchIntentStore(
                workspace, scope=scope, provenance="synthetic",
            ).recover(run_id)
            assert final["run_status"] == "completed"
            assert final["dispatch_status"] == "possibly_sent"
            assert final["dispatch_request_id"] == request_id
            assert final["dispatch_authorized"] is False
            assert final["execution_proof"] is False
