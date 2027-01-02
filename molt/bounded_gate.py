"""Synthetic, single-use OpenCode dispatch in a fresh experiment root."""

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

from molt import authorization_gate, consumption, permissions
from molt.bounded_run import (
    INPUT,
    REFERENCE,
    TARGET,
    _encode,
    _file,
    _private,
    _require,
    _sync_directory,
    snapshot,
)
from molt.bounded_transport import ControlledEgress, WindowClosed
from molt.bounded_wire import (
    DIAGNOSTIC_RESPONSE_LIMIT,
    MODEL,
    TASK,
    completion,
    decode,
    from_sse,
    normalize,
    to_sse,
)
from molt.core.hash import sha256_bytes, tree_hash_from_files
from molt.offline_actions import (
    DIRECTORY,
    _authorization,
    _check_config,
    _create,
    _locked_directory,
    _receipt,
    descriptor_inputs,
)
from molt.permissions import (
    ApprovalStore,
    _same_actor,
    compute_execution_object_digest,
    policy_digest,
)
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.run_intent import derive_dispatch_request_id
from molt.session_run import SessionRunBindingStore, line_digest
from molt.session_state import SessionStore

SLOT = "p2-4.synthetic.model.invoke"
STAGES = (
    "approved",
    "reserved",
    "after_intent",
    "after_consumed",
    "after_send_started",
    "after_provider_attempt",
    "after_response",
    "after_verify",
    "after_terminal",
    "after_receipt",
)
FIXTURE = "0f950386383a3235c7ae1cbc5475a593a33f9256dfd7c64aafe66c6fc4aabd7b"


def normalize_window(window):
    """Canonical UTC start/end window; None means legacy/no window."""
    if window is None:
        return None
    _require(type(window) is dict and set(window) == {"start", "end"})
    parsed = []
    for key in ("start", "end"):
        value = window[key]
        _require(isinstance(value, str) and "T" in value)
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("invalid UTC window") from None
        _require(moment.utcoffset() == timedelta(0))
        parsed.append(moment.astimezone(UTC))
    start, end = parsed
    _require(start < end)
    return {"start": start.isoformat(), "end": end.isoformat()}


def _assert_window(approval, now):
    window = approval.get("window")
    if window is None:
        return
    start = datetime.fromisoformat(window["start"])
    end = datetime.fromisoformat(window["end"])
    if not start <= now < end:
        raise WindowClosed("dispatch window closed")


def _window_check(approval):
    def check():
        now = datetime.now(UTC)
        _assert_window(approval, now)
        return now

    return check


def prepare(root: Path, raw, day):
    _private(root)
    snapshot(root / "snapshot")
    _, wire = normalize(raw, day)
    real = os.path.lexists(root / "production")
    if real:
        _require(_file(root / "production", 8, private=True) == b"true\n")
    return dict(
        action=SLOT,
        root_hash=sha256_bytes(bytes(root)),
        task_hash=sha256_bytes(TASK.encode()),
        snapshot_hash=tree_hash_from_files({"input.json": sha256_bytes(INPUT)}),
        provider="deepseek",
        target=list(TARGET),
        credential_ref=REFERENCE,
        transport="real-explicit" if real else "synthetic-only",
        model=MODEL,
        wire=wire,
        fen=100,
        attempts=1,
        retries=0,
        actor="harness",
        provenance="synthetic",
        valid_day=day.isoformat(),
        response_transform="completion -> SSE v1",
        ttl_seconds=3600,
        fixture_hash=None if real else FIXTURE,
        **({"response_contract": "bounded_wire.completion/v1"} if real else {}),
        input_hash=sha256_bytes(INPUT),
        input_bytes=len(INPUT),
        rules_hash=policy_digest(RULES),
    )


proposal = prepare

RULES = [
    dict(
        id="read-input",
        action="fs.read",
        resource="workspace:input.json",
        effect="ask",
        scope="project",
        order=1,
    )
]


