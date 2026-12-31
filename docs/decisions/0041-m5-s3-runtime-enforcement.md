# ADR-0041：M5-S3 运行时执行治理——Authorization Gate、一次性授权消费、隔离执行边界与外部 Harness 最小接线（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-31；六项裁决全部 ACCEPT 并附约束）。S3a 合并 `19c28c7` 并验收关闭；S3b 合并 `4050b4b` 并正式关闭（CLOSED）。S3c 已合并 `0e18434`（PR #183），ThinkPad 四步验收已完成。S3d 已合并 `89388cd`（PR #184，CI 7/7）。**M5-S3 CLOSED（2026-12-31）**（见[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。真实模型调用与外部副作用仍未授权。历史状态：S3d 合并前为 IN PROGRESS/PARTIAL。 |
| 日期 | 2026-12-31 |
| 基线 | `e01efbe`（`main`，M5-S2 合并后；分支 `work/m5-s3-runtime-enforcement`） |
| 关联 | [ADR-0038](0038-phase2-entry-and-m5-slice.md)、[ADR-0039](0039-session-metadata-checkpoint.md)、[ADR-0040](0040-permission-evaluator-approval-store.md)、[ADR-0033](0033-m4-run-binding-minimal-slice.md)–[ADR-0037](0037-real-closure-verification.md)、[ADR-0023](0023-permissions-sandbox.md) |

## 背景

从 M5-S3 开始，molt 第一次真正介入 Agent 的执行行为。P0/P1、M4（Run Binding / Descriptor / Dispatch Intent）、
M5-S1（Session/Checkpoint）、M5-S2（权限判定器与持久化审批）都只是记录、校验或判定；M5-S3 要把它们串成一条
**受治理的执行链**：

```
External Execution Request（Miyu / OpenCode / Codex）
  → Session：确认会话与主体身份
  → Run Binding：核验固定 Snapshot 与有效引用
  → Execution Descriptor：核验执行端、配置及输入完整性
  → Permission Enforcement：重新判定权限，核验并消费审批
  → Dispatch Intent：持久化原请求身份与执行意图
  → Isolated Runtime / Adapter：受授权的实际执行
  → Execution Receipt / Evidence：终态记录、证据关联、未知结果恢复
```

这是 Phase 2 中**风险最高**的切片：若干记录模块组合起来不等于执行安全。`permissions.evaluate()` 只是判定，
**不是安全边界**；真正的约束必须落实在执行层。本 ADR 以执行授权边界与故障语义为第一优先，不追求功能数量。

## 切片拆分（四个连续切片，逐片独立验收）

| 切片 | 交付 | 执行边界 | 退出条件 |
|---|---|---|---|
| **S3a** Runtime Authorization Gate | 统一执行前检查入口：Session/Run/Snapshot/Descriptor 关联一致性、当前策略与审批策略摘要、主体/动作/资源/载荷摘要、审批有效性/过期/已消费状态 | **纯离线，不执行** | 门禁判定可独立复算；缺失任一前置条件均拒绝；无任何适配器/网络/执行调用 |
| **S3b** 一次性授权消费与隔离执行边界 | 审批一次性持久化消费；消费与 Dispatch Intent 的崩溃恢复协调；symlink/路径替换/TOCTOU 防护；执行环境隔离与资源范围限制 | **合成任务** | 竞争消费只有一个赢家；崩溃各窗口可恢复且 fail-closed；隔离边界有真实测试 |
| **S3c** 外部 Harness 最小接线 | 首个执行端 **OpenCode**（复用已有 Adapter 与 P1 隔离运行经验）：受控工作区读取固定 Snapshot 并返回可核验摘要；随后只读允许、明确拒绝、人工审批单次写入、中断/未知结果 | **真实 Harness、受控任务** | 每步有可核验回执与证据；未验证能力被调用时 fail-closed |
| **S3d** 故障注入、证据与恢复验收 | 组合行为验收（见 D6） | 端到端验证 | 组合场景全部通过并持久化证据；不声明超出证据的能力 |

## 决定

### D1：统一执行前门禁（S3a，纯离线）

门禁接收 `ExecutionRequest`（`subject_id`、`session_id`、`checkpoint_id`、`run_id`、`action`、`resources`、
`run_ref`、`approval_id`、`policy_digest`、`rules`、`now` 等）并**只读**核验以下全部前置条件，逐项返回
可复算的检查结果与原因码；任何一项缺失、不可读、损坏或不一致 → **拒绝**（fail-closed），不返回部分成功，
不得向 Adapter 发出请求：

