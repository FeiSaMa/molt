```yaml
as_of: 2026-12-13
baseline: dae1f6f7ac7336fdf2c66e12c5653a40a64af53f
method: read-only contract/status read; adapter and reader suites re-executed in this worktree; native L3 and M3 rows taken from recorded evidence
scope: Phase 1 completion conditions, repo milestones M0–M3, brief-M1..M5 aliases, blockers, independent-participant requirement, compatibility-matrix reality
does_not_own: per-PR delivery classification ([v7-delivery-closure.md](v7-delivery-closure.md)); contract-vs-code contradictions ([implementation-documentation-audit.md](implementation-documentation-audit.md)); v7 artifact layer mapping ([v7-architecture-integration-assessment.md](v7-architecture-integration-assessment.md))
```

# Universal Integration Readiness

> **当前状态（2026-12-29，ADR-0031）：** 独立参与者条件 C-2 已从 Phase 1 完成条件移除；C-1 以双端 C1-IA 诊断矩阵 16/16、C-3/C-4 实跑测试与 C-5 规则应用收口，Phase 1 状态为 **DONE**。见 [ADR-0031](../decisions/0031-phase1-closure-2026-12-29.md)、[收口证据](phase-1-closure-2026-12-29.md)与[验收证据表](phase-1-acceptance-evidence-table.md)。以下内容保留为 `dae1f6f` 基线的历史评估，不再作为当前门槛。

This document asks one question: is Phase 1 complete at `dae1f6f`? It separates the five
completion conditions, the repository's own milestone IDs (M0–M3), and the brief's M1–M5 names,
which do not all map to repository milestones. The verdict is **NOT COMPLETE**.

## Phase 1 completion conditions (quoted)

The authoritative conditions are `docs/roadmap/long-term-architecture.md:101-107`. The source is
Chinese; the quotation below is a faithful English translation, with the source lines in
parentheses.

> 1. At least two different external harnesses each pass a **no-side-effect path** in a measured
>    run: read a fixed snapshot, submit state, and handle errors and unknown results. The record
>    contains the versions, inputs, commands, and results used. (`:103`)
> 2. At least one non-implementer completes an integration using only public material and leaves
>    **raw feedback** (blockers, elapsed time, steps that needed oral explanation), rather than
>    having the implementer fill in the conclusion. (`:104`)
> 3. The integration does not modify the integrated party's internal code; if a change is
>    necessary, it states whether the change belongs to an adapter layer or exposes a contract
>    gap. (`:105`)
> 4. A **cross-language Reader** works: a non-Python program can read a committed snapshot and
>    check the version identity. (`:106`)
> 5. Existing narrow trials cannot substitute for this acceptance; narrow cases and reuse of
>    fixed inputs are non-binding scenarios and do not count as "universal integration"
>    evidence. (`:107`)

The milestone table separately defines M0–M8 (`:198-208`). M1, M2, and M3 are Phase 1
deliverables; M4 is a Phase 2 contract that may be drafted early but is not a Phase 1 acceptance
item (`:212-217`).

## Condition-by-condition evidence