def _binding(root, approval):
    scope, request = _identifiers(approval)
    return root / SLOT / "state", scope, request


def _identifiers(approval):
    material = _encode(approval)
    scope = "sha256:" + sha256_bytes(material)
    snapshot_id = "sha256:" + approval["proposal"]["snapshot_hash"]
    run_id = "run-" + scope[7:23]
    approval_id = "apr-" + str(uuid.UUID(scope[7:39], version=4))
    request = dict(
        subject_id="harness",
        session_id="sess-" + str(uuid.UUID(scope[-32:], version=4)),
        checkpoint_id="chk-" + str(uuid.UUID(scope[15:47], version=4)),
        run_id=run_id,
        action="fs.read",
        resources=["workspace:input.json"],
        run_ref=None,
        approval_id=approval_id,
        rules=RULES,
        snapshot_material=dict(
            snapshot=snapshot_id, content_digest=snapshot_id, snapshot_committed=True
        ),
    )
    return scope, request


def _initialize(root, approval, *, issued):
    workspace, scope, request = _binding(root, approval)
    workspace.mkdir(mode=0o700)
    material = _encode(approval)
    config_dir = workspace / DIRECTORY
    config_dir.mkdir(mode=0o700)
    config = config_dir / sha256_bytes(material)
    with config.open("xb", buffering=0) as file:
        _require(file.write(material) == len(material))
        os.fchmod(file.fileno(), 0o400)
        os.fsync(file.fileno())
    _sync_directory(config_dir)
    _sync_directory(workspace.parent)
    session_id = request["session_id"]
    checkpoint_id = request["checkpoint_id"]
    run_id = request["run_id"]
    approval_id = request["approval_id"]
    material = _encode(approval)
    snapshot_id = content = request["snapshot_material"]["snapshot"]
    sessions = SessionStore(workspace, provenance="synthetic")
    sessions.create_session(session_id)
    sessions.create_checkpoint(
        session_id,
        checkpoint_id,
        workspace_snapshot=snapshot_id,
    )
    binding = RunBindingStore(
        workspace,
        scope=scope,
        provenance="synthetic",
    ).bind(run_id, snapshot=snapshot_id, generation=1, content_digest=content)
    descriptor = ExecutionDescriptorStore(
        workspace,
        scope=scope,
        provenance="synthetic",
    ).register(run_id, **descriptor_inputs(material))
    SessionRunBindingStore(workspace, scope, "synthetic").bind(
        session_id,
        checkpoint_id,
        run_id,
    )
    policy = policy_digest(RULES)
    request_body = {
        "subject_id": "harness",
        "session_id": session_id,
        "action": "fs.read",
        "resources": ["workspace:input.json"],
        "run_ref": None,
    }
    evaluation = permissions.evaluate(request_body, RULES)
    request_digest = permissions._make_request_digest(
        {
            **request_body,
            "policy_digest": policy,
        }
    )
    execution_object = compute_execution_object_digest(
        scope=scope,
        subject_id="harness",
        session_id=session_id,
        checkpoint_id=checkpoint_id,
        run_id=run_id,
        snapshot=snapshot_id,
        content_digest=content,
        binding_record_digest=line_digest(binding),
        descriptor_record_digest=line_digest(descriptor),
        action="fs.read",
        resources=["workspace:input.json"],
        run_ref=None,
        request_digest=request_digest,
        policy_digest=policy,
    )
    store = ApprovalStore(workspace)
    store.request(
        approval_id,
        subject_id="harness",
        session_id=session_id,
        action="fs.read",
        resources=["workspace:input.json"],
        evaluation=evaluation,
        policy_digest=policy,
        execution_object_digest=execution_object,
        run_ref=None,
        ttl_seconds=approval["proposal"]["ttl_seconds"],
        now=issued,
    )

    store.decide(
        approval_id, approver_id="reviewer", decision="approve", policy_digest=policy, now=issued
    )
    consumption.initialize_consumption_ledger(workspace, now=issued)


