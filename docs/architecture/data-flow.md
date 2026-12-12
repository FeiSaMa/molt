---
as_of: 2026-12-13
baseline: "dae1f6f7ac7336fdf2c66e12c5653a40a64af53f"
method: "Read every cited function at baseline and follow the call chain across process boundaries; durability statements cite the fsync/rename/linkat call that makes a write durable; non-atomic statements cite the two writes that are not covered by one commit point."
scope: "Twelve flows in the kernel-backend path: workspace discovery, begin/snapshot, save, CAS object creation, manifest generation, transaction creation, commit, reader read, recovery, audit, adapter interaction, evidence and receipt handling. External business systems and out-of-repo evidence tools are named where they bound a flow but are not described."
does_not_own:
  - "Layer boundaries and component responsibilities → [architecture map](architecture-map.md)"
  - "Which module imports which → [module dependency map](module-dependency-map.md)"
  - "Wire-format fields → [protocol reference](../protocol.md); kernel command surface → [kernel CLI](../operations/kernel-cli.md)"
---

# Data Flow

## Scope

Each flow below is a real call chain in the baseline. Steps are numbered; each step
names the code that performs it, says what is durable after it returns, and the flow
ends with the boundaries that are *not* atomic. "Durable" means the write survives a
process crash and a machine restart at that point, because the component fsynced the
bytes and the containing directory before returning; any step that does not fsync
says so.

The recurring boundary comes from `AGENTS.md` §二: kernel idempotency is not external
exactly-once execution, and a local state rollback does not cancel an external
reservation. No flow below claims a single commit point spanning a local store and
an external system.

## Sequence index

| # | Flow | Group |
| --- | --- | --- |
| 1 | Workspace discovery | Workspace discovery |
| 2 | Begin and snapshot | Begin and snapshot |
| 3 | Save and submit | Save/submit and CAS |
| 4 | CAS object creation | Save/submit and CAS |
| 5 | Manifest generation | Manifest and commit |
| 6 | Transaction creation | Manifest and commit |
| 7 | Commit | Manifest and commit |
| 8 | Reader read | Reader read |
| 9 | Recovery and unknown result | Recovery and unknown result |
| 10 | Audit | Audit and evidence |
| 11 | Adapter interaction | Adapter run |
| 12 | Evidence and receipt handling | Audit and evidence |

## Workspace discovery

Flow 1. The project surface resolves a config into three private roots and a
session identity before any kernel call.

1. The CLI routes `project` to the version command surface
   (`molt/cli.py:311-315`), which requires `--config` and parses it with a 64 KiB
   read cap (`molt/version_cli.py:107-117,397-400`).
2. `Project.__init__` requires exactly `{workspace, edits, exports, files}`, resolves
   each root relative to the config file, and rejects roots that contain one another
   (`molt/project_cli.py:200-227`). *Durable:* nothing.
3. Paths and reserved names are validated (`molt/project_cli.py:229-234`), and the
   project identity is a hash over `[edits, exports, sorted(files)]`
   (`molt/project_cli.py:237`). *Durable:* nothing.
4. `Project.execute` opens the workspace by walking each path component with
   `O_NOFOLLOW | O_DIRECTORY` (`molt/project_cli.py:776`, `molt/version_files.py:50-64`),
   wraps the descriptor as a `VersionSandbox` (`molt/versioning.py:114-137`), and
   rejects a legacy v1 state root before the first persistent write
   (`molt/project_cli.py:778`). *Durable:* nothing.
5. A non-blocking exclusive `flock` is taken on the workspace session lock
   (`molt/project_cli.py:783,189-195`). *Durable:* the lock file exists; the lock
   itself is advisory and released on close.

**Not atomic.** The config file is read without a lock, so a concurrent edit between
step 1 and step 4 is not detected; identity is computed from the parsed copy. Opening
by descriptor pins the directory identity for the process lifetime, which is what
keeps later steps from being redirected by a path swap.

## Begin and snapshot

