# Phase 1 Backlog

as_of: 2026-12-13
baseline: dae1f6f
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
- Finding detail is not restated here. Evidence cells link [docs/recovery/](../../docs/recovery/).

## Condition mapping

Gate text is [long-term-architecture.md:101-107](../../docs/roadmap/long-term-architecture.md). Conditions are quoted in [readiness §Phase 1 completion conditions](../../docs/recovery/universal-integration-readiness.md#phase-1-completion-conditions-quoted).

| Condition | Gate requirement (short) | Tasks | Gaps this backlog cannot close |
| --- | --- | --- | --- |
| C-1 | Two harnesses pass a measured no-side-effect path, with versions, inputs, commands, results | V8R-12 | Native observer capability; external acceptance of a narrowed claim |
| C-2 | One non-implementer integrates from public material and leaves raw feedback | V8R-11 | Availability of a participant |
| C-3 | No modification of the integrated party's internal code | V8R-14 | — |
| C-4 | Non-Python Reader reads a committed snapshot and checks version identity | none (evidence exists; assembled in V8R-18) | — |
| C-5 | Narrow trials and fixed-input reuse do not count as universal-integration evidence | V8R-18 | — |
| Exit evidence | All five judged together, by a reviewer | V8R-18 | Reviewer availability |

C-4 is executed at `dae1f6f` ([readiness table, row 4](../../docs/recovery/universal-integration-readiness.md#condition-by-condition-evidence)); no new task is opened for it, and V8R-18 carries it into the exit table.

## L0 tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-01 | AGENTS.md dead ledger link | Replace the pointer to the non-existent ledger path with a statement that the acceptance ledger is maintainer-held, plus a link to `project-management/DASHBOARD.md`. | G6. `AGENTS.md:13` names the only status authority as a path that does not exist, so the repository's own rules point at a missing file. | P0 | TODO | S | none | `[AUTH]` Edited `AGENTS.md` paragraph only. | `rg "execution-todo" AGENTS.md` returns 0 matches; the replacement names the maintainer-held ledger and links `project-management/DASHBOARD.md`; no other file changed. | EXECUTED · `AGENTS.md:13`; `docs/execution-todo.md` absent; `long-term-architecture.md:284` | Request authorization, apply the one-paragraph edit, attach the grep output. |
| V8R-06 | Roadmap append-only status note | Append a dated note after `long-term-architecture.md:109` recording the v8 recovery baseline and pointing at the dashboard. | G6. Readers need a pointer to current evidence while gate text stays untouched. | P2 | TODO | S | none | `[AUTH/HD]` One appended dated block. | Note appears after the 2026-12-06 paragraph; `git diff` on the file shows additions only; no dated paragraph is rewritten or reflowed; the note links `DASHBOARD.md`. | SOURCE-READ · `long-term-architecture.md:109-113`; `AGENTS.md` §"路线图推进" | Get approval for an additions-only diff, then append. |
| V8R-07 | v7 PR merge-order decision | Decide the merge order for the five open v7 PRs and record that order is free because the five are independent. | G6. Five green, disjoint PRs with zero reviews are review debt, not a merge emergency. | P1 | TODO | S | none | `[AUTH/HD]` Decision note plus one review request per PR. | All five recorded as independent single commits on `dae1f6f`; a stated order or an explicit "order free"; at least one review required per PR before merge; no PR merged under this task. | DIGEST-REPORTED · [closure §Per-PR table](../../docs/recovery/v7-delivery-closure.md#per-pr-table); [repo state §Open PR inventory](../../docs/recovery/v8-repository-state.md#open-pr-inventory) | Request authorization to solicit reviews, then publish the order note. |
| V8R-08 | v7 ledger correction note | Append a correction recording that F09 code is cross-repo and that F10's "PASS" is docs-only. | G6. Keeps traceability: original text stays, the correction carries the delta. | P2 | TODO | S | none | `[AUTH]` One appended correction block in the ledger location. | Original text unchanged; the correction names both items explicitly; it is dated and links the closure analysis. | SOURCE-READ · [closure §F09 cross-repo analysis](../../docs/recovery/v7-delivery-closure.md#f09-cross-repo-analysis); [closure §F10 / F07](../../docs/recovery/v7-delivery-closure.md#f10--f07) | Confirm the ledger location with the maintainer, then append. |

## L1 evidence-reproducibility tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-02 | Close four CI gaps | One PR adding a full-suite job, reconciling the documented plain `pytest -q` entry, wiring the strict real-harness entry or recording report-only, and referencing both v7 test files. | G6. CI is curated subsets plus an indirect adapter wrapper, so a green run does not mean full regression. | P1 | TODO | M | V8R-03 (classification input) | `[AUTH/HD]` One PR; per-job blocking-vs-report-only decision recorded. Default: report-only for the 19 mixed modules until V8R-03 classifies; blocking for the 88 already-gated adapter tests. | (a) full-suite job exists with its mode recorded; (b) plain `pytest -q` exits 0 OR `CONTRIBUTING.md:45-48` is corrected — exactly one, not both; (c) the strict real-harness entry installs the toolchain or records report-only plus a skip count; (d) after merge, both v7 files are referenced, with `f08` wired alongside its sibling module; (e) no duplicate adapter job; (f) no bare blocking `pytest -q` lands before classification. | EXECUTED + SOURCE-READ · [repo state §CI reality](../../docs/recovery/v8-repository-state.md#ci-reality); `CONTRIBUTING.md:45-49`; `tests/test_harness_conformance.py:22`; `.github/workflows/ci.yml:199-205` | Obtain the blocking/report-only decision, then open one PR against `dae1f6f`. |
| V8R-03 | Test classification + skip semantics | Produce a per-file table for the 19 unreferenced modules (live / retired-v1 residue / needs-rewrite) and decide the conformance wrapper's assert→skipif change plus the `CONTRIBUTING.md:45-48` wording. | G6. Calling all 19 a gap and blanket-blocking them are both wrong: the mix differs, and retired-v1 status is set by ADR-0019. | P1 | TODO | M | none | `[AUTH/HD]` Classification table plus decision note; no code or doc edit before approval. | Table covers all 19 modules with exactly one class each; the assert→skipif decision is explicit; the `CONTRIBUTING.md:45-48` decision is explicit; each decision carries its rationale and the approval is recorded before any edit. | SOURCE-READ · [repo state §CI reality](../../docs/recovery/v8-repository-state.md#ci-reality); `docs/decisions/0019-retire-v1-compatibility.md` | Re-check the four live modules, finalize the table, then request the edit decision. |

## L1 integration tasks

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-11 | Independent participant trial | One non-implementer completes the integration using only public material and leaves raw feedback in their own words. | G2. This is the only Phase-1 condition with no substitute; kit readiness is not a trial result. | P0 | BLOCKED | L | external participant | Participant-metadata block filled by the participant plus raw feedback; the implementer does not pre-fill conclusions. | Participant did not implement the feature; only public material was used; feedback records blockers, elapsed time, and steps that needed oral explanation; the record carries source commit or artifact SHA-256 and environment; M3 becomes eligible for `DONE` only after review. | SOURCE-READ · [readiness §Independent-participant requirement](../../docs/recovery/universal-integration-readiness.md#independent-participant-requirement); [trial record](../../docs/operations/independent-trial.md) | Keep the material frozen at `9f19712` plus the erratum; when a participant is available, hand over public links only. |
| V8R-12 | Native consume/submit evidence | Obtain native consume/submit proof on both harnesses, or an accepted ADR that narrows the claim. | G1. The condition requires a measured native path; fixture turns and endpoint counts do not establish it. | P0 | BLOCKED | L | syscall-level descendant observer, or accepted narrowing ADR | Native evidence bound to adapter revision and harness version, or an accepted ADR narrowing the claim with the limitation recorded. | No C1–C10 row is upgraded without it; the chosen route records revision, version, command, and result. | SOURCE-READ · [readiness §Blockers](../../docs/recovery/universal-integration-readiness.md#blockers); [observer requirements](../../docs/operations/l3-observer-requirements.md); [harness record](../../docs/operations/harness-adapters.md) | Track observer qualification or draft the narrowing ADR; upgrade no capability row meanwhile. |
| V8R-13 | M4 binding ADR draft, no fields | Draft the binding-semantics ADR fixing Snapshot binding and reviewability of the first binding record, explicitly without fields, encoding, storage, or API. | G7. Phase 2 entry needs a written decision that binding uses a definite version, never "latest". Excluded from Phase-1 acceptance. | P1 | TODO | M | none | Draft ADR text only; no implementation, no schema change, no API surface. | Draft states binding at Run start, non-drift when the active pointer changes, and independent reviewability of the first binding record; contains no field, encoding, storage, or API decision; labelled draft, not accepted. | SOURCE-READ · M4 row and cross-phase rules in [long-term-architecture.md](../../docs/roadmap/long-term-architecture.md); [run contract draft](../../docs/research/run-contract.md) | Write the draft, then route it to contract-domain review. |
| V8R-14 | Adapter import-isolation test | Add a test asserting that code under `adapters/**` imports no molt module, opens no socket, and reads no broker state; run it in CI. | G3. The condition is a source-level claim today; no test asserts isolation or detects harness-tree modification. | P1 | TODO | S | V8R-02 (CI wiring) | One test module plus a CI hook. | Test fails on any molt import, socket use, or broker read under `adapters/**`; passes on the current tree; runs in CI. | SOURCE-READ · [readiness C-3 row](../../docs/recovery/universal-integration-readiness.md#condition-by-condition-evidence) | Write the test against the current adapter tree; land the CI hook with V8R-02 if that PR is open. |
| V8R-15 | Dependency-anomaly remediation plan | Plan a shared CLI wrapper under `conformance/`, relative imports, and removal of the dangling pyproject exclude. | G6. The anomalies make the conformance wrapper fragile and obscure which entry point CI actually exercises. | P2 | TODO | M | V8R-03 | Plan only in this stage; no code change. | Plan names each anomaly, its fix, and the ordering; states what V8R-02 would need; includes a rollback note; no code edited. | SOURCE-READ · `pyproject.toml` exclusions; `tests/test_harness_conformance.py`; `conformance/` tree | Write the plan; hold implementation for a later authorized stage. |
| V8R-18 | Phase-1 acceptance evidence table | Build the five-condition table with met/not-met per condition, evidence links, and reviewer sign-off. | G6, Phase-1 exit assembly. Exit review needs one table rather than five documents read in parallel. | P1 | TODO | M | V8R-11, V8R-12, V8R-14 | Table with five condition rows, evidence links, and a sign-off block. | All five conditions present and mapped to gate text; each row links executable or readable evidence; no row marked met on self-report; reviewer sign-off records name and date; C-1, C-2, and C-3 stay not-met until their tasks land. | SOURCE-READ · [readiness §Condition-by-condition evidence](../../docs/recovery/universal-integration-readiness.md#condition-by-condition-evidence) | Create the shell now with C-4 evidence; fill the rest as tasks close. |

## Critical path

C-1 and C-2 are the binding constraints and neither is code-bound:

1. V8R-12 (native evidence or narrowing ADR) and V8R-11 (participant) run in parallel; both are external.
2. V8R-14 closes C-3 cheaply and independently of the two above.
3. V8R-18 assembles the exit table; it cannot close before C-1, C-2, and C-3 have evidence.
4. Phase-1 exit review follows V8R-18. The review is not a task and has no owner in this backlog.

## Parallelizable

Independent of each other and of the external blockers: V8R-01, V8R-03, V8R-06, V8R-07, V8R-08, V8R-14. V8R-15 depends only on V8R-03; V8R-02 overlaps V8R-03 and V8R-15 through CI wiring, so it starts after the classification input is agreed.

## Blocked/external

| Task | Blocking dependency | Unblock condition |
| --- | --- | --- |
| V8R-11 | No non-implementer participant | A participant record in the participant's own words, from public material only |
| V8R-12 | No syscall-level descendant observer | A qualified observer, or an accepted ADR that narrows the claim with the limitation recorded |

Both blockers are external to the repository. Fixing one does not unblock the other, and neither is closed by adding code.

## Authorization-required

| Task | Write scope needing authorization |
| --- | --- |
| V8R-01 | `AGENTS.md` |
| V8R-02 | `.github/workflows/`, possibly `CONTRIBUTING.md` |
| V8R-03 | `tests/test_harness_conformance.py`, `CONTRIBUTING.md` (after the decision) |
| V8R-06 | `docs/roadmap/long-term-architecture.md` (append only) |
| V8R-07 | PR review requests and merge actions |
| V8R-08 | Ledger location held by the maintainer |
| V8R-13 | New ADR file under `docs/decisions/` |

## Human-decision-required

| Task | Decision | Default recorded in the row |
| --- | --- | --- |
| V8R-02 | Blocking vs report-only per job | Report-only for the 19 mixed modules, blocking for the 88 gated adapter tests |
| V8R-03 | Assert→skipif in the conformance wrapper; `CONTRIBUTING.md:45-48` wording | No edit before approval |
| V8R-06 | Append vs rewrite of the dated paragraph | Append only |
| V8R-07 | Merge order and review requirement | Order free; at least one review per PR |
| V8R-12 | Narrow the claim via ADR, or wait for the observer | Neither chosen; no capability row upgraded |

## Not in this backlog

Phase 2+ work and everything requiring a gate that Phase 1 exit does not unlock:

- M4 implementation (binding fields, encoding, storage, API) — draft only, V8R-13.
- M5 Session and Runtime; Run, Session, and Runtime are not implemented and nothing here implements them.
- M6/M7 evidence evaluation and the optimization engine; M8 ecosystem packaging.
- F07, F08, and F12 implementation: design-only, deferred in [future-research-backlog.md](future-research-backlog.md).
- V8R-31 … V8R-39, all deferred and unauthorized.
- Any kernel protocol change, including the expected-generation CAS question (V8R-36).
