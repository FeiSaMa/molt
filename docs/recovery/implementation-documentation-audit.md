```yaml
as_of: 2026-12-12
baseline: dae1f6f7ac7336fdf2c66e12c5653a40a64af53f
method: read-only source/doc read; test evidence as stated per row
scope: contract register, doc-vs-code contradictions, accepted limitations, and proposed minimal corrections
does_not_own: repository/branch/CI inventory (v8-repository-state.md); per-PR delivery classification (v7-delivery-closure.md)
```

# Implementation–Documentation Audit

This audit compares what the documentation claims with what the code at `dae1f6f` does. It proposes corrections but applies none. No file outside `docs/recovery/` was modified.

## Method

- Read the contract documents (`docs/operations/*`, `docs/research/*`, `docs/decisions/*`) and the implementation anchors they name.
- Verify each behavioral claim against source at `dae1f6f`, preferring executable behavior over prose. Where a test exists, cite the test; where none exists, say so.
- Re-run the repository's own verification commands to establish the baseline (results in `v8-repository-state.md`); those runs are implementer-side re-execution, not independent verification.
- Classify each contract with the fixed vocabulary. `INDEPENDENTLY_VERIFIED` is not used: no non-implementer receipt exists for any contract.
- Treat `docs/protocol.md` as generated (`molt/schema.py:168`, CI drift check `.github/workflows/ci.yml:55-58`), never as an independent authority.

## Contract register

| Contract | Authority document | Implementation anchor | Status | Evidence tier |
| --- | --- | --- | --- | --- |
| Kernel public API | `docs/operations/kernel-cli.md`; `docs/operations/external-integration.md` | `crates/molt-kernel/src/main.rs`; `molt/kernel_client.py` | IMPLEMENTED | SOURCE-READ + EXECUTED (27 kernel tests, 1060-suite) |
| Workspace reader API | `docs/operations/workspace-reader-contract.md` (`molt.workspace-reader/1`) | `molt` project CLI; `examples/project-reader.mjs` | IMPLEMENTED | SOURCE-READ + EXECUTED (contract tests in full suite) |
| Adapter v0 contract | `docs/operations/adapter-v0-contract.md`; `adapters/conformance/scenarios.json` | `adapters/opencode`, `adapters/codex`, `adapters/conformance` | IMPLEMENTED | EXECUTED (88 adapter tests) |
| Minimum Run Contract R1–R16 | `docs/research/run-contract.md` (status: research draft, `:3`) | No Run entity in kernel or CLI; adapter-level guards only | DESIGN_ONLY | SOURCE-READ |
| Recovery contract | `docs/operations/external-integration.md`; `docs/operations/v2-backup-restore.md` | `state.rs::request_status/commit/recover`; `Log::recover` | IMPLEMENTED | SOURCE-READ + EXECUTED |
| Transaction semantics | `docs/decisions/0015-v2-kernel.md`; `docs/research/v2-transaction-state-machine.md` | `crates/molt-kernel/src/state.rs`, `log.rs` | IMPLEMENTED | SOURCE-READ + EXECUTED |
| CAS / manifest | `docs/decisions/0015-v2-kernel.md:24-28` | `cas.rs`, `manifest.rs` | IMPLEMENTED | SOURCE-READ + EXECUTED |
| Evidence receipt lifecycle (F09) | `origin/feat/f09-receipt-lifecycle:docs/research/evidence-receipt-lifecycle-audit.md` | `feisama-base@5221491` (external); not in molt | PARTIAL | SELF-REPORTED (not re-run) |
| Candidate identity (CONTENT_V1) | Same F09 document (`:133` region) | `feisama-base@5221491` | DESIGN_ONLY | SELF-REPORTED |
| F07 isolation witness | `origin/feat/f10-f07-closure:docs/research/f07-stage-b-plan.md` | None in molt | DESIGN_ONLY | NOT-RUN |
| F08 plan integrity | `origin/feat/f11-f08-plan-integrity:docs/research/f08-plan-integrity-design.md` | `tests/f08_integrity_reference.py` (synthetic reference only) | DESIGN_ONLY | SELF-REPORTED (17 tests claimed) |
| F12 runtime evidence | `origin/feat/f12-runtime-evidence-contract:docs/research/runtime-evidence-contract-v2.md` | None | DESIGN_ONLY | NOT-RUN |

