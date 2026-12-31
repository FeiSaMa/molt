# ADR-0045：Molt 职责边界、演化对象范围与 Agent-facing 接口方向（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-31）；边界与方向决定，不构成实现、接口或验收授权 |
| 日期 | 2026-12-31 |
| 基线 | `main@89388cd`（M5-S3d PR #184 已合并，M5-S3 整体验收待定；后续 2026-12-31 追加：M5-S3 CLOSED，见[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)） |
| 关联 | [长期架构](../roadmap/long-term-architecture.md)、[ADR-0020](0020-v3-layering.md)、[ADR-0029](0029-run-snapshot-binding.md)、[ADR-0032](0032-m4-first-m6m7-preresearch.md)、[ADR-0038](0038-phase2-entry-and-m5-slice.md)、[ADR-0041](0041-m5-s3-runtime-enforcement.md)、[ADR-0044](0044-m5-s3d-acceptance.md)、[M6 派发评估预研](../research/m6-dispatch-evaluation.md)、[Completion & Reflection 预研](../research/completion-reflection.md)、[Collaborative Evolution 预研占位](../research/collaborative-evolution.md) |

## 背景

Phase 2 剩余路线已冻结为 P2-0 … P2-5（见 [roadmap.md](../roadmap.md) 与长期架构）。本轮只补充长期规划、职责边界与依赖关系，**不扩大 Phase 2 范围**，**不启动 M6/M7 正式实现**。

讨论中暴露的空白：长期架构已有四层结构与 M0–M8 里程碑，也已存在 Phase 5（自主 Agent 工程）与研究预研，但没有明确回答：

- 谁发现改进机会、谁主动生成候选变更、谁判定任务真正完成；
- Agent 能否自行开发新工具与插件，Molt 对这些能力负什么责任；
- 演化对象是否只限配置、人格与技能文件；
- 已有 M2 Adapter SDK 之外，是否需要面向演化交互的接口。

本 ADR 只固定这些问题的**边界与依赖方向**；不冻结任何 API、语言、包结构或新协议，不新增 M 编号。

## 决策

### D1：Molt 的职责边界（Molt 管理演化，不实现智能行为）

Molt 负责：

- 版本化状态（CAS、快照、分支、generation、活动指针）；
- 执行契约（Run、Snapshot 绑定、Descriptor、Dispatch Intent）；
- 证据（原始证据引用、回执、审计、可独立复算）；
- 权限治理（deny-first、三态审批、一次性授权与隔离边界）；
- 实验评价（任务集、预注册阈值、评价函数、比较口径）；
- 候选选择与受控恢复（人工 Promote/Rollback、回退与外部撤销分离）。

反思、主动任务生成、模型路由、Memory、Completion Reviewer 等**具体智能行为**由外部 Agent、Harness、Plugin 或独立项目实现。原则：

> **Molt 可以管理某项能力的演化，而无需实现该能力本身。**

四类职责归属（本文新增，供规划与评审使用；不改变 ADR-0020 的进程边界）：

| 类别 | 归属 | 示例 |
| --- | --- | --- |
| 核心机制 | Molt Core（L1） | CAS、版本、事务、恢复、审计 |
| 演化基础设施 | Molt Platform（L3/L4） | Run、Evidence、Evaluation、Selection |
| 外部交互接口 | Molt Integration（L2 及后续） | Adapter、CLI、Agent-facing API、事件 |
| 具体智能行为 | 外部 Agent / Plugin | 反思、主动性、任务生成、路由、记忆 |

### D2：演化对象范围（E1–E5）与三种状态

演化对象研究分类（**研究分层，不是新里程碑**）：

| 层次 | 演化对象 | 示例 |
| --- | --- | --- |
| E1 | 信息与经验（知识、偏好） | `notes/habits.md`、记忆条目 |
| E2 | 行为策略（路由、分工、决策方式） | `notes/policy-defaults.md` |
| E3 | Skills（专项工作流程） | `molt-versioning` 等技能 |
| E4 | 确定性工具与脚本 | 参数构造器、bridge 任务脚本 |
| E5 | 结构（Plugin、Hook、独立外围设施） | Completion Reviewer、观测设施 |

不同层次可互为替代；M6/M7 应能比较同一问题的不同抽象层次方案。

三种状态必须区分（以 j55 “源码已更新、运行副本未部署”为真实案例）：

| 状态 | Molt 职责 |
| --- | --- |
| 声明式状态（配置、Prompt、策略） | 直接版本化 |
| 可执行制品（源码、依赖、构建产物） | 记录源码版本、依赖与**制品身份** |
| 运行时状态（已部署副本、进程、外部副作用） | 关联**部署身份**、实际执行证据与恢复条件；生命周期由外部组件管理 |