Flow 2. Begin creates a writable edit tree pinned to a branch head and records the
generation the build started from.

1. Dispatch passes the session and branch to `begin`
   (`molt/project_cli.py:644-645,523-551`).
2. `_check_edit` refuses to continue if a prior request is pending, and refuses to
   discard unsaved edits unless `--keep-old` is given
   (`molt/project_cli.py:274-278`).
3. `workspace_status` opens the broker session, reads kernel `current` and the index,
   and reports any pending request (`molt/versioning.py:307-320`). *Durable:*
   nothing.
4. The branch head is looked up in the index; a missing head is an error unless the
   workspace is uninitialized `main` (`molt/project_cli.py:526-528`).
5. With no head, an empty writable tree is published under `edits`
   (`molt/project_cli.py:530`). With a head, the snapshot is materialized writable
   (`molt/project_cli.py:532-538`, via `molt/versioning.py:438-447,470`). *Durable:*
   the edit tree.
6. The session file is written with `project`, `edit`, `branch`, `head`,
   `generation`, and the baseline fingerprint map; it is written to a temporary name,
   fsynced, renamed, and the workspace directory is fsynced
   (`molt/project_cli.py:539-543,251-269`). *Durable:* the session.
7. The begin tree is recorded in tree metadata and the index (`molt/project_cli.py:544-547`).

**Not atomic.** Three independent writes (tree, session, index). A crash after step 5
leaves an unrecorded tree; a crash after step 6 leaves a session whose tree the index
does not list. The session is authoritative for the next command; the index is an
observation view.

## Save/submit and CAS

Flows 3,4. Save turns an edit directory into one kernel transaction; object
creation is the storage half of that transaction.

### Flow 3: save

1. Dispatch calls `save` (`molt/project_cli.py:663-664,553-619`).
2. Mode resolution applies CLI, environment, local mode record, and policy in that
   order, and blocks `save` under `off` (`molt/project_cli.py:555-580,309-341`).
3. Policy may require advice before capture (`molt/project_cli.py:583-584`).
4. The declared files are captured with bounded reads: size and timestamps are
   compared before and after, symlinks and multi-link files are rejected
   (`molt/project_cli.py:585`, `molt/version_files.py:92-119,67-89`). *Durable:*
   nothing.
5. Baseline fingerprints and the changed-path list are computed
   (`molt/project_cli.py:586-587,153-166`).
6. When advice is supplied it is validated against policy identity, rules digest,
   mode, branch, and the captured contents (`molt/project_cli.py:588-595`).
7. A no-change save returns without a kernel call, but first re-checks that the
   generation has not advanced (`molt/project_cli.py:596-599`).
8. The pending intent is written to the session *before* the kernel call: the
   `prepare` callback stores `request_id` and the baseline
   (`molt/project_cli.py:601-602`).
9. `commit_file_contents` runs steps 1-7 of Flow 4 and returns the receipt
   (`molt/project_cli.py:604-607`).
10. On a changed result the session is settled by dropping `pending` and storing the
    new head, generation, and baseline (`molt/project_cli.py:608-609,621-625`).

**Not atomic.** Step 8 is a durable local write that precedes the kernel commit. A
crash between step 8 and step 9 leaves a session that points at a request the kernel
may or may not have committed; the only correct next move is `project recover`
(Flow 9), never a new request ID. Step 10 can fail after a successful commit, which
is why recovery re-derives the receipt rather than trusting the session.

### Flow 4: CAS object creation

1. Paths and sizes are validated against the managed limits (64 files, 256 KiB per
   file, 2 MiB per tree) (`molt/versioning.py:383-384`, `molt/version_files.py:15-47`). *Durable:* nothing.
2. The broker session takes the broker `flock` and checks the kernel `state_id`
   returned by the handshake against the journal
   (`molt/versioning.py:385,184-190`). *Durable:* nothing.
3. The expected generation and branch head are compared with the index before any
   upload (`molt/versioning.py:386-390`). *Durable:* nothing.
