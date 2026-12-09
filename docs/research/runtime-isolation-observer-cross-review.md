# Runtime isolation × execution observer: cross-review (F07 × F08)

## 1. Status, scope and non-authorization

**Status: document only.** This cross-review reads two design records and one executed probe. It adds
no evidence, runs nothing and re-measures nothing. It does not authorize integration, establish F03
readiness, complete F04 D5, or close any residual in either document.

It answers seven questions the designs do not answer about each other: identity dependence, domain
attribution, mutual capability assumptions, independent failure detection, seal survivability, new
blind spots, and residuals readable as coverage. Where the sources do not settle a question the
answer is `undecidable with current evidence` plus what would settle it.

## 2. Evidence inventory and method

- F07 design: `docs/research/runtime-isolation-witness-architecture.md` (296 lines; added in `37e77bd`, parent `f5fb911`).
- F07 probe: `docs/research/f07-b2-cross-domain-probe.md` (246 lines). Roots:
  `~/.local/state/molt/work/f07-b2-probe.1ygxnX/` and `~/.local/state/molt/work/f07-b2-verify.ImGHfn/`;
  every `out/*.json` below resolves to the `f07-b2-probe.1ygxnX` root.
- F08 design: branch `feat/m3-offline-receiver` @`bcd62bd`, path
  `docs/research/execution-observer-redesign.md` (404 lines). Not on this branch.
- F08 plan: branch `feat/m3-offline-receiver` @`bcd62bd`, path
  `docs/research/f08-synthetic-calibration-plan.md` (457 lines; §0 excluded from its 442-line body).

Method: compare predicates field by field. F07 values are the probe document's report; its raw JSON
was not re-read, so nothing here is an independent re-measurement. F08 has no runtime artifacts
(Stage B BLOCKED, F08 plan §15 `:395-400`), so every F08 runtime statement below is `NOT_RUN`.

## 3. Q1 — Does F07 identity depend on F08 evidence?

