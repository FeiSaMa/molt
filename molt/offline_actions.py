"""ADR-0048. Trusted controller only, dedicated synthetic workspaces.

The old coordinator consumes only the exact file approval. The separate
action journal must already hold the operator's matching decision.
"""

import fcntl
import json
import os
import stat
import tempfile
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from molt import authorization_gate, consumption, os_sandbox
from molt.core.hash import canonical_json_bytes as encode
from molt.core.hash import sha256_bytes, tree_hash_from_files
from molt.permissions import ApprovalStore, _same_actor
from molt.run_descriptor import ExecutionDescriptorStore
from molt.run_intent import derive_dispatch_request_id
from molt.session_run import SessionRunBindingStore

PROC = "proc.exec"
MODEL = "model.invoke"
INPUT = b"synthetic\n"
RESOURCE = "workspace:src/a.txt"
DIRECTORY = "offline-actions-v1"
MAX_JOURNAL_BYTES = 32768
PROC_BINARY = Path("/usr/bin/true")
SANDBOX_BINARY = Path("/usr/bin/bwrap")


def _require(condition):
    if not condition:
        raise ValueError("offline action unavailable or inconsistent")


def _now():
    return datetime.now(UTC)


def _hash(data):
    return "sha256:" + sha256_bytes(data)


def initialize(workspace):
    """Provision only before creating synthetic sessions and the fs ledger."""
    _require(workspace.is_absolute() and workspace.resolve() == workspace)
    info = workspace.stat()
    _require(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0)
    _require(not any(workspace.iterdir()))
    (workspace / DIRECTORY).mkdir(mode=0o700)
    os.chmod(workspace / DIRECTORY, 0o700)
    _sync_directory(workspace)


def _answer(body):
    # Byte tokenizer, one static response, no transport or tool interpreter.
    _require(
        type(body) is bytes and body in (b"user:probe", b"user:" + INPUT) and len(body) <= 1024
    )
    return b"OK"


def _fixed_binary(path, digest):
    try:
        _require(path.resolve(strict=True) == path)
        for entry in (path, *path.parents):
            info = entry.stat()
            _require(info.st_uid == 0 and info.st_mode & 0o022 == 0)
        _require(stat.S_ISREG(path.stat().st_mode) and _hash(path.read_bytes()) == digest)
    except OSError as exc:
        raise os_sandbox.SandboxUnavailable("offline_profile_unavailable") from exc


def _probe():
    target = "sha256:3141dd3506805dc7a68851abaf0bd3fd8466ca0ff1746f61c8243e2a869f55e0"
    backend = "sha256:33516b9cd1fa6432307ad71f23765fa30604b0a8d769dac0d2ba054e85aeec83"
    try:
        _fixed_binary(PROC_BINARY, target)
        _fixed_binary(SANDBOX_BINARY, backend)
    except ValueError as exc:
        raise os_sandbox.SandboxUnavailable("offline_profile_mismatch") from exc
    caps = os_sandbox.probe_sandbox_capabilities()
    if caps.get("executable") != str(SANDBOX_BINARY) or not all(
        caps.get(k) is True for k in ("available", "user_namespace", "self_test", "child_isolation")
    ):
        raise os_sandbox.SandboxUnavailable("offline_profile_unverified")
    return {
        "backend": caps["backend"],
        "version": caps["version"],
        "binary": backend,
        "target_binary": target,
    }


def manifest(action):
    """Generate the only accepted canonical request bytes for each profile."""
    common = {
        "format": "molt.offline-action/1",
        "action": action,
        "input": RESOURCE,
        "input_digest": _hash(INPUT),
        "bytes": len(INPUT),
        "real_cost": 0,
        "network": False,
        "provenance": "synthetic",
        "query": False,
        "adapter": _hash(Path(__file__).read_bytes()),
    }
    if action == PROC:
        sandbox = _probe()
        return encode(
            common
            | {
                "target": "proc:true-v1",
                "argv": [str(PROC_BINARY)],
                "sandbox": sandbox,
                "profile": _hash(Path(os_sandbox.__file__).read_bytes()),
                "environment": "bwrap-clear-private-v1",
                "cwd": "/workspace",
                "mount": "empty",
                "timeout": 10,
                "output_bytes": 0,
                "reserve": 0,
            }
        )
    _require(action == MODEL)
    return encode(
        common
        | {
            "target": "offline:echo-ok/1",
            "role": "user",
            "temperature": 0,
            "tools": False,
            "environment": {},
            "tokenizer": "bytes/1",
            "input_limit": 1024,
            "output_limit": 256,
            "price": "unit-per-byte/1",
            "reserve": 1280,
            "timeout": 15,
        }
    )


