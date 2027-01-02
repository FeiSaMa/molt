"""Explicit offline reviewer entry. Identifiers are synthetic roles."""

import argparse
import json
from datetime import date
from pathlib import Path

from molt import bounded_gate as gate
from molt.bounded_run import _encode, _require
from molt.bounded_wire import TASK, _date_label
from molt.core.hash import sha256_bytes
from scripts.verify_opencode_mock import FIX


def preview(root, day, key, reviewer, window=None):
    _require(reviewer == "reviewer")
    decision = gate._decision(root, expected(day), day, key, window)
    _, scope, request = gate._binding(root, decision)
    plan = dict(
        task="integer-sort/v1",
        instruction=TASK,
        decision=decision,
        run=request["run_id"],
        dispatch=gate.derive_dispatch_request_id(scope, request["run_id"]),
        file_approval=request["approval_id"],
        confirm=sha256_bytes(_encode(decision)),
    )
    if "window" in decision:
        plan["window"] = decision["window"]
    return plan


def confirm(root, day, key, reviewer, digest, window=None):
    plan = preview(root, day, key, reviewer, window)
    _require(day == date.today() and digest == plan["confirm"])
    return gate.approve(
        root,
        expected(day),
        day,
        reviewer=reviewer,
        decision="approve",
        reviewed=plan["decision"]["proposal"],
        key=key,
        window=window,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["preview", "approve", "revoke"])
    parser.add_argument("root", type=Path)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("key")
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--confirm")
    parser.add_argument("--reason", choices=["stop", "expired", "incident"])
    parser.add_argument("--window-start")
    parser.add_argument("--window-end")
    args = parser.parse_args()
    if (args.window_start is None) != (args.window_end is None):
        parser.error("--window-start and --window-end must be supplied together")
    window = gate.normalize_window(
        {"start": args.window_start, "end": args.window_end}
    ) if args.window_start is not None else None
    if args.action == "revoke":
        print(
            json.dumps(
                gate.revoke(
                    args.root,
                    expected(args.day),
                    args.day,
                    args.key,
                    actor=args.reviewer,
                    reason=args.reason,
                )
            )
        )
        return
    plan = preview(args.root, args.day, args.key, args.reviewer, window)
    print(json.dumps(plan, indent=2, ensure_ascii=False), flush=True)
    if args.action == "approve":
        _require(args.confirm is not None)
        confirm(args.root, args.day, args.key, args.reviewer, args.confirm, window)


def expected(day):
    return (
        (FIX / "captured.json")
        .read_bytes()
        .replace(b"/tmp/ocprobe3/workspace", b"/workspace")
        .replace(b"Fri Jan 01 2027", _date_label(day).encode())
    )


if __name__ == "__main__":
    main()
