```yaml
as_of: 2026-12-30
baseline: eea3ab3
branch: work/m4-run-binding
pr: 176
ci_run: 52767152372
scope: M4 Run–Snapshot binding acceptance evidence inventory across R1–R16, five descriptor invariants, ADR-0036 limits and ADR-0037 limited closure verification
does_not_own: Gate definitions — long-term-architecture.md; phase/status tokens — docs/roadmap.md; acceptance ledger — maintainer-held outside the repository; ADR decisions — docs/decisions/
```

# M4 验收矩阵（2026-12-30）

本矩阵按 [long-term-architecture](../roadmap/long-term-architecture.md)、[Run Contract 研究草案](../research/run-contract.md) 与已接受 ADR（[ADR-0029](../decisions/0029-run-snapshot-binding.md)、[ADR-0033](../decisions/0033-m4-run-binding-minimal-slice.md)、[ADR-0034](../decisions/0034-snapshot-reference-lifecycle.md)、[ADR-0035](../decisions/0035-execution-descriptor.md)、[ADR-0036](../decisions/0036-dispatch-intent-recovery.md)、[ADR-0037](../decisions/0037-real-closure-verification.md)）整理当前证据与缺口。**本矩阵不声明 M4 或 Phase 2 完成，不修改任何 gate 定义或状态 token，不替代维护者裁决台账。**