def prepare(workspace, action):
    """Freeze a managed config before registering the descriptor."""
    path = _directory(workspace)
    raw = manifest(action)
    config = path / sha256_bytes(raw)
    with _locked_directory(path):
        if not config.exists():
            with config.open("xb", buffering=0) as file:
                _require(file.write(raw) == len(raw))
                os.fchmod(file.fileno(), 0o400)
                os.fsync(file.fileno())
            _sync_directory(path)
        _check_config(config, raw)
    return raw, descriptor_inputs(raw)


def descriptor_inputs(raw):
    return {
        "config_ref": {
            "kind": "local_file",
            "source": DIRECTORY + "/" + sha256_bytes(raw),
            "content_digest": _hash(raw),
        },
        "executor": {
            "identity": "offline-synthetic",
            "version": "1",
            "artifact_digest": _hash(Path(__file__).read_bytes()),
        },
        "adapter": {"revision": "offline-v1", "artifact_digest": _hash(raw)},
    }


def _directory(workspace):
    info = workspace.lstat()
    _require(
        workspace.is_absolute()
        and workspace.resolve() == workspace
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_mode & 0o077 == 0
    )
    path = workspace / DIRECTORY
    info = path.lstat()
    _require(
        path.resolve() == path
        and path.is_dir()
        and info.st_uid == os.getuid()
        and info.st_mode & 0o077 == 0
    )
    return path


def _sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _locked_directory(path, *, shared=False):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _check_config(path, raw):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        _require(info.st_mode == 0o100400 and info.st_nlink == 1 and info.st_uid == os.getuid())
        _require(file.read(len(raw) + 1) == raw)


def _object(workspace, scope, gate, raw):
    _require(type(raw) is bytes and len(raw) <= 8192)
    profile = json.loads(raw)
    action = profile["action"]
    _require(action in (PROC, MODEL) and encode(profile) == raw)
    run = gate["run_id"]
    link = SessionRunBindingStore(workspace, scope).get(run)
    desc = ExecutionDescriptorStore(workspace, scope=scope).get(run)
    _require(link is not None and desc is not None)
    _require(link["provenance"] == desc["provenance"] == "synthetic")
    _require(
        gate["session_id"] == link["session_id"] and gate["checkpoint_id"] == link["checkpoint_id"]
    )
    _require(
        gate["snapshot_material"]
        == {
            "snapshot": link["snapshot"],
            "content_digest": link["content_digest"],
            "snapshot_committed": True,
        }
    )
    _require(gate["action"] == "fs.read" and gate["resources"] == [RESOURCE])
    _require(
        link["content_digest"]
        == "sha256:" + tree_hash_from_files({"src/a.txt": sha256_bytes(INPUT)})
    )
    _require(all(desc[k] == v for k, v in descriptor_inputs(raw).items()))
    _check_config(_directory(workspace) / sha256_bytes(raw), raw)
    dispatch = derive_dispatch_request_id(scope, run)
    return {
        "format": "molt.offline-approval/1",
        "dispatch": dispatch,
        "approval": "offline-v1/" + dispatch,
        "file_approval": gate["approval_id"],
        "session_binding": _hash(encode(link) + b"\n"),
        "subject": gate["subject_id"],
        "scope": scope,
        "run": run,
        "action": action,
        "action_policy": "ask",
        "manifest": profile,
        "gate_digest": _hash(encode(gate)),
    }


def _check(workspace, scope, gate, raw, policy):
    obj = _object(workspace, scope, gate, raw)
    profile = obj["manifest"]
    _require(type(policy) is dict and policy.get((obj["action"], profile["target"])) == "ask")
    _require(consumption.inspect_ledger(workspace)["status"] == "intact")
    _require(raw == manifest(obj["action"]))
    if obj["action"] == MODEL:
        _require(profile["reserve"] == profile["input_limit"] + profile["output_limit"] == 1280)
        _require(_answer(b"user:probe") == b"OK")
    result = authorization_gate.evaluate(gate, workspace=workspace, now=_now())
    _require(
        result["allowed"]
        and result["scope"] == scope
        and result["session_binding_record_digest"] == obj["session_binding"]
    )
    expiry = ApprovalStore(workspace).get(obj["file_approval"])["expires_at"]
    return obj | {"execution_object_digest": result["execution_object_digest"], "expires": expiry}


def _append(file, record):
    data = encode(record) + b"\n"
    _require(file.write(data) == len(data))
    os.fsync(file.fileno())


def _create(path, row):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "wb", buffering=0) as file:
        _append(file, row)
    _sync_directory(path.parent)


