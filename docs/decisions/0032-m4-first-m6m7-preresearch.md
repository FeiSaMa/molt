# ADR-0032：Phase 2 主线先做 M4，M6/M7 预研并行

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-30） |
| 日期 | 2026-12-30 |
| 基线 | `origin/main@9b10b6f` |
| 关联 | [长期架构](../roadmap/long-term-architecture.md#phase-2--agent-platform)、[M6/M7 预研（PR #174）](https://github.com/FeiSaMa/molt/pull/174)、[M4 绑定语义](0029-run-snapshot-binding.md)、[Phase 1 收口](0031-phase1-closure-2026-12-29.md) |

## 背景

Phase 1（Universal Integration）已于 2026-12-29 按 ADR-0031 收口，Phase 2 — Agent Platform 尚未实现。M4 Run–Snapshot 绑定目前只有 ADR-0029 的语义决定，字段、编码、存储与 API 尚未定稿。

同时，M6/M7 预研已经有小型评估原型（`tools/dispatch_eval/` 与 PR #174（`work/m6-dispatch-eval`）），但尚无真实 observations，不能替代正式 M6/M7 验收。用户于 2026-12-30 同意采用“主线先做 M4，研究支线并行积累真实任务数据”的推进方式。

## 决策

### D1：工程主线先做 M4 Run Binding

Phase 2 主线按以下顺序推进：

1. **M4 Run Binding**：先固定 Run 的身份、启动时 Snapshot 绑定、首条绑定事实、持久化和可复核查询契约；
2. **M5 Session / Runtime**：以最小可运行切片逐步交付，不先做功能完整的通用 Harness；
3. **权限、审批、证据闭环**：覆盖工具/资源访问、三态审批、失败与未知结果；
4. **Phase 2 验收**：按路线图完成条件检查后进入 Phase 3。

M4 是整个后续架构的共同锚点：Snapshot 说明当时状态，Run 说明哪次执行，Evidence 说明可核实结果，Evaluation 说明表现，Decision 说明是否保留。M4 契约须至少明确 Run 身份、确定 Snapshot/配置/输入绑定、首条绑定记录、与 kernel/session/event/artifact 的关联、未知/重试/取消/重启语义、持久化位置与读取/复核接口；不得向 kernel 写入业务字段。

### D2：M6/M7 预研支线并行，但保持非正式边界

在 M4/M5 尚未完成期间，允许并行开展 M6/M7 预研：

1. 用 Miyu 真实任务整理小型任务集；
2. 收集真实 observations；
3. 试验评价函数、指标和预注册阈值；
4. 对照候选策略，记录失败与并列结果。

预研数据必须明确标记为 `pre-research`、`formal=false`，不能被自动认定为未来正式 M6 的验收证据，也不能替代 Phase 2 完成条件或真实 Run 证据。预研发现应反馈给 M4/M6 的字段与证据设计，但在 M4 绑定契约稳定前不冻结正式 M6 schema。

### D3：正式 M6/M7 仍按 Phase 3 门槛推进

正式 M6（Evidence + Evaluation）与 M7（Optimization Engine）必须等待：

- Phase 2 完成条件全部满足；
- 至少一组真实 Run 及其证据，可按版本与配置回溯到具体输入；
- M6 证据可由第三方按记录复算；
- M7 的 Signal → Hypothesis / Action → Verify → Promote / Rollback 每一步可查询，Promote/Rollback 均经过人工审核；
- 回退只切换本地活动版本，不声称撤销外部系统结果；
- 结论不由合成数据、自报结果或本地哈希链单独支撑。

M6 可做跨阶段局部验证，但局部验证不构成 M6/M7 验收或 Phase 3 进入声明。

> **修订（2026-12-31，语义纠正；原文保留为历史）**：上文 D3 的引导语把阶段**进入条件**与 M6/M7 **完成条件**混列。纠正后的口径（详见 [ADR-0045](0045-molt-responsibility-boundary-and-agent-facing-interface.md) D6）：
> - 进入正式 M6/M7 工作：Phase 2 完成条件全部满足，且至少一组真实 Run 及其证据可回溯到输入（即长期架构 Phase 3 进入条件）；
> - “M6 证据可由第三方复算、M7 闭环每一步可查询、Promote/Rollback 人审、回退不声称撤销外部结果、结论不由合成/自报/本地哈希链单独支撑”属于 **M6/M7 完成条件**，不是进入门槛。
> D3 原文逐条保留，不删除历史依据。

### D4：M5 最小切片优先外部执行与治理连接

M5 不先构建完整自建 Runtime。优先让外部 Harness 执行路径与 Run/Snapshot/Evidence/权限审批连成最小闭环；自带执行端保留为可选组件，不作为 Phase 2 的中心。Memory 保持归档，Routing 等真实使用数据。

## 后果与边界

- 当前 Phase 1 保持 DONE；Phase 2 尚未完成，不提前声明 M4/M5/M6/M7 完成。
- 研究支线可立即继续使用 PR #174 (`work/m6-dispatch-eval`) 和 PR #174 原型收集真实任务，但不得伪造 observations 或把预研结论写成正式验收。
- 不修改 kernel/schema/协议；不向 kernel 注入 Agent/业务字段；不自动 Promote、合并或切换正式策略；不升级 C1–C10 原生能力行。
- 下一步的工程主线交付物是 M4 Run Binding 契约与最小可验证记录/查询测试；研究支线交付物是真实 Miyu 任务集和第一批预研 observation。

## 非声明

本决定是路线与优先级决定，不是 M4 字段/编码/存储/API 的最终技术规范，不是 M6/M7 验收，也不改变 Phase 1 已收口范围或任何已有证据/能力行。

## 修订记录

| 日期 | 基线 | 修订内容 | 来源 |
|---|---|---|---|
| 2026-12-30 | `9b10b6f` | 初版 Accepted：主线 M4，M6/M7 预研并行 | 维护者 FeiSaMa |
| 2026-12-31 | `89388cd` | D3 补“修订”注：区分 Phase 2/Phase 3 进入条件与 M6/M7 完成条件，原文保留；D1 执行顺序已被冻结的 Phase 2 剩余路线 P2-0 … P2-5 具体化（不改变 D1 方向） | 长期架构规划整理（ADR-0045 D6） |
