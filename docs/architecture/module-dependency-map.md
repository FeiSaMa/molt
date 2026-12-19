---
as_of: 2026-12-13
baseline: "dae1f6f7ac7336fdf2c66e12c5653a40a64af53f"
post_baseline_reconciliation: "2026-12-19 / bff5eb6. Limited to the CI wiring and dependency-check coverage. The import graph and policy-check execution results come from the 2026-12-13 audit."
method: "AST import closure over every .py under molt/ and adapters/ (relative imports resolved against the importing package, prefixes normalized to module files, DFS cycle check); in-process molt doctor --deps and --repo-policy equivalents; rg for subprocess, exec, and socket call sites; pyproject.toml read for artifact membership."
scope: "Python module graph for molt/** and adapters/**, the internal Rust module graph of crates/molt-kernel, and the process edges from Python to the kernel binary. Test modules are excluded from the graph and listed separately under testability."
does_not_own:
  - "Layer definitions, component responsibilities, and state ownership → [architecture map](architecture-map.md)"
  - "Runtime ordering, durability, and non-atomic boundaries → [data flow](data-flow.md)"
  - "Adapter conformance semantics → [harness conformance](../operations/harness-conformance.md) and [adapter v0 contract](../operations/adapter-v0-contract.md)"
---

# Module Dependency Map

## Method

Three read-only checks produced the baseline map.

1. **AST closure.** Each `.py` under `molt/` and `adapters/` was parsed; `ast.Import`
   and `ast.ImportFrom` nodes were collected, relative imports were resolved against
   the importing package (`adapters/opencode/*.py` uses both `.errors` and
   `from adapters.conformance import …`), import prefixes were normalized to module
   files, and a DFS over the resulting graph was run with a three-color cycle check.
   Result: no cycles in `molt/**` or `adapters/**`, including the historical v1
   modules under `molt/core/`.
2. **Policy checks.** `molt/cli.py:135-161` (`core_import_violations`) and
   `molt/cli.py:185-195` (`repo_policy_missing`) were executed in-process; both
   returned an empty list at the audit baseline. `doctor --deps` covers only
   `molt/core/**` and is wired into CI (`.github/workflows/ci.yml:79` at
   `bff5eb6`). `doctor --repo-policy` verifies required file presence.
3. **Process edges.** `rg` located every `subprocess`, `os.execv`, and socket
   construction site, because process edges do not appear in the AST graph.

The 2026-12-19 reconciliation at `bff5eb6` adds source evidence for the
separate static adapter check from #95 (`cd2598b`). See [Policy check coverage](#policy-check-coverage).

## Allowed edges

The repository states one dependency rule: shell and adapter code may import `core`,
never the reverse (`AGENTS.md` §三). Concretely:

- `molt/core/**` may import stdlib and `molt.core.*` only
  (`molt/cli.py:135-161`). The live kernel-backend subset (`fsutil`, `hash`,
  `errors`, `write_policy`) obeys this.
- Application modules may import each other in the direction CLI → broker →
  file/state helpers; within `molt/` and `adapters/`, `molt/kernel_client.py` is the
  only module that opens a kernel socket (`molt/kernel_client.py:19-24`).
- Adapters reach molt only through the public CLI as a subprocess
  (`adapters/opencode/molt_cli.py:48-54`); shared conformance modules are internal
  to the adapter layer.
- The kernel has no dependency on Python or adapters
  (`crates/molt-kernel/src/main.rs:1-2`, `crates/molt-kernel/src/state.rs:5-10`).

`doctor --deps` enforces the `molt/core` import rule. The #95 static check
enforces specific adapter isolation rules for imports, sockets, and broker-state
references. These checks leave the application-module direction and the kernel's
dependency direction outside their scope.

## Actual edge list

Kinds: `import` (module-level), `re-export` (import that exists only to expose the
symbol), `subprocess` (process boundary), `uds` (kernel socket), `exec` (process
replacement).

### Kernel internals

