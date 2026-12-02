# Project state sidecar

The project sidecar stores local decisions and draft file contents under
`<workspace>/project-state/`, with `workspace` taken from `project.json`.
These records are auxiliary evidence from the local operator. The hash chain
can detect an inconsistent record or a partial line. Anyone with write access
can rebuild the chain or remove a complete suffix. For a changed promotion,
use the recorded ID with `molt version audit` to inspect the kernel-backed event.

Local mode storage and resolution are specified in the [project mode state](project-mode.md).

## Commands

```text
molt project --config PATH skip --reason TEXT [--reason-source TEXT]
molt project --config PATH draft --reason TEXT [--reason-source TEXT]
molt project --config PATH drafts
molt project --config PATH why (--last | --id ID | --event EVENT)
molt project --config PATH promote --id DRAFT_ID
molt project --config PATH begin [--branch BRANCH] [--keep-old] [--label TEXT] [--task TEXT] [--session TEXT]
molt project --config PATH read-tree [--label TEXT] [--task TEXT] [--session TEXT]
molt project --config PATH opencode [--label TEXT] [--task TEXT] [--session TEXT] -- run ...
molt project --config PATH trees [--label TEXT] [--role begin|read-tree|opencode]
```

- `skip` compares the current edit with the session baseline and records the
  sorted paths that were added, modified, or deleted. An empty list is valid.
- `draft` captures every present managed file from the current edit and
  requires at least one. It records the session generation, head and branch.
  Both commands require an existing edit session with no pending request.
  They run with the kernel stopped and leave the session and edit tree intact.
- `drafts` returns a JSON array in audit order, including drafts that have
  been promoted. It verifies each listed draft's metadata.
- `why` verifies the full audit chain and the draft metadata associated with
  the selected record, when present. It returns `record` and the associated
  `draft` metadata. `--event` searches recorded promotions. An unknown ID, an
  unknown event, or invalid records yield exit 2. `drafts` and `why` work
  without an edit session or a running kernel and do not read blob contents.
- `promote` first requires every recorded draft path to appear in the current
  `project.json` `files` list. If a path is missing, it returns exit 2 and
  preserves the draft without committing or appending a promotion record.
  It requires a running kernel and compares the recorded generation and
  branch head with the current workspace status. A pending kernel request
  returns exit 4 and requires recovery. A stale generation or branch head
  returns exit 3 and leaves the draft available. The commit checks the same
  generation and head again, uses the verified draft bytes and captured
  reason, and requests activation. For unchanged content, the broker returns
  the existing snapshot and generation with `changed: false` and a null
  event. After a direct `project promote`, start a fresh edit with
  `project begin`. If the existing edit has unsaved changes, use
  `project begin --keep-old` to keep it. `save --mode draft --promote` captures
  a draft and invokes this same promote operation as a shortcut. On success,
  it advances the current session to the promoted head and generation, so
  editing can continue in that session.

Each write command loads the current policy using
[project advise policy discovery](project-advise.md). An invalid policy
blocks the command. The draft keeps the policy summary at capture time and
the promotion records the current summary. These commands record explicit
operator decisions. `save` mode routing is specified in
[project mode](project-mode.md). A `save --advice` implementation, advice
binding, kernel `ext`, tree garbage collection, and LLM decisions are outside
this slice. Tree metadata and indexing cover `begin`, `read-tree`, and `opencode`.

## Storage and validation

Keep the version workspace outside Git and separate from the edit and export
directories. Project configuration rejects `project-state` and paths below
it in the managed file list. Only the committed managed file contents enter
exported trees. The sidecar and its `drafts/` and `blobs/` directories use
mode `0700`. The audit, tree index, draft metadata and blobs use mode `0600`;
tree slot `meta.json` also uses mode `0600`. Entries must be
owned by the current user. Symlinks, hard-linked files, unexpected entries
and incorrect file types or permissions are refused.

