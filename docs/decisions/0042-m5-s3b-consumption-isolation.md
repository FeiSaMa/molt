# ADR-0042：M5-S3b 一次性授权消费与隔离执行边界（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-31；Q1–Q6 全部裁决：Q1/Q2/Q4/Q6 接受，Q3/Q5 附条件接受）。**S3b 已合并 `4050b4b` 并正式 CLOSE（2026-12-31）**；两项已知限制（跨文件一致性限当前 Run；`intent_unconsumed` 保守拒绝/无续接）保留。S3c 已合并 `0e18434`（PR #183），ThinkPad 四步验收已完成；S3d 已合并 `89388cd`（PR #184），M5-S3 CLOSED（2026-12-31，[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。真实模型调用与外部副作用仍未授权。历史状态：S3d 合并前 M5-S3 为 PARTIAL。 |
| 日期 | 2026-12-31 |
| 基线 | `23aa150`（`main`，S3a 合并并验收关闭后；分支 `work/m5-s3b-consumption-isolation`） |
| 关联 | [ADR-0041](0041-m5-s3-runtime-enforcement.md)（Accepted，含 S3b 前置不变量补充裁决）、[ADR-0040](0040-permission-evaluator-approval-store.md)、[ADR-0039](0039-session-metadata-checkpoint.md)、[ADR-0033](0033-m4-run-binding-minimal-slice.md)–[ADR-0037](0037-real-closure-verification.md) |

## 背景