| Caller | Callee | Kind | Evidence |
| --- | --- | --- | --- |
| `molt-kernel` binary | `molt_kernel::{canonical_json, state::State}` | import | `crates/molt-kernel/src/main.rs:1` |
| `state` | `cas`, `log`, `manifest`, `canonical_json`, `sha256` | import | `crates/molt-kernel/src/state.rs:5-10` |
| `log` | `canonical_json`, `sha256` | import | `crates/molt-kernel/src/log.rs:2` |
| `cas` | `sha256` | import | `crates/molt-kernel/src/cas.rs:2` |
| `manifest` | `cas::Cas`, `canonical_json`, `sha256` | import | `crates/molt-kernel/src/manifest.rs:2-3` |

The kernel's module graph is acyclic and points inward: `cas` and `log` depend on
the primitives in `lib.rs`, `manifest` depends on `cas`, and `state` composes all
three.

### Python application

| Caller | Callee | Kind | Evidence |
| --- | --- | --- | --- |
| `molt/cli.py` | `molt.core.errors.MoltError` | import | `molt/cli.py:18` |
| `molt/cli.py` | `molt.kernel_client` | import | `molt/cli.py:19` |
| `molt/cli.py` | `molt.project_cli` | import | `molt/cli.py:20` |
| `molt/cli.py` | `molt.version_cli` | import | `molt/cli.py:21` |
| `molt/cli.py` | `molt-tui` binary | exec | `molt/cli.py:59` |
| `molt/cli.py` | `molt-kernel` binary (offline ops) | subprocess | `molt/cli.py:224-241` |
| `molt/cli.py` | kernel UDS | uds | `molt/cli.py:246-273` |
| `molt/version_cli.py` | `molt.project_advise` | import | `molt/version_cli.py:15` |
| `molt/version_cli.py` | `molt.project_cli` | import | `molt/version_cli.py:16` |
| `molt/version_cli.py` | `molt.project_state` | import | `molt/version_cli.py:17` |
| `molt/version_cli.py` | `molt.version_workers` | import | `molt/version_cli.py:18` |
| `molt/version_cli.py` | `molt.versioning` | import | `molt/version_cli.py:19` |
| `molt/version_cli.py` | `molt-kernel` binary (`serve`) | exec | `molt/version_cli.py:321` |
| `molt/versioning.py` | `molt.core.fsutil` (incl. private symbol) | import | `molt/versioning.py:15` |
| `molt/versioning.py` | `molt.core.hash` | import | `molt/versioning.py:16` |
| `molt/versioning.py` | `molt.kernel_client` | import | `molt/versioning.py:17` |
| `molt/versioning.py` | `molt.version_files` | import | `molt/versioning.py:18` |
| `molt/versioning.py` | `molt.version_workers` | import | `molt/versioning.py:19` |
| `molt/versioning.py` | `molt-kernel` binary (`init`) | subprocess | `molt/versioning.py:154-159` |
| `molt/versioning.py` | kernel UDS | uds | `molt/versioning.py:187` |
| `molt/project_cli.py` | `molt.project_advise` | import | `molt/project_cli.py:20` |
| `molt/project_cli.py` | `molt.core.fsutil` (private symbol) | import | `molt/project_cli.py:21` |
| `molt/project_cli.py` | `molt.core.hash` | import | `molt/project_cli.py:22` |
| `molt/project_cli.py` | `molt.project_state` | import | `molt/project_cli.py:23-36` |
| `molt/project_cli.py` | `molt.version_files` | import | `molt/project_cli.py:37` |
| `molt/project_cli.py` | `molt.versioning` | import | `molt/project_cli.py:38` |
| `molt/project_advise.py` | `molt.core.hash` | import | `molt/project_advise.py:16` |
| `molt/project_advise.py` | `molt.project_state` | import | `molt/project_advise.py:17` |
| `molt/project_advise.py` | `molt.version_files` | import | `molt/project_advise.py:18` |
| `molt/project_advise.py` | `molt.versioning` | import | `molt/project_advise.py:19` |
| `molt/project_state.py` | `molt.core.hash` | import | `molt/project_state.py:17` |
| `molt/project_state.py` | `molt.version_files` | import | `molt/project_state.py:18` |
| `molt/version_files.py` | `molt.core.fsutil` (private symbol) | import | `molt/version_files.py:13` |
| `molt/version_workers.py` | `bwrap` | subprocess | `molt/version_workers.py:77-96` |
| `molt/kernel_client.py` | stdlib only | import | `molt/kernel_client.py:2-6` |
| `molt/schema.py` | `jsonschema`, `molt.core.errors`, `molt.core.types` | import | `molt/schema.py:15-18` |

