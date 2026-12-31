from __future__ import annotations

import fcntl
import os
import stat
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from molt import run_descriptor
from molt.core.hash import canonical_json_bytes, sha256_bytes, sha256_file
from molt.run_binding import (
    BINDINGS_NAME,
    STATE_NAME,
    RunBindingBusy,
    RunBindingCorrupt,
    RunBindingError,
    RunBindingInvalid,
    RunBindingStore,
)
from molt.run_binding import (
    FORMAT as BINDING_FORMAT,
)
from molt.run_binding import (
    KIND as BINDING_KIND,
)
from molt.run_descriptor import (
    DESCRIPTORS_NAME,
    FORMAT,
    KIND,
    REASON_ADAPTER_ARTIFACT_DIGEST_MISSING,
    REASON_ADAPTER_MISSING,
    REASON_ADAPTER_REVISION_MISSING,
    REASON_BINDING_MISMATCH,
    REASON_BINDINGS_CORRUPT,
    REASON_CONFIG_MISSING,
    REASON_CONFIG_MUTABLE,
    REASON_CONFIG_UNVERIFIABLE,
    REASON_CONFIG_VERSION_BINDING_UNVERIFIED,
    REASON_DESCRIPTOR_NOT_FOUND,
    REASON_DESCRIPTORS_CORRUPT,
    REASON_EXECUTOR_ARTIFACT_DIGEST_MISSING,
    REASON_EXECUTOR_MISSING,
    REASON_INPUT_AVAILABLE,
    REASON_MODEL_ARTIFACT_DIGEST_MISSING,
    REASON_PROVIDER_ARTIFACT_DIGEST_MISSING,
    REASON_STORE_BUSY,
    STATUS_AVAILABLE,
    STATUS_INDETERMINATE,
    STATUS_UNAVAILABLE,
    ExecutionDescriptorStore,
    RunDescriptorConflict,
    RunDescriptorCorrupt,
    RunDescriptorError,
    RunDescriptorInvalid,
    RunDescriptorLimit,
)

SCOPE = "sha256:" + "11" * 32
SNAP = "sha256:" + "22" * 32
SNAP2 = "sha256:" + "33" * 32
CONTENT = "sha256:" + "44" * 32
CONTENT2 = "sha256:" + "55" * 32
CONFIG_DIGEST = "sha256:" + "66" * 32
EXEC_DIGEST = "sha256:" + "77" * 32
MODEL_DIGEST = "sha256:" + "88" * 32


def _binding_store(workspace, *, scope=SCOPE, provenance="synthetic"):
    return RunBindingStore(workspace, scope=scope, provenance=provenance)


def _bind(
    workspace,
    run_id="run-1",
    *,
    snapshot=SNAP,
    generation=1,
    content_digest=CONTENT,
    provenance="synthetic",
):
    return _binding_store(workspace, provenance=provenance).bind(
        run_id,
        snapshot=snapshot,
        generation=generation,
        content_digest=content_digest,
    )


def _store(workspace, *, scope=SCOPE, provenance="synthetic"):
    return ExecutionDescriptorStore(workspace, scope=scope, provenance=provenance)


def _local_config():
    return {
        "kind": "local_file",
        "source": "configs/agent.yaml",
        "content_digest": CONFIG_DIGEST,
    }


def _executor(digest=EXEC_DIGEST):
    return {"identity": "harness-a", "version": "1.0.0", "artifact_digest": digest}


def _adapter():
    return {"revision": "adapter-rev-1", "artifact_digest": EXEC_DIGEST}


def _model(digest=MODEL_DIGEST):
    return {"identity": "model-a", "version": "2.0", "artifact_digest": digest}


def _provider(digest=EXEC_DIGEST):
    return {
        "identity": "provider-a",
        "version": "3.0",
        "artifact_digest": digest,
    }


def _valid_inputs():
    return {
        "config_ref": _local_config(),
        "executor": _executor(),
        "adapter": _adapter(),
        "model": None,
        "provider": None,
    }


def _make_sidecar(workspace, raw: bytes | None = b""):
    sidecar = workspace / STATE_NAME
    sidecar.mkdir(mode=0o700, exist_ok=True)
    sidecar.chmod(0o700)
    path = sidecar / DESCRIPTORS_NAME
    if raw is not None:
        path.write_bytes(raw)
        path.chmod(0o600)
    return sidecar, path


def _build_binding_chain(specs) -> bytes:
    prev = None
    lines = []
    for index, spec in enumerate(specs, 1):
        record = {
            "format": spec.get("format", BINDING_FORMAT),
            "kind": spec.get("kind", BINDING_KIND),
            "scope": spec.get("scope", SCOPE),
            "run_id": spec.get("run_id", f"run-{index}"),
            "snapshot": spec.get("snapshot", SNAP),
            "generation": spec.get("generation", 1),
            "content_digest": spec.get("content_digest", CONTENT),
            "created_at": spec.get("created_at", "2026-12-30T00:00:00+00:00"),
            "provenance": spec.get("provenance", "synthetic"),
            "seq": spec.get("seq", index),
            "prev": spec.get("prev", prev),
        }
        line = canonical_json_bytes(record) + b"\n"
        lines.append(line)
        prev = sha256_bytes(line)
    return b"".join(lines)


def _build_descriptor_chain(specs, *, scope=SCOPE) -> bytes:
    prev = None
    lines = []
    for index, spec in enumerate(specs, 1):
        record = {
            "format": spec.get("format", FORMAT),
            "kind": spec.get("kind", KIND),
            "scope": spec.get("scope", scope),
            "run_id": spec.get("run_id", f"run-{index}"),
            "binding_record_digest": spec.get(
                "binding_record_digest", "sha256:" + "aa" * 32,
            ),
            "binding_seq": spec.get("binding_seq", index),
            "snapshot": spec.get("snapshot", SNAP),
            "generation": spec.get("generation", 1),
            "content_digest": spec.get("content_digest", CONTENT),
            "config_ref": spec.get("config_ref", _local_config()),
            "executor": spec.get("executor", _executor()),
            "adapter": spec.get("adapter", _adapter()),
            "model": spec.get("model", None),
            "provider": spec.get("provider", None),
            "created_at": spec.get("created_at", "2026-12-30T00:00:00+00:00"),
            "provenance": spec.get("provenance", "synthetic"),
            "seq": spec.get("seq", index),
            "prev": spec.get("prev", prev),
        }
        line = canonical_json_bytes(record) + b"\n"
        lines.append(line)
        prev = sha256_bytes(line)
    return b"".join(lines)


