# F08 plan-integrity: approved design and offline fixture plan

**Status: offline design + offline tests only. F08 remains `NOT_RUN` / `NOT_CALIBRATED`.**
This document and its synthetic tests make no calibration, runtime-separation, custody, or
execution-authenticity claim. All test data is synthetic and isolated in temporary locations.

## Scope and trust boundaries

F08 is an evidence-integrity design, not a change to kernel, schema, or protocol. The
kernel remains outside the evidence interpretation boundary. A local hash, a seal, or an
observer's self-report cannot prove the truth of a runtime event. The harness is a distinct
party only when a deployed runtime demonstrates evidence-source and identity/topology
separation among harness, watchdog, observer, and launcher. This property is not provable
by the offline tests here.

The launcher is trusted to prevent cgroup migration, rename, and recreation. Watchdog
assertions retain ownership of the exact `rmdir` return code and `kill_used`. The harness
must not infer these from its own observations. Missing access, identity mismatch, late
reads, or missing samples result in CP-5 `UNCONFIRMED`; absent runtime proof of source
separation independently forces `UNCONFIRMED`. Original five CP-5 predicates and the
no-force-kill predicate remain required.

No trusted external custodian exists in this design. The receipt rule only tests a
narrow local condition: after publication, member/manifest change is detected when receipt
bytes are fixed and an independently pinned receipt digest is available. Coordinated
rewrites are an explicitly undecidable residual; this does not establish custody.

## Approved decisions

### D1 — CP-5 independence

Before release, the harness establishes its own read-only view of the delegated leaf. From
the observer's authenticated-by-topology root-exit record it records `populated=0`, then
reads empty `cgroup.procs` and `cgroup.threads`, before normal removal. After removal it
independently checks that the previously identified leaf is absent from the pinned parent.
The independent source/topology proof is a runtime prerequisite, not something synthetic
records can establish. The exact watchdog `rmdir` rc and `kill_used` remain watchdog
assertions. Any missing access/identity/sample, or late read, is `UNCONFIRMED`.

### D2 — package closure

A complete package contains exactly the required closure (additional metadata is allowed
only if explicitly listed): `main.jsonl`, `witness.jsonl`, `run-summary.json`,
`drain-observation.jsonl`, `inputs.manifest.json`, and `evidence.manifest.json`, plus every
D5 reconstruction input. A missing required member is incomplete, never a pass. The
manifest may exclude its own bytes only when an external receipt binds the exact manifest
bytes. The evidence-generation procedure is included via a fixed digestible reference,
not recursively embedded content.

### D3 — seal, frame, and commitments

Preserve the frozen seal encoding. Fields, in order, are `chain_head`, `line_count`,
`spec_hash`, `disposition`, `run_id`, `digest`. The digest is SHA-256 of the 17-byte prefix
`b"molt-f08-seal-v1\x00"` followed by f1, NUL, f2, NUL, f3, NUL, f4, NUL, f5. The
observer-to-watchdog frame is `hex(digest)||line_count||run_id + "\n"` (`||` denotes byte concatenation).

The final binds raw arm-ack bytes, seal-frame bytes, received digest/count/run_id tuple,
scope identity, and the harness's committed pre-removal observation. Each mutation must
fail a named check: arm-ack byte commitment; tuple-member/frame binding; scope identity
comparison; pre-removal-observation commitment; or
`pre-removal-observation-missing`. A seal-only rewrite of disposition/run_id/spec_hash
must be caught by CP-3 (`final.seal_digest == seal.digest`) and/or predicate 9. Generic
parse rejection is not a substitute for a named observable when the mutation remains
parseable.

### D4 — receipt scope

There is no trusted external custodian. `OFFLINE_TEST_VERIFIED` can cover only detection of
a post-publication package-member/manifest change with fixed receipt bytes and an
independently pinned receipt digest. It does not cover coordinated rewrite, custody, or
calibration. Coordinated rewrite remains undecidable here.

### D5 — deterministic, secret-safe reconstruction manifest

The manifest records source/version/digest for harness, observer, watchdog, reader,
generator, and replay; observer version and digest; fixture; config; ordered effective
argv; arm switches; `P9_SLEEP_MS`; input and expected-output manifests; fence/payload
bytes; candidate revision and start-block digest; and the fixed evidence-generation
procedure reference.

