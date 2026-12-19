"""Replay one sealed synthetic M1 case. No adapter integration or live collection."""

import argparse
import hashlib
import json
import re
from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

SCHEMA = 1
IDENTITY = "run leg case epoch".split()
HEADER = IDENTITY + "source seq cpu ktime_ns kind task_id call_id rc valid_bits task_seq".split()
PAYLOAD = (
    "parent_id exec_epoch ns_ids flags fd files_id ofd_id sk_id conn_id peer "
    "offset len job_id request_id"
).split()
# In event.h enum order. Values are the only applicable payload fields.
KINDS = {
    "BIRTH": ("events", "parent_id"),
    "EXIT": ("events", ""),
    "FORK": ("events", "flags"),
    "RETURN": ("events", ""),
    "OPEN": ("events", "fd ofd_id sk_id"),
    "CLOSE": ("events", "ofd_id sk_id"),
    "CONNECT": ("events", "fd ofd_id sk_id conn_id peer"),
    "SUBMIT": ("events", "fd ofd_id sk_id conn_id offset len job_id request_id"),
    "DISPATCH": ("jobs", "job_id"),
    "HANDOFF": ("jobs", "job_id request_id"),
    "ACCEPT": ("receiver", "ofd_id sk_id conn_id peer"),
    "REQUEST": ("receiver", "conn_id offset len request_id"),
    "EOF": ("receiver", "conn_id offset"),
    "DRAIN": ("receiver", ""),
    "CLEAN": ("watchdog", ""),
}
SOURCES = ("events", "jobs", "receiver", "watchdog")
ERRORS = "reserve_fail discard read_err map_err lost overrun".split()
CLAIMS = {
    "connect": "CONNECT",
    "submit": "SUBMIT",
    "ingress": "REQUEST",
    "local_dispatch": "DISPATCH",
}
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 3}


class Gap(Exception):
    pass


def require(ok, code="schema"):
    if not ok:
        raise Gap(code)


def fields(obj, names, code="schema"):
    require(isinstance(obj, dict) and obj.keys() == set(names), code)


def uint(value):
    require(type(value) is int and 0 <= value < 2**64)
    return value


