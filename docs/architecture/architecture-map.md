---
as_of: 2026-12-13
baseline: "dae1f6f7ac7336fdf2c66e12c5653a40a64af53f"
post_baseline_reconciliation: "2026-12-19 / bff5eb6. Limited to dependency direction, check coverage, and the CI citation. The audit method and baseline observations below are from 2026-12-13."
method: "Read each cited file at baseline; AST import closure over molt/** and adapters/** with module-prefix resolution and DFS cycle check; in-process equivalents of molt doctor --deps (core_import_violations) and --repo-policy (repo_policy_missing), both empty; rg for kernel business term leakage and for lease/reservation/rotation terms."
scope: "The repository as it runs at baseline: crates/molt-kernel, crates/molt-tui, molt/**, adapters/**, schemas/v1, examples/, packaging/. Third-party behavior, external harnesses, and out-of-repo consumers are out of scope."
does_not_own:
  - "Edges, anomaly findings, installability, and test isolation → [module dependency map](module-dependency-map.md)"
  - "Ordered steps, durability points, and non-atomic boundaries → [data flow](data-flow.md)"
  - "Kernel state files, generation model, and commit point → not owned by this document; see [kernel CLI](../operations/kernel-cli.md) and [transaction state machine](../research/v2-transaction-state-machine.md)"
---

# Architecture Map

> **Status: Reference / As-of snapshot.** 本文是 as_of 2026-12-13（后基线核对 2026-12-19 / bff5eb6）的架构地图；当前系统入口概览见 [docs/architecture.md](../architecture.md)，统一文档导航与权威职责见 [docs/README.md](../README.md)。

## Scope & authority

This document states what exists in the repository at baseline, which layer each
component belongs to, what state it owns, and what it is allowed to depend on. It
describes code, not intent: a component appears here only if the baseline contains
its source. Where a design document describes a structure the baseline does not
contain, this map says so explicitly instead of describing the target as if it were
present.

Authority splits three ways. [docs/architecture.md](../architecture.md) is the
entry-point overview and owns the short path table. The frozen wire contract is
[schemas/v1](../../schemas) plus generated [docs/protocol.md](../protocol.md), which
is produced by `molt/schema.py` and diff-checked in CI
(`.github/workflows/ci.yml:59-65` at `bff5eb6`). The layering intent for v3 is
[ADR-0020](../decisions/0020-v3-layering.md); it is a constraint on future work, not
a description of the baseline (ADR-0020 §D1a, lines 35-47).

## Layers

Layers here are runtime boundaries with distinct failure domains, not an ADR
numbering. The rows list what may depend on what *in the delivered code*, with the
rule or mechanism that keeps the direction.

