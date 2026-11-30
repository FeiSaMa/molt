# M2-01 OpenCode side-effect-free adapter validation

**Status** — Scoped to reading a pinned snapshot with synthetic inputs. M1 and M2 acceptance remain open.

## OpenCode profile

- Observed `opencode v2.4.2` from `opencode --version`. Record the actual version for each run.
- Commands `molt project opencode -- debug agents` and `molt project opencode -- debug config`. Supply `--config <project.json>` before `opencode` when invoking the project CLI directly.
- The wrapper exports the active snapshot as a fresh read-only tree and launches the `opencode` on `PATH` with `--standalone` and that tree as its working directory. It creates a temporary `HOME` beside the tree under the configured exports directory and sets `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME`, and `XDG_STATE_HOME` to `config`, `data`, `cache`, and `state` beneath that home. It forwards non-`OPENCODE_*` host variables with those path overrides, drops inherited `OPENCODE_*` variables, and sets `OPENCODE_DISABLE_AUTOUPDATE` and `OPENCODE_DISABLE_MODELS_FETCH` to `true`.
- With the synthetic configuration, `debug agents` inspects local configuration without a model call. Stdout is the OpenCode agent list as a JSON array, including the agent from `.opencode/agents/demo.md`. `debug config` inspects the effective configuration. The wrapper emits `{"snapshot": "…", "tree": "…"}` on stderr before launching OpenCode. OpenCode diagnostics can follow the pin.
- Both tests save the agent with description `Synthetic pinned agent`, then change the edit directory to `Unsaved edit agent`. They verify that a fresh export contains the saved content and compare contents and modes exactly for the edit directory, reference export, and workspace paths outside `project-state/trees.jsonl`. They verify that `project-state/trees.jsonl` preserves its original bytes as a prefix and retains mode `0600`. Exactly one nonempty JSONL record is appended with `role` set to `opencode`, `snapshot` matching the stderr pin with a `sha256:` prefix, and `branch` set to `null`. OpenCode can create logs or local data under its temporary HOME and XDG paths.
- Invalid wrapper arguments or an unavailable snapshot can fail before a pin is emitted. A missing executable can fail after the pin is emitted. After a successful launch, the exit status comes from OpenCode. Check the exit status, pin and expected stdout together.
- CI runs a fake executable to check the wrapper arguments, working directory, temporary paths, and both `OPENCODE_DISABLE_*` settings. The real `debug agents` probe checks the saved description in the agent list and passes only `PATH` to the wrapper, leaving host provider credentials and proxy variables out of the probe. It runs when `opencode --version` succeeds and reports a skip reason when the executable or version probe is unavailable.

## Codex profile

- Observed version `codex-cli 0.171.0-alpha.13.2`.
- The prior local trial ran `codex exec -C <pinned-tree> -s read-only --skip-git-repo-check -` with a read-only prompt on stdin. Codex read `opencode.json` and `.opencode/agents/demo.md` and reported `---` as the first line of `demo.md`. The SHA-256 `ec5918f4685cfc5510b7aaf479e0fee4cda0a6c5e511c92dbb00ab79aa3b4d78` identifies the older input with description `Pinned demo agent`. The current test fixture `DEMO_TEXT` uses `Synthetic pinned agent`.
- The historical input is at `/tmp/opencode/opencode-adapter-probe.tfidchmx/export/molt-tree-r4_nk2en/project/.opencode/agents/demo.md`. This temporary local evidence may disappear when `/tmp` is cleaned. The trial observed no writes to the pinned tree and no external account or business actions.
- The command calls the configured model. Keep this trial out of CI. Rerunning or expanding it requires explicit authorization.

## Record format

| Field | Record |
| --- | --- |
| Version | Harness version from its version command, or `fake` for the test executable |
| Snapshot | Saved snapshot ID and the read-only tree path reported for that run |
| Input | Synthetic filenames and relevant content or checksums, plus the read-only prompt if used |
| Commands | Exact command, arguments and working directory |
| Observed output | Exit code, stdout result, stderr pin and any diagnostics |
| Side effects | Before and after file contents and modes for checked directories, writes under temporary paths, and any observed model call or external action |

## Boundaries

The sdist includes this document through `docs/operations`, CI runs the new test only from a source checkout, and the wheel and Linux bundle manifests remain unchanged.

The adapter evidence covers the pinned read path. Validation of adapter commit, error handling, and unknown-result recovery is pending. M1-02b real external harness validation and the M3 independent trial are also pending.

Observations about third-party access apply only to the recorded runs. Stronger isolation requires a clean environment and filesystem or network namespaces where those boundaries are needed.

See the related contracts for [Version CLI and isolated OpenCode setup](version-cli.md), [Workspace Reader](workspace-reader-contract.md), and [external integration](external-integration.md).
