# Evidence receipt lifecycle audit (F09 Stage A/B)

**Status:** audit and invariant design; implementation is tracked separately.  
**Audited tool:** `/home/feisama/feisama-base/scripts/opencode-digest` (the current source, not a proposed implementation).  
**Audience:** maintainers reviewing how evidence receipts are recorded.

## 1. Scope and source basis

This audit follows candidate identity, dispatch/ticket registration, session binding, decision report publication, receipt acceptance, replacement, status/recovery, and the proposed post-commit validation boundary. It does not modify or specify molt kernel, schema, or protocol behavior.

Primary implementation evidence is the `opencode-digest` source, cited by line below. The adjacent macro workflow is `/home/feisama/feisama-base/opencode/agents/macro.md:98–101`; current instructions use a default fingerprint for dispatch paths and accept a notification after it arrives. Existing project research-document style is represented by `docs/research/tree-lifecycle.md`.

### Observed current behavior

- Default `fingerprint(paths)` includes the absolute repository root and, for Git worktrees, the current HEAD (or `unborn`), followed by declared scopes and their filesystem contents. See lines 21–76, especially 34–43 and 44–75. Therefore HEAD movement changes the identity even if scoped content is unchanged.
- `fingerprint --evidence` omits HEAD, but still includes the absolute root and scoped paths/content; it is not worktree-independent. Lines 34–36, 44–57, 286–287.
- A ticket stores revision, input fingerprint, paths, decisions, session, receipt, and revoked flag in `dispatch`; `validated_report` is added by migration and set on new ticket rows. There is no commit column. Lines 167–172, 181–183, 208–210.
- Ticket creation checks the supplied input against default fingerprint when paths are present, and decisions require candidate paths. Lines 199–204. It uses `INSERT OR REPLACE` for the current `(task, stage)` row. Lines 208–211.
- Acceptance recomputes **default** fingerprint for stored paths, regardless of how the caller originally computed input. Lines 261–274. The receipt contains ticket, session, report, input and decisions, but no commit or fingerprint mode. Lines 275–278.
- Reports are content-addressed by ticket and body hash, created without overwriting an existing name; report checking validates location, ticket/hash, decision IDs, statuses and evidence fields. Lines 91–124, 127–143.
- There is no commit concept or post-commit validation step in this tool. Acceptance commits its database update at lines 275–279; that is the receipt write, not validation of a subsequent repository commit.
- Required decisions/report checks are conditional on non-empty decisions. A no-decision dispatch can be accepted without a report; reports are rejected in that case. Lines 261–274.
- Re-acceptance is rejected with “dispatch already consumed; recover with status”; status outputs the current row. Lines 217–219, 259–260.

### v6 observation carried into this audit

The supplied v6 observation records that F07/F08 Verify tickets were accepted after commit; candidate fingerprints drifted when HEAD advanced; one cross-review Verify lacked a D block; reports were validated but their ordering was wrong; and the resulting lesson was **“accept before commit.”** This is treated as an observed workflow incident, not proof that historical provenance was repaired. It motivates explicit identity, ordering-independent acceptance, required Verify decisions, and persisted history. The current tool source has no commit gate or commit provenance, so it cannot itself attest the stated commit ordering.

### Evidence-reading cautions

The source constructs fingerprints as length-prefixed fields, so the root, identity marker/HEAD, declared scopes, relative file names, modes, symlink targets, and regular-file hashes all contribute. This audit therefore does not reduce the current digest to “just HEAD” or “just file content.” The root and scope contributions matter to its cross-worktree behavior.

At ticket creation, path validation compares the input with the current default fingerprint. A later acceptance repeats that same default calculation. The explicit `--evidence` option exists only on the fingerprint command and is not carried in the dispatch row, so acceptance cannot know that an input came from evidence mode. This is the reconciliation mismatch recorded as E8.