Each `audit.jsonl` line is canonical JSON encoded as UTF-8 and terminated by
LF. The first record has `prev: null`. Later records hold the lowercase
hexadecimal SHA-256 of the entire preceding line, including its LF. Each
record has format `molt.project-state/1`, a UUID ID prefixed with `skip-`,
`draft-`, `promote-` or `override-`, UTC `created_at`, workspace `provenance`,
`policy` with source, `sha256:` digest and mode,
`reason` with text and source, a path list `files`, and `prev`. The reason
and source must each contain non-whitespace text and fit within 400
characters. The source defaults to `local operator`. The sidecar stores the
supplied reason and, for a draft, raw file bytes. Use reasons and managed
files that are appropriate for local retention. The audit omits raw
`project advise` task text.

| Kind | Additional fields |
| --- | --- |
| `skipped` | `decision: "skip"` with changed paths in `files`. |
| `draft` | `base` with `generation`, `head` and `branch`, and `draft_sha256` identifying the metadata bytes. |
| `promoted` | `draft_id`, `base`, `snapshot`, `event`, resulting `generation`, and `changed`. The draft and its files remain in place. |
| `off_override` | `mode: "on"` with the changed managed paths in `files`. Recorded by `save --mode on` when it overrides a resolved `off`. |

An `off_override` record is appended only after a changed `save --mode on`
kernel commit succeeds and the session is settled. It uses the save's
`--reason` and `--reason-source`, the current three-key policy summary, and the
sorted changed managed paths. It requires `mode: "on"` and at least one changed
path; the record layer sorts the path list before writing. It adds no base,
draft metadata, or kernel `ext`. A local `draft` or an unchanged save writes no
override record.

`drafts/<id>.json` is canonical JSON with format `molt.project-draft/1`,
the recorded base, policy, reason and provenance, and a `files` map from
each path to its `sha256` and byte `size`. Metadata and blob digests are
lowercase hex. `blobs/<sha>` contains the raw bytes, with identical content
stored once. `promote` verifies the metadata digest, each referenced blob's
digest and size, and the managed file size limits before submission.
Direct `project promote` does not modify `project-session.json`. The
`save --mode draft --promote` shortcut updates its current session to the
promoted head and generation.

The Linux bundle's wheel and the source distribution both include the
`molt/project_state.py` runtime module. The source distribution includes this
document under `docs/operations/`. The Linux bundle ships a selected set of
operations guides alongside its wheel. Sidecar data stays in the workspace.
Bundle verification exercises the sidecar commands and reads the promoted
snapshot using the installed wheel and bundled kernel.

## Tree metadata and index

`begin`, `read-tree`, and `opencode` also record local tree metadata. Directory names stay
random (`molt-tree-<random>`); `--label`, `--task` and `--session` never enter a
path. After the tree is created, `meta.json` is written to its slot
(`Path(tree).parent`) and one line is appended to
`<workspace>/project-state/trees.jsonl`. `opencode` records the export before
handing control to OpenCode. Its launch message still contains `snapshot` and
`tree`. The project-level `--session` is a metadata field and goes before `--`.

`meta.json` is canonical JSON with format `molt.tree-meta/1`, mode `0600`,
written through a private temporary file and atomically replaced relative to
the open slot directory, then synced. The slot must be owned by the current
user and have mode `0700`. An existing `meta.json` must be a regular file
owned by the current user with mode `0600` and a single link.
It holds:

| Field | Value |
| --- | --- |
| `role` | `begin`, `read-tree`, or `opencode`. |
| `snapshot` | `sha256:` digest of the pinned snapshot, or null when `begin` had no head. |
| `generation` | Non-negative workspace generation observed by the command. `read-tree` and `opencode` use the same kernel read for the snapshot and generation. |
| `branch` | Non-null requested branch for `begin`. Null for `read-tree` and `opencode`. |
| `label` | Caller label of at most 80 characters without control characters, or null. |
| `task_sha256` | `sha256:` digest of the original UTF-8 `--task` text, including any leading or trailing whitespace, or null if omitted. The raw task text is never stored. |
| `session` | Caller session text of at most 120 characters without control characters, or null. |
| `created_at` | UTC ISO 8601 timestamp. |
| `writer` | Workspace provenance (`synthetic` or `local`). |
| `pinned` | Always `false`. |
| `retention_until` | Always null. |

