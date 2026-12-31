from __future__ import annotations

import hashlib
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from molt import consumption, isolated_executor, permissions
from molt.consumption import (
    AuthorizationCoordinator,
    ConsumptionConflict,
    initialize_consumption_ledger,
)
from molt.isolated_executor import (
    CAPABILITIES,
    DEFAULT_LIMITS,
    IsolatedTaskInvalid,
    ResourceMismatch,
    compute_snapshot_tree_digest,
    execute_authorized,
    validate_task,
)
from molt.permissions import (
    ApprovalStore,
    compute_execution_object_digest,
    policy_digest,
)
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.session_run import SessionRunBindingStore, line_digest
from molt.session_state import SessionStore

SCOPE = "sha256:" + "aa" * 32
SNAP = "sha256:" + "11" * 32
ARTIFACT = "sha256:" + "ee" * 32
SESSION = "sess-11111111-1111-4111-8111-111111111111"
CHK = "chk-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
APR = "apr-11111111-1111-4111-8111-111111111111"
RUN = "run-1"
SUBJECT = "agent-1"
APPROVER = "human-reviewer"
T0 = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)
NOW = T0 + timedelta(seconds=60)
READ_RULES = [
    {
        "id": "r-ask-read",
        "action": "fs.read",
        "resource": "workspace:src/*",
        "effect": "ask",
        "scope": "project",
        "order": 1,
    },
]
WRITE_RULES = [
    {
        "id": "r-ask-write",
        "action": "fs.write",
        "resource": "workspace:src/*",
        "effect": "ask",
        "scope": "project",
        "order": 1,
    },
]


def _workspace(tmp_path, name="ws"):
    path = tmp_path / name
    path.mkdir(mode=0o700)
    path.chmod(0o700)
    return path


def _snapshot_root(tmp_path, files=None, name="snapshot-root"):
    root = tmp_path / name
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    files = files if files is not None else {"src/a.txt": "hello\n"}
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


def _authorize(
    tmp_path,
    *,
    action="fs.read",
    resources=("workspace:src/a.txt",),
    snapshot_root=None,
    name="ws",
):
    workspace = _workspace(tmp_path, name)
    snapshot_root = snapshot_root or _snapshot_root(tmp_path, name=f"{name}-snap")
    content_digest = compute_snapshot_tree_digest(snapshot_root)
    rules = READ_RULES if action == "fs.read" else WRITE_RULES
    sessions = SessionStore(workspace, provenance="synthetic")
    sessions.create_session(SESSION)
    sessions.create_checkpoint(SESSION, CHK, workspace_snapshot=SNAP)
    binding = RunBindingStore(
        workspace, scope=SCOPE, provenance="synthetic",
    ).bind(RUN, snapshot=SNAP, generation=1, content_digest=content_digest)
    descriptor = ExecutionDescriptorStore(
        workspace, scope=SCOPE, provenance="synthetic",
    ).register(
        RUN,
        config_ref={
            "kind": "local_file",
            "source": "config/settings.json",
            "content_digest": ARTIFACT,
        },
        executor={
            "identity": "executor-1",
            "version": "1.0",
            "artifact_digest": ARTIFACT,
        },
        adapter={"revision": "rev-1", "artifact_digest": ARTIFACT},
    )
    SessionRunBindingStore(workspace, SCOPE, "synthetic").bind(
        SESSION, CHK, RUN,
    )
    policy = policy_digest(rules)
    run_ref = ("sha256:" + hashlib.sha256(b"result-data").hexdigest()
               if action == "fs.write" else None)
    request_body = {
        "subject_id": SUBJECT,
        "session_id": SESSION,
        "action": action,
        "resources": list(resources),
        "run_ref": run_ref,
    }
    evaluation = permissions.evaluate(request_body, rules)
    request_digest = permissions._make_request_digest({
        **request_body, "policy_digest": policy,
    })
    execution_object = compute_execution_object_digest(
        scope=SCOPE,
        subject_id=SUBJECT,
        session_id=SESSION,
        checkpoint_id=CHK,
        run_id=RUN,
        snapshot=SNAP,
        content_digest=content_digest,
        binding_record_digest=line_digest(binding),
        descriptor_record_digest=line_digest(descriptor),
        action=action,
        resources=list(resources),
        run_ref=run_ref,
        request_digest=request_digest,
        policy_digest=policy,
    )
    approval = ApprovalStore(workspace)
    approval.request(
        APR,
        subject_id=SUBJECT,
        session_id=SESSION,
        action=action,
        resources=list(resources),
        run_ref=run_ref,
        evaluation=evaluation,
        policy_digest=policy,
        execution_object_digest=execution_object,
        ttl_seconds=3600,
        now=T0,
    )
    approval.decide(
        APR,
        approver_id=APPROVER,
        decision="approve",
        policy_digest=policy,
        now=T0 + timedelta(seconds=1),
    )
    initialize_consumption_ledger(workspace, now=T0)
    request = {
        "subject_id": SUBJECT,
        "session_id": SESSION,
        "checkpoint_id": CHK,
        "run_id": RUN,
        "action": action,
        "resources": list(resources),
        "run_ref": run_ref,
        "approval_id": APR,
        "rules": rules,
        "snapshot_material": {
            "snapshot": SNAP,
            "content_digest": content_digest,
            "snapshot_committed": True,
        },
    }
    authorized = AuthorizationCoordinator(
        workspace, provenance="synthetic",
    ).authorize_and_begin(request, now=NOW)
    return workspace, snapshot_root, authorized


