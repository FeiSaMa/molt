---
as_of: 2027-01-01
baseline: "main@fbf5589; earlier rows retain their cited baselines"
method: "The 2026-12-13 audit at dae1f6f read the ADRs and their cited code, and used history to explain numbering gaps. The 2026-12-19 source reconciliation at bff5eb6 updates the affected entries from the merged #88–#97 changes and checks their status and scope. The 2027-01-01 documentation governance refresh reconciles the ADR index through ADR-0046, updates current status tokens for M5-S1/M5-S3 closure, and links closure evidence. Dated delivery rows and historical baselines are retained as history; runtime and external implementation acceptance remain outside this index."
scope: "ADRs 0002–0046 present at main@fbf5589 (31 ADR files; numbering gaps and retired 0016/0017 retained), v7 and v8 delivery decisions, retired competition-era ADRs, six decisions implied by code, and open proposals."
does_not_own:
  - "State transitions and persistence boundaries → [state model](state-model.md)"
  - "Invariant statements and test gaps → [invariant map](invariant-map.md)"
  - "Current operational status, blockers, NEXT and evidence index → [DASHBOARD](../../project-management/DASHBOARD.md)"
  - "Near-term execution order and current route → [roadmap](../roadmap.md)"
  - "Phase gates, scheduling and long-term principles → [long-term architecture](../roadmap/long-term-architecture.md)"
  - "Dated delivery and audit records → [recovery records](../recovery/)"
---

# Decision Log

## Purpose

Two failure modes motivate this file. The first is a decision that exists only in code: the
behaviour is fixed, tests depend on it, but no ADR states it, so a later change has no
recorded rationale to weigh. The second is a decision that exists only in a document but not
in code: a reader cites it as if it were implemented. The unrecorded-decisions section
traces behaviour fixed by code to its evidence. The ADR index records document status
and implementation status, and Open decisions tracks proposals still awaiting a ruling.

The rule applied throughout: a decision is *recorded* when a file under `docs/decisions/`
states it. An inference from code is labelled as such.

**Path shorthand.** `state.rs` and `main.rs` mean `crates/molt-kernel/src/<name>`;
`versioning.py` means `molt/versioning.py`; `opencode-digest` means
`feisama-base@5221491 scripts/opencode-digest`.

## ADR index

The table currently covers ADR-0002 through ADR-0046 in numeric order (the 2026-12-13 audit
baseline originally covered fourteen files; numbering gaps and retired 0016/0017 are retained).
"Recorded status" is the status the ADR states; "implementation token" is this index's
assessment of the delivered or closed state at the cited evidence. Later updates keep dated
rows and add current evidence links; historical PARTIAL / BLOCKED / IN PROGRESS statements in
dated ADR bodies or delivery rows are preserved as history.