4. Each new object is uploaded in 1 MiB chunks (default), with the kernel checking
   `offset == received`, a per-chunk cap, and the declared total
   (`molt/kernel_client.py:80-100`, `crates/molt-kernel/src/cas.rs:107-128`). *Durable:*
   nothing beyond a temporary upload file; it is not yet an object.
5. `finish` verifies total size and the running hash, fsyncs the temporary file,
   `linkat`s it into `objects/sha256/<hex>` without overwrite, fsyncs the bucket
   directory, and unlinks the temporary name; if the object already exists the
   existing bytes are re-read and verified
   (`crates/molt-kernel/src/cas.rs:130-176`). *Durable:* the object, after the
   directory fsync.
6. Small objects use the same pattern without chunking
   (`crates/molt-kernel/src/cas.rs:339-397`). *Durable:* the object, as in step 5.
7. The file version descriptor is stored and the index is updated
   (`molt/versioning.py:401-408,655-661`). *Durable:* the descriptor object; the
   index is still in memory and becomes durable only when published in Flow 6.

**Not atomic.** Objects become durable before any manifest references them. A crash
after step 5 leaves unreferenced objects until GC; a crash before step 3's guard
check has already spent no kernel state. Restart cleans abandoned upload temporaries
(`crates/molt-kernel/src/main.rs:104`, `molt/kernel_client.py:80-100`), but an uploaded
object is never rolled back — it is simply unreachable until GC.

## Manifest and commit

Flows 5,6,7. One manifest is created, one intent is journalled, and one log
record is confirmed.

### Flow 5: manifest generation

1. `_publish` uploads `index.json` and receives its hash
   (`molt/versioning.py:240`). *Durable:* the index object; nothing references it yet.
2. `create_manifest({ROOT: files})` is sent, with `ROOT = "synthetic-versions"`
   (`molt/versioning.py:21,241`;
   `crates/molt-kernel/src/main.rs:281-285`). *Durable:* nothing.
3. `manifest::create` builds `{roots, tree_hash}` and validates it
   (`crates/molt-kernel/src/manifest.rs:89-98`). *Durable:* nothing.
4. Validation checks: exactly two fields; `tree_hash` equals the canonical hash of
   `roots`; each root is a single path component; each entry is `{type:"file",sha256,size,mode}`
   with no `.`/`..`/absolute/symlink components; no file is an ancestor of another;
   `mode <= 0o777`; the CAS object exists and its length equals the declared size
   (`crates/molt-kernel/src/manifest.rs:26-86`). *Durable:* the manifest object, once
   `cas.put` returns.
5. The manifest hash is returned and used as `manifest_hash`
   (`molt/versioning.py:241-245`). *Durable:* nothing.

**Not atomic.** The manifest is immutable once written but references objects created
earlier; a missing object fails validation, and a manifest whose validation failed
leaves the objects orphaned (not a partial manifest).

### Flow 6: transaction creation

1. `_publish` allocates `request_id = <prefix>-<uuid4>` and a UTC timestamp, then
   writes the pending journal with `expected` set to the current generation
   (`molt/versioning.py:236-250`). *Durable:* the broker journal, via
   `molt/core/fsutil.py:70-87`.
2. `_commit` sends `generation.commit` and treats any transport or shape failure as
   recovery-required (`molt/versioning.py:228-234`). *Durable:* nothing.
3. The kernel runs recovery first, then `commit_locked`
   (`crates/molt-kernel/src/state.rs:346-350`). *Durable:* nothing.
4. `commit_locked` validates `request_id` length and non-empty `ts`, verifies the
   manifest exists, and computes `request_hash` over
   `canonical{manifest_hash, ts}` (`crates/molt-kernel/src/state.rs:299-307`).
   *Durable:* nothing.
5. Idempotency: the same request ID with the same request hash returns the existing
   generation; the same ID with a different hash is a conflict; the same request hash
   under a different ID is also a conflict
   (`crates/molt-kernel/src/state.rs:311-331`). *Durable:* nothing on a fresh request.
