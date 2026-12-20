# V7 Run Ledger

**Timestamp:** 2026-12-09  
**Record type:** Append-only run ledger

This file records the verified V7 run facts and authorization boundaries provided for this run. Entries are append-only; subsequent run updates should be added without rewriting this record.

**Erratum (2026-12-18):** Status labels and verification provenance in this record are corrected in the `Erratum — 2026-12-18` section at the end of this file; original entries are preserved unchanged per the append-only convention.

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

## Erratum — 2026-12-18

This section corrects the status labels and verification provenance of the 2026-12-09 record above. Per the append-only convention, the original entries and summary table are preserved unchanged; readers must treat the corrected tables below as authoritative where they differ. Corrections address review findings B1–B3 and N1–N2 on PR #89.

Fresh verification recorded here was performed by the build executor on 2026-12-18 (not an independent Verify). Logs are stored outside the repository at `/home/feisama/.local/state/molt/work/2026-12-18-v7-fix-89/logs/`; each log's SHA-256 is listed below. Commands were run with `PYTHONDONTWRITEBYTECODE=1` and Python 3.12.13 via `uv`.

### Pinned references

| Reference | Commit | Notes |
| --- | --- | --- |
| PR #89 branch `docs/v7-run-ledger` | `b4ec3addfc17752304bcda985675119a8f58fddc` (2026-12-09) | Original 110-line ledger commit; this erratum is uncommitted on top. |
| `origin/feat/f09-receipt-lifecycle` | `8dda241575fdf36da508fe2b911db089883fb54e` | Merge base with main start `dae1f6f7ac7336fdf2c66e12c5653a40a64af53f`. |
| `origin/feat/f10-f07-closure` | `2e98756e33d0e235195b29908bc7c10e3679a8e2` | Merge base with main start `dae1f6f7...`. |
| `origin/feat/f11-f08-plan-integrity` | `870f18bb2cc6e7cae9e0b48ffef7386192673604` | Merge base with main start `dae1f6f7...`. |
| `origin/feat/f12-runtime-evidence-contract` | `9f2e2b096a5da3da5c4a53e9ce705b26df7adb96` | Merge base with main start `dae1f6f7...`. |
| feisama-base `feat/digest-receipt-lifecycle` | `52214912311bc62cd37dc32b255ccd4ef6c39fdd` | Parent/base `3adf9cbbe5fa83dd17f30cb5e7aaf84635fb6e43`; merge-base with feisama-base `master` is `3adf9cb`; `merge-base --is-ancestor 5221491 master` exits 1, i.e. **unmerged**. |
| feisama-base `scripts/opencode-digest` @ `5221491` | blob `942477c31fd99b6ad1de2074a7005c87b68ca6fb` (433 lines) | External implementation inspected for F09; not merged into `master`. |
| feisama-base `scripts/tests/opencode-digest.py` @ `5221491` | blob `8bfa3ca884d1b1f58d3cb45c6c257ea438794075` | 25 `def test_` functions. |
| F09 doc `evidence-receipt-lifecycle-audit.md` @ `8dda241` | blob `9333bdc8bb6828cd85c70501e17026f6b85e9713` | 245 lines. |
| F10 doc `f07-stage-b-plan.md` @ `2e98756` | blob `3f440814200a6afda3374e3bc13d5d7b22d5ef6a` | Acceptance ceiling `PARTIAL / BLOCKED-by-design` (:7, :21). |
| F11 test `tests/test_f08_evidence_integrity.py` @ `870f18b` | blob `4efb28b1c456ff3f82df04116b2adf4edf6aeba4` | 17 `def test_` functions; `tests/f08_integrity_reference.py` blob `0901b3223e8fd157ec1ce628c9b8148c3b899b98`. |
| F12 doc `runtime-evidence-contract-v2.md` @ `9f2e2b0` | blob `b9d2e922dcc4de5bd6fbf78a77dd96993d4044b8` | 286 lines; status `NOT_RUN` (:3, :8, :278). |

### Corrected status (B1, B3)

Bare `PASS` is withdrawn as a primary status for all four features. Status is split into deliverable, run-verification, and acceptance columns. `OFFLINE_TEST_VERIFIED` refers only to offline tests on the pinned snapshot and is not acceptance.

