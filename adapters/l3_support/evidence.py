"""Private, append-only case evidence for an individual probe invocation."""

import hashlib
import json
import os
import stat
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NO_TURN = "real_binary_no_turn_zero_provider_requests"
FIXTURE = "real_harness_synthetic_fixture_turn_zero_model"
CALLER = "caller_mediated"
DOC = "documentation_only"
HISTORICAL = "historical_investigation_not_current_revision"


class Blocked(Exception):
    """A prerequisite or observation is unavailable."""


class Failure(Exception):
    """An observed invariant is false."""


def require(condition, reason):
    if not condition:
        raise Failure(reason)


def sha(path):
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def inventory(root):
    return {str(path.relative_to(root)): sha(path) for path in sorted(root.rglob("*"))
            if stat.S_ISREG(path.lstat().st_mode)}


def filesystem(root):
    result = {}
    for path in (root, *sorted(root.rglob("*"))):
        mode = path.lstat().st_mode
        entry = {"mode": oct(mode)}
        if stat.S_ISREG(mode):
            entry["sha256"] = sha(path)
        elif stat.S_ISLNK(mode):
            entry["symlink"] = os.readlink(path)
        result[str(path.relative_to(root))] = entry
    return result


class Evidence:
    def __init__(self, path):
        self.path = path
        self.results = []
        self.case = "setup"
        self.processes = []
        self.providers = {}
        self.offset = 0

    def write(self, name, contents):
        with (self.path / name).open("x", encoding="utf-8") as file:
            file.write(contents)

    def json(self, name, value):
        self.write(name, json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n")

    def event(self, name, **details):
        self.offset += 1
        with (self.path / "events.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps({"seq": self.offset, "case": self.case, "event": name,
                                   "monotonic_ns": time.monotonic_ns(), **details}, sort_keys=True) + "\n")

    def verdict(self, case, scope, verdict, reason, provenance, refs):
        assert provenance in {NO_TURN, FIXTURE, CALLER, DOC, HISTORICAL}
        result = dict(case_id=case, scope=scope, verdict=verdict, reason=reason,
                      provenance=provenance, source_refs=refs)
        self.event("assertion", **result)
        self.results.append(result)

    def finish(self, kind, mode):
        verdicts = {r["verdict"] for r in self.results}
        status, rc = ("FAIL", 1) if "FAIL" in verdicts else ("BLOCKED", 3) if "BLOCKED" in verdicts else ("PASS", 0)
        self.json("provider-observation.json", self.providers)
        self.json("process-tree.txt", self.processes)
        self.write("test-results.txt", "".join(json.dumps(r, sort_keys=True) + "\n" for r in self.results))
        self.write("SUMMARY.md", (
            f"# {kind} L3 — {mode}\n\nprobe_verdict: {status}\n\nprobe_exit_code: {rc}\n\n"
            "verify: pending independent review\n\nb7_status: unchanged\n\n"
            "| Case | Verdict | Reason | Decisive sources | Verify reference |\n"
            "|---|---|---|---|---|\n" + "".join(
                f"| {r['case_id']} | {r['verdict']} | {r['reason'].replace('|', '/')} | "
                f"{', '.join(r['source_refs'])} | pending |\n" for r in self.results)))
        return rc