6. `previous` is read from the current pointer, `generation` is `commits + 1`, and the
   journal `{request_id, request_hash, previous, generation, manifest_hash}` is
   atomically written (`crates/molt-kernel/src/state.rs:332-337`). *Durable:* the
   intent journal.

**Not atomic.** The journal write (step 6) and the log append (Flow 7) are two durable
acts. A crash between them leaves an intent that recovery must reconcile against
confirmed history; the kernel never treats the journal as a commit.

### Flow 7: commit

1. `log.append` re-verifies the confirmed prefix, computes `seq` and `prev`, writes
   the canonical record plus a newline, and fsyncs the segment
   (`crates/molt-kernel/src/log.rs:189-210`). *Durable:* the record bytes are on disk
   but not yet confirmed.
2. A unique temporary HEAD file is created, written, and fsynced; it is renamed over
   `HEAD` and the log directory is fsynced
   (`crates/molt-kernel/src/log.rs:211-235`). *Durable commit point:* the HEAD rename
   plus directory fsync.
3. The current pointer is atomically written from the new record
   (`crates/molt-kernel/src/state.rs:339-340`). *Durable:* the new `current`.
4. The journal is unlinked and `tx/` is fsynced
   (`crates/molt-kernel/src/state.rs:341-342`). *Durable:* the journal removal.
5. The response is framed and sent after the handler returns
   (`crates/molt-kernel/src/main.rs:458-470`). *Durable:* nothing.
6. The broker verifies the reply against the durable intent: same manifest hash, same
   timestamp, generation exactly `expected + 1`; on mismatch it raises instead of
   accepting the result (`molt/versioning.py:213-226`). *Durable:* the broker journal
   is rewritten with `current` and without `pending` (`molt/versioning.py:224-225`).

**Not atomic.** Between step 2 and step 3 the log is ahead of `current.json`; a reader
in that window sees the previous generation, and recovery reconciles forward. Between
step 2 and the response, a lost response is indistinguishable from a lost commit at
the client, so the client must query `request-status`. Kernel idempotency guarantees
one record per request ID; it says nothing about any external effect the caller
performed before or after this commit (`AGENTS.md` §二).

```mermaid
sequenceDiagram
    autonumber
    participant P as project CLI
    participant S as local records (session, broker journal)
    participant B as broker (molt/versioning.py)
    participant K as kernel server
    participant D as kernel state (journal, log, current)

    P->>B: commit_file_contents(expected gen/head) [molt/project_cli.py:604-607]
    B->>B: check expected generation and head [molt/versioning.py:386-390]
    B->>K: upload_object per new object [molt/versioning.py:401-406]
    K->>D: linkat object + fsync bucket [crates/molt-kernel/src/cas.rs:130-176]
    B->>K: manifest.create(roots) [molt/versioning.py:241]
    K->>D: put manifest object [crates/molt-kernel/src/manifest.rs:89-98]
    B->>S: pending {expected, params} [molt/versioning.py:247-250]
    B->>K: generation.commit(request_id) [molt/versioning.py:231]
    K->>D: journal write + fsync [crates/molt-kernel/src/state.rs:336]
    K->>D: append record + fsync + rename HEAD [crates/molt-kernel/src/log.rs:205-234]
    K->>D: write current.json [crates/molt-kernel/src/state.rs:339-340]
    K->>D: unlink journal + fsync tx/ [crates/molt-kernel/src/state.rs:341-342]
    K-->>B: result {generation, manifest_hash, committed_at}
    B->>B: verify reply against intent [molt/versioning.py:213-226]
    B->>S: current set, pending cleared [molt/versioning.py:224-225]
    B-->>P: receipt {current, snapshot, event}

    alt response lost or shape mismatch
        P->>B: recover [molt/project_cli.py:627-638]
        B->>K: request.status(request_id) [molt/versioning.py:267]
        alt committed
            K-->>B: committed + result
            B->>S: settle from durable intent [molt/versioning.py:269-272]
        else not_found and base unchanged
            B->>K: replay generation.commit with same ID [molt/versioning.py:275-278]
        else not_found and base moved
            B-->>P: RecoveryRequired, intent retained [molt/versioning.py:275-276]
        end
    end
```

