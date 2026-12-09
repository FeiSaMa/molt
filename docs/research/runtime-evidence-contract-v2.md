# Runtime Evidence Contract v2 (F12)

**Status: NOT_RUN.** This document specifies an offline, application-layer design contract for
future synthetic runtime evidence. It is not an implementation report or an acceptance result.

## 1. Status and scope

- **Status: NOT_RUN.** No F12 runtime execution or integration is claimed here.
- Scope is an offline/application-layer contract for correlating and evaluating future F07/F08
  evidence. It does not authorize launching payloads or accessing external services.
- **NEW RUNS ONLY.** A run using this contract must register and produce evidence under this
  contract from its start. Existing artifacts cannot be upgraded by interpretation alone.
- No public protocol, kernel, or kernel-schema expansion is proposed. F12 consumes frozen
  artifacts and adds application-layer coordination, receipts, sidecars, and offline evaluation.
- Historical F07/F08 evidence retains its original contract and verdict. It is neither
  retroactively invalidated nor relabeled as v2 evidence.
- The F07 witness design is the source for role identity, endpoint generations, and closure
  intent; the F08 calibration plan is the source for observer/watchdog artifact roles and CP
  predicate limitations. The cross-review identifies unresolved joins and independence gaps.
  These are design anchors, not runtime corroboration.

## 2. Identity model

F12 preserves two native identity models. It does not collapse them into a single PID-based key.

| Producer | Identity tuple | Contract meaning |
| --- | --- | --- |
| F07 role witness | `(unit_id, invocation_id, pid, start_ticks, exe_sha256, ns_ids[mnt,pid,net,user,ipc,uts,cgroup], socket_id, connection_generation)` | Role invocation, executable assertion, namespace view, and accepted-connection generation. |
| F08 event observer, ID-1 | `(Tgid, generation(start_ticks), NSpid, cgroup_leaf)` | Event subject identity within the observer's process, PID, and cgroup view. |

The shared `(pid, start_ticks)` pair is a **cross-check**, not a sufficient join. The F07 tuple
contains role and socket ownership context; F08 ID-1 contains event-observer process-generation
and namespace-view context. Equality of a PID pair does not prove that event rows belong to a
particular role, connection, or lifetime.

The F07 identity tuple follows `runtime-isolation-witness-architecture.md` §5, “Identity model.” F08's ID-1
identity and the cross-domain attribution limits are described in the F08 design as analyzed by
`runtime-isolation-observer-cross-review.md` §§3–4.

## D1 — Prerelease run-spec anchor

Before any task registration or release, the coordinator creates and freezes a prerelease
`run-spec.json`. It is the fixed, application-layer anchor for every writer and both observation
paths in that run. The spec is a design requirement; creating one does not authorize runtime
execution.

The run spec has these required fixed fields:

| Field | Required content |
| --- | --- |
| `contract_version` | Exact F12 contract version identifier used to interpret this run. |
| `run_id` | Fresh, unique identifier for this new run; never reuse a historical run identifier. |
| `boot_ref` | Opaque alias for the boot context against which native identities are interpreted. |
| `pid_view_ref` | Opaque alias naming the PID view used for identity interpretation. |
| `clock_ref` | Opaque alias and declared clock basis used to interpret event times and deadlines. |
| Role aliases and scope aliases | Closed mapping of synthetic role aliases to their declared scope aliases; aliases only, with no unallowlisted host identifiers. |
| Relay placement | Fixed declared placement of each relay relative to role, cgroup scope, and mount/PID domain. This is a required spec field, not deferred to later design. |
| Expected writers and expected evidence files | Closed roster of writer IDs and each expected native artifact and F12 sidecar, including ownership. |
| Observation query | Exact synthetic query or predicate being evaluated, including the match definition and required evidence sources. |
| Observation window and deadlines | Explicit start/end boundaries and applicable release, observation, shutdown, and evidence deadlines, with their clock reference. |
| Reproduction provenance requirements | Required provenance fields and references for reproducing the run, including observer/watchdog/harness/verifier/toolchain identities and versions, configuration and policy inputs, and runtime-environment references. Missing provenance remains explicit. |

The serialized run-spec bytes are frozen before writer arming. Define:

```text
spec_hash = SHA-256 over the EXACT exported run-spec bytes
```

No parse-and-reserialize step, canonicalization, whitespace normalization, or field reordering is
permitted before hashing. The exact exported bytes are retained as the run-spec artifact and are
the bytes against which the hash is verified. The `spec_hash` is an integrity reference to those
bytes; it does not itself prove who authored them or whether their declarations are true.

Before release, each expected writer records `(run_id, spec_hash, writer_id)` in its own
application-layer sidecar. A sidecar anchor must refer to the frozen bytes and the writer's
registered identity; one writer cannot write or repair another writer's anchor. Missing, duplicate,
or mismatched writer anchors prevent release or make the affected run ineligible for a complete
observation.

Release requires all required writer arms and **both observation paths** to report `READY` against
the same `(run_id, spec_hash)` anchor before release. If any required writer arm or either
observation path is absent, unready, or anchored differently, there is no release. Registration
alone does not satisfy readiness.

