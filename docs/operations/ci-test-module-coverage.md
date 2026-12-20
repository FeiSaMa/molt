# CI 测试模块覆盖与防静默跳过

**Status:** 实测基线绑定提交 `dae1f6f`（`feat(tui): show provider binding and redact endpoint credentials (#87)`），采集日期 2026-12-13。本文件只记录可复算的收集数量和分类依据，不代替验收判定。

## 范围

`full-suite` 作业把整个 `tests/` 树作为唯一入口运行（`tests/test_controlled_versions.py` 除外，它以同作业的 report-only 步骤单独运行），因此此前零散写在 `kernel` 作业里的模块不再是唯一执行路径。本文件盘点在 `dae1f6f` 上**没有被 `ci.yml` 任何命令按文件名引用**的 19 个测试模块，避免整树运行后把从未被显式点名的模块当成"已经覆盖"。

采集命令（只收集，不执行）：

```bash
PYTHONDONTWRITEBYTECODE=1 uv run --extra dev --python 3.12.13 \
  pytest -q --collect-only tests -p no:cacheprovider
```

整树共收集 1060 个测试（`dae1f6f` 基线；新增
`tests/test_adapter_import_isolation.py` 后为 1065 个），其中下列 19 个模块合计 178 个。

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
- **duplicate-of:\<module\>**：同一不变量已在别处覆盖，且重复方没有 v1 冻结理由。当前为 `test_redaction_audit` 对 `test_evidence_audit`；`test_synthetic_versions` 对 `test_controlled_versions` 仅为部分重复——`test_controlled_versions` 保留其独立 worker 的区分能力（隔离 worker 边界、崩溃点与 GC 组合），因此两者都保留在 `tests/` 树中（`test_controlled_versions.py` 以 report-only 步骤运行，见下文）。
- **obsolete**：已无任何现行或冻结语义对应、可从树中移除的模块。当前为零；若出现，需单独授权后再删除，不在 CI 调整范围内顺手处理。

分类只决定"由谁负责修订"，不改变执行：整树入口运行其中 18 个模块，`test_controlled_versions.py` 由同作业的 report-only 步骤运行（原因见下一节）。

## 防静默跳过：两条阻塞门禁 + 一条 report-only 步骤

整树运行允许合法跳过（见下一节的主机能力门禁），所以不能用一条全局断言要求"零 skipped"，否则 hosted runner 上必然误报。`full-suite` 作业在整树之后追加两条定向阻塞门禁（`set -o pipefail`、`PYTHONDONTWRITEBYTECODE=1`；synthetic harness 另设 `MOLT_KERNEL_BIN=target/debug/molt-kernel`）：

| 步骤 | 命令 | 判定 |
| --- | --- | --- |
| synthetic harness | `uv run pytest -q -rs tests/test_harness_conformance.py -k synthetic_harness_conformance \| tee /tmp/harness.log` | 阻塞：`! grep -qi skipped /tmp/harness.log` |
| adapter import isolation | `uv run pytest -q -rs tests/test_adapter_import_isolation.py \| tee /tmp/adapter-isolation.log` | 阻塞：`! grep -qi skipped /tmp/adapter-isolation.log` |
| controlled versions（report-only） | `uv run pytest -q -rs tests/test_controlled_versions.py \| tee /tmp/controlled.log` | `continue-on-error: true`，只留日志，不判定 |

**synthetic harness 与 adapter import isolation 是阻塞门禁。** `test_controlled_versions.py` 在沙箱改为 distro-neutral 之前一律 report-only：它的隔离 worker 绑定 Arch 专用挂载布局（`molt/version_workers.py` 把 `/usr/lib` 绑进去并把 `/lib64` 链到 `usr/lib`），在 hosted Ubuntu 上 worker 直接非零退出，属于已知主机能力缺口，而不是回归。沙箱中性化是独立的产品变更，完成后可把该模块并入阻塞运行。

**规则：永远不要新增全局零跳过断言。** 需要防静默跳过时，新增同形态的定向门禁（指定模块或 `-k` 选择器），让"合法跳过"和"意外跳过"分开判定。report-only 步骤不得被当成阻塞门禁引用。

## 主机能力门禁

以下跳过是设计内的，不构成"静默跳过"缺陷：

The full-suite job runs on ubuntu-22.04; test_controlled_versions.py is deselected from the blocking run and executed as a report-only step, because its worker binds an Arch-specific mount layout (molt/version_workers.py). On a host where bwrap cannot start, the module skips with an explicit reason; making the sandbox distro-neutral is tracked separately.