`publish-report` writes immutable-by-name report data before the receipt is written. Its result can say `NOT_PASS`, but acceptance re-validates decision rows and requires **all rows to be PASS** via `check_decisions` (lines 122–124, called at 274). A “validated report” in the acceptance sense therefore implies all-PASS; a non-PASS publication is not accepted.

`INSERT OR REPLACE` is especially consequential because the table key is `(task, stage)` while ticket is separately unique. Replacement is not an append-only history operation. Receipt/status recoverability applies to the current row; it does not preserve the row replaced by a new ticket.

### Current source locator

| Behavior | Exact source location |
|---|---|
| Root included in every fingerprint | `opencode-digest:21–36` |
| Default HEAD / evidence-mode marker | `opencode-digest:35–43` |
| Declared scopes and scoped filesystem content | `opencode-digest:44–76` |
| Current dispatch schema; no commit column | `opencode-digest:167–172` |
| Replacement of task/stage row | `opencode-digest:192–212` |
| Status and accepted/revoked state rendering | `opencode-digest:152–159, 217–221` |
| Report validation/publication | `opencode-digest:91–143, 222–237` |
| Session binding and accepted receipt construction | `opencode-digest:243–279` |
| Macro dispatch and acceptance instructions | `macro.md:98–101` |

These references describe the inspected source snapshot; implementation work should recheck line locations against its actual base before relying on them as regression evidence. The current schema's absence of commit provenance is visible directly in the table columns at lines 167–172 and receipt fields at lines 275–276.

## 2. State model: computed values versus stored state

Do not conflate an observed fingerprint with a durable receipt. **COMPUTED** denotes a value or comparison made at an operation boundary; **STORED** denotes database state. Revocation dominates all active dispatch states. “Latest task revision” is calculated across stored dispatches; the stale-revision annotation is an error context, not a new durable lifecycle state.

| State / annotation | Class | Meaning and evidence |
|---|---|---|
| unbound | STORED | Current ticket exists, no session, no receipt, `revoked=0`; source state formatter lines 152–159. |
| bound | STORED | Session recorded, no receipt, `revoked=0`; bind update lines 243–254. |
| accepted | STORED | Receipt field is present; receipt write lines 275–278. |
| revoked | STORED flag | `revoked=1`; it dominates the formatter and ticket validity checks, lines 154–156 and 220–221. |
| stale-revision | COMPUTED annotation | Requested ticket revision is older than maximum stored task revision; rejected with active revision context, lines 192–195. |
| candidate-changed | COMPUTED annotation | Current default fingerprint differs from ticket input at ticket creation or acceptance; error only, lines 203–204 and 271–272. |
| candidate fingerprint | COMPUTED | Current tool computes default HEAD-bound or `--evidence` scoped fingerprint; neither is persisted as a separate observation. Lines 21–76. |
| proposed commit-provenance eligibility | PROPOSED | Optional caller-supplied commit may be recorded as `UNVERIFIED`; it neither gates acceptance nor asserts commit authenticity. Not a current state/field. |

In text: `unbound → bound → accepted`; `unbound` or `bound → revoked`; a ticket may also fail a computed stale-revision or candidate-changed check without changing stored state. Proposed provenance eligibility is orthogonal metadata, not a lifecycle state. Replacement must preserve prior dispatch history rather than erase it.

## 3. Ten-stage transition audit

“Tool refs” refer to the current script; “gap” is a current limitation, not a proposed behavior.