### R1–R16 invariant status

Each row maps one invariant in `docs/research/run-contract.md:13-28` to the closest implementation evidence at `dae1f6f`. Because the Run contract is a draft (`:3`) and no Run entity exists in molt, "IMPLEMENTED" below always means **adapter scope**, not a Run subsystem.

| Invariant | Statement (abridged) | Status | Evidence |
| --- | --- | --- | --- |
| R1 | Run binds exactly one committed snapshot at start | PARTIAL | `adapters/opencode/orchestrator.py:105-131` verifies one pin; test `adapters/opencode/tests/test_l1.py:118`. No Run object. |
| R2 | Binding immutable for the Run lifetime | PARTIAL | Pin survives active-pointer moves; `adapters/opencode/tests/test_l2.py:223`. Adapter-level pin only. |
| R3 | Run identity stable on repeated queries | PARTIAL | Adapter record identity + restart/ambiguity tests (`test_l1.py:249,282`); no `run_id`. |
| R4 | "latest"/"active" are not valid inputs | PARTIAL | Rejected in `orchestrator.py:110`, but no test injects `latest`/`active`; grep finds no such case. |
| R5 | Unknown result must not create a second binding | IMPLEMENTED (adapter scope) | Recovery/query path `orchestrator.py:398-434`; repeats `test_l2.py:362,396,413`. |
| R6 | Executor/config are opaque references | IMPLEMENTED | Identity partition table `docs/operations/adapter-v0-contract.md:16-31`; records carry opaque refs only. |
| R7 | Evidence/artifact optional, explicitly associated | DOCUMENTED | `run-contract.md:19`; no artifact subsystem. |
| R8 | Local binding is not proof of external execution | DOCUMENTED | `run-contract.md:20`; stated as a non-claim, not enforced by code. |
| R9 | One atomic binding per scope | IMPLEMENTED (adapter scope) | Kernel request-id idempotency `state.rs:307-331`; concurrent repeat `test_l2.py:374`. |
| R10 | Snapshot identity is immutable, verifiable content | IMPLEMENTED | `manifest.rs` validation + CAS `cas.rs:197`; manifest tests in kernel suite. |
| R11 | Confirm binding and descriptor before dispatch intent | PARTIAL | Adapter writes record before execute and commits after (`orchestrator.py:105-131`, `:398-434`); no persistent Execution Descriptor. |
| R12 | Declared input ≠ proof of actual consumption | DOCUMENTED | `run-contract.md:24`; L3 native attribution remains BLOCKED (`docs/operations/adapter-v0-contract.md:235`). |
| R13 | Snapshot reference lifecycle and reclamation | DOCUMENTED | `run-contract.md:25`; kernel GC knows current/archives/log only (`state.rs:432-544`), not Run bindings. |
| R14 | Event history independently verifiable | PARTIAL | Kernel hash chain `log.rs:155-190` and checkpoint export `state.rs:680-736`; no Run event history. |
| R15 | Recovery within declared adapter capability | PARTIAL | Capability gating `test_l1.py:313`; L3 capability rows remain `partial/BLOCKED`. |
| R16 | Immutable Execution Descriptor | DOCUMENTED | `run-contract.md:28`; no descriptor entity or persistence. |

Summary counts: 4 IMPLEMENTED (R5, R6, R9, R10), 7 PARTIAL (R1, R2, R3, R4, R11, R14, R15), 5 DOCUMENTED (R7, R8, R12, R13, R16). No invariant is TESTED against a Run subsystem because none exists.

## Contradictions

