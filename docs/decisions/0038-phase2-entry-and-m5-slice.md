# ADR-0038：Phase 2 进入资格与首个 M5 切片（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-30；正式启动 Phase 2 / M5-S1） |
| 日期 | 2026-12-30 |
| 基线 | `eea3ab3`（分支 `work/m4-run-binding`，PR #176） |
| 关联 | [长期架构](../roadmap/long-term-architecture.md#phase-2--agent-platform)、[Phase 1 收口](0031-phase1-closure-2026-12-29.md)、[M4 优先路线](0032-m4-first-m6m7-preresearch.md)、[Run 绑定语义](0029-run-snapshot-binding.md)、[M4 验收矩阵](../recovery/m4-acceptance-matrix.md)、[Session 树](0022-session-tree.md)、[权限与沙箱](0023-permissions-sandbox.md) |

## 背景

Phase 1（Universal Integration）已按 [ADR-0031](0031-phase1-closure-2026-12-29.md) 为 **DONE**。[long-term-architecture 的 Phase 2 进入条件](../roadmap/long-term-architecture.md#phase-2--agent-platform)为：

1. Phase 1 完成条件全部满足（已满足）；
2. Run 与 Snapshot 的绑定语义已形成书面决定：绑定确定版本，不使用“最新版本”作为运行输入；该决定不预设字段、编码、存储或 API（[ADR-0029](0029-run-snapshot-binding.md) Accepted，且 [ADR-0033](0033-m4-run-binding-minimal-slice.md)、[ADR-0034](0034-snapshot-reference-lifecycle.md)、[ADR-0035](0035-execution-descriptor.md)、[ADR-0036](0036-dispatch-intent-recovery.md)、[ADR-0037](0037-real-closure-verification.md) 已接受或有限接受）。

M4 实现目前仍为 **Partial**（见 [M4 验收矩阵](../recovery/m4-acceptance-matrix.md)：R7/R12/R15 等 `OPEN`，多项 `PARTIAL`）。实现完成不是 Phase 2 进入条件，不得把实现未完当作阻断 Phase 2 进入的理由，也不得把实现部分完成当作 M4 完成。

## 拟议决定

### D1：Phase 2 进入资格成立

- 本 ADR 拟议：按上述两条书面条件，**Phase 2 进入资格成立**；条目一旦维护者接受即记录。
- 接受本 ADR **不自动宣称 M4 或 Phase 2 完成**，也不修改 roadmap 的阶段/状态 token（Phase 2 状态文本仍由维护者接受后另行记录）。
- M4 剩余项继续按 [M4 验收矩阵](../recovery/m4-acceptance-matrix.md) 跟踪（R7/R12/R15 等；R1/R5/R10/R11/R13/R14/R16 等 Partial）；adapter 不支持的恢复能力保持不可用，不阻塞进入 Phase 2 或启动 M5。

### D2：首个 M5 切片范围 M5-S1

首个 M5 切片取**最小、可立即可做、不重陷 Phase 1 长周期**的范围：

- **M5-S1 Session metadata + checkpoint 语义最小切片**：
  - 明确会话状态与文件版本状态分离（对话/会话检查点不等于文件回退）；
  - 新增独立应用层记录（不改 kernel/schema/protocol，不向 kernel 注入业务字段）；
  - 支持 session 创建/读取、检查点记录、恢复语义的最小可验证语义；
  - 先**不做**权限、运行时执行、完整 fork 树。
  - 若涉及 [ADR-0022](0022-session-tree.md) 的开放 X 项（如 fork 复制行 vs 共享节点），先按最小安全选择实现并记录或另立 ADR；不阻塞 M5-S1 的只读/追加最小路径。
- 后续切片顺序：
  1. **M5-S2**：权限判定 deny-first + 三态审批（[ADR-0023](0023-permissions-sandbox.md) 相关开放项）；
  2. **M5-S3**：外部执行路径最小接线（复用 adapter；能力未验证的恢复能力保持 `unavailable`，不假装支持）。
- **明确不做**：
  - 不为“全能力矩阵”实现 adapter 未支持的 `query_by_request_id`/`replay`/`confirm_not_dispatched`/`cancel`；
  - 不驱动真实派发，除非后续获得独立授权与验收；
  - 不把 M4 `OPEN` 项当作已验收。

### D3：Phase 2 进行中的 M4 证据边界

- Phase 2 进行期间保留 [M4 验收矩阵](../recovery/m4-acceptance-matrix.md) 作为验收证据；M4 未完成的 R 项不能用于宣称 Phase 2 完成。
- Phase 2 完成条件仍按 long-term-architecture 的 Session/权限/真实 Runtime 等要求执行；本 ADR 不降低、不替代那些条件。

## 维护者裁决（2026-12-30）

维护者 FeiSaMa 明确“正式启动”，裁决：

1. **Phase 2 进入资格成立**（D1）；正式启动 Phase 2，当前进入 M5-S1。
2. 接受 **M5-S1 Session Metadata / Checkpoint 最小切片**，验收边界严格限定为：
   - 创建、查询稳定的 `session_id`；
   - 创建具有明确身份的 Session Checkpoint；
   - 持久化记录与幂等、冲突检测；
   - 会话恢复不隐式切换 Workspace Snapshot；
   - 缺失、损坏或无法确认的状态 fail-closed；
   - 测试、契约文档与独立 Critic 审查。
   - **暂不实现**完整 Session Tree、Memory、模型路由及自建 Runtime。
3. 接受 Phase 2 执行路线：
   - **M4**：补齐剩余不变量与正式验收（`PARTIAL`，剩余问题并行追踪；凡涉及真实派发所需的安全与一致性保证，必须在真实执行前解决）；
   - **M5-S1**：Session Metadata / Checkpoint（`NEXT`，本轮启动）；
   - **M5-S2**：Deny-first / 三态审批（`PLANNED`）；
   - **M5-S3**：外部执行最小接线（`PLANNED`）；
   - **Phase 2**：完整平台闭环验收，含自带与外部执行路径（`PENDING`）。
4. M6/M7 预研继续独立推进，不阻塞、不混入 M5-S1 验收；adapter 尚不支持的恢复能力保持不可用。
5. M5-S1 可立即启动；PR #175/#176 按正常评审流程推进，不阻塞 M5-S1 分支工作。

## 非声明

- 本 ADR 已 Accepted；正式启动 Phase 2 / M5-S1，但不声明 M4、Phase 2 或 M5-S1 完成；M4 剩余项仍按验收矩阵跟踪。
- 不修改 kernel、schema、protocol 或既有 Accepted ADR 的结论正文。
- 不授权真实派发、模型调用、外部副作用或 adapter 能力声明；不把本地记录层证据当作独立复核或真实执行证明。
- 不替代维护者裁决台账或 M4 正式验收。

## 被否决的备选方案

| 方案 | 未采用原因 |
| --- | --- |
| 等 M4 全部 R1–R16 完成才进入 Phase 2 | 误把实现完成当作进入条件：roadmap 的 Phase 2 进入条件只要求 Phase 1 完成且 Run–Snapshot 绑定语义已有书面决定；M4 剩余项（R7/R12/R15 等）可继续并行跟踪，且 adapter 不支持的恢复能力按维护者指令保持不可用，不应长期阻塞 M5。 |
| 先做完整自建 Runtime 或实现 adapter 全能力矩阵 | 超出最小切片授权，重陷类似 Phase 1 的长周期；未验证能力不得假装支持；按 ADR-0032，M5 优先外部执行路径与治理连接的最小闭环。 |