### Adapters

| Caller | Callee | Kind | Evidence |
| --- | --- | --- | --- |
| `adapters/opencode/orchestrator.py` | `adapters.conformance.{claim, write_ledger}` | import (absolute) | `adapters/opencode/orchestrator.py:12` |
| `adapters/opencode/orchestrator.py` | `adapters.conformance.model` | import (absolute) | `adapters/opencode/orchestrator.py:13-18` |
| `adapters/opencode/orchestrator.py` | `.record` | import | `adapters/opencode/orchestrator.py:20` |
| `adapters/opencode/record.py` | `adapters.conformance.model` | import (absolute) | `adapters/opencode/record.py:10-18` |
| `adapters/opencode/record.py` | `adapters.conformance.projection` | import (absolute) | `adapters/opencode/record.py:19` |
| `adapters/opencode/main.py` | `.orchestrator`, `.record`, `.errors`, `.molt_cli`, `.transport` | import | `adapters/opencode/main.py:9-14` |
| `adapters/opencode/molt_cli.py` | `.errors` | import | `adapters/opencode/molt_cli.py:10` |
| `adapters/opencode/molt_cli.py` | `molt` CLI | subprocess | `adapters/opencode/molt_cli.py:48-54` |
| `adapters/codex/errors.py` | `adapters.opencode.errors.AdapterError` | re-export | `adapters/codex/errors.py:3` |
| `adapters/codex/molt_cli.py` | `adapters.opencode.molt_cli.{MoltCLI, classify_failure}` | re-export | `adapters/codex/molt_cli.py:3-4` |
| `adapters/codex/orchestrator.py` | `adapters.conformance.{claim, write_ledger}` | import (absolute) | `adapters/codex/orchestrator.py:12` |
| `adapters/codex/record.py` | `adapters.conformance.model`, `.projection`, `.identity` | import | `adapters/codex/record.py:10-20` |
| `adapters/codex/identity.py` | `adapters.conformance.model` | import (absolute) | `adapters/codex/identity.py:3` |
| `adapters/codex/l3/transport.py` | `adapters.l3_support.{evidence, provider, sandbox}` | import (absolute) | `adapters/codex/l3/transport.py:11-13` |
| `adapters/codex/l3/__main__.py` | `adapters.l3_support.scenarios.main` | import (absolute) | `adapters/codex/l3/__main__.py:3` |
| `adapters/l3_support/scenarios.py` | probed commands | subprocess | `adapters/l3_support/scenarios.py:3-14` |

## Anomalies

Each item below is a real edge at baseline that contradicts either the layering
rule or a published claim. None is a redesign proposal.

1. **A private symbol is the policy port between two layers.**
   `molt/project_cli.py:21` and `molt/version_files.py:13` both import
   `_reject_read_only_state` from `molt.core.fsutil`. The symbol is defined at
   `molt/core/fsutil.py:46-52` and its behavior depends on `molt/core/write_policy.py`.
   Consequence: the v1-read-only release policy is consumed by the file layer and the
   project layer with no public interface between them, so renaming or changing its
   semantics silently spans two modules and their tests.
2. **A nominally read-only advisory path pulls the broker and kernel client.**
   `molt/project_advise.py:19` imports `VersionConflict` from `molt.versioning`;
   that module imports `KernelClient` at `molt/versioning.py:17` and opens sockets at
   `molt/versioning.py:187`. Consequence: `molt project advise`, described as
   deterministic rules over caller inputs (`molt/project_advise.py:1`), transitively
   loads journal, broker, and kernel-client code. It does not open a socket on the
   advice path, but it cannot be used without the broker module being importable.
3. **File-size validation flows sideways through a peer layer.**
   `molt/project_state.py:18` imports `validate_paths` and `validate_sizes` from
   `molt.version_files`. Consequence: the sidecar depends on the export/capture
   module for input validation; the two modules cannot be split or tested apart
   without moving those helpers.
4. **The Codex adapter cannot exist without the OpenCode adapter.**
   `adapters/codex/errors.py:3` re-exports `adapters.opencode.errors.AdapterError`,
   and `adapters/codex/molt_cli.py:3-4` re-exports OpenCode's `MoltCLI` and
   `classify_failure`. Consequence: the published claim that adapters use only the
   public molt CLI (recorded in
   [adapter v0 contract](../operations/adapter-v0-contract.md)) is contradicted by a
   hard adapter-to-adapter edge. The second adapter is not independently removable.
