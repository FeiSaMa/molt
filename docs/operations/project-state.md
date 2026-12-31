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
molt project --config PATH trees --check-metadata [--label TEXT] [--role begin|read-tree|opencode]
molt project --config PATH tree-inventory
```

- `skip` compares the current edit with the session baseline and records the
  sorted paths that were added, modified, or deleted. An empty list is valid.
- `draft` captures every present managed file from the current edit and
  requires at least one. It records the session generation, head and branch.
  Both commands require an existing edit session with no pending request.
  They run with the kernel stopped and leave the session and edit tree intact.
- `tree-inventory` is the read-only slot and index observation described in
  [Tree inventory](#tree-inventory). It takes no filter arguments and does not
  require a session, sidecar, broker or kernel.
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
directories. Project configuration rejects `project-state`, `run-state`,
`session-state`, `permission-state` and paths below any of them as reserved in the managed file list. Only the committed managed file contents enter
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
Plain `trees` remains unchanged and does not read metadata payloads; the
explicit pairing check is described in
[Tree metadata check](#tree-metadata-check).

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

## Tree metadata check

`trees --check-metadata` is the explicit pairing gate between the tree index and
the `meta.json` records it references. The flag is opt-in: plain `trees`, the
three publishing commands, `tree-inventory` and the persisted formats are
unchanged, and the default query still does not read metadata payloads. The
command accepts the same exact `--label` and `--role` filters; they select rows
from the checked result and never narrow which index lines, roots or slots are
observed.

After the common CLI gates, the command loads only the project configuration,
the workspace and this workspace's `trees.jsonl`. It does not load the project
session, create the session lock, connect to the broker or kernel, enumerate
either root, or read `project/`, `preparing/` or any tree content. It takes no
lock on the index, so a concurrent publisher's nonblocking append is never made
to skip because of this command. Configuration, workspace, sidecar and index
are checked globally even when the index is empty or missing; a valid empty or
missing index returns `[]`. Only roots and slots referenced by valid index
lines are observed: an unreferenced root does not fail the query because of its
own type, owner, mode or absence. A statically unsafe workspace, sidecar or
index still fails an otherwise empty check.

Every index line must be canonical JSON with format `molt.tree-index/1`, pass
the existing schema and size limits, and name a slot directly under the root
for its role with exact `<canonical root>/<slot>/project` and
`<canonical root>/<slot>/meta.json` paths. Only after the full index passes
these textual checks is the same-slot `read-tree` plus `opencode` role conflict
evaluated. A reported conflict needs no slot or metadata object to exist or be
readable, and is not hidden by an earlier missing or unsafe slot. Different
canonical roots with the same slot basename do not conflict. Identical duplicate
lines are preserved in file order; each line is compared separately.

Line-local textual failures — a partial trailing line, an empty or oversized
line, non-canonical JSON, a schema failure, or a `tree`/`meta` path outside the
role's canonical root and slot — report the smallest original 1-based line
number with an ` (index line N)` suffix. Index-global safety or limit failures
(unsafe workspace, sidecar or index, the index byte limit and the record limit)
carry no line number and are decided before any line-local failure.

For each referenced slot, the root must be a real `0700` directory owned by the
current user, or a stable configured alias to one. The slot must be a real
`0700` directory and `meta.json` a current-user `0600` single-link regular file.
`meta.json` must be canonical UTF-8 JSON without a trailing LF and must pass
`molt.tree-meta/1`; only its pinned object is opened for data. The metadata and
its index line are then compared strictly for `role`, `snapshot`, `generation`,
`branch`, `label`, `task_sha256`, `session`, `created_at`, `writer`, `pinned`
and `retention_until`. Values are not normalized: the original `created_at`
spelling, Unicode text and the `sha256:` prefix must be identical, `Z` and
`+00:00` are different, and `null` is not an empty string. `format` is validated
per record type and is not compared across types. `tree` and `meta` exist only
on the index line; `meta.json` has no such fields. `missing: true` is returned
only when the slot and metadata match and a stably bound parent confirms
`project/` is absent; a missing or unsafe root, slot or `meta.json` is a static
failure. Opening `project/` for the first time must itself succeed: for a
referenced line an unsafe or unidentifiable first observation is a static
failure (exit 2). Once `project/` has been opened, any later failure to recheck
it — name binding, identity read, disappearance or replacement — is observed
drift (exit 3), not a static failure. Ordinary `trees` keeps its existing
binding status for both cases. No row is printed for a failed check.

Diagnostics use original 1-based index line numbers and fixed category, role and
field names; metadata and index values are not echoed. A static failure exits 2.
A stably unreadable or malformed metadata payload also exits 2. Global safety
and limit failures are decided before line-local text failures; line-local text
failures take the smallest line number; the role conflict is decided before any
slot is observed; observation stops at the first failing line. If an established
binding, safety attribute, trusted absence or payload version changes during the
observation, including a same-size in-place rewrite, replacement, appearance
after a trusted absence, or a later failure after an earlier slot was accepted,
the command exits 3 and asks the caller to re-observe. Every observed line keeps
its own binding and version evidence for the closing recheck, so a metadata
version, identity or attribute change between duplicate lines for one slot is
drift even when the later line itself compares clean. Drift overrides every
static result. Established workspace, sidecar, index, root, slot, metadata and
`project/` evidence is closed again before either result, whether the check
succeeds or stops at the first static failure. On success, standard output is
one UTF-8 JSON array holding the original index fields plus `missing`, one
trailing LF and empty standard error. Exit 2 and exit 3 leave standard output
empty. A failure before the first output byte also exits 1 with empty standard
output; a write failure after output began exits 1 and may leave an
already-written prefix, which is not retracted or retried. The command is not an
atomic snapshot, does not prove that the index is complete or durably
committed, and is not deletion authorization.

The configuration file is a control input with its own bounded observation
window. Its final object is pinned first and must be a regular file of at most
64 KiB; it is read once through the pinned object. The read is accepted only
when the pinned object, the explicit `--config` path (including a stable alias
to a regular file) and the content version are unchanged across that read. An
observable rewrite, replacement or alias re-point during the window exits 3,
including when the read itself failed. Once the window closes, the captured
configuration is the control input for the rest of the command; later
replacement of the file or its alias does not by itself change the result. The
selected workspace and referenced roots are then re-observed for the duration
of the check. The configuration and each metadata file are limited to 64 KiB;
the index keeps its existing 10,000-line, 64 MiB total and 64 KiB per-line
limits. An over-limit input exits 2 without truncation.

## Tree inventory

`tree-inventory` is a read-only observation of the current `edits` and
`exports` roots and this workspace's `trees.jsonl`. It does not load the
project session, create the session lock, initialize sidecars or connect to
the kernel. It opens the configured workspace only when it exists and is
owned by the current user without group or other permissions. It never
creates a root, slot or sidecar. It takes no lock on the tree index, so a
concurrent writer's nonblocking append is never made to skip because of this
command. The result is not an atomic snapshot and carries no post-return
guarantee. `trees` and the publishing commands are unchanged.

The command takes only the project configuration and has no filter
arguments. Relative `workspace`, `edits` and `exports` values are resolved
from the directory of the explicit `--config` spelling, not from the parent
of a resolved alias target. Only `edits` and `exports` accept
stable configured aliases, as in `trees`: final or ancestor symbolic links
are resolved for the explicit configuration spelling, then all observation
and output use the canonical root. A missing root under a stable parent is
reported as missing; a dangling or circular alias, a relative root with an
unverified component, or a binding that cannot be verified exits 2.

The explicit configuration file may itself remain an alias to a regular
file. Its final object is pinned first and must be a regular file of at most
64 KiB whose bytes decode to a JSON object; it is read once through the
pinned object. The pinned file's
identity and content version are compared before and after the read attempt,
including when the read itself failed. The initially resolved path and the
explicit `--config` path are then checked only for the same regular-file
identity; those checks do not resample the content version. A failed recheck
or a sampled mismatch exits 3 with no standard output and asks the caller to
re-observe. A same-inode rewrite that follows the post-read sample is not
promised to be observed, even if it persists through the path recheck. A
special node is never opened as data. After a
successful check the captured configuration is used; later replacement of
the file or its alias does not by itself change the result. If an
established configuration-to-root, workspace, root, sidecar or index binding
changes, or the index appears, disappears or changes version during the
observation, the command exits 3 and emits no standard output.

The observation set for each root is the matching `molt-tree-<non-empty
suffix>` direct names first seen under the canonical root plus the slots
referenced by the valid index. Other names do not produce rows. A matching
non-directory is observed as an unsafe slot, not a trusted tree. Only direct
slot names and the three fixed entries are inspected; the command never
descends into `project/`, `preparing/` or any staged tree, and never scans an
old root or another workspace.

`edits` rows come first, then `exports`; slots in one root are ordered by
Unicode code point. Each slot produces exactly one JSON object:

| Field | Value |
| --- | --- |
| `root` | `edits` or `exports`. |
| `slot` | Canonical absolute slot path. The name is not an inode proof. |
| `observation` | `verified`, `missing`, `unsafe`, `unverifiable` or `changed`. |
| `index_refs` | Matching lines as `[{"line": N, "role": "..."}, ...]`, or `[]`. |
| `project`, `meta`, `preparing` | `present` or `missing` when `verified`; otherwise null. |
| `layout` | `project_present`, `project_without_meta`, `preparing` or `incomplete` when `verified`; otherwise null. |
| `temporary_entries` | Direct names with the non-empty `.meta-*` prefix when `verified`; otherwise null. |
| `unknown_entries` | Other direct names excluding `project`, `meta.json` and `preparing` when `verified`; otherwise null. |

`project_present` means `project/` and `meta.json` are present and
`preparing/` is missing. `project_without_meta` means only `project/` is
present. `preparing` means only `preparing/` is present. Every other
combination, including `project/` together with `preparing/` or only
`meta.json`, is `incomplete`. `project_present` does not authenticate publish
history or content. A slot that was absent from the first root scan and is
only referenced by the index is `missing` only after both observations and
the root recheck confirm stable absence; an unsafely typed or owned slot is
`unsafe`. A previously seen slot or inspected direct entry that disappears,
appears or is replaced during the observation is `changed`; an error without
enough evidence to establish the shape or a change is `unverifiable`.

Each index line must be canonical JSON with format `molt.tree-index/1` and
must pass the existing schema, file safety, line count and byte limits. Its
`role` selects the current root: `begin` uses `edits`; `read-tree` and
`opencode` use `exports`. Its `tree` and `meta` values must exactly name
`<canonical root>/<slot>/project` and `<canonical root>/<slot>/meta.json`.
Old roots, wrong role roots, cross-slot paths, non-exact spellings, aliases
and every other bad line exit 2 with empty standard output, whether or not
the referenced path exists. Duplicate lines are preserved. One slot may
reference several lines and roles; the output never infers a slot-level role
or publisher. `index_refs: []` only means that this index view had no
matching path. It says nothing about inode history, persistence, current
availability or external holders, and is not compared with `meta.json`
content.

The canonical root and slot must be real directories owned by the current
user with mode `0700`. `project/` only needs to be a real directory.
`meta.json` must be a regular file owned by the current user with mode `0600`
and one link. `preparing/` must be a real directory owned by the current user
with mode `0700` or `0500`. Probes use non-following identity, type and
attribute operations and directory listings only. The command does not read
`project/`, `preparing/` or `meta.json` payloads and does not access entries
that are only counted. Apart from the explicit configuration file, the only
object opened for data is the tree index after its regular-file safety checks
and after it is pinned for this observation; a replaceable name is never
opened as data, and a special node is never opened as data.

The index is read with the existing 10,000-line and 64 MiB limits and a
64 KiB limit per line. Each root scan is limited to 20,000 direct entries
including non-matching names, and each slot scan to 100,000 direct entries
including known and unknown names. A scan stops as soon as one entry beyond its
limit is pulled, so the full directory is never materialized. These are bounded
observations, not truncated output: exceeding a limit exits 2. No recursion or
implicit cleanup runs.

On success standard output is one UTF-8 JSON array, possibly `[]`, with one
trailing LF and empty standard error. Bytes do not depend on the locale or
`PYTHONIOENCODING`. Inventory bytes are written unbuffered, so there is no
buffered payload for interpreter shutdown to flush again. A detected short
write, `BrokenPipeError` or `BlockingIOError` exits 1; already-written bytes
are not withdrawn. Invalid input, an over-limit observation, an
unrepresentable or control-character slot path, or a static safety failure
exits 2 with a diagnostic on standard error. This includes an ordinary
configuration read error, an over-limit configuration, ordinary JSON
rejection, and a rejected non-object or configuration structure. An observed
configuration read-window mismatch or failed recheck, and an observed global
binding or index version change, exit 3 with a diagnostic and no standard
output; re-observe rather than treating it as a lock conflict. JSON decoding
that exhausts the recursion limit remains an outer failure (exit 1), as do
other outer failures. Local conditions are reported only in the array. The
command does not report
`deletable`, `garbage`, `orphan` or `active`, and `missing` does not mean
deleted, collected or safe to remove.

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
