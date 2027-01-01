# Dashboard

as_of: 2027-01-01
baseline: 6c66a63 (main; P2-2 merged; P2-1 R1/R10 independent recomputation recorded)
scope: One-screen operational view: current status, top blockers, NEXT/in-flight work, and evidence index.
does_not_own: Gate definitions and long-term principles — [long-term-architecture.md](../docs/roadmap/long-term-architecture.md); near-term execution order, current route and deferrals — [docs/roadmap.md](../docs/roadmap.md); task detail — [phase-1 backlog](tasks/phase-1-backlog.md), [future research backlog](tasks/future-research-backlog.md); phase/milestone index — [ROADMAP.md](ROADMAP.md); unified navigation and full authority table — [docs/README.md](../docs/README.md).

## Current phase & as-of

Current status, blockers, NEXT and evidence index are maintained on this page. Near-term execution order, current route and explicit deferrals live in [docs/roadmap.md](../docs/roadmap.md); phase gates and long-term principles live in [long-term-architecture.md](../docs/roadmap/long-term-architecture.md). If these disagree, gate definitions come from long-term architecture, route/order from roadmap, and current status/evidence from this page.

| Field | Value | verified_at |
| --- | --- | --- |
| Current status | Phase 0 DONE · Phase 1 DONE (ADR-0031) · Phase 2 IN PROGRESS (ADR-0038) · M5-S3 CLOSED (`89388cd`) · P2-0 DONE / CLOSED · **P2-1 M4 重评结论已获维护者接受（2027-01-01）；M4 暂不关闭；R1/R10 仍 PARTIAL，A 类证据缺口已解除** · **P2-2 DONE / merged (`6c66a63`)** · P2-3 本地切片待复核 · P2-4…P2-5 PLANNED/PENDING · Phase 3/4 not started · M6/M7 pre-research only (`pre-research` / `formal=false`) | 2027-01-01 |
| Current route | Frozen Phase 2 route P2-0 → P2-1 → P2-2 → P2-3 → P2-4 → P2-5; explicit ordering and deferrals in [docs/roadmap.md §0](../docs/roadmap.md#0-当前路线与状态摘要2027-01-01); P2-0 scope ruling [ADR-0045](../docs/decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md); M5-S1/S2/S3a–S3d merged. P2-1 re-evaluation accepted by maintainer on 2027-01-01; R1/R10 independent recomputation passed and A-class evidence gap is closed (R1/R10 remain PARTIAL; M4 remains open). P2-2 [Session fork/restore](../docs/decisions/0047-session-fork-restore.md) merged via PR #189 at `6c66a63` (slice scope per ADR-0047); P2-3 [offline action slice](../docs/decisions/0048-offline-proc-exec-model-invoke.md) pending review. | 2027-01-01 |
| Gate source | [long-term-architecture.md](../docs/roadmap/long-term-architecture.md#phase-1--universal-integration) — C-2 removed; C-1/C-3/C-4/C-5; Phase 2 gates remain in effect | 2027-01-01 |
| Phase-1 exit work | [phase-1 backlog](tasks/phase-1-backlog.md) — closed | 2026-12-29 |
| Evidence | [Phase 1 closure](../docs/recovery/phase-1-closure-2026-12-29.md) · [M4 重评（fbf5589）](../docs/recovery/m4-acceptance-matrix.md) · [S3d V1–V8](../docs/operations/s3d-acceptance.md) · [M5-S3 closure record](../docs/recovery/m5-s3-closure-2026-12-31.md) | 2027-01-01 |

## Top blockers

| # | Blocker | Evidence | Task | verified_at |
| --- | --- | --- | --- | --- |
| — | M4 暂不关闭：R1/R10 首条绑定证据已由非实现方独立复算通过，A 类证据缺口解除，但 R1/R10 仍为 PARTIAL；维护者已接受重评结论，沿用 ADR-0029 D3，不扩大架构范围。P2-2 已合并（`6c66a63`）；P2-3 本地切片待复核，真实沙箱正向待合格宿主。Phase 1 无未结阻塞，M6/M7 正式入口未开放。 | [ADR-0029 D3](../docs/decisions/0029-run-snapshot-binding.md) · [M4 重评差集](../docs/recovery/m4-acceptance-matrix.md#剩余差集分类) · [ADR-0047](../docs/decisions/0047-session-fork-restore.md) | P2-3 review | 2027-01-01 |

## In-flight

Task IDs only; status and acceptance criteria live in the task rows.

verified_at: 2027-01-01

- Engineering mainline: frozen Phase 2 route — P2-0 DONE / M5-S3 CLOSED (`89388cd`) → **P2-1 M4 重评已获接受；R1/R10 独立复算通过（仍 PARTIAL）；M4 暂不关闭** → **P2-2 Session 最小 fork/restore（merged `6c66a63`）** → P2-3 [受控进程与离线模型](../docs/decisions/0048-offline-proc-exec-model-invoke.md)（本地切片待复核） → P2-4 单独授权的有界真实 Run → P2-5 Phase 2 CLOSE ([roadmap.md](../docs/roadmap.md)).
- Research branch: M6/M7 pre-research (Dispatch Evaluation + Completion Evaluation candidates) with `pre-research` / `formal=false`; Miyu Completion & Reflection Plugin as external independent pre-research ([completion-reflection](../docs/research/completion-reflection.md)); ADR-0046 long-term principles Accepted on 2027-01-01 ([ADR-0046](../docs/decisions/0046-architecture-principles.md)).
- Not in this view: [V8R-31 … V8R-39](tasks/future-research-backlog.md) (each row carries its own gate)

## Since last update

2027-01-01 — P2-2 [Session 最小 fork/restore](../docs/decisions/0047-session-fork-restore.md) PR #189 merged at `6c66a63`; P2-2 slice scope per ADR-0047, M4 remains open. P2-1 R1/R10 independent sampling/recomputation recorded in [M4 验收矩阵](../docs/recovery/m4-acceptance-matrix.md); A-class evidence gap closed, R1/R10 remain PARTIAL.

2027-01-01 — P2-1 已按 `main@fbf5589` 完成 [M4 验收重评](../docs/recovery/m4-acceptance-matrix.md)。S3b–S3d（`4050b4b`、`0e18434`、`89388cd`）支持 R7、R12、R15 从 OPEN 调整为 PARTIAL。重评时首条绑定的提交材料待补齐；2027-01-01 维护者接受重评结论并裁定 M4 暂不关闭；随后非实现方独立采样复算通过，A 类证据缺口解除，R1/R10 仍为 PARTIAL。

2026-12-13 — execution index, dashboard, and both backlogs created on `docs/v8-recovery-audit` at `dae1f6f`; no repository code, CI, or status document changed.

2026-12-19 — reconciled against `bff5eb6`. #88–#92 merged the v7 research artifacts. #93 (`2804045`) published the v8 recovery, architecture, and Phase 1 readiness audit based on `dae1f6f`. #94 added the full-suite job and replaced the dead Markdown link with a maintainer-held ledger reference. V8R-01 remains `TODO` because the literal path remains, the Dashboard link is absent, and #94 changed other files. #95 added the static isolation check and its blocking CI step. #96 and #97 merged draft ADRs. [Decision log](../docs/architecture/decision-log.md#v7-and-v8-delivery-decisions) · [CI coverage](../docs/operations/ci-test-module-coverage.md)

2026-12-20 — later merges #98–#114 are recorded in `docs/architecture/decision-log.md`: V8R-18 exit evidence table and V8R-15 plan merged (#99); C-1 observer prototype M1–M4 merged (#100, `177830b`) with M5/req6 STOP under the strict standard; V8R-01/02/03/06/07/08/13/14/15 are DONE in the backlog, leaving only V8R-18 DOING and V8R-11/V8R-12 BLOCKED. CI subprocess timeout is now 600s (#102). Phase 1 remains DOING; C-1 remains unmet (ADR-0028 B2).

2026-12-29 — maintainer FeiSaMa directed removal of independent participant C-2 and authorized closing C-1/C-3/C-4/C-5. [ADR-0031](../docs/decisions/0031-phase1-closure-2026-12-29.md) records Phase 1 DONE: C-1 accepted on the OpenCode 2.6.7 + Codex 0.179.0 C1-IA diagnostic matrix 16/16 with limitations preserved; C-3 test 5 passed; C-4 Node Reader 6 passed; C-5 rule applied. V8R-11 withdrawn from the Phase 1 gate; V8R-12/V8R-18 closed. [Closure evidence](../docs/recovery/phase-1-closure-2026-12-29.md).

2026-12-30 — [ADR-0032](../docs/decisions/0032-m4-first-m6m7-preresearch.md) records the next route: Phase 2 mainline starts with M4 Run Binding, M5 minimal slices, permissions/approval/evidence closure; M6/M7 pre-research runs in parallel on real Miyu tasks with `formal=false` boundary.

2026-12-30 — [ADR-0033](../docs/decisions/0033-m4-run-binding-minimal-slice.md) Accepted by maintainer FeiSaMa, freezing minimal Binding v1 semantics; `run-state/` added as a reserved project path. Current order: 1 reserved paths → 2 ADR-0033 ruling → 3 Snapshot live-reference lifecycle → 4 Execution Descriptor → 5 Dispatch Intent + recovery state machine → 6 real Kernel/Harness closure. Binding must not drive real dispatch before items 3–5 guarantees. Phase 1 remains DONE; route unchanged.

2026-12-30 — maintainer FeiSaMa accepted [ADR-0034](../docs/decisions/0034-snapshot-reference-lifecycle.md) and [ADR-0035](../docs/decisions/0035-execution-descriptor.md), freezing minimal Snapshot reference protection and Execution Descriptor semantics with five invariants: Descriptor must associate a unique valid Binding; no silent Descriptor replacement for the same Run; version strings, mutable paths or `latest` cannot alone prove fixed input; missing or unverifiable required inputs are explicitly `unavailable`; unavailable inputs must not enter real Dispatch. Work is now at item 5 (Dispatch Intent + recovery state machine), still to do; the dispatch boundary is unchanged. Phase 1 remains DONE; route state and phase status unchanged.

2026-12-30 — maintainer FeiSaMa accepted [ADR-0038](../docs/decisions/0038-phase2-entry-and-m5-slice.md) and formally started Phase 2 / M5-S1. M5-S1 acceptance is limited to stable session_id create/query, explicit-identity Session Checkpoint, durable idempotent/conflict records, restore without implicit Workspace Snapshot switch, fail-closed missing/corrupt/unverifiable states, tests/contract docs/independent Critic review; no full Session Tree, Memory, model routing or self-built Runtime. Route: M4 remaining invariants/acceptance (PARTIAL, parallel) → M5-S1 NEXT → M5-S2 Deny-first/three-state approval PLANNED → M5-S3 external execution wiring PLANNED → Phase 2 closure PENDING; M6/M7 pre-research independent. Phase 1 remains DONE.

2026-12-31 — maintainer FeiSaMa accepted [ADR-0039](../docs/decisions/0039-session-metadata-checkpoint.md) design direction (M5-S1 Session Metadata / Checkpoint minimal slice; independent Critic PASS; 19 tests + ruff). `work/m5-s1-session` is pushed as an independent Draft PR based temporarily on `work/m4-run-binding`; merge deferred until #175/#176 merge chain completes (then sync main, retarget base, rerun CI); M5-S2 waits for merge chain. Four limitations retained: checkpoint reference is not Snapshot lifecycle protection; `restore_session` only returns recovery material, not Runtime session restoration; hash chain/local records are not independent authenticity proof; M5-S1 is not full Session Tree or M5 acceptance. M5-S1 is not declared complete; Phase 2 remains IN PROGRESS; M4 remaining items tracked in parallel.

2026-12-30 — items 5 and 6 implemented on `work/m4-run-binding` for maintainer review: [ADR-0036](../docs/decisions/0036-dispatch-intent-recovery.md) (local dispatch intent + conservative recovery, Proposed), [ADR-0037](../docs/decisions/0037-real-closure-verification.md) (real kernel + real OpenCode `debug agents` no-model pinned-read closure, Proposed). Verified ad-hoc 66 tests passed with real `MOLT_KERNEL_BIN` and real `opencode`, ruff clean. No model inference, real dispatch, external side effects or adapter capability verification; `ready` remains false. Phase 1 remains DONE; route state and phase status unchanged.

2026-12-30 — maintainer FeiSaMa accepted ADR-0036 (with two limitations) and ADR-0037 (limited verification conclusion). Feature expansion paused; next action is a branch-wide cross-slice review of `work/m4-run-binding` (persistence order, concurrency, crash windows, multi-sidecar referential consistency) before architectural audit, fault injection, push/PR/CI, R1–R16 acceptance matrix and Phase 2 gate ruling.

2026-12-30 — `work/m4-run-binding` pushed as PR #176; CI run 52767152372 all checks pass (lint/schema/boundary/audit/kernel/full-suite/secret-scan plus native packages 3-distro build/install checks). [M4 acceptance matrix](../docs/recovery/m4-acceptance-matrix.md) established (does not claim M4/Phase 2 complete). [ADR-0038](../docs/decisions/0038-phase2-entry-and-m5-slice.md) is Proposed, awaiting maintainer ruling on Phase 2 entry eligibility and the first M5 slice. Phase 1 remains DONE; route state and phase status unchanged.

2026-12-31 — maintainer FeiSaMa accepted [ADR-0040](../docs/decisions/0040-permission-evaluator-approval-store.md) (M5-S2 Deny-first permission evaluator, three-state approval and durable approval store; explicit `deny` global priority and empty/no-match default `deny`, 24h TTL, `fs.read`/`fs.write` first scope). Local M5-S2 implementation is IN PROGRESS on `work/m5-s2-permissions`: uncommitted, unmerged, not verified or accepted, and not claiming M5-S2/M5/Phase 2 completion. Retained boundaries: trusted entry without independent identity authentication; lexical normalization is not symlink/TOCTOU protection; approval is not execution authorization; `always` deferred; Runtime Enforcement and Real Dispatch not authorized. Phase 1 remains DONE; Phase 2 remains IN PROGRESS.

2026-12-31 — M5-S2 PR #178 squash-merged as `e01efbe` after 12/12 CI pass. Maintainer FeiSaMa set the M5-S3 target architecture and four-slice route (S3a offline authorization gate → S3b one-time consumption + isolated boundary → S3c OpenCode minimal wiring → S3d fault injection/recovery acceptance); [ADR-0041](../docs/decisions/0041-m5-s3-runtime-enforcement.md) Accepted with six rulings and constraints (only S3a offline implementation authorized; S3b–S3d require separate authorization/sequence); design only, no implementation, not Phase 2 acceptance.

2026-12-31 — M5-S3 S3a Runtime Authorization Gate local offline implementation is IN PROGRESS on `work/m5-s3a-authorization-gate`: read-only `molt/authorization_gate.py`, contract doc `docs/operations/authorization-gate.md`, and tests; no execution, dispatch, consumption write or real Harness call. Uncommitted, unmerged, not verified or accepted, and not declaring S3a/M5/Phase 2 completion; S3b–S3d remain unauthorized. Phase 1 remains DONE; Phase 2 remains IN PROGRESS.

2026-12-31 — M5-S3 S3a Runtime Authorization Gate merged as `19c28c7` (PR #180, CI 12/12) and accepted/closed after two DSH Critic rounds plus a targeted critic on the final fix; M5-S3 overall remains **PARTIAL**. S3b preconditions recorded in [ADR-0041](../docs/decisions/0041-m5-s3-runtime-enforcement.md): explicit Session–Run identity binding; approval bound to concrete Run, Execution Descriptor and actual inputs; consumption ledger must distinguish first-time absence from lost history; independent `permission-state/consumptions.jsonl` ledger accepted with consistency/persistence-order/crash-recovery semantics. S3b–S3d remain unauthorized; no execution or dispatch authorization is opened.

2026-12-31 — [ADR-0042](../docs/decisions/0042-m5-s3b-consumption-isolation.md) (M5-S3b detailed design: Session–Run identity binding, approval↔execution-object binding, consumption ledger writer + completeness anchor, crash-recovery order, fd-constrained synthetic isolation) filed as Proposed on `work/m5-s3b-consumption-isolation`; design only, Q1–Q6 pending ruling, S3b implementation not authorized.

2026-12-31 — Maintainer FeiSaMa ruled Q1–Q6 on [ADR-0042](../docs/decisions/0042-m5-s3b-consumption-isolation.md) → Accepted: Session–Run binding sidecar; `molt.approval/2` mandatory `execution_object_digest` (v1 readable, not execution-eligible, no auto-upgrade); anchor with ledger identity/known seq/tail digest against full-tail truncation, inconsistent ledger/anchor fail-closed, no auto-rebuild, threat-model boundary; consumption ledger `molt.approval-consumption/2` with `execution_object_digest`; fd-constrained fixed synthetic task handler only (not a general sandbox); pure read-only `recover_authorization(run_id)`. S3b local implementation is **IN PROGRESS** on `work/m5-s3b-consumption-isolation` (synthetic tasks only, unmerged, pending independent review). See [consumption and recovery](../docs/operations/consumption.md) and [isolation limits](../docs/operations/isolated-executor.md). M5-S3 remains PARTIAL. S3c/S3d remain unauthorized.

## Evidence index

| Document | Covers |
| --- | --- |
| [v8-repository-state.md](../docs/recovery/v8-repository-state.md) | Historical branch, PR, CI, and test snapshot at `dae1f6f` |
| [universal-integration-readiness.md](../docs/recovery/universal-integration-readiness.md) | Historical `dae1f6f` readiness assessment; current status in ADR-0031 |
| [phase-1-closure-2026-12-29.md](../docs/recovery/phase-1-closure-2026-12-29.md) | 2026-12-29 Phase 1 closure evidence index (C-1/C-3/C-4/C-5) |
| [m4-acceptance-matrix.md](../docs/recovery/m4-acceptance-matrix.md) | P2-1 R1–R16 重评（`fbf5589`），保留 PR #176 旧基线。5 项本地实现、10 项部分覆盖、1 项非声明；维护者接受重评结论，M4 暂不关闭 |
| [s3d-acceptance.md](../docs/operations/s3d-acceptance.md) | ThinkPad `6c2ad86` 矩阵 8/8，Router V5/V8 真实沙箱未验证 |
| [m5-s3-closure-2026-12-31.md](../docs/recovery/m5-s3-closure-2026-12-31.md) | M5-S3 four-slice merge evidence (S3a–S3d), V1–V8 acceptance limits, CLOSED ruling under P2-0 |
| [completion-reflection.md](../docs/research/completion-reflection.md) | External Completion & Reflection Plugin pre-research, Completion Evaluation candidates, five archived real cases (`pre-research` / `formal=false`) |
| [v7-delivery-closure.md](../docs/recovery/v7-delivery-closure.md) | Pre-merge v7 dependency graph and review criteria |
| [v7-architecture-integration-assessment.md](../docs/recovery/v7-architecture-integration-assessment.md) | Pre-merge v7 layer mapping, kernel boundary impact, F07/F08 limits |
| [implementation-documentation-audit.md](../docs/recovery/implementation-documentation-audit.md) | Contract register, contradictions, stale claims, smallest corrections |
| [architecture-understanding-register.md](../docs/recovery/architecture-understanding-register.md) | Architecture claims, vocabulary conflicts |

No row on this page is `INDEPENDENTLY_VERIFIED`. Tiers used elsewhere in this tree: `EXECUTED`, `SOURCE-READ`, `SELF-REPORTED`, `NOT-RUN`, `DIGEST-REPORTED`.

## Health warnings

- **M3 historical only.** Independent trial material/feedback is optional after ADR-0031; C-2 was removed from the Phase 1 gate on 2026-12-29. See [ADR-0031](../docs/decisions/0031-phase1-closure-2026-12-29.md).
- **Phase 0 evidence.** The current status table on this page and [docs/roadmap.md §0](../docs/roadmap.md) record the Phase 0 gate as satisfied. The acceptance ledger is maintainer-held and outside the repository, per [AGENTS.md](../AGENTS.md). Do not cite repository files as proof of Phase 0 acceptance. See [V8R-01](tasks/phase-1-backlog.md#l0-tasks).
- **CI coverage.** `full-suite` has a blocking tree run and a report-only controlled-versions step. Hosted real-harness checks may skip. The adapter wrapper has a 600-second subprocess timeout in source (raised from 180s by #102, `8188691`); occurrence and frequency at this baseline are unverified. [CI coverage](../docs/operations/ci-test-module-coverage.md) · [adapter wrapper](../tests/test_harness_conformance.py)
- **Capability rows.** No C1–C10 row may be upgraded by a test ID alone, by fixture turns, or by endpoint counts.

2026-12-31 — M5-S3b PR #182 squash-merged as `4050b4b` (CI 12/12) and formally CLOSED; M5-S3 remains PARTIAL. Maintainer authorized S3c design + minimal wiring implementation (real model calls and external side effects require separate authorization; S3d not started): only OpenCode adapter, OS-level isolation before real dispatch (sandbox_unavailable no fallback), no-model path first, persisted execution receipts, unverified recovery capabilities unavailable. [ADR-0043](../docs/decisions/0043-m5-s3c-opencode-wiring.md) filed as Proposed on `work/m5-s3c-opencode` (Q1–Q6 pending ruling).

2026-12-31 — Maintainer FeiSaMa ruled Q1–Q6 on [ADR-0043](../docs/decisions/0043-m5-s3c-opencode-wiring.md) → Accepted (Q1/Q2/Q3 with constraints): bwrap preferred backend, child-process isolation verification required, platform acceptance vs Router deployment capability recorded separately; no-model 4-step matrix must actually run OpenCode (no mock substitution; honestly mark unverified; writes only temp workspace); receipt ledger `run-state/execution-receipts.jsonl` (`molt.execution-receipt/1`) with four frozen invariants; real model calls not authorized; dual-layer denial requires separate tests; single PR four steps. S3c implementation in progress on `work/m5-s3c-opencode`.

2026-12-31 — S3c before PR #183 merged on `work/m5-s3c-opencode`. Local work includes [step 1 OS isolation and capability checks](../docs/operations/os-sandbox.md) and [step 4 receipt ledger foundations](../docs/operations/execution-receipt.md). [Steps 2–3 OpenCode wiring and controlled no-model tasks](../docs/operations/opencode-wiring.md) implemented locally in PR #183. Router preflight runs before the gate, so all four rows report `SANDBOX_UNAVAILABLE`. Only synthetic tests with mocked preflight exercise governance `DENIED` on Router. ThinkPad must recheck real governance denial and sandbox boundary rejection separately after the Critic fixes. Real model calls remain unauthorized. No S3c completion or acceptance claim.

2026-12-31 — M5-S3c PR #183 squash-merged as `0e18434` (CI 12/12) → S3c merged; M5-S3 remains PARTIAL. Maintainer FeiSaMa one-shot authorized S3d acceptance matrix V1–V8 and filed [ADR-0044](../docs/decisions/0044-m5-s3d-acceptance.md) Accepted (V8 independent receipt recomputation must not merely re-call the implementation; no real model calls / production fault injection / external side effects / frozen-contract changes / large modules).

2026-12-31 — [M5-S3d local implementation](../docs/operations/s3d-acceptance.md) IN PROGRESS on `work/m5-s3d-acceptance`, unmerged. Router verified the synthetic governance paths. V5 and V8 reported `SANDBOX_UNAVAILABLE`. ThinkPad passed the no-model matrix after the Critic fixes (`6c2ad86`: 325 passed, 0 skipped; 8/8, exit 0; evidence matrix-final.json). PR #184 and M5-S3 acceptance remain pending. M5-S3 remains PARTIAL.

2026-12-31 — M5-S3d PR #184 squash-merged as `89388cd` (CI 7/7 SUCCESS) and [M5-S3 CLOSED](../docs/recovery/m5-s3-closure-2026-12-31.md) under holder FeiSaMa's P2-0 ruling; scope ruling references [ADR-0045](../docs/decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md) directly (no separate range ADR). M5-S3 limits preserved: no real model calls, no external side effects, Router `sandbox_unavailable`, unverified recovery capabilities `unavailable`, no cross-system exactly-once. Phase 2 remains IN PROGRESS; **P2-1 M4 formal acceptance re-evaluation is NEXT**.

2026-12-31 — Long-term architecture planning refresh: [ADR-0045](../docs/decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md) Accepted (Molt manages evolution without implementing intelligent behaviour; E1–E5 evolution objects and declarative/artifact/runtime-state distinction; Agent-facing API direction; completion/reflection external pre-research; optimization participant openness). [ADR-0032](../docs/decisions/0032-m4-first-m6m7-preresearch.md) D3 amended (entry vs completion gates; original text retained). [Long-term architecture](../docs/roadmap/long-term-architecture.md) dual-execution-path condition marked superseded by ADR-0045 D7 (self-built execution endpoint is a future optional capability with no assigned stage). [Completion & Reflection pre-research](../docs/research/completion-reflection.md) added (`pre-research` / `formal=false`).

2027-01-01 — Documentation governance on `docs/governance-20270101` (baseline `main@ddf9ecc`): added [docs/README.md](../docs/README.md) unified navigation and document authority table; added [ADR-0046](../docs/decisions/0046-architecture-principles.md) as Proposed, then Accepted by FeiSaMa on 2027-01-01 (seven long-term architecture principles); reconciled current status tokens (Phase 1 DONE, Phase 2 IN PROGRESS, M5-S3 CLOSED, P2-1 M4 formal acceptance re-evaluation NEXT) and preserved historical records.
