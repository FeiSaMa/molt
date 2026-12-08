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

### F03: bounded local Responses spike (not a v0 capability)

One `caller_mediated`, `synthetic` case only. F03-C1 fixed-pin native read and F03-C2 same-turn follow-up/result/reread require independent causal review. F03-C3 commit, F03-C4 conflict, F03-C5 unknown workflow and F03-C6 recovery remain deferred/blocked. Pin timeline and write authority are separately deferred. No frozen row, L3/B7 acceptance, or all-input attestation changes.

- The trusted owner separately seeds a committed pin with only `keep.txt` (48 fresh lowercase hex characters, no newline), then takes the read-only state/head/active/audit and filesystem baseline. Run `python -m adapters.codex.l3.local_model --f03 prepare PRIVATE_MANIFEST` with exact pin guards and digest; mount that export at `/project` read-only for Codex only. No alternate or active pin. After readiness/authorization run `--f03 execute PRIVATE_MANIFEST` once in the F03 unit. The private answer expectation is SHA-256 of sorted compact JSON `{"seed":"<exact bytes>"}`, distinct from the native-text digest.
- Do not arm without the exact-build reviewed two-leg profile (`profile.json`: exact request fields excluding input, exact initial role order, nested grant/schema, native name), zero effective retry settings, and fresh F03 operator originals in `references`: authorization, profile review, limits, timeout/launcher-loss/worker-loss controls (separate-session child and temporary kernel), custody, capacity, readiness, observation plan and baseline. Bind manifest hashes, unit and live role identities; operator independently verifies real mounts, API isolation, loopback peers, exact stock images, 35B GGUF SHA/size, selected embedded template and full Vulkan offload. Verify fixed non-login shell/defaults without startup effects. No F02 receipts, host inference or untrusted evidence mounts.
- The shim merges only leading developer/system text with two LF bytes, changes that prefix to system, flattens the granted `functions` read, drops reviewed ungranted tools including web/tool search, and maps the permitted name both ways. It buffers both complete SSE responses before releasing either leg’s events, preserving admitted arguments and IDs without synthesizing tool execution or events. It forwards only the initial and linked output legs to localhost, without retry. Projection and digests do not prove llama ingress or evaluation. Offline split deltas do not test HTTP fragmentation; one projection sentinel does not verify roster-wide redaction.
- Restricted originals must join both actual llama ingresses/evaluations and generations, same-native-turn completed read and unchanged output under the original call identity, the successful follow-up terminal and exact canonical answer, independent same-instance native reread, and durable result. Missing witness means BLOCKED at the first gap; report native outcome separately, never retry. Independent same-invocation closure must show no survivors, listeners, live temporary kernel or unapproved writes before transfer.
- Transfer only 13 bounded, typed files after independent review: `SUMMARY.md`, `environment.json`, `binary-identity.json`, `model-identity.json`, `provider-config-redacted.json`, `thread-turn-identity.json`, `snapshot.json`, `dispatch-events.jsonl`, `result.json`, `commit-receipt.json`, `audit.json`, `test-results.json`, `limitations.md`. Use enums, aliases, digests and restricted references; no raw commands, config, logs, prompts, reasoning, output, seed or arbitrary nested values. Commit is `not_attempted`. Missing closure/originals/redaction keeps evidence private and incomplete.

#### F03-W wire admission: no formal dispatch

**BLOCKED before the first native request.** The stock Codex `0.174.0-alpha.17`
image matches the pinned digest, but the existing launcher establishes loopback
isolation and peer identity, not a provider-role denial barrier for the native
control listener. There is no reviewed, effective same-build retry/drain bound.
Configured retry values and offline request counts do not establish native
behavior. No pinned-Codex fixture turn, 35B replay, or formal turn was run;
`--f03 execute` stops at `wire_admission_hold`. Prepare-only authority is unchanged.

1. Before running the native matrix, obtain the outer operator's isolated role
   policy, restricted observation/closure controls and exact-build retry proof.
   In each fresh unit, probe the *live* attributed control endpoint from each
   effective provider domain (including enabled aliases/families) and require
   enforced denial, then verify trusted control and allowed provider edges.
   Use a disposable read-only canary, not the prepared formal pin. Supply a
   reviewed shim profile including `prefix`: the exact leading non-user items
   in order, in addition to the existing exact request fields, role list and grant.
