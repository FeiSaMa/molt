# ADR-0044：M5-S3d 整体组合验收（V1–V8）与独立复算（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa 2026-12-31 一次性授权 S3d 完整验收矩阵；启动条件 main `0e18434` push CI 实际通过）。S3d 已合并（`89388cd`，PR #184，CI 7/7）；M5-S3 CLOSED（见[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)） |
| 日期 | 2026-12-31 |
| 基线 | `0e18434`（`main`，S3c 合并后；分支 `work/m5-s3d-acceptance`） |
| 关联 | [ADR-0041](0041-m5-s3-runtime-enforcement.md) D6（组合行为验收七个场景）、[ADR-0042](0042-m5-s3b-consumption-isolation.md)、[ADR-0043](0043-m5-s3c-opencode-wiring.md) |

> 勘误：组合场景位于 ADR-0041 **D6**（D5 是 S3c 接线与回执契约）。

## 背景

S3a（离线门禁 `19c28c7`）、S3b（消费与合成隔离 `4050b4b`）、S3c（真实 Harness 最小接线 `0e18434`）
均已合并；当时 M5-S3 仍 **PARTIAL**（历史状态；S3d 合并后已于 2026-12-31 CLOSED）。S3d 是集成验证阶段：以测试、故障注入与证据复核为主，
**不新增大型架构模块**，既定矩阵通过、证据完整、无未解决阻塞即关闭 M5-S3 里程碑。

## 验收矩阵（一次性授权，不再逐项请示）

| 编号 | 验收场景 | 预期结果 |
|---|---|---|
| V1 | 审批后策略变化 | 旧审批失效 |
| V2 | Snapshot 漂移 | 拒绝或要求重新绑定，不静默漂移 |
| V3 | 并发消费 | 仅一个成功，无重复副作用 |
| V4 | 各持久化窗口崩溃 | 状态可判定，保守恢复 |
| V5 | 外部执行结果未知 | 不自动重放 |
| V6 | 未验证的 Adapter 能力 | 明确拒绝 |
| V7 | 实际资源与授权资源不一致 | 拒绝并记录证据 |
| V8 | 回执关联独立复算 | 能够从原始证据重新验证 |

**V8 特别要求**：独立复算**不能仅再次调用原实现并检查返回值**（避免实现与验证共享同一错误）。
须由独立验证者/独立实现从原始证据（`approvals.jsonl`、`consumptions.jsonl`、`consumption-anchor.json`、
`intents.jsonl`、`dispatch-events.jsonl`、`execution-receipts.jsonl`、`execution-evidence.jsonl`、
`session-bindings.jsonl` 等）重新计算 canonical 摘要与关联（`approval/2 execution_object_digest`
↔ `consumption/2` ↔ `intent/dispatch_request_id` ↔ 终态 ↔ 回执 ↔ `sandbox_receipt_ref`/证据材料），
并覆盖篡改/缺失负例。

### V8 验收限制

[独立验证器](../operations/s3d-acceptance.md)要求调用方提供匹配执行版本的受信 `--source-root`。
用独立 canonical 实现重算 Adapter 与 Executor 的源码映射摘要，分别核对描述符和回执。验证器核查证据目录、文件的属主与权限。
即使描述符、回执、关联链和锚点被联动改写，制品摘要与受信源码不符仍须失败。源码本身的可信性和实际执行真实性不由本地链证明。

从固定任务复算 `argv_digest`，从读任务输入复算 `stdout_digest`，从流摘要复算 `output_digest`，从沙箱回执字段复算 `sandbox_receipt_ref`。
以下字段只核对格式和关联，报告列为 `linked_only`。

- `config_digest` 缺少原始临时挂载绝对路径及宿主机相关的 bwrap 选项。
- 两种任务的 `stderr_digest` 和写任务的 `stdout_digest` 缺少原始流字节。写入文件的内容与 CLI 响应是不同材料。

## 一次性授权范围（维护者 FeiSaMa 2026-12-31）

**允许**：
- 独立 worktree、分支及 PR；
- 单元测试、集成测试、并发测试与故障注入；
- ThinkPad 上真实 bwrap + OpenCode 无模型验收；
- 临时隔离环境内的受控读写；
- 验收过程中发现的局部缺陷修复；
- 证据整理、状态文档同步与独立 Critic。

**不包含**：
- 真实模型调用及额外费用；
- 生产环境故障注入；
- 真实外部业务副作用；
- 修改已冻结的核心契约或降低验收标准；
- 新增大型架构模块。

发现需要改变既有契约的阻塞问题时，单独提出裁决。

## 收尾流程

```
main CI 通过 → S3d 一次性授权 → 组合测试与故障注入 → 独立 Critic + CI 并行
→ 定向修复与复核 → 人工合并裁决 → M5-S3 整体验收
```

完成后对 Phase 2 剩余条件做一次集中盘点，区分真正阻塞 M6 的技术依赖与可延期的平台完善项；
不提前引入 M6 完整评价系统；既定矩阵通过、证据完整、无未解决阻塞即及时关闭对应里程碑。

## 非目标

- 不增加额外验收场景；不新增大型架构模块；不调用真实模型；不在生产环境注入故障；
- 不产生真实外部业务副作用；不改冻结契约；不引入 M6 完整评价系统。

## 修订记录

| 日期 | 基线 | 修订内容 | 来源 |
|---|---|---|---|
| 2026-12-31 | `0e18434` | 初稿 Accepted：V1–V8 矩阵、一次性授权范围、V8 独立复算要求、收尾流程与勘误（ADR-0041 D6） | 维护者 FeiSaMa 2026-12-31 裁决 |
| 2026-12-31 | `89388cd` | S3d 合并（PR #184，CI 7/7）；M5-S3 CLOSED | 维护者 P2-0 裁决 |
