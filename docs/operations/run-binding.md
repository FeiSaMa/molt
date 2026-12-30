# Run binding sidecar

`molt/run_binding.py` is a minimal, standard-library-only application-layer
sidecar for M4 Run–Snapshot binding records. It stores immutable local Run
bindings under `<workspace>/run-state/bindings.jsonl`.

Status: Accepted minimal slice, [ADR-0033](../decisions/0033-m4-run-binding-minimal-slice.md)
(maintainer FeiSaMa, 2026-12-30), freezing the minimal Binding v1 semantics.
Before items 3–5 (Snapshot live-reference lifecycle, Execution Descriptor,
Dispatch Intent and recovery state machine) provide the necessary guarantees,
Binding must not drive real dispatch.

This slice implements only the local binding record and its review query. It
does not implement Run execution, Execution Descriptor, Dispatch Intent, Event
History, Session/Runtime, or lifecycle recovery. It does not change kernel,
schema or protocol contracts. It does not declare M4 or Phase 2 complete.

A local binding record is a local declaration only. It does not prove that an
execution happened, that an executor consumed the bound Snapshot, or that a
`PASS` verification authorizes execution. See [Limitations](#limitations).

The read-only Snapshot reference projection and reclaim guard derived from these
bindings are described in [Snapshot reference protection](run-references.md)
and [ADR-0034](../decisions/0034-snapshot-reference-lifecycle.md) (Accepted, 2026-12-30).

The separate Execution Descriptor sidecar (`run-state/descriptors.jsonl`,
`molt.run-descriptor/1`) requires an existing valid binding and links to it
one-way without changing Binding v1; see
[Execution Descriptor sidecar](run-descriptors.md) and
[ADR-0035](../decisions/0035-execution-descriptor.md) (Accepted, 2026-12-30).

The separate Dispatch Intent and dispatch-event sidecars
(`run-state/intents.jsonl`, `run-state/dispatch-events.jsonl`) build on the
binding, reference projection and descriptor without modifying Binding v1 or
sending any real request; see [Dispatch Intent and recovery](run-intents.md)
and [ADR-0036](../decisions/0036-dispatch-intent-recovery.md) (Accepted, 2026-12-30).

The read-only real Kernel/OpenCode closure verification bridge is described in
[Run 集成验证](run-integration.md) and
[ADR-0037](../decisions/0037-real-closure-verification.md) (Accepted, limited
verification conclusion, 2026-12-30).

## Storage and file safety

The workspace must be an absolute existing directory owned by the current user.
`run-state/` is a reserved project path and must not appear in `project.json` `files`.
The sidecar directory `run-state/` must be a real directory owned by the current
user with mode `0700`; the file `bindings.jsonl` must be a regular file owned by
the current user with mode `0600` and a single link. Symbolic links, hard links,
directories or special files at these names, wrong owners, wrong permissions
and wrong types are rejected with `RunBindingCorrupt`.

Opening uses `O_NOFOLLOW` and directory descriptors relative to the open
workspace and sidecar. Path names are re-bound to the opened object to refuse a
replaced entry. Reads do not create the sidecar or file.

Every write acquires the exclusive nonblocking advisory lock (`flock`) on
`bindings.jsonl`, then always reads and validates the actual file contents
(even when this call created the file) before appending; reads take a shared
nonblocking lock. Lock contention raises `RunBindingBusy`. A write appends one
canonical JSON line with LF, then `fsync`s the file and the sidecar directory,
then reads the file back from the same open descriptor and requires it to
equal the pre-append bytes plus the new line. A short write, sync failure or
read-back mismatch truncates the file back to its actual pre-append length and
attempts to sync again before the original error (`OSError` or
`RunBindingCorrupt`) is raised, so records already written by a concurrent
writer are preserved. Only a matching read-back counts as a persisted append. If the first
append created the file and there were no existing records, a failed rollback
leaves an empty `0600` file rather than unlinking it, so concurrent openers
cannot observe a disappearing name; if concurrent records already exist, the
rollback preserves them. There is no automatic cleanup, compaction or deletion.

Limits: at most 10,000 records, 64 MiB total file size and 64 KiB for one
record line. `bind` validates input before opening the store. The sidecar
is single-scope: every record must use the store's `scope`; another scope in
the file is corruption.

## Record format

Each line is canonical JSON (sorted keys, UTF-8, no extra spaces) followed by
one LF. The first record has `seq: 1` and `prev: null`; later records have a
contiguous `seq` and `prev` equal to the lowercase hex SHA-256 of the preceding
complete line including its LF.

| Field | Value |
| --- | --- |
| `format` | Always `molt.run-binding/1`. |
| `kind` | Always `binding`. |
| `scope` | `sha256:<64 lowercase hex>` identifying the binding record boundary. Supplied to the store and validated. |
| `run_id` | Non-empty text of at most 200 characters, valid UTF-8, no control characters, no leading or trailing whitespace. Unique within the store. |
| `snapshot` | `sha256:<64 lowercase hex>` identifying a deterministic Snapshot. Mutable references such as `latest`, branch names, tags, empty strings and non-`sha256:` or malformed digests are rejected. |
| `generation` | Positive integer (`>= 1`, not a boolean). |
| `content_digest` | `sha256:<64 lowercase hex>` declared digest of the bound input content, used for review comparison. |
| `created_at` | UTC ISO 8601 timestamp. |
| `provenance` | Non-empty text of at most 400 characters without control characters. |
| `seq` | Positive integer sequence starting at 1 and increasing by 1 per line. |
| `prev` | `null` for the first record; otherwise the SHA-256 hex digest of the preceding line including its LF. |

The store validates canonical encoding, exact keys, field formats, scope,
contiguous `seq`, the `prev` chain, `run_id` uniqueness and consistency of
`content_digest` per `snapshot` on every read. A partial trailing line, empty
or oversized line, bad or non-canonical JSON, chain break, sequence gap,
duplicate `run_id` (including a conflicting duplicate or a duplicate with the
same payload), the same `snapshot` recorded with a different `content_digest`
or unsafe permissions/type raises `RunBindingCorrupt`; no partial result is
returned.

## API and errors

```python
store = RunBindingStore(workspace, scope="sha256:...", provenance="local")
record = store.bind(
    "run-1",
    snapshot="sha256:...",
    generation=1,
    content_digest="sha256:...",
)
existing = store.get("run-1")          # dict or None
all_records = store.list_bindings()    # list in append order
result = store.verify(
    "run-1",
    content_digest="sha256:...",       # review material (required for PASS)
    snapshot="sha256:...",             # expected Snapshot (omittable, no PASS)
    snapshot_committed=True,           # True / False / None
)
```

`bind` rejects invalid arguments before touching the filesystem. It only
validates digest format and trusts the caller's declaration that the Snapshot
is committed; it does not query kernel commit state. The same `run_id` with the
same payload (`scope`, `snapshot`, `generation`, `content_digest`) is
idempotent and returns the original record without appending or rewriting. A
different payload raises `RunBindingConflict` and never overwrites the original
binding. Binding a `snapshot` that is already recorded with a different
`content_digest` raises `RunBindingConflict` even for a different `run_id`,
without appending or overwriting. Under concurrent attempts for one `run_id`,
at most one record is appended; same-payload callers observe that record or
raise `RunBindingBusy`, while different-payload callers raise
`RunBindingConflict` or `RunBindingBusy`. `bindings_path` exposes the sidecar path.

`get` and `list_bindings` validate the whole chain and return records only after
full validation. Workspace files, active pointers, branches and other records
changing do not alter an existing binding. Reopening a store with the same
workspace and scope returns the same records.

Exceptions:

| Exception | Meaning |
| --- | --- |
| `RunBindingInvalid` | Invalid argument, scope/provenance, relative workspace or invalid `verify` material. |
| `RunBindingConflict` | Same `run_id` requested with a different payload, or the same `snapshot` requested with a different `content_digest`. Original record is preserved. |
| `RunBindingCorrupt` | Unsafe workspace/sidecar/file, wrong owner/mode/type/link count, symlink, truncated or malformed chain, chain/sequence/scope violation, duplicate `run_id`, or the same `snapshot` recorded with different `content_digest`. |
| `RunBindingBusy` | Nonblocking file lock is held by another reader or writer. |
| `RunBindingLimit` | Record count, line size or total byte limit would be exceeded. |
| `RunBindingError` | Common base class. An append I/O failure raises the underlying `OSError` after rollback. |

## Verification material and verdicts

`verify(run_id, content_digest=..., snapshot=..., snapshot_committed=...)`
checks the stored binding against caller-supplied material. This slice is only
a local binding record consistency/query layer: `snapshot_committed`,
`snapshot` and `content_digest` are caller-supplied assertions and material;
this module does not independently obtain or verify commit proof or content.
Every result has `verdict` (`PASS`, `FAIL` or `INDETERMINATE`), `reason_code`,
`run_id`, `binding` (the matched record or `None`), and always-false
`execution_authorized` and `execution_proof` flags.

| Condition | Verdict | Reason code |
| --- | --- | --- |
| Sidecar/file chain corrupt, unsafe or conflicting duplicate records | `FAIL` | `BINDINGS_CORRUPT` |
| `content_digest` supplied and differs from the record | `FAIL` | `CONTENT_DIGEST_MISMATCH` |
| Expected `snapshot` supplied and differs from the record | `FAIL` | `SNAPSHOT_MISMATCH` |
| `snapshot_committed=False` (material confirms not committed) | `FAIL` | `SNAPSHOT_NOT_COMMITTED` |
| Binding record does not exist | `INDETERMINATE` | `BINDING_NOT_FOUND` |
| `snapshot` material not supplied | `INDETERMINATE` | `SNAPSHOT_MISSING` |
| `content_digest` material not supplied | `INDETERMINATE` | `CONTENT_DIGEST_MISSING` |
| `snapshot_committed` not supplied (`None`) | `INDETERMINATE` | `SNAPSHOT_COMMIT_UNCONFIRMED` |
| Store lock is busy | `INDETERMINATE` | `STORE_BUSY` |
| Record exists, `content_digest` and `snapshot` are supplied and match, and `snapshot_committed=True` | `PASS` | `ALL_CHECKS_PASSED` |

The `snapshot` keyword argument may be omitted, but omitting it can never yield
`PASS`: Snapshot identity is required review material and a missing `snapshot`
yields `INDETERMINATE` / `SNAPSHOT_MISSING`.

Confirmed violations take precedence over missing material. `PASS` requires
all three pieces of material: `content_digest` supplied and matching,
`snapshot` supplied and matching, and `snapshot_committed=True`. `PASS` means
only that the local binding record matches the supplied digests and that the
caller asserted the Snapshot was committed. It is not execution authorization,
does not prove execution occurred or consumed the Snapshot, and does not
replace Execution Descriptor, Dispatch Intent, lifecycle or execution evidence
checks. `PASS` does not complete ADR-0029 D3 independent review, R1 commit
verification or R10 full content verification, and cannot declare M4 or Phase 2
complete; full independent review still requires external trusted material and
an independent verifier, which this slice does not provide. Insufficient
material never yields `PASS`.

## Limitations

- The internal hash chain detects inconsistent records, broken links and
  partial lines from the supplied file. It cannot detect a complete rewrite of
  the entire chain or removal of a complete suffix; an independent trusted
  checkpoint is required to detect truncation or rewrite. Passing chain
  validation does not prove record authenticity or tamper resistance.
- A local binding record does not prove execution happened, that an executor
  consumed the Snapshot, or that external side effects occurred. Separate
  trusted execution evidence is required.
- This minimal slice does not implement independent review or an independent
  verifier. `bind` does not query kernel commit state, and `verify` only
  matches caller-supplied assertions/material; it cannot independently obtain
  or confirm Snapshot commit proof or content. Full independent review still
  requires external trusted material and an independent verifier. The slice
  does not perform ADR-0029 D3 independent review, R1 commit verification or
  R10 full content verification.
- This minimal slice does not implement or persist Execution Descriptor,
  Dispatch Intent, Event History, Run lifecycle states, unknown-result
  recovery, Session/ Runtime, reference registration or garbage collection.
- It does not modify kernel, schema or protocol, does not add Run tables to
  the kernel, and does not declare M4 or Phase 2 complete.
- Wrong-owner rejection is implemented but cannot be exercised without changing
  file ownership (normally root). Retention, cleanup, cross-workspace sharing
  and multi-scope records are not implemented.