| Stage | Preconditions / current action | Tool line refs | Current failure or gap |
|---|---|---|---|
| Candidate creation | Candidate files exist in a Git worktree; caller chooses declared paths. | 21–27, 44–75 | No candidate snapshot object is created. Unscoped files and no-path dispatches are not bound to a candidate. |
| Fingerprint | Compute default or explicit `--evidence` digest. | 21–76, 285–287 | Default binds absolute root + HEAD; evidence mode still binds absolute root. No mode is stored with input. |
| Evidence attach | Ticket receives input and optional paths/decision IDs. | 192–204, 298–302 | Decisions require paths, but paths are optional generally; paths do not encode evidence quality. |
| Critic verdict | External workflow returns a verdict/report, if any. | 111–143, 222–237 | Tool validates report content when submitted, but has no mandatory Critic kind or verdict lifecycle. |
| Verify verdict | Decision rows are published and checked against registered IDs. | 111–143, 222–237 | An empty decisions list skips Verify entirely; cross-review without D is not detected. Report can validate while ordering/workflow is wrong. |
| Receipt registration | `ticket` stores revision/input/paths/decisions; binds session separately. | 167–183, 192–212, 243–254 | No commit column, fingerprint mode, kind, or append-only dispatch history. Replace can overwrite prior row. |
| Receipt acceptance | Current ticket and session match; paths/final report checks pass; receipt inserted. | 257–279 | Acceptance recomputes default fingerprint; repeat accept errors; receipt lacks commit and mode. No commit-order invariant. |
| Commit | Repository commit occurs outside this tool. | No commit handler; nearest receipt DB commit at 277–278 | Commit success/failure and relation to receipt cannot be represented or validated. |
| Post-commit validation | No current tool transition. | None | No post-commit hook/check; no binding of receipt to resulting commit. |
| Report publication | `publish-report` validates rows and publishes ticket/hash-named JSON. | 91–124, 222–237 | Publication is content-addressed and non-overwriting, but can happen before acceptance; required only when decisions exist. |

### Transition reading rules

The table is intentionally not a generic workflow prescription. “Candidate creation” and “commit” are external events; the audited script only fingerprints files and records a dispatch/receipt. “Evidence attach” is represented by registered paths, decisions, and later report publication, not by a durable evidence object. “Critic verdict” is not a first-class tool event. At publication time, a report may contain FAIL/BLOCKED rows and yield `NOT_PASS`; acceptance re-validates the report and requires all rows PASS, so an accepted Verify receipt represents all-PASS decision rows. The proposed v3 contract must preserve those distinctions.

A stale-revision failure is evaluated only when a ticket is requested and a later revision exists. A candidate-changed failure is evaluated only when paths are present and the default digest differs. Neither diagnostic itself changes receipt state. Current `status` reads the current `(task, stage)` row; because replacement can erase the old row, status is not a historical query until D4 is implemented.

## 4. E1–E8 invariant results and approved resolution

“ENFORCED / PARTIAL / NOT” describes only the current implementation. Resolution is the approved v3 contract, not a claim about shipped code.

