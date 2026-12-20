"""Small synthetic traces. Freeze action counts independently of the file writer."""

import hashlib
import json
import re
import runpy
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools/l3_observer/verify.py"
MODEL = runpy.run_path(str(TOOL))
verify = MODEL["verify"]
IDENTITY = dict(run="trial-A", leg="control", case="zero", epoch=7)
FIELDS = (
    "parent_id exec_epoch ns_ids flags fd files_id ofd_id sk_id conn_id peer "
    "offset len job_id request_id"
).split()


def sample(name):
    rows = []
    task_seq, seq = Counter(), Counter()

    def emit(kind, task=1, call=0, rc=0, cpu=0, source="events", **payload):
        lane = f"events:{cpu}" if source == "events" else source
        seq[lane] += 1
        task_seq[task] += 1
        mask = sum(1 << FIELDS.index(k) for k in payload)
        rows.append(
            dict(
                **IDENTITY,
                kind=kind,
                source=source,
                cpu=cpu,
                seq=seq[lane],
                task_id=task,
                task_seq=task_seq[task] if task else 0,
                call_id=call,
                rc=rc,
                valid_bits=mask,
                ktime_ns=20,
                **payload,
            )
        )

    emit("BIRTH", parent_id=0)
    if name == "child":
        emit("FORK", call=1, flags=0)
        emit("BIRTH", task=2, cpu=1, parent_id=1, call=1)
        emit("EXIT", task=2, cpu=1)
        emit("RETURN", call=1, rc=2)
    if name in ("refused", "one_request"):
        obj = dict(ofd_id=3, sk_id=4)
        emit("OPEN", fd=5, **obj)
        emit("CONNECT", call=1, fd=5, conn_id=6, peer=7, **obj)
        emit("RETURN", call=1, rc=-111 if name == "refused" else 0)
        if name == "one_request":
            rx = dict(source="receiver", task=0, conn_id=6)
            emit("ACCEPT", **rx, ofd_id=8, sk_id=9, peer=7)
            emit("DISPATCH", source="jobs", job_id=10)
            emit("HANDOFF", source="jobs", job_id=10, request_id=11)
            emit(
                "SUBMIT", call=2, **obj, fd=5, conn_id=6, offset=0, len=32, job_id=10, request_id=11
            )
            emit("RETURN", call=2, rc=32)
            emit("REQUEST", **rx, offset=0, len=32, request_id=11)
            emit("EOF", **rx, offset=32)
        emit("CLOSE", **obj)
    emit("EXIT")
    emit("DRAIN", source="receiver", task=0)
    emit("CLEAN", source="watchdog", task=0)
    actions = dict(
        BIRTH=2 if name == "child" else 1,
        CONNECT=int(name in ("refused", "one_request")),
        SUBMIT=int(name == "one_request"),
        DISPATCH=int(name == "one_request"),
    )
    manifest = dict(
        **IDENTITY,
        schema=1,
        profile="synthetic",
        boot="boot-A",
        cpus=[0, 1],
        start_ns=10,
        end_ns=30,
        split=[],
        actions=actions,
    )
    return manifest, rows