The diagram omits: capture/fingerprinting before the broker call, index and event
object construction, manifest validation detail, GC, and the project sidecar. It also
compresses the two upload paths (chunked and single-call) into one arrow, and merges
the two pending writes (project session at `molt/project_cli.py:601-602`, broker
journal at `molt/versioning.py:247-250`) into one arrow.

## Reader read

Flow 8. A consumer gets one immutable file tree plus the generation it was read at.

1. `molt project read-tree` dispatches to the export path
   (`molt/project_cli.py:691-697`).
2. `export_tree_with_generation` calls `_export_tree`
   (`molt/versioning.py:442-447,449-471`). It reads the current generation
   (`molt/versioning.py:455-456`), resolves the index object (`:457`; index read at
   `:201-211`), and selects the active snapshot unless one is named (`:458-460`). *Durable:* nothing.
3. Each file entry is fetched by hash and checked for size and `sha256`
   (`molt/versioning.py:465-469`); any mismatch aborts before a tree exists.
4. `publish_tree` creates a fresh `molt-tree-*` slot, writes files with mode `0400`
   and directories with `0500` under `preparing/`, then renames `preparing` to
   `project` (`molt/version_files.py:122-146`). *Durable:* the tree is atomically
   visible after the rename, but nothing here is fsynced — file contents, directory
   entries, and the parent are not forced to disk, so a power loss can lose a
   directory that a process already observed.
5. The command returns exactly `{contract, snapshot, tree}`
   (`molt/project_cli.py:697`); the contract string is
   `molt.workspace-reader/1` (`molt/project_cli.py:40`).
6. Tree metadata and the tree index are recorded best-effort after publication
   (`molt/project_cli.py:693-696,476-502`). *Durable:* only if the best-effort write
   succeeds.
7. Cross-language consumers repeat the boundary checks: `examples/project-reader.mjs`
   spawns `read-tree` (`examples/project-reader.mjs:64-66`), validates the returned
   shape (`:75-80`), rejects a symlinked tree (`:82-90`), and refuses paths outside
   it (`:92-112`).

**Not atomic.** The tree is published before its metadata and index entry; a reader
can observe a valid tree that `trees` does not list. Publication is not a
reservation and carries no retention (see [architecture.md](../architecture.md),
compatibility and boundaries). The
JavaScript checks assume the tree is not modified concurrently; the contract does
not guarantee race-free access (`examples/project-reader.mjs:81`).

## Recovery and unknown result

Flow 9. Recovery only reconciles local durable state; it never re-runs an external
action.

1. `State::recover` takes the writer lock and runs `recover_locked`
   (`crates/molt-kernel/src/state.rs:287-290,222-285`). *Durable:* nothing.
2. `Log::recover_confirmed` verifies the lock belongs to this state, reads the
   confirmed prefix, and truncates bytes beyond HEAD
   (`crates/molt-kernel/src/log.rs:164-186`). *Durable:* removal of bytes beyond HEAD.
3. Every referenced payload is fetched (`crates/molt-kernel/src/state.rs:212-221`);
   commit records must have monotonic generations, unique request IDs, linked
   `previous` pointers, and a valid manifest
   (`crates/molt-kernel/src/state.rs:180-211`). *Durable:* nothing.
4. A surviving journal must agree with confirmed history on request hash, previous,
   manifest, and generation; if the record is confirmed and `current` lags, `current`
   is rewritten; if `current` disagrees, recovery fails closed; then the journal is
   removed (`crates/molt-kernel/src/state.rs:231-283`). *Durable:* the `current`
   rewrite and the journal removal, if they happen.
