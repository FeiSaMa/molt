---
as_of: 2026-12-13
baseline: "dae1f6f7ac7336fdf2c66e12c5653a40a64af53f"
post_baseline_reconciliation: "2026-12-19 / bff5eb6. Limited to merged F09 evidence citations (#88), the F08 synthetic reference (#91), and the adapter CLI boundary check (#95). Other observations and test results retain their original audit basis."
method: "For each invariant, read the code that enforces it and the test that exercises it, then state the gap between the two. 'Proves' names the property the executing test actually establishes; 'does not prove' names properties the same test cannot establish. No invariant is upgraded to make the map uniform. R1-R16 statuses follow the assignments fixed for this run; where that assignment used a non-closed-set label for that state this file uses DOCUMENTED, the closed-set token required by this run's vocabulary."
scope: "Kernel invariants K1-K10 (crates/molt-kernel), the sixteen drafted Run-Contract invariants R1-R16 (docs/research/run-contract.md), eight evidence invariants E1-E8 at the only level the external audit supports, and the class of properties that no local artefact can decide."
does_not_own:
  - "State names and transition owners → [state model](state-model.md)"
  - "Durability ordering and non-atomic boundaries → [data flow](data-flow.md)"
  - "Per-contract status register and full evidence columns → [implementation-documentation audit](../recovery/implementation-documentation-audit.md)"
  - "ADR rationale and unrecorded decisions → [decision log](decision-log.md)"
  - "Phase gates → [long-term architecture](../roadmap/long-term-architecture.md)"
---

# Invariant Map

## Purpose & method

An invariant is a property that must hold at every observable moment, not a feature. This map
does three things: it fixes the exact statement of each invariant, names the code path that
enforces it, names the test that exercises it, and — the part usually omitted — states what
that test does **not** prove. A test that passes because the system fails closed proves
refusal, not repair; a hash-chain test proves internal consistency, not authenticity.

Tiers: `EXECUTED` means the test is part of the baseline suite run recorded in
[repository state](../recovery/v8-repository-state.md):110-115 (27 kernel tests, 1060 Python
tests, 88 adapter tests); this document cites that run and did not re-execute it.
`SOURCE-READ` means the code was read but not run in this pass; `SELF-REPORTED` means the
claim comes from another repository or an unexecuted branch; `NOT-RUN` means a test file
exists but was not exercised; `DIGEST-REPORTED` means only a summary was available.

`INDEPENDENTLY_VERIFIED` is used nowhere in this document: no non-implementer run of any molt
invariant exists.

**Path shorthand.** `state.rs`, `log.rs`, `cas.rs`, `manifest.rs`, `lib.rs`, and `main.rs`
mean `crates/molt-kernel/src/<name>`; `orchestrator.py`, `record.py`, and `transport.py`
mean `adapters/opencode/<name>`; `test_l1.py` and `test_l2.py` mean
`adapters/opencode/tests/<name>`; `ipc_e2e.rs` means `crates/molt-kernel/tests/ipc_e2e.rs`.
Each shorthand resolves to exactly one file.

## Kernel invariants

### Summary

