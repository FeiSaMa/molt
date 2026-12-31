# Project advise policy and rules

This document specifies the advice and save binding slices of [ADR-0027](../decisions/0027-project-mode-and-advise.md). It reads and validates policy, computes deterministic `molt project advise` results, and can bind auto/on saves to an advice decision and captured content manifest. This slice does not write kernel extensions, tree indexes, garbage collection, or LLM decisions.

See the [project state sidecar](project-state.md) for local `skip`, `draft`, and `promote` commands.
Local mode storage and resolution are specified in [project mode state](project-mode.md). `advise` uses that resolution for its `mode` and `mode_source` fields and remains read-only. `save --advice` is an optional gate. When `require_advice=true`, auto/on saves require `--advice`. Without `--advice`, advice does not participate in save when `require_advice=false`.
The `project-state`, `run-state`, `session-state` and `permission-state` paths and their descendants are reserved and cannot appear in `project.json`'s `files` list.

## Policy

The only convention-based policy location is `.molt/policy.json` at a repository root. Policy uses UTF-8 JSON with `format: "molt.policy/1"` and integer `version: 1`. Unknown policy fields are rejected at every object level. Policy, config, and diff-stat JSON reject duplicate keys, invalid UTF-8, and nesting that exceeds the parser limit. Input is limited to 64 KiB. The original policy text and all decoded JSON strings, including keys and nested values, are scanned for high-confidence credential patterns including PEM private keys, AWS access key IDs, GitHub tokens, Slack tokens, and `sk-` tokens. A hit reports only `policy contains a credential-like value`.

| Field | Type and default | Validation or meaning |
| --- | --- | --- |
| `mode` | `off\|draft\|auto\|on`, `auto` | Default operating mode for advice |
| `default_branch` | string, `main` | Non-empty, at most 120 characters, no controls |
| `require_reason` | boolean, `true` | Parsed only in this slice |
| `require_advice` | boolean, `false` | Requires `save --advice` in auto/on mode |
| `files.ignore` | string array, `[]` | At most 64 normalized glob patterns |
| `files.sensitive` | string array, `[]` | Appends to built-in sensitive patterns |
| `files.contract` | string array, `[]` | Appends to built-in contract patterns |
| `task_classes` | unique non-empty string array | Default is `unknown`, `docs`, `test`, `code`, `config`, `infra`; each at most 64 characters |
| `rules` | object, `{}` | Reserved and must remain empty |
| `thresholds` | object | See thresholds below. Counts are positive integers and confidence is a number in `[0, 1]` |
| `privacy.record_label` | boolean, `false` | Parsed only in this slice |
| `privacy.record_session` | boolean, `false` | Parsed only in this slice |
| `retention.draft_days` | integer, `0` | Non-negative, parsed only |
| `retention.tree_days` | integer, `0` | Non-negative, parsed only |
| `reason` | string, `""` | At most 200 characters, no controls, never included in advice |

Threshold defaults are `small_files=1`, `small_lines=10`, `many_files=5`, `large_diff_lines=50`, `cross_modules=2`, `max_files_snapshot=20`, `max_changed_lines_snapshot=400`, and `auto_confidence=0.6`.

Policy discovery order is `--policy PATH`, `.molt/policy.json` beside `--config`, `.molt/policy.json` while walking from the current directory toward its parents, then the built-in policy. Discovery advances only when a candidate is absent. A missing explicit policy or an invalid candidate yields an error. File policy digests hash original bytes. Built-in policy digest hashes canonical JSON of the built-in policy. The reported policy path is relative to the current directory and normalized to NFC when the file is within that directory. A policy outside that directory is reported by its absolute path.

R2 uses NFC-normalized comparison keys relative to the repository root. The root is the config file's parent when `--config` is supplied. For a file policy without config, the root is the policy file's parent, or one level above it if that directory is named `.molt`. When using the built-in policy without config, the root is the current directory. R2 always checks `.molt/policy.json` and also checks the effective policy file when it is within that root.

## Command and inputs

```text
molt project [--config PATH] advise --task TEXT [--task-class CLASS] \
  [--changed PATH]... [--diff-stat PATH|-] [--manifest PATH|-] [--request auto|snapshot] \
  [--branch BRANCH] [--policy PATH] [--mode off|draft|auto|on] [--json]
```

