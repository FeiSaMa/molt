# P1 Agent / 权限 / 配置后端范围与缺口计划（W6）

| 项 | 值 |
| --- | --- |
| 日期 | 2026-12-29 |
| 分支 / 基线 | `work/gui-w6-p1-scope` @ `work/gui-integration` `368b9df` |
| 状态 | 范围设计 + M1 首切片（2026-12-29 FeiSaMa 批准 P1 M0/M1；见 [M0 决策](p1-m0-decisions.md) / [M1 离线核心](p1-m1-offline-core.md)）。不改变已接受 ADR 或正式 C-1，不是 P1 验收通过记录 |
| 关联 | G 板块 G0 决策（Option A）、P 板块 P0 范围设计、spec §17 分期路线 |
| 依据 | [v3 Agent/TUI Spec](../v3-agent-tui-spec.md)、[ADR-0020](../decisions/0020-v3-layering.md)、[ADR-0021](../decisions/0021-ts-broker.md)、[ADR-0022](../decisions/0022-session-tree.md)、[ADR-0023](../decisions/0023-permissions-sandbox.md)、[ADR-0024](../decisions/0024-memory-system.md)、[ADR-0025](../decisions/0025-config-dag-routing.md)、[架构](../architecture.md)、[TUI 门槛计划](tui-gate-plan.md)、[TUI 集成契约](tui-integration.md) |

> 非声明。本文只做范围、依赖、阶段与验收产物设计，不实现契约或代码，不声称 P1 已交付。不涉及 `tools/c1_equivalent/run.py`、正式门禁、既有证据或 kernel 语义。本文之后任何实现都必须先满足 §5 的 ADR / 决定门禁。

## 0. 当前进度对照（2026-12-29，M1 首切片之后）

历史基线（`368b9df`）的缺口描述保留在 §1–§5 中；当前状态如下，避免正文继续暗示
`agent/`、`contracts/` 不存在。

| 项目 | 当前状态（2026-12-29） |
| --- | --- |
| M0 决策 | 已批准（[M0 决策](p1-m0-decisions.md)）：Q1/Q2/Q5/Q7/Q8/Q9/Q12 等采用推荐值，Node 24 工具链实测。 |
| M1 已实现子集 | `agent/src/permissions.ts`、`agent/src/approvals.ts`（离线权限判定 + 审批状态机）、`agent/test/*.test.ts`；见 [M1 离线核心](p1-m1-offline-core.md)。 |
| 契约草案 | `contracts/schema.sql`、`contracts/openapi-v3.json`、`contracts/events.schema.json`、`contracts/README.md` 已存在，并通过离线语义/正负例测试覆盖 spec §8–§9 的主要边界；仍是 M0/M1 草案，未跑第三方完整 OpenAPI 校验器、未冻结，未接真实存储/HTTP/SSE 实现。 |
| 未实现（P 矩阵） | P-09 真实 bwrap 执行仍 BLOCKED；其余 P-01…P-12 仅完成离线判定用例，**没有**真实工具执行器、MCP stdio、TUI Approval 接线。 |
| 未实现（P1 其余） | SQLite 会话服务与迁移、loopback HTTP / SSE agent、mock provider、bwrap 工具执行、TUI 真实接线、配置 DAG/路由、TS broker。 |
| M1 验收 / P1 完成 | M1 仍需独立复核与验收；P1 未完成、未验收。正式 C-1 仍 `unmet`，`tools/c1_equivalent/run.py` 仍 `BLOCKED`。 |

## 1. 范围与结论

### 1.1 本文件覆盖的不可用能力

