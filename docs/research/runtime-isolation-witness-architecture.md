# Runtime isolation and witness architecture (F07)

## 1. Status and non-claims

**Status: design record only.** Baseline `f5fb911`. This document fixes domain, witness and
closure invariants for a future live launcher, compares candidate mechanisms honestly, and
scopes a synthetic prototype that is **not** built here.

It does not change F03 acceptance, never authorizes launch, dispatch or model use, is not
evidence of effective isolation, is not an L3 zero-provider observer, is not a boundary
against a malicious process, and does not approve any privilege.

Claims this document explicitly does **not** make:

- N-1 effective isolation of any invocation, past or future;
- N-2 continuity proof for any live invocation (no live invocation is in scope);
- N-3 stock-Codex behaviour, classification or retry semantics;
- N-4 F03-A, F03-B or F03-C acceptance, or any readiness/arm state;
- N-5 observer sufficiency under `docs/operations/adapter-v0-contract.md:233`;
- N-6 that any mechanism row below has been prototyped or probed to completion.

Every capability statement carries an evidence class: `[obs]` observed (command, date, host,
kernel, bwrap version), `[doc]` documented (man page, version, repo anchor), or `[intent]`
design-intent. `[unv]` marks an explicitly unverified item with the probe that would settle
it. Statements that fit no class are deleted, not softened.

Host facts are volatile: kernel `7.3.6-zen1-2-zen`, bwrap `0.13.1` (`/usr/bin/bwrap`, mode
0755, non-setuid), systemd 262, 2026-12-08. Another host or version may differ.

## 2. Defects, with anchors

The current launcher cannot produce the artefact its own offline oracle demands.

- **D-1 shared network domain.** `adapters/l3_support/sandbox.py:129-133` launches each role
  with `--unshare-pid --unshare-ipc --unshare-uts` and no network flag; the argv and the
  replay both show inner `net:[4026531833]` equal to host `net:[4026531833]` `[obs]`.
- **D-1b user domain and UID non-attribution.** There is no explicit *policy*, but bwrap is
  non-setuid and unprivileged, and each invocation incidentally creates a fresh user
  namespace: inner `user:[4026532867]` ≠ host `user:[4026531837]`, `uid_map` reads
  `1000 0 1`, and the child's host-side uid is 1000 `[obs]`. Consequence: every role
  surfaces to the host as uid 1000, so **UID cannot attribute a peer**. Attribution must
  rest on pid + start ticks + socket identity, never on uid.
- **D-2 admission encodes the defect as contract.** `adapters/codex/l3/local_model.py:74-80`
  requires `ident["namespaces"]["net"] == own["net"]` for every role, and `role_isolation`
  compares `pid` and `mnt` only.
- **D-3 raw capture.** `adapters/l3_support/sandbox.py:139-142` persists each role's raw
  stdout+stderr to `raw/<case>-<role>.log`.
- **D-4 point-in-time binding.** `Binding.verify` (`sandbox.py:196-221`) re-reads identity
  once; it cannot distinguish "unchanged" from "unchanged between two reads".
- **D-5 census reduction.** `wire_admission.py:220-226` reduces a caller-supplied census;
  its docstring says "missing is not empty", but the reducer cannot establish that the
  census was complete. `wire_admission.py:191-209` states plainly that two snapshots are
  not continuity evidence.
- **D-6 prior art confirms the shape.** `docs/operations/harness-adapters.md:241` records
  three distinct mount/PID namespaces and one shared netns; `:129` records that bwrap
  0.13.1 cannot raise loopback under `--unshare-net`, while nested `unshare -Urn` works
  `[doc]`.
- **D-7 observer gate stopped here.** `docs/operations/l3-observer-requirements.md:24,26`
  (snapshots are not absence; not a security boundary), `:43` (pinned interpreter once
  lacked `os.pidfd_open`), `:97` (FD number, inode, port, `/proc` holder are insufficient).

