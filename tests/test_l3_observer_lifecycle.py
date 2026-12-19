"""M2 lifecycle observer contract tests (offline) and root-gated E2E."""

import hashlib
import json
import os
import runpy
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools/l3_observer/verify_lifecycle.py"
MODEL = runpy.run_path(str(TOOL))
verify = MODEL["verify"]
BUILD = ROOT / "tools/l3_observer/build.sh"
E2E_ENV = "MOLT_L3_OBSERVER_E2E"
ROOT_PID = 100
CHILD_PID = 101
THREAD_PID = 102


class Trace:
    def __init__(self, cpus=(0, 1)):
        self.rows = []
        self.seq = {cpu: 0 for cpu in cpus}
        self.t = 1000

    def add(self, kind, *, pid=ROOT_PID, tgid=None, ppid=50, comm="synth",
            cpu=0, ns_level=0, **fields):
        if tgid is None:
            tgid = pid
        self.t += 10
        self.seq.setdefault(cpu, 0)
        self.seq[cpu] += 1
        row = {
            "schema": 2,
            "kind": kind,
            "cpu": cpu,
            "seq": self.seq[cpu],
            "ktime_ns": self.t,
            "pid": pid,
            "tgid": tgid,
            "ppid": ppid,
            "ns_level": ns_level,
            "comm": comm,
            "read_error_bits": 0,
            "read_errors": [],
        }
        row.update(fields)
        self.rows.append(row)
        return row

    def create_attempt(self, syscall_nr=56, ret=CHILD_PID, flags=0, extra_birth=()):
        self.add("sys_enter", syscall_nr=syscall_nr, arg0=0, arg1=0)
        self.add("kclone_enter", flags=flags, exit_signal=17)
        for birth in extra_birth:
            self.add("fork", **birth)
        if ret < 0 and not extra_birth:
            self.add("kclone_return", ret=ret)
            self.add("sys_exit", syscall_nr=syscall_nr, ret=ret)
            return
        if ret < 0:
            self.add("kclone_return", ret=ret)
            self.add("sys_exit", syscall_nr=syscall_nr, ret=ret)
            return
        self.add("kclone_return", ret=ret)
        self.add("sys_exit", syscall_nr=syscall_nr, ret=ret)


def clean_rows():
    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    tr.add("sys_enter", syscall_nr=56, arg0=17, arg1=0)
    tr.add("kclone_enter", flags=0, exit_signal=17)
    tr.add(
        "fork",
        parent_pid=ROOT_PID,
        parent_tgid=ROOT_PID,
        parent_comm="synth",
        child_pid=CHILD_PID,
        child_tgid=CHILD_PID,
        child_comm="synth",
        child_ns_level=0,
    )
    tr.add("kclone_return", ret=CHILD_PID)
    tr.add("sys_exit", syscall_nr=56, ret=CHILD_PID)
    tr.add("exit", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID, group_dead=True)
    tr.add("exit", group_dead=True)
    return tr.rows


def early_reject_rows():
    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    tr.add("sys_enter", syscall_nr=435, arg0=0x1234, arg1=88)
    tr.add("sys_exit", syscall_nr=435, ret=-22)
    tr.add("exit", group_dead=True)
    return tr.rows


def nonleader_exec_rows():
    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    tr.create_attempt(
        syscall_nr=435,
        ret=THREAD_PID,
        flags=0x10000,
        extra_birth=[
            dict(
                parent_pid=ROOT_PID,
                parent_tgid=ROOT_PID,
                parent_comm="synth",
                child_pid=THREAD_PID,
                child_tgid=ROOT_PID,
                child_comm="synth",
                child_ns_level=0,
            )
        ],
    )
    # A create attempt above also appends a syscall exit with the child pid;
    # replace that marker row's birth semantics are already covered.
    tr.add("exit", group_dead=False)
    tr.add(
        "exec",
        pid=ROOT_PID,
        tgid=ROOT_PID,
        comm="true",
        old_pid=THREAD_PID,
        filename="/bin/true",
    )
    tr.add("exit", group_dead=True)
    return tr.rows


