# ADR-0043：M5-S3c 真实 Harness 最小接线——OS 级隔离、OpenCode 单 Adapter、受控任务与持久化回执（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-31；Q1–Q6 全部裁决：Q4/Q5/Q6 ACCEPT，Q1/Q2/Q3 ACCEPT WITH CONSTRAINTS）。S3c 已合并 `0e18434`（PR #183），ThinkPad 四步验收已完成。S3d 已合并 `89388cd`（PR #184），M5-S3 CLOSED（2026-12-31，[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。真实模型调用与外部副作用仍未授权。 |
| 日期 | 2026-12-31 |
| 基线 | `4050b4b`（`main`，S3b 合并并正式 CLOSE；分支 `work/m5-s3c-opencode`） |
| 关联 | [ADR-0041](0041-m5-s3-runtime-enforcement.md)、[ADR-0042](0042-m5-s3b-consumption-isolation.md)、[ADR-0023](0023-permissions-sandbox.md)（D6 bwrap 基线）、[ADR-0037](0037-real-closure-verification.md)、`docs/operations/p1-agent-scope.md`、`docs/operations/harness-adapters.md` |

## 背景

S3a（离线门禁，`19c28c7`）与 S3b（一次性消费与合成隔离，`4050b4b`）均已合并并正式 CLOSE；M5-S3 仍 **PARTIAL**（提交时状态）。后续 2026-12-31：S3c/S3d 已合并，M5-S3 **CLOSED**（[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。
S3c 从“合成任务”转向**真实 Harness 最小接线**，保持最小切片，不扩大 Runtime 实现范围。在**同一个 PR** 内按序推进：

| 顺序 | 交付内容 | 验收重点 |
|---|---|---|
| 1 | OS 级隔离环境及能力探测 | 文件系统、进程、网络、凭据隔离；子进程同样受约束 |
| 2 | OpenCode 单一 Adapter 最小接线 | 不绕过 S3a/S3b 授权链 |
| 3 | 真实受控任务（无模型路径） | 固定 Snapshot 读取、拒绝越权、审批单次写入、中断 |
| 4 | 持久化执行回执与证据核验 | 独立核验输入、输出、终态及证据 |
| 5 | 独立 Critic → CI → 人工裁决 → Merge | 前一步关键测试通过后再推进下一步 |

## 决定

### D1：OS 级隔离环境（先于任何真实派发；Q1 ACCEPT WITH CONSTRAINTS）

- 首选 **bwrap**（ADR-0023 D6 基线），但**不是永久绑定的唯一隔离后端**；隔离后端以能力探测与平台实现验收为准。
- 隔离配置：
  - **文件系统**：系统目录只读绑定；固定 Snapshot 以只读导出的形式暴露；`/tmp` 独立 tmpfs；独立 `HOME`/`XDG_*`（`0700`）；
    唯一可写目录为本次受控工作目录（如经审批的单次写入目标）。
  - **进程**：`--die-with-parent --new-session --unshare-pid --unshare-ipc --unshare-uts --unshare-cgroup`。
  - **网络**：默认 `--unshare-net`；真实模型调用如获单独授权，只开放明确授权的模型通信路径，不继承宿主机全网络。
  - **凭据**：`--clearenv` + 最小白名单（`PATH`/`LANG` 等）；不继承 `*_KEY`/`*_TOKEN`/`AWS_*`/`SSH_*`。
- **能力探测**：真实派发前探测 OS 隔离原语可用性；不可用 → `sandbox_unavailable` 拒绝，**禁止宿主机裸执行**。
- **必须验证子进程同样受到隔离约束**（不只检查主进程）：由沙箱内派生的子进程验证 namespace/文件系统/网络/凭据约束。
- 产生 sandbox 回执（隔离配置摘要 + `sandbox_receipt_ref`），随执行回执持久化。
- **约束（裁决）**：
  - Router 的 masked `/proc` 问题不应成为 S3c 整体阻塞项；可在具备条件的 **ThinkPad 或独立测试宿主**完成真实验收；
  - 不为了通过测试而降低宿主机安全配置；
  - **在 ThinkPad 上通过验收，不代表 Router 已具备真实执行资格**：平台实现验收与实际部署环境的能力验证需分开记录。

### D2：OpenCode 单一 Adapter 最小接线（不绕过 S3a/S3b 授权链）

- **只接 OpenCode**：复用现有 `adapters/opencode`（L1/L2）与 P1 隔离运行经验；不接 Codex、DSH、Miyu 原生 Runtime，不建 Provider Router。
- 调用链固定：`S3a gate（session-run 绑定、approval v2 execution_object_digest、消费账本/锚点）`
  → `S3b AuthorizationCoordinator（Intent → consumed → send_started）`
  → `OS 级隔离沙箱内真实运行 OpenCode` → `终态 + 持久化回执`。**任何真实派发不得绕过 S3a/S3b**。
- 只调用已验证 Adapter 能力；`query_by_request_id` / `idempotent_replay` / `confirm_not_dispatched` / `cancel`
  保持 unavailable；调用即 fail-closed（`capability_unverified`），不静默降级、不自动换端。
- `adapter_ref` / `executor_ref` 固定到实际 Adapter 制品标识（tagged artifact digest），不凭版本字符串。

### D3：无模型路径四步验收（Q2 ACCEPT WITH CONSTRAINTS）

| 场景 | 预期结果 |
|---|---|
| 读取固定 Snapshot 并计算摘要 | PASS，可独立复算 |
| 尝试越权访问 | DENIED |
| 经 S3a + S3b 审批后单次写入 | PASS，仅限临时工作区 |
| 开始派发后中断且缺失终态 | UNKNOWN，不自动重放 |

**约束（裁决）**：
- 必须**实际运行 OpenCode**，不能用 mock Adapter 结果替代真实 Harness 证据；
- 若某项操作在无模型模式下无法由 OpenCode 实际触发，**诚实标记为未验证**；辅助程序的测试结果不能冒充 OpenCode 执行结果；
- 写入**仅限临时工作区**，不修改固定 Snapshot、活动版本或 Miyu 正在使用的配置。

### D4：持久化执行回执与证据（Q3 ACCEPT WITH CONSTRAINTS）

- 新增独立持久化回执账本：`run-state/execution-receipts.jsonl`，`format = "molt.execution-receipt/1"`，
  canonical JSON + LF 哈希链、`0700/0600`、flock、fsync+读回、幂等与损坏检测（沿用现有 sidecar 机制）。
- 回执至少包含：

| 类别 | 字段 |
|---|---|
| 身份 | `run_id`、`session_id`、`dispatch_request_id`、`approval_id` |
| 输入 | `snapshot_id`、`descriptor_digest`、`execution_object_digest`、`policy_digest`、`request_digest` |
| 执行环境 | `executor_ref`、`adapter_ref`、`sandbox_receipt_ref` |
| 结果 | `status`、`exit_code`、`output_digest` |
| 时间 | `started_at`、`finished_at` |
| 证据 | `evidence_refs` |

- 每字段明确**缺失时的判定语义**（缺字段/不可核验不得当作通过）；回执是**可核验的观察记录，而不是独立真实性证明**。
- **四项冻结不变量（裁决）**：
  1. **同一 dispatch 的最终回执唯一**：同载荷幂等、异载荷冲突；
  2. 回执与**消费、Intent、终态记录**必须相互核验（矛盾/缺失 fail-closed）；
  3. **执行完成但回执持久化失败**：不得报告完整验收成功，也**不得自动重新执行**；
  4. **不保存 API Key、认证凭据等敏感材料**。
- 提供只读查询与独立复算材料（输入快照摘要、输出摘要、证据引用），供 S3d 与 M6 独立验证者复算
  `approval v2 execution_object_digest ↔ consumption v2 ↔ intent/dispatch_request_id ↔ receipt` 链条。

### D5：真实模型调用（Q4 ACCEPT；当前不授权）

- S3c 实现与验收范围为**无模型路径**（隔离、接线、受控任务、回执）；**当前不授权真实模型调用**。
- 无模型验收通过后，再由维护者决定：固定任务及输入数据；指定 provider、key、model；Token 与费用上限；
  超时与最大请求次数；允许的数据传输范围与网络路径。
- **禁止自动切换 provider、自动追加预算或失败后盲目重试。**

### D6：双层越权拒绝（Q5 ACCEPT，强制验收条件）

| 层 | 职责 | 要求 |
|---|---|---|
| 治理层 Policy · Approval · Gate（S3a/S3b） | 拒绝未经授权的请求，避免进入执行层 | 单独测试 |
| OS 隔离层 Namespace · Filesystem · Network | 即使请求已获准，也无法访问边界之外的资源 | 单独测试 |

- **两层分别测试，互不替代**：仅证明门禁拒绝了越权请求，不能证明 OS 沙箱有效；沙箱有效也不能替代权限与审批机制。

### D7：开发与合并纪律（Q6 ACCEPT）

- 单 PR、四步递进：① OS 隔离及能力探测 → ② OpenCode Adapter 最小接线 → ③ 无模型受控任务验收 → ④ 回执持久化与证据核验
  → ⑤ 独立 Critic → CI → 人工裁决 → Merge；**前一步关键测试通过后再推进下一步**。
- 机械治理继续交给 `molt-gov`，不为每个内部步骤单独建立 PR。

### D8：非目标

- 不接其它 Harness、不建统一 Provider Router 或自有 Runtime；不追完整恢复能力；不承诺跨系统恰好一次；
- 不授权真实模型调用/外部副作用；S3d 由 ADR-0044 单独授权；不改 kernel/schema/protocol；不声明 M5-S3/M5/Phase 2 验收完成。

## 非声明

- 本 ADR 为 Accepted 设计契约，不构成实现或验收声明；不改变已接受 ADR 的结论。
- S3c 四步验收见[接线记录](../operations/opencode-wiring.md)。不声明 M5-S3 完成或 Phase 2 验收；不声明存在通用 OS 沙箱或跨系统恰好一次执行。
- S3b 的两个已知限制保留（跨文件一致性限当前 Run；`intent_unconsumed` 保守拒绝），不重新作为 S3c 阻塞项。

## 修订记录

| 日期 | 基线 | 修订内容 | 来源 |
|---|---|---|---|
| 2026-12-31 | `4050b4b` | 初稿 Proposed：D1–D6 与开放项 Q1–Q6 | 维护者 FeiSaMa 2026-12-31 方向 |
| 2026-12-31 | `4050b4b` | Q1–Q6 裁决写入：Q1 bwrap 首选非永久唯一后端、子进程隔离验证、ThinkPad/独立宿主验收与 Router 能力分开记录、sandbox_unavailable 不降级；Q2 四步矩阵+真实 OpenCode 不得 mock 替代+无法触发须诚实标未验证+写入仅临时工作区；Q3 回执账本字段与四项冻结不变量；Q4 真实模型调用当前不授权、后续授权边界；Q5 双层越权拒绝分别测试；Q6 单 PR 四步递进+Critic+CI+人工裁决 | 维护者 FeiSaMa 2026-12-31 裁决 |
| 2026-12-31 | `89388cd` | S3d 合并（PR #184），M5-S3 CLOSED；限制保留 | M5-S3 关闭记录 |
