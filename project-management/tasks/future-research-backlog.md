# Future Research Backlog

as_of: 2026-12-19
baseline: bff5eb6
scope: Deferred research tracks that are explicitly out of Phase 1 scope, each gated by a phase it may not start before.
does_not_own: Gate text — [long-term-architecture.md](../../docs/roadmap/long-term-architecture.md); current status — [docs/roadmap.md](../../docs/roadmap.md); phase index — [ROADMAP.md](../ROADMAP.md); Phase 1 exit work — [phase-1-backlog.md](phase-1-backlog.md).

## Purpose & gate rule

This file holds work that is real, recorded, and unauthorized. Nothing here is approved, scheduled, or assigned.

- Every row carries `not_before: <phase>`. The gate names the earliest repository phase whose work may contain it; it is a floor, not a plan. A gate does not authorize the task.
- No owner is assigned. An owner is named only when the gating phase is entered and the task is authorized, in a separate decision.
- `DEFERRED` is the only status a row may hold here. Moving a row to `TODO` requires a gate review plus explicit authorization, and moves it out of this file.
- Estimates are relative (S/M/L). No dates, calendars, or quotas.
- Finding detail is not restated. Evidence cells link [docs/recovery/](../../docs/recovery/) and the operations documents that already carry the record. Each Evidence cell opens with the strongest tier reached, from the fixed vocabulary `EXECUTED` / `SOURCE-READ` / `SELF-REPORTED` / `NOT-RUN` / `DIGEST-REPORTED`; no row is `INDEPENDENTLY_VERIFIED`.
- `not_before` is an addition to the shared task schema for this file only, because the gate must be observable per row.

## F07 runtime isolation

The [F07 Stage B plan](../../docs/research/f07-stage-b-plan.md) merged in #92 (`bff5eb6`) with a synthetic, offline acceptance ceiling of PARTIAL / BLOCKED-by-design. Privileged namespace probes still require separate authorization.

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action | not_before |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-31 | F07 privileged namespace probes D3/D6 | Design and, if authorized, run privileged namespace probes covering the D3 and D6 isolation questions. | Owner goal: deferred research track F07. Isolation claims cannot be made from unprivileged observation alone. | P2 | DEFERRED | L | Phase 2 entry; separate privilege authorization | Probe design plus an authorization request; results only if approved. | Design distinguishes privileged from unprivileged evidence; no probe runs without its own approval record; results name kernel, cgroup, and namespace configuration. | SOURCE-READ · [F07 Stage B plan](../../docs/research/f07-stage-b-plan.md) | Nothing until Phase 2 entry; then draft the design only. | Phase 2 |

## F08 execution observer

#91 (`c07cf80`) merged the [F08 design](../../docs/research/f08-plan-integrity-design.md) and offline synthetic checks. Launcher and observer implementation, runtime validation, and calibration remain deferred.

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action | not_before |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-32 | F08 runtime separation/launcher | Research a runtime separation and launcher design that could host a syscall-level descendant observer without the `clone3` entry-snapshot race. | Owner goal: deferred research track F08. The observer gap blocks native L3 evidence; F08 is the recorded design candidate. | P2 | DEFERRED | L | Phase 2 entry; V8R-12 context | Design note covering launcher boundary, observer attach point, and failure semantics. | Note states where the observer attaches, what it can prove, and what it cannot; addresses the entry-snapshot race explicitly; no implementation. | SOURCE-READ · [F08 design](../../docs/research/f08-plan-integrity-design.md); [observer requirements](../../docs/operations/l3-observer-requirements.md) | Nothing until Phase 2 entry. | Phase 2 |

## F12 evidence contract

The [F12 v2 design](../../docs/research/runtime-evidence-contract-v2.md) merged in #90 (`6ddda10`). Contract implementation and production of runtime evidence remain deferred.

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action | not_before |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-33 | F12 runtime-evidence implementation | Implement the runtime-evidence contract once the evidence layer has an agreed shape. | Owner goal: deferred research track F12. Runtime evidence is a Phase 3 concern; implementing it earlier would fix a shape before evaluation semantics exist. | P3 | DEFERRED | L | Phase 3 entry; M6 evidence semantics | Implementation bound to the M6 evidence semantics. | Contract states provenance and recomputation rules; storage does not imply trust; no runtime evidence claimed before the producing runtime exists. | SOURCE-READ · [F12 v2 design](../../docs/research/runtime-evidence-contract-v2.md) | Nothing until Phase 3 entry. | Phase 3 |

## F09 tooling residuals

F09's code lives outside this repository. The residual is a tooling identity bug, not a molt primitive.

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action | not_before |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-34 | F09 `--evidence` content-scoped identity fix | Fix the `--evidence` identity so it is scoped to content rather than to a path or invocation, in the external repository that owns the code. | Owner goal: deferred research track F09. The defect is real but cross-repo; it cannot be fixed from this tree. | P3 | DEFERRED | M | Phase 2 entry; external repo authorization | Change in the owning repository, with this repo recording the decision and the reference. | Identity derivation is content-scoped and documented; the owning repo's tests cover the change; this repo links the fix rather than duplicating the code. | SOURCE-READ · [F09 receipt audit](../../docs/research/evidence-receipt-lifecycle-audit.md) | Nothing until Phase 2 entry; then request authorization in the owning repo. | Phase 2 |

