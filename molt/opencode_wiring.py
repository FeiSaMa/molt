"""ADR-0043. One synthetic, approved, standalone OpenCode attempt per Run."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from contextlib import ExitStack
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

from molt import authorization_gate, consumption, execution_receipt, os_sandbox
from molt.core.hash import content_hash, sha256_bytes, sha256_file, tree_files
from molt.isolated_executor import ResourceMismatch, compute_snapshot_tree_digest
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.session_run import SessionRunBindingStore, line_digest
from molt.session_state import SessionStore

_ROOT = Path(__file__).resolve().parents[1]
_ADAPTER = _ROOT / "adapters/opencode"
_ENV = {"OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1"}
_UNAVAILABLE = ("query_by_request_id", "idempotent_replay", "confirm_not_dispatched", "cancel")
# Maintainer-confirmed OpenCode 2.6.7 on Router and ThinkPad. On upgrade, verify
# both artifacts and the CLI contract before changing the digest and startup marker.
OPENCODE_ALLOWLIST = frozenset({
    "sha256:cff1806e924875ca92d97f15c9c50d3a61c85a8d7d5a6a5f1d5ab3e82ccab9f1",
})


def _digest(value):
    return "sha256:" + content_hash(value)


def adapter_ref() -> str:
    files = tree_files(_ADAPTER)
    if "transport.py" not in files:
        raise RuntimeError("capability_unverified")
    return _digest({name: sha for name, sha in files.items() if name.endswith(".py")})


def executor_ref() -> str:
    return _digest({path.name: sha256_file(path) for path in
                    (Path(__file__), Path(os_sandbox.__file__))})


def _transport():
    # Release wheels don't ship the optional conformance tree. Never substitute
    # another installed adapter or the v0 bare-host ProbeNoModel transport.
    if not (_ADAPTER / "transport.py").is_file():
        raise RuntimeError("capability_unverified")
    from adapters.opencode import transport
    if Path(transport.__file__).resolve() != _ADAPTER / "transport.py":
        raise RuntimeError("capability_unverified")
    return transport


def descriptor_inputs(task: dict) -> dict:
    """Trusted registration inputs. Bind the entire task through Approval v2."""
    _transport().no_model_argv(task)
    return {
        "config_ref": {"kind": "local_file", "source": "task.json", "content_digest": _digest(task)},
        "executor": {"identity": "molt.opencode-sandbox", "version": "1",
                     "artifact_digest": executor_ref()},
        "adapter": {"revision": "s3c-standalone-1", "artifact_digest": adapter_ref()},
        "model": None, "provider": None,
    }


def _read_file(directory: Path, name: str) -> bytes:
    with ExitStack() as stack:
        root = os_sandbox._open_dir(stack, directory)
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=root)
        file = stack.enter_context(os.fdopen(fd, "rb"))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("unsafe file")
        data = file.read(os_sandbox.OUTPUT_LIMIT + 1)
        if len(data) > os_sandbox.OUTPUT_LIMIT:
            raise ValueError("oversize input")
        return data


def _require_tree(path, expected, reason):
    try:
        actual = compute_snapshot_tree_digest(path)
    except ResourceMismatch as exc:
        detail = exc.evidence.get("reason", reason)
        if detail == "snapshot_non_regular" and exc.evidence.get("mode") == stat.S_IFLNK:
            detail = "symlink"
        elif detail == "snapshot_hardlink":
            detail = "hardlink"
        raise ResourceMismatch({"reason": detail}) from exc
    if actual != expected:
        raise ResourceMismatch({"reason": reason})


def _pin(source, snapshot, task, expected):
    # Restrict the entire mounted tree, including possible project config and
    # plugin discovery. Never bind a mutable caller path into the sandbox.
    _require_tree(source, expected, "source_changed")
    snapshot.mkdir(mode=0o700)
    data = b""
    if task["type"] == "read_snapshot_digest":
        data = _read_file(source, task["path"])
        data.decode("utf-8")
        if not data or b"\0" in data:
            raise ValueError("expected nonempty text")
        target = snapshot / task["path"]
        target.write_bytes(data)
        target.chmod(0o400)
    _require_tree(snapshot, expected, "snapshot_changed")
    return data


def _verify_output(task, data, work, result):
    path = task["path"]
    if result["stdout_truncated"]:
        raise ValueError("truncated")
    if task["type"] == "approved_write":
        response = json.loads(result["stdout"])
        if (response != {"location": {"directory": "/workspace"},
                         "data": {"path": f"/workspace/{path}"}}
                or os.listdir(work) != [path]):
            raise ValueError("unexpected write")
        actual = _read_file(work, path)
        if actual != _transport().WRITE_BODY.encode():
            raise ValueError("wrong content")
    else:
        # CLI prints a final LF even when the original text lacked one.
        actual = result["stdout"].encode()
        if "sha256:" + sha256_bytes(actual) != result["stdout_digest"]:
            raise ValueError("non-UTF8 output")
        if not data.endswith(b"\n") and actual.endswith(b"\n"):
            actual = actual[:-1]
        if actual != data or os.listdir(work):
            raise ValueError("unexpected read")
    return [{"path": path, "digest": "sha256:" + sha256_bytes(actual), "size": len(actual)}]


def _no_result(reason, detail, *, unknown=False):
    # This is a failed attempt observation, never a fabricated process exit.
    sandbox = {"backend": os_sandbox.BACKEND, "reason": reason, "detail": detail}
    sandbox["sandbox_receipt_ref"] = _digest(sandbox)
    return {"status": "unknown" if unknown else "failed", "reason": reason,
            "harness_evidence": "unverified", "sandbox_receipt": sandbox, "files": []}


def _binary_ref(executable):
    path = Path(executable)
    try:
        if path.is_file() and os.access(path, os.X_OK):
            return "sha256:" + sha256_file(path)
    except OSError:
        return None
    return None


def _interrupted(sandbox):
    code = sandbox["exit_code"]
    return sandbox["timed_out"] or code < 0 or 129 <= code <= 192


def verified_harness(scenario, observation):
    sandbox = observation.get("sandbox_receipt", {})
    binary = observation.get("binary_ref")
    if (not isinstance(binary, str) or binary not in OPENCODE_ALLOWLIST
            or observation.get("cli_started") is not True
            or type(sandbox.get("exit_code")) is not int
            or type(sandbox.get("timed_out")) is not bool):
        return False
    if scenario == "interrupt":
        return _interrupted(sandbox) and observation.get("connected") is True
    return not sandbox["timed_out"] and sandbox["exit_code"] == 0


def _dispatch(argv, task, data, snapshot, work, timeout):
    probe = os_sandbox.probe_sandbox_capabilities()
    if not probe["available"]:
        return _no_result("sandbox_unavailable", probe.get("detail", "probe_failed"))
    binary_ref = _binary_ref(argv[0])
    if binary_ref not in OPENCODE_ALLOWLIST:
        return _no_result("unverified_no_model_path", "opencode_unverified")
    try:
        result = os_sandbox.run_in_sandbox(
            argv, snapshot_root=snapshot, workdir=work, timeout_seconds=timeout, env_extra=_ENV,
        )
    except os_sandbox.SandboxUnavailable as exc:
        # After attempting launch, missing backend status may mean a lost outcome.
        return _no_result("sandbox_unavailable", exc.detail, unknown=exc.possibly_sent)
    observed = 'message="cli starting" version=2.6.7 ' in result["stderr"]
    evidence = {
        "sandbox_receipt": result["sandbox_receipt"], "binary_ref": binary_ref,
        "cli_started": observed, "harness_evidence": "unverified",
        "stdout_digest": result["stdout_digest"], "stderr_digest": result["stderr_digest"],
        "files": [],
    }
    if _interrupted(result):
        evidence["connected"] = '"type":"server.connected"' in result["stdout"]
    if verified_harness(task["type"], evidence):
        evidence["harness_evidence"] = "real_opencode"
    if _interrupted(result):
        return dict(evidence, status="unknown", reason="possibly_sent")
    if evidence["harness_evidence"] == "real_opencode" and task["type"] != "interrupt":
        try:
            files = _verify_output(task, data, work, result)
        except (ValueError, OSError, os_sandbox.SandboxUnavailable):
            return dict(evidence, status="failed", reason="output_mismatch")
        return dict(evidence, status="completed", reason=None, files=files)
    return dict(evidence, status="failed", reason="unverified_no_model_path")


def _record(auth, inputs, observation):
    status = observation["status"]
    sandbox = observation["sandbox_receipt"]
    finished = sandbox.get("finished_at", datetime.now(UTC).isoformat())
    if status != "unknown":
        auth.record_terminal(status)
    observation_digest = _digest(observation)
    payload = {name: getattr(auth, name) for name in (
        "run_id", "session_id", "dispatch_request_id", "approval_id", "binding_record_digest",
        "content_digest", "execution_object_digest", "policy_digest", "request_digest", "provenance",
    )}
    payload.update(
        format=execution_receipt.RECEIPT_FORMAT, snapshot_id=auth.snapshot,
        descriptor_digest=auth.descriptor_record_digest,
        executor_ref=inputs["executor"]["artifact_digest"],
        adapter_ref=inputs["adapter"]["artifact_digest"],
        sandbox_receipt_ref=sandbox["sandbox_receipt_ref"], status=status,
        started_at=sandbox.get("started_at", auth.started_at),
        finished_at=finished,
        exit_code=sandbox.get("exit_code"), output_digest=sandbox.get("output_digest"),
        evidence_refs=[auth.intent_record_digest, auth.consumption_record_digest,
                       inputs["config_ref"]["content_digest"], observation_digest],
    )
    # No retry, including after fsync/readback failure. Propagate ReceiptError.
    execution_receipt.record_evidence(auth.workspace, auth.dispatch_request_id, sandbox,
                                      observation_digest)
    receipt = execution_receipt.record_receipt(auth.workspace, payload)
    try:
        verification = execution_receipt.verify_receipt_consistency(
            auth.workspace, auth.dispatch_request_id,
        )
    except execution_receipt.ReceiptInconsistent as exc:
        expected = ("authorization_or_terminal_unverified" if status == "unknown"
                    else "incomplete_observation" if payload["exit_code"] is None else None)
        if str(exc) != expected:
            raise
        verification = {"consistent": False, "reason": expected}
    recovered = consumption.recover_authorization(auth.workspace, auth.run_id, scope=auth.scope)
    expected_state = (consumption.RECOVER_POSSIBLY_SENT_UNKNOWN if status == "unknown"
                      else consumption.RECOVER_TERMINAL)
    if (recovered["status"] != expected_state or recovered["auto_execute"]
            or recovered["dispatch_request_id"] != auth.dispatch_request_id
            or recovered["terminal_status"] != auth.terminal_status):
        raise execution_receipt.ReceiptInconsistent("recovery_mismatch")
    return {**observation, "receipt": receipt, "verification": verification,
            "recovery": recovered["status"], "auto_execute": False}


def _denied(reason):
    return {"status": "denied", "reason": reason, "auto_execute": False,
            "harness_evidence": "unverified"}


def _preflight_task(decision, task, timeout_seconds):
    if type(task) is dict and task.get("type") in _UNAVAILABLE:
        return None, "capability_unverified"
    if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 60:
        raise ValueError("invalid timeout")
    argv = _transport().no_model_argv(task)
    action = "fs.write" if task["type"] == "approved_write" else "fs.read"
    resource = "workspace:" + task.get("path", "events")
    if decision["action"] != action or decision["resources"] != [resource]:
        return None, "resource_mismatch"
    return argv, None


def _checked_pin(source, snapshot, work, task, expected):
    original = source.lstat()
    original_work = work.lstat()
    data = _pin(source, snapshot, task, expected)
    # Reject drift during export before spending the approval. Dispatch still
    # uses only the private copy, never the mutable source path.
    if not os.path.samestat(original, source.lstat()):
        raise ResourceMismatch({"reason": "source_changed"})
    _require_tree(source, expected, "source_changed")
    _require_tree(snapshot, expected, "snapshot_changed")
    current_work = work.lstat()
    if (not os.path.samestat(original_work, current_work)
            or not stat.S_ISDIR(current_work.st_mode) or stat.S_IMODE(current_work.st_mode) != 0o700
            or os.listdir(work)):
        raise ResourceMismatch({"reason": "work_changed"})
    return data


def _synthetic_inputs(workspace, decision, descriptor):
    scope, run = decision["scope"], decision["run_id"]
    sessions = SessionStore(workspace)
    records = (descriptor, sessions.get_session(decision["session_id"]),
               sessions.get_checkpoint(decision["checkpoint_id"]),
               RunBindingStore(workspace, scope=scope).get(run),
               SessionRunBindingStore(workspace, scope).get(run))
    return all(record and record["provenance"] == "synthetic" for record in records)


def execute_controlled_task(workspace, gate_request, task, *, now, snapshot_root,
                            timeout_seconds=10) -> dict:
    """Execute once. On persistence errors recover by original Run ID, never resend.

    ``now`` is the trusted control-entry time: a zero-argument callable clock
    for real execution paths (sampled for the gate and re-sampled by the
    coordinator after its exclusive lock and after Intent persistence); a
    fixed timezone-aware datetime is accepted for deterministic tests only.
    """
    request, task = deepcopy(gate_request), deepcopy(task)
    # Pre-check OS isolation capability BEFORE consuming any human approval:
    # a host that cannot provide the sandbox must not spend a one-time approval.
    probe = os_sandbox.probe_sandbox_capabilities()
    if not probe.get("available"):
        return {
            "status": "sandbox_unavailable",
            "reason": "sandbox_unavailable",
            "auto_execute": False,
            "harness_evidence": "unverified",
        }
    if _binary_ref(_transport().OPENCODE) not in OPENCODE_ALLOWLIST:
        return {"status": "unverified_no_model_path", "reason": "unverified_no_model_path",
                "auto_execute": False, "harness_evidence": "unverified"}
    gate_now = now() if callable(now) else now
    decision = authorization_gate.evaluate(request, workspace=workspace, now=gate_now)
    if not decision["allowed"]:
        return _denied(decision["reason"])
    argv, reason = _preflight_task(decision, task, timeout_seconds)
    if reason == "resource_mismatch":
        return dict(_denied(reason), detail="action_or_resource_mismatch")
    if reason:
        return _denied(reason)
    inputs = descriptor_inputs(task)
    descriptor = ExecutionDescriptorStore(workspace, scope=decision["scope"]).get(decision["run_id"])
    if (not descriptor or line_digest(descriptor) != decision["descriptor_record_digest"]
            or any(descriptor[key] != value for key, value in inputs.items())):
        return _denied("descriptor_mismatch")
    if not _synthetic_inputs(workspace, decision, descriptor):
        return _denied("provenance_mismatch")
    with tempfile.TemporaryDirectory(prefix="molt-s3c-") as directory:
        snapshot, work = Path(directory) / "snapshot", Path(directory) / "work"
        work.mkdir(mode=0o700)
        try:
            data = _checked_pin(Path(snapshot_root), snapshot, work, task, decision["content_digest"])
        except ResourceMismatch as exc:
            return dict(_denied("resource_mismatch"), detail=exc.evidence.get("reason", "pin_failed"))
        except (ValueError, OSError, os_sandbox.SandboxUnavailable):
            return dict(_denied("resource_mismatch"), detail="pin_failed")
        coordinator = consumption.AuthorizationCoordinator(workspace, provenance=descriptor["provenance"])
        try:
            auth = coordinator.authorize_and_begin(request, now=now)
        except consumption.ConsumptionDenied as exc:
            return _denied(exc.reason)
        auth.claim_execution()
        if (auth.execution_object_digest != decision["execution_object_digest"]
                or auth.descriptor_record_digest != decision["descriptor_record_digest"]
                or auth.action != decision["action"] or auth.resources != tuple(decision["resources"])
                or auth.content_digest != compute_snapshot_tree_digest(snapshot)):
            raise consumption.ConsumptionIncomplete("authorization_inconsistent")
        observation = _dispatch(argv, task, data, snapshot, work, timeout_seconds)
        return _record(auth, inputs, observation)