| Invariant | Current result | Exact gap | Approved resolution |
|---|---|---|---|
| E1 Candidate immutability | PARTIAL | Default input binds HEAD plus scoped files when paths are supplied (21–76, 203–204, 271–272), but no-path stages are unchecked; absolute root is part of digest. | CONTENT_V1 content identity; declared scope; explicitly retain residual that no-path dispatches are not candidate-bound. |
| E2 Receipt binding | PARTIAL | Ticket stores input/paths/decisions; receipt stores ticket/session/report/input/decisions (167–172, 181–183, 275–276), but no commit, mode, or explicit paths in receipt. Input is root-bound. | Bind acceptance to content identity; optional commit only as `UNVERIFIED` provenance; store identity mode per row. |
| E3 Required evidence | PARTIAL | Report/decision checks exist (111–143, 261–274), but `decisions == []` bypasses them and Verify kind is absent. Reports are forbidden for empty decisions (269–270); live xrv (cross-review) can be orphaned from D. | Require explicit kind for new dispatch; `kind=verify` requires decisions and validated report; reject missing kind; legacy rows become `LEGACY_UNKNOWN`. |
| E4 Ordering | NOT | No commit concept or ordering gate; only implicit default-fingerprint HEAD drift can reject after HEAD advances. | Acceptance is content-based; optional provenance is unverified; no commit gate; accept may precede or follow commit. |
| E5 Idempotency | PARTIAL | Ticket registration creates a new UUID; repeat acceptance errors instead of returning same receipt (207–212, 259–260). | Idempotent acceptance keyed by ticket/session/optional-commit; exact retry returns same receipt; conflicting retry rejected; absent and supplied commit distinct. |
| E6 Failure attribution | PARTIAL | Candidate/report failures remain errors without receipt; commit failure is unrepresentable; accepted-but-lost output can be recovered via status (217–219, 259–279). | Preserve status-first recovery; commit failure has no receipt failure state because commit is not a gate; acceptance retry is idempotent. |
| E7 Historical preservation | PARTIAL | Published report names are content-addressed and conflicts reject (91–108), but `INSERT OR REPLACE` can erase prior dispatch/receipt (208–210). | Keep append-only `dispatch_history` for superseded dispatches. Snapshot each affected row once in the supersession transaction before revocation or replacement. Preserve history and existing receipt/report bytes. |
| E8 Reconciliation | NOT | Accept hardcodes default `fingerprint(paths)` (271); no mode column; digest includes absolute root; after HEAD moves, recomputation cannot reproduce an earlier accepted identity. | Persist identity mode; CONTENT_V1 excludes absolute root and HEAD, includes root commit and scope; legacy rows stay LEGACY_HEAD_V1 and are never reinterpreted. |

### Invariant classification key

- **ENFORCED** would mean the current implementation checks the invariant at every applicable transition and persists enough state to reconcile it later.
- **PARTIAL** means at least one guard exists, but a stated bypass, missing state field, or scope gap prevents the full invariant.
- **NOT** means the invariant is not represented or checked by the current tool.

No E1–E8 invariant is classified ENFORCED in full. This is deliberate: local guards around fingerprints, reports, and sessions are useful but do not add missing lifecycle states or provenance fields. The resolution column is the approved design target only.

## 5. Approved receipt contract (v3/v4 migration)

This section records the approved design decisions for a separate implementation task. It is not a report of current capabilities.

### Decision register

| Decision | Normative requirement | Explicit non-requirement |
|---|---|---|
| D1 | Additive SQLite migration through `user_version=3` to `user_version=4`. V3 adds mode, kind, and `dispatch_history`. V4 adds `validated_report` to history where absent. Historical receipt JSON and report bytes are preserved across v2→v3→v4. | No reinterpretation or in-place normalization of legacy receipts. |
| D2 | New content identity follows CONTENT_V1 definition; legacy rows retain LEGACY_HEAD_V1. | No identity guarantee for non-Git or root-rewritten repositories. |
| D3 | Optional commit recorded as `UNVERIFIED` caller provenance only. | No commit gate, verification claim, or commit-failure lifecycle state. |
| D4 | V3 adds append-only `dispatch_history` for superseded dispatches. Each affected row is snapshotted once in the supersession transaction before revocation or replacement. V4 uses `PRAGMA table_info` to add `validated_report` only if absent and preserves existing history rows. | No history deletion or receipt/report byte rewrite. |
| D5 | Identical acceptance retry returns same receipt; conflicting retry rejected. | No blind retry under a new ticket or silently normalized optional commit. |
| D6 | Every new dispatch declares kind; Verify requires decisions and validated report. | No inferred kind for legacy rows; they remain `LEGACY_UNKNOWN`. |

### CONTENT_V1 composition and interpretation

The logical inputs are, in order:

1. Git object format identifier.
2. Root commit ID (not the moving worktree HEAD).
3. Declared relative path set, canonicalized deterministically.
4. Scoped content representation for those paths.

The digest must be deterministic for equivalent declared inputs and must not include the absolute checkout/worktree root. Exact byte encoding, canonicalization, file-type handling, and digest framing are implementation details that need explicit vectors and independent review; this audit does not invent those mechanics.

