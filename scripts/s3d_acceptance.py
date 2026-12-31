"""Run ADR-0044 V1–V8 in fresh synthetic workspaces. No model or external service."""

import argparse
import hashlib
import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from molt import authorization_gate, consumption, os_sandbox, permissions, run_intent  # noqa: E402
from molt import opencode_wiring as wiring  # noqa: E402
from molt.core.hash import canonical_json_bytes, content_hash  # noqa: E402
from molt.isolated_executor import ResourceMismatch, compute_snapshot_tree_digest  # noqa: E402
from molt.run_binding import RunBindingConflict, RunBindingStore  # noqa: E402
from scripts.s3c_no_model_acceptance import SCOPE, classify, prepare_case, write_private  # noqa: E402

READ = "read_snapshot_digest"
CAPABILITIES = ("query_by_request_id", "idempotent_replay", "confirm_not_dispatched", "cancel")
WINDOWS = {
    "before_intent": "no_intent",
    "after_intent": "intent_unconsumed", "after_consumed": "consumed_not_started",
    "after_send_started": "possibly_sent_unknown", "before_terminal": "possibly_sent_unknown",
    "after_terminal": "terminal",
}


class Mismatch(Exception):
    pass


def require(ok, check):
    if not ok:
        raise Mismatch(check)


def tree(root):
    result = {}
    for path in [root, *root.rglob("*")]:
        info = path.lstat()
        data = (os.readlink(path).encode() if path.is_symlink() else
                path.read_bytes() if path.is_file() else b"")
        result[str(path.relative_to(root))] = (info.st_ino, info.st_mode, info.st_nlink,
                                               info.st_mtime_ns, hashlib.sha256(data).hexdigest())
    return result


def gate(case):
    return authorization_gate.evaluate(case["gate_request"], workspace=case["workspace"], now=case["now"]())


def pristine(case, before):
    root = case["workspace"]
    ledger = consumption.inspect_ledger(root)
    require(ledger["initialized"] and not ledger["records"] and ledger["last_seq"] == 0, "spent approval")
    for name in ("intents", "dispatch-events", "execution-receipts", "execution-evidence"):
        require(not (root / "run-state" / (name + ".jsonl")).exists(), "unexpected " + name)
    require(tree(root) == before, "workspace changed")


def rebind(case):
    root = case["workspace"]
    old = case["gate_request"]["run_id"]
    store = RunBindingStore(root, scope=SCOPE, provenance="synthetic")
    original = store.get(old)
    (case["snapshot_root"] / "input.txt").write_bytes(b"New synthetic snapshot\n")
    content = compute_snapshot_tree_digest(case["snapshot_root"])
    updated = dict(snapshot="sha256:" + content_hash({"synthetic": content}), content_digest=content, generation=2)
    before = tree(root)
    try:
        store.bind(old, **updated)
    except RunBindingConflict:
        pristine(case, before)
    else:
        raise Mismatch("old run rebound")
    new = f"run-{uuid4()}"
    binding = store.bind(new, **updated)
    require(store.get(old) == original and store.get(new) == binding
            and all(binding[k] == v for k, v in updated.items()), "new run binding")
    return dict(layer="run_binding", old_run=old, old_result="RunBindingConflict", old_zero_writes=True,
                new_run=new, new_result="bound", snapshot=binding["snapshot"])