The builder requires the caller to provide any path-to-placeholder mapping needed to
normalize paths across roots; unmapped absolute paths are rejected rather than serialized.
Canonical form is versioned canonical ASCII JSON: sorted object keys and manifest entries,
preserved argv order, decimal integers, compact separators, one final LF. Paths are
relative logical paths or fixed placeholders. Secret-bearing required inputs are rejected
with a named fail-closed error before manifest publication. Unknown environment fields
produce an `ineligible` outcome; both conditions are fail-closed and neither is normalized
or labeled a reproducibility failure. Distinct real paths mapping to the same placeholder
are rejected as a collision.

### D6 — acceptance states and precedence

The highest state is `OFFLINE_TEST_VERIFIED` at most. Resolver precedence is:

1. `fail`: proven integrity/anchor contradiction or mandatory-control breach;
2. `incomplete-observation`: any required item missing or undecidable;
3. `observed-absent` if complete decidable coverage has zero matches;
4. `complete` if complete decidable coverage has one or more matches.

`observed-absent` and `complete` are mutually exclusive and both require complete
decidable coverage. No silent pass is permitted. `ineligible` is a fail-closed eligibility
classification for unknown environment inputs; secret-bearing inputs are explicitly rejected
with a named fail-closed error before publication, not labeled a reproducibility failure.

## Synthetic fixture table

| # | Fixture/action | Expected named observable | Inconclusive condition |
|---|---|---|---|
| 1 | CP-5 synthetic populated/nonempty procs-threads/scope-present/missing/mismatched sample | specific drain subcheck fails, or `UNCONFIRMED`; acceptance remains `UNCONFIRMED` absent runtime-proven source independence | earlier error masks target |
| 2 | Seal-only field mutation plus digest recompute; frame tuple mutation | CP-3 or named tuple check fails | target not triggered / generic parse error |
| 3 | Mutate parseable raw arm-ack bytes | `arm-ack-byte-commitment-mismatch` | mutation breaks parse before commitment check |
| 4 | Mutate one received tuple member (digest/count/run_id) | member-vs-seal/frame binding fails | only generic format check |
| 5 | Mutate scope identity | identity compare fails | format-error reject without identity compare |
| 6 | Mutate then remove harness pre-removal observation | commitment mismatch; `pre-removal-observation-missing` | earlier manifest/parse error masks |
| 7 | Same inputs in two temporary roots | byte-identical canonical manifest | unnormalized temporary path / generation failure |
| 8 | Two distinct real paths map to same placeholder | collision check rejects | paths not distinct / only final digest compared |
| 9 | Secret canary as required input | secret/canary check rejects; no manifest published | canary not in input path / only output scanned |
| 10 | Unknown environment field | allowlist fails closed as `ineligible`, not normalized or called reproducibility failure | field silently dropped / only reproducibility failure |
| 11 | Delete required member, duplicate path, mutate manifest | named missing/duplicate/manifest-mismatch reject | control fails / unrelated parse error only |
| 12 | Reorder writer order / truncate final | named order check or terminal incomplete; never complete | injection missed / earlier error masks |
| 13 | Terminate watchdog/observer; interrupt publication at separate final, seal, and receipt boundaries | respectively `missing-final`, `missing-seal`, `no-receipt`; surviving bytes unchanged (no backfill) | termination/interrupt boundary missed |

## Explicit offline-claim exclusions

The fixture table intentionally does **not** include an argv-reorder fixture or a
toolchain-identity/digest fixture. Therefore both D5 properties are **excluded from the
`OFFLINE_TEST_VERIFIED` claim** in this delivery; this document does not imply fixture
verification of either property. The synthetic tests cover manifest root normalization,
secret rejection, unknown-env rejection, placeholder collision, closure, and named
integrity-state decisions only.

## Verification boundary

The reference module is deliberately small and synthetic. It does not invoke the launcher,
watchdog, observer, cgroup, kernel, network, or any live service. Passing these tests only
shows the tested reference state transitions and canonicalization behavior. Runtime
separation, receipt custody, actual publication atomicity, calibration, and execution
truth remain unverified.