A changed root commit changes the lineage component even when the selected files happen to match. Conversely, worktrees/clones sharing root commit, scope and scoped content intentionally share identity. This is a content identity under a repository lineage, not a global artifact identifier or proof of provenance.

### Migration and compatibility behavior

1. Migration is additive through `user_version=3` to `user_version=4`. V3 adds identity mode, kind, and `dispatch_history`. V4 ensures `dispatch_history` has `validated_report` (delivered `scripts/opencode-digest:208–225`).
2. Existing v2 dispatch rows receive `LEGACY_HEAD_V1` as their identity mode; existing rows with no kind receive `LEGACY_UNKNOWN`. V3 history rows are preserved when upgrading.
3. Existing v3 databases upgrade cleanly to v4. The migration inspects `PRAGMA table_info(dispatch_history)` and runs `ALTER TABLE ... ADD COLUMN` only if `validated_report` is absent. This makes the column addition idempotent.
4. Existing receipt JSON and published report files remain byte-for-byte as found across v2→v3→v4. No migration serializes them into a new format.
5. A migration interruption must be transactionally recoverable and rerunnable without duplicating history snapshots or changing retained bytes.
6. New dispatch creation requires explicit kind and new identity semantics. Legacy behavior is isolated by stored mode rather than inferred from the current caller.
7. Implementation should report unsupported source schema versions without partial mutation.

### Acceptance and history behavior

Acceptance verifies the declared candidate against the dispatch's persisted identity mode. For CONTENT_V1 this comparison is independent of current HEAD movement when root commit and scoped content are unchanged. Acceptance stores optional commit provenance only as unverified input, and does not wait for, require, or validate a commit.

Status is the recovery primitive. On uncertain command result, inspect current dispatch and receipt before retrying. An identical retry must return the already persisted receipt; changed session or changed optional-commit presence/value is a conflict. The distinction between omitted commit and a supplied commit is part of the idempotency key, even if the value is unverified.

`dispatch_history` is an append-only record of superseded dispatches. Snapshots are appended only during supersession. A same-revision explicit `--replace` snapshots the outgoing row, as does reissuing a ticket over an already-revoked row. A revision bump snapshots the prior task rows it revokes and any row it replaces, once per affected row in that transaction. Each snapshot precedes the corresponding revocation or replacement. History rows are never deleted, and existing receipt JSON and report bytes are never rewritten. See delivered `scripts/opencode-digest:228–237, 248–283`.

`bind` sets the session, the first `accept` sets the receipt, and direct `revoke` sets the revoked flag on the current row in place. These transitions append no history snapshot. `status` shows the current row, including its receipt and revoked flag, plus the history count. `status --history` lists supersession snapshots for the stage. See delivered `scripts/opencode-digest:239–246, 286–294, 313–364`.

### Stage-kind and macro workflow consequences

New dispatch callers must select a kind explicitly. `verify` has a strong minimum evidence contract: non-empty decision IDs plus a validated report attached to the ticket. A successful report publication alone is not acceptance. The current contract already requires all decision rows PASS at acceptance, and v3 preserves that requirement. Existing stage rows are not guessed to be Critic or Verify.

Macro instructions at `opencode/agents/macro.md:98–101` must be updated to describe the new path, not merely append flags to the current sequence:

- choose `--kind` at dispatch and carry the ticket/kind in the notification;
- calculate and accept using content identity, not HEAD-bound default identity;
- query status before any uncertain retry or replacement;
- use non-destructive replacement with history retention;
- preserve the “accept before commit” workflow learning without describing it as a commit requirement;
- distinguish verified decisions from a published but NOT_PASS report.

### Identity and migration

