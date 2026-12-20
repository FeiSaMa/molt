# L3 observer M4a bypass / coverage table

Scope: M4a bypass-slice of DESIGN §C M4 (`req5`: async and import bypass,
shared file table, batch writes, other paths). This table records what the
current kernel hooks (`inet_stream_connect`, `tcp_sendmsg`, global `seq`,
producer comm prefix filter) actually observe and what remains unknown.

Verdict semantics (fail-closed): `PASS` requires unique attribution
(one connect ↔ one accept ↔ one submit ↔ one request with contiguous recv
offsets, matching sock/file identity and client_port). Any `UNKNOWN` /
`UNVERIFIED` row blocks claiming req5 completion or native eligibility; it
must never be counted as excluded.

| Path | Stimulus mode | Observed by current hook | Verdict / judgement | Status |
| --- | --- | --- | --- | --- |
| normal write/send | `synth/producer single` | yes: `inet_stream_connect` + `tcp_sendmsg` | PASS (root E2E, M3b) | OBSERVED |
| writev | `synth/bypass writev --port P` | yes: writev → sendmsg → `tcp_sendmsg` (one submit, total len) | PASS (root E2E M4a, verifier mode `writev`) | OBSERVED |
| sendmmsg | `synth/bypass sendmmsg --port P` | yes: sendmmsg → sendmsg → `tcp_sendmsg` (one message) | PASS (root E2E M4a, verifier mode `sendmmsg`) | OBSERVED |
| nonblock connect | `synth/bypass nonblock --port P` | attempt/return observed via `inet_stream_connect` kretprobe (`ret=-EINPROGRESS`); completion is NOT a separate event — confirmed only via userspace `SO_ERROR=0` plus unique submit/ingress pairing | PASS with `connect_ret=-115` recorded; completion attribution relies on the subsequent unique submit+accept pair | OBSERVED (attempt only; completion inferred) |
| dup2 | `synth/producer dup2 --port P` | yes: shared `sock`/`file` identity | PASS (root E2E, M3b) | OBSERVED |
| fd reuse | `synth/producer reuse --port P` | yes: sequential connects/submits on reused local port | PASS (root E2E, M3b) | OBSERVED |
| cross-process fork shared fd | `synth/producer cross_process --port P` | yes: connect in parent pid, submit in child pid, same sock/file; pid mismatch allowed only for shared/import modes | PASS (root E2E, M3b) | OBSERVED |
| CLONE_FILES threads | `synth/bypass clone_files --port P` | yes: thread A connects, thread B submits on shared fd table (pid differs, same tgid/sock/file/local_port) | PASS (root E2E M4a, verifier mode `clone_files`) | OBSERVED |
| SCM_RIGHTS imported fd | `synth/bypass scm_rights --port P` | yes: parent connects, child imports TCP fd over Unix socketpair and submits (submit.pid != connect.pid, same sock/file/local_port) | PASS (root E2E M4a, verifier mode `scm_rights`) | OBSERVED |
| io_uring (IORING_OP_CONNECT/SEND) | none (not implemented in M4a) | not hooked / not verified: bypasses the `inet_stream_connect`/`tcp_sendmsg` call path audited here | no evidence — fail-closed | UNKNOWN |
| io_uring SQPOLL | none (not implemented in M4a) | not hooked / not verified: kernel-thread submission changes task/comm attribution | no evidence — fail-closed | UNKNOWN |
| sendfile/splice | none (not implemented in M4a) | not hooked / not verified: sendpage/splice paths do not go through `tcp_sendmsg` probe point as tested | no evidence — fail-closed | UNKNOWN |
| other protocols: IPv6 | none (no stimulus) | `inet_stream_connect` would fire, but address extraction is IPv4-only (`L3_AF_INET`) | unverified | UNKNOWN |
| other protocols: Unix domain | none (no stimulus) | `inet_stream_connect` / `tcp_sendmsg` are TCP-only hooks; Unix sockets are outside the hook scope | outside this observer's design scope, not an exclusion of the threat | EXCLUDED_BY_DESIGN (not observed) |
| other protocols: UDP | none (no stimulus) | TCP-only hooks; no `udp_sendmsg` hook exists | outside this observer's design scope, not an exclusion of the threat | EXCLUDED_BY_DESIGN (not observed) |

## Fail-closed rules

- Every `UNKNOWN` / `UNVERIFIED` row (io_uring, SQPOLL, sendfile/splice, IPv6)
  is an open coverage gap: no report may cite this table to claim `req5`
  complete, `C-1` passed, or "native eligibility" while any row remains
  `UNKNOWN`/`UNVERIFIED`.
- `EXCLUDED_BY_DESIGN` means the path is not covered by the current hook
  scope; it is not evidence that the path is safe or controlled.
- Verifier fail-closed: ambiguous or unattributable submits (multiple matches,
  different sock/file identity, missing submit, multi-solution) are `FAIL`,
  never `PASS`.

## Generating / running M4a evidence

```bash
bash tools/l3_observer/build.sh /tmp/molt-l3-observer-m4
# per mode: start receiver.py + socket_collector, run build/synth/bypass <mode> --port P,
# stop collector via stdin newline, stop receiver, then:
python tools/l3_observer/verify_stream.py <out-dir> --mode <mode> --port P
```

Root E2E entry point: `MOLT_L3_OBSERVER_E2E=1 pytest -q tests/test_l3_observer_scope.py`
(requires root for BPF loading; non-root unit tests run without it).
