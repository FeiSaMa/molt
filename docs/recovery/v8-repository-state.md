```yaml
as_of: 2026-12-12
baseline: dae1f6f7ac7336fdf2c66e12c5653a40a64af53f
method: read-only source/doc read; test evidence as stated per row
scope: repository identity, branches, worktrees, open PRs, CI coverage, test baseline, docs inventory, governance gaps at dae1f6f
does_not_own: per-PR delivery classification (v7-delivery-closure.md); contract-by-contract code/doc contradictions (implementation-documentation-audit.md)
```

# v8 Repository State Snapshot

This snapshot describes the repository at `origin/main = dae1f6f7ac7336fdf2c66e12c5653a40a64af53f`. It records what was observed and how; it does not authorize any change. Every number below is reproducible from the cited command family or file.

## Snapshot & method

- Baseline commit: `dae1f6f` ("feat(tui): show provider binding and redact endpoint credentials (#87)"), read from `git rev-parse origin/main`.
- Working copy used for source reads: the audit worktree on branch `docs/v8-recovery-audit`, clean, HEAD equal to `origin/main`. `git status --short` printed nothing.
- Test rows were executed in this worktree on 2026-12-12 with the existing `target/debug/molt-kernel`; logs were written under `/tmp/opencode/` (outside the repository) and are not committed. Rows that were not executed say so.
- GitHub facts (open PRs, checks, reviews) were read through the GitHub MCP API, not inferred from local refs.
- Status vocabulary is the fixed set: IMPLEMENTED / DOCUMENTED / TESTED / INDEPENDENTLY_VERIFIED / DESIGN_ONLY / PARTIAL / UNVERIFIED / BLOCKED / DEFERRED. Evidence tiers are EXECUTED / SOURCE-READ / SELF-REPORTED / NOT-RUN / DIGEST-REPORTED. `INDEPENDENTLY_VERIFIED` requires a non-implementer run with a retained receipt; no row in this snapshot qualifies.

## Repository identity & remote topology

| Fact | Value | Evidence |
| --- | --- | --- |
| Repository | `FeiSaMa/molt` | `git remote -v` |
| Single remote | `origin https://github.com/FeiSaMa/molt.git` (fetch and push) | `git remote -v` |
| Default branch | `origin/HEAD -> origin/main` | `git branch -r` |
| Baseline | `dae1f6f` | `git rev-parse origin/main` |
| Tags | 3: `v1-final`, `v1.2.0rc10`, `v1.2.0rc9` | `git tag` |

`feisama-base` is a **separate repository**, not a second remote of molt: its only remote is `router ssh://feisama@127.0.0.1:2222/~/backup/feisama-base.git` (`git -C /home/feisama/feisama-base remote -v`). There is no git object relationship between the two repositories. The only cross-reference is an external tool path, `scripts/opencode-digest`, described in `docs/research/evidence-receipt-lifecycle-audit.md` (on `origin/feat/f09-receipt-lifecycle`, not on main).

## Branch inventory

