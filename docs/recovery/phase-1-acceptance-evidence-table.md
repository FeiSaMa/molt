```yaml
as_of: 2026-12-19
baseline: bff5eb6365c00b2e3b87515f423a8190610723f0
method: source review at the baseline; focused adapter-isolation and Reader tests executed in this worktree; reviewer sign-off not performed
scope: evidence inventory for the five Phase 1 completion conditions
does_not_own: Phase 1 completion decision, roadmap status, C1-C10 capability status, or independent trial records
```

# Phase 1 Acceptance Evidence Table

This table assembles evidence for review. It does not constitute a Phase 1 completion conclusion,
change any status token in `docs/roadmap.md`, or upgrade any C1–C10 row. The authoritative gates
remain the five completion conditions in `docs/roadmap/long-term-architecture.md:101-107`.

Evidence tiers follow the repository readiness vocabulary. `EXECUTED` identifies commands or tests
run and recorded; `SOURCE-READ` identifies inspectable source, contract, or workflow evidence.
Test execution by an implementer does not provide reviewer sign-off.

| Gate / roadmap line | Gate requirement | Current assessment | Evidence and tier | Reviewer sign-off |
| --- | --- | --- | --- | --- |
| C-1 · `long-term-architecture.md:103` | At least two distinct external harnesses each pass a measured no-side-effect path covering fixed-snapshot read, state submit, errors, and unknown results, with versions, inputs, commands, and results recorded. | **not met**. ADR-0028 is recorded as B2 by maintainer ruling (2026-12-19). C-1 remains not met pending a qualified system-call-level descendant observer or equivalent native evidence. Phase 1 remains DOING. C1–C10 remain unverified. Current synthetic-harness / real-kernel tests and blocked native probes do not establish this gate. | [ADR-0028](../decisions/0028-c1-native-evidence-scope.md) (SOURCE-READ; B2 ruling recorded 2026-12-19). Native evidence still requires a qualified system-call-level descendant observer or equivalent native evidence. [Adapter v0 contract](../operations/adapter-v0-contract.md) (SOURCE-READ; capability rows); [harness test entry](../../tests/test_harness_conformance.py) and [V8R-02 CI job](../../.github/workflows/ci.yml) (SOURCE-READ, synthetic conformance only); [#94 full-suite CI commit](https://github.com/FeiSaMa/molt/commit/ece5f32b60234c1abcb2285fe74a11745e808ccd) and [#95 isolation-test commit](https://github.com/FeiSaMa/molt/commit/cd2598ba774377476d6477202f9949e09d14ab4a) (merged change references). | Name: __________  Date: __________  Decision: __________ |
| C-2 · `long-term-architecture.md:104` | At least one non-implementer completes integration using public material and leaves raw feedback on blockers, elapsed time, and steps needing oral explanation. | **not met**. No independent participant's original feedback is present. A maintainer receiving-material trial is not a substitute. | [Independent trial record](../operations/independent-trial.md) (SOURCE-READ; participant and raw-feedback fields absent); [readiness assessment](universal-integration-readiness.md) (SOURCE-READ; participant blocker). | Name: __________  Date: __________  Decision: __________ |
| C-3 · `long-term-architecture.md:105` | Integration does not modify the integrated party's internal code; if a change is required, identify adapter-layer work or a contract gap. | **evidence present; reviewer sign-off pending**. The V8R-14 static test checks adapter source for imports of molt internals, socket/network access, and broker-state references. The current full-suite job has a separate blocking step for this test. This is source-isolation evidence, not an independent review of an integration run or a detector for every possible integrated-party tree modification. | [V8R-14 test](../../tests/test_adapter_import_isolation.py) and [full-suite coverage description](../operations/ci-test-module-coverage.md) (SOURCE-READ); focused rerun below (EXECUTED; `tests/test_adapter_import_isolation.py`: 5 passed, 0 skipped; pytest exit 0); [#95 merge commit](https://github.com/FeiSaMa/molt/commit/cd2598ba774377476d6477202f9949e09d14ab4a) and [#94 full-suite CI commit](https://github.com/FeiSaMa/molt/commit/ece5f32b60234c1abcb2285fe74a11745e808ccd). | Name: __________  Date: __________  Decision: __________ |
| C-4 · `long-term-architecture.md:106` | A non-Python Reader reads a committed snapshot and checks its version identity. | **evidence present; reviewer sign-off pending**. `test_node_reader_consumes_cli_pin` passed with the worktree's debug kernel and Node.js. It read files from a committed snapshot through the CLI pin and matched the Node output's snapshot identifier to that pin and the saved snapshot. | [Reader contract tests](../../tests/test_workspace_reader_contract.py), especially `test_node_reader_consumes_cli_pin`, and [Node Reader](../../examples/project-reader.mjs) (SOURCE-READ); focused rerun below (EXECUTED; `tests/test_workspace_reader_contract.py`: 6 passed, 0 skipped; pytest exit 0). | Name: __________  Date: __________  Decision: __________ |
| C-5 · `long-term-architecture.md:107` | Narrow trials and fixed-input reuse cannot substitute for universal-integration acceptance. | **rule recorded / universal integration not established; reviewer sign-off pending**. | Roadmap condition at `long-term-architecture.md:107` and this table's C-1/C-2 evidence boundaries (SOURCE-READ). | Name: __________  Date: __________  Decision: __________ |

## Focused rerun for C-3 and C-4

Run from `/home/feisama/dev/molt-wt/arch-phase1-table` with Node.js `v26.15.1`, Python
`3.12.13`, and uv `0.14.0`. The debug kernel was built in this worktree.

```bash
PYTHONDONTWRITEBYTECODE=1 \
MOLT_KERNEL_BIN=/home/feisama/dev/molt-wt/arch-phase1-table/target/debug/molt-kernel \
uv run --offline --locked --extra dev --python 3.12.13 pytest -v -rs \
  tests/test_adapter_import_isolation.py tests/test_workspace_reader_contract.py
```

Pytest exited with code `0`. The raw per-test output and environment are recorded in
`/home/feisama/.local/state/molt/work/2026-12-19-arch-phase1-table/focused-tests-with-kernel.log`.
The earlier run with `MOLT_KERNEL_BIN` unset skipped `test_read_tree_exports_committed_managed_files`,
`test_read_tree_pins_survive_rollback`, `test_read_tree_without_project_session`, and
`test_node_reader_consumes_cli_pin` because all four require a kernel binary. All four passed in
the rerun.

## Review record

| Reviewer | Role / independence basis | Date | Overall Phase 1 decision | Notes / evidence references |
| --- | --- | --- | --- | --- |
|  |  |  |  |  |

No reviewer has been pre-filled or represented as having signed off. This evidence inventory does not
change `docs/roadmap.md` status tokens, and it does not upgrade any C1–C10 row.

## Exit review checklist (appended 2026-12-20)

Status: working checklist only; no reviewer has signed. The evidence table above and its earlier content are unchanged. This checklist tells a future reviewer how to rebuild the five-condition judgment from the same candidate and tells an integration executor what C-3 evidence to preserve before starting an integration run.

### Reviewer steps

1. Bind every evidence row/gap to candidate identity, subject digests, environment, inputs, commands, raw results, evidence tier, accessible location, and uncovered scope; keep historical evidence versioned.
2. C-1: for each harness list all four required paths (fixed-snapshot read, state submit, error handling, unknown-result handling). Any missing path keeps the condition not met; versions/inputs/commands/results and observer qualification records must be present.
3. C-2: require public-material identity, the participant's non-implementer independence basis, and raw feedback in the participant's own words. Reject implementer-filled conclusions; a maintainer walkthrough is not a substitute.
4. C-3 (executor, before integration): define the upstream tree, the adapter layer, and the writable state directory; record upstream version/source, patches, and the mapping from source to loaded artifacts.
5. C-3: capture a before/after upstream-tree inventory covering untracked entries, file types, permissions, content digests, and symlink targets; record differences and any read-only guarantee or process log.
6. C-3: a before/after match only shows no net difference. In-place rewrite-and-restore cannot be excluded; state that limitation. Binary-only artifacts without source mapping leave an evidence gap.
7. C-3: when a change occurs, state whether it is an adapter-layer change or a contract gap for reviewer ruling. Static checks (V8R-14) and measured upstream-tree evidence are listed separately and cannot substitute for each other.
8. C-4: cite the earlier command and mark old absolute paths as historical values. On rerun, bind the same-source kernel, Node, Python, and pin; verify the saved version identity and the Reader's actual output.
9. C-5: list excluded materials and reasons (narrow trials, fixed-input reuse, synthetic evidence presented as native, etc.) so the reviewer can see the rule was applied rather than assumed.
10. Keep every per-row decision, reviewer name, date, independence basis, and the overall Phase 1 decision blank until a real reviewer fills them.

### Checklist acceptance and stop conditions

- Paper exercise against this file: C-3 focused run `tests/test_adapter_import_isolation.py` 5 passed / 0 skipped; C-4 focused run `tests/test_workspace_reader_contract.py` 6 passed / 0 skipped; the earlier run with `MOLT_KERNEL_BIN` unset skipped four kernel-dependent Reader tests (exit 0 does not turn those skips into a pass).
- Counterexamples must not yield a pass verdict: (a) key Reader test skipped while pytest exits 0; (b) only a static scan supplied for C-3; (c) upstream version mismatch; (d) implementer-filled participant feedback; (e) synthetic result presented as native.
- The checklist must reproduce the current five assessments (C-1/C-2 not met; C-3/C-4 evidence present with sign-off pending; C-5 rule recorded) and leave every sign-off field blank. Unreachable links are marked missing or to verify; never write measured results from summaries.
- Document diff is limited to appending this section to this file; `git diff --check` passes; every reference is locatable. Review of this checklist is not a stage sign-off.
- Completion leaves V8R-18 `DOING`; an independent reviewer signs only after C-1/C-2/C-3 evidence is complete.
