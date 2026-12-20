# tools/c1_equivalent

C1-IA/1 隔离见证原生接入证据的 P1 离线骨架。详见
`docs/operations/c1-equivalent-evidence.md` 与 ADR-0030 草案。

- `evidence.schema.json`：独立证据 schema（不进入 `schemas/v1`）。
- `collect.py`：合成夹具构造辅助（单调 seq、相对 raw 路径、SHA-256、拒绝重复/越界写）。
- `gate.py`：fail-closed 判定聚合（PASS/FAIL/BLOCKED，exit 0/1/3）。
- `verify.py`：离线校验 CLI（`python -m tools.c1_equivalent.verify DIR [--out PATH]`）。
- `isolation.py`：P2 隔离资格骨架——`IsolationFacts` / `evaluate`（fail-closed，PASS/FAIL/BLOCKED）、
  路由/接口 JSON 解析、netns + 环境白名单真实探测（`unshare --user --map-root-user --net --fork
  --kill-child` + `ip link set lo up` + `setpriv` 丢能力与 `no_new_privs`），CLI
  `python -m tools.c1_equivalent.isolation --check`（exit 0/1/3）。
  **只覆盖 netns + env 层**；bwrap 角色隔离（mount/PID/IPC/UTS、私有 HOME、宿主文件不可见）留 P2b，
  探测把 `host_path_invisible` 记为未证（`null`），故评估保持 `BLOCKED`，正式证据仍 `BLOCKED`。
- `run.py`：P1 占位入口，固定 `BLOCKED`（exit 3）；不运行真实 harness。

本目录不实现原生角色隔离、真实 harness 执行或正式矩阵；合成的 `synthetic` 夹具仅用于测试 verifier。
P2 的 opt-in 探测测试由 `MOLT_C1_EQUIV_ISOLATION=1` 控制，默认 skip。