1. **Session 与主体**：`session_id` 存在且结构有效（M5-S1）；`session_id` 与 run / checkpoint 引用一致；
   主体身份来自可信入口（M5-S2 保留边界：调用者身份无独立认证，本切片不夸大）。
2. **Run Binding 与 Snapshot**：`run_id` 存在有效 Binding（M4）；固定 Snapshot 的 `content_digest` / 引用与
   提交材料核验一致；Session checkpoint 的 `workspace_snapshot`（若有）与 Binding Snapshot 一致；
   缺失/无法核验 → 拒绝（对应 ADR-0035 五项不变量）。
3. **Execution Descriptor**：Descriptor 关联唯一有效 Binding、无静默替换；`evaluate` 的全部必需输入
   `available`；任何 `unavailable` / `indeterminate` → 拒绝。
4. **Permission 重新判定**：用当前 `rules` 重新 `evaluate()`（M5-S2 语义：显式 deny 全局优先、空规则
   默认 deny、多资源 `deny > ask > allow`）。
5. **审批绑定**：存在 `APPROVED` 的 `approval_id`；`policy_digest` 等于当前策略摘要；`request_digest` 与
   主体/动作/资源/载荷一致；**未过期（`now < expires_at`）**、**未消费**、未被撤销；`approver_id` 合法。
6. **结果**：门禁返回结构化 `AuthorizationDecision`（`allowed`、原因码、逐项检查结果、绑定摘要、
   `dispatch_request_id` 派生输入），且**不**包含任何执行副作用。

**维护者裁决与约束（2026-12-31）：**
- 审批通过不应冻结有效期：**决策时检查有效期，执行授权消费时再次检查有效期**。已批准但过期的审批不可执行，
  需要新的审批。
- **时间必须来自可信控制入口，不能由申请者自行声明**；门禁/库接受注入的 `now` 仅限可信控制入口（测试注入），
  不得由外部请求载荷自报。
- 已过期的 `APPROVED` **不回写或翻转原 `APPROVED` 终态**：审批历史状态与当前可用性分离（可用性由门禁的
  `expires_at`/消费状态/策略摘要计算报告）。

### D2：权限判定 × 审批 × 执行门禁（首版保守范围）

| 权限判定 | 审批 | 执行门禁 |
|---|---|---|
| `DENY` | 任意 | 拒绝 |
| `ASK` | 无、过期或已消费 | 拒绝 |
| `ASK` | 有效 `APPROVED` | 进入后续检查 |
| `ALLOW` | 不适用 | 首版不授权 |

- **`ALLOW` 不直接授权执行**：`allow` 只是策略允许，不是执行授权；首版仅 `ASK` + 有效 `APPROVED` 可通过审批门禁。
- 这是 S3 的保守实现范围，不需要永久废除未来的非交互式授权路径。
- 审批通过（`APPROVED`）也不等于已授权执行；仍须经 D1 门禁与 D3 消费。

### D3：一次性授权消费与持久化顺序（S3b）

**维护者裁决的持久化顺序（2026-12-31）：**

1. 重新核验策略、审批、Binding 与 Descriptor
2. **持久化 Dispatch Intent**
3. **持久化 `consumed`**（绑定原 `dispatch_request_id`）
4. 持久化 `send_started`
5. 真实执行（一次性入口）
6. 终态与回执持久化

约束：
- **`consumed` 是独立事件，不是第四种审批状态**；审批状态仍只有 `PENDING → APPROVED | DENIED`。
- **同一 `approval_id` 只能有一个有效消费关联**；并发竞争只有一个赢家，其余 `already_consumed` 拒绝。
- 消费以原子追加（锁内检查 + 写入 + fsync + 读回校验，沿用 M5-S1/S2 sidecar 规范）记录：`approval_id`、
  `dispatch_request_id`、`consumed_at`、绑定摘要。
- **两条日志之间没有天然原子性**：相同 `dispatch_request_id` 只是关联依据，**不是跨文件事务保证**；
  出现记录缺失、矛盾或一致性无法确认时，必须 **fail-closed**。

**崩溃窗口与恢复行为：**

| 崩溃窗口 | 恢复行为 |
|---|---|
| Intent 已存在，尚未消费 | 重新核验；不得自动派发 |
| 消费已持久化，尚未开始发送 | 保留原请求身份，不自动释放审批 |
| 开始发送后，终态缺失 | `unknown`，禁止盲目重发 |
| 终态已持久化 | 返回原终态 |

