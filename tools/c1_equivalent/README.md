# tools/c1_equivalent

C1-IA/1 隔离见证原生接入证据的 P1 离线骨架。详见
`docs/operations/c1-equivalent-evidence.md` 与 ADR-0030 草案。

- `evidence.schema.json`：独立证据 schema（不进入 `schemas/v1`）。
- `collect.py`：合成夹具构造辅助（单调 seq、相对 raw 路径、SHA-256、拒绝重复/越界写）。
- `gate.py`：fail-closed 判定聚合（PASS/FAIL/BLOCKED，exit 0/1/3）。
- `verify.py`：离线校验 CLI（`python -m tools.c1_equivalent.verify DIR [--out PATH]`）。
- `isolation.py` / `run.py`：占位入口，固定 `BLOCKED`（exit 3）；P1 不运行真实 harness 或隔离。

本目录不实现原生隔离、真实执行或正式矩阵；合成的 `synthetic` 夹具仅用于测试 verifier。
