# ADR-0039：M5-S1 Session Metadata / Checkpoint 最小切片（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-31；设计方向接受）。后续更新：M5-S1 实现已随 PR #177 合并为 `1091529`；本切片合并不声明 M5 或 Phase 2 完成。历史状态：合并前曾暂缓。 |
| 日期 | 2026-12-30 |
| 基线 | `c6ec8fc`（分支 `work/m5-s1-session`；实现位于该工作树） |
| 关联 | [ADR-0038](0038-phase2-entry-and-m5-slice.md)、[ADR-0022](0022-session-tree.md)、[ADR-0033](0033-m4-run-binding-minimal-slice.md)、[session-state](../operations/session-state.md) |

## 背景

[ADR-0038](0038-phase2-entry-and-m5-slice.md) 已由维护者接受，正式启动 Phase 2 / M5-S1，并把 M5-S1 的验收边界限定为：创建、查询稳定的 `session_id`；创建具有明确身份的 Session Checkpoint；持久化记录与幂等、冲突检测；会话恢复不隐式切换 Workspace Snapshot；缺失、损坏或无法确认的状态 fail-closed；测试、契约文档与独立 Critic 审查。完整 Session Tree、Memory、模型路由、自建 Runtime、权限/审批与 Run 派发明确暂不实现。

[ADR-0022](0022-session-tree.md) 记录了长期 Session 树、fork 与文件回退语义，但当前不实现完整树。本 ADR 只提出最小、可独立验证的应用层元数据记录切片，并为会话恢复与文件快照状态之间建立明确边界：**对话/会话检查点不等于文件回退**。

## M5-S1 切片边界

本切片只实现：

- `molt/session_state.py`：独立应用层 sidecar，提供 `SessionStore`；
- 创建、查询稳定的 `session_id`；
- 创建具有明确身份、线性历史与可选不透明 Workspace Snapshot 引用的 checkpoint；
- 追加持久化、幂等返回与冲突拒绝；
- `restore_session` 严格只读地报告目标 checkpoint 与引用，**不切换 Workspace Snapshot**；
- 缺失、损坏、越权、锁忙与结构不一致时 fail-closed；
- 测试、契约文档与后续独立 Critic 审查材料。

本切片不修改 kernel、schema 或 protocol，不改动既有已接受 ADR 的结论，不向 kernel 注入 Session 业务字段。

## 拟议决定

### D1：独立 sidecar、记录格式、哈希链与权限

- 位置：`<workspace>/session-state/sessions.jsonl` 与 `<workspace>/session-state/checkpoints.jsonl`。与 M4 `run-state` 完全分离，不读取或写入 `bindings.jsonl`、`descriptors.jsonl`、`intents.jsonl`。`session-state` 是 `project.json` `files` 的保留路径。
- 权限与类型：`session-state/` 目录必须为当前用户所有的真实目录、模式 `0700`；两文件必须为当前用户所有的普通文件、模式 `0600`、单链接。拒绝 symlink、硬链接、错误 owner、错误权限、错误类型与路径替换。
- 每个文件各自维护独立的 canonical JSON + LF 哈希链：首条 `seq: 1`、`prev: null`；后续 `seq` 连续递增，`prev` 为前一条完整行（含 LF）的小写 hex SHA-256。
- 上限：每文件最多 10,000 条记录、总大小 64 MiB、单行 64 KiB。
- 写入使用非阻塞排他 `flock`，读取使用非阻塞共享 `flock`；写入先读取并完整校验现有链再追加，`fsync` 文件与目录，并从同一 fd 读回完整内容核对等于追加前字节加新行；短写、同步失败或读回不一致截断回滚到追加前实际长度。锁忙统一抛 `SessionBusy`，不归类为损坏。
- `sessions.jsonl` 记录字段：`format="molt.session/1"`, `kind="session"`, `session_id`, `created_at`（UTC ISO 8601）, `provenance`, `seq`, `prev`。
- `checkpoints.jsonl` 记录字段：`format="molt.session-checkpoint/1"`, `kind="checkpoint"`, `checkpoint_id`, `session_id`, `parent_checkpoint_id`（`null` 或 `chk-<uuid>`）, `workspace_snapshot`（`null` 或 `sha256:<64 hex>`，拒绝 `latest`/`active`/分支名/非法摘要）, `created_at`, `provenance`, `seq`, `prev`。

