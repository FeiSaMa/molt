---
as_of: 2026-12-19
baseline: bff5eb6365c00b2e3b87515f423a8190610723f0
method: source and path inspection; no implementation changes
scope: planned remediation for the remaining V8R-15 conformance-entry and packaging anomalies
does_not_own: implementation authorization, V8R-03 classification decisions, or Phase 1 acceptance
---

# V8R-15 Dependency Anomaly Remediation Plan

This is a plan only. No source, test, CI, or packaging configuration is changed by this document.
The inventory below reflects the current checkout at `bff5eb6` and narrows the work to issues still
observable after #94 and #95.

## Current anomaly inventory

| Anomaly | Current evidence | State after #94 / #95 | Proposed remedy |
| --- | --- | --- | --- |
| Shared conformance package has no root `conformance/` entry point | `rg --files conformance` finds no root directory; shared implementation and tests are under `adapters/conformance/`. `tests/test_harness_conformance.py:20-61` hardcodes adapter suite paths and directly starts pytest subprocesses. | Still present. #94 added the full-suite CI flow and #95 added a static source-isolation test, but neither creates a reusable shared CLI wrapper. The V8R-14 test conditionally scans root `conformance/` only when it exists (`tests/test_adapter_import_isolation.py:35-39`). | Add a small shared CLI wrapper under `conformance/` that provides a stable entry point for collecting/running the shared conformance suites. Keep suite ownership under `adapters/conformance/` and make wrapper behavior explicit for paths, environment, timeout, exit status, and skip reporting. |
| Test imports rely on pytest's top-level `tests/` path behavior | `tests/test_harness_conformance.py:12-14` imports `test_kernel_transactions`, `test_project_cli`, and `test_version_cli` as top-level modules. `adapters/conformance/tests/test_contract.py:13-29` imports via absolute `adapters.conformance.*`; shared package implementation itself uses relative package imports, for example `adapters/conformance/write_ledger.py:13-14`. | Still present as an entry-point fragility. #94 changes CI invocation, not import semantics. #95 does not cover these test imports. | Convert tests to explicit package-relative imports where test packages can support them, and use the shared wrapper's package-aware invocation for conformance tests. Preserve direct pytest entry points supported by contributors and avoid adding `sys.path` mutation as an implicit dependency. |
| Dangling Hatch build exclude | `pyproject.toml:31-33` contains `"/molt/adapters"`, while the adapter tree is `adapters/` at repository root and no `molt/adapters/` path exists. | Still present. Neither #94 nor #95 changes packaging configuration. | Remove the unmatched `/molt/adapters` exclusion after confirming the intended wheel/sdist contents and build output. Keep exclusions that correspond to existing paths unchanged. |

## Proposed order and V8R-02 connection

1. Implement the shared root `conformance/` CLI wrapper and verify it invokes the existing shared
   suite under `adapters/conformance/tests/` without duplicating test discovery logic.
2. Normalize imports and test invocation around package-aware imports. Run both the wrapper and
   existing direct test entry points to detect compatibility regressions.
3. Remove only the verified dangling `/molt/adapters` exclusion, then inspect built wheel and sdist
   contents to ensure package boundaries remain as intended.
4. Wire the wrapper into V8R-02 CI as an explicit blocking conformance step. Retain the #94 `full-suite`
   baseline and #95 adapter-isolation gate as separate checks. Do not add a duplicate run of the same
   conformance suite through another adapter job. Keep the synthetic harness gate and its explicit
   skip-failure behavior intact. Record the final CI command, selected tests, skip count, and job
   result in the coverage documentation when that documentation is in the authorized implementation
   scope.

Implementation should follow the V8R-03 classification and approval recorded for its test-runner
semantics. This plan does not decide assert-versus-skip behavior or change `CONTRIBUTING.md`.

## Rollback

Keep each implementation change isolated and reversible. If the wrapper or import changes break
supported test entry points, revert the wrapper call-site and import adjustment together, restore
the prior direct invocation, and retain #94/#95 CI gates. If packaging inspection shows the exclude
was intentional for an artifact target, restore that entry and document its target-specific reason.
Do not revert unrelated full-suite or import-isolation coverage.

## Verification criteria

- The wrapper can collect and execute the shared conformance suite from the repository root and
  reports subprocess failures, timeouts, and skipped tests unambiguously.
- Existing adapter L1/L2 suites and `tests/test_harness_conformance.py` pass through the agreed
  entry points with the expected test counts and no unexpected skips.
- The import changes work under both the documented contributor command and CI invocation, without
  relying on incidental working-directory path insertion.
- Wheel and sdist inspection confirms only the intended files are packaged after removal of the
  dangling exclusion.
- V8R-02 CI has one blocking route for each intended conformance suite, preserves the #94 full-suite
  and #95 isolation checks, and does not accidentally duplicate suite execution.
- `git diff --check` passes and the implementation record includes exact commands, exit codes,
  collection/run counts, skip counts, artifact file lists, and CI job result.
