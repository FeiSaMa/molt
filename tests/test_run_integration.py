"""Real-kernel closure verification for the M4 Run binding slice.

These cases drive a real ``molt-kernel`` process (``MOLT_KERNEL_BIN``) and a
real project workspace, then exercise the M4 sidecar stores end to end:
binding -> references -> descriptor -> intent -> send_started -> terminal.
Real-OpenCode cases run with an isolated temporary HOME/XDG and model-fetch/
auto-update disabled as environment controls; no model request is intended.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_kernel_transactions import _binary, _server
from test_project_cli import _project, _setup

from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.run_integration import (
    RunIntegrationError,
    bare_snapshot,
    derive_snapshot_material,
    descriptor_inputs,
    export_verified_tree,
    normalize_snapshot,
    read_kernel_material,
    scope_from_status,
    verify_binding_matches_material,
    verify_export_tree,
    verify_kernel_material,
)
from molt.run_intent import (
    DispatchIntentStore,
    RunIntentNotReady,
    derive_dispatch_request_id,
)
from molt.run_reference import SnapshotReferenceManager
from molt.version_files import MAX_FILE_BYTES
from molt.versioning import VersionSandbox

pytestmark = pytest.mark.integration

OPENCODE_JSON_A = '{"instructions": ["synthetic-a.json"]}\n'
OPENCODE_JSON_B = '{"instructions": ["synthetic-b.json"]}\n'
DEMO = Path(".opencode/agents/demo.md")
AGENT_A = "---\ndescription: Synthetic pinned agent\nmode: subagent\n---\nRead snapshot A.\n"
AGENT_B = "---\ndescription: Synthetic updated agent\nmode: subagent\n---\nRead snapshot B.\n"
FILES_A = {"opencode.json": OPENCODE_JSON_A.encode(), str(DEMO): AGENT_A.encode()}
FILES_B = {"opencode.json": OPENCODE_JSON_B.encode(), str(DEMO): AGENT_B.encode()}


def _remove_tree(path: Path) -> None:
    for directory, dirnames, filenames in os.walk(path, topdown=False):
        for name in filenames:
            target = Path(directory) / name
            if not target.is_symlink():
                try:
                    os.chmod(target, 0o600)
                except OSError:
                    pass
        for name in dirnames:
            target = Path(directory) / name
            if not target.is_symlink():
                try:
                    os.chmod(target, 0o700)
                except OSError:
                    pass
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


@contextmanager
def _short_root(tmp_path: Path):
    """Yield a private root whose kernel socket path fits Linux's 108-byte limit."""
    def fits(root: Path) -> bool:
        return len(os.fsencode(root / "v" / "state" / "kernel.sock")) < 108

    if fits(tmp_path):
        yield tmp_path
        return
    # A deeply nested TMPDIR can exceed the sockaddr_un limit; the fallback is
    # still a private one-time directory owned by the test and removed below.
    fallback = Path(tempfile.mkdtemp(prefix="molt-ri-", dir="/tmp"))
    try:
        yield fallback
    finally:
        _remove_tree(fallback)


def _write_files(edit: Path, contents: dict[str, bytes]) -> None:
    for name, data in contents.items():
        path = edit / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _state_fingerprint(root: Path) -> dict[str, tuple]:
    result: dict[str, tuple] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            result[relative] = ("file", sha256_bytes(path.read_bytes()))
        elif stat.S_ISDIR(info.st_mode):
            result[relative] = ("dir",)
        elif stat.S_ISLNK(info.st_mode):
            result[relative] = ("symlink", os.readlink(path))
        else:
            result[relative] = ("other", stat.S_IFMT(info.st_mode))
    return result


def _make_writable(root: Path) -> None:
    for directory, _dirnames, filenames in os.walk(root):
        os.chmod(directory, 0o700)
        for name in filenames:
            path = Path(directory) / name
            if not path.is_symlink():
                os.chmod(path, 0o600)


def _material_for(files: dict[str, bytes], *, snapshot_hex: str, generation: int = 1) -> dict:
    show = {
        "snapshot": snapshot_hex,
        "files": {
            path: {"sha256": "sha256:" + sha256_bytes(data), "size": len(data)}
            for path, data in files.items()
        },
    }
    return derive_snapshot_material(show, generation)


