```yaml
as_of: 2026-12-12
baseline: dae1f6f7ac7336fdf2c66e12c5653a40a64af53f
method: read-only source/doc read; test evidence as stated per row
scope: delivery classification of the five open v7 PRs and the cross-repo F09 implementation
does_not_own: repository/branch/worktree/CI inventory (v8-repository-state.md); contract-vs-code contradiction register (implementation-documentation-audit.md)
```

# v7 Delivery Closure

This document classifies the five open v7 pull requests against main at `dae1f6f`. It does not merge, push, approve, or request changes. All GitHub facts were read through the GitHub MCP API; all git mechanics were executed locally on 2026-12-12.

## Scope & sources

| Source | Use |
| --- | --- |
| `git rev-list --count origin/main..origin/<branch>` and `git diff --stat origin/main...origin/<branch>` | commit count, file lists, line counts |
| `git merge-tree --write-tree <a> <b>` for all ten pairs | mechanical merge cleanliness |
| GitHub `list_pull_requests`, `pull_request_read(get_reviews)`, `pull_request_read(get_check_runs)` | open state, reviews, checks |
| PR bodies (`#88`–`#92`) | self-reported test counts and status claims |
| `origin/<branch>:<path>` content | document/status review |
| `/home/feisama/feisama-base` at `5221491` | F09 implementation half, cross-repository |

Evidence tiers used here: EXECUTED for git/API reads performed in this run, SOURCE-READ for document inspection, SELF-REPORTED for PR-body claims about tests that were not re-run. No row is INDEPENDENTLY_VERIFIED: no non-implementer receipt exists.

## Dependency graph

All five branches are **independent children of `dae1f6f`**:

| Branch | Parent | Commits ahead | Merge base |
| --- | --- | --- | --- |
| `feat/f09-receipt-lifecycle` (`8dda241`) | `dae1f6f` | 1 | `dae1f6f` |
| `docs/v7-run-ledger` (`b4ec3ad`) | `dae1f6f` | 1 | `dae1f6f` |
| `feat/f12-runtime-evidence-contract` (`9f2e2b0`) | `dae1f6f` | 1 | `dae1f6f` |
| `feat/f11-f08-plan-integrity` (`870f18b`) | `dae1f6f` | 1 | `dae1f6f` |
| `feat/f10-f07-closure` (`2e98756`) | `dae1f6f` | 1 | `dae1f6f` |

- **No inter-PR dependency:** each branch is a direct child of main, and no branch contains another branch's commit.
- **No file overlap:** the union of changed paths is disjoint. `#88` → `docs/research/evidence-receipt-lifecycle-audit.md`; `#89` → `docs/research/v7-run-ledger.md`; `#90` → `docs/research/runtime-evidence-contract-v2.md`; `#91` → `docs/research/f08-plan-integrity-design.md`, `tests/f08_integrity_reference.py`, `tests/test_f08_evidence_integrity.py`; `#92` → `docs/research/f07-b2-evidence-reconciliation.md`, `docs/research/f07-d3-d6-test-design.md`, `docs/research/f07-stage-b-plan.md`, `tests/test_f07_d3_d6_prep.py`.
- **Mechanical merge order is free:** all ten pairwise `git merge-tree --write-tree` calls exited 0 with a tree id, i.e. no conflicts, including the pair `#91 + #92`.
- **Semantic order is not entirely free:** `#90` cites documents that are not reachable from main (see below). Merging `#90` before those documents exist leaves its normative references dangling; merging it after would require a different PR set, since neither source branch has an open PR. The five PRs themselves remain order-independent.

## Per-PR table