- 基线：`eea3ab3`（分支 `work/m4-run-binding`，PR #176；依赖 PR #175 `work/docs-m4-m6m7-route`）
- CI：run [52767152372](https://github.com/FeiSaMa/molt/actions/runs/52767152372) 全部 checks 通过（lint/schema/boundary/audit/kernel/full-suite/secret-scan 与 native packages 3 个 distro build/install checks）
- 证据边界：本矩阵中的本地记录层测试证据 ≠ 真实执行证明，也 ≠ 独立复核或 Phase 2 完成。没有任何一行是 `INDEPENDENTLY_VERIFIED`。

## 证据等级 / 状态图例

| 标签 | 含义 |
| --- | --- |
| `LOCAL-IMPLEMENTED` | 本地应用层记录/校验/查询语义已实现并有本地测试；不等同于真实外部核验、独立复核或执行证明。 |
| `PARTIAL` | 只覆盖要求的一部分子句；明确列出未覆盖的限制或缺口。 |
| `OPEN` | 尚未实现或没有足够证据；不得按已完成引用。 |
| `NONCLAIM` | 作为非声明/边界记录，明确不主张相关能力。 |

证据层级沿用 `docs/` 树既有词汇：`EXECUTED`（本机实跑）、`SOURCE-READ`（源码阅读）、`SELF-REPORTED`、`NOT-RUN`、`DIGEST-REPORTED`。本地测试证据（`EXECUTED`）只证明所执行的本地代码路径，不是第三方独立复核。

本地测试证据摘要：M4 相关测试在真实 `MOLT_KERNEL_BIN` 与真实 `opencode` 下 **122 passed，0 skipped**；持久化边界故障注入 **45 cases**。历史审查由 DSH/OpenCode critic 发现并修复 **4 HIGH** 与 adapter `artifact_digest` 阻塞（提交 `13bd41a`、`eae0895`）；这些修复已纳入当前基线，但审查本身不是独立验收。

## R1–R16 矩阵

要求来源：[Run Contract 核心不变量](../research/run-contract.md) 与 [invariant-map §Run Contract R1-R16](../architecture/invariant-map.md#run-contract-r1-r16)。

| 要求 | 要求摘要 | 状态 | 实现与测试证据 | 限制或缺口 |
| --- | --- | --- | --- | --- |
| **R1** | 一个 Run 在启动时绑定恰好一个已提交 Snapshot。 | `PARTIAL` | `molt/run_binding.py` 记录/查询；`molt/run_integration.py` 通过真实 kernel `show`/material 派生（`read_kernel_material`、`verify_kernel_material`）；`tests/test_run_binding.py`、`tests/test_run_integration.py`（真实 kernel 闭环与 rollback 不变性）。 | `bind` 信任调用方声明的已提交 Snapshot，本身不强制 kernel 查询；`generation` 仅来自提交回执且 `show` 不携带 generation；本地 store 不强制 kernel 查询，独立提交证明尚未实现（ADR-0029 D3 独立复核未完成）。 |
| **R2** | 绑定在 Run 生命周期内不可变，活动指针/分支/rollback 不改变该 Run 输入。 | `LOCAL-IMPLEMENTED` | `molt/run_binding.py`：同 `run_id` 不可改绑，异载荷冲突、不追加不改写；`tests/test_run_binding.py`；`tests/test_run_integration.py` 真实 integration 中保存 B 并 rollback 到 A 后，A 的 material 与导出树不变、B material 不同。 | 本地哈希链不能检测整链重写/整文件删除/尾截断；不撤销已发生的外部副作用。 |
| **R3** | Run 身份稳定，同一 Run 重复查询返回同一绑定，不静默改绑。 | `LOCAL-IMPLEMENTED` | `molt/run_binding.py`：同 `run_id` 幂等返回原记录、异载荷冲突、重开 store 读取结果稳定；`molt/run_intent.py` 确定性 `dispatch_request_id`；`tests/test_run_binding.py`、`tests/test_run_intent.py`。 | 稳定身份限于本地记录层；崩溃/备份恢复后的对账仍需可信覆盖证据。 |
| **R4** | “最新版本”不能作为 Run 输入；必须在启动前解析为确定 Snapshot。 | `LOCAL-IMPLEMENTED` | `molt/run_binding.py` 拒绝 `latest`/分支/非法 digest；`molt/run_integration.py` `normalize_snapshot` 拒绝可变引用、`latest`/`active`/`HEAD`/分支名/非法 hex；`molt/run_descriptor.py` 检测 `config_ref` 字面 `latest`/`head` 词元与可变 URL（shape-based）；测试 `tests/test_run_binding.py`、`tests/test_run_integration.py`、`tests/test_run_descriptor.py`。 | 检测是 shape/字面规则，不能识别所有被误声明为固定 shape 的可变引用；真实外部配置服务内容核验未实现。 |
| **R5** | 结果未知或启动失败不得静默创建第二次绑定；必须按原 Run 标识查询或恢复。 | `PARTIAL` | `molt/run_intent.py`：确定性 `(scope, run_id)` 派生 `dispatch_request_id`，无二次绑定/新 intent，保守 `possibly_sent`，终态后禁止新身份；`tests/test_run_intent.py`、`tests/test_run_fault_injection.py`。 | 无 adapter `query_by_request_id`/`replay`/`confirm_not_dispatched`；重启后无进程内 `IntentHandle` 无法记录 `completed`，状态停在 `unknown`/`possibly_sent`；真实派发未实现。 |
| **R6** | 执行端与配置只以不透明引用记录，本层不解释、不推断其业务语义。 | `LOCAL-IMPLEMENTED` | `molt/run_descriptor.py` 与 `molt/run_integration.py` 仅存不透明引用/摘要（`config_ref`、`executor`、`adapter`、`model`、`provider`）；`tests/test_run_descriptor.py`、`tests/test_run_integration.py`。 | 不解析配置语义、不验证外部服务声明真实性；`version_binding_verified` 等仍为调用方声明。 |
| **R7** | Evidence 与 Artifact 可选且须显式关联；查询区分未关联/可用/缺失；必需材料缺失时验收记为不完整。 | `OPEN` | 无。当前仅 `run-contract.md` 语义描述；尚无 Evidence/Artifact 显式关联或缺失/不完整判定实现。 | 未实现，不得当作已覆盖。 |
| **R8** | 本地绑定只证明本地记录了绑定关系，不证明外部执行真实发生或按记录执行。 | `NONCLAIM` | 多处显式非声明：`molt/run_binding.py` `verify`、`molt/run_descriptor.py` `evaluate`、`molt/run_intent.py` `evaluate_dispatch_ready`/`recover` 恒返回 `dispatch_authorized=False`、`execution_authorized=False`、`execution_proof=False`；ADR-0033/0035/0036/0037 非声明。 | 作为非声明/边界记录；不是可升级的能力行。 |
| **R9** | 同一作用域内一个 Run 标识只能原子建立一次 Run Binding；并发/重复只能观察同一成功绑定，冲突必须报告。 | `LOCAL-IMPLEMENTED`（协作锁） | `molt/run_binding.py`：`flock` 排他/共享、hash chain、幂等/冲突语义；`tests/test_run_binding.py`；`tests/test_run_fault_injection.py` 多进程故障注入验证崩溃窗口与锁争用；`RunBindingBusy`/`RunIntent...` 冲突语义。 | 协作锁非防篡改；整文件删除/重写不可本地检测；错误 owner 检查在常规非 root 测试不可构造。 |
| **R10** | Snapshot 身份必须对应不可变、可验证的内容；同身份内容变化或摘要不匹配为完整性失败。 | `PARTIAL` | 本地摘要 + 哈希链；`molt/run_integration.py` 真实 kernel material `molt.snapshot-content/1` 内容摘要重算与导出树逐文件精确核验（`verify_export_tree`）；`tests/test_run_integration.py`。 | 无外部可信检查点、独立提交证明或第三方复核；`content_digest` 由 kernel `show` 文件清单派生，本地链不证明 tamper-proof。 |
| **R11** | 持久确认顺序：Binding（含引用）→ Descriptor → Dispatch Intent 之后才可向执行端发出；恢复沿用原身份。 | `PARTIAL` | `molt/run_intent.py` 创建 intent 前验证 binding/descriptor/引用 `referenced` 且 `input_status=available`；`mark_send_started` 前重新核验；本地前置强制 binding→descriptor→intent→send_started；`tests/test_run_intent.py`、`tests/test_run_fault_injection.py` 故障注入覆盖崩溃窗口。 | 无统一 journal/跨文件原子性；真实派发未实现；跨文件关联校验是读取时 fail-closed，不构成跨文件原子提交。 |
| **R12** | 输入绑定声明与执行端实际消费证明必须分别复核；实际消费需独立可信执行证据。 | `OPEN` | 无实际执行端消费证明；`execution_proof=False` 恒成立；`tests/test_run_integration_harness.py` 中真实 `opencode debug agents` 仅做 pinned read 验证，不是模型执行或消费证明。 | 未实现，不得当作已覆盖。 |
| **R13** | 生命周期/引用管理层能识别每个有效 Run Binding 对目标 Snapshot 的有效引用；绑定与引用登记一致且可恢复；回收边界沿用 kernel 契约。 | `PARTIAL` | `molt/run_reference.py`：只读派生引用投影/保护（`lookup` 三值、`assert_reclaimable` active-only）；`tests/test_run_reference.py`；`run_integration` 使用引用 `referenced` 前置。 | 无 release/tombstone/GC；kernel gc 未接入强制，未来回收须把 `assert_reclaimable`/`lookup` 作为前置条件之一；整文件缺失时 `unreferenced` 不是删除授权。 |
| **R14** | Event History 顺序与一致性可独立验证；哈希链无法识别整链重写/尾截断，覆盖须由可信检查点或独立证据确认。 | `PARTIAL` | 本地 `seq`/`prev` 链校验与保守 `recover`（`molt/run_intent.py`）；`tests/test_run_intent.py`、`tests/test_run_fault_injection.py`。 | 无可信检查点/覆盖验证器；整链重写、整文件删除、尾截断不可本地检测；无法确认覆盖时为 `INDETERMINATE`/`unknown`。 |
| **R15** | Run 恢复不得超出所用 Adapter 已声明且验证的能力；能力不足须 fail closed，禁止换新身份绕过。 | `OPEN` | 无 adapter 能力声明/验证；`evaluate_dispatch_ready.ready` 恒为 `False`；不支持的恢复能力保持不可用（按维护者指令不为全能力矩阵长期阻塞）。 | 未实现能力声明与验证；`query/replay/confirm_not_dispatched/cancel` 保持不可用。 |
| **R16** | Run 绑定除固定 Snapshot 外，还须固定配置、执行端身份/版本、Adapter 修订等执行输入描述；缺失/可变/无法核验须显式 `unavailable` 并 fail closed。 | `PARTIAL`（本地固定性已实现） | `molt/run_descriptor.py`：descriptor 字段 + `evaluate` 五项不变量；`external_service` 必须有 `content_digest`，`executor`/`adapter`/`model`/`provider` 必须有 tagged `artifact_digest`（`eae0895`），检测 `latest`/可变引用；`tests/test_run_descriptor.py`、`tests/test_run_integration.py` `descriptor_inputs`。 | 真实外部服务/构建核验未做，仅本地声明层；shape-based 检测不覆盖所有可变引用；独立来源验证缺失。 |

## 五项不变量矩阵（ADR-0035）

| 不变量 | 状态 | 实现与测试 | 仍有限制 |
| --- | --- | --- | --- |
| 身份关联：Descriptor 必须关联唯一且有效的 Binding | `LOCAL-IMPLEMENTED` | `ExecutionDescriptorStore.register` 先取得同 `run_id` 有效 binding 并绑定 `binding_record_digest`/`binding_seq`；读取时校验一致性；`tests/test_run_descriptor.py`。 | 单向关联（binding 不含逆向字段）；整链重写或成对替换不可本地检测。 |
| 不可变性：同一 Run 不允许静默替换已登记的 Descriptor | `LOCAL-IMPLEMENTED` | 同 `run_id` 同载荷幂等，异载荷冲突不覆盖；hash chain；`tests/test_run_descriptor.py`、`tests/test_run_fault_injection.py`。 | 本地哈希链非防篡改；整文件删除/重写不可本地检测。 |
| 内容身份：版本字符串、可变路径或 `latest` 不能独立证明输入固定 | `PARTIAL` | `config_ref` `external_service` 要求 `content_digest`；executor/adapter/model/provider 缺 `artifact_digest` 或为 `null` 判 `unavailable`；检测字面 `latest`/`head` 或可变 URL；`tests/test_run_descriptor.py`、`tests/test_run_integration.py`。 | 仅本地声明层，未验证真实外部服务、真实构建制品或内容真实性；shape-based 规则有盲区。 |
| 缺失语义：缺失或无法核验的必要输入明确为 `unavailable` | `LOCAL-IMPLEMENTED` | `evaluate` 三值 `available`/`unavailable`/`indeterminate` 与稳定 reason/category；`tests/test_run_descriptor.py`。 | 不校验声明摘要的真实性；`version_binding_verified` 只是调用方声明。 |
| 派发边界：不可用输入不得进入真实 Dispatch | `PARTIAL` | `evaluate` 恒 `dispatch_authorized=False`/`execution_authorized=False`/`execution_proof=False`；`create_intent` 要求引用 `referenced` 且 `input_status=available`；`evaluate_dispatch_ready.ready` 恒 `False`；`tests/test_run_intent.py`、`tests/test_run_integration.py`。 | 真实派发与 adapter 调用未实现；无法声称真实 Dispatch 边界已端到端验证。 |

## ADR-0036 两项限制与已知限制

维护者接受的 [ADR-0036](../decisions/0036-dispatch-intent-recovery.md) 两项限制继续生效：

1. **进程内一次性 `IntentHandle` 不构成跨进程的恰好一次执行保证。** 句柄只在创建它的 store 实例内有效且一次性；重启后无句柄。
2. **确定性 `dispatch_request_id` 不等于外部 Harness 已经支持幂等执行。** 原身份稳定只是本地身份语义，不能证明外部执行端会去重或幂等执行。

已知限制：

- 重启后无 `IntentHandle`，无法通过 `record_terminal` 记录 `completed`；有 intent 无终态时保持 `unknown`/`possibly_sent`。
- `recover` 不报告 `bound`/`not_sent`；无 intent 报 `unknown`/`unknown` + `DISPATCH_STATUS_UNVERIFIED`。
- 整文件删除、整链重写、尾截断本地不可检测；需要外部可信检查点或独立覆盖证据。
- 不实现 adapter query/replay/confirm_not_dispatched/cancel；不实现真实派发。
- `evaluate_dispatch_ready.ready` 恒为 `False`，`dispatch_authorized`/`execution_authorized`/`execution_proof` 恒为 `False`。

## ADR-0037 有限验证结论

[ADR-0037](../decisions/0037-real-closure-verification.md) 接受的是**有限验证结论**：

- 真实 kernel + 真实 `opencode debug agents` 的无模型 pinned read 闭环在本地通过（`tests/test_run_integration.py`、`tests/test_run_integration_harness.py`）。
- 无模型/网络限制是**环境控制**（临时 HOME/XDG、`OPENCODE_DISABLE_AUTOUPDATE=true`、`OPENCODE_DISABLE_MODELS_FETCH=true`），不是对后代进程零流量的观测证明。
- 缺少真实二进制或环境无法安全运行时显式 `pytest.skip`；**skip 不算通过**，报告必须列出 skip 原因。本次本地证据为 122 passed / 0 skipped。
- 不能证明真实派发、模型执行、执行端消费或外部副作用；不验证 adapter 能力。

## CI / 测试证据

| 证据 | 结果 | 层级/备注 |
| --- | --- | --- |
| 本地 M4 测试（真实 `MOLT_KERNEL_BIN` + 真实 `opencode`） | **122 passed，0 skipped** | `EXECUTED`；本地实现者侧运行，非独立复核 |
| 本地持久化边界故障注入 | **45 cases** | `EXECUTED`；多进程锁/崩溃窗口/回滚 |
| 本地 ruff | clean | `EXECUTED` |
| PR #176 CI run [52767152372](https://github.com/FeiSaMa/molt/actions/runs/52767152372) | 12 checks pass（lint/schema/boundary/audit/kernel/full-suite/secret-scan 等） | `EXECUTED`（GitHub-hosted CI） |
| Native packages | 3 个 distro build/install checks pass | `EXECUTED`（GitHub-hosted CI） |
| 历史审查（DSH/OpenCode critic） | 4 HIGH 修复 + adapter `artifact_digest` 阻塞修复 | 提交 `13bd41a`、`eae0895`；审查发现不等同独立验收 |

历史本地证据路径（供本机复核）：`~/.local/state/molt/work/2026-12-30-m4-*` 以及 harness-bridge 对应的 `tasks/m4-step45-matrix-01` 等任务目录。这些是本地运行记录，不在仓库内，不作为可公开复核的独立证据。

## 结论

- **M4 完成条件未全部满足。** R7、R12、R15 为 `OPEN`；R1、R5、R10、R11、R13、R14、R16 为 `PARTIAL`（仅有本地实现或部分证据）；R2、R3、R4、R6、R9 为本地层 `LOCAL-IMPLEMENTED`；R8 为 `NONCLAIM`。
- **不声明 M4 完成，也不声明 Phase 2 完成。**
- Phase 2 进入条件另见 [ADR-0038](../decisions/0038-phase2-entry-and-m5-slice.md)（Proposed，待维护者裁决）；即使进入资格裁决通过，也不自动宣称 M4/Phase 2 完成。

## 明确不拥有

- 不修改 gate 定义、路线图阶段条件或任何 status token（以 [docs/roadmap.md](../roadmap.md) 与 [long-term-architecture](../roadmap/long-term-architecture.md) 为准）。
- 不替代维护者自持的裁决台账；本矩阵只是带日期的证据清单。
- 不修改已接受 ADR 的结论正文、冻结 schema/kernel/protocol、实现代码或测试。
