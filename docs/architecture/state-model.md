---
as_of: 2026-12-13
baseline: "dae1f6f7ac7336fdf2c66e12c5653a40a64af53f"
method: "Read every cited function at baseline and separate stored state from computed predicates. A machine is listed only when the baseline contains the code (or the out-of-repo artifact) that writes its states. For each transition the table names the function that performs it and the write that makes it durable; a transition with no durable write is labelled as visibility-only. State names are this document's labels, not identifiers in the code."
scope: "Eleven state machines that hold or publish molt state: workspace edit session, generation/branch pointer, kernel transaction journal, unknown-result recovery, tree slot publication, project mode, project drafts, adapter dispatch claim, external evidence receipt, the M4 Run binding design, and the synthetic F08 seal reference."
does_not_own:
  - "Phase gates, thresholds, and phase status → [long-term architecture](../roadmap/long-term-architecture.md)"
  - "Dated audit and status records → [recovery records](../recovery/)"
  - "Layer boundaries, component responsibilities, and state ownership → [architecture map](architecture-map.md)"
  - "Ordered durability points and non-atomic boundaries → [data flow](data-flow.md)"
  - "Invariant enumeration and what each test proves → [invariant map](invariant-map.md)"
  - "ADR rationale and unrecorded decisions → [decision log](decision-log.md)"
---

# State Model

## Reading rule

Two distinctions govern every table below.

1. **Stored versus computed.** A *stored* state is a byte pattern that survives process
   death. A *computed* condition is derived at read time and has no durable representation.
   Conflating the two produces false recovery claims, because a computed condition cannot
   be reconciled after a crash. The same split is made for the external receipt tool in the
   F09 audit, `origin/feat/f09-receipt-lifecycle:docs/research/evidence-receipt-lifecycle-audit.md:55-72`
   ("State model: computed values versus stored state").