Each `trees.jsonl` line is canonical JSON with format `molt.tree-index/1` and
the same fields, plus absolute `tree` and `meta` paths. The file uses mode
`0600` in the `0700` sidecar, is append-only, and is not part of the audit hash
chain. Writers and readers acquire `flock` on `trees.jsonl` without waiting.
An append holds an exclusive lock through the write, file and sidecar directory
sync, and any rollback. If the first append fails after creating the index, the
writer attempts to remove the new file before closing its descriptor. If a later
append fails after obtaining the original length, the writer attempts to truncate
the index back to that length and sync it again. The writer attempts rollback and
descriptor close even after an interruption. The original error takes precedence
over any cleanup error. The slot metadata remains after any index outcome.

Metadata and index writes are best effort and never change the command result or
exit status. `--label`, `--task` and `--session`
must be valid UTF-8 text. An explicit `--task` value must contain at least one
non-whitespace character. The command exits 2 on invalid values before writing
anything.
Each tree record attempt ends in one of three reportable outcomes. The command
writes at most one single-line `warning:` per affected tree to standard error,
for terminals and redirected streams alike, and states only what is known:

- Metadata could not be written (`OSError` or `ProjectStateCorrupt`): the index
  append was not attempted, and a readable index will not list this tree.
- `append_tree` returned `None`: the append did not happen this time because the
  nonblocking lock was busy or the append would exceed 10,000 index lines or the
  shared 64 MiB sidecar limit. The warning does not assert which one, and a
  readable index will not list this tree.
- The append raised `OSError` or `ProjectStateCorrupt`: confirmation is
  unavailable, so even a readable index may or may not contain this tree.

