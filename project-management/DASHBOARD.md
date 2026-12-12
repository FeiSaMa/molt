# Dashboard

as_of: 2026-12-13
baseline: dae1f6f
scope: One-screen operational view: current phase pointer, top blockers, in-flight work, and where evidence lives.
does_not_own: Gate definitions — [long-term-architecture.md](../docs/roadmap/long-term-architecture.md); current status — [docs/roadmap.md](../docs/roadmap.md); task detail — [phase-1 backlog](tasks/phase-1-backlog.md), [future research backlog](tasks/future-research-backlog.md); phase/milestone index — [ROADMAP.md](ROADMAP.md).

## Current phase & as-of

Phase and status are read from [docs/roadmap.md §0](../docs/roadmap.md); phase gates from [long-term-architecture.md](../docs/roadmap/long-term-architecture.md). This page carries no status token of its own.

| Field | Value | verified_at |
| --- | --- | --- |
| Status source | [docs/roadmap.md](../docs/roadmap.md) | 2026-12-13 |
| Gate source | [long-term-architecture.md](../docs/roadmap/long-term-architecture.md#phase-1--universal-integration) | 2026-12-13 |
| Phase-1 exit work | [phase-1 backlog](tasks/phase-1-backlog.md) | 2026-12-13 |

## Top blockers

| # | Blocker | Evidence | Task | verified_at |
| --- | --- | --- | --- | --- |
| 1 | No independent participant; trial material exists, feedback fields empty | [readiness §Blockers](../docs/recovery/universal-integration-readiness.md#blockers) · [trial record](../docs/operations/independent-trial.md) | [V8R-11](tasks/phase-1-backlog.md#l1-integration-tasks) | 2026-12-13 |
| 2 | No syscall-level descendant observer; native L3 blocked, C1–C10 unverified | [observer requirements](../docs/operations/l3-observer-requirements.md) · [adapter record](../docs/operations/harness-adapters.md) | [V8R-12](tasks/phase-1-backlog.md#l1-integration-tasks) | 2026-12-13 |
| 3 | Phase 0 acceptance record is absent from the repo; the cited ledger path does not exist | `AGENTS.md:13` · [long-term-architecture.md:284](../docs/roadmap/long-term-architecture.md) | [V8R-01](tasks/phase-1-backlog.md#l0-tasks) | 2026-12-13 |
| 4 | CI has no full-suite job; plain `pytest -q` exits non-zero; strict real-harness entry never runs | [repository state §CI reality](../docs/recovery/v8-repository-state.md#ci-reality) | [V8R-02](tasks/phase-1-backlog.md#l1-evidence-reproducibility-tasks) · [V8R-03](tasks/phase-1-backlog.md#l1-evidence-reproducibility-tasks) | 2026-12-13 |
| 5 | Five v7 PRs are disjoint and green but carry zero reviews | [closure §Per-PR table](../docs/recovery/v7-delivery-closure.md#per-pr-table) | [V8R-07](tasks/phase-1-backlog.md#l0-tasks) | 2026-12-13 |

## In-flight

Task IDs only; status and acceptance criteria live in the task rows.

verified_at: 2026-12-13

- [V8R-01](tasks/phase-1-backlog.md#l0-tasks) · [V8R-06](tasks/phase-1-backlog.md#l0-tasks) · [V8R-07](tasks/phase-1-backlog.md#l0-tasks) · [V8R-08](tasks/phase-1-backlog.md#l0-tasks)
- [V8R-02](tasks/phase-1-backlog.md#l1-evidence-reproducibility-tasks) · [V8R-03](tasks/phase-1-backlog.md#l1-evidence-reproducibility-tasks) · [V8R-15](tasks/phase-1-backlog.md#l1-integration-tasks)
- [V8R-13](tasks/phase-1-backlog.md#l1-integration-tasks) · [V8R-14](tasks/phase-1-backlog.md#l1-integration-tasks) · [V8R-18](tasks/phase-1-backlog.md#l1-integration-tasks)
- Externally gated, tracked in the blocker table above: [V8R-11](tasks/phase-1-backlog.md#l1-integration-tasks) · [V8R-12](tasks/phase-1-backlog.md#l1-integration-tasks)
- Not in this view: [V8R-31 … V8R-39](tasks/future-research-backlog.md) (each row carries its own gate)

## Since last update

2026-12-13 — execution index, dashboard, and both backlogs created on `docs/v8-recovery-audit` at `dae1f6f`; no repository code, CI, or status document changed.

## Evidence index

| Document | Covers |
| --- | --- |
| [v8-repository-state.md](../docs/recovery/v8-repository-state.md) | Repo identity, branches, PRs, CI reality, test baseline, governance gaps |
| [universal-integration-readiness.md](../docs/recovery/universal-integration-readiness.md) | Phase 1 conditions, milestone status, blockers, participant requirement |
| [v7-delivery-closure.md](../docs/recovery/v7-delivery-closure.md) | Per-PR dependency graph, merge decision rules, F09/F10/F11/F12 |
| [v7-architecture-integration-assessment.md](../docs/recovery/v7-architecture-integration-assessment.md) | Layer mapping, kernel boundary impact, F07/F08 design-only status |
| [implementation-documentation-audit.md](../docs/recovery/implementation-documentation-audit.md) | Contract register, contradictions, stale claims, smallest corrections |
| [architecture-understanding-register.md](../docs/recovery/architecture-understanding-register.md) | Architecture claims, vocabulary conflicts |

No row on this page is `INDEPENDENTLY_VERIFIED`. Tiers used elsewhere in this tree: `EXECUTED`, `SOURCE-READ`, `SELF-REPORTED`, `NOT-RUN`, `DIGEST-REPORTED`.

## Health warnings

- **M3 overclaim.** Trial material readiness is not a trial result. Closing this row requires a participant record in the participant's own words. See [V8R-11](tasks/phase-1-backlog.md#l1-integration-tasks).
- **Phase 0 record.** Implementation evidence exists, but the acceptance record is maintainer-held and not in the repo. Do not cite repository files as proof of Phase 0 acceptance. See [V8R-01](tasks/phase-1-backlog.md#l0-tasks).
- **CI equals full regression.** It does not. Curated jobs plus an indirect adapter wrapper; 19 modules are unreferenced and their mixes differ. See [V8R-02](tasks/phase-1-backlog.md#l1-evidence-reproducibility-tasks) and [V8R-03](tasks/phase-1-backlog.md#l1-evidence-reproducibility-tasks).
- **Capability rows.** No C1–C10 row may be upgraded by a test ID alone, by fixture turns, or by endpoint counts.