def _state_hash(ws):
    """Bind the dedicated stores, including session and descriptor sidecars."""
    entries = {}
    for path in ws.rglob("*"):
        _require(not path.is_symlink())
        if path.is_dir():
            continue
        raw = _file(path, 1024 * 1024)
        _require(len(raw) <= 1024 * 1024)
        entries[str(path.relative_to(ws))] = sha256_bytes(raw)
    return sha256_bytes(_encode(entries))


def _journal(approval, response, receipt=None):
    real = approval["proposal"]["transport"] == "real-explicit"
    identity = sha256_bytes(_encode(approval))
    anchor = identity
    for stage in STAGES:
        row = dict(stage=stage, previous=anchor, consumption_id=identity)
        if stage == "approved":
            row["approval"] = approval
        if stage == "reserved":
            row["reserved_fen"] = 100
        if stage == "after_provider_attempt":
            row["attempt_limit"] = 1
            scope, request = _identifiers(approval)
            row["grant"] = derive_dispatch_request_id(scope, request["run_id"])
        if stage == "after_response":
            if real and response is None:
                return
            row["attempts" if real else "synthetic_attempts"] = 1
            row["response_hash"] = sha256_bytes(response)
        if stage == "after_verify":
            _, row["verification"] = completion(response)
        if stage == "after_terminal":
            row["status"] = "response_verified" if real else "synthetic_verified"
        if stage == "after_receipt":
            row["receipt"] = receipt
            row.update(retained_fen=100, cost="unknown", retries=0)
        anchor = sha256_bytes(_encode(row))
        yield stage, row


def _read(slot, stage):
    return _file(slot / stage, 16384, private=True)


def _decision(root, raw, day, key, window=None):
    _require(type(key) is str and uuid.UUID(key).hex == key)
    decision = dict(
        proposal=prepare(root, raw, day),
        approval_hash=sha256_bytes(key.encode()),
        reviewer="reviewer",
        decision="approve",
    )
    window = normalize_window(window)
    if window is not None:
        decision["window"] = window
    return decision


def approve(root, raw, day, *, reviewer, decision, reviewed, crash=None, key=None, window=None):
    _require(crash in (None, "approved"))
    if key is None:
        key = uuid.uuid4().hex
    issued = datetime.now(UTC)
    window = normalize_window(window)
    approval = _decision(root, raw, day, key, window)
    if approval["proposal"]["transport"] == "real-explicit":
        _require(window is not None)
    if window is not None:
        start = datetime.fromisoformat(window["start"])
        end = datetime.fromisoformat(window["end"])
        expires = issued + timedelta(seconds=approval["proposal"]["ttl_seconds"])
        _require(start < end and end > issued and end <= expires)
    _require(
        reviewer == "reviewer"
        and not _same_actor(reviewer, approval["proposal"]["actor"])
        and decision == "approve"
    )
    _require(_encode(approval["proposal"]) == _encode(reviewed))
    with _locked_directory(root):
        slot = root / SLOT
        _require(not os.path.lexists(root / "revoked"))
        slot.mkdir(mode=0o700)
        _sync_directory(root)
        _require(_approval(root, raw, day, key, window=approval.get("window")) == approval)
        _create(slot / "approved", next(_journal(approval, None))[1])
        _initialize(root, approval, issued=issued)
        _create(slot / "state" / "ready", approval["proposal"])
        if crash == "approved":
            raise InterruptedError
        return key


def _check(slot, rows):
    _require(set(slot.iterdir()) == {slot / "state", *(slot / name for name in rows)})
    for stage, row in rows.items():
        _require(_read(slot, stage) == _encode(row) + b"\n")


