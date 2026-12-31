# ADR-0046：长期架构原则——基础优先、确定性记录、拓扑独立与开放演化（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2027-01-01；七条长期架构原则全部 ACCEPT）。不构成实现、实验、部署或外部操作授权 |
| 日期 | 2027-01-01 |
| 基线 | `main@ddf9ecc`（分支 `docs/governance-20270101`；ADR-0045 Accepted 之后） |
| 关联 | [长期架构](../roadmap/long-term-architecture.md)、[ADR-0045](0045-molt-responsibility-boundary-and-agent-facing-interface.md)、[ADR-0020](0020-v3-layering.md)、[ADR-0029](0029-run-snapshot-binding.md)、[ADR-0032](0032-m4-first-m6m7-preresearch.md)、[ADR-0038](0038-phase2-entry-and-m5-slice.md)、[ADR-0041](0041-m5-s3-runtime-enforcement.md)、[ADR-0044](0044-m5-s3d-acceptance.md)、[完成与反思预研](../research/completion-reflection.md)、[协作演化预研](../research/collaborative-evolution.md)、[M6 派发评估预研](../research/m6-dispatch-evaluation.md)、[语义组织与搜索预研](../research/semantic-organization-and-search.md) |

## 背景与目的

长期架构已经规定了四层能力结构、阶段门槛与里程碑关系，[ADR-0045](0045-molt-responsibility-boundary-and-agent-facing-interface.md) 已固定 Molt 的职责边界、演化对象 E1–E5、声明式/可执行制品/运行时状态区分、Agent-facing API 方向与优化参与者开放性。本轮文档治理发现，还有七条跨越多层、跨阶段的长期架构哲学需要集中表达，避免后续讨论把临时实现、局部模型架构或某一类智能主体误当作 Molt 的长期前提。

本文把这七条收敛为一份 **Proposed** 提案。它复用 ADR-0045 的已接受职责边界与 D2b，不重复其大段论证，也不改写任何已接受 ADR 的结论正文。维护者裁决前，本文只作为待审提案；[长期架构](../roadmap/long-term-architecture.md) 给出原则摘要并链接本文。

## 决定（提案）

### P1：Foundation First

Molt 是面向状态、版本、证据、实验与演化的基础设施。上层智能行为可以扩展、替换和演化；底层核心应保持稳定、有限、可验证，并尽量少引入业务假设。Molt 不以具体 Agent、LLM、Provider、模型架构、Harness 或场景作为核心长期存在前提。新增需求必须明确说明其实际所属层级，以及进入该层的必要性；不能用上层智能形态反向定义核心。

### P2：Deterministic Records, Open Interpretation

底层保存具有明确身份与确定性契约的记录，包括 Object、Snapshot、Version/Branch、Run、Evidence、Experiment、Decision 等记录，其中应用层记录保持在应用层。保持现有分层，不把全部对象下沉到 Kernel。

允许不同局部环境、模型、Agent、人类与外部程序对相同记录产生不同解释、关联与组织视图。记录相关表述必须区分事实、观察、推断、假设、评价与决策。概率性解释不得覆盖或改写原始事实；模型自报不得自动升级为独立证明。

### P3：Topology Independence

底层版本结构不强制规定智能系统的整体语义拓扑。树可用于局部分化与历史继承，DAG 可用于多来源版本历史与来源关联；外部设施可以按需采用关系网络、依赖图、超图、向量空间、概率模型、搜索空间或临时语义视图等组织方式。当前不裁定任何结构为长期全局最优。

本原则不引入图数据库、向量数据库、新 Kernel 数据模型，也不重构 Snapshot 或 Branch。

### P4：Locality and Composability

保留局部性、差异性与组合性。不同能力模块、任务环境、Agent 与使用者可以保留各自的演化路径和适用策略，不要求所有候选变化收敛到唯一全局最优。允许未来研究局部演化树、能力组合、能力间依赖、条件继承与跨分支迁移。局部结构的划分、分裂、重组以及组合有效性的判定均属于待验证问题。