F07's identity is `(unit_id, invocation_id, pid, start_ticks, exe_sha256, ns_ids, socket_id,
connection_generation)` (`runtime-isolation-witness-architecture.md:105-111`). The attributes do not
share one source:

| attribute | established by | F08 dependence |
|---|---|---|
| `unit_id`, `invocation_id` | orchestration bookkeeping | none; not execution evidence |
| `pid`, `start_ticks` | `/proc` reads; the pair excludes PID reuse | none for the value |
| `ns_ids` | `/proc/<pid>/ns/*`; probe P1 measured distinct netns and owners | none for the value |
| `socket_id`, `connection_generation` | witness owns the accepted socket; structural W1/W2 | none; F08 cannot observe accepts |
| `exe_sha256` | `/proc/<pid>/exe` at read time | **binding to the invocation needs events** |

No F07 attribute *value* is F08-only; what is F08-only is the interval claim over `exe_sha256`. F07
records D-4: a re-read cannot distinguish "unchanged" from "unchanged between two reads" (`:48-49`),
so an exec to another binary and back leaves two point reads equal but changes the execution. F08's
event-mode ptrace is the only mechanism in either document that attributes an exec event over the
interval (ID-6, F08 design `:90-100`); F08 also says the *loaded image* stays unavailable and must not
be inferred from `/proc/<pid>/exe` (`:100`; R8 `:299` records only `unavailable`). F07 W4's re-parented
and double-forked members (`runtime-isolation-witness-architecture.md:123-124`) share the split: its
carrier is "cgroup scope plus mount/PID domain" (`:109-111`), a snapshot, while F08 supplies fork/
clone/exit events but only detects `CLONE_UNTRACED` (R9 `:300`). Neither alone gives attribute plus interval.

Only `socket_id` and `connection_generation` are structural from endpoint ownership, with no peer
observation (`:117-120,130-133`). The probe measured the accepting side and peer-credential rendering
(`f07-b2-cross-domain-probe.md:118,120`), not the full W1/W2 predicate.

## 4. Q2 — Can F08 observations be attributed to F07 role domains?

F08 observes a delegated cgroup scope plus `pid`/`start_ticks` and lifecycle events; its identity
classes are process, task, FD, OFD, fs object, executable and logical role
(`feat/m3-offline-receiver@bcd62bd:docs/research/execution-observer-redesign.md:88-101`). F07 defines
a role domain as `(mnt, pid, net, user, ipc, uts, cgroup)` (`runtime-isolation-witness-architecture.md:85`).

The only join key present on both sides is `(pid, start_ticks)`: F08's ID-1 `generation` comes from
`(Tgid, task start time)` or a pidfd equivalent (`execution-observer-redesign.md:92,100`), and F07
carries both fields. That joins two rows about one process at one instant, not an F08 row to an F07
*domain*: F08 event rows carry no payload-scoped ns tuple; exec rows carry `Seccomp`/`NoNewPrivs`/
`CapEff`/`uid_map`, `run-start` a mountinfo summary (`execution-observer-redesign.md:199-201`), and
cgroup membership is not namespace identity.
In the F07 probe, S and W sit in host namespaces and the role in new ones without any delegated scope
(`f07-b2-cross-domain-probe.md:39-48,64-66`). Both directions fail: a descendant can be in the scope
but not the domain, and in the domain but not the scope. F07 already says membership is scope *plus*
mount/PID domain (`:109-111`). Attribution is partial and point-in-time; a stable join is
`undecidable with current evidence` and would need per-process `ns_ids` or a shared attestation.

## 5. Q3 — Does either assume a capability the other cannot provide?

Yes, in both directions, and the missing primitives are the load-bearing ones. F08 cannot provide
endpoint ownership: event mode sees fork/exec/exit only, the ledger is abandoned, and connect/accept
is not observed (R2, `execution-observer-redesign.md:293`); C2's fence returns `ENOSYS` without
observing anything (`:143-158`). F07 W1/W2 are structural only because the witness owns the socket
(`runtime-isolation-witness-architecture.md:130-133`). F07 cannot provide exec/descendant attribution
or async closure: its witness does not trace, W4 is membership, and the probe has no state machine
(`f07-b2-cross-domain-probe.md:130-131`; F08 ID-1/ID-6 and C2 are absent from F07's table, `:168-176`).

There is no circular dependency inside either design — each names orchestration code as its trusted
base and stops. A claim that cites one to verify the other is circular at two seams. To validate the
F07 witness with F08, the F08 observer must be an ancestor of the witness and hold it in a scope it
owns, yet it must stay out of the payload scope leaf it drains
(`execution-observer-redesign.md:221-231`). To validate F08's scope membership with F07, F07 would
need cgroup membership events it does not have: C4 is a `cgroup.procs`/`cgroup.kill` snapshot whose
write access is unverified (`runtime-isolation-witness-architecture.md:156-161,291`). Both bottom out
in "the orchestration code is trusted" (`execution-observer-redesign.md:201`), which is not evidence.

One seam makes this concrete: F07's fixed edge is a pathname AF_UNIX connect the declared connector
performs itself (`f07-b2-cross-domain-probe.md:118`). F08 C1(a) sees that path as inside the visible
set, and C1(b)'s first-exec fd table never contains the client socket: F08 records neither a
violation nor a corroboration for W1/W2.

## 6. Q4 — Are watchdog and observer failures independently detectable?

F07's C1 puts the watchdog "outside the role and witness failure domains: a separate process in a
separate session, or a systemd scope, with its own heartbeat into the evidence seal"
(`runtime-isolation-witness-architecture.md:136-139`); C8 needs an independent seal re-verify
(`:150`). F8 covers watchdog **or** owner/launcher death (`:241`), and M7 claims watchdog death "is
itself a detected event" (`:176`); no watchdog was built and P8 was not run
(`f07-b2-cross-domain-probe.md:130-131`), so F07 has no runtime evidence for either edge.

The asymmetry is a reader question: owner death is detected by the watchdog, but watchdog death needs
a surviving reader of the missing heartbeat or seal slot. The design never names the verifier or puts
it outside the failure domain; if launcher and verifier coincide, either death masks the other. Whether
that is intended is `undecidable with current evidence`; a named verifier plus T8/F8 arm settles it.

F08 is more specific: three writers (observer evidence, watchdog witness, harness summary), CP-1..CP-6,
and a watchdog protocol with domain separation and arming (`execution-observer-redesign.md:174-209,221-231`).
Observer death falsifies CP-1 and leaves a `seal-absent` line; watchdog death falsifies CP-2 and makes
the observer seal `incomplete`; a double kill leaves no terminal witness, only harness state plus
missing artifacts yield `incomplete` (`:250`). `watchdog-final` is late by construction on the
protocol path, but the timeout path may seal after it and CP-3/CP-4 reject (`:226`).

A shared single point appears only when combined. If one supervisor performs both arms — F07's pre-exec
witness attach and F08's arm-ack — a death between them leaves an F07 witness with no watchdog, so
F07's detector never fires. That is a design-level ordering observation, not a measured failure: F08
rejects before release without an arm-ack (`:226`). Neither document demonstrates masking; status `NOT_RUN`.

The case that moves both predicates is a shared **watchdog**: one process serving as both F07's C1
and F08's watchdog writer means one death falsifies F07 C1 and F08 CP-2 together. Both go false, so it
still fails closed, but the closures lose independent corroboration: the observer's `containment`
liveness rows (`execution-observer-redesign.md:225`) are the only surviving detector, and F07 still
relies on the verifier it never names. No arm measured it; status stays `NOT_RUN`.

## 7. Q5 — Can evidence sealing survive partial failure?

F07 seals a hash chain over typed events plus a summary count, with `seal_prev` per event
(`runtime-isolation-witness-architecture.md:217-222`). F08 seals with
`digest = SHA-256(chain_head ‖ line_count ‖ spec_hash ‖ disposition ‖ run_id)`, a byte-level chain
over raw lines, plus watchdog-final digest equality (CP-3)
(`execution-observer-redesign.md:184-186,233-250`). Both detect truncation, a missing seal, a half
line and reordering. F08 also detects cross-artifact disagreement (CP-3) and frame-before-EOF
ordering (CP-4), because two writers describe one run. F07 has one chain and no cross-artifact
equality; it names the chain inputs but not a canonical serialization, so byte-level reproducibility
of its seal is `undecidable with current evidence` — settled only by a frozen encoding with vectors,
as the F08 plan froze V1–V5b (F08 plan `:154,400`).

Neither detects a consistent rewrite by the trusted base. F08 registers the exact residual: change
`disposition`/`run_id`/`spec_hash`, recompute `digest`, leave chain and line count alone —
predicates 5/6/7/15 pass and only CP-3 catches it
(`feat/m3-offline-receiver@bcd62bd:docs/research/f08-synthetic-calibration-plan.md:11`). If the
watchdog-final is rewritten consistently too, CP-3 also passes. F08 states local evidence is not
cryptographic proof of authorship (`execution-observer-redesign.md:201`); F07 says chains detect
truncation and reordering, "never truth" (`runtime-isolation-witness-architecture.md:221-222`) —
integrity detectors, not truth proofs, and neither has an external checkpoint.

Under partial failure F07 degrades to `incomplete`/`unknown` for a short write or missing EOF (F4,
F12), but C8 needs a live verifier. F08 degrades to CP-1 false without a seal, CP-2 false without a
watchdog, and no terminal witness on a double kill; both fail closed. The shared limit is that seal
*equality* cannot be established after both writers die: F07 C8 and F08 CP-3 each need one survivor
outside the failed pair. A combined seal needs a joint `run_id`/`spec_hash` anchor that neither
document defines, so cross-design seal comparison is `undecidable with current evidence`.

## 8. Q6 — Does the combined architecture introduce new blind spots?

Yes, at three seams.

**Shared mount namespace versus C1(a).** The probe keeps every participant in `mnt:[4026531832]`,
with the witness path visible to and writable by the role (`f07-b2-cross-domain-probe.md:74-77`);
P6b (rebind) was not run (`:125-126,223-224`). F08 C1(a) defines the "path visible set" from per-exec
mountinfo (`execution-observer-redesign.md:133-136`), so a shared mount namespace makes that set the
host set: the predicate is satisfied, the summary merely records the shared mount, and C1(c) excludes
inherited/outside fds and shared memory (`:137`). Compound gap: unlinking or rebinding the witness path
reads as "inside the visible set" to F08 and a design-known residual to F07; neither records a
violation for the other. Identity-per-connection denied the probe's role connection at identity (P7
overall INCONCLUSIVE, `f07-b2-cross-domain-probe.md:128`), but availability is not identity.

**Unfenced relay with CAP_NET_ADMIN.** In the probe the relay `R_i` holds the full set in `U_A`,
including `CAP_NET_ADMIN`, while role `K_i` has `CapEff=CapBnd=0`, `NNP=1` in `U_role ⊂ U_i`
(`f07-b2-cross-domain-probe.md:43-47,64-66`). F08's seccomp fence is injected on the launched payload
path (`execution-observer-redesign.md:115-131,143-158`); the relay is a separate process in the role's
netns and ancestor userns, not the payload. F07 explicitly allows a connector inside a role domain
(`runtime-isolation-witness-architecture.md:99-101`). So "the role domain has closed async channels"
is true only for the payload, not for the domain as F07 defines it: a scope mismatch, not a bypass.

**Cgroup leaf accounting.** F08 drains the payload scope leaf and keeps the observer out
(`execution-observer-redesign.md:221-223`); F07 C4 needs the unit cgroup empty
(`runtime-isolation-witness-architecture.md:147`). If the relay sits in neither leaf — or a third —
both "empty" checks can be true while it still owns the endpoint; the probe used no delegated scope,
so nothing measured settles where it sits (`f07-b2-cross-domain-probe.md:230`). That is
`undecidable with current evidence`; settle it with a launch spec naming the relay's leaf and pidns.

## 9. Q7 — Is any residual presented as verified coverage?

Yes. These items are residuals or unrun probes in their own documents but sit beside measured PASS
rows, so a reader can mistake them for covered.

F07 side:

- M-C selection and `B2-PASS(M-C.ext)` cover the AF_UNIX transport leg only; P3, P4a/P4b, P5b/P5c, P6
  and P8 were not run and get no verdict (`f07-b2-cross-domain-probe.md:9-10,112-131,179-180`).
- D5 is PARTIAL (`(g)` unrun, issuer attribution is B3), D3 and D6 are INCONCLUSIVE (D6 because `setns`
  was blocked at `open` and its capability check was never exercised), and B4 is open with
  `os.pidfd_open=False` measured and syscall 434 untried (`:164-171,215-218,225-226`).
- W1-W5 are not claimed — only the structural per-connection part of W1 and the domain-level boundary
  of W2 were probed (`:236-239`); C1-C8 are not claimed and cgroup delegation is unmeasured (`:230,243`).
- D4's 972 combinations are a static enumeration with no per-input mapping; reaching R6 through the
  pure function is a mapping claim, not an event-by-event witness run (`:149-157`). D8 covers probe
  artifact permissions and redaction, not the F07 seal.

F08 side (all runtime `NOT_RUN`):

- R1 (OFD), R5 (shared memory) and R6 (inherited fd) are excluded from C1, not covered by its three
  layers (`execution-observer-redesign.md:137,292,296-297`). R2 is fenced, not observed; R4 (unknown
  async paths beyond E) is the complement of an eight-member enumeration and is a plan item
  (`:293,295`). "C2 closed" must not be read as "all async paths closed".
- R3, R7, R8, R9, R10, R11 and R12 are non-claims or deferred (`:294,298-303`); R7/R8 are `unavailable`
  by design and R9 is detect-only.
- The CP table is a predicate specification: Stage B is BLOCKED, all twelve budget rows are `pending`,
  and the eleven injection arms have not run (F08 plan `:333-350,395-400`).
- CP-5 ②③④ are watchdog self-report without a second artifact; independent verification is a new
  mechanism (U6, F08 plan `:260`), so "drained and independently checked" reads more than the plan grants.

## 10. Status table

Values are from the allowed set; "combined" is the strongest statement the pair supports, not a
measured integration, because no joint run exists. `BLOCKED` marks a precondition already known unmet;
`PARTIAL` means one side's offline evidence reaches part of the dimension. Cells are per-dimension,
not per-artifact and not a ranking: F07 values reflect probe measurement, F08 values are runtime-only.

| dimension | F07 status | F08 status | combined | evidence |
|---|---|---|---|---|
| Domain construction (userns/netns, distinct net inodes) | OFFLINE_PROTOTYPE_VERIFIED | NOT_RUN | PARTIAL | probe P1/P2 `f07-b2-probe.1ygxnX/out/p1-netns.json`,`f07-b2-probe.1ygxnX/out/p2-loopback.json`; F08 design `:115-131` unrun |
| Role capability suppression (CapEff/CapBnd 0, NNP 1) | OFFLINE_PROTOTYPE_VERIFIED | NOT_RUN | PARTIAL | probe D1/P2/P7; F08 design `:269-287` unrun |
| W1 structural leg (witness-owned accept) | OFFLINE_PROTOTYPE_VERIFIED | NOT_RUN | PARTIAL | probe P4c/P5; F08 cannot observe accepts (R2) |
| W2 peer attribution (cross-pidns rendering) | PARTIAL | NOT_RUN | PARTIAL | probe P5, D5(g) unrun, B3 open |
| Descendant coverage / process generation | NOT_RUN | NOT_RUN | NOT_RUN | F07 W4 `:123-124`; F08 ID-1 `:92,100`; no run |
| Exec attribution (`exe_sha256` continuity) | NOT_RUN | NOT_RUN | NOT_RUN | F07 D-4 `:48-49`; F08 ID-6/R8 `:90-100,299` |
| Async channel closure (E fence) | NOT_RUN | NOT_RUN | NOT_RUN | F08 C2/R2/R4 `:143-158,293,295`; no run |
| Evidence seal (truncation/reorder) | NOT_RUN | NOT_RUN | NOT_RUN | F07 `:217-222` design only, no seal run; F08 CP-1..CP-4 `:184-186,233-250` specified but unrun; no joint encoding |
| Watchdog independent failure detection | NOT_RUN | NOT_RUN | NOT_RUN | F07 `:136-139,241` design only, verifier unnamed; F08 `:221-231,250` specified but unrun; P8 and all arms unrun |
| Closure C1-C8 / CP-1..CP-6 | NOT_RUN | NOT_RUN | NOT_RUN | F07 C1-C8 never attempted, C4 delegation write access unverified `:156-161,291`; F08 Stage B BLOCKED |
| Teardown leaves nothing | OFFLINE_PROTOTYPE_VERIFIED | NOT_RUN | PARTIAL | probe P9 `f07-b2-probe.1ygxnX/out/p9-teardown.json`, probe topology only |
| Cross-domain path to witness endpoint | PARTIAL | NOT_RUN | PARTIAL | probe P4c/P7, P6b unrun; F08 C1(c)/R5/R6 |
| Admission-contract inversion (B1) | BLOCKED | NOT_RUN | BLOCKED | F07 B1 `:278-280`; F08 out of scope |

## 11. Undecidable with current evidence

- Who verifies the F07 seal when launcher and watchdog both die: needs a named verifier and a T8/F8 arm.
- Whether an F08 row joins an F07 namespace tuple: needs per-process `ns_ids` or a shared attestation.
- Whether the deployed F07 launcher keeps the probe's shared mount namespace: needs a spec and probe.
- Which cgroup leaf holds F07's relay: needs the launch spec plus a teardown scan including it.
- Whether the F07 chain has a canonical byte encoding: needs a frozen encoding and vectors.
- Whether F08's CP-5 ②③④ can be independently verified: the plan requires a new mechanism.
- Whether F07's and F08's seals can be compared for one run: no shared `run_id`/`spec_hash` exists.

## 12. Non-claims

No effective isolation, no live-invocation continuity, no F03-A/B/C readiness or arm state, no F04 D5
completion, no F08 calibration result, no closure C1-C8 or CP receipt, no integration readiness, no
promotion. A `PASS` in the F07 probe is a probe-step verdict under the probe's own inputs, not a
launcher, witness or closure verdict (`f07-b2-cross-domain-probe.md:137-157`). An F08 CP table is a
predicate design, not a calibrated result; nothing here authorizes merging the designs or running either one.
