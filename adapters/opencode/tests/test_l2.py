"""Required L2 cases: synthetic OpenCode transport, real molt CLI and kernel."""

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from adapters.conformance import claim, write_ledger
from adapters.conformance.model import load_catalog
from adapters.opencode import orchestrator, record
from adapters.opencode.errors import AdapterError
from adapters.opencode.molt_cli import MoltCLI, classify_failure
from adapters.opencode.tests.kernel_env import REPO, Workspace
from adapters.opencode.transport import StubTransport

pytestmark = pytest.mark.integration

_SEED = {"keep.txt": b"original bytes\x00\n", "drop.txt": b"delete me\n"}
_LATER = {**_SEED, "keep.txt": b"later edit\n", "new.txt": b"competing addition\n"}
_DIGESTS = {name: hashlib.sha256(data).hexdigest() for name, data in _SEED.items()}
_STUB = Path(__file__).with_name("stub_opencode.py").resolve()


@pytest.fixture
def workspace():
    ws = Workspace()
    try:
        ws.init()
        yield ws
    finally:
        ws.close()


@pytest.fixture
def seeded(workspace):
    with workspace.serve():
        receipt, status = workspace.seed(_SEED)
        yield workspace, receipt, status


def _cli(ws):
    return MoltCLI(executable=ws.molt_wrapper(), workspace=ws.path)


def _prepare(ws, snapshot, status, *, cli=None, expected=None):
    into = ws.root / "exports"
    into.mkdir(mode=0o700, exist_ok=True)
    return orchestrator.prepare(cli or _cli(ws), snapshot, status["state_id"], "main",
                                status["generation"], status["branches"]["main"], into, expected)


def _prepared(seeded):
    ws, receipt, status = seeded
    return _prepare(ws, receipt["snapshot"], status, expected=_DIGESTS)


def _tree(root):
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*") if path.is_file()}


def _counter(ws):
    return ws.root / "attempt.ingress"


def _count(ws):
    counter = _counter(ws)
    return int(counter.read_text()) if counter.exists() else 0


def _stub(ws, *flags):
    return StubTransport([sys.executable, str(_STUB), *map(str, flags)], _counter(ws), timeout=10)


def _execute(ws, prepared, *flags, rec="record.json", cl="attempt.claim", owner="first-owner"):
    return orchestrator.execute(prepared, ws.root / rec, ws.root / cl, _stub(ws, *flags), owner)


def _adapter_command(*args):
    return [sys.executable, "-m", "adapters.opencode.main", *map(str, args)]


def _adapter_env(env=None):
    inherited = {key: value for key, value in os.environ.items()
                 if key != "MOLT_ADAPTER_CRASH_BEFORE_SEND"}
    return {**inherited, **(env or {})}


def _adapter(*args, env=None):
    return subprocess.run(_adapter_command(*args), cwd=REPO, env=_adapter_env(env), timeout=20,
                          capture_output=True, text=True, check=False)


def _execute_args(ws, snapshot, status, *stub_flags):
    into = ws.root / "exports"
    into.mkdir(mode=0o700, exist_ok=True)
    return (
        "execute", "--molt-bin", ws.molt_wrapper(), "--workspace", ws.path,
        "--snapshot", snapshot, "--state-id", status["state_id"], "--branch", "main",
        "--generation", status["generation"], "--head", status["branches"]["main"],
        "--export-dir", into, "--record", ws.root / "record.json", "--claim", ws.root / "attempt.claim",
        "--transport", json.dumps([sys.executable, str(_STUB), *map(str, stub_flags)]),
        "--owner-token", "cli-owner",
    )


def _execute_cli(ws, snapshot, status, *, env=None):
    return _adapter(*_execute_args(ws, snapshot, status), env=env)


def _code(expected, action, *args, **kwargs):
    with pytest.raises(AdapterError) as error:
        action(*args, **kwargs)
    assert error.value.code == expected
    return error.value


def _wait_marker(path, still_running):
    deadline = time.monotonic() + 8
    while not path.exists():
        assert still_running(), f"operation finished before {path.name}"
        assert time.monotonic() < deadline, f"missing readiness marker: {path}"
        time.sleep(0.01)