- 恢复路径用同一 `dispatch_request_id` 重建/续接 Intent，不换新 ID 盲重试。
- **宁可损失一次执行机会，也不能因为恢复机制存在歧义而产生第二次未经授权的执行。**

### D4：隔离执行边界（S3b，合成任务）

- 不把 `permissions.evaluate()` 或 Harness 对规则的“自觉遵守”当作安全边界；真实约束在执行层。
- **TOCTOU / symlink / 路径替换**：执行前与执行时都以目录 fd / `O_NOFOLLOW` 等相对方式重验资源；
  声明资源与实际资源不一致 → 拒绝并记证据；路径规范化只能防词法错觉，不能替代真实边界。

**维护者裁决：S3b 首版仅支持足够狭窄的隔离场景：**
- 固定 Snapshot 只读挂载；
- 独立临时工作目录与 `HOME`/`XDG`；
- 禁止外部网络与凭据继承；
- 限制文件访问范围、执行时间和资源消耗；
- 确认执行对象与授权对象一致，避免路径替换；
- 隔离机制不可用时返回 `sandbox_unavailable`，**不降级为宿主机直接执行**。

### D5：S3c 真实 Harness 最小接线与最小回执

- 首个执行端 **OpenCode**：复用既有 Adapter 与 P1 隔离运行经验，不并行接入所有 Harness。
- 首个任务尽可能简单：在受控工作区读取固定 Snapshot，返回可核验的文件摘要。
- 之后逐步增加：① 允许的只读操作；② 明确拒绝的操作；③ 经人工审批的单次写入；④ 执行中断与未知结果。
- 只调用已验证的 Adapter 能力；未验证的恢复能力（`query_by_request_id` / `idempotent_replay` /
  `confirm_not_dispatched` / `cancel` 等）被调用时 fail-closed（`capability_unverified`）。
- **不承诺跨外部系统的恰好一次执行**；外部结果未知走 Intent `unknown/possibly_sent` 保守恢复与证据关联。

**维护者裁决：首个回执至少涵盖：**

| 类别 | 字段 |
|---|---|
| 关联身份 | `run_id`、`session_id`、`dispatch_request_id`、`approval_id` |
| 输入身份 | `snapshot_id`、`descriptor_digest`、`policy_digest`、`request_digest` |
| 执行身份 | `executor_ref`、`adapter_ref`、`sandbox_receipt_ref` |
| 结果 | `status`、`exit_code`、`output_digest` |
| 时间 | `started_at`、`finished_at` |
| 证据 | `evidence_refs` |

- 必须**明确字段缺失时的判定语义**（缺字段/不可核验不得当作通过）。
- 回执记录的是**观察事实**，不自动构成独立真实性证明。

### D6：S3d 组合行为验收（故障注入与恢复）与开发纪律

至少覆盖维护者 2026-12-31 列出的组合场景：

1. 审批通过后、执行前策略发生变化 → 旧批准失效、执行被拒；
2. Run 建立后活动 Snapshot 切换 → 门禁拒绝或要求重新绑定；
3. 两个执行者竞争同一个一次性授权 → 只有一个成功，另一个被拒且不产生副作用；
4. Intent 持久化前后进程崩溃 → 各窗口按原 `dispatch_request_id` 恢复，语义明确、不换 ID 盲重试；
5. 外部执行结果未知 → 保守 `unknown/possibly_sent`，可查证时收敛，不自动重放；
6. 未验证的 Adapter 恢复能力被调用 → 明确拒绝（不静默降级、不自动换端）；
7. 实际资源与声明资源不一致 → 拒绝并记录证据。

**开发与集成纪律（维护者裁决）：**
- 四片各自独立分支 → Build → Critic → CI → Merge：
  - `S3a · Authorization Gate`；`S3b · Consumption & Isolation`；
  - `S3c · External Harness`；`S3d · Integrated Verification`。
- **每片合并并建立新 main 基线后，再启动下一片，不积累依赖分支。**
- 初始授权仅覆盖 S3a 离线实现。后续授权见 ADR-0042、ADR-0043 和 ADR-0044。S3c 限无模型接线，S3d 限组合验收。真实模型调用与外部副作用仍未授权。

### D7：非目标（明确不做）

- 不建设完整自有 Agent Runtime；不实现智能 Provider Router；不提前引入 Memory 或自动优化；
- 不追求所有 Adapter 的完整恢复能力；不承诺跨外部系统的恰好一次执行；
- 不让优化目标覆盖权限与审批约束；
- 不改 kernel/schema/protocol 业务边界；不声明 M5 或 Phase 2 验收完成（Phase 2 完整验收仍需
  Session 分叉、恢复、自带执行路径等既定条件）。