**Named conflict with two owners.** The live admission rule (`local_model.py:74-80`)
enforces a shared netns; the offline corroboration oracle
(`adapters/codex/l3/wire_admission.py:228-244`) requires four pairwise-distinct root/mnt/
pid/net domains, and is called only from `adapters/codex/tests/test_codex_local_model.py`
`[doc]`. The two cannot both be authoritative. Inverting admission is a **proposed**
change, not performed here: it needs an owner and a review gate that re-runs the F03
admission suite against the new contract. This document asks @dong856, the integration
owner recorded in `AGENTS.md` §六 for `adapters/`. `[obs]` `.github/CODEOWNERS` has no rule
for root `adapters/` (only `/molt/adapters/` → @dong856); coverage is absent, not implied.

## 3. Trust model and non-goals

The threat is a role that is buggy, misconfigured or compromised *from within its own
surface*, plus accidental traffic and accidental credential exposure. The witness is a
bookkeeping authority, not a security boundary `[doc]`
(`docs/operations/l3-observer-requirements.md:26`). A malicious process with kernel or
ptrace-level control is out of scope, and no claim here survives one.

Non-goals: stock Codex, any model, molt state, external network, GPU, performance tuning,
multi-host topology, SELinux/AppArmor policy design, and any live dispatch authority.

## 4. Domains and fixed edges

A role domain is the tuple `(mnt, pid, net, user, ipc, uts, cgroup)`. Launch requires this
conjunction, and any unmet item aborts **before** exec:

1. each role has its own mount, PID and network domain;
2. no role shares a network domain with another role, the worker, or the host;
3. every endpoint has exactly one declared owning role, and its identity is the
   `(domain, address, port)` triple — `127.0.0.1:P` is a different endpoint in each netns;
4. permitted traffic is exactly native→shim and shim→upstream `POST /v1/responses` plus
   their replies; nothing else, in either direction;
5. no path from a provider role to the native control endpoint, the seed source,
   credentials or host routes — via mount, inherited or transferred descriptor, namespace
   entry, process access, or relay;
6. no relay other than the declared fixed-edge connector (one-shot, per-edge, declared) —
   the connector ban is scoped so that the declared connector is not itself a violation;
7. a connector may run inside a role's domain, but the endpoint it serves is owned by that
   role, and a connector may not serve endpoints in two domains; a process that bridges
   both edges from one domain violates item 3.

## 5. Identity model

A witness identity is `(unit_id, invocation_id, pid, start_ticks, exe_sha256, ns_ids,
socket_id, connection_generation)`. `pid` alone is never an identity: `start_ticks` plus
`exe_sha256` exclude PID reuse and exec replacement, and `connection_generation` excludes
descriptor/inode recycling across accepts. Socket inode and FD number are corroboration
only `[doc]` (`l3-observer-requirements.md:97`). Descendants are members of the domain that
spawned them, including re-parented and double-forked members; membership is carried by the
cgroup scope plus the mount/PID domain, not by a parent link. UID is not an attribute (D-1b).

## 6. Witness

Over the whole interval, not by sampling, the witness must establish:

- W1 **listener ownership** by exactly one authorized role, with identity attributes
  sufficient to exclude PID reuse, exec replacement and descriptor/inode recycling;
- W2 **peer attribution** for every accepted connection, tied to the authorized role and to
  the declared fixed edge (domain, address, port);
- W3 **declared observation windows** with monotonic deadlines, so a gap is `unknown`, not
  `clean`;
- W4 **descendant coverage** inside each domain, including re-parented and double-forked
  members;
- W5 **self-detection of failure**, emitting `incomplete`/`unknown` and blocking handoff.

The witness attaches before role exec (pre-exec barrier). A late attach is `unknown`, by
W3, never a clean window.

Limitation: there is no unprivileged event source for `connect`/`accept` without
interposition. Therefore either the witness **is** the fixed edge (owns the accepted
socket, so W1/W2 are structural), or W1/W2 stay BLOCKED. Privileged alternatives
(eBPF, audit, netlink diag with `CAP_NET_ADMIN`) are not approved by this document.

## 7. Watchdog and closure

The watchdog lives outside the role and witness failure domains: a separate process in a
separate session, or a systemd scope, with its own heartbeat into the evidence seal.

Closure is the simultaneous satisfaction of:

- C1 independent watchdog outside the role and witness failure domains;
- C2 bounded shutdown deadline, enforced by the watchdog, not the launcher;
- C3 every member terminal and reaped through identity-bound handles (pidfd or verified
  equivalent), not by `kill(pid)`;
