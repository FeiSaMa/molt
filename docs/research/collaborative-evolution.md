# 预研占位：Collaborative Evolution（协作演化）

> **状态**：research-only / `pre-research` / `formal=false`。仅概念归档与研究索引，不冻结接口、不制定实现计划、不新增里程碑或 ADR，不扩大 Phase 2 范围。关联：[ADR-0045](../decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md)（D1 职责边界、D2b 优化参与者开放性）、[Completion & Reflection 预研](completion-reflection.md)、[M6 派发评估预研](m6-dispatch-evaluation.md)。

## 核心设想

允许多个使用者、独立 Agent、不同 Harness 及具有不同演化历史的分支，共同维护一棵**可分化、可继承、可重组**的演化树（逻辑上可为 DAG）。

外部智慧来源可包括人类、其他智能体、不同决策路线、历史版本及独立探索产生的经验，不限定基础模型是否相同。

## 研究方向（占位）

- 多用户共同维护公共能力基线；
- 公共能力与个人私有状态分离；
- 纵向继承、横向迁移、独立分化与策略重组；
- Skill、工具、策略及外围设施的选择性共享；
- 跨用户、跨环境的适用性评价与条件继承；
- 贡献来源、信任边界、权限、隐私及人工审核；
- 多智能体差异化决策与群体智慧对长期优化的影响；
- 外部智慧参与下的递归改进可能性。

## 边界

- 保持 Molt 现有职责边界：Molt 管理演化（版本、证据、评价、选择、受控恢复），具体智能行为由外部参与者实现。
- **共享能力不隐式共享权限、凭据、私人记忆或执行授权。**
- 定位为 M7/M8 及后续阶段的潜在研究延伸；不构成当前阶段交付承诺。

## 案例记录：外部智能候选文档补丁（2027-01-01，pre-research / formal=false）

本案例仅记录一次外部候选制品的来源、独立评估、集成过程与结果，作为协作演化预研素材；不构成能力改善、递归改进或流程机制验证，不升级 `formal`，不新增 ADR、里程碑或工具。

- **来源与制品**：Astra 独立审查后生成文档补丁 `molt-evolution-119f6fe.patch`（基于 `main@119f6fe`），由维护者 FeiSaMa 以附件提供；文件 SHA-256 `cdc60d577e4a38b8eabca77df75b740e2c3fed8918e581fb997c82919af6a78b`。候选作为外部、不受信数据审阅，不拥有指令权限。
- **独立评估**：确认补丁在当前 main `e9a9f45` 上 `git apply --check` 干净应用；逐段核对符合 [ADR-0045](../decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md)（Molt 管理演化而无需实现智能、D2b 开放实现与参与者）与 [ADR-0046](../decisions/0046-architecture-principles.md)（实现可替换、证据可追溯、开放演化、历史与知识表示解耦）；保留智能实现开放性与演化连续性；红外小目标检测明确仅为研究假设 `formal=false`，不假定已有视觉适配器或数据授权；不修改工程契约、Gate、里程碑或当前执行顺序。内容未作删改，按候选原样接受。
- **集成过程**：在独立文档分支 `docs/astra-architecture-evolution` 应用补丁（`architecture.md`、`completion-reflection.md`、`long-term-architecture.md`，共 25 行新增），文档契约测试 3 passed；PR #202 最新 Head CI 7/7 通过后 squash 合并到 main `ae1e43adefcee5567cc9d0c01afc3ce050312bbd`（2027-01-01）。未改动工程契约、运行时、Gate 或范围文档中的执行顺序。
- **结果与限制**：记录可复核来源、独立评估意见与集成结果；保留“实现可以更换，证据要能追溯到产生它的版本”与历史/知识解耦表述。一次文档候选被接受不证明外部智能持续改进、模型能力提升或协作机制优越；来源真实性与个体评价仍依赖人工复核与独立证据，`pre-research` / `formal=false` 保持不变。
- **边界**：不自动共享权限、凭据、私人记忆或执行授权；不构建新的外部贡献入口、评审或治理机制。
