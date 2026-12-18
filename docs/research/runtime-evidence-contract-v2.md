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
- Design anchors are pinned by branch, commit, and full path in Source anchors. Those commits
  are unmerged and not reachable from `main`. The F07 witness design is the source for role
  identity, endpoint generations, and closure intent; the F08 calibration plan is the source
  for observer/watchdog artifact roles and CP predicate limitations. The cross-review
  identifies unresolved joins and independence gaps. These are design anchors, not runtime
  corroboration.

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

The F07 identity tuple follows `docs/research/runtime-isolation-witness-architecture.md` §5,
“Identity model,” at `feat/codex-wire-admission@64ca182` (unmerged; not on `main`). F08's ID-1
identity follows `docs/research/f08-synthetic-calibration-plan.md` §8 at
`feat/m3-offline-receiver@bcd62bd` (unmerged; not on `main`). The cross-domain attribution
limits are analyzed in `docs/research/runtime-isolation-observer-cross-review.md` §§3–4 at
`feat/codex-wire-admission@64ca182` (unmerged; not on `main`): the only shared join key is
`(pid, start_ticks)`; F08 event rows carry no payload-scoped namespace tuple, so a stable role
interval join remains undecidable with current evidence.

The §2 table reproduces the minimal identity fields needed by this contract, so the tuple
semantics do not depend on network access to an unmerged branch. If a pinned anchor commit is
unavailable, the inlined definitions govern and any detail not inlined is undecidable rather
than substituted from a moved branch head.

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
| Expected writers and expected evidence files | Closed roster of writer IDs and each expected native artifact and F12 sidecar. Each entry declares the proposed §5.1 ownership fields (`writer_id`, `role_alias`, `namespace_view_ref`, and declared canonical path or path template) and its expected state; §5.1 is a design proposal pending review, not an existing contract. |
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
continuous role interval (`docs/research/runtime-isolation-observer-cross-review.md` §§3–4 at
`feat/codex-wire-admission@64ca182`). Inlined corollary: the only cross-domain join field is
`(pid, start_ticks)`; F08 lacks a payload-scoped namespace tuple, and mounting scope plus
mount/PID domain coverage remains a per-run requirement, not an established property.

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

### 5.1 Ownership key, namespace views, and path rules (design proposal — pending review)

**Status:** this subsection is a design proposal pending review. It is not an accepted contract,
does not describe existing implementation, and does not authorize execution. It refines the
ownership table above into checkable predicates; if rejected or left unapproved, the table and
the reviewable conflict rules below remain proposed rather than frozen.

#### 5.1.1 Ownership predicate

An artifact instance is owned only when its key matches exactly one preregistered run-spec
roster entry:

```text
ownership_key = (run_id, life_ref, role_alias, writer_id, namespace_view_ref, canonical_relative_path)
```

- `run_id`: run identifier from §2, bound to the frozen `spec_hash`.
- `life_ref`: registered lifetime identifier (§3.1); ownership never transfers to a
  replacement lifetime or task.
- `role_alias`: closed synthetic alias from the run-spec role/scope mapping; no raw host IDs.
- `writer_id`: closed run-spec roster identifier for the sole writer.
- `namespace_view_ref`: opaque alias declared by the run-spec for the writer's mount/PID
  namespace view (plus declared cgroup scope view where applicable). It is not inferred from
  host paths or process metadata at verification time.
- `canonical_relative_path`: normalized relative path within that namespace view, defined below.