- C4 the unit cgroup empty;
- C5 no listener, socket, namespace pin or held domain;
- C6 no evidence writer alive;
- C7 every evidence channel at EOF;
- C8 the seal independently re-verified.

Missing evidence yields BLOCKED/incomplete, never pass. Watchdog death and witness loss
each invalidate the run; neither silently reduces coverage. A reducer over a
caller-supplied census is not closure `[doc]` (`wire_admission.py:220-226`).

Cgroup v2 delegation is closure-critical: C4 and `cgroup.kill` teardown depend on writing a
scope the launcher owns. If no delegated scope can be obtained and its `cgroup.kill` write
verified, C4 is unsatisfiable and the run is BLOCKED — never downgraded to "processes
exited". `[obs]` `cgroup.kill` exists under `user.slice/user-1000.slice` and
`cgroup.subtree_control` delegates `cpu memory pids`; write access from a fresh scope is
`[unv]` and is the first F07-P probe.

## 8. Mechanism comparison

Tag legend: `·u` unprivileged, `·p` privileged; `[obs]`/`[doc]`/`[intent]`/`[unv]` evidence
class. Every cell names both.

| ID | capability | identity | race | observer-death | privilege | portability | evidence |
|---|---|---|---|---|---|---|---|
| M1 | one mnt/pid/net/ipc/uts/user domain per role ·u [intent] | ns ids + pid + start ticks ·u [intent] | exec before attach leaves a gap ·u [doc] | domain dies with ns; nsfs pin visible after exit ·u [doc] | unprivileged userns; bwrap non-setuid ·u [obs] | userns availability host-dependent ·u [doc] | replay: shared net, fresh userns ·u [obs] |
| M2 | delegated cgroup v2 scope; `cgroup.kill`; `cgroup.procs` census ·u [obs]/[unv] | scope path + pid ·u [obs] | kill races fork; `cgroup.kill` closes it in-kernel ·u [doc] | empty scope and kill write are independently checkable ·u [intent] | user-delegated scope; no root ·u [obs] | systemd 262 user delegation present; other hosts unknown ·u [obs] | leaf exists, write unverified ·u [obs]/[unv] |
| M3 | pidfd terminal detection ·u [intent] | pidfd pins identity across reuse ·u [doc] | pidfd opened after exit is EBADF/ESRCH, not clean ·u [doc] | pidfd readable state is inspectable by watchdog ·u [intent] | `os.pidfd_open` or syscall 434 ·u [unv] | pinned 3.12.13 once lacked it ·u [doc] | recorded gate stop; recheck pending ·u [doc]/[unv] |
| M4 | mount propagation and nsfs pin detection ·u [doc] | root `st_dev/st_ino` + mnt ns ·u [doc] | shared propagation can re-expose a mount ·u [doc] | pin survives owner death, so it is post-hoc evidence ·u [intent] | unprivileged binds inside own userns ·u [obs] | bwrap-style re-mount order host-specific ·u [doc] | `/proc/*/ns/*` after exit ·u [intent] |
| M5 | socket/peer attribution via `SO_PEERCRED` + per-connection generation ·u [doc] | pid + start ticks + generation; OFD open ·u [doc]/[unv] | accept before creds read is a TOCTOU window ·u [doc] | witness-owned socket dies with witness ·u [intent] | unprivileged for own sockets only ·u [obs] | `SO_PEERCRED` pid is host-ns pid ·u [doc] | gate stop at OFD attribution ·u [doc]/[unv] |
| M6 | lifecycle observation: pidfd + cgroup + subreaper + children ·u [intent] | cgroup membership + pidfd, not parent link ·u [intent] | `clone3` raceless coverage not established ·u [doc] | watchdog can recount after witness death ·u [intent] | subreaper is unprivileged ·u [doc] | reparenting semantics stable, tracing not ·u [doc] | gate STOP at clone3 TOCTOU ·u [doc] |
| M7 | watchdog: separate session/scope, deadline, own heartbeat ·u [intent] | own pid + start ticks + seal slot ·u [intent] | lost heartbeat is treated as failure, not silence ·u [intent] | its death is itself a detected event ·u [intent] | unprivileged process or user scope ·u [obs] | systemd scope optional ·u [doc] | no prototype yet ·u [intent] |

