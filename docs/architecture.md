# molt 架构

molt 为使用 Agent 的本地工作流提供状态事务、版本管理与审计。项目 CLI 可以把配置、提示词和
工具文件保存为一组快照。新作业在启动时取得一棵只读文件树，按相对路径读取同一版文件。
kernel 持久化不透明状态，Python 应用层管理文件工作流与证据。

**实现可以更换，证据要能追溯到产生它的版本。** 生成候选、执行任务、验证结果和反思
可以由不同的人或程序承担。提示词和 Token 用量只在相关工作流中有意义，kernel 无需理解
它们。现有执行路径仍须满足各自的 Session、权限、审批和副作用约束。更换实现时如何判断
历史结论能否沿用，见[更换实现与历史复用](roadmap/long-term-architecture.md#更换实现与历史复用)。

接入现有程序可以从[项目级 CLI](operations/version-cli.md#项目级-cli) 开始。直接提交状态的
应用见[外部集成契约](operations/external-integration.md)，维护 kernel 状态见 [kernel CLI](operations/kernel-cli.md)。
第三方接入、回归与公开分发的建议见[发展路线](roadmap.md)。文档总导航见 [docs/README.md](README.md)；长期架构原则见[长期架构](roadmap/long-term-architecture.md)与 [ADR-0046（Accepted）](decisions/0046-architecture-principles.md)。

| 路径 | 职责 |
| --- | --- |
| `crates/molt-kernel/` | 管理不透明 CAS 对象、manifest、generation、持久日志、归档、检查点和 GC。通过 UDS 接受来自本地客户端的请求。 |
| `molt/project_cli.py` | 项目配置、独立编辑目录、预览与保存、固定快照的文件树，以及可选的 OpenCode 启动入口。 |
| `molt/version_cli.py`、`molt/versioning.py`、`molt/version_files.py` | 工作区与版本命令、broker、分支和审计索引、文件捕获与快照导出。 |
| `molt/` 其他模块 | 通用 Python CLI、UDS 客户端和共享文件操作。 |
| `schemas/v1/` | 冻结的历史 v1 schema。字段说明见生成的[协议参考](protocol.md)。 |
| `examples/` | 通用事务客户端和本地配置与工具版本工作流。版本示例包含受控提案、固定版本运行和可回链摘要。 |
| `packaging/` | Linux 用户服务、候选安装包构建与隔离验证。 |
| `tests/` | 事务、恢复、旧入口拒绝、隔离工作流和审计验收。 |

## 提交与恢复

调用者上传内容，组成 manifest，并以稳定 request ID 提交 generation。kernel 在单写者锁下验证对象和请求，写入持久日志，再更新可见指针。提交结果未知时先查询原 request ID，必要时按原参数恢复。读取者以同一个已提交 manifest 解析整套版本。

从断线或进程崩溃恢复见[事务语义](research/v2-transaction-state-machine.md)和 [CLI 参考](operations/kernel-cli.md)。可信主体可独立保管 checkpoint，用于核对日志前缀及状态完整性。

## 配置与工具版本

项目级 `begin` 从指定分支头建立可写编辑目录，记录 generation 和分支头。`preview` 列出
受管文件的增删改路径。`save` 校验编辑开始时的前置条件，并把文件内容和操作者给出的理由交给
broker。遇到过期基线或结果未知时，编辑目录仍可用于检查。结果未知使用原 request ID 恢复。

broker 将快照及其父节点、分支引用、活动快照和证据索引纳入一次事务。回退切换活动快照，
保留分支头和历史。受管文件读取以已提交的活动快照为起点，导出完整的只读目录供一个新作业
使用。旧读者可以继续读取此前固定的目录。编辑目录有自己的生命周期，回退后若要从目标
快照继续开发，可从该快照建分支。导出树发布、索引记录和只读盘点属于交付或观察，不是
reservation、lease、pin、保留期或删除保护；当前也没有 GC、去重或删除实现。

普通保存记录操作者提供的理由与来源。隔离提案入口另外记录生成主体、判断、校验结果和
批准来源。v3 摘要区分原始事件、可重算的快照投影和未验证的模型推断，旧 v2 摘要保留
回读与输入哈希复核路径。摘要生成失败时原始证据仍可读取。
[摘要指南](operations/version-cli.md#离线提案与摘要) · [设计](decisions/0018-agent-snapshots-and-audit-digests.md)

### 项目治理（现行）

`molt project mode`、`advise`、`skip` / `draft` / `promote`、本地 sidecar、`begin` / `read-tree` / `opencode` 的树元数据与 `trees.jsonl` 索引均位于 Python 应用层。这层帮助使用者判断这次变化是否值得保存、为什么，以及保存依据是什么。kernel 负责快照事务、CAS 对象存储和事务审计，治理规则与本地记录独立于 kernel 事务语义。

- `off` 是协作式工作流约束，不是权限系统：它约束 `save` 的提交路径，显式 `--mode on` 可覆盖，独立的 `project promote --id` 仍可运行；不能阻止调用方绕过这些命令直接操作。`--actor human` 是调用方自报字段，无法验证身份或实际授权。
- `advise` 对调用方输入应用确定性规则。判断依据限于所提供的输入，真实变化须另行核实。
- 本地 sidecar 及其 audit 哈希链可用于复核记录，其保证范围不含防篡改（tamper-proof）。
- 树元数据与索引写入为 best-effort。`trees.jsonl` 独立于 sidecar 的 audit 哈希链。导出树当前没有 GC、去重或删除机制，`opencode` 生成的树在作业启动前写入同一索引。`trees` 提供索引视图，`tree-inventory` 只读盘点 `edits` / `exports` 根下的 slot、`preparing` / `project` / `meta.json` 与索引引用，`trees --check-metadata` 严格核对整个索引与其引用的 meta 载荷；三者都是只读观察，不实现 GC、删除或保留判断，`missing` 不代表可删除。发布、索引与这些观察都不产生 reservation、lease、pin 或保留期保护，也不构成删除授权。字段与检查语义见[项目本地状态契约](operations/project-state.md#tree-metadata-and-index)、[元数据检查](operations/project-state.md#tree-metadata-check)与[只读盘点](operations/project-state.md#tree-inventory)。生命周期与 GC 安全语义见 [Tree Lifecycle 提案](research/tree-lifecycle.md)。

## 兼容性与边界

ADR-0019 将 v1 语义审计与迁移留在对应的历史发行归档。kernel 仅处理不透明对象和事务。外部业务结果由外部系统确认。本地状态回退的效力止于受管状态。

每个工作区由同一本机用户独占。程序可直接消费 `molt project read-tree` 返回的目录。
固定快照的输出字段、路径校验和导出生命周期见 [Workspace Reader v1 契约](operations/workspace-reader-contract.md)。
可选的 OpenCode 启动入口会为新作业设置临时 HOME 和 XDG 目录。需要限制网络或宿主文件访问时，
使用单独的隔离启动器。

## TUI 与版本工作区

`crates/molt-tui` 是当前已交付的终端界面（P0 原型 + 部分现行路径）。现行路径与 v3 目标分层不同，不能把目标态当作现状：

| 路径 | 现行（2026-12-29） |
| --- | --- |
| 入口 | `molt` 无参且 stdin/stdout 均为 TTY → `execv molt-tui`；`molt tui` 为显式子命令 |
| 缺 `molt-tui` binary（现行行为） | 裸 `molt` + 双 TTY → stderr 诊断 + `exit 2`；非 TTY / `MOLT_NO_TUI=1` → help + `exit 0`；显式 `molt tui` 缺 binary → `exit 2`；非法 `MOLT_TUI_BIN` → `exit 2`（Q11/X2 已于 2026-12-29 确认并收口） |
| Chat | TUI 进程内直连 DeepSeek 流式 API，读取 `DEEPSEEK_API_KEY` 或 `MOLT_API_KEY_HELPER`；不经过 agent 中间层 |
| 会话存储 | 本地 JSONL（`$HOME/.local/share/molt/sessions/<id>.jsonl`）；不是后端服务，也不是 SQLite |
| Versions | `--version-workspace` → 子进程 `molt version` → Python broker → kernel；TUI 不直接接触 kernel socket；文件恢复（`b`）= 导出 `main` 直接前任文件树 + 前向提交，2026-11-28 独立 PTY / 真实 CLI 验收通过 |
| Tree / Settings / Diff / Approval | Mock 模式仍显示 MockData；Live 下 Tree 在未连接版本工作区时只读展示本地 JSONL 会话与事件，在 `--version-workspace` 下展示固定 snapshot 的只读导出文件树（不显示 Mock 节点，fork/rollback 明确不可用）；Live Diff 对比活动受管快照与其 descriptor 单父（显式 empty/unsupported/error/unavailable，不提供 apply/restore）；Live Settings 为只读 provider 视图（model、脱敏 endpoint、配置状态、单独标注的本地 workspace 信息），config DAG/diff/routing/apply 显式不可用并拒绝；Approval 仍为 MockData，Live 无真实源时显式 unavailable（C4 / B1 其余部分待修） |

C1 凭据边界：现行 Chat 直连把 provider key 放在 TUI 进程内存，相对目标态扩大了暴露面（进程转储、同 UID 进程、日志 / 错误串误带）。spec INV-6 的脱敏要求仍强制：key 只从 env / `MOLT_API_KEY_HELPER` 读，不进入 argv / 日志 / 错误串，`ProviderConfig` 的 `Debug` 打码。spec INV-2 原约束保持：TUI 不直接接触 kernel socket。目标 v3 分层是 TUI `--HTTP/SSE-->` TS agent `-->` TS broker `--UDS-->` kernel；目标态 TUI 不持 provider key。该目标层尚未交付（根目录无 `agent/`，无 `.ts`、无 `package.json`）。

Live Diff（G0/G2 首切片）同样只经现有 `molt version` 只读路径读取活动受管快照与其 descriptor 单父：`status` / `show` / `export`，不调用任何写命令；导出在独立 0700 私有目录校验后清理，失败 fail closed 且不显示部分 diff；`--mock` 与 `--selftest` 的 Diff 使用演示数据。交互模式下 `--mock --version-workspace PATH` 仍连接真实本地工作区，Versions 可写入，Tree 只读显示固定快照。多父（merge）、根快照、非受管快照、无工作区、空工作区与读取/校验错误均显式显示对应状态。详见[集成契约](operations/tui-integration.md#live-diff只读快照对比)。

Live Tree（G2 垂直切片）在未连接版本工作区时读取现有本地 JSONL 会话存储：列出真实会话与预览，按需展开真实事件（角色、时间戳、内容），显式区分 malformed line 跳过计数与读取错误，并支持只读刷新；JSONL 只是本地聊天记录，不是 kernel 事务历史，也不是外部事实证据。`f` fork 与 `r` rollback 在该视图明确拒绝，不修改 Mock 状态；连接 `--version-workspace` 时仍显示 Versions 面板固定 snapshot 的只读导出文件树。详见[集成契约](operations/tui-integration.md#live-tree只读-jsonl-会话与版本树)。

显式传入 `--version-workspace` 后，Versions 调用配套 CLI，由 broker 通过 Unix socket 提交 kernel 事务。保存带预期 generation 和 head，冲突保留草稿；成功回执里的 generation、snapshot、event 和 request ID 来自同一次响应。版本工作区可读取显式固定的 snapshot 导出（这是只读导出路径，不是会话 Tree 面板的真实数据源）。C5 前向恢复（2026-11-28）已实现：TUI `b` 只恢复当前 `main` 的直接前任文件树——导出该只读树、写本地清单，并以面板缓存基线的 generation 与 main 头发一次 `commit-files --activate`；switch（含切回 main）、rollback、旁支 active 写入并激活 main、非激活推进 main 均显式拒绝，不调用 kernel `rollback`。结果区分成功、无效果、拒绝与未知，未知禁止换新 request ID 盲重试；2026-11-28 通过独立 PTY / 真实 CLI 验收（自然态、两版恢复、真实 stale、同树 merge 后按 `b` 无变化、空树恢复五场景）。可用 `--molt-bin` 指定配套 CLI 的绝对路径，`--mock` 只影响此模式下的 Chat 等演示数据，Versions 的保存仍会写入所选工作区。[运行示例](operations/version-cli.md#终端界面)

阶段口径与 spec §21 一致：TUI 为已交付 P0 原型加部分现行路径；完整 P1 agent 闭环未开始。

## 详细架构文档索引

- [文档导航与权威职责](README.md)：统一阅读路径与各类信息的权威来源。
- [架构分层与模块职责](architecture/architecture-map.md)：分层、模块职责与进程边界总览（as_of 2026-12-13 参考快照）。
- [数据流](architecture/data-flow.md)：事务提交与文件工作流的数据流向。
- [状态模型](architecture/state-model.md)：持久状态、generation 与提交点模型。
- [模块依赖图](architecture/module-dependency-map.md)：依赖方向与禁止的反向依赖。
- [不变量图](architecture/invariant-map.md)：核心不变量及其验收对应关系。
- [决策记录](architecture/decision-log.md)：关键架构决策、取舍与失效条件。
