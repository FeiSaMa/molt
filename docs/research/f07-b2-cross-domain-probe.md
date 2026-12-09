# F07-P / B2 cross-domain edge — probe design and measured results

## 1. Status and scope

**Status: probe design plus one executed unprivileged probe run.** This document is not a
launcher — the launcher is the evidence-dir `scripts/probe.py` — not a prototype, and not
evidence about any live invocation. It records what one host did.

**Probes not run — P3, P4a, P4b, P5b, P5c, P6, P8 (no verdict):** the 180-line launcher
budget stopped them; none is an R6 input; unknown is not zero.

Evidence classes: `[obs]` observed here with a named artifact; `[doc]` cited man page or repo anchor; `[intent]` design intent; `[unv]` unverified with the probe that would settle it.

Host and run binding: kernel `7.3.7-zen1-1-zen`, bubblewrap `0.13.1` sha256 `33516b9cd1fa6432…`, no file capabilities (`getcap` empty), host Python `3.12.13`, sandbox `/usr/bin/python3` `3.14.10`, run date 2026-12-09, nonce `fa35b2b6` `[obs]`. The design record (`runtime-isolation-witness-architecture.md:27`) says `7.3.6-zen1-2-zen`; that drift is why every conversion below is dated.

Evidence root `~/.local/state/molt/work/f07-b2-probe.1ygxnX/`, 0700, files 0600: `scripts/` (the 180-line launcher and the 972-combination pure function) and `out/` (per-step JSON, masked log, `INDEX.sha256`). This run settles whether M-C is buildable unprivileged here and measures C-1 instead of assuming it. It supplies the B2 row left open at `runtime-isolation-witness-architecture.md:281` and does not touch F03 admission (`adapters/codex/l3/local_model.py:74-80`, BLOCKED B1) or `adapters/`.

## 2. Competing mechanisms

| ID | endpoint owner / netns | role reaches only the declared edge | cross-domain endpoint | peer attribution | fail-closed | outcome |
|---|---|---|---|---|---|---|
| M-A veth | shared ancestor userns `[doc]` | no: L3 has no ports `[doc]` | no: target-userns CAP_SYS_ADMIN `[doc]` | no `SO_PEERCRED` on AF_INET `[doc]` | RST/EOF `[intent]` | rejected (contract; P3 not run) |
| M-B fd relay | launcher `socketpair` `[intent]` | yes `[intent]` | no fd path `[intent]` | creds name the creator `[doc]` | EOF `[intent]` | transport only (P4a/P4b not run) |
| **M-C relay** | `L_i` builds `U_i`, then `N_i`; relay in `U_i` `[obs]` | **yes**: abstract name refused from `N0`/`N_B`, 111 `[obs]` | **no**: role has no cap in `U_i`; `setns` blocked at open, EACCES `[obs]` | `v_h` = relay host pid, `v_n` = 0 `[obs]` | relay exit gives EOF; not injected | **selected** |
| M-D role-built | the role `[intent]` | connectivity `[intent]` | no `[doc]` | listener is the role `[intent]` | n/a | primitive only |

Corrections carried from the plan, with this run's status:

- **C-1**. The design record's "`SO_PEERCRED` pid is host-ns pid" had no direct source; `unix(7):183-195` fixes when creds are sampled, not which pidns renders them. Measured: the witness in `I0` reads the relay's host pid, and the relay in a child pidns reads `0`; so `ucred.pid` renders in the receiver's namespace on this kernel `[obs]`.
- **C-2**. Both maps are written and re-read: `L_i` writes `0 1000 1` for `U_i`, `I_i` writes `0 0 1` for `U_role`, `setgroups=deny` in both `[obs]`.
- **C-3**. Bubblewrap `0.13.1` is non-setuid with no file capability `[obs]`, so a fork/unshare launcher is still required.

Selection: M-C, measured for the AF_UNIX leg, contract-grounded for the rest. M-A moves endpoint
identity onto veth addresses and does not improve W1/W2; M-B cannot serve a stock client; M-D
gives the listener to the role.

## 3. Topology and construction

