# Contributing to molt

Start with the [README](README.md) for the product overview and the
[project quickstart](docs/operations/project-quickstart.md) for a runnable,
synthetic workflow. The [architecture guide](docs/architecture.md) describes
component ownership and transaction boundaries. The [documentation map](docs/README.md)
provides reading paths and the document authority table.

## Development setup

Linux is the supported development environment. Install Python 3.12.13, [uv](https://docs.astral.sh/uv/),
and Rust with [rustup](https://rustup.rs/). From the repository root:

```bash
PYTHONDONTWRITEBYTECODE=1 uv sync --locked --python 3.12.13
cargo build --locked -p molt-kernel
```

The project quickstart runs against a temporary state directory and synthetic
files. For service-level work, use a separate temporary state directory and
Unix socket. Set `MOLT_KERNEL_SOCKET` to point the CLI at that kernel. See the
[kernel CLI guide](docs/operations/kernel-cli.md) for startup and recovery.

## Validate changes

Run the focused tests for the code you changed. For changes touching
transactions, the client, protocol, or Rust kernel, run the relevant broader
checks:

```bash
PYTHONDONTWRITEBYTECODE=1 uv run --locked --extra dev ruff check .
PYTHONDONTWRITEBYTECODE=1 uv run --locked --extra dev pytest -q
PYTHONDONTWRITEBYTECODE=1 uv run --locked python -m molt.schema validate --all
cargo test --locked -p molt-kernel --features fault-injection
cargo fmt --all -- --check
cargo clippy --locked -p molt-kernel --all-targets --features fault-injection -- -D warnings
```

Linux Unix socket paths are limited to about 108 bytes. A long temporary
directory path (for example a long `mktemp` name combined with a pytest test
name) can trigger `workspace path is too long for the Linux Unix socket`; tests
should use a short `TMPDIR` such as `/tmp/molt-t` or the default `/tmp`.

For TUI changes, run the offline TUI quality gate from the repository
worktree:

```bash
bash scripts/tui_gate.sh
```

Pass `--molt-bin /path/to/molt` when the worktree has no `.venv/bin/molt` and
the automatic worktree/main-worktree discovery cannot find one. The gate runs
fmt, `cargo test -p molt-tui`, TUI clippy, the real-PTY acceptance script, and
the version-workspace acceptance matrix. It uses synthetic data only, makes no
real model or network call, and does not alter the formal C1 gate or evidence.
See the [TUI integration guide](docs/operations/tui-integration.md) for details.

When testing interrupted transactions, verify recovery with the original
request ID. Do not infer that an external business action happened exactly once
from a successful local transaction. Compatibility changes should include
appropriate checks against existing state. For package changes, follow the
[build and validation guide](docs/operations/v2-release-checklist.md) and test
the resulting package from outside the repository checkout.

`pytest -q` is the ordinary regression entry: `tests/test_real_harness_pinned_inputs.py`
skips each case when `MOLT_KERNEL_BIN`, the `opencode`/`codex` binaries, or the
isolation tools are unavailable, so the module entry exits 0 and `-rs` prints the
reason. Real-harness acceptance is a strict entry and must not degrade to a skip: run
`MOLT_KERNEL_BIN=<built-kernel> MOLT_REQUIRE_REAL_HARNESS=1 uv run --locked --extra dev pytest -q -rs tests/test_real_harness_pinned_inputs.py`.
A missing prerequisite fails collection; an isolation self-check failure reports
`BLOCKED prerequisite` and fails the test. See
[harness adapters](docs/operations/harness-adapters.md) for the current isolation
profile.

## Boundaries to preserve

- The Rust kernel stores opaque objects and provides transactions. It does not
  run agents, interpret business state, or hold business credentials.
- Keep the single-writer model, durable commit point, idempotent request IDs,
  and unknown-outcome recovery semantics.
- Local rollback changes local managed state. It cannot cancel an external
  action.
- Hash chains provide local audit structure, not proof that execution was
  truthful or tamper-proof.
- Keep real credentials and sensitive source material out of the repository,
  model inputs, and unnecessary evidence.

Read [AGENTS.md](AGENTS.md) and the relevant
[architecture decision records](docs/decisions/) before changing these
contracts. `docs/protocol.md` is generated from the schemas and Python types,
so update its sources and regenerate it instead of editing it by hand.

## Issues and pull requests

For a bug report, include the version or commit SHA, environment, minimal
reproduction command, exit code, expected and actual results, and sanitized
output. Remove credentials, sensitive payloads, and real user state. Use the
[security reporting instructions](SECURITY.md) for vulnerabilities.

Pull requests should describe user-visible behavior, compatibility impact,
checks run, and any untested cases. Use a Chinese Conventional Commit subject
when creating commits, following the repository convention.

## Build Linux packages

The [build and validation guide](docs/operations/v2-release-checklist.md)
covers candidate package creation, isolated installation, and artifact checks.
