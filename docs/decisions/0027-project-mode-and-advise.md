# ADR-0027：项目模式、策略与确定性建议层

第一实现切片的实现规则与验收见 [project advise 契约](../operations/project-advise.md)。
后续本地记录与 promote 切片见 [project state 契约](../operations/project-state.md)。
本地 mode 状态与解析切片见 [project mode 契约](../operations/project-mode.md)。

| 字段 | 内容 |
| --- | --- |
| 状态 | Draft（方向已确认，范围受限；实现前仍需按本 ADR 逐项验收） |
| 基线 | `main@977d363` |
| 关联 | GitHub issue [#42](https://github.com/FeiSaMa/molt/issues/42) |

## 摘要

本 ADR 为 `molt project` 定义项目级 policy 和确定性建议入口的受限设计方向。推进顺序是先固定 M1 Workspace API/Reader 契约，再开展第一实现切片。第一实现切片只包含只读 policy 解析与纯函数 `molt project advise`，不执行保存、提交或其他工作流动作。

策略属于 project 应用层，不改变 kernel 事务语义、不修改冻结的 v1 schema、不改变 `project.json` 现有四键，也不把建议或本地元数据声明为可信执行证明。建议是调用方参考信息，不是 `save` 门禁。

## 背景

当前 `molt project` 提供 `begin`、`preview`、`save`、`recover`、`switch`、`rollback`、`read-tree` 和 `opencode`。`save` 要求 `--reason`，项目配置为静态 `project.json`。小型改动也要经过编辑树和快照流程，调用者缺少只读建议路径。

随机命名的编辑树和导出树缺少任务索引。Agent 也没有稳定的项目级策略接口来解释何时跳过、暂存或提交。把这些状态写成 kernel 事件会推进 generation，并混淆本地建议与已提交快照的证据等级。

## 决策

### 顺序与范围

1. 先固定 M1 Workspace API/Reader 契约，明确 project 应用层可读取的 workspace、policy 和 Reader 输入边界。
2. 第一实现切片只做 `.molt/policy.json` 的只读解析、校验，以及纯函数 `molt project advise`。
3. 第一实现切片不实现 mode 对 `save` 的路由、skip/draft sidecar、promote、kernel `ext`、树索引与 GC，以及任何 LLM 决策。这些后续切片须有明确契约和单独验收安排。Issue #42 的 save mode 路由见 [project mode 契约](../operations/project-mode.md)。

### Policy 归属与格式

policy 属于 project 应用层，唯一约定位置为仓库根目录 `.molt/policy.json`，格式标识为 `molt.policy/1`，并带有明确版本号。解析器严格拒绝未知字段、超限文件和无效值；格式演进须通过版本化处理。

policy 与 `project.json` 分离。`project.json` 继续严格接受现有四键 `workspace`、`edits`、`exports`、`files`。新格式不进入 `schemas/v1/**`，不修改生成协议文档，也不修改 kernel。

第一实现切片采用只读解析，`advise` 的 mode 按 CLI、环境、mode 文件、policy、内置默认值的优先级解析。提供 `--config` 时，读取该配置所指 workspace 下的 `project-state/mode.json`。它不创建缺失目录、不写 policy、不连接 kernel，也不把凭据存入 policy。错误输出不得回显敏感原文。policy 发现路径与读取边界须在 M1 Workspace API/Reader 契约中固定。

### Mode、兼容与命令入口

旧 `save` 的默认行为保持不变。第一实现切片不让 mode 拦截 `save`。后续 Issue #42 切片将本地 mode 路由接入 `save`，内置 `auto` 且 `require_advice: false` 时维持旧行为；`require_advice: true` 在 advice 尚未实现时 fail closed。具体路由及 `--mode` 覆盖规则见 [project mode 契约](../operations/project-mode.md)。

`molt project advise` 可在不提供 `--config` 时运行。其他现有 project 子命令的配置参数和行为保持现状。`advise` 只读取必要的 policy 与调用方提供的输入，不调用 git，不连接 kernel，不创建目录或树，也不读取或 stat `--changed` 指定的文件。

### 确定性建议

建议由 policy、规范化路径和显式统计规则计算，不由模型决定。Agent 可提供任务信息和路径列表，但不能定义规则或更改 policy。候选 decision 为 `skip`、`draft`、`snapshot`、`ask`，理由顺序稳定；冲突按 `ask > snapshot > draft > skip` 处理。`ask` 表示已成功生成建议，输入或 policy 错误返回错误状态。调用方必须检查 JSON 输出与 stderr，不能只依赖退出码。

输出格式为 `molt.advise/1` JSON，至少包含 decision、mode 及来源、输入文件列表、统计、branch、confidence、reasons、`requires_human`、`save_allowed`、guard、managed 状态和 policy 摘要。稳定建议标识只能基于稳定输入与 policy 摘要，不包含生成时间等易变字段。

阈值 `1/10`、`5/50/2`、`20/400` 与 confidence `0.6` 是版本化的试行参数，用于建议规则的初始校准，不构成安全或质量保证。输入不完整或置信度低于 `0.6` 时，建议转为 `ask`。具体参数含义、边界和理由须落实为可测试规则，并随格式或规则版本管理。

### 路径规范化与内置规则

输入路径按仓库相对 POSIX 路径处理。解析时拒绝绝对路径、`.` 或 `..` 路径段、反斜杠、控制字符和 NUL；对 Unicode 字符串执行 NFC 规范化；匹配区分大小写。路径解析必须拒绝 symlink。内置敏感路径、policy 自身变更以及契约路径规则不可由用户 policy 降级。路径规则一律在上述规范化后匹配。

### Advice 与保存边界

`advise` 只产生建议，不提供建议与后续保存之间的内容绑定，也不保证建议生成与之后的保存之间没有并发修改。`require_advice` 在 `save` 的 advice 绑定能力完成前只会阻断 `auto`/`on` 保存。

若后续要把 advice 升级为门禁，必须另行定义 advice 与 `save` 实际捕获内容及其摘要的绑定方式，并明确从 advice 计算到 `save` 捕获之间的并发修改边界。不能仅凭 policy、mode、branch 或路径仍一致，就声称得到原子文件快照保证。

### 身份声明与人工批准

若接口保留 `--actor human`，它只是一项无认证效力的调用者声明，不能证明发生了人工批准，也不能作为权限条件。脚本或 Agent 可以传入该值，因此该参数不能阻止自动化调用。需要人工批准或权限控制时，必须另行设计可验证机制，本 ADR 不提供该机制。

### 暂缓的 sidecar、draft 与树元数据

本 ADR 不定义或承诺任何 sidecar 文件、格式或写入行为，不实现 `skip`/`draft` 记录、完整 draft blob、`why`、`drafts`、`promote`、树元数据、workspace 索引或 GC。

若未来实现 sidecar，设计必须明确其位于 workspace 外，或明确将其排除于 Git、受管文件集合和导出树；并定义容量上限、文件权限、原子写、并发写入、崩溃恢复及清理规则。不得因当前 ADR 提及这些条件而推定 sidecar 格式已获承诺。

`read-tree` 只返回已提交快照，未 promote 的 draft 不包含在 `read-tree` 中。label/session 首版留在本地元数据，不写入 kernel `ext`。本 ADR 不设计该本地元数据的持久化格式。

### Agent、kernel 与既有边界

本 ADR 不改变 kernel 的不透明对象和事务职责，不把业务策略或建议写入 kernel，不改变事件格式或推进 generation。未知提交结果仍按原 request ID 查询或恢复，禁止换新 ID 盲重试。本地状态或哈希链不能证明记录未被篡改、时间真实或 Agent 确实执行过操作。

本 ADR 不处理 issue #38–#41 报告的安装态退出码、RPM 文档、release provenance 和版本/unit 一致性问题。这些事项应各自单独验收。

## 非目标

- 第一实现切片不自动执行 `begin`、`save` 或其他命令，也不把建议自动转成写操作。
- 第一实现切片不实现 mode 对 `save` 的路由、skip/draft sidecar、promote、kernel `ext`、树索引或 GC。后续各切片按各自契约验收。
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
| 同时实现 mode 强制、sidecar 与 draft 路径 | 涉及写入、权限、恢复和事务边界，超出第一实现切片，暂缓。 |
| 只增加 draft 与 snapshot 两种路径 | 无法表达关闭建议、要求人工判断和策略发现，且依赖本 ADR 暂缓的持久化与 promote 机制。 |

## 原开放问题与裁决状态

| 原开放问题 | 状态 | 结论或实现前确认 |
| --- | --- | --- |
| Q14：policy 属于 project 应用层还是冻结 schema/契约域 | 已裁决 | policy 属于 project 应用层，不进入 `schemas/v1/**`，不改 `project.json` 四键或 kernel。 |
| Q4：阈值是否合理 | 方向已裁决，细节待实现前确认 | `1/10`、`5/50/2`、`20/400` 与 confidence `0.6` 作为版本化试行参数，不是保证。第一实现切片前须固定各参数含义、边界和测试。 |
| Q5/Q8：skip/advised 是否写 kernel 或本地记录 | 已裁决当前范围 | 第一实现切片不记录 skip/advised，不写 kernel；sidecar 暂缓。 |
| Q10/Q11：未 promote draft 的 read-tree 语义及 label/session 是否进 `ext` | 已裁决方向 | `read-tree` 只读已提交快照；未 promote 的 draft 不包含其中。label/session 首版留在本地元数据，不写 kernel `ext`；本地元数据格式待未来实现前定义。 |
| Q9：`--config` 是否可选或增加顶层命令 | 已裁决 | `molt project advise` 可不需要 `--config`；其他 project 子命令保持现状，不增加顶层 `molt advise`。 |
| `--actor human` 是否足以表示批准 | 已裁决 | 若保留，只是无认证效力的声明，脚本或 Agent 可传入，不能作为权限或人工批准。 |
| 路径别名、大小写、symlink 与 traversal 如何处理 | 已裁决方向，测试细节待实现前确认 | 按本 ADR 的仓库相对 POSIX 路径规则规范化后匹配；具体拒绝矩阵纳入验收。 |
| sidecar 容量、权限、原子性、并发、恢复与清理 | 暂缓 | 未来实现前逐项定义，并落实 workspace/Git/受管文件/导出树隔离规则；当前无 sidecar 格式承诺。 |
| advice 如何与后续 `save` 保持一致 | 已裁决当前边界 | 第一实现仅建议，不门禁。未来若升级为门禁，须定义与 `save` 实际捕获内容/摘要的绑定和并发修改边界。 |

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
- 不生成 sidecar、draft blob、树索引或 kernel `ext`；相关持久化能力须在未来单独设计与验收。

## 后续步骤

先固定 M1 Workspace API/Reader 契约，再实现和验收只读 policy 解析与纯函数 `molt project advise`。后续 save mode 路由按 [project mode 契约](../operations/project-mode.md)验收；advice 绑定、kernel `ext`、树索引与 GC 仍需各自契约、实现与运行时验收。