def _proposal(ws, receipt, status, *, via_cli=False):
    prepared = _prepare(ws, receipt["snapshot"], status, expected=_DIGESTS)
    data = _execute(ws, prepared)
    assert record.outcome_of(data) == "complete"
    state_dir = ws.root / "adapter-state"
    state_dir.mkdir(mode=0o700)
    stage = ws.root / "stage"
    if via_cli:
        args = ("propose", "--record", ws.root / "record.json", "--stage", stage, "--files-json", '["keep.txt"]')
        missing = _adapter(*args)
        assert missing.returncode == 1 and "invalid arguments" in missing.stderr
        result = _adapter(*args, "--state-dir", state_dir)
        assert result.returncode == 0, result.stderr
        proposal = json.loads(result.stdout)
    else:
        proposal = orchestrator.propose_commit(prepared, data["result"]["result_digest"],
                                               stage, ["keep.txt"], state_dir=state_dir)
    grant = {key: proposal[key] for key in ("authorization_ref", "state_id", "branch", "generation",
                                          "head", "manifest_digest", "state_dir", "write_namespace_id")}
    return proposal, grant


def _recording_cli(ws, *, run_real=True, mask_receipt=False):
    """Log every argv. Optionally stop at the boundary or drop the write response."""
    real = ws.molt_wrapper()
    wrapper = ws.root / "record-molt"
    wrapper.write_text(f'''#!{sys.executable}
import json
import subprocess
import sys
from pathlib import Path

args = sys.argv[1:]
root = Path(__file__).parent
with (root / "argv.jsonl").open("a") as log:
    log.write(json.dumps(args) + "\\n")
if not {run_real!r}:
    sys.exit(0)
result = subprocess.run([{str(real)!r}, *args], capture_output=True, check=False)
if args[3:4] == ["commit-files"]:
    if {mask_receipt!r}:
        if result.returncode == 4:
            diagnostic = "error: connection lost\\n"
            (root / "commit.stderr").write_text(diagnostic)
            sys.stderr.write(diagnostic)
        sys.exit(result.returncode)
    (root / "commit.stderr").write_bytes(result.stderr)
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
sys.exit(result.returncode)
''')
    wrapper.chmod(0o700)
    return MoltCLI(executable=wrapper, workspace=ws.path)


def _calls(ws):
    log = ws.root / "argv.jsonl"
    return [json.loads(line)[3:] for line in log.read_text().splitlines()] if log.exists() else []


def _faulted_commit(ws, cli, proposal, grant):
    marker = ws.root / "head-durable"
    with ThreadPoolExecutor(max_workers=1) as pool:
        with ws.serve({"MOLT_KERNEL_PAUSE_AT": "head.durable",
                       "MOLT_KERNEL_PAUSE_MARKER": str(marker)}) as server:
            job = pool.submit(orchestrator.commit, cli, proposal, grant, state_dir=proposal["state_dir"])
            _wait_marker(marker, job.running)
            assert not job.done()
            server.kill()
        return _code("commit_unknown", job.result, timeout=10)


def _query(cli, starting, request_id):
    grant = {"kind": "query", "state_id": starting["state_id"], "authorization_ref": "query:original",
             "molt_kernel_request_id": request_id}
    assert orchestrator.query_only(cli, request_id, state_id=starting["state_id"], grant=grant) == {
        "molt_kernel_request_id": request_id, "request_status": "committed", "scope": "query_only",
    }
    return grant


def _assert_no_proposal(ws):
    stage = ws.root / "stage"
    result = _adapter("propose", "--record", ws.root / "record.json", "--stage", stage,
                      "--state-dir", ws.root / "adapter-state", "--files-json", '["keep.txt"]')
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["error"] == "result_unavailable"
    assert not stage.exists()