def _object(root, approval):
    ws, scope, req = _binding(root, approval)
    _private(ws)
    material = _encode(approval)
    _check_config(ws / DIRECTORY / sha256_bytes(material), material)
    run = req["run_id"]
    desc = ExecutionDescriptorStore(ws, scope=scope).get(run)
    _require(isinstance(desc, dict))
    _require(all(desc[k] == v for k, v in descriptor_inputs(material).items()))
    link = SessionRunBindingStore(ws, scope).get(run)
    file = ApprovalStore(ws).get(req["approval_id"])
    _require(type(link) is dict and type(file) is dict)
    _require(file["approver_id"] == "reviewer" and file["status"] == "approved")
    return dict(
        run=run,
        scope=scope,
        dispatch=derive_dispatch_request_id(scope, run),
        file_approval=req["approval_id"],
        execution_object_digest=file["execution_object_digest"],
        session_binding=line_digest(link),
        action=SLOT,
        expires=file["expires_at"],
    )


def _finish(ws, obj, approval, response):
    _private(ws / "claimed")
    _require(_file(ws / "ready", 8192, private=True) == _encode(approval["proposal"]) + b"\n")
    report = _authorization(ws, obj)
    _require(report["status"] == "terminal")
    _, meta = completion(response)
    receipt = _receipt(
        obj,
        sha256_bytes(_encode(approval)),
        meta
        | dict(
            state_hash=_state_hash(ws),
            reviewer=approval["reviewer"],
            subject=approval["proposal"]["actor"],
            file_approval=obj["file_approval"],
            expiry=obj["expires"],
            proposal=approval["proposal"],
            sorted_verified=True,
            sse_hash=sha256_bytes(to_sse(response)),
            response_hash=sha256_bytes(response),
            intent=line_digest(report["intent"]),
            reserved_fen=100,
            attempts=1,
        ),
        report,
    )

    if approval["proposal"]["transport"] == "real-explicit":
        receipt.update(provenance="provider_self_report", real_cost="unknown")
    return receipt


def _record_rejection(root, transport):
    rejection = transport.rejection
    if rejection is None or os.path.lexists(root / "diagnostic"):
        return
    raw = transport.rejected_response()
    safe = False
    if type(raw) is bytes and 0 < len(raw) <= DIAGNOSTIC_RESPONSE_LIMIT:
        try:
            decode(raw)
            safe = True
        except ValueError:
            safe = False
    created = False
    meta = dict(
        validator_version=rejection["validator_version"],
        rejection_reason=rejection["reason"],
        response_retained=False,
        response_bytes=len(raw) if safe else None,
        response_sha256=None,
        review_after=(datetime.now(UTC) + timedelta(days=30)).isoformat(),
    )
    try:
        if safe and not os.path.lexists(root / "response-rejected"):
            _create(root / "response-rejected", raw.hex())
            created = True
            meta.update(
                response_retained=True,
                response_sha256=sha256_bytes(raw),
            )
        _create(root / "diagnostic", meta)
    except (OSError, ValueError):
        if created:
            try:
                (root / "response-rejected").unlink()
            except OSError:
                pass
        raise