Recipes and fallbacks (unprivileged first):

- **M1** recipe: launch a synthetic role and read its `ns/*` ids plus `uid_map` from the
  host. Fallback if veth is needed: nested `unshare -Urn` per edge, `[unv]` (B2).
- **M2** recipe: `systemd-run --user --scope` and write `cgroup.kill`; fallback: pidfd sweep
  over `cgroup.procs` plus re-read until empty, weaker against concurrent forks.
- **M3** recipe: `python -c 'os.pidfd_open(pid)'` on the pinned interpreter; fallback:
  syscall 434, then `/proc/pid` polls marked `[unv]`.
- **M4** recipe: spawn, exit, then scan `/proc/*/ns/mnt` for the dead ns id; fallback: none
  — a surviving pin is a closure failure, not a warning.
- **M5** recipe: connect from a synthetic peer, read `SO_PEERCRED`, compare pid+start ticks;
  fallback: witness-owns-socket topology (M1/M7), which makes attribution structural.
- **M6** recipe: double-fork and re-parent a child, then require cgroup+pidfd agreement;
  fallback: none for clone3 coverage — it stays out of scope.
- **M7** recipe: kill the witness and require the watchdog to seal `incomplete`; fallback:
  systemd scope timer, same predicate.

## 9. Lifecycle and race analysis

Phases: plan → preflight (domains, endpoints, policy) → pre-exec barrier (witness attached)
→ steady (accepts, edges) → shutdown (deadline) → seal (independent re-verify).

- R1 attach race: exec before witness attach ⇒ window is `unknown`; prevented by the barrier.
- R2 rebind: a listener may close and reopen on the same port; the generation changes and
  W1 fails instead of accepting the new socket.
- R3 PID reuse: start ticks and exe digest are compared, so a recycled pid is a mismatch.
- R4 double fork: membership follows the cgroup, so an orphan grandchild is still counted.
- R5 descriptor transfer: `SCM_RIGHTS`/`CLONE_FILES` cross-domain transfer is F10, and the
  receiver sees a socket whose peer credential belongs to the sender's role, not its own.
- R6 shutdown vs accept: a connection accepted after the deadline is a survivor (F11).
- R7 short write: a truncated event is `incomplete`, not a partial pass (F12).

Rule: **unknown is not zero.** Absence of an observation is never evidence of absence; every
gap carries `unknown`, and any `unknown` blocks handoff `[doc]`
(`l3-observer-requirements.md:24,26`). Two snapshots are not continuity `[doc]`
(`wire_admission.py:191-209`).

## 10. Evidence format

Events are typed JSONL: `{seq, monotonic_ns, deadline_ns, unit_id, invocation_id, kind,
subject, identity_digest, detail_enum, seal_prev}`. `kind` and `detail_enum` are closed sets;
free text is not evidence. Windows are declared up front with deadlines; a window with no
terminal event is `unknown`. The seal is a hash chain over event digests plus a summary
count. Digests and chains detect truncation and reordering only, never truth `[doc]`
(`AGENTS.md` §二).

Never retained: raw role bytes, credentials, seed, prompts, model text, absolute home paths.
Retained: enums, aliases, digests, counts, namespace ids, kernel/bwrap versions.

## 11. Fault matrix

Detecting layers: witness / watchdog / closure / seal. Outcomes: abort, deny, BLOCKED, and
`pass` only under a complete C1-C8 receipt (F5 alone).

