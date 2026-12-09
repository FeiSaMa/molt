# V7 Run Ledger

**Timestamp:** 2026-12-09  
**Record type:** Append-only run ledger

This file records the verified V7 run facts and authorization boundaries provided for this run. Entries are append-only; subsequent run updates should be added without rewriting this record.

## Baseline and worktrees

- `origin/main` start SHA: `dae1f6f7ac7336fdf2c66e12c5653a40a64af53f` (unchanged at start).
- Primary worktree: branch `feat/adapter-v0` at `d10a523` (untouched).
- V7 feature branches and bases:
  - `feat/f09-receipt-lifecycle` off `dae1f6f`.
  - `feat/f10-f07-closure` off `dae1f6f`.
  - `feat/f11-f08-plan-integrity` off `dae1f6f`.
  - `feat/f12-runtime-evidence-contract` off `dae1f6f`.
  - feisama-base `feat/digest-receipt-lifecycle` off `3adf9cb`.
- Unchanged from V6: F07 `feat/codex-wire-admission` at `64ca182`; F08 `feat/m3-offline-receiver` at `bcd62bd`; F02 `feat/opencode-local-llama` at `4121fee`.

## Evidence references

- F07 raw evidence: `~/.local/state/molt/work/f07-b2-probe.1ygxnX/`; `INDEX.sha256` verifies 12/12.
- Two unsealed verify directories: `~/.local/state/molt/work/f07-b2-verify.ImGHfn/out` and `~/.local/state/molt/work/f07-b2-verify.ImGHfn/out-run1`.

## Feature records

### F09 — Receipt lifecycle

- Current defect E1–E8: each is `PARTIAL` / `NOT`.
- Approved v3 contract:
  - `CONTENT_V1` = git object format + root commit ID + relative paths + scoped content; excludes absolute root and `HEAD`.
  - `LEGACY_HEAD_V1` remains the legacy form.
  - `dispatch_history` is an append-only snapshot.
  - Commit provenance is optional and unverified.
  - Acceptance is idempotent; recovery is status-first.
  - `--kind` is explicit.
  - Schema progression: v2 → v3 → v4.
- Implementation in feisama-base `opencode-digest`: 25 tests pass; `--mode` normalized; `--evidence` legacy behavior restored; `--content` uses `CONTENT_V1`; unborn `HEAD` is supported.
- Status: **PASS (doc + code)**.

### F10 — F07 closure / blockers and authorization

- B1/B3: `REQUIRED_FOR_F03_LIVE`.
- B4/D6/P6/P8: `REQUIRED_FOR_STAGE_B`.
- D3/P5b/P5c: `RESIDUAL_RISK`.
- P3/P4a/P4b: `DEFERRED`.
- C4 is unverified; Stage B acceptance ceiling is `PARTIAL` / `BLOCKED-by-design`.
- No full C1–C8 `PASS` offline; no privileged test performed.
- Status: **PASS (docs + prep); Stage B PARTIAL / BLOCKED-by-design**.

### F11 — F08 plan integrity

- CP-5 ②③④: watchdog self-report.
- D1: harness second-party read only if runtime separation is proven; otherwise `UNCONFIRMED`.
- D2: seal closure.
- D3: commitments.
- D4: receipt, Option B; no custodian; coordinated rewrite undecidable.
- D5: secret-safe manifest.
- D6: offline-only.
- 17 tests pass. F08 is `NOT_RUN` / `NOT_CALIBRATED`.
- Planned resource budget: 620-line allocation (estimate).
- Status: **PASS (OFFLINE_TEST_VERIFIED at most); NOT_CALIBRATED**.

### F12 — Runtime evidence contract

- Contract v2:
  - D1: run-spec anchor.
  - D2: identity + release linearization.
  - D3: lifetime.
  - D4: failure independence (scoped).
  - D5: manifest.
  - D6: completion.
- 286-line document; `NOT_RUN`.
- Status: **PASS (design); NOT_RUN**.

## Dependency graph

- F09: audit → invariant → critic → implementation → verify.
- F10: reconciliation → classification → D3/D6 prep → Stage B plan → critic.
- F11: CP-5/seal/harness design → offline tests → critic.
- F12: contract → critic.

## Authorization inventory

The following authorization/evidence is absent:

- F08 calibration: **ABSENT**.
- F03 Leg A/B/formal: **ABSENT**.
- Real model/provider traffic: **ABSENT**.
- Root/privileged instrumentation: **ABSENT**.
- F02 incumbent changes: **ABSENT**.

## Operations not performed

- No F08 calibration.
- No live launcher.
- No F03 execution.
- No privileged/eBPF/perf/audit activity.
- No production isolation change.
- No primary-worktree edits.
- No merge to `main`.

## V7 status summary

| Feature | Recorded status | Boundary |
| --- | --- | --- |
| F09 | PASS | Documentation + code; 25 tests pass. |
| F10 | PASS | Documentation + prep only; Stage B remains PARTIAL / BLOCKED-by-design. |
| F11 | PASS | At most OFFLINE_TEST_VERIFIED; NOT_CALIBRATED. |
| F12 | PASS | Design only; NOT_RUN. |