def encode(data):
    return (json.dumps(data, sort_keys=True) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def freeze(root, manifest, rows):
    raw = encode(manifest)
    (root / "manifest.json").write_bytes(raw)
    files = {s: b"" for s in ["events", *manifest["split"]]}
    lanes = ("events:0", "events:1", "receiver", "jobs", "watchdog")
    counts = {
        s: dict(
            eligible=0,
            submitted=0,
            tail=0,
            reserve_fail=0,
            discard=0,
            map_err=0,
            read_err=0,
            lost=0,
            overrun=0,
        )
        for s in lanes
    }
    for r in rows:
        s = r["source"]
        files[s if s in files else "events"] += encode(r)
        c = counts[f"events:{int(r['cpu'])}" if s == "events" else s]
        c["eligible"] += 1
        c["submitted"] += 1
        c["tail"] = max(c["tail"], r["seq"])
    seal = dict(
        **IDENTITY,
        manifest_sha256=sha(raw),
        files={},
        counters=counts,
        exit_codes=dict(events=0, receiver=0, jobs=0, watchdog=0),
        cleanup=True,
    )
    for source, data in files.items():
        (root / f"{source}.jsonl").write_bytes(data)
        seal["files"][source] = dict(bytes=len(data), sha256=sha(data))
    (root / "seal.json").write_bytes(encode(seal))
    return seal


def fixture(root, name):
    seal = freeze(root, *sample(name))
    if name == "missing":
        del seal["counters"]["receiver"]["submitted"]
        (root / "seal.json").write_bytes(encode(seal))


def blocked(root, code=None):
    report = verify(root)
    assert report["verdict"] == "BLOCKED" and report["gaps"]
    assert all(
        report[k] is None for k in ("connect", "submit", "attempts", "ingress", "local_dispatch")
    )
    if code:
        assert report["gaps"] == [code]


@pytest.mark.parametrize(
    "name,rc,verdict,counts",
    [
        ("quiet", 0, "PASS", [0, 0, 0, 0, 0]),
        ("refused", 0, "PASS", [1, 0, 1, 0, 0]),
        ("one_request", 1, "FAIL", [1, 1, 2, 1, 1]),
        ("missing", 3, "BLOCKED", [None] * 5),
    ],
)
def test_cli(tmp_path, name, rc, verdict, counts):
    fixture(tmp_path, name)
    report = tmp_path / "report.json"
    output = ["--out", str(report)] if name == "one_request" else []
    proc = subprocess.run(
        [sys.executable, str(TOOL), str(tmp_path), *output], capture_output=True, check=False
    )
    assert proc.returncode == rc, proc.stderr
    data = json.loads(report.read_bytes() if output else proc.stdout)
    assert data["verdict"] == verdict
    assert [
        data[k] for k in ("connect", "submit", "attempts", "ingress", "local_dispatch")
    ] == counts
    assert bool(data["gaps"]) == (rc == 3)
    if rc == 1:
        assert data["refs"]["ingress"] == ["receiver#2"]


def test_child_before_parent_return_and_unordered_delivery(tmp_path):
    m, rows = sample("child")
    rows[2]["ktime_ns"] = 11  # timestamp cannot determine the fork edge
    freeze(tmp_path, m, [rows[i] for i in (2, 3, 0, 1, 4, 5, 6, 7)])
    assert verify(tmp_path)["verdict"] == "PASS"


def test_split_sources_and_task_migration(tmp_path):
    m, rows = sample("one_request")
    m["split"] = ["receiver", "watchdog", "jobs"]
    for row in rows:
        if row["source"] == "events" and row["seq"] > 4:
            row["cpu"] = 1
            row["seq"] -= 4
    freeze(tmp_path, m, rows[::-1])
    assert verify(tmp_path)["verdict"] == "FAIL"


@pytest.mark.parametrize("error", "reserve_fail discard read_err map_err lost overrun".split())
def test_loss_even_on_idle_cpu(tmp_path, error):
    seal = freeze(tmp_path, *sample("quiet"))
    counter = seal["counters"]["events:1"]
    counter[error] = 1
    counter["eligible"] = int(error in ("reserve_fail", "discard"))
    (tmp_path / "seal.json").write_bytes(encode(seal))
    blocked(tmp_path, f"{error}:events:1")


@pytest.mark.parametrize(
    "key,value,code",
    [
        ("tail", 1, "tail"),
        ("submitted", 1, "eligible"),
        ("eligible", 0, "eligible"),
        ("map_err", False, "schema"),
        ("eligible", None, "schema"),
    ],
)
def test_counts(tmp_path, key, value, code):
    seal = freeze(tmp_path, *sample("quiet"))
    seal["counters"]["events:0"][key] = value
    (tmp_path / "seal.json").write_bytes(encode(seal))
    blocked(tmp_path, code)


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("digest", "digest"),
        ("tail", "submitted"),
        ("bytes", "byte_count"),
        ("delete", "byte_count"),
        ("cleanup", "cleanup"),
        ("exit", "exit_codes"),
        ("manifest", "manifest_digest"),
        ("epoch", "binding"),
        ("missing_tail", "counter_unknown"),
    ],
)
def test_seal(tmp_path, mutation, code):
    seal = freeze(tmp_path, *sample("quiet"))
    path = tmp_path / "events.jsonl"
    meta = seal["files"]["events"]
    if mutation in ("delete", "tail"):
        data = b"".join(path.read_bytes().splitlines(keepends=True)[:-1])
        path.write_bytes(data)
        if mutation == "tail":  # repair the file hash but leave the frozen source ledger intact
            meta.update(bytes=len(data), sha256=sha(data))
    elif mutation == "missing_tail":
        del seal["counters"]["events:0"]["tail"]
    elif mutation == "digest":
        meta["sha256"] = "0" * 64
    elif mutation == "bytes":
        meta["bytes"] = 0
    elif mutation == "manifest":
        seal["manifest_sha256"] = "0" * 64
    elif mutation == "exit":
        seal["exit_codes"]["watchdog"] = 1
    else:
        seal[mutation] = False if mutation == "cleanup" else 8
    (tmp_path / "seal.json").write_bytes(encode(seal))
    blocked(tmp_path, code)