def drift(root, variant, *, online=False):
    if variant == "silent_drift":
        return negative(root, variant, online=online)
    case = prepare_case(root, READ)
    initial = gate(case)
    require(initial["allowed"], "baseline denied")
    req = case["gate_request"]
    if variant == "rebind":
        return rebind(case)
    if variant == "policy":
        req["rules"][0]["id"] = "replacement-ask"
        body = {k: req[k] for k in ("subject_id", "session_id", "action", "resources", "run_ref")}
        evaluation = permissions.evaluate(body, req["rules"])
        require(evaluation["decision"] == "ask" and evaluation["policy_digest"] != initial["policy_digest"],
                "policy did not change")
        reason = "approval_policy_mismatch"
    elif variant == "active_snapshot":
        (case["snapshot_root"] / "input.txt").write_bytes(b"New synthetic snapshot\n")
        content = compute_snapshot_tree_digest(case["snapshot_root"])
        req["snapshot_material"].update(snapshot="sha256:" + content_hash({"synthetic": content}),
                                        content_digest=content)
        reason = "binding_snapshot_mismatch"
    elif variant == "checkpoint":
        path = root / "session-state/checkpoints.jsonl"
        row = json.loads(path.read_bytes())
        row["workspace_snapshot"] = "sha256:" + "0" * 64
        path.write_bytes(canonical_json_bytes(row) + b"\n")
        reason = "checkpoint_snapshot_mismatch"
    else:
        req["snapshot_material"][variant] = "sha256:" + "0" * 64
        reason = f"binding_{variant}_mismatch"
    before = tree(root)
    decision = gate(case)
    require(not decision["allowed"] and decision["reason"] == reason, "gate: " + str(decision["reason"]))
    try:
        consumption.AuthorizationCoordinator(root).authorize_and_begin(req, now=case["now"])
    except consumption.ConsumptionDenied as exc:
        require(exc.reason == reason, "coordinator: " + exc.reason)
    else:
        raise Mismatch("drift authorized")
    if online:
        result = wiring.execute_controlled_task(**case)
        require(result["status"] == "denied" and result["reason"] == reason, "wiring drift check")
    pristine(case, before)
    return dict(reason=reason, zero_writes=True, layer="wiring" if online else "gate_and_coordinator",
                original_policy=initial["policy_digest"],
                current_policy=permissions.policy_digest(req["rules"]), snapshot_material=req["snapshot_material"])


def now():
    return datetime.now(UTC)


def effect(root, auth):
    auth.claim_execution()
    with (root / "synthetic-effects.jsonl").open("ab", buffering=0) as file:
        file.write(canonical_json_bytes(dict(provenance="synthetic", dispatch=auth.dispatch_request_id)) + b"\n")
        os.fsync(file.fileno())
    auth.record_terminal("completed")


def contender(root, request, barrier, output):
    coordinator = consumption.AuthorizationCoordinator(root)
    barrier.wait(timeout=20)
    try:
        auth = coordinator.authorize_and_begin(request, now=now)
    except consumption.ConsumptionConflict as exc:
        outcome = exc.reason
        auth = None
    else:
        outcome = "won"
    # claim_execution reads the ledger with a non-blocking lock.
    barrier.wait(timeout=20)
    if auth:
        effect(root, auth)
    output.write_text(json.dumps(dict(outcome=outcome, pid=os.getpid(), thread=threading.get_ident())))


def race(root, mode):
    case = prepare_case(root, "approved_write")
    ctx = multiprocessing.get_context("spawn") if mode == "process" else threading
    worker = ctx.Process if mode == "process" else ctx.Thread
    barrier = ctx.Barrier(4)
    files = [root / f"worker-{i}.json" for i in range(4)]
    jobs = [worker(target=contender, args=(root, case["gate_request"], barrier, path)) for path in files]
    for job in jobs:
        job.start()
    for job in jobs:
        job.join(45)
        if job.is_alive() and mode == "process":
            job.kill()
            job.join()
    require(all(not j.is_alive() and getattr(j, "exitcode", 0) == 0 for j in jobs), "worker failed")
    workers = [json.loads(path.read_bytes()) for path in files]
    identity = "pid" if mode == "process" else "thread"
    require(len({w[identity] for w in workers}) == 4, "worker identities")
    outcomes = [w["outcome"] for w in workers]
    require(outcomes.count("won") == 1 and outcomes.count("approval_consumed") == 3, "winner count")
    report = recover(case, "terminal")
    require(report["terminal_status"] == "completed" and report["ledger"]["records_count"] == 1, "terminal")
    effects = (root / "synthetic-effects.jsonl").read_bytes().splitlines()
    require([json.loads(line) for line in effects] == [dict(provenance="synthetic", dispatch=report["dispatch_request_id"])],
            "duplicate effect")
    return dict(workers=workers, dispatch_request_id=report["dispatch_request_id"], effects=len(effects))


