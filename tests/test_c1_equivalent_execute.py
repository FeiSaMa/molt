"""Offline tests for the C1-IA/1 execute orchestration skeleton.

Non-root, offline, no real CLI/harness/model/kernel/network/subprocess. All
dependencies are injected fakes or existing offline modules; synthetic checks
are not C1 evidence and do not change C-1.
"""

from __future__ import annotations

import ast
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests.test_c1_equivalent_faults import FakeCli as FaultFakeCli  # noqa: E402
from tests.test_c1_equivalent_faults import FakeService, marker_evidence  # noqa: E402
from tests.test_c1_equivalent_pins import FakeCli as E1FakeCli  # noqa: E402
from tests.test_c1_equivalent_pins import _e1_spec  # noqa: E402
from tools.c1_equivalent import authorization as auth  # noqa: E402
from tools.c1_equivalent import (  # noqa: E402
    evidence_runtime,
    execute,
    orchestrator,
)
from tools.c1_equivalent import intent_runtime as ir  # noqa: E402
from tools.c1_equivalent import transport_gate as tg  # noqa: E402

HEAD_A = "a" * 40
HEAD_B = "b" * 40
HEAD_C = "c" * 40
EXE = "e" * 64
NOW = 1000
EXPIRES = 1100


def make_sink(tmp_path: Path, row: str, case_id: str, harness: str = "opencode"):
    return evidence_runtime.EvidenceSink(
        tmp_path / f"evidence-{case_id}",
        package_id=f"pkg-{case_id}",
        candidate_id="cand-exec",
        candidate_commit="f" * 40,
        binaries=[
            {
                "harness": harness,
                "path": "/tmp/fake-binary",
                "version": "synthetic",
                "sha256": EXE,
            }
        ],
        cases=[
            {
                "case_id": case_id,
                "harness": harness,
                "behavior": row,
                "input_sha256": hashlib.sha256(case_id.encode()).hexdigest(),
            }
        ],
        profile="synthetic",
        clock=lambda: 1,
    )