def test_later_workspace_edit__pin_then_move_active(seeded):
    ws, seed, starting = seeded
    original = _prepare(ws, seed["snapshot"], starting, expected=_DIGESTS)
    later = ws.advance(_LATER)
    assert ws.status()["active"] == seed["snapshot"]
    ws.json("switch", "main", "--expect-generation", 2, "--expect-head", later["snapshot"])
    moved = ws.status()
    assert moved["active"] == moved["branches"]["main"] == later["snapshot"]

    pinned = _prepare(ws, seed["snapshot"], moved, expected=_DIGESTS)
    for pin in (original, pinned):
        exported = _tree(Path(pin["export_path"]))
        assert exported == _SEED
        assert pin["digests"] == {name: hashlib.sha256(data).hexdigest()
                                   for name, data in exported.items()} == _DIGESTS
    assert _tree(ws.edits) == _LATER
    assert ws.status() == moved
    assert _count(ws) == 0


def test_missing_snapshot__missing_pin(seeded):
    ws, _, starting = seeded
    missing = "0" * 64
    result = _execute_cli(ws, missing, starting)
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["error"] == "input_unavailable"
    assert not (ws.root / "record.json").exists()
    assert ws.status() == starting
    assert _count(ws) == 0


def test_corrupt_input__corrupt_pin(seeded, monkeypatch):
    ws, receipt, starting = seeded
    cli = _cli(ws)
    real_export = cli.export
    corrupted = b"changed after export\n"

    def corrupt_after_export(snapshot, into):
        exported = real_export(snapshot, into)
        path = Path(exported["tree"]) / "keep.txt"
        assert path.read_bytes() == _SEED["keep.txt"]
        path.chmod(0o600)  # The real CLI publishes read-only exports.
        path.write_bytes(corrupted)
        return exported

    monkeypatch.setattr(cli, "export", corrupt_after_export)
    _code("input_unavailable", _prepare, ws, receipt["snapshot"], starting, cli=cli)
    assert [path.read_bytes() for path in (ws.root / "exports").rglob("keep.txt")] == [corrupted]
    assert _count(ws) == 0
    assert ws.status() == starting


def test_normal_execution__authorized_commit_with_deletion(seeded):
    ws, seed, starting = seeded
    proposal, grant = _proposal(ws, seed, starting)
    assert proposal["deletions"] == ["drop.txt"]
    staged = _tree(Path(proposal["stage"]))
    assert set(staged) == {"keep.txt", "result.json"}
    assert staged["keep.txt"] == _SEED["keep.txt"]
    assert json.loads(staged["result.json"]) == {
        "result_text_digest": hashlib.sha256(b"synthetic fixture result").hexdigest(),
    }
    receipt = orchestrator.commit(_cli(ws), proposal, grant, state_dir=proposal["state_dir"])
    assert receipt["changed"] is True
    snapshot = receipt["molt_snapshot_id"]
    after = ws.status()
    assert receipt["generation"] == after["generation"] == starting["generation"] + 1
    assert after["branches"]["main"] == snapshot != seed["snapshot"]
    assert after["active"] == starting["active"]
    assert ws.request_status(receipt["molt_kernel_request_id"]) == {
        "status": "committed", "result": after["current"],
    }
    event = receipt["audit_event"]
    assert event == after["last_event"]
    audit = ws.json("audit", event)["evidence"]
    assert audit["base"] == starting["current"]
    assert audit["previous_head"] == seed["snapshot"]
    assert audit["to"] == snapshot
    assert audit["activate"] is False and audit["active_after"] == starting["active"]
    assert _tree(Path(ws.export(snapshot, ws.root / "verified")["tree"])) == staged


def test_commit_conflict__original_guards_rejected(seeded):
    ws, seed, starting = seeded
    proposal, grant = _proposal(ws, seed, starting)
    competing = ws.advance(_LATER)
    after_competitor = ws.status()
    history = ws.history()
    assert after_competitor["generation"] == starting["generation"] + 1
    assert after_competitor["branches"]["main"] == competing["snapshot"] != seed["snapshot"]
    baseline = (ws.manifest.read_bytes(), _tree(ws.edits), _tree(Path(proposal["stage"])))
    assert baseline[1] == _LATER

    error = _code("commit_conflict", orchestrator.commit, _recording_cli(ws), proposal, grant,
              state_dir=proposal["state_dir"])
    assert error.facts == {"returncode": 3, "diagnostic": "stale generation"}
    [write] = [args for args in _calls(ws) if args[0] == "commit-files"]
    assert write[write.index("--expect-generation") + 1] == str(starting["generation"])
    assert write[write.index("--expect-head") + 1] == seed["snapshot"]
    assert ws.status() == after_competitor and ws.history() == history
    assert (ws.manifest.read_bytes(), _tree(ws.edits), _tree(Path(proposal["stage"]))) == baseline