| ID | Definition | Scope | Implementation | Test | Status | Tier |
| --- | --- | --- | --- | --- | --- | --- |
| K1 | At most one writer holds the state lock for a mutation; losers fail fast with `tx_locked` | one state root | `crates/molt-kernel/src/log.rs:29-41`; `main.rs:466`, `:687` | `tests/test_kernel_transactions.py:231`; `crates/molt-kernel/src/state.rs:797` | IMPLEMENTED | EXECUTED |
| K2 | A committed generation is exactly `previous + 1`, and `previous` equals the last confirmed record's pointer | confirmed log | `state.rs:333`, `:180-211` | `state.rs:782` | IMPLEMENTED | EXECUTED |
| K3 | A commit is confirmed only at the HEAD rename plus directory fsync, not at the log-segment fsync | log + HEAD | `log.rs:189-243` (`:209`, `:232-234`); `state.rs:338` | `crates/molt-kernel/tests/ipc_e2e.rs:544` | IMPLEMENTED | EXECUTED |
| K4 | Same request ID and same `(manifest,ts)` returns the recorded result; same ID different parameters conflicts; different ID same `(manifest,ts)` conflicts | one state root | `state.rs:307-331`; [ADR-0026](../decisions/0026-cross-request-id-dedup.md):12-20 | `state.rs:782`; `ipc_e2e.rs:216` | IMPLEMENTED | EXECUTED |
| K5 | Recovery reconciles chain, payloads, monotonicity, and journal/current/latest before every commit, and rejects rather than repairs any conflict | confirmed log + journal | `state.rs:222-285` | `state.rs:860`, `:886`, `:932` | IMPLEMENTED | EXECUTED |
| K6 | CAS objects are content-addressed, published without overwrite, and re-hashed on every read | object store | `cas.rs:339-398`, `:456-480` | `cas.rs:616`, `:642`, `:665` | IMPLEMENTED | EXECUTED |
| K7 | A manifest has exactly `{roots,tree_hash}`; roots are single components; paths are normal, non-ancestral; entries are `type=file` with `size` equal to CAS length and `mode <= 0o777` | manifest object | `manifest.rs:26-86` | `manifest.rs:117-143` | IMPLEMENTED | EXECUTED |
| K8 | A checkpoint binds state identity, generation, and log prefix; verification accepts only an exact confirmed prefix and export never overwrites | log prefix | `state.rs:680-736`; `main.rs:13-40` | `state.rs:981`; `tests/test_kernel_transactions.py:202` | IMPLEMENTED | EXECUTED |
| K9 | GC keeps every object reachable from any log payload, commit manifest, or archive manifest, and only deletes the rest, after writing a plan | object store + refs | `state.rs:432-544` | `state.rs:1001`; `ipc_e2e.rs:267` | IMPLEMENTED | EXECUTED |
| K10 | The log is internally consistent: contiguous sequence, `prev` links, recomputed record hashes, HEAD equal to the last record, all payloads present, `current == latest`, no journal | confirmed log | `log.rs:107-151`; `state.rs:550-588` | `state.rs:898`, `:907`, `:932` | IMPLEMENTED | EXECUTED |

### K1 — single writer

**Proves.** Concurrent commits cannot interleave: the loser receives `tx_locked`
(`main.rs:466`) and a second `serve` on the same state exits with "already running"
(`tests/test_kernel_transactions.py:231`). Readers never observe a partial generation
(`state.rs:797`).

**Does not prove.** The lock is advisory `flock` on a file opened without `O_NOFOLLOW`
(`log.rs:30-35`), so a process that ignores the lock, or one that replaces `LOCK` with a
symlink before acquisition, is not stopped by the kernel. It says nothing about network
filesystems. Socket-level exclusion and file-lock exclusion are two separate guards.

### K2 — monotonic generation

**Proves.** A gap, a wrong `previous`, or a duplicate `request_id` in confirmed history makes
`commits()` fail (`state.rs:190-200`), which makes recovery and audit fail.