| ID | trigger | expected observation | detecting layer | required outcome | coverage |
|---|---|---|---|---|---|
| F1 | listener disappears | W1 gap or extra accept without owner | witness | abort | F07-P:T1 |
| F2 | listener identity changes (rebind/exec/PID reuse/descriptor recycling) | identity mismatch on pid, start ticks, exe or generation | witness | abort | F07-P:T2 |
| F3 | unauthorized peer | peer identity not the declared role for that edge | witness | deny | F07-P:T3 |
| F4 | peer disconnect mid-connection | short/incomplete reply channel, not clean EOF | witness + seal | BLOCKED | F07-P:T4 |
| F5 | normal exit | terminal + reaped, cgroup empty, channels EOF | closure | pass only with C1-C8 | F07-P:T5 |
| F6 | crash | terminal without protocol close; channels not at EOF | closure | BLOCKED | F07-P:T6 |
| F7 | descendant survives | cgroup non-empty or nsfs pin after exit | closure | abort | F07-P:T7 |
| F8 | watchdog **or owner/launcher** exits | lost heartbeat / missing seal slot | watchdog | BLOCKED | F07-P:T8 |
| F9 | witness loss | `incomplete` marker, coverage gap recorded | closure | BLOCKED | F07-P:T9 |
| F10 | ambiguous ownership (shared file table, transferred descriptor, inherited listener) | two candidate owners or peer creds from another role | witness | deny | F07-P:T10 |
| F11 | shutdown deadline exceeded | survivors after deadline | watchdog | abort | F07-P:T11 |
| F12 | incomplete evidence (short write, missing EOF, seal mismatch) | truncation or mismatch on re-verify | seal | BLOCKED | F07-P:T12 |

F8 binds the F03 requirement for timeout/launcher-loss/worker-loss controls
(`docs/operations/codex-adapter-v0.md:108`); a dead launcher must not leave a run that
"looks finished" because the remaining evidence still seals.

## 12. Prototype plan (not built here)

This task writes only this document and its contract test: no prototype code, no launcher
change. Future slice `F07-P` needs its own plan and budget approval.

| file | role | cap |
|---|---|---|
| `adapters/l3_support/unit.py` | unit spec, domain plan, launch/teardown, closure predicate | 170 |
| `adapters/l3_support/witness.py` | continuous witness, typed events, heartbeat, loss detection | 140 |
| `adapters/l3_support/edge.py` | fixed-edge connector (only if the relay option wins) | 90 |
| `adapters/codex/tests/test_runtime_isolation_witness.py` | F1-F12 mapped tests | 220 |
| total | | 620 |

Test roster: T1-T12 above, one per F row; T5 is the only row allowed to reach pass, and only
with a complete C1-C8 receipt. Evidence roster: per-run directory outside the repo, typed
events, seal, version block, never raw role bytes. Privileges: none by default (user
namespaces, nested `unshare -Urn`); candidate fallbacks named and probed, not assumed:
`CAP_NET_ADMIN` for veth, `CAP_SETUID`+`newuidmap`+`/etc/subuid` for per-role uids, delegated
scope for `cgroup.kill`. Shared netns is not an acceptable fallback at any privilege.

Stop criteria: stop and return the measured delta if a required row must be dropped to fit a
cap; if a section can only be written by presenting an unverified capability as fact; if a
reviewer requires an effective-isolation or live-result claim; or if a test can only pass by
asserting prose.

## 13. Open items and BLOCKED

- **B1** admission-contract inversion (`local_model.py:74-80`). Changing it alters F03
  admission semantics and is not authorized in F07. Proposal owner @dong856; gate = F03
  admission suite re-run under the inverted rule. No edit to `local_model.py` here.
- **B2** unprivileged cross-domain edge (veth vs fd relay) unverified. Probe must record,
  per endpoint: which namespace created it, the owning user namespace, the capability set
  inside that userns, and whether the *launcher outside* can repeat the operation. A veth
  created from inside a role's own userns succeeding is not evidence of feasibility.
- **B3** OFD-level peer attribution without ptrace (`l3-observer-requirements.md:97`)
  unverified; open item, not claimed solved.
- **B4** pidfd availability: the pinned 3.12.13 interpreter once lacked `os.pidfd_open`
  (`l3-observer-requirements.md:43`). Both the availability check and the syscall-434
  fallback are mandatory.
- **Closure-critical, folded into C4 (not a separate B item):** delegated cgroup scope
  write unverified; if it fails, closure is unsatisfiable and runs are BLOCKED.

Provenance note: the "reviewed fail-closed launch" next step and the F03-A debit
(234 used, 366 of 600 remaining) live in the F03-A build record, not in a ledger file
`[obs]` `docs/execution-todo.md` is untracked and absent at `f5fb911`; it must not be cited
as if present.
