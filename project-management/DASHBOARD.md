# Dashboard

as_of: 2026-12-19
baseline: bff5eb6
scope: One-screen operational view: current phase pointer, top blockers, in-flight work, and where evidence lives.
does_not_own: Gate definitions — [long-term-architecture.md](../docs/roadmap/long-term-architecture.md); current status — [docs/roadmap.md](../docs/roadmap.md); task detail — [phase-1 backlog](tasks/phase-1-backlog.md), [future research backlog](tasks/future-research-backlog.md); phase/milestone index — [ROADMAP.md](ROADMAP.md).

## Current phase & as-of

Phase and status are read from [docs/roadmap.md §0](../docs/roadmap.md); phase gates from [long-term-architecture.md](../docs/roadmap/long-term-architecture.md). This page carries no status token of its own.

| Field | Value | verified_at |
| --- | --- | --- |
| Status source | [docs/roadmap.md](../docs/roadmap.md) | 2026-12-19 |
| Gate source | [long-term-architecture.md](../docs/roadmap/long-term-architecture.md#phase-1--universal-integration) | 2026-12-19 |
| Phase-1 exit work | [phase-1 backlog](tasks/phase-1-backlog.md) | 2026-12-19 |

## Top blockers

| # | Blocker | Evidence | Task | verified_at |
| --- | --- | --- | --- | --- |
| 1 | Independent participant still missing; trial material is available and participant fields are empty | [trial record](../docs/operations/independent-trial.md) | [V8R-11](tasks/phase-1-backlog.md#l1-integration-tasks) | 2026-12-19 |
| 2 | C-1 remains unmet because qualified native log evidence is still unavailable; ADR-0028 B2 ruling recorded 2026-12-19 | [ADR-0028](../docs/decisions/0028-c1-native-evidence-scope.md) · [observer requirements](../docs/operations/l3-observer-requirements.md) | [V8R-12](tasks/phase-1-backlog.md#l1-integration-tasks) | 2026-12-19 |

## In-flight

Task IDs only; status and acceptance criteria live in the task rows.

verified_at: 2026-12-19

- [V8R-18](tasks/phase-1-backlog.md#l1-integration-tasks)
- Externally gated, tracked in the blocker table above: [V8R-11](tasks/phase-1-backlog.md#l1-integration-tasks) · [V8R-12](tasks/phase-1-backlog.md#l1-integration-tasks)
- Not in this view: [V8R-31 … V8R-39](tasks/future-research-backlog.md) (each row carries its own gate)

## Since last update

2026-12-13 — execution index, dashboard, and both backlogs created on `docs/v8-recovery-audit` at `dae1f6f`; no repository code, CI, or status document changed.

2026-12-19 — reconciled against `bff5eb6`. #88–#92 merged the v7 research artifacts. #93 (`2804045`) published the v8 recovery, architecture, and Phase 1 readiness audit based on `dae1f6f`. #94 added the full-suite job and replaced the dead Markdown link with a maintainer-held ledger reference. V8R-01 remains `TODO` because the literal path remains, the Dashboard link is absent, and #94 changed other files. #95 added the static isolation check and its blocking CI step. #96 and #97 merged draft ADRs. [Decision log](../docs/architecture/decision-log.md#v7-and-v8-delivery-decisions) · [CI coverage](../docs/operations/ci-test-module-coverage.md)

2026-12-20 — later merges #98–#114 are recorded in `docs/architecture/decision-log.md`: V8R-18 exit evidence table and V8R-15 plan merged (#99); C-1 observer prototype M1–M4 merged (#100, `177830b`) with M5/req6 STOP under the strict standard; V8R-01/02/03/06/07/08/13/14/15 are DONE in the backlog, leaving only V8R-18 DOING and V8R-11/V8R-12 BLOCKED. CI subprocess timeout is now 600s (#102). Phase 1 remains DOING; C-1 remains unmet (ADR-0028 B2).

## Evidence index

| Document | Covers |
| --- | --- |
| [v8-repository-state.md](../docs/recovery/v8-repository-state.md) | Historical branch, PR, CI, and test snapshot at `dae1f6f` |
| [universal-integration-readiness.md](../docs/recovery/universal-integration-readiness.md) | Phase 1 conditions, milestone status, blockers, participant requirement |
| [v7-delivery-closure.md](../docs/recovery/v7-delivery-closure.md) | Pre-merge v7 dependency graph and review criteria |
| [v7-architecture-integration-assessment.md](../docs/recovery/v7-architecture-integration-assessment.md) | Pre-merge v7 layer mapping, kernel boundary impact, F07/F08 limits |
| [implementation-documentation-audit.md](../docs/recovery/implementation-documentation-audit.md) | Contract register, contradictions, stale claims, smallest corrections |
| [architecture-understanding-register.md](../docs/recovery/architecture-understanding-register.md) | Architecture claims, vocabulary conflicts |

No row on this page is `INDEPENDENTLY_VERIFIED`. Tiers used elsewhere in this tree: `EXECUTED`, `SOURCE-READ`, `SELF-REPORTED`, `NOT-RUN`, `DIGEST-REPORTED`.

## Health warnings

- **M3 overclaim.** Trial material readiness is not a trial result. Closing this row requires a participant record in the participant's own words. See [V8R-11](tasks/phase-1-backlog.md#l1-integration-tasks).
- **Phase 0 evidence.** The [status source](../docs/roadmap.md) (`docs/roadmap.md:7`) records the Phase 0 gate as satisfied. The acceptance ledger is maintainer-held and outside the repository, per [AGENTS.md](../AGENTS.md). Do not cite repository files as proof of Phase 0 acceptance. See [V8R-01](tasks/phase-1-backlog.md#l0-tasks).
- **CI coverage.** `full-suite` has a blocking tree run and a report-only controlled-versions step. Hosted real-harness checks may skip. The adapter wrapper has a 600-second subprocess timeout in source (raised from 180s by #102, `8188691`); occurrence and frequency at this baseline are unverified. [CI coverage](../docs/operations/ci-test-module-coverage.md) · [adapter wrapper](../tests/test_harness_conformance.py)
- **Capability rows.** No C1–C10 row may be upgraded by a test ID alone, by fixture turns, or by endpoint counts.
