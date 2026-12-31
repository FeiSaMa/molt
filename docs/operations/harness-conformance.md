# M1-02a synthetic conformance kit

> **2026-12-29 当前状态：** Phase 1 已按 [ADR-0031](../decisions/0031-phase1-closure-2026-12-29.md) 收口；本合成 conformance kit 的边界与历史声明保持，不被改标为 native support。

**Status:** synthetic conformance evidence only. This kit does not complete Phase 1, replace a real external Harness, or replace M3 independent-trial feedback.

The Bash and Node programs independently exercise the same public-CLI lifecycle against an initialized synthetic workspace and a running kernel. Neither imports molt or Python modules. Each expects `<molt-bin> <project-config>`, does not start or stop the kernel, and emits exactly one JSON record on stdout. Diagnostics go to stderr and failures return a non-zero exit code.

## Harness entry points

These harness scripts live in `examples/` in a source checkout and are not included in the native package bundle. This kit runs from a source checkout.

| Harness | Entry point | Dependencies | Example |
| --- | --- | --- | --- |
| Bash | `examples/harness-conformance.sh` | Bash and `jq` | `bash examples/harness-conformance.sh /path/to/molt /path/to/project.json` |
| Node | `examples/harness-conformance.mjs` | Node.js | `node examples/harness-conformance.mjs /path/to/molt /path/to/project.json` |

The project configuration uses `workspace`, `edits`, `exports`, and `files`. The files list must include `harness-state.json`. Relative workspace paths are resolved from the configuration directory.

The lifecycle reads the CLI version, begins an edit, saves the fixed synthetic state, reads the pinned tree, begins another edit, replaces the edit file with distinct unsaved bytes, advances generation through `molt version branch`, confirms the expected stale-generation save error, asserts that the stale save kept the unsaved bytes, then runs `project recover` and asserts the unsaved bytes are still present. The version branch command deliberately makes the second project edit stale. A save that is stale or a recovery with no pending broker intent must not dispatch another commit.

## Adapter v0 offline entry

The [adapter v0 contract](adapter-v0-contract.md) is the sole authority for
adapter semantics. The separate offline entry
`tests/test_harness_conformance.py::test_adapter_v0_offline` runs the required
L1/L2 suites in `adapters/opencode/tests` and `adapters/codex/tests` plus the
shared contract suite in `adapters/conformance/tests`. It requires
`MOLT_KERNEL_BIN` pointing to a fault-injection build of `molt-kernel` and zero
skips. It uses synthetic harnesses and the real kernel, with no harness
binaries, network, or model calls. The Bash/Node synthetic kit remains available
with its own lifecycle and record format.

Adapter recovery requires an attributable original request ID from public CLI
evidence. Without that ID the result remains `commit_unknown`. A `not_found`
status is not permission to replay.

## Opt-in real-harness L3

Use the [separate native probe commands](../../adapters/README.md#opt-in-native-l3-probes)
for OpenCode and Codex. These runs are not part of the offline entry; their case
counts and verdicts are not added to L1 or L2. Keep the probe exit code, the
independent Verify result and milestone status separate. Both harnesses have
blocked mandatory assertions because endpoint observations cannot establish
complete descendant coverage.

## Record schema

| Field | Meaning |
| --- | --- |
| `harness` | `bash` or `node` |
| `molt_version` | Output of `molt --version` |
| `contract` | Workspace Reader contract identifier returned by `read-tree` |
| `read_snapshot` | Snapshot identifier returned by `read-tree` |
| `read_content` | Content read from `tree/harness-state.json` |
| `commit_snapshot` | Snapshot identifier returned by the synthetic save |
| `commit_generation` | Current generation returned by the synthetic save |
| `commit_event` | Event identifier returned by the synthetic save |
| `stale_exit` | Exit code from the expected stale save, which is `3` |
| `stale_diagnostic` | First line of the stale-generation diagnostic |
| `recover_generation` | Current generation returned by `project recover` |

Records contain synthetic identifiers and fixed test content. They omit timestamps and temporary paths. The scripts do not write harness records to disk.

## Unknown commit results

This run does not inject a disconnect or other unknown commit result. The existing `tests/test_project_cli.py::test_project_recovers_lost_reply_with_release_kernel` and `tests/test_project_cli.py::test_project_recovers_exact_request_and_retains_later_edits` cover the CLI/broker recovery path using the original request ID. A real harness may query or recover only with an attributable original request ID from public CLI evidence. Without that ID the result remains `commit_unknown`. A `not_found` status does not authorize replay, and blindly retrying with a new ID is forbidden.

## Reuse by an external Harness

An external Harness can reuse the lifecycle shape by recording the molt version, fixed synthetic input, exact public CLI commands, and returned result fields. Keep its result record synthetic and omit timestamps, temporary paths, credentials, and business data. Run against an initialized isolated workspace and an already-running kernel. Do not modify the integrated party's internal code. If its invocation or record format requires an adapter, document that adapter, its inputs and outputs, and the transformation it applies.

## Non-goals

This kit does not call models, access external accounts, perform business side effects, or inject fault conditions. It makes no claim of Phase 1 completion and does not replace real external Harness execution or M3 independent-trial feedback.
