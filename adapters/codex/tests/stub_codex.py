#!/usr/bin/env python3
"""Local fixture: no harness, provider, or model calls."""

import argparse
import fcntl
import hashlib
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path


def increment(path: Path) -> None:
    # A stable lock protects the read/modify/replace sequence across fixtures.
    with path.with_name(path.name + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        count = int(path.read_text()) if path.exists() else 0
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as file:
            file.write(f"{count + 1}\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(file.name, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def emit(message):
    print(json.dumps(message), flush=True)


def wait_for_gate(gate: Path) -> bool:
    gate.with_name(gate.name + ".ready").touch()
    deadline = time.monotonic() + 10
    while not gate.exists():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ingress-counter", required=True, type=Path)
    parser.add_argument("--gate", type=Path)
    parser.add_argument("--hold-response", type=Path)
    parser.add_argument("--start-fail", action="store_true")
    parser.add_argument("--drop-response", "--drop-response-after-accept", action="store_true")
    parser.add_argument("--reject", "--reject-before-accept", action="store_true")
    parser.add_argument("--terminal-fail", "--fail-terminal", action="store_true")
    parser.add_argument("--result-missing", action="store_true")
    parser.add_argument("--instance-id")
    args = parser.parse_args()
    instance = args.instance_id or str(uuid.uuid4())
    threads = {}
    emit({"event": "ready", "instance_id": instance})
    for line in sys.stdin:
        request = json.loads(line)
        thread = request.get("thread_id")
        turn = request.get("turn_id")
        match request["op"]:
            case "thread/start":
                if args.start_fail:
                    emit({"ok": False})
                    continue
                thread = f"thr_{uuid.uuid4().hex}"
                threads[thread] = {}
                emit({"thread_id": thread})
            case "turn/start":
                correlation = {key: request[key] for key in ("thread_id", "message_digest")}
                if args.reject or thread not in threads:
                    emit({"accepted": False, **correlation})
                    continue
                if args.gate is not None and not wait_for_gate(args.gate):
                    return
                increment(args.ingress_counter)
                turn = f"turn_{uuid.uuid4().hex}"
                state = "failed" if args.terminal_fail else "completed"
                result = {"thread_id": thread, "turn_id": turn, "state": state}
                if state == "completed" and not args.result_missing:
                    result.update(assistant_result_id=f"ast_{uuid.uuid4().hex}",
                                  text_digest=hashlib.sha256(b"synthetic fixture result").hexdigest())
                threads[thread][turn] = result
                if args.hold_response is not None:
                    wait_for_gate(args.hold_response)
                    return
                if args.drop_response:
                    return
                emit({"accepted": True, "turn_id": turn, **correlation})
            case "thread/read":
                emit(threads.get(thread, {}).get(turn, {"ok": False}))
            case "thread/turns/list":
                emit({"thread_id": thread, "turns": list(threads.get(thread, {}).values())})
            case "thread/resume":
                emit({"instance_id": instance, "thread_id": thread, "ok": thread in threads})
            case "turn/interrupt":
                emit({"ack": False})  # Fixture turns are already terminal.
            case "shutdown":
                break


if __name__ == "__main__":
    main()