5. `request.status` runs recovery, audits, and returns `committed` with the result or
   `not_found` with `retry_with_same_request_id`
   (`crates/molt-kernel/src/state.rs:353-364`). *Durable:* only what step 4 repaired.
6. The broker's `recover` queries the original ID first; if committed it requires
   kernel `current` to equal the result and completes from the durable intent; if not
   found it requires `current` to still equal the intent's base before replaying the
   same ID (`molt/versioning.py:253-278`). A moved base raises `RecoveryRequired`
   with the intent retained. *Durable:* the broker journal when the result completes
   (`molt/versioning.py:224-225`).
7. The project layer clears `pending` on `not_found`, or settles the session from the
   pending receipt on `committed` (`molt/project_cli.py:627-638`). *Durable:* the
   rewritten session file.

**Not atomic.** Recovery repairs a local store; it is not compensation. A rollback or
a reconcile changes local state only, and does not cancel any external reservation
(`AGENTS.md` §二, "本地状态回退不等于取消外部预约"). Replay with the same request ID
is safe only because the kernel deduplicates that ID; a new ID would create a second
record.

## Audit and evidence

Flows 10,12. Two independent local chains exist; neither proves that an external
action happened.

### Flow 10: audit

1. `Log::confirmed` re-reads HEAD, walks the segment record by record, requires
   canonical encoding, contiguous `seq`, matching `prev`, a seven-field record, and a
   recomputed record hash equal to the stored one
   (`crates/molt-kernel/src/log.rs:89-152`). *Durable:* nothing.
2. `Log::audit` additionally rejects any unconfirmed trailing bytes; it never repairs
   evidence (`crates/molt-kernel/src/log.rs:154-161`). *Durable:* nothing.
3. `audit_report` combines the state identity, current pointer, and any audit failure
   (`crates/molt-kernel/src/state.rs:590-596`). *Durable:* nothing.
4. `checkpoint` exports `{protocol, state_id, generation, log_seq, log_hash,
   manifest_hash, created_at, kernel_version}` under the writer lock
   (`crates/molt-kernel/src/state.rs:680-693`); `verify_checkpoint` accepts a
   checkpoint whose exact confirmed prefix is still present and rejects forks and
   rollback (`crates/molt-kernel/src/state.rs:696-736`). *Durable:* nothing returned
   by the kernel; the caller decides where to store the checkpoint.
5. The project sidecar independently links each record to the previous line's hash
   (`molt/project_state.py:1913-1920,1966-1977`), appends with `O_APPEND`, fsyncs the
   file and the directory, and refuses to append to a file whose size differs from
   the validated chain (`molt/project_state.py:1983-2004`). *Durable:* the appended
   sidecar line.

**Not atomic.** The two chains commit separately and can disagree; the sidecar is
written after kernel operations and may fail without failing them (a `save` that
committed but whose off-override audit failed raises from
`molt/project_cli.py:610-618`). The kernel chain shows local ordering and integrity,
not execution truth; the sidecar's own documentation limits its guarantee to
consistency, not tamper-proofing ([architecture.md](../architecture.md), project
governance section).

### Flow 12: evidence and receipt handling

1. Kernel-side evidence substrate: the hash-linked event log plus content-addressed
   objects (`crates/molt-kernel/src/log.rs:89-161`,
   `crates/molt-kernel/src/cas.rs:339-397`). *Durable:* the log record and the object,
   once their respective fsyncs complete.
2. Project-side evidence: sidecar records, drafts, and the tree index
   (`molt/project_state.py:1966-2004`, `molt/project_state.py:2144-2262`), plus tree metadata written
   best-effort at publication time (`molt/project_cli.py:434-547`). *Durable:* only
   when the best-effort writes succeed.
3. Adapter receipts are re-derivable from the CLI: the adapter re-queries
   `request-status`, re-reads the audit event, and re-exports the snapshot before
   reporting success (`adapters/opencode/orchestrator.py:397-434`). *Durable:* nothing
   new; the receipt is read back from kernel state.