S3a（离线只读 Authorization Gate）已合并 `19c28c7` 并验收关闭；M5-S3 整体仍 **PARTIAL**（提交时状态）。后续 2026-12-31：S3c/S3d 已合并，M5-S3 **CLOSED**（[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。
S3b 要实现 ADR-0041 D3/D4：**一次性授权消费**、**消费与 Dispatch Intent 的崩溃恢复协调**、
**symlink/路径替换/TOCTOU 防护**与**狭窄的隔离执行边界**（仅合成任务；真实 Harness 属 S3c）。

维护者 2026-12-31 补充的三条 **S3b 前置不变量**必须在本切片逐条满足，缺失或无法核验一律 fail-closed：

1. **Session–Run 身份绑定**：相同 Snapshot 不代表相同 Session，必须建立明确身份关联。
2. **审批与执行对象绑定**：审批必须约束具体 Run、Execution Descriptor 及实际输入，不能仅依赖调用方声明。
3. **消费账本完整性**：必须区分“账本首次不存在”与“历史账本丢失”，防止已消费审批被重新使用。

并接受独立 `<workspace>/permission-state/consumptions.jsonl` 账本（不是 approvals 的第四种状态），
要求明确其一致性、持久化顺序与崩溃恢复语义。

## 决定

### D1：Session–Run 身份绑定（Q1 接受）

- 新 sidecar：`<workspace>/run-state/session-bindings.jsonl`（在已保留的 `run-state/` 内），
  `format = "molt.session-run-binding/1"`，canonical JSON + LF 独立哈希链，`0700/0600`、flock、fsync+读回、
  短写回滚、上限与损坏不追加，沿用现有 sidecar 规范。
- 记录字段：`format`、`event="bound"`、`session_id`、`checkpoint_id`、`run_id`、`scope`、
  `snapshot`、`content_digest`、`binding_record_digest`、`descriptor_record_digest`、`created_at`、`provenance`、
  `seq`、`prev`。
- 约束（在当前 workspace/scope 内）：
  - `run_id` 唯一归属；**同一 Session、Checkpoint 可以产生多个 Run**；
  - **同一 Run 不允许重新绑定到其他 Session 或 Checkpoint**；
  - 同载荷重复提交幂等，异载荷冲突；
  - 关联记录必须包含对应 Binding 的摘要（`binding_record_digest`、`descriptor_record_digest`、`snapshot` 等），
    不仅是 `run_id` 字符串。
- 写入前校验 session/checkpoint 存在且属于该 session、checkpoint `workspace_snapshot`、binding `snapshot`、
  `content_digest` 一致、descriptor 关联该 binding 且全部 available；缺失/不一致/损坏 fail-closed。
- S3b 门禁/消费**要求与当前 (session, checkpoint, run, binding, descriptor, snapshot) 全部一致的显式绑定记录**；
  不再仅凭 snapshot 相等放行。不修改已冻结的 Binding v1。

### D2：审批 ↔ 执行对象绑定——`molt.approval/2`（Q2 方案 A 接受）

- 新版本审批记录 `molt.approval/2`：在 v1 字段基础上**新增必填不可变字段 `execution_object_digest`**。
- `execution_object_digest` 覆盖（至少）：
  - `scope`、`subject_id`、`session_id`、`checkpoint_id`、`run_id`；
  - `snapshot` 及 `content_digest`；
  - `binding_record_digest` 与 `descriptor_record_digest`；
  - 规范化后的实际执行输入（`action`、`resources`、`run_ref` 等）；
  - `request_digest`、`policy_digest`。
- **摘要必须由可信控制入口根据实际核验材料计算，不能直接相信申请者提交的摘要**；门禁/消费用当前核验结果重算并与
  已持久化值比对，不一致 → `execution_object_mismatch` fail-closed。
- 兼容性裁决：
  - `/1` 历史审批**仍可查询**；
  - `/1` **不具备 S3b 执行授权资格**（`execution_eligible=False` / 门禁拒绝）；
  - **不允许自动将 `/1` 升级为 `/2` 的已批准记录**；必须重新申请并审批具体执行对象；
  - 版本化解析：按版本各自**精确字段集合**校验（v1/v2 分开），不能给 v1 记录加字段。

### D3：消费账本写入端、完整性锚点与崩溃恢复（Q3 附条件接受）

- 账本：`<workspace>/permission-state/consumptions.jsonl`，`format = "molt.approval-consumption/2"`（见 D4/Q4）。
  写入以排他 flock + 原子追加（读回、fsync 目录与文件、短写回滚）完成。
- **一次性**：锁内检查该 `approval_id` 无既有消费且最新状态 `APPROVED`、未过期（`now < expires_at`，可信控制入口时间）；
  然后写入消费记录（绑定原 `dispatch_request_id` 与 `execution_object_digest`）。并发两个执行者只有一个赢家，
  另一方 `approval_consumed` 拒绝且不产生副作用。
- **初始化锚点** `permission-state/consumption-anchor.json`（`0700/0600`、单文件、canonical JSON，
  `format="molt.approval-consumption-anchor/1"`）。锚点至少包含：
  - **账本身份**（`ledger_id`：标识该账本实例的不可变 ID）；
  - **已知持久化序号**（`last_seq`）；
  - **已知末端记录摘要**（`last_record_digest`）；
  - 以及 `genesis_digest`（账本首条 `prev` 的锚）与 `created_at`。
- **账本状态判定表**：

  | 账本状态 | 处理方式 |
  |---|---|
  | 尚未初始化（无锚点、无账本） | `consumption_uninitialized`，拒绝 |
  | 已初始化且账本完整（锚点的 `last_seq`/`last_record_digest`/`ledger_id` 与账本一致） | 正常校验 |
  | 锚点存在但账本缺失 | `consumption_history_lost`，拒绝 |
  | 账本存在但锚点缺失 | 不一致（`consumption_inconsistent`），拒绝 |
  | 链损坏或尾部记录丢失（含“完整尾部记录被删除”：账本末端摘要/序号与锚点不符） | 拒绝（`consumption_history_lost` / `consumption_inconsistent`） |

- **仅初始化锚点不足以证明历史完整性**：哈希链本身发现不了若干完整尾部记录被删除，因此锚点必须记录已知
  `last_seq` 与 `last_record_digest`，并在每次成功追加后**同步更新锚点**（写账本 → fsync → 更新锚点 → fsync；
  以账本为准，锚点必须不超前于账本）。
- **账本与锚点不是原子更新**，必须规定保守恢复行为：两者不一致时**一律 fail-closed**，只读报告不一致与证据，
  **禁止自动重建空账本后继续消费**，禁止自动“修好锚点后放行”。
- 明确**威胁模型边界**：本切片不解决整个 workspace 被恶意回滚/整目录快照回退的问题；只防账本缺失、截断、
  尾部删除与锚点/账本不一致这类可检测的完整性破坏。
- S3b 同步更新 S3a 的消费检查（读取 v2 账本 + 锚点完整性；S3a 现行“缺失=未消费”的宽松行为被锚点语义取代），
  同步其测试与文档。
- **持久化顺序**（不可交换）：
  1. 重新核验（门禁全部检查，含 Session–Run 绑定与执行对象摘要）；
  2. 持久化 Dispatch Intent（现有 `run-state/intents.jsonl`，同一确定性 `dispatch_request_id`）；
  3. 持久化 `consumed`（本账本 v2，绑定原 `dispatch_request_id` 与 `execution_object_digest`）；
  4. 持久化 `send_started`（现有 `run-state/dispatch-events.jsonl`）；
  5. 真实执行（一次性入口，见 D5）；
  6. 终态与回执持久化（`dispatch-events` 终态；真实回执留 S3c）。
- **崩溃窗口与恢复**（`recover_authorization(run_id)` 纯只读，见 D6）：

  | 崩溃窗口 | 恢复行为 |
  |---|---|
  | Intent 已存在，尚未消费 | 重新核验；不得自动派发 |
  | 消费已持久化，尚未开始发送 | 保留原请求身份，不自动释放审批（不回收、不重置） |
  | 开始发送后，终态缺失 | `unknown`，禁止盲目重发 |
  | 终态已持久化 | 返回原终态 |

- **一致性**：同 `dispatch_request_id` 只是关联依据，不是跨文件事务保证；`intents.jsonl`、`dispatch-events.jsonl`、
  `consumptions.jsonl`、`approvals.jsonl`、`session-bindings.jsonl` 与锚点之间字段缺失、矛盾或无法确认 →
  fail-closed（`authorization_inconsistent`），不得“修一下继续”。
- 原则：**宁可损失一次执行机会，也不能因为恢复机制存在歧义而产生第二次未经授权的执行。**

### D4：消费记录格式升至 `molt.approval-consumption/2`（Q4 接受）

- S3a 仅实现过读取器，正式消费写入器尚未落地，因此直接冻结完整契约：
  `molt.approval-consumption/2` 记录在 v1 字段（`approval_id`、`dispatch_request_id`、`consumed_at`、
  `policy_digest`、`request_digest`、`binding_record_digest`）基础上**新增 `execution_object_digest`**；
  S3a/S3b 读取端按 `/2` 精确字段集合校验（`/1` 消费记录不再视为有效执行授权证据）。
- 链条：`Approval v2（execution_object_digest）→ Consumption v2（同一 execution_object_digest + dispatch_request_id）
  → Execution / Receipt（实际执行对象与证据核验）`，便于未来 M6 沿执行对象摘要独立复算关联关系。

### D5：最小隔离执行边界（Q5 附条件接受，仅合成任务）

- 执行前重新核验实际对象与授权对象一致：以目录 fd 相对路径逐级 `openat(..., O_NOFOLLOW)` 打开，
  比对 `st_dev/st_ino/类型/链接数` 与计划时对象身份，内容摘要与声明一致；符号链接、硬链接替换、路径穿越、
  中间目录被替换、声明与实际行动不一致 → 拒绝并记证据（`resource_mismatch`）。
- S3b **可以**实现并声明：
  - 固定的、可信的**合成任务处理函数**（不接受任意 shell、用户提供的 Python 代码或真实 Adapter 执行）；
  - 基于目录 fd 的资源访问约束；
  - symlink、路径替换、实际资源不一致检测；
  - 独立临时工作目录与 `HOME`/`XDG_*`（`0700`，结束清理）；
  - 执行时间与资源消耗限制（`rlimit`、墙钟超时）；
  - 固定 Snapshot 不可写（只读视图）；
  - env 白名单，不继承凭据（`*_KEY`/`*_TOKEN` 等排除）；不提供网络访问路径。
- **能力声明限制**：`rlimit` 不提供文件系统权限隔离，也不提供网络隔离；目录 fd 只能约束经过该访问接口的操作。
  这**不是**任意代码或外部 Harness 的安全沙箱；需要运行不受信任程序时必须等待 S3c 的 OS 级隔离机制。
- 平台缺少必要原语（`O_NOFOLLOW`/`openat`/目录 fd/rlimit 等）→ `sandbox_unavailable`，**不降级为宿主机直接执行**。
- 与 ADR-0041 D4 协调：本切片的隔离声明严格限定为上述合成任务受控执行，不降低 ADR-0041 D4 已接受的隔离要求，
  也不把本切片当作 S3c 真实 Harness 隔离的替代。

### D6：只读恢复接口（Q6 接受）

- `recover_authorization(run_id)` **纯只读**，只回答“发生过什么、有哪些证据、当前能确认什么”；
  不释放审批、不补写记录、不重放请求、不发起新执行。
- 报告表：

  | 持久化状态 | 恢复报告 | 自动执行 |
  |---|---|---|
  | 无 Intent | 尚未建立执行意图 | 禁止 |
  | 有 Intent，未消费 | 需要重新核验 | 禁止 |
  | 已消费，未 send_started | 授权已消耗，保留原身份 | 禁止 |
  | 已 send_started，无终态 | `unknown / possibly_sent` | 禁止 |
  | 已有终态 | 返回原终态及证据 | 禁止 |
  | 记录矛盾或缺失 | 一致性无法确认 | 禁止 |

### D7：S3b 验收（合成任务，全部本地）

- 两个执行者竞争同一一次性授权 → 只有一个成功，另一个拒绝且无副作用；
- 崩溃窗口注入（Intent 后、consumed 后、send_started 后、终态前）→ 按 D3 表恢复语义，`dispatch_request_id` 不变、不换 ID 盲重试；
- 账本完整性：锚点缺失 → `consumption_uninitialized`；账本缺失/清空/尾部记录删除/篡改首条 prev →
  `consumption_history_lost` 或 `consumption_inconsistent`；账本存在但锚点缺失 → 拒绝；禁止自动重建；
- Session–Run 绑定：缺失/不匹配/冲突/run 重绑到其他 session 或 checkpoint/多 run 混淆 → 拒绝；
- 执行对象摘要：审批/请求/策略/绑定/descriptor/snapshot/content digest/资源任一变化 → `execution_object_mismatch`；
  v1 审批被拒绝（不可执行、不可自动升级）；
- TOCTOU/路径替换：执行前与执行中 symlink 交换、硬链接、中间目录替换；声明与实际行动不一致；
- 隔离：env 无凭据、无网络/任意代码路径、rlimit/超时生效、`sandbox_unavailable` 拒绝不降级；
- 既有 S3a/M5-S1/S2/M4 测试不回归；纯读路径零写盘；三个授权/证明 flag 恒 `False`。

### D8：非目标（本切片不做）

- 不接真实 Harness / 外部服务 / 真实副作用（S3c）；不建自有 Agent Runtime；不追恰好一次；
- 不接受任意 shell/用户 Python/真实 Adapter 执行；
- 不改 kernel/schema/protocol；不声明 M5-S3/M5/Phase 2 验收完成；不开放真实派发。

## 已知限制（实现阶段确认，2026-12-31）

- **跨文件一致性校验范围**：账本整体仍做哈希链、锚点、记录格式与唯一性校验；对**当前 run** 的全部关联记录做
  账本 ↔ approval/intent/dispatch-events/session-binding/锚点交叉校验。无关 run 的异常不阻断当前 run，但不得导致当前 run
  的审批被重复消费；全局一致性审计留给独立审计/故障诊断/M6 证据验收。
- **`intent_unconsumed` 崩溃窗口**：Intent 已持久化但尚未消费后，门禁/协调器以 `intent_already_exists` 保守拒绝，
  不提供自动或受控续接入口（不释放、不重建、不换 ID）；该 run 需人工处置。**“人工处置”不意味着允许人工删除 Intent、
  重置账本或绕过门禁**；未来需要受控续接时另行制定恢复契约。这比 D3 表格“重新核验”更保守，
  符合“宁可损失一次执行机会，也不能产生第二次未经授权执行”。

## 非声明

- 本 ADR 为 Accepted 设计契约，不构成实现或验收声明；不改变已接受 ADR 的结论。
- 不声明 `permissions.evaluate()` 或 S3a 门禁是安全边界；不声明跨外部系统恰好一次执行或独立身份认证。
- 不声明本切片解决整个 workspace 被恶意回滚的问题。

## 修订记录

| 日期 | 基线 | 修订内容 | 来源 |
|---|---|---|---|
| 2026-12-31 | `23aa150` | 初稿 Proposed：D1–D6 与开放项 Q1–Q6 | 设计草案 |
| 2026-12-31 | `23aa150` | Q1–Q6 全部裁决并写入约束：Q1 Session–Run 绑定；Q2 采用 `molt.approval/2` 必填 `execution_object_digest`（v1 可查不可执行、不自动升级）；Q3 锚点含账本身份/已知序号/末端摘要，防尾部删除，非原子失败保守处理，威胁模型边界；Q4 消费记录升 `molt.approval-consumption/2`；Q5 隔离仅限固定合成任务处理函数并严格限定能力声明；Q6 纯只读恢复接口 | 维护者 FeiSaMa 2026-12-31 裁决 |
| 2026-12-31 | `23aa150` | 实现阶段补充“已知限制”：跨文件一致性校验限于当前 run；`intent_unconsumed` 窗口保守拒绝（无续接入口）。并修复首轮 Critic 的低级项（初始化失败清理锚点、回执 `snapshot_id`/`evidence_refs`、`ledger_id` 不一致拒绝、文档标题） | 首轮 DSH Critic 后实现确认 |
| 2026-12-31 | `89388cd` | S3c/S3d 合并，M5-S3 CLOSED；本 ADR 两项已知限制保留 | M5-S3 关闭记录 |
