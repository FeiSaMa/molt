#!/usr/bin/env python3
"""Local fixture: no harness, provider, or model calls."""

import argparse
import fcntl
import hashlib
import json
import os
import sys
import tempfile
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ingress-counter", required=True, type=Path)
    for fault in ("start_fail", "drop_response_after_accept", "reject_before_accept",
                  "fail_terminal", "result_missing"):
        parser.add_argument("--" + fault.replace("_", "-"), action="store_true")
    args = parser.parse_args()
    session = assistant = None
    state = "running"
    for line in sys.stdin:
        request = json.loads(line)
        match request["op"]:
            case "start_session":
                if args.start_fail:
                    emit({"ok": False})
                else:
                    session = f"ses_{uuid.uuid4().hex}"
                    emit({"ok": True, "session_id": session})
            case "send":
                correlation = {key: request[key] for key in ("session_id", "message_digest")}
                if args.reject_before_accept or session != request["session_id"]:
                    emit({"ok": False, "accepted": False, **correlation})
                    continue
                increment(args.ingress_counter)
                if args.drop_response_after_accept:
                    continue
                emit({"ok": True, "accepted": True, "user_item_id": f"usr_{uuid.uuid4().hex}",
                      **correlation})
                state = "failed" if args.fail_terminal else "completed"
                if state == "completed":
                    assistant = f"ast_{uuid.uuid4().hex}"
                    if not args.result_missing:
                        emit({"event": "assistant_result", "assistant_result_id": assistant,
                              "text_digest": hashlib.sha256(b"synthetic fixture result").hexdigest(),
                              **correlation})
            case "status":
                emit({"session_id": session, "state": state, "assistant_result_id": assistant})
            case "interrupt":
                emit({"ack": session == request["session_id"]})
            case "shutdown":
                break


if __name__ == "__main__":
    main()