| # | Document claim | Code reality at `dae1f6f` | Verdict |
| --- | --- | --- | --- |
| 1 | `CONTRIBUTING.md:45-48`: `pytest -q` is "the ordinary regression entry ... exits 0" | `tests/test_harness_conformance.py:22` asserts `MOLT_KERNEL_BIN`; plain run exits 1 with 1 failed / 734 passed / 325 skipped | Documentation wrong about the default path. Code behavior wins; the doc must state the kernel binary or the assertion must skip. |
| 2 | `docs/operations/kernel-cli.md:30`: argument/precondition errors return 2 | `crates/molt-kernel/src/main.rs:690-695` exits 1 for every error kind, including `InvalidInput` | Documentation wrong. Code wins for behavior; either the doc changes to 1 or the CLI implements 2 as a contract. |
| 3 | `main.rs:43` usage string lists `init`, `serve`, `ping`, `audit`, `checkpoint export` | Dispatch also supports `recover`, `archive`, `rollback`, `gc` (`main.rs:648-672`) | Usage text stale; code is broader than its own help. |
| 4 | `docs/decisions/0015-v2-kernel.md:34` requires an explicit `redaction_ok` | No `redaction_ok` appears in kernel code or Python client (grep across source) | ADR intent unimplemented. ADR wins as frozen semantics, so the gap must be recorded, not silently dropped. |
| 5 | `docs/decisions/0015-v2-kernel.md:28` lists a `manifests/` directory | State layout creates CAS under `objects/sha256/` (`cas.rs:197`); no `manifests/` directory is created | Documentation stale relative to implementation. |
| 6 | `docs/decisions/0015-v2-kernel.md:64-71` describes `aborted`/`unknown` transaction states returning abort results | No generation abort RPC exists; only `object.upload.abort` (`main.rs:400`). Commit paths recover through the journal (`state.rs:222-285`) | ADR's state table overstates an RPC surface. Clarify that `aborted` is a recovery verdict, not an RPC. |
| 7 | `docs/operations/workspace-reader-contract.md:35` requires ignoring unknown keys; `:102` maps the acceptance row to `test_node_reader_consumes_cli_pin` | `tests/test_workspace_reader_contract.py:116-152` adds no unknown keys; no test injects them | Documentation overclaims test coverage; add an unknown-key injection test or soften the mapping. |
| 8 | `docs/operations/harness-adapters.md:7` says OpenCode v2.4.2; `:17` Codex 0.171.0 | Same file records v2.4.3 (`:51`), v2.4.4 (`:155`), Codex 0.174.0 (`:232`), and mixed matrices (`:354-355`) | Version ambiguity. The file mixes dated records but the profile headers read as current. Add version to headings or a top-level currency note. |
| 9 | `AGENTS.md:13` and `docs/roadmap/long-term-architecture.md:5,284` point at `docs/execution-todo.md` | File does not exist on main | Broken governance link. Either commit a ledger or describe the off-repo ledger as unverifiable from the checkout. |
| 10 | `origin/docs/v7-run-ledger:docs/research/v7-run-ledger.md:107-110` labels all four features "PASS" | F08 is `NOT_RUN`/`NOT_CALIBRATED`; F12 is `NOT_RUN`; F07 Stage B is PARTIAL/BLOCKED-by-design | Status inflation relative to the underlying documents. Normalize before merge. |
| 11 | `origin/feat/f12-runtime-evidence-contract:…runtime-evidence-contract-v2.md:283-285` cites three design documents | None exists on main; they live on `64ca182`, `37e77bd`, `bcd62bd` (no PRs) | Dangling normative references. Resolve before merge. |

Cross-cutting observation: the kernel holds no business or Agent semantics (`AGENTS.md:23`; `docs/operations/external-integration.md`), so Run-level claims in R1–R16 cannot be satisfied by kernel behavior alone. The adapter scope is the only place they are partially realized.

## Stale claims re-checked on dae1f6f

The prior `d10a523`-era audit digests are not present in this workspace, so their exact item list could not be re-read. The table below therefore records **candidate stale claims reconstructed from repository history**, each re-checked against `dae1f6f`; it does not claim to be the prior digest's item list.