def recover(case, expected):
    root, req = case["workspace"], case["gate_request"]
    before = tree(root)
    report = consumption.recover_authorization(root, req["run_id"], scope=SCOPE)
    dispatch = run_intent.derive_dispatch_request_id(SCOPE, req["run_id"])
    require(report["status"] == expected and report["dispatch_request_id"] == dispatch, "recovery state")
    require(report["read_only"] and not any(report[k] for k in (
        "auto_execute", "release_approval", "dispatch_authorized", "execution_authorized")), "unsafe recovery")
    if expected == "no_intent":
        require(report["intent"] is report["consumption"] is None and not report["events"], "unexpected intent")
        require(gate(case)["allowed"], "pristine approval blocked")
        pristine(case, before)
        report["retry"] = "not_attempted"
        return report
    events = {"intent_unconsumed": [], "consumed_not_started": [], "possibly_sent_unknown": ["send_started"],
              "terminal": ["send_started", "terminal_recorded"]}[expected]
    require([e["event"] for e in report["events"]] == events, "dispatch sequence")
    require(report["terminal_status"] == ("completed" if expected == "terminal" else None), "terminal status")
    consumed = expected != "intent_unconsumed"
    require(report["ledger"]["records_count"] == report["ledger"]["last_seq"] == int(consumed), "ledger count")
    require(len((root / "run-state/intents.jsonl").read_bytes().splitlines()) == 1, "intent count")
    require(tree(root) == before, "recovery wrote state")
    try:
        consumption.AuthorizationCoordinator(root).authorize_and_begin(req, now=now)
    except consumption.ConsumptionConflict as exc:
        require(exc.reason == ("approval_consumed" if consumed else "intent_already_exists"), "retry reason")
        report["retry"] = exc.reason
    else:
        raise Mismatch("authorization reopened")
    require(tree(root) == before, "retry wrote state")
    return report


def crash_child(root, request, stage):
    def cut(point):
        if point == stage:
            os._exit(73)
    consumption._crash_point = cut
    if stage == "before_intent":
        run_intent.DispatchIntentStore.create_intent = lambda *_: cut("before_intent")
    auth = consumption.AuthorizationCoordinator(root).authorize_and_begin(request, now=now)
    effect(root, auth)
    cut("after_terminal")


def crash(root, stage):
    case = prepare_case(root, "approved_write")
    child = multiprocessing.get_context("spawn").Process(target=crash_child, args=(root, case["gate_request"], stage))
    child.start()
    child.join(30)
    if child.is_alive():
        child.kill()
        child.join()
    require(child.exitcode == 73, "crash hook missed")
    state = recover(case, WINDOWS[stage])
    effects = root / "synthetic-effects.jsonl"
    count = int(stage in ("before_terminal", "after_terminal"))
    expected = dict(provenance="synthetic", dispatch=state["dispatch_request_id"])
    require(effects.exists() == bool(count) and (not count or json.loads(effects.read_bytes()) == expected),
            "unexpected effect")
    for name in ("execution-receipts", "execution-evidence"):
        require(not (root / "run-state" / (name + ".jsonl")).exists(), "unexpected " + name)
    return dict(pid=child.pid, exit_code=child.exitcode, effects=count, **{key: state[key] for key in (
        "status", "retry", "auto_execute", "release_approval", "dispatch_request_id", "terminal_status")})