def unique_keys(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate_key")
    return result


def decode(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)
    require(isinstance(obj, dict))
    return obj


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(root, name):
    path = root / name
    require(path.is_file() and not path.is_symlink(), f"missing:{name}")
    return path.read_bytes()


def metadata(root, expected_seal):
    raw = read(root, "manifest.json")
    m = decode(raw)
    fields(m, IDENTITY + "schema profile boot cpus start_ns end_ns split actions".split())
    require(uint(m["schema"]) == SCHEMA and m["profile"] == "synthetic")
    for key in ("run", "leg", "case", "boot"):
        require(isinstance(m[key], str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", m[key]))
    require(uint(m["epoch"]) and uint(m["start_ns"]) < uint(m["end_ns"]))
    cpus = m["cpus"]
    require(isinstance(cpus, list) and cpus and len({uint(c) for c in cpus}) == len(cpus))
    split = m["split"]
    require(isinstance(split, list) and all(s in SOURCES[1:] for s in split))
    require(len(split) == len(set(split)))
    fields(m["actions"], ("BIRTH", "CONNECT", "SUBMIT", "DISPATCH"))
    for count in m["actions"].values():
        uint(count)

    sealed = read(root, "seal.json")
    if expected_seal is not None:
        require(digest(sealed) == expected_seal, "unexpected_seal")
    seal = decode(sealed)
    fields(seal, IDENTITY + "manifest_sha256 files counters exit_codes cleanup".split(), "seal")
    require(uint(seal["epoch"]) and all(seal[k] == m[k] for k in IDENTITY), "binding")
    require(seal["manifest_sha256"] == digest(raw), "manifest_digest")
    require(seal["cleanup"] is True, "cleanup")
    fields(seal["exit_codes"], SOURCES, "exit_codes")
    for rc in seal["exit_codes"].values():
        require(uint(rc) == 0, "exit_codes")
    return m, seal


def event(row, m, file):
    kind = row.get("kind")
    require(isinstance(kind, str) and kind in KINDS, "unknown_kind")
    source, payload = KINDS[kind]
    names = payload.split()
    fields(row, HEADER + names)
    require(all(row[k] == m[k] for k in IDENTITY), "binding")
    require(
        row["source"] == source and file == (source if source in m["split"] else "events"), "source"
    )
    for key in row.keys() - {"run", "leg", "case", "kind", "source", "rc"}:
        uint(row[key])
    require(type(row["rc"]) is int and -(2**63) <= row["rc"] < 2**63)
    require(kind == "RETURN" or row["rc"] == 0, "unexpected_rc")
    require(row["valid_bits"] == sum(1 << PAYLOAD.index(k) for k in names), "valid_bits")
    require(all(row[k] for k in names if k not in ("parent_id", "flags", "fd", "offset")))
    require(m["start_ns"] <= row["ktime_ns"] <= m["end_ns"], "window")
    require(row["cpu"] in m["cpus"], "cpu")
    issuer = source in ("events", "jobs")
    require(bool(row["task_id"]) == issuer and bool(row["task_seq"]) == issuer)
    call = kind in ("FORK", "CONNECT", "SUBMIT", "RETURN") or (kind == "BIRTH" and row["parent_id"])
    require(bool(row["call_id"]) == bool(call), "call_id")
    return f"events:{row['cpu']}" if source == "events" else source


def streams(root, m, seal, gaps):
    files = {"events", *m["split"]}
    fields(seal["files"], files, "file_set")
    require({p.name for p in root.glob("*.jsonl")} == {f"{s}.jsonl" for s in files}, "file_set")
    lanes = {f"events:{c}": [] for c in m["cpus"]} | {s: [] for s in SOURCES[1:]}
    fields(seal["counters"], lanes, "counter_unknown")
    for file in sorted(files):
        raw = read(root, file + ".jsonl")
        meta = seal["files"][file]
        fields(meta, ("bytes", "sha256"), "file_seal")
        require(uint(meta["bytes"]) == len(raw), "byte_count")
        require(meta["sha256"] == digest(raw), "digest")
        require(not raw or raw.endswith(b"\n"), "truncated")
        for line in raw.splitlines():
            row = decode(line)
            lane = event(row, m, file)
            row["ref"] = f"{lane}#{row['seq']}"
            lanes[lane].append(row)
    for lane, rows in lanes.items():
        c = seal["counters"][lane]
        fields(c, ["eligible", "submitted", "tail", *ERRORS], "counter_unknown")
        for value in c.values():
            uint(value)
        gaps.extend(f"{key}:{lane}" for key in ERRORS if c[key])
        require(c["eligible"] == c["submitted"] + c["reserve_fail"] + c["discard"], "eligible")
        require(c["submitted"] == len(rows), "submitted")
        require(c["tail"] == len(rows), "tail")
        rows.sort(key=lambda r: r["seq"])
        require(all(r["seq"] == i for i, r in enumerate(rows, 1)), "sequence")
    return lanes


def index(rows, *keys):
    result = {}
    for row in rows:
        key = tuple(row[k] for k in keys)
        require(key not in result, "duplicate:" + row["kind"])
        result[key] = row
    return result


class Replay:
    def __init__(self, lanes):
        self.order = TopologicalSorter()
        self.by_kind = defaultdict(list)
        self.tasks = defaultdict(list)
        self.returns = {}
        for rows in lanes.values():
            self.chain(*rows)
            for row in rows:
                self.by_kind[row["kind"]].append(row)
                if row["task_id"]:
                    self.tasks[row["task_id"]].append(row)

    def chain(self, *rows):
        for before, after in zip(rows, rows[1:], strict=False):
            self.order.add(after["ref"], before["ref"])

    def lifecycle(self):
        births = index(self.by_kind["BIRTH"], "task_id")
        require(sum(b["parent_id"] == 0 for b in births.values()) == 1, "root")
        calls = {}
        for task, rows in self.tasks.items():
            rows.sort(key=lambda r: r["task_seq"])
            self.chain(*rows)
            require(rows[0]["kind"] == "BIRTH" and rows[-1]["kind"] == "EXIT", "lifecycle")
            stack = []
            active = {}
            for i, row in enumerate(rows, 1):
                require(row["task_seq"] == i, "task_sequence")
                kind, key = row["kind"], (task, row["call_id"])
                if kind in ("FORK", "CONNECT", "SUBMIT"):
                    require(key not in calls, "duplicate_call")
                    calls[key] = row
                    stack.append(key)
                elif kind == "RETURN":
                    require(stack and stack.pop() == key, "call_stack")
                    self.returns[calls[key]["ref"]] = row
                elif kind == "OPEN":
                    require(row["fd"] not in active, "fd_overlap")
                    active[row["fd"]] = row["ofd_id"]
                elif kind == "CLOSE":
                    # This profile has one descriptor per OFD, without dup or sharing.
                    require(row["ofd_id"] in active.values(), "object_lifetime")
                    fd = next(fd for fd, ofd in active.items() if ofd == row["ofd_id"])
                    del active[fd]
                elif kind == "EXIT":
                    require(i == len(rows) and not stack and not active, "open_call_or_early_exit")

        children = index([b for b in births.values() if b["parent_id"]], "parent_id", "call_id")
        for key, call in calls.items():
            if call["kind"] == "FORK":
                child = children.pop(key, None)
                ret = self.returns[call["ref"]]
                require(child and child["task_id"] == ret["rc"], "birth_edge")
                # Only birth precedes the parent's return. Child execution is independent.
                self.chain(call, child, ret)
        require(not children, "orphan_birth")

    def connections(self):
        kinds = self.by_kind
        objects = index(kinds["OPEN"], "ofd_id")
        closed = index(kinds["CLOSE"], "ofd_id")
        dials = index(kinds["CONNECT"], "ofd_id")
        require(objects.keys() == closed.keys() == dials.keys(), "object_lifetime")
        for field in ("ofd_id", "sk_id"):
            index(kinds["OPEN"] + kinds["ACCEPT"], field)
        index(kinds["CONNECT"], "conn_id")
        accepts = index(kinds["ACCEPT"], "conn_id")
        ends = index(kinds["EOF"], "conn_id")
        connected = {}
        for key, obj in objects.items():
            dial, close = dials[key], closed[key]
            for field in ("task_id", "sk_id"):
                require(obj[field] == dial[field] == close[field], "object_generation")
            require(obj["fd"] == dial["fd"], "fd")
            ret = self.returns[dial["ref"]]
            self.chain(obj, dial, ret, close)
            if ret["rc"] == -111:  # synthetic ECONNREFUSED
                continue
            require(ret["rc"] == 0, "dial_unknown")
            conn = (dial["conn_id"],)
            accept, end = accepts.pop(conn, None), ends.pop(conn, None)
            require(accept and end and accept["peer"] == dial["peer"], "connection_edge")
            self.chain(dial, accept, end)
            connected[conn] = (dial, accept, close, end)
        require(not accepts and not ends, "orphan_connection")
        return connected

    def requests(self, connected):
        kinds = self.by_kind
        jobs = index(kinds["DISPATCH"], "job_id")
        handoffs = index(kinds["HANDOFF"], "request_id")
        writes = index(kinds["SUBMIT"], "request_id")
        received = index(kinds["REQUEST"], "request_id")
        require(handoffs.keys() == writes.keys() == received.keys(), "request_edge")
        groups = defaultdict(list)
        for key, write in writes.items():
            handoff, request = handoffs[key], received[key]
            job = jobs.pop((handoff["job_id"],), None)
            require(job and write["job_id"] == handoff["job_id"], "handoff")
            self.chain(job, handoff, write)
            conn = (write["conn_id"],)
            require(conn in connected, "unconnected")
            dial, accept, close, end = connected[conn]
            for field in ("task_id", "ofd_id", "sk_id", "fd"):
                require(write[field] == dial[field], "writer")
            for field in ("conn_id", "offset", "len"):
                require(request[field] == write[field], "range_match")
            ret = self.returns[write["ref"]]
            require(ret["rc"] == write["len"], "short_write")
            self.chain(self.returns[dial["ref"]], write, ret, close)
            self.chain(accept, request, end)
            self.chain(write, request)
            groups[conn].append((write, request))
        require(not jobs, "dangling_job")
        for conn, (_, _, _, end) in connected.items():
            offset = 0
            previous = None
            for write, request in sorted(groups[conn], key=lambda pair: pair[0]["offset"]):
                require(write["offset"] == offset, "byte_gap_or_overlap")
                offset += write["len"]
                if previous:
                    self.chain(self.returns[previous[0]["ref"]], write)
                    self.chain(previous[1], request)
                previous = write, request
            require(offset == end["offset"], "unaccounted_bytes")

    def verify(self, actions):
        kinds = self.by_kind
        self.lifecycle()
        self.requests(self.connections())
        require(len(kinds["DRAIN"]) == len(kinds["CLEAN"]) == 1, "receipt")
        drain, clean = kinds["DRAIN"][0], kinds["CLEAN"][0]
        for row in kinds["EXIT"] + kinds["EOF"]:
            self.chain(row, drain, clean)
        try:
            tuple(self.order.static_order())
        except CycleError as exc:
            raise Gap("cycle") from exc
        require(all(len(kinds[k]) == v for k, v in actions.items()), "action_count")


def verify(root, expected_seal=None):
    report = {
        "profile": "synthetic",
        "verdict": "BLOCKED",
        "gaps": [],
        "refs": {},
        **dict.fromkeys(CLAIMS),
        "attempts": None,
        "observed_lower_bounds": {},
    }
    try:
        manifest, seal = metadata(root, expected_seal)
        report.update({k: manifest[k] for k in IDENTITY})
        replay = Replay(streams(root, manifest, seal, report["gaps"]))
        for name, kind in CLAIMS.items():
            report["refs"][name] = [r["ref"] for r in replay.by_kind[kind]]
        replay.verify(manifest["actions"])
        counts = {key: len(refs) for key, refs in report["refs"].items()}
        report["observed_lower_bounds"] = {k: v for k, v in counts.items() if v}
        if report["gaps"]:
            return report
        report.update(counts)
        report["attempts"] = report["connect"] + report["submit"]
        report["verdict"] = "FAIL" if report["ingress"] else "PASS"
    except Gap as exc:
        report["gaps"].append(str(exc))
    except (ValueError, RecursionError):
        report["gaps"].append("parse")
    except OSError:
        report["gaps"].append("io")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--expect-seal-sha256", help="independently pinned seal.json digest")
    args = parser.parse_args()
    report = verify(args.evidence, args.expect_seal_sha256)
    text = json.dumps(report, sort_keys=True, indent=2) + "\n"
    if args.out:
        try:
            with args.out.open("x", encoding="utf-8") as output:
                output.write(text)
        except OSError as exc:
            parser.error(str(exc))
    else:
        print(text, end="")
    return EXIT[report["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
