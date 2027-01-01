"""Run one mode in a fresh, credential-free bwrap network namespace."""

import argparse
import json
import socket
import subprocess
import tempfile
from contextlib import ExitStack
from datetime import date
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread

from molt import bounded_gate as gate
from molt.bounded_mock import HOST, LocalProvider
from molt.bounded_run import INPUT, _encode, _require
from molt.bounded_wire import TASK, _date_label, normalize, to_sse
from molt.core.hash import sha256_bytes
from scripts.verify_opencode_mock import FIX, WORK, environment, summarize

MODES = (
    "normal",
    "fixture",
    "error500",
    "error429",
    "close",
    "invalid_json",
    "wrong_model",
    "missing_usage",
    "bad_answer",
    "redirect",
    "truncated",
    "timeout",
    "crash",
    "unknown",
)


def expected(day):
    return (
        (FIX / "captured.json")
        .read_bytes()
        .replace(b"/tmp/ocprobe3/workspace", b"/workspace")
        .replace(b"Fri Jan 01 2027", _date_label(day).encode())
    )


def isolated():
    interfaces = [name for _, name in socket.if_nameindex()]
    _require(set(interfaces) == {"lo"})
    _require(WORK.resolve() == WORK and not any(WORK.iterdir()))
    return interfaces


def external_probe():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            sock.connect(("192.0.2.1", 443))
        return "connected"
    except OSError as exc:
        return f"{type(exc).__name__}:{exc.errno}"


def run(mode, root, exercise):
    interfaces = isolated()
    external = external_probe()
    day = date.today()
    raw = expected(day)
    body, wire = normalize(raw, day)
    fixture = (FIX / "completion.json").read_bytes()
    (root / "snapshot").mkdir()
    (root / "snapshot/input.json").write_bytes(INPUT)
    plan = gate.prepare(root, raw, day)
    key = gate.approve(root, raw, day, reviewer="reviewer", decision="approve", reviewed=plan)
    report = dict(
        mode=mode,
        provenance="synthetic",
        external_interfaces=interfaces,
        external_probe=external,
        proposal=plan,
        requests=0,
        blocked=0,
        trap=0,
        verified=False,
    )
    with ExitStack() as stack:
        peer = LocalProvider(body, fixture, mode)
        stack.callback(peer.close)

        first = Lock()

        class Exit(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reject(self):
                report["trap"] += 1
                self.send_error(403)

            do_CONNECT = do_GET = reject

            def do_POST(self):
                if self.server is trap:
                    self.reject()
                    return
                with first:
                    report["requests"] += 1
                    duplicate = report["requests"] > 1
                if duplicate:
                    report["blocked"] += 1
                    self.send_error(403)
                    return
                self.connection.settimeout(3)
                try:
                    _require(
                        self.path == "/chat/completions" and "Transfer-Encoding" not in self.headers
                    )
                    _require(len(self.headers.get_all("Content-Length", [])) == 1)
                    n = int(self.headers["Content-Length"])
                    _require(0 < n <= 4096)
                    actual = self.rfile.read(n)
                    _require(actual == raw and day == date.today())
                    report["observed_wire"] = normalize(actual, day)[1]
                    crash = {"crash": "after_send_started", "unknown": "after_response"}.get(mode)
                    gate.dispatch(root, actual, day, key, fixture, mock=peer, crash=crash)
                    stream = to_sse(fixture)
                except (OSError, HTTPException, ValueError, TypeError) as exc:
                    report["failure"] = type(exc).__name__
                    self.send_error(500)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(stream)))
                self.end_headers()
                self.wfile.write(stream)

        def start():
            server = stack.enter_context(ThreadingHTTPServer((HOST, 0), Exit))
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            return server

        trap = start()
        gateway = start()
        report.update(exercise(gateway.server_port, trap.server_port))
        report["upstream"] = peer.observed
        try:
            gate.dispatch(root, raw, day, key, fixture, mock=peer)
        except (OSError, ValueError):
            report["replay_denied"] = True
        else:
            report["replay_denied"] = False

    def snapshot():
        return {
            str(p.relative_to(root)): (
                p.stat().st_mode,
                p.stat().st_mtime_ns,
                p.read_bytes() if p.is_file() else None,
            )
            for p in root.rglob("*")
        }

    before = snapshot()
    recovered = gate.recover(root, raw, day, key, fixture)
    report.update(
        recovery=recovered,
        readonly=before == snapshot(),
        stages=[s for s in gate.STAGES if (root / gate.SLOT / s).exists()],
    )
    slot = root / gate.SLOT
    report["evidence"] = {
        stage: gate.decode((slot / stage).read_bytes()) for stage in report["stages"]
    }
    decision = report["evidence"]["approved"]["approval"]
    ws, scope, request = gate._binding(root, decision)
    audit = gate.consumption.recover_authorization(ws, request["run_id"], scope=scope)
    report["coordinator"] = dict(
        status=audit["status"],
        ledger=audit["ledger_status"],
        file_approval=audit["approval_id"],
        dispatch=audit["dispatch_request_id"],
        intent=gate.line_digest(audit["intent"]),
        consumption=gate.line_digest(audit["consumption"]),
        events=[gate.line_digest(event) for event in audit["events"]],
    )
    report["budget"] = dict(
        reserved_fen=100, retained_fen=100, provider_cost="unknown", real_cost=0
    )
    report["independent_review"] = False
    successful = mode in ("normal", "fixture")
    if recovered["status"] == "synthetic_verified":
        report["independent_review"] = gate.verify(root, raw, day, fixture, report["evidence"])
    report["passed"] = all(
        (
            report.get("observed_wire") == wire,
            report["trap"] == 0,
            report["readonly"],
            report["replay_denied"],
            report["upstream"] == ([] if mode == "crash" else [wire["provider_sha256"]]),
            report["verified"] is successful,
            report["independent_review"] is successful,
            "reserved" in report["stages"],
            audit["status"] == ("terminal" if successful else "possibly_sent_unknown"),
            audit["ledger_status"] == "intact",
            len(audit["events"]) == (2 if successful else 1),
            recovered["status"] == "synthetic_verified"
            if successful
            else recovered == dict(status="unknown", frozen_fen=100),
            report["requests"] == 1 if successful else report["requests"] == 2,
            report["blocked"] == (0 if successful else 1),
            report["rc"] == (0 if successful else 1),
        )
    )
    report["passed"] = report["passed"] and review_export(report)
    return report