`--task` must be non-empty, at most 2,000 characters, and contain no NUL. It does not affect the rules, output, or identifiers. `--changed` is repeatable and defaults to an empty list. Changed paths are normalized to NFC, sorted, and must be unique. They are never opened or statted. `--config` is optional for advise. A supplied config is read once and must contain exactly `workspace`, `edits`, `exports`, and `files`. The first three values are non-empty strings and `files` is a non-empty array validated using the same managed path rules as file capture. This rejects reserved `.git`, `.env`, and `.env.*` components regardless of case, duplicate entries, and file/directory prefix conflicts. Only `files` is used to derive managed status. Advise opens the configured workspace only to read `project-state/mode.json`; it does not resolve or stat the edits or exports directories. A missing workspace is treated as having no mode file.

Mode precedence is `advise --mode` (`cli`), non-empty `MOLT_PROJECT_MODE` (`env`), `<workspace>/project-state/mode.json` (`mode-file`), policy `mode` (`policy`), then built-in `auto` (`default`). An empty environment value is ignored. Invalid non-empty environment values exit 2 with `invalid MOLT_PROJECT_MODE`. A mode file is considered only when `--config` is supplied. Existing mode files are read and validated even when CLI or environment overrides them. An unsafe or invalid mode file exits 2 with `project-state is corrupt or unsafe`, without returning its contents. Advice does not create the workspace, `project-state`, a mode file, a lock, or any other directory, and it does not connect to the kernel.

Paths supplied with `--changed` and in diff-stat rows are relative to the repository root defined above. Changed paths, diff-stat row paths, and policy patterns reject absolute paths, empty components, `.` and `..`, backslashes, C0/C1 controls, DEL, and NUL. The characters `*`, `?`, and `[` are literal in changed paths and diff-stat rows. Glob matching applies to policy `files.*` patterns, including the built-ins, and is case-sensitive via `fnmatch.fnmatchcase`. Each pattern is matched against the full path. A pattern without `/` also matches the basename. A leading `**/` may match zero directory levels, so `**/systemd/**` matches `systemd/example.conf`, and `**/*.service` matches `deploy.service`.

Relative file arguments to `--policy`, `--config`, and `--diff-stat` are resolved from the current working directory. File arguments are normalized to absolute paths lexically, collapsing `.` and `..` without resolving symlinks. A leading `//` is normalized to `/`. Every directory component must be opened without following symlinks and the final component must be a regular non-symlink file. File access errors omit the input path. `--diff-stat -` reads up to 64 KiB from standard input. The JSON diff-stat has this shape.

```json
{"files":[{"path":"src/module.py","added":4,"deleted":2}]}
```

Each row has exactly `path`, `added`, and `deleted`. Counts are non-negative integers and normalized paths must be unique. A missing diff-stat and a path-set mismatch carry separate confidence penalties. R12 requires coverage of every changed path, including ignored paths. If all changed paths are ignored and diff-stat is absent, R12 yields `ask`. Extra rows alone incur `diffstat_mismatch` when all changed paths are covered.

`files.ignore` excludes matching changed paths from the file and module counts and from R0, R7, and R9. R9 uses added and deleted lines from non-ignored changed paths. `changed_lines` sums added and deleted lines for all matching changed paths, including ignored paths, and feeds R5 and R8. Sensitive, policy-self, and contract rules inspect all changed paths.

Advice reads only policy, optional config, optional diff-stat input, and `<workspace>/project-state/mode.json` when `--config` is supplied and the configured workspace exists. It does not read files passed via `--changed`, create directories, write files, connect to the kernel, or invoke git. `managed` maps each changed path to `true` or `false` when config is supplied and `null` otherwise. Missing config yields `stats.unknown` counts and no unmanaged confidence penalty.

Unknown commit outcomes stay outside advice inputs and inference. Query or recover the outcome with the original request ID.

## Rules and confidence

Decision severity is `ask > snapshot > draft > skip`. For equal severity, higher priority wins, then rule ID sorts lexically. Every matched rule is returned in that order. The final `requires_human` is the OR of matched rules.

