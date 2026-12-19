---
as_of: 2026-12-19
baseline: bff5eb6365c00b2e3b87515f423a8190610723f0
method: source review at the baseline; focused adapter-isolation and Reader tests executed in this worktree; reviewer sign-off not performed
scope: evidence inventory for the five Phase 1 completion conditions
does_not_own: Phase 1 completion decision, roadmap status, C1-C10 capability status, or independent trial records
---

# Phase 1 Acceptance Evidence Table

This table assembles evidence for review. It does not constitute a Phase 1 completion conclusion,
change any status token in `docs/roadmap.md`, or upgrade any C1–C10 row. The authoritative gates
remain the five completion conditions in `docs/roadmap/long-term-architecture.md:101-107`.

Evidence tiers follow the repository readiness vocabulary. `EXECUTED` identifies commands or tests
run and recorded; `SOURCE-READ` identifies inspectable source, contract, or workflow evidence.
Test execution by an implementer does not provide reviewer sign-off.

| Gate / roadmap line | Gate requirement | Current assessment | Evidence and tier | Reviewer sign-off |
| --- | --- | --- | --- | --- |
| C-1 · `long-term-architecture.md:103` | At least two distinct external harnesses each pass a measured no-side-effect path covering fixed-snapshot read, state submit, errors, and unknown results, with versions, inputs, commands, and results recorded. | **not met**. ADR-0028 remains Draft and awaits maintainer adjudication. C1–C10 remain unverified. Current synthetic-harness / real-kernel tests and blocked native probes do not establish this gate. | [ADR-0028](../decisions/0028-c1-native-evidence-scope.md) (SOURCE-READ; Draft); [adapter v0 contract](../operations/adapter-v0-contract.md) (SOURCE-READ; capability rows); [harness test entry](../../tests/test_harness_conformance.py) and [V8R-02 CI job](../../.github/workflows/ci.yml) (SOURCE-READ, synthetic conformance only); [#94 full-suite CI commit](https://github.com/FeiSaMa/molt/commit/ece5f32b60234c1abcb2285fe74a11745e808ccd) and [#95 isolation-test commit](https://github.com/FeiSaMa/molt/commit/cd2598ba774377476d6477202f9949e09d14ab4a) (merged change references). | Name: __________  Date: __________  Decision: __________ |
| C-2 · `long-term-architecture.md:104` | At least one non-implementer completes integration using public material and leaves raw feedback on blockers, elapsed time, and steps needing oral explanation. | **not met**. No independent participant's original feedback is present. A maintainer receiving-material trial is not a substitute. | [Independent trial record](../operations/independent-trial.md) (SOURCE-READ; participant and raw-feedback fields absent); [readiness assessment](universal-integration-readiness.md) (SOURCE-READ; participant blocker). | Name: __________  Date: __________  Decision: __________ |
| C-3 · `long-term-architecture.md:105` | Integration does not modify the integrated party's internal code; if a change is required, identify adapter-layer work or a contract gap. | **evidence present; reviewer sign-off pending**. The V8R-14 static test checks adapter source for imports of molt internals, socket/network access, and broker-state references. The current full-suite job has a separate blocking step for this test. This is source-isolation evidence, not an independent review of an integration run or a detector for every possible integrated-party tree modification. | [V8R-14 test](../../tests/test_adapter_import_isolation.py) and [full-suite coverage description](../operations/ci-test-module-coverage.md) (SOURCE-READ); focused command `PYTHONDONTWRITEBYTECODE=1 uv run --extra dev --python 3.12.13 pytest -q tests/test_adapter_import_isolation.py tests/test_workspace_reader_contract.py` (EXECUTED; 7 passed, 4 skipped; see local run output recorded in the task RESULT); [#95 merge commit](https://github.com/FeiSaMa/molt/commit/cd2598ba774377476d6477202f9949e09d14ab4a) and [#94 full-suite CI commit](https://github.com/FeiSaMa/molt/commit/ece5f32b60234c1abcb2285fe74a11745e808ccd). | Name: __________  Date: __________  Decision: __________ |
| C-4 · `long-term-architecture.md:106` | A non-Python Reader reads a committed snapshot and checks its version identity. | **evidence present; reviewer sign-off pending**. The Node Reader integration test consumes the CLI pin and verifies snapshot/version identity. Focused execution passed overall, with four explicit skips across the selected test modules. Evidence demonstrates the implemented Reader path in this worktree; independent review remains open. | [Reader contract tests](../../tests/test_workspace_reader_contract.py), especially `test_node_reader_consumes_cli_pin`, and [Node Reader](../../examples/project-reader.mjs) (SOURCE-READ); focused command above (EXECUTED; combined result 7 passed, 4 skipped; see task RESULT). | Name: __________  Date: __________  Decision: __________ |
| C-5 · `long-term-architecture.md:107` | Narrow trials and fixed-input reuse cannot substitute for universal-integration acceptance. | **pending reviewer sign-off**. This evidence table does not use narrow-scope trials or fixed-input reuse to substitute for general integration evidence. That handling records the rule; it does not establish universal integration. | Roadmap condition at `long-term-architecture.md:107` and this table's C-1/C-2 evidence boundaries (SOURCE-READ). | Name: __________  Date: __________  Decision: __________ |

## Review record

| Reviewer | Role / independence basis | Date | Overall Phase 1 decision | Notes / evidence references |
| --- | --- | --- | --- | --- |
|  |  |  |  |  |

No reviewer has been pre-filled or represented as having signed off. This evidence inventory does not
change `docs/roadmap.md` status tokens, and it does not upgrade any C1–C10 row.