| Layer | Components | May depend on |
| --- | --- | --- |
| L-kernel: storage transaction server | `crates/molt-kernel` (`src/lib.rs`, `src/main.rs`, `src/state.rs`, `src/log.rs`, `src/cas.rs`, `src/manifest.rs`) | Rust std, `serde_json`, `sha2`, `libc`, and the state directory it owns. No dependency on `molt/`, `adapters/`, or the TUI crate: `crates/molt-kernel/Cargo.toml:1-14` declares three external crates and no path dependencies, and the kernel sources contain no business vocabulary (see below). |
| L-python-app: application and broker | `molt/cli.py`, `molt/version_cli.py`, `molt/versioning.py`, `molt/version_files.py`, `molt/project_cli.py`, `molt/project_state.py`, `molt/project_advise.py`, `molt/version_workers.py`, `molt/kernel_client.py`, plus the live subset of `molt/core/` | Kernel only through `molt/kernel_client.py` (UDS) or the `molt-kernel` binary as a subprocess. `molt/core` may import only stdlib and `molt.core.*` (`molt/cli.py:135-161`). |
| L-tui: terminal UI | `crates/molt-tui` | The Python CLI as a subprocess for version operations (`crates/molt-tui/src/version_workspace.rs:296`), and the provider HTTP endpoint from inside the TUI process (`crates/molt-tui/src/provider.rs:216-229`). It does not open the kernel socket; ADR-0020 §D1a records that split (lines 42-44). |
| L-adapter: harness adapters | `adapters/conformance`, `adapters/opencode`, `adapters/codex`, `adapters/l3_support` | The public CLI as a subprocess (`adapters/opencode/molt_cli.py:48-54`), shared conformance modules (`adapters/opencode/orchestrator.py:12-18`), and the stdlib. Not importable from the installed wheel; see [module dependency map](module-dependency-map.md#installability). |
| L-example: repo-side readers and harnesses | `examples/project-reader.mjs`, `examples/opaque_client.py`, `examples/synthetic_*`, `examples/harness-conformance.*` | The CLI/JSON contract, or `molt.kernel_client` for UDS examples. `project-reader.mjs` shells out to `molt project read-tree` (`examples/project-reader.mjs:64-66`) and validates the returned shape (`examples/project-reader.mjs:75-90`). |
| L-artifact: contracts and release assets | `schemas/v1/`, `docs/protocol.md`, `packaging/native`, `packaging/release`, `packaging/systemd` | Build tooling. These carry no runtime logic. |

Two rules cut across the layers. The kernel is the only component that writes a
kernel state directory, serialized by a per-state writer lock
(`crates/molt-kernel/src/log.rs:23-40`, `crates/molt-kernel/src/state.rs:291-349`).
Within the shipped package, `molt/kernel_client.py` is the only module that opens a
kernel socket; the TUI and adapters reach the kernel only through the CLI, and the
repo-side examples reuse that client (`examples/opaque_client.py:8,21`).

### The kernel's vocabulary boundary

The kernel claims no business semantics anywhere in its sources. Executing
`rg -c -i "scenario|genome|gate|provider|agent|workflow" crates/molt-kernel/src crates/molt-kernel/tests`
returns no matches (exit 1). Its public surface is JSON-RPC over a length-prefixed
UDS frame capped at 16 MiB (`crates/molt-kernel/src/main.rs:105-130`), with methods
for handshake, object and manifest storage, streaming upload, generation commit,
request status, audit, archive, rollback, GC, and checkpoint export
(`crates/molt-kernel/src/main.rs:205-455`). Every payload it stores is opaque bytes
whose identity is `sha256` (`crates/molt-kernel/src/lib.rs:52-56`); structure is
validated, meaning is not (`crates/molt-kernel/src/manifest.rs:24-86`).

## Component table

Line ranges are the component's main entry surface, not its full extent.

| Component | Source | Responsibility | Public / internal | State owned | Tests |
| --- | --- | --- | --- | --- | --- |
| Kernel library and binary | `crates/molt-kernel/src/lib.rs:1-94`, `crates/molt-kernel/src/main.rs:42-470`, `crates/molt-kernel/src/state.rs:78-736`, `crates/molt-kernel/src/log.rs:24-243`, `crates/molt-kernel/src/cas.rs:89-609`, `crates/molt-kernel/src/manifest.rs:11-143` | Opaque object store, structural manifests, single-writer persistent log, generation pointers, recovery, archive/rollback, GC, audit, checkpoint | Public: `molt-kernel` CLI (`init`, `serve`, `ping`, `audit`, `checkpoint export`) and `molt-kernel/1` UDS protocol | `<state>/LOCK`, `<state>/log/0000000000000001.seg` and `HEAD`, `<state>/objects/sha256/**`, `<state>/refs/current.json`, `<state>/refs/archive/**`, `<state>/tx/journal.json`, `STATE_ID`, `VERSION` (`crates/molt-kernel/src/state.rs:86-129`, `crates/molt-kernel/src/log.rs:54-65`, `crates/molt-kernel/src/cas.rs:194-199`) | Module unit tests in `src/*.rs`; `crates/molt-kernel/tests/ipc_e2e.rs`; `tests/test_kernel_client.py`, `test_kernel_cli_contract.py`, `test_kernel_transactions.py`, `test_kernel_canonical_vectors.py` |
| Terminal UI | `crates/molt-tui/src/{main,app,provider,session,version_workspace}.rs`, `tests/*.rs` | Chat surface, session list, versions panel; delegates version operations to the Python CLI | Public: `molt-tui` binary (workspace member `Cargo.toml:2`) | Session JSONL under `$HOME/.local/share/molt/sessions` (`crates/molt-tui/src/session.rs:3,53-58`) | `crates/molt-tui/tests/render.rs`, `crates/molt-tui/tests/interaction.rs`, `crates/molt-tui/tests/cli_exit.rs`; `tests/test_cli_tui.py` |
| CLI entry | `molt/cli.py:277-333` | Argparse, TUI hand-off, backend gate, platform gate, doctor | Public: `molt` console script (`pyproject.toml:26-27`) | None | `tests/test_cli_version.py`, `test_cli_tui.py`, `test_native_cli_wrapper.py`, `test_doctor_repo_policy.py` |
| Kernel client | `molt/kernel_client.py:8-106` | Framed UDS calls, handshake, streaming upload | Internal | None (connection only) | `tests/test_kernel_client.py` |
| Version broker | `molt/versioning.py:111-945` | Workspace journal, session lock, snapshot/version records, manifest publication, recovery, branches, rollback, propose/digest | Internal (driven by `molt/version_cli.py`) | `<workspace>/broker.json`, `broker.lock`, `candidates/**` (`molt/versioning.py:125-167,514-519`) plus kernel objects | `tests/test_version_cli.py`, `test_controlled_versions.py`, `test_concurrent_adoption.py` |
| File capture and export | `molt/version_files.py:15-146` | Bounded capture, path/size validation, `O_NOFOLLOW` directory walk, atomic tree publication | Internal | Fresh `molt-tree-*` slots under the configured `exports`/`edits` root (`molt/version_files.py:122-146`) | `tests/test_workspace_reader_contract.py`, `test_project_cli.py` |
| Version CLI | `molt/version_cli.py:308-428` | Command surface for init/status/history/commit-files/branch/propose/digest and exit-code mapping | Public: `molt version` | None beyond what the broker writes | `tests/test_version_cli.py`, `test_propose_cli.py` |
| Project CLI | `molt/project_cli.py:198-833` | Config validation, private edit directories, session file, workspace lock, begin/save/preview/read-tree/opencode | Public: `molt project` | `<workspace>/project-session.json` and `project-session.lock` (`molt/project_cli.py:41-42,251-269,189-195`) | `tests/test_project_cli.py`, `test_project_mode.py` |
| Project sidecar | `molt/project_state.py:1913-2320` | Local decision records, drafts, tree metadata and index, hash-linked audit | Internal | `<workspace>/project-state/` (records, drafts, `mode.json`, `trees.jsonl`) | `tests/test_project_state.py`, `test_project_trees.py`, `test_project_tree_inventory.py` |
| Advisory rules | `molt/project_advise.py:19-636` | Deterministic policy loading and change advice; no writes | Public: `molt project advise` | None | `tests/test_project_advise.py` |
| Worker launcher | `molt/version_workers.py:77-209` | Launches the isolated script or llama worker and decodes one response | Internal | None (temporary mounts and pipes) | `tests/test_controlled_versions.py` |
| Schema tool | `molt/schema.py:168-212` | Validates frozen schemas and regenerates `docs/protocol.md` | Dev-only; excluded from the wheel (`pyproject.toml:29-40`) | `docs/protocol.md` when regenerating | `tests/test_schema_compat.py`, `test_schema_docs_output.py` |
| Core primitives, live subset | `molt/core/fsutil.py:46-89`, `molt/core/hash.py:25-115`, `molt/core/errors.py:1-30`, `molt/core/write_policy.py:1-24` | Canonical bytes, sha256, atomic write + fsync, private-tree rejection, v1 read-only policy | Internal | None | Exercised through consumers; no dedicated module test file under `tests/` |
| Core modules, v1-only | `molt/core/{archive,audit,engine,events,gate,genome,isolation,ledger,metrics,policy,ports,proposer,redact,snapshot,store,types}.py` | Historical v1 model; retained in-tree, excluded from the wheel (`pyproject.toml:29-40`) | Internal, historical | v1 state format (read-only under the kernel backend, `molt/core/fsutil.py:46-52`) | `tests/test_v1_compatibility.py`, `test_gate_*.py`, `test_genome_hash.py`, `test_v1_proposal_records.py` |
| Conformance model | `adapters/conformance/{model,claim,projection,write_ledger}.py`, `scenarios.json`; claim namespace at `adapters/conformance/claim.py:96-136` | Frozen fixtures, identity/provenance validation, claim namespaces, projection redaction | Internal to adapters | Claim files, write namespaces, adapter records (paths chosen by the caller) | `adapters/conformance/tests/test_contract.py`, `tests/test_harness_conformance.py` |
| OpenCode adapter | `adapters/opencode/{main,orchestrator,transport,record,molt_cli,errors}.py`; flow at `adapters/opencode/orchestrator.py:104-434` | L1/L2 fixture adapter: pin verification, one dispatch, staged proposal, approved write, receipt re-query | Public: `python -m adapters.opencode.main` from a source checkout | Adapter record, claim namespace, write ledger directories | `adapters/opencode/tests/test_l1.py`, `test_l2.py`; `tests/test_opencode_adapter.py` |
| Codex adapter | `adapters/codex/{main,orchestrator,transport,record,identity,errors,molt_cli}.py`; flow at `adapters/codex/orchestrator.py:104-434` | Same flow with thread/turn identity domains; reuses OpenCode error envelope and CLI wrapper | Public: `python -m adapters.codex.main` from a source checkout | Same shapes as OpenCode adapter | `adapters/codex/tests/test_codex_l1.py`, `test_codex_l2.py` |
| L3 probe support | `adapters/l3_support/{scenarios,evidence,sandbox,provider,observer,recovery}.py` | Opt-in supervised harness probes; the supervisor owns process lifetimes and evidence writes (`adapters/l3_support/__init__.py:1`) | Internal, source checkout | Evidence directories it is told to write | Driver of `tests/test_real_harness_pinned_inputs.py` (opt-in) and `adapters/codex/l3/` |
| Frozen schemas and protocol | `schemas/v1/*.schema.json`, `docs/protocol.md` | v1 field contract and generated reference | Public contract | None | `tests/test_schema_compat.py`, `test_fix_documentation_contract.py` |
| Examples | `examples/*.mjs`, `examples/*.sh`, `examples/*.py` | Cross-language reader, opaque transaction client, synthetic fixtures, harness conformance | Public examples | Temporary dirs only | `tests/test_harness_conformance.py`, `test_workspace_reader_contract.py`, `test_synthetic_versions.py` |
| Packaging | `packaging/native`, `packaging/release`, `packaging/systemd` | Release bundle, native package, user systemd unit | Release artifacts | Installed binary/unit paths | `tests/test_native_service_hardening.py`, `tests/test_installed_readme.py` |

## Boundaries and dependency direction

Three boundaries carry the architecture.

**Kernel boundary.** The kernel accepts only opaque objects and transactions. It
does not run agents, interpret business state, or hold business credentials; this is
the invariant in `AGENTS.md` §二 and is visible in the manifest validator, which
checks only `{roots, tree_hash}` shape, path safety, file size against the CAS
object, and `mode <= 0o777` (`crates/molt-kernel/src/manifest.rs:26-86`).

**Application boundary.** Optimistic concurrency lives in the broker, not the kernel. `commit_locked` derives the next generation as `commits.len() + 1` and
never accepts an expected generation (`crates/molt-kernel/src/state.rs:332-338`);
the expected generation and branch head are compared in Python before publication
(`molt/versioning.py:386-390`). This split is the source of the "no generation CAS
in kernel" limitation below.

**Dependency direction.** The historical shell/adapter rule in `AGENTS.md` §三
allows imports toward `core`. Current harness adapters under `adapters/` cross
the molt boundary via the public CLI. The blocking static check added in #95
(`cd2598b`) complements `doctor --deps`, which walks `molt/core`. See
the [coverage and limits of both dependency checks](module-dependency-map.md#policy-check-coverage).

**TUI boundary.** The TUI never opens the kernel socket. Its Versions panel spawns
`molt version` (`crates/molt-tui/src/version_workspace.rs:296`) and the Python broker
owns the transaction; ADR-0020 §D1a line 44 states the same for the target design.

## Current vs target-state

ADR-0020 §D1 defines four target layers: CLI `--exec-->` TUI `--HTTP/SSE-->`
TypeScript agent `-->` TypeScript broker `--UDS-->` kernel, with the broker as the
only module allowed to touch the socket (ADR-0020 lines 28-33). §D1a explicitly
separates that target from the delivered path (lines 35-47). The baseline contains:

| Target element | Exists at baseline? | Evidence |
| --- | --- | --- |
| Rust kernel over UDS | Yes | `crates/molt-kernel/src/main.rs:205-455` |
| Python CLI as entry point | Yes | `molt/cli.py:277-333`, `pyproject.toml:26-27` |
| Rust TUI crate | Yes, partial | Workspace member `Cargo.toml:2`; provider calls are in-process (`crates/molt-tui/src/provider.rs:216-229`) |
| TUI `--HTTP/SSE-->` agent | No | No `agent/` directory, no TypeScript sources, no `package.json` at baseline; [docs/architecture.md](../architecture.md) line 76 records the same absence |
| TypeScript broker owning the socket | No | The socket is opened by `molt/kernel_client.py:19-24` inside the Python broker |
| Agent runtime discovery file | No | ADR-0020 §D3 (line 63) describes `$XDG_RUNTIME_DIR/molt/agent-<uid>.json`; no producer exists in-tree |

So the delivered shape is kernel ← Python broker ← {project CLI, version CLI, TUI
subprocess, adapters}. Descriptions that treat the TypeScript agent/broker as
present are describing the target, not the code.

The L3/L4 names that appear in `adapters/conformance/scenarios.json:15-20` are
conformance layer labels for adapter test coverage. They are not delivered platform
layers, and nothing in the runtime path corresponds to them.

## Known structural limitations

These are properties of the baseline code, each with its anchor. They are not
backlog items in this document.

1. **No generation CAS in the kernel.** `commit_locked` always computes
   `generation = commits.len() + 1` (`crates/molt-kernel/src/state.rs:332-338`). A
   caller that skips the broker cannot express "commit only if still at generation
   N". The Python broker supplies that check (`molt/versioning.py:386-390`) before
   the kernel call, but the kernel does not re-check it at commit; any second client
   that commits to the same state bypasses the guard, and the later commit wins
   silently.
2. **No leases, reservations, or retention.** `rg -i "lease|reservation|retention"`
   over `crates/molt-kernel/src` returns no matches; the only `reserve` substring in
   the crate is inside `preserve` in a test name
   (`crates/molt-kernel/src/state.rs:1001`). Exported trees, tree metadata, and the
   tree index are observations, not claims; [docs/architecture.md](../architecture.md)
   states the same for the export lifecycle.
3. **No log rotation.** The log is one segment with a fixed name
   (`crates/molt-kernel/src/log.rs:59-61`); nothing bounds its growth, and GC
   reclaims unreachable objects without touching the log
   (`crates/molt-kernel/src/state.rs:432-543`).
4. **No transaction abort RPC.** The dispatch table exposes
   `object.upload.abort` for in-flight uploads (`crates/molt-kernel/src/main.rs:400-424`)
   but no method to cancel a generation intent. An uncommitted journal is resolved
   by recovery, not by an abort call (`crates/molt-kernel/src/state.rs:222-285`).
5. **Adapters are checkout-only.** `adapters/` ships in neither wheel nor sdist
   (`pyproject.toml:41-42,44-53`), and adapter orchestrators import
   `adapters.conformance` by absolute name
   (`adapters/opencode/orchestrator.py:12`, `adapters/codex/orchestrator.py:12`),
   which requires the repo root on `sys.path`.
6. **TUI holds the provider key in-process.** Chat calls the provider directly from
   the TUI (`crates/molt-tui/src/provider.rs:23-29,216-229`); ADR-0020 §D1a lines 42-47
   records this as a credential-exposure surface relative to the target design.

## Pointers

- Dependency edges, anomalies, installability, and test isolation:
  [module dependency map](module-dependency-map.md).
- Ordered flows, durability, and non-atomic boundaries:
  [data flow](data-flow.md).
- Short overview and path table: [docs/architecture.md](../architecture.md).
- Kernel command surface and offline operations:
  [kernel CLI](../operations/kernel-cli.md).
- Project-side local records and tree index:
  [project state](../operations/project-state.md).
- External integration contract and trust boundary:
  [external integration](../operations/external-integration.md).
- Runtime path vs target layers:
  [ADR-0020](../decisions/0020-v3-layering.md), [v3 spec](../v3-agent-tui-spec.md).
- Wire contract: [schemas/v1](../../schemas), [protocol reference](../protocol.md).