Relay placement is therefore declared as a fixed `run-spec.json` field. That declaration does not
constitute a launch plan or authorize execution: any actual launch remains subject to separate
Stage B authorization. This document records no such authorization or execution; status remains
**NOT_RUN**.

## 3. Correlation keys and release barrier

### 3.1 F12 join key

The F12 join key is:

```text
(run_id, spec_hash, boot_ref, pid_view_ref, life_ref) + native_row_ref
```

- `run_id` identifies the synthetic run; `spec_hash` binds its frozen run specification.
- `boot_ref` and `pid_view_ref` are opaque references to the boot and PID-view context used
  when interpreting native evidence. They are not host facts inferred by the verifier.
- `life_ref` identifies exactly one preregistered, verifiable concrete task instance.
- `native_row_ref` points to a row or event in its producer's frozen native artifact. It is
  producer-scoped and does not replace native identity fields.

The coordinator preregisters a concrete task instance and issues a receipt assigning its
`life_ref`. Registration is not release and is not itself evidence of an executed lifetime.

### 3.2 Release linearization point

**Release linearization point:** the verifier receives a release acknowledgment from the same
identity-verified task, after that task consumes a one-shot release token and before payload
execution. The receipt binds that release to the verified instance and cannot be rebound.

The barrier is an identity check and an ordered acknowledgment, not a timestamp-only inference.
The receipt must link the preregistration, one-shot token consumption, identity check, and
acknowledgment to the same concrete instance.

If the task is dead, restarted, or mismatched at the barrier, release aborts. If it exits or
restarts between recheck and acknowledgment, release also aborts. In either case, invalidate the
receipt and its `life_ref`; never attach them to a replacement task. A replacement requires fresh
registration and a fresh release with a new `life_ref`.

Aborted or unacknowledged prerelease registrations do **not** count as runs or lifetimes. The
export contains only allowlisted synthetic coordinates plus opaque aliases. It must not expose
unallowlisted host identifiers or infer missing identity from a digest.

## 4. Lifetime boundaries

- The root task lifetime begins at the release linearization point, not at preregistration,
  process creation, or a coordinator timestamp.
- A descendant becomes a member only at its first observed stop, before it resumes. Earlier
  activity is outside the observed interval and cannot be silently treated as covered.
- Role membership requires both cgroup scope and mount/PID-domain attribution over the relevant
  interval. A cgroup match alone or a namespace snapshot alone is insufficient.
- A lifetime closes only on identity-bound terminal evidence. Missing terminal evidence leaves
  the lifetime open/unknown; process absence from a later snapshot is not a clean close.
- Every restart has a new `life_ref`. No event, receipt, or terminal record transfers to the
  replacement instance.
- `exec` preserves the task identity but ends the prior executable assertion. A new executable
  assertion is needed for the post-exec interval; endpoint identity must not be inferred solely
  from equal point-in-time hashes.
- Each accepted F07 connection has a distinct `connection_generation`, even if a listener or
  endpoint is reused. A generation cannot be reused to join a later accept.
- Missing, contradictory, or non-identity-bound evidence is `unknown`, not clean. This applies to
  membership, executable continuity, connection ownership, and terminal state.

These boundaries retain F07's pre-exec/closure intent while accounting for the cross-review's
finding that F07 snapshots and F08 event identity do not by themselves establish a shared
continuous role interval (`runtime-isolation-observer-cross-review.md` §§3–4).

## 5. Writer ownership

Ownership is exclusive per artifact path. A writer may not append to another writer's artifact or
produce another writer's F12 sidecar.

| Artifact | Sole owner |
| --- | --- |
| F07 witness event artifact and fixed edges | F07 witness |
| F07 witness artifact | F07 watchdog |
| F08 `main.jsonl` | F08 observer |
| F08 `witness.jsonl` | F08 watchdog |
| F08 `run-summary.json` | F08 harness |
| Each writer's F12 sidecar | That sidecar's corresponding writer |
| Run specification and registration receipts | Coordinator |
| Offline verification | F12 Offline Verifier, separately invoked read-only consumer of frozen artifacts |

The F07 witness artifact and F07 watchdog artifact are distinct outputs. The F08 filenames above
retain their native ownership; sharing a directory does not merge ownership. F12 sidecars preserve
producer attribution and cannot repair missing native rows. The coordinator records declared
inputs and receipts but does not author observer or witness claims.

The F12 Offline Verifier is not a runtime writer or coordinator. It reads a frozen artifact set,
produces a separate verification result, and does not modify, complete, or seal the inputs. Its
absence or inability to read inputs leaves dependent verification undecidable.

## 6. Failure independence

Any independence matrix is scoped to explicitly distinct watchdog processes, supervision/kill
scopes, and output channels. Distinct process names or files alone do not establish independent
failure detection.

| Arrangement | Failure consequence | Evidence status |
| --- | --- | --- |
| Shared watchdog | One watchdog death loses two predicates: C1 and CP-2. | Design consequence; not empirically confirmed. |
| Separated watchdogs with distinct supervision/kill scopes and output channels | One watchdog death need not erase both predicates, subject to the declared boundaries. | Design case; NOT_RUN. |

