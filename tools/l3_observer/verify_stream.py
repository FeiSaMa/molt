#!/usr/bin/env python3
"""M3a offline stream evidence verifier (stdlib only).

PASS (0): complete seals, zero loss counters, and the requested stream shape
(single connect+submit+ingress with contiguous offsets, or refused connect
with zero ingress).  FAIL (1): observed data contradicts the stream shape
(e.g. ingress without submit, length mismatch, offset hole, unexpected
ingress).  BLOCKED (3): missing seal/log, nonzero loss/read counters, parse
errors, or missing required evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

SOCKET_SCHEMA = 3
RECEIVER_SCHEMA = 1
ZERO_COUNTERS = ("reserve_fail", "read_err", "map_err", "discard", "bad_records", "lost")


def sha256_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    n = 0
    with path.open("rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
            n += len(b)
    return n, h.hexdigest()


def load_json(path: Path, gaps: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        gaps.append(f"missing:{path.name}")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        gaps.append(f"unreadable:{path.name}")
        return None
    if not isinstance(data, dict):
        gaps.append(f"not_object:{path.name}")
        return None
    return data


def load_jsonl(path: Path, gaps: list[str]) -> list[dict[str, Any]]:
    if not path.is_file():
        gaps.append(f"missing:{path.name}")
        return []
    out: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.endswith("\n"):
                    gaps.append(f"unterminated_line:{path.name}:{lineno}")
                    return out
                rec = json.loads(line)
                if not isinstance(rec, dict):
                    gaps.append(f"not_object:{path.name}:{lineno}")
                    return out
                out.append(rec)
    except (OSError, ValueError):
        gaps.append(f"unparseable:{path.name}")
        return []
    return out


def verify(out: Path, mode: str, port: int) -> dict[str, Any]:
    gaps: list[str] = []
    failures: list[str] = []
    checks: dict[str, Any] = {}

    sock_seal = load_json(out / "socket_seal.json", gaps)
    sock_events = load_jsonl(out / "socket_events.jsonl", gaps)
    rx_seal = load_json(out / "receiver_seal.json", gaps)
    rx_events = load_jsonl(out / "receiver.jsonl", gaps)

    if sock_seal is not None:
        if sock_seal.get("schema") != SOCKET_SCHEMA:
            gaps.append("socket_seal:schema")
        if sock_seal.get("complete") is not True:
            gaps.append("socket_seal:incomplete")
        counters = sock_seal.get("counters")
        if not isinstance(counters, dict):
            gaps.append("socket_seal:counters")
        else:
            for k in ZERO_COUNTERS:
                v = counters.get(k)
                if not isinstance(v, int) or v != 0:
                    gaps.append(f"socket_seal:counter_{k}={v}")
            if counters.get("stable") is not True:
                gaps.append("socket_seal:not_stable")
            if counters.get("consumed") != counters.get("submitted"):
                gaps.append("socket_seal:consumed_mismatch")
            if counters.get("submitted") != len(sock_events):
                gaps.append("socket_seal:line_count_mismatch")
            elig = counters.get("eligible")
            if isinstance(elig, int) and isinstance(counters.get("submitted"), int):
                rf = counters.get("reserve_fail", 0)
                discard = counters.get("discard", 0)
                if elig != counters["submitted"] + rf + discard:
                    gaps.append("socket_seal:eligible_ledger")
        ev_meta = sock_seal.get("events")
        if not isinstance(ev_meta, dict) or ev_meta.get("file") != "socket_events.jsonl":
            gaps.append("socket_seal:events_meta")
        elif (out / "socket_events.jsonl").is_file():
            nbytes, digest = sha256_file(out / "socket_events.jsonl")
            if ev_meta.get("bytes") != nbytes:
                gaps.append("socket_seal:bytes_mismatch")
            if ev_meta.get("sha256") != digest:
                gaps.append("socket_seal:sha256_mismatch")

    if rx_seal is not None:
        if rx_seal.get("schema") != RECEIVER_SCHEMA:
            gaps.append("receiver_seal:schema")
        if rx_seal.get("complete") is not True:
            gaps.append("receiver_seal:incomplete")
        if rx_seal.get("exit_reason") == "error":
            gaps.append("receiver_seal:error_exit")
        files = rx_seal.get("files")
        if not isinstance(files, dict) or not isinstance(files.get("receiver.jsonl"), dict):
            gaps.append("receiver_seal:files")
        elif (out / "receiver.jsonl").is_file():
            nbytes, digest = sha256_file(out / "receiver.jsonl")
            meta = files["receiver.jsonl"]
            if meta.get("bytes") != nbytes:
                gaps.append("receiver_seal:bytes_mismatch")
            if meta.get("sha256") != digest:
                gaps.append("receiver_seal:sha256_mismatch")
        rc = rx_seal.get("counters")
        if not isinstance(rc, dict):
            gaps.append("receiver_seal:counters")
        else:
            if rc.get("parse_errors") != 0:
                gaps.append(f"receiver_seal:parse_errors={rc.get('parse_errors')}")

    for ev in sock_events:
        if ev.get("schema") != SOCKET_SCHEMA:
            gaps.append("socket_event:schema")
            break
        if ev.get("kind") not in ("connect", "submit"):
            gaps.append("socket_event:unknown_kind")
            break
        if ev.get("read_error_bits") != 0:
            gaps.append("socket_event:read_error")
            break
    for ev in rx_events:
        if ev.get("schema") != RECEIVER_SCHEMA:
            gaps.append("receiver_event:schema")
            break
        if ev.get("kind") == "error":
            gaps.append("receiver_event:error")
            break

    connects = [e for e in sock_events if e.get("kind") == "connect" and e.get("peer_port") == port]
    submits = [e for e in sock_events if e.get("kind") == "submit" and e.get("remote_port") == port]
    accepts = [e for e in rx_events if e.get("kind") == "accept"]
    requests = [e for e in rx_events if e.get("kind") == "request"]
    recvs = [e for e in rx_events if e.get("kind") == "recv"]

    checks["socket_connect_events"] = len(connects)
    checks["socket_submit_events"] = len(submits)
    checks["receiver_accepts"] = len(accepts)
    checks["receiver_requests"] = len(requests)
    checks["receiver_recv_events"] = len(recvs)
    if rx_seal is not None and isinstance(rx_seal.get("counters"), dict):
        rc = rx_seal["counters"]
        if rc.get("accepts") != len(accepts):
            gaps.append("receiver_seal:accept_count_mismatch")
        if rc.get("requests") != len(requests):
            gaps.append("receiver_seal:request_count_mismatch")
        if rc.get("recv_events") != len(recvs):
            gaps.append("receiver_seal:recv_count_mismatch")
    if accepts and any(a.get("server_port") != port for a in accepts):
        failures.append("accept_server_port_mismatch")

    if mode == "refused":
        if accepts or requests or recvs:
            failures.append("unexpected_ingress")
        if not connects:
            gaps.append("connect_event_missing")
        else:
            ok_connects = [c for c in connects if c.get("ret") == 0]
            neg_connects = [c for c in connects if isinstance(c.get("ret"), int) and c.get("ret") < 0]
            if ok_connects:
                failures.append("unexpected_connect_success")
            if len(connects) != 1 or len(neg_connects) != 1:
                failures.append("connect_count_or_result")
            elif neg_connects[0].get("ret") != -111:
                failures.append("connect_errno_not_econnrefused")
        if submits:
            failures.append("unexpected_submit_on_refused")
    elif mode == "single":
        if not connects:
            gaps.append("connect_event_missing")
        elif len(connects) != 1:
            failures.append("connect_count")
        else:
            conn = connects[0]
            if conn.get("ret") != 0:
                failures.append("connect_not_successful")

        if not accepts and not requests and not recvs:
            failures.append("missing_ingress")
            checks["attributable_ingress"] = 0
        elif len(accepts) != 1:
            failures.append("accept_count")
        elif len(requests) != 1:
            if not requests:
                gaps.append("missing_request_boundary")
            else:
                failures.append("request_count")
        else:
            checks["attributable_ingress"] = 1
            acc, req = accepts[0], requests[0]
            cid = acc.get("conn_id")
            if req.get("conn_id") != cid:
                failures.append("request_conn_mismatch")
            client_port = acc.get("client_port")
            matching = [
                s for s in submits
                if s.get("local_port") == client_port
                or (connects and s.get("sock") == connects[0].get("sock"))
            ]
            if not matching:
                failures.append("ingress_without_submit")
            elif len(matching) > 1:
                failures.append("multiple_submit")
            else:
                sub = matching[0]
                if sub.get("ret") != sub.get("len"):
                    failures.append("submit_incomplete")
                if req.get("len") != sub.get("len"):
                    failures.append("len_mismatch")
                if req.get("offset") != 0:
                    failures.append("request_offset")
                if connects and connects[0].get("local_port") not in (None, client_port):
                    failures.append("local_port_mismatch")
                if connects and sub.get("sock") != connects[0].get("sock"):
                    failures.append("socket_identity_mismatch")
                # offset continuity of receiver stream chunks
                crecvs = sorted(
                    (r for r in recvs if r.get("conn_id") == cid),
                    key=lambda r: r.get("seq", -1),
                )
                expect_off = 0
                for idx, r in enumerate(crecvs):
                    if r.get("seq") != idx:
                        failures.append("recv_seq_gap")
                        break
                    if r.get("offset") != expect_off:
                        failures.append("offset_gap")
                        break
                    expect_off += r.get("len", 0)
                if expect_off != req.get("len"):
                    failures.append("recv_total_len_mismatch")
                if req.get("method") != "POST":
                    failures.append("method_not_post")
    else:
        gaps.append(f"unknown_mode:{mode}")

    if gaps:
        verdict, code = "BLOCKED", 3
    elif failures:
        verdict, code = "FAIL", 1
    else:
        verdict, code = "PASS", 0
    return {
        "mode": mode,
        "port": port,
        "verdict": verdict,
        "exit_code": code,
        "gaps": gaps,
        "failures": failures,
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--mode", choices=("single", "refused"), required=True)
    ap.add_argument("--port", type=int, required=True)
    args = ap.parse_args(argv)
    result = verify(Path(args.out_dir), args.mode, args.port)
    print(json.dumps(result, sort_keys=True))
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