- `tests/test_controlled_versions.py`：模块级 autouse fixture `require_isolated_worker` 用 `tmp_path_factory` 建一个探针 worker（复用模块内 `_worker(...)`，body 为 `print(json.dumps({'ok': True}))`），调用 `generate("probe", {})`；仅在 `RuntimeError` / `TimeoutError` 时 `pytest.skip(f"bwrap or unprivileged userns unavailable: {exc}")`。它不导入 `_launch` 或 `_BWRAP`、不需要 kernel、也不在导入期跳过，因此结论只反映"bwrap 是否能启动非特权 worker"。在 hosted Ubuntu 上该探针落到 `RuntimeError` 分支（worker 非零退出），由模块级 skip 显式报出原因，所以它是能力缺口而不是回归。
- `tests/test_real_harness_pinned_inputs.py` 与 opencode adapter 用例：hosted runner 缺少对应 harness 二进制时跳过。前者由 autouse fixture 对每个已收集用例逐个报 skip（模块级 `pytest.skip` 会收集到 0 个用例）；后者在用例内部按二进制是否存在跳过。两者都不整模块抹掉用例。
- `tests/test_harness_conformance.py`：`MOLT_KERNEL_BIN` 未设置时 `test_adapter_v0_offline` 跳过；已设置但路径不存在仍是硬失败并报出该路径。

## adapter / conformance 覆盖

`adapters/` 下的测试共 88 个（opencode L1 7 + L2 21，codex L1 7 + L2 21，共享 conformance 32）。

adapter v0 一致性套件的唯一入口是 `tests/test_harness_conformance.py::test_adapter_v0_offline`：它先逐个套件核对收集数，再整体跑一遍并断言零跳过。CI 中不另设 adapter job 或步骤，也不直接以 `adapters/` 为目标——因此这 88 个用例**只被执行两次**：`kernel` 作业的 wrapper 步骤一次，`full-suite` 整树一次。不是三次。

V8R-14 的静态隔离检查 `tests/test_adapter_import_isolation.py` 是独立的
`tests/` 模块，不直接运行 `adapters/` 测试套件，也不新增 adapter job；它由
`full-suite` 整树和同作业的定向阻塞步骤执行，后者以 `! grep -qi skipped`
防止静默跳过。

## V8R-14 all-socket 判据裁决与当前树结果（2026-12-20）

V8R-14 原验收要求“Test fails on any molt import, socket use, or broker read under `adapters/**`”。当前 `tests/test_adapter_import_isolation.py` 对可静态判定的 `molt` 导入、网络模块导入、`AF_UNIX` / `socketpair` 及 broker 状态引用做 AST 检查，并对 `L3_NETWORK_ALLOWLIST` 固定列出的 5 个 L3 探针文件（`adapters/codex/l3/transport.py`、`adapters/l3_support/provider.py`、`adapters/l3_support/sandbox.py`、`adapters/l3_support/scenarios.py`、`adapters/opencode/l3/transport.py`）放行网络模块导入；即使在这些文件中，`molt` 导入、`AF_UNIX` / kernel socket 与 broker 状态访问也一律禁止。

- 裁决（2026-12-20，V8R-14 Next action 授权）：将判据明确为“`adapters/**`（以及存在时的 `conformance/**`）内不得有任何 `molt` 导入、broker 状态引用或 `AF_UNIX`/kernel socket 使用；网络/socket 模块导入仅允许出现在上述固定 L3 loopback 白名单文件中”。理由：这些 opt-in L3 探针按 adapter v0 contract 在独立 network namespace 内只使用 loopback 与本地 fixture HTTP 服务（见 `adapters/README.md` 与 `docs/operations/harness-adapters.md`）。
- 当前树结果（2026-12-20）：`PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 pytest -q tests/test_adapter_import_isolation.py -p no:cacheprovider` → `5 passed in 0.31s`。
- CI 绑定：`full-suite` 整树运行包含该模块，并有同作业定向阻塞步骤以 `! grep -qi skipped` 防静默跳过；不新增 adapter job（#94/#95）。
- 局限：这是静态 AST 检查（含静态可判的动态导入形式），不覆盖运行时反射或非 `adapters/**` 代码树的外部修改；不能单独替代 C-3 的全部证据。

## V8R-03 分类映射与跳过语义决策（2026-12-20）

本节补齐 V8R-03 要求的三类映射、两项显式决定及其理由与批准来源；本任务不改代码或既有分类表，仅记录决策。

### 19 个模块到要求类别的映射

