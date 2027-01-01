import errno
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
import test_consumption as old

from molt import offline_actions as a
from molt.core.hash import sha256_bytes, tree_hash_from_files


@pytest.fixture
def setup(tmp_path, monkeypatch):
    return make_case(tmp_path, monkeypatch, a.MODEL)


def make_case(tmp_path, monkeypatch, action):
    ws = old._workspace(tmp_path)
    a.initialize(ws)
    monkeypatch.setattr(a, "_now", lambda: old.NOW)
    monkeypatch.setattr(
        old, "CONTENT", "sha256:" + tree_hash_from_files({"src/a.txt": sha256_bytes(a.INPUT)})
    )
    raw, desc = a.prepare(ws, action)
    old._setup(ws, action_descriptor=desc)
    return ws, old.SCOPE, old._gate_request(), raw


POLICY = {(a.MODEL, "offline:echo-ok/1"): "ask"}


def approve(args):
    return a.approve(*args, policy=POLICY, reviewer="human")


def journal(case):
    ws, scope, gate, raw = case
    action = a.json.loads(raw)["action"]
    return ws / a.DIRECTORY / (action + "-" + a.derive_dispatch_request_id(scope, gate["run_id"]))


def test_model(setup):
    key = approve(setup)
    out = a.dispatch(*setup, key, policy=POLICY)
    assert out["result"]["virtual_units"] == 17
    assert a.recover(*setup, key) == out


def test_old_workspace(tmp_path):
    ws = old._workspace(tmp_path)
    old._setup(ws)
    gate = old._gate_request()
    before = old._tree_snapshot(ws)
    with pytest.raises(ValueError):
        a.initialize(ws)
    with pytest.raises(FileNotFoundError):
        approve((ws, old.SCOPE, gate, a.manifest(a.MODEL)))
    assert a.authorization_gate.evaluate(gate, workspace=ws, now=old.NOW)["allowed"]
    assert old._tree_snapshot(ws) == before


@pytest.mark.parametrize(
    "change",
    [
        "key",
        "allow",
        "deny",
        "rules",
        "action",
        "subject",
        "resource",
        "checkpoint",
        "budget",
        "price",
        "artifact",
        "bytes",
        "extra",
        "config",
    ],
)
def test_drift(setup, change, monkeypatch):
    ws, scope, gate, raw = setup
    key = approve(setup)
    policy = POLICY.copy()
    if change == "key":
        key = old.APR
    elif change in ("allow", "deny"):
        policy[next(iter(policy))] = change
    elif change == "rules":
        gate["rules"] = [old.RULES[0] | {"effect": "deny"}]
    elif change == "subject":
        gate["subject_id"] = "other"
    elif change == "resource":
        gate["resources"] = ["workspace:src/b.txt"]
    elif change == "checkpoint":
        gate["checkpoint_id"] = old.CHK.replace("a", "b")
    elif change == "config":
        (ws / a.DIRECTORY / sha256_bytes(raw)).chmod(0o600)
    elif change == "artifact":
        monkeypatch.setattr(a, "__file__", __file__)
    else:
        profile = a.json.loads(raw)
        field, value = {
            "budget": ("reserve", 1279),
            "price": ("price", "free"),
            "action": ("action", a.PROC),
            "bytes": ("bytes", True),
            "extra": ("argv", ["sh"]),
        }[change]
        raw = a.encode(profile | {field: value})
    monkeypatch.setattr(a, "_execute", lambda *_: pytest.fail("sent"))
    with pytest.raises(ValueError):
        a.dispatch(ws, scope, gate, raw, key, policy=policy)
    assert a.consumption.recover_authorization(ws, old.RUN)["status"] == "no_intent"


