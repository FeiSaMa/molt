# Execution Index — Roadmap

as_of: 2026-12-13
baseline: dae1f6f
scope: Execution index for the v8 recovery program. Points to where each phase and milestone is defined, where current status is recorded, and which program track touches it.
does_not_own: Gate definitions — [long-term-architecture.md](../docs/roadmap/long-term-architecture.md); current status — [docs/roadmap.md](../docs/roadmap.md); task-level work — [DASHBOARD.md](DASHBOARD.md), [phase-1 backlog](tasks/phase-1-backlog.md), [future research backlog](tasks/future-research-backlog.md).

## Authority & conventions

- This file is an execution index. It restates neither gate definitions nor current status. Gate text lives only in [long-term-architecture.md](../docs/roadmap/long-term-architecture.md); the current-status token lives only in [docs/roadmap.md](../docs/roadmap.md).
- Every status and entry cell below is a link. If a claim in this file and a linked document disagree, the linked document wins and this file is corrected.
- Uppercase filenames (`ROADMAP.md`, `DASHBOARD.md`) are required by the task brief. Repository docs otherwise use lowercase kebab-case names; recorded here as a deliberate, brief-imposed deviation rather than a convention change.
- Estimates in task files are relative only (S/M/L). No dates, calendars, or quotas appear in this tree.
- No task IDs appear in this file. Task-level detail lives in the two backlog files.

## Phase index

Entry status lists predecessor gates as links only. Whether a predecessor is satisfied is read from the status link, never from this file.

| Phase | Gate definitions | Current status | Entry status | Program track |
| --- | --- | --- | --- | --- |
| Phase 0 — Core Stable | [link](../docs/roadmap/long-term-architecture.md#phase-0--core-stable) | [status](../docs/roadmap.md) | none (baseline phase) | v8 recovery: acceptance-record reconciliation |
| Phase 1 — Universal Integration | [link](../docs/roadmap/long-term-architecture.md#phase-1--universal-integration) | [status](../docs/roadmap.md) | [Phase 0](../docs/roadmap/long-term-architecture.md#phase-0--core-stable) → [status](../docs/roadmap.md) | v8 recovery: Phase 1 exit evidence |
| Phase 2 — Agent Platform | [link](../docs/roadmap/long-term-architecture.md#phase-2--agent-platform) | [status](../docs/roadmap.md) | [Phase 1](../docs/roadmap/long-term-architecture.md#phase-1--universal-integration) + [M4](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) → [status](../docs/roadmap.md) | [brief P3 track](#brief-name-alias-table) preparation (M4/M6) |
| Phase 3 — Optimization | [link](../docs/roadmap/long-term-architecture.md#phase-3--optimization) | [status](../docs/roadmap.md) | [Phase 2](../docs/roadmap/long-term-architecture.md#phase-2--agent-platform) → [status](../docs/roadmap.md) | same brief track (M6/M7) |
| Phase 4 — Ecosystem | [link](../docs/roadmap/long-term-architecture.md#phase-4--ecosystem) | [status](../docs/roadmap.md) | [Phase 3](../docs/roadmap/long-term-architecture.md#phase-3--optimization) → [status](../docs/roadmap.md) | [brief P4 track](#brief-name-alias-table) precursor (M8, unscoped) |
| Phase 5 — Autonomous Agent Engineering | [link](../docs/roadmap/long-term-architecture.md#phase-5--autonomous-agent-engineering) | [status](../docs/roadmap.md) | [Phase 3](../docs/roadmap/long-term-architecture.md#phase-3--optimization) + [Phase 4](../docs/roadmap/long-term-architecture.md#phase-4--ecosystem) → [status](../docs/roadmap.md) | no program track assigned |

## Milestone index (M0–M8)

Definitions, including the cross-phase drafting rules, live only in the [milestone table](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8). Status is read from [docs/roadmap.md](../docs/roadmap.md).

| Milestone | Name | Phase | Definition | Current status |
| --- | --- | --- | --- | --- |
| M0 | Core Contract Freeze | Phase 0 | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |
| M1 | Workspace API | Phase 1 (cross-phase allowed) | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |
| M2 | Adapter SDK | Phase 1 | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |
| M3 | Independent Trial | Phase 1 | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |
| M4 | Agent Execution Contract | Phase 2 (cross-phase draft allowed) | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |
| M5 | Session + Runtime | Phase 2 | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |
| M6 | Evidence + Evaluation | Phase 3 (cross-phase allowed) | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |
| M7 | Optimization Engine | Phase 3 | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |
| M8 | Extension Ecosystem | Phase 4 (partial parallelism allowed) | [link](../docs/roadmap/long-term-architecture.md#里程碑对照m0m8) | [status](../docs/roadmap.md) |

## Brief-name alias table

The brief uses four names that are not repository phases. Aliases resolve to a track, never to a renamed phase.

| Brief name | What it actually is | Repository mapping | Consequence |
| --- | --- | --- | --- |
| Phase 1.0 | Phase 1 recovery baseline of the v8 program, not a repo phase | Repo Phase 1; task work in [phase-1 backlog](tasks/phase-1-backlog.md) | A baseline label; it confers no acceptance |
| Phase 2 Reliability & Operational Maturity | Not a repo phase | Hardening of Phase 0 and Phase 1 exit evidence | Cannot be scheduled as a phase entry; gates stay the Phase 0/1 ones |
| Phase 3 Trace & Workflow Evolution | Not a repo phase | Repo Phase 2/3 preparation (M4/M6) | Drafting is allowed cross-phase; drafting is not acceptance |
| Phase 4 Experience & Dataset Infrastructure | Not a repo phase | Repo Phase 4 / M8 precursor, unscoped | Unscoped: no task may claim this track without a scoping decision ([V8R-37](tasks/future-research-backlog.md#re-entry-conditions)) |

## Change control

| Change | Who approves | Constraint |
| --- | --- | --- |
| Adding, removing, or rewording a gate condition | Maintainer, in `long-term-architecture.md` | Dated status paragraphs are append-only; never rewrite a dated paragraph |
| Changing the current-status token | Maintainer, in `docs/roadmap.md` §0 | Must link the evidence that justifies the token |
| Changing a task status in this tree | Task owner, with an evidence pointer in the task row | A status advances only after a non-implementer check; self-report alone does not close a row |
| Changing a contract field, schema, or kernel semantic | ADR plus CODEOWNERS review | Contract domain is maintainer-owned; schema is jointly owned (see `AGENTS.md` §6) |
| Renaming or re-scoping a brief alias | Maintainer | Recorded here and in the readiness register; the alias table entry must keep pointing at a real gate |

## Document map

| Document | Role | Canonical for |
| --- | --- | --- |
| [long-term-architecture.md](../docs/roadmap/long-term-architecture.md) | Phase and milestone definitions | Gate text, entry/completion conditions |
| [docs/roadmap.md](../docs/roadmap.md) | Development roadmap narrative | The current-status token |
| [ROADMAP.md](ROADMAP.md) | This execution index | Pointers only |
| [DASHBOARD.md](DASHBOARD.md) | One-screen operational view | Blockers, in-flight links, evidence index |
| [phase-1-backlog.md](tasks/phase-1-backlog.md) | Work required to exit Phase 1 | Task rows for Phase 1 |
| [future-research-backlog.md](tasks/future-research-backlog.md) | Deferred research tracks | Gated, unauthorized rows |
| [docs/recovery/](../docs/recovery/) | v8 audit evidence | Finding evidence cited by tasks |
| [AGENTS.md](../AGENTS.md) | Repository rules and boundaries | Working constraints, ownership |
