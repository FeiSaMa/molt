# Molt 文档导航与权威入口

本文是 docs/ 的统一导航与文档职责表。状态口径：2027-01-01，仓库基线 main@ddf9ecc，分支 docs/governance-20270101。本文只负责入口与职责说明，不授予实现、实验、部署或外部操作授权；具体事实以其权威文档为准。

## 单一事实来源

| 信息类别 | 权威来源 | 说明 |
| --- | --- | --- |
| 当前状态、阻塞、NEXT、证据索引 | [project-management/DASHBOARD.md](../project-management/DASHBOARD.md) | 一屏运营视图；状态变化优先更新这里，并链接证据。 |
| 近期执行顺序、当前路线、明确延期项 | [docs/roadmap.md](roadmap.md) | §0 为当前路线与状态摘要；历史进展归档到 recovery。 |
| 长期愿景、架构边界、阶段门槛与里程碑关系 | [long-term-architecture.md](roadmap/long-term-architecture.md) | 规定“往哪里走、什么算走到”，不回答当前做到哪一步；[ADR-0046（Accepted）](decisions/0046-architecture-principles.md) 集中表达七条长期原则提案。 |
| 当前系统概览与主要组件职责 | [architecture.md](architecture.md) | 稳定的架构总览；详细视图与不变量见 architecture/。 |
| 架构视图、依赖、不变量与数据流 | [docs/architecture/](architecture/) | [architecture-map](architecture/architecture-map.md)、[data-flow](architecture/data-flow.md)、[state-model](architecture/state-model.md)、[invariant-map](architecture/invariant-map.md)、[module-dependency-map](architecture/module-dependency-map.md)。除 decision-log 外均带 as_of 基线，属参考性架构快照。 |
| 正式决策及后续修订 | [docs/decisions/](decisions/) | ADR 正文；已接受 ADR 保留历史结论，后续修订以修订记录或新 ADR 表达。 |
| ADR 索引、状态与必要关联 | [decision-log.md](architecture/decision-log.md) | 覆盖 0002–0046（编号空缺保留）；记录状态、实现口径与历史交付关联。 |
| 当前有效使用方式、接口契约、限制、操作规程 | [docs/operations/](operations/) | 以具体文档内的状态说明与限制为准；历史诊断与已合并切片记录按文首标注阅读。 |
| 研究假设、方案探索、预研与未承诺方向 | [docs/research/](research/) | 研究文档默认 pre-research / formal=false；不是 ADR，也不是交付承诺或实验授权。 |
| 历史证据、验收记录、审计与恢复材料 | [docs/recovery/](recovery/) | 保存 as-of 快照、证据索引与关闭记录；不得改写成当前状态或未来承诺。 |
| 特定版本发布资料 | [docs/releases/](releases/) | 版本范围、限制与发布说明；当前发行状态另见根 README。 |
| 协作约束与开发流程 | [AGENTS.md](../AGENTS.md)、[CONTRIBUTING.md](../CONTRIBUTING.md) | 工作边界、所有权、本地验证与评审约定。 |

项目执行指针见 [project-management/ROADMAP.md](../project-management/ROADMAP.md)；任务行见 [phase-1 backlog](../project-management/tasks/phase-1-backlog.md) 与 [future research backlog](../project-management/tasks/future-research-backlog.md)。这些文件只提供指针与任务状态，门禁定义、当前状态与路线分别回到上表的权威来源。

## 阅读路径

### 首次使用者

1. 根 [README.md](../README.md)（或 [README.zh-CN.md](../README.zh-CN.md)）：产品定位、安装与当前发行范围。
2. [项目工作区快速开始](operations/project-quickstart.md)：用合成文件完成保存、固定读取、回退与审计。
3. [架构概览](architecture.md)：组件、事务边界与当前限制。
4. 需要时深入：[项目 CLI 手册](operations/version-cli.md)、[Kernel CLI](operations/kernel-cli.md)、[当前发行说明](releases/1.2.0rc10.md)、[备份与恢复](operations/v2-backup-restore.md)。

### 外部 Harness / Adapter 开发者

