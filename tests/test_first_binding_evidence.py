"""Capture one synthetic first binding on a real kernel and replay it in isolation."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _run, _server

from molt.core.hash import canonical_json_bytes
from molt.run_binding import RunBindingStore
from molt.run_integration import derive_snapshot_material, scope_from_status
from molt.versioning import VersionSandbox

VERIFY = Path(__file__).resolve().parents[1] / "scripts/verify_first_binding.py"
pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    binary = _binary()
    output = os.environ.get("MOLT_FIRST_BINDING_OUT")
    root = Path(output) if output else tmp_path_factory.mktemp("first-binding") / "sample"
    root.mkdir(mode=0o700)  # Never reuse an existing capture.
    # Keep the UDS path short even when the evidence directory is deeply nested.
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="molt-first-") as short:
        workspace = Path(short) / "workspace"
        sandbox = VersionSandbox.initialize(workspace, binary, provenance="synthetic")
        with _server(binary, sandbox.state):
            receipt = sandbox.commit_file_contents(
                "main", {"input.txt": b"synthetic A\n", "data/sample.bin": b"\x00\xff"},
                expected=None, expected_head=None, include_request_id=True,
            )
            scope = scope_from_status(sandbox.workspace_status())
            show = sandbox.show(receipt["snapshot"])
            export = sandbox.export_tree(Path(short), snapshot=receipt["snapshot"], writable=True)
            assert export["snapshot"] == receipt["snapshot"]

        checkpoint = root / "checkpoint.json"
        _run(binary, "checkpoint", "export", "--state", sandbox.state, "--out", checkpoint,
             "--created-at", datetime.now(UTC).isoformat())
        audit = _run(binary, "audit", "--state", sandbox.state, "--checkpoint", checkpoint)
        (root / "audit.json").write_bytes(audit.stdout)
        report = json.loads(audit.stdout)
        assert report["ok"] is report["checkpoint_verified"] is True
        assert report["state_id"] == scope and report["current"] == receipt["current"]

        # Fixture-only Run ID pins the exact pre-binding checkpoint, including state_id.
        run_id = "synthetic-" + hashlib.sha256(checkpoint.read_bytes()).hexdigest()
        material = derive_snapshot_material(show, receipt["current"]["generation"])
        store = RunBindingStore(workspace, scope=scope, provenance="synthetic")
        assert not store.bindings_path.exists()
        print(f"before bind: {root} scope={scope} run_id={run_id}", flush=True)
        store.bind(run_id, snapshot=material["snapshot"], generation=material["generation"],
                   content_digest=material["content_digest"])
        shutil.copytree(workspace / "run-state", root / "run-state")
        shutil.copytree(sandbox.state, root / "state", ignore=shutil.ignore_patterns("kernel.sock"))
        shutil.copytree(export["tree"], root / "tree")
        (root / "receipt.json").write_bytes(canonical_json_bytes(receipt))
        (root / "show.json").write_bytes(canonical_json_bytes(show))
    return root, run_id


def test_reaudit_captured_state(sample):
    root, _ = sample
    audit = _run(_binary(), "audit", "--state", root / "state", "--checkpoint", root / "checkpoint.json")
    assert audit.stdout == (root / "audit.json").read_bytes()


def _verify(root, run_id, expected):
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", VERIFY, root, "--run-id", run_id],
        capture_output=True, text=True, timeout=10, cwd=root.parent,
    )
    assert result.returncode == {"PASS": 0, "FAIL": 1, "INDETERMINATE": 2}[expected], result
    verdict = json.loads(result.stdout)
    assert verdict["verdict"] == expected
    assert verdict["execution_proof"] is verdict["execution_authorized"] is False
    return verdict


def test_first_binding(sample):
    root, run_id = sample
    report = _verify(root, run_id, "PASS")
    assert report["run_id"] == run_id
    assert report["scope"] == (root / "state/STATE_ID").read_text()
    assert report["snapshot"] == "sha256:" + json.loads((root / "receipt.json").read_bytes())["snapshot"]
    assert report["generation"] == 1


BINDING = "run-state/bindings.jsonl"
LOG = "state/log/0000000000000001.seg"
OTHER = "sha256:" + "f" * 64


@pytest.mark.parametrize("missing", [
    BINDING, "audit.json", "receipt.json", "show.json", "checkpoint.json", LOG,
    "state/log/HEAD", "state/STATE_ID", "state/objects", "tree",
])
def test_incomplete_sample(sample, tmp_path, missing):
    original, run_id = sample
    root = shutil.copytree(original, tmp_path / "copy", ignore=shutil.ignore_patterns(Path(missing).name))
    _verify(root, run_id, "INDETERMINATE")


@pytest.mark.parametrize(("filename", "keys", "value"), [
    (BINDING, ("scope",), OTHER),
    (BINDING, ("run_id",), "another-run"),
    (BINDING, ("seq",), 2),
    (BINDING, ("prev",), "0" * 64),
    (BINDING, ("snapshot",), OTHER),
    (BINDING, ("content_digest",), OTHER),
    (BINDING, ("generation",), 2),
    (BINDING, ("generation",), True),
    (BINDING, ("created_at",), "2000-01-01T00:00:00+00:00"),
    ("receipt.json", ("event",), OTHER),
    ("receipt.json", ("request_id",), "unrelated"),
    ("receipt.json", ("snapshot",), OTHER[7:]),
    ("receipt.json", ("current", "generation"), 2),
    ("receipt.json", ("current", "manifest_hash"), OTHER),
    ("audit.json", ("ok",), False),
    ("audit.json", ("checkpoint_verified",), False),
    ("audit.json", ("state_id",), OTHER),
    ("audit.json", ("current", "log_hash"), OTHER),
    ("checkpoint.json", ("state_id",), OTHER),
    ("state/log/HEAD", ("hash",), OTHER),
    (LOG, ("meta", "generation"), 2),
    ("show.json", ("snapshot",), OTHER[7:]),
    ("show.json", ("files", "input.txt", "sha256"), OTHER),
    ("show.json", ("descriptor", "parents"), [OTHER[7:]]),
])
def test_contradiction(sample, tmp_path, filename, keys, value):
    original, run_id = sample
    root = shutil.copytree(original, tmp_path / "copy")
    path = root / filename
    raw = path.read_bytes()
    obj = target = json.loads(raw)
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    path.write_bytes(canonical_json_bytes(obj) + (b"\n" if raw.endswith(b"\n") else b""))
    _verify(root, run_id, "FAIL")


@pytest.mark.parametrize("case", ["duplicate", "truncated", "empty-binding", "empty-receipt", "extra", "link", "bytes", "object", "run"])
def test_bad_sample(sample, tmp_path, case):
    original, run_id = sample
    root = shutil.copytree(original, tmp_path / "copy")
    binding = root / BINDING
    if case == "duplicate":
        binding.write_bytes(binding.read_bytes() * 2)
    elif case == "truncated":
        binding.write_bytes(binding.read_bytes()[:-1])
    elif case == "empty-binding":
        binding.write_bytes(b"")
    elif case == "empty-receipt":
        (root / "receipt.json").write_bytes(b"")
    elif case == "extra":
        (root / "tree/extra").touch()
    elif case == "link":
        (root / "tree/link").symlink_to(original / "tree/input.txt")
    elif case == "bytes":
        (root / "tree/input.txt").write_bytes(b"synthetic B\n")
    elif case == "object":
        event = json.loads((root / "receipt.json").read_bytes())["event"][7:]
        next((root / "state/objects").rglob(event)).write_bytes(b"{}")
    elif case == "run":
        run_id = "synthetic-" + "0" * 64
    expected = "INDETERMINATE" if case == "empty-binding" else "FAIL"
    _verify(root, run_id, expected)


def test_consistent_replacement_is_not_the_committed_snapshot(sample, tmp_path):
    original, run_id = sample
    root = shutil.copytree(original, tmp_path / "copy")
    replacement = b"synthetic B\n"
    (root / "tree/input.txt").write_bytes(replacement)
    show = json.loads((root / "show.json").read_bytes())
    files = show["files"]
    files["input.txt"]["sha256"] = "sha256:" + hashlib.sha256(replacement).hexdigest()
    show["descriptor"]["files"] = files
    show["snapshot"] = hashlib.sha256(canonical_json_bytes(show["descriptor"])).hexdigest()
    (root / "show.json").write_bytes(canonical_json_bytes(show))
    binding = json.loads((root / BINDING).read_bytes())
    binding["snapshot"] = "sha256:" + show["snapshot"]
    content = canonical_json_bytes({"domain": "molt.snapshot-content/1", "files": files})
    binding["content_digest"] = "sha256:" + hashlib.sha256(content).hexdigest()
    (root / BINDING).write_bytes(canonical_json_bytes(binding) + b"\n")
    assert _verify(root, run_id, "FAIL")["reason"] == "export and Snapshot"