5. **Adapter imports require the repository root on `sys.path`.**
   `adapters/opencode/orchestrator.py:12` and `adapters/codex/orchestrator.py:12`
   use absolute `from adapters.conformance import …`. Consequence: adapters only run
   from a source checkout with the repo root importable, matching the sdist
   `only-include` list, which does not include `adapters`
   (`pyproject.toml:44-53`). Any invocation from an installed wheel fails at import.
6. **The build exclude names a path that does not exist.**
   `pyproject.toml:32` excludes `/molt/adapters`, but the adapters live at
   `adapters/` in the repo root; there is no `molt/adapters/`. Consequence: the entry
   is dead. The wheel is still adapter-free because `packages = ["molt"]`
   (`pyproject.toml:41-42`) and the sdist `only-include` omits `adapters`
   (`pyproject.toml:44-53`), so exclusion works by omission rather than by
   the exclude list. A future packaging change that adds the repo root would not be
   protected by that entry.

Two further observations are recorded but not defects: `molt/cli.py:20-21` imports
`project_cli` and `version_cli` eagerly at module load, so `molt --version` and
`molt doctor` load both command surfaces; and `molt/cli.py:311-313` refuses
non-Linux/non-x86_64 before `version` and `project` dispatch, so the Python command
surface inherits the kernel platform gate even for paths that never touch a socket.

## Installability

| Fact | Evidence |
| --- | --- |
| Wheel packages only `molt` | `pyproject.toml:41-42` |
| Build excludes drop `molt/schema.py` and the v1-only `molt/core` modules | `pyproject.toml:29-40` |
| Sdist includes `molt`, `crates`, `packaging`, selected docs, selected tests, two examples — no `adapters` | `pyproject.toml:44-53` |
| Adapter code therefore ships in neither artifact | Consequence of the two rows above |
| The exclude entry for `/molt/adapters` is dangling | `pyproject.toml:32`; no such directory in the tree |
| Adapters import `adapters.conformance` absolutely | `adapters/opencode/orchestrator.py:12` |

The shipped runtime is `molt` plus a `molt-kernel` binary; `molt/core` retains
`fsutil`, `hash`, `errors`, and `write_policy`, which are the modules the shipped
path imports.

## Independently testable components

"Independently testable" means the component's tests need no kernel socket and no
running server.

| Component | Independently testable | Basis |
| --- | --- | --- |
| `adapters/conformance` | Yes | Pure model/claim/projection modules; tests at `adapters/conformance/tests/test_contract.py` |
| OpenCode and Codex adapters, L1 | Yes | Fake CLI and stub transport (`adapters/opencode/tests/test_l1.py` with `stub_opencode.py`, `adapters/codex/tests/test_codex_l1.py` with `stub_codex.py`) |
| `molt/project_advise.py` | Yes | Deterministic inputs only; `tests/test_project_advise.py` |
| `molt/version_files.py` | Yes | Filesystem-only capture/export; exercised by `tests/test_workspace_reader_contract.py` |
| `molt/project_state.py` | Yes (filesystem only) | Sidecar/tree index tests `tests/test_project_state.py`, `test_project_trees.py` |
| Harness isolation plan | Yes (plan only) | `tests/test_harness_isolation_plan.py`, `tests/isolation_plan.py` |
| Kernel crate alone | Yes | `cargo test -p molt-kernel`; unit tests in each `src/*.rs` and `crates/molt-kernel/tests/ipc_e2e.rs` |
| `molt/versioning.py` broker flows | No | Every entry opens `KernelClient` on `<workspace>/state/kernel.sock` (`molt/versioning.py:187`) |
| `molt/project_cli.py` project/version flows | No | `Project.execute` constructs `VersionSandbox` and reads kernel state (`molt/project_cli.py:776-787`) |
| Adapters L2 | No | Requires a real `molt-kernel` binary and a server the test starts from the workspace (`adapters/opencode/tests/kernel_env.py:20-70`) |
| `molt/cli.py` `version`/`project` dispatch | No | Reaches the socket path or the kernel binary (`molt/cli.py:311-324`) |

## Policy check coverage