| 模块 | 要求类别（每模块恰好一个） |
| --- | --- |
| `tests/test_audit_hardening.py` | live |
| `tests/test_calibrate.py` | live |
| `tests/test_concurrent_adoption.py` | live |
| `tests/test_controlled_versions.py` | live |
| `tests/test_demo_command.py` | live |
| `tests/test_events_per_run.py` | live |
| `tests/test_evidence_audit.py` | live |
| `tests/test_gate_cli.py` | retired-v1-residue |
| `tests/test_gate_policy.py` | live |
| `tests/test_genome_hash.py` | live |
| `tests/test_isolation.py` | live |
| `tests/test_propose_cli.py` | live |
| `tests/test_redaction_audit.py` | needs-rewrite |
| `tests/test_redaction_production.py` | retired-v1-residue |
| `tests/test_scenario_strictness.py` | live |
| `tests/test_snapshot_tx.py` | live |
| `tests/test_synthetic_versions.py` | needs-rewrite |
| `tests/test_v1_compatibility.py` | retired-v1-residue |
| `tests/test_v1_proposal_records.py` | retired-v1-residue |

- 映射理由：`live` 断言当前 CLI/运行时的实际行为（含拒绝路径）；`retired-v1-residue` 对应 ADR-0019 冻结的 v1 保真回归（`historical-v1-regression`），不得现代化；`needs-rewrite` 为无 v1 冻结理由、与别的模块重复或部分重复的模块——`test_redaction_audit` 与 `test_evidence_audit` 重复，需重写/合并保留其唯一断言；`test_synthetic_versions` 仅部分重复于 `test_controlled_versions`，需改写以保留独立覆盖（worker 边界、崩溃点与 GC 组合）。
- 原表中 `live` 13 个、`historical-v1-regression` 4 个、`duplicate-of` 2 个、`obsolete` 0 个；映射后 `live` 13 个、`retired-v1-residue` 4 个、`needs-rewrite` 2 个，合计 19 个。

### 决定一：conformance wrapper 的 assert→skip

- **决定：批准 #94 的运行时 skip 行为**——`tests/test_harness_conformance.py::test_adapter_v0_offline` 在 `MOLT_KERNEL_BIN` 未设置时以 `pytest.skip("set MOLT_KERNEL_BIN ...")` 跳过（不 fail）；`MOLT_KERNEL_BIN` 已设置但路径不存在仍为硬失败。
- 理由：普通 `pytest -q` 运行不应因缺少可选 fault-injection kernel 构建而失败；CI `full-suite` 显式设置 `MOLT_KERNEL_BIN=target/debug/molt-kernel`，该测试在 CI 中实际执行且零跳过；另设定向阻塞步骤防止静默跳过。
- 批准来源：维护者 FeiSaMa 于 2026-12-20 授权零间隔自主推进并“无需过问”；本决策为对 #94 已实现行为的明确追认，本任务不修改代码。

### 决定二：`CONTRIBUTING.md:45-48` 措辞

- **决定：保留现有措辞，不改 CONTRIBUTING.md**。现行文本描述 `tests/test_real_harness_pinned_inputs.py` 的逐用例 skip 行为（缺 `MOLT_KERNEL_BIN`、`opencode`/`codex` 或隔离工具时 skip 并 `-rs` 打印原因，模块入口 exit 0），与代码一致；严格 real-harness 验收走 `MOLT_REQUIRE_REAL_HARNESS=1` 入口，缺前置即失败/collection 失败。
- 理由：措辞已准确区分普通回归入口与严格验收入口；无需改动，避免与 V8R-02(b) 的“plain `pytest -q` exit 0 或修正 CONTRIBUTING，二选一”产生重复变更。
- 批准来源：同上（2026-12-20 维护者授权自主推进）。

## V8R-02 CI 缺口收口记录（2026-12-20）

按 V8R-02 验收项逐项记录（本段新增；分类及基线见上）：