## Kernel scaling/GC

Two kernel questions are deferred: log growth and the expected-generation compare-and-swap question. The CAS question would change protocol semantics and therefore needs a contract decision, not a patch.

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action | not_before |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-35 | Kernel log index/rotation research | Study log indexing and rotation so retention does not require replaying the full log. | Owner goal: deferred research track Kernel scaling. Log growth is an operational cost, not yet a correctness defect. | P3 | DEFERRED | L | Phase 3 entry | Research note on indexing, rotation, and recovery interaction. | Note covers recovery from a truncated or rotated log, single-writer constraints, and the effect on request-ID replay; no schema change proposed without an ADR. | SOURCE-READ · [core known gaps](../../docs/research/core-known-gaps.md) | Nothing until Phase 3 entry. | Phase 3 |
| V8R-36 | Kernel expected-generation CAS decision | Decide whether commit accepts an expected-generation compare-and-swap, and write the protocol decision if so. | Owner goal: deferred research track Kernel scaling. This changes protocol semantics, so it is a decision item, not an implementation item. | P2 | DEFERRED | M | Phase 2 entry; `[AUTH/HD]` contract decision | ADR draft with the alternatives and the compatibility statement. | Draft states current behaviour, the failure it would prevent, and the compatibility consequences for existing clients; no code change and no schema edit accompany it. | SOURCE-READ · [kernel ext](../../docs/research/kernel-ext.md); `docs/decisions/0019-retire-v1-compatibility.md` | Nothing until Phase 2 entry. | Phase 2 |

## Trace boundary

The workflow-state and process-trace boundary is unstudied. No Trace Store and no public Trace API exist; neither is proposed here.

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action | not_before |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-38 | Trace Store boundary study | Study where workflow state ends and process trace begins, and what may cross that boundary. | Owner goal: deferred research track Trace boundary. Without a boundary, trace data drifts into kernel semantics. | P3 | DEFERRED | M | Phase 2 entry | Boundary study: what is workflow state, what is trace, what is neither. | Study defines both sides, lists what must not cross, and states the storage and retention implications; explicitly introduces no Trace Store and no public Trace API. | SOURCE-READ · [architecture register](../../docs/recovery/architecture-understanding-register.md); [roadmap §语义分层](../../docs/roadmap/long-term-architecture.md) | Nothing until Phase 2 entry. | Phase 2 |

## Dataset/infrastructure

The dataset and governance track is the brief P4 track (see [the alias table](../ROADMAP.md#brief-name-alias-table)). It is unscoped: no pipeline, no governance expansion, and no data collection exists.

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action | not_before |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-39 | Dataset/governance research | Research what dataset and governance infrastructure would be needed, and under what consent and retention rules. | Owner goal: deferred research track Dataset/infrastructure. The brief track is unscoped, so any pipeline would precede its own justification. | P3 | DEFERRED | L | Phase 4 entry; scoping decision from V8R-37 | Research note covering purpose, consent, retention, and refusal cases. | Note names who the data serves, what is collected, what is refused, and how deletion works; introduces no pipeline and no governance expansion. | SOURCE-READ · [roadmap Phase 4](../../docs/roadmap/long-term-architecture.md#phase-4--ecosystem) | Nothing until Phase 4 entry. | Phase 4 |

## Re-entry conditions

A deferred row re-enters only when all of the following hold, and the move is recorded rather than assumed:

1. The gating phase has been entered under its own authorization, not merely approached.
2. The task has a named owner and a written authorization for its write scope.
3. The row's evidence document still describes the baseline; if the codebase moved, the row is re-scoped first.
4. A reviewer who did not implement the change accepts the deliverable.

V8R-37 is the gate-structuring task for the two brief tracks. Until it runs, neither the brief P3 track nor the brief P4 track may claim a scope, and no row here may cite them as its gate.

| ID | Title | Description | Rationale | Priority | Status | Estimate | Dependencies | Deliverable | Acceptance criteria | Evidence | Next action | not_before |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| V8R-37 | Brief P3/P4 track scoping | Map the brief's Phase 3 and Phase 4 tracks onto repository phases and milestones, or record that they have no repository gate. | Owner goal: deferred research track Brief track scoping. Two brief tracks currently have no gate, so work citing them cannot be judged. | P3 | DEFERRED | M | Phase 2 entry; [ROADMAP alias table](../ROADMAP.md) | Scoping note with one mapping decision per brief track. | Each track maps to a repository phase and milestone, or is recorded as having none; unmapped tracks state why; the alias table in `ROADMAP.md` is updated to match. | SOURCE-READ · [roadmap §Brief-name alias table](../ROADMAP.md); `long-term-architecture.md` Phase 3/4 sections | Nothing until Phase 2 entry. | Phase 2 |