4. Out-of-repo evidence tools are outside this flow. The digest helper invoked
   outside this repository lives at `feisama-base/scripts/opencode-digest`, which is
   not part of this repository; nothing here validates its output. *Durable:* outside this
   repository's guarantees.

**Not atomic.** Evidence is written after the fact and can lag or fail independently.
A missing receipt is an unknown, not proof of failure.

## Adapter run

Flow 11. The adapter verifies a pin, sends exactly once, stages a proposal, submits an
approved write, and verifies the receipt.

1. `prepare` rejects malformed pins and reserved selectors (`latest`, `active`), checks
   `state_id`/branch/generation/head against `cli.status()`, reads the snapshot
   manifest, compares it to an expected inventory when given, exports the tree, and
   re-checks the base (`adapters/opencode/orchestrator.py:104-131`).
2. `execute` acquires a pin claim and a record claim with `O_EXCL`
   (`adapters/opencode/orchestrator.py:167-169`); the claim file is fsynced and read
   back before the owner may dispatch (`adapters/conformance/claim.py:96-136`).
3. The record path is reserved with `O_EXCL` and the intent record is written durably
   (`adapters/opencode/orchestrator.py:197-203`; `adapters/opencode/record.py:61-92`).
4. The pinned export is re-checked (`adapters/opencode/orchestrator.py:210`), a session
   is started (`:211-214`), and the request is prepared (`:216-218`). *Durable:* the
   session identity and request digest in the adapter record (`:218`).
5. There is exactly one send site (`:220`); success marks the claims sent
   (`:226-227`). *Durable:* the spend of both claims.
6. Status is polled with a bounded loop (`:228-233`), and the assistant result digest
   is read back (`:237-244`). *Durable:* the decoded result facts in the record.
7. `propose_commit` stages a complete replacement inventory in a write namespace,
   writes `result.json`, re-inventories the stage, and revalidates the namespace
   (`adapters/opencode/orchestrator.py:282-313`). *Durable:* the staged tree and
   `result.json` under the write namespace.
8. `commit` validates the grant against the proposal and namespace, rebuilds the tree,
   re-checks workspace identity and the deletion list, acquires the write claim, and
   submits through the public CLI (`adapters/opencode/orchestrator.py:347-394`).
   *Durable:* the spent write claim; the CLI's own writes are Flows 3-7.
9. `_verify_receipt` requires a matching `request-status`, a matching audit event, and
   a re-export that matches the proposed digests
   (`adapters/opencode/orchestrator.py:397-434`). *Durable:* nothing new.

**Not atomic.** Claim, record, send, and CLI write are four separate durable acts.
A crash after the send and before the result leaves `dispatch_unknown`; the adapter
never retries, because the send is not idempotent on the harness side. The CLI write
is itself the kernel transaction from Flows 5-7, so its outcome is resolved by
`request-status`, not by the adapter's local record. Local state cannot cancel a
harness run that already started (`AGENTS.md` §二).

