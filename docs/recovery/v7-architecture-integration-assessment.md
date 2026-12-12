```yaml
as_of: 2026-12-13
baseline: dae1f6f7ac7336fdf2c66e12c5653a40a64af53f
method: read-only document/source read; git object inspection of the five open v7 branches; targeted test re-runs stated per row
scope: architectural placement and kernel-boundary impact of the F07/F08/F09/F12 artifacts and the v7 run ledger
does_not_own: repository/branch/CI inventory ([v8-repository-state.md](v8-repository-state.md)); per-PR delivery classification ([v7-delivery-closure.md](v7-delivery-closure.md)); contract-vs-code register ([implementation-documentation-audit.md](implementation-documentation-audit.md))
```

# v7 Architecture & Integration Assessment

The v7 set is five pull requests: seven documents, three test files, and one external tool
change. This assessment places those artifacts in the project's layer model and asks whether any
of them requires a kernel or protocol change, and whether any of them is a Phase 1 acceptance
item. It does not merge, review, or verify a pull request, and it does not re-run the external
F09 code.

## Scope & sources

All local reads are at `dae1f6f` on `docs/v8-recovery-audit`. Branch documents were read with
`git show origin/<branch>:<path>`; no branch was checked out and no file outside
`docs/recovery/` was written.

| Source | Use | Tier |
| --- | --- | --- |
| `git diff --stat dae1f6f...origin/<branch>` for the five v7 branches | changed-file inventory | EXECUTED |
| `origin/feat/f09-receipt-lifecycle:docs/research/evidence-receipt-lifecycle-audit.md` (245 lines) | F09 design/audit content | SOURCE-READ |
| `origin/feat/f10-f07-closure:docs/research/f07-stage-b-plan.md`, `…/f07-b2-evidence-reconciliation.md` | F07 stage-B ceiling and B2 record | SOURCE-READ |
| `origin/feat/f11-f08-plan-integrity:docs/research/f08-plan-integrity-design.md`, `tests/f08_integrity_reference.py`, `tests/test_f08_evidence_integrity.py` | F08 design and test shape | SOURCE-READ |
| `origin/feat/f12-runtime-evidence-contract:docs/research/runtime-evidence-contract-v2.md` (286 lines) | F12 identity, release point, precedence | SOURCE-READ |
| `origin/docs/v7-run-ledger:docs/research/v7-run-ledger.md` (110 lines) | recorded v7 status claims | SOURCE-READ |
| `feisama-base@5221491` implementation facts | F09 executable half | DIGEST-REPORTED (not re-run here) |
| `docs/roadmap/long-term-architecture.md:101-107,198-208` | Phase 1 conditions and milestone names | SOURCE-READ |
| `docs/roadmap.md:5-11` | current Phase 1 and M3 status | SOURCE-READ |
| `docs/operations/adapter-v0-contract.md`, `docs/operations/harness-adapters.md`, `docs/operations/workspace-reader-contract.md`, `docs/research/run-contract.md`, `docs/research/adapter-contract.md` | contracts referenced by the v7 artifacts | SOURCE-READ |

Evidence tiers follow the fixed set EXECUTED / SOURCE-READ / SELF-REPORTED / NOT-RUN /
DIGEST-REPORTED. No row is INDEPENDENTLY_VERIFIED: the F09 code was not run, and no
non-implementer receipt exists for any v7 artifact.

## Layer mapping

The layer names below follow `docs/architecture.md:11-20` (kernel, application/broker, project
CLI) and the v3 target in `docs/decisions/0020-v3-layering.md` only as a naming reference. The v7
artifacts sit above the kernel; none of them adds a kernel capability.

