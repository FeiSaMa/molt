# Adapter v0 contract

This is the shared authority for OpenCode and Codex adapter v0. The
[catalog](../../adapters/conformance/scenarios.json) is its machine-readable
case index. Historical investigations and harness notes confer no v0 authority.

## Scope and non-goals

Adapters live only in top-level `adapters/` and run from a source checkout.
They use Python 3.12 and the standard library. The only molt interface is the
public `molt` CLI invoked as a subprocess. Adapters must not import molt
internals, read broker files, or access the kernel socket. There is no SDK,
production lifecycle, Run lifecycle, new CLI, kernel/schema/protocol change,
or model call in v0.

## Identity contract

| Field | Issuer and authority |
| --- | --- |
| `adapter_record_id` | Adapter. Identifies a local conformance record only. |
| `caller_correlation_ref` | Caller. Optional and opaque. It grants no deduplication, lookup, or recovery authority. |
| `molt_state_id` | molt, verified through the public CLI. Identifies the state targeted by a pin or grant. |
| `molt_snapshot_id` | molt, verified through the public CLI. Identifies the fixed committed input. |
| `molt_kernel_request_id` | molt, with independent attribution to the original local write through the public CLI. Nullable. Used only for the local write's status or applicable recovery. |
| `harness_request_id` | Harness, if independently verified as the original execution request. Nullable. OpenCode null reason: `no_verified_original_request_identity`. Codex null reason: `original_request_identity_unverified`. |
| `opencode_session_id` | OpenCode. Identifies a native session. |
| `opencode_user_item_id` | OpenCode. Identifies a verified native user item. |
| `opencode_assistant_result_id` | OpenCode. Identifies a verified native assistant result. |
| `codex_thread_id` | Codex. Identifies a native thread. |
| `codex_turn_id` | Codex. Identifies a native turn. |

No field may substitute for another, even when literal strings are equal.
Equality of literals does not convey issuer, lookup authority, or attribution.
Carry the source field with an identity when transferring it between roles and
reject mismatches before serialization. Native handles may be null when
unobserved and do not prove original request identity. Record the relevant
`harness_request_id_null_reason` whenever the adapter's harness request ID is
null. `molt_execution_id` must never appear except as null in a compatibility
envelope.

## Grant model

| Grant | Authority |
| --- | --- |
| Write | The caller authorizes one exact local commit. Preserve the original generation and head guards. |
| Query | The caller authorizes a scoped lookup of the attributable original request in its own domain. This permits no dispatch, commit, or replay. |
| Seed | The runner explicitly authorizes initial fixture setup and acknowledges molt's implicit first-commit activation. It confers no subsequent write or activation authority. |

`authorization_ref` references the write approval that binds the molt state ID,
branch, original generation and head, complete staged bytes, manifest,
explicit deletions, and the write namespace. Both proposal and grant include
`state_dir` and `write_namespace_id` as strings. The manifest digest covers
these fields as well as the manifest, file digests, and deletions. Verify the full binding against what will be submitted
just before invoking the CLI. A missing or mismatched grant or any
post-approval change blocks the write. Report stale guards and request
conflicts without refreshing the baseline, overwriting, or switching IDs.

Both `propose` and `commit` require `--state-dir DIR`. The caller provisions a
private, durable directory at a canonical absolute path that does not overlap
the stage in either direction. The directory and its `writes/` subdirectory
must be owned by the adapter's effective user and have mode `0700`. `propose`
initializes `writes/` and its `.namespace.claim` marker under an exclusive
initialization lock, or validates an existing namespace. It syncs the marker,
`writes/`, and the state directory before issuing a proposal. Unavailable or
invalid storage produces `input_unavailable`; an incomplete namespace is
never repaired in place.

`commit` opens the bound namespace without creating or repairing it. It
rechecks the namespace and exclusively acquires and syncs
`state_dir/writes/<grant_key>.claim` before calling `commit-files`. The key
is the digest of the state ID and authorization reference. Storage errors
and existing claims produce `commit_not_authorized` before dispatch. Claims
are retained regardless of the result. Restart with the same canonical state
directory and its full claim history. Moving the stage, proposal, grant, or
adapter record does not reset the claim. Legacy approvals without namespace
binding are denied and have no migration path.

