#!/usr/bin/env python3
"""Offline M2 lifecycle verification for one collector output directory.

Stdlib only.  Reads events.jsonl, seal.json and watchdog.json and reports a
PASS (0) only for a tree-scoped, complete run without counters or lifecycle
gaps.  Any missing/unknown/lost data is BLOCKED (exit 3); malformed input is
also BLOCKED.  This does not authenticate provenance or grant qualification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict, deque
from pathlib import Path

SCHEMA = 2
CREATE_NRS = frozenset({56, 57, 58, 435})
CLONE3_NR = 435
ERR_NAMES = {
    1 << 0: "task_id",
    1 << 1: "ppid",
    1 << 2: "comm",
    1 << 3: "ns_level",
    1 << 4: "flags",
    1 << 5: "exit_signal",
    1 << 6: "child",
    1 << 7: "filename",
    1 << 8: "trace_arg",
    1 << 9: "map",
}
ERR_MASK = sum(ERR_NAMES)
MAP_BIT = 1 << 9
READ_MASK = ERR_MASK & ~MAP_BIT
COMMON_FIELDS = {
    "schema",
    "kind",
    "cpu",
    "seq",
    "ktime_ns",
    "pid",
    "tgid",
    "ppid",
    "ns_level",
    "comm",
    "read_error_bits",
    "read_errors",
}
KIND_FIELDS = {
    "sys_enter": {"syscall_nr", "arg0", "arg1"},
    "sys_exit": {"syscall_nr", "ret"},
    "kclone_enter": {"flags", "exit_signal"},
    "kclone_return": {"ret"},
    "fork": {
        "parent_pid",
        "parent_tgid",
        "parent_comm",
        "child_pid",
        "child_tgid",
        "child_comm",
        "child_ns_level",
    },
    "exec": {"old_pid", "filename"},
    "exit": {"group_dead"},
}
SEAL_KEYS = {
    "schema",
    "complete",
    "collector",
    "filter",
    "possible_cpus",
    "cpus",
    "counters",
    "events",
}
COUNTER_KEYS = {
    "eligible",
    "submitted",
    "reserve_fail",
    "other_errors",
    "read_err",
    "map_err",
    "discard",
    "consumed",
    "bad_records",
    "stable",
    "lost",
    "per_cpu",
}
CPU_COUNTER_KEYS = {
    "eligible",
    "submitted",
    "reserve_fail",
    "read_err",
    "map_err",
    "discard",
}
WATCHDOG_KEYS = {
    "schema",
    "child_pid",
    "exit_code",
    "signal",
    "timed_out",
    "abort_triggered",
    "reaped",
    "elapsed_ms",
    "cleanup_confirmed",
}
STOP_REASONS = frozenset({"stdin", "signal_int", "signal_term", "deadline"})
EXIT = {"PASS": 0, "BLOCKED": 3}


class Malformed(Exception):
    pass


def is_int(value: object) -> bool:
    return type(value) is int


def is_bool(value: object) -> bool:
    return type(value) is bool


def _no_dups(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise Malformed(f"duplicate key {key}")
        obj[key] = value
    return obj


def _no_constants(value):
    raise Malformed(f"non-finite constant {value}")


def load_json(raw: bytes, name: str):
    try:
        text = raw.decode("utf-8")
        data = json.loads(text, object_pairs_hook=_no_dups, parse_constant=_no_constants)
    except (UnicodeDecodeError, json.JSONDecodeError, Malformed) as exc:
        raise Malformed(f"{name}: {exc}") from exc
    if not isinstance(data, dict):
        raise Malformed(f"{name}: not an object")
    return data


def check_uint(value, limit=None, minimum=0):
    if not is_int(value) or value < minimum:
        return False
    return limit is None or value <= limit


class Attempt:
    def __init__(self, enter, exit_ev, idx):
        self.enter = enter
        self.exit = exit_ev
        self.enter_idx = idx[id(enter)]
        self.exit_idx = idx[id(exit_ev)]
        self.kcall = None


class KCall:
    def __init__(self, enter, ret_ev, idx):
        self.enter = enter
        self.ret_ev = ret_ev
        self.enter_idx = idx[id(enter)]
        self.ret_idx = idx[id(ret_ev)]
        self.attempt = None
        self.birth = None


def verify(outdir: Path, expect_seal_sha256: str | None = None) -> dict:
    gaps: list[str] = []
    report = {
        "schema": SCHEMA,
        "verdict": "BLOCKED",
        "gaps": gaps,
        "counts": {},
        "attempts": {},
        "seal_sha256": None,
        "events_sha256": None,
    }

    def gap(code: str):
        gaps.append(code)

    # --- seal.json --------------------------------------------------------
    seal_path = outdir / "seal.json"
    seal = None
    seal_raw = None
    if not seal_path.is_file():
        gap("missing:seal.json")
    else:
        try:
            seal_raw = seal_path.read_bytes()
            report["seal_sha256"] = hashlib.sha256(seal_raw).hexdigest()
            if expect_seal_sha256 is not None and report["seal_sha256"] != expect_seal_sha256.lower():
                gap("unexpected_seal")
            seal = load_json(seal_raw, "seal.json")
        except (OSError, Malformed) as exc:
            gap(f"malformed:seal.json:{exc}")

    # --- events.jsonl -----------------------------------------------------
    events_path = outdir / "events.jsonl"
    events_raw = None
    event_rows: list[dict] = []
    idx: dict[int, int] = {}
    events_file_ok = False
    if not events_path.is_file():
        gap("missing:events.jsonl")
    else:
        try:
            events_raw = events_path.read_bytes()
            report["events_sha256"] = hashlib.sha256(events_raw).hexdigest()
            if events_raw and not events_raw.endswith(b"\n"):
                gap("events:missing_final_newline")
            raw_lines = events_raw.splitlines()
            if any(not line for line in raw_lines):
                gap("events:blank_line")
            for line_no, line in enumerate(raw_lines, 1):
                try:
                    ev = load_json(line, f"events.jsonl:{line_no}")
                except Malformed as exc:
                    gap(f"malformed:events.jsonl:{line_no}:{exc}")
                    continue
                event_rows.append(ev)
            events_file_ok = True
        except OSError as exc:
            gap(f"malformed:events.jsonl:{exc}")

    # --- watchdog.json ----------------------------------------------------
    watchdog_path = outdir / "watchdog.json"
    watchdog = None
    if not watchdog_path.is_file():
        gap("cleanup_unconfirmed:missing_watchdog")
    else:
        try:
            watchdog = load_json(watchdog_path.read_bytes(), "watchdog.json")
        except (OSError, Malformed) as exc:
            gap(f"cleanup_unconfirmed:watchdog:{exc}")

    # --- watchdog schema --------------------------------------------------
    if watchdog is not None:
        if set(watchdog) != WATCHDOG_KEYS:
            gap("watchdog:schema_fields")
        if watchdog.get("schema") != SCHEMA:
            gap("watchdog:schema")
        if not check_uint(watchdog.get("child_pid"), minimum=1):
            gap("watchdog:child_pid")
        if not is_bool(watchdog.get("timed_out")):
            gap("watchdog:timed_out_type")
        if not is_bool(watchdog.get("abort_triggered")):
            gap("watchdog:abort_type")
        if not is_bool(watchdog.get("cleanup_confirmed")):
            gap("watchdog:cleanup_type")
        if not check_uint(watchdog.get("reaped"), minimum=0):
            gap("watchdog:reaped")
        if not check_uint(watchdog.get("elapsed_ms"), minimum=0):
            gap("watchdog:elapsed_ms")
        if watchdog.get("exit_code") is not None and not is_int(watchdog.get("exit_code")):
            gap("watchdog:exit_code")
        if watchdog.get("signal") is not None and not is_int(watchdog.get("signal")):
            gap("watchdog:signal")
        if watchdog.get("cleanup_confirmed") is not True:
            gap("cleanup_unconfirmed")
        if watchdog.get("reaped") == 0:
            gap("cleanup_unconfirmed:no_reaped")
        if watchdog.get("timed_out") is True:
            gap("watchdog_timeout")
        if watchdog.get("abort_triggered") is True:
            gap("watchdog_abort")
        if watchdog.get("exit_code") != 0 or watchdog.get("signal") is not None:
            gap("watchdog_exit")

    # --- seal schema and counters ----------------------------------------
    per_cpu_seal: dict[str, dict] = {}
    submitted_seal = 0
    if seal is not None:
        if set(seal) != SEAL_KEYS:
            gap("seal:schema_fields")
        if seal.get("schema") != SCHEMA:
            gap("seal:schema")
        if seal.get("complete") is not True:
            gap("collector_incomplete")
        collector = seal.get("collector")
        if not isinstance(collector, dict) or set(collector) != {
            "pid",
            "stop_reason",
            "exit_code",
        }:
            gap("seal:collector_fields")
        else:
            if not check_uint(collector.get("pid"), minimum=1):
                gap("seal:collector_pid")
            if collector.get("stop_reason") not in STOP_REASONS:
                gap("seal:stop_reason")
            if collector.get("exit_code") != 0:
                gap("seal:collector_exit")
        filt = seal.get("filter")
        root_pid = None
        if not isinstance(filt, dict) or set(filt) != {"mode", "root_pid"}:
            gap("seal:filter_fields")
        else:
            if filt.get("mode") != "tree" or not check_uint(filt.get("root_pid"), minimum=1):
                gap("unscoped_stream")
            else:
                root_pid = filt["root_pid"]
        report["root_pid"] = root_pid
        if watchdog is not None and root_pid is not None:
            if watchdog.get("child_pid") != root_pid:
                gap("root_pid_mismatch")

        possible = seal.get("possible_cpus")
        cpus = seal.get("cpus")
        cpu_ids: list[int] = []
        if not check_uint(possible, minimum=1):
            gap("seal:possible_cpus")
        if not isinstance(cpus, list) or not all(is_int(c) and c >= 0 for c in cpus):
            gap("seal:cpus")
        else:
            cpu_ids = cpus
            if len(set(cpu_ids)) != len(cpu_ids):
                gap("seal:cpu_duplicate")
            if is_int(possible) and len(cpu_ids) != possible:
                gap("seal:cpu_count")
        counters = seal.get("counters")
        if not isinstance(counters, dict) or set(counters) != COUNTER_KEYS:
            gap("seal:counter_fields")
        else:
            total_keys = [
                "eligible",
                "submitted",
                "reserve_fail",
                "other_errors",
                "read_err",
                "map_err",
                "discard",
                "consumed",
                "bad_records",
            ]
            for key in total_keys:
                if not check_uint(counters.get(key), minimum=0):
                    gap(f"seal:counter:{key}")
            if not is_bool(counters.get("stable")) or not is_bool(counters.get("lost")):
                gap("seal:counter_bool")
            if not all(check_uint(counters.get(k), minimum=0) for k in total_keys):
                counters = None
            else:
                if counters["reserve_fail"] > 0:
                    gap("reserve_fail")
                if counters["other_errors"] > 0:
                    gap("other_errors")
                if counters["read_err"] > 0:
                    gap("read_err")
                if counters["map_err"] > 0:
                    gap("map_err")
                if counters["discard"] > 0:
                    gap("discard")
                if counters["bad_records"] > 0:
                    gap("bad_records")
                if counters["lost"] is not False:
                    gap("lost")
                if counters["stable"] is not True:
                    gap("unstable")
                if counters["consumed"] != counters["submitted"]:
                    gap("consumed_mismatch")
                if counters["eligible"] != (
                    counters["submitted"] + counters["reserve_fail"] + counters["discard"]
                ):
                    gap("eligible_balance")
                if counters["other_errors"] != (
                    counters["read_err"] + counters["map_err"] + counters["discard"]
                ):
                    gap("other_errors_balance")
                submitted_seal = counters["submitted"]
                percpu = counters.get("per_cpu")
                if not isinstance(percpu, dict):
                    gap("seal:per_cpu")
                    counters = None
                else:
                    expected_keys = {str(c) for c in cpu_ids}
                    if set(percpu) != expected_keys:
                        gap("seal:per_cpu_keys")
                    for key, entry in percpu.items():
                        if not isinstance(entry, dict) or set(entry) != CPU_COUNTER_KEYS:
                            gap(f"seal:per_cpu_fields:{key}")
                            continue
                        if not all(check_uint(entry.get(k), minimum=0) for k in CPU_COUNTER_KEYS):
                            gap(f"seal:per_cpu_value:{key}")
                            continue
                        if entry["eligible"] != (
                            entry["submitted"] + entry["reserve_fail"] + entry["discard"]
                        ):
                            gap(f"per_cpu_balance:{key}")
                        per_cpu_seal[key] = entry
                    if per_cpu_seal:
                        sums = {k: sum(e[k] for e in per_cpu_seal.values()) for k in CPU_COUNTER_KEYS}
                        for k in ("eligible", "submitted", "reserve_fail", "read_err", "map_err", "discard"):
                            total_key = k
                            if sums[k] != counters[k]:
                                gap(f"per_cpu_sum:{total_key}")

        events_meta = seal.get("events")
        if not isinstance(events_meta, dict) or set(events_meta) != {
            "file",
            "bytes",
            "lines",
            "sha256",
        }:
            gap("seal:events_fields")
        else:
            if events_meta.get("file") != "events.jsonl":
                gap("seal:events_file")
            if not check_uint(events_meta.get("bytes"), minimum=0):
                gap("seal:events_bytes")
            if not check_uint(events_meta.get("lines"), minimum=0):
                gap("seal:events_lines")
            sha = events_meta.get("sha256")
            if not isinstance(sha, str) or len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
                gap("seal:events_sha256_format")
            if events_raw is not None:
                if is_int(events_meta.get("bytes")) and len(events_raw) != events_meta["bytes"]:
                    gap("events:bytes_mismatch")
                if isinstance(sha, str) and hashlib.sha256(events_raw).hexdigest() != sha:
                    gap("events:sha256_mismatch")
                if is_int(events_meta.get("lines")) and len(events_raw.splitlines()) != events_meta["lines"]:
                    gap("events:lines_mismatch")
                if is_int(events_meta.get("lines")) and counters is not None:
                    if events_meta["lines"] != counters["submitted"]:
                        gap("events:submitted_mismatch")
    else:
        counters = None
        root_pid = None

    # --- event schema -----------------------------------------------------
    valid_rows: list[dict] = []
    shape_ok = True
    for line_no, ev in enumerate(event_rows, 1):
        idx[id(ev)] = line_no
        kind = ev.get("kind")
        if not isinstance(kind, str) or kind not in KIND_FIELDS:
            gap(f"event:kind:{line_no}")
            shape_ok = False
            continue
        expected = COMMON_FIELDS | KIND_FIELDS[kind]
        if set(ev) != expected:
            gap(f"event:fields:{line_no}")
            shape_ok = False
            continue
        ok = True
        if ev.get("schema") != SCHEMA:
            ok = False
        if not check_uint(ev.get("cpu"), minimum=0):
            ok = False
        if not check_uint(ev.get("seq"), minimum=1):
            ok = False
        if not check_uint(ev.get("ktime_ns"), minimum=0):
            ok = False
        if not check_uint(ev.get("pid"), minimum=1):
            ok = False
        if not check_uint(ev.get("tgid"), minimum=1):
            ok = False
        if not check_uint(ev.get("ppid"), minimum=0):
            ok = False
        if not check_uint(ev.get("ns_level"), minimum=0):
            ok = False
        if not isinstance(ev.get("comm"), str):
            ok = False
        bits = ev.get("read_error_bits")
        names = ev.get("read_errors")
        if not check_uint(bits, minimum=0) or bits & ~ERR_MASK:
            ok = False
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            ok = False
        else:
            expected_bits = 0
            known = set(ERR_NAMES.values())
            if any(n not in known for n in names) or len(set(names)) != len(names):
                ok = False
            else:
                for bit, name in ERR_NAMES.items():
                    if name in names:
                        expected_bits |= bit
                if expected_bits != bits:
                    ok = False
            if bits or names:
                gap(f"event:read_errors:{line_no}")
        if kind == "sys_enter":
            if ev.get("syscall_nr") not in CREATE_NRS:
                ok = False
            if not check_uint(ev.get("arg0"), limit=(1 << 64) - 1):
                ok = False
            if not check_uint(ev.get("arg1"), limit=(1 << 64) - 1):
                ok = False
        elif kind == "sys_exit":
            if ev.get("syscall_nr") not in CREATE_NRS:
                ok = False
            if not is_int(ev.get("ret")) or not -(1 << 63) <= ev["ret"] < (1 << 63):
                ok = False
        elif kind == "kclone_enter":
            if not check_uint(ev.get("flags"), limit=(1 << 64) - 1):
                ok = False
            if not is_int(ev.get("exit_signal")):
                ok = False
            if is_int(ev.get("flags")) and ev["flags"] & (1 << 63):
                gap(f"invalid_kclone_flags:{line_no}")
        elif kind == "kclone_return":
            if not is_int(ev.get("ret")):
                ok = False
        elif kind == "fork":
            for key in ("parent_pid", "parent_tgid", "child_pid", "child_tgid"):
                if not check_uint(ev.get(key), minimum=1):
                    ok = False
            for key in ("parent_comm", "child_comm"):
                if not isinstance(ev.get(key), str):
                    ok = False
            if not check_uint(ev.get("child_ns_level"), minimum=0):
                ok = False
        elif kind == "exec":
            if not check_uint(ev.get("old_pid"), minimum=1):
                ok = False
            if not isinstance(ev.get("filename"), str) or not ev["filename"]:
                ok = False
        elif kind == "exit":
            if not is_bool(ev.get("group_dead")):
                ok = False
        if not ok:
            gap(f"event:schema:{line_no}")
            shape_ok = False
            continue
        valid_rows.append(ev)
    event_rows = valid_rows

    # --- per-CPU sequence and seal counters vs events ---------------------
    by_cpu: dict[int, list[dict]] = defaultdict(list)
    for ev in event_rows:
        by_cpu[ev["cpu"]].append(ev)
    for cpu, rows in sorted(by_cpu.items()):
        key = str(cpu)
        if per_cpu_seal and key not in per_cpu_seal:
            gap(f"event:unknown_cpu:{cpu}")
            continue
        expected_seq = 1
        for ev in rows:
            if ev["seq"] != expected_seq:
                gap(f"seq:{cpu}:{expected_seq}:{ev['seq']}")
                break
            expected_seq += 1
        if per_cpu_seal and key in per_cpu_seal:
            if len(rows) != per_cpu_seal[key]["submitted"]:
                gap(f"per_cpu_submitted:{cpu}")
            read_events = sum(1 for e in rows if e["read_error_bits"] & READ_MASK)
            map_events = sum(1 for e in rows if e["read_error_bits"] & MAP_BIT)
            if read_events != per_cpu_seal[key]["read_err"]:
                gap(f"per_cpu_read_err:{cpu}")
            if map_events != per_cpu_seal[key]["map_err"]:
                gap(f"per_cpu_map_err:{cpu}")
    if per_cpu_seal:
        for key, entry in per_cpu_seal.items():
            if entry["submitted"] != len(by_cpu.get(int(key), [])):
                gap(f"per_cpu_submitted:{key}")
            if entry["read_err"] != sum(
                1 for e in by_cpu.get(int(key), []) if e["read_error_bits"] & READ_MASK
            ):
                gap(f"per_cpu_read_err:{key}")
            if entry["map_err"] != sum(
                1 for e in by_cpu.get(int(key), []) if e["read_error_bits"] & MAP_BIT
            ):
                gap(f"per_cpu_map_err:{key}")
        if len(event_rows) != submitted_seal and seal is not None:
            gap("events:submitted_count")
    if events_file_ok and events_raw is not None and not event_rows and len(events_raw) != 0:
        gap("events:no_valid_rows")

    # --- semantic reconciliation (only if schema is usable) ---------------
    attempts_counts = {
        "create_syscalls": 0,
        "successful": 0,
        "late_rejected": 0,
        "early_rejected": 0,
        "kernel_clones": 0,
        "births": 0,
        "exits": 0,
        "execs": 0,
    }
    if shape_ok and seal is not None and root_pid is not None and is_bool(
        seal.get("complete")
    ):
        events = event_rows
        forks = [e for e in events if e["kind"] == "fork"]
        execs = [e for e in events if e["kind"] == "exec"]
        exits = [e for e in events if e["kind"] == "exit"]
        attempts_counts["births"] = len(forks)
        attempts_counts["exits"] = len(exits)
        attempts_counts["execs"] = len(execs)

        birth_by_pid: dict[int, dict] = {}
        for ev in forks:
            if ev["parent_pid"] != ev["pid"]:
                gap(f"fork_parent_pid_mismatch:{ev['child_pid']}")
            if ev["parent_tgid"] != ev["tgid"]:
                gap(f"fork_parent_tgid_mismatch:{ev['child_pid']}")
            if ev["parent_comm"] != ev["comm"]:
                gap(f"fork_parent_comm_mismatch:{ev['child_pid']}")
            if ev["child_tgid"] not in (ev["child_pid"], ev["parent_tgid"]):
                gap(f"fork_child_tgid_mismatch:{ev['child_pid']}")
            if ev["child_pid"] == root_pid:
                gap(f"birth_equals_root:{ev['child_pid']}")
            if ev["child_pid"] in birth_by_pid:
                gap(f"duplicate_birth:{ev['child_pid']}")
            else:
                birth_by_pid[ev["child_pid"]] = ev
        known_pids = set(birth_by_pid) | {root_pid}
        first_enter: dict[int, tuple[int, int]] = {}
        for ev in events:
            if ev["kind"] == "sys_enter":
                key = (ev["ktime_ns"], idx[id(ev)])
                if ev["pid"] not in first_enter or key < first_enter[ev["pid"]]:
                    first_enter[ev["pid"]] = key

        # Pair sys_enter/sys_exit per task in time order.
        sys_by_pid: dict[int, list[dict]] = defaultdict(list)
        for ev in events:
            if ev["kind"] in ("sys_enter", "sys_exit"):
                sys_by_pid[ev["pid"]].append(ev)
        attempts: list[Attempt] = []
        orphan_exits: dict[int, list[dict]] = defaultdict(list)
        for pid, rows in sys_by_pid.items():
            rows.sort(key=lambda e: (e["ktime_ns"], idx[id(e)]))
            pending: deque[dict] = deque()
            for ev in rows:
                if ev["kind"] == "sys_enter":
                    pending.append(ev)
                elif pending:
                    attempts.append(Attempt(pending.popleft(), ev, idx))
                else:
                    orphan_exits[pid].append(ev)
            if pending:
                gap(f"unmatched_sys_enter:{pid}")
        attempts_counts["create_syscalls"] = len(attempts)
        for pid, rows in orphan_exits.items():
            if len(rows) > 1:
                gap(f"duplicate_child_sys_exit:{pid}")
            for ev in rows:
                if ev["ret"] != 0:
                    gap(f"unmatched_sys_exit:{pid}")
                elif pid not in birth_by_pid:
                    gap(f"child_sys_exit_without_birth:{pid}")
                elif pid in first_enter and (ev["ktime_ns"], idx[id(ev)]) >= first_enter[pid]:
                    gap(f"child_sys_exit_after_enter:{pid}")

        # Pair kprobe/kretprobe kernel_clone per task.
        k_by_pid: dict[int, list[dict]] = defaultdict(list)
        for ev in events:
            if ev["kind"] in ("kclone_enter", "kclone_return"):
                k_by_pid[ev["pid"]].append(ev)
        kcalls: list[KCall] = []
        for pid, rows in k_by_pid.items():
            rows.sort(key=lambda e: (e["ktime_ns"], idx[id(e)]))
            pending_k: deque[dict] = deque()
            for ev in rows:
                if ev["kind"] == "kclone_enter":
                    pending_k.append(ev)
                elif pending_k:
                    kcalls.append(KCall(pending_k.popleft(), ev, idx))
                else:
                    gap(f"unmatched_kclone_return:{pid}")
            if pending_k:
                gap(f"unmatched_kclone_enter:{pid}")
        attempts_counts["kernel_clones"] = len(kcalls)
        matched_births: dict[int, KCall] = {}
        for call in kcalls:
            pid = call.enter["pid"]
            ret = call.ret_ev["ret"]
            t0 = call.enter["ktime_ns"]
            t1 = call.ret_ev["ktime_ns"]
            # sched_process_fork is emitted from wake_up_new_task, which may run
            # after copy_process returns; extend the window to the enclosing
            # create syscall exit when one is available.
            for att in attempts:
                if (att.enter["pid"] == pid
                        and att.enter["ktime_ns"] <= t0 <= att.exit["ktime_ns"]):
                    t1 = max(t1, att.exit["ktime_ns"])
                    break
            if t1 < t0:
                gap(f"kclone_time_order:{pid}")
            window_births = [
                birth
                for birth in forks
                if birth["parent_pid"] == pid and t0 <= birth["ktime_ns"] <= t1
            ]
            if ret > 0:
                if len(window_births) != 1:
                    gap(f"kclone_success_birth_count:{pid}:{len(window_births)}")
                else:
                    birth = window_births[0]
                    if birth["child_pid"] in matched_births:
                        gap(f"birth_multiple_kclone:{birth['child_pid']}")
                    else:
                        matched_births[birth["child_pid"]] = call
                    call.birth = birth
                    if call.ret_ev["ns_level"] == 0 and birth["child_pid"] != ret:
                        gap(f"birth_return_pid_mismatch:{pid}")
            elif ret < 0:
                if window_births:
                    gap(f"kclone_failure_with_birth:{pid}")
            else:
                gap(f"kclone_zero_return:{pid}")

        for birth in forks:
            if birth["child_pid"] not in matched_births:
                gap(f"birth_without_kclone:{birth['child_pid']}")

        # Match create syscalls with kernel_clone calls (and detect early rejects).
        calls_by_pid: dict[int, list[KCall]] = defaultdict(list)
        for call in kcalls:
            calls_by_pid[call.enter["pid"]].append(call)
        for att in attempts:
            pid = att.enter["pid"]
            nr = att.enter["syscall_nr"]
            ret = att.exit["ret"]
            if ret == 0:
                gap(f"syscall_zero_return:{pid}")
                continue
            candidates = [
                call
                for call in calls_by_pid.get(pid, [])
                if call.enter["ktime_ns"] >= att.enter["ktime_ns"]
                and call.ret_ev["ktime_ns"] <= att.exit["ktime_ns"]
            ]
            if len(candidates) > 1:
                gap(f"ambiguous_kcall_attempt:{pid}")
            if len(candidates) == 1:
                call = candidates[0]
                if call.attempt is not None:
                    gap(f"kcall_reused_by_attempts:{pid}")
                call.attempt = att
                att.kcall = call
                # In a nested PID namespace the syscall returns the pid as seen
                # from the caller's namespace, while kretprobe/birth carry the
                # global pid. Only require equality at namespace level 0.
                if call.ret_ev["ns_level"] == 0 and call.ret_ev["ret"] != ret:
                    gap(f"kcall_ret_mismatch:{pid}")
                if ret > 0:
                    attempts_counts["successful"] += 1
                else:
                    attempts_counts["late_rejected"] += 1
            else:
                if ret < 0 and nr == CLONE3_NR:
                    bad_birth = [
                        birth
                        for birth in forks
                        if birth["parent_pid"] == pid
                        and att.enter["ktime_ns"] <= birth["ktime_ns"] <= att.exit["ktime_ns"]
                    ]
                    if bad_birth:
                        gap(f"early_reject_with_birth:{pid}")
                    else:
                        attempts_counts["early_rejected"] += 1
                else:
                    gap(f"missing_kcall_for_syscall:{pid}:{nr}")
        for call in kcalls:
            if call.attempt is None:
                gap(f"kcall_without_syscall:{call.enter['pid']}")

        # Exec / exit lifecycle, including non-leader exec pid swap.
        exits_sorted = sorted(exits, key=lambda e: (e["ktime_ns"], idx[id(e)]))
        for ev in exits_sorted:
            if ev["pid"] not in known_pids:
                gap(f"exit_unknown_pid:{ev['pid']}")
        attributed: dict[int, int] = {}
        merged_olds: set[int] = set()
        if not any(ev["pid"] == root_pid for ev in execs):
            gap("root_exec_missing")
        execs_sorted = sorted(execs, key=lambda e: (e["ktime_ns"], idx[id(e)]))
        for ex in execs_sorted:
            pid = ex["pid"]
            old_pid = ex["old_pid"]
            if pid not in known_pids:
                gap(f"exec_unknown_pid:{pid}")
            if old_pid != pid:
                if old_pid not in birth_by_pid:
                    gap(f"exec_old_unknown:{old_pid}")
                else:
                    birth = birth_by_pid[old_pid]
                    if birth["ktime_ns"] > ex["ktime_ns"]:
                        gap(f"exec_before_thread_birth:{old_pid}")
                    if old_pid in merged_olds:
                        gap(f"duplicate_exec_old:{old_pid}")
                    merged_olds.add(old_pid)
                cands = [
                    x
                    for x in exits_sorted
                    if x["pid"] == pid
                    and x["group_dead"] is False
                    and (x["ktime_ns"], idx[id(x)]) < (ex["ktime_ns"], idx[id(ex)])
                    and idx[id(x)] not in attributed
                ]
                if len(cands) != 1:
                    gap(f"exec_leader_exit_count:{pid}:{len(cands)}")
                else:
                    attributed[idx[id(cands[0])]] = old_pid
        direct_exits: dict[int, list[dict]] = defaultdict(list)
        for ev in exits_sorted:
            if idx[id(ev)] not in attributed:
                direct_exits[ev["pid"]].append(ev)
        for old_pid in sorted(merged_olds):
            if direct_exits.get(old_pid):
                gap(f"merged_birth_has_exit:{old_pid}")
        for pid in sorted(birth_by_pid):
            if pid in merged_olds:
                continue
            count = len(direct_exits.get(pid, []))
            if count == 0:
                gap(f"missing_exit:{pid}")
            elif count > 1:
                gap(f"duplicate_exit:{pid}")
        root_exits = direct_exits.get(root_pid, [])
        if len(root_exits) != 1:
            gap(f"root_exit_count:{len(root_exits)}")
        elif root_exits[0]["group_dead"] is not True:
            gap("root_exit_not_group_dead")
        for ev in exits:
            if ev["kind"] == "exit" and idx[id(ev)] in attributed and ev["pid"] not in known_pids:
                gap(f"attributed_unknown_exit:{ev['pid']}")

    report["counts"] = {
        "events": len(event_rows),
        "by_kind": dict(
            sorted(
                (kind, sum(1 for e in event_rows if e["kind"] == kind))
                for kind in KIND_FIELDS
            )
        ),
        "by_cpu": {str(cpu): len(rows) for cpu, rows in sorted(by_cpu.items())},
    }
    report["attempts"] = attempts_counts
    if not gaps:
        report["verdict"] = "PASS"
    return report


def re_full_hex(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdefABCDEF" for c in value)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="verify M2 lifecycle output directory")
    parser.add_argument("outdir", type=Path)
    parser.add_argument("--expect-seal-sha256", default=None)
    args = parser.parse_args(argv)
    if args.expect_seal_sha256 is not None and not re_full_hex(args.expect_seal_sha256):
        parser.error("--expect-seal-sha256 must be 64 lowercase hex chars")
    report = verify(args.outdir, args.expect_seal_sha256)
    print(json.dumps(report, sort_keys=True))
    return EXIT[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