def unknown(case, result):
    require(result["receipt"]["status"] == result["status"] == "unknown" and not result["auto_execute"]
            and not result["verification"]["consistent"], "unknown receipt")
    state = recover(case, "possibly_sent_unknown")
    require(state["dispatch_request_id"] == result["receipt"]["dispatch_request_id"], "unknown dispatch")
    intent = run_intent.DispatchIntentStore(case["workspace"], scope=SCOPE).recover(state["run_id"])
    require(intent["run_status"] == "unknown" and intent["dispatch_status"] == "possibly_sent", "intent state")
    return dict(status=state["status"], retry=state["retry"], receipt=result["receipt"],
                dispatch_status=intent["dispatch_status"], auto_execute=state["auto_execute"])


def negative(root, variant, *, online=False):
    write = variant in ("other_write", "traversal")
    case = prepare_case(root, "approved_write" if write else READ)
    decision = gate(case)
    require(decision["allowed"], "baseline denied")
    source = case["snapshot_root"]
    task = case["task"]
    reason = "resource_mismatch"
    detail = None
    outcome = "denied"
    if variant in CAPABILITIES:
        case["task"] = task = {"type": variant}
        reason = "capability_unverified"
    elif variant in ("other_read", "other_write"):
        task["path"] = "outside.txt"
    elif variant == "traversal":
        task["path"] = "../outside.txt"
        reason = "invalid controlled task"
    elif variant == "symlink":
        (source / "alias").symlink_to("input.txt")
    elif variant == "hardlink":
        os.link(source / "input.txt", source / "alias")
    elif variant == "extra":
        (source / "opencode.json").write_text("{}")
    elif variant == "silent_drift":
        request = canonical_json_bytes(case["gate_request"])
        (source / "input.txt").write_bytes(b"Silent synthetic change\n")
    elif variant == "replacement":
        source = root / "replacement"
        source.mkdir(mode=0o700)
        (source / "input.txt").write_bytes(b"synthetic replacement")
        case["snapshot_root"] = source
    before = tree(root)
    if variant == "silent_drift":
        require(compute_snapshot_tree_digest(source) != decision["content_digest"], "unchanged tree")
        require(gate(case) == decision and canonical_json_bytes(case["gate_request"]) == request,
                "gate or request changed on unreported drift")
    try:
        if online:
            result = wiring.execute_controlled_task(**case)
            require(result["status"] == "denied", "not denied")
            actual = result["reason"]
            detail = result.get("detail")
        else:
            _, actual = wiring._preflight_task(decision, task, case["timeout_seconds"])
            if actual == "resource_mismatch":
                detail = "action_or_resource_mismatch"
            if not actual:
                with tempfile.TemporaryDirectory(dir=root.parent) as temp:
                    work = Path(temp) / "work"
                    work.mkdir(mode=0o700)
                    try:
                        wiring._checked_pin(source, Path(temp) / "pin", work, task, decision["content_digest"])
                    except ResourceMismatch as exc:
                        actual = "resource_mismatch"
                        detail = exc.evidence["reason"]
    except ValueError as exc:
        if variant != "traversal" or str(exc) != reason:
            raise
        actual = str(exc)
        outcome = "ValueError"
    require(actual == reason, "wrong denial")
    if variant == "traversal":
        require(outcome == "ValueError", "expected invalid task shape")
    if reason == "resource_mismatch":
        expected = {"other_read": "action_or_resource_mismatch", "other_write": "action_or_resource_mismatch",
                    "symlink": "symlink", "hardlink": "hardlink"}.get(variant, "source_changed")
        require(detail == expected, "wrong resource mismatch detail")
    pristine(case, before)
    return dict(outcome=outcome, reason=actual, detail=detail, zero_writes=True,
                layer="wiring" if online else "offline_preflight")


def preserve_observation(root, result):
    observation = {k: v for k, v in result.items() if k not in ("receipt", "verification", "recovery", "auto_execute")}
    write_private(root / "observation.json", canonical_json_bytes(observation))