def approve(workspace, scope, gate, raw, *, policy, reviewer):
    """Operator-only explicit ask decision. Return the identity for dispatch."""
    path = _directory(workspace)
    _require(
        type(reviewer) is str
        and reviewer.isascii()
        and reviewer.isidentifier()
        and not _same_actor(reviewer, gate["subject_id"])
        and len(reviewer) <= 64
    )
    with _locked_directory(path):
        obj = _check(workspace, scope, gate, raw, policy)
        _check_pending(path, workspace, obj)
        record = obj | {"reviewer": reviewer, "decision": "approve"}
        journal = _journal_path(path, obj)
        _require(not os.path.lexists(_reservation_path(journal)))
        _create(journal, record)
    return _hash(encode(record))


def _execute(profile):
    if profile["action"] == MODEL:
        body = b"user:" + INPUT
        _require(len(body) <= profile["input_limit"])
        output = _answer(body)
        _require(
            type(output) is bytes
            and output == b"OK"
            and len(output) <= profile["output_limit"]
            and len(body) + len(output) <= profile["reserve"]
        )
        return {
            "finish": "stop",
            "digest": _hash(output),
            "input_tokens": len(body),
            "output_tokens": len(output),
            "virtual_units": len(body) + len(output),
        }
    with tempfile.TemporaryDirectory() as snapshot, tempfile.TemporaryDirectory() as work:
        result = os_sandbox._run(
            str(SANDBOX_BINARY),
            profile["sandbox"]["version"],
            [str(PROC_BINARY)],
            Path(snapshot),
            Path(work),
            10,
            {},
        )
        _require(not result["timed_out"] and result["exit_code"] == 0 and not os.listdir(work))
        _require(all(result[key + "_digest"] == _hash(b"") for key in ("stdout", "stderr")))
        return {"exit": 0, "stdout": result["stdout_digest"], "stderr": result["stderr_digest"]}


def _journal_path(directory, obj):
    return directory / (obj["action"] + "-" + obj["dispatch"])


def _reservation_path(journal):
    return journal.with_name(journal.name + ".reservation")


def _reservation(obj, approval):
    return {"format": "molt.offline-reservation/1", "approval": approval,
            "virtual_units": obj["manifest"]["reserve"]}


@contextmanager
def _journal(path, *, writable=False):
    flags = os.O_RDWR if writable else os.O_RDONLY
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "r+b" if writable else "rb", buffering=0) as file:
        info = os.fstat(fd)
        _require(info.st_mode == 0o100600 and info.st_uid == os.getuid() and info.st_nlink == 1)
        yield file


def _rows(file):
    data = file.read(MAX_JOURNAL_BYTES + 1)
    lines = data.splitlines(keepends=True)
    _require(len(data) <= MAX_JOURNAL_BYTES and 1 <= len(lines) <= 5)
    rows = [json.loads(line) for line in lines]
    _require(
        all(
            type(row) is dict and encode(row) + b"\n" == line
            for row, line in zip(rows, lines, strict=True)
        )
    )
    return rows


def _check_pending(path, workspace, obj):
    own = _journal_path(path, obj)
    candidates = {path / entry.name.removesuffix(".reservation") for entry in path.iterdir()
                  if entry.name.startswith(obj["action"] + "-")}
    for candidate in candidates:
        if candidate == own:
            continue
        with _journal(candidate) as file:
            rows = _rows(file)
        record = rows[0]
        _require(
            record["scope"] == obj["scope"]
            and record["action"] == obj["action"]
            and candidate == _journal_path(path, record)
        )
        state = _recover_rows(workspace, candidate, rows)
        _require(
            len(rows) == 1
            and state.get("authorization") == "no_intent"
            and not os.path.lexists(_reservation_path(candidate))
            or state.get("format") == f"molt.{obj['action']}.receipt/1"
        )


def dispatch(workspace, scope, gate, raw, approval, *, policy):
    gate = json.loads(encode(gate))
    path = _directory(workspace)
    with _locked_directory(path):
        obj = _check(workspace, scope, gate, raw, policy)
        _check_pending(path, workspace, obj)
        journal = _journal_path(path, obj)
        with _journal(journal, writable=True) as file:
            rows = _rows(file)
            record = rows[0]
            _require(len(rows) == 1 and _hash(encode(record)) == approval)
            _require(record == obj | {"reviewer": record["reviewer"], "decision": "approve"})
            _require(not os.path.lexists(_reservation_path(journal)))
            _create(_reservation_path(journal), _reservation(obj, approval))
            return _dispatch(workspace, gate, raw, policy, file, obj, approval)