**Does not prove.** Generation is not a compare-and-swap token: the kernel has no
`expected_generation` parameter, so two clients that read generation `N` and commit
sequentially both succeed at `N+1` and `N+2`. Callers that need CAS emulate it one layer up
(`molt/versioning.py:192-199`; see [decision log](decision-log.md#a-kernel-holds-no-generation-cas)).

### K3 — durable commit point

**Proves.** The independent-process crash matrix pauses the kernel at six points and sends
`SIGKILL`; recovery twice yields the old pointer before HEAD rename and the new pointer after
it (`ipc_e2e.rs:544`; narrative in
[transaction state machine](../research/v2-transaction-state-machine.md):12-16).

**Does not prove.** Fault injection models only pause and `SIGKILL`
(`crates/molt-kernel/src/lib.rs:8-28`; the pause loop is `:25-27`). It does not model power
loss, lost write cache, or a filesystem that violates fsync ordering. It also does not prove
that a *reader* sees the new generation promptly, only that it never sees a partial one.

### K4 — idempotency and cross-ID deduplication

**Proves.** A lost-response retry under the same ID returns the recorded generation
(`ipc_e2e.rs:178`); a different ID carrying the same `(manifest,ts)` is refused with
`request_conflict` instead of creating a second generation (`ipc_e2e.rs:216`;
`state.rs:323-331`).

**Does not prove.** It proves a property of *one* state instance. It does not deliver
exactly-once external effects, and it does not detect the same logical operation retried with
a fresh `ts` — ADR-0026 requires the caller to persist both values
([ADR-0026](../decisions/0026-cross-request-id-dedup.md):21-23).

### K5 — fail-closed recovery

**Proves.** Six tamper cases applied to a two-generation state — object changed, object
deleted, log truncated, log reordered, `current` changed, manifest changed — each makes both
`audit` and `recover` fail (`state.rs:932-975`). A journal that disagrees with confirmed
history is rejected (`state.rs:860`).

**Does not prove.** It proves refusal, not repair. It cannot distinguish an honestly
truncated confirmed tail from a forged shorter chain without an external checkpoint
([transaction state machine](../research/v2-transaction-state-machine.md):54). Recovery is
not forensic: it takes the writer lock and may rewrite `current`.

### K6 — CAS immutability and verify-on-read

**Proves.** An existing object is never replaced (`linkat` with no overwrite,
`cas.rs:375-396`); every read recomputes SHA-256 and rejects a mismatch (`cas.rs:456-480`); a
symlinked bucket parent is rejected on read and write (`cas.rs:642`, `:665`).

**Does not prove.** There is no per-object metadata, so the store cannot distinguish "written
by this state" from "restored from a copy"; it cannot report when an object was written. A
deleted object is detected as missing, but a re-added object with the same hash is
indistinguishable — by design, since the hash fixes the bytes, not the provenance.

### K7 — manifest structural validation

**Proves.** Traversal (`../`, absolute, `a//b`, backslash, NUL), symlink entries, ancestor
collisions, size mismatch, and mode above `0o777` are all rejected
(`manifest.rs:117-143`).

**Does not prove.** Manifest paths are logical names the kernel never resolves on disk
(`manifest.rs:25`). Validation proves the *reference set* is well-formed, not that an
application exported those exact bytes to a working tree; adapters re-verify separately
(`adapters/opencode/orchestrator.py:113-122`).

### K8 — checkpoint exact confirmed prefix

**Proves.** A checkpoint verifies while its prefix is intact even after the chain advances,
and fails on a wrong `log_hash`, a `log_seq` beyond the chain, a wrong `state_id`, or a
rollback/fork (`state.rs:981-999`).

**Does not prove.** Checkpoints are unsigned: the eight fields carry no attester identity or
signature (`state.rs:691`). Anyone who can write the file can forge one, and the tool cannot
tell a genuine export from a fabricated one. Trust is entirely in the custodian
([kernel CLI](../operations/kernel-cli.md):56-57).

### K9 — GC root coverage without lease

**Proves.** After archive and rollback, every object reachable from the current manifest,
any commit manifest, any archive manifest, and any log payload survives GC, and unreachable
objects are listed in `audit/gc-plan.json` before deletion (`state.rs:1001-1026`;
`ipc_e2e.rs:267`).

**Does not prove.** There is no lease or reservation. An object uploaded for a commit that
has not yet been confirmed is *not* a root, so a concurrent GC can delete it between upload
and commit; the deletion is not journaled, so it leaves no audit record of what was removed
(`state.rs:534-541`). This is a limitation, not a defect to be fixed by adding a lease
mechanism (see [decision log](decision-log.md#b-kernel-gc-has-no-lease)).

### K10 — audit chain internal consistency only

**Proves.** Any interior edit, truncation at the confirmed end, reorder, or missing payload
breaks the chain and fails audit (`log.rs:107-151`; `state.rs:907`, `:932`).

**Does not prove.** Internal consistency is not authenticity. An actor who controls the whole
state directory can recompute the entire chain and a matching HEAD, producing a consistent
but different history; the chain has no external anchor. This is stated in
[architecture](../architecture.md):51 and in
[transaction state machine](../research/v2-transaction-state-machine.md):54.

## Run Contract R1-R16

The contract is a research draft (`docs/research/run-contract.md:3`), and no Run entity
exists in the kernel or CLI. "IMPLEMENTED" below therefore always means *adapter scope*:
the property holds for the opencode/codex fixture adapters, not for a Run subsystem.

| ID | Statement (abridged) | Status | Implementation | Test | Tier |
| --- | --- | --- | --- | --- | --- |
| R1 | A Run binds exactly one committed snapshot at start | PARTIAL | `adapters/opencode/orchestrator.py:104-131` pins one snapshot | `test_l1.py:115`; `adapters/opencode/tests/test_l2.py:223` | SOURCE-READ + EXECUTED |
| R2 | The binding is immutable for the Run lifetime | PARTIAL | pin survives active-pointer moves (`orchestrator.py:113-122`) | `adapters/opencode/tests/test_l2.py:223` | SOURCE-READ + EXECUTED |
| R3 | Run identity is stable on repeated queries | PARTIAL | adapter record identity; no `run_id` | `adapters/opencode/tests/test_l2.py:362`, `:374`, `:453` | SOURCE-READ + EXECUTED |
| R4 | `latest`/`active` are not valid inputs | PARTIAL | rejected at `orchestrator.py:108-111` | no test injects `latest`/`active` | SOURCE-READ |
| R5 | Unknown result must not create a second binding | IMPLEMENTED (adapter scope) | claim `O_EXCL` + record before send (`orchestrator.py:197-203`) | `test_l2.py:396`, `:413`, `:473`; `adapters/conformance/tests/test_contract.py:151` | SOURCE-READ + EXECUTED |
| R6 | Executor and config are opaque references | IMPLEMENTED | identity partition table `docs/operations/adapter-v0-contract.md:16-31` | `adapters/conformance/tests/test_contract.py` | SOURCE-READ + EXECUTED |
| R7 | Evidence and artifacts are optional and explicitly associated | DOCUMENTED | `run-contract.md:19` | none | SOURCE-READ |
| R8 | A local binding is not proof of external execution | DOCUMENTED | `run-contract.md:20`; stated as a non-claim | none | SOURCE-READ |
| R9 | One atomic binding per scope | IMPLEMENTED (adapter scope) | kernel request-ID idempotency + claim exclusivity (`state.rs:307-331`) | `test_l2.py:374`; `adapters/conformance/tests/test_contract.py:168` | SOURCE-READ + EXECUTED |
| R10 | Snapshot identity is immutable, verifiable content | IMPLEMENTED | `manifest.rs:26-110`; `cas.rs:456-480` | `manifest.rs:117` | SOURCE-READ + EXECUTED |
| R11 | Confirm binding and descriptor, then intent, before dispatch | PARTIAL | intent record is fsynced before the single send (`record.py:60-93`; `orchestrator.py:204`, `:220`), but no binding/descriptor stages and `harness_request_id` is always null (`record.py:47-49`) | `test_l2.py:396`, `:413` | SOURCE-READ + EXECUTED |
| R12 | Declared input is not proof of actual consumption | DOCUMENTED | `run-contract.md:24`; native attribution BLOCKED (`docs/operations/adapter-v0-contract.md:235`) | none | SOURCE-READ |
| R13 | Snapshot reference lifecycle and reclamation | DOCUMENTED | `run-contract.md:25`; kernel GC knows log/archives only (`state.rs:432-544`) | none | SOURCE-READ |
| R14 | Event history is independently verifiable | PARTIAL | kernel chain + checkpoint only (`log.rs:107-151`; `state.rs:680-736`) | `state.rs:981`; `tests/test_kernel_transactions.py:202` | SOURCE-READ + EXECUTED |
| R15 | Recovery stays within declared adapter capability | PARTIAL | `require_capability` exists (`adapters/opencode/orchestrator.py:463`) but is only unit-tested (`adapters/opencode/tests/test_l1.py:324`); native C1-C10 unverified (`docs/operations/harness-adapters.md:352-357`) | `adapters/opencode/tests/test_l1.py:324` | SOURCE-READ + EXECUTED |
| R16 | Immutable Execution Descriptor | DOCUMENTED | `run-contract.md:28`; no descriptor entity exists | none | SOURCE-READ |

**Reading the table.** PARTIAL rows are not "almost implemented" in the Run sense; they are
adapter-scope guards that cover one clause of a multi-clause invariant. R5 and R9 are the
strongest: the claim file and record ordering give a real one-shot property with crash tests.
R4 is the weakest PARTIAL because the rejection exists but nothing tests it. The full
per-row evidence with the original wording is in
[implementation-documentation audit](../recovery/implementation-documentation-audit.md):44-62.

## Evidence invariants (F09)

The evidence-receipt lifecycle is not implemented in this repository. The status below is the
external audit's verdict, formed against the tool's pre-fix master `8227122` (330 lines); the pinned commit `5221491` (433 lines) adds the fixes noted per row. Nothing was re-run here. The [merged F09 audit](../research/evidence-receipt-lifecycle-audit.md#4-e1e8-invariant-results-and-proposed-resolution-approval-pending)
retains the inspected verdicts in its E1–E8 table
(`docs/research/evidence-receipt-lifecycle-audit.md:112-121`). Its verdict vocabulary is ENFORCED / PARTIAL / NOT;
this map renders PARTIAL as PARTIAL and NOT as UNVERIFIED, because "not enforced" is a
verified absence only for the code that was read, not an independent test result.

| ID | Invariant (audit short name) | Audit verdict (quoted) | Status (closed set) | Gap at the external tool |
| --- | --- | --- | --- | --- |
| E1 | Candidate immutability | PARTIAL | PARTIAL | default input binds HEAD + scoped files, but no-path stages are unchecked and the digest includes the absolute root (F09 audit:114) |
| E2 | Receipt binding | PARTIAL | PARTIAL | receipt stores ticket/session/report/input/decisions but no commit, mode, or explicit paths; input is root-bound (F09 audit:115) |
| E3 | Required evidence | PARTIAL | PARTIAL | `decisions == []` bypasses report checks; the Verify kind is absent (F09 audit:116) |
| E4 | Ordering | NOT | UNVERIFIED | no commit concept or ordering gate (F09 audit:117) |
| E5 | Idempotency | PARTIAL | PARTIAL | ticket registration mints a new UUID; repeat acceptance errors instead of returning the same receipt (F09 audit:118) |
| E6 | Failure attribution | PARTIAL | PARTIAL | candidate/report failures produce no receipt; a commit failure is unrepresentable (F09 audit:119) |
| E7 | Historical preservation | PARTIAL | PARTIAL | audit revision: `INSERT OR REPLACE` without prior snapshot; the pin adds snapshot-then-replace (`feisama-base@5221491 scripts/opencode-digest:268-277`, `:278`) and an append-only `dispatch_history` (`:211-225`), so this gap is historical, not current |
| E8 | Reconciliation | NOT | UNVERIFIED | acceptance hardcodes the default fingerprint; no identity-mode column; recomputation cannot reproduce an earlier identity (F09 audit:121) |

At the pinned commit the F09 workstream revision-assesses E1-E8 as implemented with residuals on E1 (no-path dispatch, root-bound `--evidence`), E2 (receipt omits mode/paths), and E5 (ticket minting not idempotent), while E4 has no commit gate. That reassessment is DIGEST-REPORTED, not independently verified; this map keeps the audit's pre-fix verdicts in the table and records the delta here so neither revision is misattributed.

**What the external evidence supports.** At most: the tool has a stored row with a state
derived from columns, and several invariants are partially enforced by validation checks. It
does not support any claim that receipts are idempotent, ordered against commits, or
reconcilable after HEAD moves. This is below the threshold for `TESTED` or
`INDEPENDENTLY_VERIFIED`; it is `SELF-REPORTED` throughout.

## Undecidable by construction

Four classes of property cannot be decided by the artefacts in this repository, no matter how
many tests are added. Listing them prevents a future reader from treating a passing test as
evidence for one of them.

1. **The hash chain is not tamper-proof.** `log.rs:141` re-derives each record hash from the
   record bytes; `log.rs:148` compares the last hash to HEAD. Both operations are local. An
   actor controlling the state directory can rewrite the log and HEAD consistently. Only an
   independently held checkpoint that is known to be newer can detect the difference, and
   only relative to that anchor ([transaction state machine](../research/v2-transaction-state-machine.md):54).
2. **There is no attestation.** No component signs anything. The checkpoint has eight fields
   and no signature or key identity (`state.rs:691`); `state_id` is a content hash of the
   state root, not a hardware or operator identity (`state.rs:598-610`). A checkpoint proves
   "this prefix existed in a state with this id at export time" to a party that trusts the
   exporter, and nothing more.
3. **Seals are synthetic-only.** #91 (`c07cf80`) merged the F08 test reference,
   which evaluates synthetic inputs and has no runtime caller. [F08 design](../research/f08-plan-integrity-design.md)
   bounds the checks to offline integrity and leaves observer calibration open.
4. **Local idempotency is not external exactly-once.** The kernel can guarantee that one
   request ID yields one generation. It cannot guarantee that an external system executed the
   corresponding action once; local state and external systems share no atomic transaction
   (`docs/operations/kernel-cli.md:39-40`;
   [external integration](../operations/external-integration.md):49). A rollback likewise
   does not cancel an external action.

## Adapter CLI boundary

#95 (`cd2598b`) adds a blocking static check for molt imports, Unix/kernel socket use,
and broker-state references, with a scoped network allowance for named L3 files.
Its scope is statically detectable source patterns. C-3 also requires evidence about
modification of the integrated party’s code. **Tier:** SOURCE-READ. [CI coverage](../operations/ci-test-module-coverage.md)

## Gap summary

| Gap | Invariant(s) | Consequence | Recorded in |
| --- | --- | --- | --- |
| No expected-generation parameter in the kernel; CAS emulated above it | K2 | a stale caller must be rejected by the broker, not the kernel | [decision log](decision-log.md#a-kernel-holds-no-generation-cas) |
| GC has no lease or reservation | K9 | an uploaded-but-uncommitted object can be collected | [decision log](decision-log.md#b-kernel-gc-has-no-lease) |
| No transaction abort RPC; abort is an implicit journal delete | K5 | an aborted transaction is never an observable state | [decision log](decision-log.md#c-abort-is-implicit-with-no-rpc) |
| Fault injection covers pause and SIGKILL only | K3 | power-loss and write-cache reordering are unmodelled | `crates/molt-kernel/src/lib.rs:8-28` |
| Checkpoints are unsigned and have no attester identity | K8, K10 | detection requires an independently held anchor | `state.rs:691` |
| Tree publication has no fsync | SM5 (see state model) | visibility is atomic, durability is not | `molt/version_files.py:122-146` |
| `harness_request_id` is always null | R11 | the adapter cannot attribute a harness-side identity | `adapters/opencode/record.py:47-49` |
| Native capability rows C1-C10 are unverified | R15 | recovery gating is unit-tested, not exercised end to end | `docs/operations/harness-adapters.md:352-357` |
| Run contract is a draft with no entity | R1-R16 | every "IMPLEMENTED" is adapter scope | `docs/research/run-contract.md:3` |
| Evidence receipts live outside molt and are only self-reported | E1-E8 | no in-repo verification is possible | `docs/recovery/v7-architecture-integration-assessment.md:31-37` |
