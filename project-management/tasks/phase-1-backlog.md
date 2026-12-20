# Phase 1 Backlog

as_of: 2026-12-19
baseline: bff5eb6
scope: Work required to exit Phase 1 (Universal Integration) in the v8 recovery program: governance links, evidence reproducibility, and integration evidence.
does_not_own: Gate text — [long-term-architecture.md](../../docs/roadmap/long-term-architecture.md); current status — [docs/roadmap.md](../../docs/roadmap.md); phase index — [ROADMAP.md](../ROADMAP.md); blockers view — [DASHBOARD.md](../DASHBOARD.md); deferred research — [future-research-backlog.md](future-research-backlog.md).

## Purpose & scope

This backlog exists to make Phase 1 exit decidable. It contains only work that contributes to the Phase 1 completion conditions, to the integrity of the evidence used to judge them, or to the one cross-phase draft the brief places here.

- Status tokens (`TODO` / `DOING` / `BLOCKED` / `REVIEW` / `DONE` / `DEFERRED`) are task-level only. They never mark a phase or milestone. Phase and milestone status is owned by [docs/roadmap.md](../../docs/roadmap.md).
- Nothing in this file can mark M3 `DONE` or Phase 1 complete. M3 becomes eligible only after a non-implementer trial record exists and passes review; Phase 1 exit is a separate review against the five gate conditions.
- Estimates are relative (S/M/L). No dates, calendars, or quotas.
- Owner goals: G1 = condition 1 (two harnesses, no-side-effect path); G2 = condition 2 (one non-implementer, raw feedback); G3 = condition 3 (no upstream modification); G4 = condition 4 (cross-language Reader); G5 = condition 5 (narrow trials do not substitute); G6 = Phase-1 exit-evidence integrity. One row (V8R-13) maps to G7 = M4 cross-phase draft, which both roadmap documents explicitly exclude from Phase-1 acceptance; it is listed here because the brief places it in this backlog, and the deviation is recorded rather than silently reclassified.
- Columns are the shared task schema: ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action. Flags `[AUTH]` and `[AUTH/HD]` in the Deliverable cell mean repository write authorization and a human decision are required before the action.
- Evidence cells open with the strongest tier reached, using the fixed vocabulary `EXECUTED` / `SOURCE-READ` / `SELF-REPORTED` / `NOT-RUN` / `DIGEST-REPORTED`. `INDEPENDENTLY_VERIFIED` appears on no row: every row rests on implementer-side or audit-side work, and no non-implementer run exists.
- The acceptance criteria below come from the 2026-12-13 recovery snapshot. Evidence and next actions reconcile them against the merged tree. [Recovery records](../../docs/recovery/) retain the original findings.

## Condition mapping