| # | Condition | Evidence at `dae1f6f` | Status | Tier |
| --- | --- | --- | --- | --- |
| 1 | Two external harnesses on a no-side-effect path, including fixed read, state submit, error and unknown handling | OpenCode `v2.4.4` and Codex `0.174.0-alpha.17` adapter v0 are merged (#83, `9f19712`). L1 is 7+7 groups and L2 is 20+20 cases against a real kernel; the three adapter suites pass 88/88 with zero skips in this worktree. But the suites are synthetic-harness + real-kernel, not native runs (`harness-adapters.md:357`). Native L3 probes are BLOCKED (exit `3`, `descendant_observer_unavailable`), and all C1–C10 rows remain `unverified` (`adapter-v0-contract.md:193-199`). | PARTIAL | EXECUTED (88 tests) + SOURCE-READ (L3 records) |
| 2 | One non-implementer integration with raw feedback | M3 is `ready_for_independent_trial`; participant metadata and feedback fields are blank; no independent participant has been recorded (`independent-trial.md:114,123,131,134`). | BLOCKED | SOURCE-READ |
| 3 | No modification of the integrated party's internal code | Adapters use only the public `molt` CLI as a subprocess and must not import molt internals (`adapter-v0-contract.md:9-11`); A8 forbids modifying the integrated party (`adapter-contract.md:45`). This is a source-level claim; no test asserts import isolation or detects harness-tree modification. | UNVERIFIED | SOURCE-READ |
| 4 | Cross-language Reader works | `molt project read-tree` emits exactly `{contract, snapshot, tree}` (`molt/project_cli.py:691-697`); the Node reader is `examples/project-reader.mjs`; `tests/test_workspace_reader_contract.py` passes 6/6, including `test_node_reader_consumes_cli_pin`. The contract is `workspace-reader-contract.md`. | TESTED | EXECUTED (6 tests) |
| 5 | Narrow trials do not substitute | The condition is a rule, not a runnable check. The evidence table above does not count prior narrow trials or fixed-input reuse; prior L3/L1/L2 evidence is labelled synthetic or partial. | DOCUMENTED | SOURCE-READ |

This table is deliberately conservative. Condition 1 is the closest to passing, but its wording
requires a measured native path, and the native path is exactly what the L3 probes could not
establish. Condition 4 is genuinely executed, but it is implementer-side execution, not a
non-implementer trial, so it does not satisfy condition 2 either.

## M0–M3 status (repository milestone IDs)

| Milestone | Name (`:198-208`) | Status | Evidence |
| --- | --- | --- | --- |
| M0 | Core Contract Freeze | IMPLEMENTED | Phase 0 conditions are satisfied (`docs/roadmap.md:7`); the repository snapshot records the kernel tests and full Python suite at the baseline ([v8-repository-state.md](v8-repository-state.md)). |
| M1 | Workspace API | TESTED | Fixed export + cross-language reader; `read-tree` contract tests 6/6; Node reader consumes the CLI pin (`workspace-reader-contract.md:95-104`). |
| M2 | Adapter SDK | PARTIAL | Adapter v0 for two harnesses is merged and tested (88 tests), but there is no SDK abstraction: the M2 contract is a research draft (`adapter-contract.md:1-3`) and v0 explicitly excludes an SDK (`adapter-v0-contract.md:9-14`). |
| M3 | Independent Trial | BLOCKED | `ready_for_independent_trial`; trial material is `9f19712` plus the public receiver erratum; clean-room receiver rerun is BLOCKED and participant fields are empty (`independent-trial.md:91,114,123,131`). |

M3 is not DONE. "Ready for independent trial" is a material-readiness state, not a trial result.
The maintainer's receiver-view rerun is diagnostic and explicitly not independent-participant
evidence (`independent-trial.md:131`).

## Brief-M1..M5 alias table

The supplied brief uses names that are not repository milestones. The alias table records the
mapping without renaming anything in `long-term-architecture.md`.

| Brief ID | Brief name | Nearest repository milestone | Classification | One-line evidence | Alias status |
| --- | --- | --- | --- | --- | --- |
| M1 | Not named in the supplied brief | M1 Workspace API | TESTED | Reader contract plus Node cross-language reader; 6/6 tests pass. | Alias unresolved; classification applies to the nearest repo milestone only. |
| M2 | Not named in the supplied brief | M2 Adapter SDK | IMPLEMENTED | Two adapter v0 implementations pass 88 tests; no SDK abstraction exists. | Alias unresolved; do not read "implemented" as "SDK delivered". |
| M3 | Independent Integration Kit | M3 Independent Trial + M2 artifacts | BLOCKED | Kit is ready at `9f19712`; no independent participant, no feedback. | Alias is broader than repo M3: it bundles kit artifacts with the trial itself. |
| M4 | Minimum Run Contract | M4 Agent Execution Contract | DESIGN_ONLY | Draft only (`run-contract.md:1-3`); no Run entity, no verifier (`:239`). | Alias maps to the repo draft; do not rename it or treat it as accepted. |
| M5 | Third-party compatibility | No repository milestone; a Phase 1 compatibility-matrix concern | BLOCKED | C1–C10 all `unverified`; no public compatibility test method. | Alias has no repo milestone; record it as a Phase 1 concern, not a milestone. |

No row is INDEPENDENTLY_VERIFIED. The highest tier reached by any row is TESTED (implementer-side
execution). In particular, brief-M3 is BLOCKED even though the kit exists: the missing element is
the participant, not the artifact.

The alias mismatch has a practical consequence. A reader who equates brief-M3 with repo M3 will
expect a trial result where the repository only promises readiness; a reader who equates brief-M4
with an accepted contract will overstate a research draft; a reader who looks for brief-M5 in the
milestone table will find nothing. The mapping above is the only safe reading.

## Blockers

| Blocker | What is missing | Evidence | Unblock condition |
| --- | --- | --- | --- |
| Independent participant | One non-implementer who uses only public material and leaves raw feedback | `independent-trial.md:114,123,131`; participant fields blank (`:17-35,145-198`) | A completed trial record with the participant's own commands, outputs, blockers, and conclusion; implementer must not pre-fill it |
| Native descendant observer | A syscall-level observer that proves full-window descendant coverage without the `clone3` race | `harness-adapters.md:372,376-390`; `l3-observer-requirements.md` | A qualified observer meeting the 34-leg matrix, or a narrower accepted scope with the limitation recorded |
| C1–C10 capability rows | Evidence for native fixed read, submit, query, replay, confirm-not-dispatched, cancel, input attestation, reconnect | `adapter-v0-contract.md:193-199`; `harness-adapters.md:300-306` | Per-capability evidence bound to an adapter revision and harness version; a test ID alone is not support |
| Native input-consumption proof | `execution_input_attestation` on either harness | `adapter-contract.md:38-39`; `adapter-v0-contract.md:193-199` | A verifiable native attestation, not a local pin, digest, or matching input copy |
| Native request-ID semantics | A verified original execution-request identity on either harness | `adapter-v0-contract.md:25` (both null reasons); `harness-adapters.md:302` | Independent verification of a native original request ID, or an explicit acceptance that no such path exists |
| Clean-room receiver rerun | A reproducible install from the artifact without network/index failure | `independent-trial.md:91` (BLOCKED at CPython download or locked-index mismatch) | A clean environment with a reachable, pinned toolchain; then a receiver rerun, still not a participant trial |
| CI coverage of new evidence | Workflow references for F08 tests and the real-harness entry | `v8-repository-state.md` CI gaps; `tests/test_harness_conformance.py:19-50` gates only the adapter suites | Wire the tests into a job or record an explicit exception |

These blockers are independent. Fixing the observer does not produce a participant; producing a
participant does not upgrade the capability rows; upgrading a row does not prove input
consumption.

## Independent-participant requirement

What counts, per the roadmap and the trial template:

- The participant did not implement the feature. "参与实现" is disqualifying unless the reason is
  recorded, and even then it is not an independent trial (`independent-trial.md:19`).
- The participant used only public material: the quickstart, the project CLI manual, the reader
  contract, and the artifact. No oral walkthrough, no private notes, no implementer-filled
  conclusions (`:3-5,26`).
- The participant leaves raw feedback: first-success elapsed time, first blocker with command and
  exit code, help received, terms that needed explanation, what the version identity actually
  answered, and which step was easiest to misuse (`:165-185`).
- The record identifies the source commit or artifact SHA-256, OS/architecture/libc/Python/uv/jq
  versions, workspace/state/evidence directories, and the `synthetic`/`redacted` input marker
  (`:17-35`).
- The participant's own program reads the pinned tree and records the snapshot ID; a maintainer
  demo does not count (`:47-48`).

Current state: the trial material is the `9f19712` tar plus the public receiver erratum. The
`ac4eba4` artifact passed identity/blob/negative checks but has no end-to-end clean-receiver
result and is explicitly not trial material (`independent-trial.md:114`). The clean-room receiver
rerun is BLOCKED, so even the pre-participant reproducibility step is incomplete. The participant
fields remain blank and must stay blank until a participant fills them.

## Compatibility matrix reality

The ten C rows are native adapter capabilities, not a generic CLI checklist
(`adapter-v0-contract.md:170-199`). All C1–C10 rows start `unverified`, and that is still their
state. What passes today is the generic half:

| Behavior | Generic or runtime-specific | Current status | Evidence |
| --- | --- | --- | --- |
| Read a fixed committed snapshot and keep it stable across active-pointer moves | Generic, via public CLI | TESTED (offline, real kernel) | L1/L2 adapter suites; `workspace-reader-contract.md` |
| Submit local state through the public CLI with original request ID and guards | Generic | TESTED (caller-mediated) | L1/L2; `adapter-contract.md:36-44` |
| Report stale generation/head and `request_conflict` | Generic | TESTED (caller-mediated) | L2 cases; `adapter-contract.md:41` |
| Query or recover a kernel write by original request ID | Generic, kernel-side | IMPLEMENTED | `docs/operations/external-integration.md:18-19,43-45` |
| Read a fixed tree from a non-Python program | Generic, cross-language | TESTED | 6/6 reader tests, Node reader |
| Create/observe a native session | Runtime-specific (OpenCode session, Codex thread) | UNVERIFIED as a C row | `adapter-v0-contract.md:193-199` |
| Retrieve a native result by result ID | Runtime-specific (OpenCode assistant result, Codex turn) | UNVERIFIED as a C row | `harness-adapters.md:299` |
| Submit natively from the harness | Runtime-specific | UNVERIFIED; neither harness has a native molt commit | `harness-adapters.md:300` |
| Query by original native request ID | Runtime-specific | UNVERIFIED | OpenCode caller ID returns only the user item; Codex did not use the original request ID (`harness-adapters.md:302`) |
| Idempotent native replay | Runtime-specific | UNVERIFIED | OpenCode only observed post-completion resend; Codex replay semantics undefined (`harness-adapters.md:303`) |
| Confirm the request was never dispatched | Runtime-specific | UNVERIFIED | Not tested on either harness (`harness-adapters.md:304`) |
| Prove actual input consumption | Runtime-specific | UNVERIFIED | No `execution_input_attestation` on either side (`adapter-contract.md:38-39`; `harness-adapters.md:306`) |
| Cancel and confirm cancellation took effect | Runtime-specific | PARTIAL for OpenCode (interrupt + event/terminal state), UNVERIFIED for Codex; scope limited to one server process | `harness-adapters.md:305,342` |

The generic half is real and useful: it is what makes the Reader contract and caller-mediated
commit usable today. It does not establish "third-party compatibility" in the sense of brief-M5,
because the runtime-specific half is unverified and the native probes are blocked. A compatibility
matrix that lists only generic rows would be honest but would not answer the harness question.

### Runtime fields and guarantees

A future Runtime (or a Run controller) would have to supply the identity fields below. The
distinction between issuer and verifier matters: molt can record some fields, but it cannot make
them true.

| Field | Issuer | Role | Current state |
| --- | --- | --- | --- |
| `opencode_session_id` | OpenCode | Native session identity | Defined in the v0 identity contract (`adapter-v0-contract.md:24-31`); C row unverified |
| `opencode_assistant_result_id` | OpenCode | Native result identity | Defined; retrieval by this ID is not a C-row pass |
| `opencode_user_item_id` | OpenCode | Verified native user item | Defined; not a request-ID substitute |
| `codex_thread_id` | Codex | Native thread identity | Defined; C row unverified |
| `codex_turn_id` | Codex | Native turn identity | Defined; C row unverified |
| `harness_request_id` | Harness, only if independently verified as the original execution request | Original native request identity | Null on both v0 profiles, with reasons `no_verified_original_request_identity` (OpenCode) and `original_request_identity_unverified` (Codex) (`adapter-v0-contract.md:25`) |
| `run_id` | Run controller (M4 draft) | Stable Run identity | Not implemented; no Run entity (`run-contract.md:239`) |
| `dispatch_request_id` | Run controller / executor domain (M4 draft) | Executor request identity | Not implemented |
| `molt_state_id`, `molt_snapshot_id`, `molt_kernel_request_id` | molt, via public CLI | Local state, fixed input, local write | Implemented; local facts only |

Molt cannot provide, and no v7 document claims it can:

- **External exactly-once.** Local and external systems have no common atomic transaction, and the
  external system's business result must be verified separately
  (`docs/operations/external-integration.md:47-49`; `AGENTS.md:26-29`).
- **Native consumption proof.** A local binding, content digest, or matching input copy does not
  prove the harness consumed the declared input (`adapter-contract.md:38-39`).
- **Request-ID semantics on either harness.** Both harness request IDs are null for stated
  reasons, and OpenCode's caller ID returns only a user item (`adapter-v0-contract.md:25`;
  `harness-adapters.md:302`). A local `molt_kernel_request_id` cannot substitute for a native
  execution request ID.