def _write_tree(root: Path, files: dict[str, bytes]) -> Path:
    root.mkdir(mode=0o700)
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def test_real_kernel_binding_descriptor_intent_closed_loop(tmp_path):
    kernel = _binary()
    with _short_root(tmp_path) as root:
        workspace, config = _setup(root, kernel)
        export_root = root / "export"
        run_id = "run-real-closed-loop"
        with _server(kernel, workspace / "state"):
            started = _project(config, "begin")
            edit = Path(started["edit"])
            _write_files(edit, FILES_A)
            receipt_a = _project(config, "save", "--reason", "snapshot A")
            assert receipt_a["changed"] is True
            snapshot_a = receipt_a["snapshot"]
            generation_a = receipt_a["current"]["generation"]
            assert generation_a == 1

            sandbox = VersionSandbox(workspace)
            status = sandbox.workspace_status()
            scope = scope_from_status(status)
            assert scope == status["state_id"]
            assert scope.startswith("sha256:")

            tagged_a = "sha256:" + snapshot_a
            assert normalize_snapshot(snapshot_a) == tagged_a
            assert normalize_snapshot(tagged_a) == tagged_a
            assert bare_snapshot(tagged_a) == snapshot_a
            assert bare_snapshot(snapshot_a) == snapshot_a

            show_a = sandbox.show(snapshot_a)
            material_a = derive_snapshot_material(show_a, generation_a)
            assert material_a == read_kernel_material(sandbox, snapshot_a, generation_a)
            assert material_a == read_kernel_material(sandbox, tagged_a, generation_a)
            assert material_a["snapshot"] == tagged_a
            assert material_a["generation"] == generation_a
            assert material_a["files"] == {
                path: {
                    "sha256": "sha256:" + sha256_bytes(data),
                    "size": len(data),
                }
                for path, data in FILES_A.items()
            }
            recomputed = "sha256:" + sha256_bytes(canonical_json_bytes({
                "domain": "molt.snapshot-content/1",
                "files": material_a["files"],
            }))
            assert material_a["content_digest"] == recomputed

            assert not (workspace / "run-state").exists()
            state_before = _state_fingerprint(workspace / "state")

            binding = RunBindingStore(
                workspace, scope=scope, provenance="synthetic",
            ).bind(
                run_id,
                snapshot=material_a["snapshot"],
                generation=material_a["generation"],
                content_digest=material_a["content_digest"],
            )
            verify_binding_matches_material(binding, material_a)
            assert sorted(path.name for path in (workspace / "run-state").iterdir()) == [
                "bindings.jsonl",
            ]

            lookup = SnapshotReferenceManager(workspace, scope).lookup(
                material_a["snapshot"],
            )
            assert lookup["status"] == "referenced"
            assert any(ref["run_id"] == run_id for ref in lookup["references"])

            inputs = descriptor_inputs(
                material_a,
                executor_identity="synthetic-executor",
                executor_version="1.0.0",
                executor_artifact_digest="sha256:" + sha256_bytes(b"synthetic-executor"),
                adapter_revision="synthetic-adapter-v1",
                adapter_artifact_digest="sha256:" + sha256_bytes(b"synthetic-adapter-v1"),
                config_path="opencode.json",
            )
            assert inputs["adapter"] == {
                "revision": "synthetic-adapter-v1",
                "artifact_digest": "sha256:" + sha256_bytes(b"synthetic-adapter-v1"),
            }
            assert inputs["config_ref"] == {
                "kind": "local_file",
                "source": "opencode.json",
                "content_digest": material_a["files"]["opencode.json"]["sha256"],
            }
            assert inputs["model"] is None and inputs["provider"] is None
            descriptors = ExecutionDescriptorStore(
                workspace, scope=scope, provenance="synthetic",
            )
            descriptor = descriptors.register(run_id, **inputs)
            assert descriptor["snapshot"] == material_a["snapshot"]
            assert descriptor["generation"] == material_a["generation"]
            assert descriptor["content_digest"] == material_a["content_digest"]
            assert descriptors.evaluate(run_id)["input_status"] == "available"
            assert sorted(path.name for path in (workspace / "run-state").iterdir()) == [
                "bindings.jsonl",
                "descriptors.jsonl",
            ]

            intents = DispatchIntentStore(workspace, scope=scope, provenance="synthetic")
            ready = intents.evaluate_dispatch_ready(run_id)
            assert ready["ready"] is False
            assert ready["intent_creation_ready"] is True
            assert verify_kernel_material(sandbox, material_a) == material_a
            creation = intents.create_intent(run_id)
            assert creation.created is True
            assert creation.handle is not None
            request_id = creation.record["dispatch_request_id"]
            assert request_id == derive_dispatch_request_id(scope, run_id)
            assert sorted(path.name for path in (workspace / "run-state").iterdir()) == [
                "bindings.jsonl",
                "descriptors.jsonl",
                "intents.jsonl",
            ]
            send_event = intents.mark_send_started(creation.handle)
            assert send_event["event"] == "send_started"
            assert sorted(path.name for path in (workspace / "run-state").iterdir()) == [
                "bindings.jsonl",
                "descriptors.jsonl",
                "dispatch-events.jsonl",
                "intents.jsonl",
            ]

            reopened = DispatchIntentStore(
                workspace, scope=scope, provenance="synthetic",
            )
            view = reopened.recover(run_id)
            assert view["run_status"] == "unknown"
            assert view["dispatch_status"] == "possibly_sent"
            assert view["dispatch_request_id"] == request_id
            assert view["dispatch_authorized"] is False
            assert view["execution_proof"] is False
            assert reopened.evaluate_dispatch_ready(run_id)["ready"] is False

            tree_a = export_verified_tree(sandbox, material_a, export_root)
            verify_export_tree(material_a, tree_a)
            raw = sandbox.export_tree(export_root, snapshot=snapshot_a)
            assert raw["snapshot"] == snapshot_a
            verify_export_tree(material_a, Path(raw["tree"]))
            assert _state_fingerprint(workspace / "state") == state_before
            assert material_a == read_kernel_material(sandbox, snapshot_a, generation_a)

            _write_files(edit, FILES_B)
            receipt_b = _project(config, "save", "--reason", "snapshot B")
            assert receipt_b["snapshot"] != snapshot_a
            generation_b = receipt_b["current"]["generation"]
            assert generation_b == 2
            material_b = read_kernel_material(
                sandbox, receipt_b["snapshot"], generation_b,
            )
            assert material_b["snapshot"] == "sha256:" + receipt_b["snapshot"]
            assert material_b["content_digest"] != material_a["content_digest"]
            assert material_b["files"] != material_a["files"]

            rolled = _project(config, "rollback", snapshot_a)
            assert rolled["snapshot"] == snapshot_a
            assert rolled["current"]["generation"] == 3
            assert sandbox.show(snapshot_a) == show_a
            assert read_kernel_material(sandbox, snapshot_a, generation_a) == material_a
            assert read_kernel_material(
                sandbox, receipt_b["snapshot"], generation_b,
            ) == material_b
            assert verify_kernel_material(sandbox, material_a) == material_a
            tree_a_after = export_verified_tree(sandbox, material_a, export_root)
            verify_export_tree(material_a, tree_a_after)
            assert tree_a_after != tree_a

            state_before_terminal = _state_fingerprint(workspace / "state")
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
            assert verify_kernel_material(sandbox, material_a) == material_a
            assert _state_fingerprint(workspace / "state") == state_before_terminal