| Feature | Deliverable status | Run verification status | Acceptance status |
| --- | --- | --- | --- |
| F09 | `DOC_DELIVERED` (this repo, 245-line doc @ `8dda241`) + `EXTERNAL_CODE_UNMERGED` (feisama-base@`5221491`, 433-line implementation; not merged into `master`) | `OFFLINE_TEST_VERIFIED` on the exported `5221491` snapshot only (25 tests, exit 0 on 2026-12-18); original 2026-12-09 run log was not recorded and is unrecoverable | `NOT_ACCEPTED` / `NOT_INDEPENDENTLY_VERIFIED` — no independent Verify/acceptance record in this repo; cross-repo code unmerged |
| F10 | `DOCS_PREP_DELIVERED` @ `2e98756` (`f07-b2-evidence-reconciliation.md`, `f07-d3-d6-test-design.md`, `f07-stage-b-plan.md`, `tests/test_f07_d3_d6_prep.py`) | `Stage B PARTIAL / BLOCKED-by-design` (ceiling per `f07-stage-b-plan.md`:7,21); C4 unverified; no full C1–C8 `PASS` offline; no privileged test performed. Source run states (`f07-b2-evidence-reconciliation.md`:40–41): P3/P4a/P4b/P5b/P5c/P6/P8 `NOT RUN` (no verdict); D3/D6 `INCONCLUSIVE`; B1/B3/B4 open; C4 unverified | `NOT_ACCEPTED` — acceptance ceiling is `PARTIAL / BLOCKED-by-design`; no acceptance record |
| F11 | `DESIGN_AND_OFFLINE_TESTS_DELIVERED` @ `870f18b` (`f08-plan-integrity-design.md`, 138 lines; `tests/test_f08_evidence_integrity.py`; `tests/f08_integrity_reference.py`) | `OFFLINE_TEST_VERIFIED` (offline tests only: 17 passed, exit 0 on 2026-12-18); F08 remains `NOT_RUN` / `NOT_CALIBRATED` (`f08-plan-integrity-design.md`:3); original run log was not recorded and is unrecoverable | `NOT_ACCEPTED` / `NOT_CALIBRATED` — no calibration or independent acceptance |
| F12 | `DESIGN_DELIVERED` @ `9f2e2b0` (`runtime-evidence-contract-v2.md`, 286 lines) | `NOT_RUN` (`runtime-evidence-contract-v2.md`:3,8,278); no runtime execution or integration claimed | `NOT_ACCEPTED` — design contract only |

`PASS` may still appear inside quoted source-evidence verdicts (for example, individual F07 probe sub-cases such as `p1-netns PASS`), but those are sub-case probe results, not feature-level acceptance.

### Verification provenance (B2)

The original 2026-12-09 ledger recorded verification claims without commands, cwd, environment, exit codes, log paths, or log hashes. Those historical run logs are **not recorded / unrecoverable** and are not reconstructed here. The 2026-12-18 re-verification below pins commits and stores commands/results in the evidence directory. All commands below exited 0 unless stated otherwise.