| # | Branch | SHA | Files (lines) | Type | Checks | Reviews | Classification |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 88 | `feat/f09-receipt-lifecycle` | `8dda241` | `docs/research/evidence-receipt-lifecycle-audit.md` (245) | audit + design doc | 6/6 success | 0 | READY_FOR_REVIEW; NOT READY_TO_MERGE |
| 89 | `docs/v7-run-ledger` | `b4ec3ad` | `docs/research/v7-run-ledger.md` (110) | run ledger doc | 6/6 success | 0 | READY_FOR_REVIEW; NOT READY_TO_MERGE |
| 90 | `feat/f12-runtime-evidence-contract` | `9f2e2b0` | `docs/research/runtime-evidence-contract-v2.md` (286) | contract doc | 6/6 success | 0 | READY_FOR_REVIEW; NOT READY_TO_MERGE |
| 91 | `feat/f11-f08-plan-integrity` | `870f18b` | design doc 138; `tests/f08_integrity_reference.py` 185; `tests/test_f08_evidence_integrity.py` 206 | design + offline tests | 6/6 success | 0 | READY_FOR_REVIEW; NOT READY_TO_MERGE |
| 92 | `feat/f10-f07-closure` | `2e98756` | 3 docs (70 + 31 + 109); `tests/test_f07_d3_d6_prep.py` 19 | evidence reconciliation + plan + stubs | 6/6 success | 0 | READY_FOR_REVIEW; NOT READY_TO_MERGE |

Checks on every PR: `audit`, `secret-scan`, `lint`, `kernel`, `boundary`, `schema`, all `success`. Reviews: `get_reviews` returned `[]` for all five.

**A green check is not a review.** The checks attest that the branch builds, lints, passes the selected kernel/boundary/schema gates, and contains no scanned secret. They do not attest correctness, scope, or the truth of status claims. With zero reviews and a protected main, none of the five can be called READY_TO_MERGE.

## F09 cross-repo analysis

`#88` is a molt document about a tool that does not live in molt. Its stated source basis is `/home/feisama/feisama-base/scripts/opencode-digest` (`origin/feat/f09-receipt-lifecycle:docs/research/evidence-receipt-lifecycle-audit.md:4`), with the macro workflow cited at `opencode/agents/macro.md:98-101` (`:11`).

**Implemented half (not in molt, not re-run here).** `feisama-base@5221491` ("feat(digest): content-scoped candidate identity, commit provenance, idempotent receipts and append-only history", 2026-12-09 23:15 +0800) changes:

| File | Change |
| --- | --- |
| `scripts/opencode-digest` | +137/−21 (433 lines at the commit; 330 on `feisama-base` master) |
| `scripts/tests/opencode-digest.py` | +282 |
| `opencode/agents/macro.md` | 6 lines changed |

The commit is on `feisama-base` branch `feat/digest-receipt-lifecycle`, checked out at `/home/feisama/dev/feisama-base-wt/v7-digest` (secondary worktree), not merged to that repository's master (`master` is `8227122`). None of this code is reviewable from the molt repository, and the claimed tests were not re-run in this audit.

**E1–E8 status per the audit source.** The audit's own table (`…evidence-receipt-lifecycle-audit.md:101-108`) classifies the *current tool* as E1 PARTIAL, E2 PARTIAL, E3 PARTIAL, E4 NOT, E5 PARTIAL, E6 PARTIAL, E7 PARTIAL, E8 NOT, and states that no invariant is ENFORCED (`:116`). Its "Approved resolution" column is explicitly a design target, not shipped code (`:97`). The run brief's summary ("E3 implemented", "E6–E8 implemented") matches the **approved target / commit claim**, not the audit's current-state column. This report follows the source table and records the brief's phrasing as a claim that needs reconciliation in review.

Consequences for delivery:

- Merging `#88` merges a design/audit document and no code. It cannot upgrade any E-status to IMPLEMENTED or TESTED.
- The ledger (`#89`) goes further, recording "Implementation in feisama-base `opencode-digest`: 25 tests pass" and "Status: **PASS (doc + code)**" (`origin/docs/v7-run-ledger:docs/research/v7-run-ledger.md:38-39`, summary at `:107`). That is SELF-REPORTED, cross-repository, and unverified here. "PASS" is not in the repository status vocabulary; it should be normalized during review.

## F10 / F07

`#92` adds 229 lines across four files. F07 (isolation witness/admission) has **zero implementation in molt**: a source scan for `cgroup`, `setns`, launcher, or watchdog code in Python/Rust/shell finds nothing outside `docs/` and vendored site-packages. The PR is evidence reconciliation and design only.