2. **Kernel versus application.** A kernel state is one whose transition writes a file under
   the kernel state root and is performed under the writer lock
   (`crates/molt-kernel/src/log.rs:29-41`). Everything under `molt/` and `adapters/` is an
   application-layer state machine; it may *call* the kernel, but its own states are not
   kernel states and surviving a crash in one does not imply the other (see
   [Reconciliation](#reconciliation)).

**Path shorthand.** `state.rs`, `log.rs`, `cas.rs`, `manifest.rs`, `lib.rs`, and `main.rs`
without a directory mean `crates/molt-kernel/src/<name>`; `ipc_e2e.rs` means
`crates/molt-kernel/tests/ipc_e2e.rs`; `claim.py` means `adapters/conformance/claim.py`;
`orchestrator.py`, `record.py`, and `transport.py` mean `adapters/opencode/<name>` unless the
sentence names the codex adapter; `run-contract.md` means `docs/research/run-contract.md`;
`opencode-digest` means `feisama-base@5221491 scripts/opencode-digest`;
`evidence-receipt-lifecycle-audit.md` means
`origin/feat/f09-receipt-lifecycle:docs/research/evidence-receipt-lifecycle-audit.md`. Every
shorthand expands to one file, so each citation is a single `path:line`.

Status tokens use the closed vocabulary; `IMPLEMENTED` means the transition code exists and
at least one test exercises it at the stated scope, not that the whole machine is
independently verified. `EXECUTED` refers to the baseline suite run recorded in
[repository state](../recovery/v8-repository-state.md):110-115; this pass cites that run and
did not re-execute it.

## SM1 — Workspace / edit session

**Storage.** `<workspace>/project-session.json`, created with mode `0600` through a
temporary file, `fsync`, and same-directory `rename` (`molt/project_cli.py:251-269`). The
file is read only through `O_NOFOLLOW` (`molt/project_cli.py:173-185`). A non-blocking
exclusive `flock` on `<workspace>/project-session.lock` serialises commands
(`molt/project_cli.py:188-195`).

| Stored state | Byte pattern | Where |
| --- | --- | --- |
| `absent` | no `project-session.json` | `molt/project_cli.py:243-244` |
| `active` | session JSON with `project, edit, branch, head, generation, baseline` and no `pending` | `molt/project_cli.py:539-543` |
| `pending` | the same object plus a `pending` record carrying `request_id` and the pre-commit baseline | `molt/project_cli.py:601-603` |

| Computed condition | Predicate | Where |
| --- | --- | --- |
| `dirty` | captured fingerprints differ from `baseline` | `molt/project_cli.py:277-278` |
| `identity_mismatch` | stored `project` differs from the configured identity hash | `molt/project_cli.py:247-248` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| absent → active | `project begin` with no dirty tree | `Project.begin` | `Project._write` (`molt/project_cli.py:543`) |
| active → pending | `save` prepares a commit intent | `Project.save` → `prepare` callback | `_write` of the pending record (`:602`) |
| pending → active | kernel result matches the intent; `Project._settle` drops `pending` | `Project._settle` | `_write` (`:621-625`) |
| pending → active (`not_found`) | recovery proves the request never committed | `Project.recover` | `_write` without `pending` (`:632-636`) |
| active → active | `promote` updates the head after a draft commit | `Project.promote` | `_write` of a new session head |

**Persistence boundary.** One file, one `rename`. The lock is advisory and the file is
`O_NOFOLLOW`, so an unprivileged same-UID process can still rewrite it; this is a
cooperative workflow guard, not an authorisation boundary (`docs/architecture.md:47-51`).

**Illegal transitions.**
- Writing a session whose `project` identity differs from the configured roots/files is
  rejected (`molt/project_cli.py:247-248`).
- Any command that would commit while `pending` exists raises `RecoveryRequired`
  (`molt/project_cli.py:275-276`).
- `save` while `dirty` raises `VersionConflict` (`molt/project_cli.py:277-278`).

**Failure states.** `pending` with a lost response. The session cannot advance until
`Project.recover` queries the original request ID (`molt/project_cli.py:627-638`).

**Recovery.** `recover` delegates to the version broker with the stored `request_id`
(`molt/project_cli.py:634`); a `None` result clears `pending` and reports `not_found`.
It never mints a new ID.

**Tests.** `tests/test_project_cli.py`; pending-intent recovery is exercised through the
same broker path in `tests/test_project_trees.py`.

**Status:** `IMPLEMENTED`. **Tier:** SOURCE-READ + EXECUTED.

## SM2 — Snapshot / generation / branch pointer

**Two stores, one identity.** The kernel stores `refs/current.json` — a five-field pointer
`{generation, manifest_hash, log_seq, log_hash, committed_at}` (`state.rs:138-179`,
`:122-124`). Branch names are *not* in the kernel: they live in the application `index.json`
inside a manifest (`molt/versioning.py:201-211`). A branch head is therefore an application
pointer to a kernel manifest, and the two can be read at different generations.

| Stored state | Byte pattern | Where |
| --- | --- | --- |
| `uninitialised` | no `refs/current.json` | `state.rs:131-137` |
| `generation N` | pointer with `generation=N` | `state.rs:177` |
| `branch head` | `index["branches"][name] = snapshot` inside the manifest | `molt/versioning.py:291` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| uninitialised → N=1 | first `commit` | kernel writer lock (`state.rs:292-344`) | `atomic_write(refs/current.json)` (`:340`) |
| N → N+1 | `generation.commit` with a new `(manifest_hash, ts)` | kernel | same (`:338-340`) |
| N → N+1 (older manifest restored) | `rollback` re-commits an older manifest as a new generation | kernel `commit_locked` (`state.rs:428`) | new generation carrying the older manifest; the pointer is never decremented |
| head → other head | `activate` / `switch` | broker under `broker.lock` (`molt/versioning.py:280-300`) | new generation whose index carries the new head |

**Persistence boundary.** `current` is a single atomic file write; a reader sees the old or
the new pointer, never a partial one. Because the branch head is inside the manifest, the
head and the pointer become durable together for a given generation, but a broker crash
between `index` edits and `commit` leaves the head unchanged (the commit is the only point).

**Illegal transitions.** The kernel refuses a commit whose `previous` is not the last
confirmed record (`state.rs:191`, checked again in recovery `:257-264`). A broker operation
whose `expected` generation or head differs is rejected as stale
(`molt/versioning.py:192-199`; `molt/project_cli.py:377-380`).

**Failure states.** `current` ahead of the log or vice versa: recovery returns
`current conflicts with confirmed history` (`state.rs:278-280`) and `audit` refuses
(`state.rs:558-560`). There is no silent rewind.

**Recovery.** `recover_locked` recomputes `latest` from the confirmed log and rewrites
`current` only when a matching journal proves the intent (`state.rs:265-270`).

**Tests.** `crates/molt-kernel/src/state.rs:782` (`commits_are_monotonic_and_idempotent`);
`crates/molt-kernel/tests/ipc_e2e.rs:267`; `tests/test_kernel_transactions.py:131`.

**Status:** `IMPLEMENTED`. **Tier:** SOURCE-READ + EXECUTED.

## SM3 — Kernel transaction journal

The journal is the only durable record of an in-flight commit. It has five fields
(`state.rs:334`, validated at `:236-246`). There is no `aborted` state on disk: the journal
is deleted after use (`state.rs:274`, `:341`) and its absence means "no transaction in
flight", not "aborted".

| Stored state | Byte pattern | Where |
| --- | --- | --- |
| `idle` | no `tx/journal.json` | `state.rs:277-281` |
| `journal_open` | journal present, no confirmed record with its `request_id` | `state.rs:252-254` |
| `journal_committed` | journal present, confirmed record matches its request ID, request hash, previous pointer, manifest hash, and generation | `state.rs:255-264` |
| `inconsistent` | journal present and any field, `current`, or `latest` disagrees | `state.rs:256-263`, `:271-272` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| idle → journal_open | `commit_locked` persists the intent before touching the log | `State::commit_locked` | `atomic_write(tx/journal.json)` (`state.rs:336`) |
| journal_open → journal_committed | `log.append` fsyncs the record and renames HEAD | `Log::append` | segment `sync_all` + HEAD `rename` + dir `fsync` (`log.rs:209`, `:232-234`) |
| journal_committed → idle | `current` is rewritten to `latest`, journal unlinked | `recover_locked` / `commit_locked` | `atomic_write(current)`, `remove_file`, `sync_dir` (`state.rs:266-275`, `:340-342`) |
| journal_open → idle | recovery proves no confirmed record and `current == previous == latest` | `recover_locked` | `remove_file` + `sync_dir` (`state.rs:271-275`) |
| any → inconsistent | conflict detected | `recover_locked` | none — the call errors (`state.rs:263`, `:272`, `:279`) |

**Persistence boundary.** The confirmation point is the HEAD rename plus directory fsync,
not the log-segment fsync ([transaction state machine](../research/v2-transaction-state-machine.md):51).
A crash after segment fsync but before HEAD rename leaves unconfirmed bytes that recovery
truncates (`log.rs:164-182`); `audit` refuses them rather than repairing (`log.rs:155-161`).

**Illegal transitions.** Writing the log without the lock is refused by the lock identity
check (`log.rs:169-174`). Reusing a journal whose record exists but whose hash differs is
rejected, not overwritten (`state.rs:256-263`). There is no code path that deletes a
confirmed log record.

**Failure states.** `inconsistent` is terminal until an operator acts: `commit`,
`request_status`, `audit`, and `gc` all run recovery first and fail
(`state.rs:348`, `:355`, `:550-563`, `:434`).

**Recovery.** `recover_locked` performs, in order: version check (`:223`), truncate beyond
HEAD (`log.rs:164-182`), chain verification (`log.rs:107-151`), payload presence
(`state.rs:212-221`), commit monotonicity and manifest presence (`state.rs:180-210`), then
journal/current/latest reconciliation (`:231-283`).

**Mermaid — observable journal configurations.** The diagram models what the files look
like, because the code has no state identifiers.

```mermaid
stateDiagram-v2
    [*] --> idle: init (Log::init, log.rs:67) with HEAD at GENESIS
    idle --> journal_open: atomic_write tx/journal.json (state.rs:336)
    journal_open --> journal_committed: log.append — segment fsync, HEAD rename, dir fsync (log.rs:209,232,234)
    journal_committed --> idle: rewrite current to latest, unlink journal (state.rs:266-275)
    journal_open --> idle: no confirmed record and current==previous==latest, unlink journal (state.rs:271-275)
    journal_committed --> inconsistent: journal field / current / latest mismatch (state.rs:256-263)
    journal_open --> inconsistent: current!=previous or current!=latest (state.rs:271-272)
    inconsistent --> [*]: every mutating entry point errors until manual repair
```

What it omits: the object and manifest uploads that precede the journal (they are not
transactional and leave collectable objects, `state.rs:432-544`); the `preparing`,
`prepared`, and `aborted` labels from [ADR-0015](../decisions/0015-v2-kernel.md):66-71,
which have no persistent representation in the code; crash timing between `current` rename
and journal unlink; and any concurrency interleaving (the lock serialises it).

**Tests.** `crates/molt-kernel/src/state.rs:860`
(`recovery_handles_uncommitted_and_confirmed_journal`), `state.rs:886`
(`corrupted_journal_and_pointer_fail_closed`); `tests/test_kernel_transactions.py:131`.

**Status:** `IMPLEMENTED`. **Tier:** SOURCE-READ + EXECUTED.

## SM4 — Unknown-result recovery

This machine stores nothing. Its states are the answers of a query over SM3 history plus
the caller's own uncertainty.

| State | Meaning | Where |
| --- | --- | --- |
| `unknown` | the caller did not observe a result; the kernel may or may not have committed | [kernel CLI](../operations/kernel-cli.md):34-36; [external integration](../operations/external-integration.md):43-44 |
| `committed` | a confirmed record carries the request ID | `state.rs:358-362` |
| `not_found` | recovery succeeded and no confirmed record carries the ID | `state.rs:363` |
| `unresolved` | recovery itself failed | `state.rs:354-355` (error propagates) |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| unknown → committed | `request_status(id)` after recovery | kernel | none; the read may rewrite `current` during recovery (`state.rs:355`) |
| unknown → not_found | same | kernel | none |
| unknown → unknown | retry under a **new** ID | caller | forbidden: `not_found` carries `retry_with_same_request_id: true` (`state.rs:363`) |
| committed → committed | re-commit with the same ID and parameters | kernel | none; returns the recorded result (`state.rs:311-321`) |

**Persistence boundary.** None of its own. `request_status` is explicitly *not* a
zero-write forensic interface: it runs recovery first (`state.rs:355`), which can rewrite
`current`. The same warning is recorded for the CLI in
[kernel CLI](../operations/kernel-cli.md):36.

**Illegal transitions.** Treating `not_found` as proof that nothing happened, or reusing a
new request ID to "retry", is excluded by the returned flag and by ADR-0026
(`docs/decisions/0026-cross-request-id-dedup.md:19-23`).

**Failure states.** `unresolved` when the service is unavailable. The caller must stay
`unknown` rather than infer failure ([kernel CLI](../operations/kernel-cli.md):34-37).

**Recovery.** Query under the original ID; on `committed`, verify the result's manifest and
parameters; on `not_found`, replay the *same* ID, manifest, and `ts`.

**Tests.** `tests/test_kernel_transactions.py:170`
(`test_lost_response_queries_same_request_after_restart`);
`crates/molt-kernel/tests/ipc_e2e.rs:178`.

**Status:** `IMPLEMENTED`. **Tier:** SOURCE-READ + EXECUTED.

## SM5 — Tree slot publication

**Storage.** A fresh directory `molt-tree-*` under the export root, containing `preparing/`
and then `project/` (`molt/version_files.py:132-146`). Files are written `0400`, directories
`0500` for read-only exports (`:141-143`).

| Stored state | Byte pattern | Where |
| --- | --- | --- |
| `allocated` | empty slot directory | `molt/version_files.py:132` |
| `preparing` | `preparing/` populated, not yet renamed | `molt/version_files.py:133-143` |
| `published` | `project/` visible | `molt/version_files.py:144-145` |
| `abandoned` | slot left with `preparing/` only | implied by absence of `project/` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| absent → allocated | `mkdtemp` | `publish_tree` | directory create (directory entry not fsynced) |
| allocated → preparing | write contents and `chmod` | `publish_tree` | `write_bytes` + `chmod` |
| preparing → published | `stage.rename(published)` | `publish_tree` | one `rename` (`:145`) |
| preparing → abandoned | process exit or crash before the rename | none | none — the slot keeps `preparing/` and has no `project/` |

**Persistence boundary.** Visibility is atomic: a reader sees `project/` complete or absent.
Durability is *not* established in this path — there is no `fsync` of the files, the slot,
or the export parent, so a power loss can leave a published name whose contents were not
persisted. This is a real limitation of the baseline, not a documentation gap.

**Illegal transitions.** Publishing into a non-private or foreign-owned parent is rejected
(`molt/version_files.py:128-131`). A legacy v1 state root is rejected before the first write
(`:127`).

**Failure states.** `abandoned`: the slot occupies space and is invisible to the index; no
code reclaims it. `trees --check-metadata` can *observe* a missing or unreferenced slot but
does not authorise deletion (`docs/operations/project-state.md:265-300`;
`docs/architecture.md:52`).

**Recovery.** None in this layer. A caller re-publishes into a new slot.

**Tests.** `tests/test_project_trees.py` (publication, inventory, metadata check);
`tests/test_project_cli.py` (begin/export paths).

**Status:** `IMPLEMENTED`, with the durability gap stated. **Tier:** SOURCE-READ + EXECUTED.

## SM6 — Project mode

**Storage.** `<project-state>/mode.json` (`molt/project_state.py:24`), private write plus
directory sync (`:1876-1881`). Valid modes are `off`, `draft`, `auto`, `on`
(`molt/project_state.py:29`).

| Stored state | Byte pattern | Where |
| --- | --- | --- |
| `unset` | no `mode.json` | `molt/project_state.py:1842-1847` |
| `explicit` | `{format, mode, updated_at, actor}` | `molt/project_state.py:1864-1873` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| unset → explicit | `project mode set` | `ProjectState.set_mode` | `_write_private` + `_sync_dir` (`:1876-1881`) |
| explicit → explicit | same | same | same |
| explicit → unset | `project mode clear` | `ProjectState.clear_mode` | `unlink` + `_sync_dir` (`:1891-1895`) |

**Computed condition — effective mode.** Resolution order is CLI flag, then
`MOLT_PROJECT_MODE`, then `mode.json`, then policy file, then default
(`molt/project_cli.py:309-319`). The resolved source is reported; it is never stored.

**Persistence boundary.** One small JSON file; only the *explicit* layer is durable. The
effective mode can change without any write when an environment variable changes, so it
must never be cited as a durable fact.

**Illegal transitions.** Unknown modes are rejected in both the file and the environment
(`molt/project_state.py:1829-1831`; `molt/project_cli.py:303-307`).

**Failure states.** Corrupt `mode.json` makes the sidecar observation fail closed
(`ProjectStateCorrupt`), not "fall back to default" (`molt/project_state.py:60`).

**Recovery.** `clear_mode`, or repair the file. No automatic repair.

**Tests.** `tests/test_project_mode.py`.

**Status:** `IMPLEMENTED`. **Tier:** SOURCE-READ + EXECUTED.

## SM7 — Project drafts / promote

**Storage.** Draft metadata in `<project-state>/drafts/<id>.json` plus content blobs under
`blobs/<sha256>`, with an append-only sidecar audit record (`molt/project_state.py:2083-2100`);
the sidecar itself is a hash-chained JSONL (`:1913-1928`). Draft cap is `1_000`
(`molt/project_state.py:31`, `:1744-1745`).

| Stored state | Byte pattern | Where |
| --- | --- | --- |
| `none` | no draft record | `molt/project_state.py:2283-2288` |
| `draft` | `kind="draft"` record + `base` + `draft_sha256` | `molt/project_state.py:2083-2100` |
| `promoted` | `kind="promoted"` record with `draft_id`, `snapshot`, `generation` | `molt/project_state.py:2298-2316` |

| Computed condition | Predicate | Where |
| --- | --- | --- |
| `stale` | current generation or branch head differs from the draft's `base` | `molt/project_cli.py:377-380` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| none → draft | `project draft` | `ProjectState.draft` | meta + blobs + audit line |
| draft → promoted | `project promote` | `ProjectState.promote` → kernel commit → audit line | kernel commit, then sidecar append (`:2301-2317`) |
| draft → draft | promote with stale base | `check_base` raises; draft retained | none |

**Persistence boundary.** The kernel commit is durable *before* the promotion audit line is
appended. A crash between them leaves a committed generation with no `promoted` record; the
code then raises `kernel result received but project-state promotion audit failed`
(`molt/project_state.py:2318-2319`) rather than pretending success. The reverse ordering is
not used.

**Illegal transitions.** Promoting a draft whose files left the managed set is rejected
(`molt/project_cli.py:373-375`); promoting a stale draft is rejected and the draft kept
(`:377-380`).

**Failure states.** `promoted` without its audit line: the kernel is authoritative for the
snapshot, the sidecar for the rationale; they can disagree and neither rewrites the other.

**Recovery.** Re-read the generation and re-append the audit record deliberately; there is
no automatic reconciliation.

**Tests.** `tests/test_project_state.py`; `tests/test_project_cli.py`.

**Status:** `IMPLEMENTED`. **Tier:** SOURCE-READ + EXECUTED.

## SM8 — Adapter dispatch claim

Two artefacts, deliberately separate.

**Artefact A — the claim file** (`adapters/conformance/claim.py`). Exclusive create, four
fields, states `intent` and `sent` only (`claim.py:32`, `:65`). The module docstring states
the design rule: owner death leaves the claim spent even in `intent`, and there is no
release or reopen API (`claim.py:1-5`).

| Stored state | Byte pattern | Where |
| --- | --- | --- |
| `absent` | no claim file | `claim.py:19-20` (`ClaimMissing`) |
| `intent` | claim with `state="intent"` | `claim.py:106-110` |
| `sent` | claim with `state="sent"` | `claim.py:183` |
| `corrupt` | unparsable, duplicate field, or wrong field set | `claim.py:53-68` |

**Artefact B — the dispatch record** (`adapters/opencode/record.py`, written by
`orchestrator.execute`). Its `dispatch.state` moves `intent` → `sent_unknown` → `accepted`
(`adapters/opencode/orchestrator.py:192`, `:220`, `:225`), and the record is reserved with
`O_EXCL` before any send (`adapters/opencode/orchestrator.py:197-203`). The only send site is `:220`.

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| absent → intent | `claim.acquire` | adapter process | `O_EXCL` create + write (`claim.py:96-110`) |
| intent → sent | `claim.mark_sent` after the harness accepted the request | same owner only | in-place rewrite under `LOCK_EX` (`claim.py:175-189`) |
| intent → intent (blocked) | owner death or crash | none | none — file stays `intent`, unusable by another owner (`claim.py:3-4`) |
| absent → corrupt | partial write at the path | none | none — path stays occupied (`claim.py:184-185`) |
| record intent → sent_unknown | just before the single send | adapter | record rewrite (`orchestrator.py:219-220`) |
| record sent_unknown → accepted | harness returned a user-item identity | adapter | record rewrite (`:223-226`) |
| sent_unknown → spent | send failed or identity invalid | adapter | none; both claims stay spent (`:221-222`) |

**Persistence boundary.** The claim's create is the exclusion point; the record's `O_EXCL`
reservation is the durable-intent point. Marking the claim `sent` is *not* a harness receipt
(`claim.py:176`). The transport's partial-write path is explicitly ambiguous and never
retried (`adapters/opencode/transport.py:58-66`).

**Illegal transitions.** Reopening a spent claim, releasing a claim, or advancing another
owner's claim is rejected (`claim.py:181-182`). Overwriting an existing record path is
rejected with `dispatch_unknown` (`orchestrator.py:200-202`).

**Failure states.** `intent` blocked by owner death, `corrupt` claim, record reserved but no
send, `sent_unknown` with no harness identity. All leave the caller in `unknown`, never
`not_sent`.

**Recovery.** `status` reads the record; a restart cannot re-dispatch because the claim path
is occupied (`adapters/opencode/tests/test_l2.py:453`, `:463`).

**Mermaid — claim lifecycle.** Models artefact A only.

```mermaid
stateDiagram-v2
    [*] --> absent
    absent --> intent: acquire() O_EXCL create (claim.py:96-110)
    intent --> sent: mark_sent() by the same owner_token (claim.py:175-189)
    intent --> intent: owner death — file stays intent and no owner can advance it (claim.py:3-4)
    absent --> corrupt: partial or foreign file at the claim path (claim.py:184-185)
    sent --> sent: acquire() returns ClaimHeld (claim.py:27-28)
    corrupt --> corrupt: read() raises ClaimCorrupt (claim.py:53-68)
    sent --> [*]
    corrupt --> [*]
```

What it omits: the record artefact (`intent`/`sent_unknown`/`accepted`) and the terminal
`result`; any harness-side receipt; and the local-write authorisation, which is a separate
grant path, not a dispatch state.

**Tests.** `adapters/opencode/tests/test_l2.py:362`, `:374`, `:396`, `:413`, `:473`;
`adapters/conformance/tests/test_contract.py`.

**Status:** `IMPLEMENTED` at adapter scope; the absence of release/reopen is intentional
design, not a missing feature. **Tier:** SOURCE-READ + EXECUTED.

## SM9 — Evidence receipt (external)

**No owner in this repository.** The lifecycle belongs to `scripts/opencode-digest` in
`feisama-base` at commit `5221491`, not to molt. States are computed from columns of a
sqlite `dispatch` row: `revoked` if `revoked`, else `accepted` if `receipt`, else `bound` if
`session`, else `unbound` (`feisama-base@5221491 scripts/opencode-digest:178-179`).

| State | Meaning | Where |
| --- | --- | --- |
| `unbound` | ticket issued, no session bound | `opencode-digest:178-179` |
| `bound` | session bound to the ticket | `opencode-digest:178-179` |
| `accepted` | a report was accepted and a receipt recorded | `opencode-digest:178-179` |
| `revoked` | superseded or revoked | `opencode-digest:178`, `:314` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| absent → unbound | `ticket` | external tool | `INSERT OR REPLACE` (`:278`) |
| unbound → bound | `bind --session` | external tool | row update |
| bound → accepted | report publication validated | external tool | row update |
| any → revoked | `revoke`, or a newer revision supersedes | external tool | `UPDATE dispatch SET revoked=1` (`:314`) |

**Persistence boundary.** One current `dispatch` row plus an append-only `dispatch_history` table. At the pinned commit the current row is snapshotted into `dispatch_history` (`opencode-digest:268-277`) before the `INSERT OR REPLACE` (`:278`), and the history table is created by schema v3 with a v4 column added (`:211-225`). The F09 audit recorded the earlier revision (master `8227122`, 330 lines), where replacement could erase the prior row; that gap is fixed at the pin. The tool is outside this repository and was not run here.

**Illegal transitions.** Accepting a consumed dispatch, or accepting with pending decisions,
is refused (`opencode-digest:298-299`, `:145-148`). `status` is the recovery entry point by design.

**Failure states.** `accepted` with a lost output is recovered through `status`; there is no
receipt for a commit failure because commit is not a gate (F09 audit, `evidence-receipt-lifecycle-audit.md:95-108`, rows E5/E6).

**Recovery.** Status-first; never re-mint a ticket for an existing stage/revision.

**Tests.** 25 tests are claimed at the external commit; none was re-run here. Not in this
repository, so no local test path exists.

**Status:** `UNVERIFIED`. **Tier:** SELF-REPORTED.

## SM10 — M4 Run binding (design only)

No implementation. The lifecycle is defined in
[run contract](../research/run-contract.md):60-66 and is explicitly a research draft whose
fields, encoding, storage, and API are undecided (`run-contract.md:3`).

| State | Meaning | Where |
| --- | --- | --- |
| `requested` | stable identity accepted, binding not started | `run-contract.md:60` |
| `starting` | resolving a snapshot and attempting the unique binding | `run-contract.md:61` |
| `bound` | unique binding and valid reference established | `run-contract.md:62` |
| `running` | verifiable execution-start fact observed | `run-contract.md:63` |
| `completed` / `failed` | confirmed terminal outcome | `run-contract.md:64` |
| `unknown` | cannot confirm binding, dispatch, or terminal persistence | `run-contract.md:65` |
| `cancelled` | explicitly cancelled or terminated before start | `run-contract.md:66` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| requested → starting → bound | Run controller resolves and binds | application Run controller (not implemented) | none; no entity exists |
| bound → running → completed/failed | executor facts | application | none |
| any → unknown | unverifiable | application | none |

**Persistence boundary.** Defined as an application responsibility, not a kernel one
(`run-contract.md:50`). The kernel provides no Run table or API.

**Illegal transitions.** Terminal states must not restart; a binding must not be re-created
(`run-contract.md:68`, `:123`).

**Failure states.** Every "cannot confirm" branch resolves to `unknown`, never to a positive
claim (`run-contract.md:70`, `:82`).

**Recovery.** Query by original `run_id`/`dispatch_request_id`; never mint new identities
(`run-contract.md:121`).

**Tests.** None. `tests/` contains no Run entity.

**Status:** `DESIGN_ONLY`. **Tier:** SOURCE-READ.

## SM11 — F08 seal / partial tail (synthetic only)

**No runtime.** The reference checker exists only at commit `870f18b` on branch
`feat/f11-f08-plan-integrity` (`tests/f08_integrity_reference.py`, 185 lines, docstring:
"Offline-only synthetic reference checks"). It is not imported by `molt/` or `crates/`.

| State | Meaning | Where |
| --- | --- | --- |
| `sealed` | canonical manifest digest matches the recorded seal | `tests/f08_integrity_reference.py:16-18` |
| `partial_tail` | a required evidence file is missing at the tail | `tests/f08_integrity_reference.py:14-18` (`REQUIRED` tuple) |
| `secret_rejected` | a `SECRET:`/`CANARY:` value appears in evidence | `tests/f08_integrity_reference.py:24-27` |

| From → to | Trigger | Owner | Persistence write |
| --- | --- | --- | --- |
| sealed → partial_tail | a required file disappears | reference checker | none |
| any → secret_rejected | secret marker in a manifest | reference checker | none |

**Persistence boundary.** None: the checker reads files and returns a verdict. It creates no
durable state.

**Illegal transitions.** A `sealed` verdict with a missing required file is excluded because
the required set is fixed at `tests/f08_integrity_reference.py:14-18`; a secret marker is
rejected before canonicalisation (`:24-27`).

**Failure states.** `partial_tail` and `secret_rejected` are verdicts, not persisted states;
the evidence files are left unchanged.

**Recovery.** None. The checker is re-run; there is no state to recover and no repair path.

**Tests.** The reference file contains its own checks; the branch claims 17 tests. None was
executed against the baseline. See the audit row for F08:
`docs/recovery/implementation-documentation-audit.md:34`.

**Status:** `DESIGN_ONLY` (synthetic reference, not runtime). **Tier:** SELF-REPORTED.

## Reconciliation

**SM2 and SM3 are one durable substrate with two visibilities.** The log record is the
truth; `refs/current.json` is a cache that recovery can rebuild from the confirmed log
(`state.rs:265-270`). They are separate rows here only because an operator observes them
through different files and because `current` can lag the log by one commit.

**SM4 is a query over SM3 history**, not a state machine with its own storage. Its
`committed` answer is derived by scanning confirmed records for a request ID
(`state.rs:357-362`); `not_found` is the same scan returning empty.

**SM1, SM5, SM6, SM7, and SM8 are application-layer machines.** They call the kernel and
persist their own files outside the kernel state root. None of their states can be described
as kernel states, and a kernel commit does not imply their transition completed (see SM7's
ordering). This is the boundary stated in [architecture map](architecture-map.md) and
[architecture](../architecture.md):44-52.

**SM9, SM10, and SM11 have no owner in this repository.** SM9 lives in another repository;
SM10 is an unimplemented design; SM11 is a branch-only synthetic reference. None may be
cited as a molt state machine that a reader can inspect at baseline.

## Empty cells

The following cells are blank on purpose, not overlooked: SM4 and SM10 have no persistence
write because neither holds durable state; SM9 and SM11 have no in-repo test path because
neither is executed from this repository; SM5 has no recovery behaviour because no code
reclaims or repairs tree slots.