Gate text is [long-term-architecture.md:101-107](../../docs/roadmap/long-term-architecture.md). Conditions are quoted in [readiness §Phase 1 completion conditions](../../docs/recovery/universal-integration-readiness.md#phase-1-completion-conditions-quoted).

| Condition | Gate requirement (short) | Tasks | Gaps this backlog cannot close |
| --- | --- | --- | --- |
| C-1 | Two harnesses pass a measured no-side-effect path, with versions, inputs, commands, results | V8R-12 | Native observer capability; qualified native evidence (B2 ruling: narrowing does not satisfy C-1) |
| C-2 | One non-implementer integrates from public material and leaves raw feedback | V8R-11 | Availability of a participant |
| C-3 | No modification of the integrated party's internal code | V8R-14 | — |
| C-4 | Non-Python Reader reads a committed snapshot and checks version identity | none (evidence exists; assembled in V8R-18) | — |
| C-5 | Narrow trials and fixed-input reuse do not count as universal-integration evidence | V8R-18 | — |
| Exit evidence | All five judged together, by a reviewer | V8R-18 | Reviewer availability |

C-4 is executed at `dae1f6f` ([readiness table, row 4](../../docs/recovery/universal-integration-readiness.md#condition-by-condition-evidence)); no new task is opened for it, and V8R-18 carries it into the exit table.

## L0 tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-01 | AGENTS.md dead ledger link | Replace the pointer to the non-existent ledger path with a statement that the acceptance ledger is maintainer-held, plus a link to `project-management/DASHBOARD.md`. | G6. Keep the maintainer-held ledger reference and the public evidence pointer clear. | P0 | TODO | S | none | `[AUTH]` Edited `AGENTS.md` paragraph only. | `rg "execution-todo" AGENTS.md` returns 0 matches; the replacement names the maintainer-held ledger and links `project-management/DASHBOARD.md`; no other file changed. | SOURCE-READ · #94 (`ece5f32`) removed the dead Markdown link and identifies a maintainer-held ledger. `AGENTS.md:13` retains the literal path, has no Dashboard link, and #94 changed other files. | Ask the maintainer to resolve the remaining pointer and edit-scope criteria before closing. |
| V8R-06 | Roadmap append-only status note | Append a dated note after `long-term-architecture.md:109` recording the v8 recovery baseline and pointing at the dashboard. | G6. Readers need a pointer to current evidence while gate text stays untouched. | P2 | TODO | S | none | `[AUTH/HD]` One appended dated block. | Note appears after the 2026-12-06 paragraph; `git diff` on the file shows additions only; no dated paragraph is rewritten or reflowed; the note links `DASHBOARD.md`. | SOURCE-READ · [long-term architecture](../../docs/roadmap/long-term-architecture.md#phase-1--universal-integration) records the 2026-12-07 update after the 2026-12-06 entry. No dated v8 Dashboard note was added in #88–#97. | Leave the historical paragraphs in place and defer the append-only proposal to a separately authorized roadmap change. |
| V8R-07 | v7 PR merge-order decision | Decide the merge order for the five open v7 PRs and record that order is free because the five are independent. | G6. Record review provenance and the dependency basis for the five v7 merges. | P1 | TODO | S | none | `[AUTH/HD]` Decision note plus one review request per PR. | All five recorded as independent single commits on `dae1f6f`; a stated order or an explicit "order free"; at least one review required per PR before merge; no PR merged under this task. | SOURCE-READ · [historical dependency analysis](../../docs/recovery/v7-delivery-closure.md#dependency-graph) and merged sequence #91 `c07cf80` → #90 `6ddda10` → #89 `c342f96` → #88 `a8c4416` → #92 `bff5eb6`. #89 records review findings and #91 names a review fix. Local records do not establish a named non-author approval for each PR or the prescribed order decision and requests. | Record the per-PR non-author review references and disposition of the order decision when maintainer records are available. The five merges are already complete. |
| V8R-08 | v7 ledger correction note | Append a correction recording that F09 code is cross-repo and that F10's "PASS" is docs-only. | G6. Keeps traceability: original text stays, the correction carries the delta. | P2 | TODO | S | none | `[AUTH]` One appended correction block in the ledger location. | Original text unchanged; the correction names both items explicitly; it is dated and links the closure analysis. | SOURCE-READ · #89 (`c342f96`) preserves the originals and adds a dated [erratum](../../docs/research/v7-run-ledger.md#erratum--2026-12-18) identifying external F09 code and F10 as docs prep. The erratum has no link to the [closure analysis](../../docs/recovery/v7-delivery-closure.md). #92 (`bff5eb6`) keeps F10 docs-only and omits the prep test referenced in the ledger snapshot. | Add the closure-analysis reference in an authorized dated ledger addendum. |

## L1 evidence-reproducibility tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-02 | Close four CI gaps | One PR adding a full-suite job, reconciling the documented plain `pytest -q` entry, wiring the strict real-harness entry or recording report-only, and referencing both v7 test files. | G6. Record the coverage and enforcement mode of the Python regression entry points. | P1 | TODO | M | V8R-03 (classification input) | `[AUTH/HD]` One PR; per-job blocking-vs-report-only decision recorded. Default: report-only for the 19 mixed modules until V8R-03 classifies; blocking for the 88 already-gated adapter tests. | (a) full-suite job exists with its mode recorded; (b) plain `pytest -q` exits 0 OR `CONTRIBUTING.md:45-48` is corrected — exactly one, not both; (c) the strict real-harness entry installs the toolchain or records report-only plus a skip count; (d) after merge, both v7 files are referenced, with `f08` wired alongside its sibling module; (e) no duplicate adapter job; (f) no bare blocking `pytest -q` lands before classification. | SOURCE-READ · #94 (`ece5f32`) adds blocking whole-tree CI and the classification table in the same change. Controlled versions run report-only. The adapter wrapper has no separate job. #95 (`cd2598b`) adds a separate static-check step. The unset-kernel assertion became a skip; `CONTRIBUTING.md` is unchanged and the plain full-suite exit was not rerun here. CI runs real-harness tests in per-case skip mode, without strict toolchain setup or a dedicated report-only skip count. #91 (`c07cf80`) puts the F08 test and helper in the tree; #92 (`bff5eb6`) omits the F07 prep test. See [CI coverage](../../docs/operations/ci-test-module-coverage.md). | Record a plain-run exit on this source; decide the strict harness entry or counted report-only mode and record an explicit disposition for the removed F07 test and F08 wiring. |
| V8R-03 | Test classification + skip semantics | Produce a per-file table for the 19 unreferenced modules (live / retired-v1 residue / needs-rewrite) and decide the conformance wrapper's assert→skipif change plus the `CONTRIBUTING.md:45-48` wording. | G6. Calling all 19 a gap and blanket-blocking them are both wrong: the mix differs, and retired-v1 status is set by ADR-0019. | P1 | TODO | M | none | `[AUTH/HD]` Classification table plus decision note; no code or doc edit before approval. | Table covers all 19 modules with exactly one class each; the assert→skipif decision is explicit; the `CONTRIBUTING.md:45-48` decision is explicit; each decision carries its rationale and the approval is recorded before any edit. | SOURCE-READ · #94 (`ece5f32`) provides the [19-module table and rationale](../../docs/operations/ci-test-module-coverage.md#此前未被引用的-19-个模块) with a different taxonomy and replaces the unset-kernel assert with a runtime skip. A distinct CONTRIBUTING wording decision and pre-edit approval for both decisions were not located. | Confirm the mapping to the requested classes and record both decisions, their rationale, and approval provenance. |

## L1 integration tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-11 | Independent participant trial | One non-implementer completes the integration using only public material and leaves raw feedback in their own words. | G2. This is the only Phase-1 condition with no substitute; kit readiness is not a trial result. | P0 | BLOCKED | L | external participant | Participant-metadata block filled by the participant plus raw feedback; the implementer does not pre-fill conclusions. | Participant did not implement the feature; only public material was used; feedback records blockers, elapsed time, and steps that needed oral explanation; the record carries source commit or artifact SHA-256 and environment; M3 becomes eligible for `DONE` only after review. | SOURCE-READ · [trial record](../../docs/operations/independent-trial.md) still has empty participant and feedback fields; #88–#97 add no trial record. | When a non-implementer is available, share only the public `9f19712` trial material and receiver erratum, then collect their raw record for review. |
| V8R-12 | Native consume/submit evidence | Obtain qualified native consume/submit proof on both harnesses, or equivalent native evidence that satisfies C-1. | G1. The condition requires a measured native path; fixture turns and endpoint counts do not establish it. | P0 | BLOCKED | L | qualified syscall-level descendant observer, or equivalent native evidence (B2 ruling: narrowing does not satisfy C-1) | Qualified native evidence bound to adapter revision and harness version, sufficient to satisfy C-1. | No C1–C10 row is upgraded without it; the chosen route records revision, version, command, and result. | SOURCE-READ · #96 (`eda6e73`) adds [ADR-0028](../../docs/decisions/0028-c1-native-evidence-scope.md) and its [memo](../../docs/operations/c1-native-evidence-memo.md). ADR-0028 records the 2026-12-19 B2 ruling: C-1 remains unmet, narrowing is not a basis for satisfaction, and no observer probing is authorized; no qualified native evidence is recorded. Observer prototype M1–M4 merged (#100, `177830b`); M5/req6 offline assessment (strict trusted-probe standard) found both current harnesses STOP-NO-AUDITABLE-EDGE (maintainer chose strict route A on 2026-12-20), so no qualification path was established and req6 stays BLOCKED. | C-1 remains unmet and C1–C10 unchanged. Advance only with separate authorization for route A qualification/evidence work, or equivalent native evidence; observer probing is not authorized by the B2 ruling. Recorded 2026-12-20: M5/req6 STOP under strict standard; C-1 unchanged until separately authorized route A work yields a qualified observer or equivalent native evidence. |
| V8R-13 | M4 binding ADR, semantic decision only | Record the binding semantics for a definite Snapshot, non-drift, and reviewability of the initial binding fact, explicitly without fields, encoding, storage, or API. | G7. Phase 2 entry needs a written decision that binding uses a definite version, never "latest". Excluded from Phase-1 acceptance. | P1 | DONE | M | none | Accepted ADR text only; no implementation, no schema change, no API surface. | Accepted ADR states binding at Run start, non-drift when the active pointer changes, and independent reviewability of the initial binding fact; contains no field, encoding, storage, or API decision. | SOURCE-READ · #97 (`4d4293f`) changes only [ADR-0029](../../docs/decisions/0029-run-snapshot-binding.md). D1–D4 record binding a committed Snapshot at Run start, non-drift, independent reviewability of the initial binding fact, and deferral of fields, encoding, storage and API. The ADR was accepted 2026-12-19. | Run binding remains unimplemented; M4 decides fields, encoding, storage, and API. |
| V8R-14 | Adapter import-isolation test | Add a test asserting that code under `adapters/**` imports no molt module, opens no socket, and reads no broker state; run it in CI. | G3. Record the adapter's public CLI boundary as one source of C-3 evidence. | P1 | TODO | S | V8R-02 (CI wiring) | One test module plus a CI hook. | Test fails on any molt import, socket use, or broker read under `adapters/**`; passes on the current tree; runs in CI. | SOURCE-READ · #95 (`cd2598b`) adds `tests/test_adapter_import_isolation.py` and a [blocking anti-skip step](../../docs/operations/ci-test-module-coverage.md#防静默跳过两条阻塞门禁--一条-report-only-步骤). The AST checks cover statically detectable imports and broker-state references and explicitly allow network use in named L3 files. The all-socket criterion is unmet; no current-tree or hosted execution result was verified here. | Resolve the all-socket criterion against the documented L3 loopback allowance and record a result tied to the current tree and CI step. |
| V8R-15 | Dependency-anomaly remediation plan | Plan a shared CLI wrapper under `conformance/`, relative imports, and removal of the dangling pyproject exclude. | G6. The anomalies make the conformance wrapper fragile and obscure which entry point CI actually exercises. | P2 | DONE | M | V8R-03 | Plan only in this stage; no code change. | Plan names each anomaly, its fix, and the ordering; states what V8R-02 would need; includes a rollback note; no code edited. | SOURCE-READ · [V8R-15 plan](../../docs/research/v8r15-dependency-anomaly-remediation-plan.md) merged in #99 (`1f5e2ca`); names each anomaly, ordering, V8R-02 CI connection, rollback and verification criteria; no code edited. | Plan delivered; implementation of the remediation remains held for a separately authorized stage. |
| V8R-18 | Phase-1 acceptance evidence table | Build the five-condition table with met/not-met per condition, evidence links, and reviewer sign-off. | G6, Phase-1 exit assembly. Exit review needs one table rather than five documents read in parallel. | P1 | DOING | M | V8R-11, V8R-12, V8R-14 | Table with five condition rows, evidence links, and a sign-off block. | All five conditions present and mapped to gate text; each row links executable or readable evidence; no row marked met on self-report; reviewer sign-off records name and date; C-1, C-2, and C-3 stay not-met until their tasks land. | SOURCE-READ · [Phase-1 acceptance evidence table](../../docs/recovery/phase-1-acceptance-evidence-table.md) merged in #99 (`1f5e2ca`); five conditions mapped to gate lines; C-1/C-2 not met, C-3/C-4 evidence present with reviewer sign-off pending, C-5 rule recorded; sign-off block empty. | Fill rows as C-1/C-2/C-3 close and route to an independent reviewer for name/date sign-off; table does not change roadmap status tokens. |

## Critical path

C-1 and C-2 are the binding constraints and neither is code-bound:

1. V8R-12 (native evidence; advance only with separate authorization) and V8R-11 (participant) are independent external dependencies.
2. V8R-14 supplies a static adapter boundary check. C-3 also needs evidence about the integrated party’s source tree.
3. V8R-18 assembles the exit table; it cannot close before C-1, C-2, and C-3 have evidence.
4. Phase-1 exit review follows V8R-18. The review is not a task and has no owner in this backlog.

## Parallelizable

Independent of each other and of the external blockers: V8R-01, V8R-03, V8R-06, V8R-07, V8R-08, V8R-14. V8R-15 depends only on V8R-03; V8R-02 overlaps V8R-03 and V8R-15 through CI wiring, so it starts after the classification input is agreed.

## Blocked/external

| Task | Blocking dependency | Unblock condition |
| --- | --- | --- |
| V8R-11 | No non-implementer participant | A participant record in the participant's own words, from public material only |
| V8R-12 | C-1 unmet under ADR-0028 B2 (2026-12-19); no observer-probing authorization | Separately authorized route A work resulting in a qualified observer, or equivalent native evidence; C-1 remains unmet until then |

The participant record remains a separate dependency; the ADR-0028 B2 ruling is recorded, while qualified native evidence is still outstanding.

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
| V8R-12 | No pending decision: B2 adopted on 2026-12-19 | C-1 remains unmet; no observer probing authorized |

## Not in this backlog

Phase 2+ work and everything requiring a gate that Phase 1 exit does not unlock:

- M4 implementation (binding fields, encoding, storage, API) — binding semantics accepted in ADR-0029 (2026-12-19); implementation and M4 representation decisions remain open.
- M5 Session and Runtime; Run, Session, and Runtime are not implemented and nothing here implements them.
- M6/M7 evidence evaluation and the optimization engine; M8 ecosystem packaging.
- F07, F08, and F12 implementation: design-only, deferred in [future-research-backlog.md](future-research-backlog.md).
- V8R-31 … V8R-39, all deferred and unauthorized.
- Any kernel protocol change, including the expected-generation CAS question (V8R-36).