def dispatch(root, raw, day, key, response, *, crash=None, mock=None, transport=None):
    """Dispatch once through the approved profile."""
    _require(mock is None or transport is None)
    if mock is not None:
        transport = ControlledEgress(peer=mock)
    _require(transport is None or type(transport) is ControlledEgress)
    _private(root)
    with _locked_directory(root):
        approval = _approval(root, raw, day, key)
        check_window = _window_check(approval)
        check_window()
        slot = root / SLOT
        _require(crash is None or crash in STAGES[1:] or crash == "before_provider_attempt")
        real = approval["proposal"]["transport"] == "real-explicit"
        if real:
            # Approved exception: raw response persistence is limited to the fixed
            # integer-sort/v1 synthetic task in the protected local private root.
            _require(
                approval["proposal"]["task_hash"] == sha256_bytes(TASK.encode())
                and approval["proposal"]["input_hash"] == sha256_bytes(INPUT)
                and approval["proposal"]["model"] == MODEL
                and approval["proposal"]["provider"] == "deepseek"
            )
            _require(transport is not None and transport.production and response is None)
        else:
            _require(transport is None or not transport.production)
            _require(type(response) is bytes and sha256_bytes(response) == FIXTURE)
        ws, _, req = _binding(root, approval)
        rows = {}
        auth = None
        receipt = None
        for stage in STAGES:
            if stage != "approved":
                _check(slot, rows)
            if stage == "reserved":
                ready = ws / "ready"
                _require(_file(ready, 8192, private=True) == _encode(approval["proposal"]) + b"\n")
                obj = _object(root, approval)
                result = authorization_gate.evaluate(req, workspace=ws, now=check_window())
                _require(
                    result["allowed"]
                    and result["execution_object_digest"] == obj["execution_object_digest"]
                )
                (ws / "claimed").mkdir(mode=0o700)
                _sync_directory(ws)
            if stage == "after_intent":
                restore = None
                if crash in ("after_intent", "after_consumed", "after_send_started"):
                    original = consumption._crash_point

                    def interrupt(point, target=crash, inner=original):
                        if point == target:
                            raise InterruptedError
                        inner(point)

                    consumption._crash_point = interrupt
                    restore = original
                try:
                    auth = consumption.AuthorizationCoordinator(ws).authorize_and_begin(
                        req, now=check_window
                    )
                finally:
                    if restore is not None:
                        consumption._crash_point = restore
                auth.claim_execution()
                _require(auth.execution_object_digest == obj["execution_object_digest"])
            if stage == "after_provider_attempt":
                check_window()
            if stage == "after_response":
                _require(_authorization(ws, obj)["status"] == "possibly_sent_unknown")
                now = check_window()
                _require(now < datetime.fromisoformat(obj["expires"]))
                _require(
                    _approval(root, raw, day, key) == approval and _object(root, approval) == obj
                )
                if crash == "before_provider_attempt":
                    raise InterruptedError
                if transport is not None:
                    grant = rows["after_provider_attempt"]
                    try:
                        window = approval.get("window")
                        deadline = None
                        if window is not None:
                            deadline = monotonic() + max(
                                0.0,
                                (
                                    datetime.fromisoformat(window["end"]) - check_window()
                                ).total_seconds(),
                            )
                        response = transport._send(
                            raw,
                            day,
                            approval["proposal"],
                            grant,
                            obj["dispatch"],
                            check_window=check_window,
                            deadline=deadline,
                        )
                    except Exception:
                        if real:
                            try:
                                _record_rejection(root, transport)
                            except (OSError, ValueError):
                                pass
                        raise
                if real:
                    _create(root / "response", response.hex())
                if crash == "after_provider_attempt":
                    raise InterruptedError
            if stage == "after_verify":
                _require(completion(response) == from_sse(to_sse(response)))
                _require(real or sha256_bytes(response) == FIXTURE)
            if stage == "after_terminal":
                auth.record_terminal("completed")
                receipt = _finish(ws, obj, approval, response)
            row = next(row for name, row in _journal(approval, response, receipt) if name == stage)
            if stage != "approved":
                _create(slot / stage, row)
            rows[stage] = row
            _check(slot, rows)
            if crash == stage and stage != "after_provider_attempt":
                raise InterruptedError
        return rows["after_receipt"]


def stored_response(root):
    return bytes.fromhex(decode(_file(root / "response", 16400, private=True), limit=16400))


def recover(root, raw, day, key, response=None):
    try:
        _private(root)
        with _locked_directory(root, shared=True):
            if os.path.lexists(root / "revoked"):
                return dict(
                    status="revoked", frozen_fen=100, revocation=_revocation(root, raw, day, key)
                )
            approval = _approval(root, raw, day, key)
            real = approval["proposal"]["transport"] == "real-explicit"
            if real:
                response = stored_response(root)
            else:
                _require(type(response) is bytes and sha256_bytes(response) == FIXTURE)
            ws, _, _ = _binding(root, approval)
            stored = {stage: decode(_read(root / SLOT, stage).rstrip(b"\n")) for stage in STAGES}
            verify(root, raw, day, response, stored)
            rows = dict(
                _journal(
                    approval, response, _finish(ws, _object(root, approval), approval, response)
                )
            )
            _check(root / SLOT, rows)

            return dict(
                status="response_verified" if real else "synthetic_verified",
                receipt=rows["after_receipt"],
            )
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return dict(status="unknown", frozen_fen=100)


