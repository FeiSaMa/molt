# OpenCode adapter v0 runbook

Run `python -m adapters.opencode.main` from the source checkout using Python 3.12.
The adapter reads committed snapshots through the public molt CLI and dispatches
only to a trusted JSON-lines fixture. Operations include no activation or model
calls. Use an already seeded workspace with an existing branch.

- `execute --molt-bin BIN --workspace W --snapshot S --state-id ID --branch B --generation G --head H --export-dir E --record R --claim C --transport CMD_JSON --owner-token OWNER`
  verifies and exports the pin, then attempts one fixture send. Use a private
  `0700` export parent. Pass a JSON argv array for the local stub, such as
  `'["python", "adapters/opencode/tests/stub_opencode.py"]'`. The adapter
  supplies the counter path beside `C`.
- `inspect --record R --json` reports the outcome and observed facts. Keep each
  state's claims and records in private, durable storage. Retain the same claim
  directory and original pin on restart. A spent or corrupt claim blocks a
  repeat. A new claim directory is outside same-attempt recovery.
- `propose --record R --stage STAGE --state-dir DIR --files-json '["seed.txt"]'` creates a new
  stage and prints a proposal with a digest-only `result.json`. Omitted branch
  head paths are deletions. Save the proposal JSON for review.
- `commit --molt-bin BIN --workspace W --proposal P --grant G --stage STAGE --state-dir DIR`
  requires caller approval of the complete write. The grant binds the
  proposal's `authorization_ref`, `state_id`, `branch`, `generation`, `head`,
  `manifest_digest`, `state_dir`, and `write_namespace_id`. A conflict or
  ambiguity never triggers another write.
- `probe-no-model` reports blocked by default. With `MOLT_OPENCODE_PROBE=1` it
  runs only `${OPENCODE_BIN:-opencode} --version`. Provider requests are not
  measured by that command. It is not the native L3 probe.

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

Identity issuers and lookup authority are defined in the [identity table](adapter-v0-contract.md#identity-contract).
OpenCode's `harness_request_id` is null because an original request identity has
not been verified. Session and item IDs are separate handles.

## Conformance coverage

L1 covers seven groups with fakes and a local subprocess fixture. L2 exercises
20 required cases through the public `molt version` CLI against a real kernel
with synthetic workspace data and a local stub transport. PR #83 merged at
`9f1971200f79b9a2f42425ec335674deb600eba1`. The separate
[native OpenCode L3 report](harness-adapters.md#2026-12-07-native-l3-probes)
records a fixture denial, fixture result, caller commit and stale conflict.
Its overall verdict is BLOCKED (exit 3): there is no syscall-level descendant
observer (`descendant_observer_unavailable`). Endpoint counts are diagnostics
only. Independent Verify reproduced the case verdicts; B7 is not accepted.
The local-model supplement is BLOCKED: its transport is not implemented and no inference was
attempted. L4 remains blocked. Native OpenCode input
consumption, original-ID query, idempotent replay, confirmation of non-dispatch,
effective cancellation, and live reattachment remain unverified. External
business results and exactly-once effects are unverified.

Run the L2 cases and catalog manifest check from the repository root:

```sh
CARGO_NET_OFFLINE=true cargo build -p molt-kernel --features fault-injection
MOLT_KERNEL_BIN=target/debug/molt-kernel PYTHONDONTWRITEBYTECODE=1 \
  uv run --offline --no-sync --python 3.12.13 python -m pytest -q \
  adapters/opencode/tests/test_l2.py -p no:cacheprovider
```

Reads:

- `later_workspace_edit.pin_then_move_active`
- `missing_snapshot.missing_pin`
- `corrupt_input.corrupt_pin`

Writes:

- `normal_execution.authorized_commit_with_deletion`
- `commit_conflict.original_guards_rejected`
- `normal_execution.no_grant`
- `normal_execution.mismatched_grant`
- `normal_execution.staged_bytes_changed_after_approval`

Dispatch:

- `repeated_adapter_invocation.sequential_repeat`
- `repeated_adapter_invocation.concurrent_repeat`
- `repeated_adapter_invocation.crash_before_send`
- `repeated_adapter_invocation.crash_after_send_before_id`
- `adapter_restart.missing_record`
- `adapter_restart.corrupt_record`
- `dispatch_rejected.fresh_id_bypass_denied`

Results:

- `lost_response.harness_accepted_response_dropped`
- `lost_response.local_fault_attributable_id`
- `lost_response.local_receipt_lost_no_attributable_id`
- `lost_response.known_id_parameters_missing`
- `result_unavailable.harness_completed_result_unavailable`

An independently attributed local request ID can be checked through the
adapter's Python `query_only` API with a matching query grant. The grant only
permits status lookup. Adapter v0 refuses replay. The test-only
`MOLT_ADAPTER_CRASH_BEFORE_SEND=1` environment variable exits the adapter after
it durably records dispatch intent and before any transport invocation.