def pidns_rows():
    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    # root (ns 0) creates C in a new pid namespace
    tr.add("sys_enter", syscall_nr=56, arg0=17, arg1=0)
    tr.add("kclone_enter", flags=0, exit_signal=17)
    tr.add(
        "fork",
        parent_pid=ROOT_PID,
        parent_tgid=ROOT_PID,
        parent_comm="synth",
        child_pid=CHILD_PID,
        child_tgid=CHILD_PID,
        child_comm="synth",
        child_ns_level=1,
    )
    tr.add("kclone_return", ret=CHILD_PID)
    tr.add("sys_exit", syscall_nr=56, ret=CHILD_PID)
    # C (ns level 1) creates grandchild: kernel return is ns pid 2, birth is global
    tr.add("sys_enter", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID,
           comm="synth", ns_level=1, syscall_nr=56, arg0=17, arg1=0)
    tr.add("kclone_enter", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID,
           comm="synth", ns_level=1, flags=0, exit_signal=17)
    tr.add(
        "fork",
        pid=CHILD_PID,
        tgid=CHILD_PID,
        ppid=ROOT_PID,
        comm="synth",
        ns_level=1,
        parent_pid=CHILD_PID,
        parent_tgid=CHILD_PID,
        parent_comm="synth",
        child_pid=THREAD_PID,
        child_tgid=THREAD_PID,
        child_comm="synth",
        child_ns_level=1,
    )
    tr.add("kclone_return", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID,
           comm="synth", ns_level=1, ret=2)
    tr.add("sys_exit", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID,
           comm="synth", ns_level=1, syscall_nr=56, ret=2)
    tr.add("exit", pid=THREAD_PID, tgid=THREAD_PID, ppid=CHILD_PID,
           comm="synth", ns_level=1, group_dead=True)
    tr.add("exit", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID,
           comm="synth", ns_level=1, group_dead=True)
    tr.add("exit", group_dead=True)
    return tr.rows