1. [最小外部集成契约](operations/external-integration.md) 与 [Workspace Reader v1](operations/workspace-reader-contract.md)。
2. [Adapter v0 contract](operations/adapter-v0-contract.md)，再按执行端选择 [OpenCode adapter v0](operations/opencode-adapter-v0.md) 或 [Codex adapter v0](operations/codex-adapter-v0.md)。
3. 集成 Run/Snapshot 契约时：[Run 绑定](operations/run-binding.md)、[Execution Descriptor](operations/run-descriptors.md)、[Snapshot 引用](operations/run-references.md)、[Dispatch Intent](operations/run-intents.md)。
4. 验收与限制：[Harness 适配记录](operations/harness-adapters.md)、[Harness conformance](operations/harness-conformance.md)、[M5-S3 关闭记录](recovery/m5-s3-closure-2026-12-31.md)。边界仍受 [AGENTS.md](../AGENTS.md) 与已接受 ADR 约束。

### 核心维护者

1. [架构概览](architecture.md) → [架构地图](architecture/architecture-map.md)、[数据流](architecture/data-flow.md)、[状态模型](architecture/state-model.md)、[不变量图](architecture/invariant-map.md)、[模块依赖图](architecture/module-dependency-map.md)。
2. [决策记录索引](architecture/decision-log.md) → 与当前改动相关的已接受 ADR；不要默认加载全部 ADR 与历史证据。
3. 当前系统边界与长期方向：[长期架构](roadmap/long-term-architecture.md)、[ADR-0045](decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md)、[ADR-0046（Accepted）](decisions/0046-architecture-principles.md)。
4. 验证与契约生成：[CONTRIBUTING.md](../CONTRIBUTING.md)、[文档风格](style.md)、[CI 测试模块覆盖](operations/ci-test-module-coverage.md)；协议参考 [protocol.md](protocol.md) 由 schema 生成，禁止手改。

### Agent 协作者最小上下文

为避免每次默认加载全部 ADR、历史与操作手册，按最小必要路径阅读：