```
U0 (uid 1000) · I0 · N0 · host mnt ns
├── W witness      pidns=I0 netns=N0 userns=U0 mnt=host CapEff=0
├── S supervisor   pidns=I0 netns=N0 userns=U0 mnt=host CapEff=0
├── L_A / L_B      pidns=I0 netns=N_A/N_B userns=U_A/U_B caps in U_i only
│   ├── A_Ri (pidns unshared) → R_i pid 1 in P_i^R, netns=N_i, userns=U_i, CAP_NET_ADMIN
│   │        └── R_hi pid 2 in P_i^R (same-pidns control only, transient)
│   └── A_Ki (pidns unshared) → I_i pid 1 in P_i^K, netns=N_i, userns=U_i
│        └── K_i pid 2 in P_i^K, netns=N_i, userns=U_role ⊂ U_i, CapEff=0, NNP=1
```

Construction, with the map writer named per write (binding invariant):

1. `S` forks `L_i`; `L_i` calls `unshare(CLONE_NEWUSER)`. **`L_i` writes its own**
   `setgroups=deny`, `uid_map=0 1000 1`, `gid_map=0 1000 1`. **`S` writes nothing.**
2. `L_i` calls `unshare(CLONE_NEWNET)`, creating `N_i` owned by `U_i`, then forks `A_Ri` and `A_Ki`; both inherit `N_i`, `U_i`, `I0`.
3. `A_Ri` calls `unshare(CLONE_NEWPID)`, forks `R_i`, and writes the fork return value (the relay's host pid, `r_host`) to a pipe **immediately after the fork**. That is the only place `r_host` is established, and it precedes every peer-credential read, so the comparison is not circular.
4. `A_Ki` calls `unshare(CLONE_NEWPID)` and forks `I_i`.
5. `I_i` forks `K_i`; `K_i` calls `unshare(CLONE_NEWUSER)`; **`I_i` writes `K_i`'s** `setgroups=deny`, `uid_map=0 0 1`, `gid_map=0 0 1`; `K_i` waits on a pipe.
6. `K_i` drops the bounding set, `capset(0,0,0)`, then `NoNewPrivs=1`. `R_i` raises `lo` with its own `CAP_NET_ADMIN` in `U_i`, binds `127.0.0.1:0`, connects to the witness path. No participant calls `exec`.

Namespaces measured in one run `[obs]`:

| process | pidns | netns | userns | mnt | CapEff | NNP |
|---|---|---|---|---|---|---|
| S, W | `pid:[4026531836]` (I0) | `net:[4026531833]` (N0) | `user:[4026531837]` (U0) | `mnt:[4026531832]` | 0 | 0 |
| R_A | `pid:[4026533150]` | `net:[4026532292]` (N_A) | `user:[4026532283]` (U_A) | same | full in U_A | 0 |
| K_A | `pid:[4026533268]` (sibling) | `net:[4026532292]` | `user:[4026533270]` (U_role) | same | 0 | 1 |

Held invariants: the three net inodes are pairwise distinct; `N_A`'s owner userns is `U_A`, not
`U0`; `I_R ≠ I_K ≠ I0`; relay `NSpid` is `<host> 1`, role is `<host> 2`; a process's self-report
and the supervisor's read of the same link agree. Reads are `/proc/<pid>/ns/{pid,net,user,mnt}`,
`NSpid` from `status`, and `ioctl(NS_GET_USERNS)` for netns ownership. `pid_for_children` is read
only after the first child exists; the run shows it equal to the process's own `ns/pid`.

Mount namespace: all participants share `mnt:[4026531832]`. The witness socket directory is
visible to the role and writable by it (same host kuid 1000, 0700, no sticky bit). Path
visibility is not a security property here; the barrier is per connection identity. P6b was not
run, so that residual stays design-known, not measured.

## 4. Assumptions and falsification

| ID | assumption | class | status here |
|---|---|---|---|
| A1 | unprivileged user namespaces allowed | `[obs]` | confirmed: `max_user_namespaces=126135`, clone=1, maps written unprivileged `[obs]` |
| A2 | plain bwrap cannot raise loopback | `[doc]`+`[obs]` | not probed (P2 variants skipped); stays `[unv]` |
| A3 | pathname AF_UNIX is not netns-isolated | `[doc]`+`[unv]` | confirmed by P4c; abstract isolation is the negative control `[obs]` |
| A4 | `SO_PEERCRED` is AF_UNIX only | `[doc]` | not probed (P5b skipped) |
| A5 | every role's host kuid is 1000 | `[obs]` | consistent: role renders uid 0 inside, witness sees 1000 `[obs]` |
| A6 | `ucred.pid` renders in the receiver pidns | `[unv]` | **confirmed**: `v_h`=host pid, `v_n`=0 `[obs]` |
| A7 | netns owned by creating userns | `[doc]` | confirmed: `N_A`→`U_A`, `N_B`→`U_B`, neither `U0` `[obs]` |
| A8 | bubblewrap fd inheritance | `[unv]` | not probed (P4a skipped) |
| A9 | nested `unshare -Urn` raises loopback | `[obs]` | not probed in this run |
| A10 | kernel and bwrap stable during the probe | `[obs]` | yes; drift versus the design record noted in §1 |
| A11 | only loopback, `socketpair`, AF_UNIX | `[intent]` | yes: no DNS, URL, or external address in the run `[obs]` |
| A12 | a launcher in `U_i` can create a netns and bind | `[doc]`+`[unv]` | confirmed: `L_i` created `N_A`, `R_i` raised `lo` `[obs]` |
| A13 | one pidns unshare per launcher; siblings need two launchers | `[doc]` | consistent: two launchers, two sibling pidns `[obs]` |

## 5. Reproducible process

Entry point, once per run, all paths outside the repository:

```bash
EVID=$(mktemp -d "$HOME/.local/state/molt/work/f07-b2-probe.XXXXXX"); chmod 700 "$EVID"
PYTHONDONTWRITEBYTECODE=1 uv run --python 3.12.13 python "$EVID/scripts/probe.py" "$EVID" <nonce>
```

P0 preflight. Reads kernel, `/proc/version`, id, host maps, three sysctls, bwrap version and hash, `getcap`, both interpreters, `os.unshare`/`os.setns`/`os.pidfd_open`, `NSpid`. PASS means every required read returned a value or an explicit absence. Measured: `P0=PASS`, `pidfd=False` (B4 stays open), `getcap` empty `[out/00-preflight.json]`.

P1 netns premise. P1a reads the three `net:[…]` inodes and each netns owner; P1b binds an abstract name in `N_A`, connects from the same domain, then from `N0` and `N_B`. Measured: `P1=PASS` — inodes `4026532292`/`4026532509`/`4026531833` pairwise distinct, owners `U_A`/`U_B`/`U0` distinct, same-domain connect ok with peer pid 1 — that control is the relay connecting to its own listener, not a second process; the two-process same-netns control is P5's `R_i`↔`R_hi` pair — both cross connects `ECONNREFUSED` (111) `[out/p1-netns.json]`.

P2 loopback, M-C shape only. `R_i` raises `lo` and connects to its own `127.0.0.1:0`; `K_i` attempts an interface-down ioctl. Measured: `P2=PASS-relay` — relay rc 0 and self-connect ok; role `CapEff=CapBnd=0`, NNP=1, its ioctl `EPERM` (1) `[out/p2-loopback.json]`. The plain, `--cap-add`, and nested variants were **not run**; D3 is INCONCLUSIVE.

P3 veth. **Not run.** Explicitly non-load-bearing; unmeasured cells stay `[unv]` with a named
probe.

P4a/P4b transport. **Not run** (bubblewrap fd inheritance; fork+unshare `socketpair` relay). They
feed only `F`, which R6 does not read.

P4c pathname AF_UNIX across netns. `R_A` connects to a pathname socket bound by the witness in `N0`, sends a token, must get one back; a process in `N0` connects to the same path as transport control. Measured: `P4c=PASS` — relay received `F07B2-PONG`, the accepted relay connection carried 10 bytes, the `N0` control was accepted (denied by identity, accepted at transport) `[out/p4c-afunix.json]`. Four connections reached the witness within 30 ms; relay B is the cross-domain transport positive with an identity negative.

P5 attribution. `v_h` is the peer pid the witness reads on the accepted relay connection; `v_n` is the peer pid the relay reads on its client socket; both are read immediately after accept/connect and before payload. Same-pidns control: `R_i` listens on an abstract name, forks `R_hi`, and the two read each other, each equal to the peer's own `getpid()`. Second pair: `R_i` listens on another abstract name and `K_i` connects; both must read 0. Measured: `P5=PASS` — `v_h=52030` equals the fork-time `r_host`, the process resolved by `v_h` has the relay's pidns inode, `v_n=0`, control reads accepted=2 / client=1 with children reporting 2 and 1, second pair 0/0 `[out/p5-peercred.json]`.

P5b/P5c. **Not run** (AF_INET `SO_PEERCRED` errno; `SCM_CREDENTIALS` spoofing). Both feed
D5(g), which stays unmeasured; D5(h) is a structural non-claim, not a probe.

P6 endpoint rebind. **Not run.** Witness-side close/unlink/rebind and the role-side path attack
stay design-known residuals.

P7 unauthorized peer and in-domain permission. Positive controls first, then negatives. Measured: `P7=INC` — all controls passed (role TCP to its relay, host `kill(r_host,0)`, role `kill(1,0)`); `kill(r_host,0)` returns `ESRCH`; `pidfd_open` was **not attempted** — `os.pidfd_open` is absent on the pinned 3.12.13 (`P0 pidfd=False`), raw syscall 434 was not exercised, and B4 stays open; interface-down `EPERM`; a role connection to the witness path is accepted at transport and denied by identity (`rx=""`, peer pid 0); collision set `A_K={1,2}` excludes `r_host` `[out/p7-unauthorized.json]`. `A_K` is the set reported: it is assembled from the role's self-reported `NSpid` (`{1, role pid 2}`), a superset; the posthoc `/proc` scan gives `[1]` only because the role had already exited. Non-collision does not depend on that difference: `r_host`=52030. The mismatch is D6(c): the role's `open("/proc/<r_host>/ns/net")` returns `EACCES` (13), so `setns` is never reached and its capability check is not exercised. The boundary holds — the role cannot obtain the descriptor — but the stated mechanism is unproven, so INC, not PASS. `N_A` is the role's own netns, so `setns` there would be a no-op; the discriminating target is `N0`, which is also blocked at `open`.

P8 fail-closed. **Not run.** The 180-line launcher carries no witness state machine, so the
event × observer table has no measured column here; expected decisions stay design intent.

P9 teardown. Terminate every member, reap, scan. Measured: `P9=PASS` — `procs=[]`, `ss_hits=0`, `ns_fd_hits=0` over `/proc/*/ns` and `/proc/*/fd` for the recorded inodes, socket path removed, `waitpid` `ECHILD` `[out/p9-teardown.json]`.

## 6. Results and the D1-D8 evidence map

Measured step verdicts (a step that was not run gets no verdict it did not earn):

| step | verdict | measured value | evidence |
|---|---|---|---|
| P0 | PASS | kernel `7.3.7-zen1-1-zen`, bwrap `0.13.1`, `pidfd=False`, `NSpid` present | `out/00-preflight.json` |
| P1 | PASS | 3 distinct netns, 3 distinct owners, same-domain ok, 2× errno 111 | `out/p1-netns.json` |
| P2 | PASS-relay | relay ioctl rc 0, role ioctl EPERM, role CapEff 0 | `out/p2-loopback.json` |
| P4c | PASS | `F07B2-PONG`, 10 bytes each way, N0 control accepted | `out/p4c-afunix.json` |
| P5 | PASS | `v_h`=host pid, `v_n`=0, control 2/1, second pair 0/0 | `out/p5-peercred.json` |
| P7 | INCONCLUSIVE | controls and negatives consistent; `setns` mechanism blocked at open | `out/p7-unauthorized.json` |
| P9 | PASS | empty process/listener/ns/fd sets, socket removed, ECHILD | `out/p9-teardown.json` |

Total function (plan §5, verified as a pure function outside the repo): 3×4×3×3×3×3 = 972
combinations, 13 ordered rules (R1-R13), 14 equivalence classes (T1-T14), each combination
hitting exactly one rule `[out/total-972.json]`. That file is a static enumeration — per-rule
counts, T1-T14 class counts, rule×`w2` pairs and the assertion `w2 empty iff R6`; it has no
per-input mapping `[out/total-972.json]`. This run's inputs P1=PASS, P2=PASS-relay, P4c=PASS,
P5a=PASS reach **R6** through `scripts/total.py rule()` (p4c=PASS, p5a=PASS) `[scripts/total.py; out/total-972.json]`,
so the result is `B2-PASS(M-C.ext)` with `w2` empty `[out/total-972.json]` (P3, P4a, P4b, P5b, P5c, P6, P8 not run; no verdict; none is an R6 input).
`w2` is defined by the selected rule, not by a separate predicate over inputs. The
`B2-FAIL(no unprivileged transport path)` corner (R13) is not reached by these inputs `[scripts/total.py; out/total-972.json]`.
P4a/P4b are unmeasured but R6 does not read them. T1-T14 class counts:
324+324+81+81+81+9+9+9+15+9+3+15+9+3 = 972; R7=18 is the sum of classes T7+T8 (9+9)
`[out/total-972.json]`.

| D | requirement (short) | status | measured | evidence |
|---|---|---|---|---|
| D1 | no privilege in the initial userns; role caps zero; maps by non-privileged writers | PASS | S uid 1000, S/W CapEff 0; relay caps only in U_A; role CapEff=CapBnd=0 NNP=1; maps `0 1000 1` / `0 0 1`, setgroups deny; no sudo/pkexec/file caps | `out/p5-peercred.json` |
| D2 | per-domain netns premise, identity plus positive control | PASS | 3 distinct net inodes and owners; same-domain self-connect ok (peer pid 1); cross-domain errno 111 twice | `out/p1-netns.json` |
| D3 | loopback per mechanism, privileged variant labelled | INCONCLUSIVE | M-C shape measured; plain/cap-add/nested not run | `out/p2-loopback.json` |
| D4 | mechanism via a total function over measured units | PASS | 972 combinations, 13 rules, 14 classes, counts sum 972, R8/R11 carry `W2-UNDECIDED` | `out/total-972.json` |
| D5 | attribution boundary incl. cross-pidns condition | PARTIAL — (a-f) PASS; (g) unrun; (h) non-claim | `v_h`=host pid, `v_n`=0, control 2/1, second pair 0/0, uid only recorded | `out/p5-peercred.json` |
| D6 | unauthorized peer rejection, fail-closed | INCONCLUSIVE | controls pass, `kill` naming ESRCH, deny by identity; rebind and P8 not run; setns blocked at open; pidfd not attempted | `out/p7-unauthorized.json` |
| D7 | teardown leaves nothing | PASS | empty process/listener/ns/fd scans, socket removed, ECHILD | `out/p9-teardown.json` |
| D8 | evidence integrity and redaction | PASS | 0700 dirs, 0600 files, `INDEX.sha256`, no `/home/` string, argv masked plus sha256; payload is synthetic F07B2 tokens/digests, no credentials | `INDEX.sha256` |

Evidence gaps against the plan: D1's plan v4 §2.4 per-write audit records (writer pid, target
userns inode, writer `CapEff` in that userns, errno, post-write maps) were not emitted — the
evidence holds final map contents and capability sets, so writer attribution is by construction.
D5's verification list also names a `/proc/<v_h>/stat` read that `p5-peercred.json` does not
contain (it has `status`, `cmdline`, `ns` links, `exe`, `uid_map`).