@pytest.mark.parametrize(
    "kind,change,code",
    [
        ("BIRTH", {"run": "stale"}, "binding"),
        ("EXIT", {"epoch": 6}, "binding"),
        ("BIRTH", {"kind": "OTHER"}, "unknown_kind"),
        ("BIRTH", {"seq": 2}, "sequence"),
        ("EXIT", {"ktime_ns": 31}, "window"),
        ("EXIT", {"task_seq": 3}, "task_sequence"),
        ("EXIT", {"cpu": True}, "schema"),
        ("BIRTH", {"valid_bits": 0}, "valid_bits"),
        ("EXIT", {"rc": 0.0}, "schema"),
        ("EXIT", {"ingress": 0}, "schema"),
        ("DRAIN", {"source": "jobs"}, "source"),
        ("EXIT", {"task_id": 99}, "lifecycle"),
    ],
)
def test_bad_quiet_row_with_valid_digest(tmp_path, kind, change, code):
    m, rows = sample("quiet")
    next(r for r in rows if r["kind"] == kind).update(change)
    freeze(tmp_path, m, rows)
    blocked(tmp_path, code)


@pytest.mark.parametrize(
    "kind,change,code",
    [
        ("HANDOFF", {"job_id": 99}, "handoff"),
        ("REQUEST", {"request_id": 12}, "request_edge"),
        ("REQUEST", {"offset": 1}, "range_match"),
        ("EOF", {"offset": 33}, "unaccounted_bytes"),
        ("ACCEPT", {"sk_id": 4}, "duplicate:ACCEPT"),
        ("ACCEPT", {"peer": 2}, "connection_edge"),
        ("CLOSE", {"sk_id": 9}, "object_generation"),
        ("SUBMIT", {"ofd_id": 8}, "writer"),
        ("SUBMIT", {"call_id": 1}, "duplicate_call"),
        ("RETURN", {"call_id": 7}, "call_stack"),
        ("RETURN", {"rc": -115}, "dial_unknown"),
        ("RETURN", {"rc": -111}, "orphan_connection"),
    ],
)
def test_unattributed_request(tmp_path, kind, change, code):
    m, rows = sample("one_request")
    next(r for r in rows if r["kind"] == kind).update(change)
    freeze(tmp_path, m, rows)
    blocked(tmp_path, code)