2. Run direct native HTTP 503, premature EOF and in-band error calibrations, then
   two fresh Codex → actual shim → no-model peer positives and each bridge
   rejection (upstream HTTP, EOF, in-band error, and a well-formed late second
   call). Join receiver/forward/response originals to native dispositions. Each
   positive must prove both native decodes, exactly one fixed non-login read,
   matching history/output, one strict one-key canary JSON answer, and independent
   native reread. Each rejection must release no SSE and cause no dispatch,
   follow-up, resend or fallback through an exact-build retry/drain gate and unit
   closure. Wrong ingress/frame/history/call ID must not forward the invalid leg.
3. The shim's optional `--capture-stdout` requires an observer-owned write-only
   pipe. Each record is a JSON metadata line (`stage`, `envelope`, `end`, `size`,
   `sha256`) followed immediately by exactly `size` entity bytes, with no
   delimiter after the entity. `prepared` is sender-side only. Keep receiver
   and other role originals in separate restricted sinks; independently prove
   receipt, caps and policy. Bodies are capped at 1 MiB, reviewed header inventory
   at 16 KiB and the shim channel at 16 MiB. Overflow/short writes are not exact
   originals. Unknown header values are not retained. No `Transfer-Encoding` at
   shim ingress; one valid Content-Length, absent/identity coding, and an exact
   reviewed envelope are required. `wire_admission.replay_packet` checks length
   and SHA-256 and preserves original octets, allowing only the reviewed loopback
   Host port substitution. Do not rebuild a body from JSON or repair framing.
4. Only after independent native admission and separate authorization, replay
   under the original reviewed envelope into the candidate shim with the pinned
   35B runtime. Require same-instance converted input/tool registration, actual
   SSE, and the strict canary answer from the linked follow-up with genuine
   native tool output. Neither this procedure nor offline results arm a formal turn.

The offline F03 tests exercise actual upstream HTTP and a loopback byte replay;
422 JSON `invalid_request_error` carries a scrubbed boundary code (for example
`upstream_http`, `upstream_eof`, `upstream_in_band`, `upstream_extra_call`). These
are observed shim classifications, not evidence of how stock Codex classifies
or retries them. No raw artifacts may be published in the projected roster.

#### F03-W Slice A: readiness is not dispatch authority

**Offline controls only; no launch recipe is approved here.** Run the F03
focused test file in isolated Python 3.12.13 with `-k 'f03a or pin_preflight'`
for denial, listener mismatch, closure rejection and pre-dispatch hold checks.
The loopback listener belongs to the test process, not stock Codex. Do not use
the older shared-netns launcher or raw role capture for live A.

For a future live A invocation, the operator must complete these steps in order:

1. Before launch, bind the per-invocation policy, effective isolated mount, PID
   and network domains for native, shim and upstream, pinned executables and
   connector owners, fresh disposable source, independent observer and external
   watchdog. Snapshot checks can corroborate domain separation, not establish
   policy enforcement. Allow only native → shim and shim → upstream Responses edges (and
   their replies), with fixed destinations and no provider access to relays or
   other namespaces. Verify no credential, evidence path, inherited descriptor,
   host route or raw diagnostic persistence; enforce pre-reviewed limits.
2. Launch and initialize only. Independently trace the native listener and
   trusted accepted connection continuously, bound to unit, PID/start ticks,
   image, invocation, namespaces and socket identity. While that binding is
   live, expect `ECONNREFUSED` at the native control address and `ENOENT` at the
   real seed path from shim, upstream and same-policy children. Cover every
   enabled alias and family; verify no pre-read seed disclosure by channel or
   configuration and independently receive both fixed-edge probes without
   sampling. Two listener snapshots do not prove continuity.
3. Externally close the whole unit on completion, timeout or observer, launcher,
   worker or policy loss. Verify no surviving members, listeners, sockets,
   namespace pins or writers; reconcile bounded, validated channels through EOF,
   seal and independently re-verify the seal. Missing evidence blocks handoff.
   No thread or turn, no zero-traffic or retry/drain claim, and no later dispatch
   authority. `wire_admission_hold` remains in force.
