# Codex adapter v0

## Scope

Run from the source checkout with Python 3.12. The adapter drives a trusted
local JSON-lines fixture and accesses molt via the public CLI subprocess.
The CLI wrapper is shared with the OpenCode adapter. No kernel internals,
network, provider or model calls are required. L2 uses a real isolated kernel.

## Identity and dispatch

The adapter record ID identifies local evidence. Caller correlation is optional
and supplies no replay authority. The molt state and snapshot IDs identify the
verified input pin. Only an independently attributed local write may supply a
`molt_kernel_request_id`. The native `codex_thread_id` and `codex_turn_id` locate
fixture execution and cannot substitute for a molt request ID. The harness
request ID is null with reason `original_request_identity_unverified`.

Prepare checks status, show and export against the fixed snapshot and complete
file digest inventory. Use a private claim namespace per adapter state. Execution
persists intent before thread creation, then binds the thread and fixture
instance before `turn/start`. It records the correlated turn identity before
reading the terminal state and result by that mapping. The ingress counter
counts accepted turns. Explicit rejection has diagnostic `turn_rejected` and
outcome `dispatch_not_sent`. Lost acceptance remains `dispatch_unknown`.
Any claim, including an intent surviving owner death, remains spent. No new user
item or replacement turn may be dispatched for the original attempt.

## Disconnect and resume

`reattach` requires a durable accepted thread/turn mapping and the same live
fixture instance at connection and resume. It reads the original turn only.
A missing mapping or different instance returns `reattach_unverified` without
execution RPCs. An instance ID alone cannot restore thread history. The local
fixture exits on dropped response and normal CLI teardown, so CLI restart does
not provide a live resume path. The L1 group exercises a retained fixture living
in the same process instance. Real app-server reconnect remains unverified.

## Local use and evidence

`python -m adapters.codex.main --help` lists `execute`, `inspect`, `propose`,
`commit` and `probe-no-model`. Use a trusted fixture argv for `--transport` and
separate paths for claim, record, export and staged data.

- `propose --record R --stage STAGE --state-dir DIR --files-json '["seed.txt"]'`
  requires a verified result and prints the proposal for caller review.
- `commit --molt-bin BIN --workspace W --proposal P --grant G --stage STAGE --state-dir DIR`
  requires an independent grant binding `authorization_ref`, `state_id`,
  `branch`, `generation`, `head`, `manifest_digest`, `state_dir`, and
  `write_namespace_id`. The manifest digest covers the staged bytes,
  manifest, deletions, and namespace binding. The write preserves its original
  guards. Exit codes 3 and 4 from molt map to `commit_conflict` and
  `commit_unknown`.

Provision `DIR` as a durable, caller-owned `0700` directory at a canonical
absolute path outside the stage. Keep that path, the `writes/` namespace
marker, and every claim across restarts and stage relocation. `propose` reports
`input_unavailable` for invalid namespace storage. `commit` reports
`commit_not_authorized` for missing, invalid, mismatched, or spent approval
storage before dispatch. It never initializes or repairs the ledger. Legacy
approvals fail closed without migration. If ledger loss or rollback is known
or suspected, retire outstanding approvals for that namespace, reconcile any
unknown outcome through the authorized query or recovery path, and obtain a
fresh approval before any subsequent write.

Query an attributable original local write only under a matching query grant.
The adapter never supplies `--activate` or switches the active pointer.

Run the required suite from the repo root:

```sh
MOLT_KERNEL_BIN=target/debug/molt-kernel PYTHONDONTWRITEBYTECODE=1 \
  uv run --offline --no-sync --python 3.12.13 python -m pytest -q \
  adapters/codex/tests/test_codex_l1.py adapters/codex/tests/test_codex_l2.py -p no:cacheprovider
```

Implementation test run: 7 L1 groups, 20 required L2 cases and one catalog
manifest check (28 passed, zero skips). L1 uses canned CLI JSON and local fixture
subprocesses. L2 provenance is `synthetic_harness_real_kernel`. The gate pauses
before ingress increment, after durable send intent, so the concurrent case
expects `sent_unknown` while the counter is still zero. L3 is blocked by default
with `l3_opt_in_not_implemented_in_v0`. Setting `MOLT_CODEX_PROBE=1` permits only
`codex --version` via `CODEX_BIN` (default `codex`); the observation reports
`provider_requests: not_measured`. No L3 behavior is verified by that probe.

Native original-request query, replay, input consumption attestation, effective
cancellation, cross-server recovery, and real app-server reattachment remain
unverified. Native molt commit is not applicable; local commits use the public
molt CLI under caller authorization. L4 remains blocked.

## Opt-in Codex L3

PR #83 merged at `9f1971200f79b9a2f42425ec335674deb600eba1`. The
[native Codex L3 report](harness-adapters.md#2026-12-07-native-l3-probes)
covers a separate `codex app-server` WebSocket JSON-RPC probe, not
`probe-no-model`. The run recorded a fixture denial, fixture result, caller
commit and stale conflict. Its overall verdict is BLOCKED (exit 3): there is no
syscall-level descendant observer (`descendant_observer_unavailable`). Endpoint
counts are diagnostics only. Independent Verify reproduced the case verdicts;
B7 is not accepted.
This run does not establish native input consumption, live recovery, or Codex E3.
