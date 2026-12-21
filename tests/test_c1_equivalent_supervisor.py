"""Offline tests for the C1-IA/1 S2 supervisor skeleton.

All tests are non-root, offline and use fake proc/router/clock/mount snapshots.
No test starts a real subprocess, opens a network socket or performs a
privileged operation. Passing these tests does not satisfy C-1.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import isolation, supervisor  # noqa: E402
from tools.c1_equivalent.collect import EvidenceWriter  # noqa: E402

HEX_A = "a" * 64
HEX_B = "b" * 64


def make_budget(**overrides):
    data = {
        "case_seconds": 30,
        "batch_seconds": 120,
        "cpu_seconds": 10,
        "mem_bytes": 1024,
        "pid_limit": 8,
        "output_bytes": 2048,
        "cleanup_seconds": 5,
    }
    data.update(overrides)
    return data


def make_policy(tmp_path: Path):
    return {
        "case_id": "case_1",
        "workspace": str(tmp_path / "workspace"),
        "runtime_root": str(tmp_path / "runtime"),
        "weights_root": str(tmp_path / "weights"),
        "private_root": str(tmp_path / "private"),
    }


def make_process(**overrides):
    data = {
        "role": "harness",
        "pid": 1234,
        "start_ticks": "100",
        "exe_sha256": HEX_A,
        "namespaces": {
            "user": "user:[100]",
            "net": "net:[101]",
            "mount": "mount:[102]",
            "pid": "pid:[103]",
            "ipc": "ipc:[104]",
            "uts": "uts:[105]",
        },
        "parent_namespaces": {
            "user": "user:[1]",
            "net": "net:[2]",
            "mount": "mount:[3]",
            "pid": "pid:[4]",
            "ipc": "ipc:[5]",
            "uts": "uts:[6]",
        },
        "uid_map": "0 1000 1\n",
        "fds": [0, 1, 2],
        "sockets": [
            {
                "inode": "socket:[555]",
                "local": "127.0.0.1:4000",
                "peer": "127.0.0.1:4100",
                "state": "CONNECTED",
            }
        ],
    }
    data.update(overrides)
    return data


def make_cleanup(**overrides):
    data = {
        "remaining_pids": [],
        "ports_listening": [],
        "cleanup_elapsed_seconds": 1.0,
        "timed_out": False,
        "mounts_before": ["/usr", "/workspace"],
        "mounts_after": ["/usr", "/workspace"],
        "dirs_before": {"workspace": "hash-a", "private": "hash-b"},
        "dirs_after": {"workspace": "hash-a", "private": "hash-b"},
    }
    data.update(overrides)
    return data


# --- binding verification -------------------------------------------------


def test_binding_complete_pass():
    result = supervisor.verify_binding(make_process(), make_process())
    assert result["verdict"] == "PASS"
    assert result["exit_code"] == 0
    assert result["gaps"] == []
    assert result["failures"] == []


def test_binding_pid_reuse_start_ticks_change_fails():
    observed = make_process(start_ticks="101")
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "FAIL"
    assert "start_ticks_mismatch" in result["failures"]


def test_binding_impersonated_exe_fails():
    observed = make_process(exe_sha256=HEX_B)
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "FAIL"
    assert "exe_sha256_mismatch" in result["failures"]


def test_binding_namespace_inode_missing_blocked():
    observed = make_process()
    del observed["namespaces"]["ipc"]
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "BLOCKED"
    assert "missing_fact:observed.namespaces.ipc" in result["gaps"]


def test_binding_namespace_mismatch_and_shared_fail():
    observed = make_process()
    observed["namespaces"]["net"] = "net:[999]"
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "FAIL"
    assert "namespace_inode_mismatch:net" in result["failures"]
    shared = make_process()
    shared["namespaces"]["net"] = shared["parent_namespaces"]["net"]
    result = supervisor.verify_binding(make_process(), shared)
    assert result["verdict"] == "FAIL"
    assert "namespace_shared:net" in result["failures"]


def test_binding_inherited_fd_fails():
    observed = make_process(fds=[0, 1, 2, 7])
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "FAIL"
    assert "observed_fd_not_stdio:7" in result["failures"]


def test_binding_missing_fd_fact_blocked():
    observed = make_process(fds=None)
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "BLOCKED"
    assert "missing_fact:observed.fds" in result["gaps"]


def test_binding_wrong_peer_fails():
    observed = make_process()
    observed["sockets"][0]["peer"] = "127.0.0.1:4101"
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "FAIL"
    assert "peer_mismatch" in result["failures"]


def test_binding_missing_peer_blocked():
    observed = make_process()
    del observed["sockets"][0]["peer"]
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "BLOCKED"
    assert "missing_fact:observed.socket.peer" in result["gaps"]


def test_binding_unexpected_socket_inode_fails():
    observed = make_process()
    observed["sockets"][0]["inode"] = "socket:[777]"
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "FAIL"
    assert any(item.startswith("socket_inode_mismatch") for item in result["failures"])


def test_binding_missing_socket_or_uid_map_blocked():
    observed = make_process(sockets=[])
    assert supervisor.verify_binding(make_process(), observed)["verdict"] == "BLOCKED"
    observed = make_process(uid_map=None)
    result = supervisor.verify_binding(make_process(), observed)
    assert result["verdict"] == "BLOCKED"
    assert "missing_fact:observed.uid_map" in result["gaps"]


# --- cleanup verification -------------------------------------------------


def test_cleanup_complete_pass():
    result = supervisor.verify_cleanup(make_cleanup(), make_budget())
    assert result["verdict"] == "PASS"
    assert result["gaps"] == []
    assert result["failures"] == []


@pytest.mark.parametrize(
    ("override", "failure"),
    [
        ({"remaining_pids": [42]}, "residual_processes"),
        ({"ports_listening": [4000]}, "port_still_listening"),
        ({"timed_out": True}, "cleanup_timeout"),
        ({"cleanup_elapsed_seconds": 6.0}, "cleanup_time_exceeded"),
        ({"mounts_after": ["/usr"]}, "mount_manifest_changed"),
        ({"dirs_after": {"workspace": "hash-z", "private": "hash-b"}}, "directory_manifest_changed"),
    ],
)
def test_cleanup_violations_fail(override, failure):
    result = supervisor.verify_cleanup(make_cleanup(**override), make_budget())
    assert result["verdict"] == "FAIL"
    assert failure in result["failures"]


def test_cleanup_missing_field_blocked():
    receipt = make_cleanup()
    del receipt["dirs_after"]
    result = supervisor.verify_cleanup(receipt, make_budget())
    assert result["verdict"] == "BLOCKED"
    assert "missing_fact:cleanup.dirs_after" in result["gaps"]


# --- resource samples -----------------------------------------------------


def test_resource_sample_within_limits_pass():
    sample = {
        "cpu_seconds": 10,
        "mem_bytes": 1024,
        "pid_count": 8,
        "output_bytes": 2048,
        "elapsed_seconds": 30,
    }
    result = supervisor.check_resource_sample(sample, make_budget())
    assert result["verdict"] == "PASS"


@pytest.mark.parametrize(
    ("override", "failure"),
    [
        ({"cpu_seconds": 11}, "cpu_limit_exceeded"),
        ({"mem_bytes": 1025}, "mem_limit_exceeded"),
        ({"pid_count": 9}, "pid_limit_exceeded"),
        ({"output_bytes": 2049}, "output_limit_exceeded"),
        ({"elapsed_seconds": 31}, "case_time_exceeded"),
    ],
)
def test_resource_sample_over_limit_fails(override, failure):
    sample = {
        "cpu_seconds": 1,
        "mem_bytes": 1,
        "pid_count": 1,
        "output_bytes": 1,
        "elapsed_seconds": 1,
    }
    sample.update(override)
    result = supervisor.check_resource_sample(sample, make_budget())
    assert result["verdict"] == "FAIL"
    assert failure in result["failures"]


def test_resource_sample_missing_field_blocked():
    result = supervisor.check_resource_sample({"cpu_seconds": 1}, make_budget())
    assert result["verdict"] == "BLOCKED"
    assert "missing_fact:sample.mem_bytes" in result["gaps"]


# --- policy, budgets and role plans --------------------------------------


def test_role_plan_separates_harness_and_inference(tmp_path):
    policy = supervisor.validate_policy(make_policy(tmp_path))
    harness = supervisor.build_role_plan(
        "harness", policy, ["/usr/bin/env", "harness-placeholder"]
    )
    inference = supervisor.build_role_plan(
        "inference", policy, ["/usr/bin/env", "llama-placeholder"]
    )
    assert harness.role == "harness"
    assert inference.role == "inference"
    assert harness.exec_enabled is False
    assert inference.exec_enabled is False
    assert harness.argv[0] == "bwrap" and "--clearenv" in harness.argv
    harness_targets = {m.target for m in harness.mounts}
    inference_targets = {m.target for m in inference.mounts}
    assert "/workspace" in harness_targets and "/weights" not in harness_targets
    assert "/weights" in inference_targets and "/workspace" not in inference_targets
    for plan in (harness, inference):
        assert all(m.readonly for m in plan.mounts)
        assert plan.stdin_pipe is True and plan.stdout_pipe is True
        assert plan.tmp_dir == "/tmp"
        assert plan.network == {
            "interfaces": ("lo",),
            "loopback_only": True,
            "default_route": False,
            "forwarding": False,
            "dns": False,
        }
        proxies, credentials = isolation.classify_env_keys(list(plan.env))
        assert proxies == [] and credentials == []
        assert plan.env["HOME"].startswith("/private/")
        assert "http_proxy" not in plan.env and "GITHUB_TOKEN" not in plan.env


def test_policy_validation_rejects_missing_unknown_forwarding_and_host_paths(tmp_path):
    base = make_policy(tmp_path)
    missing = dict(base)
    del missing["workspace"]
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_policy(missing)
    assert "missing_policy_field:workspace" in exc.value.gaps

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_policy({**base, "surprise": True})
    assert "unknown_policy_field:surprise" in exc.value.gaps

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_policy({**base, "forwarding": True})
    assert "arbitrary_forwarding_rejected" in exc.value.gaps

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_policy({**base, "weights_root": str(Path.home())})
    assert "forbidden_host_path:weights_root" in exc.value.gaps

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_policy({**base, "runtime_root": "/run"})
    assert "forbidden_host_path:runtime_root" in exc.value.gaps

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_policy(
            {**base, "private_root": str(tmp_path / "workspace" / "private")}
        )
    assert "private_workspace_not_separated" in exc.value.gaps


def test_budget_requires_closed_positive_fields():
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_budget({**make_budget(), "extra": 1})
    assert "unknown_budget_field:extra" in exc.value.gaps
    missing = make_budget()
    del missing["cleanup_seconds"]
    with pytest.raises(supervisor.SupervisorError):
        supervisor.validate_budget(missing)
    with pytest.raises(supervisor.SupervisorError):
        supervisor.validate_budget(make_budget(cpu_seconds=0))
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_budget(make_budget(case_seconds=200, batch_seconds=120))
    assert "case_budget_exceeds_batch" in exc.value.gaps


def test_role_spec_rejects_proxy_credentials_host_mount_and_pipes(tmp_path):
    policy = supervisor.validate_policy(make_policy(tmp_path))
    plan = supervisor.build_role_plan("harness", policy, ["/usr/bin/env", "h"]).spec.to_dict()

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_role_spec({**plan, "env": {**plan["env"], "http_proxy": "x"}}, policy)
    assert "proxy_env_rejected:http_proxy" in exc.value.gaps

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_role_spec({**plan, "env": {**plan["env"], "GITHUB_TOKEN": "x"}}, policy)
    assert any("credential_env_rejected" in gap for gap in exc.value.gaps)

    bad_mount = {
        **plan,
        "mounts": [
            *plan["mounts"],
            {"source": str(Path.home()), "target": "/home/leak", "readonly": True},
        ],
    }
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_role_spec(bad_mount, policy)
    assert any("host_path_mount_rejected" in gap for gap in exc.value.gaps)

    writable = {
        **plan,
        "mounts": [
            {**plan["mounts"][1], "readonly": False},
        ],
    }
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_role_spec(writable, policy)
    assert "writable_mount_rejected:0" in exc.value.gaps

    weights_visible = {
        **plan,
        "mounts": [
            *plan["mounts"],
            {"source": policy.weights_root, "target": "/weights", "readonly": True},
        ],
    }
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_role_spec(weights_visible, policy)
    assert "role_mount_separation:harness_weights_visible" in exc.value.gaps

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_role_spec({**plan, "stdin_pipe": False}, policy)
    assert "stdin_pipe_required" in exc.value.gaps

    host_env = {
        **plan,
        "env": {**plan["env"], "HOME": str(Path.home())},
    }
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.validate_role_spec(host_env, policy)
    assert "host_path_env_rejected:HOME" in exc.value.gaps


# --- sandbox lifecycle and fail-closed real mode --------------------------


def test_real_sandbox_is_blocked_and_never_pretends(tmp_path):
    sandbox = supervisor.open_case(make_policy(tmp_path), make_budget())
    assert isinstance(sandbox, supervisor.CaseSandbox)
    assert not isinstance(sandbox, supervisor.OfflineSupervisor)
    plan = supervisor.build_role_plan(
        "harness", sandbox.policy, ["/usr/bin/env", "h"]
    )
    with pytest.raises(supervisor.SupervisorError) as exc:
        sandbox.spawn("harness", plan.spec)
    assert exc.value.verdict == "BLOCKED"
    assert "real_spawn_not_implemented_in_s2" in exc.value.gaps
    with pytest.raises(supervisor.SupervisorError) as exc:
        sandbox.attest_peer(make_process(), {})
    assert exc.value.verdict == "BLOCKED"
    receipt = sandbox.close()
    assert receipt.verdict == "BLOCKED"
    assert "real_cleanup_probe_not_implemented_in_s2" in receipt.gaps
    assert sandbox.close() is receipt


def test_invalid_open_case_blocked(tmp_path):
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.open_case({"case_id": "x"}, make_budget())
    assert exc.value.verdict == "BLOCKED"
    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.open_case(make_policy(tmp_path), {"case_seconds": 1})
    assert exc.value.verdict == "BLOCKED"


def test_offline_supervisor_fake_spawn_order_attest_and_idempotent_close(tmp_path):
    clock = supervisor.FakeClock(10)
    calls = []

    def spawner(role, spec):
        calls.append(("spawner", role))
        proc = make_process(role=role)
        return supervisor.BoundProcess.from_mapping(proc)

    def cleaner(sandbox):
        calls.append(("cleaner", sandbox.closed))
        clock.advance(1)
        return make_cleanup(cleanup_elapsed_seconds=clock.now() - sandbox.opened_at)

    sandbox = supervisor.open_case(
        make_policy(tmp_path),
        make_budget(),
        offline=True,
        clock=clock,
        spawner=spawner,
        cleaner=cleaner,
    )
    plan = supervisor.build_role_plan("harness", sandbox.policy, ["/usr/bin/env", "h"])
    proc = sandbox.spawn("harness", plan.spec)
    assert proc.role == "harness"
    receipt = sandbox.attest_peer(proc, {"sockets": make_process()["sockets"]})
    assert receipt.verdict == "PASS"
    assert receipt.socket_inode == "socket:[555]"
    assert receipt.peer == "127.0.0.1:4100"
    first = sandbox.close()
    second = sandbox.close()
    assert first is second
    assert first.verdict == "PASS"
    assert sandbox.closed is True
    assert sandbox.calls == [
        ("spawn", "harness"),
        ("attest_peer", "harness"),
        ("close",),
    ]
    assert calls == [("spawner", "harness"), ("cleaner", True)]
    with pytest.raises(supervisor.SupervisorError) as exc:
        sandbox.spawn("harness", plan.spec)
    assert "spawn_after_close" in exc.value.gaps


def test_fake_clock_advances_monotonically():
    clock = supervisor.FakeClock()
    assert clock.now() == 0.0
    assert clock.advance(2.5) == 2.5
    assert clock.monotonic() == 2.5
    with pytest.raises(supervisor.SupervisorError):
        clock.advance(-1)
    with pytest.raises(supervisor.SupervisorError):
        clock.advance(float("nan"))


def test_collect_interface_writes_evidence_fail_closed(tmp_path):
    writer = EvidenceWriter(
        tmp_path / "pkg",
        package_id="s2-offline",
        candidate_id="s2",
        candidate_commit="c" * 40,
        binaries=[
            {
                "harness": "opencode",
                "path": "/bin/opencode",
                "version": "0",
                "sha256": HEX_A,
            }
        ],
        cases=[
            {"case_id": "case_1", "harness": "opencode", "input_sha256": HEX_B}
        ],
    )
    binding = supervisor.BindingReceipt(
        role="harness",
        pid=1234,
        start_ticks="100",
        exe_sha256=HEX_A,
        verdict="PASS",
        socket_inode="socket:[555]",
        peer="127.0.0.1:4100",
    )
    cleanup = supervisor.CleanupReceipt(
        **make_cleanup(),
        verdict="PASS",
    )
    result = supervisor.record_supervisor_evidence(
        writer,
        "case_1",
        binding_receipt=binding,
        cleanup_receipt=cleanup,
    )
    assert result["verdict"] == "PASS"
    assert result["kind"] == "cleanup"
    assert result["raw_ref"].startswith("raw/")

    with pytest.raises(supervisor.SupervisorError) as exc:
        supervisor.record_supervisor_evidence(
            writer,
            "case_1",
            binding_receipt=None,
            cleanup_receipt=cleanup,
        )
    assert exc.value.verdict == "BLOCKED"


def test_no_real_subprocess_network_or_root(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("real subprocess/network/root use is forbidden in S2 offline tests")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    policy = make_policy(tmp_path)
    sandbox = supervisor.open_case(policy, make_budget(), offline=True)
    plan = supervisor.build_role_plan("inference", sandbox.policy, ["/usr/bin/env", "i"])
    proc = sandbox.spawn("inference", plan.spec)
    assert proc.role == "inference"
    assert sandbox.attest_peer(proc, {"sockets": proc.sockets}).verdict == "PASS"
    closed = sandbox.close()
    assert closed.verdict == "BLOCKED"  # no cleanup probe injected -> fail-closed
    source = Path(supervisor.__file__).read_text(encoding="utf-8")
    assert "import subprocess" not in source
    assert "socket.socket" not in source
    assert "pkexec" not in source and "sudo" not in source