def encode_rows(rows):
    return b"".join(
        (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode()
        for row in rows
    )


def default_watchdog():
    return {
        "schema": 2,
        "child_pid": ROOT_PID,
        "exit_code": 0,
        "signal": None,
        "timed_out": False,
        "abort_triggered": False,
        "reaped": 1,
        "elapsed_ms": 7,
        "cleanup_confirmed": True,
    }


def freeze(root, rows, *, cpus=None, root_pid=ROOT_PID, seal_mut=None,
           seal_raw=None, rows_raw=None, watchdog_override=None,
           watchdog_absent=False, seal_absent=False, events_absent=False):
    root.mkdir(parents=True, exist_ok=True)
    if rows_raw is None:
        rows_raw = encode_rows(rows)
    if cpus is None:
        cpus = sorted({0, 1} | {row["cpu"] for row in rows})
    per_cpu = {
        str(cpu): {
            "eligible": 0,
            "submitted": 0,
            "reserve_fail": 0,
            "read_err": 0,
            "map_err": 0,
            "discard": 0,
        }
        for cpu in cpus
    }
    for row in rows:
        entry = per_cpu.get(str(row["cpu"]))
        if entry is None:
            continue
        entry["eligible"] += 1
        entry["submitted"] += 1
        bits = row.get("read_error_bits", 0)
        if bits & ~(1 << 9):
            entry["read_err"] += 1
        if bits & (1 << 9):
            entry["map_err"] += 1
    totals = {
        key: sum(entry[key] for entry in per_cpu.values())
        for key in ("eligible", "submitted", "reserve_fail", "read_err", "map_err", "discard")
    }
    other_errors = totals["read_err"] + totals["map_err"] + totals["discard"]
    seal = {
        "schema": 2,
        "complete": True,
        "collector": {"pid": 4321, "stop_reason": "stdin", "exit_code": 0},
        "filter": {"mode": "tree", "root_pid": root_pid},
        "possible_cpus": len(cpus),
        "cpus": list(cpus),
        "counters": {
            "eligible": totals["eligible"],
            "submitted": totals["submitted"],
            "reserve_fail": totals["reserve_fail"],
            "other_errors": other_errors,
            "read_err": totals["read_err"],
            "map_err": totals["map_err"],
            "discard": totals["discard"],
            "consumed": len(rows),
            "bad_records": 0,
            "stable": True,
            "lost": other_errors > 0,
            "per_cpu": per_cpu,
        },
        "events": {
            "file": "events.jsonl",
            "bytes": len(rows_raw),
            "lines": len(rows),
            "sha256": hashlib.sha256(rows_raw).hexdigest(),
        },
    }
    if seal_mut is not None:
        seal_mut(seal)
    if not events_absent:
        (root / "events.jsonl").write_bytes(rows_raw)
    elif (root / "events.jsonl").exists():
        (root / "events.jsonl").unlink()
    if not seal_absent:
        if seal_raw is not None:
            (root / "seal.json").write_bytes(seal_raw)
        else:
            (root / "seal.json").write_text(json.dumps(seal, sort_keys=True) + "\n")
    wd = default_watchdog()
    if watchdog_override:
        wd.update(watchdog_override)
    if not watchdog_absent:
        (root / "watchdog.json").write_text(json.dumps(wd, sort_keys=True) + "\n")
    return seal


def verdict(root, expect=None):
    report = verify(root, expect)
    return report["verdict"], report["gaps"], report


def _write_json(path, data):
    path.write_text(json.dumps(data, sort_keys=True) + "\n")


def test_verify_accepts_clean_fork(tmp_path):
    freeze(tmp_path, clean_rows())
    v, gaps, report = verdict(tmp_path)
    assert v == "PASS", gaps
    assert report["attempts"]["successful"] == 1
    assert report["attempts"]["births"] == 1


def test_verify_accepts_early_reject_clone3(tmp_path):
    freeze(tmp_path, early_reject_rows())
    v, gaps, report = verdict(tmp_path)
    assert v == "PASS", gaps
    assert report["attempts"]["early_rejected"] == 1
    assert report["attempts"]["successful"] == 0


def test_verify_accepts_nonleader_exec_and_pidns(tmp_path):
    freeze(tmp_path / "exec", nonleader_exec_rows())
    v, gaps, _ = verdict(tmp_path / "exec")
    assert v == "PASS", gaps
    freeze(tmp_path / "pidns", pidns_rows())
    v, gaps, _ = verdict(tmp_path / "pidns")
    assert v == "PASS", gaps


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s["counters"].__setitem__("reserve_fail", 1),
        lambda s: s["counters"].__setitem__("other_errors", 1),
        lambda s: s["counters"].__setitem__("read_err", 1),
        lambda s: s["counters"].__setitem__("map_err", 1),
        lambda s: s["counters"].__setitem__("lost", True),
        lambda s: s["counters"].__setitem__("stable", False),
        lambda s: s["counters"].__setitem__("consumed", 999),
        lambda s: s["counters"].__setitem__("bad_records", 1),
    ],
)
def test_counter_gaps_block(tmp_path, mutate):
    freeze(tmp_path, clean_rows(), seal_mut=mutate)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert gaps


def test_reserve_fail_gap_is_named(tmp_path):
    def mutate(seal):
        counters = seal["counters"]
        counters["reserve_fail"] = 1
        counters["eligible"] += 1
        counters["lost"] = True
        per = counters["per_cpu"]["0"]
        per["reserve_fail"] = 1
        per["eligible"] += 1

    freeze(tmp_path, clean_rows(), seal_mut=mutate)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert "reserve_fail" in gaps