def test_normal_execution__no_grant(seeded):
    ws, receipt, starting = seeded
    proposal, _ = _proposal(ws, receipt, starting)
    _code("commit_not_authorized", orchestrator.commit, _recording_cli(ws, run_real=False), proposal, None,
              state_dir=proposal["state_dir"])
    assert _calls(ws) == []
    assert ws.status() == starting


def test_normal_execution__mismatched_grant(seeded):
    ws, receipt, starting = seeded
    proposal, grant = _proposal(ws, receipt, starting)
    cli = _recording_cli(ws, run_real=False)
    mismatches = {"authorization_ref": "different-approval", "state_id": "different-state",
                  "branch": "different-branch", "generation": starting["generation"] + 1,
                  "head": "different-head", "manifest_digest": "0" * 64}
    for key, value in mismatches.items():
        _code("commit_not_authorized", orchestrator.commit, cli, proposal, {**grant, key: value},
              state_dir=proposal["state_dir"])
    assert _calls(ws) == []
    assert ws.status() == starting


def test_normal_execution__staged_bytes_changed_after_approval(seeded):
    ws, receipt, starting = seeded
    proposal, grant = _proposal(ws, receipt, starting)
    path = Path(proposal["stage"]) / "result.json"
    tampered = b'{"tampered": true}\n'
    path.write_bytes(tampered)
    _code("commit_not_authorized", orchestrator.commit, _recording_cli(ws, run_real=False), proposal, grant,
              state_dir=proposal["state_dir"])
    assert _calls(ws) == []
    assert path.read_bytes() == tampered
    assert ws.status() == starting


def test_repeated_adapter_invocation__sequential_repeat(seeded):
    ws, _, starting = seeded
    prepared = _prepared(seeded)
    assert record.outcome_of(_execute(ws, prepared)) == "complete"
    assert _count(ws) == 1
    original = (ws.root / "record.json").read_bytes()
    _code("dispatch_unknown", _execute, ws, prepared)
    assert (ws.root / "record.json").read_bytes() == original
    assert _count(ws) == 1
    assert ws.status() == starting


def test_repeated_adapter_invocation__concurrent_repeat(seeded):
    ws, _, _ = seeded
    prepared = _prepared(seeded)
    gate = ws.root / "gate"
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(_execute, ws, prepared, "--gate", gate)
        try:
            _wait_marker(ws.root / "gate.ready", first.running)
            assert not first.done()
            assert record.load(ws.root / "record.json")["dispatch"]["state"] == "intent"
            assert claim.load(ws.root / "attempt.claim")["owner_token"] == "first-owner"
            # Use a different record path so B must contend for the same claim.
            denied = _code("dispatch_unknown", _execute, ws, prepared, rec="contender.json", owner="second-owner")
            assert denied.detail == "claim held"
            assert not (ws.root / "contender.json").exists()
            assert _count(ws) == 0
        finally:
            gate.touch()
        assert record.outcome_of(first.result(timeout=10)) == "complete"
    assert _count(ws) == 1


def test_repeated_adapter_invocation__crash_before_send(seeded):
    ws, receipt, starting = seeded
    args = (ws, receipt["snapshot"], starting)
    crashed = _execute_cli(*args, env={"MOLT_ADAPTER_CRASH_BEFORE_SEND": "1"})
    assert crashed.returncode == 9, crashed.stderr
    assert record.load(ws.root / "record.json")["dispatch"]["state"] == "intent"
    assert claim.load(ws.root / "attempt.claim")["state"] == "intent"
    assert _count(ws) == 0
    rerun = _execute_cli(*args)
    assert rerun.returncode == 1, rerun.stderr
    assert json.loads(rerun.stdout)["error"] == "dispatch_unknown"
    # A fresh record path also loses to the spent claim.
    denied = _code("dispatch_unknown", _execute, ws, _prepared(seeded), rec="fresh.json", owner="restart")
    assert denied.detail == "claim held"
    assert _count(ws) == 0