def test_read_files_happy_path_receipt_and_cleanup(tmp_path, monkeypatch):
    created_dirs: list[Path] = []
    real_mkdtemp = isolated_executor.tempfile.mkdtemp

    def tracking_mkdtemp(*args, **kwargs):
        path = real_mkdtemp(*args, **kwargs)
        created_dirs.append(Path(path))
        return path

    monkeypatch.setattr(isolated_executor.tempfile, "mkdtemp", tracking_mkdtemp)
    workspace, snapshot_root, authorized = _authorize(tmp_path)
    receipt = execute_authorized(
        authorized,
        {"type": "read_files", "files": ["workspace:src/a.txt"]},
        snapshot_root=snapshot_root,
    )
    assert receipt["status"] == "completed"
    assert receipt["reason"] == "completed"
    assert receipt["exit_code"] == 0
    assert receipt["format"] == "molt.isolated-execution-receipt/1"
    assert receipt["run_id"] == RUN
    assert receipt["session_id"] == SESSION
    assert receipt["dispatch_request_id"] == authorized.dispatch_request_id
    assert receipt["approval_id"] == APR
    assert receipt["execution_object_digest"] == authorized.execution_object_digest
    assert receipt["terminal_status"] == "completed"
    assert receipt["terminal_error"] is None
    assert receipt["output_digest"].startswith("sha256:")
    assert receipt["started_at"] and receipt["finished_at"]
    assert receipt["adapter_ref"] is None
    assert receipt["executor_ref"] == "molt.synthetic-handler/1"
    assert receipt["synthetic"] is True
    assert receipt["dispatch_authorized"] is False
    assert receipt["execution_authorized"] is False
    assert receipt["execution_proof"] is False
    assert receipt["snapshot_id"] == receipt["snapshot"] == authorized.snapshot
    assert any(
        ref.startswith("execution_object_digest:sha256:") for ref in receipt["evidence_refs"]
    )
    assert any(ref.startswith("sandbox_receipt_ref:sha256:") for ref in receipt["evidence_refs"])
    files = receipt["evidence"]["payload"]["files"]
    assert files == [{
        "resource": "workspace:src/a.txt",
        "digest": "sha256:" + hashlib.sha256(b"hello\n").hexdigest(),
        "size": 6,
    }]
    assert receipt["evidence"]["env_keys"] == sorted(
        isolated_executor._child_environment(Path("/x")).keys(),
    )
    assert not any(
        key.endswith(("_KEY", "_TOKEN")) or "SECRET" in key
        for key in receipt["evidence"]["env_keys"]
    )
    assert created_dirs and not created_dirs[0].exists()
    assert receipt["capabilities"]["os_level_isolation"] is False
    assert receipt["capabilities"]["network_isolation"] is False
    assert receipt["capabilities"]["synthetic_tasks_only"] is True
    assert receipt["capabilities"]["arbitrary_code"] is False
    assert CAPABILITIES["filesystem_permission_isolation"] is False
    # Terminal state is recoverable as terminal; second execution is refused.
    assert consumption.recover_authorization(workspace, RUN)["status"] == "terminal"
    with pytest.raises(ConsumptionConflict):
        execute_authorized(
            authorized,
            {"type": "read_files", "files": ["workspace:src/a.txt"]},
            snapshot_root=snapshot_root,
        )


