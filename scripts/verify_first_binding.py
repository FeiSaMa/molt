"""Offline D3 check for a quiescent, reviewer-controlled, single-save synthetic sample."""

import argparse
import hashlib
import json
import re
import stat
from datetime import datetime, timedelta
from pathlib import Path


def require(ok, check):
    if not ok:
        raise ValueError(check)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode()


def match(actual, expected, check):
    # JSON equality must distinguish true, 1 and 1.0 throughout nested records.
    require(canonical(actual) == canonical(expected), check)


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def instant(text):
    value = datetime.fromisoformat(text)
    require("T" in text and value.utcoffset() == timedelta(0), "UTC timestamp")
    return value


def files_under(directory):
    require(stat.S_ISDIR(directory.lstat().st_mode), f"not a directory: {directory}")
    for path in directory.iterdir():
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            yield from files_under(path)
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"unsafe file: {path}")
            yield path


def record(path, *, line=False):
    raw = path.read_bytes()
    if not raw:
        raise ValueError(f"empty evidence: {path}")
    value = json.loads(raw)
    require(isinstance(value, dict) and raw == canonical(value) + (b"\n" if line else b""),
            f"expected one canonical record: {path}")
    return value


def check_commit(root, run_id, bound_at):
    state = root / "state"
    require((state / "VERSION").read_bytes() == b"molt-kernel-state/1\n", "state version")
    require(not any((state / "tx").iterdir()), "pending transaction")
    scope = (state / "STATE_ID").read_text(encoding="ascii")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", scope), "state identity")
    log = record(state / "log/0000000000000001.seg", line=True)
    head = log.pop("hash")
    require(head == digest(canonical(log)), "log hash")
    match(record(state / "log/HEAD"), {"seq": 1, "hash": head}, "confirmed log head")
    ts, manifest = log["ts"], log["payload_hash"]
    request = log["meta"]["request_id"]
    require(isinstance(request, str) and request.startswith("synthetic-versions-"), "request ID")
    match(log, {
        "seq": 1, "kind": "generation.committed", "prev": "sha256:" + "0" * 64,
        "ts": ts, "payload_hash": manifest,
        "meta": {"previous": None, "generation": 1, "request_id": request,
                 "request_hash": digest(canonical({"manifest_hash": manifest, "ts": ts}))},
    }, "initial generation commit")
    prefix = {"generation": 1, "log_seq": 1, "log_hash": head, "manifest_hash": manifest}
    current = {**prefix, "committed_at": ts}
    match(record(state / "refs/current.json"), current, "current pointer")
    checkpoint = record(root / "checkpoint.json")
    version = checkpoint["kernel_version"]
    require(isinstance(version, str) and version, "kernel version")
    match(checkpoint, {**prefix, "state_id": scope, "protocol": "molt-kernel-checkpoint/1",
                       "created_at": checkpoint["created_at"], "kernel_version": version}, "checkpoint")
    require(instant(ts) <= instant(checkpoint["created_at"]) <= instant(bound_at), "capture order")
    require(run_id == "synthetic-" + hashlib.sha256(canonical(checkpoint)).hexdigest(),
            "expected Run and checkpoint")
    match(record(root / "audit.json", line=True), {
        "ok": True, "checkpoint_verified": True, "state_id": scope,
        "generation": 1, "log_seq": 1, "current": current,
    }, "audit")
    return scope, current, request


def object_path(state, identity):
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", identity), "object identity")
    key = identity[7:]
    path = state / "objects/sha256" / key[:2] / key[2:4] / key
    require(digest(path.read_bytes()) == identity, f"object hash: {key}")
    return path


def check_snapshot(root, current, request):
    state = root / "state"
    manifest = record(object_path(state, current["manifest_hash"]))
    entries = manifest["roots"]["synthetic-versions"]
    roots = {"synthetic-versions": entries}
    match(manifest, {"roots": roots, "tree_hash": digest(canonical(roots))}, "manifest")
    objects = {}
    for name, entry in entries.items():
        path = object_path(state, entry["sha256"])
        match(entry, {"type": "file", "mode": 0o600, "size": path.stat().st_size,
                      "sha256": entry["sha256"]}, "manifest entry")
        objects[name] = path

    index = record(objects["index.json"])
    snapshot, event = index["active"], index["last_event"]
    directory = f"snapshots/{snapshot}"
    event_path = f"events/{event[7:]}.json"
    match(index, {
        "format": "molt-synthetic-versions/1", "provenance": "synthetic", "request_id": request,
        "active": snapshot, "branches": {"main": snapshot}, "digests": {},
        "snapshots": {snapshot: directory}, "events": {event: event_path}, "last_event": event,
    }, "committed index")
    match(record(root / "receipt.json"), {"current": current, "changed": True, "request_id": request,
                                         "snapshot": snapshot, "event": event}, "save receipt")
    require(entries[event_path]["sha256"] == event, "event identity")
    saved = record(objects[event_path])
    require(saved["action"] == "commit" and saved["base"] is None and saved["activate"] is True
            and saved["provenance"] == "synthetic" and saved["branch"] == "main"
            and saved["to"] == saved["active_after"] == snapshot, "save event")

    # Derive both identities from the exported bytes, never from a reported digest.
    tree = root / "tree"
    files = {}
    for path in files_under(tree):
        data = path.read_bytes()
        files[path.relative_to(tree).as_posix()] = {"sha256": digest(data), "size": len(data)}
    require(files, "empty export")
    descriptor = {"parents": [], "files": files}
    identity = digest(canonical(descriptor))
    name = f"{directory}/snapshot.json"
    require(identity == entries[name]["sha256"] == "sha256:" + snapshot, "export and Snapshot")
    match(record(objects[name]), descriptor, "committed descriptor")
    match(record(root / "show.json"), {"snapshot": snapshot, "descriptor": descriptor,
                                       "files": files}, "Snapshot show")
    for item in files.values():
        stored = entries["managed-objects/" + item["sha256"][7:]]
        require(all(stored[key] == value for key, value in item.items()), "managed object")
    content = digest(canonical({"domain": "molt.snapshot-content/1", "files": files}))
    return identity, content


def verify(root, run_id):
    # Reject links and special files before following any evidence paths in the offline copy.
    list(files_under(root))
    binding_path = root / "run-state/bindings.jsonl"
    if binding_path.exists() and binding_path.stat().st_size == 0:
        raise FileNotFoundError("empty first-binding evidence")
    binding = record(binding_path, line=True)
    scope, current, request = check_commit(root, run_id, binding["created_at"])
    snapshot, content = check_snapshot(root, current, request)
    facts = {"scope": scope, "run_id": run_id, "snapshot": snapshot,
             "generation": current["generation"], "content_digest": content}
    match(binding, {**facts, "format": "molt.run-binding/1", "kind": "binding", "seq": 1,
                    "prev": None, "provenance": "synthetic", "created_at": binding["created_at"]},
          "first binding")
    return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    parser.add_argument("--run-id", required=True, help="Run ID retained during controlled capture")
    args = parser.parse_args()
    try:
        facts = verify(args.sample, args.run_id)
        code, result = 0, {"verdict": "PASS", **facts}
    except (FileNotFoundError, PermissionError) as exc:
        code, result = 2, {"verdict": "INDETERMINATE", "reason": str(exc)}
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError) as exc:
        code, result = 1, {"verdict": "FAIL", "reason": str(exc)}
    print(json.dumps({**result, "execution_proof": False, "execution_authorized": False}))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
