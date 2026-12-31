# M6/M7 预研：模型派发策略的可重复评估原型

> **状态声明**：本文与 `tools/dispatch_eval/` 是 **M6/M7 预研切片**，只提供最小、确定性的评估基础设施。
> 它不是 M6/M7 的验收结果，不是 Phase 2 完成声明，也不是真实实验证据。当前仓库**不包含**
> 任何真实 observation；`evals/dispatch-policy-2026-12-29/` 中的任务全部是合成或脱敏示例。
> 本原型不调用真实 provider、网络或模型，不修改 kernel、schema 或协议。

## 1. 背景与目标

FeiSaMa 讨论指出：miyu-molt 的 generation 9/10 只是一条运营决策，缺少可比较的候选策略、
可重复任务集、适应度定义与选择规则，因此不能当作实验结果。

本预研的目标是先把**评估契约**固定下来：

1. 用封闭 schema 定义候选策略、任务集与 observation，拒绝未知字段、重复 ID 与缺失项；
2. 对同一任务集、同一 snapshot/generation 下的多份 observation 做确定性聚合；
3. 按**预注册阈值与基线比较**给出 `promote` / `reject` / `inconclusive`，证据不足一律不放行；
4. 明确区分“证据满足预注册标准”与“自动合并/上线授权”——`promote` 只是建议，仍需人工复核。

不造大型数据集，不预先生成 observations，不宣称策略已被验证。

## 2. 候选策略（第一实验对象）

第一实验对象是模型派发策略。三个候选在 `policies.json` 中以 `kind` + `params` 明确表达：

| ID | 名称 | 语义 | 原型参数要点 |
| --- | --- | --- | --- |
| A | 基础策略（baseline） | Plus 仅供学习，日常任务禁用 Plus | `kind=static`，`plus_daily_enabled=false`，`plus_learning_enabled=true` |
| B | 固定学习缓冲 | Plus 日常可用，但保留固定比例学习缓冲；低缓冲时禁止日常消耗 | `kind=static`，`plus_daily_enabled=true`，`learning_buffer_reserve_ratio` |
| C | 动态额度调整 | 按剩余额度动态调整日常与学习配额，低于最小学习缓冲时限流 | `kind=dynamic_quota`，`quota_lookback_hours`，`learning_buffer_min_ratio`，`throttle_on_low_quota` |

A 是预注册基线。B/C 是候选；只有候选相对基线满足预注册阈值与胜出幅度，才可能 `promote`。
策略文件要求顶层 `snapshot_id` 与 `generation`，策略项若重复声明则必须与顶层一致。

## 3. Miyu 真实任务类别

任务集按以下五类覆盖 Miyu 的真实工作负载，示例集每类至少 2 条（共 12 条）：

1. `dispatch_decomposition` — 派发/拆解：把复杂请求拆为有依赖、可验收的子任务；
2. `remote_maintenance` — ThinkPad 远程维护：只读检查、故障诊断、失败回滚；
3. `web_information_retrieval` — 网页信息获取：来源、日期、冲突标注、事实/推断分离；
4. `complex_code_review` — 复杂代码审查：跨模块契约、幂等/恢复、边界错误语义；
5. `long_toolchain_background` — 长工具链后台执行：后台启动、日志落点、PID/清理、中断恢复。

每条任务定义包含 `task_id`、`category`、`title`、`prompt_ref`、`input_refs`、`acceptance`、
`min_repeats` 与 `provenance`（`synthetic` 或 `desensitized`）。

## 4. 固定环境、模型与输入

一次可比较评估必须固定以下要素，并在 `snapshot_id` / `generation` 中绑定：

- **输入**：同一 `suite.json`、同一任务 prompt 与 input 引用、同一 `min_repeats`；
- **策略**：同一 `policies.json`（策略参数、基线 ID、预注册阈值）；
- **模型与运行时**：执行端、模型标识、工具版本、超时、沙箱/权限与网络条件需在 experiment manifest
  中记录并保持冻结；本原型只校验标识一致，不负责拉起执行环境；
- **执行隔离**：真实观察须在独立测试目录执行，不触碰正式 state、不使用真实凭据；
- **证据引用**：每条 observation 可带 `evidence_ref` 指向原始日志/回执，模型自述不能自动视为可信证据。

任何模型、阈值或任务集变更都必须提升 `generation` 或新建 snapshot，不能在同一评估中混用。

## 5. 指标

评估器对每个 policy 汇总（全部 observation，含超过最小重复次数的运行）：

- **成功率** `success_rate = success_count / total_runs`；
- **人工修正率** `manual_correction_rate = manual_correction_count / total_runs`；
- **时延** `p50_latency_ms` / `p95_latency_ms`，采用确定性的 nearest-rank 分位数（不插值）；
- **token 与成本** `input_tokens`、`output_tokens`、`total_tokens`、`total_cost_usd`、`avg_cost_usd`；
- **学习额度缓冲违规** `learning_buffer_violation_count`（并保留 `learning_buffer_violation_rate` 的原始布尔计数）。

