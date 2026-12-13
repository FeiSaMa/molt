# CI 测试模块覆盖与防静默跳过

**Status:** 实测基线绑定提交 `dae1f6f`（`feat(tui): show provider binding and redact endpoint credentials (#87)`），采集日期 2026-12-13。本文件只记录可复算的收集数量和分类依据，不代替验收判定。

## 范围

`full-suite` 作业把整个 `tests/` 树作为唯一入口运行，因此此前零散写在 `kernel` 作业里的模块不再是唯一执行路径。本文件盘点在 `dae1f6f` 上**没有被 `ci.yml` 任何命令按文件名引用**的 19 个测试模块，避免整树运行后把从未被显式点名的模块当成"已经覆盖"。

采集命令（只收集，不执行）：

```bash
PYTHONDONTWRITEBYTECODE=1 uv run --extra dev --python 3.12.13 \
  pytest -q --collect-only tests -p no:cacheprovider
```

整树共收集 1060 个测试，其中下列 19 个模块合计 178 个。

## 此前未被引用的 19 个模块

| 模块 | 收集数 | 分类 |
| --- | --- | --- |
| `tests/test_audit_hardening.py` | 28 | live |
| `tests/test_calibrate.py` | 4 | live |
| `tests/test_concurrent_adoption.py` | 1 | live |
| `tests/test_controlled_versions.py` | 5 | live |
| `tests/test_demo_command.py` | 5 | live |
| `tests/test_events_per_run.py` | 4 | live |
| `tests/test_evidence_audit.py` | 23 | live |
| `tests/test_gate_cli.py` | 7 | historical-v1-regression |
| `tests/test_gate_policy.py` | 19 | live |
| `tests/test_genome_hash.py` | 19 | live |
| `tests/test_isolation.py` | 10 | live |
| `tests/test_propose_cli.py` | 4 | live |
| `tests/test_redaction_audit.py` | 9 | duplicate-of:`tests/test_evidence_audit.py` |
| `tests/test_redaction_production.py` | 4 | historical-v1-regression |
| `tests/test_scenario_strictness.py` | 4 | live |
| `tests/test_snapshot_tx.py` | 13 | live |
| `tests/test_synthetic_versions.py` | 13 | duplicate-of:`tests/test_controlled_versions.py`（部分） |
| `tests/test_v1_compatibility.py` | 2 | historical-v1-regression |
| `tests/test_v1_proposal_records.py` | 4 | historical-v1-regression |

合计 178 个；当前**零个 obsolete**。

## 分类规则

- **live**：断言当前 CLI 或运行时的实际行为。**包含断言当前拒绝路径的测试**——例如 `test_calibrate`、`test_demo_command`、`test_propose_cli`、`test_scenario_strictness` 断言已退役竞赛命令在访问运行时或状态前被拒绝，这是当前产品行为，因此归 live，而不是历史。
- **historical-v1-regression**：断言 ADR-0019 下冻结的 v1 语义，用于保真回归，**不得现代化**（不改字段、不改断言以贴合新行为）。当前为 `test_v1_compatibility`、`test_v1_proposal_records`、`test_gate_cli`、`test_redaction_production`。
- **duplicate-of:\<module\>**：同一不变量已在别处覆盖，且重复方没有 v1 冻结理由。当前为 `test_redaction_audit` 对 `test_evidence_audit`；`test_synthetic_versions` 对 `test_controlled_versions` 仅为部分重复——`test_controlled_versions` 保留其独立 worker 的区分能力（隔离 worker 边界、崩溃点与 GC 组合），因此两者都留在整树里。
- **obsolete**：已无任何现行或冻结语义对应、可从树中移除的模块。当前为零；若出现，需单独授权后再删除，不在 CI 调整范围内顺手处理。

分类只决定"由谁负责修订"，不改变执行：整树入口仍然运行全部 19 个模块。

## 防静默跳过的两条门禁

整树运行允许合法跳过（见下一节的主机能力门禁），所以不能用一条全局断言要求"零 skipped"，否则 hosted runner 上必然误报。`full-suite` 作业改为在整树之后追加两个定向门禁，各自 `set -o pipefail`，环境同为 `MOLT_KERNEL_BIN=target/debug/molt-kernel`、`PYTHONDONTWRITEBYTECODE=1`：

| 门禁 | 命令 | 断言 |
| --- | --- | --- |
| synthetic harness | `uv run pytest -q -rs tests/test_harness_conformance.py -k synthetic_harness_conformance \| tee /tmp/harness.log` | `! grep -qi skipped /tmp/harness.log` |
| controlled versions | `uv run pytest -q -rs tests/test_controlled_versions.py \| tee /tmp/controlled.log` | `! grep -qi skipped /tmp/controlled.log` |

**规则：永远不要新增全局零跳过断言。** 需要防静默跳过时，新增同形态的定向门禁（指定模块或 `-k` 选择器），让"合法跳过"和"意外跳过"分开判定。

## 主机能力门禁

以下跳过是设计内的，不构成"静默跳过"缺陷：

The full-suite job runs on ubuntu-22.04 because the ubuntu-latest (24.04) image denies unprivileged user namespaces; on that image the controlled-versions probe skips and the anti-skip gate fails the job by design.

- `tests/test_controlled_versions.py`：模块级 autouse fixture `require_isolated_worker` 用 `tmp_path_factory` 建一个探针 worker（复用模块内 `_worker(...)`，body 为 `print(json.dumps({'ok': True}))`），调用 `generate("probe", {})`；仅在 `RuntimeError` / `TimeoutError` 时 `pytest.skip(f"bwrap or unprivileged userns unavailable: {exc}")`。它不导入 `_launch` 或 `_BWRAP`、不需要 kernel、也不在导入期跳过，因此结论只反映"bwrap 是否能启动非特权 worker"。
- `tests/test_real_harness_pinned_inputs.py` 与 opencode adapter 用例：hosted runner 缺少对应 harness 二进制时跳过。前者由 autouse fixture 对每个已收集用例逐个报 skip（模块级 `pytest.skip` 会收集到 0 个用例）；后者在用例内部按二进制是否存在跳过。两者都不整模块抹掉用例。
- `tests/test_harness_conformance.py`：`MOLT_KERNEL_BIN` 未设置时 `test_adapter_v0_offline` 跳过；已设置但路径不存在仍是硬失败并报出该路径。

## adapter / conformance 覆盖

`adapters/` 下的测试共 88 个（opencode L1 7 + L2 21，codex L1 7 + L2 21，共享 conformance 32）。

唯一入口是 `tests/test_harness_conformance.py::test_adapter_v0_offline`：它先逐个套件核对收集数，再整体跑一遍并断言零跳过。CI 中不另设 adapter job 或步骤，也不直接以 `adapters/` 为目标——因此这 88 个用例**只被执行两次**：`kernel` 作业的 wrapper 步骤一次，`full-suite` 整树一次。不是三次。

## 维护

- 新增测试模块时，更新本表的收集数（重跑上面的 `--collect-only` 命令）与分类；分类变化要说明理由。
- 修改 `full-suite` 的定向门禁时，同步更新本文件的表格。
- 出现 obsolete 时先记录，再按项目的删除授权流程单独处理。