## S3b 前置不变量与消费账本补充裁决（维护者 FeiSaMa，2026-12-31）

以下三条是 **S3b 的前置不变量**（非 S3a 合并阻塞项）；S3b 实现与验收必须逐条满足，缺失或无法核验一律 fail-closed：

1. **Session–Run 身份绑定**：相同 Snapshot 不代表相同 Session。S3b 必须建立并持久化**明确的 Session↔Run 身份关联**
   （不能仅由 checkpoint 的 `workspace_snapshot == binding.snapshot` 推断）；S3a 仅以此等式作为最小关联并在文档中保留限制。
2. **审批与执行对象绑定**：审批必须约束**具体 Run、Execution Descriptor 及实际输入**（含 descriptor digest、
   snapshot、`request_digest`、`policy_digest` 等），不能仅依赖调用方声明；门禁/消费记录须与同一执行对象对齐。
3. **消费账本完整性**：必须能区分“账本**首次不存在**”与“**历史账本丢失**/被删除/截断”，防止已消费审批被重新使用
   （例如持久化初始化锚点/代数，或由 Dispatch Intent/Receipt 反查一致性）。

**独立消费账本裁定**：接受将消费记录放在独立的
`<workspace>/permission-state/consumptions.jsonl`（`molt.approval-consumption/1` 独立哈希链事件账本），
**不**采用在 `approvals.jsonl` 内追加 `consumed` 事件的做法；`consumed` 仍是独立事件，不是审批的第四种状态。
须在 S3b 契约中明确其：
- **一致性**：与 `approvals.jsonl`、`run-state/intents.jsonl` 及回执的交叉校验；记录缺失、矛盾或无法确认时 fail-closed；
- **持久化顺序**：与 D3 一致（重新核验 → 持久化 Dispatch Intent → 持久化 `consumed` 绑定原 `dispatch_request_id`
  → 持久化 `send_started` → 真实执行 → 终态与回执持久化）；
- **崩溃恢复语义**：按 D3 崩溃窗口表；同 `dispatch_request_id` 只是关联依据，不是跨文件事务保证；
  “宁可损失一次执行机会，也不能因为恢复机制存在歧义而产生第二次未经授权的执行”。

**验收状态**：M5-S3a 已合并 `19c28c7` 并验收关闭（独立 Critic 两轮 + 定向 Critic 修复；CI 12/12）；
S3b 已合并 `4050b4b` 并正式 CLOSE；S3c 已合并 `0e18434`（PR #183），ThinkPad 四步验收已完成；S3d 已合并 `89388cd`（PR #184，CI 7/7），**M5-S3 CLOSED**（2026-12-31，见[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。真实模型调用与外部副作用仍未授权。

## 非声明

- 本 ADR 为 Accepted 设计契约，不构成实现或验收声明；不改变任何已接受 ADR 的结论。
- 不声明 `permissions.evaluate()` 是安全边界；不声明身份认证、跨系统恰好一次执行或完整 Session Tree。
- 可查询的 commit/build identity 仍为后续改进项，不阻塞本切片设计。

## 修订记录

| 日期 | 基线 | 修订内容 | 来源 |
|---|---|---|---|
| 2026-12-31 | `e01efbe` | 初稿 Proposed：目标架构、四切片、开放项 | 维护者 FeiSaMa 2026-12-31 方向 |
| 2026-12-31 | `e01efbe` | 六项裁决 ACCEPT 并写入约束：D1 有效期双检查与可信时间；D2 门禁表；D3 持久化顺序（Intent → consumed → send_started）、consumed 独立事件与崩溃窗口表；D4 狭窄隔离清单；D5 回执字段表；D6 独立分支与顺序交付；仅授权 S3a 离线实现 | 维护者 FeiSaMa 2026-12-31 裁决 |
| 2026-12-31 | `19c28c7` | S3a 合并并验收关闭；补记 S3b 三条前置不变量（Session–Run 身份绑定、审批绑定具体 Run/Descriptor/实际输入、消费账本区分首次不存在与历史丢失）与独立 `consumptions.jsonl` 账本裁定（一致性、持久化顺序、崩溃恢复语义）；M5-S3 整体仍 PARTIAL，S3b 未授权 | 维护者 FeiSaMa 2026-12-31 裁决 |
| 2026-12-31 | `89388cd` | S3d 合并（PR #184，CI 7/7）；M5-S3 CLOSED（S3a–S3d 全部合并；真实模型/外部副作用等限制保留） | 维护者 P2-0 裁决 / M5-S3 关闭记录 |
