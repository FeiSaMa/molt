```yaml
as_of: 2026-12-13
baseline: dae1f6f7ac7336fdf2c66e12c5653a40a64af53f
method: read-only document/source read; each row names a concrete re-derivation test, not a claim that the test was passed
scope: seventeen architecture topics relevant to judging the v7/v8 evidence and the Phase 1 claim
does_not_own: Phase 1 condition evidence ([universal-integration-readiness.md](universal-integration-readiness.md)); v7 artifact layer mapping ([v7-architecture-integration-assessment.md](v7-architecture-integration-assessment.md)); contract-vs-code contradictions ([implementation-documentation-audit.md](implementation-documentation-audit.md))
```

# Architecture Understanding Register

This register lists what a reviewer must be able to re-derive before treating the project's
architecture claims as understood. It is a checklist for an independent examiner. It is not a
self-assessment, and it does not record that the project owner understands any topic.

## Purpose & method

The question behind each row is: *if this person had to explain or rebuild the mechanism from
primary sources, could they?* Reading a document is not the test. The test is re-derivation:
predicting behavior, reconstructing a decision, or reproducing a result without copying the
conclusion.

Status vocabulary for this register:

| Status | Meaning |
| --- | --- |
| UNDERSTOOD | A concrete artifact demonstrates the owner's own decision **and** the mechanism can be re-derived from primary sources. |
| NEEDS_REVIEW | A primary artifact (ADR, contract, code) exists, but no re-derivation by the owner is recorded; the artifact shows a decision or a description, not understanding. |
| UNVERIFIED | No executable artifact or measurement establishes the mechanism; the claim rests on design text. |
| OPEN | The design question itself is unresolved, so understanding cannot yet be assessed. |

The register uses a separate understanding dimension (`UNDERSTOOD` / `NEEDS_REVIEW` / `UNVERIFIED` / `OPEN`). It is orthogonal to the delivery status vocabulary used by the other v8 documents and does not assert implementation, testing, or verification state.

**No row is marked UNDERSTOOD.** The repository contains ADRs and recorded decisions (for
example ADR-0019's retirement and ADR-0026's accepted dedup rule), but a recorded
decision demonstrates that a choice was made; it does not demonstrate that the owner can
re-derive the mechanism, its failure modes, or its boundary. Marking UNDERSTOOD would assert more
than the artifacts support. Rows with a recorded decision are therefore NEEDS_REVIEW, not
UNDERSTOOD. Rows whose mechanism has no executable artifact are UNVERIFIED or OPEN.

The "how to verify" column is a test the owner or an examiner can run. Its presence is not
evidence that it was run. No owner interview was conducted for this register.

## Register

