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