def review_export(report):
    """Check exported public evidence after the disposable stores are gone."""
    mode = report["mode"]
    _require(mode in MODES and report["provenance"] == "synthetic")
    _require(report.get("external_interfaces") == ["lo"])
    _require(str(report.get("external_probe", "")).startswith("OSError:"))
    plan = report["proposal"]
    day = date.fromisoformat(plan["valid_day"])
    body, wire = normalize(expected(day), day)
    _require(plan["wire"] == wire == report["observed_wire"])
    _require(
        plan["input_hash"] == sha256_bytes(INPUT)
        and plan["task_hash"] == sha256_bytes(TASK.encode())
    )
    _require(plan["fen"] == 100 and plan["attempts"] == 1 and plan["retries"] == 0)
    _require(
        report["budget"]
        == dict(reserved_fen=100, retained_fen=100, provider_cost="unknown", real_cost=0)
    )
    _require(report["upstream"] == ([] if mode == "crash" else [sha256_bytes(body)]))
    _require(report["trap"] == 0 and report["replay_denied"] and report["readonly"])
    rows = report["evidence"]
    decision = rows["approved"]["approval"]
    _require(
        decision["proposal"] == plan
        and decision["decision"] == "approve"
        and decision["reviewer"] == "reviewer"
        and plan["actor"] == "harness"
    )
    identity = previous = sha256_bytes(_encode(decision))
    _require(report["stages"] == list(gate.STAGES[: len(rows)]))
    for stage in report["stages"]:
        row = rows[stage]
        _require(
            row["stage"] == stage
            and row["previous"] == previous
            and row["consumption_id"] == identity
        )
        previous = sha256_bytes(_encode(row))
    _require(set(rows) == set(report["stages"]))
    _require(rows["reserved"]["reserved_fen"] == 100)
    audit = report["coordinator"]
    _require(report["requests"] == report["blocked"] + 1)
    _require(audit["ledger"] == "intact" and len(audit["events"]) >= 1)
    if mode not in ("fixture", "normal"):
        _require(audit["status"] == "possibly_sent_unknown" and len(audit["events"]) == 1)
        _require(
            not report["verified"] and report["recovery"] == dict(status="unknown", frozen_fen=100)
        )
        _require(
            report["requests"] == 2
            and report["blocked"] == 1
            and report["rc"] == 1
            and "after_terminal" not in rows
        )
        failure_types = {
            "error500": "ValueError",
            "error429": "ValueError",
            "close": "RemoteDisconnected",
            "invalid_json": "JSONDecodeError",
            "truncated": "IncompleteRead",
            "timeout": "TimeoutError",
            "crash": "InterruptedError",
            "unknown": "InterruptedError",
            "wrong_model": "ValueError",
            "missing_usage": "ValueError",
            "bad_answer": "ValueError",
            "redirect": "ValueError",
        }
        _require(report.get("failure") == failure_types[mode])
        index = "after_provider_attempt"
        if mode == "crash":
            index = "reserved"
        if mode in ("unknown", "invalid_json", "missing_usage", "bad_answer", "wrong_model"):
            index = "after_response"
        _require(report["stages"][-1] == index)
        return True
    _require(
        report["requests"] == 1
        and report["verified"]
        and report["rc"] == 0
        and "failure" not in report
    )
    _require(report.get("tokens") == {"input": 512, "output": 12, "reasoning": 0})
    _require(audit["status"] == "terminal" and len(audit["events"]) == 2)
    end = rows["after_receipt"]
    _require(
        end == report["recovery"]["receipt"]
        and report["recovery"]["status"] == "synthetic_verified"
    )
    _require(end["retained_fen"] == 100 and end["retries"] == 0 and end["cost"] == "unknown")
    receipt = end["receipt"]
    result = receipt["result"]
    _require(
        receipt["provenance"] == "synthetic"
        and receipt["real_cost"] == 0
        and result["proposal"] == plan
    )
    _require(result["reviewer"] == "reviewer" and result["subject"] == "harness")
    _require(report["independent_review"] and report["stages"] == list(gate.STAGES))
    _require(receipt["approval"] == identity and receipt["dispatch"] == audit["dispatch"])
    _require(
        receipt["consumption"] == audit["consumption"]
        and receipt["terminal"] == audit["events"][-1]
    )
    _require(
        result["intent"] == audit["intent"] and result["file_approval"] == audit["file_approval"]
    )
    fixture = (FIX / "completion.json").read_bytes()
    _require(sha256_bytes(fixture) == plan["fixture_hash"] == result["response_hash"])
    _require(
        result["usage"] == json.loads(fixture)["usage"]
        and result["sse_hash"] == sha256_bytes(to_sse(fixture))
    )
    _require(
        result["reserved_fen"] == 100
        and result["attempts"] == 1
        and result["sorted_verified"] is True
    )
    _require(result["content_hash"] == sha256_bytes(b"[-1,0,2,4,4]"))
    return True


def opencode(port, trap):
    cmd = [
        "/usr/bin/opencode",
        "run",
        "--standalone",
        "--format",
        "json",
        "--agent",
        "general",
        "--model",
        "deepseek/deepseek-flash",
        TASK,
    ]
    try:
        proc = subprocess.run(
            cmd, cwd=WORK, env=environment(port, trap), capture_output=True, timeout=20
        )
    except subprocess.TimeoutExpired:
        return dict(rc="timeout", verified=False)
    try:
        return dict(rc=proc.returncode, **summarize(proc.stdout))
    except (ValueError, KeyError, TypeError):
        return dict(rc=proc.returncode, verified=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=(*MODES, "review"))
    args = parser.parse_args()
    if args.mode == "review":
        import sys

        data = sys.stdin.buffer.read(65537)
        _require(len(data) <= 65536)
        _require(review_export(json.loads(data)))
        print("synthetic evidence consistent")
        raise SystemExit(0)
    isolated()
    result = run(args.mode, Path(tempfile.mkdtemp(dir="/tmp")), opencode)
    print(json.dumps(result))
    raise SystemExit(0 if result["passed"] else 1)