A write approval is single-use within its bound canonical state directory and namespace ID, provided the approval comes from the trusted caller and the adapter retains the namespace and its complete claim history. An absent, malformed, inaccessible, or different namespace denies the bound approval before dispatch. Normal initialization generates a fresh ID and never accepts a caller-supplied ID. The marker does not detect selective claim loss or rollback that preserves the bound marker. Same-UID or privileged tampering and undetectable storage rollback are outside the adapter's guarantee. After known or suspected ledger loss or rollback, the caller must retire outstanding approvals for that namespace and reconcile unknown outcomes through the authorized query or recovery path. Any subsequent write requires a fresh approval.

An unknown outcome stays `unknown` unless independent evidence resolves it.
A local receipt cannot prove harness acceptance, execution, or result. If an
original ID can be attributed, use only its authorized query path. When
original parameters are missing, preserve query facts and stop any action
that depends on the parameters. Never invent an ID or resend to test whether
a previous action occurred.

Use one durable dispatch claim path per original intent in adapter-owned
state. Changing the adapter record ID or caller correlation reference cannot
bypass that path. Acquire and verify the claim before sending. Both `intent`
and `sent` occupy the path permanently. Owner death, even before send, leaves
it spent, and a corrupt claim cannot be replaced. A missing claim or record
on restart is not proof that nothing happened. Block redispatch when the
original record is missing or corrupt. The claim state is only local evidence.

## Catalog

The 13 scenarios are `normal_execution`, `missing_snapshot`, `corrupt_input`,
`stale_input`, `later_workspace_edit`, `dispatch_rejected`, `lost_response`,
`result_unavailable`, `commit_conflict`, `repeated_adapter_invocation`,
`interrupted_execution`, `adapter_restart`, and `unsupported_native_feature`.

The five verdicts are `passed`, `failed`, `blocked`, `not_applicable`, and
`not_implemented`. `not_applicable` requires a nonblank `reason`. Verdicts
apply to the stated invariant and evidence scope. An unknown operation
outcome is distinct from a conformance verdict.

| Layer | Evidence scope |
| --- | --- |
| L1 | Unit tests without a kernel or harness. |
| L2 | Synthetic harness and real kernel, accessed by the adapter through the public CLI. |
| L3 | Opt-in real harness with no model calls. Separate no-turn and synthetic fixture-turn evidence. |
| L4 | Blocked in v0. |

Frozen required coverage is **7 L1 groups and 20 L2 cases per adapter**
(**14 L1 / 40 L2** total). Each adapter's required L2 cases comprise **3 reads,
5 writes, 7 dispatch, and 5 result** cases. Optional cases are outside these
counts. The shared foundation tests validate the catalog and primitives and
do not stand in for either adapter's required coverage.

## Provenance

Each published conformance evidence record must have one primary
`provenance_label` from this closed set. Missing or unknown labels are invalid
for publication, and each claim must stay within the scope of its primary
label. Operational records are local observations and do not require a
primary label.

| Primary label | Maximum claim |
| --- | --- |
| `real_binary_no_turn_zero_provider_requests` | Observed real binary behavior without a turn and with zero provider requests. |
| `real_harness_synthetic_fixture_turn_zero_model` | Observed real harness behavior using a synthetic fixture turn and zero model calls. |
| `synthetic_harness_real_kernel` | Synthetic harness behavior and independently verified real kernel facts. |
| `unit_no_kernel_no_harness` | Unit behavior with neither kernel nor harness. |
| `historical_investigation_not_current_revision` | Historical observations only. Provides no current-revision verification. |
| `caller_mediated` | Caller-mediated observations or approvals within the recorded scope. |
| `documentation_only` | Documented expectations without execution evidence. |

## Oracle rules and A6 projection

Use only public CLI output for molt facts. Resolve and pin the exact committed
snapshot before any dependent operation. Verify its identity and integrity.
Fail closed on a missing or corrupt pin, without reading the active pointer,
edit tree, or a different snapshot as a substitute. Later workspace edits
and pointer changes cannot change the pin. For local writes use public CLI
status, history, audit, or original request status as applicable to the
invariant. Check harness facts independently of local commits. A digest or a
matching staged input does not attest to what the harness actually consumed.

A6 records use an allowlist of typed opaque references, digests, case and
capability IDs, verdicts, provenance labels, scope strings, and normalized
diagnostics. Diagnostics must be redacted at the source, stripped of
newlines, and limited to 200 characters. Raw prompts, credentials, payloads,
and unrestricted stderr or stdout are forbidden, including inside allowed
fields. The projection enforces field names and shapes, so callers must also
verify the origin and redaction of each retained value, the scope of each
claim, and the presence of one valid primary label before publishing
conformance evidence.

## Activation prohibition