### D2：标识、线性 Checkpoint、幂等与冲突

- ID 严格匹配小写标准带连字符 UUID：`sess-<uuid4>` 与 `chk-<uuid4>`；非法 ID 抛 `SessionInvalid`。`None` 生成新的 UUID4 标识。
- Session：显式 `session_id` 已存在且 `provenance` 相同则幂等返回原记录，不追加、不增长；不同 `provenance` 抛 `SessionConflict` 且保留原记录。
- Checkpoint：`session_id` 必须存在；同一 `checkpoint_id` 已存在且 `session_id`、`workspace_snapshot`、`provenance` 相同，并在调用方提供父节点时父节点相同（调用方未指定父节点时可接受既有父节点）则幂等返回原记录；否则抛 `SessionConflict`。
- 新 checkpoint 的父节点：`parent_checkpoint_id=None` 自动取该 session 当前最新 checkpoint（无 checkpoint 时为 `null`）；显式父节点必须等于该 session 当前最新 checkpoint；跨 session 父节点抛 `SessionInvalid`，非最新父节点抛 `SessionConflict`。每个 session 的 checkpoint 历史保持线性，不支持分叉或树。
- 校验 checkpoint 链及跨文件引用：checkpoint 引用的 session 必须存在；父节点必须存在、属于同一 session 且与追加顺序线性一致。
- `workspace_snapshot` 仅作为不透明 `sha256:<64 hex>` 引用保存，不查询、不写入 kernel 版本状态。

### D3：恢复严格只读，不切换 Workspace Snapshot

- `restore_session(session_id, checkpoint_id=None)` 严格只读。它只完整校验两文件及跨引用，并返回目标 checkpoint 记录与其 `workspace_snapshot` 引用，例如：
  `{"session_id", "checkpoint_id", "checkpoint", "workspace_snapshot", "snapshot_switched": False, "applied": False}`。
- `checkpoint_id=None` 选择该 session 的最新 checkpoint；指定 checkpoint 必须属于该 session，否则抛 `SessionInvalid`。
- 实现不得导入或调用 kernel、`versioning`、`project_cli` 或 `run_intent`，不得修改 workspace 文件、活动指针、kernel 状态或任何 Snapshot 状态，也不得创建任何目录或文件。
- 缺失 session、缺失 checkpoint 或 session 无 checkpoint 时明确 fail-closed，抛 `SessionNotFound`，不返回部分成功结果。
- 真正的文件恢复/前向提交不属于本切片；若未来实现，须另立决策并遵守 ADR-0022 的文件回退边界。

### D4：缺失、损坏、锁忙与无法确认均 fail-closed

- 只读查询（`get_session`、`list_sessions`、`get_checkpoint`、`list_checkpoints`、`restore_session`）不创建 `session-state/` 或任何文件；缺失 sidecar 或对应文件时，`get_*` 返回 `None`、`list_*` 返回空列表（`restore_session` 仍按要求抛 `SessionNotFound`）。
- 结构损坏、截断/部分行、坏 JSON、非 canonical 编码、空行、seq 缺口、prev 链断、重复 ID、checkpoint 引用未知 session、父节点不存在/跨 session/非线性、权限或类型错误、symlink/硬链接等均抛 `SessionCorrupt`；不返回部分结果，且写入路径在检测到已有链损坏时不追加。校验范围按操作明确：`get_session`/`list_sessions` 只校验 `sessions.jsonl`；`create_checkpoint`/`get_checkpoint`/`list_checkpoints`/`restore_session` 同时校验 `sessions.jsonl`、`checkpoints.jsonl` 及跨引用。任一被校验链损坏均 fail-closed，不返回部分结果。
- 非阻塞锁争用抛 `SessionBusy`，不转为 `SessionCorrupt`。
- 异常层级：`SessionError(ValueError)` 为公共基类，细分为 `SessionInvalid`、`SessionConflict`、`SessionCorrupt`、`SessionBusy`、`SessionNotFound`、`SessionLimit`。