| Claim | Pinned source | Reproducible command (cwd) | Recorded result / exit code | Log and SHA-256 |
| --- | --- | --- | --- | --- |
| Branch heads | 4 molts branches above | `git for-each-ref --format='%(refname:short) %(objectname)' refs/remotes/origin/feat/f09-receipt-lifecycle refs/remotes/origin/feat/f10-f07-closure refs/remotes/origin/feat/f11-f08-plan-integrity refs/remotes/origin/feat/f12-runtime-evidence-contract` (molt repo root) | Four head SHAs match table above; exit 0 | `branch-heads.log` — `010d445192b18bddca47733e71f26b4fd7fe57664e76125b8e3d3abeffa1aa82` |
| Branch bases | `dae1f6f7...` | `for b in f09-receipt-lifecycle f10-f07-closure f11-f08-plan-integrity f12-runtime-evidence-contract; do git merge-base origin/feat/$b dae1f6f7ac7336fdf2c66e12c5653a40a64af53f; done` | All four = `dae1f6f7...`; exit 0 | `merge-bases.log` — `b1d2e6845fb565dc056882f613bb9a7478559f3e7e6f83a415b372274ef593d9` |
| feisama-base F09 code ref | `5221491` | `git -C /home/feisama/feisama-base show -s --format='%H %ci %s' 5221491`; `... show -s ... 3adf9cb`; `... rev-parse 5221491^`; `... merge-base --is-ancestor 5221491 master` | `5221491...` 2026-12-09 23:15:39 +0800; parent/merge-base `3adf9cb...`; `merge-base --is-ancestor 5221491 master` exits 1 (unmerged) | `feisama-base-head.log` — `9f3025adc9e9425b02d9b83d18ad3a618819e035da685fd74cad5014d9305f93`; `feisama-base-base.log` — `455b52cea3f9543c27e1749c867f5d75ab7b916f135fcd7373d64737777f0f9c`; `feisama-base-branch.log` — `d8363f47096206c2ffab8574467a71f271fb794d995412d7b27209e747fc37b5`; `feisama-merged.log` — `4539af3eaec570703e054737b95c114280a9a9d8b724baa9e1d0a6c31084bbe9` |
| F07 raw evidence 12/12 | `/home/feisama/.local/state/molt/work/f07-b2-probe.1ygxnX/INDEX.sha256` (sha256 `e7179eb2a20149039fcbe0c199b152a0d0c929ab8f928f4951d80d0b026dc5ec`) | `cd /home/feisama/.local/state/molt/work/f07-b2-probe.1ygxnX && sha256sum -c INDEX.sha256` | 12/12 `OK`; exit 0; original 2026-12-09 check log was not recorded | `f07-index-check.log` — `40525e6f96a121bd8aea29a75619076d41346ffc01d8f4ab8df736c81dfb2ac6` |
| Unsealed verify directories exist | `f07-b2-verify.ImGHfn/{out,out-run1}` | `test -d .../f07-b2-verify.ImGHfn/out && test -d .../f07-b2-verify.ImGHfn/out-run1 && echo both-exist` | `both-exist`; exit 0 (unsealed provenance, not independent Verify) | `verify-dirs.log` — `cc32b1f499f25d77fdcf500a3ccea65c24e82c7bf4fd9fe4cb822575d287db9f` |
| F09: 25 tests | feisama-base@`5221491` `scripts/tests/opencode-digest.py` blob `8bfa3ca8...` | Count: `git -C /home/feisama/feisama-base show 5221491:scripts/tests/opencode-digest.py \| grep -c 'def test_'`. Run on isolated export at `/tmp/opencode/v7-fix-89-f09`: `PYTHONDONTWRITEBYTECODE=1 uv run --project /home/feisama/dev/molt-wt/v7-ledger --python 3.12.13 python scripts/tests/opencode-digest.py` | Count = 25, exit 0; run `Ran 25 tests in 9.465s` / `OK`, exit 0 | `f09-25-count.log` — `64aeb9975f234becd55bb4635e6e2f2da7a6b7bf0a896f0c07763bdfbfb31420`; `f09-tests.log` — `a65b2b122483f56e4f734779be6cf258c8f4b9a8f75b10969f667c5dcb7bd536` |
| F11: 17 tests | `origin/feat/f11-f08-plan-integrity@870f18b` `tests/test_f08_evidence_integrity.py` blob `4efb28b1...` | Count: `git show origin/feat/f11-f08-plan-integrity:tests/test_f08_evidence_integrity.py \| grep -c 'def test_'`. Run on exported tree `/tmp/opencode/v7-fix-89-f11` (`git archive origin/feat/f11-f08-plan-integrity tests/`): `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/tmp/opencode/v7-fix-89-f11/tests uv run --offline --extra dev --python 3.12.13 pytest -q /tmp/opencode/v7-fix-89-f11/tests/test_f08_evidence_integrity.py` | Count = 17, exit 0; pytest `17 passed in 0.07s`, exit 0 | `f11-17-count.log` — `54183f4323f377b737433a1e98229ead0fdc686f93bab057ecb612daa94002b5`; `f11-pytest.log` — `2f5130e50e7550592580de57432b1e4354d24a6860d5a4d7cc6d617c729a7783` |
| F12: 286-line document | `origin/feat/f12-runtime-evidence-contract@9f2e2b0` `docs/research/runtime-evidence-contract-v2.md` blob `b9d2e922...` | `git show origin/feat/f12-runtime-evidence-contract:docs/research/runtime-evidence-contract-v2.md \| wc -l` | 286, exit 0 | `f12-286-lines.log` — `e3c4d0e6e3f02b4ba24cc9f2967c418d3dea383cf4b68afb1463d49661fde65a` |
| F10/F11 "620-line allocation" | `origin/feat/f10-f07-closure@2e98756` `docs/research/f07-stage-b-plan.md`:98 | `git grep -n '620' origin/feat/f10-f07-closure -- docs/research/f07-stage-b-plan.md` | `620 行是显式估算，不是已验证上限` (unit.py 170, witness.py 140, edge.py 90, tests 220). This is an explicit **estimate**, not a verified ceiling, and belongs to the F10 Stage B plan rather than F11; the original placement under F11 is corrected here by attribution. | `source-doc-refs.log` — `af5005412f759963d4841781958d3b2cb28113cf4e7cb1eb1d6afaa9d761ab4b` |