### P5：Algorithmic Neutrality

不在底层强制唯一评价函数、候选生成算法、概率估计方法、搜索优化算法、知识组织方式、选择机制实现、智能主体或基础模型。M6/M7 可以提供有契约、有证据的参考实现，但允许多种可替换、可比较的方法共存。

安全约束、权限与审批独立于优化目标，不得作为可由收益抵消的普通评分项。

### P6：Open-ended Evolution Objects

延续 [ADR-0045](0045-molt-responsibility-boundary-and-agent-facing-interface.md) 已接受的职责边界与 E1–E5 演化对象分类。演化对象可以覆盖信息与经验、行为策略、Skills、确定性工具、Plugins/Harness/独立外围设施；Molt 可以管理能力演化，而无需在内部实现该能力。E1–E5 只是类别，不代表优劣等级。

演化允许扩张、精简、分化、组合与保持不变。必须区分文件状态、可执行制品与实际部署状态。新能力不隐式获得权限、预算或部署资格。

### P7：Open Intelligence Sources

延续 [ADR-0045](0045-molt-responsibility-boundary-and-agent-facing-interface.md) D2b。允许人类、外部智能体、确定性程序、不同模型、不同决策路线、不同历史版本及局部演化分支贡献观察、反馈、候选与证据。不同来源的独立性与互补性需要验证，不以 Agent 数量直接衡量智慧多样性。

允许研究外部智慧参与下的递归改进、协作演化，以及智能成果的跨模型继承。上述内容均为长期研究方向，不构成当前交付承诺。

## 边界与非目标

- 本文是文档与架构原则澄清，不新增 Runtime 功能，不启动 M6/M7 实现，不改变 Phase 2 冻结路线（P2-0 … P2-5）、阶段进入/完成条件、M0–M8 编号或 Phase 5 独立准入。
- 不修改 kernel、schema、protocol、Snapshot/Branch 语义或现有冻结契约；不引入图数据库、向量数据库或新 Kernel 数据模型。
- 不冻结数学模型、接口、存储结构或实现计划；不新增里程碑。
- 不授权真实模型实验、生产副作用、自治权限提升或外围设施部署；文档不产生授权。
- 维护者 2027-01-01 裁决前，本文保持 Proposed；裁决后七条原则为 Accepted 长期架构原则，但仍不构成当前阶段交付承诺、实现或授权。

## 为什么不只写在长期架构

长期架构负责愿景、边界与阶段门槛，适合保留精炼摘要与链接。把具有规范含义、需要明确 Proposed/Accepted 状态与修订来源的七条原则集中在本 ADR，可以避免原则文本在多个文档间分叉，同时保留长期架构作为可读入口。若后续维护者认为这些原则应仅作为长期架构说明，可直接以裁决记录处理本文，不需要实现改动。

## 维护者裁决（2027-01-01）

维护者 FeiSaMa 裁决：**ADR-0046 七条长期架构原则全部 ACCEPT，状态由 Proposed 升为 Accepted**（2027-01-01）。

- 保留初始提案历史（初版 Proposed 正文与修订记录保留）。
- 全部研究方向的 `pre-research` / `formal=false` 属性不因原则获批而升级为实现承诺。
- 不追加新功能，不改变 Phase 2 范围；P2-1 仍为 NEXT。

## 修订记录

| 日期 | 基线 | 修订内容 | 来源 |
|---|---|---|---|
| 2027-01-01 | `ddf9ecc` | 初版 Proposed：集中表达七条长期架构原则；复用 ADR-0045 已接受职责边界与 D2b；不改变现有范围与授权 | 文档与架构澄清任务 |
| 2027-01-01 | `7719fb6` | 维护者裁决：七条原则全部 ACCEPT；状态 Proposed → Accepted；保留初始提案历史；不升级研究承诺或 Phase 2 范围 | 维护者 FeiSaMa 裁决 |