def test_snapshot_view_is_read_only_and_exported_with_private_permissions(tmp_path):
    snapshot_root = _snapshot_root(tmp_path, {"src/a.txt": "data"})
    base = tmp_path / "base"
    base.mkdir(mode=0o700)
    source_fd = os.open(snapshot_root, os.O_RDONLY | os.O_DIRECTORY)
    base_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY)
    try:
        snapshot_fd = isolated_executor._export_snapshot(
            source_fd, base_fd, "view",
        )
        try:
            isolated_executor._harden_snapshot_permissions(snapshot_fd)
        finally:
            os.close(snapshot_fd)
    finally:
        os.close(source_fd)
        os.close(base_fd)
    view = base / "view"
    assert (view.stat().st_mode & 0o777) == 0o500
    src = view / "src"
    assert (src.stat().st_mode & 0o777) == 0o500
    target = src / "a.txt"
    assert (target.stat().st_mode & 0o777) == 0o400
    with pytest.raises(PermissionError):
        os.open(target, os.O_WRONLY)
    new_file = view / "new.txt"
    with pytest.raises(PermissionError):
        os.open(new_file, os.O_WRONLY | os.O_CREAT, 0o600)
    with pytest.raises(PermissionError):
        os.open(src / "new2.txt", os.O_WRONLY | os.O_CREAT, 0o600)