以下能力在当前基线（`368b9df`）均无真实后端，Live 下必须保持显式不可用。阶段列按 [spec §17](../v3-agent-tui-spec.md#17-分期路线) 标注，板级 W6 把 P1 / P2 相邻能力放在同一范围文档中，但实现顺序不得因此越过 spec §17。

| 能力 | 现行证据（基线 `368b9df`） | 主要缺口 | spec §17 | 决定依据 |
| --- | --- | --- | --- | --- |
| Approval / 真实权限引擎 | Live Approval 在 `crates/molt-tui/src/app.rs:816-833` 显示 unavailable。`crates/molt-tui/src/approval.rs` 只操作 `mock::ApprovalState`，Mock 的 `saved_rules` 仅为演示 | 无规则模型、无 last-match / `deny > ask > allow` 判定、无 `approvals` / `saved_rules` 持久化、无审批三态与超时语义 | P1 | ADR-0023 D1–D5、D8 |
| 配置 DAG / diff / routing / apply | Live Settings 只读 provider 视图。`crates/molt-tui/src/settings.rs:221-236` 逐项拒绝 apply / diff / routing / detail / DAG，`:373-376` 渲染 unavailable | 无 `configs` / `config_edges` DAG、无 genome 投影与 Python 字节一致校验、无 `off` / `suggest` / `auto` 路由与用量统计、无 `config.applied` | P2 | ADR-0025 D1–D7 |
| Tree fork / rollback | Live Tree 只读本地 JSONL 或固定 snapshot 文件树。`crates/molt-tui/src/tree.rs:371-378` 明确拒绝 fork / rollback | 无 SQLite `sessions` / `nodes`、`parent_id` / `leaf_node_id` / `origin_node_id`、无 checkpoint。Versions `b` 仅对 `main` 直接前驱做导出 + 前向提交 | 会话树 P1，文件回退 P2 | ADR-0022 D1–D6、D8 |
| Diff apply / restore | Live Diff 只读活动受管快照与 descriptor 单父。`crates/molt-tui/src/diff.rs:151-165` 拒绝 apply / restore / pager | 无 hunk 级 apply / restore 语义、无冲突与权限模型。现有替代只有 Versions `b` 前向恢复与 CLI `molt version rollback`（只改活动快照） | spec §17 未单列，属 P2 候选 | 无已接受 ADR，需新决定 |
| 工具执行 / bwrap | 无工具注册表、无 `apply_patch` / exec 执行器、无 P-01…P-12。bwrap 仅出现在 v2 GGUF worker 与 `examples/` shim，不构成 v3 执行器证据 | 无工具分级、无审批接线、无 bwrap 参数构造与真实执行测试、无输出截断 / 脱敏、无 `tool_calls` 审计 | P1 | ADR-0023 D5–D6、D8 |
| SQLite 会话 / SSE agent | 根目录无 `agent/`、无 `.ts`、无 `package.json`。会话仍是 TUI 本地 JSONL，不是 SQLite 或后端服务。无 loopback HTTP / SSE | 无 agent 进程、无 SQLite 迁移与递归 CTE 会话树、无 SSE 事件日志与 `since` / 410 重同步、无 `request_id` HTTP 幂等、无 Bearer 发现文件 | P1 | ADR-0020、ADR-0022、spec §7–§9 |
| TS broker | 唯一 broker 是 Python `molt/versioning.py:111` 的 `VersionSandbox` | 无 `agent/src/broker`、无 `broker.json` `molt-agent-broker/1`、无 state 根隔离、无 G-01…G-09 golden 与字节级比对 | P2 | ADR-0021 D1–D8 |
| 记忆 | 无实现、无 schema。ADR-0024 已归档 | 不在 W6 范围内，重启条件见 ADR-0024 头部 | 不排期 | ADR-0024（已归档） |

### 1.2 结论摘要

1. 当前完整可用 GUI/TUI 门槛继续采用 G0 的 Option A，不以 P1 agent / 权限引擎为前置。上述能力在 Live 下继续显示不可用及原因，Mock 只作演示。
2. 基线 `368b9df` 时仓库没有可立即开工的 P1 实现项；M0 决策与契约草案之后，M1 首个离线切片已落地（当前进度见 §0），但 P1 其余能力仍受 Draft ADR、未决问题与真实后端缺失阻塞。
3. 最小首个编码切片推荐 **M1 纯离线权限判定核心 + 审批状态机**，在 ADR-0023 获得接受（或书面限范围启动决定）之后进行。它不接 kernel、不执行工具、不联网、不改 TUI。
4. 实现顺序遵循 spec §17。P1 验收前不开启 P2 的 kernel 写入，因此 TS broker、配置 DAG / 路由、文件回退、Diff apply / restore 排在 P1 门禁之后。
5. 本机 bwrap 执行探测失败。真实沙箱执行验收在此宿主上 BLOCKED，且不得降级为裸跑。宿主级修改需 FeiSaMa 批准。

## 2. 当前口径与证据边界

| 项 | 现状 | 证据 / 说明 |
| --- | --- | --- |
| TUI 现行可用路径 | Chat 直连 provider（TUI 进程持 key，C1 现状）、JSONL 会话、Versions 经 `molt version` → Python broker → kernel、Live Settings 只读 provider、Live Diff 只读、Live Tree 只读 | [架构](../architecture.md#tui-与版本工作区)、[TUI 集成契约](tui-integration.md)、[TUI 门槛计划](tui-gate-plan.md) |
| 统一 TUI 门禁 | `scripts/tui_gate.sh` 串起 fmt、`cargo test -p molt-tui`、TUI clippy、PTY 与版本工作区验收矩阵 | 这是 TUI 开发回归门禁，不是 P1 门禁，也不替代正式 C1 门禁或候选包安装验收 |
| C5 文档口径 | spec §5.6 将 2026-11-28 的 C5 验收记为自述、验收 SHA 未记录。2026-12-29 G 板块已有 `b` 前向恢复的 PTY / 矩阵证据记录 | 本文不重新裁决 C5，也不把 G 板块结果外推为 P1 或正式 C1 PASS |
| P1 证据 | 仅 M1 离线子集 | 基线 `368b9df` 时无 `agent/` 与 `contracts/`；当前已有 `agent/src/{permissions,approvals}.ts`、Node 24 测试与 `contracts/` 草案（见 [M1 离线核心](p1-m1-offline-core.md)），但无 golden、无真实执行器、无 SQLite/HTTP/SSE/TUI 接线，不构成 P1 验收 |
| 验收非声明 | 不调用真实模型、网络、外部账号或正式用户 state。不伪造 PASS。不改 `tools/c1_equivalent/run.py`、正式门禁、既有证据或 kernel 语义 | AGENTS §二、§四，G / P 板块规则 |

## 3. 依赖与决定阻塞

### 3.1 ADR 与开放问题

| 阻塞项 | 影响能力 | 当前状态 | 需要谁决定 |
| --- | --- | --- | --- |
| ADR-0020 分层、进程边界、发现文件、TUI 栈与入口 | 全部 P1 / P2 | Draft。TUI 与入口已部分交付，TS agent / TS broker 未交付。Q1 / Q10 / Q11。X2–X4 延期 | FeiSaMa（ADR / 契约域）+ 维护者 / 用户 |
| ADR-0021 TS broker、事务契约、golden、state 根隔离 | TS broker、workspace 快照、文件回退 | Draft。重启条件为 G-01…G-09 与 state 根隔离门禁先跑通。X2 / X3 / X4 未决 | FeiSaMa + 维护者 / 用户 |
| ADR-0022 会话树、fork、checkpoint、文件回退 | Tree fork / rollback、SQLite 会话树、checkpoint | Draft。会话树未实现。Q4 / 0022 X1 已确认（文件回退导出 + 前向提交，禁用 kernel rollback）。Q5 fork 复制行待确认 | FeiSaMa + 维护者 / 用户 |
| ADR-0023 权限、审批、沙箱、bwrap、密钥 | Approval、权限引擎、工具执行、bwrap、MCP | Draft。权限引擎与 v3 工具沙箱未交付。Q8 / Q9。X1–X4 待确认。重启条件为 D1–D6 与 P-01…P-12 验收 | FeiSaMa + 维护者 / 用户 |
| ADR-0025 统一配置、genome 投影、配置 DAG、路由 | 配置 DAG / diff / routing / apply、genome | Draft。DAG / 路由未交付。D2 genome 子集可独立先行。D3–D5 需 agent + SQLite 后重启。Q7。X1–X4 | FeiSaMa + 维护者 / 用户 |
| ADR-0024 记忆 | 记忆 / FTS | 已归档（2026-11-27）。不在 P1 / P2 当前承诺内，重启条件见 ADR-0024 头部 | FeiSaMa + 维护者 / 用户 |
| Diff apply / restore 语义 | Diff apply / restore | 无已接受 ADR。hunk 应用、冲突处理、权限动作、快照 / 工作区语义、与 `b` 的关系均未定义 | 新 ADR 或书面决定，FeiSaMa |
| spec §17 与 W6 阶段映射 | 全阶段排序 | spec §17 把 TS broker golden、配置树 / 路由、kernel 快照 / 回退、文件回退放在 P2，且规定 P1 未通过不得开启 P2 kernel 写入。板级 W6 把它们列为同一待办篮子 | 维护者确认维持 spec §17 顺序，或书面调整 |
| spec §17 `S/P/R` 归属 | P1 门禁范围 | P1 出口包含 `S/P/R`，但 S-01…S-04（单写者）与 R-01…R-04（恢复）的自然实现在 TS broker（P2）。需要明确 agent 侧幂等 / 会话恢复是否计入 P1 | 维护者 / FeiSaMa 在 M0 明确 |

### 3.2 开放问题与假设

| ID | 问题 | 影响 | 推荐默认（均待确认） |
| --- | --- | --- | --- |
| Q1 | agent 数据根与 token 路径 | 启动发现、state 隔离 | `~/.local/share/molt/agent/`。token 在 `$XDG_RUNTIME_DIR/molt/agent-<uid>.json`（`0700` 目录 / `0600` 文件） |
| Q2 / A2 | `node:sqlite` 是否具备 FTS5 + trigram | SQLite 选型、迁移、未来记忆 | 先实测。不满足改用 `better-sqlite3`，不得在未实测时写成已选定 |
| Q5 | fork 复制行还是共享节点 | 会话树 DDL 与 fork 测试 | 复制行，保留 `origin_node_id` |
| Q7 / 0025 X1 | `auto` 路由 N 与成功定义 | routing / 统计 | N=5，成功 = turn 完成且无用户回退。未确认前默认 `suggest` |
| Q8 / 0023 X2 | provider 出网位置与 remote MCP 网络策略 | agent 密钥边界、fetch / MCP | provider 在沙箱外。remote MCP 默认关，显式 allowlist。现行 C1 直连不构成答案 |
| Q9 / 0023 X1 | `always` 作用域与 TTL | `saved_rules`、审批 UI | `session` + 24 h |
| Q12 | 单 agent 多 TUI / 多 workspace 并发 | HTTP 服务、锁、会话路由 | 单 TUI 多 workspace。多客户端 P2 |
| A5 / 0021 X3 | golden 夹具能否复用 `test_project_cli.py` | G-01…G-09 夹具来源 | 首次落地时验证，未验证前 G 组只算设计 |
| A6 | kernel manifest 是否允许额外 root 键且 Python 忽略未知 root | managed / workspace 快照兼容 | 需回归验证。若需 kernel 改动则另立 ADR |
| 0021 X4 | 大 workspace 是否打 tar 单对象 | 对象数与性能 | workspace 快照实现前评估 |
| 0025 X2 / X3 / X4 | `switches.context` 投影、配置节点 TTL / 归档、是否从 `.molt/config.json` 导入 | genome 投影、配置 DAG 存储 | 各自实现前定稿 |
| 0020 X4 / 0026 | 是否拆分 cross-request-id 去重 ADR | 协议 / ADR 结构 | 本轮不拆，按延期触发条件处理 |

### 3.3 缺失契约与工具链

| 缺口 | 现状 | 影响 | 处理 |
| --- | --- | --- | --- |
| v3 契约文件 | 基线 `368b9df` 时 `contracts/` 均不存在；当前已有 M0/M1 契约草案（`schema.sql`、`openapi-v3.json`、`events.schema.json`、`README.md`），但未冻结、未接实现 | M2 起的存储、HTTP、SSE 实现尚无冻结契约 | M0 草案已出；M2 前仍需评审/冻结并补迁移说明 |
| Node / pnpm 版本 | ADR-0020 与 spec §4.2 硬约束为 Node 24 + pnpm 12，不依赖 Bun。本机探测为 `node v26.15.0`、`pnpm 12.29.0` | 运行时版本与 ADR 不一致，`node:sqlite` 行为不可比 | M0 决定工具链安装 / 锁定方式，并记录可复现的 Node 24 验证。不联网安装的验收环境需离线依赖 |
| `agent/` 新包 | 基线 `368b9df` 时目录不存在；当前已有 M1 离线子集 `agent/src/`、`agent/test/` | 新源码 / 新包必须独立验收 | 继续按 AGENTS §四记录精确路径、SHA-256、隔离安装位置与源码绑定；M1 仍需独立复核 |
| 本次宿主 bwrap | `/usr/bin/bwrap` 0.13.1。真实命令探测失败，见 §4.4 | 真实沙箱执行验收 BLOCKED | 不在本机降级。宿主级修改先经 FeiSaMa。在有可用 bwrap 的隔离环境完成 M3 真实执行验收 |

## 4. 安全与不变量

### 4.1 kernel 边界与零改动

- kernel 一行不改（ADR-0020 D6）。kernel 只管不透明对象、manifest、generation、持久日志、归档、检查点与 GC，不运行 agent、不解释业务状态、不持有业务凭据。
- 任何确需 kernel 新能力（RPC、状态格式、依赖、manifest 语义）的集成必须另立 ADR 并在评审通过后实施，不得夹带在 P1 / P2 代码里。
- 保留单写者、持久日志提交点、同 request ID 幂等与 unknown 恢复语义。结果未知先查询或恢复，禁止换新 ID 盲重试。kernel 幂等不等于外部业务恰好执行一次，本地状态回退不等于取消外部预约。
- v1 字段事实源是 `schemas/v1/*.schema.json` 与 `molt/core/types.py`。`docs/protocol.md` 是生成物，不手改。冻结 schema 不改字段或语义。ADR-0019 后不恢复 v1 读取、语义审计或迁移入口。
- 本地哈希链不证明执行真实性，不声称 tamper-proof。外部检查点与可信主体边界必须明确。模型输出、自报执行结果和工具返回均不自动视为可信事实。
- 合成对象与模拟业务证据标为 `synthetic`。历史 `fixture` / `replay` / `live` 如实保留，模拟结果只作为对应模拟环境的证据。

### 4.2 INV-1…INV-12 在本范围的落点

| ID | 不变量 | 本范围的具体要求 |
| --- | --- | --- |
| INV-1 | kernel 只处理不透明字节，依赖集合保持 `{libc, serde_json, sha2}` | 不向 kernel 引入 agent、provider、权限、配置或网络语义。每个里程碑验收都要报告 `crates/molt-kernel` 无 diff |
| INV-2 | kernel 无出站依赖。agent 无 kernel 直连（唯一例外是 broker 模块）。`node:net` 仅在 `src/broker/**` | M1–M4 不引入任何 kernel socket。TS broker 只在 M5 出现。静态检查断言 `node:net` 仅出现在 `agent/src/broker/**`。TUI 不连 kernel / broker |
| INV-3 | 所有写 kernel 的路径先经 broker 的 journal + 单写者锁 | P1 不写 kernel。`apply_patch` 只写工作区，不产生 kernel generation。kernel 提交统一等到 M5 broker 落地 |
| INV-4 | `request_id` 一旦持久化不可换新 ID。unknown 只查 / 恢复 | HTTP `POST` / `PATCH` 带 `request_id`（ULID）或 `Idempotency-Key`，同 ID 同 payload 重放原响应，同 ID 异 payload 返回 `409 request_conflict`。TS 新建用 `agent-<ulid>`。golden 注入 Python 原字符串 |
| INV-5 | kernel commit ≠ 业务成功。digest / 记忆 / 模型输出无授权效力 | 事件、UI 与审计文案不得把提交、工具自报或模型推断写成已授权 / 已成功。审批结果只来自权限引擎与用户决定 |
| INV-6 | 密钥只从 env / key file 读，永不落 DB / 事件 / 日志 / argv | 现行 TUI 进程持 key 的 C1 边界继续如实记录。目标态 TUI 不持 provider key，key 只在 agent 内存，provider 调用在沙箱外。测试扫描 DB / 事件 / 日志 / argv 确认无密钥。MCP `env_keys_json` 只存键名 |
| INV-7 | agent state 根与 Python `molt project` state 根互斥，重叠即拒绝启动 | 遇到 `molt-synthetic-versions/1`、`project-session.json` 或未知合同一律 `exit 2`，不降级只读。`SERVER_LOCK` 是 serve 正常锁，不构成冲突 |
| INV-8 | 只读命令零写入，以文件系统树快照判断 | 只读 HTTP / TUI 视图 / `health` / `GET` 端点与只读工具必须零写入，验收用文件系统树快照，不用 `git status` 代替 |
| INV-9 | 仅 Linux x86_64，其它平台 `exit 2` | 沙箱与 ABI 假设明确。非目标平台不静默降级。真实 bwrap 要求 unprivileged user namespace 可用 |
| INV-10 | 回退不改写历史，文件回退 = 导出 + 前向 commit，不调用 kernel rollback | 会话回退只改 `leaf_node_id` 并追加 `context_edit`。文件回退走 checkpoint + `broker.materialize` + 以当前 head 为父的前向提交。`.git/` 排除且不恢复。公开 CLI `molt version rollback` 保持只改活动快照的运维语义 |
| INV-11 | 会话树与配置 DAG 不共享 ID 空间（`n_` vs `c_`） | `nodes` 用 `n_`，`configs` 用 `c_`。两棵树不互相引用，唯一跨树引用是 `sessions.active_config_id` |
| INV-12 | 任何看不到的状态 fail closed（不静默 mock / v1 / 只读） | 后端发现失败显示 Startup 错误卡并重试。Live 面板只在真实后端通过验收后放开。无真实源时继续 unavailable 并拒绝动作 |

### 4.3 权限、审批与工具分级

- 规则形状固定为 `{id, action, resource, effect, scope, order}`，`action` 取 `fs.read`、`fs.write`、`proc.exec`、`net.fetch`、`mcp.call`、`agent.spawn`、`memory.write`、`config.apply`、`workspace.rollback`。
- 同层规则按 `order` 单调递增，匹配采用 last-match。一次调用命中多个资源时逐资源取最后命中，再按 `deny > ask > allow` 聚合。任一资源命中 `deny` 整体拒绝。
- `decide` 先跑 deny 扫描。`always` 只把 `ask` 提升为 `allow`，永不覆盖 `deny`（含 glob 命中）。`saved_rules` 与显式 `deny` 冲突时 `deny` 胜。
- 审批三态为 `once` / `always` / `reject`。`reject` 记 `denied`，turn 继续。超时 24 h 记 `timeout` 且不执行。重连丢失 pending 转 `cancelled`，模型收到 `interrupted`。未响应不得当作允许。
- 工具默认策略为 read 类（`read` / `grep` / `glob` / `list_dir`）allow 且限 workspace，`apply_patch`（唯一写路径）ask，exec（bwrap 内）ask，`fetch` deny，MCP ask，subagent ask。不做每工具独立审批流，不做 50 工具全量注入。
- shell 字符串规则不是安全边界。`git status; rm -rf /` 可绕过任何前缀 allow 规则，因此规则层只表达意图，隔离必须叠加 bwrap。

### 4.4 bwrap 沙箱与宿主约束

- 基线命令必须使用显式 src / dest 成对参数。`--unshare-net` 默认无条件加入。`--clearenv` 后只用 `--setenv` 传入白名单（`PATH`、`LANG`，必要时 `TERM`、`TZ`）。`*_KEY`、`*_TOKEN`、`AWS_*`、`SSH_*` 不传入。
- `$WORKSPACE/.git` 与 `$WORKSPACE/.molt` 用 `--ro-bind-try`，保证非 git 仓库与未初始化 `.molt` 仍可执行。`--ro-bind` / `--bind` 必须 src + dest 成对，不接受省略 dest 的旧写法。
- bwrap 不可用时返回 `sandbox_unavailable` 并拒绝执行，不得降级裸跑。P1 验收必须包含参数解析测试、真实执行测试、无 `.git` 与无 `.molt` 目录用例（扩展 P-09）。
- 本次基线探测（2026-12-29，Linux x86_64，uid 960）。`bwrap --version` 为 `bubblewrap 0.13.1`，`unprivileged_userns_clone=1`，`max_user_namespaces=62450`。执行 `bwrap --ro-bind / / /bin/true` 与完整基线参数命令均以 `bwrap: Can't open source /: Function not implemented` / `Can't open source /usr: Function not implemented` 失败，exit 1。该宿主上的真实 exec 验收因此 BLOCKED。
- 宿主级 bwrap / user namespace / mount 改动先经 FeiSaMa 批准（G / P 板块规则）。在本机只验证 `sandbox_unavailable` 拒绝路径，不把拒绝路径当作真实沙箱执行证据。
- workspace 快照排除 `.git/`（整棵）、`.env*`、`.molt/memory/`、`.ssh/`、`.aws/`、`.netrc`、`.git-credentials`、`node_modules/`、`target/`、`.molt/tmp/`，拒绝 symlink，快照前强制 secret scan。managed 预算（≤64 文件 / 单文件 ≤256 KiB / 总 ≤2 MiB）与 workspace 目标预算（≤5 000 文件 / 单文件 ≤8 MiB / 总 ≤256 MiB）不得混用。`.git/` 排除且不恢复。

### 4.5 通信、信任与证据边界

- agent 仅监听 `127.0.0.1` 动态端口。Bearer token 为 32 B base64url，放在 `0700` 目录下的 `0600` runtime 文件，禁止 query token。
- 错误体统一为 `{error:{code,message,details?,request_id?}}`，错误码沿用 spec §8。非流式请求超时 30 s，SSE 心跳 15 s，帧格式 `id` / `event` / `data` / `retry:3000`。
- 路径规范化并拒绝 `..`，符号链接用 `lstat` 拒绝。本地同 UID 进程可读同一用户文件是已记录残余风险。Bearer 文件 `0600`、loopback 与 kernel `SO_PEERCRED` 是当前缓解。
- 测试只用合成数据、临时目录、隔离 state 与 mock provider。不调用真实模型、网络、外部账号或正式用户 state。需要证据时先持久化到仓库外目录并记录命令、cwd、环境、退出码、日志与源码摘要。
- 明确不触碰 `tools/c1_equivalent/run.py`、正式门禁、既有证据、kernel 语义、冻结 v1 schema 与生成物 `docs/protocol.md`。

## 5. 分阶段里程碑与验收产物

通用规则适用于每个里程碑。每个里程碑使用独立分支，先满足进入条件再编码。验收通过前对应 Live 面板继续不可用。证据落在 `~/.local/state/molt/work/<本次唯一目录>/`，记录完整命令、cwd、环境、退出码、日志与源码摘要（工作树有修改时 HEAD 不是完整源码标识）。新包额外记录精确路径、SHA-256、隔离安装位置与源码绑定。不减少既有门禁，不伪造 PASS。

| 阶段 | 范围 | spec §17 | 进入条件 | 退出门槛 |
| --- | --- | --- | --- | --- |
| M0 | 决策与契约包 | 前置 | 维护者接受本范围文档 | 阻塞决定有书面结论，v3 契约定稿或明确延期 |
| M1 | 权限判定核心 + 审批状态机 | P1 | ADR-0023 接受或限范围启动决定。Q9 定稿。`agent/` 包与 Node 24 工具链获批 | P-01…P-12 决策矩阵（P-09 真实执行除外）。离线、无执行器、无 TUI 接线 |
| M2 | SQLite 会话树 + SSE agent + mock provider | P1 | ADR-0020 / 0022 接受。M0 契约。Q1 / Q2 / Q5 / Q12 定稿 | E2E-4、F1 / F2 / F3 / F4 / F11、HTTP 幂等与只读零写入 |
| M3 | 工具执行 + bwrap + MCP stdio | P1 | M1 + M2。ADR-0023 接受。Q8 定稿。可用 bwrap 的隔离验收环境 | P-01…P-12、E2E-1、F10、真实 bwrap 执行与 `sandbox_unavailable` 拒绝、脱敏扫描 |
| M4 | TUI 真实接线 | P1 | M1 + M2 + M3。ADR-0020 接受。C1 目标密钥边界与 Q8 / Q9 定稿 | 真 TUI / PTY 驱动 E2E-1 与 F1 / F2 / F11。未交付面板继续 fail closed |
| P1 门禁 | P1 合并验收 | P1 | M1–M4 通过 | E2E-1、`S/P/R` 归属明确的对应用例、F1 / F2 / F11、独立复核 |
| M5 | TS broker + golden | P2 | P1 门禁通过。ADR-0021 接受。G-01…G-09 夹具与 state 根隔离门禁先跑通。X2 / X3 / X4 定稿 | G-01…G-09 字节一致、S-01…S-04、R-01…R-04、F5–F8、state 隔离 |
| M6 | 配置 DAG / diff / routing / apply + genome | P2 | M5。ADR-0025 接受。Q7 / X1–X4 定稿。Q2 实测完成 | genome_id Python / TS 字节一致、DAG 操作、跨版本隔离、routing 默认 `suggest`、Settings 接线 |
| M7 | 文件回退 + Diff apply / restore + 收口 | P2 | M5 + M6。Diff apply / restore 新决定接受。checkpoint 契约 | E2E-2 / E2E-5、三复选与二次确认、`b` 兼容、候选包外仓安装验收、独立复核 |

### 5.1 M0 决策与契约包（无代码）

交付物

- ADR 0020 / 0021 / 0022 / 0023 / 0025 的接受、修订或延期结论，逐条关闭或书面保留 X / Q 项。
- 新的书面决定覆盖 Diff apply / restore 语义、`S/P/R` 在 P1 的归属、W6 范围与 spec §17 阶段映射。
- **v3 契约文件草案与评审结论**。`contracts/schema.sql`、`contracts/openapi-v3.json`、`contracts/events.schema.json`、`contracts/README.md`。
- Node 24 + pnpm 12 工具链方案、Q2 / A2 `node:sqlite` FTS5 + trigram 实测记录、bwrap 宿主能力记录。

验收产物

- 决策记录（每条含日期、决定者、适用 ADR 条款与限制条件）。
- 契约文件 SHA-256、评审记录、与 spec §7–§9 的字段对照清单。
- 工具链与环境探测日志（命令、cwd、版本、退出码）。
- **既有门禁基线日志**。`cargo fmt --all -- --check`、`cargo test -p molt-kernel --features fault-injection`、`python -m molt.schema validate --all`、`python -m molt doctor --deps`。

退出与回滚。只新增 / 修订文档与决策记录，不改源码、契约实现或 kernel。未获决定的事项继续阻塞对应里程碑。

### 5.2 M1 权限判定核心 + 审批状态机（推荐最小切片）

交付物（基线 `368b9df` 时的建议路径；2026-12-29 首切片实际落在 `agent/src/{permissions,approvals}.ts`，未按建议拆分子目录，实现范围见 §0 与 [M1 离线核心](p1-m1-offline-core.md)）

- `agent/package.json`、`agent/pnpm-lock.yaml`、`agent/tsconfig.json`，固定 Node 24 + pnpm 12，依赖限 MIT / Apache-2.0，不引入 provider SDK、HTTP 客户端或网络库。
- `agent/src/permissions/rules.ts`、`engine.ts`、`approvals.ts`。实现 ADR-0023 D1–D4 的规则形状、last-match、多资源聚合、deny 先扫描、`saved_rules` 不得覆盖 deny、三态审批与超时 / 取消状态机。
- 审批与规则的存储适配接口，不在本切片引入 SQLite 或 kernel 写入。

验收产物

- P-01、P-02、P-03、P-04、P-05、P-06、P-07、P-08、P-10、P-11、P-12 的离线判定用例，以及 `always` 不覆盖 deny、多资源聚合、`order` last-match、超时不执行、丢失 pending 转 `cancelled`、`reject` 后 turn 继续的显式用例。P-09 的真实 bwrap 拒绝在 M3 补齐，本切片只断言策略层要求沙箱模式。
- `pnpm --dir agent typecheck`、`pnpm --dir agent lint`、`pnpm --dir agent test` 通过，日志落仓外证据目录。
- **静态检查记录**。本切片不含 `node:net`、`child_process`、HTTP / provider / kernel socket 调用。不修改 TUI、Python、Rust 或 kernel。
- lockfile 与源码摘要、证据目录路径、提交 SHA。

退出与回滚。本切片不改变任何现行行为，可整目录回退。Live Approval 仍 unavailable，不提前接线 TUI。

### 5.3 M2 SQLite 会话树 + SSE agent + mock provider

交付物

- SQLite 迁移与会话存储。表覆盖 `workspaces`、`sessions`、`nodes`、`messages`、`events`、`approvals`、`tool_calls`、`usage`、`requests`、`saved_rules`、`schema_migrations`。`configs` / `config_edges` 留到 M6，记忆不实现。
- 会话树语义。`nodes` 只增不改，`parent_id` 树，`leaf_node_id` 是唯一当前位置。回退改 leaf 并追加 `context_edit`。fork 复制边界节点及其祖先（新 ID，保留 `origin_node_id`），不复制边界之后的枝。`(session_id, seq)` 唯一，写入前用递归 CTE 校验禁止自引用与环。`checkpoint` 节点 `payload_json` 固定含 `{generation, manifest_hash, workspace_snapshot_id, archive_id?}`（本阶段只记录 agent 侧快照标识，不写 kernel）。
- loopback HTTP 与 SSE agent。启动写 `$XDG_RUNTIME_DIR/molt/agent-<uid>.json`（`0700` / `0600`，字段 `{pid, addr, token, state_root, version}`）。`GET /v1/health`。sessions / tree / nodes / fork / leaf / messages。`GET /v1/events?since=` 与 `Last-Event-ID`、`min_seq`、`410 gone`、心跳 15 s、`done` / `reset.required{min_seq}`。`request_id` / `Idempotency-Key` 幂等与 `409 request_conflict`。
- provider 适配接口与确定性 mock provider。本阶段不发真实网络或模型请求。

验收产物

- E2E-4 从中间节点 fork。
- SSE 断线重放、`since < min_retained` 的 410 与全量重同步、心跳与 F2 / F3 用例。
- F1（agent 不可用）、F4（SQLite busy / 约束）、F11（审批丢失转 cancelled）用例。
- **幂等**。同 ID 同 payload 重放、同 ID 异 payload 409、原 ID 恢复不生成新 ID。
- 只读端点未修改文件树的零写入快照证据（INV-8）。
- 迁移往返、递归 CTE 查询与唯一约束日志。证据目录与提交 SHA。

退出与回滚。不使用真实模型或网络。不写 kernel。TUI 尚未切换，可回退 `agent/` 新目录。

### 5.4 M3 工具执行 + bwrap + MCP stdio

交付物

- 工具注册表与分级执行器。read 类限 workspace。`apply_patch` 为唯一写路径并走 ask。exec 只经 bwrap 且 ask。`fetch` 默认 deny。MCP stdio ask。subagent 策略保留 ask / deny，不实现子 agent 运行时。
- `agent/src/tools/sandbox/bwrap.ts` 与真实执行器。显式 src / dest 成对参数、无条件 `--unshare-net`、`--clearenv` + 白名单、`--ro-bind-try`、密钥环境剔除、bwrap 缺失返回 `sandbox_unavailable`。
- 工具输出截断与脱敏。`tool_calls` 审计写库（`name`、`tier`、`input_json`、`status`、`exit_code`、`output_ref`、`output_bytes`、`truncated`、`approval_id`、`sandbox_mode`、`started_at`、`ended_at`）。
- 审批事件与 M1 状态机、SQLite `approvals` / `saved_rules` 接线。`tool.approval_required`、`tool.result` 事件。
- MCP stdio 客户端最小实现，崩溃 / EOF / 5xx 记 `mcp_unavailable`，支持 reconnect，不访问 remote MCP。

验收产物

- P-01…P-12 全部通过。P-09 包含本机 `sandbox_unavailable` 拒绝证据，以及可用 bwrap 环境上的真实执行证据（含无 `.git`、无 `.molt` 目录用例）。
- **真实 bwrap argv 断言**。src / dest 成对、`--unshare-net` 存在、`--clearenv` 与白名单、密钥环境不存在、非 git / 无 `.molt` 可执行、bwrap 不可用不降级。
- E2E-1 使用 mock provider 完成读 → 写 → 答闭环。
- F10 MCP 崩溃与重连用例。输出截断与脱敏测试。密钥扫描确认 DB / 事件 / 日志 / argv 无密钥。
- 证据目录含宿主能力记录。本机真实 exec 若仍因宿主限制失败，必须标 BLOCKED 并在可用隔离环境补跑，不得改写为 PASS。

退出与回滚。沙箱不可用时 exec 全局拒绝，只保留 read / write。不写 kernel。不启用 TUI 真实 Approval。

### 5.5 M4 TUI 真实接线（P1 收口）

交付物

- TUI HTTP / SSE 客户端（ADR-0020 D4 的 `ureq` 在后台线程，经 `mpsc` 回传 UI 线程）。启动读取 agent 发现文件并 `GET /v1/health`，失败显示 Startup 错误卡与重试，不自动 mock（INV-12）。
- Chat 走 agent SSE。Provider key 目标态移到 agent，TUI 不持 provider key（需 C1 / Q8 决定）。
- Approval modal 接真实 `/v1/approvals`，`y` / `A` / `x` / `Esc` 对应 `once` / `always` / `reject`。`always` 显示将写入规则并允许编辑。审批期间禁止发新消息。
- Tree 接真实 SQLite 会话树，支持 fork、切 leaf 与会话侧 rollback（session 目标）。文件回退仍拒绝，配置目标与配置 DAG 仍 unavailable，Diff apply / restore 仍拒绝。
- SSE 断线重连与 410 全量重同步。F1 / F2 / F11 的 TUI 行为。

验收产物

- **真 PTY 场景**（扩展 `scripts/tui_pty_acceptance.py`，不替换现有场景）。启动发现、Chat SSE、Approval 三态、Tree fork、断线恢复与 F11。
- 真 TUI 工作区闭环的 E2E-1 记录。失败分支（后端 down、state 不符、410、审批丢失）。
- `cargo test -p molt-tui --offline`、`cargo fmt --all -- --check`、`cargo clippy -p molt-tui --all-targets --offline -- -D warnings`、`scripts/tui_gate.sh` 通过。G 板块基线记录的 10 个 PTY 与 14 项矩阵不回退。
- **静态检查**。TUI 无 kernel socket / broker 引用（INV-2）。目标态 TUI 无 provider key（INV-6）。未交付面板仍 fail closed（INV-12）。
- 证据目录与独立复核记录。

退出与回滚。保留 `--mock`。agent 不可用时回到 Startup 错误卡，不退回直连 provider 或假装成功。

### 5.6 M5 TS broker + golden（P2）

交付物

- `agent/src/broker/{kernel,index,journal,publish,recover,guard}.ts`，逐条复刻 Python `VersionSandbox` 语义。`_session` 非等待 flock、拿不到即 `writer_conflict`。`_load` / `_save` 使用 canonical 序列化与 tmp + fsync + rename + 目录 fsync。`_publish` 先 `put index` → `manifest.create({ROOT: files})` → 写 `pending{expected, params}` → `generation.commit`。`_complete` 校验 `manifest_hash`、`committed_at`、`generation == expected + 1`。`recover` 按原 ID 查 `request.status`，committed 结算，not_found 且基线一致原参重放，基线已变保留意图报冲突。
- state 根布局 `<agent-home>/workspaces/<ws>/state`。`broker.json` 合同 `molt-agent-broker/1`。`broker.lock` 与 `candidates/`。`sessions.db` 在 agent-home，不在 state 内。state 根隔离拒绝启动（`molt-synthetic-versions/1`、`project-session.json`、未知合同 `exit 2`）。
- 连接既有 `molt-kernel serve` 或缺失 socket 时启动 serve 子进程并等待 handshake。`SERVER_LOCK` 是正常服务锁。写互斥由 `broker.lock` 与 kernel `LOCK` 保证。
- `clock()` / `nextRequestId()` 注入点。TS 新建请求 `agent-<ulid>`。golden 回放注入 Python 原字符串。
- managed 与 workspace 快照分别按现行 managed 预算与已确认 workspace 目标预算实现。workspace 排除项、symlink 拒绝与 secret scan。`.git/` 排除且不恢复。

验收产物

- G-01…G-09 golden 回放。`index.json`、`broker.json`、generation、`manifest_hash`、`committed_at` 与事件对象路径逐字节相同，禁止任何归一化。失败输出首个 JSON Pointer。
- state 根隔离门禁（三类冲突 `exit 2`，`SERVER_LOCK` 不误报）。
- S-01…S-04 单写者。R-01…R-04 恢复。F5 / F6 / F7 / F8 用例。
- 静态检查 `node:net` 仅在 `agent/src/broker/**`。kernel 无 diff。Python `molt version` / `molt project` 回归通过。
- 证据记录夹具 capture、golden 比对输出、源码与包 SHA-256、退出码。

退出与回滚。TS broker 未通过 golden 前 Python `VersionSandbox` 仍是唯一 broker，不得接线 TUI 或写入 kernel。

### 5.7 M6 配置 DAG / diff / routing / apply + genome（P2）

交付物

- `configs` / `config_edges` 表与 DAG 操作。`id = 'c_' + sha256(canonical(body))[:16]`。`derive` / `merge` / `apply` / `rollback` / `diff`。`config_edges` 是唯一事实源，`configs.parent_ids_json` 只是读投影。merge 取双父共同祖先逐字段三方合并，冲突返回 `409 merge_conflict` 并保留候选。apply 校验 `scenario_version`，不一致 `409 scenario_mismatch`。rollback 新建节点不改历史。
- 统一配置字段与 genome 投影。字段覆盖 spec §12 全部顶层与子项。`genome_id = "sha256:" + sha256(canonical(genome 去掉 genome_id))`。`parent_id` 取 `config_edges` 中 `kind=derive` 主父，不从 v1 genome 推导。跨 `scenario_version` 不可比。
- `off` / `suggest`（默认）/ `auto` 路由。特征 `task_class_hash` / `tokens_est` / `needs_tools`。top-k ≤4。按历史成功率 / 墙钟 / 成本 / pin 打分。`auto` 达门槛才切换并写 `usage.route_decision`。连续失败或改 pin 回落 `suggest`。只在同 `scenario_version` 内统计。
- broker 把 `prompt` / `tools` 落成 managed 快照并回填 `path → sha256` 到 `genome.artifacts`。
- Settings Live 接 DAG / diff / apply。`config.applied` 事件。TUI 文案区分 `suggest` 理由与用户一键采用。

验收产物

- **genome parity**。同一配置经 Python `molt/core/genome.py:25` 的 `compute_genome_id` 与 TS 投影计算，`genome_id` 字节一致（含 `sha256:` 前缀）。不一致时硬失败，不进入 P2 验收。
- **DAG**。derive / merge / apply / rollback / diff、merge 冲突保留双方、scenario_version 隔离、`config_edges` 与 `parent_ids_json` 一致性的用例。
- **routing**。默认 `suggest`。`auto` 门槛与回滚。`off` 只用 pin。`usage.route_decision` 写入与统计隔离。
- Settings 真 TUI 验收（DAG 查看、diff、apply、跨版本拒绝、无 config 后端时 fail closed）。
- `molt project` 回归不受影响。只读视图零写入。

退出与回滚。关闭 `routing.auto` 与写路径即可回到只读。配置 DAG 只增不改，不删除历史节点。

### 5.8 M7 文件回退 + Diff apply / restore + 收口（P2）

交付物

- checkpoint 时机固定为 `turn.started` 之前、写工具批次成功之后、回退之前。`payload_json` 固定含 `{generation, manifest_hash, workspace_snapshot_id, archive_id?}`。
- 文件回退走最近 checkpoint → 备份当前工作区 → `broker.materialize` 导出目标状态 → 以当前 head 为父前向提交新 generation。不调用 kernel `rollback`。无 checkpoint 返回 `409 cannot_restore_files`。只恢复工作树文件，不恢复 `.git/`。
- `/tree` rollback 三复选 `targets{session, config, files}`，默认 `session=true, config=true, files=false`。禁止三目标全 false（`400 invalid_request`）。只有勾选 files 时才需第二次确认，第一次 Enter 展示文件数、目标 checkpoint 与备份路径，第二次 Enter / `y` 提交，`Esc` 回退到复选。仅回退 session / config 时第一次 Enter 即应用。
- Diff apply / restore 只在新的书面决定 / ADR 通过后实现。决定必须覆盖 hunk 应用目标、冲突与 stale generation 处理、权限动作（`fs.write` / `workspace.rollback`）、审计与回滚方式。决定前保持拒绝，restore 继续以 Versions `b` 与 checkpoint 方案为替代。

验收产物

- E2E-2（真实 kernel 与隔离 state 验证 managed 快照）、E2E-3（提交后断线按原 ID 恢复）、E2E-5（会话 + 配置 + 文件回退逐字节一致）。
- Z-01 只读命令零写入（文件系统树快照）。G 组全绿。`molt project` 回归不受影响。
- 三复选与二次确认的 TUI / PTY 场景。无 checkpoint、空回退、stale 冲突、pending 恢复场景。
- **候选包验证**。记录精确路径、SHA-256、隔离安装位置与源码绑定，从仓库外验安装包。
- 最终独立复核记录（未参与实现的维护者或 agent），不替代正式 C1 门禁。

退出与回滚。关闭文件回退与 `routing.auto`，broker 保持只读或停用。历史只增不改。

## 6. 最小首个编码切片建议

推荐以 **M1 纯离线权限判定核心 + 审批状态机** 作为第一个编码切片，前置是 M0 决策包完成且 ADR-0023 获接受（或 FeiSaMa 给出明确的限范围启动决定）。

| 项 | 内容 |
| --- | --- |
| 切片名称 | 离线权限判定核心与审批状态机（`agent/src/permissions/*`） |
| 包含 | 规则模型、last-match、多资源聚合、deny 优先且不可被 `always` 覆盖、`once` / `always` / `reject` / `timeout` / `cancelled` 状态机、P-01…P-12 的离线判定用例（P-09 真实执行留到 M3） |
| 不包含 | kernel 写入、kernel socket、HTTP / SSE 服务、SQLite、provider 调用、工具执行、bwrap 真实执行、MCP、TUI 接线、配置 DAG、记忆 |
| 需要的批准 | ADR-0023 接受或限范围启动决定。Q9 / 0023 X1 `always` 作用域与 TTL。新 `agent/` 包与 Node 24 + pnpm 12 工具链。CODEOWNERS 契约 / ADR owner FeiSaMa |
| 通过标准 | `pnpm --dir agent typecheck`、`lint`、`test` 通过。P 矩阵离线用例与 deny / timeout / cancelled 边界用例通过。本切片无网络 / 进程 / kernel 调用。证据目录记录命令、退出码与源码摘要。不改 TUI / Python / kernel |
| 失败即停 | 若 ADR-0023 未获接受或 Q9 未定，不开始编码，只保留 M0 决策提案 |

选择理由

1. 该切片是纯函数与状态机，无 kernel、无网络、无 SQLite、无 bwrap 依赖，爆炸半径最小，可整目录回退。
2. 它直接落实 Phase 2 完成条件中的安全底线（权限覆盖工具与资源访问、deny 优先、审批三态、未响应不当作允许），并直接对应 P-01…P-12 中除 P-09 外的多数用例。
3. 它不被 Q2（SQLite 能力）、Q8（provider 出网）、ADR-0021（broker golden）阻塞，能在 M0 决议后立即验证权限语义，且是 M2–M4 的共用模块。
4. 它不提前放开任何 Live 面板，不改变现有 TUI / CLI 行为，符合 INV-12 与 G Option A。

未作为首切片的选项

- SQLite 会话树需要 Q2 / Q5、v3 契约与 ADR-0022 先定稿，且涉及存储与迁移。
- 工具执行 / bwrap 需要真实沙箱宿主与 Q8，当前宿主执行探测已失败。
- TS broker 属 P2，需 ADR-0021 接受且 G-01…G-09 与 state 隔离门禁先跑通，并会触达 kernel 写入。
- 配置 DAG / 路由属 P2，需 ADR-0025 与 Q7 / X1–X4 定稿，并依赖 agent + SQLite。
- TUI 接线依赖 M1–M3 的后端，不能先改 UI 制造可用假象。

## 7. 需要 FeiSaMa / ADR 批准的事项

以下事项在获得明确批准前不得实施。CODEOWNERS 归属为契约域 `@FeiSaMa`（core、Rust kernel、Python kernel 客户端 / mirror / 迁移、protocol、ADR），schema 共同 owner 为 `@FeiSaMa`、`@By-Diamond`、`@dong856`。

| 事项 | 为什么需要批准 | 批准方 |
| --- | --- | --- |
| ADR-0020 / 0021 / 0022 / 0023 / 0025 从 Draft 转为接受，或给出限范围启动决定 | 这些 ADR 是目标设计，不是现状。ADR-0023 D8 要求先按 D1–D6 与 P-01…P-12 验收再接线。ADR-0021 D8 要求 G-01…G-09 与 state 隔离先跑通。ADR-0025 D7 要求 X1–X4 先定稿 | FeiSaMa（ADR owner）+ 维护者 / 用户 |
| 新建 `contracts/schema.sql`、`contracts/openapi-v3.json`、`contracts/events.schema.json`、`contracts/README.md` | 新增 v3 契约面，涉及存储 / HTTP / SSE 语义。不得以代码实现替代契约评审 | FeiSaMa + schema 共同 owner |
| 新建 `agent/` 包与 Node 24 + pnpm 12 工具链 | 新源码、新包必须独立验收。本机 Node 为 v26.15.0，与 ADR 约束不一致。依赖许可与锁版本需审查 | FeiSaMa + 维护者 |
| 开始权限引擎 / 工具执行器实现 | ADR-0023 重启条件。Q9 / X1 `always` 作用域与 TTL 影响 `saved_rules` 表与审批 UI。Q8 影响 provider 出网与 remote MCP | FeiSaMa + 维护者 / 用户 |
| 开始 TS broker 实现 | ADR-0021 D8 重启条件。X2（`node:sqlite`）、X3（golden 夹具复用）、X4（tar 单对象）、A5 / A6 未决 | FeiSaMa + 维护者 / 用户 |
| 开始配置 DAG / routing 实现 | ADR-0025 D7 重启条件。Q7 / X1 auto 门槛、X2 context 投影、X3 TTL / 归档、X4 `.molt/config.json` 导入未定 | FeiSaMa + 维护者 / 用户 |
| Diff apply / restore 语义与新 ADR / 决定 | 当前无已接受 ADR 定义 hunk 应用、冲突、权限动作、快照 / 工作区写入与审计。不定义就实现属于发明契约 | FeiSaMa（ADR）+ 维护者 / 用户 |
| spec §17 阶段顺序与 `S/P/R` 在 P1 的归属调整 | 若要让 TS broker 或配置能力前移，或把 S / R 放到 P1，需要修改已写明的“P1 未通过不得开启 P2 kernel 写入”纪律 | 维护者 + FeiSaMa |
| 任何 kernel 改动或 manifest 语义变化（含 A6） | kernel 零改动是硬边界。确需新能力必须另立 ADR，不在本范围夹带 | FeiSaMa + 新 ADR |
| 宿主级 bwrap / user namespace / mount 改动 | 当前宿主 bwrap 执行失败。宿主级修改属于系统边界，G / P 板块规则要求先经 FeiSaMa | FeiSaMa |
| C1 目标态密钥边界调整（TUI 不持 provider key） | 改变现行 TUI 进程持 key 的部署信任边界，依赖 ADR-0020 与 Q8 | FeiSaMa + 维护者 / 用户 |
| 记忆（ADR-0024）重启 | 已归档。重启需 Q2 / Q6、X1–X4 与存储契约定稿，并新建或重开 ADR | FeiSaMa + 维护者 / 用户 |
| 任何对外推送、PR、发布或正式门禁变更 | 本任务不授权。后续操作按 AGENTS 与板块规则另行确认 | 维护者 / 用户 |

## 8. 明确不做 / 不声称

- 本文不实现任何契约、代码、迁移、测试或脚本改动。不改 `crates/molt-kernel`、冻结 v1 schema、`docs/protocol.md`、`tools/c1_equivalent/run.py`、正式门禁或既有证据。
- 不调用真实模型、网络、外部账号或正式用户 state。所有后续验收只能使用合成数据、临时目录、隔离 state 与 mock provider。
- 不声称 P1 agent 闭环、权限引擎、配置 DAG / 路由、SQLite 会话树、TS broker、bwrap 工具执行或 TUI 目标态密钥隔离已交付。
- 不把 G 板块 Option A 的 TUI 可用结论外推为 P1 / P2 能力。Live 下 Approval、config DAG / diff / routing / apply、Tree fork / rollback、Diff apply / restore 继续显式不可用，直到对应里程碑通过验收。
- 不把演示数据、JSONL 会话、摘要、工具自报结果或模型输出当作真实外部事实或授权依据。
- 不改变 `molt project` / `molt version` 现行路径与 kernel 事务语义。不恢复 v1 读取或迁移。