def _dispatch(workspace, gate, raw, policy, file, obj, approval):
    profile = obj["manifest"]
    _append(file, {"reserved": profile["reserve"], "approval": approval})
    coordinator = consumption.AuthorizationCoordinator(workspace, provenance="synthetic")
    auth = coordinator.authorize_and_begin(gate, now=_now)
    _require(auth.execution_object_digest == obj["execution_object_digest"])
    auth.claim_execution()
    _append(file, {"claimed": approval})
    _require(raw == manifest(obj["action"]))
    _require(policy.get((obj["action"], profile["target"])) == "ask")
    _require(_object(workspace, obj["scope"], gate, raw).items() <= obj.items())
    report = _authorization(workspace, obj)
    _require(report["status"] == "possibly_sent_unknown")
    _require(_now() < datetime.fromisoformat(obj["expires"]))
    started = time.monotonic()
    observation = _execute(profile)
    _require(time.monotonic() - started <= profile["timeout"])
    result = _result(obj, observation)
    _append(file, result)
    auth.record_terminal("completed")
    receipt = _receipt(obj, approval, result, _authorization(workspace, obj))
    _append(file, receipt)
    return receipt


def _result(obj, observation):
    action = obj["action"]
    expected = (
        {"exit": 0, "stdout": _hash(b""), "stderr": _hash(b"")}
        if action == PROC
        else {
            "finish": "stop",
            "digest": _hash(b"OK"),
            "input_tokens": len(b"user:" + INPUT),
            "output_tokens": len(b"OK"),
            "virtual_units": len(b"user:" + INPUT) + len(b"OK"),
        }
    )
    _require(encode(observation) == encode(expected))
    return {"format": f"molt.{action}.result/1", **expected}


def _receipt(obj, approval, result, report):
    _require(report["terminal_status"] == "completed")
    return {
        "format": f"molt.{obj['action']}.receipt/1",
        "approval": approval,
        "dispatch": obj["dispatch"],
        "session_binding": obj["session_binding"],
        "execution_object": obj["execution_object_digest"],
        "consumption": _hash(encode(report["consumption"]) + b"\n"),
        "terminal": _hash(encode(report["events"][-1]) + b"\n"),
        "provenance": "synthetic",
        "real_cost": 0,
        "result": result,
    }


def recover(workspace, scope, gate, raw, approval):
    """Original identity only. No replay, release, repair or provider query."""
    obj = _object(workspace, scope, gate, raw)
    path = _directory(workspace)
    journal = _journal_path(path, obj)
    with _locked_directory(path, shared=True), _journal(journal) as file:
        rows = _rows(file)
        record = rows[0]
        _require(_hash(encode(record)) == approval and obj.items() <= record.items())
        return _recover_rows(workspace, journal, rows)


def _authorization(workspace, obj):
    report = consumption.recover_authorization(workspace, obj["run"], scope=obj["scope"])
    _require(report["status"] != "inconsistent" and report["ledger_status"] == "intact")
    _require(report["dispatch_request_id"] == obj["dispatch"])
    if report["intent"]:
        _require(report["session_binding_record_digest"] == obj["session_binding"])
    if report["consumption"]:
        _require(
            report["approval_id"] == obj["file_approval"]
            and report["execution_object_digest"] == obj["execution_object_digest"]
        )
    return report


def _recover_rows(workspace, journal, rows):
    obj = rows[0]
    _require(obj["format"] == "molt.offline-approval/1" and obj["decision"] == "approve")
    approval = _hash(encode(obj))
    reserve = obj["manifest"]["reserve"]
    marker = _reservation_path(journal)
    reserved = os.path.lexists(marker)
    if reserved:
        with _journal(marker) as file:
            _require(encode(_rows(file)) == encode([_reservation(obj, approval)]))
    _require(len(rows) == 1 or reserved)
    chain = [{"reserved": reserve, "approval": approval}, {"claimed": approval}]
    _require(encode(rows[1:3]) == encode(chain[: len(rows) - 1]))
    report = _authorization(workspace, obj)
    status = report["status"]
    _require(not report["intent"] or len(rows) >= 2)
    _require(len(rows) < 3 or status in ("possibly_sent_unknown", "terminal"))
    _require(status != "terminal" or len(rows) >= 3)
    if len(rows) >= 4:
        result = _result(obj, {key: val for key, val in rows[3].items() if key != "format"})
        _require(rows[3] == result)
        if len(rows) == 5:
            receipt = _receipt(obj, approval, result, report)
            _require(encode(rows[4]) == encode(receipt))
            return receipt
    return {
        "status": "unknown",
        "reserved": reserve if reserved else 0,
        "authorization": status,
    }
