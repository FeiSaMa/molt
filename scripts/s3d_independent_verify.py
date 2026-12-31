"""Offline ADR-0044 verifier for one completed synthetic S3d read or write workspace."""

import argparse
import hashlib
import json
import os
import re
import stat
from datetime import datetime, timedelta
from pathlib import Path

# All identifiers in the two fixed acceptance fixtures come from uuid4().
UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest(value):
    return "sha256:" + sha(canonical(value))


def line_ref(row):
    return "sha256:" + sha(canonical(row) + b"\n")


def adapter_files(directory, prefix=""):
    # Walk explicitly so unreadable directories cannot silently drop inputs.
    for path in directory.iterdir():
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            if path.name not in {"__pycache__", ".pytest_cache", ".ruff_cache"}:
                yield from adapter_files(path, prefix + path.name + "/")
        elif not stat.S_ISREG(mode):
            raise ValueError("unexpected adapter entry")
        elif path.name.endswith(".py"):
            yield prefix + path.name, sha(path.read_bytes())


def instant(value):
    when = datetime.fromisoformat(value)
    if when.utcoffset() != timedelta(0):
        raise ValueError("expected UTC")
    return when


class Audit:
    def __init__(self, root, source_root):
        self.root = Path(root)
        self.source_root = Path(source_root)
        self.checks = []
        self.current = "workspace"

    def check(self, name, ok):
        self.current = name
        if not ok:
            raise ValueError(name)
        self.checks.append(name)

    def fields(self, name, row, **expected):
        for key, value in expected.items():
            # JSON distinguishes false from 0 and true from 1.
            self.check(f"{name}.{key}", key in row and canonical(row[key]) == canonical(value))

    def record(self, name, row, **expected):
        self.fields(name, row, **expected)
        keys = {"format", "seq", "prev"} | set(expected)
        if name not in ("receipt", "evidence"):
            keys.add("created_at")
            self.current = name + ".created_at"
            instant(row["created_at"])
        self.check(name + ".fields", set(row) == keys)

    def artifacts(self):
        adapter = self.source_root / "adapters/opencode"
        executor = self.source_root / "molt"
        for directory in (self.source_root, adapter.parent, adapter, executor):
            self.current = "source.root" if directory == self.source_root else "source." + directory.name
            self.check(self.current, stat.S_ISDIR(directory.lstat().st_mode))
        self.current = "source.adapter"
        files = dict(adapter_files(adapter))
        self.check(self.current, "transport.py" in files)
        modules = {}
        for name in ("opencode_wiring.py", "os_sandbox.py"):
            self.current = "source." + name
            path = executor / name
            self.check(self.current, stat.S_ISREG(path.lstat().st_mode))
            modules[name] = sha(path.read_bytes())
        return digest(files), digest(modules)

    def private(self, name, path, mode):
        self.current = name
        info = path.lstat()
        self.check(name + ".owner", info.st_uid == os.getuid())
        self.check(name + ".mode", stat.S_IMODE(info.st_mode) == mode)
        return info

    def read(self, name):
        path = self.root / name
        info = self.private(name, path, 0o600)
        self.check(name + ".file", stat.S_ISREG(info.st_mode)
                   and info.st_nlink == 1 and info.st_size <= 1024 * 1024)
        return path.read_bytes()

    def decode(self, name, raw):
        self.current = name + ".json"
        row = json.loads(raw)
        self.check(name + ".canonical", isinstance(row, dict) and canonical(row) == raw)
        return row

    def chain(self, name, schema, count=1, *, prev=None, area="run"):
        raw = self.read(f"{area}-state/{name}.jsonl")
        self.check(name + ".final_lf", raw.endswith(b"\n"))
        lines = raw[:-1].split(b"\n")
        self.check(name + ".count", len(lines) == count)
        rows = []
        for seq, data in enumerate(lines, 1):
            label = f"{name}[{seq}]"
            row = self.decode(label, data)
            self.fields(label, row, format="molt." + schema, seq=seq, prev=prev)
            prev = sha(data + b"\n")
            rows.append(row)
        return rows

    def run(self):
        for name in ("workspace", "session-state", "permission-state", "run-state", "snapshot"):
            path = self.root if name == "workspace" else self.root / name
            info = self.private(name, path, 0o700)
            self.check(name + ".directory", stat.S_ISDIR(info.st_mode))
        adapter_ref, executor_ref = self.artifacts()
        task = self.decode("task", self.read("task.json"))
        write = task == {"type": "approved_write", "path": "approved.txt"}
        self.check("task.controlled", write or task == {"type": "read_snapshot_digest", "path": "input.txt"})
        self.current = "snapshot"
        source = self.root / "snapshot"
        self.check("snapshot.entries", sorted(p.name for p in source.iterdir()) == ([] if write else ["input.txt"]))
        data = b"molt-s3c-synthetic" if write else self.read("snapshot/input.txt")
        if not write:
            self.check("snapshot.input", data == b"Molt S3c synthetic input\n")
        entries = [] if write else [["input.txt", "file", len(data), sha(data)]]
        content = digest(dict(format="molt.synthetic-snapshot-tree/1", entries=entries))
        snapshot = digest({"synthetic": content})
        session, = self.chain("sessions", "session/1", area="session")
        checkpoint, = self.chain("checkpoints", "session-checkpoint/1", area="session")
        binding, = self.chain("bindings", "run-binding/1")
        descriptor, = self.chain("descriptors", "run-descriptor/1")
        link, = self.chain("session-bindings", "session-run-binding/1")
        intent, = self.chain("intents", "dispatch-intent/1")
        self.current = "session-bindings.identifiers"
        for row, key, prefix in ((session, "session_id", "sess"), (checkpoint, "checkpoint_id", "chk"),
                                 (binding, "run_id", "run")):
            self.check(key, re.fullmatch(prefix + "-" + UUID4, row[key]))
        sid = session["session_id"]
        run = binding["run_id"]
        scope = digest("s3c-synthetic")
        dispatch = "dreq-" + sha(canonical(dict(domain="molt.dispatch-request-id/1", scope=scope, run_id=run)))
        self.record("session", session, session_id=sid, kind="session", provenance="synthetic")
        self.record("checkpoint", checkpoint, checkpoint_id=checkpoint["checkpoint_id"], kind="checkpoint", session_id=sid, provenance="synthetic",
                    parent_checkpoint_id=None, workspace_snapshot=snapshot)
        base = dict(scope=scope, run_id=run, snapshot=snapshot, content_digest=content)
        self.record("binding", binding, **base, generation=1, kind="binding", provenance="synthetic")
        bound = dict(**base, binding_record_digest=line_ref(binding))
        self.record("descriptor", descriptor, **bound, binding_seq=1, generation=1, kind="descriptor",
                    provenance="synthetic", model=None, provider=None,
                    executor=dict(identity="molt.opencode-sandbox", version="1",
                                  artifact_digest=executor_ref),
                    adapter=dict(revision="s3c-standalone-1", artifact_digest=adapter_ref),
                    config_ref=dict(kind="local_file", source="task.json", content_digest=digest(task)))
        fixed = dict(**bound, descriptor_record_digest=line_ref(descriptor))
        self.record("session-binding", link, **fixed, event="bound", provenance="synthetic",
                    session_id=sid, checkpoint_id=checkpoint["checkpoint_id"])
        self.record("intent", intent, **fixed, kind="dispatch_intent", dispatch_request_id=dispatch,
                    binding_seq=1, descriptor_seq=1, generation=1, provenance="synthetic")

        pending, approved = self.chain("approvals", "approval/2", 2, area="permission")
        action = "fs.write" if write else "fs.read"
        resource = "workspace:" + task["path"]
        rule = dict(id="synthetic-ask", action=action, resource=resource, effect="ask", scope="project", order=1)
        policy = digest(dict(format="molt.permission-policy/1", rules=[rule]))
        body = dict(subject_id="synthetic-agent", session_id=sid, action=action, resources=[resource],
                    run_ref=None, policy_digest=policy)
        request = digest(dict(format="molt.permission-request/1", **body))
        execution = digest(dict(format="molt.execution-object/1", **body, **fixed,
                                checkpoint_id=checkpoint["checkpoint_id"], request_digest=request))
        self.current = "approval.identifiers"
        approval = pending["approval_id"]
        self.check("approval_id", re.fullmatch("apr-" + UUID4, approval))
        common = dict(approval_id=approval, request_digest=request, execution_object_digest=execution)
        for row, event, status, reviewer, decided in (
            (pending, "requested", "pending", None, None),
            (approved, "decided", "approved", "synthetic-reviewer", approved["decided_at"]),
        ):
            self.record(event, row, **common, **body, event=event, status=status, approver_id=reviewer,
                        decided_at=decided, deny_reason=None, execution_authorized=False,
                        dispatch_authorized=False, execution_proof=False, created_at=pending["created_at"],
                        expires_at=pending["expires_at"], ttl_seconds=86400)

        anchor = self.decode("anchor", self.read("permission-state/consumption-anchor.json"))
        self.current = "anchor.ledger_id"
        ledger = anchor["ledger_id"]
        self.check(self.current, re.fullmatch("cons-" + UUID4, ledger))
        schema = "molt.approval-consumption-anchor/1"
        genesis = sha(canonical(dict(format=schema, domain="molt.consumption-genesis/1", ledger_id=ledger)))
        self.check("anchor.fields", set(anchor) == {"format", "ledger_id", "created_at", "last_seq",
                                                    "genesis_digest", "last_record_digest"})
        self.fields("anchor", anchor, format=schema, genesis_digest=genesis, last_seq=1,
                    created_at=pending["created_at"])
        consumed, = self.chain("consumptions", "approval-consumption/2", prev=genesis, area="permission")
        auth = dict(**common, policy_digest=policy, binding_record_digest=line_ref(binding),
                    dispatch_request_id=dispatch)
        self.fields("consumption", consumed, **auth)
        self.check("consumption.fields", set(consumed) == set(auth) | {"format", "seq", "prev", "consumed_at"})
        self.fields("anchor", anchor, last_record_digest=sha(canonical(consumed) + b"\n"))
        sent, terminal = self.chain("dispatch-events", "dispatch-event/1", 2)
        for row, event, status in ((sent, "send_started", None), (terminal, "terminal_recorded", "completed")):
            self.record(event, row, scope=scope, run_id=run, dispatch_request_id=dispatch,
                        kind="dispatch_event", event=event, terminal_status=status, provenance="synthetic",
                        intent_record_digest=line_ref(intent))
        evidence, = self.chain("execution-evidence", "execution-evidence/1")
        receipt, = self.chain("execution-receipts", "execution-receipt/1")
        self.current = "execution-evidence.sandbox_receipt"
        sandbox = evidence["sandbox_receipt"]
        self.current = "consumption.consumed_at"
        used = instant(consumed["consumed_at"])
        expires = instant(approved["expires_at"])
        created = instant(pending["created_at"])
        self.current = "session.timeline"
        self.check(self.current, instant(session["created_at"]) <= instant(checkpoint["created_at"])
                   <= instant(binding["created_at"]) <= instant(descriptor["created_at"])
                   <= instant(link["created_at"]) <= created)
        self.check("approval.ttl", created + timedelta(seconds=86400) == expires and used < expires)
        self.current = "dispatch.timeline"
        self.check(self.current, created <= instant(approved["decided_at"]) <= instant(intent["created_at"])
                   <= used <= instant(sent["created_at"]) <= instant(sandbox["started_at"])
                   <= instant(sandbox["finished_at"]) <= instant(terminal["created_at"]))
        ref, streams, observation = self.verify_observation(task, write, data, sandbox)
        harness = observation["harness_evidence"]
        self.record("evidence", evidence, sandbox_receipt=sandbox, dispatch_request_id=dispatch, observation_digest=digest(observation))
        self.record("receipt", receipt, **auth, run_id=run, session_id=sid, provenance="synthetic",
                    snapshot_id=snapshot, content_digest=content, descriptor_digest=line_ref(descriptor),
                    adapter_ref=adapter_ref, executor_ref=executor_ref,
                    sandbox_receipt_ref=ref, status="completed", started_at=sandbox["started_at"],
                    finished_at=sandbox["finished_at"], exit_code=0, output_digest=digest(streams),
                    evidence_refs=[line_ref(intent), line_ref(consumed), digest(task), digest(observation)])
        return dict(dispatch_request_id=dispatch, harness_evidence=harness, execution_object_digest=execution,
                    adapter_ref=adapter_ref, executor_ref=executor_ref,
                    linked_only=["config_digest", "stderr_digest"] + (["stdout_digest"] if write else []),
                    sandbox_receipt_ref=ref, consumption_record_digest=line_ref(consumed))

    def verify_observation(self, task, write, data, sandbox):
        self.current = "sandbox.streams"
        streams = {key: sandbox[key] for key in ("stdout_digest", "stderr_digest")}
        for key in (*streams, "config_digest"):
            self.check("sandbox." + key, re.fullmatch("sha256:[0-9a-f]{64}", sandbox[key]))
        argv = ["/usr/bin/opencode", "--standalone", "--print-logs", "api"]
        if write:
            argv.extend(["POST", "/api/experimental/fs/write?location[directory]=/workspace&path=approved.txt",
                         "-H", "Content-Type:application/octet-stream", "-d", data.decode()])
        else:
            argv.extend(["GET", "/api/fs/read/input.txt?location[directory]=/snapshot"])
            self.fields("sandbox", sandbox, stdout_digest="sha256:" + sha(data))
        ref = digest({k: v for k, v in sandbox.items() if k != "sandbox_receipt_ref"})
        self.fields("sandbox", sandbox, backend="bwrap", argv_digest=digest(argv), timed_out=False,
                    exit_code=0, timeout_seconds=15, output_digest=digest(streams), sandbox_receipt_ref=ref)
        self.check("sandbox.version", re.fullmatch(r"bubblewrap [0-9]+(?:[.][0-9]+)+", sandbox["version"]))
        self.check("sandbox.fields", set(sandbox) == set(streams) | {
            "backend", "version", "config_digest", "argv_digest", "timeout_seconds", "timed_out",
            "started_at", "finished_at", "exit_code", "output_digest", "sandbox_receipt_ref",
        })
        # The production evidence ledger stores only the hash of the observation.
        # S3d preserves its preimage separately without retaining CLI stdout/stderr.
        observation = self.decode("observation", self.read("observation.json"))
        self.fields("observation", observation, **streams, sandbox_receipt=sandbox, reason=None,
                    status="completed", files=[dict(path=task["path"], size=len(data), digest="sha256:" + sha(data))])
        harness = observation.get("harness_evidence")
        self.check("observation.harness", harness in ("unverified", "real_opencode"))
        keys = set(streams) | {"sandbox_receipt", "reason", "status", "files", "harness_evidence"}
        if harness == "real_opencode":
            keys.update(("cli_started", "binary_ref"))
            self.fields("observation", observation, cli_started=True,
                        binary_ref="sha256:cff1806e924875ca92d97f15c9c50d3a61c85a8d7d5a6a5f1d5ab3e82ccab9f1")
        self.check("observation.fields", set(observation) == keys)
        return ref, streams, observation


def verify(workspace, source_root):
    audit = Audit(workspace, source_root)
    try:
        result = audit.run()
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        return dict(status="FAIL", failed_check=audit.current, error=type(exc).__name__, checks=audit.checks)
    return dict(status="PASS", provenance="synthetic", checks=audit.checks, **result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path, help="individual evidence workspace containing observation.json")
    parser.add_argument("--source-root", required=True, type=Path, help="trusted source tree for this run")
    args = parser.parse_args()
    report = verify(args.workspace, args.source_root)
    print(json.dumps(report, indent=2))
    return int(report["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