def test_missing_inputs_block(tmp_path):
    freeze(tmp_path / "noseal", clean_rows(), seal_absent=True)
    v, gaps, _ = verdict(tmp_path / "noseal")
    assert v == "BLOCKED" and "missing:seal.json" in gaps

    freeze(tmp_path / "noevents", clean_rows(), events_absent=True)
    v, gaps, _ = verdict(tmp_path / "noevents")
    assert v == "BLOCKED" and "missing:events.jsonl" in gaps

    freeze(tmp_path / "nowd", clean_rows(), watchdog_absent=True)
    v, gaps, _ = verdict(tmp_path / "nowd")
    assert v == "BLOCKED" and any(g.startswith("cleanup_unconfirmed") for g in gaps)


@pytest.mark.parametrize(
    "wd_override,needle",
    [
        ({"cleanup_confirmed": False}, "cleanup_unconfirmed"),
        ({"reaped": 0}, "cleanup_unconfirmed"),
        ({"timed_out": True}, "watchdog_timeout"),
        ({"abort_triggered": True}, "watchdog_abort"),
        ({"exit_code": 1}, "watchdog_exit"),
        ({"exit_code": None, "signal": 9}, "watchdog_exit"),
        ({"child_pid": 999}, "root_pid_mismatch"),
    ],
)
def test_watchdog_cleanup_gaps_block(tmp_path, wd_override, needle):
    freeze(tmp_path, clean_rows(), watchdog_override=wd_override)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any(needle in gap for gap in gaps), gaps


def test_empty_stream_is_not_a_pass(tmp_path):
    freeze(tmp_path, [])
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert "root_exec_missing" in gaps


def test_missing_birth_blocks(tmp_path):
    raw = clean_rows()
    del raw[3]  # remove fork birth
    freeze(tmp_path, raw)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any("birth" in gap for gap in gaps), gaps


