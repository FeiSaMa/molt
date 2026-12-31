# ADR-0040：M5-S2 权限判定器、三态审批与持久化审批存储（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-31；四项设计裁决 ACCEPT，集成冻结期结束，M5-S2 正式开工） |
| 日期 | 2026-12-31 |
| 基线 | `b14c58d`（`main`，分支 `work/m5-s2-permissions`） |
| 关联 | [ADR-0038](0038-phase2-entry-and-m5-slice.md)、[ADR-0039](0039-session-metadata-checkpoint.md)、[ADR-0023](0023-permissions-sandbox.md)（Draft，目标设计）、spec §权限矩阵（`docs/v3-agent-tui-spec.md`） |

## 背景

[ADR-0038](0038-phase2-entry-and-m5-slice.md) 把 M5-S2 列为 Phase 2 的下一前置切片：Deny-first 权限判定与三态审批。
[ADR-0023](0023-permissions-sandbox.md)（Draft）与 spec §权限矩阵描述了 v3 权限目标语义，但其中两处与维护者
2026-12-31 的裁决不同；本 ADR 显式记录变更，不静默覆盖历史：

| 来源 | 历史文本 | 本 ADR 的变更（维护者 2026-12-31 裁决） |
|---|---|---|
| ADR-0023 D1 | 原文：last-match-wins（后写规则覆盖先写规则）；未区分层序 | 显式 `deny` **全局优先**（任何层、任何资源命中 `deny` 即整体拒绝）；其余按层 `global → project → session`，同层按 `order` last-match（最后命中） |
| spec P-01 | 空规则（无命中）→ `ask`（ADR-0023 正文无此默认语义） | **空规则 / 无命中 → 默认 `deny`** |

`ADR-0023` 正文保持 Draft 历史状态不改写，仅在其修订记录与 spec 权限矩阵处加指向本 ADR 的注记。

## M5-S2 切片边界

本切片只实现：

- `molt/permissions.py`：纯权限判定器（Permission Evaluator）、三态审批状态机与独立持久化审批存储（Durable Approval Store）；
- 独立 sidecar `permission-state/approvals.jsonl`，`permission-state/` 加入 `project` 保留路径；
- 测试、契约文档与独立 Critic 审查材料。

本切片明确**不**实现：Runtime Enforcement、真实派发/执行接线、`always` 审批（延期）、可信身份认证、
symlink/TOCTOU 防护、执行前重判、一次性授权消费、沙箱；不改 kernel、schema 或 protocol；不声明 M5 验收完成。

## 决定

### D1：原则——四件事彼此独立

**能力存在、策略允许、人工批准、实际执行授权是四件不同的事。**
`allow` 不是真实执行授权；`APPROVED` 也不是执行授权。判定结果与审批记录中恒有
`execution_authorized=false`、`dispatch_authorized=false`、`execution_proof=false`。

### D2：权限判定器（纯函数，无 I/O）

请求字段：`subject_id`、`session_id`、`action`、`resources`、`run_ref`（可空）。
首版 `action` 仅支持 `fs.read`、`fs.write`；`resources` 为 `workspace:<rel>` 列表（至少 1 项）。

规则字段：`id`、`action`、`resource`、`effect`（`allow|ask|deny`）、`scope`（`global|project|session`）、`order`（整数）。

判定语义：

1. **显式 deny 全局优先**：任一 `deny` 规则命中任一资源，整请求 `deny`（不被更高层或更高 `order` 覆盖）。
2. **逐资源命中**：在 `global → project → session` 层序下；同一层取 `order` 最大的命中规则（last-match）。
3. **默认 deny**：规则为空或某资源无任何命中 → 该资源 `deny`。
4. **多资源聚合 `deny > ask > allow`**：逐资源结论再聚合，任一资源 `deny` 则整请求 `deny`；否则任一 `ask` 则 `ask`；否则 `allow`。
5. **歧义拒绝**：规则顺序歧义（如同一层内重复 `order` 的命中规则、重复规则 `id`、非法字段）→ 拒绝整请求（fail-closed），不做猜测性排序。
6. 只有 `ask` 进入审批流程；`allow` 仍不是执行授权（D1）。