def _validate_decision_window(decision):
    if "window" in decision:
        _require(type(decision["window"]) is dict)
        _require(normalize_window(decision["window"]) == decision["window"])


def verify(root, raw, day, response, rows):
    """Independent evidence review. Caller holds the read lock."""
    from hashlib import sha256

    from molt.bounded_run import verify as sorted_answer

    def digest(data):
        return sha256(data).hexdigest()

    decision = rows["approved"]["approval"]
    plan = decision["proposal"]
    _require(decision["reviewer"] == "reviewer" and decision["decision"] == "approve")
    _validate_decision_window(decision)
    _require(
        plan["root_hash"] == digest(bytes(root))
        and plan["snapshot_hash"] == tree_hash_from_files({"input.json": digest(INPUT)})
    )
    _require(
        plan["actor"] == "harness" and plan["action"] == SLOT and plan["provenance"] == "synthetic"
    )
    _require(
        plan["task_hash"] == digest(TASK.encode())
        and plan["fen"] == 100
        and plan["attempts"] == 1
        and plan["retries"] == 0
    )
    _require(plan["input_hash"] == digest(INPUT) and len(INPUT) == plan["input_bytes"] <= 1024)
    obj = decode(raw)
    _require(obj.pop("stream") is True and obj.pop("stream_options") == {"include_usage": True})
    _require(len(obj["messages"]) == 2 and obj["messages"][1] == dict(role="user", content=TASK))
    _require(
        obj["model"] == MODEL
        and obj["max_tokens"] == 128
        and obj["thinking"] == {"type": "disabled"}
    )
    upstream = _encode(obj | dict(stream=False))
    wire = plan["wire"]
    _require(
        wire["day"] == day.isoformat()
        and wire["opencode_sha256"] == digest(raw)
        and wire["provider_sha256"] == digest(upstream)
    )
    _require(
        len(raw) == wire["opencode_bytes"] <= 4096
        and len(upstream) == wire["provider_bytes"] <= 4096
    )
    identity = previous = digest(_encode(decision))
    for stage in STAGES:
        row = rows[stage]
        _require(
            row["previous"] == previous
            and row["consumption_id"] == identity
            and row["stage"] == stage
        )
        previous = digest(_encode(row))
    final = rows["after_receipt"]
    _require(
        rows["reserved"]["reserved_fen"] == final["retained_fen"] == 100 and final["retries"] == 0
    )
    _require(rows["after_provider_attempt"]["attempt_limit"] == 1)
    _require(rows["after_provider_attempt"]["grant"] == final["receipt"]["dispatch"])
    real = plan["transport"] == "real-explicit"
    if real:
        _require(plan == proposal(root, raw, day) and response == stored_response(root))
        _require(completion(response) == from_sse(to_sse(response)))
    else:
        _require(plan["transport"] == "synthetic-only" and digest(response) == FIXTURE)
    _require(digest(response) == rows["after_response"]["response_hash"])
    result = final["receipt"]["result"]
    parsed = decode(response)
    usage = parsed["usage"]
    _require(
        usage["prompt_tokens"] + usage["completion_tokens"] == usage["total_tokens"]
        and usage["completion_tokens"] <= 128
    )
    answer = parsed["choices"][0]["message"]["content"].encode()
    _require(sorted_answer(INPUT, answer) and result["content_hash"] == digest(answer))
    _require(result["usage"] == usage and result["response_hash"] == digest(response))
    _require(
        result["usage_source"] == "provider_self_report"
        and result["provider_model"] == parsed["model"]
    )
    _require(result["provider_model_version"] == "unknown" and result["cost"] == "unknown")
    receipt = final["receipt"]
    ws, scope, request = _binding(root, decision)
    _require(result["proposal"] == plan and result["file_approval"] == request["approval_id"])
    _require(result["subject"] == plan["actor"] and result["reviewer"] == decision["reviewer"])
    _require(result["sorted_verified"] is True and result["sse_hash"] == digest(to_sse(response)))
    _private(ws)
    _require(result["state_hash"] == _state_hash(ws))
    report = consumption.recover_authorization(ws, request["run_id"], scope=scope)
    _require(report["ledger_status"] == "intact" and report["terminal_status"] == "completed")
    _require(report["approval_id"] == request["approval_id"])
    _require(receipt["execution_object"] == report["execution_object_digest"])
    _require(receipt["session_binding"] == report["session_binding_record_digest"])
    _require(receipt["dispatch"] == derive_dispatch_request_id(scope, request["run_id"]))
    _require(receipt["consumption"] == line_digest(report["consumption"]))
    _require(receipt["terminal"] == line_digest(report["events"][-1]))
    _require(result["intent"] == line_digest(report["intent"]))
    _require(rows["after_response"]["attempts" if real else "synthetic_attempts"] == 1)
    _require(result["attempts"] == 1 and result["reserved_fen"] == 100)
    _require(receipt["real_cost"] == ("unknown" if real else 0) and final["cost"] == "unknown")
    _require(
        final["receipt"]["approval"] == identity
        and final["receipt"]["provenance"] == ("provider_self_report" if real else "synthetic")
    )
    return True


