# ADR-0027：项目模式、策略与确定性建议层

第一实现切片的实现规则与验收见 [project advise 契约](../operations/project-advise.md)。
后续本地记录与 promote 切片见 [project state 契约](../operations/project-state.md)。
本地 mode 状态与解析切片见 [project mode 契约](../operations/project-mode.md)。

| 字段 | 内容 |
| --- | --- |
| 状态 | Draft（P1 本地核心已实现；树元数据/索引已实现；剩余 kernel ext/GC/独立试用） |
| 基线 | `main@977d363` |
| 关联 | GitHub issue [#42](https://github.com/FeiSaMa/molt/issues/42) |

## 摘要

本 ADR 为 `molt project` 定义项目级 policy 和确定性建议入口的受限设计方向。推进顺序是先固定 M1 Workspace API/Reader 契约，再开展第一实现切片。历史首切片只包含只读 policy 解析与纯函数 `molt project advise`，不执行保存、提交或其他工作流动作。后续已实现 save mode 路由、sidecar、draft/promote 和 advice 绑定，具体见操作契约。

策略属于 project 应用层，不改变 kernel 事务语义、不修改冻结的 v1 schema、不改变 `project.json` 现有四键，也不把建议或本地元数据声明为可信执行证明。`save --advice` 通过 manifest 将建议绑定到 save 捕获的受管文件内容，并检查策略、模式、模式来源和分支仍一致。

## 背景

当前 `molt project` 提供 `begin`、`preview`、`save`、`recover`、`switch`、`rollback`、`read-tree` 和 `opencode`。`save` 要求 `--reason`，项目配置为静态 `project.json`。小型改动也要经过编辑树和快照流程，调用者缺少只读建议路径。

随机命名的编辑树和导出树缺少任务索引。Agent 也没有稳定的项目级策略接口来解释何时跳过、暂存或提交。把这些状态写成 kernel 事件会推进 generation，并混淆本地建议与已提交快照的证据等级。

## 决策

### 顺序与范围

1. 先固定 M1 Workspace API/Reader 契约，明确 project 应用层可读取的 workspace、policy 和 Reader 输入边界。
2. 第一实现切片只做 `.molt/policy.json` 的只读解析、校验，以及纯函数 `molt project advise`。当前后续切片已实现 save mode 路由、sidecar、draft/promote 和 advice 绑定。
3. 第一实现切片不实现 mode 对 `save` 的路由、skip/draft sidecar、promote、kernel `ext`、树索引与 GC，以及任何 LLM 决策。当前后续切片已实现 save 路由、sidecar、advice 绑定，以及 `begin`/`read-tree`/`opencode` 的树元数据与本地索引；kernel `ext` 与 GC 仍未实现。Issue #42 的 save mode 路由见 [project mode 契约](../operations/project-mode.md)，树元数据与索引格式见 [project state 契约](../operations/project-state.md)。

### Policy 归属与格式

policy 属于 project 应用层，唯一约定位置为仓库根目录 `.molt/policy.json`，格式标识为 `molt.policy/1`，并带有明确版本号。解析器严格拒绝未知字段、超限文件和无效值；格式演进须通过版本化处理。

policy 与 `project.json` 分离。`project.json` 继续严格接受现有四键 `workspace`、`edits`、`exports`、`files`。新格式不进入 `schemas/v1/**`，不修改生成协议文档，也不修改 kernel。

第一实现切片采用只读解析，`advise` 的 mode 按 CLI、环境、mode 文件、policy、内置默认值的优先级解析。提供 `--config` 时，读取该配置所指 workspace 下的 `project-state/mode.json`。它不创建缺失目录、不写 policy、不连接 kernel，也不把凭据存入 policy。错误输出不得回显敏感原文。policy 发现路径与读取边界须在 M1 Workspace API/Reader 契约中固定。

### Mode、兼容与命令入口

旧 `save` 的默认行为保持不变。Issue #42 将本地 mode 路由和 advice manifest 绑定接入 `save`，内置 `auto` 且 `require_advice: false` 时维持旧提交路径；显式提供的 advice 始终校验，`require_advice: true` 在 `auto`/`on` 下要求 advice。resolved `off` 仅允许显式 `--mode on` 提交覆盖，`--mode auto` 不能绕过，`--mode draft` 不带 `--promote` 时仍只写本地草稿，`--mode draft --promote` 同样被 `off` 阻断；成功覆盖 off 的提交在 kernel 提交与 session settle 后追加本地 `off_override` 记录。具体路由及 `--mode` 覆盖规则见 [project mode 契约](../operations/project-mode.md)，记录格式见 [project state 契约](../operations/project-state.md)。

`molt project advise` 可在不提供 `--config` 时运行。其他现有 project 子命令的配置参数和行为保持现状。`advise` 只读取必要的 policy 与调用方提供的输入，不调用 git，不连接 kernel，不创建目录或树，也不读取或 stat `--changed` 指定的文件。

### 确定性建议

建议由 policy、规范化路径和显式统计规则计算，不由模型决定。Agent 可提供任务信息和路径列表，但不能定义规则或更改 policy。候选 decision 为 `skip`、`draft`、`snapshot`、`ask`，理由顺序稳定；冲突按 `ask > snapshot > draft > skip` 处理。`ask` 表示已成功生成建议，输入或 policy 错误返回错误状态。调用方必须检查 JSON 输出与 stderr，不能只依赖退出码。

输出格式为 `molt.advise/1` JSON，至少包含 decision、mode 及来源、输入文件列表、统计、branch、confidence、reasons、`requires_human`、`save_allowed`、guard、managed 状态和 policy 摘要。稳定建议标识只能基于稳定输入与 policy 摘要，不包含生成时间等易变字段。

阈值 `1/10`、`5/50/2`、`20/400` 与 confidence `0.6` 是版本化的试行参数，用于建议规则的初始校准，不构成安全或质量保证。输入不完整或置信度低于 `0.6` 时，建议转为 `ask`。具体参数含义、边界和理由须落实为可测试规则，并随格式或规则版本管理。

### 路径规范化与内置规则

输入路径按仓库相对 POSIX 路径处理。解析时拒绝绝对路径、`.` 或 `..` 路径段、反斜杠、控制字符和 NUL；对 Unicode 字符串执行 NFC 规范化；匹配区分大小写。路径解析必须拒绝 symlink。内置敏感路径、policy 自身变更以及契约路径规则不可由用户 policy 降级。路径规则一律在上述规范化后匹配。

### Advice 与保存边界

`save --advice` 校验 advice identity、决策、当前策略摘要、模式及来源、分支、changed-path managed 标记和 manifest。Manifest 对 save 捕获的全部现存受管文件计算 canonical JSON SHA-256，而不是只覆盖 advice 的 changed paths。`require_advice` 在 `auto`/`on` 下要求提供 advice；显式提供 advice 时始终执行校验。

这是合作式工作流门禁，不是对抗性安全控制。`advice_id` 是普通内容哈希，只检查 advice 文件内容自洽，不证明 advice 由 `advise` 生成。能写 advice 文件的同一 OS 用户可以改写 decision 并重算 ID；直接调用 `version commit` 也可绕过 project 门禁。本设计不声称 tamper-proof。

Advice 计算与 save 捕获不是一个原子文件系统快照。若 advice 生成后文件、policy、mode、mode source 或 branch 发生变化，save 校验失败；该绑定不声称消除校验与提交之间的并发修改窗口。此切片不写 kernel `ext`。

### 身份声明与人工批准

若接口保留 `--actor human`，它只是一项无认证效力的调用者声明，不能证明发生了人工批准，也不能作为权限条件。脚本或 Agent 可以传入该值，因此该参数不能阻止自动化调用。需要人工批准或权限控制时，必须另行设计可验证机制，本 ADR 不提供该机制。

### sidecar、draft 与树元数据

“首版范围不定义 sidecar”描述的是历史首切片范围。该首切片不实现 `skip`/`draft` 记录、完整 draft blob、`why`、`drafts` 或 `promote`。后续 sidecar 切片已实现 `skip`、`draft`、`drafts`、`why`、`promote` 和 `off_override` 记录。现行 sidecar 格式、容量、权限、原子写、并发、恢复与清理契约以 [project state 契约](../operations/project-state.md) 为准。

sidecar 必须位于 workspace 外，或排除出 Git、受管文件集合和导出树。

`begin`、`read-tree` 和 `opencode` 已实现本地树元数据与追加式索引。`meta.json` 写入树槽，`trees.jsonl` 写入 sidecar，`molt project trees` 只读查询。目录名仍为 `molt-tree-<random>`，label/task/session 不进入目录名，task 只保存摘要，也不写入 kernel `ext`。GC、去重与删除仍未实现。`read-tree` 只返回已提交快照，未 promote 的 draft 不包含在 `read-tree` 中。

### Agent、kernel 与既有边界

本 ADR 不改变 kernel 的不透明对象和事务职责，不把业务策略或建议写入 kernel，不改变事件格式或推进 generation。未知提交结果仍按原 request ID 查询或恢复，禁止换新 ID 盲重试。本地状态或哈希链不能证明记录未被篡改、时间真实或 Agent 确实执行过操作。

本 ADR 不处理 issue #38–#41 报告的安装态退出码、RPM 文档、release provenance 和版本/unit 一致性问题。这些事项应各自单独验收。

## 非目标

- 历史首切片不自动执行 `begin`、`save` 或其他命令，也不把建议自动转成写操作。后续已实现 save mode 路由、sidecar、draft/promote 和 advice 绑定，见操作契约。
- 历史首切片不实现 mode 对 `save` 的路由、skip/draft sidecar 或 promote；这些后续能力已实现。`begin`/`read-tree`/`opencode` 的树元数据与索引也已实现；kernel `ext` 和 GC 仍未实现，按各自契约推进。
- 不实现 hook、TUI、多项目管理或任何 LLM 决策。
- 不改 kernel 协议、`schemas/v1/**`、`docs/protocol.md` 或 `project.json` 四键。
- 不修复 issue #38–#41，也不把 `advise` 描述为人工批准或权限机制。
- 不让模型决定 `skip`、`snapshot`、`rollback` 或其他项目事务动作。

## 考虑过的方案

| 方案 | 评估 |
| --- | --- |
| 只用文档约定小改动是否提交 | 没有机器可检查的建议规则，调用方难以复算策略结果。 |
| policy 加确定性建议 | 输入与输出可复算，可在不连接 kernel 的情况下先验收解析和建议逻辑，符合本 ADR 的受限范围。 |
| 由 LLM 或 hook 自动决定并执行 | 决策不可复现，且把建议与写入混为一体，不采纳。 |
| 同时实现 mode 强制、sidecar 与 draft 路径 | 当时因涉及写入、权限、恢复和事务边界，超出第一实现切片而暂缓；后续切片已实现 save mode 路由、sidecar 和 draft/promote。 |
| 只增加 draft 与 snapshot 两种路径 | 该方案无法表达关闭建议、要求人工判断和策略发现，因此不采纳；持久化与 promote 已在后续切片实现。 |

## 原开放问题与裁决状态

| 原开放问题 | 状态 | 结论或实现前确认 |
| --- | --- | --- |
| Q14：policy 属于 project 应用层还是冻结 schema/契约域 | 已裁决 | policy 属于 project 应用层，不进入 `schemas/v1/**`，不改 `project.json` 四键或 kernel。 |
| Q4：阈值是否合理 | 方向已裁决，细节待实现前确认 | `1/10`、`5/50/2`、`20/400` 与 confidence `0.6` 作为版本化试行参数，不是保证。第一实现切片前须固定各参数含义、边界和测试。 |
| Q5/Q8：skip/advised 是否写 kernel 或本地记录 | 已裁决并实现 | skip/draft/promote 本地 sidecar 已由 PR #54 实现，off 覆盖留痕由 `off_override` 记录实现；kernel event 仍不写。 |
| Q10/Q11：未 promote draft 的 read-tree 语义及 label/session 是否进 `ext` | 已裁决并部分实现 | `read-tree` 只读已提交快照；未 promote 的 draft 不包含其中。`begin`/`read-tree`/`opencode` 的 label/session/task 摘要已写入本地树元数据与索引，不写 kernel `ext`；本地格式以 [project state 契约](../operations/project-state.md) 为准，kernel `ext` 仍未实现。 |
| Q9：`--config` 是否可选或增加顶层命令 | 已裁决 | `molt project advise` 可不需要 `--config`；其他 project 子命令保持现状，不增加顶层 `molt advise`。 |
| `--actor human` 是否足以表示批准 | 已裁决 | 若保留，只是无认证效力的声明，脚本或 Agent 可传入，不能作为权限或人工批准。 |
| 路径别名、大小写、symlink 与 traversal 如何处理 | 已裁决方向，测试细节待实现前确认 | 按本 ADR 的仓库相对 POSIX 路径规则规范化后匹配；具体拒绝矩阵纳入验收。 |
| sidecar 容量、权限、原子性、并发、恢复与清理 | 已实现（PR #54） | 现行 sidecar 格式、容量、权限、原子写、并发、恢复与清理契约见 [project state 契约](../operations/project-state.md)；sidecar 与 workspace、Git、受管文件及导出树保持隔离。 |
| advice 如何与后续 `save` 保持一致 | 已实现并明确边界 | manifest 将 advice 绑定到 save 捕获内容，实施合作式工作流门禁；内容哈希不证明生成来源，同 OS 用户可重算 advice ID，直接 `version commit` 可绕过，且不提供对抗性安全或 tamper-proof 保证。 |

## 验收方向

第一实现切片的验收至少覆盖以下方向，具体测试用例和输入输出契约在 M1 Workspace API/Reader 契约固定时落实。

- 旧 `save` 调用及其默认行为不变，旧 workspace 不需要迁移；内置 `auto` 且 `require_advice: false` 时仍走原提交路径。
- `molt project advise` 可不带 `--config`，在只读输入下不写文件、不创建目录或树、不连接 kernel，也不读取或 stat 变更文件。
- 同一规范化输入与 policy 得到相同 decision、理由顺序和稳定建议标识。
- policy 无效、未知字段、超限、无效版本或无效值时明确失败，不泄漏敏感原文。
- 拒绝绝对路径、`.`/`..`、反斜杠、控制字符、NUL 和 symlink；验证 Unicode NFC、大小写敏感及规范化后匹配。
- 内置敏感路径、policy 自变更和契约路径规则不可由用户 policy 降级。
- 试行阈值边界、缺失输入、confidence 低于 `0.6`、冲突优先级与 `ask` 输出均有确定性测试。
- 不修改 `schemas/v1/**`、`docs/protocol.md`、`project.json` 四键或 kernel 事务语义；auto 且无需 advice 时保持旧 `save` 行为。
- sidecar、draft、树元数据与本地索引已实现；仍不写 kernel `ext`，也不实现 GC。

## 后续步骤

只读 policy 解析、纯函数 `molt project advise`、save mode 路由、advice 绑定、sidecar，以及 `begin`/`read-tree`/`opencode` 的树元数据与索引已实现。剩余工作为 kernel `ext` 与 GC 的独立契约、实现及运行时验收，以及独立试用。