| Artifact | Layer | In-repo? | Executable? |
| --- | --- | --- | --- |
| F09 audit/design doc, PR #88 (`8dda241`, 245 lines) | Application/integration: evidence lifecycle for a developer tool | Yes, doc on a branch only | No |
| F09 implementation, `feisama-base@5221491` (`scripts/opencode-digest`, +137/−21; tests +282) | External developer tooling; not part of molt's runtime | No | Yes, outside molt |
| F07 Stage-B plan + B2/D3/D6 records + D3/D6 stubs, PR #92 (`2e98756`, 229 lines) | Runtime isolation (design) | Yes, docs and an inert test module on a branch | No (the test module skips or fails by construction) |
| F08 design + synthetic reference + 17 tests, PR #91 (`870f18b`, 529 lines) | Execution observer / evidence integrity (design plus offline reference) | Yes, on a branch | Yes, synthetic offline tests only |
| F12 runtime-evidence contract v2, PR #90 (`9f2e2b0`, 286 lines) | Application/integration: cross-workstream evidence correlation contract | Yes, doc on a branch only | No |
| v7 run ledger, PR #89 (`b4ec3ad`, 110 lines) | Governance / run record | Yes, doc on a branch only | No |

Two consequences follow from the table. First, the executable additions inside molt are three
test files; the reference helper (`tests/f08_integrity_reference.py`) is not imported by any
runtime module. Second, the only executable implementation of the v7 feature set lives in a
different repository and is not reachable from a molt checkout.

## Kernel boundary impact

**None.** No v7 branch changes `crates/`, `schemas/`, `molt/`, or `docs/protocol.md`. The five
file sets are docs plus three test files, confirmed by `git diff --stat` for each branch. The
documents state the same boundary themselves:

- F12: "No public protocol, kernel, or kernel-schema expansion is proposed. F12 consumes frozen
  artifacts and adds application-layer coordination, receipts, sidecars, and offline evaluation"
  (`runtime-evidence-contract-v2.md:10-12`).
- F08: "F08 is an evidence-integrity design, not a change to kernel, schema, or protocol. The
  kernel remains outside the evidence interpretation boundary" (`f08-plan-integrity-design.md:7-9`).
- F09: "It does not modify or specify molt kernel, schema, or protocol behavior"
  (`evidence-receipt-lifecycle-audit.md:7-8`).
- F07 Stage B is synthetic/offline and explicitly does not perform a real invocation
  (`f07-stage-b-plan.md:3-5`).

Because no branch touches kernel bytes or the frozen schema, the kernel CLI contract, the
`molt-kernel/1` handshake, the CAS/manifest validation, and the v1 schema remain exactly as
described in `docs/operations/external-integration.md` and `docs/decisions/0015-v2-kernel.md`.
No kernel test was re-run for this assessment: there is no changed kernel artifact to test, and
the kernel at `dae1f6f` is the baseline already covered by the repository snapshot
([v8-repository-state.md](v8-repository-state.md)).

A boundary is not an architectural free pass. F12 defines a *future* correlation layer that
would sit beside the kernel; F07/F08 define a *future* runtime-evidence layer. Neither reaches
into transaction semantics, and neither may reinterpret kernel audit as execution truth
(`AGENTS.md:26-29`; F12 `:25-26`).

## Application/integration layer impact

What would change if the documents merged, per artifact:

| Artifact | Immediate effect of merge | Effect on adopters | Effect on Phase 1 evidence |
| --- | --- | --- | --- |
| F09 design doc (#88) | Adds one research document | None; points at an external tool | None |
| F09 code (`feisama-base@5221491`) | Nothing in molt; changes the digest tool's identity/receipt behavior | Evidence receipts become content-scoped and idempotent *if* the external commit is adopted | None; not a Phase 1 condition |
| F07 docs + stubs (#92) | Adds design, reconciliation, and an inert test module | None today; sets the ceiling for later isolation work | None |
| F08 design + tests (#91) | Adds a design, a synthetic reference module, and 17 tests | None today; `NOT_CALIBRATED` | None |
| F12 contract (#90) | Adds a 286-line contract with status `NOT_RUN` | None today; defines future correlation | None |
| v7 ledger (#89) | Adds an append-only run record | None today; contains status claims that need normalization | None |

The application-layer impact is therefore documentary, except for the external F09 tool. This is
consistent with the contracts' own non-goals: M2 excludes an SDK and a Run lifecycle
(`docs/operations/adapter-v0-contract.md:9-14`); M4 excludes implementation and kernel changes
(`docs/research/run-contract.md:237-245`).

## Evidence owned outside molt (F09)

F09 is the only v7 feature with an executable implementation, and that implementation is not in
this repository.

| Claim | Where it lives | Tier | Reproducible from a molt checkout? |
| --- | --- | --- | --- |
| Design/audit of candidate identity, dispatch, receipt, replacement, recovery | `origin/feat/f09-receipt-lifecycle:docs/research/evidence-receipt-lifecycle-audit.md` | SOURCE-READ | Yes, as a document |
| Implementation of content identity, commit provenance, idempotent accept, status-first recovery, explicit `--kind`, append-only history, schema v3→v4 | `feisama-base@5221491` on `feat/digest-receipt-lifecycle`; primary checkout at `8227122` | DIGEST-REPORTED | No |
| "25 tests pass" | v7 ledger `:38-39,107`; current audit does not assert it | SELF-REPORTED | No |
| Residuals: `--evidence` root-bound (`LEGACY_HEAD_V1`); no-path dispatch unbound; receipt JSON omits mode/paths; ticket minting not idempotent | F09 audit table and residual list (`:95-108`); v7 delivery closure | DIGEST-REPORTED | No |

The design table describes the *current tool* as E1–E8 PARTIAL/NOT and says no invariant is
ENFORCED (`evidence-receipt-lifecycle-audit.md:95-108,116`). The "approved resolution" column is
a target, not shipped behavior (`:97`). The external commit claims the target; the claim was not
re-run here. A reviewer therefore has to treat F09 as a split-authority feature: design in molt,
behavior in `feisama-base`, and no receipt in either repository proving the post-fix behavior.

This is not a defect in the molt document, but it is a hard limit on what merging #88 can mean.
Merging the document cannot upgrade any E-status. It also means "F09 implemented" is not a
statement this repository can make on its own evidence.

## Relationship to F07/F08 (design-only, no code)

- **F07** has zero implementation in molt: no branch adds cgroup, setns, launcher, or watchdog
  code; the only code file in #92 is an inert test module. The recorded measurement is one
  witness-owned `AF_UNIX` relay construction with distinct netns inodes and a capability-empty/NNP
  role on one host, with the kernel and bwrap versions recorded in the evidence package. P7 is
  inconclusive: the probe observed `EACCES(13)` at `stage=open` where it expected `EPERM(1)`, so
  `setns` was never exercised. D4 "PASS" is a static enumeration of function combinations, not a
  measurement. D3 and D6 are INCONCLUSIVE: both branches never ran, and the two "tests" are
  `skipif` stubs that call `pytest.fail` (`tests/test_f07_d3_d6_prep.py:10-19`). C4 cgroup
  delegation and `cgroup.kill` are unverified design requirements, not measurements. (These F07
  details are recorded in the #92 evidence documents and the batch summary; the raw work
  directories were not re-read here.)
- **F08** is a synthetic reference module plus 17 offline unit tests. There is no
  launcher/watchdog/cgroup/network/live-service invocation. The design says `NOT_RUN` /
  `NOT_CALIBRATED` and disclaims runtime separation and execution authenticity
  (`f08-plan-integrity-design.md:3-9`). CP-5 clauses ②③④ are watchdog self-report
  (`:195`); runtime separation is unproven; a coordinated rewrite is undecidable without a
  trusted custodian (`:17-20`).
- **F12** consumes F07 and F08 as design anchors and explicitly does not collapse their identity
  models: F07's witness tuple and F08's ID-1 remain distinct, and a shared `(pid, start_ticks)`
  pair is a cross-check, not a join (`runtime-evidence-contract-v2.md:20-36`). The contract adds
  a correlation key `(run_id, spec_hash, boot_ref, pid_view_ref, life_ref) + native_row_ref`
  (`:97`), a release linearization point after one-shot token consumption and before payload
  execution (`:110-117`), exclusive writers per artifact path (`:155-169`), and a precedence
  order `fail > incomplete-observation > observed-absent|complete` (`:239-251`). None of this is
  implemented, and the document says `NOT_RUN` (`:3,8`).

The chain is therefore design → synthetic reference → contract. No link in that chain executes
against a live runtime, and F12's normative references are not all on main (see risks).

## Integration risks

| Risk | Evidence | Consequence | Suggested handling |
| --- | --- | --- | --- |
| Dangling citations from F12 | `runtime-evidence-contract-v2.md:283-285` cites `runtime-isolation-witness-architecture.md`, `runtime-isolation-observer-cross-review.md`, and `f08-synthetic-calibration-plan.md`; none is on `dae1f6f`; the first two are on `64ca182`/`37e77bd`, the third on `bcd62bd`; none of those branches has an open PR | Merging #90 lands a contract whose normative referents a reader cannot open from main; the contract cannot be checked against its sources | Land the cited documents through their own reviewed PRs first, or revise #90 to stand alone with inline definitions and explicit "not on main" markers |
| F09 cross-repo non-reproducibility | Implementation is `feisama-base@5221491`, not merged to that repository's master (`8227122`); its tests are not re-run here; its worktree path is root-bound | "Implemented/tested" claims cannot be reproduced from a molt checkout or from molt CI; the two repositories share no git objects | Treat F09 as external evidence with a commit pin; require a receipt or rerun in `feisama-base` before any status upgrade; keep the molt document clearly design-only |
| Ledger overclaim | `v7-run-ledger.md:105-110` labels F09–F12 all `PASS` while F08 is `NOT_CALIBRATED`, F12 is `NOT_RUN`, and F07 Stage B is `PARTIAL/BLOCKED-by-design`; "PASS" is not in the repository status vocabulary | A merged ledger would become the most readable status record and would call design-only or unverified work `PASS` | Normalize to IMPLEMENTED / TESTED / DESIGN_ONLY / PARTIAL / UNVERIFIED / BLOCKED / DEFERRED, and cite external commits as external and unverified |

Secondary, smaller risks in the same set: the F08 tests are referenced by no workflow, so merging
#91 adds 17 tests CI will not run; the F07 test module is inert by construction and must not be
counted as coverage; the F09 audit's own table and the ledger's "PASS" describe different things
(current behavior versus approved target). These are review items, not architectural blockers.

## Non-goals

- Does not implement F07, F08, F09, or F12.
- Does not merge, approve, request changes on, or re-review any PR.
- Does not re-run the external F09 code or its 25 claimed tests.
- Does not change kernel, schema, protocol, or any runtime module.
- Does not start Phase 2 or treat the M4 draft as authority.
- Does not re-verify the L3 probes, the M3 artifact, or the adapter capability matrix.

## Verdict

**Do F09–F12 justify any kernel or protocol change? No.** None of the five branches changes a
kernel, schema, or protocol byte, and each document states an application-layer boundary. F12
explicitly proposes no public-protocol or kernel-schema expansion (`:10-12`). The kernel's
transaction, CAS, manifest, and audit semantics are untouched; no v7 artifact supplies a reason
to alter them.

**Do they belong to current Phase 1 acceptance? No, not as acceptance items.**

- F09 is tooling for evidence discipline. It changes how candidate identity and receipts are
  recorded in a developer workflow; it is not one of the five Phase 1 completion conditions
  (`long-term-architecture.md:101-107`) and cannot close any of them.
- F07 and F08 are future reliability work: runtime isolation and execution-observer integrity.
  Neither has runtime evidence, so neither can support a Phase 1 claim.
- F12 is a future cross-workstream correlation contract. It is `NOT_RUN` and depends on
  documents not on main.
- The v7 ledger is a run record, not an acceptance record; its status labels must be normalized
  before it can be cited.

**Overall.** The v7 set is architecturally well placed: it stays above the kernel and does not
smuggle business semantics into core. Its weaknesses are evidentiary, not structural. As of
`dae1f6f`, the delivery classification (outside the artifact status vocabulary) is reviewable but
not mergeable: zero reviews, three missing
normative references behind #90, one external implementation with no receipt, and a ledger that
labels design-only or unverified work `PASS`. Merging the documents would not change Phase 1's
status, which remains DOING and not complete.