| Candidate stale claim | Re-check at `dae1f6f` | Verdict |
| --- | --- | --- |
| Adapter v0 is implemented on a feature branch but unmerged | PR #83 merged as `9f19712`; primary tree equals `9f19712`'s tree (`a77523a…`) | FIXED |
| The primary `feat/adapter-v0` checkout may carry unmerged work | Tree byte-identical to `9f19712`; branch commit `d10a523` is not an ancestor of main but adds no content | FIXED (no unmerged work) |
| TUI provider binding/credential redaction is missing | Merged as `dae1f6f` (#87) | FIXED |
| `docs/roadmap/long-term-architecture.md:109` says adapter v0 is unmerged | Still present as a dated 2026-12-06 entry; `:111` records the merge | STILL STALE (historical; append-only) |
| Open PRs might have review activity | `get_reviews` = `[]` for all five | UNCHANGED (no reviews) |
| `docs/protocol.md` might be hand-edited | Generated by `molt/schema.py:168`; CI diff gate at `ci.yml:55-58` | NOT A DEFECT |

What is confirmed fixed: adapter v0 merge state, primary-worktree content equivalence, TUI provider binding. What remains stale: the roadmap's historical paragraph (by design) and the documentation defects in the contradictions table. No new implementation claims were verified in this run.

## Accepted limitations

These are known, documented, or structural limits; they are not defects newly discovered here unless marked.

1. **No generation CAS in the kernel.** The kernel computes the next generation from the confirmed log under a writer lock and appends (`state.rs:332-338`); compare-and-swap semantics are emulated client-side by expected-generation checks and post-commit result matching (`molt/versioning.py:47-50,215-232,275,285-286`). A second writer is excluded by `flock`, not by a CAS token.
2. **No GC lease or reservation.** `state.rs:432-544` computes reachability once from current, archives, and log, persists `audit/gc-plan.json`, then deletes. There is no lease token that a concurrent reader could hold to pin an object; coordination is limited to the writer lock.
3. **No generation abort RPC.** ADR-0015:64-71 describes `aborted`/`unknown` states, but dispatch exposes only `object.upload.abort` (`main.rs:400`). Recovery resolves interrupted commits through the journal (`state.rs:222-285`).
4. **Single log segment, linear scans.** Append fsyncs the segment and then replaces HEAD (`log.rs:188-235`); audit reads and re-hashes the confirmed prefix (`log.rs:155-161`), and cross-request dedup scans committed records (`state.rs:320-331`). Cost grows with history.
5. **Durable commit point is the HEAD rename.** The segment fsync is at `log.rs:209`, the HEAD rename at `:232`, and the directory fsync at `:234`. A crash between them is recovered by truncating beyond the confirmed HEAD (`log.rs:163-186`).
6. **Idempotency is `request_id` plus `(manifest_hash, ts)`.** Same ID with different parameters conflicts; the same manifest/timestamp under a new ID also conflicts (`state.rs:307-331`; ADR-0026). This is not exactly-once execution of external side effects.
7. **Checkpoint export is not a trust anchor by itself.** `state.rs:680-736` verifies the confirmed prefix against the checkpoint; the ADR explicitly limits the guarantee to tamper-evidence relative to an external checkpoint (`ADR-0015:36`).
8. **Kernel does not prove execution.** Local hash chains and audit show internal consistency only (`AGENTS.md:28-29`; `docs/operations/kernel-cli.md:40`).
9. **Run contract is a draft.** `docs/research/run-contract.md:3` states no field/encoding/API is decided, and `:239` excludes implementation. R1–R16 are intent, not acceptance criteria for current code.
10. **CI is curated, not full-suite.** Four gaps are enumerated in `v8-repository-state.md`; one documented command (`pytest -q`) exits 1 without a kernel binary.
11. **v1 entry points are retired.** ADR-0019 (`docs/decisions/0019-retire-v1-compatibility.md`) governs; the 15 v1 test modules are residue, not expected coverage.
12. **`docs/protocol.md` is generated.** Editing it directly is a defect; schema changes flow through `molt/schema.py`.

## Smallest corrections

Proposal only; none is applied. Each is scoped to one file unless noted, and none changes runtime behavior.

| # | File:line | Correction | Why minimal |
| --- | --- | --- | --- |
| 1 | `CONTRIBUTING.md:45-48` | State that `pytest -q` requires `MOLT_KERNEL_BIN` (or that the adapter wrapper asserts it); optionally change the wrapper to skip with a reason. | One documentation paragraph; no code semantics change if the doc is fixed. |
| 2 | `docs/operations/kernel-cli.md:30` | Change "returns 2" to "returns 1" or mark exit 2 as a future contract. | One sentence; matches `main.rs:690-695`. |
| 3 | `crates/molt-kernel/src/main.rs:43` | Extend the usage string with `recover`, `archive`, `rollback`, `gc`. | String-only change; no behavior. |
| 4 | `docs/decisions/0015-v2-kernel.md:28,34` | Append an implementation-status note: `manifests/` is not created; `redaction_ok` is not implemented. Do not rewrite the frozen decision text. | ADR stays append-only; readers see the gap. |
| 5 | `docs/decisions/0015-v2-kernel.md:64-71` | Add one line clarifying that `aborted` is a recovery verdict, not an RPC. | Clarifies without changing semantics. |
| 6 | `docs/operations/workspace-reader-contract.md:35,102` | Add an unknown-key injection case to `tests/test_workspace_reader_contract.py`, or remove the acceptance mapping and state the behavior is untested. | Either tests the claim or stops overclaiming. |
| 7 | `docs/operations/harness-adapters.md:5,15` | Put the harness version in each profile heading and add a one-line currency note at the top. | Prevents reading `:7`/`:17` as current. |
| 8 | `AGENTS.md:13`; `docs/roadmap/long-term-architecture.md:5,284` | Either commit a minimal ledger or state that the ledger is maintainer-held and not verifiable from the checkout. | Removes a dead link without inventing status. |
| 9 | `origin/docs/v7-run-ledger:…:107-110` | Replace "PASS" with the fixed status vocabulary and cite `feisama-base@5221491` as external, unverified. | PR-local edit; no code. |
| 10 | `origin/feat/f12-runtime-evidence-contract:…:283-285` | Either land the cited docs first or mark them "not on main; external branch" with SHAs. | Makes the dependency explicit. |

Not proposed: rewriting ADR history, restructuring the hook system, adding a Run subsystem, or changing kernel semantics. Each would exceed a documentation correction.

## Source-of-truth recommendation

Rule of precedence used in this audit: **code wins for current behavior, documents win for intent, ADRs win for frozen semantics.** When an ADR and code disagree, the code describes what happens and the ADR describes what was promised; the gap is recorded, not resolved by editing either.

| Contract | Source of truth | Rationale |
| --- | --- | --- |
| Kernel public API behavior | `crates/molt-kernel/src/main.rs` + `state.rs` | Executable behavior; docs must follow, including exit codes and usage. |
| Kernel transaction and recovery semantics | `docs/decisions/0015-v2-kernel.md` + `docs/research/v2-transaction-state-machine.md` | Frozen design; code implements it. Discrepancies are recorded against the ADR, not silently normalized. |
| Wire/protocol fields | `schemas/v1/*.schema.json` and `docs/protocol.md` (generated) | Schema is the machine authority; `protocol.md` is derived and hash-checked. |
| External integration | `docs/operations/external-integration.md` + `kernel-cli.md` | Contract for callers; code must satisfy it or the doc is corrected. |
| Workspace reader | `docs/operations/workspace-reader-contract.md` | Published contract (`molt.workspace-reader/1`); tests enforce it. |
| Adapter v0 | `docs/operations/adapter-v0-contract.md` + `adapters/conformance/scenarios.json` | The document declares itself the shared authority; the catalog is the machine index. |
| Run contract R1–R16 | `docs/research/run-contract.md` (intent only) | Draft; no implementation authority until accepted. |
| F09 receipt lifecycle | `origin/feat/f09-receipt-lifecycle:…evidence-receipt-lifecycle-audit.md` (design) + `feisama-base@5221491` (code) | Split authority: design in molt, behavior in another repository. Neither is verified here. |
| F07 / F08 / F12 | Their respective open-branch documents | Design-only; the code authority does not exist in molt. Any future implementation must establish its own source of truth. |
| Historical status claims | `docs/roadmap/long-term-architecture.md` dated paragraphs | Append-only history; later entries supersede earlier ones without editing them. |

Nothing was corrected in this run. All findings are proposals for a reviewer; the repository at `dae1f6f` remains unchanged.
