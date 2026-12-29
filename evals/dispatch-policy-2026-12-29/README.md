# dispatch-policy-2026-12-29（合成示例任务集）

本目录是 M6/M7 预研切片的**公开初始任务集与策略定义示例**，不是真实实验，也不是 M6/M7 验收证据。

- `suite.json`：12 条合成/脱敏任务，覆盖五类 Miyu 任务（派发/拆解、ThinkPad 远程维护、
  网页信息获取、复杂代码审查、长工具链后台执行），每条 `min_repeats = 3` 仅为原型值。
- `policies.json`：三个候选策略（A 基线、B 固定学习缓冲、C 动态额度）与一组示例预注册阈值。
  任何真实运行前必须先固定并重新确认阈值，看到结果后不得修改同一 generation 的阈值。
- `prompts/T*.md`：任务 prompt 引用；`inputs/*.md`：合成输入引用。
- **故意不包含 observations**。不要伪造结果；没有真实记录时评估器应返回 `inconclusive`。

## 校验示例

```bash
python -m tools.dispatch_eval validate \
  --suite evals/dispatch-policy-2026-12-29/suite.json \
  --policies evals/dispatch-policy-2026-12-29/policies.json
```

## 如何录入真实观察

1. 冻结执行环境与模型标识，确认 `suite.json` / `policies.json` 的 `snapshot_id` 与 `generation`
   一致；起点可复制本目录为新 snapshot，并在实验 manifest 记录模型、工具版本、权限与目录。
2. 在仓库外的独立测试目录运行每条任务，按 `min_repeats` 采集；不得操作正式 state、真实凭据或未授权外部服务。
3. 每个运行追加一行 JSONL 到仓库外的 observations 文件，字段如下：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `task_id` | string | 必须是 `suite.json` 中已定义的 task_id |
| `policy_id` | string | 必须是 `policies.json` 中已定义的策略 ID |
| `run_id` | string | 本次运行标识；`(policy_id, task_id, run_id, attempt)` 不得重复 |
| `attempt` | int ≥ 1 | 同一 run 的重试序号 |
| `success` | bool | 按任务 `acceptance` 判定 |
| `manual_correction` | bool | 是否需要人工修正 |
| `latency_ms` | number ≥ 0 | 端到端时延（毫秒） |
| `input_tokens` | int ≥ 0 | 输入 token |
| `output_tokens` | int ≥ 0 | 输出 token |
| `cost_usd` | number ≥ 0 | 成本（美元） |
| `learning_buffer_violation` | bool | 是否侵占学习额度缓冲 |
| `evidence_ref` | string（可选） | 原始日志/回执引用；不要放凭据或敏感原文 |

一行示例（仅说明格式，**不是真实运行结果**）：

```json
{"task_id":"T01","policy_id":"B","run_id":"run-001","attempt":1,"success":true,"manual_correction":false,"latency_ms":4200,"input_tokens":900,"output_tokens":350,"cost_usd":0.012,"learning_buffer_violation":false,"evidence_ref":"runs/run-001/log.txt"}
```

4. 运行评估并检查输出（报告写在仓库外）：

```bash
python -m tools.dispatch_eval evaluate \
  --suite evals/dispatch-policy-2026-12-29/suite.json \
  --policies evals/dispatch-policy-2026-12-29/policies.json \
  --observations /path/outside/repo/observations.jsonl \
  --out /path/outside/repo/report.json \
  --summary /path/outside/repo/summary.md
```

评估器要求每个策略覆盖全部任务并达到 `min_repeats`，所有预注册阈值满足且唯一胜出才会 `promote`；
缺数据、覆盖不足、阈值未定义、并列、learning buffer 违规都不会 promote。`promote` 仍需人工复核，
不是自动合并或上线授权。Miyu 实现者侧自报数据不构成独立第三方证据。
