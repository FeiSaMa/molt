# Adapter v0

The adapters and conformance suites are source-checkout-only. The
[adapter v0 contract](../docs/operations/adapter-v0-contract.md) defines the
identity, authorization, and evidence rules.

## Layout

| Directory | Contents |
| --- | --- |
| `conformance/` | Shared contract, scenario manifest, capability profiles, and contract tests |
| `opencode/` | OpenCode v0 driver and synthetic harness tests |
| `codex/` | Codex v0 driver and stub transport tests |

Each adapter has 7 L1 groups and 20 L2 cases, plus one L2 manifest test.
L2 uses the real kernel. L3 is opt-in and blocked, and L4 is blocked.

## Offline conformance

Run the required offline entry from the repository root with a fault-injection
build of `molt-kernel` (for example, `target/debug/molt-kernel`). The entry
includes the shared contract suite and requires zero skips. No harness
binaries, model calls, or network access are required.

```sh
MOLT_KERNEL_BIN=target/debug/molt-kernel PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-sync --python 3.12.13 python -m pytest -q tests/test_harness_conformance.py::test_adapter_v0_offline -p no:cacheprovider
```