def _tree_snapshot(root: Path) -> dict:
    state: dict[str, tuple] = {}
    root_info = os.lstat(root)
    state["."] = ("dir", stat.S_IMODE(root_info.st_mode))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for name in dirnames + filenames:
            path = base / name
            rel = path.relative_to(root).as_posix()
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                state[rel] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                state[rel] = ("dir", stat.S_IMODE(info.st_mode))
            elif stat.S_ISREG(info.st_mode):
                state[rel] = (
                    "file",
                    stat.S_IMODE(info.st_mode),
                    info.st_size,
                    info.st_mtime_ns,
                    sha256_file(path),
                )
            else:
                state[rel] = ("other", info.st_mode)
    return state


def test_register_requires_binding_and_creates_nothing(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    before = _tree_snapshot(workspace)
    store = _store(workspace)
    with pytest.raises(RunDescriptorConflict):
        store.register("run-1", **_valid_inputs())
    assert not (workspace / STATE_NAME).exists()
    assert not store.descriptors_path.exists()
    assert _tree_snapshot(workspace) == before


def test_register_fields_chain_permissions_and_reopen(tmp_path):
    binding = _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    record = store.register("run-1", **_valid_inputs())

    assert set(record) == {
        "format", "kind", "scope", "run_id", "binding_record_digest",
        "binding_seq", "snapshot", "generation", "content_digest",
        "config_ref", "executor", "adapter", "model", "provider",
        "created_at", "provenance", "seq", "prev",
    }
    assert record["format"] == FORMAT
    assert record["kind"] == KIND
    assert record["scope"] == SCOPE
    assert record["run_id"] == "run-1"
    assert record["binding_record_digest"] == (
        "sha256:" + sha256_bytes(canonical_json_bytes(binding) + b"\n")
    )
    assert record["binding_seq"] == binding["seq"] == 1
    assert record["snapshot"] == binding["snapshot"] == SNAP
    assert record["generation"] == binding["generation"] == 1
    assert record["content_digest"] == binding["content_digest"] == CONTENT
    assert record["config_ref"] == _local_config()
    assert record["executor"] == _executor()
    assert record["adapter"] == _adapter()
    assert record["model"] is None
    assert record["provider"] is None
    assert record["provenance"] == "synthetic"
    assert record["seq"] == 1
    assert record["prev"] is None
    assert datetime.fromisoformat(record["created_at"]).utcoffset() == timedelta(0)

    sidecar = tmp_path / STATE_NAME
    path = sidecar / DESCRIPTORS_NAME
    dir_info = sidecar.stat()
    file_info = path.stat()
    assert stat.S_ISDIR(dir_info.st_mode)
    assert stat.S_IMODE(dir_info.st_mode) == 0o700
    assert dir_info.st_uid == os.getuid()
    assert stat.S_ISREG(file_info.st_mode)
    assert stat.S_IMODE(file_info.st_mode) == 0o600
    assert file_info.st_uid == os.getuid()
    assert file_info.st_nlink == 1
    raw = path.read_bytes()
    assert raw == canonical_json_bytes(record) + b"\n"
    assert store.descriptors_path == path
    assert store.get("run-1") == record
    assert store.list_descriptors() == [record]

    _bind(tmp_path, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    second = store.register("run-2", **_valid_inputs())
    assert second["seq"] == 2
    assert second["prev"] == sha256_bytes(raw)
    assert store.list_descriptors() == [record, second]

    reopened = _store(tmp_path)
    assert reopened.get("run-1") == record
    assert reopened.get("run-2") == second
    assert reopened.list_descriptors() == [record, second]


def test_idempotent_register_and_conflict_do_not_overwrite(tmp_path):
    _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    first = store.register("run-1", **_valid_inputs())
    path = store.descriptors_path
    raw = path.read_bytes()
    size = path.stat().st_size

    again = store.register("run-1", **_valid_inputs())
    assert again == first
    assert path.read_bytes() == raw
    assert path.stat().st_size == size
    assert len(store.list_descriptors()) == 1

    changed = _valid_inputs()
    changed["config_ref"] = {
        "kind": "local_file",
        "source": "configs/other.yaml",
        "content_digest": CONFIG_DIGEST,
    }
    with pytest.raises(RunDescriptorConflict):
        store.register("run-1", **changed)
    assert path.read_bytes() == raw
    assert path.stat().st_size == size
    assert store.get("run-1") == first


def _concurrent_register_round(store, run_id, count):
    barrier = threading.Barrier(count)
    outcomes = [None] * count

    def worker(index):
        barrier.wait()
        try:
            record = store.register(run_id, **_valid_inputs())
            outcomes[index] = ("ok", record)
        except RunBindingBusy:
            outcomes[index] = ("busy", None)
        except BaseException as exc:  # pragma: no cover - surfaced by assertion
            outcomes[index] = ("error", exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    return outcomes


def test_concurrent_register_same_run_produces_one_record(tmp_path):
    store = _store(tmp_path)
    for round_index in range(3):
        run_id = f"run-concurrent-{round_index}"
        _bind(tmp_path, run_id)
        outcomes = _concurrent_register_round(store, run_id, 8)
        assert all(outcome[0] in ("ok", "busy") for outcome in outcomes), outcomes
        ok = [record for kind, record in outcomes if kind == "ok"]
        assert ok
        assert all(record == ok[0] for record in ok)
        records = store.list_descriptors()
        assert len(records) == round_index + 1
        matches = [record for record in records if record["run_id"] == run_id]
        assert len(matches) == 1
        assert matches[0] == ok[0]
        assert matches[0]["seq"] == round_index + 1

    assert store.evaluate("run-concurrent-2")["input_status"] == STATUS_AVAILABLE


def test_invalid_identity_shapes_raise_invalid_without_sidecar(tmp_path):
    _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    before = _tree_snapshot(tmp_path)

    bad_cases = [
        {"config_ref": "not-a-dict"},
        {"config_ref": {"source": "x"}},
        {"config_ref": {"kind": "unknown", "source": "x"}},
        {"config_ref": {"kind": "local_file", "source": "x"}},
        {"config_ref": {"kind": "local_file", "source": "", "content_digest": CONFIG_DIGEST}},
        {"config_ref": {
            "kind": "local_file", "source": "x", "content_digest": "sha256:abc",
        }},
        {"config_ref": {
            "kind": "local_file", "source": "x",
            "content_digest": CONFIG_DIGEST, "extra": 1,
        }},
        {"config_ref": {"kind": "git", "repository": "r", "commit": "ABCDEF1", "path": "p"}},
        {"config_ref": {"kind": "git", "repository": "r", "commit": "abc", "path": "p"}},
        {"config_ref": {"kind": "git", "repository": "r", "commit": "abcdef1"}},
        {"config_ref": {
            "kind": "git", "repository": "r", "commit": "abcdef1", "path": "p",
            "content_digest": "sha256:abc",
        }},
        {"config_ref": {
            "kind": "external_service", "service": "s", "resource": "r",
            "version_scope": "v", "version_id": "i", "version_binding_verified": "yes",
        }},
        {"config_ref": {
            "kind": "external_service", "service": "s", "resource": "r",
            "version_scope": "v",
        }},
        {"config_ref": {"kind": "mutable", "reference": ""}},
        {"config_ref": {"kind": "unverifiable", "note": 123}},
        {"executor": {"identity": "x"}},
        {"executor": {"identity": "x", "version": "1", "extra": 1}},
        {"executor": {"identity": "x", "version": "1", "artifact_digest": "sha256:bad"}},
        {"executor": {"identity": "", "version": "1"}},
        {"adapter": {"revision": ""}},
        {"adapter": {"revision": "r", "extra": 1}},
        {"adapter": {"artifact_digest": "sha256:abc"}},
        {"adapter": {"revision": "r", "artifact_digest": "sha256:abc"}},
        {"model": {"identity": "x"}},
        {"model": {"identity": "x", "version": "1", "artifact_digest": "bad"}},
        {"model": {"identity": "x", "version": "1", "extra": 1}},
        {"provider": {"identity": "x"}},
        {"provider": {"identity": "x", "version": ""}},
        {"provider": {"identity": "x", "version": "1", "extra": 1}},
        {"provider": "provider"},
    ]
    for kwargs in bad_cases:
        with pytest.raises(RunDescriptorInvalid):
            store.register("run-1", **kwargs)
    with pytest.raises(RunDescriptorInvalid):
        store.register("bad\nid", **_valid_inputs())
    assert not store.descriptors_path.exists()
    assert _tree_snapshot(tmp_path) == before

    for scope in ("", "latest", "11" * 32, "sha256:" + "1" * 63):
        with pytest.raises(RunDescriptorInvalid):
            _store(tmp_path, scope=scope)
    with pytest.raises(RunDescriptorInvalid):
        _store("relative-workspace")
    for provenance in ("", " ", "bad\nprovenance"):
        with pytest.raises(RunDescriptorInvalid):
            _store(tmp_path, provenance=provenance)

    valid = store.register("run-1", **_valid_inputs())
    assert valid["run_id"] == "run-1"


def test_binding_tamper_or_missing_fails_closed(tmp_path):
    workspace = tmp_path / "changed-binding"
    workspace.mkdir()
    _bind(workspace, "run-1")
    store = _store(workspace)
    store.register("run-1", **_valid_inputs())
    bindings_path = workspace / STATE_NAME / BINDINGS_NAME

    # A valid but different binding record breaks the digest match.
    bindings_path.write_bytes(_build_binding_chain([{
        "run_id": "run-1", "snapshot": SNAP2, "content_digest": CONTENT2,
    }]))
    bindings_path.chmod(0o600)
    with pytest.raises(RunDescriptorCorrupt):
        store.get("run-1")
    with pytest.raises(RunDescriptorCorrupt):
        store.list_descriptors()
    result = store.evaluate("run-1")
    assert result["input_status"] == STATUS_INDETERMINATE
    assert result["issues"] == [{
        "category": "store", "reason_code": REASON_BINDING_MISMATCH,
    }]
    assert result["descriptor"] is None

    # Missing binding file leaves descriptors orphaned.
    bindings_path.unlink()
    with pytest.raises(RunDescriptorCorrupt):
        store.get("run-1")
    result = store.evaluate("run-1")
    assert result["input_status"] == STATUS_INDETERMINATE
    assert result["issues"][0]["reason_code"] == REASON_BINDING_MISMATCH

    # Corrupt binding file is reported separately.
    bindings_path.write_bytes(b"{not json}\n")
    bindings_path.chmod(0o600)
    with pytest.raises(RunDescriptorCorrupt):
        store.list_descriptors()
    result = store.evaluate("run-1")
    assert result["input_status"] == STATUS_INDETERMINATE
    assert result["issues"] == [{
        "category": "store", "reason_code": REASON_BINDINGS_CORRUPT,
    }]

    # Binding bound to another run but descriptor's run is gone.
    fresh = tmp_path / "missing-run-binding"
    fresh.mkdir()
    _bind(fresh, "run-1")
    fresh_store = _store(fresh)
    fresh_store.register("run-1", **_valid_inputs())
    (fresh / STATE_NAME / BINDINGS_NAME).write_bytes(
        _build_binding_chain([{
            "run_id": "run-other", "snapshot": SNAP2, "content_digest": CONTENT2,
        }]),
    )
    (fresh / STATE_NAME / BINDINGS_NAME).chmod(0o600)
    with pytest.raises(RunDescriptorCorrupt):
        fresh_store.get("run-1")
    result = fresh_store.evaluate("run-1")
    assert result["input_status"] == STATUS_INDETERMINATE
    assert result["issues"][0]["reason_code"] == REASON_BINDING_MISMATCH


def test_descriptor_corruption_variants_are_rejected(tmp_path):
    valid_chain = _build_descriptor_chain([{"run_id": "run-1"}])
    canonical_with_space = valid_chain.replace(
        b'"format":"molt.run-descriptor/1"',
        b'"format": "molt.run-descriptor/1"',
        1,
    )
    cases = {
        "truncated": valid_chain[:-5],
        "partial_line": valid_chain + b'{"format":',
        "bad_json": b"{not json}\n",
        "noncanonical": canonical_with_space,
        "empty_line": valid_chain + b"\n",
        "seq_gap": _build_descriptor_chain([
            {"run_id": "run-1"}, {"run_id": "run-2", "seq": 3},
        ]),
        "prev_wrong": _build_descriptor_chain([
            {"run_id": "run-1"}, {"run_id": "run-2", "prev": "0" * 64},
        ]),
        "duplicate_run_id": _build_descriptor_chain([
            {"run_id": "run-1", "snapshot": SNAP},
            {"run_id": "run-1", "snapshot": SNAP2},
        ]),
        "scope_mismatch": _build_descriptor_chain([
            {"run_id": "run-1", "scope": "sha256:" + "99" * 32},
        ]),
        "wrong_kind": _build_descriptor_chain([
            {"run_id": "run-1", "kind": "binding"},
        ]),
        "wrong_format": _build_descriptor_chain([
            {"run_id": "run-1", "format": "molt.run-descriptor/2"},
        ]),
        "unknown_config_kind": _build_descriptor_chain([
            {"run_id": "run-1", "config_ref": {"kind": "unknown"}},
        ]),
        "bad_executor_digest": _build_descriptor_chain([
            {"run_id": "run-1", "executor": {
                "identity": "x", "version": "1", "artifact_digest": "sha256:bad",
            }},
        ]),
        "bool_binding_seq": _build_descriptor_chain([
            {"run_id": "run-1", "binding_seq": True},
        ]),
        "wrong_prev_type": _build_descriptor_chain([
            {"run_id": "run-1", "prev": 5},
        ]),
    }
    for name, raw in cases.items():
        workspace = tmp_path / name
        workspace.mkdir()
        _make_sidecar(workspace, raw)
        store = _store(workspace)
        with pytest.raises(RunDescriptorCorrupt):
            store.list_descriptors()
        with pytest.raises(RunDescriptorCorrupt):
            store.get("run-1")
        result = store.evaluate("run-1")
        assert result["input_status"] == STATUS_INDETERMINATE, name
        assert result["issues"] == [{
            "category": "store", "reason_code": REASON_DESCRIPTORS_CORRUPT,
        }], name
        assert result["descriptor"] is None
        assert store.descriptors_path.read_bytes() == raw


def test_unsafe_descriptor_filesystem_entries_are_rejected(tmp_path):
    workspace = tmp_path / "wrong-file-mode"
    workspace.mkdir()
    _bind(workspace, "run-1")
    store = _store(workspace)
    store.register("run-1", **_valid_inputs())
    store.descriptors_path.chmod(0o644)
    with pytest.raises(RunDescriptorCorrupt):
        store.get("run-1")
    result = store.evaluate("run-1")
    assert result["input_status"] == STATUS_INDETERMINATE
    assert result["issues"][0]["reason_code"] == REASON_DESCRIPTORS_CORRUPT

    workspace = tmp_path / "symlink-file"
    workspace.mkdir()
    _bind(workspace, "run-1")
    sidecar = workspace / STATE_NAME
    outside = tmp_path / "outside-descriptors.jsonl"
    outside.write_bytes(_build_descriptor_chain([{"run_id": "run-1"}]))
    outside.chmod(0o600)
    (sidecar / DESCRIPTORS_NAME).symlink_to(outside)
    store = _store(workspace)
    with pytest.raises(RunDescriptorCorrupt):
        store.get("run-1")
    assert store.evaluate("run-1")["issues"][0]["reason_code"] == REASON_DESCRIPTORS_CORRUPT

    workspace = tmp_path / "hardlink-file"
    workspace.mkdir()
    _bind(workspace, "run-1")
    store = _store(workspace)
    store.register("run-1", **_valid_inputs())
    os.link(store.descriptors_path, workspace / "alias.jsonl")
    with pytest.raises(RunDescriptorCorrupt):
        store.get("run-1")
    assert store.evaluate("run-1")["issues"][0]["reason_code"] == REASON_DESCRIPTORS_CORRUPT

    workspace = tmp_path / "file-is-directory"
    workspace.mkdir()
    _bind(workspace, "run-1")
    sidecar = workspace / STATE_NAME
    (sidecar / DESCRIPTORS_NAME).mkdir(mode=0o600)
    store = _store(workspace)
    with pytest.raises(RunDescriptorCorrupt):
        store.get("run-1")
    assert store.evaluate("run-1")["issues"][0]["reason_code"] == REASON_DESCRIPTORS_CORRUPT

    workspace = tmp_path / "wrong-sidecar-mode"
    workspace.mkdir()
    _bind(workspace, "run-1")
    store = _store(workspace)
    store.register("run-1", **_valid_inputs())
    (workspace / STATE_NAME).chmod(0o755)
    with pytest.raises(RunDescriptorCorrupt):
        store.get("run-1")
    assert store.evaluate("run-1")["issues"][0]["reason_code"] == REASON_BINDINGS_CORRUPT


def test_evaluate_available_branches(tmp_path):
    store = _store(tmp_path)
    cases = [
        ("local", _valid_inputs()),
        ("git", {
            **_valid_inputs(),
            "config_ref": {
                "kind": "git",
                "repository": "https://example.com/repo.git",
                "commit": "abcdef1234",
                "path": "agent.yaml",
            },
        }),
        ("git-digest", {
            **_valid_inputs(),
            "config_ref": {
                "kind": "git",
                "repository": "https://example.com/repo.git",
                "commit": "abcdef1",
                "path": "agent.yaml",
                "content_digest": CONFIG_DIGEST,
            },
        }),
        ("external-digest", {
            **_valid_inputs(),
            "config_ref": {
                "kind": "external_service",
                "service": "cfg-service",
                "resource": "agent/config",
                "version_scope": "prod/namespace",
                "version_id": "v-123",
                "content_digest": CONFIG_DIGEST,
            },
        }),
        ("external-digest-verified", {
            **_valid_inputs(),
            "config_ref": {
                "kind": "external_service",
                "service": "cfg-service",
                "resource": "agent/config",
                "version_scope": "prod/namespace",
                "version_id": "v-123",
                "content_digest": CONFIG_DIGEST,
                "version_binding_verified": True,
            },
        }),
        ("model-provider", {
            **_valid_inputs(),
            "model": _model(),
            "provider": _provider(),
        }),
        ("adapter-digest", {
            **_valid_inputs(),
            "adapter": {"revision": "adapter-rev-1", "artifact_digest": EXEC_DIGEST},
        }),
    ]
    for index, (name, kwargs) in enumerate(cases):
        run_id = f"run-{name}-{index}"
        _bind(tmp_path, run_id)
        store.register(run_id, **kwargs)
        result = store.evaluate(run_id)
        assert result["run_id"] == run_id
        assert result["input_status"] == STATUS_AVAILABLE, name
        assert result["issues"] == [{
            "category": "input", "reason_code": REASON_INPUT_AVAILABLE,
        }], name
        assert result["descriptor"]["run_id"] == run_id
        assert result["execution_authorized"] is False
        assert result["dispatch_authorized"] is False
        assert result["execution_proof"] is False


def test_evaluate_unavailable_branches(tmp_path):
    store = _store(tmp_path)
    cases = [
        ("no-config", {"config_ref": None}, "config", REASON_CONFIG_MISSING),
        ("mutable-config", {
            "config_ref": {"kind": "mutable", "reference": "latest"},
        }, "config", REASON_CONFIG_MUTABLE),
        ("unverifiable-config", {
            "config_ref": {"kind": "unverifiable", "note": "opaque"},
        }, "config", REASON_CONFIG_UNVERIFIABLE),
        ("external-unverified", {
            "config_ref": {
                "kind": "external_service",
                "service": "cfg-service",
                "resource": "agent/config",
                "version_scope": "prod/namespace",
                "version_id": "v-123",
            },
        }, "config", REASON_CONFIG_VERSION_BINDING_UNVERIFIED),
        ("external-true-no-digest", {
            "config_ref": {
                "kind": "external_service",
                "service": "cfg-service",
                "resource": "agent/config",
                "version_scope": "prod/namespace",
                "version_id": "v-123",
                "version_binding_verified": True,
            },
        }, "config", REASON_CONFIG_VERSION_BINDING_UNVERIFIED),
        ("external-false", {
            "config_ref": {
                "kind": "external_service",
                "service": "cfg-service",
                "resource": "agent/config",
                "version_scope": "prod/namespace",
                "version_id": "v-123",
                "version_binding_verified": False,
            },
        }, "config", REASON_CONFIG_VERSION_BINDING_UNVERIFIED),
        ("executor-none", {
            "executor": None,
        }, "executor", REASON_EXECUTOR_MISSING),
        ("executor-no-digest", {
            "executor": {"identity": "harness-a", "version": "1.0.0"},
        }, "executor", REASON_EXECUTOR_ARTIFACT_DIGEST_MISSING),
        ("executor-null-digest", {
            "executor": {
                "identity": "harness-a", "version": "1.0.0", "artifact_digest": None,
            },
        }, "executor", REASON_EXECUTOR_ARTIFACT_DIGEST_MISSING),
        ("adapter-none", {
            "adapter": None,
        }, "adapter", REASON_ADAPTER_MISSING),
        ("adapter-no-revision", {
            "adapter": {},
        }, "adapter", REASON_ADAPTER_REVISION_MISSING),
        ("adapter-no-digest", {
            "adapter": {"revision": "adapter-rev-1"},
        }, "adapter", REASON_ADAPTER_ARTIFACT_DIGEST_MISSING),
        ("adapter-null-digest", {
            "adapter": {"revision": "adapter-rev-1", "artifact_digest": None},
        }, "adapter", REASON_ADAPTER_ARTIFACT_DIGEST_MISSING),
        ("model-no-digest", {
            "model": {"identity": "model-a", "version": "2.0"},
        }, "model", REASON_MODEL_ARTIFACT_DIGEST_MISSING),
        ("model-null-digest", {
            "model": {"identity": "model-a", "version": "2.0", "artifact_digest": None},
        }, "model", REASON_MODEL_ARTIFACT_DIGEST_MISSING),
    ]
    for index, (name, overrides, category, reason) in enumerate(cases):
        run_id = f"run-{name}-{index}"
        _bind(tmp_path, run_id)
        kwargs = _valid_inputs()
        kwargs.update(overrides)
        store.register(run_id, **kwargs)
        result = store.evaluate(run_id)
        assert result["input_status"] == STATUS_UNAVAILABLE, name
        assert result["issues"] == [{
            "category": category, "reason_code": reason,
        }], name
        assert result["descriptor"]["run_id"] == run_id
        assert result["execution_authorized"] is False
        assert result["dispatch_authorized"] is False
        assert result["execution_proof"] is False

    combined_id = "run-combined"
    _bind(tmp_path, combined_id)
    store.register(
        combined_id,
        config_ref={"kind": "mutable", "reference": "latest"},
        executor=None,
        adapter={},
        model={"identity": "model-a", "version": "2.0"},
        provider=None,
    )
    result = store.evaluate(combined_id)
    assert result["input_status"] == STATUS_UNAVAILABLE
    assert result["issues"] == [
        {"category": "config", "reason_code": REASON_CONFIG_MUTABLE},
        {"category": "executor", "reason_code": REASON_EXECUTOR_MISSING},
        {"category": "adapter", "reason_code": REASON_ADAPTER_REVISION_MISSING},
        {"category": "model", "reason_code": REASON_MODEL_ARTIFACT_DIGEST_MISSING},
    ]


def test_provider_artifact_digest_and_shape_rules(tmp_path):
    store = _store(tmp_path)

    available_cases = [
        ("provider-digest", {**_valid_inputs(), "provider": _provider()}),
    ]
    for index, (name, kwargs) in enumerate(available_cases):
        run_id = f"run-{name}-{index}"
        _bind(tmp_path, run_id)
        store.register(run_id, **kwargs)
        result = store.evaluate(run_id)
        assert result["input_status"] == STATUS_AVAILABLE, name
        assert result["issues"] == [{
            "category": "input", "reason_code": REASON_INPUT_AVAILABLE,
        }], name

    unavailable_cases = [
        ("provider-no-digest", {"identity": "provider-a", "version": "3.0"}),
        ("provider-null-digest", {
            "identity": "provider-a", "version": "3.0", "artifact_digest": None,
        }),
    ]
    for index, (name, provider) in enumerate(unavailable_cases):
        run_id = f"run-{name}-{index}"
        _bind(tmp_path, run_id)
        store.register(run_id, **{**_valid_inputs(), "provider": provider})
        result = store.evaluate(run_id)
        assert result["input_status"] == STATUS_UNAVAILABLE, name
        assert result["issues"] == [{
            "category": "provider",
            "reason_code": REASON_PROVIDER_ARTIFACT_DIGEST_MISSING,
        }], name
        assert result["execution_authorized"] is False
        assert result["dispatch_authorized"] is False
        assert result["execution_proof"] is False

    invalid_providers = [
        {"identity": "provider-a"},
        {"version": "3.0"},
        {"identity": "provider-a", "version": "3.0", "artifact_digest": "sha256:bad"},
        {"identity": "provider-a", "version": "3.0", "extra": 1},
    ]
    for provider in invalid_providers:
        with pytest.raises(RunDescriptorInvalid):
            store.register("run-provider-invalid", **{
                **_valid_inputs(), "provider": provider,
            })


def test_local_file_mutable_reference_detection(tmp_path):
    store = _store(tmp_path)
    cases = [
        ("latest", "latest"),
        ("refs-latest", "refs/latest/config.yaml"),
        ("upper-latest", "refs/LATEST/config.yaml"),
        ("head", "HEAD"),
        ("padded-latest", " latest "),
        ("padded-url", " https://example.com/configs/agent.yaml "),
        ("https-latest", "https://example.com/latest.json"),
        ("http-config", "http://example.com/configs/agent.yaml"),
        ("ftp-config", "ftp://example.com/configs/agent.yaml"),
    ]
    for index, (name, source) in enumerate(cases):
        run_id = f"run-local-mutable-{name}-{index}"
        _bind(tmp_path, run_id)
        store.register(run_id, **{
            **_valid_inputs(),
            "config_ref": {
                "kind": "local_file",
                "source": source,
                "content_digest": CONFIG_DIGEST,
            },
        })
        result = store.evaluate(run_id)
        assert result["input_status"] == STATUS_UNAVAILABLE, name
        assert result["issues"] == [{
            "category": "config", "reason_code": REASON_CONFIG_MUTABLE,
        }], name

    for index, source in enumerate(("configs/agent.yaml", "configs/latest2.yaml")):
        run_id = f"run-local-fixed-{index}"
        _bind(tmp_path, run_id)
        store.register(run_id, **{
            **_valid_inputs(),
            "config_ref": {
                "kind": "local_file",
                "source": source,
                "content_digest": CONFIG_DIGEST,
            },
        })
        assert store.evaluate(run_id)["input_status"] == STATUS_AVAILABLE, source


def test_external_service_mutable_reference_detection(tmp_path):
    store = _store(tmp_path)

    def _external(**overrides):
        ref = {
            "kind": "external_service",
            "service": "cfg-service",
            "resource": "agent/config",
            "version_scope": "prod/namespace",
            "version_id": "v-123",
        }
        ref.update(overrides)
        return ref

    cases = [
        ("version-id-latest", {
            "version_id": "latest", "content_digest": CONFIG_DIGEST,
        }),
        ("version-id-latest-verified", {
            "version_id": "latest", "version_binding_verified": True,
        }),
        ("version-scope-latest", {
            "version_scope": "prod/latest", "content_digest": CONFIG_DIGEST,
        }),
        ("version-scope-head-verified", {
            "version_scope": "prod:HEAD", "version_binding_verified": True,
        }),
        ("padded-version-id-latest", {
            "version_id": " latest ", "content_digest": CONFIG_DIGEST,
        }),
        ("padded-version-scope-url", {
            "version_scope": " https://example.com/v1 ",
            "content_digest": CONFIG_DIGEST,
        }),
    ]
    for index, (name, overrides) in enumerate(cases):
        run_id = f"run-external-mutable-{name}-{index}"
        _bind(tmp_path, run_id)
        store.register(run_id, **{
            **_valid_inputs(),
            "config_ref": _external(**overrides),
        })
        result = store.evaluate(run_id)
        assert result["input_status"] == STATUS_UNAVAILABLE, name
        assert result["issues"] == [{
            "category": "config", "reason_code": REASON_CONFIG_MUTABLE,
        }], name

    run_id = "run-external-fixed"
    _bind(tmp_path, run_id)
    store.register(run_id, **{
        **_valid_inputs(),
        "config_ref": _external(
            version_scope="prod/namespace",
            version_id="v-123",
            content_digest=CONFIG_DIGEST,
        ),
    })
    assert store.evaluate(run_id)["input_status"] == STATUS_AVAILABLE


def test_evaluate_descriptor_not_found_and_read_only(tmp_path):
    workspace = tmp_path / "empty"
    workspace.mkdir()
    store = _store(workspace)
    before = _tree_snapshot(workspace)
    assert store.get("run-1") is None
    assert store.list_descriptors() == []
    result = store.evaluate("run-1")
    assert result == {
        "run_id": "run-1",
        "input_status": STATUS_UNAVAILABLE,
        "issues": [{"category": "descriptor", "reason_code": REASON_DESCRIPTOR_NOT_FOUND}],
        "descriptor": None,
        "execution_authorized": False,
        "dispatch_authorized": False,
        "execution_proof": False,
    }
    assert not (workspace / STATE_NAME).exists()
    assert _tree_snapshot(workspace) == before

    bound = tmp_path / "bound-only"
    bound.mkdir()
    _bind(bound, "run-1")
    bound_store = _store(bound)
    after_bind = _tree_snapshot(bound)
    assert bound_store.get("run-1") is None
    assert bound_store.list_descriptors() == []
    result = bound_store.evaluate("run-1")
    assert result["input_status"] == STATUS_UNAVAILABLE
    assert result["issues"][0]["reason_code"] == REASON_DESCRIPTOR_NOT_FOUND
    assert not bound_store.descriptors_path.exists()
    assert _tree_snapshot(bound) == after_bind


def test_queries_are_strictly_read_only(tmp_path):
    _bind(tmp_path, "run-1")
    _bind(tmp_path, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
    store = _store(tmp_path)
    store.register("run-1", **_valid_inputs())
    store.register("run-2", **_valid_inputs())
    before = _tree_snapshot(tmp_path)

    assert store.get("run-1") is not None
    assert len(store.list_descriptors()) == 2
    assert store.get("run-missing") is None
    assert store.evaluate("run-1")["input_status"] == STATUS_AVAILABLE
    assert store.evaluate("run-2")["input_status"] == STATUS_AVAILABLE
    assert store.evaluate("run-missing")["input_status"] == STATUS_UNAVAILABLE
    assert _tree_snapshot(tmp_path) == before


def test_busy_locks_fail_closed(tmp_path):
    _bind(tmp_path, "run-1")
    _bind(tmp_path, "run-2")
    store = _store(tmp_path)
    first = store.register("run-1", **_valid_inputs())
    path = store.descriptors_path

    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RunBindingBusy):
            store.get("run-1")
        with pytest.raises(RunBindingBusy):
            store.list_descriptors()
        with pytest.raises(RunBindingBusy):
            store.register("run-2", **_valid_inputs())
        result = store.evaluate("run-1")
        assert result["input_status"] == STATUS_INDETERMINATE
        assert result["issues"] == [{
            "category": "store", "reason_code": REASON_STORE_BUSY,
        }]
        assert result["descriptor"] is None
    finally:
        os.close(fd)
    assert store.get("run-1") == first

    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        assert store.get("run-1") == first
        assert store.evaluate("run-1")["input_status"] == STATUS_AVAILABLE
        with pytest.raises(RunBindingBusy):
            store.register("run-2", **_valid_inputs())
    finally:
        os.close(fd)
    assert store.get("run-2") is None

    bindings_path = tmp_path / STATE_NAME / BINDINGS_NAME
    fd = os.open(bindings_path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RunBindingBusy):
            store.get("run-1")
        with pytest.raises(RunBindingBusy):
            store.list_descriptors()
        with pytest.raises(RunBindingBusy):
            store.register("run-2", **_valid_inputs())
        result = store.evaluate("run-1")
        assert result["input_status"] == STATUS_INDETERMINATE
        assert result["issues"] == [{
            "category": "store", "reason_code": REASON_STORE_BUSY,
        }]
    finally:
        os.close(fd)


def test_resource_limits_are_enforced(tmp_path, monkeypatch):
    _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    store.register("run-1", **_valid_inputs())
    _bind(tmp_path, "run-2")
    raw_before = store.descriptors_path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(run_descriptor, "MAX_RECORDS", 1)
        with pytest.raises(RunDescriptorLimit):
            store.register("run-2", **_valid_inputs())
    assert store.descriptors_path.read_bytes() == raw_before
    assert store.get("run-2") is None

    workspace = tmp_path / "line-limit"
    workspace.mkdir()
    _bind(workspace, "run-1")
    line_store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(run_descriptor, "MAX_JSON_BYTES", 16)
        with pytest.raises(RunDescriptorLimit):
            line_store.register("run-1", **_valid_inputs())
    assert line_store.descriptors_path.read_bytes() == b""
    assert line_store.get("run-1") is None

    workspace = tmp_path / "byte-limit"
    workspace.mkdir()
    _bind(workspace, "run-1")
    byte_store = _store(workspace)
    with monkeypatch.context() as patch:
        patch.setattr(run_descriptor, "MAX_STATE_BYTES", 16)
        with pytest.raises(RunDescriptorLimit):
            byte_store.register("run-1", **_valid_inputs())
    assert byte_store.descriptors_path.read_bytes() == b""
    assert byte_store.get("run-1") is None


def test_short_write_rolls_back(tmp_path, monkeypatch):
    _bind(tmp_path, "run-1")
    _bind(tmp_path, "run-2")
    store = _store(tmp_path)
    store.register("run-1", **_valid_inputs())
    path = store.descriptors_path
    raw = path.read_bytes()
    real_write = os.write

    def short_write(fd, data):
        return real_write(fd, data[: len(data) // 2])

    with monkeypatch.context() as patch:
        patch.setattr(run_descriptor.os, "write", short_write)
        with pytest.raises(OSError, match="short append"):
            store.register("run-2", **_valid_inputs())

    assert path.read_bytes() == raw
    assert store.get("run-2") is None


def test_failure_rollback_and_fresh_empty_file(tmp_path, monkeypatch):
    _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    store.register("run-1", **_valid_inputs())
    path = store.descriptors_path
    raw_before = path.read_bytes()
    _bind(tmp_path, "run-2")

    with monkeypatch.context() as patch:
        def fail_sync(fd):
            raise OSError("sync failed")

        patch.setattr(run_descriptor, "_fsync", fail_sync)
        with pytest.raises(OSError):
            store.register("run-2", **_valid_inputs())
    assert path.read_bytes() == raw_before
    assert store.get("run-2") is None

    workspace = tmp_path / "fresh"
    workspace.mkdir()
    _bind(workspace, "run-1")
    fresh_store = _store(workspace)
    with monkeypatch.context() as patch:
        def fail_new_sync(fd):
            raise OSError("sync failed")

        patch.setattr(run_descriptor, "_fsync", fail_new_sync)
        with pytest.raises(OSError):
            fresh_store.register("run-1", **_valid_inputs())
    fresh_path = fresh_store.descriptors_path
    assert fresh_path.exists()
    assert fresh_path.read_bytes() == b""
    assert fresh_store.get("run-1") is None
    created = fresh_store.register("run-1", **_valid_inputs())
    assert created["seq"] == 1
    assert created["prev"] is None
    assert fresh_path.stat().st_mode & 0o777 == 0o600


def test_append_readback_mismatch_rolls_back(tmp_path, monkeypatch):
    _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    store.register("run-1", **_valid_inputs())
    path = store.descriptors_path
    raw_before = path.read_bytes()
    _bind(tmp_path, "run-2")

    real_fsync = run_descriptor._fsync
    real_read = run_descriptor._read_fd
    armed = {"after_sync": False}

    def tracking_fsync(fd):
        real_fsync(fd)
        armed["after_sync"] = True

    def truncated_readback(fd, limit):
        data = real_read(fd, limit)
        if armed["after_sync"]:
            return data[:-1]
        return data

    with monkeypatch.context() as patch:
        patch.setattr(run_descriptor, "_fsync", tracking_fsync)
        patch.setattr(run_descriptor, "_read_fd", truncated_readback)
        with pytest.raises(RunDescriptorCorrupt):
            store.register("run-2", **_valid_inputs())

    assert path.read_bytes() == raw_before
    assert store.get("run-2") is None
    record = store.register("run-2", **_valid_inputs())
    assert store.get("run-2") == record


def test_load_validated_retries_transient_binding_mismatch(tmp_path, monkeypatch):
    _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    record = store.register("run-1", **_valid_inputs())

    real_load = store._load_bindings
    calls = []

    def stale_first():
        calls.append(1)
        if len(calls) == 1:
            return []
        return real_load()

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_bindings", stale_first)
        assert store.get("run-1") == record
    assert len(calls) == 2

    calls.clear()

    def always_stale():
        calls.append(1)
        return []

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_bindings", always_stale)
        with pytest.raises(RunDescriptorCorrupt):
            store.list_descriptors()
        result = store.evaluate("run-1")
    assert len(calls) == 6
    assert result["input_status"] == STATUS_INDETERMINATE
    assert result["issues"] == [{
        "category": "store", "reason_code": REASON_BINDING_MISMATCH,
    }]


def test_load_validated_retries_injected_concurrent_run(tmp_path, monkeypatch):
    _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    record_1 = store.register("run-1", **_valid_inputs())

    real_load_records = store._load_descriptor_records
    calls = []

    def load_with_concurrent_commit():
        calls.append(1)
        if len(calls) == 1:
            _bind(tmp_path, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
            _store(tmp_path).register("run-2", **_valid_inputs())
        return real_load_records()

    with monkeypatch.context() as patch:
        patch.setattr(store, "_load_descriptor_records", load_with_concurrent_commit)
        records = store.list_descriptors()
    assert [item["run_id"] for item in records] == ["run-1", "run-2"]
    assert records[0] == record_1


def test_register_reloads_bindings_under_descriptor_lock(tmp_path, monkeypatch):
    _bind(tmp_path, "run-1")
    store = _store(tmp_path)
    real_open_sidecar = store._open_sidecar
    injected = {"done": False}

    def inject_concurrent_run(workspace_fd, *, create):
        if not injected["done"]:
            injected["done"] = True
            _bind(tmp_path, "run-2", snapshot=SNAP2, generation=2, content_digest=CONTENT2)
            _store(tmp_path).register("run-2", **_valid_inputs())
        return real_open_sidecar(workspace_fd, create=create)

    with monkeypatch.context() as patch:
        patch.setattr(store, "_open_sidecar", inject_concurrent_run)
        record = store.register("run-1", **_valid_inputs())
    assert record["run_id"] == "run-1"
    assert [item["run_id"] for item in store.list_descriptors()] == ["run-2", "run-1"]


def test_exception_hierarchy_and_api_surface(tmp_path):
    assert issubclass(RunDescriptorError, RunBindingError)
    assert issubclass(RunDescriptorInvalid, RunDescriptorError)
    assert issubclass(RunDescriptorConflict, RunDescriptorError)
    assert issubclass(RunDescriptorCorrupt, RunDescriptorError)
    assert issubclass(RunDescriptorLimit, RunDescriptorError)
    assert issubclass(RunBindingBusy, RunBindingError)
    assert issubclass(RunBindingCorrupt, RunBindingError)
    assert issubclass(RunBindingInvalid, RunBindingError)

    workspace = tmp_path / "api-surface"
    store = ExecutionDescriptorStore(workspace, scope=SCOPE)
    public_callables = {
        name
        for name in dir(store)
        if not name.startswith("_") and callable(getattr(store, name))
    }
    assert public_callables == {
        "register", "get", "list_descriptors", "evaluate",
    }
    for name in (
        "dispatch", "authorize", "execute", "release", "delete", "gc",
        "tombstone", "recover",
    ):
        assert not hasattr(store, name), name
        assert name not in run_descriptor.__all__
    assert "ExecutionDescriptorStore" in run_descriptor.__all__
    assert "RunDescriptorError" in run_descriptor.__all__