1. 先读 [AGENTS.md](../AGENTS.md)：工作边界、事务不变量、本地执行与证据、退出与删除、所有权。
2. 再读本页的权威入口表与当前任务对应的最小文档集合。
3. 按任务类型选择：
   - 状态/路线：先看 [DASHBOARD](../project-management/DASHBOARD.md) 与 [roadmap §0](roadmap.md#0-当前路线与状态摘要2027-01-01)，只在需要溯源时打开 recovery 历史。
   - 契约/架构改动：读 [architecture.md](architecture.md)、[invariant-map](architecture/invariant-map.md)、[decision-log](architecture/decision-log.md) 中相关 ADR 条目及对应 ADR 正文。
   - 操作/故障排查：读相关 operations 文档与 [kernel-cli](operations/kernel-cli.md)/[version-cli](operations/version-cli.md) 的对应小节。
   - 研究/长期方向：读 [long-term-architecture](roadmap/long-term-architecture.md) 与对应 research 文档，注意 pre-research / formal=false。
4. 默认不加载：全部 ADR 全文、docs/recovery 历史证据、v2/v3 历史资料、F07/F08 研究记录；仅在任务需要证据溯源、影响判断或明确提及时再读。

### 研究与长期架构参与者

1. [长期架构方向与阶段门槛](roadmap/long-term-architecture.md)，特别是“四层能力结构”“职责边界”“长期架构哲学与原则（七条，ADR-0046 Accepted）”。
2. [ADR-0045](decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md)（已接受职责边界与 D2b）与 [ADR-0046（Accepted）](decisions/0046-architecture-principles.md)（七条长期架构原则，2027-01-01 Accepted）。
3. 研究入口：[Completion & Reflection](research/completion-reflection.md)、[Collaborative Evolution](research/collaborative-evolution.md)、[语义组织与搜索](research/semantic-organization-and-search.md)、[M6 派发评估](research/m6-dispatch-evaluation.md)。
4. 历史研究/预研材料按 [research 索引](#research) 查阅；默认视为 pre-research / formal=false，不构成实现、实验或部署授权。

### 验收与故障排查

1. 当前阻塞、NEXT 与证据索引：[DASHBOARD](../project-management/DASHBOARD.md) 与 [roadmap §0](roadmap.md#0-当前路线与状态摘要2027-01-01)。
2. 收口与验收证据：[Phase 1 收口记录](recovery/phase-1-closure-2026-12-29.md)、[M4 验收矩阵](recovery/m4-acceptance-matrix.md)、[M5-S3 关闭记录](recovery/m5-s3-closure-2026-12-31.md)、[S3d 组合验收](operations/s3d-acceptance.md)。
3. 操作与恢复：[Kernel CLI](operations/kernel-cli.md)、[项目 CLI 手册](operations/version-cli.md)、[Kernel 系统服务](operations/molt-kernel-systemd.md)、[备份与恢复](operations/v2-backup-restore.md)、[构建与验包手册](operations/v2-release-checklist.md)、[CI 测试模块覆盖](operations/ci-test-module-coverage.md)。
4. 故障排查涉及事务/幂等/未知结果时，必须遵守 AGENTS.md 的不变量；只读查询或按原 request ID 恢复，禁止换新 ID 盲重试。

## 文档状态分类

- **Current / Normative（当前有效规范）**：根 README、CONTRIBUTING、AGENTS、architecture.md、已接受 ADR、当前 operations 契约与使用手册。它们仍需结合各文档内的状态日期、限制与授权口径阅读。
- **Reference / As-of（参考快照）**：architecture/ 下带 as_of 基线的视图、decision-log 的索引与历史交付表、style.md、protocol.md（生成物）。“As-of”表示在该基线成立，不自动代表当前最新实现。
- **Historical / Superseded（历史或被后续决定替代）**：roadmap §1–§3 与 R01–R04/I01–I07 旧基线叙述、[2026-12-31 进展归档](recovery/roadmap-progress-archive-2026-12-31.md)、docs/recovery/* 历史审计与 v7/v8 记录、旧 v1 兼容与迁移说明、v2-release-1.1.0、harness-adapters 的早期探针记录、C1-IA 诊断证据、F07/F08 早期设计记录、早期 Agent/TUI 规划。保留原事实与当时口径，不当作当前状态。
- **Research / Proposed（研究或提案）**：docs/research/*（全部保持 pre-research / formal=false）、未接受的 Draft/Proposed ADR（如 0020–0023、0025、0030；0024 已 Archived）、p1-agent-scope、tui-gate-plan、tree-lifecycle、kernel-ext、run-contract 等方案草案。均不构成实现、实验、部署或验收承诺。
- **Evidence / As-of（证据材料）**：recovery/* 验收证据、C1-IA 诊断矩阵与复跑套件、l3-observer-requirements、PROVIDER-WIRING-NOTES、F07/F08 记录等。只证明其对应环境、基线与范围的结论；合成/历史回放/实际执行口径按原文保留。

## 目录索引

### 文档根目录

- [architecture.md](architecture.md)：当前系统概览与组件职责。
- [roadmap.md](roadmap.md)：当前路线摘要与近期执行顺序；历史进展归档。
- [roadmap/long-term-architecture.md](roadmap/long-term-architecture.md)：长期愿景、架构边界、阶段门槛与里程碑关系。
- [protocol.md](protocol.md)：由 schemas/v1 与 molt/core/types.py 生成的协议参考，禁止手改。
- [style.md](style.md)：代码、文档与证据书写风格。
- [v3-agent-tui-spec.md](v3-agent-tui-spec.md)：Draft 评审稿；冲突时以已接受 ADR 为准。

### architecture

[architecture-map.md](architecture/architecture-map.md)（as_of 2026-12-13 架构快照）、[data-flow.md](architecture/data-flow.md)、[state-model.md](architecture/state-model.md)、[invariant-map.md](architecture/invariant-map.md)、[module-dependency-map.md](architecture/module-dependency-map.md)、[decision-log.md](architecture/decision-log.md)（ADR 索引与状态；当前覆盖至 ADR-0046 Accepted）。

### decisions

正式 ADR 按编号存放于 docs/decisions/。请从 [decision-log.md](architecture/decision-log.md) 的 ADR 索引进入，按需打开具体文件；编号空缺与 0016/0017 退役保留历史原因，不重排。新近接受的 [ADR-0046](decisions/0046-architecture-principles.md) 当前状态为 Accepted（2027-01-01 维护者裁决）。

### operations

当前使用、契约、组件边界与验收记录：

- 工作区与状态：[项目工作区快速开始](operations/project-quickstart.md)、[项目 CLI 手册](operations/version-cli.md)、[Project mode](operations/project-mode.md)、[Project advise](operations/project-advise.md)、[Project state](operations/project-state.md)、[Session state](operations/session-state.md)、[Synthetic versions](operations/synthetic-versions.md)、[Synthetic booking](operations/synthetic-booking.md)。
- Kernel 与集成：[Kernel CLI](operations/kernel-cli.md)、[外部集成契约](operations/external-integration.md)、[Workspace Reader v1](operations/workspace-reader-contract.md)、[Kernel 系统服务](operations/molt-kernel-systemd.md)、[备份与恢复](operations/v2-backup-restore.md)、[构建与验包手册](operations/v2-release-checklist.md)、[CI 测试模块覆盖](operations/ci-test-module-coverage.md)。
- Run / Session / 权限 / 执行契约：[Run 绑定](operations/run-binding.md)、[Snapshot 引用](operations/run-references.md)、[Execution Descriptor](operations/run-descriptors.md)、[Dispatch Intent](operations/run-intents.md)、[Run 集成验证](operations/run-integration.md)、[Session–Run 绑定](operations/session-run-binding.md)、[权限状态](operations/permission-state.md)、[Authorization Gate](operations/authorization-gate.md)、[一次授权消费](operations/consumption.md)、[隔离执行边界](operations/isolated-executor.md)、[OS 隔离](operations/os-sandbox.md)、[OpenCode 接线](operations/opencode-wiring.md)、[执行回执](operations/execution-receipt.md)、[S3d 组合验收](operations/s3d-acceptance.md)。
- 外部执行端与 TUI：[Adapter v0 contract](operations/adapter-v0-contract.md)、[OpenCode adapter v0](operations/opencode-adapter-v0.md)、[Codex adapter v0](operations/codex-adapter-v0.md)、[Harness 适配记录](operations/harness-adapters.md)、[Harness conformance](operations/harness-conformance.md)、[TUI 快速开始](operations/tui-quickstart.md)、[TUI 集成契约](operations/tui-integration.md)、[TUI 门槛计划](operations/tui-gate-plan.md)。
- 历史/证据/诊断（As-of 或 Historical）：[C1-IA 诊断矩阵](operations/C1-IA-DIAGNOSTIC-MATRIX.md)、[C1-IA 复跑套件](operations/C1-IA-RERUN.md)、[C1-IA 离线骨架与证据](operations/c1-equivalent-evidence.md)、[C-1 原生证据范围备忘录](operations/c1-native-evidence-memo.md)、[独立试用记录](operations/independent-trial.md)、[L3 观察器要求](operations/l3-observer-requirements.md)、[PROVIDER-WIRING-NOTES](operations/PROVIDER-WIRING-NOTES.md)、[P1 Agent 范围与缺口计划](operations/p1-agent-scope.md)、[1.1.0 kernel-default 发行计划](operations/v2-release-1.1.0.md)。

### research

- 当前预研与开放问题（pre-research / formal=false）：[Completion & Reflection](research/completion-reflection.md)、[Collaborative Evolution](research/collaborative-evolution.md)、[语义组织与搜索](research/semantic-organization-and-search.md)、[M6 派发评估](research/m6-dispatch-evaluation.md)。
- 设计草案与契约向量（研究材料）：[M2 最小 Adapter 交互语义](research/adapter-contract.md)、[kernel ext 提案](research/kernel-ext.md)、[Tree Lifecycle 提案](research/tree-lifecycle.md)、[M4 Run Contract](research/run-contract.md)、[Run Contract 测试向量](research/run-contract-vectors.md)、[M4 绑定纸面样例](research/m4-run-binding-paper-examples.md)。
- 历史审计、证据与早期设计（Historical/As-of）：[core-known-gaps](research/core-known-gaps.md)、[evidence-receipt-lifecycle-audit](research/evidence-receipt-lifecycle-audit.md)、[runtime-evidence-contract-v2](research/runtime-evidence-contract-v2.md)、[v7-run-ledger](research/v7-run-ledger.md)、[v8r15-dependency-anomaly-remediation-plan](research/v8r15-dependency-anomaly-remediation-plan.md)、[F07 Stage B 计划](research/f07-stage-b-plan.md)、[F07 B2 证据对账](research/f07-b2-evidence-reconciliation.md)、[F07 D3/D6 测试设计](research/f07-d3-d6-test-design.md)、[F08 plan-integrity 设计](research/f08-plan-integrity-design.md)、[v2 migration contract](research/v2-migration.md)、[v2 transaction state machine](research/v2-transaction-state-machine.md)。

### recovery

- [roadmap-progress-archive-2026-12-31.md](recovery/roadmap-progress-archive-2026-12-31.md)：2026-12-31 roadmap §0 原文归档（Historical）。
- 验收与关闭：[phase-1-closure-2026-12-29.md](recovery/phase-1-closure-2026-12-29.md)、[phase-1-acceptance-evidence-table.md](recovery/phase-1-acceptance-evidence-table.md)、[m4-acceptance-matrix.md](recovery/m4-acceptance-matrix.md)、[m5-s3-closure-2026-12-31.md](recovery/m5-s3-closure-2026-12-31.md)。
- 架构与交付审计（As-of）：[architecture-understanding-register.md](recovery/architecture-understanding-register.md)、[implementation-documentation-audit.md](recovery/implementation-documentation-audit.md)、[universal-integration-readiness.md](recovery/universal-integration-readiness.md)、[v7-architecture-integration-assessment.md](recovery/v7-architecture-integration-assessment.md)、[v7-delivery-closure.md](recovery/v7-delivery-closure.md)、[v8-repository-state.md](recovery/v8-repository-state.md)、[v8r-07-v7-merge-order-decision.md](recovery/v8r-07-v7-merge-order-decision.md)。

### releases

[1.2.0rc10.md](releases/1.2.0rc10.md)、[1.2.0rc9.md](releases/1.2.0rc9.md)。

### 仓库其他文档入口

[根 README](../README.md)、[简体中文 README](../README.zh-CN.md)、[CONTRIBUTING](../CONTRIBUTING.md)、[AGENTS](../AGENTS.md)、[SECURITY](../SECURITY.md)、[project-management/DASHBOARD](../project-management/DASHBOARD.md)、[project-management/ROADMAP](../project-management/ROADMAP.md)、[packaging/native/README](../packaging/native/README.md)、[packaging/release/README](../packaging/release/README.md)、[adapters/README](../adapters/README.md)。

## 授权口径

- **当前授权**：只有当次用户指令或维护者明确裁决构成当前任务授权；仓库文档本身不创建授权。
- **历史授权**：ADR、roadmap 归档与 recovery 记录中的日期、基线、一次性授权范围只说明当时事实，不自动延续为当前授权。
- **未来规划**：roadmap、long-term-architecture、Draft ADR 与 research 文档描述路线、假设或候选方向，不构成实现、实验、部署或外部操作授权；Phase 5 及自治权限提升仍需逐项审批。
- **研究口径**：research 文档默认 pre-research / formal=false；合成、历史回放或本地自述不得升级为独立证明或正式验收证据。

## 维护约定

1. 状态变化优先更新对应权威来源（DASHBOARD、roadmap §0、ADR 修订记录或专门文档），其他文档链接它，避免手工同步大量副本。
2. 历史证据、已接受 ADR 的原始结论与带日期的历史进展保持原样；需要更新当前状态时补充日期与来源链接，不改写历史事实。
3. 新增文档前先判断：是否已有权威承载文档、是否真需要独立文件、是否为短期 handoff/进度日志、是否属于研究假设、是否引入重复事实来源。
4. 移动或重命名路径前核对代码、测试、CI、打包与文档生成入口依赖；本仓库当前仍有多处打包与测试路径引用，不做大规模路径迁移。
5. docs/protocol.md 为生成物，修改 schemas 或类型后使用生成入口重新生成；文档相对链接与锚点需通过检查。