| Rule | Condition | Decision | Human required | Priority |
| --- | --- | --- | --- | ---: |
| R0 | No non-ignored files | skip | no | 10 |
| R1 | Built-in or policy sensitive path among all changed paths | ask | yes | 100 |
| R2 | Repository-root `.molt/policy.json` or the effective policy file within that root changed | snapshot, or ask in `off` mode | yes | 90 |
| R3 | Built-in or policy contract path among all changed paths | snapshot, or ask in `off` mode | only in `off` mode | 80 |
| R4 | `--request snapshot` | snapshot | no | 60 |
| R5 | Non-ignored files exceed 20, or changed lines exceed 400 by default | ask | yes | 70 |
| R6 | Non-ignored module count is at least 2 by default | snapshot | no | 50 |
| R7 | Non-ignored file count is at least 5 by default | snapshot | no | 40 |
| R8 | Changed lines are at least 50 by default | snapshot | no | 30 |
| R9 | Complete statistics for all changed paths, at most 1 non-ignored file, and at most 10 lines changed in non-ignored files, with no R1/R2/R3/R5 | skip | no | 20 |
| R10 | No other rule matched | draft | no | 5 |
| R11 | Confidence is below 0.6 by default | ask | yes | 200 |
| R12 | At least one path changed and diff-stat is absent or lacks a row for any changed path, including ignored paths | ask | yes | 95 |

R5 uses strict `>` limits. Thus exactly 20 files or 400 lines does not trigger R5, while R7 or R8 may still produce snapshot. R11 and R12 are evaluated independently. R12 reports `change statistics incomplete` and sets `save_allowed` to `false`.

Confidence starts at `1.0`, subtracts each applicable penalty once, clamps to `[0, 1]`, then rounds to three decimals. Penalties are emitted in this fixed order:

| Penalty | Condition | Amount |
| --- | --- | ---: |
| `unknown_task_class` | Class omitted, `unknown`, or absent from policy classes | 0.15 |
| `missing_diffstat` | No diff-stat supplied | 0.15 |
| `diffstat_mismatch` | Supplied path set differs from changed path set | 0.05 |
| `unmanaged_files` | At least one changed path is unmanaged | 0.20 |

## Built-in path patterns

Built-in sensitive patterns are `.env*`, `*.pem`, `*.key`, `*.p12`, `*secret*`, `*credential*`, `id_rsa*`, `id_ed25519*`, `.ssh/**`, `.aws/**`, `.netrc`, and `.git-credentials`.

Built-in contract patterns are `schemas/**`, `docs/decisions/**`, `AGENTS.md`, `CONTRIBUTING.md`, `.github/**`, `CODEOWNERS`, `**/sudoers*`, `**/*.service`, `**/*.timer`, and `**/systemd/**`.

With `fnmatch.fnmatchcase`, `*` can span `/`. The `**/sudoers*` pattern matches `sudoers`, `etc/sudoers`, and paths such as `sudoers-cache/README.md`. R2 compares literal keys.

## Output and stability

Successful advice, including `decision: "ask"`, exits 0 and writes one JSON object to stdout. Invalid arguments, inputs, policy, or paths exit 2 and write `error: ...` to stderr. `--json` is accepted for CLI compatibility and has no effect because output is always JSON. Callers must inspect both the JSON result and stderr rather than relying only on the exit code. Advice does not guarantee file contents stayed unchanged between advice and a later save.

The result uses `format: "molt.advise/1"` and includes `decision`, `mode`, `mode_source`, `task_class`, normalized `files`, `stats`, `branch`, confidence and penalties, ordered reasons, `requires_human`, `save_allowed`, `guard`, `managed`, `policy`, and `advice_id`. `mode_source` is one of `cli`, `env`, `mode-file`, `policy`, or `default`. `save_allowed` is true only for `draft` or `snapshot` when no human review is required. `advise` is read-only. `save --advice` is an optional gate, required for auto/on when `require_advice=true`. Without `--advice`, advice does not participate in save when `require_advice=false`.

The output object has this shape. Digest values below are illustrative.

```json
{
  "format": "molt.advise/1",
  "decision": "skip",
  "mode": "auto",
  "mode_source": "default",
  "task_class": "docs",
  "files": ["README.md"],
  "stats": {"files": 1, "changed_lines": 10, "modules": 1, "ignored": 0,
             "managed": 0, "unmanaged": 0, "unknown": 1},
  "branch": "main",
  "confidence": 1.0,
  "confidence_penalties": [],
  "reasons": [{"rule": "R9", "decision": "skip", "priority": 20,
                "requires_human": false, "detail": "small change"}],
  "requires_human": false,
  "save_allowed": false,
  "guard": {"policy_sha256": "sha256:…", "rules_sha256": "sha256:…",
            "mode": "auto", "branch": "main", "files_sha256": "sha256:…"},
  "managed": {"README.md": null},
  "policy": {"source": "builtin", "path": null, "version": 1, "sha256": "sha256:…"},
  "advice_id": "sha256:…"
}
```