- **Core imports.** `doctor --deps` walks only `molt/core/**` and allows stdlib
  and `molt.core.*` imports (`molt/cli.py:135-161`). CI runs it at
  `.github/workflows/ci.yml:79`. Application-module edges such as advise →
  versioning and project_state → version_files, and all harness adapter imports,
  fall outside its scope.
- **Harness adapter isolation.** #95 (`cd2598b`) adds a blocking `full-suite`
  step that runs [the static isolation suite](../../tests/test_adapter_import_isolation.py)
  and fails if its output reports skips (`.github/workflows/ci.yml:324-331`).
  The AST checks scan Python files under `adapters/**` (including
  `adapters/conformance/**`) and `conformance/**` when present. They flag
  statically detectable molt imports, Unix/kernel socket use, and broker-state
  references. Named L3 files may import network modules for loopback probes.
  The check covers source patterns only. Runtime network behavior and C-3
  evidence about changes to the integrated harness's source require separate evidence.
  See [CI coverage](../operations/ci-test-module-coverage.md).
- **Required files.** `doctor --repo-policy` checks file presence
  (`molt/cli.py:185-195`). Dependency edges are outside its scope.

## Graph

Module groups only. Test modules are omitted, as are stdlib and third-party
imports. Anomalous edges carry a distinct label and a dashed style.

```mermaid
flowchart TD
    subgraph entry["Entry"]
        CLI["molt/cli.py"]
    end
    subgraph app["Python application"]
        VCLI["molt/version_cli.py"]
        PCLI["molt/project_cli.py"]
        VER["molt/versioning.py"]
        VF["molt/version_files.py"]
        PST["molt/project_state.py"]
        ADV["molt/project_advise.py"]
        KC["molt/kernel_client.py"]
        WK["molt/version_workers.py"]
    end
    subgraph core["molt/core (live subset)"]
        FS["fsutil.py"]
        HASH["hash.py"]
        WP["write_policy.py"]
    end
    subgraph adapters["adapters (checkout only)"]
        CONF["conformance"]
        OCA["opencode"]
        CDX["codex"]
        L3S["l3_support"]
    end
    KERNEL["molt-kernel binary + UDS"]
    TUI["molt-tui binary"]

    CLI --> VCLI
    CLI --> PCLI
    CLI --> KC
    CLI -->|exec| TUI
    CLI -->|subprocess / uds| KERNEL
    VCLI --> PCLI
    VCLI --> VER
    VCLI --> PST
    VCLI --> ADV
    VCLI --> WK
    VCLI -->|exec serve| KERNEL
    PCLI --> VER
    PCLI --> VF
    PCLI --> PST
    PCLI --> ADV
    PCLI --> HASH
    PCLI -.->|"anomaly: private symbol"| FS
    VER --> KC
    VER --> VF
    VER --> WK
    VER --> HASH
    VER -.->|"anomaly: private symbol"| FS
    VF -.->|"anomaly: private symbol"| FS
    PST --> HASH
    PST -.->|"anomaly: peer-layer validation"| VF
    ADV --> HASH
    ADV --> PST
    ADV -.->|"anomaly: pulls broker + client"| VER
    ADV --> VF
    FS --> WP
    OCA --> CONF
    CDX --> CONF
    CDX -.->|"anomaly: re-export"| OCA
    CDX --> L3S
    OCA -->|subprocess| CLI
    KC -->|uds| KERNEL

    classDef kernel fill:#eee,stroke-width:2px;
    class KERNEL,TUI kernel;
```

The graph omits: stdlib edges, the v1-only `molt/core` modules, `molt/schema.py`,
test helpers, `examples/`, the internal `l3_support` dependency edges, and the
internal Rust module graph (listed as a table above). It also omits the
`adapters → molt CLI` edge from `codex`, which goes through the OpenCode wrapper
rather than a direct subprocess.

## Pointers

- Layer table and component responsibilities: [architecture map](architecture-map.md).
- Where each edge is exercised at runtime: [data flow](data-flow.md).
- Adapter conformance and layers: [harness conformance](../operations/harness-conformance.md),
  [adapter v0 contract](../operations/adapter-v0-contract.md).
- Kernel protocol surface: [external integration](../operations/external-integration.md).
- Build and release layout: [release README](../../packaging/release/README.md).