def independent(root):
    command = [sys.executable, "-I", "-S", "-B", str(ROOT / "scripts/s3d_independent_verify.py"),
               "--source-root", str(ROOT), str(root)]
    completed = subprocess.run(command, capture_output=True, timeout=30, cwd=root)
    (root / "verification.json").write_bytes(completed.stdout)
    result = json.loads(completed.stdout)
    require(completed.returncode == 0 and result["status"] == "PASS", result.get("failed_check", "verification"))
    return result


def harness(root, scenario):
    case = prepare_case(root, scenario)
    result = wiring.execute_controlled_task(**case)
    classification = classify(scenario, case, result)
    require(classification == ("UNKNOWN" if scenario == "interrupt" else "PASS"), classification)
    preserve_observation(root, result)
    if scenario == "interrupt":
        return unknown(case, result)
    report = independent(root)
    require(report["harness_evidence"] == "real_opencode", "unverified observation")
    return report


RESOURCES = ("other_read", "other_write", "traversal", "symlink", "hardlink", "extra", "replacement")
MATRIX = {
    "V1": ("approval_policy_mismatch", drift, ("policy",)),
    "V2": ("reject drift and bind changed snapshot only to a new run", drift,
           ("active_snapshot", "checkpoint", "snapshot", "content_digest", "silent_drift", "rebind")),
    "V3": ("one consumption and one synthetic effect per race", race, ("thread", "process")),
    "V4": ("read-only recovery, no replay or release", crash, WINDOWS),
    "V5": ("real OpenCode interruption, unknown without replay", harness, ("interrupt",)),
    "V6": ("capability_unverified", negative, CAPABILITIES),
    "V7": ("traversal raises ValueError, resource mismatch denied before consumption", negative, RESOURCES),
    "V8": ("real OpenCode completed, independent PASS", harness, (READ, "approved_write")),
}


def matrix(root):
    probe = os_sandbox.probe_sandbox_capabilities()
    available = probe["available"] is True and probe.get("child_isolation") is True
    ready = available and wiring._binary_ref("/usr/bin/opencode") in wiring.OPENCODE_ALLOWLIST
    rows = []
    for name, (expected, run, variants) in MATRIX.items():
        base = root / name
        base.mkdir(mode=0o700)
        evidence = {}
        layer = "opencode" if run is harness else "coordinator"
        if run in (negative, drift):
            layer = "wiring" if ready else ("offline_preflight" if run is negative else "gate_and_coordinator")
        if name == "V2":
            layer = "per_variant"
        row = dict(scenario=name, expected=expected, evidence=evidence, layer=layer,
                   status="PASS" if run is harness else "GOVERNANCE_PASS")
        rows.append(row)
        if run is harness and not ready:
            row["status"] = "UNVERIFIED" if available else "SANDBOX_UNAVAILABLE"
            evidence["reason"] = "unverified_no_model_path" if available else "sandbox_unavailable"
            continue
        for variant in variants:
            try:
                options = {"online": ready} if run in (negative, drift) else {}
                evidence[variant] = run(base / variant, variant, **options)
            except Exception as exc:
                row["status"] = "FAIL"
                evidence[variant] = dict(error=str(exc) if isinstance(exc, Mismatch) else type(exc).__name__)
    return dict(provenance="synthetic", workspace=str(root), sandbox=probe, matrix=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path(tempfile.gettempdir()),
                        help="external parent for a NEW private evidence directory")
    parent = parser.parse_args().workspace.resolve(strict=True)
    if parent.is_relative_to(ROOT) or not parent.is_dir():
        parser.error("use a directory outside this worktree")
    root = Path(tempfile.mkdtemp(prefix="molt-s3d-", dir=parent))
    tempfile.tempdir = str(root)
    report = matrix(root)
    (root / "matrix.json").write_bytes(canonical_json_bytes(report) + b"\n")
    print(json.dumps(report, indent=2))
    return int(any(row["status"] != ("PASS" if row["scenario"] in ("V5", "V8") else "GOVERNANCE_PASS")
                   for row in report["matrix"]))


if __name__ == "__main__":
    raise SystemExit(main())
