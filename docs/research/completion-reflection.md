# 预研：Completion & Reflection Plugin（Miyu 外围设施）与 Completion Evaluation

> **状态声明**：本文是**独立于 Molt 的预研方向记录**，不是 Phase 2 完成条件，不在 Molt 核心实现，不构成部署或实验授权。所有 observations 保持 `pre-research` / `formal=false`；本文归档的历史案例是真实问题素材，**不得**直接作为正式实验结论。关联：[ADR-0045](../decisions/0045-molt-responsibility-boundary-and-agent-facing-interface.md) D4/D5、[ADR-0032](../decisions/0032-m4-first-m6m7-preresearch.md) D2、[M6 派发评估预研](m6-dispatch-evaluation.md)。

## 1. 定位

**Miyu Completion & Reflection Plugin**：Miyu 内部插件实验，独立于 Molt，暂不作为通用独立项目；可成为未来 Molt Agent-facing API 的首个真实消费者。核心要求：**脱离 Molt 仍然可以独立发挥作用**；接入 Molt（可选）后贡献观测、证据与候选策略，而不是反过来要求 Molt 实现反思。

## 2. 功能边界

| 功能 | 职责 | 时间尺度 |
| --- | --- | --- |
| Task-level Completion Review | 检查原始目标是否实际达成、是否验证实际运行路径、是否遗漏或越权 | 单任务结束 |
| Session-level Reflection | 是否重复同一错误、哪些问题靠用户提醒才解决、哪些应固化为工具或调整策略、哪些经验应压缩/归档/淘汰 | 会话或阶段结束 |
| Signal Extraction | 提取异常、机会、可演化候选 | 两种尺度均可 |
| Follow-up Task Generation | 生成候选后续任务（不自动执行） | 任务级 |
| Continuation / Stop Decision | 是否值得继续、暂停或请求授权 | 任务/会话级 |
| Feedback | 记录人工纠正与实际改进效果 | 事后 |

简化流程：

```text
任务结束 → Completion Review ─┬─ Accepted ─────────────┐
                              └─ Incomplete → Follow-up Task（受原授权/预算约束）
                                                        │
                                               Session Reflection
                                                        │
                                               Improvement Signal
                                                        │
                                               Molt（可选：Inspect/Observe/Signal/Propose）
```

约束：所有后续行动仍受既有预算、授权、停止条件与用户指令约束；Reviewer 产出的后续任务不自动获得执行资格。

## 3. 独立性要求与接入语义

- 无 Molt 时：能进行任务收尾审查与反思，输出本地记录。
- 接入 Molt 后（语义映射见 ADR-0045 D3）：
  - Inspect 当前行为版本（如 `policy-defaults.md` / skill 的 generation）；
  - Observe 提交结构化观察与证据引用；
  - Signal 提交改进机会；
  - Propose 提交候选改进策略；
  - Compare/Decision 查询历史评价与裁决结果；
  - 参与受控版本对照实验（另行授权）。
- 接入是单向依赖：Molt 不因插件存在而增加内核或平台业务字段；接口按真实消费者需求在 M6/M7 逐步形成。

## 4. Completion Evaluation（M6 研究候选）

研究问题：不同任务结束与反思机制对**实际目标完成度**与**人工干预**的影响。

| 候选机制 | 说明 |
| --- | --- |
| 默认 Harness | 对照组，无额外结束审查 |
| Prompt 提醒 | 在系统提示中提醒自检完成度 |
| 外层结束审查 | 由外层在任务结束时执行轻量检查 |
| 独立 Reviewer | 独立上下文/模型审查完成度 |
| 事件驱动反思 | 在关键事件（失败、重试、用户纠正）触发反思 |

指标：实际目标完成率、遗漏发现率、人工提醒次数、无效追加工作、Token、时间、成本、安全性（越权/副作用/拒绝可审计）。
预注册阈值、固定环境与证据引用沿用 [M6 派发评估预研](m6-dispatch-evaluation.md) 第 4–8 节（固定 snapshot/generation、证据引用、缺失数据 fail-closed、`promote` 仅为建议）。