不变量：

1. 新能力的产生不自动赋予新的权限、预算或部署资格；
2. **文件版本回退 ≠ 运行时状态恢复 ≠ 撤销外部副作用**；
3. 实际执行证据必须关联到真正运行的部署身份，而不只是源码或 `latest` 路径（与 ADR-0035 输入固定同一原则）。

本轮不为部署管理新建系统或里程碑；仅作为 Artifact / Deployment Identity 的研究素材。

### D2b：优化参与者与演化路径的开放性

Molt 允许来自人类维护者、受管 Agent、独立外部 Agent、确定性程序及研究系统的观察、反馈、假设与候选变更参与优化过程。

- 优化参与者可以独立于被优化对象；不同来源的候选方案应保留**来源身份、上下文、适用条件及证据关联**。
- Molt 不预设特定演化路径或实现方式具有优越性。**E1–E5 表示演化对象类别，不构成能力等级。**
- 允许候选变更涉及策略、工具、技能、独立外围设施及 Harness 的实现，但具体实施与启用受既有授权边界约束。
- 允许研究改进后的系统能否进一步提高自身发现问题、生成候选及验证改进的能力。**递归改进属于长期研究方向，不构成当前阶段的交付承诺。**
- 多用户、独立 Agent、不同 Harness 与分化分支共同维护可继承可重组的演化树（协作演化），以及外部智慧参与下的递归改进，作为 M7/M8 及后续阶段的研究延伸占位，见 [Collaborative Evolution 预研](../research/collaborative-evolution.md)；共享能力不隐式共享权限、凭据、私人记忆或执行授权。
- 候选生成、评价、授权与晋升的权责分离。参与优化的 Agent 不得自行放宽安全约束、扩大权限或改变冻结的验收标准。

### D3：Agent-facing API / SDK 方向

M2 已有的 **Adapter SDK** 解决执行端接入（Adapter、Run、Snapshot）；本节新增的是**面向演化交互**的接口方向，暂称 Molt Agent-facing API。两者可共享底层实现，不建两套完整 SDK。语义预留（不冻结字段、语言、包结构、协议）：

| 语义 | 用途 | 对应阶段 |
| --- | --- | --- |
| Inspect | 查询受管状态与版本 | M4/M5 |
| Observe | 提交执行观察与证据引用 | M6 |
| Signal | 提交异常、反馈与改进机会 | M6 |
| Compare | 查询候选与评价差异 | M6 |
| Propose | 提交候选变更与假设 | M7 |
| Experiment | 请求受控实验 | M7 |
| Decision | 查询晋升、拒绝、回退结果 | M7 |
| Extension | 外部组件接入与兼容性 | M8 |

- 接口区分**读取、提议、执行、最终裁决**四类权限；Agent 可提议，不自动获得执行或晋升权限。
- 关系：Protocol 定语义 → CLI / SDK / Adapter 实现 → Agent-facing Skill 指导内层 Agent 何时使用 → Harness 决定推理与反思。
- M6/M7 按**真实消费者需求**逐步形成最小接口（Miyu Completion & Reflection Plugin 是候选首个真实消费者）；M8 再考虑公共 SDK、兼容承诺与扩展生态。
- 不新增独立工程里程碑编号；不提前开发完整 SDK。

### D4：Miyu Completion & Reflection Plugin 为独立外部研究

记录为独立于 Molt 的外部研究方向（见[研究说明](../research/completion-reflection.md)）：

- 区分 Task-level Completion Review、Session-level Reflection、Signal Extraction、Follow-up Task Generation、Continuation / Stop Decision、Feedback；
- 脱离 Molt 仍能独立发挥作用；接入 Molt 后贡献观测、证据与候选策略；
- **不纳入 Phase 2 完成条件，不在 Molt 核心内实现**，本轮不授权正式部署；
- 所有后续行动仍受既有预算、授权、停止条件与用户指令约束。

### D5：M6/M7 研究补充

保留 Dispatch Evaluation 预研。新增 **Completion Evaluation** 研究候选：比较默认 Harness、Prompt 提醒、外层结束审查、独立 Reviewer、事件驱动反思等机制，指标含实际目标完成率、遗漏发现率、人工提醒次数、无效追加工作、Token、时间、成本与安全性。

真实案例归档（两次非法 payload 与 bridge-task 修复、j55 源码更新未部署、attempts 拒绝记录遗漏、阶段进入/完成条件混淆、用户提醒后才主动反思）仅作研究素材。现有 `observations` 保持 `pre-research` / `formal=false`；**历史补采记录不得直接作为正式实验结论**。