- **Cancellation effectiveness.** A cancel acceptance is not proof that the external effect
  stopped; only an explicit terminal cancellation receipt counts
  (`adapter-contract.md:77`).
- **External undo.** A local rollback changes local state only; it does not cancel an external
  reservation or business action (`docs/roadmap/long-term-architecture.md:149`;
  `docs/operations/external-integration.md:48`).

## Verdict（历史基线 `dae1f6f`）

**At `dae1f6f`, Phase 1 was NOT COMPLETE.** Current 2026-12-29 status: DONE under ADR-0031; see banner above.

- Conditions 1, 2, 3, and 5 are not satisfied; condition 4 is TESTED but implementer-side.
- Repo M0 is done; M1 is TESTED; M2 is PARTIAL (adapter v0, no SDK); M3 is BLOCKED on a
  participant.
- No brief-M1..M5 row is INDEPENDENTLY_VERIFIED; brief-M3 is BLOCKED, brief-M4 is DESIGN_ONLY,
  and brief-M5 is BLOCKED.
- The compatibility matrix is generic-half real and runtime-half unverified; it cannot support a
  third-party compatibility claim.

What would change the verdict, in order: a native path with an accepted observer scope or an
explicitly narrowed condition; one real independent trial with raw feedback; per-capability
evidence bound to an adapter revision. None of those exists at `dae1f6f`.
