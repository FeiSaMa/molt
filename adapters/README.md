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
L2 uses the real kernel. L3 is opt-in and has blocked mandatory cases; L4 is blocked.

## Offline conformance

Run the required offline entry from the repository root with a fault-injection
build of `molt-kernel` (for example, `target/debug/molt-kernel`). The entry
includes the shared contract suite and requires zero skips. No harness
binaries, model calls, or network access are required.

```sh
MOLT_KERNEL_BIN=target/debug/molt-kernel PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-sync --python 3.12.13 python -m pytest -q tests/test_harness_conformance.py::test_adapter_v0_offline -p no:cacheprovider
```

## Opt-in native L3 probes

PR #83 merged at `9f1971200f79b9a2f42425ec335674deb600eba1`. On the
recorded L3 candidate, OpenCode and Codex each returned **BLOCKED (exit 3)**.
Independent Verify reproduced the case verdicts; B7 is not accepted. See the
[per-harness case results](../docs/operations/harness-adapters.md#2026-12-07-native-l3-probes).

Run from the source checkout with a prepared Python environment, the public
Molt CLI, and a fault-injection kernel build. Use a **new**, repo-external
bundle path for each invocation. The flag grants writes only to a temporary
synthetic workspace. Do not supply credentials or use a formal service.

```sh
MOLT_OPENCODE_PROBE=1 OPENCODE_BIN=/usr/bin/opencode PYTHONDONTWRITEBYTECODE=1 \
  uv run --offline --no-sync --python 3.12.13 python -m adapters.opencode.l3 \
  --mode no-model --molt-bin "$MOLT_BIN" --kernel-bin "$KERNEL_BIN" \
  --allow-synthetic-commits --evidence "$EVIDENCE_ROOT/opencode-l3"
MOLT_CODEX_PROBE=1 CODEX_BIN=/usr/local/bin/codex PYTHONDONTWRITEBYTECODE=1 \
  uv run --offline --no-sync --python 3.12.13 python -m adapters.codex.l3 \
  --mode no-model --molt-bin "$MOLT_BIN" --kernel-bin "$KERNEL_BIN" \
  --allow-synthetic-commits --evidence "$EVIDENCE_ROOT/codex-l3"
```

Probe exit codes: `0` all mandatory assertions pass; `1` at least one observed
mandatory failure; `3` blocked without an observed mandatory failure; `2`
invalid invocation or evidence path. Molt CLI exit `3` is a separate conflict
exit code and is expected in case `07`.

These probes use a loopback-only network namespace and distinct role mount/PID
namespaces. There is **no syscall-level port whitelist**. A fixture turn is
not model consumption. There is no syscall-level descendant observer
(`descendant_observer_unavailable`), so endpoint counts are diagnostics only
and cannot establish zero provider traffic. The separate OpenCode
[`--mode local-model` supplement](../docs/operations/opencode-adapter-v0.md#local-model-supplement-f02)
requires explicit dual opt-in, the approved model and binaries, and a verified
outer containment owner. It does not replace either no-model control. Codex
E3 is not covered.

An L3 observer feasibility gate on 2026-12-07 stopped at OpenCode's
multithreaded `clone3` startup: an unprivileged ptrace entry snapshot cannot
establish the kernel-effective creation flags while a peer thread can write
shared memory, so descendant coverage is not proven. Codex was not launched,
and native attempt/ingress counts remain unknown. No tracer was installed and
no observer capability is claimed; L3 remains BLOCKED. See the
[L3 observer requirements](../docs/operations/l3-observer-requirements.md).