Unknown is not zero: P3, P4a, P4b, P5b, P5c, P6 and P8 were not run and get no verdict. They do
not feed R6, but they are not clean by absence.

## 7. Failure cases

Measured (P7): the role cannot signal the relay by pid (`kill` returns `ESRCH`; a `pidfd_open`
path was not attempted, see §9); it can read the relay's `status`, `cmdline`, `stat`, but cannot
open its `ns/net` link (`EACCES`), so it cannot enter that namespace; it cannot take the shared interface down (`EPERM`); and its
connection to the witness path is accepted at the socket layer but not answered, because the peer
pid is not the declared relay. Mapping to the design fault matrix: `ESRCH` plus the deny
correspond to F3 and F10, but that is a mapping claim, not a measured witness decision.

Not measured (P8): listener death, zero-byte accept, half frame, complete request without a
terminator, terminator then kill, deadline without EOF, second concurrent connection. Expected
outcomes (BLOCKED for truncation without a terminator, incomplete for timeout or request without
a terminator, deny for a second concurrent connection, pass only for a complete framed request)
remain design intent; this probe asserts no fail-closed verdict.

## 8. Resources and permissions

No privilege: no `sudo`, `pkexec`, file capability, setuid helper, or sysctl write `[obs]`. The
probe is uid 1000; S and W keep `CapEff=0` in the initial userns; the relay's full set is scoped
to `U_A`; the role has empty bounding/permitted/effective and `NoNewPrivs=1` `[obs]`.