v0 exposes no activation operation and never passes `--activate`. It does not
switch or otherwise move the active pointer. The implicit activation by molt
on the runner's first seed commit requires the explicit seed grant and is
outside adapter operations. The fixture runner acknowledges the seed grant
at `Workspace.seed()`. A runner may separately move an active pointer
for a pinned-read fixture without conferring that ability on the adapter.

## Capability profile

The profiles for [OpenCode 2.4.4](../../adapters/conformance/capabilities/opencode.json)
and [Codex 0.174.0-alpha.17](../../adapters/conformance/capabilities/codex.json)
cover C1–C10, the ten adapter semantic capabilities. The 12-item native
lifecycle matrix is separate. Each row records `capability_id`, `title`,
`status`, `harness`, `harness_version`, `adapter_revision`, `evidence`,
`evidence_test_id`, `scope_limitation`, and `source`. `evidence` is a reference
to reviewed records or null when none is claimed. `evidence_test_id` can name
the candidate coverage, with null for capability rows without one. A test ID
alone confers no support.

| Status | Meaning |
| --- | --- |
| `supported` | Evidence verifies this operation for the exact adapter revision, harness version, and scope. |
| `unsupported` | Applicable evidence confirms the operation is unavailable. |
| `unverified` | No applicable evidence establishes support or absence. |
| `not_applicable` | Outside the row's defined scope, with the limitation recorded. |

Only `supported` at the applicable revision, version, and scope may enable a
capability-dependent action. Revalidate after implementation or harness
version changes. `v0` identifies these baseline profiles and confers no
support. Any future support claim must identify the exact source revision
and evidence/test IDs, including the applicable primary provenance label.

All C1–C10 rows start unverified. In particular, actual input consumption
attestation, native original request IDs and queries, idempotent native
replay, confirmation of non-dispatch, and effective cancellation are
unverified. Live reattachment, provider-backed turns, production lifecycle,
and external business results or exactly-once effects lack v0 verification.
Lack of attestation blocks the attestation claim, while independently proven
capabilities can still be used in their verified scopes.

## CI entry contract

The existing `tests/test_harness_conformance.py::test_adapter_v0_offline` is
the CI entry for required adapter conformance, including the shared contract
suite. It requires `MOLT_KERNEL_BIN` pointing to a fault-injection kernel build.
Required L1/L2 coverage must run offline with `PYTHONDONTWRITEBYTECODE=1` and
zero skips. L3 is separately opt-in, and L4 remains blocked. Run the entry
using the command in the [adapter README](../../adapters/README.md).

## Implementation status

| Level | OpenCode v0 | Codex v0 |
| --- | --- | --- |
| L1 | 7/7 groups | 7/7 groups |
| L2 | 20/20 cases | 20/20 cases |
| L3 | Partial; opt-in probe BLOCKED (exit 3), `descendant_observer_unavailable` | Partial; opt-in probe BLOCKED (exit 3), `descendant_observer_unavailable` |
| L4 | blocked | blocked |

`molt_execution_id` never appears in adapter v0 records.

PR #83 merged at `9f1971200f79b9a2f42425ec335674deb600eba1`. The
[native L3 probe report](harness-adapters.md#2026-12-07-native-l3-probes)
records each harness's case verdicts separately from this contract's capability
profiles. Both probes lack a syscall-level descendant observer
(`descendant_observer_unavailable`). Independent Verify reproduced the same
case verdicts for both harnesses. B7 is not accepted.
The separate OpenCode local-model supplement is BLOCKED: its transport is not
implemented and no inference was attempted.
A fixture answer does not establish model consumption. Caller-mediated commit
and conflict do not establish native write permission or an external effect.
The required offline gate and native C1–C10 capability rows are unchanged.

A mandatory zero-provider assertion passes only when the full case window has complete, attributable coverage of harness and descendant provider attempts and ingress across enabled transports, and the attributable ingress count is zero. If completeness, attribution, or observer integrity cannot be established, the assertion is BLOCKED. Endpoint-only counts may be reported as diagnostics and cannot satisfy that assertion.

2026-12-07 注：已按用户授权**提出** `L3-ZERO-PROVIDER-R1` 的 prospectively 修订文本，但**未采纳、未应用**。观察器可行性门停在 OpenCode 多线程启动的 `clone3` 竞态，没有建立可证明的后代覆盖，因此没有任何 case 可按新标准重评。上面的断言文本逐字保留；本文件的 L3 状态行仍为 partial/BLOCKED，历史判定（两端各 8 PASS / 5 BLOCKED）不变。提出文本、停止证据与受支持观察器要求见 [L3 观察器环境要求](l3-observer-requirements.md)。