_MISSING = object()


def _stored_window(root):
    slot = root / SLOT
    if not os.path.lexists(slot / "approved"):
        return None
    row = decode(_read(slot, "approved"))
    approval = row.get("approval") if isinstance(row, dict) else None
    if not isinstance(approval, dict) or "window" not in approval:
        return None
    return normalize_window(approval["window"])


def _stored_decision(root, raw, day, key):
    return _decision(root, raw, day, key, _stored_window(root))


def _approval(root, raw, day, key, window=_MISSING):
    _private(root / SLOT)
    _require(not os.path.lexists(root / "revoked"))
    if window is _MISSING:
        window = _stored_window(root)
    return _decision(root, raw, day, key, window)


def _revocation(root, raw, day, key):
    approval = _stored_decision(root, raw, day, key)
    _require(_read(root / SLOT, "approved") == _encode(next(_journal(approval, None))[1]) + b"\n")
    data = _file(root / "revoked", 2048, private=True)
    record = decode(data)
    body = record["body"]
    _require(set(body) == {"actor", "reason", "utc", "approval", "claimed"})
    _require(body["claimed"] is os.path.lexists(root / SLOT / "state" / "claimed"))
    _require(
        body["actor"] in ("reviewer", "operator")
        and body["reason"] in ("stop", "expired", "incident")
    )
    _require(body["approval"] == sha256_bytes(_encode(approval)))
    _require(datetime.fromisoformat(body["utc"]).tzinfo == UTC)
    _require(
        record == dict(body=body, digest=sha256_bytes(_encode(body)))
        and data == _encode(record) + b"\n"
    )
    return record


def revoke(root, raw, day, key, *, actor, reason):
    _private(root)
    _require(actor in ("reviewer", "operator") and reason in ("stop", "expired", "incident"))
    with _locked_directory(root):
        approval = _approval(root, raw, day, key)
        identity = sha256_bytes(_encode(approval))
        _require(
            _read(root / SLOT, "approved") == _encode(next(_journal(approval, None))[1]) + b"\n"
        )
        body = dict(
            actor=actor,
            reason=reason,
            utc=datetime.now(UTC).isoformat(),
            approval=identity,
            claimed=os.path.lexists(root / SLOT / "state" / "claimed"),
        )
        _create(root / "revoked", dict(body=body, digest=sha256_bytes(_encode(body))))
        return _revocation(root, raw, day, key)