@pytest.mark.parametrize(
    "stage",
    [
        "approved",
        "reserved",
        "after_intent",
        "after_consumed",
        "after_send_started",
        "claimed",
        "observed",
        "before_terminal",
        "after_terminal",
        "received",
    ],
)
def test_crash(setup, monkeypatch, stage):
    write = a._append
    terminal = a.consumption.AuthorizedExecution.record_terminal
    approvals = []
    sends = []
    execute = a._execute

    def send(profile):
        sends.append(profile["action"])
        return execute(profile)

    def crash(name):
        if stage == name:
            raise RuntimeError("power loss")

    def append(file, row):
        write(file, row)
        if "decision" in row:
            approvals.append(a._hash(a.encode(row)))
            crash("approved")
        elif "reserved" in row:
            crash("reserved")
        elif "claimed" in row:
            crash("claimed")
        elif row.get("format", "").endswith(".result/1"):
            crash("observed")
        elif row.get("format", "").endswith(".receipt/1"):
            crash("received")

    def finish(self, status):
        terminal(self, status)
        crash("after_terminal")

    monkeypatch.setattr(a, "_append", append)
    monkeypatch.setattr(a, "_execute", send)
    monkeypatch.setattr(a.consumption, "_crash_point", crash)
    monkeypatch.setattr(a.consumption.AuthorizedExecution, "record_terminal", finish)
    with pytest.raises(RuntimeError):
        key = approve(setup)
        a.dispatch(*setup, key, policy=POLICY)
    key = approvals[0]
    sent = int(stage in ("observed", "before_terminal", "after_terminal", "received"))
    assert len(sends) == sent
    state = a.recover(*setup, key)
    if stage == "approved":
        assert state["reserved"] == 0
        with pytest.raises(FileExistsError):
            approve(setup)
        return
    if stage == "received":
        assert state["result"]["finish"] == "stop"
    else:
        assert state["status"] == "unknown" and state["reserved"] == 1280
    with pytest.raises(ValueError):
        a.dispatch(*setup, key, policy=POLICY)
    assert len(sends) == sent


def test_concurrent_budget_different_runs(setup):
    second = another_run(setup)
    keys = (approve(setup), approve(second))
    start = Barrier(2)

    def send(item):
        case, key = item
        start.wait(timeout=5)
        try:
            return a.dispatch(*case, key, policy=POLICY)
        except (ValueError, BlockingIOError):
            return None

    items = [(setup, keys[0]), (second, keys[1])]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, items))
    assert any(x is not None for x in results)
    for item, result in zip(items, results, strict=True):
        if result is None:
            result = a.dispatch(*item[0], item[1], policy=POLICY)
        assert result["result"]["finish"] == "stop"
    assert len(a.consumption.inspect_ledger(setup[0])["records"]) == 2


def test_concurrent_budget(setup):
    key = approve(setup)
    start = Barrier(2)

    def send():
        start.wait(timeout=5)
        try:
            return a.dispatch(*setup, key, policy=POLICY)
        except (ValueError, BlockingIOError):
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: send(), range(2)))
    assert results.count(None) == 1
    assert a.recover(*setup, key) in results
    assert len(a.consumption.inspect_ledger(setup[0])["records"]) == 1


def test_missing_receipt(setup):
    key = approve(setup)
    a.dispatch(*setup, key, policy=POLICY)
    ws = setup[0]
    path = journal(setup)
    rows = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(rows[:4]))
    before = old._tree_snapshot(ws)
    assert a.recover(*setup, key)["status"] == "unknown"
    assert old._tree_snapshot(ws) == before
    path.write_bytes(b"".join(rows).replace(b'"virtual_units":17', b'"virtual_units":18'))
    with pytest.raises(ValueError):
        a.recover(*setup, key)


def test_unverified(monkeypatch):
    monkeypatch.setattr(a, "_fixed_binary", lambda *_: None)
    monkeypatch.setattr(a.os_sandbox, "probe_sandbox_capabilities", lambda: {"available": True})
    with pytest.raises(a.os_sandbox.SandboxUnavailable):
        a.manifest(a.PROC)
    monkeypatch.setattr(a.os_sandbox, "probe_sandbox_capabilities", lambda: {"available": False})
    with pytest.raises(a.os_sandbox.SandboxUnavailable):
        a.manifest(a.PROC)
    with pytest.raises(ValueError):
        a._answer(b"x" * 1025)