Notes on reproducibility: the F09/F11 test runs executed exported copies under `/tmp/opencode/` created by `git show` / `git archive`; no working tree of feisama-base and no tracked file in either repository was modified. The F11 pytest invocation installed the repo's `dev` extra into the ignored `.venv` using `--offline`. These are build-executor re-verifications, not independent acceptance. The F09 behavior claims in the original record (`--mode` normalized, `--evidence` legacy behavior, `--content` using `CONTENT_V1`, unborn `HEAD` support) are anchored to feisama-base@`5221491` and its 25 offline tests; they are not independently verified.

### F10 classification provenance (N1)

The classification tags in the original F10 entry record **disposition categories only**; they are not execution or acceptance verdicts. They come from the blocker classification table in `origin/feat/f10-f07-closure:docs/research/f07-stage-b-plan.md`:29–40:

- B1, B3: `REQUIRED_FOR_F03_LIVE` (:31–32).
- B4, D6, P6, P8: `REQUIRED_FOR_STAGE_B` (:33, :35, :39, :40).
- D3, P5b, P5c: `RESIDUAL_RISK` (:34, :38).
- P3, P4a, P4b: `DEFERRED` (:36–37).

Execution status is recorded separately in `origin/feat/f10-f07-closure:docs/research/f07-b2-evidence-reconciliation.md`:40–41: P3/P4a/P4b/P5b/P5c/P6/P8 are `NOT RUN` (no verdict); D3/D6 are `INCONCLUSIVE`; B1/B3/B4 are open; C4 is unverified. The Stage B acceptance ceiling `PARTIAL / BLOCKED-by-design` is from `f07-stage-b-plan.md`:7, :21, :81. Run status must be read from those source lines; the classification column does not upgrade it to `PASS`.

### Append-only and baseline note (N2)

The original record is a historical snapshot dated 2026-12-09 with `origin/main` start SHA `dae1f6f7...`. At the 2026-12-18 review baseline `origin/main` had advanced to `ece5f32` (including #93/#94); that drift does not invalidate the historical snapshot. Future updates to this ledger must be appended as new dated entries or errata without rewriting existing entries; this erratum follows that convention.

### Addendum — 2026-12-20（V8R-08 更正注记）

- **F09**：实现代码属于跨仓库 `feisama-base@5221491`（`scripts/opencode-digest`，未并入该仓库 `master`）；molt 仓库只交付审计与文档，不包含 F09 的可执行实现，也不能据本记录把 F09 代码视为本仓库交付。参见 [v7 delivery closure](../recovery/v7-delivery-closure.md) 的 F09 cross-repo analysis。
- **F10**：原记录中的“PASS”仅指 docs-only prep（文档准备工作）完成，不是实现或运行验收通过；Stage B 仍为 PARTIAL / BLOCKED-by-design。参见同一 closure 分析的 F10 / F07 节。
- 原 2026-12-09 记录与 2026-12-18 erratum 原文保持不变；本注记只补充上述两项的归属与证据。