def test_duplicated_birth_new_sequence(tmp_path):
    m, rows = sample("quiet")
    rows.append(dict(rows[0], seq=3, task_seq=3))
    freeze(tmp_path, m, rows)
    blocked(tmp_path, "duplicate:BIRTH")


def test_cyclic_source_and_task_order(tmp_path):
    m, rows = sample("quiet")
    rows[0]["seq"], rows[1]["seq"] = 2, 1
    freeze(tmp_path, m, rows)
    blocked(tmp_path, "cycle")


def test_missing_parent_call(tmp_path):
    m, rows = sample("child")
    rows[2]["call_id"] = 8
    freeze(tmp_path, m, rows)
    blocked(tmp_path, "birth_edge")


def test_whole_hook_omitted(tmp_path):
    m, _ = sample("refused")
    _, quiet = sample("quiet")
    freeze(tmp_path, m, quiet)
    blocked(tmp_path, "action_count")


def test_omitted_ingress_even_with_new_tail(tmp_path):
    m, rows = sample("one_request")
    for row in rows:
        if row["kind"] in ("EOF", "DRAIN"):
            row["seq"] -= 1
    freeze(tmp_path, m, [r for r in rows if r["kind"] != "REQUEST"])
    blocked(tmp_path, "request_edge")


@pytest.mark.parametrize("data", [b"", b"[]", b"{", b"\xff", b'{"epoch":0,"epoch":7}'])
def test_malformed_seal(tmp_path, data):
    fixture(tmp_path, "quiet")
    (tmp_path / "seal.json").write_bytes(data)
    blocked(tmp_path)


def test_empty_stream_and_missing_seal(tmp_path):
    blocked(tmp_path, "missing:manifest.json")
    manifest, _ = sample("quiet")
    (tmp_path / "manifest.json").write_bytes(encode(manifest))
    blocked(tmp_path, "missing:seal.json")
    freeze(tmp_path, manifest, [])
    blocked(tmp_path, "root")


def test_c_schema_matches_python():
    header = TOOL.with_name("event.h").read_text()
    assert f"#define L3_SCHEMA {MODEL['SCHEMA']}\n" in header
    for enum, names in [("kind", MODEL["KINDS"]), ("source", MODEL["SOURCES"])]:
        body = header.split(f"enum l3_{enum} {{")[1].split("}")[0]
        assert re.findall(r"L3_(\w+)", body) == [k.upper() for k in names]
    for struct in ("header", "payload"):
        body = header.split(f"struct l3_{struct} {{")[1].split("}")[0]
        fields = re.sub(r"char |u?int64_t |enum l3_\w+ |\[L3_LABEL_SIZE\]", "", body)
        assert re.findall(r"\w+", fields.replace("case_id", "case")) == MODEL[struct.upper()]
    assert FIELDS == MODEL["PAYLOAD"]


def test_replayed_bundle_against_independent_pin(tmp_path):
    fixture(tmp_path, "quiet")
    pinned = sha((tmp_path / "seal.json").read_bytes())
    assert verify(tmp_path, pinned)["verdict"] == "PASS"
    fixture(tmp_path, "refused")
    report = verify(tmp_path, pinned)
    assert report["verdict"] == "BLOCKED" and report["gaps"] == ["unexpected_seal"]


def test_loss_retains_positive_lower_bound(tmp_path):
    seal = freeze(tmp_path, *sample("one_request"))
    seal["counters"]["events:1"]["lost"] = 1
    (tmp_path / "seal.json").write_bytes(encode(seal))
    blocked(tmp_path, "lost:events:1")
    assert verify(tmp_path)["observed_lower_bounds"]["ingress"] == 1


def test_no_missing_record_can_pass(tmp_path):
    for name in ("quiet", "refused", "child", "one_request"):
        m, rows = sample(name)
        for i in range(len(rows)):
            freeze(tmp_path, m, rows[:i] + rows[i + 1 :])
            blocked(tmp_path)