No egress: only loopback TCP inside `N_A`, abstract `AF_UNIX` inside `N_i`, and one pathname
`AF_UNIX` socket in the shared mount namespace. No DNS, external address, model, provider,
receiver, or repository write from the probe. `P0` shows `getcap` empty and both host
interpreters `[out/00-preflight.json]`.

Budget and layout: the launcher is one file, `scripts/probe.py`, 180 lines as the gate's `wc -l`
reports it (181 logical lines; the last is not newline-terminated), stdlib plus `ctypes`; the
972-combination check is a second file in the same evidence `scripts/` and does no namespace
operation; the in-repo test only asserts document structure. Directories 0700, files 0600. Cleanup is P9. Process count: 14 resident at the measurement instant (8 scaffolding plus relay/init/role per domain), with `R_hi` transient; the plan's 16 assumes both `R_hi` alive at once, an upper bound rather than this run's instant.

## 9. Remaining unknowns

- On the role-side TCP leg there is no per-connection issuer-level attribution (no kernel
  credentials), only domain-level containment; issuer-level attribution is B3, not delivered.
- B4: the pinned interpreter reports `os.pidfd_open=False` `[obs]`; `pidfd_open` was not
  attempted, and raw syscall 434 was not exercised in this probe. B4 remains OPEN and unresolved.
