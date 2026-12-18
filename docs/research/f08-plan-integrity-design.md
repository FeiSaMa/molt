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

The offline CP-5 reference requires explicit, typed evidence fields and is fail-closed on
absence or type error: `identity_match` must be boolean `True`; `populated` must be an
integer strictly equal to `0`; `procs` and `threads` must be present and empty strings;
`scope_present` must be boolean `False`; `late_read` must be present and boolean `False`
(a truthy or missing late-read signal is `CP-5-UNCONFIRMED-late-read` or
`CP-5-UNCONFIRMED-sample`). Any absent field or wrong type yields a named `UNCONFIRMED`
result, never a favorable default. Source separation is also an independent prerequisite:
without `independent_source_attested is True` the result is
`CP-5-UNCONFIRMED-source-separation`.

### D2 — package closure

A complete package contains exactly the required closure (additional metadata is allowed
only if explicitly listed): `main.jsonl`, `witness.jsonl`, `run-summary.json`,
`drain-observation.jsonl`, `inputs.manifest.json`, and `evidence.manifest.json`, plus every
D5 reconstruction input. A missing required member is incomplete, never a pass. The
manifest may exclude its own bytes only when an external receipt binds the exact manifest
bytes. The evidence-generation procedure is included via a fixed digestible reference,
not recursively embedded content.

The offline closure reference validates the member set and manifest declarations as an
exact match: every package member must be listed in the manifest (explicit additional
metadata is allowed only when it is listed with path and matching digest), every manifest
path must exist in the package, and required closure members (plus caller-supplied
`d5_inputs`) must appear in both. Duplicate manifest paths and malformed manifest entries
are named rejections (`evidence-manifest-duplicate-path`, `evidence-manifest-malformed`);
missing declarations/members are `evidence-package-member-missing` or
`evidence-manifest-mismatch`; unlisted package members are
`evidence-package-member-unlisted`. If the manifest omits `evidence.manifest.json` itself,
closure accepts the self-exclusion only when exact manifest bytes are supplied together
with a receipt whose `manifest_digest` equals SHA-256 of those bytes and whose receipt
bytes match an independently pinned SHA-256 digest; otherwise it rejects with
`manifest-self-exclusion-unbound` or `receipt-package-mismatch`.

### D3 — seal, frame, and commitments

Preserve the frozen seal encoding. Fields, in order, are `chain_head`, `line_count`,
`spec_hash`, `disposition`, `run_id`, `digest`. The digest is SHA-256 of the 17-byte prefix
`b"molt-f08-seal-v1\x00"` followed by f1, NUL, f2, NUL, f3, NUL, f4, NUL, f5. The
observer-to-watchdog frame is `hex(digest)||line_count||run_id + "\n"` (`||` denotes byte concatenation).

To make the concatenated frame uniquely decodable, the frame grammar is fixed: `digest` is
64 lowercase hexadecimal characters; `line_count` is canonical decimal with no leading
zeros (`0` or `[1-9][0-9]*`); `run_id` is ASCII matching `[A-Za-z][A-Za-z0-9._-]*` (it must
start with a letter, so the decimal count has a unique maximal digit run); and the frame
ends with exactly one LF with no trailing bytes. A parser must reject missing LF, leading
zeros, uppercase/non-hex digests, trailing garbage, non-ASCII bytes, and digit-leading
run_ids as `seal-frame-format-invalid`; it decodes from the received bytes, verifies that
re-encoding equals the input bytes, then compares the decoded tuple with the expected seal
tuple (`seal-frame-tuple-binding-mismatch` on disagreement). Ambiguous splits are not
accepted under the old concatenation assumption.

The final binds raw arm-ack bytes, seal-frame bytes, received digest/count/run_id tuple,
scope identity, and the harness's committed pre-removal observation. Each mutation must
fail a named check: arm-ack byte commitment; tuple-member/frame binding; scope identity
comparison; pre-removal-observation commitment; or
`pre-removal-observation-missing`. A seal-only rewrite of disposition/run_id/spec_hash
must be caught by CP-3 (`final.seal_digest == seal.digest`), including when the attacker
recomputes the seal record's stored `digest`: the reference compares the externally
committed final digest against both the recomputed field digest and the stored seal
digest (`CP-3-seal-digest-mismatch` / `CP-3-seal-digest-invalid`). Predicate 9 and the
original runtime CP check implementations are not modeled by the offline reference. Generic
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

