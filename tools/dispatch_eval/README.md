# tools/dispatch_eval

M6/M7 预研切片：模型派发策略的最小、确定性评估原型。仅使用 Python 标准库，不调用模型、
provider 或网络；不是 M6/M7 验收或真实实验证据。完整设计见
`docs/research/m6-dispatch-evaluation.md`。

- `loader.py`：严格加载/校验 suite、policies 与 observation JSONL（封闭字段、重复 ID/run 键、
  未知 task/policy、非负数与枚举均 fail closed）。
- `evaluator.py`：聚合成功率、人工修正率、p50/p95 时延、token/成本、learning buffer 违规，
  按预注册阈值与基线比较给出 `promote` / `reject` / `inconclusive`；`promote` 永远要求人工复核。
- `cli.py` / `__main__.py`：`python -m tools.dispatch_eval validate|evaluate ...`，
  输出确定性 JSON 与可选 Markdown 摘要。

```bash
python -m tools.dispatch_eval validate \
  --suite evals/dispatch-policy-2026-12-29/suite.json \
  --policies evals/dispatch-policy-2026-12-29/policies.json
```