- **(a) full-suite job 与模式**：`ci.yml` 的 `full-suite` 作业（`ubuntu-22.04`）以阻塞方式运行整棵 `tests/` 树（`--deselect tests/test_controlled_versions.py`），并在其后运行两条定向阻塞防静默跳过门禁（synthetic harness、adapter import isolation）；受控版本模块作为 `report-only` 步骤（`continue-on-error: true`）。88 个 adapter 一致性用例只经既有 `kernel` wrapper 与 `full-suite` 两次执行，不另设 adapter job。
- **(b) plain `pytest -q` 入口**：2026-12-20 在当前 `main` 工作树（无 `MOLT_KERNEL_BIN`）运行 `env -u MOLT_KERNEL_BIN PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 pytest -q -p no:cacheprovider` → **exit 0，`913 passed, 349 skipped in 25.58s`**。按 V8R-03 决定二，`CONTRIBUTING.md:45-48` 措辞保持不改（二选一满足该条）。
- **(c) strict real-harness 入口**：CI 未安装 `opencode`/`codex`，因此 `tests/test_real_harness_pinned_inputs.py` 在 `full-suite` 中以逐用例 skip 运行（report-only）；最新一次成功 run `50598070072`（job `156126544579`）记录该模块 **7 条 skip**（原因均为 `real harness prerequisites unavailable: opencode is not installed`）。严格入口 `MOLT_KERNEL_BIN=... MOLT_REQUIRE_REAL_HARNESS=1` 保持为本地/专项验收入口，缺前置即失败。
- **(d) v7 文件与 F08 接线**：F08 测试 `tests/test_f08_evidence_integrity.py`（及被其使用的 `tests/f08_integrity_reference.py`）现已在 `audit` 作业的显式 `pytest` 列表中（本次 #111 新增），并与同一作业的 sibling contract checks 一起运行；`full-suite` 整树亦包含它。F07 prep 测试已由 #92 移除并在 v7 记录中保留处置（不重新引入）。
- **(e) 无重复 adapter job**：`ci.yml` 只有 `kernel` 与 `full-suite` 对 adapter 一致性套件的两次执行，无独立 adapter job；#95 静态检查是 `full-suite` 内的独立步骤。
- **(f) 分类先于裸阻塞 `pytest -q`**：`full-suite` 的整树入口只针对明确选中的 `tests/` 树并携带 `MOLT_KERNEL_BIN`；分类表（19 模块）与 `#94` 同变更落地，V8R-03 已于 2026-12-20 记录决策。

## V8R-15 后 conformance 入口核验（2026-12-20）

在 #113（`aa486ba`）合并后核对 contributor 入口、CI 路径与打包边界，确认没有重复执行或漏接：

| 入口 | 命令 | 选中范围 | 结果 / 退出码 |
| --- | --- | --- | --- |
| 根 CLI（#113 新增） | `PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 python -m conformance --timeout 120` | `adapters/conformance/tests` | `32 passed in 0.08s`；`conformance: OK skipped=0`；exit 0 |
| 直接 pytest | `PYTHONDONTWRITEBYTECODE=1 uv run --offline --extra dev --python 3.12.13 pytest -q -rs adapters/conformance/tests -p no:cacheprovider` | 同上 | `32 passed in 0.04s`；exit 0 |
| CI `kernel` 作业 | `tests/test_harness_conformance.py`（`MOLT_KERNEL_BIN=target/debug/molt-kernel`） | adapter L1/L2（88 用例，wrapper 内断言收集数与零跳过） | 既有阻塞步骤，未改动（SOURCE-READ） |
| CI `full-suite` 作业 | 整棵 `tests/` 树（`MOLT_KERNEL_BIN` 显式设置） | 含 `test_harness_conformance.py` 及各模块 | 既有阻塞路径；#113 未改 workflow，未新增 job/步骤（SOURCE-READ） |

- 重复执行检查：#113 只新增 `conformance/` 包、`tests/test_conformance_entry.py`、`__init__.py` 与 `pyproject.toml` 一处删减，不改 `.github/workflows/ci.yml`；`kernel` 与 `full-suite` 仍是既有两条执行路径，无新增重复 route。
- 根 CLI 的退出码行为（0 成功 / 1 失败或用法错误 / 2 超时 / 3 `--fail-on-skip` 且存在 skip）由 `tests/test_conformance_entry.py` 覆盖；wrapper 透传 pytest 参数、以固定 `adapters/conformance/tests` 为目标，不复制测试发现逻辑。
- 打包边界：#113 的 RESULT（`~/.local/state/molt/work/2026-12-20-c1-v8r15-impl/RESULT.md`）记录 `uv build --offline` 成功，删除悬空 `"/molt/adapters"` exclude 前后 wheel/sdist 成员列表一致；本次复核只读确认该记录与当前 `pyproject.toml`（无 `/molt/adapters`）一致。
- 结论：无回归，不需要新增 CI 改动；核验停留在证据记录（未改 CI 语义）。

## 维护

- 新增测试模块时，更新本表的收集数（重跑上面的 `--collect-only` 命令）与分类；分类变化要说明理由。
- 修改 `full-suite` 的定向门禁时，同步更新本文件的表格。
- 出现 obsolete 时先记录，再按项目的删除授权流程单独处理。