def test_proc_execute_negatives(monkeypatch):
    monkeypatch.setattr(a, "_probe", lambda: {"backend": "contract-only", "version": "stub"})
    profile = a.json.loads(a.manifest(a.PROC))
    empty = a._hash(b"")
    for result in (
        {"timed_out": True, "exit_code": 0, "stdout_digest": empty, "stderr_digest": empty},
        {"timed_out": False, "exit_code": 1, "stdout_digest": empty, "stderr_digest": empty},
        {"timed_out": False, "exit_code": 0, "stdout_digest": a._hash(b"x"), "stderr_digest": empty},
    ):
        monkeypatch.setattr(a.os_sandbox, "_run", lambda *_args, _r=result, **_kw: _r)
        with pytest.raises(ValueError):
            a._execute(profile)
    with pytest.raises(ValueError):
        a._fixed_binary(Path(__file__), a._hash(b"not-this-file"))


def test_proc_contract(tmp_path, monkeypatch):
    monkeypatch.setattr(a, "_probe", lambda: {"backend": "contract-only", "version": "stub"})
    case = make_case(tmp_path, monkeypatch, a.PROC)
    policy = {(a.PROC, "proc:true-v1"): "ask"}
    key = a.approve(*case, policy=policy, reviewer="human")

    def launch(binary, version, argv, snapshot_root, workdir, timeout_seconds, env_extra):
        assert binary == str(a.SANDBOX_BINARY) and version == "stub" and not env_extra
        assert argv == ["/usr/bin/true"] and timeout_seconds == 10
        assert not any(snapshot_root.iterdir()) and not any(workdir.iterdir())
        return {
            "timed_out": False,
            "exit_code": 0,
            "stdout_digest": a._hash(b""),
            "stderr_digest": a._hash(b""),
        }

    monkeypatch.setattr(a.os_sandbox, "_run", launch)
    out = a.dispatch(*case, key, policy=policy)
    assert out["result"]["exit"] == 0 and a.recover(*case, key) == out


def test_live_or_closed(tmp_path, monkeypatch):
    caps = a.os_sandbox.probe_sandbox_capabilities()
    print(caps)
    if not caps["available"]:
        with pytest.raises(a.os_sandbox.SandboxUnavailable):
            a.manifest(a.PROC)
        return
    try:
        a.manifest(a.PROC)
    except a.os_sandbox.SandboxUnavailable:
        print("profile unavailable")
        return
    case = make_case(tmp_path, monkeypatch, a.PROC)
    policy = {(a.PROC, "proc:true-v1"): "ask"}
    key = a.approve(*case, policy=policy, reviewer="human")
    assert a.dispatch(*case, key, policy=policy)["result"]["exit"] == 0


@pytest.mark.parametrize("fault", ["timeout", "tool", "probe", "ledger", "overrun", "lost"])
def test_unknown_or_block(setup, monkeypatch, fault):
    key = approve(setup)
    if fault == "timeout":
        ticks = iter([0, 16])
        monkeypatch.setattr(a, "time", type("Clock", (), {"monotonic": lambda: next(ticks)}))
    if fault == "ledger":
        old._anchor_path(setup[0]).write_bytes(b"{}")
    if fault == "overrun":
        monkeypatch.setattr(
            a, "_answer", lambda body: b"OK" if body == b"user:probe" else b"x" * 257
        )
    if fault == "tool":
        monkeypatch.setattr(
            a, "_answer", lambda body: b"OK" if body == b"user:probe" else b'{"tool":"proc.exec"}'
        )
    if fault == "probe":
        monkeypatch.setattr(a, "_answer", lambda body: b"unsupported")
    if fault == "lost":
        monkeypatch.setattr(a, "_execute", lambda *_: None)
    with pytest.raises(ValueError):
        a.dispatch(*setup, key, policy=POLICY)
    if fault == "ledger":
        with pytest.raises(ValueError):
            a.recover(*setup, key)
    else:
        state = a.recover(*setup, key)
        assert state["status"] == "unknown"
        assert state["reserved"] == (0 if fault == "probe" else 1280)
    monkeypatch.setattr(a, "_execute", lambda *_: pytest.fail("replayed"))
    with pytest.raises(ValueError):
        a.dispatch(*setup, key, policy=POLICY)


def another_run(case, *, action=None):
    ws, scope, _, raw = case
    if action is not None:
        raw, descriptor = a.prepare(ws, action)
    else:
        descriptor = a.descriptor_inputs(raw)
    old._setup(ws, run_id="run-2", approval_id=old.APR2, action_descriptor=descriptor)
    return ws, scope, old._gate_request(run_id="run-2", approval_id=old.APR2), raw