| Element | Content | Evidence |
| --- | --- | --- |
| B2 evidence reconciliation | Rebuilds a probe record from `/home/feisama/.local/state/molt/work/f07-b2-probe.1ygxnX/`; `INDEX.sha256` verifies 12/12 | `origin/feat/f10-f07-closure:docs/research/f07-b2-evidence-reconciliation.md:5-14`; not re-run here (path outside repo) |
| D4 caveat | Records D4 PASS as a static function enumeration, not a system measurement | PR #92 body |
| P7 caveat | Observed `open(ns/net)=EACCES(13)` at stage=open while the probe expected `setns=EPERM(1)` | PR #92 body; PR body is SELF-REPORTED |
| Stage B ceiling | PARTIAL / BLOCKED-by-design; full C1–C8 impossible before C4 runtime verification | `…f07-stage-b-plan.md:7,21` |
| D3/D6 tests | 19-line module; two `skipif` stubs that call `pytest.fail` if `MOLT_F07_NAMESPACE_LAB=1` | `origin/feat/f10-f07-closure:tests/test_f07_d3_d6_prep.py:11-19` |

The test file is inert by construction: without the lab variable it skips, with it it fails as "intentionally not implemented". It adds no executed coverage and no CI reference. The PR's acceptance ceiling is honestly stated as PARTIAL; that is consistent with the evidence, and no full-pass claim is made.

## F11 / F08

`#91` adds 529 lines: a 138-line design, a 185-line synthetic reference module, and a 206-line test module with 17 tests. PR body reports "17 passing, ruff clean" and `OFFLINE_TEST_VERIFIED at most`; the design itself states "F08 remains `NOT_RUN` / `NOT_CALIBRATED`" (`origin/feat/f11-f08-plan-integrity:docs/research/f08-plan-integrity-design.md:3`).

- The tests are synthetic and offline. They do not establish runtime separation, custody, or execution authenticity; the design says so explicitly (`:7-15`).
- F08 is a **synthetic reference module only**; there is no kernel, schema, or protocol change.
- No workflow references `tests/test_f08_evidence_integrity.py`. Merging `#91` adds 17 tests that CI will not run (gap (d) in `v8-repository-state.md`). A review should decide whether to wire them into an existing job or accept them as locally run.
- The 17-test count is SOURCE-READ from the module; the pass result is SELF-REPORTED and was not re-run here because running it would require checking out the branch outside the permitted write scope.

## F12 + dangling citations

`#90` adds a 286-line contract, `docs/research/runtime-evidence-contract-v2.md`, status `NOT_RUN` (`:3,8`). It is an application-layer design for correlating future F07/F08 evidence and claims no execution.

**Dangling citations relative to main.** Its reference list (`:283-285`) and in-text citations (`:36,38,151,196`) name three documents that do not exist on `dae1f6f`:

| Cited document | Exists on | SHA | PR? |
| --- | --- | --- | --- |
| `runtime-isolation-witness-architecture.md` | `origin/feat/codex-wire-admission` | `64ca182`, also `37e77bd` | none |
| `runtime-isolation-observer-cross-review.md` | `origin/feat/codex-wire-admission` | `64ca182` | none |
| `f08-synthetic-calibration-plan.md` | `origin/feat/m3-offline-receiver` | `bcd62bd` | none |

`git ls-tree -r origin/main -- docs/research` matches none of the three. Neither source branch has an open PR. Merging `#90` therefore lands a contract whose normative referents cannot be read from main; a reviewer cannot check the contract against its sources, and a future reader will follow links that resolve only on unmerged branches.

This is a delivery-order problem, not a merge conflict. It does not block READY_FOR_REVIEW, but it should block READY_TO_MERGE until either the cited documents are merged (via their own reviewed PRs) or `#90` inlines the necessary definitions or explicitly marks the references as not-on-main.

## --no-verify investigation

The v7 digest commit `feisama-base@5221491` was created with the pre-commit hook bypassed (SELF-REPORTED in the run brief). The hook topology explains why a commit from that checkout hits the root-sensitive gate:

| Fact | Evidence |
| --- | --- |
| Hooks are repo-local and active | `git -C /home/feisama/feisama-base config core.hooksPath` → `/home/feisama/feisama-base/scripts/git-hooks` |
| The hook runs the harness gate | `scripts/git-hooks/pre-commit:5` calls `<repo>/scripts/check-harness.sh`; `:36` resolves `harness="$root/scripts/check-harness.sh"` |
| The gate pins its own root | `scripts/check-harness.sh:39-41` derives `REPO_ROOT` from the script's physical location and force-exports `OC_REPO="$REPO_ROOT"`; external `OC_REPO` is ignored (`:32-33`) |
| The link checker compares live symlinks against a single root | `scripts/check-opencode-links.sh` validates `~/.config/opencode` symlinks; its header documents the exact failure: "⚠️ worktree 内门禁会因 live 与 hooks 不同源而报红，提交请回主仓" (`:29`) |
| The commit was made in a secondary checkout | `/home/feisama/dev/feisama-base-wt/v7-digest` is registered at `5221491`; the primary checkout is `/home/feisama/feisama-base` at `8227122` |

**Cause.** The gate is designed to validate one physical root. In a secondary worktree or checkout, the live `~/.config/opencode` symlinks resolve to the primary checkout, while the gate resolves the repository root from its own location and compares repo-relative paths against that root. The mismatch is structural, and the script itself documents it. This is a **harness/live-link single-root limitation**, not a misconfiguration of the worktree and not a defect in the committed bytes.

**What this does and does not mean.**

- The committed content was tested by `scripts/tests/opencode-digest.py` (282 added lines, "25 tests pass" per the ledger). Those results are SELF-REPORTED and were not re-run here.
- Bypassing the hook means the link/count/lessons checks did not run for this commit. It does not mean the digest code is untested, and it does not make the commit invalid.
- `--no-verify` must not become a workflow. The correct path is to commit in the primary checkout when the gate is root-sensitive.

**Narrow fix, if wanted (proposal only).** Make the link checker resolve live links with `realpath` and compare repo-relative paths, or allow an explicitly declared secondary checkout root. That is a separate Feat with its own tests and independent review. A broad hook refactor is not warranted by this incident.

## Delivery decision rules

These are the rules applied above; they are reproducible and do not depend on the author's intent.

| Decision | Conditions |
| --- | --- |
| READY_FOR_REVIEW | One or more commits on current main; mechanical merge clean; required checks green; changed files within the author's ownership area; status/evidence claims declared with a tier. |
| READY_TO_MERGE | READY_FOR_REVIEW **and** at least one non-author review approving; no unresolved review threads; every status claim either verified by a non-implementer or explicitly downgraded; added tests are CI-gated or the gap is accepted in writing; dangling references resolved. |
| NEEDS_REVISION | A reviewer finds a false claim, an unstated dependency, or scope drift that must be fixed in the branch. |
| BLOCKED | A prerequisite outside the PR is missing (unmerged cited docs, unavailable runtime, absent authorization). |
| SUPERSEDED | Another merged PR or branch makes this one redundant. |

Applied result: **all five are READY_FOR_REVIEW; none is READY_TO_MERGE.** The blocking condition common to all five is zero reviews. Additional per-PR review blockers:

- `#89`: "PASS" labels and cross-repo "25 tests pass" are unsupported by retained receipts; normalize to the fixed vocabulary and cite the external commit explicitly.
- `#90`: dangling references to three documents absent from main.
- `#91`: 17 tests not referenced by CI.
- `#92`: test module is inert by design (acceptable if stated, but reviewers should not count it as executed coverage).
- `#88`: E-status summary in the run brief diverges from the audit table; reviewers should lock the audit table as the record.

## What remains

1. **Human review** of all five PRs. No review exists; nothing can be merged under a protected main without one.
2. **Status normalization** in `#89` and, if desired, a reconciliation note in `#88` distinguishing "approved target" from "current implementation".
3. **Resolution of `#90`'s dependencies**: merge the F07/F08 design documents through their own reviewed PRs, or revise `#90` to stand alone.
4. **CI decision for the new tests** in `#91` and `#92`: wire them into a job, or record an explicit exception.
5. **F09 independent verification**, if the cross-repo implementation is to be treated as delivered. It currently has no receipt in either repository.
6. **F07/F08/F12 implementation** remains outside these PRs: F07 has no code in molt, F08 is synthetic-only, F12 is `NOT_RUN`. No PR in this set closes them.

Nothing in this document merges, approves, or verifies a PR. Classification is input to a reviewer, not a substitute for one.