资源匹配：按规范化后的 `workspace:<rel>` 词法比较（拒绝绝对路径、`..` 越界、空路径与反斜杠 `\`，POSIX-only）；支持 `*`/`?` 模式的按规则资源模式做**单段通配**匹配（`*` 与 `?` 不跨 `/`，不引入 `**`）。
**规范化不等于解决真实 symlink / TOCTOU**（M5-S3）。

判定结果是可解释的结构化对象：`action`、决策、原因码、逐资源命中（规则 id、scope、order）、以及策略摘要
`policy_digest`（对规范化规则集的 canonical SHA-256 绑定，与规则列表顺序无关）和三个恒为 `False` 的授权标记。
审批记录另含请求摘要 `request_digest`（绑定请求载荷并包含 `policy_digest`），它不在 `evaluate()` 的返回字段中。
判定器不读写磁盘、不调用 kernel、不做审批决策。

### D3：审批请求与三态状态机

- 状态：`PENDING → APPROVED | DENIED`；**终态不可翻转**。
- `DENIED` 原因码：`reject`、`expire`、`cancel`。
- 仅 `ask` 结论可进入审批：`request` 必须显式传入 `evaluate()` 返回的 `evaluation` dict，并校验其 `decision == "ask"`、`action` 与请求一致、规范化资源集合与请求 `resources` 一致、`policy_digest` 与传入值一致；缺失或不符抛 `PermissionInvalid`。`request` 由调用方提供稳定 `approval_id`，载荷含 `subject_id`、`session_id`、`action`、`resources`、`run_ref`、`policy_digest`、请求摘要。
- **幂等/冲突**：同 `approval_id` 同载荷重复申请幂等返回原记录且**不刷新期限**；异载荷冲突。
- **期限**：默认 24h；允许创建时显式缩短（更长拒绝），并持久化确定的 `expires_at`（UTC）。
- **到期**：到期检查与决策必须在同一锁内完成；查询可以报告已到期（计算态）但**不隐式写事件**；`expire()` 显式持久化 `PENDING → DENIED(expire)`。
- **批准主体**：仅可信人工审批主体可决策；申请者不能自批（`approver_id` 必须存在且不等于请求 `subject_id`）。`run_ref` 等调用方自报身份无独立认证——调用者身份依赖可信入口，本切片不提供独立身份认证。
- **策略变化失效**：策略摘要（`policy_digest`）变化后不得复用旧批准；对已批准但策略摘要已变的记录，查询/校验必须报告不可用，不得当作有效批准。

### D4：独立持久化审批存储（Durable Approval Store）

- 位置：`<workspace>/permission-state/approvals.jsonl`，与 `run-state`、`session-state` 完全分离；`permission-state` 加入 `project.json` `files` 的保留路径。
- 目录 `0700`、文件 `0600`，必须为当前用户所有的真实目录/普通文件、单链接；拒绝 symlink、硬链接、错误 owner/权限/类型与路径替换（与 M5-S1 同标准）。
- 事件流（`requested` / `decided` 等）记录：canonical JSON + LF 哈希链（首条 `seq:1 prev:null`，后续 `prev` 为前一行完整字节的 SHA-256），格式标识如 `molt.approval/1`；完整校验后再追加。
- 上限（每文件 10,000 条 / 64 MiB / 单行 64 KiB；记录数上限对 `request`/`decide`/`cancel`/`expire` 所有追加路径统一检查，超限抛 `PermissionLimit` 且不写入）、非阻塞排他/共享 `flock`、`fsync` 文件与目录、从同一 fd 读回核对、短写/失败回滚（沿用 M5-S1 实现规范）。
- 写路径发现已有链损坏时不得追加；只读查询不创建目录或文件；缺失时 `get` 返回 `None`、`list` 返回空。
- 异常层级以 `PermissionError`-风格公共基类细分：无效/冲突/损坏/锁忙/不存在/超限/到期/策略失配。
- 对外 API 覆盖：`evaluate`、`get`、`list_pending`、`request`、`decide`、`cancel`、`expire`（以及审批可用性校验）。

### D5：保留边界（写入 ADR 与文档，不夸大）

- 调用者身份依赖可信入口（非独立身份认证）。
- 规范化路径不等于解决真实 symlink / TOCTOU（M5-S3）。
- 审批通过不代表一次性执行授权已被消费（M5-S3）。
- 首版只支持 `fs.read` / `fs.write`；`Always` 审批延期。
- Runtime Enforcement / Real Dispatch 属 M5-S3 或未授权范围；本切片不接线真实执行。

## 备选方案

| 方案 | 否决理由 |
|---|---|
| 沿用 last-match + 空规则 ask | 空规则放行风险与默认最小权限冲突；与维护者 2026-12-31 裁决不符 |
| 跨层 last-match 全局扫描 | 规则来源分权（global/project/session）下容易被窄层无意覆盖；显式 deny 优先更可解释 |
| 内存审批状态 | 重启即丢、无法审计、无法跨进程一致 |
| 直接复用 kernel 事务存储 | kernel 只管理不透明对象且不解释业务语义；审批属应用层私有状态 |
| 审批通过即执行授权 | 混淆"人工批准"与"实际执行授权"，本切片不做执行层 |

## 非声明

- 本 ADR 不声明 M5-S2 已完成或 M5 验收通过；不修改 kernel/schema/protocol；不替代 ADR-0023 的沙箱/工具分级（D5–D7）后续决策。
- 可查询的 commit/build identity 是后续改进项，不阻塞 M5-S2。

## 修订记录

| 日期 | 基线 | 修订内容 | 来源 |
|---|---|---|---|
| 2026-12-31 | `b14c58d` | 初稿 Accepted：四项裁决（deny 全局优先+空规则默认 deny；三态审批；24h；fs.read/fs.write 首版范围）与保留边界 | 维护者 FeiSaMa 2026-12-31 裁决 |
| 2026-12-31 | `b14c58d` | 实现修订（独立 Critic 审查）：背景表忠实 ADR-0023 原文；澄清 `policy_digest`/`request_digest` 绑定范围与 `evaluate()` 返回字段；资源拒绝反斜杠、通配符单段不跨 `/`；`request` 须显式 `evaluation`；全追加路径记录上限；`now < created_at` 抛 `PermissionInvalid` | 独立 Critic 审查 M5-S2 本地实现 |