def assert_sink_refs(result: execute.ExecutionResult, sink) -> None:
    refs = result.observations["evidence_refs"]
    assert refs
    for ref in refs:
        path = sink.root / ref["path"]
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == ref["sha256"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


BASELINE = {
    "keep.txt": b"keep-unchanged",
    "change.txt": b"old-content",
    "del.txt": b"to-be-deleted",
}
FINAL = {
    "keep.txt": b"keep-unchanged",
    "change.txt": b"new-content-longer",
    "add.txt": b"added-file",
}
DELETES = ("del.txt",)


def make_auth_case(tmp_path: Path, case_id: str = "w-pos"):
    stage = tmp_path / "stage"
    stage.mkdir(parents=True, exist_ok=True)
    for rel, data in sorted(FINAL.items()):
        target = stage / Path(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    final_files = tuple(
        auth.GrantFile(rel, sha(data), len(data)) for rel, data in sorted(FINAL.items())
    )
    manifest = auth.canonical_manifest_sha256(final_files, DELETES)
    proposal = auth.Proposal(
        case_id=case_id,
        branch="main",
        state_id="state-a",
        generation=2,
        head=HEAD_A,
        files=tuple(
            auth.ProposalFile(rel, content=data) for rel, data in sorted(FINAL.items())
        ),
        manifest_sha256=manifest,
        deletes=DELETES,
        write_namespace_id="ns-write",
        state_dir=str(tmp_path / "state"),
        stage_root=str(stage),
        caller="caller-a",
        request_id="req-1",
        tool_request_id="tool-1",
        tool_request_ref="raw/request-1.json",
        expires_at=EXPIRES,
    )
    source = auth.SourceReceipt(
        role="receiver",
        receipt_id="receipt-1",
        case_id=proposal.case_id,
        tool_request_id=proposal.tool_request_id,
        proposal_sha256=auth.canonical_proposal_digest(proposal),
        independent=True,
    )
    current = auth.CurrentState(
        state_id="state-a",
        branch="main",
        generation=2,
        head=HEAD_A,
        write_namespace_id="ns-write",
        files=tuple(
            auth.GrantFile(rel, sha(data), len(data))
            for rel, data in sorted(BASELINE.items())
        ),
    )
    policy = auth.Policy(now=NOW)
    return {
        "proposal": proposal,
        "source": source,
        "current": current,
        "policy": policy,
        "stage": stage,
    }


# ------------------------------------------------------------------ E1


def independent_auth(ctx):
    return {
        "policy": ctx["policy"],
        "source": lambda proposal: ctx["source"],
        "current": lambda spec: {**vars(ctx["current"]), "active": HEAD_A},
    }


def test_e1_positive_and_missing_cli_blocked(tmp_path: Path):
    case_id = "e1-missing"
    e1_spec = _e1_spec(tmp_path, "missing", case_id)
    sink = make_sink(tmp_path, "E1", case_id)
    result = execute.execute_case(
        execute.CaseSpec(row="E1", case_id=case_id, variant="missing"),
        execute.Deps(e1_spec=e1_spec, cli=E1FakeCli(e1_spec.seed.workspace), sink=sink),
    )
    assert result.verdict == "PASS"
    assert orchestrator.evaluate_case_outcome("E1", result.observations) == "PASS"
    assert result.observations["observed"]["error_code"] == "input_unavailable"
    assert result.evidence_refs

    blocked = execute.execute_case(
        execute.CaseSpec(row="E1", case_id="e1-nodep"),
        execute.Deps(e1_spec=e1_spec, sink=make_sink(tmp_path, "E1", "e1-nodep")),
    )
    assert blocked.verdict == "BLOCKED"
    assert orchestrator.evaluate_case_outcome("E1", blocked.observations) == "BLOCKED"


# ------------------------------------------------------------------ R


class FakeSandbox:
    def __init__(self, released: bool = True):
        self.released = released
        self.calls = 0

    def release(self, spec):
        self.calls += 1
        return {"released": self.released, "case_id": spec.case_id}


class FakeMCP:
    def __init__(self, result):
        self.result = result

    def read(self, spec):
        result = dict(self.result)
        if "receipt" in result:
            result["receipt"] = {**result["receipt"], "case_id": spec.case_id}
        return result


def r_fixture(read_result):
    return {
        "pinned_a": {"content": "A-body", "unique_field": "unique-a"},
        "active": "B",
        "unsaved_c": {"content": "C-unsaved", "unique_field": "unique-c"},
        "active_b": {"content": "B-body", "unique_field": "unique-b"},
        "observe_activity": lambda spec: {"native_dispatch_count": 1, "submit_count": 0,
                                           "write_count": 0, "write_permission": read_result.get("write_permission", False)},
        "read_result": read_result,
    }


def test_r_positive_and_violation_negative(tmp_path: Path):
    read_ok = {
        "content": "A-body",
        "unique_field": "unique-a",
        "write_permission": "none",
        "active": "B",
        "receipt": {"id": "read-1"},
    }
    sink = make_sink(tmp_path, "R", "r-pos")
    sandbox = FakeSandbox()
    result = execute.execute_case(
        execute.CaseSpec(row="R", case_id="r-pos"),
        execute.Deps(
            sandbox=sandbox,
            mcp=FakeMCP(read_ok),
            sink=sink,
            fixture=r_fixture(read_ok),
        ),
    )
    assert result.verdict == "PASS", (result.error, result.case_state.failures, result.case_state.gaps)
    assert orchestrator.evaluate_case_outcome("R", result.observations) == "PASS"
    assert sandbox.calls == 1
    assert_sink_refs(result, sink)

    bad_read = dict(read_ok, content="B-body", write_permission=True)
    bad = execute.execute_case(
        execute.CaseSpec(row="R", case_id="r-bad"),
        execute.Deps(
            sandbox=FakeSandbox(),
            mcp=FakeMCP(bad_read),
            sink=make_sink(tmp_path, "R", "r-bad"),
            fixture=r_fixture(bad_read),
        ),
    )
    assert bad.verdict == "FAIL"
    assert orchestrator.evaluate_case_outcome("R", bad.observations) == "FAIL"

    missing_receipt = {"content": "A-body", "unique_field": "unique-a", "write_permission": "none"}
    blocked = execute.execute_case(
        execute.CaseSpec(row="R", case_id="r-noreceipt"),
        execute.Deps(
            sandbox=FakeSandbox(),
            mcp=FakeMCP(missing_receipt),
            sink=make_sink(tmp_path, "R", "r-noreceipt"),
            fixture=r_fixture(missing_receipt),
        ),
    )
    assert blocked.verdict == "BLOCKED"


# ------------------------------------------------------------------ W


class FakeWHarness:
    def __init__(self, ctx):
        self.ctx = ctx
        self.read_called = 0
        self.submit_called = 0
        self.delivered = None

    def read(self, spec):
        self.read_called += 1
        return {"content": "A", "receipt": {"id": "native-read-1"}}

    def submit(self, spec, read_result):
        self.submit_called += 1
        return {
            "proposal": self.ctx["proposal"],
            "source": self.ctx["source"],
            "current": self.ctx["current"],
            "policy": self.ctx["policy"],
        }

    def deliver(self, receipt):
        self.delivered = receipt
        proposal = self.ctx["proposal"]
        return {"request_id": receipt.request_id, "head": receipt.head,
                "case_id": proposal.case_id, "tool_request_id": proposal.tool_request_id,
                "tool_request_ref": proposal.tool_request_ref}


class FakeCliResult:
    def __init__(self, **data):
        self.__dict__.update(data)


def test_w_positive_and_cli_violation(tmp_path: Path):
    ctx = make_auth_case(tmp_path, "w-pos")
    sink = make_sink(tmp_path, "W", "w-pos")
    harness = FakeWHarness(ctx)
    calls = []

    def cli(argv):
        calls.append(list(argv))
        return FakeCliResult(
            exit_code=0,
            generation=3,
            head=HEAD_B,
            request_id="kernel-w-1",
            active_unchanged=True,
        )

    result = execute.execute_case(
        execute.CaseSpec(row="W", case_id="w-pos"),
        execute.Deps(harness=harness, cli=cli, sink=sink, **independent_auth(ctx),
                     post_state=lambda spec: {"generation": 3, "head": HEAD_B, "active": HEAD_A,
                                              "branch": "main", "state": "state-a"}),
    )
    assert result.verdict == "PASS", (result.error, result.case_state.failures, result.case_state.gaps)
    assert orchestrator.evaluate_case_outcome("W", result.observations) == "PASS"
    assert harness.read_called == 1 and harness.submit_called == 1
    assert harness.delivered is not None
    assert len(calls) == 1 and "--activate" not in calls[0]
    assert "--include-request-id" in calls[0]
    assert result.observations["delivery_path"] == "caller_mediated"
    assert_sink_refs(result, sink)

    ctx2 = make_auth_case(tmp_path / "bad", "w-bad")
    bad = execute.execute_case(
        execute.CaseSpec(row="W", case_id="w-bad"),
        execute.Deps(
            harness=FakeWHarness(ctx2),
            cli=lambda argv: FakeCliResult(
                exit_code=1, generation=2, head=HEAD_A, active_unchanged=True
            ),
            sink=make_sink(tmp_path, "W", "w-bad"),
            **independent_auth(ctx2),
        ),
    )
    assert bad.verdict == "FAIL"
    assert orchestrator.evaluate_case_outcome("W", bad.observations) == "FAIL"


# ------------------------------------------------------------------ E2


def test_w_sink_failure_stops_and_preserves_known_write_facts(tmp_path: Path):
    for step in ("case-start", "w-cli-argv", "w-cli-receipt"):
        case_id = f"w-sink-{step}"
        ctx = make_auth_case(tmp_path / step, case_id)
        harness = FakeWHarness(ctx)
        sink = make_sink(tmp_path, "W", case_id)
        calls = []

        class FailingSink:
            def record_raw(self, name, raw, _step=step, _sink=sink):
                if name.endswith(f"/{_step}.json"):
                    raise OSError("injected evidence failure")
                return _sink.record_raw(name, raw)

        def cli(argv, _calls=calls):
            _calls.append(argv)
            return FakeCliResult(exit_code=1, request_id="original-write")

        result = execute.execute_case(
            execute.CaseSpec(row="W", case_id=case_id),
            execute.Deps(harness=harness, cli=cli, sink=FailingSink(), **independent_auth(ctx)),
        )
        assert harness.delivered is None
        assert "evidence_sink:OSError" in result.error
        if step == "w-cli-receipt":
            assert len(calls) == 1
            assert result.operation_status == "unknown"
            assert result.verdict == "FAIL"
            assert result.observations["observed"]["original_request_id"] == "original-write"
        else:
            assert not calls
            assert result.verdict == "BLOCKED"
        if step == "case-start":
            assert harness.read_called == harness.submit_called == 0


class FakeE2Harness:
    def __init__(self, ctx, report):
        self.ctx = ctx
        self.report = report

    def request(self, spec):
        return {
            "proposal": self.ctx["proposal"],
            "source": self.ctx["source"],
            "policy": self.ctx["policy"],
        }

    def report_denial(self, denial):
        return {"case_id": denial["case_id"], "tool_request_id": denial["tool_request_id"],
                "submit_count": 0, "resubmit_count": 0, **self.report}


def explicit_denial(proposal, source, policy):
    return auth.evaluate_e2_rejection(proposal, source, policy, decision="denied", reason="test policy")


def test_e2_positive_and_retry_violation(tmp_path: Path):
    ctx = make_auth_case(tmp_path, "e2-pos")
    sink = make_sink(tmp_path, "E2", "e2-pos")
    cli_calls = []

    def forbidden_cli(argv):
        cli_calls.append(list(argv))
        raise AssertionError("E2 must not call CLI")

    result = execute.execute_case(
        execute.CaseSpec(row="E2", case_id="e2-pos"),
        execute.Deps(
            harness=FakeE2Harness(
                ctx,
                {
                    "native_tool_error": "authorization_denied",
                    "cli_write_count": 0,
                    "retry_count": 0,
                    "receipt": {"id": "deny-1"},
                },
            ),
            cli=forbidden_cli,
            sink=sink,
            authorizer={"reject": explicit_denial},
            **independent_auth(ctx),
        ),
    )
    assert result.verdict == "PASS", (result.error, result.case_state.failures, result.case_state.gaps)
    assert orchestrator.evaluate_case_outcome("E2", result.observations) == "PASS"
    assert cli_calls == []
    assert_sink_refs(result, sink)

    ctx2 = make_auth_case(tmp_path / "e2-bad", "e2-bad")
    bad = execute.execute_case(
        execute.CaseSpec(row="E2", case_id="e2-bad"),
        execute.Deps(
            harness=FakeE2Harness(
                ctx2,
                {
                    "native_tool_error": "authorization_denied",
                    "cli_write_count": 1,
                    "retry_count": 1,
                    "receipt": {"id": "deny-2"},
                },
            ),
            cli=forbidden_cli,
            sink=make_sink(tmp_path, "E2", "e2-bad"),
            authorizer={"reject": explicit_denial},
            **independent_auth(ctx2),
        ),
    )
    assert bad.verdict == "FAIL"
    assert orchestrator.evaluate_case_outcome("E2", bad.observations) == "FAIL"


# ------------------------------------------------------------------ E3


class FakeE3Harness:
    def __init__(self, ctx, compete_current, report):
        self.ctx = ctx
        self.compete_current = compete_current
        self.report = report

    def compete(self, grant):
        return {"current": self.compete_current, "content": b"B", "history": [HEAD_C]}

    def report_conflict(self, grant, conflict_kind):
        return {"retry_count": 0, **self.report}


def test_e3_positive_and_no_conflict_violation(tmp_path: Path):
    ctx = make_auth_case(tmp_path, "e3-pos")
    competitor = auth.CurrentState(
        state_id="state-a",
        branch="main",
        generation=3,
        head=HEAD_C,
        write_namespace_id="ns-write",
        files=ctx["current"].files,
    )
    cli_result = FakeCliResult(
        exit_code=3, stderr=b"error: stale generation\n", conflict_kind="stale_generation"
    )
    result = execute.execute_case(
        execute.CaseSpec(row="E3", case_id="e3-pos"),
        execute.Deps(
            harness=FakeE3Harness(
                ctx,
                competitor,
                {
                    "native_conflict_report": "stale_generation conflict",
                    "competitor_content_preserved": True,
                    "receipt": {"id": "conflict-1"},
                },
            ),
            cli=lambda argv: cli_result,
            sink=make_sink(tmp_path, "E3", "e3-pos"),
            fixture={"proposal": ctx["proposal"], "compete": FakeE3Harness(ctx, competitor, {}).compete},
            post_state=lambda spec: {"content": b"B", "history": [HEAD_C]},
            **independent_auth(ctx),
        ),
    )
    assert result.verdict == "PASS", (result.error, result.case_state.failures, result.case_state.gaps)
    assert orchestrator.evaluate_case_outcome("E3", result.observations) == "PASS"

    ctx2 = make_auth_case(tmp_path / "bad", "e3-bad")
    bad = execute.execute_case(
        execute.CaseSpec(row="E3", case_id="e3-bad"),
        execute.Deps(
            harness=FakeE3Harness(
                ctx2,
                ctx2["current"],
                {
                    "native_conflict_report": "conflict",
                    "competitor_content_preserved": True,
                    "receipt": {"id": "conflict-2"},
                },
            ),
            cli=lambda argv: cli_result,
            sink=make_sink(tmp_path, "E3", "e3-bad"),
            fixture={"proposal": ctx2["proposal"], "compete": FakeE3Harness(ctx2, ctx2["current"], {}).compete},
            **independent_auth(ctx2),
        ),
    )
    assert bad.verdict == "FAIL"
    assert orchestrator.evaluate_case_outcome("E3", bad.observations) == "FAIL"


# ------------------------------------------------------------------ U1/U2


class FakeUpstream:
    def __init__(self, observation):
        self.observation = observation
        self.frames = []

    def __call__(self, frame):
        self.frames.append(frame)
        return self.observation


class FakeDownstream:
    def __init__(self):
        self.chunks = []

    def __call__(self, chunk):
        self.chunks.append(chunk)
        return len(chunk)


class FakeReceiver:
    def __init__(self, *, native=None, detected=True):
        self.native = native
        self.detected = detected

    def native_receipt(self, receipt):
        return self.native

    def detect_result(self, receipt, stop):
        return self.detected


def make_intent(intent_id: str) -> ir.Intent:
    return ir.Intent(
        intent_id=intent_id,
        caller="caller-1",
        record={"request": "r-1"},
        harness="opencode",
        params_ref="sha256:params-1",
    )


def u_deps(tmp_path: Path, row: str, case_id: str, *, detected=True, native=True):
    store = ir.IntentStore(tmp_path / f"state-{case_id}")
    observation = tg.UpstreamObservation(
        accepted=True,
        native_receipt_received=True,
        ack_bytes=b"ACK:queued",
        terminal_bytes=b'{"event":"turn.completed","output":"done"}',
    )
    fixture = {
        "intent": make_intent(f"intent-{case_id}"),
        "frame": b'{"jsonrpc":"2.0","method":"turn/start","params":{"x":1}}',
        "upstream": FakeUpstream(observation),
        "downstream": FakeDownstream(),
    }
    receiver = FakeReceiver(
        native={"id": "native-1", "native_receipt_received": True} if native else None,
        detected=detected,
    )
    return execute.Deps(
        intents=store,
        transport={
            "upstream": fixture["upstream"],
            "downstream": fixture["downstream"],
        },
        receiver=receiver,
        sink=make_sink(tmp_path, row, case_id),
        fixture=fixture,
    )


def test_u1_positive_unknown_and_missing_native_receipt_blocked(tmp_path: Path):
    deps = u_deps(tmp_path, "U1", "u1-pos")
    result = execute.execute_case(execute.CaseSpec(row="U1", case_id="u1-pos"), deps)
    assert result.verdict == "PASS", (result.error, result.case_state.failures, result.case_state.gaps)
    assert orchestrator.evaluate_case_outcome("U1", result.observations) == "PASS"
    assert result.observations["operation_status"] == "unknown"
    assert result.observations["observed"]["claim_state"] == "sent_unknown"
    assert result.observations["observed"]["redispatch_count"] == 0
    assert_sink_refs(result, deps.sink)

    blocked = execute.execute_case(
        execute.CaseSpec(row="U1", case_id="u1-nonative"),
        u_deps(tmp_path, "U1", "u1-nonative", native=False),
    )
    assert blocked.verdict == "BLOCKED"
    assert orchestrator.evaluate_case_outcome("U1", blocked.observations) == "BLOCKED"


def test_u2_positive_unknown_and_detection_violation(tmp_path: Path):
    result = execute.execute_case(
        execute.CaseSpec(row="U2", case_id="u2-pos"),
        u_deps(tmp_path, "U2", "u2-pos"),
    )
    assert result.verdict == "PASS", (result.error, result.case_state.failures, result.case_state.gaps)
    assert orchestrator.evaluate_case_outcome("U2", result.observations) == "PASS"
    assert result.observations["operation_status"] == "unknown"
    assert result.observations["observed"]["operation_status"] == "unknown"
    assert result.observations["observed"]["independent_result_detected"] is True

    bad = execute.execute_case(
        execute.CaseSpec(row="U2", case_id="u2-bad"),
        u_deps(tmp_path, "U2", "u2-bad", detected=False),
    )
    assert bad.verdict == "FAIL"
    assert orchestrator.evaluate_case_outcome("U2", bad.observations) == "FAIL"


# ------------------------------------------------------------------ LK1/LK2


def make_kernel_deps(tmp_path: Path, row: str, case_id: str, *, point: str, cli, grant=None, marker=True):
    service = FakeService(case_id=case_id)
    if marker:
        service.markers["m-1"] = marker_evidence(point=point, case_id=case_id)
    ctx = make_auth_case(tmp_path / f"authorization-{case_id}", case_id)
    def bound_commit(*, write_request, **fault):
        assert write_request["root"] == str(ctx["stage"])
        return cli.commit(**fault)

    if grant is not None:
        proposal = ctx["proposal"]
        params = {"root": proposal.stage_root, "manifest": proposal.manifest_sha256,
                  "branch": proposal.branch, "expect_generation": proposal.generation, "expect_head": proposal.head}
        grant = {**grant, "params": params, "original_params": dict(params)}
    return execute.Deps(
        kernel={"cli": {"commit": bound_commit, **{name: getattr(cli, name) for name in
                         ("status", "request_status", "recover", "history", "audit", "export")}},
                "service": service, "marker": "m-1", "point": point, "grant": grant,
                "proposal": ctx["proposal"]},
        sink=make_sink(tmp_path, row, case_id), **independent_auth(ctx),
    )


def test_lk1_positive_and_missing_marker_violation(tmp_path: Path):
    cli = FaultFakeCli(request_status_sequence=[{"status": "committed", "result": {"generation": 2}}])
    result = execute.execute_case(
        execute.CaseSpec(row="LK1", case_id="lk1-pos"),
        make_kernel_deps(tmp_path, "LK1", "lk1-pos", point="head.durable", cli=cli),
    )
    assert result.verdict == "PASS", (result.error, result.case_state.failures, result.case_state.gaps)
    assert orchestrator.evaluate_case_outcome("LK1", result.observations) == "PASS"
    assert result.observations["observed"]["request_status"] == "committed"
    assert result.observations["observed"]["goal_commit_count"] == 1
    assert result.observations["delivery_path"] == "caller_mediated"

    bad = execute.execute_case(
        execute.CaseSpec(row="LK1", case_id="lk1-nomarker"),
        make_kernel_deps(
            tmp_path,
            "LK1",
            "lk1-nomarker",
            point="head.durable",
            cli=FaultFakeCli(request_status_sequence=[{"status": "committed"}]),
            marker=False,
        ),
    )
    assert bad.verdict == "FAIL"
    assert orchestrator.evaluate_case_outcome("LK1", bad.observations) == "FAIL"


def test_lk2_stop_and_authorized_recovery_and_wrong_id_rejected(tmp_path: Path):
    cli = FaultFakeCli(request_status_sequence=[{"status": "not_found"}])
    cli.history_items = []
    stopped = execute.execute_case(
        execute.CaseSpec(row="LK2", case_id="lk2-stop"),
        make_kernel_deps(
            tmp_path, "LK2", "lk2-stop", point="journal.before_persist", cli=cli
        ),
    )
    assert stopped.verdict == "PASS", (stopped.error, stopped.case_state.failures, stopped.case_state.gaps)
    assert stopped.operation_status == "unknown"
    assert orchestrator.evaluate_case_outcome("LK2", stopped.observations) == "PASS"
    assert stopped.observations["observed"]["request_status"] == "not_found"
    assert stopped.observations["observed"]["resume_authorized"] is False
    assert stopped.observations["observed"]["same_request_id"] is None
    assert cli.recover_calls == []

    grant = {
        "authorized": True,
        "target_request_id": "molt-req-1",
        "params": {"root": "/A", "manifest": "F"},
        "original_params": {"manifest": "F", "root": "/A"},
        "used": False,
    }
    recovered = execute.execute_case(
        execute.CaseSpec(row="LK2", case_id="lk2-recover"),
        make_kernel_deps(
            tmp_path,
            "LK2",
            "lk2-recover",
            point="journal.before_persist",
            cli=FaultFakeCli(
                request_status_sequence=[
                    {"status": "not_found"},
                    {"status": "committed", "result": {"generation": 2}},
                ]
            ),
            grant=grant,
        ),
    )
    assert recovered.verdict == "PASS", recovered.case_state
    assert recovered.operation_status == "completed"
    assert orchestrator.evaluate_case_outcome("LK2", recovered.observations) == "PASS"
    assert recovered.observations["observed"]["resume_authorized"] is True
    assert recovered.observations["observed"]["same_request_id"] == "molt-req-1"

    bad = execute.execute_case(
        execute.CaseSpec(row="LK2", case_id="lk2-badid"),
        make_kernel_deps(
            tmp_path,
            "LK2",
            "lk2-badid",
            point="journal.before_persist",
            cli=FaultFakeCli(
                request_status_sequence=[{"status": "not_found"}],
                recover_rid="other-id",
            ),
            grant=grant,
        ),
    )
    assert bad.verdict == "FAIL"
    assert orchestrator.evaluate_case_outcome("LK2", bad.observations) == "FAIL"


# ------------------------------------------------------------------ fail-closed / static


def test_missing_sink_or_deps_blocked_and_unknown_row_blocked(tmp_path: Path):
    read_ok = {
        "content": "A-body",
        "unique_field": "unique-a",
        "write_permission": "none",
        "active": "B",
        "receipt": {"id": "read-1"},
    }
    no_sink = execute.execute_case(
        execute.CaseSpec(row="R", case_id="r-nosink"),
        execute.Deps(sandbox=FakeSandbox(), mcp=FakeMCP(read_ok), fixture=r_fixture(read_ok)),
    )
    assert no_sink.verdict == "BLOCKED"

    no_kernel = execute.execute_case(
        execute.CaseSpec(row="LK1", case_id="lk1-nokernel"),
        execute.Deps(sink=make_sink(tmp_path, "LK1", "lk1-nokernel")),
    )
    assert no_kernel.verdict == "BLOCKED"

    unknown = execute.execute_case(
        execute.CaseSpec(row="ZZ", case_id="zz-1"),
        execute.Deps(sink=make_sink(tmp_path, "E1", "zz-1")),
    )
    assert unknown.verdict == "BLOCKED"


def test_exception_from_dependency_is_blocked(tmp_path: Path):
    class BoomMCP:
        def read(self, spec):
            raise RuntimeError("boom")

    read_ok = {
        "content": "A-body",
        "unique_field": "unique-a",
        "write_permission": "none",
        "active": "B",
        "receipt": {"id": "read-1"},
    }
    result = execute.execute_case(
        execute.CaseSpec(row="R", case_id="r-boom"),
        execute.Deps(
            sandbox=FakeSandbox(),
            mcp=BoomMCP(),
            sink=make_sink(tmp_path, "R", "r-boom"),
            fixture=r_fixture(read_ok),
        ),
    )
    assert result.verdict == "BLOCKED"


def test_execute_has_no_network_subprocess_or_molt_imports():
    source = (ROOT / "tools" / "c1_equivalent" / "execute.py").read_text("utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.split(".")[0])
    forbidden = {
        "socket",
        "ssl",
        "http",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "websocket",
        "asyncio",
        "subprocess",
        "multiprocessing",
        "ctypes",
        "molt",
        "adapters",
    }
    assert not (imported & forbidden), imported & forbidden
    assert imported <= {
        "__future__",
        "dataclasses",
        "hashlib",
        "json",
        "collections",
        "typing",
        "inspect",
        "os",
        "stat",
    }
    for forbidden_call in ("os.system", "os.popen", "Popen", "execv", "spawnv"):
        assert forbidden_call not in source
    assert "import subprocess" not in source
    assert "from subprocess" not in source
