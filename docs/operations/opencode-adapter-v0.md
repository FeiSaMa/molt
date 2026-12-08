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
The opt-in F02 supplement below is separate from that historical report.
L4 remains blocked. Native OpenCode input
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


## Local-model supplement (F02)

This exercises the formal OpenCode adapter on a synthetic Molt workspace and a
fresh loopback-only namespace. Its scope is `caller_mediated`. The pinned config
selects only `local/Qwen3.5-35B-A3B-UD-IQ4_XS.gguf` against the case-owned llama
listener. The llama provider is anonymous, with tools disabled and no external
fallback. OpenCode's separate native loopback API uses an ephemeral trial-local
password; it never goes into the pin or transferable bundle.

**Preflight is mandatory.** Macro independently reconciles the authorized host
incumbent (original ownership, current PID/start ticks, image, model, listener)
and any release evidence. Never stop a recycled or uncertain PID. The dated
15,229 MiB reading was a stop-and-recheck signal, not a nested offload threshold.
Require at least **19,456 MiB (19 GiB) free** both in the fresh outer check and
in nested enumeration before the resident server starts. The retained fixed
8K-context/one-slot run projected 16,457 MiB device use and allocated a
16,150.32 MiB model buffer plus KV, recurrent, and compute memory. The
threshold adds 2,999 MiB over that projection for startup and shared-device
headroom. It is a conservative pre-launch floor, not a guarantee of offload.
Use only `/dev/dri/renderD128` with the selected
Intel Vulkan runtime and read-only metadata for that PCI device. The llama
role exposes the installed `/usr/lib/llama.cpp-vulkan` package read-only at
the same path, so the build can load both CPU and Vulkan plugins. The model
still has a separate single-file read-only bind; no model directory or host
state is exposed. The CPU helper backend does not permit CPU-only inference.
The runner requires actual nested offload and the exact read-only GGUF mount and live
image/listener immediately before the turn. The exact approved SHA-256 and
17,486,174,848-byte size are required. The live process must select the single
read-only model mount with matching device, inode and size; the attestation
records `maps`, `fd` or `root` (live process root) without relying on the
pathname printed in `maps`. Listener ownership and device
enumeration are not readiness: the same process must log `loaded CPU backend`,
`loaded Vulkan backend`, all layers offloaded and their adjacent positive
Vulkan0 model buffer in the actual load (after the fit probe, if present), and
`server_run_i: model loaded`, then return
`status: ok` from `/health`, within one 180-second startup deadline.

Use a fresh `molt-f02-<16 hex>.service` owned by the local user manager, with
`Type=exec`, `KillMode=control-group`, `SendSIGKILL=yes`, `Delegate=no`,
`RuntimeMaxSec=420s`, `TimeoutStopSec=5s`. From a distinct outer process, prove
whole-unit termination on timeout, loss of launcher, and loss of worker with
a separate-session child and a real temporary kernel. Then retain a mode-0600
`$RUN_PARENT/$UNIT.preflight.json` with fields `run_root`, `owner_pid`,
`owner_start_ticks` (string from `/proc/$owner/stat`), `runtime_timeout_control`,
`owner_loss_control`, and `temporary_kernel_control` (true only when observed),
plus `outer_free_mib` and an explicit `incumbent_disposition`. Both dispositions
require `host_llama_absent` and `host_8080_listener_absent` to be true:

- `confirmed_absent_no_stop`: Macro explicitly accepts preexisting absence,
  `dated_pid_absent` is true, and `incumbent_signalled` is false. This is not a
  verified release.
- `authorized_release_verified`: `incumbent_signalled`,
  `release_identity_verified`, and `authorized_incumbent_exited` are true based
  on the documented authorized, identity-bound release and recheck.

Keep mode-0600 `$UNIT.incumbent-decision.txt` and `$UNIT.incumbent-observations.txt`
beside the receipt. The decision is Macro's JSON document with `issuer: "macro"`,
`run_root`, and `disposition` (the same value as `incumbent_disposition`); the
observations are the separate host checks and release evidence, if applicable.
Bind their full SHA-256s in `incumbent_decision_sha256` and
`incumbent_observations_sha256`. Do not manufacture a Macro decision from shell
absence. `$OWNER` must still be live outside the trial unit. These are trusted
operator records, not a cryptographic authentication of the author or a
substitute for the underlying observations. Keep them outside the bundle.

With those prerequisites in place, from the candidate checkout set canonical
`$MOLT_BIN`, `$KERNEL_BIN`, and `$GGUF` to the candidate CLI, fault-injection
kernel, and the approved 35B GGUF; set `$NEW_RUN_ROOT` to a nonexistent absolute
path in `$RUN_PARENT` (owned, mode 0700, outside all checkouts and formal state).
Use the actual manager unit, not this inner invocation on the host:

```sh
systemd-run --user --wait --expand-environment=no --unit="$UNIT" \
  --working-directory="$PWD" -p Type=exec -p KillMode=control-group \
  -p SendSIGKILL=yes -p Delegate=no -p RuntimeMaxSec=420s -p TimeoutStopSec=5s \
  --setenv=MOLT_F02_UNIT="$UNIT" --setenv=MOLT_F02_OWNER="$OWNER" \
  --setenv=MOLT_OPENCODE_PROBE=1 --setenv=MOLT_OPENCODE_LOCAL_MODEL=1 \
  --setenv=OPENCODE_BIN=/usr/bin/opencode --setenv=PYTHONDONTWRITEBYTECODE=1 \
  "$(command -v uv)" run --offline --no-sync --python 3.12.13 python -m adapters.opencode.l3 \
  --mode local-model --molt-bin "$MOLT_BIN" --kernel-bin "$KERNEL_BIN" \
  --allow-synthetic-commits --llama-bin /usr/lib/llama.cpp-vulkan/llama-server \
  --model "$GGUF" --evidence "$NEW_RUN_ROOT"
```

The runner sends at most one formal prompt. If any prior gate is missing, do
not infer, fall back, or switch models. On a possible send, absence of native
acceptance is `dispatch_unknown`; after acceptance, absence of terminal facts
is `execution_unknown`. A durable completed terminal can coexist with
`result_unavailable`. Inspect the original private record/claims; do not reset
or resend. O1 requires scoped positive generation on the approved runtime;
O2 requires a correlated native nonempty terminal result and independent reread
agreeing with the durable digest. Only both together permit a caller grant. O3
requires a verified changed commit and no activation. Only then may a separately
granted O4 reach the original stale guards and prove full public state unchanged.

Only `bundle/` is transferable, never `private/`. In the outer receipt, match
`environment.json`'s `invocation_id` to the manager's `InvocationID` for the
same run root; record exit/timeout and independently verify that the unit has no
live members, no surviving case listeners, and no live demo kernel socket
service. A retained Unix socket filename is not evidence of a live service.
Preserve the original private state. The bundle requires a verified post-run
source/HEAD and executable rehash for any PASS row. If that binding is missing,
operational observations are retained but former PASS rows are BLOCKED; a
positive mismatch is FAIL, and an observed FAIL cannot be erased by missing
evidence. Hard stop or interrupted publication is
incomplete, never finalized BLOCKED or proof of cancellation. Inner exit 2 is
invalid usage/path, 1 is observed failure, and 3 is finalized without observed
failure (which can include all four scoped passes). Read O1–O6 separately;
O5/O6 remain BLOCKED and no zero-provider, input-consumption, replay,
cancellation, native-write, provider exact-count, B7 or L4 claim follows.