| ADR | Decision (one line) | Recorded status | Implementation token |
| --- | --- | --- | --- |
| [0002](../decisions/0002-protocol-v1.md) | Freeze v1 wire fields and comparison semantics; v1 remains the historical field authority | Decided, historical | `IMPLEMENTED` (schemas and `molt/core/types.py`; new writes retired by 0019) |
| [0015](../decisions/0015-v2-kernel.md) | A kernel becomes the durable transaction backend; migration is bounded and v1 stays read-only during the window | Architecture accepted | `IMPLEMENTED` |
| [0018](../decisions/0018-agent-snapshots-and-audit-digests.md) | Versioned agent config/tools with named branches and re-chainable model summaries | Design record (v1 conventions superseded by 0019) | `PARTIAL` (local example; summary generation failure keeps raw evidence) |
| [0019](../decisions/0019-retire-v1-compatibility.md) | New source and artefacts exit v1 reads, re-computation, and migration; v1 source is archived | Implemented | `IMPLEMENTED` |
| [0020](../decisions/0020-v3-layering.md) | v3 layering and process boundaries: TUI / agent / broker / kernel | Draft | `PARTIAL` (entry and TUI exist; TS agent and TS broker do not) |
| [0021](../decisions/0021-ts-broker.md) | A TypeScript broker would share the kernel transaction contract and golden vectors | Draft | `UNVERIFIED` (no TS broker; the Python `VersionSandbox` is the only broker) |
| [0022](../decisions/0022-session-tree.md) | Session tree, fork, and rollback semantics | Draft | `PARTIAL` (session tree not implemented as specified; forward recovery exists) |
| [0023](../decisions/0023-permissions-sandbox.md) | Permission, approval, and sandbox model | Draft | `UNVERIFIED` (no permission engine or tool executor; mock approval UI only) |
| [0024](../decisions/0024-memory-system.md) | Memory system design | Archived | `DEFERRED` |
| [0025](../decisions/0025-config-dag-routing.md) | Unified config model, config tree, and automatic routing | Draft | `UNVERIFIED` (no config DAG or routing) |
| [0026](../decisions/0026-cross-request-id-dedup.md) | Deduplicate commit intent by `(manifest_hash, ts)` across request IDs | Accepted | `IMPLEMENTED` |
| [0027](../decisions/0027-project-mode-and-advise.md) | Project-level policy, deterministic advise, save-mode routing, sidecar, draft/promote | Draft (local core implemented; kernel extension, GC, independent trial remain) | `PARTIAL` |
| [0028](../decisions/0028-c1-native-evidence-scope.md) | C-1 native-observer and bounded-narrowing route decision | Accepted (2026-12-19, maintainer B2 ruling; draft merged in #96, `eda6e73`) | `UNVERIFIED` (C-1 unmet; qualified native evidence unavailable) |
| [0029](../decisions/0029-run-snapshot-binding.md) | Fixed Snapshot identity at Run start and independent review of the initial binding | Accepted (2026-12-19, revised per five review items; draft merged in #97, `4d4293f`) | `PARTIAL` (local records and limited verification per ADR-0033 and ADR-0037. Evidence of commit at initial binding remains insufficient for D3) |
| [0030](../decisions/0030-c1-equivalent-native-evidence.md) | C1-IA/1 isolation-attested native integration evidence proposal | Proposed (not adopted as a standalone acceptance decision) | `PARTIAL` (offline skeletons + diagnostic runs only; native capabilities unverified) |
| [0031](../decisions/0031-phase1-closure-2026-12-29.md) | Remove independent-participant C-2; close Phase 1 via C1-IA diagnostic matrix + C-3/C-4/C-5 | Accepted (2026-12-29, maintainer FeiSaMa explicit authorization) | `DONE` for Phase 1 gate; C1–C10 native rows remain `UNVERIFIED` |
| [0032](../decisions/0032-m4-first-m6m7-preresearch.md) | Phase 2 mainline prioritizes M4; M5 minimal slices; M6/M7 pre-research in parallel with non-formal boundary | Accepted (2026-12-30, maintainer FeiSaMa route decision) | `IN PROGRESS` (Phase 2 entered via ADR-0038; P2-0 DONE / M5-S3 CLOSED at `89388cd`; P2-1 M4 re-evaluation accepted by maintainer; M4 remains open; R1/R10 first-binding commit evidence next; M6/M7 pre-research only. Historical note: original token predates Phase 2 entry.) |
| [0033](../decisions/0033-m4-run-binding-minimal-slice.md) | Minimal M4 Run–Snapshot binding record slice (`molt.run-binding/1`) with frozen v1 semantics | Accepted (2026-12-30, maintainer FeiSaMa ruling; minimal Binding v1 semantics frozen) | `PARTIAL` (local binding and query implemented. Commit status is supplied by the caller) |
| [0034](../decisions/0034-snapshot-reference-lifecycle.md) | Read-only derived Snapshot reference projection and active-only protection | Accepted (2026-12-30, maintainer FeiSaMa; minimal projection/protection semantics frozen) | `PARTIAL` (active reference protection implemented. Release, tombstones and GC integration remain out of scope) |
| [0035](../decisions/0035-execution-descriptor.md) | Minimal Execution Descriptor sidecar with one-way binding association and declared input availability evaluation | Accepted (2026-12-30, maintainer FeiSaMa; minimal Descriptor semantics and five invariants frozen) | `PARTIAL` (local descriptor checks implemented. S3d verifies the two source digests for its no-model cases) |
| [0036](../decisions/0036-dispatch-intent-recovery.md) | Local Dispatch Intent sidecar and conservative recovery state machine | Accepted (2026-12-30, maintainer FeiSaMa; two limitations recorded) | `PARTIAL` (local recovery implemented. S3c dispatches controlled no-model tasks and rejects unverified recovery capabilities) |
| [0037](../decisions/0037-real-closure-verification.md) | Read-only real Kernel + OpenCode no-model pinned-read closure verification | Accepted (limited verification conclusion, 2026-12-30, maintainer FeiSaMa) | `PARTIAL` (real kernel and OpenCode pinned-read tests passed locally. Dispatch and adapter recovery capabilities were outside this slice) |
| [0038](../decisions/0038-phase2-entry-and-m5-slice.md) | Phase 2 entry eligibility and first M5 slice (Session metadata + checkpoint minimal slice) | Accepted (2026-12-30, maintainer FeiSaMa; Phase 2 / M5-S1 started) | `IN PROGRESS` (Phase 2 started; M5-S1 merged at `1091529`, M5-S2/S3 slices merged; M5-S3 CLOSED at `89388cd`; Phase 2 not complete; P2-1 M4 re-evaluation accepted by maintainer; M4 remains open) |
| [0039](../decisions/0039-session-metadata-checkpoint.md) | M5-S1 Session metadata and checkpoint sidecar; restore is read-only and never switches Workspace Snapshot | Accepted (2026-12-31, maintainer FeiSaMa; design direction accepted; merge deferred at filing) | `IMPLEMENTED` (PR #177 merged at `1091529`; slice implementation only; does not declare M5 or Phase 2 acceptance) |
| [0040](../decisions/0040-permission-evaluator-approval-store.md) | M5-S2 Deny-first permission evaluator, three-state approval state machine and durable sidecar approval store | Accepted (2026-12-31, maintainer FeiSaMa; deny global priority + default deny, three-state approval, 24h TTL, `fs.read`/`fs.write` first scope) | `IMPLEMENTED` (merged at `e01efbe`; M5-S2 slice implementation only, does not declare M5 or Phase 2 acceptance) |
| [0041](../decisions/0041-m5-s3-runtime-enforcement.md) | M5-S3 runtime execution governance: authorization gate (S3a), one-time approval consumption and isolated boundary (S3b), OpenCode minimal wiring (S3c), fault injection and recovery acceptance (S3d) | Accepted (2026-12-31, maintainer FeiSaMa; six rulings ACCEPT with constraints; initial authorization covered S3a) | `CLOSED` (M5-S3 CLOSED: S3a at `19c28c7`, S3b at `4050b4b`, S3c at `0e18434`, S3d at `89388cd`; see [closure record](../recovery/m5-s3-closure-2026-12-31.md)) |
| [0042](../decisions/0042-m5-s3b-consumption-isolation.md) | M5-S3b one-time authorization consumption and isolated execution boundary: Session–Run identity binding, approval↔execution-object binding, consumption ledger writer with completeness anchor, crash-recovery coordination, fd-constrained synthetic isolation | Accepted (2026-12-31, maintainer FeiSaMa; Q1–Q6 ruled: Session–Run binding, approval/2 execution_object_digest, consumption/2 + anchor completeness, fd-constrained synthetic isolation, read-only recovery) | `CLOSED` (PR #182 merged at `4050b4b`, synthetic isolation only) |
| [0043](../decisions/0043-m5-s3c-opencode-wiring.md) | M5-S3c real-harness minimal wiring: OS-level isolation, OpenCode single-adapter wiring, controlled tasks, persisted execution receipts | Accepted (2026-12-31, maintainer FeiSaMa; Q1–Q6 ruled with constraints for Q1/Q2/Q3; real model calls and external side effects NOT authorized) | `IMPLEMENTED` (PR #183 merged at `0e18434`, all four ThinkPad no-model steps passed) |
| [0044](../decisions/0044-m5-s3d-acceptance.md) | M5-S3d integrated acceptance matrix V1–V8 (authorization drift, snapshot drift, concurrent consumption, crash windows, unknown outcome no-replay, unverified capability denial, resource mismatch, independent receipt recomputation) | Accepted (2026-12-31, maintainer FeiSaMa; one-shot authorization of the full matrix; no new large architecture modules) | `CLOSED` (S3d DONE: PR #184 merged at `89388cd`, CI 7/7; ThinkPad V1–V8 8/8; M5-S3 CLOSED — see [closure record](../recovery/m5-s3-closure-2026-12-31.md)) |
| [0045](../decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md) | Long-term boundary: Molt manages evolution without implementing intelligent behaviour; E1–E5 evolution objects and declarative/artifact/runtime-state distinction; Agent-facing API direction (M6/M7 minimal, M8 public SDK); Completion & Reflection Plugin as external pre-research; optimization participant openness; ADR-0032 D3 gate semantics fix; dual execution path scope | Accepted (2026-12-31, maintainer FeiSaMa; P2-0 references this ADR directly) | `PLANNING` (docs only; no implementation or authorization) |
| [0046](../decisions/0046-architecture-principles.md) | Long-term architectural principles: Foundation First; Deterministic Records, Open Interpretation; Topology Independence; Locality and Composability; Algorithmic Neutrality; Open-ended Evolution Objects; Open Intelligence Sources (reuses ADR-0045 boundary and D2b) | Accepted (2027-01-01, maintainer FeiSaMa; all seven principles ACCEPT) | `ACCEPTED` (principles only; no code, Runtime, M6/M7 implementation or authorization; research directions remain pre-research / formal=false) |

The statuses above are the ADRs' own; the implementation tokens are this audit's and are not
ADR amendments.

### Why 0016 and 0017 are absent

The numbering gap is intentional, not a lost file. Both ADRs existed and were removed with
the competition-era cleanup in PR #23 (`7230823`):

- `0016-independent-judge.md` was deleted in commit `7230823` itself.
- `0017-retire-competition-design.md` was added in `71b2baa` and deleted in `e6d1bc6`, a
  commit inside the same PR.

Numbers are not reused. The same PR removed `0001` and `0003`-`0014`; `0002` and `0015`
survived because they still describe the protocol and the kernel. A reader encountering
`0016`/`0017` in an older checkout should treat them as retired competition-era records, not
as pending decisions.

## Decisions implied by code but never recorded

Each entry states the context, the problem, the alternatives that were available, the
decision the code actually encodes, why it is defensible, what it costs, what follows from
it, and where it is visible. None of these has an ADR.

### a. Kernel holds no generation CAS

| Field | Content |
| --- | --- |
| Context | `generation.commit` takes only `request_id`, `manifest_hash`, `ts`; the generation is derived from confirmed history (`crates/molt-kernel/src/state.rs:333`, signature `:346`). |
| Problem | A caller that read generation `N` cannot make its commit conditional on `N`. Two callers can commit sequentially without either noticing the other's move. |
| Alternatives | (i) add `expected_generation` to the commit RPC; (ii) compare-and-swap in the application broker; (iii) rely on caller discipline. |
| Decision | (ii). The broker compares the journal's `current` against the kernel and the caller's expectation before committing (`molt/versioning.py:47-50`, `:192-199`, `:623-627`; the pre-commit generation check is `:219-223`). |
| Rationale | The protocol is frozen v1; the single-writer log already serialises writes, and a generation precondition is workflow policy rather than storage semantics. |
| Trade-off | Any caller that bypasses the broker loses the guard. The check and the commit are two operations, so the window is not covered by an atomic precondition. |
| Consequence | A stale commit is possible at kernel level and is rejected only as `VersionConflict` one layer up. No test exercises the CAS emulation directly; the stale-generation behaviour is tested through the CLI. |
| Evidence | `crates/molt-kernel/src/state.rs:333`, `:346`; `molt/versioning.py:47-50`, `:192-199`, `:219-223`, `:623-627`; `tests/test_project_cli.py` (stale generation path). |

### b. Kernel GC has no lease

| Field | Content |
| --- | --- |
| Context | Objects are uploaded before a manifest exists, and a manifest before a commit. GC marks roots from log payloads, commit manifests, archive manifests, and their file objects (`crates/molt-kernel/src/state.rs:432-544`). |
| Problem | Between upload and commit, an object is not reachable from any root. A concurrent `gc` can delete it. |
| Alternatives | (i) a lease or reservation table in the state; (ii) reference-pinning files; (iii) mark-and-sweep only. |
| Decision | (iii). There is no lease, reservation, or pin anywhere in the kernel; the plan is written to `audit/gc-plan.json` before deletion (`state.rs:531-541`). |
| Rationale | A lease is business state and would make the kernel interpret upload intent. Mark-and-sweep keeps the kernel a store. |
| Trade-off | GC is only safe when no upload is in flight; the caller must serialise upload-then-commit against GC. Deletion is also not journaled, so the audit cannot say what GC removed (`state.rs:534-541`). |
| Consequence | Any future "protect this object" feature must be designed outside the kernel; adding one here would cross the boundary asserted in `AGENTS.md` §2. |
| Evidence | `state.rs:432-544`; no lease/reservation identifier exists in `crates/molt-kernel/src`. |

### c. Abort is implicit, with no RPC

| Field | Content |
| --- | --- |
| Context | The journal records intent before the log append (`state.rs:334-336`); recovery deletes it after use (`:274`, `:341`). |
| Problem | A caller that decides not to proceed has no call that clears its intent, and there is no way to ask "was this aborted?". |
| Alternatives | (i) an abort RPC that deletes the journal; (ii) an expiry; (iii) recovery-only cleanup. |
| Decision | (iii). "Aborted" is the absence of a confirmed record: recovery unlinks the journal when no record matches and `current == previous == latest` (`state.rs:271-275`). |
| Rationale | An explicit aborted state could disagree with the log; deleting the journal leaves the log as the only authority. |
| Trade-off | `aborted` is never observable, so an operator cannot distinguish "never started" from "started and abandoned". ADR-0015's state table still lists `preparing`/`prepared`/`aborted` (`docs/decisions/0015-v2-kernel.md:67-70`) although the code has none of them; [state model](state-model.md#sm3--kernel-transaction-journal) records the correction. |
| Consequence | The only abort-like RPC in the code base is `object.upload.abort` for chunked uploads (`crates/molt-kernel/src/main.rs:400-411`), which is unrelated to transactions. |
| Evidence | `state.rs:271-275`, `:341-342`; `main.rs:400-411`; `docs/decisions/0015-v2-kernel.md:67-70`. |

### d. Adapters are checkout-only, and codex re-exports opencode

| Field | Content |
| --- | --- |
| Context | Two harness adapters, `adapters/opencode` and `adapters/codex`, run from a source checkout and speak only to the public CLI (`docs/operations/adapter-v0-contract.md:9-12`). |
| Problem | Duplicating the CLI wrapper, error type, and record schema in both adapters would drift. |
| Alternatives | (i) a shared installed package; (ii) copy the helpers; (iii) re-export from codex. |
| Decision | (iii). `adapters/codex/errors.py:3` re-exports `AdapterError`, and `adapters/codex/molt_cli.py:3-4` re-exports `MoltCLI` and `classify_failure` from `adapters.opencode`. Codex keeps its own orchestrator and transport. |
| Rationale | One parsing path for molt CLI output; no SDK or install step, as the v0 contract requires. |
| Trade-off | Codex depends on opencode module paths; an opencode refactor silently changes codex behaviour. The "codex adapter" is a transport and orchestration variant, not an independent client. |
| Consequence | Any divergence between the two harnesses is confined to transport and record fields, not to CLI interpretation. |
| Evidence | `adapters/codex/errors.py:3`; `adapters/codex/molt_cli.py:3-4`; `docs/operations/adapter-v0-contract.md:9-12`. |

### e. Adapter v0 excludes SDK, lifecycle, and model calls

| Field | Content |
| --- | --- |
| Context | The v0 adapters exercise pinning, one fixture dispatch, and a separately authorised local write. |
| Problem | A harness integration naturally wants SDK calls, long-lived sessions, and model turns; each would introduce state molt cannot verify. |
| Alternatives | (i) integrate the harness SDKs; (ii) implement a production lifecycle; (iii) standard library only, public CLI only, no model calls. |
| Decision | (iii), stated as a non-goal: no SDK, no production lifecycle, no Run lifecycle, no new CLI, no kernel/schema/protocol change, no model call (`docs/operations/adapter-v0-contract.md:12-14`); L3 is opt-in and runs with zero model calls (`:111`). |
| Rationale | Model calls and SDK sessions cannot be made verifiable by the artefacts molt holds; admitting them would create unverifiable claims. |
| Trade-off | The adapters cannot prove real-harness behaviour end to end; native capability rows C1-C10 remain unverified (`docs/operations/harness-adapters.md:352-357`). |
| Consequence | Any "adapter works with the real harness" claim is bounded by the synthetic fixture evidence tier (`docs/operations/adapter-v0-contract.md:131`). |
| Evidence | `docs/operations/adapter-v0-contract.md:12-14`, `:111`, `:131`. |

### g. M3 stays `ready_for_independent_trial`

| Field | Content |
| --- | --- |
| Context | Candidate artefacts exist and the maintainer re-ran the receiver steps under a clean cache; the participant column is empty. |
| Problem | Implementer re-execution looks like acceptance but is not independent verification. |
| Alternatives | (i) mark the candidate verified on the strength of the maintainer's re-run; (ii) keep it ready until a non-implementer returns feedback; (iii) withdraw the candidate. |
| Decision | (ii). The status remains `ready_for_independent_trial`; the metadata and feedback fields stay blank. |
| Rationale | The audit vocabulary reserves `INDEPENDENTLY_VERIFIED` for non-implementer runs; no such run exists for any molt contract. |
| Trade-off | The milestone stays open, and native capability rows are not upgraded. |
| Consequence | Phase progression is decided by the roadmap's gates, not by this status; see [long-term architecture](../roadmap/long-term-architecture.md) for the gate and [independent trial](../operations/independent-trial.md) for the candidate record. |
| Evidence | `docs/operations/independent-trial.md:93`, `:114`, `:123`; `docs/operations/harness-adapters.md:374`. |

## Superseded and retired

- **Removed with PR #23 (`7230823`)**: `0001-orchestrator`, `0003-scoring`,
  `0004-shell-and-dims`, `0005-proposer`, `0006-isolation`, `0007-svc-config`, `0008-demo`,
  `0009-scope-and-redundancy`, `0010-probe-bench-exception`, `0011-verifier-startup-hardening`,
  `0012-local-agent-api`, `0013-chat-lab`, `0014-upper-memory-graph`, `0016-independent-judge`,
  and (via `e6d1bc6` in the same PR) `0017-retire-competition-design`.
  The cleanup is split across `7230823` (PR #23, "Codex/product cleanup") and `e6d1bc6`
  ("退出比赛残留与过程文档"); the removed ADRs belong to the competition-era design that
  0019 and 0017 ended.
- **Superseded in scope, retained as history**: 0002 and 0015 are still the protocol and
  kernel authorities, but the v1 *product* surface they describe is retired by 0019.
- **Archived**: 0024 (memory system) is marked archived and has no implementation.
- **Draft, partially delivered**: 0020, 0022, 0027. Draft, not delivered: 0021, 0023, 0025. ADRs 0028 and 0029 are accepted; their implementation/evidence status remains as recorded in the index.
- **Retained as a design record**: 0018, whose v1 conventions are superseded by 0019 while
  its snapshot/branch example remains the basis of the version workflow.

## v7 and v8 delivery decisions

| Merge | Recorded outcome |
| --- | --- |
| #88 `a8c4416` | F09 source-pinned receipt audit and proposed content-scoped identity. Implementation and migration belong to the external tool. [Audit](../research/evidence-receipt-lifecycle-audit.md) |
| #89 `c342f96` | Append-only ledger with a dated erratum distinguishing delivery, run verification, and acceptance. [Ledger](../research/v7-run-ledger.md) |
| #90 `6ddda10` | F12 runtime evidence v2 design. Ownership key and namespace rules await review. [Design](../research/runtime-evidence-contract-v2.md) |
| #91 `c07cf80` | F08 offline synthetic integrity checks merged. Observer calibration and runtime custody are still unverified. [Design](../research/f08-plan-integrity-design.md) |
| #92 `bff5eb6` | F07 B2 reconciliation and Stage B design, with inert prep tests omitted. Stage B remains PARTIAL / BLOCKED-by-design. [Plan](../research/f07-stage-b-plan.md) |
| #94 `ece5f32` | Maintainer-held ledger reference, 19-module classification, and blocking full-suite tree run with controlled versions report-only. [CI coverage](../operations/ci-test-module-coverage.md) |
| #95 `cd2598b` | Blocking static adapter isolation check with a scoped L3 network exception. [CI coverage](../operations/ci-test-module-coverage.md) |
| #96 `eda6e73` | Draft ADR-0028 merged (C-1 narrowing routes). Maintainer B2 ruling recorded 2026-12-19: C-1 remains unmet and no observer probing is authorized. [ADR-0028](../decisions/0028-c1-native-evidence-scope.md) |
| #97 `4d4293f` | Draft ADR-0029 merged (minimum Run–Snapshot binding semantics). Revised per five review items and accepted 2026-12-19; implementation and M4 representation decisions remain open. [ADR-0029](../decisions/0029-run-snapshot-binding.md) |
| #98 `7c293ce` | v8 program-doc reconciliation with merged #88–#97; ADR-0028 B2 ruling and revised ADR-0029 acceptance recorded. [Backlog](../../project-management/tasks/phase-1-backlog.md) |
| #99 `1f5e2ca` | Phase-1 acceptance evidence table and V8R-15 dependency-anomaly remediation plan added. [Evidence table](../recovery/phase-1-acceptance-evidence-table.md) · [V8R-15 plan](../research/v8r15-dependency-anomaly-remediation-plan.md) |
| #100 `177830b` | C-1 route-A observer prototype M1–M4 (synthetic lifecycle, socket stream, bypass coverage table) merged; M5/req6 offline assessment STOP-NO-AUDITABLE-EDGE under strict standard. No C-1/Phase-1 status change. [Observer tools](../../tools/l3_observer/README.md) |
| 2026-12-30 | Maintainer FeiSaMa ruled ADR-0033 Accepted and froze minimal Binding v1 semantics (local sidecar record/query only; no real dispatch until items 3–5 guarantees). [ADR-0033](../decisions/0033-m4-run-binding-minimal-slice.md) |
| 2026-12-30 | Maintainer FeiSaMa accepted ADR-0034 and ADR-0035, freezing minimal Snapshot reference protection and Execution Descriptor semantics, with five invariants: unique valid Binding association; no silent Descriptor replacement; version strings/mutable paths/`latest` cannot alone prove fixed input; missing or unverifiable required inputs are `unavailable`; unavailable inputs must not enter real Dispatch. [ADR-0034](../decisions/0034-snapshot-reference-lifecycle.md) · [ADR-0035](../decisions/0035-execution-descriptor.md) |
| 2026-12-30 | PR #176 CI run 52767152372 all checks pass (including native packages 3 distros); [M4 acceptance matrix](../recovery/m4-acceptance-matrix.md) established without claiming M4/Phase 2 completion; [ADR-0038](../decisions/0038-phase2-entry-and-m5-slice.md) filed as Proposed awaiting maintainer ruling. |
| 2026-12-31 | M5-S3 S3a Runtime Authorization Gate local offline implementation in progress on `work/m5-s3a-authorization-gate` (read-only gate, D1 trusted `now`/expiry, D2 deny/ask+approved/allow table, required snapshot material and checkpoint↔binding snapshot linkage, decision digests and derived `dispatch_request_id`, read-only `molt.approval-consumption/1` ledger contract with `binding_record_digest` for S3b, stricter approver whitespace/NFKC checks). Uncommitted, unmerged, not verified or accepted; does not claim S3a/S3/M5/Phase 2 completion; S3b–S3d remain unauthorized. |
| 2026-12-31 | M5-S3 S3a merged as `19c28c7` (PR #180, CI 12/12) and accepted/closed after two DSH Critic rounds and a targeted critic on the last fix; M5-S3 remains PARTIAL. Maintainer recorded three S3b preconditions (explicit Session–Run identity binding; approval bound to concrete Run, Execution Descriptor and actual inputs; consumption ledger distinguishes first-time absence from lost history) and accepted the independent `permission-state/consumptions.jsonl` ledger with consistency, persistence-order and crash-recovery semantics (ADR-0041 addendum); S3b–S3d not authorized. |
| 2026-12-31 | M5-S3b PR #182 squash-merged as `4050b4b` (CI 12/12; DSH critic PASS-WITH-FINDINGS, two MEDIUM accepted as bounded known limitations with a test proving unrelated-run anomaly cannot reopen current-run consumption) → S3b formally CLOSED; M5-S3 remains PARTIAL. Maintainer authorized S3c design + minimal wiring implementation (S3d not started; real model calls/external side effects require separate authorization) and filed [ADR-0043](../decisions/0043-m5-s3c-opencode-wiring.md) as Proposed (only OpenCode; OS isolation before real dispatch; no-model path first; persisted receipts). |
| 2026-12-31 | Maintainer FeiSaMa ruled [ADR-0043](../decisions/0043-m5-s3c-opencode-wiring.md) Q1–Q6 → Accepted: bwrap preferred backend (not permanently sole), sandbox_unavailable no host raw exec and child-process isolation verification required, ThinkPad/host acceptance recorded separately from Router capability; no-model 4-step matrix with real OpenCode (no mock substitution, honest unverified marking, writes only in temp workspace); receipt ledger `run-state/execution-receipts.jsonl` `molt.execution-receipt/1` with four frozen invariants (unique final receipt per dispatch, cross-verify with consumption/intent/terminal, receipt persist failure ≠ success & no auto re-exec, no credentials stored); real model calls NOT authorized now; dual-layer denial requires separate tests; single PR four steps with critic/CI/human ruling. |
| 2026-12-31 | [M5-S3d local implementation](../operations/s3d-acceptance.md) IN PROGRESS on `work/m5-s3d-acceptance`, unmerged. Router ran governance checks with synthetic inputs. ThinkPad passed the no-model matrix after the Critic fixes (`6c2ad86`: 325 passed, 0 skipped; 8/8, exit 0; evidence matrix-final.json). PR #184 remains open. M5-S3 remains PARTIAL, pending overall acceptance. |
| 2026-12-31 | M5-S3c PR #183 squash-merged as `0e18434` (S3c merged; M5-S3 still PARTIAL). Maintainer FeiSaMa one-shot authorized S3d full acceptance matrix V1–V8 (independent receipt recomputation V8 must not merely re-call the implementation) and filed [ADR-0044](../decisions/0044-m5-s3d-acceptance.md) Accepted; scope limited to tests/fault injection/ThinkPad real no-model acceptance/local defect fixes/evidence & docs, excluding real model calls, production fault injection, real external side effects, frozen-contract changes and large architecture modules. |
| 2026-12-31 | Earlier S3c work under ADR-0043, before PR #183 merged. [Step 1 OS isolation](../operations/os-sandbox.md), [steps 2–3 OpenCode wiring and no-model tasks](../operations/opencode-wiring.md) and [step 4 receipt foundations](../operations/execution-receipt.md) have local implementations. Router preflight runs before the gate, so all four rows report `SANDBOX_UNAVAILABLE`. Only synthetic tests with mocked preflight exercise governance `DENIED` on Router. ThinkPad must recheck real governance denial and sandbox boundary rejection separately after the Critic fixes. Real model calls remain unauthorized. No S3c completion or acceptance claim. |
| 2026-12-31 | Maintainer FeiSaMa ruled ADR-0042 (M5-S3b): Q1 Session–Run binding sidecar accepted; Q2 approval v2 `molt.approval/2` with mandatory `execution_object_digest` (v1 readable but not execution-eligible, no auto-upgrade); Q3 anchor with ledger identity/known seq/tail digest to detect full-tail truncation, inconsistent anchor/ledger fail-closed, no auto-rebuild, threat-model boundary stated; Q4 consumption ledger `molt.approval-consumption/2` adding `execution_object_digest`; Q5 fd-constrained fixed synthetic task handler only (not a general sandbox); Q6 read-only `recover_authorization(run_id)`. ADR-0042 Accepted; S3b implementation starts on `work/m5-s3b-consumption-isolation`. |
| 2026-12-31 | Maintainer FeiSaMa accepted [ADR-0040](../decisions/0040-permission-evaluator-approval-store.md) (four rulings: explicit `deny` global priority and empty/no-match default `deny`; three-state approval with immutable terminal states; 24h TTL; `fs.read`/`fs.write` first-version scope) and recorded the M5-S2 retained boundaries (trusted entry only, no independent identity authentication, lexical normalization is not symlink/TOCTOU protection, approval is not execution authorization, `always` deferred, Runtime Enforcement/Real Dispatch not authorized). Local M5-S2 implementation was then merged as PR #178 / `e01efbe` (see next entry); not declared M5 or Phase 2 acceptance. |
| 2026-12-31 | Maintainer FeiSaMa set the M5-S3 target architecture and four-slice route (S3a authorization gate offline → S3b one-time consumption and isolated boundary synthetic → S3c OpenCode minimal wiring real → S3d fault injection and recovery acceptance); [ADR-0041](../decisions/0041-m5-s3-runtime-enforcement.md) then Accepted by maintainer FeiSaMa with six rulings and constraints (expiry re-check with trusted control-entry time; ASK+valid APPROVED only; persistence order Intent → consumed → send_started with crash-window table; narrow sandbox; receipt field set; independent branches per slice, sequential merge); only S3a offline implementation authorized; M5-S2 PR #178 squash-merged as `e01efbe` (12/12 CI pass). |
| 2026-12-31 | M5-S3d PR #184 squash-merged as `89388cd` (CI 7/7); M5-S3 CLOSED under the P2-0 ruling. Closure record preserves limits: no real model calls or external side effects, Router `sandbox_unavailable`, unverified recovery capabilities `unavailable`, no cross-system exactly-once. [Closure record](../recovery/m5-s3-closure-2026-12-31.md) · [ADR-0044](../decisions/0044-m5-s3d-acceptance.md) |
| 2026-12-31 | Long-term architecture refresh merged as #185 (`ddf9ecc`): ADR-0045 Accepted (responsibility boundary, E1–E5, Agent-facing API direction, dual-path scope sync, ADR-0032 D3 semantics fix). [ADR-0045](../decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md) |
| 2027-01-01 | Documentation governance on `docs/governance-20270101` (baseline `main@ddf9ecc`): added [docs/README.md](../README.md) unified navigation and authority table; added [ADR-0046](../decisions/0046-architecture-principles.md) as Proposed (later ACCEPTED by maintainer FeiSaMa on 2027-01-01; initial proposal history retained); fixed broken relative links; reconciled current status tokens for Phase 1 DONE / Phase 2 IN PROGRESS / M5-S3 CLOSED / P2-1 M4 formal acceptance re-evaluation NEXT; archived 2026-12-31 roadmap progress. |

The local history records all five v7 merges. It records review-related corrections, with named
non-author approval for each PR still unverified from this checkout. The [task backlog](../../project-management/tasks/phase-1-backlog.md)
tracks the outstanding acceptance checks.

## Open decisions

The following record what remains open or is not a decision. Where an ADR has been accepted, only its accepted scope is a decision; the open remainder below must not be cited as decided.

1. **M4 Run Contract.** ADR-0029 has accepted the minimum Run–Snapshot binding semantics;
   ADR-0033 (2026-12-30) has ruled and frozen the minimal Binding v1 record layer.
   ADR-0034 and ADR-0035 (2026-12-30) are Accepted and freeze the minimal Snapshot
   reference projection/protection and Execution Descriptor semantics. Local Dispatch
   Intent/recovery and real Kernel/OpenCode no-model closure verification are implemented;
   ADR-0036 and ADR-0037 (limited verification conclusion) are Accepted (2026-12-30).
   S3c dispatch is limited to controlled no-model OpenCode tasks. Binding alone grants no
   authority to dispatch. Query, replay, confirmation of non-dispatch and cancellation remain unavailable.
   ADR-0038 (2026-12-30) accepts Phase 2 entry and starts M5-S1/M5; ADR-0039 M5-S1 slice
   merged at `1091529` (PR #177); ADR-0040 M5-S2 implementation merged at `e01efbe`;
   ADR-0041 (2026-12-31) accepts the M5-S3 design with S3a `19c28c7`, S3b `4050b4b`,
   S3c `0e18434` and S3d `89388cd` merged; **M5-S3 is CLOSED** (2026-12-31,
   [closure record](../recovery/m5-s3-closure-2026-12-31.md)), P2-0 DONE, and **P2-1 M4
   re-evaluation is accepted by the maintainer (2027-01-01) while M4 remains open**. The initial Snapshot commit
   still lacks independently checkable evidence; R1/R10 first-binding commit evidence is the next priority. M4 remains open and Phase 2 remains
   IN PROGRESS. S3b preconditions: explicit Session–Run identity binding; approval bound to
   concrete Run/Descriptor/actual inputs; consumption ledger distinguishes first-time absence
   from lost history. Independent `permission-state/consumptions.jsonl` ledger accepted with
   consistency, persistence order and crash-recovery semantics.
   Current evidence: [M4 acceptance matrix](../recovery/m4-acceptance-matrix.md),
   [ADR-0039](../decisions/0039-session-metadata-checkpoint.md),
   [ADR-0040](../decisions/0040-permission-evaluator-approval-store.md) and
   [M5-S3 closure record](../recovery/m5-s3-closure-2026-12-31.md).
   See the [M4 acceptance matrix](../recovery/m4-acceptance-matrix.md#剩余差集分类) for the current R1–R16 gap classification; the [invariant map](invariant-map.md#run-contract-r1-r16) is a 2026-12-13 historical snapshot.
2. **Kernel extension for project trees.** ADR-0027 lists kernel extension, tree GC, and the
   independent trial as remaining (`docs/decisions/0027-project-mode-and-advise.md:9`). The
   tree-lifecycle proposal is explicitly a proposal with GC and deletion unimplemented
   (`docs/research/tree-lifecycle.md:3-6`), not a decision.
3. **Capability enforcement coverage.** `require_capability` exists
   (`adapters/opencode/orchestrator.py:463`) but native C1-C10 rows remain unverified
   (`docs/operations/harness-adapters.md:352-357`); whether to gate recovery on verified
   capability rows is unresolved.
4. **Evidence-receipt migration.** Adopting the external v4 schema and migrating v3 rows is
   an open cross-repository action. See the [approval-pending proposal](#f-proposed-external-content-scoped-receipt-identity-approval-pending).
5. **C-1 evidence scope (closed for Phase 1).** ADR-0028 records the historical 2026-12-19 B2 ruling; ADR-0031 (2026-12-29) removes C-2 and accepts the C1-IA diagnostic matrix 16/16 as the Phase 1 C-1 basis with limitations preserved. Phase 1 is DONE; C1–C10 native rows remain unverified. [ADR-0031](../decisions/0031-phase1-closure-2026-12-29.md)

### f. Proposed external content-scoped receipt identity (approval pending)

| Field | Content |
| --- | --- |
| Context | A separate digest tool records review dispatches and acceptances. Its receipts were bound to HEAD and absolute paths, so identity could not be reproduced after HEAD moved. |
| Problem | A receipt whose identity changes when HEAD advances cannot be reconciled, and the tool lives in another repository. |
| Alternatives | (i) keep HEAD-based identity and re-derive on demand; (ii) content-scoped identity (`CONTENT_V1`) in the same external tool; (iii) move the receipt lifecycle into molt. |
| Proposed decision | (ii). The F09 proposal specifies declared content scope. The pinned external snapshot still has identity gaps for no-path dispatches and explicit evidence. Acceptance of an external implementation of the proposed contract remains pending. |
| Rationale | Receipts belong to the review workflow; molt has no decision or Run entity to attach them to, and adding one would expand the kernel's business surface. |
| Trade-off | Split authority: the audit is merged here and the tool remains external. The audit pins a source snapshot for comparison. The proposed migration uses schema v4 and retains legacy rows as `LEGACY_HEAD_V1`. |
| Consequence | The E1–E8 table identifies the inspected tool snapshot and labels the proposed resolution approval-pending. See the [merged F09 audit](../research/evidence-receipt-lifecycle-audit.md). |
| Evidence | `docs/recovery/architecture-understanding-register.md:59-60`, `:89-92`; `docs/recovery/implementation-documentation-audit.md:32-33`; `feisama-base@5221491 scripts/opencode-digest:178-179`, `:278`. |

## How to add a decision

1. Create `docs/decisions/NNNN-slug.md` with the next unused number. The highest present is
   `0046`; `0016` and `0017` are retired and must not be reused.
2. Include the status table used by the recent ADRs (status, date, baseline; add
   implementation status when the ADR is a draft that has partial delivery).
3. State the decision, the alternatives considered, the consequences, and the alternatives
   rejected with reasons — the pattern of
   [ADR-0026](../decisions/0026-cross-request-id-dedup.md):12-27.
4. Link the ADR from the document that consumes it, and record its current status in the index above. Do not silently amend an accepted ADR: supersede it and say so in both files.
5. Ownership: `docs/decisions/` is the contract domain owned by `@FeiSaMa`
   (`.github/CODEOWNERS:19`; `AGENTS.md` §6). A schema-touching decision additionally needs
   the schema co-owners.

This log is an index, not an authority. If this file and an ADR disagree, the ADR wins and
this file is wrong.