### 反思如何影响下一次选择（研究假设，formal=false）

反思可以来自规则、统计分析、模型或人工复盘。例如，部署检查发现同一脚本的已部署副本与待部署版本摘要不同，这是可核对的观察。“遗漏部署导致任务失败”仍需验证。“以后优先检查运行副本”则是策略候选。候选可以被拒绝，证据不足时可保留现状。反思本身不授予写入、部署或修改策略的权限。

即使模型参数冻结，检索、工具或调度策略仍可能改变结果。要检验改善，分别记录实现变更、策略是否实际启用及任务表现。固定任务分布、评价口径与总预算，比较基线和候选在留出任务上的表现，计入反思与返工成本，并检查回归。若验证器也换版，优先用同一口径重评双方，无法对齐时保留不可比结论。

### 跨领域示例：红外小目标检测（假设案例，formal=false）

假设研究者想知道，按失败类型选择下一批候选算子，能否比随机搜索更有效地降低误报。内层训练并评估检测器，外层根据验证集上的漏检和误报分配下一轮实验预算。两组使用相同的候选空间、训练方案和总算力预算，按采集场景划分数据，搜索期间隔离测试集。在验证集上按预设目标检出率选择阈值。冻结策略和阈值后，在留出场景报告实际检出率、每帧误报数和推理延迟，并比较多次重复的波动。

外部实验程序负责生成、训练和判分。可用 Run 关联候选、数据划分与环境版本，用 Evidence 引用评测产物和失败记录，用 Experiment 对照搜索策略，由人审核采纳决定。一次训练失败只说明该次尝试的结果，不能直接判定算子无效。这个例子检验[现有概念](../roadmap/long-term-architecture.md#更换实现与历史复用)的表达能力，不假定已有视觉适配器或数据访问授权。

## 5. 真实案例归档（pre-research，formal=false）

来源：2026-12-31 Miyu 真实任务与交互；仅作问题素材，不做正式实验结论，不补采成 observations 样本。

| 编号 | 案例 | 暴露问题 | 相关方向 |
| --- | --- | --- | --- |
| C-1 | 两次非法 payload 与 bridge-task 机制修复 | 同类参数错误重复发生，最终靠修改机制而非仅加提醒 | E4 确定性工具优先于策略提醒 |
| C-2 | j55 源码更新但运行副本未部署 | 源码版本正确 ≠ 运行时能力已变化 | Artifact / Deployment Identity；完成核验要查实际部署路径 |
| C-3 | attempts 拒绝记录遗漏 | 拒绝路径未被记录，审计不完整 | Evidence 完整性；拒绝可审计 |
| C-4 | 阶段进入条件与完成条件混淆（ADR-0032 D3） | 规划文档语义混用 | 文档核对；门槛语义 |
| C-5 | 用户提醒后才主动反思与机制改善 | 反思未成为默认任务生命周期环节 | Task-level / Session-level Reflection |

## 6. 对策略文件膨胀的警示

Miyu 在 Gen27 将教训逐条写入 `policy-defaults.md`（如“后台任务改某目录时前台不读写该目录”“外部 agent 报告完成后独立核验部署路径/diff/测试/烟测”）。问题：

- 过保守规则可能禁止本可安全进行的并行（独立工作树、固定版本副本、有一致性保证的只读访问）；
- 面向部署任务的核验规则被无差别应用到文档/分析/代码任务。

方向：确定性并发安全、参数校验、部署核验应固化到具体工具；策略文件只保留通用判断原则，未验证经验作为**候选改进**记录而非直接写入。此为 Completion Evaluation 与反思组件研究的重点问题之一。

## 7. 范围边界

- 不纳入 Phase 2 完成条件；不在 Molt 核心实现；本轮不授权正式部署。
- 不调用真实模型、不改 kernel/schema/protocol。
- 现有 `evals/dispatch-policy-2026-12-29/` 及任何 observations 保持 `pre-research` / `formal=false`。