### D6：阶段门槛语义纠正（同步 ADR-0032 D3）

阶段**进入条件**与**完成条件**不得混用（长期架构文首已规定）。ADR-0032 D3 把 M6 独立复算、M7 完整闭环与人审等内容列入“正式 M6/M7 的等待条件”，与长期架构的进入/完成划分混淆。纠正为：

- **进入 M6/M7 正式工作**：Phase 2 完成条件全部满足 + 至少一组真实 Run 及其证据可回溯到输入；Phase 3 的进入条件即长期架构 Phase 3 进入条件。
- **M6/M7 完成条件**（非进入门槛）：可复算对照、Signal→…→Rollback 闭环可查询、Promote/Rollback 人审、回退不声称撤销外部结果、结论不由合成数据/自报/本地哈希链单独支撑。

ADR-0032 原文保留，修订记入其“修订记录”。

### D7：双执行路径的范围同步

长期架构 Phase 2 完成条件的“自带执行与外部执行均可选”原文保留，但注明当前执行路线（ADR-0032 D4、ADR-0038、ADR-0041 D7）：Phase 2 验收以**外部 Harness 执行路径**的最小受权限闭环为目标；自带执行端保持可选组件，不作为 Phase 2 的中心或完成前置。

**维护者裁决（2026-12-31）**：Phase 2 暂不要求自带执行端；它保留为**未来可选能力**，等出现具体需求再决定是否开发，**不人为安排到 Phase 3 或 Phase 4**。若未来把自带执行路径纳入验收，需单独裁决。

### D8：非目标与授权边界

- 不扩大 Phase 2 实现范围（P2-0 … P2-5 之外不新增工程工作）；
- 不提前启动 M6/M7 正式实现，不新增 M9；
- 本轮不授权真实模型实验、生产副作用、自治权限提升或外围设施正式部署；
- 不改 kernel/schema/protocol，不改动任何已接受 ADR 的结论正文；
- 不新增完整部署管理系统、不提前开发 SDK。

## 备选方案与被否决项

| 方案 | 未采用原因 |
| --- | --- |
| 为每个概念（演化对象、SDK、部署身份）各立 ADR | 概念间相互依赖，独立 ADR 制造碎片化；一份边界 ADR + 一份研究说明足够 |
| 在 Molt 核心实现 Completion Reviewer / 反思 | 违反 Core Independence 与“管理演化而无需实现能力”；且脱离 Molt 就无法独立验证价值 |
| 立即冻结 Agent-facing API 或新增 M9 | 尚无真实消费者，冻结过早；Phase 2 已冻结，不得扩大 |
| 把回退当作运行时恢复或外部撤销 | 已有 D3 约束（本地回退不等于外部撤销）；j55 证明源码版本正确不代表运行时已更新 |

## 后果

- 正向：补齐第 2–5 节职责与依赖关系；为 M6/M7 与 Miyu 外围设施提供单一引用点；修正 ADR-0032 D3 的进入/完成混淆。
- 风险：E1–E5 与 API 语义仍是规划用语，需在 M6/M7 以真实消费者验证；引用本文时区分“已接受边界”与“研究/未承诺”。

## 维护者裁决（2026-12-31）

维护者 FeiSaMa 逐项裁决：

| 裁决项 | 决定 |
| --- | --- |
| ADR-0045 Proposed → Accepted | 接受 |
| ADR-0032 D3 保留原文并修订 | 接受 |
| Phase 2 暂不要求自带执行端 | 接受，不指定强制交付阶段 |
| 推送分支并创建 PR | 同意 |
| P2-0 引用 ADR-0045 | 直接复用，不另立 ADR |

自带执行端保留为未来可选能力，等出现具体需求再决定是否开发，不必人为安排到 Phase 3 或 Phase 4。

## 非声明

本 ADR 为已接受的规划边界决定：不冻结 API、语言、包结构或新协议，不新增里程碑编号，不构成任何实现、部署、实验或费用授权。

## 修订记录

| 日期 | 基线 | 修订内容 | 来源 |
|---|---|---|---|
| 2026-12-31 | `89388cd` | 初版 Proposed：职责边界、E1–E5 与三态、Agent-facing API 方向、外围设施定位、M6/M7 研究补充、ADR-0032 D3 纠正、双执行路径范围 | 长期架构规划整理 |
| 2026-12-31 | `89388cd` | 新增 D2b：优化参与者与演化路径的开放性 | 维护者 FeiSaMa 建议 |
| 2026-12-31 | `89388cd` | 维护者裁决 Accepted；P2-0 直接引用本 ADR（不另立范围 ADR）；自带执行端为未来可选能力、不指定阶段 | 维护者 FeiSaMa 裁决 |