`guard.rules_sha256` hashes canonical JSON of built-in patterns, user patterns, thresholds, and task classes. `guard.files_sha256` hashes canonical JSON of sorted changed paths. `advice_id` hashes canonical JSON of the stable result fields plus the policy SHA-256. It excludes policy path and timestamps, so equal effective input yields the same identifier when policy bytes are the same.

Example results with complete diff-stat unless otherwise specified.

| Input | Decision | Reason |
| --- | --- | --- |
| One file, 10 changed lines | `skip` | R9 small change |
| At least one changed path, even if all are ignored, with no diff-stat | `ask` | R12 change statistics incomplete |
| Five non-ignored files | `snapshot` | R7 many files |
| A sensitive path such as `token.pem` | `ask` | R1 sensitive path |
| Policy file changed while mode is `off` | `ask` | R2 policy path changed |

```sh
molt project advise --task "update a typo" --task-class docs \
  --changed README.md --diff-stat changes.json
```

The result contains paths and deterministic counts, but never the task text or policy `reason`.

The command also accepts an optional caller-supplied content manifest.

```sh
molt project advise --task "review inputs" --manifest advice-manifest.json
```

`--manifest PATH` resolves relative paths from the current working directory. `--manifest -` reads at most 64 KiB from stdin. The JSON object must contain exactly these three keys and no others.

```json
{"format":"molt.advice-manifest/1","version":1,"files":{"README.md":"sha256:<64 lowercase hex>"}}
```

`version` must be the integer `1`. `files` may contain at most 64 entries. Each path uses the same normalized relative POSIX path rules as other project advice inputs, and each digest must match `sha256:[0-9a-f]{64}`. With `--config`, every manifest path must be listed in the config's managed `files`.

Without `--config`, advice validates manifest paths with `normalize_path` only. A later save binding requires the manifest path set to match the captured managed-file set exactly, so advice does not enforce save-specific path length or reserved-name restrictions.

The manifest is a caller declaration. Advice does not inspect or stat the listed files. Its guard digest is `sha256:` plus the SHA-256 of canonical JSON bytes for `{"files": {<normalized path>: <original digest>, ...}}`, with object keys sorted. The manifest changes `guard.manifest_sha256` and therefore `advice_id`, while leaving R0–R12 decisions unchanged. Without `--manifest`, the guard and advice identity retain their existing shape and values.

`save --advice PATH|-` requires a complete `molt.advise/1` object, including a manifest digest. It validates its stable `advice_id`, policy and guard consistency, current policy source/hash/path/version, current-policy `rules_sha256`, resolved mode/source and session branch. `rules_sha256` is recomputed from the policy resolved for this save. Advice must decide `snapshot`, set `save_allowed` to true, set `requires_human` to false, and mark every changed managed path as managed. The `files` list must be normalized, sorted and unique. `--advice -` reads the complete input from stdin. Provide the whole object and end stdin, or save will continue holding the workspace lock while it waits for input.

Save captures contents once. Its manifest digest covers every currently existing managed file in that capture, using canonical JSON for `{"files":{"<path>":"sha256:<file hash>"}}`. The digest must match `guard.manifest_sha256`. A content, policy, mode, mode-source or branch mismatch returns exit 3. Invalid structure, identity, decision, paths or managed coverage returns exit 2. Advice files reject symlinks and inputs over 64 KiB. A missing required `--advice` preserves the existing fail-closed exit 2 error. An explicitly supplied advice is always validated, even when `require_advice` is false.

The binding is a cooperative workflow gate, not an adversarial security control. `advice_id` is an ordinary content hash that checks internal consistency and does not prove `advise` generated the file. The same OS user who can write the advice file can change its decision and recompute the ID. A direct `version commit` can bypass the project gate, and this design makes no tamper-proof claim. The binding does not provide an atomic filesystem snapshot spanning advice generation and save capture. This slice writes no kernel `ext` data. The manifest is not stored and does not alter project state.