- Local branches: 107 (`git branch | wc -l`).
- Remote branches: 87 (`git branch -r | wc -l`), including the symbolic `origin/HEAD`.
- Tags: 3 (`git tag`).
- Recent main history, newest first: `dae1f6f` (#87), `5c33c29` (#86), `52884cc` (#85), `ac4eba4` (#84), `9f19712` (#83), `9e15ef1` (#82).

The five v7 delivery branches are all one commit ahead of `dae1f6f` and are detailed in `docs/recovery/v7-delivery-closure.md`.

## Worktree inventory

- 40 registered worktree entries, of which 3 are marked `prunable` (`git worktree list`; `git worktree list | grep -c prunable`). 37 entries are present on disk.
- Prunable entries point at `/tmp/molt-docs-2026-11-29`, `/tmp/molt-phase-0-m0-20261129`, and `/tmp/opencode/m3-6f67caec/src`; they are administrative residue, not active development roots.
- Primary worktree: `/home/feisama/dev/molt`, branch `feat/adapter-v0`, HEAD `d10a523`, `git status --short` empty.

**Primary-worktree integrity proof.** The primary checkout is clean and unchanged, and its tree is byte-identical to the squash merge of PR #83:

| Check | Command | Result |
| --- | --- | --- |
| Primary HEAD | `git -C /home/feisama/dev/molt rev-parse HEAD` | `d10a523a4a00984e0da5bf48f25f67a81d6566e9` |
| Primary tree | `git -C /home/feisama/dev/molt rev-parse HEAD^{tree}` | `a77523afa1a25a3b0f77dd2e16fc7aecd9307c7f` |
| PR #83 merge tree | `git rev-parse 9f19712^{tree}` | `a77523afa1a25a3b0f77dd2e16fc7aecd9307c7f` |
| Primary commit on main? | `git merge-base --is-ancestor d10a523 origin/main` | exit 1 (not an ancestor) |

`d10a523` is a distinct commit ("fix(adapters): bind write grants to durable namespace") whose tree matches `9f19712` exactly. Its parent `765f7ec` and `d10a523` itself are both outside main's ancestry (`git merge-base --is-ancestor` exits 1 for each). Conclusion: **adapter v0 is on main** as `9f19712`; the primary branch is a parallel history that carries no content main lacks.

## Open PR inventory

Read via `list_pull_requests(state=open)` and per-PR `get_check_runs` / `get_reviews`.

| PR | Branch | Head SHA | Base | Commits ahead | Files changed | Checks | Reviews |
| --- | --- | --- | --- | --- | --- | --- | --- |
| #88 | `feat/f09-receipt-lifecycle` | `8dda241` | `dae1f6f` | 1 | 1 (245 lines) | 6/6 success | 0 |
| #89 | `docs/v7-run-ledger` | `b4ec3ad` | `dae1f6f` | 1 | 1 (110 lines) | 6/6 success | 0 |
| #90 | `feat/f12-runtime-evidence-contract` | `9f2e2b0` | `dae1f6f` | 1 | 1 (286 lines) | 6/6 success | 0 |
| #91 | `feat/f11-f08-plan-integrity` | `870f18b` | `dae1f6f` | 1 | 3 (529 lines) | 6/6 success | 0 |
| #92 | `feat/f10-f07-closure` | `2e98756` | `dae1f6f` | 1 | 4 (229 lines) | 6/6 success | 0 |

- Every PR has exactly six check runs, all `conclusion=success`: `audit`, `secret-scan`, `lint`, `kernel`, `boundary`, `schema`. Name sets are identical across the five.
- `get_reviews` returned `[]` for all five. There are no reviews, no approvals, and no change requests.
- All ten pairwise `git merge-tree --write-tree` combinations returned exit 0, and the five file sets are disjoint (verified by the per-PR diff stats). Merge order is therefore mechanically free.
- Main is protected per the run brief; a direct branch-protection API read is not exposed by the available toolset, so that single line is **SELF-REPORTED**, not independently read here. It is consistent with the observed state (no merges without review; all five PRs remain open).

A green check is not a review. All five PRs are open, unmerged, and unreviewed.

## CI reality

Source: `.github/workflows/ci.yml`. The workflow header states six jobs: `lint / schema / boundary / audit / secret-scan / kernel` (`ci.yml:3`), matching the six check names on each PR.

**Adapter suites are CI-gated, but indirectly.** `tests/test_harness_conformance.py:19-50` hardcodes five suite paths and expected collection counts (`7`, `21`, `7`, `21`, `None`), asserts that no suite reports skips, and subprocess-runs them; `.github/workflows/ci.yml:199-205` runs that wrapper with `MOLT_KERNEL_BIN=target/debug/molt-kernel`. The individual adapter test modules are not named by any workflow step, but they execute through this wrapper.

**Four coverage gaps**, all source-read:

| # | Gap | Evidence |
| --- | --- | --- |
| a | No full-suite job. 19 `tests/test_*.py` modules are named by no workflow. CI runs curated subsets (e.g. `ci.yml:125-135`) plus the harness wrapper. | Set difference between `ls tests/test_*.py` and module names found in `.github/workflows/` is exactly 19 files. |
| b | Plain `pytest -q` fails without `MOLT_KERNEL_BIN`. `tests/test_harness_conformance.py:22` asserts the variable instead of skipping, contradicting `CONTRIBUTING.md:45-48`, which calls `pytest -q` "the ordinary regression entry ... exits 0". | Executed: `env -u MOLT_KERNEL_BIN pytest -q` → exit 1, 1 failed / 734 passed / 325 skipped. |
| c | The strict real-harness entry (`CONTRIBUTING.md:49`) is never used in CI, and the 7 cases in `tests/test_real_harness_pinned_inputs.py` cannot execute on the runner: `ci.yml:215-219` sets only `MOLT_KERNEL_BIN`, installs no `opencode`/`codex`/`bwrap`, and never sets `MOLT_REQUIRE_REAL_HARNESS`. | No harness binary is installed or invoked and `MOLT_REQUIRE_REAL_HARNESS` never appears in `ci.yml`; `opencode` occurs only in the test path `tests/test_opencode_adapter.py` (`ci.yml:210`); the module skips per case when prerequisites are absent (`tests/test_real_harness_pinned_inputs.py:65-66`). On this host, with the kernel binary, the same module passed 7/7. |
| d | The two v7 test files (`tests/test_f08_evidence_integrity.py`, `tests/test_f07_d3_d6_prep.py`) are referenced by no workflow. This is contingent: both files exist only on unmerged branches. | Present on `origin/feat/f11-f08-plan-integrity` and `origin/feat/f10-f07-closure`; absent from main; no workflow reference. |

**The 19 unreferenced modules are mixed and must not be blanket-called gaps.** Classification (source-read of each module's subject):

| Class | Modules |
| --- | --- |
| Retired-v1 residue (15) | `test_v1_compatibility`, `test_redaction_audit`, `test_redaction_production`, `test_genome_hash`, `test_scenario_strictness`, `test_evidence_audit`, `test_calibrate`, `test_demo_command`, `test_gate_cli`, `test_gate_policy`, `test_audit_hardening`, `test_events_per_run`, `test_concurrent_adoption`, `test_propose_cli`, `test_isolation` |
| Live behavior (4) | `test_controlled_versions`, `test_snapshot_tx`, `test_synthetic_versions`, `test_v1_proposal_records` |

Retired-v1 status is set by ADR-0019 (`docs/decisions/0019-retire-v1-compatibility.md`), which retires v1 read/audit/migration entry points. Their non-execution in CI is consistent with that decision; the four live modules are a real, if narrow, coverage gap.

**Do not read this as "CI = full regression."** CI is a set of curated jobs plus an indirect adapter wrapper. It is not the full suite, it does not run the strict real-harness entry, and one documented local command (`pytest -q`) exits non-zero by design of the assertion.

## Test & lint baseline

All rows executed in this worktree on 2026-12-12 unless marked otherwise. Command prefix omitted from the table for width; the prefix was `PYTHONDONTWRITEBYTECODE=1 uv run --python 3.12.13 ...` for Python and plain `cargo ...` for Rust.

| Check | Command | Result | Evidence tier |
| --- | --- | --- | --- |
| Kernel tests | `cargo test -p molt-kernel --features fault-injection` | exit 0; 27 passed across 4 test binaries | EXECUTED |
| Full Python suite | `MOLT_KERNEL_BIN=target/debug/molt-kernel pytest -q` | exit 0; 1060 passed, 0 skipped; 144.17 s | EXECUTED |
| Plain Python suite | `env -u MOLT_KERNEL_BIN pytest -q` | exit 1; 1 failed / 734 passed / 325 skipped; 19.68 s | EXECUTED |
| Adapter suites | `pytest -q adapters/conformance/tests adapters/opencode/tests adapters/codex/tests` with kernel binary | exit 0; 88 passed (32 conformance, 28 OpenCode, 28 Codex), 0 skipped | EXECUTED |
| Real-harness module | `pytest -q -rs tests/test_real_harness_pinned_inputs.py` with kernel binary | exit 0; 7 passed | EXECUTED |
| Ruff | `ruff check .` with `--extra dev` | exit 0; "All checks passed" | EXECUTED |
| Schema validation | `python -m molt.schema validate --all` with `--extra dev` | exit 0; 11 records pass | EXECUTED |
| Rust formatting | `cargo fmt --all -- --check` | exit 0 | EXECUTED |
| Rust clippy | `cargo clippy -p molt-kernel --all-targets --features fault-injection -- -D warnings` | exit 0 (cached build) | EXECUTED |

Notes: the full and plain suites are complementary — 1060 total tests, with 325 skipping and 1 failing when no kernel binary is supplied. Ruff and schema validation were run with the dev extra; without it they are not part of this run (the reported requirement is **SELF-REPORTED**). None of these rows is independent verification of the implementation; they are the implementer-side commands re-run by this audit.

## Documentation inventory

On `dae1f6f`, `docs/` contains six subdirectories and five top-level Markdown files:

| Area | Contents | Count |
| --- | --- | --- |
| `docs/*.md` | `architecture.md` (80 lines), `protocol.md` (214 lines, generated), `roadmap.md` (70 lines), `style.md`, `v3-agent-tui-spec.md` | 5 |
| `docs/operations/` | kernel CLI, external integration, adapters, workspace reader, release checklists, backup/restore, TUI, harness records | 22 |
| `docs/research/` | run contract, adapter contract, transaction state machine, tree lifecycle, known gaps, vectors | 8 |
| `docs/decisions/` | ADR-0002, 0015, 0018, 0019, 0020, 0021–0027 | 12 |
| `docs/roadmap/` | `long-term-architecture.md` only | 1 |
| `docs/releases/` | `1.2.0rc9.md`, `1.2.0rc10.md` | 2 |
| `docs/assets/` | non-Markdown assets | — |

`docs/protocol.md` is generated by `molt/schema.py` (`molt/schema.py:168`) and CI checks for hand-edit drift (`.github/workflows/ci.yml:55-58`). It is not an independent source.

**Absent before this run:** `docs/architecture/` as a directory did not exist (only the file `docs/architecture.md`), and `docs/recovery/` did not exist. The three files in this directory are new in this run; they add no implementation claims.

## Governance gaps

1. **Dead ledger link.** `AGENTS.md:13` and `docs/roadmap/long-term-architecture.md:5,284` route execution status to `docs/execution-todo.md`, described as maintainer-held and not distributed. That file does not exist on main (`ls docs/execution-todo.md` → no such file), so the only authoritative acceptance ledger is off-repository and unverifiable from the checkout.
2. **No committed acceptance record.** No file on main records per-feature acceptance with a reviewer identity and a retained receipt. The open PRs contain status claims (see `docs/recovery/v7-delivery-closure.md`), but no merged acceptance ledger exists.
3. **Stale dated paragraph.** `docs/roadmap/long-term-architecture.md:109` is a 2026-12-06 paragraph saying adapter v0 is "待合并"; `:111` is a 2026-12-07 paragraph recording the merge `9f19712`. The document is append-only history, so `:109` is **STALE but historical**, not a live operational defect. It must not be edited in place; an appended correction is the only compatible fix.

### Historical v7 references vs current state

| Reference | Claim | Current state at `dae1f6f` | Verdict |
| --- | --- | --- | --- |
| `docs/roadmap/long-term-architecture.md:109` | Adapter v0 implemented on `feat/adapter-v0`, awaiting merge | Merged as `9f19712` (#83); primary tree equals `9f19712`'s tree | STALE (historical) |
| `docs/roadmap/long-term-architecture.md:111` | PR #83 merged at `9f19712` | Confirmed in main history | CURRENT |
| `docs/roadmap/long-term-architecture.md:113` | M3 `ready_for_independent_trial`; independent rerun BLOCKED | No later merge changes this; PR #84/#85/#86 are L3/observer records | CURRENT (as recorded) |
| `docs/roadmap.md:8` | Adapter v0 merged; 6/6 required checks | Consistent with observed history and CI job set | CURRENT |
| `docs/roadmap.md:7` | Phase 1 remains DOING | No evidence of a phase-completion review on main | CURRENT |
| `docs/operations/harness-adapters.md:7` | Observed `opencode v2.4.2` | Same file later records v2.4.3 (`:51`) and v2.4.4 (`:155`) | STALE |
| `docs/operations/kernel-cli.md:30` | Argument/precondition errors return 2 | Kernel exits 1 for `InvalidInput` (`crates/molt-kernel/src/main.rs:690-695`) | STALE (see implementation audit) |
| `AGENTS.md:13` | Execution ledger at `docs/execution-todo.md` | File absent | BROKEN LINK |

## What this snapshot does not prove

- It does not prove that any PR is correct, reviewed, or mergeable on policy grounds; it proves only that the mechanical merge is clean and checks are green.
- It does not prove CI equals the full regression suite. Four gaps are listed above; the 19 unreferenced modules are partly intentional.
- It does not prove runtime behavior of the adapters against real harnesses beyond one local run of the 7-case module; no isolated or independent execution was performed.
- It does not prove the kernel's execution authenticity, external side-effect semantics, or tamper-proofness; those are explicitly out of scope per `AGENTS.md:26-29` and `docs/decisions/0015-v2-kernel.md:36`.
- It does not verify cross-platform or packaged-artifact behavior; all runs were local Linux source-checkout runs.
- It does not re-verify the status claims inside the five open PRs. Those are classified in `docs/recovery/v7-delivery-closure.md`.
- It does not prove main's protection rule from the API; that line is SELF-REPORTED and only consistent with observed state.
