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
molt project --config PATH save --reason TEXT [--reason-source TEXT] [--mode off|draft|auto|on] [--promote]
```

`show` resolves in this order: its optional `--mode` override, a non-empty
`MOLT_PROJECT_MODE`, `mode.json`, `.molt/policy.json`'s `mode`, then the
built-in `auto` default. It reports `mode`, `source`, and `policy_mode`.
Invalid non-empty environment values, policy modes, or mode files return exit
2. `show` does not create `project-state` or `mode.json`.

`save` uses the same precedence, with its own `--mode` as the explicit
override. Its routing is:

| Resolved mode | `save` behavior |
| --- | --- |
| `off` | Returns exit 2 before kernel access or local pending recovery checks. Use `skip --reason` or explicitly pass `--mode on` to save. |
| `draft` | Captures the current managed edit into the local draft sidecar without kernel access or session/generation updates. The returned draft includes `mode` and top-level `source` for the mode source. The reason source is in `reason.source`. `--promote` first requires a running kernel, then promotes the newly captured draft and returns the promoted record with `mode` and `source`. |
| `auto` or `on` | Checks local pending recovery before the advice gate, then uses the existing kernel commit and activation path. With `require_advice: true`, returns exit 2 and requests the not-yet-implemented `--advice` option, including when `--mode on` overrides `off`. `--promote` returns exit 2 with `--promote requires draft mode` before pending recovery or kernel work. |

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

`save` routes mode as described above. Mode does not change `skip` or direct
`draft`; advice binding and the `--advice` gate remain future work. `advise` resolves mode with
the same precedence and reports its source as `cli`, `env`, `mode-file`,
`policy`, or `default` in `mode_source`. It reads `mode.json` only when
`--config` is supplied, validates an existing file even when an override is
active, and does not create a workspace, state directory, lock, or mode file.
Existing `skip`, `draft`, `drafts`, `why`, and `promote` behavior remains
available independently of the mode file.

After a successful `begin`, an off mode produces a one-line advisory warning
on stderr. It is best-effort, does not affect the begin result, and appears only
when mode resolution succeeds and resolves to `off`.