- P4a (bubblewrap fd inheritance) and P4b (`socketpair` relay) are unmeasured, so the internal
  transport choice stays open even though R6 does not need it.
- Pathname AF_UNIX reachability across netns is measured once, on this kernel, in this mount
  topology. It is a `[unv]` general rule; P4c is the authoritative measurement.
- Shared mount namespace plus same kuid means the witness path can be unlinked or rebound by the
  role. P6b was not run; it stays the path-layer residual, not identity forgery.
- `setns` mechanism: the role stops at `open` with `EACCES`, so whether the cap check at `setns`
  would also refuse is unproven; the boundary holds either way.
- Process access is narrower than the plan predicted for namespace links: the role cannot open
  `/proc/<relay>/ns/net`, but can read `status`, `cmdline`, `stat`, and see the witness path. The
  precise kernel gate for the namespace link was not isolated.
- cgroup v2 delegation for closure (C4) is out of scope and unmeasured.

## 10. Non-claims

- No effective isolation of any invocation (N-1) and no continuity of any live invocation (N-2).
- No F03-A/B/C readiness, arm state, or acceptance.
- No claim that the witness satisfies W1-W5; only the structural per-connection part of W1 and
  the domain-level boundary of W2 were probed, and W3-W5 were not.
- No claim that the witness socket path is unreachable or unwritable by the role.
- No claim that domain-level containment is sufficient for W2.
- No claim that the role cannot regain capabilities in its own userns; only the three capability
  sets and one real ioctl attempt were measured.
- No claim that the `--cap-add` or role-side loopback policy branch is acceptable.
- No closure claim (C1-C8) and no cgroup delegation claim.
- No claim about stock Codex or OpenCode HTTP client behaviour, other kernels, bwrap versions or
  distributions, and no general AF_UNIX-across-netns rule.
- INCONCLUSIVE is never promoted to PASS, and EOF is never treated as a clean completion.