def test_integration_fail_closed_on_missing_or_tampered_snapshot(tmp_path):
    kernel = _binary()
    valid_hex = "ab" * 32
    valid = "sha256:" + valid_hex
    for bad in (
        "", "latest", "active", "HEAD", "main", "refs/heads/main",
        "sha256:", "sha256:" + "A" * 64, "a" * 63, "g" * 64,
        "sha256:" + "a" * 63, "sha256:sha256:" + valid_hex, None, 123,
    ):
        with pytest.raises(RunIntegrationError):
            normalize_snapshot(bad)
    assert normalize_snapshot(valid_hex) == valid
    assert normalize_snapshot(valid) == valid
    assert bare_snapshot(valid) == valid_hex
    assert bare_snapshot(valid_hex) == valid_hex
    for bad_status in (
        None, {}, {"state_id": valid_hex}, {"state_id": "latest"},
        {"state_id": "sha256:" + "A" * 64},
    ):
        with pytest.raises(RunIntegrationError):
            scope_from_status(bad_status)
    assert scope_from_status({"state_id": valid}) == valid

    entry = {"sha256": "sha256:" + "11" * 32, "size": 1}
    good_show = {"snapshot": valid_hex, "files": {"opencode.json": entry}}
    material = derive_snapshot_material(good_show, 1)
    assert material["snapshot"] == valid
    for generation in (0, -1, True, "1", 1.0):
        with pytest.raises(RunIntegrationError):
            derive_snapshot_material(good_show, generation)
    bad_shows = [
        {"files": {"opencode.json": entry}},
        {"snapshot": valid_hex},
        {"snapshot": valid_hex, "descriptor": {}, "config": {}, "tool": {}},
        {"snapshot": "latest", "files": {"opencode.json": entry}},
        {"snapshot": valid_hex, "files": []},
        {"snapshot": valid_hex, "files": {"opencode.json": {"sha256": entry["sha256"]}}},
        {"snapshot": valid_hex, "files": {
            "opencode.json": {**entry, "extra": 1},
        }},
        {"snapshot": valid_hex, "files": {
            "opencode.json": {"sha256": "11" * 32, "size": 1},
        }},
        {"snapshot": valid_hex, "files": {
            "opencode.json": {"sha256": "sha256:" + "A" * 64, "size": 1},
        }},
        {"snapshot": valid_hex, "files": {
            "opencode.json": {"sha256": entry["sha256"], "size": -1},
        }},
        {"snapshot": valid_hex, "files": {
            "opencode.json": {"sha256": entry["sha256"], "size": True},
        }},
        {"snapshot": valid_hex, "files": {
            "opencode.json": {"sha256": entry["sha256"], "size": "1"},
        }},
        {"snapshot": valid_hex, "files": {
            "opencode.json": {**entry, "size": MAX_FILE_BYTES + 1},
        }},
        {"snapshot": valid_hex, "files": {
            f"file-{index}": {**entry, "size": MAX_FILE_BYTES}
            for index in range(9)
        }},
        {"snapshot": valid_hex, "files": {"../escape": entry}},
        {"snapshot": valid_hex, "files": {"/etc/passwd": entry}},
        {"snapshot": valid_hex, "files": {".git/config": entry}},
        {"snapshot": valid_hex, "files": {".env": entry}},
        {"snapshot": valid_hex, "files": {"a": entry, "a/b": entry}},
    ]
    for bad_show in bad_shows:
        with pytest.raises(RunIntegrationError):
            derive_snapshot_material(bad_show, 1)

    binding = {
        "snapshot": material["snapshot"],
        "generation": material["generation"],
        "content_digest": material["content_digest"],
    }
    verify_binding_matches_material(binding, material)
    for key, wrong in (
        ("snapshot", "sha256:" + "cd" * 32),
        ("generation", 2),
        ("content_digest", "sha256:" + "ef" * 32),
    ):
        with pytest.raises(RunIntegrationError):
            verify_binding_matches_material({**binding, key: wrong}, material)

    with _short_root(tmp_path) as root:
        files = {
            "opencode.json": b'{"instructions": ["synthetic-a.json"]}\n',
            ".opencode/agents/demo.md": AGENT_A.encode(),
        }
        pure_material = _material_for(files, snapshot_hex=valid_hex)
        tree_ok = _write_tree(root / "ok", files)
        verify_export_tree(pure_material, tree_ok)
        verify_export_tree(pure_material, Path(tree_ok))

        tampered = _write_tree(root / "tampered", files)
        (tampered / "opencode.json").write_bytes(b"tampered\n")
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, tampered)

        missing = _write_tree(root / "missing", files)
        (missing / ".opencode/agents/demo.md").unlink()
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, missing)

        extra = _write_tree(root / "extra", files)
        (extra / "extra.txt").write_bytes(b"extra\n")
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, extra)

        extra_dir = _write_tree(root / "extra-dir", files)
        (extra_dir / "empty").mkdir()
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, extra_dir)

        oversized = _write_tree(root / "oversized", files)
        (oversized / "opencode.json").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, oversized)

        link_file = _write_tree(root / "link-file", files)
        (link_file / "extra-link").symlink_to(link_file / "opencode.json")
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, link_file)

        link_dir = _write_tree(root / "link-dir", files)
        target_dir = root / "outside"
        target_dir.mkdir()
        (link_dir / "linked").symlink_to(target_dir, target_is_directory=True)
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, link_dir)

        fifo = _write_tree(root / "fifo", files)
        os.mkfifo(fifo / "pipe")
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, fifo)

        root_link = root / "root-link"
        root_link.symlink_to(tree_ok, target_is_directory=True)
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, root_link)

        not_dir = root / "not-dir"
        not_dir.write_bytes(b"file\n")
        with pytest.raises(RunIntegrationError):
            verify_export_tree(pure_material, not_dir)

        wrong_size = _material_for(files, snapshot_hex=valid_hex)
        wrong_size["files"]["opencode.json"] = {
            **wrong_size["files"]["opencode.json"],
            "size": wrong_size["files"]["opencode.json"]["size"] + 1,
        }
        with pytest.raises(RunIntegrationError):
            verify_export_tree(wrong_size, tree_ok)

        workspace, config = _setup(root, kernel)
        export_root = root / "export"
        with _server(kernel, workspace / "state"):
            started = _project(config, "begin")
            edit = Path(started["edit"])
            _write_files(edit, FILES_A)
            receipt = _project(config, "save", "--reason", "snapshot A")
            snapshot = receipt["snapshot"]
            generation = receipt["current"]["generation"]
            sandbox = VersionSandbox(workspace)
            status = sandbox.workspace_status()
            scope = scope_from_status(status)
            material = read_kernel_material(sandbox, snapshot, generation)

            missing_hex = "00" * 32
            with pytest.raises((KeyError, ValueError)):
                sandbox.show(missing_hex)
            with pytest.raises(RunIntegrationError):
                read_kernel_material(sandbox, missing_hex, generation)

            run_id = "run-fail-closed"
            binding = RunBindingStore(
                workspace, scope=scope, provenance="synthetic",
            ).bind(
                run_id,
                snapshot=material["snapshot"],
                generation=material["generation"],
                content_digest=material["content_digest"],
            )
            verify_binding_matches_material(binding, material)
            with pytest.raises(RunIntegrationError):
                verify_binding_matches_material(
                    {**binding, "content_digest": "sha256:" + "ff" * 32}, material,
                )
            for mutated in (
                {**material, "content_digest": "sha256:" + "ff" * 32},
                {**material, "files": {}},
                {**material, "snapshot": "sha256:" + missing_hex},
            ):
                with pytest.raises(RunIntegrationError):
                    verify_kernel_material(sandbox, mutated)

            exported = export_verified_tree(sandbox, material, export_root)
            verify_export_tree(material, exported)
            for scenario in ("modify", "add", "remove", "symlink"):
                tree = export_verified_tree(sandbox, material, export_root)
                _make_writable(tree)
                if scenario == "modify":
                    (tree / "opencode.json").write_bytes(b"tampered\n")
                elif scenario == "add":
                    (tree / "extra.txt").write_bytes(b"extra\n")
                elif scenario == "remove":
                    (tree / str(DEMO)).unlink()
                else:
                    (tree / "linked").symlink_to(tree / "opencode.json")
                with pytest.raises(RunIntegrationError):
                    verify_export_tree(material, tree)

            inputs = descriptor_inputs(
                material,
                executor_identity="synthetic-executor",
                executor_version="1.0.0",
                executor_artifact_digest="sha256:" + sha256_bytes(b"synthetic-executor"),
                adapter_revision="synthetic-adapter-v1",
                adapter_artifact_digest="sha256:" + sha256_bytes(b"synthetic-adapter-v1"),
                config_path="opencode.json",
            )
            ExecutionDescriptorStore(
                workspace, scope=scope, provenance="synthetic",
            ).register(run_id, **inputs)
            with pytest.raises(RunIntegrationError):
                verify_kernel_material(
                    sandbox, {**material, "content_digest": "sha256:" + "ee" * 32},
                )
            intents = DispatchIntentStore(workspace, scope=scope, provenance="synthetic")
            intents_path = workspace / "run-state" / "intents.jsonl"
            assert not intents_path.exists()
            assert intents.get_intent(run_id) is None
            with pytest.raises(RunIntentNotReady):
                intents.create_intent("run-missing-binding")
            assert not intents_path.exists()
            assert not (workspace / "run-state" / "dispatch-events.jsonl").exists()