The proposed run-spec roster entry fields (aligning §2 "Expected writers and expected evidence
files") are:

```text
{ writer_id, role_alias, namespace_view_ref, owned_paths[], artifact_kinds[] }
```

Each writer has exactly one roster entry; `owned_paths` is a closed list of canonical relative
paths or templates matching the templates in §5.1.3; `artifact_kinds` marks `native` and/or
`f12-sidecar`. A writer must not create, append to, or claim a sidecar for a path not assigned
to its `(writer_id, role_alias, namespace_view_ref)` scope. The run-spec also declares the
closed mapping of `namespace_view_ref` aliases to their declared view identity; undeclared
views are invalid.

#### 5.1.2 Path resolution and namespace-view rules

- Record paths as `(namespace_view_ref, canonical_relative_path)` pairs, never as host
  absolute paths. Host path strings are not portable across mount namespaces and are not
  recorded in evidence.
- `canonical_relative_path` uses `/` separators, has no leading `/`, no trailing `/` for a
  file, and no empty, `.` or `..` segments. Resolution stays inside the declared
  `namespace_view_ref` root; symlink traversal outside the root, a loop, or an ambiguous
  resolution is `undecidable`.
- The same `canonical_relative_path` under two different `namespace_view_ref` values does not
  denote one artifact; each is a separate instance requiring its own owner and key. The
  verifier must not merge or compare them by path string alone.
- The same `canonical_relative_path`/view under two different `life_ref` values also denotes
  distinct per-lifetime instances. A writer cannot inherit, append to, or rebind a previous
  lifetime's path.
- An artifact or manifest row without a decidable `(namespace_view_ref, life_ref)` resolves to
  `incomplete-observation` (`undecidable`), never to "shared" or "distinct by default."

#### 5.1.3 Artifact and sidecar path templates (proposed)

Templates are relative to the declaring `namespace_view_ref` root. F07 has no pinned native
filenames in the anchor, so its templates are proposals; F08 keeps its native filenames from
§9.1 of the pinned F08 plan. Placeholder values are closed aliases from the run-spec.

| Artifact | Proposed template | Sole owner |
| --- | --- | --- |
| F07 witness event artifact | `<run_id>/<life_ref>/f07/<role_alias>/witness-events.jsonl` | F07 witness |
| F07 fixed-edge declaration | `<run_id>/<life_ref>/f07/<role_alias>/fixed-edges.json` | F07 witness |
| F07 watchdog closure artifact | `<run_id>/<life_ref>/f07/<role_alias>/watchdog.jsonl` | F07 watchdog |
| F08 observer `main.jsonl` | `<run_id>/<life_ref>/f08/<role_alias>/main.jsonl` | F08 observer |
| F08 watchdog `witness.jsonl` | `<run_id>/<life_ref>/f08/<role_alias>/witness.jsonl` | F08 watchdog |
| F08 harness `run-summary.json` | `<run_id>/<life_ref>/f08/<role_alias>/run-summary.json` | F08 harness |
| F12 sidecar (one per writer) | `<run_id>/<life_ref>/sidecars/<writer_id>.json` | That writer |

The F12 sidecar carries the writer's `(run_id, spec_hash, writer_id)` anchor and references
its owned artifacts by key; a writer may not write or repair another writer's sidecar. The
roster may add writer-owned F12 sidecars for F07/F08 native roles; their ownership is still
the single `writer_id` in the roster entry.

#### 5.1.4 Conflict and ownership decisions

Evaluated under §8 precedence:

| Condition | Outcome |
| --- | --- |
| Two distinct `writer_id` or `role_alias` roster entries claim the same `(run_id, life_ref, namespace_view_ref, canonical_relative_path)` | Ownership conflict: `fail` (contradictory anchor); release aborts and evidence is preserved. |
| A proven write/append by a writer to a path assigned to another writer, or a sidecar written by a non-owner | Mandatory-control breach: `fail` with reason code. |
| Same `canonical_relative_path` under different declared `namespace_view_ref` values, each with its own roster owner | Distinct artifacts; each checked independently under its own key (not a conflict). |
| Same `canonical_relative_path`/view under different `life_ref` values, each registered | Distinct per-lifetime artifacts; cross-lifetime transfer or append is `fail` if proven. |
| Same path string with a missing, undeclared, or unverifiable `namespace_view_ref` or `life_ref`, or ambiguous resolution | `incomplete-observation` (undecidable); never silently merged, split, or assigned an owner. |
| Writer, path, or sidecar not present in the frozen run-spec roster | Mandatory-control failure: `fail` if proven; otherwise `incomplete-observation`. |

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
verification is neither evidence of success nor evidence of failure. CP-5 ②③④ rely on watchdog
single-writer self-report without a second artifact (`docs/research/f08-synthetic-calibration-plan.md`
§9.6 at `feat/m3-offline-receiver@bcd62bd`), and the cross-review at
`feat/codex-wire-admission@64ca182` §§6, 9 notes no empirically confirmed separated failure
domain and treats watchdog/observer failure independence as `NOT_RUN` / undecidable. No
empirical confirmation of separated failure domains is established here.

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

The first two residuals align with the F08 plan's explicit trust limits
(`docs/research/f08-synthetic-calibration-plan.md` §9.6 at `feat/m3-offline-receiver@bcd62bd`)
and the cross-review's independence analysis (`docs/research/runtime-isolation-observer-cross-review.md`
§§6, 9 at `feat/codex-wire-admission@64ca182`). The remaining entries are not promoted to
measured properties by inclusion in this register.

## 10. What this does NOT establish

This document establishes no runtime validation, no joint F07/F08 candidate, and no proven
independence corroboration. It does not establish production readiness or completion of Phase 1.
It is a design/contract artifact with status **NOT_RUN**; those claims require separate authorized
implementation and verification evidence.

## Source anchors

All three anchor commits are **unmerged and not reachable from `main`**. A reader on `main`
cannot resolve them from a branch tip; verify the exact blob at the pinned commit with
`git show <commit>:<path>`. Branch tips may move, so do not substitute a later head. Blob
SHA-256 is computed over the exact bytes of that path at that commit.

| Anchor document | Branch | Commit | Full path | Blob SHA-256 |
| --- | --- | --- | --- | --- |
| F07 witness architecture | `feat/codex-wire-admission` | `64ca182` (unmerged, not on `main`) | `docs/research/runtime-isolation-witness-architecture.md` | `c4a867bdda06a405cbb61bc56ba7aa2a2c6f2b47020fa514c21010023d520018` |
| F07 × F08 cross-review | `feat/codex-wire-admission` | `64ca182` (unmerged, not on `main`) | `docs/research/runtime-isolation-observer-cross-review.md` | `8bf0245c2830116c7ed13f503dc7f4ae1c9837ec8ab8ba7cc16fda2118010003` |
| F08 synthetic calibration plan | `feat/m3-offline-receiver` | `bcd62bd` (unmerged, not on `main`) | `docs/research/f08-synthetic-calibration-plan.md` | `b39b217d8d88a826cd7a97132c4bac4d58fa96b35742caaf946c2cc052602555` |

Pinned section anchors:

- F07 design (`feat/codex-wire-admission@64ca182`): §5 (Identity model), §§8–10 (mechanism
  comparison, lifecycle/race, evidence format), and closure/trust intent in §§5–7.
- Cross-review (`feat/codex-wire-admission@64ca182`): §§3–4 (identity attribution and join
  limits), §§6, 9 (failure independence and unproven residuals).
- F08 plan (`feat/m3-offline-receiver@bcd62bd`): §8 (identity classes), §9.1 (artifact
  authorship), §9.3/§9.5/§9.6 (CP table, CP-5 single-arm substitute and trust residual), §15
  (Stage B BLOCKED, execution not authorized).

If a pinned anchor blob is unavailable or its SHA-256 does not match, the anchor is undecidable:
do not fall back to an unpinned branch copy. The minimal definitions inlined in this document
(§2 identity tuples, §4 membership/lifetime boundaries, §5 ownership, §6 CP-5 limitation)
continue to govern.