### D5：非目标

本切片明确不实现：

- 完整 Session Tree、fork、节点/leaf 指针与树查询；
- Memory 系统、模型路由、自建 Runtime；
- 权限/审批、沙箱或执行控制；
- Run 派发、Executor 接线或真实外部副作用；
- kernel、schema、protocol 改动或 kernel 业务字段；
- 自动文件快照切换、文件回退/前向提交、GC 或清理。

## 非声明

- 本 ADR 已 **Accepted**（设计方向接受）；不修改或替代任何其他已接受 ADR 的结论。撰写时 PR 保持 open 供评审、暂缓合并；后续 M5-S1 实现已随 PR #177 合并为 `1091529`（历史状态保留）。
- 本切片不声明 M5-S1、Phase 2 或 M4 完成，不修改 roadmap/阶段状态 token。
- 本地 sidecar 哈希链只检测记录一致性、断链与部分行，不证明记录真实性或防篡改，不能检测整链重写或完整尾部截断；它不证明任何文件快照已提交、可恢复或已应用。
- 独立 Critic 审查通过，但本地测试与记录层证据不替代维护者合并验收或其他独立复核。

## 维护者裁决（2026-12-31）

维护者 FeiSaMa 裁决：

1. **ADR-0039 设计方向可以接受**：接受 M5-S1 最小元数据/checkpoint 切片范围与 D1–D5，ADR-0039 升格 Accepted。
2. 接受 `restore_session` 的“只读报告、不切换 Workspace Snapshot、无 checkpoint 抛 `SessionNotFound`”语义作为 M5-S1 固定契约。
3. 接受将 `session-state` 加入 project 保留路径，并在后续 M5 切片继续沿用独立 sidecar 边界。
4. 后续切片另立 ADR 处理真正的文件恢复、会话树/fork 与 checkpoint 生命周期。
5. **推送 `work/m5-s1-session` 并创建独立 Draft PR**：因 #175/#176 尚未合并，Draft PR 以 `work/m4-run-binding` 为临时 base，使审查范围仅包含本切片；待 #175、#176 合并后同步 main、调整 base 并重新运行 CI。当前不直接合入 main，暂缓合并（历史执行顺序；后续 M5-S1 已随 PR #177 合并为 `1091529`）。
6. M5-S2 进入实现前，先完成上述合并链。

### 保留限制

- Checkpoint 引用不等于 Snapshot 生命周期保护。
- `restore_session` 当前仅解析并返回恢复材料，不代表 Runtime 会话已经恢复。
- 哈希链与本地持久化记录不构成独立真实性证明。
- M5-S1 不代表完整 Session Tree 或 M5 验收完成。

## 被否决的备选方案

| 方案 | 未采用原因 |
| --- | --- |
| 把 session/checkpoint 记录放进 `run-state` | 混淆 M4 Run 绑定/描述符/意图与 M5 会话元数据；跨层耦合会让会话记录受 Run 契约变更影响，也违反与 Run 记录分离的边界。 |
| `restore_session` 直接切换 kernel / Workspace Snapshot | 会话检查点不等同文件回退；隐式切快照会绕过 ADR-0022 的前向提交/确认约束，并让只读查询产生副作用；超出 M5-S1 授权。 |
| 先实现完整 Session Tree（ADR-0022） | 超出本轮最小切片授权与验收边界，延后 M5-S2 权限与外部执行路径；最小线性记录可先稳定 ID、幂等、冲突与 fail-closed 语义。 |