def test_repeated_adapter_invocation__crash_after_send_before_id(seeded):
    ws, receipt, starting = seeded
    gate = ws.root / "response"
    args = (ws, receipt["snapshot"], starting)
    cmd = _adapter_command(*_execute_args(*args, "--hold-response", gate))
    with subprocess.Popen(cmd, cwd=REPO, env=_adapter_env(),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as owner:
        try:
            _wait_marker(ws.root / "response.ready", lambda: owner.poll() is None)
            assert owner.poll() is None
            assert _count(ws) == 1
            owner.kill()
            assert owner.wait(timeout=5) == -signal.SIGKILL
        finally:
            if owner.poll() is None:
                owner.kill()
                owner.wait(timeout=5)
            gate.touch()  # Let the orphaned stub observe the closed pipes and exit.

    original = record.load(ws.root / "record.json")
    assert original["dispatch"]["state"] == "sent_unknown"
    assert original["opencode_user_item_id"] is None
    assert claim.load(ws.root / "attempt.claim")["state"] == "intent"
    assert _count(ws) == 1
    rerun = _execute_cli(*args)
    assert rerun.returncode == 1, rerun.stderr
    assert json.loads(rerun.stdout)["error"] == "dispatch_unknown"
    assert record.load(ws.root / "record.json") == original
    assert _count(ws) == 1


def _crash_intent(seeded):
    ws, receipt, starting = seeded
    run = _execute_cli(ws, receipt["snapshot"], starting, env={"MOLT_ADAPTER_CRASH_BEFORE_SEND": "1"})
    assert run.returncode == 9, run.stderr
    data = record.load(ws.root / "record.json")
    assert data["dispatch"]["state"] == "intent"
    return ws, data["input"]["prepared"]


def test_adapter_restart__missing_record(seeded):
    ws, prepared = _crash_intent(seeded)
    path = ws.root / "record.json"
    path.unlink()
    error = _code("record_invalid", _execute, ws, prepared, owner="restart")
    assert error.detail == "missing"
    assert not path.exists()
    assert _count(ws) == 0


def test_adapter_restart__corrupt_record(seeded):
    ws, prepared = _crash_intent(seeded)
    path = ws.root / "record.json"
    path.write_bytes(b'{"dispatch":')
    error = _code("record_invalid", _execute, ws, prepared, owner="restart")
    assert error.detail == "unreadable or corrupt"
    assert path.read_bytes() == b'{"dispatch":'
    assert _count(ws) == 0


def test_dispatch_rejected__fresh_id_bypass_denied(seeded):
    ws, _, _ = seeded
    prepared = _prepared(seeded)
    _code("dispatch_not_sent", _execute, ws, prepared, "--reject")
    original = record.load(ws.root / "record.json")
    assert original["dispatch"]["state"] == "not_sent"
    assert claim.load(ws.root / "attempt.claim")["state"] == "intent"
    assert _count(ws) == 0
    changed = {**original, "adapter_record_id": "new-record-id", "caller_correlation_ref": "new-ref"}
    record.write(ws.root / "different.json", changed)
    _code("dispatch_unknown", _execute, ws, prepared, rec="different.json", cl="different.claim", owner="new-owner")
    # A nonexistent record and a fresh claim filename in the same directory
    # still cannot bypass the fixed pin claim.
    denied = _code("dispatch_unknown", _execute, ws, prepared, rec="new.json", cl="different.claim", owner="new-owner")
    assert denied.detail == "claim held"
    assert not (ws.root / "new.json").exists()
    assert not (ws.root / "different.claim").exists()
    assert _count(ws) == 0


def test_lost_response__harness_accepted_response_dropped(seeded):
    ws, _, starting = seeded
    prepared = _prepared(seeded)
    _code("dispatch_unknown", _execute, ws, prepared, "--drop-response")
    assert orchestrator.inspect(ws.root / "record.json")["outcome"] == "dispatch_unknown"
    assert _count(ws) == 1
    _assert_no_proposal(ws)
    _code("dispatch_unknown", _execute, ws, prepared)
    assert _count(ws) == 1
    assert ws.status() == starting


def test_lost_response__local_fault_attributable_id(workspace):
    ws = workspace
    with ws.serve():
        receipt, starting = ws.seed(_SEED)
        proposal, grant = _proposal(ws, receipt, starting)
        history = ws.history()
    cli = _recording_cli(ws)
    error = _faulted_commit(ws, cli, proposal, grant)
    stderr = (ws.root / "commit.stderr").read_text()
    code, request_id = classify_failure(4, stderr)
    assert code == "commit_unknown" and request_id and request_id != receipt["request_id"]
    assert stderr == f"error: request {request_id} needs recovery\n"
    assert error.facts == {"returncode": 4, "molt_kernel_request_id": request_id}
    pending = f"error: pending request {request_id}; query request-status or run recover\n"
    assert classify_failure(4, pending) == ("commit_unknown", request_id)
    assert classify_failure(4, f"error: connection lost\n{stderr}") == ("commit_unknown", None)
    assert classify_failure(3, stderr) == ("commit_conflict", None)

    before_query = _calls(ws)
    assert [args[0] for args in before_query] == ["status", "show", "commit-files"]
    with ws.serve():
        _query(cli, starting, request_id)
        after = ws.status()
        assert ws.request_status(request_id) == {"status": "committed", "result": after["current"]}
        assert after["active"] == starting["active"]
        assert after["generation"] == starting["generation"] + 1
        assert ws.history()[:-1] == history
        assert len(ws.history()) == len(history) + 1
    assert _calls(ws)[len(before_query):] == [["status"], ["request-status", "--", request_id]]


def test_lost_response__local_receipt_lost_no_attributable_id(workspace):
    ws = workspace
    with ws.serve():
        receipt, starting = ws.seed(_SEED)
        history = ws.history()
        proposal, grant = _proposal(ws, receipt, starting, via_cli=True)
        state_dir = Path(proposal["state_dir"])
        stage = Path(proposal["stage"])
        proposal_path, grant_path = ws.root / "proposal.json", ws.root / "grant.json"
        proposal_path.write_text(json.dumps(proposal))
        grant_path.write_text(json.dumps(grant))
        cli = _recording_cli(ws, mask_receipt=True)

        def commit_args():
            return ("commit", "--molt-bin", cli.executable, "--workspace", ws.path,
                    "--proposal", proposal_path, "--grant", grant_path, "--stage", stage,
                    "--state-dir", state_dir)

        def deny_commit():
            result = _adapter(*commit_args())
            assert result.returncode == 1, result.stderr
            assert json.loads(result.stdout) == {"error": "commit_not_authorized", "facts": {}}
            return result

        # Missing flags are rejected by the parser before fetching any proposal inputs.
        missing = _adapter(*commit_args()[:-2])
        assert missing.returncode == 1 and "invalid arguments" in missing.stderr
        writes = state_dir / "writes"
        parked = writes.rename(state_dir / "parked")
        deny_commit()
        assert not writes.exists()
        parked.rename(writes)
        writes.chmod(0o500)
        deny_commit()
        assert writes.stat().st_mode & 0o777 == 0o500
        writes.chmod(0o700)
        assert _calls(ws) == []
        assert set(writes.iterdir()) == {writes / ".namespace.claim"}
        assert ws.status() == starting and ws.history() == history

    marker = ws.root / "head-durable"
    with ws.serve({"MOLT_KERNEL_PAUSE_AT": "head.durable",
                   "MOLT_KERNEL_PAUSE_MARKER": str(marker)}) as server:
        with subprocess.Popen(_adapter_command(*commit_args()), cwd=REPO, env=_adapter_env(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as owner:
            try:
                _wait_marker(marker, lambda: owner.poll() is None)
                assert owner.poll() is None
                server.kill()
                out, err = owner.communicate(timeout=10)
            finally:
                if owner.poll() is None:
                    owner.kill()
                    owner.wait(timeout=5)
    assert owner.returncode == 1, err
    assert json.loads(out) == {"error": "commit_unknown", "facts": {"returncode": 4}}
    stderr = (ws.root / "commit.stderr").read_text()
    assert stderr == "error: connection lost\n"
    assert classify_failure(4, stderr) == ("commit_unknown", None)
    before_retry = _calls(ws)
    assert [args[0] for args in before_retry] == ["status", "show", "commit-files"]
    assert "--activate" not in before_retry[-1]
    with ws.serve():
        # The real write is durable. The masked receipt supplies no attributable ID.
        after = ws.status()
        after_history = ws.history()
        assert after["generation"] == starting["generation"] + 1
        assert after["active"] == starting["active"]
        assert after["pending_request"] is not None
        assert "spent" in deny_commit().stderr
        assert [args[0] for args in _calls(ws)[len(before_retry):]] == ["status", "show"]

        archive = ws.root / "relocated"
        archive.mkdir(mode=0o700)
        proposal_path = proposal_path.rename(archive / "moved-proposal.json")
        grant_path = grant_path.rename(archive / "moved-grant.json")
        (ws.root / "record.json").rename(archive / "renamed-record.json")
        assert "spent" in deny_commit().stderr

        staged = _tree(stage)
        stage = stage.rename(archive / "stage")
        # Keep the original grant and digest. Only the proposal's stage field changes.
        proposal_path.write_text(json.dumps({**proposal, "stage": str(stage)}))
        assert _tree(stage) == staged and json.loads(grant_path.read_text()) == grant
        assert "spent" in deny_commit().stderr

        state_dir.rename(archive / "retired-state")
        state_dir.mkdir(mode=0o700)
        with write_ledger.prepare_namespace(state_dir) as fresh:
            assert fresh.namespace_id != proposal["write_namespace_id"]
        before_replacement_retry = _calls(ws)
        deny_commit()
        assert _calls(ws) == before_replacement_retry
        assert set((state_dir / "writes").iterdir()) == {state_dir / "writes" / ".namespace.claim"}
        assert ws.status() == after and ws.history() == after_history
        assert ws.status()["pending_request"] == after["pending_request"]
    assert [args for args in _calls(ws) if args[0] == "commit-files"] == [before_retry[-1]]
    assert [args[0] for args in _calls(ws)[len(before_retry):]] == ["status", "show"] * 3


def test_lost_response__known_id_parameters_missing(seeded):
    ws, receipt, starting = seeded
    cli = _recording_cli(ws)
    request_id = receipt["request_id"]  # Public receipt is the caller's independent attribution.
    grant = _query(cli, starting, request_id)
    _code("commit_not_authorized", orchestrator.commit, cli, None, grant, state_dir=ws.root / "adapter-state")
    _code("commit_not_authorized", orchestrator.commit, cli, None, grant, state_dir=ws.root / "adapter-state", allow_replay=True)
    _code("commit_not_authorized", cli.commit_files, ws.edits, ws.manifest, "main", 1,
          receipt["snapshot"], allow_replay=True)
    assert _calls(ws) == [["status"], ["request-status", "--", request_id]]
    assert ws.status() == starting


def test_result_unavailable__harness_completed_result_unavailable(seeded):
    ws, _, starting = seeded
    prepared = _prepared(seeded)
    _code("result_unavailable", _execute, ws, prepared, "--result-missing")
    result = orchestrator.inspect(ws.root / "record.json")
    assert result["outcome"] == "result_unavailable"
    assert result["facts"]["dispatch"]["state"] == "accepted"
    assert result["facts"]["result"] == {"terminal": "completed"}
    assert result["facts"]["opencode_assistant_result_id"] is None
    _assert_no_proposal(ws)
    _code("dispatch_unknown", _execute, ws, prepared)
    assert _count(ws) == 1
    assert ws.status() == starting


def test_l2_manifest(request):
    expected = {case["case_id"] for case in load_catalog()["l2_cases"]
                if case["layer"] == "L2" and case["required"]}
    # Collect this module so the check also works when selected on its own.
    actual = [item.nodeid.rsplit("::", 1)[-1].removeprefix("test_").replace("__", ".")
              for item in request.node.parent.collect() if item.name != "test_l2_manifest"]
    assert len(actual) == len(expected) == 20
    assert set(actual) == expected