```mermaid
sequenceDiagram
    autonumber
    participant C as caller
    participant A as adapter orchestrator
    participant R as claims + record
    participant T as harness transport
    participant M as molt CLI
    participant K as kernel

    C->>A: prepare(pin, state_id, branch, generation, head)
    A->>M: status / show / export [adapters/opencode/orchestrator.py:112-122]
    M-->>A: pin verified, tree path
    C->>A: execute(prepared, record, claim, owner)
    A->>R: acquire pin claim and record claim (O_EXCL) [adapters/opencode/orchestrator.py:167-169]
    A->>R: reserve record path (O_EXCL) + write intent [adapters/opencode/orchestrator.py:197-203]
    A->>A: recheck pinned export [adapters/opencode/orchestrator.py:210]
    A->>T: start_session [adapters/opencode/orchestrator.py:211]
    A->>T: send_request [adapters/opencode/orchestrator.py:216]
    A->>R: record state=sent_unknown [adapters/opencode/orchestrator.py:218]
    A->>T: send (single send site) [adapters/opencode/orchestrator.py:220]
    A->>R: mark claims sent [adapters/opencode/orchestrator.py:226-227]
    T-->>A: terminal status + result digest [adapters/opencode/orchestrator.py:228-244]
    C->>A: propose_commit(result_digest, stage, files)
    A->>R: stage inventory + namespace revalidate [adapters/opencode/orchestrator.py:282-313]
    C->>A: commit(proposal, grant)
    A->>A: check grant, rebuild tree, check identity/deletions [adapters/opencode/orchestrator.py:347-375]
    A->>R: acquire write claim [adapters/opencode/orchestrator.py:382]
    A->>M: commit-files(branch, generation, head) [adapters/opencode/orchestrator.py:385]
    M->>K: generation.commit [molt/versioning.py:231]
    K-->>M: result
    M-->>A: receipt
    A->>M: request-status + audit + export [adapters/opencode/orchestrator.py:416-429]
    A-->>C: verified receipt or commit_unknown
```

The diagram omits: the stub transport's in-process behavior, claim ownership
bookkeeping, projection/redaction of the record, the Codex adapter's thread/turn
identity handling, and the `write_ledger` namespace internals. It mirrors the cited
line ranges only.

## Persistence boundaries

| Durable artifact | Written by | Commit point | What it does not cover |
| --- | --- | --- | --- |
| CAS object | kernel | `linkat` + bucket dir fsync (`crates/molt-kernel/src/cas.rs:159-175,384-396`) | Whether any manifest references it |
| Manifest | kernel | `cas.put` returns (`crates/molt-kernel/src/manifest.rs:96-97`) | Whether any generation references it |
| Intent journal | kernel | atomic write + `tx/` fsync (`crates/molt-kernel/src/state.rs:336`) | Whether the log append happens |
| Log record + HEAD | kernel | segment fsync, HEAD rename, dir fsync (`crates/molt-kernel/src/log.rs:205-235`) | Current pointer |
| Current pointer | kernel | atomic write (`crates/molt-kernel/src/state.rs:339-340`) | Readers already holding an older fd |
| Broker journal | Python broker | atomic write (`molt/versioning.py:180-181`, `molt/core/fsutil.py:70-87`) | Kernel outcome |
| Project session | project CLI | temp + fsync + rename + dir fsync (`molt/project_cli.py:251-269`) | Kernel outcome; `pending` is the explicit unknown marker |
| Sidecar audit line | project CLI | append + fsync + dir fsync (`molt/project_state.py:1983-2004`) | Kernel outcome |
| Export tree | broker / project CLI | `preparing` rename to `project` (`molt/version_files.py:132-146`); no fsync, so visibility is immediate and durability is not forced | Any reservation or retention |
| Adapter claim | adapter | `O_EXCL` create + fsync + readback (`adapters/conformance/claim.py:96-136`) | Harness-side effects |
| Adapter record | adapter | temp + fsync + rename + dir fsync (`adapters/opencode/record.py:61-84`) | Harness-side effects |

The rule that ties the table together: a local commit point makes the local record
unambiguous. It does not make an external action exactly-once, and undoing the local
record does not undo the external action (`AGENTS.md` §二).

## Pointers

- Layers, components, and owned state: [architecture map](architecture-map.md).
- Import and process edges behind these calls:
  [module dependency map](module-dependency-map.md).
- Transaction state machine and recovery rationale:
  [v2 transaction state machine](../research/v2-transaction-state-machine.md).
- Kernel CLI operations and offline recovery: [kernel CLI](../operations/kernel-cli.md).
- Reader contract fields and export lifecycle:
  [workspace reader contract](../operations/workspace-reader-contract.md).
- Sidecar records, drafts, and tree index: [project state](../operations/project-state.md).
- Adapter dispatch and approval model: [OpenCode adapter v0](../operations/opencode-adapter-v0.md),
  [adapter v0 contract](../operations/adapter-v0-contract.md).