Common host, kernel, storage, coordinator, and verifier failures are **OUT OF MATRIX** residuals.
The matrix does not claim that these common dependencies are independent or survivable.

The F12 Offline Verifier is **not guaranteed** to survive dual-writer death. If required artifacts
or the verifier are unavailable, C8 and/or CP-3 re-verification is **UNDECIDABLE**. Unavailable
verification is neither evidence of success nor evidence of failure. The F08 cross-review notes
that CP-5 ②③④ rely on watchdog self-report without a second artifact; no empirical confirmation
of separated failure domains is established here (`runtime-isolation-observer-cross-review.md`
§§6, 9).

## 7. Evidence manifest

The manifest inventories the exact evidence set offered to the offline verifier. At minimum it
covers:

- run specification;
- native F07 and F08 artifacts;
- F12 sidecars;
- registration and release receipts;
- observer, watchdog, harness, verifier, and toolchain identities and versions;
- configuration and policy inputs; and
- runtime-environment references.

Each inventory item has an explicit state: `present`, `missing`, or `unavailable`. Every `present`
item records its path, owner, byte count, and SHA-256. A `missing` item was expected but is absent;
`unavailable` means its presence or contents cannot be determined. Neither state may be silently
converted to `present` or omitted from the manifest.

The exact manifest bytes are hashed and sealed. The verifier checks the seal against those exact
bytes; it must not parse and reserialize a semantically equivalent object before checking the
manifest seal. The manifest records provenance claims and references, but a digest alone does not
establish provenance, authorship, completeness, or truth. Provenance gaps remain explicit and are
never inferred from a digest.

### 7.1 Partial tails and integrity

A partial tail is classified using the native artifact's framing and termination rules:

| Classification | Meaning |
| --- | --- |
| `incomplete` | A short or unterminated tail as defined by that native format; coverage/termination is not established. |
| `integrity-failure` | Bytes contradict the seal, digest, or required framing. |
| `bytes-only/undecidable` | Bytes exist, but available evidence cannot determine valid completeness or integrity. |

None of these classifications is `clean` or `complete`. The verifier preserves the raw bytes and
records the applicable reason; it does not truncate, normalize, or repair an artifact to obtain a
passing parse.

## 8. Completion predicate

Apply the following mutually exclusive outcomes in precedence order. A higher-precedence outcome
wins even if a lower outcome's conditions also appear to hold.

1. **`fail`** — proven integrity failure, proven anchor contradiction, or mandatory-control
   breach. Preserve the contradictory evidence and reason code.
2. **`incomplete-observation`** — no proven failure, but one or more required artifacts,
   predicates, provenance claims, bindings, coverage obligations, or verification results are
   missing or undecidable. Record each undecidable subcheck and its reason code.
3. **`observed-absent` / `complete`** — all required coverage is present and all mandatory
   predicates are decidable. Return `observed-absent` when the match count is zero; return
   `complete` when the match count is at least one.

`observed-absent` and `complete` are mutually exclusive by match count. They are both complete
observations, but carry different observed results. They are not available if a mandatory
predicate or required evidence item is undecidable.

Suppress **all derived counts** unless the result is `complete` or `observed-absent`. Raw
observations remain available for every outcome, accompanied by reason codes and the completion
classification. Do not report a partial count as a complete result. Missing evidence is not zero;
unavailable verification implies undecidability, not an inferred pass or fail.

## 9. Residual risk register

| Residual | Status | Boundary / consequence |
| --- | --- | --- |
| Consistent rewrite or false attestation | **Open** | A self-consistent digest/seal does not prove truthful authorship or execution. Requires a trust anchor or independent attestation beyond this contract. |
| CP-5 ②③④ watchdog self-report | **Open** | No independent second artifact is specified here to corroborate these self-reported predicates. |
| Split-watchdog coordination | **NOT_RUN** | Separation is a design condition; coordinated failure and output-channel behavior have not been exercised. |
| Relay/domain coverage gap | **NOT_RUN** | Relay placement must be stated in the prerelease run spec; actual launch and continuous cgroup plus mount/PID-domain coverage still require separate Stage B authorization and runtime evidence. |
| Shared verifier/storage | **Undecidable** | Common failure or tampering may remove both source evidence and independent verification; this is out of the independence matrix. |

The first two residuals align with the F08 plan's explicit trust limits and the cross-review's
independence analysis. The remaining entries are not promoted to measured properties by inclusion
in this register.

## 10. What this does NOT establish

This document establishes no runtime validation, no joint F07/F08 candidate, and no proven
independence corroboration. It does not establish production readiness or completion of Phase 1.
It is a design/contract artifact with status **NOT_RUN**; those claims require separate authorized
implementation and verification evidence.

## Source anchors

- F07 design: `runtime-isolation-witness-architecture.md`, especially §5 (Identity model) and §§8–10.
- F07 × F08 cross-review: `runtime-isolation-observer-cross-review.md`, especially §§3–9.
- F08 synthetic calibration plan: `f08-synthetic-calibration-plan.md`, especially the CP tables,
  §9.6 trust residual, and §15 execution status.