The offline reference implements these fail-closed checks explicitly. Secret-prefixed
inputs raise `secret-input-rejected`. Environment objects are validated against an explicit
synthetic allowlist — `os` in `{linux}`, `arch` in `{x86_64, aarch64}`, `locale` in
`{C, C.UTF-8}`, `timezone` in `{UTC}`, `python` in `{3.12.13}` — and any unknown key,
unknown value, or non-string/malformed environment raises `ineligible-unknown-env`
(classification `ineligible`, not a reproducibility failure). This allowlist is an offline
reference artifact, not an environment calibration claim. Before normalization the entire
caller placeholder mapping is validated: keys must be absolute normalized resolved paths,
values must be relative logical placeholders without NUL or `..` traversal, and two
distinct real paths mapping to the same placeholder raise `placeholder-collision` even if
only one path is referenced by the input value. Invalid mapping forms raise
`placeholder-mapping-invalid`, `placeholder-path-not-absolute`, or
`placeholder-path-not-normalized`.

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
| 1 | CP-5 complete synthetic sample; absent field, wrong type, identity mismatch, nonzero populated, nonempty procs/threads, scope still present, late read, missing source attestation | `CP-5-confirmed` only for the complete sample; otherwise named `CP-5-UNCONFIRMED-*` / `CP-5-*` rejection | any absent/wrong-typed field defaults favorable |
| 2 | Seal field mutation, including recomputed stored digest; corrupted stored/final digest; frame tuple mutation; missing LF, leading zero, trailing garbage, non-ASCII, digit-leading run_id, ambiguous split | `CP-3-seal-digest-mismatch`/`CP-3-seal-digest-invalid`; `seal-frame-format-invalid`; `seal-frame-tuple-binding-mismatch` | recompute bypasses CP-3 / generic parse error only |
| 3 | Mutate parseable raw arm-ack bytes | `arm-ack-byte-commitment-mismatch` | mutation breaks parse before commitment check |
| 4 | Mutate one received tuple member (digest/count/run_id) | member-vs-seal/frame binding fails (`seal-frame-tuple-binding-mismatch`) | only generic format check |
| 5 | Mutate scope identity | `scope-identity-mismatch` | format-error reject without identity compare |
| 6 | Mutate then remove harness pre-removal observation | commitment mismatch; `pre-removal-observation-missing` | earlier manifest/parse error masks |
| 7 | Same inputs in two temporary roots | byte-identical canonical manifest | unnormalized temporary path / generation failure |
| 8 | Two distinct real paths map to same placeholder (both referenced or only one referenced); invalid placeholder mapping/path forms | `placeholder-collision` / `placeholder-*` rejects | collision checked only when both paths referenced |
| 9 | Secret canary as required input | `secret-input-rejected`; no manifest published | canary not in input path / only output scanned |
| 10 | Real unknown environment key/value (no sentinel) versus allowlisted environment | `ineligible-unknown-env` (classification `ineligible`); allowlisted environment canonicalizes | unknown silently dropped/normalized / only reproducibility failure |
| 11 | Delete required member, add unlisted member, duplicate path, mutate manifest digest, malformed manifest, omit required manifest declaration, omit D5 reconstruction input, manifest self-exclusion with/without bound receipt | named missing/unlisted/duplicate/mismatch/malformed rejections; `manifest-self-exclusion-unbound`; `complete` only with matching pinned receipt | subset check / self-exclusion accepted without receipt |
| 12 | Reorder writer order / truncate final record; outcome precedence with fail/incomplete/matches | named order check or `incomplete`/`bytes-only`/`integrity-failure`; `fail` precedes `incomplete-observation` precedes `observed-absent`/`complete` | reorder ignored / earlier error masks / fail masked |
| 13 | Publication-boundary classification for missing final, seal, and receipt; no-backfill copy check for returned surviving members | `missing-final`, `missing-seal`, `no-receipt`; returned mapping equals input copy and caller mapping unchanged | classification-only helper not mistaken for real publication/write boundary |

## Explicit offline-claim exclusions

The fixture table and tests are synthetic reference-state checks only. The following are
**excluded from any `OFFLINE_TEST_VERIFIED` claim** in this delivery and are not implemented
or verified by these tests:

- argv-reorder and toolchain-identity/digest fixtures (D5 properties not modeled here);
- runtime source/identity/topology separation, launcher trust, actual cgroup reads,
  `rmdir`/`kill_used`, watchdog/observer termination processes, and any live service;
- real publication atomicity, write protection, durability, rollback, or interruption
  semantics: fixture 13 only models the pure classification helper and that its returned
  member mapping is a no-backfill copy of the input;
- the original runtime CP-1..CP-5 predicates beyond the synthetic CP-5 sample checks,
  predicate 9, and the no-force-kill predicate;
- receipt custody, coordinated rewrite detection beyond the local pinned-receipt case, and
  environment calibration (the allowlist is a synthetic reference allowlist);
- kernel/schema/protocol behavior, Rust service, or any execution-authenticity claim.

What the tests do cover: CP-5 synthetic complete/absent/wrong-type/late-read handling;
seal digest and frame-grammar/tuple binding including collision/missing-LF rejection;
arm-ack and pre-removal commitments; scope identity compare; manifest root normalization,
secret rejection, unknown-environment allowlist rejection, full-mapping placeholder
collision/path validation, closure exact membership/self-exclusion receipt rule, writer
order/partial tail, publication classification/no-backfill copy, and named integrity-state
decisions.

## Verification boundary

The reference module is deliberately small and synthetic. It does not invoke the launcher,
watchdog, observer, cgroup, kernel, network, or any live service. Passing these tests only
shows the tested reference state transitions and canonicalization behavior. Runtime
separation, receipt custody, actual publication atomicity, calibration, and execution
truth remain unverified. F08 remains `NOT_RUN` / `NOT_CALIBRATED`.