- **CONTENT_V1** consists of Git object format, root commit ID, declared relative paths, and scoped content. It excludes absolute worktree root and mutable HEAD. Same root commit plus same declared paths and content yields the same identity across worktrees.
- **LEGACY_HEAD_V1** labels existing rows and preserves their prior interpretation. Existing fingerprints are never silently reinterpreted as CONTENT_V1.
- **D1 — additive migration:** advance SQLite from v2 through `user_version=3` to `user_version=4`. Preserve existing rows and historical receipt JSON and report bytes throughout. Existing v3 databases upgrade directly to v4.
- **D2 — content identity:** use CONTENT_V1 as defined above. Non-Git repositories and root-rewritten repositories are excluded (residual). Clones/forks sharing the same root commit intentionally share identity.

### Provenance, history, and recovery

- **D3 — optional commit provenance:** acceptance is content-based. A supplied commit is stored as caller-provided `UNVERIFIED` provenance. It is not validated, is not an acceptance gate, and there is no commit-failure state. Acceptance may occur before or after commit.
- **D4 — dispatch history:** keep append-only `dispatch_history` for superseded dispatches. Snapshot each affected row once before revocation or replacement in the same transaction. Binding, first acceptance, and direct revocation update the current row in place. V4 adds `validated_report` to history where absent and retains existing rows. `status` shows current state plus history count. `status --history` lists supersession snapshots. Preserve existing receipt JSON and report bytes.
- **D5 — idempotent acceptance:** status-first recovery remains the workflow. Retrying identical ticket, session, and optional commit returns the same receipt. A conflicting retry is rejected. “Commit absent” and “commit supplied” are distinct retry inputs.

### Stage kind and macro workflow

- **D6 — stage kind:** explicit `--kind` is required for every new dispatch. `--kind verify` requires registered decisions and a validated report. Existing rows migrate as `LEGACY_UNKNOWN`; missing kind on new dispatch is rejected.
- Update `opencode/agents/macro.md:98–101`: require explicit kind, use content-based acceptance, status-first recovery, and non-destructive replacement. Do not imply historical provenance was repaired.
- Replacement creates history rather than destructive overwrite. Reports remain content-addressed and byte-preserved.

## 6. Failure-injection matrix

These are implementation acceptance expectations, not tests already run. “Preservation” covers both durable receipt/history and report bytes; record state after each injected interruption, not just command exit status.

For every case, capture the row returned by `status`, the relevant history listing, the receipt bytes (if present), and report SHA-256 before and after. A successful process exit is insufficient evidence of a correct transition. Where rejection is expected, inspect the database after the command and confirm it did not partially mutate dispatch/history. For simulated crashes, distinguish a transaction committed before output loss from one rolled back before commit.