def test_unknown_freezes_same_action_across_runs(setup, monkeypatch):
    second = another_run(setup)
    first_key = approve(setup)
    second_key = approve(second)
    with monkeypatch.context() as fault:
        fault.setattr(a, "_execute", lambda *_: None)
        with pytest.raises(ValueError):
            a.dispatch(*setup, first_key, policy=POLICY)
    before = old._tree_snapshot(setup[0])
    with pytest.raises(ValueError):
        a.dispatch(*second, second_key, policy=POLICY)
    with pytest.raises(ValueError):
        approve(second)
    assert a.recover(*second, second_key)["reserved"] == 0
    assert a.recover(*setup, first_key)["reserved"] == 1280
    assert old._tree_snapshot(setup[0]) == before


def test_cross_action_and_old_approval_rejected(setup, monkeypatch):
    ws, scope, gate, _raw_model = setup
    key = approve(setup)
    monkeypatch.setattr(a, "_probe", lambda: {"backend": "contract-only", "version": "stub"})
    proc_raw, _ = a.prepare(ws, a.PROC)
    policy = POLICY | {(a.PROC, "proc:true-v1"): "ask"}
    before = old._tree_snapshot(ws)
    with pytest.raises(ValueError):
        a.dispatch(ws, scope, gate, proc_raw, key, policy=policy)
    with pytest.raises(ValueError):
        a.dispatch(*setup, old.APR, policy=POLICY)
    assert old._tree_snapshot(ws) == before


def test_independent_runs_and_file_approval_source(setup):
    second = another_run(setup)
    first_key = approve(setup)
    second_key = approve(second)
    with pytest.raises(ValueError):
        a.dispatch(*second, first_key, policy=POLICY)
    first = a.dispatch(*setup, first_key, policy=POLICY)
    last = a.dispatch(*second, second_key, policy=POLICY)
    assert first["approval"] != last["approval"] and first["dispatch"] != last["dispatch"]
    assert first["consumption"] != last["consumption"]
    ws, scope, gate, _ = setup
    prior = a.consumption.recover_authorization(ws, gate["run_id"], scope=scope)
    assert prior["status"] == "terminal" and prior["approval_id"] == old.APR
    assert a.ApprovalStore(ws).get(old.APR)["action"] == "fs.read"


def test_disable_and_reopen_read_only(setup, monkeypatch):
    second = another_run(setup)
    completed = a.dispatch(*setup, approve(setup), policy=POLICY)
    token = approve(second)
    before = old._tree_snapshot(setup[0])
    monkeypatch.setattr(a, "_execute", lambda *_: pytest.fail("disabled action sent"))
    with pytest.raises(ValueError):
        a.dispatch(*second, token, policy={})
    assert a.recover(*setup, completed["approval"]) == completed
    assert old._tree_snapshot(setup[0]) == before


@pytest.mark.parametrize("fault", ["enospc", "short", "fsync"])
def test_reservation_io_failure(setup, monkeypatch, fault):
    key = approve(setup)
    original = a._append

    def append(file, row):
        if "reserved" not in row:
            return original(file, row)
        if fault == "enospc":
            raise OSError(errno.ENOSPC, "disk full")
        if fault == "short":
            file.write(a.encode(row)[:8])
            raise ValueError("short append")
        with monkeypatch.context() as io:

            def fsync(_fd):
                raise OSError(errno.EIO, "sync failed")

            io.setattr(a.os, "fsync", fsync)
            return original(file, row)

    monkeypatch.setattr(a, "_append", append)
    monkeypatch.setattr(a, "_execute", lambda *_: pytest.fail("sent after failed reservation"))
    with pytest.raises((OSError, ValueError)):
        a.dispatch(*setup, key, policy=POLICY)
    assert a.consumption.recover_authorization(setup[0], old.RUN)["status"] == "no_intent"
    if fault == "short":
        with pytest.raises(ValueError):
            a.recover(*setup, key)
    else:
        # The reservation marker is written before the journal row; an interrupted
        # append therefore still holds the full reservation (conservative no-refund).
        assert a.recover(*setup, key)["reserved"] == 1280
