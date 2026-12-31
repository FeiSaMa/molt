# Phase 1 Backlog

as_of: 2026-12-29
baseline: 2d4612f
scope: Work required to exit Phase 1 (Universal Integration) in the v8 recovery program: governance links, evidence reproducibility, and integration evidence.
does_not_own: Gate text — [long-term-architecture.md](../../docs/roadmap/long-term-architecture.md); current status — [docs/roadmap.md](../../docs/roadmap.md); phase index — [ROADMAP.md](../ROADMAP.md); blockers view — [DASHBOARD.md](../DASHBOARD.md); deferred research — [future-research-backlog.md](future-research-backlog.md).

## Purpose & scope

This backlog exists to make Phase 1 exit decidable. It contains only work that contributes to the Phase 1 completion conditions, to the integrity of the evidence used to judge them, or to the one cross-phase draft the brief places here.

- Status tokens (`TODO` / `DOING` / `BLOCKED` / `REVIEW` / `DONE` / `DEFERRED`) are task-level only. They never mark a phase or milestone. Phase and milestone status is owned by [docs/roadmap.md](../../docs/roadmap.md).
- **2026-12-29 收口：** 用户明确指示删除独立参与者条件 C-2 并授权收口 C-1/C-3/C-4/C-5；Phase 1 已按 ADR-0031 为 DONE。以下保留历史任务行与证据口径，V8R-11 不再作为门槛。
- Estimates are relative (S/M/L). No dates, calendars, or quotas.
- Owner goals: G1 = condition 1 (two harnesses, no-side-effect path); G2 = condition 2 (one non-implementer, raw feedback); G3 = condition 3 (no upstream modification); G4 = condition 4 (cross-language Reader); G5 = condition 5 (narrow trials do not substitute); G6 = Phase-1 exit-evidence integrity. One row (V8R-13) maps to G7 = M4 cross-phase draft, which both roadmap documents explicitly exclude from Phase-1 acceptance; it is listed here because the brief places it in this backlog, and the deviation is recorded rather than silently reclassified.
- Columns are the shared task schema: ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action. Flags `[AUTH]` and `[AUTH/HD]` in the Deliverable cell mean repository write authorization and a human decision are required before the action.
- Evidence cells open with the strongest tier reached, using the fixed vocabulary `EXECUTED` / `SOURCE-READ` / `SELF-REPORTED` / `NOT-RUN` / `DIGEST-REPORTED`. `INDEPENDENTLY_VERIFIED` appears on no row: every row rests on implementer-side or audit-side work, and no non-implementer run exists.
- The acceptance criteria below come from the 2026-12-13 recovery snapshot. Evidence and next actions reconcile them against the merged tree. [Recovery records](../../docs/recovery/) retain the original findings.

## Condition mapping