| # | Injected case | Expected persisted state | History / byte-preservation expectation |
|---:|---|---|---|
| 1 | Accept before commit | One accepted receipt; optional commit absent. | Later commit does not mutate receipt; report bytes unchanged. |
| | | **Observe:** status immediately after acceptance, then after repository commit. | **Require:** same receipt bytes and identity both times. |
| 2 | Commit failure after acceptance | Accepted receipt remains; no fabricated commit-failure state. | History unchanged; receipt/report bytes unchanged. |
| | | **Inject:** force repository commit failure after receipt acceptance. | **Require:** acceptance remains valid; no synthetic rollback claim. |
| 3 | Missing D on Verify | Dispatch rejected or remains unaccepted; no receipt. | Existing current dispatch/history and reports unchanged. |
| | | **Inject:** attempt Verify dispatch without decision IDs/report. | **Require:** kind/decision validation blocks acceptance. |
| 4 | Candidate mutation in declared scope | Acceptance rejected; no receipt; current dispatch remains recoverable. | No history loss; report bytes unchanged. |
| | | **Inject:** alter a scoped byte after ticket creation. | **Require:** status still identifies current ticket and no accepted receipt. |
| 5 | HEAD movement with same scoped content | CONTENT_V1 acceptance succeeds; content identity stays the same. | Existing legacy row remains LEGACY_HEAD_V1; no receipt rewrite. |
| | | **Inject:** advance HEAD without changing declared scoped content. | **Require:** content identity stable; legacy interpretation unchanged. |
| 6 | Duplicate identical acceptance | Same receipt returned; exactly one logical acceptance. | History count is unchanged. Receipt bytes are identical. |
| | | **Inject:** retry same ticket/session/commit tuple after lost output. | **Require:** byte-identical receipt and unchanged history count. |
| 7 | Duplicate ticket registration / replacement | Explicit replacement rules apply; prior row retained in history once. | No existing receipt/report byte rewrite or deletion. |
| | | **Inject:** replace an existing dispatch, including one with receipt. | **Require:** prior row appears exactly once in append-only history. |
| 8 | Stale candidate/task revision | Reject stale operation; do not mutate current row or accepted receipt. | History count and report bytes unchanged. |
| | | **Inject:** request older revision or candidate after a newer one exists. | **Require:** rejection leaves current and history state intact. |
| 9 | Missing required evidence/report | Verify remains unaccepted; no receipt. | Current dispatch remains visible; existing reports untouched. |
| | | **Inject:** omit report or required evidence rows for Verify. | **Require:** no acceptance; reports already published remain byte-identical. |
| 10 | Corrupted digest/identity data | Fail closed; do not accept or silently reinterpret; preserve diagnosable stored bytes. | History and reports remain byte-identical; no destructive repair. |
| | | **Inject:** corrupt an input identity or stored digest representation. | **Require:** failure is explicit and no migration rewrites the evidence. |
| 11 | Historical rows / migration compatibility | V2 databases reach v4 through v3. Existing v3 databases upgrade directly to v4. Legacy rows load as LEGACY_HEAD_V1 (kind LEGACY_UNKNOWN). | Receipt JSON and report bytes are preserved. Existing history rows retain their IDs. |
| | | **Inject:** migrate a v2 database with receipts and reports and a v3 database with existing history rows. | **Require:** compare raw bytes and verify unique history IDs. |
| 12 | Interrupted lifecycle recovery (before/after DB commit, lost output) | Query status first; committed acceptance returns same receipt on retry; uncommitted attempt leaves no receipt. | Acceptance leaves history unchanged. Report bytes are preserved. |
| | | **Inject:** terminate around transaction commit and suppress command output. | **Require:** status-first recovery resolves outcome without blind new identity. |

### Matrix interpretation

The 12 cases exercise different boundaries and should remain independently identifiable in an implementation test suite. Cases 1–2 separate receipt acceptance from repository commit outcome. Cases 3 and 9 verify that a Verify stage cannot evade evidence requirements. Cases 4–5 distinguish content mutation from unrelated HEAD movement. Cases 6–7 check idempotency versus replacement history. Cases 8–10 cover stale input and fail-closed validation. Cases 11–12 cover migration and crash recovery.

For every case, preserve raw before/after artifacts outside the repository test fixture as permitted by the implementation task. Compare receipt/report bytes directly; parsed JSON equality alone cannot detect serialization rewrites. Record history IDs and row counts so duplicate snapshots and accidental erasure are visible.

## 7. Residuals and explicit non-claims

- CONTENT_V1 is bound to root-commit lineage, not globally unique identity. Matching root commit, declared paths, and content intentionally produces matching identity even across clones/forks.
- Non-Git repositories and repositories whose root identity is rewritten are excluded from CONTENT_V1 guarantees.
- A no-path dispatch is not candidate-bound; a receipt cannot establish candidate immutability where no scope was declared.
- Existing receipts cannot gain retroactive commit evidence. The design must not suggest otherwise or rewrite old receipt bytes to imply it.
- History-ID uniqueness and byte-preservation through migration, replacement, retry, and interruption remain implementation properties to test explicitly.
- The v6 incidents are historical observations; this design does not repair or reclassify their provenance.
- Optional `UNVERIFIED` commit provenance is a caller assertion only. It must not be presented as verified repository state, commit success, or proof that acceptance preceded/followed a commit.