| Topic | Status | Why it matters | Sources | Key invariant | Unresolved question | How to verify understanding |
| --- | --- | --- | --- | --- | --- | --- |
| Core data model | NEEDS_REVIEW | Every higher-layer claim assumes the kernel stores opaque state and no business semantics | `docs/architecture.md:11-20`; `AGENTS.md:21-32`; `docs/decisions/0015-v2-kernel.md` | Kernel stores opaque objects/manifests/generations; core imports no third-party or shell code; business meaning stays outside | Where the current application layer ends and the ADR-0020 target broker begins; ADR-0020 is Draft | Draw the object → manifest → generation → commit path from the CLI alone, then label every field with its issuer; no Python source read |
| CAS | NEEDS_REVIEW | Content addressing is the base of snapshot identity and dedup claims | `docs/decisions/0015-v2-kernel.md:24-28`; `crates/molt-kernel/src/cas.rs:197` | Objects are keyed by content hash; identical bytes collapse; no provenance is stored | Whether de facto immutability without GC is a contract or an accident | Upload identical bytes twice and predict one object; explain why a hash is not a truth claim |
| Manifest | NEEDS_REVIEW | A snapshot is only as good as its tree validation; reader and kernel both depend on it | `docs/operations/external-integration.md:17`; `crates/molt-kernel/src/manifest.rs` | Manifest validation covers hash, size, path, and mode; it carries no business authorization | Path canonicalization edge cases shared with the Reader contract | Construct a manifest with `..`, an absolute path, and a wrong size; predict each rejection before running it |
| Snapshot | NEEDS_REVIEW | Phase 1's fixed-read condition and M4's binding both depend on what a snapshot ID identifies | `docs/operations/workspace-reader-contract.md:14-16,45`; `molt/project_cli.py:691-697` | A committed snapshot is immutable; rollback moves the active pointer only; old pins keep reading their tree | What exactly the snapshot ID covers (manifest hash, event, or both) and how a third party re-derives it | Explain the difference between generation, branch head, active snapshot, and a returned pin; then derive one snapshot ID by hand |
| Transaction semantics | NEEDS_REVIEW | Commit/recovery correctness is the project's core promise | `docs/decisions/0015-v2-kernel.md`; `docs/research/v2-transaction-state-machine.md` | Single writer, persistent journal, status query before retry; no generation abort RPC exists | Whether client-side expected-generation checks are contract or implementation detail | Enumerate every crash point in a commit and predict the next status; compare with the state machine |
| Commit semantics | NEEDS_REVIEW | "Committed" is claimed after a specific durable point, not after a process return | `crates/molt-kernel/src/log.rs:188-235` (as cited in the audit); `docs/decisions/0015-v2-kernel.md` | The durable commit point is the HEAD rename after the segment fsync; a partial tail beyond HEAD is truncated on recovery | What "committed" means if the process dies between segment fsync and directory fsync | Explain why a successful process return is not the commit point, and what recovery does with a partial segment |
| Recovery | NEEDS_REVIEW | Unknown results are the most common real failure; wrong recovery duplicates writes | `docs/operations/external-integration.md:35-49`; `docs/operations/v2-backup-restore.md` | Query the original request ID first; never retry with a new ID; unknown stays unknown; business recovery is separate | How recovery works when original parameters are unavailable, and where kernel recovery ends and harness recovery begins | Reproduce an unknown commit under fault injection and walk the decision tree without inventing a new ID |
| Idempotency | NEEDS_REVIEW | The two-dimensional dedup rule is easy to state and easy to get wrong | `docs/decisions/0026-cross-request-id-dedup.md`; `crates/molt-kernel/src/state.rs:307-331` | Same ID + same params is idempotent; same `(manifest_hash, ts)` under a new ID conflicts; this is not external exactly-once | Retention/cost of cross-request scanning, and whether timestamp granularity is part of the contract | Re-derive the two-dimensional key and construct the four cases: same ID same params, same ID different params, new ID same manifest/ts, new ID new ts |
| Audit | NEEDS_REVIEW | Audit is often mistaken for proof of execution | `docs/operations/kernel-cli.md:40`; `docs/decisions/0015-v2-kernel.md:36`; `crates/molt-kernel/src/log.rs:155-190` | A local hash chain shows internal consistency only; it is not execution truth and not tamper-proof | What a trusted external checkpoint actually attains: tamper-evidence relative to the checkpoint, or more | State what a same-UID attacker can rewrite, then state precisely what an external checkpoint prevents |
| Reader Contract | NEEDS_REVIEW | It is the only cross-language acceptance surface and the only condition currently TESTED | `docs/operations/workspace-reader-contract.md` | Output is exactly `{contract, snapshot, tree}`; readers ignore unknown keys; missing paths fail closed; no GC or reservation | Unknown-key behavior is claimed but not tested (audit contradiction #7); no race-free guarantee | Implement a second-language reader from the contract alone, then run the negative cases: symlink, escape, missing file, unknown key |
| Adapter boundaries | NEEDS_REVIEW | The Phase 1 no-modification claim and the identity model depend on this boundary | `docs/operations/adapter-v0-contract.md:9-14,16-34`; `docs/research/adapter-contract.md:34-47` | Adapters use only the public CLI; no molt imports, no broker files, no kernel socket; identity fields are not substitutable | No test asserts import isolation; there is no SDK abstraction; harness-tree modification is not detected | Inspect adapter imports and subprocess calls, then attempt to make an adapter read broker state and see whether anything blocks it |
| R1–R16 | OPEN | The draft is often read as if it were acceptance criteria; it is not | `docs/research/run-contract.md:13-28,239,281` | The invariants are intent only; the closest implementation is adapter scope, not a Run subsystem | Which R can be satisfied without a Run entity; who issues `run_id`; whether any R is a Phase 1 obligation | Map every R to the adapter evidence table in the implementation audit and mark each IMPLEMENTED/PARTIAL/DESIGN_ONLY with a reason |
| Evidence receipt lifecycle | OPEN | The F09 claims are the least reproducible and most likely to be cited as delivered | `origin/feat/f09-receipt-lifecycle:docs/research/evidence-receipt-lifecycle-audit.md:95-108`; `feisama-base@5221491` | The design target is content-scoped identity, idempotent accept, status-first recovery, and append-only history; the merged audit records E1–E8 as PARTIAL/NOT at its pre-fix revision; the pinned commit adds the fixes with residuals | Post-fix behavior is unverified; residuals remain: root-bound `--evidence`, unbound no-path dispatch, receipt omits mode/paths, non-idempotent ticket minting | Re-run the 25 claimed tests at `5221491` in `feisama-base`, then check each E-row against code rather than the approval column |
| Candidate identity | OPEN | Content identity decides whether two worktrees see the same candidate | `origin/feat/f09-receipt-lifecycle:…evidence-receipt-lifecycle-audit.md:95-108,133`; `feisama-base@5221491` | `CONTENT_V1` excludes the absolute root and HEAD; `LEGACY_HEAD_V1` rows are never reinterpreted | No-path dispatch is unbound; legacy rows stay root-bound; migration semantics are design-only | Compute the digest for the same content in two worktrees: equal under `CONTENT_V1`, unequal under the HEAD-bound form; explain why legacy rows are not upgraded |
| Runtime isolation | UNVERIFIED | F07 has no implementation, so any isolation claim is a design claim | `origin/feat/f10-f07-closure:docs/research/f07-stage-b-plan.md:3-9,21`; `…/f07-b2-evidence-reconciliation.md` | Domain containment does not prove OFD/issuer attribution; "process exited" is not C4 | C4 delegated cgroup scope and `cgroup.kill` are unverified; P7 never exercised `setns`; OFD/issuer is unsolved | Re-run P7 with the correct stage expectation (`setns` EPERM, not open EACCES), then D3/D6 labs, then C4 under a delegated cgroup |
| Execution observer | UNVERIFIED | F08's synthetic tests are easy to mistake for runtime evidence | `origin/feat/f11-f08-plan-integrity:docs/research/f08-plan-integrity-design.md:3-20`; `origin/feat/f11-f08-plan-integrity:tests/f08_integrity_reference.py`; `origin/feat/f11-f08-plan-integrity:tests/test_f08_evidence_integrity.py` | A local seal or observer self-report is not truth; CP-5 ②③④ are watchdog self-report; no trusted custodian exists | Runtime separation is unproven; coordinated rewrite is undecidable; no calibration | Run the 17 offline tests, then design a calibration with a distinct watchdog, an independent artifact, and an explicit custody boundary |
| Trace model boundary | OPEN | F12 is the proposed join between F07 and F08, and it is `NOT_RUN` | `origin/feat/f12-runtime-evidence-contract:docs/research/runtime-evidence-contract-v2.md:3-12,97,110-117,239-251` | F07 and F08 identity tuples are never collapsed; precedence is `fail > incomplete-observation > observed-absent / complete` | Three normative references are not on main; no implementation; shared watchdog loses C1/CP-2 by design | Build a synthetic run that satisfies §3 and §8, record which predicates are decidable, and confirm no kernel/schema change is introduced |

Rows 12–17 are OPEN or UNVERIFIED rather than NEEDS_REVIEW because the underlying mechanism is
either a draft, external, or not implemented. It would be wrong to ask "does the owner understand
it" before there is something stable to understand.

## Vocabulary conflicts

The same word carries different meanings in different v7/v8 documents. These are not stylistic
quibbles: each conflict can change what a status claim is about.

| Term | Senses observed | Where | Conflict | Safe reading |
| --- | --- | --- | --- | --- |
| Run | (a) An M4 Agent Run bound to exactly one committed snapshot; (b) a v7 "run" meaning one development work session | `docs/research/run-contract.md:7,13`; `origin/docs/v7-run-ledger:docs/research/v7-run-ledger.md:1-5` | The ledger's "PASS" is not a statement about an M4 Run; a "run" can mean a work session or a bound execution | Always qualify: "M4 Run" or "v7 work run". Never let a ledger entry imply an M4 Run exists |
| Evidence Receipt | (a) A digest tool's ticket-acceptance receipt; (b) a kernel commit response/receipt; (c) verification evidence associated with a Run | F09 audit (`:95-108`); `docs/operations/external-integration.md:18,43`; `docs/research/run-contract.md:19` (R7) | One word covers a local write acknowledgment, an external tool's database row, and verification evidence | Say "kernel commit receipt", "digest acceptance receipt", or "verification evidence". Do not let one substitute for another |
| Seal | (a) F08's local package-closure digest (`PREFIX = b"molt-f08-seal-v1\0"`); (b) F07's closure recheck | `origin/feat/f11-f08-plan-integrity:tests/f08_integrity_reference.py:9`; `origin/feat/f10-f07-closure:docs/research/f07-stage-b-plan.md:7-9` | "Seal" sounds cryptographic or tamper-proof; it is a local digest over synthetic artifacts | Say "local seal digest, not a trust anchor"; never infer custody or execution truth from it |
| Trace | (a) Syscall-level tracing of descendants for L3 coverage; (b) an observer event stream (F08) | `docs/operations/harness-adapters.md:372`; `docs/operations/l3-observer-requirements.md:94`; F08 design | "Trace" suggests distributed tracing or lineage; in L3 it means syscall coverage, and in F08 it means event rows | Say "syscall trace coverage" or "observer event stream". Do not treat an event stream as proof of syscall coverage |

The most dangerous of the four is "Run": a reader can see "V7 run ledger: PASS" and infer that M4
Run semantics were exercised, which is false. The second most dangerous is "Seal": a local digest
can be read as a cryptographic guarantee, which the design explicitly disclaims.

## Priority list for independent judgement

Ordered by how much damage a wrong reading causes, not by implementation order:

1. **Evidence receipt lifecycle (F09).** It is external, unverified, and has the strongest
   "implemented" claim with the weakest in-repo evidence. Judge the external commit and the
   E1–E8 table before citing F09 as delivered.
2. **Runtime isolation (F07).** No code exists, yet the vocabulary of "PASS" (B2, D4) can be read
   as a runtime result. Judge the measurement scope and the P7/`setns` gap first.
3. **Execution observer (F08).** Synthetic tests plus self-reporting watchdogs are easy to
   overread. Judge whether any runtime separation or custody claim is being made.
4. **Trace model boundary (F12).** `NOT_RUN`, with three normative references missing from main.
   Judge whether the contract can stand alone before it is merged.
5. **Transaction, commit, recovery, and idempotency.** These are the core correctness claims and
   the ones most likely to be assumed rather than re-derived. A wrong mental model here
   propagates into every adapter, Run, and evidence claim.
6. **R1–R16 and the Phase boundary.** The draft can be mistaken for acceptance criteria or for
   permission to start Phase 2. Judge the phase attribution before the technical detail.
7. **Reader Contract.** It is the one cross-language condition that is TESTED, but its
   unknown-key claim is untested. Judge the contract's negative space, not only its happy path.

The first four are about evidence that does not exist in this repository or does not run. The
last three are about mechanisms that do exist and therefore can be re-derived; they are lower on
the list only because a wrong reading is easier to catch by running the code.
