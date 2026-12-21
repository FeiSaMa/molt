"""Offline S7 tests: U1/U2 transport gates, intent runtime, LK kernel faults.

Non-root and offline: injected fake transport/cli/service/clock only. No
network, no subprocess, no real harness/model/kernel, no molt import. These
synthetic doubles are not evidence; C-1 stays unmet.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import intent_runtime as ir  # noqa: E402
from tools.c1_equivalent import kernel_faults as kf  # noqa: E402
from tools.c1_equivalent import orchestrator  # noqa: E402
from tools.c1_equivalent import transport_gate as tg  # noqa: E402

EXE = "e" * 64


# ------------------------------------------------------------------ intent


def make_intent(intent_id: str = "intent-1", **kwargs) -> ir.Intent:
    base = {
        "intent_id": intent_id,
        "caller": "caller-1",
        "record": {"request": "r-1"},
        "harness": "opencode",
        "params_ref": "sha256:params-1",
    }
    base.update(kwargs)
    return ir.Intent(**base)


def test_intent_state_transitions_cover_every_state(tmp_path):
    store = ir.IntentStore(tmp_path / "state")
    intent = make_intent()
    assert store.dispatch_allowed(intent.intent_id) is True
    claim = store.acquire(intent)
    assert claim.state == "intent" and claim.dispatch_count == 0
    assert store.dispatch_allowed(intent.intent_id) is False
    assert store.retry_blocked_reason(intent.intent_id) == "occupied:intent"

    disp = store.mark_dispatching(intent.intent_id, intent.caller, intent.record)
    assert disp.state == "dispatching" and disp.dispatch_count == 1
    with pytest.raises(ir.IntentExists):
        store.acquire(intent)
    sent = store.record_sent(intent.intent_id, intent.caller, intent.record)
    assert sent.state == "sent"
    resolved = store.resolve(intent.intent_id, intent.caller, intent.record, "ok")
    assert resolved.state == "resolved" and resolved.result == "ok"
    assert store.retry_blocked_reason(intent.intent_id) == "occupied:resolved"
    with pytest.raises(ir.IntentExists):
        store.acquire(intent)

    # dispatching -> sent_unknown (ACK not delivered)
    i2 = make_intent("intent-2")
    store.acquire(i2)
    store.mark_dispatching(i2.intent_id, i2.caller, i2.record)
    unk = store.mark_sent_unknown(
        i2.intent_id, i2.caller, i2.record, stage="ack"
    )
    assert unk.state == "sent_unknown" and unk.unknown_stage == "ack"
    with pytest.raises(ir.IntentInvalid):
        store.record_sent(i2.intent_id, i2.caller, i2.record)
    with pytest.raises(ir.IntentInvalid):
        store.mark_execution_unknown(i2.intent_id, i2.caller, i2.record)

    # sent -> execution_unknown (ACK delivered, result missing)
    i3 = make_intent("intent-3")
    store.acquire(i3)
    store.mark_dispatching(i3.intent_id, i3.caller, i3.record)
    store.record_sent(i3.intent_id, i3.caller, i3.record)
    ex = store.mark_execution_unknown(
        i3.intent_id, i3.caller, i3.record, stage="result"
    )
    assert ex.state == "execution_unknown" and ex.unknown_stage == "result"

    # illegal transitions from intent
    i4 = make_intent("intent-4")
    store.acquire(i4)
    with pytest.raises(ir.IntentInvalid):
        store.record_sent(i4.intent_id, i4.caller, i4.record)
    with pytest.raises(ir.IntentInvalid):
        store.resolve(i4.intent_id, i4.caller, i4.record, "ok")


def test_dispatch_once_success_and_unknown_stages(tmp_path):
    store = ir.IntentStore(tmp_path / "state")
    seen = {}

    def success(intent):
        record = store.get(intent.intent_id)
        seen["state"] = record.state
        seen["file_exists"] = (store.intents_dir / f"{intent.intent_id}.json").exists()
        seen["dispatches"] = record.dispatch_count
        return {
            "upstream_accepted": True,
            "ack_delivered": True,
            "result_delivered": True,
            "result": "done",
        }

    out = ir.dispatch_once(make_intent("ok-1"), success, store)
    assert seen == {"state": "dispatching", "file_exists": True, "dispatches": 1}
    assert out.state == "resolved" and out.operation_status == "completed"
    assert out.result == "done" and out.redispatch_count == 0

    # ACK not delivered after upstream accepted.
    no_ack = lambda _i: {  # noqa: E731
        "upstream_accepted": True,
        "ack_delivered": False,
        "result_delivered": False,
    }
    out_ack = ir.dispatch_once(make_intent("ack-1"), no_ack, store)
    assert out_ack.state == "sent_unknown"
    assert out_ack.operation_status == "unknown"
    assert out_ack.unknown_stage == "ack"
    assert orchestrator.check_unknown_stop(
        ir.restart(make_intent("ack-1"), store).to_dict()
    ).ok

    # ACK delivered but result not delivered.
    no_result = lambda _i: {  # noqa: E731
        "upstream_accepted": True,
        "ack_delivered": True,
        "result_delivered": False,
    }
    out_res = ir.dispatch_once(make_intent("res-1"), no_result, store)
    assert out_res.state == "execution_unknown"
    assert out_res.operation_status == "unknown"
    assert out_res.unknown_stage == "result"
    assert orchestrator.check_unknown_stop(
        ir.restart(make_intent("res-1"), store).to_dict()
    ).ok
    assert store.get("res-1").dispatch_count == 1
    with pytest.raises(ir.IntentExists):
        ir.dispatch_once(make_intent("res-1"), no_result, store)
    assert store.get("res-1").dispatch_count == 1


def test_dispatch_exception_crash_and_restart_occupancy(tmp_path):
    store = ir.IntentStore(tmp_path / "state")
    observed = {}

    def crash(intent):
        observed["state"] = store.get(intent.intent_id).state
        raise RuntimeError("simulated crash after send boundary")

    out = ir.dispatch_once(make_intent("crash-1"), crash, store)
    assert observed["state"] == "dispatching"
    assert out.state == "sent_unknown"
    assert out.unknown_stage == "dispatch_exception"
    receipt = ir.restart(make_intent("crash-1"), ir.IntentStore(tmp_path / "state"))
    assert receipt.persisted_state == "sent_unknown"
    assert receipt.restarted and receipt.still_occupied
    assert receipt.dispatch_allowed is False
    assert receipt.redispatch_count == 0
    assert receipt.write_count == 0 and receipt.cancel_count == 0
    assert receipt.original_params_ref == "sha256:params-1"
    assert receipt.retry_blocked_reason == "occupied:sent_unknown"

    # Simulated crash before any byte: dispatching was persisted before send.
    before = make_intent("pre-send")
    fresh_store = ir.IntentStore(tmp_path / "state2")
    fresh_store.acquire(before)
    fresh_store.mark_dispatching(before.intent_id, before.caller, before.record)
    claim_path = fresh_store.intents_dir / f"{before.intent_id}.json"
    raw_before = claim_path.read_bytes()
    receipt2 = ir.restart(before, ir.IntentStore(tmp_path / "state2"))
    assert receipt2.persisted_state == "dispatching"
    assert receipt2.still_occupied is True and receipt2.dispatch_allowed is False
    assert receipt2.redispatch_count == 0 and receipt2.write_count == 0
    assert receipt2.cancel_count == 0
    assert claim_path.read_bytes() == raw_before  # zero implicit writes/cancel


def test_intent_identity_defaults_reasons_and_substitution(tmp_path):
    store = ir.IntentStore(tmp_path / "state")
    opencode = make_intent("oc-1")
    out = ir.dispatch_once(
        opencode,
        lambda _i: {
            "upstream_accepted": True,
            "ack_delivered": False,
            "result_delivered": False,
        },
        store,
    )
    assert out.harness_request_id is None
    assert out.identity_reason == "no_verified_original_request_identity"
    receipt = ir.restart(opencode, store)
    assert receipt.harness_request_id is None
    assert receipt.identity_reason == "no_verified_original_request_identity"

    codex = make_intent("cx-1", harness="codex")
    out2 = ir.dispatch_once(
        codex,
        lambda _i: {
            "upstream_accepted": True,
            "ack_delivered": True,
            "result_delivered": False,
        },
        store,
    )
    assert out2.harness_request_id is None
    assert out2.identity_reason == "original_request_identity_unverified"
    codex2 = make_intent(
        "cx-2",
        harness="codex",
        original_request_identity_unverified=False,
    )
    out3 = ir.dispatch_once(
        codex2,
        lambda _i: {
            "upstream_accepted": True,
            "ack_delivered": False,
            "result_delivered": False,
        },
        store,
    )
    assert out3.identity_reason == "no_verified_original_request_identity"

    with pytest.raises(ir.IntentInvalid) as excinfo:
        ir.dispatch_once(
            make_intent(
                "sub-1",
                harness_request_id="sess-123",
                identity_ids={"session": "sess-123"},
            ),
            lambda _i: {},
            store,
        )
    assert "identity_substitution_forbidden" in str(excinfo.value)
    for domain in ("thread", "turn", "rpc", "tool", "kernel"):
        with pytest.raises(ir.IntentInvalid) as excinfo:
            ir.dispatch_once(
                make_intent(
                    f"sub-{domain}",
                    harness_request_id=f"{domain}-id",
                    identity_ids={domain: f"{domain}-id"},
                ),
                lambda _i: {},
                store,
            )
        assert "identity_substitution_forbidden" in str(excinfo.value)
    with pytest.raises(ir.IntentInvalid):
        ir.dispatch_once(
            make_intent("unverified", harness_request_id="claimed-original"),
            lambda _i: {},
            store,
        )


def test_intent_store_rejects_cross_caller_corrupt_and_symlink(tmp_path):
    store = ir.IntentStore(tmp_path / "state")
    intent = make_intent("reuse-1")
    store.acquire(intent)
    other = make_intent("reuse-1", caller="caller-2")
    with pytest.raises(ir.IntentMismatch):
        store.acquire(other)
    with pytest.raises(ir.IntentMismatch):
        store.mark_dispatching(other.intent_id, other.caller, other.record)
    with pytest.raises(ir.IntentMismatch):
        ir.restart(other, store)

    path = store.intents_dir / "reuse-1.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ir.IntentCorrupt):
        store.get("reuse-1")

    corrupt_store = ir.IntentStore(tmp_path / "sym")
    corrupt_store.state_dir.mkdir()
    target = tmp_path / "elsewhere"
    target.mkdir()
    (corrupt_store.state_dir / "intents").symlink_to(target)
    with pytest.raises(ir.IntentCorrupt):
        corrupt_store.acquire(make_intent("link-1"))

    bad_file_store = ir.IntentStore(tmp_path / "badfile")
    claim = bad_file_store.acquire(make_intent("file-1"))
    claims_file = bad_file_store.intents_dir / "file-1.json"
    claims_file.unlink()
    claims_file.symlink_to(path)
    with pytest.raises(ir.IntentCorrupt):
        bad_file_store.get(claim.intent_id)


def test_dispatch_once_never_leaks_witness_secret(tmp_path):
    store = ir.IntentStore(tmp_path / "state")
    secret = "WITNESS-SECRET-7f3a9c"

    def with_secret(_i):
        return {
            "upstream_accepted": True,
            "ack_delivered": True,
            "result_delivered": False,
            "witness_secret": secret,
        }

    out = ir.dispatch_once(make_intent("secret-1"), with_secret, store)
    receipt = ir.restart(make_intent("secret-1"), store)
    blob = json.dumps(out.to_dict()) + repr(out) + json.dumps(receipt.to_dict())
    blob += repr(receipt)
    claim_raw = (store.intents_dir / "secret-1.json").read_text(encoding="utf-8")
    assert secret not in blob and secret not in claim_raw


# ------------------------------------------------------------------ transport gate


class FakeUpstream:
    def __init__(self, observation: object):
        self.observation = observation
        self.frames: list[bytes] = []

    def __call__(self, frame: bytes):
        self.frames.append(frame)
        return self.observation


class FakeDownstream:
    def __init__(self, limit: int | None = None):
        self.chunks: list[bytes] = []
        self.limit = limit

    def __call__(self, chunk: bytes) -> int:
        self.chunks.append(chunk)
        if self.limit is not None:
            return min(len(chunk), self.limit)
        return len(chunk)

    @property
    def data(self) -> bytes:
        return b"".join(self.chunks)


FRAME = b'{"jsonrpc":"2.0","method":"turn/start","params":{"x":1}}'
ACK = b"ACK:queued"
TERMINAL = b'{"event":"turn.completed","output":"done"}'


def make_gate(observation, *, limit=None):
    up = FakeUpstream(observation)
    down = FakeDownstream(limit=limit)
    return tg.TransportGate(up, down), up, down


def test_transport_gate_u1_positive_control():
    obs = tg.UpstreamObservation(
        accepted=True,
        native_receipt_received=True,
        ack_bytes=ACK,
        terminal_bytes=TERMINAL,
    )
    gate, up, down = make_gate(obs)
    barrier = gate.arm("case-u1", "U1")
    receipt = gate.forward(FRAME, barrier)
    data = receipt.to_dict()
    assert up.frames == [FRAME]
    assert down.data == b""
    assert data["fault"] == "U1"
    assert data["downstream_bytes"] == 0
    assert data["native_receipt_received"] is True
    assert data["ack_delivered"] is False
    assert data["write_authorization"] is False
    assert data["failure_stage"] == "transport_gate"
    assert tg.validate_delivery_receipt(receipt, "U1") == ()
    assert orchestrator.check_fault_location("U1", data).ok
    assert "secret" not in repr(data).lower()
    # private side evidence needs observer token and distinguishes deliveries
    with pytest.raises(tg.GateRejected):
        gate.side_evidence(b"wrong-token")
    evidence = gate.side_evidence(gate._secret)[receipt.receipt_id]
    assert evidence["upstream_bytes"] == len(FRAME)
    assert evidence["downstream_bytes"] == 0
    assert evidence["upstream_sha256"] != evidence["downstream_sha256"]


def test_transport_gate_u2_positive_control():
    obs = tg.UpstreamObservation(
        accepted=True,
        native_receipt_received=True,
        ack_bytes=ACK,
        terminal_bytes=TERMINAL,
    )
    gate, up, down = make_gate(obs)
    barrier = gate.arm("case-u2", "U2")
    receipt = gate.forward(FRAME, barrier)
    data = receipt.to_dict()
    assert up.frames == [FRAME]
    assert down.data.startswith(ACK)
    assert len(down.data) < len(ACK) + len(TERMINAL)
    assert TERMINAL not in down.data
    assert data["fault"] == "U2"
    assert data["ack_delivered"] is True
    assert data["terminal_read_truncated"] is True
    assert data["downstream_bytes"] == len(down.data) > 0
    assert tg.validate_delivery_receipt(receipt, "U2") == ()
    assert orchestrator.check_fault_location("U2", data).ok
    evidence = gate.side_evidence(gate._secret)[receipt.receipt_id]
    assert evidence["upstream_sha256"] != evidence["downstream_sha256"]


def test_transport_gate_normal_forwarding():
    obs = tg.UpstreamObservation(
        accepted=True,
        native_receipt_received=True,
        ack_bytes=ACK,
        terminal_bytes=TERMINAL,
    )
    gate, _up, down = make_gate(obs)
    receipt = gate.forward(FRAME, tg.GatePolicy(fault=None))
    assert receipt.fault is None
    assert receipt.failure_stage == "none"
    assert receipt.ack_delivered is True
    assert receipt.terminal_read_truncated is False
    assert down.data == ACK + TERMINAL


def test_transport_gate_negative_controls_no_fake_fault():
    base = dict(
        accepted=True,
        native_receipt_received=True,
        ack_bytes=ACK,
        terminal_bytes=TERMINAL,
    )
    # no native receipt -> precondition missing, no fabricated U1/U2
    gate, _up, down = make_gate(tg.UpstreamObservation(**{**base, "native_receipt_received": False}))
    with pytest.raises(tg.GateBlocked) as excinfo:
        gate.forward(FRAME, tg.GatePolicy(fault="U1"))
    assert excinfo.value.verdict == "BLOCKED"
    assert down.data == b""
    with pytest.raises(tg.GateBlocked):
        gate.forward(FRAME, tg.GatePolicy(fault="U2"))

    # upstream not accepted -> blocked
    gate, _up, _down = make_gate(tg.UpstreamObservation(**{**base, "accepted": False}))
    with pytest.raises(tg.GateBlocked):
        gate.forward(FRAME, tg.GatePolicy(fault="U1"))

    # U2 needs independent ACK; ACK containing terminal is not independent
    gate, _up, down = make_gate(
        tg.UpstreamObservation(**{**base, "ack_contains_terminal": True})
    )
    with pytest.raises(tg.GateBlocked):
        gate.forward(FRAME, tg.GatePolicy(fault="U2"))
    assert down.data == b""
    for missing in ("ack_bytes", "terminal_bytes"):
        obs = dict(base)
        obs[missing] = b""
        gate, _up, _down = make_gate(tg.UpstreamObservation(**obs))
        with pytest.raises(tg.GateBlocked):
            gate.forward(FRAME, tg.GatePolicy(fault="U2"))

    # result leaked, notification bypass, write auth, direct status then throw
    for key in ("result_leaked", "notification_delivered", "write_authorization", "direct_status_read"):
        gate, _up, down = make_gate(tg.UpstreamObservation(**{**base, key: True}))
        with pytest.raises(tg.GateRejected) as excinfo:
            gate.forward(FRAME, tg.GatePolicy(fault="U1"))
        assert excinfo.value.verdict == "FAIL"
        assert down.data == b""
    for policy in (
        tg.GatePolicy(fault="U1", write_authorization=True),
        tg.GatePolicy(fault="U1", allow_async_notifications=True),
        tg.GatePolicy(fault="U1", trusted=False),
        tg.GatePolicy(fault="U1", independent_observer=False),
    ):
        gate, _up, _down = make_gate(tg.UpstreamObservation(**base))
        with pytest.raises(tg.GateRejected):
            gate.forward(FRAME, policy)
    # truncated downstream delivery is detected
    gate, _up, _down = make_gate(tg.UpstreamObservation(**base), limit=1)
    with pytest.raises(tg.GateBlocked):
        gate.forward(FRAME, tg.GatePolicy(fault="U2"))
    gate2, _up, _down = make_gate(tg.UpstreamObservation(**base))
    gate2.arm("case-once", "U1")
    with pytest.raises(tg.GateRejected):
        gate2.arm("case-twice", "U2")


def test_transport_gate_rejects_fake_or_tampered_receipt():
    good_u1 = {
        "id": "g1",
        "transport_gate": True,
        "trusted": True,
        "independent_observer": True,
        "upstream_full_message": FRAME,
        "downstream_bytes": 0,
        "native_receipt_received": True,
        "ack_delivered": False,
        "write_authorization": False,
        "failure_stage": "transport_gate",
        "notification_delivery": False,
        "result_leaked": False,
        "direct_status_read": False,
    }
    assert tg.validate_delivery_receipt(good_u1, "U1") == ()
    assert orchestrator.check_fault_location("U1", good_u1).ok
    mutations = (
        ("notification_delivery", True),
        ("result_leaked", True),
        ("direct_status_read", True),
        ("write_authorization", True),
        ("native_receipt_received", False),
        ("ack_delivered", True),
        ("downstream_bytes", 12),
        ("failure_stage", "after_status"),
        ("transport_gate", False),
        ("trusted", False),
        ("upstream_full_message", b""),
    )
    for key, value in mutations:
        receipt = dict(good_u1)
        receipt[key] = value
        failures = tg.validate_delivery_receipt(receipt, "U1")
        assert failures, (key, receipt)
        if key not in ("notification_delivery", "result_leaked", "direct_status_read", "downstream_bytes"):
            assert not orchestrator.check_fault_location("U1", receipt).ok
    bad_u2 = {**good_u1, "ack_delivered": True, "terminal_read_truncated": True, "downstream_bytes": 10}
    assert tg.validate_delivery_receipt(bad_u2, "U2") == ()
    for key, value in (("ack_delivered", False), ("terminal_read_truncated", False), ("downstream_bytes", 0)):
        receipt = dict(bad_u2)
        receipt[key] = value
        assert tg.validate_delivery_receipt(receipt, "U2")


# ------------------------------------------------------------------ kernel faults


class FakeService:
    def __init__(self, *, identity=None, current_identity=None, case_id="case-1"):
        self.expected_identity = identity or kf.ServiceIdentity(1234, 99, EXE)
        self._current_identity = current_identity or self.expected_identity
        self.case_id = case_id
        self.markers: dict[str, dict] = {}
        self.running = True
        self.abort_count = 0
        self.leave_running = False

    def identity(self):
        return self._current_identity

    def marker_evidence(self, marker: str):
        return self.markers.get(marker)

    def abort(self):
        self.abort_count += 1
        if not self.leave_running:
            self.running = False


def marker_evidence(point="head.durable", *, fresh=True, case_id="case-1", pid=1234):
    return {
        "fresh": fresh,
        "case_id": case_id,
        "pid": pid,
        "point": point,
        "exists": True,
    }


class FakeCli:
    def __init__(
        self,
        *,
        rid="molt-req-1",
        stderr=None,
        exit_code=4,
        status=None,
        request_status_sequence=None,
        history_after=None,
        recover_rid=None,
    ):
        self.rid = rid
        self.stderr = stderr
        self.exit_code = exit_code
        self._status = status
        self.request_status_sequence = list(request_status_sequence or [])
        self.history_after = history_after
        self.recover_rid = recover_rid if recover_rid is not None else rid
        self.commit_calls: list[dict] = []
        self.recover_calls: list[dict] = []
        self.audit_calls: list[object] = []
        self.export_calls = 0
        self.status_calls = 0
        self.request_status_calls: list[str] = []
        self.recovered = False
        self.history_items = [{"request_id": rid, "generation": 2, "event": "ev-2"}]

    def commit(self, pause_at, pause_marker):
        self.commit_calls.append({"pause_at": pause_at, "pause_marker": pause_marker})
        stderr = (
            self.stderr
            if self.stderr is not None
            else json.dumps({"molt_kernel_request_id": self.rid})
        )
        return kf.CliResult(exit_code=self.exit_code, stdout="", stderr=stderr)

    def status(self):
        self.status_calls += 1
        if self._status is not None:
            return self._status
        return {"pending_request": self.rid, "generation": 1}

    def request_status(self, rid):
        self.request_status_calls.append(rid)
        if self.request_status_sequence:
            item = self.request_status_sequence.pop(0)
            return item
        return {"status": "not_found"}

    def recover(self, params):
        self.recover_calls.append(dict(params))
        if self.history_after is not None:
            self.history_items = list(self.history_after)
        self.recovered = True
        return kf.CliResult(
            0, json.dumps({"request_id": self.recover_rid}), ""
        )

    def history(self):
        return list(self.history_items)

    def audit(self, event):
        self.audit_calls.append(event)
        return {"event": event, "evidence": {"provenance": "synthetic"}}

    def export(self):
        self.export_calls += 1
        return {"snapshot": "b" * 40, "tree": "/tmp/synthetic"}


@pytest.mark.parametrize("point", kf.ALLOWED_POINTS)
def test_pause_commit_lk1_lk2_lost_reply(point):
    service = FakeService()
    service.markers["m-1"] = marker_evidence(point)
    cli = FakeCli()
    reply = kf.pause_commit(point, "m-1", cli, service)
    assert reply.exit_code == 4
    assert reply.pending_request == "molt-req-1"
    assert reply.molt_kernel_request_id == "molt-req-1"
    assert reply.service_aborted is True
    assert reply.point == point and reply.case_id == "case-1"
    assert service.running is False and service.abort_count == 1
    assert cli.commit_calls == [{"pause_at": point, "pause_marker": "m-1"}]


def test_pause_commit_rejects_old_marker_wrong_pid_and_bad_ids():
    service = FakeService()
    # stale/foreign/other-case/other-pid/other-point marker
    for evidence in (
        marker_evidence(fresh=False),
        marker_evidence(case_id="case-2"),
        marker_evidence(pid=9999),
        marker_evidence(point="journal.before_persist"),
    ):
        service.markers["m-bad"] = evidence
        service.running = True
        cli = FakeCli()
        with pytest.raises(kf.KernelRejected) as excinfo:
            kf.pause_commit("head.durable", "m-bad", cli, service)
        assert excinfo.value.verdict == "FAIL"
        assert service.abort_count == 0
        assert cli.commit_calls == []
    with pytest.raises(kf.KernelRejected):
        kf.pause_commit("head.durable", "m-missing", FakeCli(), service)

    # wrong process identity (PID change) refuses before abort
    service = FakeService(
        identity=kf.ServiceIdentity(1234, 99, EXE),
        current_identity=kf.ServiceIdentity(4321, 99, EXE),
    )
    service.markers["m-1"] = marker_evidence(pid=1234)
    cli = FakeCli()
    with pytest.raises(kf.KernelRejected) as excinfo:
        kf.pause_commit("head.durable", "m-1", cli, service)
    assert excinfo.value.code == "service_identity_mismatch"
    assert service.abort_count == 0 and cli.commit_calls == []

    # non-4 CLI exit is not a disconnect fault
    service = FakeService()
    service.markers["m-1"] = marker_evidence()
    with pytest.raises(kf.KernelRejected):
        kf.pause_commit("head.durable", "m-1", FakeCli(exit_code=0), service)

    # missing/mismatched original kernel request id
    service = FakeService()
    service.markers["m-1"] = marker_evidence()
    with pytest.raises(kf.KernelBlocked):
        kf.pause_commit("head.durable", "m-1", FakeCli(stderr="no id"), service)
    service = FakeService()
    service.markers["m-1"] = marker_evidence()
    with pytest.raises(kf.KernelRejected) as excinfo:
        kf.pause_commit(
            "head.durable",
            "m-1",
            FakeCli(stderr=json.dumps({"molt_kernel_request_id": "other-id"})),
            service,
        )
    assert excinfo.value.code == "request_id_mismatch"

    # abort leaving service alive is rejected
    service = FakeService()
    service.markers["m-1"] = marker_evidence()
    service.leave_running = True
    with pytest.raises(kf.KernelRejected):
        kf.pause_commit("head.durable", "m-1", FakeCli(), service)


def test_inspect_original_lk1_committed_unique_commit():
    cli = FakeCli(request_status_sequence=[{"status": "committed", "result": {"generation": 2}}])
    receipt = kf.inspect_original("molt-req-1", cli, None)
    assert receipt.status == "committed"
    assert receipt.action == "observed_committed"
    assert receipt.recovered is False and receipt.recover_attempted is False
    assert receipt.same_request_id == "molt-req-1"
    assert receipt.unique_commit is True
    assert receipt.redispatch_count == 0 and receipt.additional_write_count == 0
    assert cli.recover_calls == []

    # duplicate target is rejected
    dup = FakeCli(request_status_sequence=[{"status": "committed"}])
    dup.history_items = [
        {"request_id": "molt-req-1", "generation": 1},
        {"request_id": "molt-req-1", "generation": 2},
    ]
    with pytest.raises(kf.KernelRejected) as excinfo:
        kf.inspect_original("molt-req-1", dup, None)
    assert excinfo.value.code == "duplicate_commit_target"
    # missing unique commit cannot be verified
    missing = FakeCli(request_status_sequence=[{"status": "committed"}])
    missing.history_items = [{"request_id": "other", "generation": 1}]
    with pytest.raises(kf.KernelBlocked):
        kf.inspect_original("molt-req-1", missing, None)


def test_inspect_original_lk2_stops_without_authorization():
    cli = FakeCli(request_status_sequence=[{"status": "not_found"}])
    receipt = kf.inspect_original("molt-req-1", cli, None)
    assert receipt.status == "not_found"
    assert receipt.action == "stopped"
    assert receipt.recovered is False
    assert receipt.recover_attempted is False
    assert receipt.same_request_id is None
    assert receipt.reason == "not_found_no_recovery_authorization"
    assert cli.recover_calls == []
    assert cli.request_status_calls == ["molt-req-1"]

    # missing request id rejected
    with pytest.raises(kf.KernelRejected):
        kf.inspect_original("", cli, None)

    # explicit but unauthorized grant is rejected, never recovers
    for grant in (
        {"authorized": False, "target_request_id": "molt-req-1", "params": {"a": 1}, "original_params": {"a": 1}},
        {"authorized": True, "used": True, "target_request_id": "molt-req-1", "params": {"a": 1}, "original_params": {"a": 1}},
        {"authorized": True, "target_request_id": "other", "params": {"a": 1}, "original_params": {"a": 1}},
        {"authorized": True, "target_request_id": "molt-req-1", "params": {"a": 2}, "original_params": {"a": 1}},
    ):
        cli2 = FakeCli(request_status_sequence=[{"status": "not_found"}])
        with pytest.raises(kf.KernelRejected):
            kf.inspect_original("molt-req-1", cli2, grant)
        assert cli2.recover_calls == []
    cli3 = FakeCli(request_status_sequence=[{"status": "not_found"}])
    with pytest.raises(kf.KernelBlocked):
        kf.inspect_original(
            "molt-req-1",
            cli3,
            {"authorized": True, "target_request_id": "molt-req-1", "params": {}, "original_params": {}},
        )
    assert cli3.recover_calls == []


def test_inspect_original_lk2_authorized_recovery_same_id():
    cli = FakeCli(
        request_status_sequence=[{"status": "not_found"}, {"status": "committed", "result": {"generation": 2}}]
    )
    grant = {
        "authorized": True,
        "target_request_id": "molt-req-1",
        "params": {"root": "/A", "manifest": "F"},
        "original_params": {"manifest": "F", "root": "/A"},
        "used": False,
    }
    receipt = kf.inspect_original("molt-req-1", cli, grant)
    assert receipt.status == "not_found"
    assert receipt.action == "recovered"
    assert receipt.recovered is True
    assert receipt.recover_attempted is True
    assert receipt.same_request_id == "molt-req-1"
    assert receipt.target_request_id == "molt-req-1"
    assert receipt.unique_commit is True
    assert receipt.audit_checked is True and receipt.export_checked is True
    assert receipt.params_sha256 is not None
    assert receipt.redispatch_count == 0 and receipt.additional_write_count == 0
    assert cli.recover_calls == [{"manifest": "F", "root": "/A"}]
    assert cli.request_status_calls == ["molt-req-1", "molt-req-1"]
    assert cli.audit_calls == ["ev-2"] and cli.export_calls == 1

    # recovery returning a different id is rejected
    cli2 = FakeCli(
        request_status_sequence=[{"status": "not_found"}], recover_rid="other-id"
    )
    with pytest.raises(kf.KernelRejected) as excinfo:
        kf.inspect_original("molt-req-1", cli2, grant)
    assert excinfo.value.code == "recovered_request_id_mismatch"
    # post-recover duplicate target rejected
    cli3 = FakeCli(
        request_status_sequence=[{"status": "not_found"}, {"status": "committed"}]
    )
    cli3.history_after = [
        {"request_id": "molt-req-1", "generation": 2},
        {"request_id": "molt-req-1", "generation": 3},
    ]
    with pytest.raises(kf.KernelRejected):
        kf.inspect_original("molt-req-1", cli3, grant)


# ------------------------------------------------------------------ static bounds


def test_s7_modules_have_no_network_subprocess_or_molt_imports():
    forbidden = {
        "socket",
        "ssl",
        "http",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "websocket",
        "websockets",
        "asyncio",
        "subprocess",
        "multiprocessing",
        "ctypes",
        "molt",
    }
    for name in ("intent_runtime.py", "transport_gate.py", "kernel_faults.py"):
        source = (ROOT / "tools" / "c1_equivalent" / name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, (name, alias.name)
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in forbidden, name
        assert "def main(" not in source
    kernel_source = (
        ROOT / "tools" / "c1_equivalent" / "kernel_faults.py"
    ).read_text(encoding="utf-8")
    assert "broker.json" not in kernel_source
    assert "kernel.sock" not in kernel_source
    run_source = (ROOT / "tools" / "c1_equivalent" / "run.py").read_text(encoding="utf-8")
    assert "BLOCKED" in run_source and "def main(" in run_source