The warning also states that the published tree remains usable and that the tree
index is best-effort. A failure to write or flush the warning is not retried and
does not change the command result.
`begin` and `read-tree` keep their normal standard output and exit 0; the
`begin` session still points at this tree. `opencode` keeps its pin as the first
standard error line; a warning, if any, is the second line and is written before
OpenCode starts. `trees` still reads only the index, so a tree covered by a
warning is not guaranteed to be listed. Capacity disposition is described in
[Capacity and failure](#capacity-and-failure).

An invalid OpenCode invocation rejected by the CLI
or a failed `read-tree` or `opencode` export exits before writing metadata or
appending an index record.

`trees` reads the index without loading the project session, creating the
workspace session lock, or connecting to the kernel. It applies optional exact
`--label` and `--role` filters and returns the records in file order, each with
a `missing` flag. `trees` uses a shared lock and leaves files untouched. If a
writer holds the index lock, `trees` immediately reports
`project tree index is busy` and exits 3. A missing `trees.jsonl` returns an
empty array. A bad line, bad schema, or unsafe index file yields
`ProjectStateCorrupt` and exit 2. `trees.jsonl` may exist without `audit.jsonl`;
sidecar inventory, mode, draft and audit operations accept its presence. There
is no garbage collection, deduplication, or deletion for exported trees.

`trees` implements the read-only C1 ownership and identity check at the query
boundary. A `begin` record's `tree` must be the `project/` directory of a slot
directly under the current configured `edits` root; a `read-tree` or `opencode`
record must be under the current `exports` root. The slot basename must match
`molt-tree-<non-empty suffix>`. `tree` must equal exactly
`<canonical root>/<slot>/project` and `meta` exactly
`<canonical root>/<slot>/meta.json`, compared as canonical absolute path
strings. Aliases, `..` components and string-prefix neighbours do not match even
when they resolve to the same object. The roots are the resolved project
configuration paths; a configured root alias still works because it resolves
before the comparison. When the configured path differs from the canonical
root, the check strictly resolves its parent before and after each record and
compares the resulting final component with the canonical root. A missing final
component under a stable parent is reported as `missing`; a dangling or
circular alias, a parent that cannot be resolved, a resolution that cannot be
verified, an alias re-pointed during the read, or a present object with a
different identity is an error and not `missing`.

The check opens every root component without following symbolic links and
verifies the root and slot are real directories owned by the current user with
mode `0700`; a slot must not be a symbolic link. `meta.json` must be a regular
file owned by the current user with mode `0600` and one link. When present,
`project/` must be a real directory and not a symbolic link. The check does not
read or authenticate the `meta.json` content or the `project/` contents. The
whole index is checked before `--label` or `--role` filtering and before any
output, so one bad record rejects the query with `ProjectStateCorrupt` and exit
2, with empty standard output.

`missing: true` means that a verified, stably bound parent confirms a required
root component, the slot, or `project/` is absent at observation time. A present
slot with a missing or unsafe `meta.json`, a root or slot that exists with the
wrong type, owner or mode, or a `project/` that exists with the wrong type, is
an error and not missing. Before finishing each record, `trees` re-opens and
re-identifies the root, slot and metadata object, re-checks a `project/` first
observed to exist, and re-confirms a missing conclusion. An observed object
disappearing, being renamed, becoming a symbolic link or being replaced by a
different object rejects the query with exit 2; a readable old descriptor does
not count. This is a read-only binding check, not an atomic snapshot and not a
guarantee that an object remains after the command returns. It is not deletion
authorization, does not authenticate object contents, and does not provide a
post-return lifecycle guarantee.

If the same workspace later uses different canonical roots, rows recorded under
the old roots no longer match and `trees` exits 2 with empty standard output;
they are not reported as missing. Filtering does not hide them, and creating or
not creating the new roots does not change the result. Writers still publish and
append under the new roots. An index that mixes both root sets is not guaranteed
to be queryable after restoring the original configuration. Nothing migrates,
rewrites, prunes or ignores the old rows.

生命周期与 GC 安全语义提案见 [Tree Lifecycle](../research/tree-lifecycle.md)。

## Capacity and failure

The limits are 10,000 audit records, 1,000 draft metadata files, 10,000 tree
index lines and 64 MiB across audit, tree index, metadata, mode and blob files.
Orphans count toward capacity. Each
draft is also limited to 256 KiB per file and 2 MiB across its managed tree.
Capacity checks run before writes and promotion reserves enough audit bytes
for a changed commit before submitting it.

The workspace path must name a private directory owned by the current user.
Project commands open each path component without following symlinks.
The nonblocking project session lock, session JSON, and sidecar operations
use the same open workspace directory descriptor. The broker uses that
directory for promotion status and the generation and branch-head CAS.
New session JSON writes use a private temporary file, fsync it, rename it
over the session file, and fsync the workspace directory.
Blob and metadata writes fsync a private temporary file, rename it into
place, and fsync the containing directory. Each audit append fsyncs the
file and then the sidecar directory. Directory creation also syncs the
parent directory. If a write or sync fails, the command returns an error.
Tree metadata and tree index writes are the exception: they are best effort,
report a warning, and do not change the command result
(see [Tree metadata and index](#tree-metadata-and-index)).
A complete audit line may remain visible after a sync error. A draft failure
can leave unreferenced blobs or metadata. Abrupt shutdown can also leave a
temporary file, which requires manual inspection before writes can resume.
A partial audit line makes the chain unreadable. The kernel commit and the
local promotion audit append have separate durability points. If a promotion reports an audit write
failure after a kernel result, inspect broker status and history before
attempting another operation. An `off_override` append has the same boundary:
if `save --mode on` reports a local audit failure after the kernel commit,
the snapshot and session may already be advanced, so inspect broker status
and history before retrying. If the kernel reports an unresolved request,
recover the original request before deciding how to proceed. Recovery of a
lost promotion reply settles the broker request. The kernel history provides
its receipt when the sidecar promotion record was never appended.

There is no automatic cleanup. With project commands stopped, back up the
sidecar as a whole, keeping its private permissions. Clear capacity by
archiving the entire sidecar before starting a new one, or remove only
verified orphans manually. Removing referenced metadata or modifying audit
lines can break queries for prior records.
