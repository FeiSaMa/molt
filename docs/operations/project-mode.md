# Project mode state

`molt project mode` resolves and stores a local project mode. The mode file is
`<workspace>/project-state/mode.json`, where the workspace comes from
`project.json`. This state is local application metadata. It is not kernel
evidence, proof of execution, or an authenticated declaration.

## Commands

```text
molt project [--config PATH] mode show [--mode off|draft|auto|on]
molt project [--config PATH] mode set MODE [--actor human|agent]
molt project [--config PATH] mode clear [--actor human|agent]
```

`show` resolves in this order: its optional `--mode` override, a non-empty
`MOLT_PROJECT_MODE`, `mode.json`, `.molt/policy.json`'s `mode`, then the
built-in `auto` default. It reports `mode`, `source`, and `policy_mode`.
Invalid non-empty environment values, policy modes, or mode files return exit
2. `show` does not create `project-state` or `mode.json`.

`set` writes a record containing exactly `format`, `mode`, `updated_at`, and
`actor`. The format is `molt.project-mode/1`; JSON is canonical and
`updated_at` is UTC ISO 8601. `project-state/` and its mode file use permissions
`0700` and `0600`. Writes use a private temporary file, atomic rename, and
directory synchronization. `clear` unlinks the mode file and synchronizes the
directory. Neither command connects to the kernel, requires an edit session,
advances generation, changes `project-session.json`, nor appends an audit
record. Commands still acquire the existing workspace lock, which may create
`project-session.lock`.

The `actor` field is an unauthenticated caller declaration. `set off` and
`clear` require the caller to pass `--actor human`; other `set` modes default
to `agent`. This is not identity verification or an authorization boundary.

The sidecar inventory validates the mode file as a regular, single-link file
owned by the current user with mode `0600`. Symlinks, invalid permissions,
unknown fields, non-canonical JSON, and unsupported mode values are refused
without returning file contents. The file counts against the sidecar capacity
but is not part of the audit chain.

Mode is currently stored and resolved only. It does not route `skip` or
`draft`, gate `save`, or change `advise`. Binding mode to `advise` and `save`
belongs to a later slice. Existing `skip`, `draft`, `drafts`, `why`, and
`promote` behavior remains independent of this file.
