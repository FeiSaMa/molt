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
molt project --config PATH save --reason TEXT [--reason-source TEXT] [--mode off|draft|auto|on] [--promote] [--advice PATH|-]
```

`show` resolves in this order: its optional `--mode` override, a non-empty
`MOLT_PROJECT_MODE`, `mode.json`, `.molt/policy.json`'s `mode`, then the
built-in `auto` default. It reports `mode`, `source`, and `policy_mode`.
Invalid non-empty environment values, policy modes, or mode files return exit
2. `show` does not create `project-state` or `mode.json`.

`save` uses the same precedence, with its own `--mode` as the explicit
override. Its routing is:

The advice/save binding is a cooperative workflow gate, not an adversarial
security control, as described in the [project advise contract](project-advise.md).

| Resolved mode | `save` behavior |
| --- | --- |
| `off` | Returns exit 2 before kernel access or local pending recovery checks. Use `skip --reason` or explicitly pass `--mode on` to save. |
| `draft` | Captures the current managed edit into the local draft sidecar without kernel access or session/generation updates. The returned draft includes `mode` and top-level `source` for the mode source. The reason source is in `reason.source`. `--promote` first requires a running kernel, then promotes the newly captured draft and returns the promoted record with `mode` and `source`. |
| `auto` or `on` | Checks local pending recovery, requires `--advice` when `require_advice: true`, captures managed contents once, validates any supplied advice and its manifest binding, then uses the existing kernel commit and activation path. Advice policy, mode/source, branch or content mismatch returns exit 3. Invalid advice structure or decision returns exit 2. `--promote` returns exit 2 with `--promote requires draft mode` before pending recovery or advice validation. |

The built-in `auto` mode with `require_advice: false` preserves the existing
save output and behavior. Explicit `--mode on` can override a resolved `off`
without a dedicated `off_override` record. A successful commit still receives
the normal kernel audit record.
Invalid environment, mode-file, or policy inputs return exit 2 before save
routes to draft or kernel commit, including when `--mode` is supplied.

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

`save --advice PATH|-` binds advice to the canonical digest of all currently
existing managed files captured for that save, including files beyond the
changed-path list. Advice generation and save capture are not an atomic
filesystem snapshot. No advice metadata is written to kernel `ext`. Draft mode
rejects `--advice`, while off mode keeps its existing off error. `advise` resolves mode with
the same precedence and reports its source as `cli`, `env`, `mode-file`,
`policy`, or `default` in `mode_source`. It reads `mode.json` only when
`--config` is supplied, validates an existing file even when an override is
active, and does not create a workspace, state directory, lock, or mode file.
Existing `skip`, `draft`, `drafts`, `why`, and `promote` behavior remains
available independently of the mode file.

After a successful `begin`, an off mode produces a one-line advisory warning
on stderr. It is best-effort, does not affect the begin result, and appears only
when mode resolution succeeds and resolves to `off`.