def test_symlink_and_hardlink_snapshot_rejected_as_resource_mismatch(tmp_path):
    workspace, snapshot_root, authorized = _authorize(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (snapshot_root / "src" / "link.txt").symlink_to(outside)
    receipt = execute_authorized(
        authorized,
        {
            "type": "read_files",
            "files": [
                "workspace:src/a.txt", "workspace:src/link.txt",
            ],
        },
        snapshot_root=snapshot_root,
    )
    # Resource declaration mismatch is rejected before any execution too.
    assert receipt["status"] == "rejected"
    assert receipt["reason"] == "resource_mismatch"
    assert receipt["terminal_status"] == "failed"

    # Hardlink in snapshot causes digest rejection and resource_message.
    snapshot2 = _snapshot_root(tmp_path, {"src/b.txt": "data"}, name="snap2")
    os.link(snapshot2 / "src" / "b.txt", snapshot2 / "alias.txt")
    with pytest.raises(ResourceMismatch):
        compute_snapshot_tree_digest(snapshot2)

    # Symlink in snapshot causes digest rejection.
    snapshot3 = _snapshot_root(tmp_path, {"src/b.txt": "data"}, name="snap3")
    (snapshot3 / "src" / "evil").symlink_to(outside)
    with pytest.raises(ResourceMismatch):
        compute_snapshot_tree_digest(snapshot3)

    # Authorized content digest mismatch against actual snapshot.
    workspace2, snapshot2_root, authorized2 = _authorize(
        tmp_path, name="ws2",
    )
    (snapshot2_root / "src" / "a.txt").write_text("changed", encoding="utf-8")
    receipt2 = execute_authorized(
        authorized2,
        {"type": "read_files", "files": ["workspace:src/a.txt"]},
        snapshot_root=snapshot2_root,
    )
    assert receipt2["status"] == "rejected"
    assert receipt2["reason"] == "resource_mismatch"
    assert receipt2["evidence"]["reason"] == "snapshot_content_mismatch"


def test_plan_and_verify_detect_path_and_intermediate_replacement(tmp_path):
    root = tmp_path / "fixture"
    (root / "sub").mkdir(parents=True)
    target = root / "sub" / "a.txt"
    target.write_text("v1", encoding="utf-8")
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        plan = isolated_executor._plan_read_entry(
            root_fd, "workspace:sub/a.txt",
        )
        assert isolated_executor._verify_read_entry(root_fd, plan) == {
            "resource": "workspace:sub/a.txt",
            "digest": "sha256:" + hashlib.sha256(b"v1").hexdigest(),
            "size": 2,
        }

        # In-place content change with the same path and inode.
        target.write_text("v2", encoding="utf-8")
        with pytest.raises(isolated_executor._Mismatch) as excinfo:
            isolated_executor._verify_read_entry(root_fd, plan)
        assert excinfo.value.reason in (
            "file_identity_mismatch", "file_content_changed",
        )

        # File replaced by a symlink.
        target.unlink()
        target.symlink_to(root / "sub" / "a.txt")
        with pytest.raises(isolated_executor._Mismatch) as excinfo:
            isolated_executor._verify_read_entry(root_fd, plan)
        assert excinfo.value.reason in ("file_open_failed", "file_unsafe")

        # Intermediate directory replaced with a new directory.
        root2 = tmp_path / "fixture2"
        (root2 / "sub").mkdir(parents=True)
        (root2 / "sub" / "a.txt").write_text("v1", encoding="utf-8")
        root2_fd = os.open(root2, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            plan2 = isolated_executor._plan_read_entry(
                root2_fd, "workspace:sub/a.txt",
            )
            (root2 / "sub").rename(root2 / "sub-old")
            (root2 / "sub").mkdir()
            (root2 / "sub" / "a.txt").write_text("v1", encoding="utf-8")
            with pytest.raises(isolated_executor._Mismatch) as excinfo:
                isolated_executor._verify_read_entry(root2_fd, plan2)
            assert excinfo.value.reason == "directory_identity_mismatch"
        finally:
            os.close(root2_fd)

        # Hardlink replacement after planning.
        root3 = tmp_path / "fixture3"
        root3.mkdir()
        (root3 / "a.txt").write_text("v1", encoding="utf-8")
        root3_fd = os.open(root3, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            plan3 = isolated_executor._plan_read_entry(root3_fd, "workspace:a.txt")
            os.link(root3 / "a.txt", root3 / "alias.txt")
            with pytest.raises(isolated_executor._Mismatch) as excinfo:
                isolated_executor._verify_read_entry(root3_fd, plan3)
            assert excinfo.value.reason == "file_unsafe"
        finally:
            os.close(root3_fd)
    finally:
        os.close(root_fd)


def test_env_whitelist_no_credentials_and_strict_task_schema(tmp_path, monkeypatch):
    base = tmp_path / "base"
    base.mkdir(mode=0o700)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    monkeypatch.setenv("API_KEY", "secret-key")
    env = isolated_executor._child_environment(base)
    assert set(env) == {
        "PATH", "LANG", "HOME", "TMPDIR", "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
    }
    assert env["PATH"] == "/usr/bin:/bin"
    assert env["HOME"] == str(base / "home")
    assert env["TMPDIR"] == str(base / "tmp")
    assert not any("KEY" in key or "TOKEN" in key for key in env)

    # Strict task schema rejects arbitrary code/shell/unknown tasks/fields.
    for task in (
        {"type": "shell", "command": "id"},
        {"type": "python", "code": "print(1)"},
        {"type": "read_files", "files": ["workspace:a.txt"], "env": {}},
        {"type": "read_files", "files": ["workspace:a.txt"], "type2": "x"},
        {"type": "read_files", "files": []},
        {"type": "read_files", "files": ["workspace:a.txt", "workspace:a.txt"]},
        {"type": "read_files", "files": ["workspace:../escape"]},
        {"type": "write_file", "path": "workspace:a.txt", "content": "x", "mode": "0755"},
        {"type": "write_file", "path": "workspace:a.txt", "content": 1},
        {"type": "write_file", "content": "x"},
        {"type": "exec"},
        {"type": "read_files"},
    ):
        with pytest.raises(IsolatedTaskInvalid):
            validate_task(task)
    normalized = validate_task({"type": "read_files", "files": ["workspace:src/a.txt"]})
    assert normalized["resources"] == ["workspace:src/a.txt"]

    workspace, snapshot_root, authorized = _authorize(tmp_path)
    receipt = execute_authorized(
        authorized,
        {"type": "shell", "command": "touch /tmp/pwned"},
        snapshot_root=snapshot_root,
    )
    assert receipt["status"] == "rejected"
    assert receipt["reason"] == "task_invalid"
    assert receipt["terminal_status"] == "failed"


def test_write_file_happy_path_and_declaration_mismatch(tmp_path):
    workspace, snapshot_root, authorized = _authorize(
        tmp_path,
        action="fs.write",
        resources=("workspace:src/out.txt",),
        snapshot_root=_snapshot_root(tmp_path, name="write-snap"),
    )
    receipt = execute_authorized(
        authorized,
        {
            "type": "write_file",
            "path": "workspace:src/out.txt",
            "content": "result-data",
        },
        snapshot_root=snapshot_root,
    )
    assert receipt["status"] == "completed"
    assert receipt["reason"] == "completed"
    assert receipt["terminal_status"] == "completed"
    file_result = receipt["evidence"]["payload"]["file"]
    expected_digest = "sha256:" + hashlib.sha256(b"result-data").hexdigest()
    assert file_result == {
        "resource": "workspace:src/out.txt",
        "digest": expected_digest,
        "size": 11,
    }
    assert not (workspace / "src").exists()

    # Declared action does not match authorized action -> resource_mismatch.
    workspace2, snapshot_root2, authorized2 = _authorize(
        tmp_path,
        action="fs.read",
        snapshot_root=_snapshot_root(tmp_path, name="read-snap2"),
        name="ws2",
    )
    receipt2 = execute_authorized(
        authorized2,
        {"type": "write_file", "path": "workspace:src/a.txt", "content": "x"},
        snapshot_root=snapshot_root2,
    )
    assert receipt2["status"] == "rejected"
    assert receipt2["reason"] == "resource_mismatch"

    # Declared resources differ from authorized resources.
    workspace3, snapshot_root3, authorized3 = _authorize(
        tmp_path,
        resources=("workspace:src/a.txt",),
        snapshot_root=_snapshot_root(tmp_path, name="read-snap3"),
        name="ws3",
    )
    receipt3 = execute_authorized(
        authorized3,
        {"type": "read_files", "files": ["workspace:src/b.txt"]},
        snapshot_root=snapshot_root3,
    )
    assert receipt3["status"] == "rejected"
    assert receipt3["reason"] == "resource_mismatch"


def test_rlimit_timeout_and_sandbox_unavailable(tmp_path, monkeypatch):
    workspace, snapshot_root, authorized = _authorize(tmp_path)

    # Verify limits are actually applied in the child.
    def fake_limits(task, snapshot_fd, work_fd, read_plans, write_plan,
                    write_content, base_dir):
        isolated_executor._apply_child_limits()
        import resource as resource_module
        limits = {}
        for name in ("RLIMIT_CPU", "RLIMIT_FSIZE", "RLIMIT_NOFILE", "RLIMIT_CORE"):
            limit = getattr(resource_module, name)
            limits[name] = resource_module.getrlimit(limit)[0]
        return {"status": "completed", "payload": {"limits": limits}}

    with monkeypatch.context() as patch:
        patch.setattr(isolated_executor, "_child_handler", fake_limits)
        receipt = execute_authorized(
            authorized,
            {"type": "read_files", "files": ["workspace:src/a.txt"]},
            snapshot_root=snapshot_root,
        )
    assert receipt["status"] == "completed"
    limits = receipt["evidence"]["payload"]["limits"]
    assert limits["RLIMIT_CPU"] == DEFAULT_LIMITS["RLIMIT_CPU"]
    assert limits["RLIMIT_FSIZE"] == DEFAULT_LIMITS["RLIMIT_FSIZE"]
    assert limits["RLIMIT_NOFILE"] == DEFAULT_LIMITS["RLIMIT_NOFILE"]
    assert limits["RLIMIT_CORE"] == 0

    # Wall clock timeout kills the child and fails closed.
    snapshot_t = _snapshot_root(tmp_path, name="timeout-snap")
    _, _, authorized_t = _authorize(
        tmp_path, snapshot_root=snapshot_t, name="ws-timeout-inner",
    )
    # _authorize creates workspace under its own name; reuse returned values.

    def slow_handler(task, snapshot_fd, work_fd, read_plans, write_plan,
                     write_content, base_dir):
        time.sleep(5)
        return {"status": "completed", "payload": {"files": []}}

    with monkeypatch.context() as patch:
        patch.setattr(isolated_executor, "_child_handler", slow_handler)
        receipt_t = execute_authorized(
            authorized_t,
            {"type": "read_files", "files": ["workspace:src/a.txt"]},
            snapshot_root=snapshot_t,
            timeout_seconds=0.1,
        )
    assert receipt_t["status"] == "timeout"
    assert receipt_t["reason"] == "wall_timeout"
    assert receipt_t["terminal_status"] == "failed"

    # Missing primitives -> sandbox_unavailable, handler never called.
    snapshot_s = _snapshot_root(tmp_path, name="sandbox-snap")
    _, _, authorized_s = _authorize(
        tmp_path, snapshot_root=snapshot_s, name="ws-sandbox-inner",
    )

    def forbidden_handler(*args, **kwargs):
        raise AssertionError("handler must not run")

    with monkeypatch.context() as patch:
        patch.setattr(
            isolated_executor, "check_sandbox_primitives",
            lambda: ["O_NOFOLLOW"],
        )
        patch.setattr(isolated_executor, "_child_handler", forbidden_handler)
        receipt_s = execute_authorized(
            authorized_s,
            {"type": "read_files", "files": ["workspace:src/a.txt"]},
            snapshot_root=snapshot_s,
        )
    assert receipt_s["status"] == "sandbox_unavailable"
    assert receipt_s["reason"] == "sandbox_unavailable"
    assert receipt_s["evidence"]["missing_primitives"] == ["O_NOFOLLOW"]
    assert receipt_s["terminal_status"] == "failed"
    assert isolated_executor.check_sandbox_primitives() == []


def test_capability_cannot_be_copied_modified_or_used_by_fork(tmp_path):
    import copy

    _, _, auth = _authorize(tmp_path)
    with pytest.raises(TypeError):
        copy.copy(auth)
    with pytest.raises(AttributeError):
        auth.resources = ("workspace:src/b.txt",)
    with pytest.raises(ConsumptionConflict):
        auth.record_terminal("completed")
    pid = os.fork()
    if not pid:
        try:
            auth.claim_execution()
        except consumption.ConsumptionInvalid:
            os._exit(0)
        os._exit(1)
    assert os.waitpid(pid, 0) == (pid, 0)
    auth.claim_execution()
    with pytest.raises(ConsumptionConflict):
        auth.claim_execution()


def test_write_payload_cannot_change_after_approval(tmp_path):
    _, root, auth = _authorize(tmp_path, action="fs.write", resources=("workspace:src/out",))
    receipt = execute_authorized(auth, {
        "type": "write_file", "path": "workspace:src/out", "content": "different",
    }, snapshot_root=root)
    assert receipt["reason"] == "resource_mismatch"
    assert receipt["evidence"]["reason"] == "write_content_not_approved"


def test_snapshot_parent_symlink_refused(tmp_path):
    _, root, auth = _authorize(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ResourceMismatch):
        compute_snapshot_tree_digest(alias / root.name)
    receipt = execute_authorized(auth, {"type": "read_files", "files": list(auth.resources)},
                                 snapshot_root=alias / root.name)
    assert receipt["reason"] == "resource_mismatch"


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "directory"])
def test_swap_during_child_read_rejected(tmp_path, monkeypatch, kind):
    _, root, auth = _authorize(tmp_path)
    original = isolated_executor._read_fd_bytes
    parent = os.getpid()

    def swap(fd, limit):
        data = original(fd, limit)
        if os.getpid() != parent:
            path = Path(os.readlink(f"/proc/self/fd/{fd}"))
            if path.name == "a.txt" and not (path.parent / "alias").exists():
                path.parent.chmod(0o700)
                if kind == "symlink":
                    path.rename(path.parent / "alias")
                    path.symlink_to("alias")
                elif kind == "hardlink":
                    os.link(path, path.parent / "alias")
                else:
                    path.parent.parent.chmod(0o700)
                    path.parent.rename(path.parent.with_name("old"))
                    path.parent.mkdir()
                    path.write_bytes(data)
                    (path.parent / "alias").touch()
        return data

    monkeypatch.setattr(isolated_executor, "_read_fd_bytes", swap)
    receipt = execute_authorized(auth, {"type": "read_files", "files": list(auth.resources)},
                                 snapshot_root=root)
    assert receipt["reason"] == "resource_mismatch", receipt
    assert receipt["terminal_status"] == "failed"


def test_child_environment_and_descriptor_closure(tmp_path, monkeypatch):
    _, root, auth = _authorize(tmp_path)
    monkeypatch.setenv("SYNTHETIC_TOKEN", "should-be-absent")
    monkeypatch.setenv("HTTPS_PROXY", "should-be-absent")
    original = isolated_executor._verify_read_entry
    with (root / "src/a.txt").open() as extra:
        def check(root_fd, entry):
            assert not {"SYNTHETIC_TOKEN", "HTTPS_PROXY"}.intersection(os.environ)
            assert Path.cwd().name == "work"
            assert Path(os.environ["HOME"]).parent == Path.cwd().parent
            with pytest.raises(OSError):
                os.fstat(extra.fileno())
            return original(root_fd, entry)

        monkeypatch.setattr(isolated_executor, "_verify_read_entry", check)
        receipt = execute_authorized(auth, {"type": "read_files", "files": list(auth.resources)},
                                     snapshot_root=root)
    assert receipt["status"] == "completed", receipt


def test_path_traversal_is_a_resource_mismatch(tmp_path):
    _, root, auth = _authorize(tmp_path)
    receipt = execute_authorized(auth, {"type": "read_files", "files": ["workspace:../escape"]},
                                 snapshot_root=root)
    assert receipt["reason"] == "resource_mismatch"
    assert receipt["terminal_status"] == "failed"