Observation JSONL 每行必填：`task_id`、`policy_id`、`run_id`、`attempt`、`success`、
`manual_correction`、`latency_ms`、`input_tokens`、`output_tokens`、`cost_usd`、
`learning_buffer_violation`；可选 `evidence_ref`。枚举/布尔/非负数/必填字段严格校验；
未知 task/policy 或重复 `(policy_id, task_id, run_id, attempt)` 键直接失败。

## 6. 预注册选择规则

阈值来自 `policies.json` 的 `thresholds`，必须在收集 observation 之前固定：

- `min_success_rate`
- `max_manual_correction_rate`
- `max_p95_latency_ms`
- `max_avg_cost_usd`
- `max_learning_buffer_violations`
- `min_success_rate_margin`（候选相对基线的最小成功率提升）

判定顺序（确定性）：

1. **阈值未定义** → `inconclusive`（不能评估，不放行）。
2. **基线覆盖不完整/无 observation** → `inconclusive`。
3. 对每个候选（非基线）：
   - 未覆盖全部任务或任一任务观测数 `< min_repeats` → 该候选 `inconclusive`；
   - `learning_buffer_violation_count > max_learning_buffer_violations` → `ineligible`；
   - 成功率、人工修正率、p95 时延、平均成本任一不满足阈值 → `ineligible`；
   - 成功率不高于基线，或提升幅度 `< min_success_rate_margin` → `ineligible`；
   - 全部通过 → `eligible`。
4. 总体结果：
   - 任一候选因缺数据/覆盖不足而 `inconclusive` → 总体 `inconclusive`（fail closed，其他候选即便过线也不 promote）；
   - 否则若有 `eligible` 候选且最高成功率**唯一** → `promote`，`promoted_policy_id` 为该候选；
   - 最高成功率并列 → `inconclusive`（不擅自 tie-break）；
   - 其余（全部已完整评估但未过门槛） → `reject`。

输出始终带 `auto_merge: false` 与 `requires_human_review: true`。`promote` 仅表示证据满足预注册标准，
不构成合并、推送、发布或切换正式策略的授权。

## 7. 统计与样本量限制

- 原型示例每条任务 `min_repeats = 3`，仅用于跑通契约，**不足以支撑统计显著性结论**；
- 评估器不计算置信区间、不做事后显著性检验、不控制多重比较；结果只适用于当前固定 snapshot/generation；
- 不得在看到结果后调整阈值、删除失败任务或挑选有利重复；如需调整，新建 generation 并重新预注册；
- 小样本下成功率、p95 时延与成本高度不稳定，`promote` 只是继续人工评估的候选建议；
- 实现者侧数据（含 Miyu 实现者自报结果）不是独立第三方证据，不能单独证明策略优越。

## 8. 缺失数据与 fail-closed

- schema 校验失败（缺字段、未知字段、空任务/空策略、重复 ID、非法枚举、负数或非有限值）→ 拒绝加载，CLI 退出码 1；
- observation 覆盖不足、缺 observation、重复 run 键、未知 task/policy → 不允许 `promote`；
- 阈值未定义、基线不完整、并列 → `inconclusive`；
- `learning_buffer_violation` 非零且超过阈值 → 不可 `promote`；
- 输入错误时不写 report/summary，不静默降级到部分数据。

## 9. 工具与示例位置

- 实现：`tools/dispatch_eval/`（`loader.py`、`evaluator.py`、`cli.py`）；
- 文档：本文件；
- 合成示例：`evals/dispatch-policy-2026-12-29/`（12 条任务、3 个策略、无 observations）；
- 测试：`tests/test_dispatch_eval.py`。

CLI 使用：

```bash
python -m tools.dispatch_eval validate \
  --suite evals/dispatch-policy-2026-12-29/suite.json \
  --policies evals/dispatch-policy-2026-12-29/policies.json

python -m tools.dispatch_eval evaluate \
  --suite evals/dispatch-policy-2026-12-29/suite.json \
  --policies evals/dispatch-policy-2026-12-29/policies.json \
  --observations /path/to/observations.jsonl \
  --out /path/outside/repo/report.json \
  --summary /path/outside/repo/summary.md
```

输出为确定性 JSON（键排序、无时间戳、无随机 ID）与简短 Markdown 摘要。

## 10. 范围边界

- **仅预研**：本切片不声明 M6/M7 完成，不声明 Phase 2 完成，不替代路线图验收；
- **非真实实验证据**：示例任务为合成/脱敏；仓库不含真实 observation、真实模型输出或 provider 调用；
- **不改动**：kernel、schema、协议、GUI、PR #172、P1 worktree 均不在本次变更范围；
- **下一步**：在独立执行环境按冻结 manifest 采集真实 observation（见 `evals/dispatch-policy-2026-12-29/README.md`），
  再由未参与实现的一方复核证据后再讨论策略选择。