Gate text is [long-term-architecture.md §Phase 1](../../docs/roadmap/long-term-architecture.md#phase-1--universal-integration). Conditions are quoted in [readiness §Phase 1 completion conditions](../../docs/recovery/universal-integration-readiness.md#phase-1-completion-conditions-quoted).

| Condition | Gate requirement (short) | Tasks | Gaps this backlog cannot close |
| --- | --- | --- | --- |
| C-1 | Two harnesses pass a measured no-side-effect path, with versions, inputs, commands, results | V8R-12 | Closed by ADR-0031 on C1-IA diagnostic matrix 16/16 (limitations preserved) |
| C-2 | **Removed from Phase 1 on 2026-12-29** | V8R-11 (withdrawn) | None; optional product feedback only |
| C-3 | No modification of the integrated party's internal code | V8R-14 | Closed: 5 passed on 2026-12-29 |
| C-4 | Non-Python Reader reads a committed snapshot and checks version identity | none (evidence exists; assembled in V8R-18) | Closed: 6 passed on 2026-12-29 |
| C-5 | Narrow trials and fixed-input reuse do not count as universal-integration evidence | V8R-18 | Rule applied and recorded |
| Exit evidence | The four remaining conditions judged together | V8R-18 | Closed by ADR-0031 (maintainer decision 2026-12-29) |

C-4 is executed at `dae1f6f` ([readiness table, row 4](../../docs/recovery/universal-integration-readiness.md#condition-by-condition-evidence)); no new task is opened for it, and V8R-18 carries it into the exit table.

## L0 tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-01 | AGENTS.md dead ledger link | Replace the pointer to the non-existent ledger path with a statement that the acceptance ledger is maintainer-held, plus a link to `project-management/DASHBOARD.md`. | G6. Keep the maintainer-held ledger reference and the public evidence pointer clear. | P0 | DONE | S | none | `[AUTH]` Edited `AGENTS.md` paragraph only. | `rg "execution-todo" AGENTS.md` returns 0 matches; the replacement names the maintainer-held ledger and links `project-management/DASHBOARD.md`; no other file changed. | SOURCE-READ · #103 (`c297cd7`) replaces the dead `docs/execution-todo.md` path in `AGENTS.md` with maintainer-held ledger wording and a link to `project-management/DASHBOARD.md`; `rg "execution-todo" AGENTS.md` returns 0 matches; only `AGENTS.md` changed. | Closed by #103 (`c297cd7`). |
| V8R-06 | Roadmap append-only status note | Append a dated note after `long-term-architecture.md:109` recording the v8 recovery baseline and pointing at the dashboard. | G6. Readers need a pointer to current evidence while gate text stays untouched. | P2 | DONE | S | none | `[AUTH/HD]` One appended dated block. | Note appears after the 2026-12-06 paragraph; `git diff` on the file shows additions only; no dated paragraph is rewritten or reflowed; the note links `DASHBOARD.md`. | SOURCE-READ · #105 (`62f6b60`) appends a dated 2026-12-20 status note after the 2026-12-07 paragraphs in `docs/roadmap/long-term-architecture.md` (v8 baseline `dae1f6f`, DASHBOARD link); diff is insert-only (+3 -0); no dated paragraph rewritten. | Closed by #105 (`62f6b60`). |
| V8R-07 | v7 PR merge-order decision | Decide the merge order for the five open v7 PRs and record that order is free because the five are independent. | G6. Record review provenance and the dependency basis for the five v7 merges. | P1 | DONE | S | none | `[AUTH/HD]` Decision note plus one review request per PR. | All five recorded as independent single commits on `dae1f6f`; a stated order or an explicit "order free"; at least one review required per PR before merge; no PR merged under this task. | SOURCE-READ · [v7 merge-order decision note](../../docs/recovery/v8r-07-v7-merge-order-decision.md) records order free, actual merge sequence #91→#90→#89→#88→#92, per-PR independent critic reviews (R1/R2 → RER1/RER2 APPROVE) from repository-external evidence, and GitHub reviews=0 disposition; no PR merged under this task. | Closed 2026-12-20 by decision record. |
| V8R-08 | v7 ledger correction note | Append a correction recording that F09 code is cross-repo and that F10's "PASS" is docs-only. | G6. Keeps traceability: original text stays, the correction carries the delta. | P2 | DONE | S | none | `[AUTH]` One appended correction block in the ledger location. | Original text unchanged; the correction names both items explicitly; it is dated and links the closure analysis. | SOURCE-READ · #107 (`aecb8ae`) appends a dated 2026-12-20 addendum to `docs/research/v7-run-ledger.md` naming F09 as cross-repo (`feisama-base@5221491`) and F10 PASS as docs-only prep, with link to the closure analysis; original text unchanged (+6 -0). | Closed by #107 (`aecb8ae`). |

## L1 evidence-reproducibility tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-02 | Close four CI gaps | One PR adding a full-suite job, reconciling the documented plain `pytest -q` entry, wiring the strict real-harness entry or recording report-only, and referencing both v7 test files. | G6. Record the coverage and enforcement mode of the Python regression entry points. | P1 | DONE | M | V8R-03 (classification input) | `[AUTH/HD]` One PR; per-job blocking-vs-report-only decision recorded. Default: report-only for the 19 mixed modules until V8R-03 classifies; blocking for the 88 already-gated adapter tests. | (a) full-suite job exists with its mode recorded; (b) plain `pytest -q` exits 0 OR `CONTRIBUTING.md:45-48` is corrected — exactly one, not both; (c) the strict real-harness entry installs the toolchain or records report-only plus a skip count; (d) after merge, both v7 files are referenced, with `f08` wired alongside its sibling module; (e) no duplicate adapter job; (f) no bare blocking `pytest -q` lands before classification. | SOURCE-READ + EXECUTED · #94 (`ece5f32`) adds blocking `full-suite` with classification and report-only controlled-versions; #95 (`cd2598b`) adds static-check step; 2026-12-20 [V8R-02 closure record](../../docs/operations/ci-test-module-coverage.md#v8r-02-ci-缺口收口记录2026-12-20) records per-job modes, plain `pytest -q` exit 0 (`913 passed, 349 skipped`), strict entry report-only (7 skips in run `50598070072`), F08 explicit wiring in `audit`, no duplicate adapter job. | Closed 2026-12-20; F08 test now referenced in the `audit` job pytest list (#111). |
| V8R-03 | Test classification + skip semantics | Produce a per-file table for the 19 unreferenced modules (live / retired-v1 residue / needs-rewrite) and decide the conformance wrapper's assert→skipif change plus the `CONTRIBUTING.md:45-48` wording. | G6. Calling all 19 a gap and blanket-blocking them are both wrong: the mix differs, and retired-v1 status is set by ADR-0019. | P1 | DONE | M | none | `[AUTH/HD]` Classification table plus decision note; no code or doc edit before approval. | Table covers all 19 modules with exactly one class each; the assert→skipif decision is explicit; the `CONTRIBUTING.md:45-48` decision is explicit; each decision carries its rationale and the approval is recorded before any edit. | SOURCE-READ · #94 (`ece5f32`) classification table remains; 2026-12-20 [V8R-03 decision note](../../docs/operations/ci-test-module-coverage.md#v8r-03-分类映射与跳过语义决策2026-12-20) maps all 19 modules to the requested classes (13 live, 4 retired-v1-residue, 2 needs-rewrite) and records explicit decisions on assert→skip and CONTRIBUTING wording with rationale and approval provenance. | Closed 2026-12-20; no code or CONTRIBUTING edit in this task. |

## L1 integration tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-11 | Independent participant trial (removed from Phase 1) | Optional product trial record; no longer a Phase 1 condition after 2026-12-29 owner decision. | G2 removed from Phase 1 gate. | P0 | REMOVED | L | none | Historical record only. | No longer required for Phase 1. | [ADR-0031](../../docs/decisions/0031-phase1-closure-2026-12-29.md). | Do not block Phase 1 on a participant; collect feedback optionally. |
| V8R-12 | Native consume/submit evidence | Closed under ADR-0031: C-1 accepted on OpenCode 2.6.7 + Codex 0.179.0 C1-IA diagnostic matrix 16/16 (R/E2/W/E3/E1/LK/U1/U2). | G1 closed for Phase 1 by owner decision; native observer/native capability rows remain unverified. | P0 | DONE | L | none | ADR-0031 + closure evidence index. | Phase 1 C-1 accepted with limitations preserved; no native C1–C10 upgrade. | [ADR-0031](../../docs/decisions/0031-phase1-closure-2026-12-29.md) · [closure evidence](../../docs/recovery/phase-1-closure-2026-12-29.md). | Preserve limitations; do not claim native support. |
| V8R-13 | M4 binding ADR, semantic decision only | Record the binding semantics for a definite Snapshot, non-drift, and reviewability of the initial binding fact, explicitly without fields, encoding, storage, or API. | G7. Phase 2 entry needs a written decision that binding uses a definite version, never "latest". Excluded from Phase-1 acceptance. | P1 | DONE | M | none | Accepted ADR text only; no implementation, no schema change, no API surface. | Accepted ADR states binding at Run start, non-drift when the active pointer changes, and independent reviewability of the initial binding fact; contains no field, encoding, storage, or API decision. | SOURCE-READ · #97 (`4d4293f`) changes only [ADR-0029](../../docs/decisions/0029-run-snapshot-binding.md). D1–D4 record binding a committed Snapshot at Run start, non-drift, independent reviewability of the initial binding fact, and deferral of fields, encoding, storage and API. The ADR was accepted 2026-12-19. | Run binding remains unimplemented; M4 decides fields, encoding, storage, and API. |
| V8R-14 | Adapter import-isolation test | Add a test asserting that code under `adapters/**` imports no molt module, opens no socket, and reads no broker state; run it in CI. | G3. Record the adapter's public CLI boundary as one source of C-3 evidence. | P1 | DONE | S | V8R-02 (CI wiring) | One test module plus a CI hook. | Test fails on any molt import, socket use, or broker read under `adapters/**`; passes on the current tree; runs in CI. | SOURCE-READ + EXECUTED · #95 (`cd2598b`) adds `tests/test_adapter_import_isolation.py` and the blocking anti-skip step; 2026-12-20 resolution of the all-socket criterion and current-tree run (`5 passed in 0.31s`) recorded in [CI coverage](../../docs/operations/ci-test-module-coverage.md#v8r-14-all-socket-判据裁决与当前树结果2026-12-20). | Closed 2026-12-20 with the documented L3 loopback allowlist resolution; static-check limitations recorded. |
| V8R-15 | Dependency-anomaly remediation plan | Plan a shared CLI wrapper under `conformance/`, relative imports, and removal of the dangling pyproject exclude. | G6. The anomalies make the conformance wrapper fragile and obscure which entry point CI actually exercises. | P2 | DONE | M | V8R-03 | Plan only in this stage; no code change. | Plan names each anomaly, its fix, and the ordering; states what V8R-02 would need; includes a rollback note; no code edited. | SOURCE-READ · [V8R-15 plan](../../docs/research/v8r15-dependency-anomaly-remediation-plan.md) merged in #99 (`1f5e2ca`); names each anomaly, ordering, V8R-02 CI connection, rollback and verification criteria; no code edited. Implementation merged in #113 (`aa486ba`): root `conformance/` CLI wrapper (`python -m conformance`), explicit package imports, dangling `/molt/adapters` exclude removed; non-kernel full suite 917 passed / 349 skipped. | Closed: plan #99 + implementation #113 (`aa486ba`). |
| V8R-18 | Phase-1 acceptance evidence table | Closed: four remaining conditions (C-1/C-3/C-4/C-5) recorded with ADR-0031 maintainer sign-off; C-2 removed. | G6, Phase-1 exit assembly. | P1 | DONE | M | V8R-12, V8R-14 | [phase-1-acceptance-evidence-table.md](../../docs/recovery/phase-1-acceptance-evidence-table.md). | All remaining conditions present; evidence links present; maintainer sign-off recorded. | EXECUTED 2026-12-29 C-3 5 passed / C-4 6 passed; C-1 16/16 diagnostic matrix accepted; [closure evidence](../../docs/recovery/phase-1-closure-2026-12-29.md). | Closed; Phase 1 DONE under ADR-0031. |

## Critical path

Phase 1 exit is closed as of 2026-12-29 under [ADR-0031](../../docs/decisions/0031-phase1-closure-2026-12-29.md):

1. C-2 independent participant removed from the Phase 1 gate by owner decision.
2. C-1 accepted on the two-harness C1-IA diagnostic matrix (16/16 PASS) with diagnostic/native limitations preserved.
3. C-3 and C-4 executed (5 passed and 6 passed); C-5 rule applied; V8R-18 closed with maintainer sign-off.

## Parallelizable

Independent of each other and of the external blockers: V8R-01, V8R-03, V8R-06, V8R-07, V8R-08, V8R-14. V8R-15 depends only on V8R-03; V8R-02 overlaps V8R-03 and V8R-15 through CI wiring, so it starts after the classification input is agreed.

## Blocked/external

No remaining Phase 1 blocker under ADR-0031. V8R-11 was withdrawn with C-2; V8R-12 was closed by the owner decision on the existing diagnostic matrix. Native C1–C10 capability rows, B7, and system-call observer work remain outside this Phase 1 closure and require separate decisions.

## Authorization-required

| Task | Write scope needing authorization |
| --- | --- |
| V8R-01 | `AGENTS.md` |
| V8R-02 | `.github/workflows/`, possibly `CONTRIBUTING.md` |
| V8R-03 | `tests/test_harness_conformance.py`, `CONTRIBUTING.md` (after the decision) |
| V8R-06 | `docs/roadmap/long-term-architecture.md` (append only) |
| V8R-07 | PR review requests and merge actions |
| V8R-08 | Ledger location held by the maintainer |

## Human-decision-required

| Task | Decision | Default recorded in the row |
| --- | --- | --- |
| V8R-02 | Blocking vs report-only per job | Report-only for the 19 mixed modules, blocking for the 88 gated adapter tests |
| V8R-03 | Assert→skipif in the conformance wrapper; `CONTRIBUTING.md:45-48` wording | No edit before approval |
| V8R-06 | Append vs rewrite of the dated paragraph | Append only |
| V8R-07 | Merge order and review requirement | Order free; at least one review per PR |
| V8R-12 | Native consume/submit evidence | Closed under ADR-0031: C-1 accepted on OpenCode 2.6.7 + Codex 0.179.0 C1-IA diagnostic matrix 16/16 (R/E2/W/E3/E1/LK/U1/U2). | G1 closed for Phase 1 by owner decision; native observer/native capability rows remain unverified. | P0 | DONE | L | none | ADR-0031 + closure evidence index. | Phase 1 C-1 accepted with limitations preserved; no native C1–C10 upgrade. | [ADR-0031](../../docs/decisions/0031-phase1-closure-2026-12-29.md) · [closure evidence](../../docs/recovery/phase-1-closure-2026-12-29.md). | Preserve limitations; do not claim native support. |

## Not in this backlog

Phase 2+ work and everything requiring a gate that Phase 1 exit does not unlock:

- M4 implementation (binding fields, encoding, storage, API) — binding semantics accepted in ADR-0029 (2026-12-19); implementation and M4 representation decisions remain open.
- M5 Session and Runtime; Run, Session, and Runtime are not implemented and nothing here implements them.
- M6/M7 evidence evaluation and the optimization engine; M8 ecosystem packaging.
- F07, F08, and F12 implementation: design-only, deferred in [future-research-backlog.md](future-research-backlog.md).
- V8R-31 … V8R-39, all deferred and unauthorized.
- Any kernel protocol change, including the expected-generation CAS question (V8R-36).