def test_duplicate_birth_blocks(tmp_path):
    rows = clean_rows()
    dup = dict(rows[3], seq=9, ktime_ns=2000)
    rows.append(dup)
    # It still has to keep per-CPU seq contiguous for other checks; add seq 9.
    freeze(tmp_path, rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any("duplicate_birth" in gap for gap in gaps), gaps


def test_missing_exit_blocks(tmp_path):
    rows = clean_rows()
    del rows[6]  # child exit
    freeze(tmp_path, rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert "missing_exit:101" in gaps


def test_unmatched_syscall_enter_blocks(tmp_path):
    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    tr.add("sys_enter", syscall_nr=435, arg0=0, arg1=88)
    tr.add("exit", group_dead=True)
    freeze(tmp_path, tr.rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any("unmatched_sys_enter" in gap for gap in gaps), gaps


def test_early_reject_with_birth_blocks(tmp_path):
    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    tr.add("sys_enter", syscall_nr=435, arg0=0, arg1=88)
    tr.add(
        "fork",
        parent_pid=ROOT_PID,
        parent_tgid=ROOT_PID,
        parent_comm="synth",
        child_pid=CHILD_PID,
        child_tgid=CHILD_PID,
        child_comm="synth",
        child_ns_level=0,
    )
    tr.add("sys_exit", syscall_nr=435, ret=-22)
    tr.add("exit", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID, group_dead=True)
    tr.add("exit", group_dead=True)
    freeze(tmp_path, tr.rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any("early_reject_with_birth" in gap for gap in gaps), gaps


def test_non_clone3_early_reject_blocks(tmp_path):
    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    tr.add("sys_enter", syscall_nr=57, arg0=0, arg1=0)
    tr.add("sys_exit", syscall_nr=57, ret=-22)
    tr.add("exit", group_dead=True)
    freeze(tmp_path, tr.rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any("missing_kcall_for_syscall" in gap for gap in gaps), gaps


def test_kcall_return_mismatch_and_failure_birth_block(tmp_path):
    rows = clean_rows()
    rows[4]["ret"] = 999
    freeze(tmp_path / "ret", rows)
    v, gaps, _ = verdict(tmp_path / "ret")
    assert v == "BLOCKED"
    assert any("kcall_ret_mismatch" in gap for gap in gaps)

    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    tr.add("sys_enter", syscall_nr=56, arg0=0, arg1=0)
    tr.add("kclone_enter", flags=0, exit_signal=17)
    tr.add(
        "fork",
        parent_pid=ROOT_PID,
        parent_tgid=ROOT_PID,
        parent_comm="synth",
        child_pid=CHILD_PID,
        child_tgid=CHILD_PID,
        child_comm="synth",
        child_ns_level=0,
    )
    tr.add("kclone_return", ret=-12)
    tr.add("sys_exit", syscall_nr=56, ret=-12)
    tr.add("exit", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID, group_dead=True)
    tr.add("exit", group_dead=True)
    freeze(tmp_path / "failbirth", tr.rows)
    v, gaps, _ = verdict(tmp_path / "failbirth")
    assert v == "BLOCKED"
    assert any("kclone_failure_with_birth" in gap for gap in gaps)


def test_kcall_without_syscall_and_flags_blocks(tmp_path):
    tr = Trace()
    tr.add("exec", old_pid=ROOT_PID, filename="/bin/synth")
    tr.add("kclone_enter", flags=0, exit_signal=17)
    tr.add(
        "fork",
        parent_pid=ROOT_PID,
        parent_tgid=ROOT_PID,
        parent_comm="synth",
        child_pid=CHILD_PID,
        child_tgid=CHILD_PID,
        child_comm="synth",
        child_ns_level=0,
    )
    tr.add("kclone_return", ret=CHILD_PID)
    tr.add("exit", pid=CHILD_PID, tgid=CHILD_PID, ppid=ROOT_PID, group_dead=True)
    tr.add("exit", group_dead=True)
    freeze(tmp_path / "nosys", tr.rows)
    v, gaps, _ = verdict(tmp_path / "nosys")
    assert v == "BLOCKED"
    assert any("kcall_without_syscall" in gap for gap in gaps)

    rows = clean_rows()
    rows[2]["flags"] = 1 << 63
    freeze(tmp_path / "flags", rows)
    v, gaps, _ = verdict(tmp_path / "flags")
    assert v == "BLOCKED"
    assert any("invalid_kclone_flags" in gap for gap in gaps)


def test_seq_gap_duplicate_and_unknown_cpu_block(tmp_path):
    rows = clean_rows()
    rows[1]["seq"] = 7
    freeze(tmp_path, rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any(g.startswith("seq:") for g in gaps)

    rows = clean_rows()
    rows[-1]["cpu"] = 9
    freeze(tmp_path, rows, cpus=(0, 1))
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any("unknown_cpu" in gap for gap in gaps)


def test_event_schema_and_read_errors_block(tmp_path):
    rows = clean_rows()
    rows[1]["read_error_bits"] = 1
    rows[1]["read_errors"] = ["task_id"]
    freeze(tmp_path, rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any(g.startswith("event:read_errors") for g in gaps)

    rows = clean_rows()
    rows[0]["extra"] = 1
    freeze(tmp_path, rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any(g.startswith("event:fields") for g in gaps)

    rows = clean_rows()
    rows[0]["kind"] = "bogus"
    freeze(tmp_path, rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert any(g.startswith("event:kind") for g in gaps)


def test_nonleader_exec_gaps_block(tmp_path):
    rows = nonleader_exec_rows()
    rows.append({
        "schema": 2,
        "kind": "exit",
        "cpu": 0,
        "seq": 10,
        "ktime_ns": 5000,
        "pid": THREAD_PID,
        "tgid": ROOT_PID,
        "ppid": ROOT_PID,
        "ns_level": 0,
        "comm": "synth",
        "read_error_bits": 0,
        "read_errors": [],
        "group_dead": False,
    })
    freeze(tmp_path, rows)
    v, gaps, _ = verdict(tmp_path)
    assert v == "BLOCKED"
    assert "merged_birth_has_exit:102" in gaps

    rows = nonleader_exec_rows()
    rows = [row for row in rows if not (row["kind"] == "exit" and row["group_dead"] is False)]
    freeze(tmp_path / "no_leader_exit", rows)
    v, gaps, _ = verdict(tmp_path / "no_leader_exit")
    assert v == "BLOCKED"
    assert any("exec_leader_exit_count" in gap for gap in gaps)


def test_seal_and_events_integrity_gaps_block(tmp_path):
    freeze(tmp_path / "sha", clean_rows())
    path = tmp_path / "sha" / "seal.json"
    seal = json.loads(path.read_text())
    seal["events"]["sha256"] = "0" * 64
    _write_json(path, seal)
    v, gaps, _ = verdict(tmp_path / "sha")
    assert v == "BLOCKED" and "events:sha256_mismatch" in gaps

    freeze(tmp_path / "lines", clean_rows())
    evpath = tmp_path / "lines" / "events.jsonl"
    lines = evpath.read_text().splitlines()
    evpath.write_text("\n".join(lines[:-1]) + "\n")
    v, gaps, _ = verdict(tmp_path / "lines")
    assert v == "BLOCKED"
    assert any("mismatch" in gap for gap in gaps)

    freeze(tmp_path / "malformed", clean_rows())
    (tmp_path / "malformed" / "seal.json").write_bytes(b"{")
    v, gaps, _ = verdict(tmp_path / "malformed")
    assert v == "BLOCKED"
    assert any(g.startswith("malformed:seal.json") for g in gaps)

    freeze(tmp_path / "dupjson", clean_rows())
    raw = (tmp_path / "dupjson" / "seal.json").read_bytes()
    (tmp_path / "dupjson" / "seal.json").write_bytes(raw.replace(b"{", b'{"schema":2,', 1))
    v, gaps, _ = verdict(tmp_path / "dupjson")
    assert v == "BLOCKED"
    assert any("duplicate" in gap for gap in gaps)

    freeze(tmp_path / "unscoped", clean_rows(), seal_mut=lambda s: s["filter"].update(mode="all"))
    v, gaps, _ = verdict(tmp_path / "unscoped")
    assert v == "BLOCKED" and "unscoped_stream" in gaps


def test_external_seal_binding(tmp_path):
    freeze(tmp_path, clean_rows())
    digest = hashlib.sha256((tmp_path / "seal.json").read_bytes()).hexdigest()
    assert verify(tmp_path, digest)["verdict"] == "PASS"
    assert verify(tmp_path, "0" * 64)["verdict"] == "BLOCKED"


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    for exe in ("clang", "bpftool", "cc"):
        if shutil.which(exe) is None:
            pytest.skip(f"missing {exe}; cannot compile M2 prototype")
    if not Path("/usr/include/bpf/libbpf.h").exists():
        pytest.skip("missing libbpf headers")
    out = tmp_path_factory.mktemp("l3-observer-build")
    res = subprocess.run(
        ["bash", str(BUILD), str(out)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert res.returncode == 0, res.stderr[-2000:]
    for rel in ("observer.bpf.o", "collector", "watchdog", "synth/task"):
        assert (out / rel).is_file(), rel
    return out


def test_build_produces_artifacts_outside_repo(built):
    assert (built / "observer.bpf.o").stat().st_size > 0
    assert not (ROOT / "vmlinux.h").exists()


def test_synthetic_producer_unprivileged_modes(built, tmp_path):
    for args, expect in [
        (["fork"], lambda data: data["ok"] is True),
        (["clone3_bad"], lambda data: data["ok"] is True and data["errno"] == 22),
        (["vfork"], lambda data: data["ok"] is True),
        (["peer_modify", "30"], lambda data: data["ok"] >= 0),
        (["pthread_exec"], lambda data: data["starting"] is True),
    ]:
        res = subprocess.run(
            [str(built / "synth/task"), *args],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert res.returncode == 0, (args, res.stderr)
        marker = json.loads(res.stdout.splitlines()[0])
        assert expect(marker), (args, marker)


def _require_e2e():
    if os.environ.get(E2E_ENV) != "1":
        pytest.skip(f"root E2E disabled; set {E2E_ENV}=1 as root to run")
    if os.geteuid() != 0:
        pytest.skip("root E2E requires euid 0 (BPF attach / PID namespace / pidfd)")


def _wait_pidfile(path, proc, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text().strip()
            if text.isdigit():
                return int(text)
        if proc.poll() is not None:
            break
        time.sleep(0.01)
    raise AssertionError(f"pidfile {path} not written; proc rc={proc.poll()}")


def _wait_file(path, proc, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        if proc.poll() is not None:
            break
        time.sleep(0.01)
    raise AssertionError(f"file {path} not created; proc rc={proc.poll()}")


def _start_with_gate(built, work, mode_args, *, deadline_ms=8000, duration_ms=15000):
    out = work / "out"
    out.mkdir(parents=True, exist_ok=True)
    pidfile = work / "root.pid"
    gofile = work / "go"
    abort_r, abort_w = os.pipe()
    wd_path = out / "watchdog.json"
    wd = subprocess.Popen(
        [
            str(built / "watchdog"),
            "--deadline-ms",
            str(deadline_ms),
            "--abort-fd",
            str(abort_r),
            "--out",
            str(wd_path),
            "--pidfile",
            str(pidfile),
            "--gate-file",
            str(gofile),
            "--",
            str(built / "synth/task"),
            *mode_args,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        pass_fds=(abort_r,),
    )
    os.close(abort_r)
    try:
        root_pid = _wait_pidfile(pidfile, wd)
        col = subprocess.Popen(
            [
                str(built / "collector"),
                "--object",
                str(built / "observer.bpf.o"),
                "--out",
                str(out),
                "--duration-ms",
                str(duration_ms),
                "--root-pid",
                str(root_pid),
                "--ready-file",
                str(gofile),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            pass_fds=(abort_w,),
        )
        os.close(abort_w)
    except Exception:
        if wd.poll() is None:
            wd.kill()
            wd.wait()
        raise
    return wd, col, out, root_pid, gofile


def _finish_collector(col, *, stop=True):
    if stop and col.stdin is not None:
        try:
            col.stdin.write(b"x")
            col.stdin.flush()
            col.stdin.close()
        except BrokenPipeError:
            pass
    try:
        col.wait(timeout=10)
    except subprocess.TimeoutExpired:
        col.kill()
        col.wait()
        raise AssertionError("collector did not stop") from None


def _run_clean(built, work, mode_args):
    wd, col, out, _root_pid, gofile = _start_with_gate(built, work, mode_args)
    try:
        _wait_file(gofile, col, timeout=5.0)
        wd_out, wd_err = wd.communicate(timeout=20)
        assert wd.returncode == 0, (wd.returncode, wd_out, wd_err)
        wd_data = json.loads((out / "watchdog.json").read_text())
        assert wd_data["cleanup_confirmed"] is True
        assert wd_data["timed_out"] is False
        assert wd_data["abort_triggered"] is False
        assert wd_data["exit_code"] == 0 and wd_data["signal"] is None
        assert wd_data["reaped"] >= 1
    finally:
        try:
            _finish_collector(col)
        except Exception:
            if wd.poll() is None:
                wd.kill()
                wd.wait()
            raise
    report = verify(out)
    return report, wd_data


@pytest.mark.parametrize(
    "mode_args",
    [
        ["fork"],
        ["clone3_bad"],
        ["peer_modify", "120"],
        ["vfork"],
        ["pthread_exec"],
        ["pidns_reparent"],
    ],
)
def test_e2e_clean_modes(built, tmp_path, mode_args):
    _require_e2e()
    report, wd_data = _run_clean(built, tmp_path, mode_args)
    assert report["verdict"] == "PASS", report
    if mode_args[0] == "clone3_bad":
        assert report["attempts"]["early_rejected"] >= 1
    if mode_args[0] == "pidns_reparent":
        assert wd_data["reaped"] >= 2


def test_e2e_kill_collector_aborts_and_cleans(built, tmp_path):
    _require_e2e()
    wd, col, out, _root_pid, gofile = _start_with_gate(
        built, tmp_path, ["peer_modify", "20000"], deadline_ms=8000
    )
    try:
        _wait_file(gofile, col, timeout=5.0)
        time.sleep(0.05)
        col.send_signal(signal.SIGKILL)
        col.wait(timeout=5)
        wd_out, wd_err = wd.communicate(timeout=10)
        assert wd.returncode == 0, (wd.returncode, wd_out, wd_err)
        wd_data = json.loads((out / "watchdog.json").read_text())
        assert wd_data["abort_triggered"] is True
        assert wd_data["timed_out"] is False
        assert wd_data["cleanup_confirmed"] is True
        assert wd_data["signal"] == signal.SIGKILL
    finally:
        if col.poll() is None:
            col.kill()
            col.wait()
        if wd.poll() is None:
            wd.kill()
            wd.wait()
    assert not (out / "seal.json").exists()
    report = verify(out)
    assert report["verdict"] == "BLOCKED"
    assert "missing:seal.json" in report["gaps"]


def test_e2e_stop_consumption_overflows_ring_and_blocks(built, tmp_path):
    _require_e2e()
    wd, col, out, _root_pid, gofile = _start_with_gate(
        built, tmp_path, ["peer_modify", "5000"], deadline_ms=15000
    )
    try:
        _wait_file(gofile, col, timeout=5.0)
        col.send_signal(signal.SIGSTOP)
        wd_out, wd_err = wd.communicate(timeout=20)
        assert wd.returncode == 0, (wd.returncode, wd_out, wd_err)
        col.send_signal(signal.SIGCONT)
        _finish_collector(col)
    finally:
        if wd.poll() is None:
            wd.kill()
            wd.wait()
        if col.poll() is None:
            col.kill()
            col.wait()
    seal = json.loads((out / "seal.json").read_text())
    assert seal["counters"]["reserve_fail"] > 0
    assert seal["counters"]["lost"] is True
    report = verify(out)
    assert report["verdict"] == "BLOCKED"
    assert "reserve_fail" in report["gaps"]


def test_e2e_deadline_fences_and_reaps(built, tmp_path):
    _require_e2e()
    wd, col, out, _root_pid, gofile = _start_with_gate(
        built, tmp_path, ["peer_modify", "30000"], deadline_ms=800
    )
    try:
        _wait_file(gofile, col, timeout=5.0)
        wd_out, wd_err = wd.communicate(timeout=10)
        assert wd.returncode == 0, (wd.returncode, wd_out, wd_err)
        wd_data = json.loads((out / "watchdog.json").read_text())
        assert wd_data["timed_out"] is True
        assert wd_data["abort_triggered"] is False
        assert wd_data["cleanup_confirmed"] is True
        assert wd_data["signal"] == signal.SIGKILL
        _finish_collector(col)
    finally:
        if wd.poll() is None:
            wd.kill()
            wd.wait()
        if col.poll() is None:
            col.kill()
            col.wait()
    report = verify(out)
    assert report["verdict"] == "BLOCKED"
    assert "watchdog_timeout" in report["gaps"]
