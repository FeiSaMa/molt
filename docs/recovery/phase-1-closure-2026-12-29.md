# Phase 1 收口证据索引（2026-12-29）

依据：[ADR-0031](../decisions/0031-phase1-closure-2026-12-29.md)（维护者 FeiSaMa 明确授权，2026-12-29）。
基线：`origin/main@2d4612f34a7bf103a805649d1a041ffb2a2c2d71`（worktree `work/phase1-closure`）。

## C-1：双端 C1-IA/1 诊断矩阵（16/16 PASS）

这些记录是 **真实 Harness + 真实本地模型 + 真实 kernel/CLI + 合成 A/B/C 工作区** 的诊断运行（`diagnostic=true, formal=false, synthetic=true`），按 ADR-0031 接受为 Phase 1 C-1 依据；不升级 C1–C10 原生能力行，也不声称系统调用级观察器或 native support。

| 案例 | OpenCode 2.6.7（相对 `~/.local/state/molt/work/`） | Codex 0.179.0（相对同目录） |
| --- | --- | --- |
| R 固定快照读取 | PASS · `2026-12-24-c1-real-r/real-run-3/RESULT.json` · `300898414c7936ec4c10fba862482442873be8152c6ca211b69dddfab364fbc6` | PASS · `2026-12-24-c1-codex-real-r/real-run-2/RESULT.json` · `e269ae7f2f1a95fdc8e4d83d0d5d5756f41f2e642e13a331eac03c9ede5dd9b0` |
| E2 提交拒绝 | PASS · `2026-12-25-c1-opencode-e2/real-run-1/RESULT.json` · `e2e5f6077ab05f8e6d37d2151bf3426862a66ec5308d068a79e94cea66ef7f17` | PASS · `2026-12-25-c1-codex-e2/real-run-1/RESULT.json` · `18541161384ef40329fe09b03ad93d6259924c25afd0f671093778a646a5e169` |
| W 状态提交 | PASS · `2026-12-25-c1-opencode-w/real-run-6/RESULT.json` · `e17f97f27af853261fbe7e2d9fe53826eaff1942c800c6b50271b69e245286c6` | PASS · `2026-12-25-c1-codex-w/real-run-6/RESULT.json` · `cd31d1a5ee9b8aa1cd08cc155e3f28ac856e377431c8e32eb2ad4cfc98a1ac26` |
| E3 stale 冲突 | PASS · `2026-12-25-c1-opencode-e3/real-run-2/RESULT.json` · `c830c12c542ca67c2627caae09d6a20b6e8dd2f2604168cb3893ce5dd3807784` | PASS · `2026-12-25-c1-codex-e3/real-run-1/RESULT.json` · `a780d3bf30b6e44ee69a06fe8dc14d9a5b3d47e126a30df1d08d44a5892a03bc` |
| E1 缺必要输入 | PASS · `2026-12-25-c1-opencode-e1/real-run-1/RESULT.json` · `6fe889d90c7c23107a3c21369a178919032c6fdc7ac86de54743e48f3d6688b3` | PASS · `2026-12-25-c1-codex-e1/real-run-3/RESULT.json` · `c2e15fd635234218ad69a566725f4f080e9ee977f1e773be767819723da4992c` |
| LK 本地回执丢失 | PASS · `2026-12-25-c1-opencode-lk/real-run-2/RESULT.json` · `d5859a4d50341c6c39eca78bf81a6fb048e56e422d519d5b6e20b6f4eb535849` | PASS · `2026-12-25-c1-codex-lk/real-run-3/RESULT.json` · `d78a60e004f6d183199a866d6808451665d102381ffa2006a21ec701a1d21401` |
| U1 未授权提案断开 | PASS · `2026-12-25-c1-opencode-u1/real-run-2/RESULT.json` · `ccd5ba92993cf0e352eb3787193bbc98cd84ab6aa3f972d183ee4885d4c85a34` | PASS · `2026-12-25-c1-codex-u1/real-run-1/RESULT.json` · `992bfdd3cc8ecc29bc3c07d4181107d872707768fedcea38459839a7481b1062` |
| U2 确认后失去终态 | PASS · `2026-12-25-c1-opencode-u2/real-run-1/RESULT.json` · `1bdb2441105a5db465390ca324c2abab16c94c40db72cfcf69806f9142ec0db1` | PASS · `2026-12-25-c1-codex-u2/real-run-1/RESULT.json` · `4de04e13afb527bf1e15a36125f1fb789243d880a87a18ab027cf22c54d7d71c` |

限制：上述记录仍为诊断口径（`formal=false`），没有系统调用级后代观察器资格；原生 `harness_request_id`、输入证明、原生幂等重放、确认未发和接入级恢复成功均未成立；C1–C10 原生能力行保持 `unverified`。

## C-3：无被接入方内部代码修改

- 测试：`tests/test_adapter_import_isolation.py`
- 命令（2026-12-29，`/var/lib/miyu-hub/home/var/molt/worktrees/phase1-closure`）：
  ```sh
  PATH=/var/lib/miyu-hub/home/bin:$PATH PYTHONDONTWRITEBYTECODE=1 \
    /var/lib/miyu-hub/home/var/molt/dev/.venv/bin/python -m pytest -q -rs \
    tests/test_adapter_import_isolation.py
  ```
- 结果：**5 passed in 0.98s**（0 skipped）。验证 `adapters/**` 不导入 molt 内部模块、不打开 socket、不读取 broker state；不是逐文件运行期上游树改写检测的替代。

## C-4：跨语言 Reader

- 测试：`tests/test_workspace_reader_contract.py`（含 `test_node_reader_consumes_cli_pin`）
- 环境：Node `v26.15.0`；kernel `/var/lib/miyu-hub/home/var/molt/worktrees/phase1-closure/target/debug/molt-kernel`，SHA-256 `abca92a26327b8249e39400386aa0ff96179269105d0559c085867d769e17a94`
- 命令：
  ```sh
  PATH=/var/lib/miyu-hub/home/bin:$PATH \
    MOLT_KERNEL_BIN=/var/lib/miyu-hub/home/var/molt/worktrees/phase1-closure/target/debug/molt-kernel \
    PYTHONDONTWRITEBYTECODE=1 /var/lib/miyu-hub/home/var/molt/dev/.venv/bin/python \
    -m pytest -q -rs tests/test_workspace_reader_contract.py
  ```
- 结果：**6 passed in 4.34s**（0 skipped）。非 Python Reader 读取固定快照并核对 snapshot 身份。

## C-5：窄试用/固定输入排除

- 不计入通用接入证据：旧窄范围 trial、仅 synthetic harness + 真实 kernel 的 L1/L2、固定输入复用、端点/诊断计数、任何将本次 16 项诊断外推为第三端或 native support 的说法。
- 本次接受范围仅限 ADR-0031 的 Phase 1 C-1 收口；C1–C10 原生能力行、B7、系统调用级观察器和真实外部业务效果均不升级。

## 执行环境与签署

- 维护者/所有者：FeiSaMa，2026-12-29（明确授权并确认范围；不是独立第三方评审）。
- 代码基线：`2d4612f34a7bf103a805649d1a041ffb2a2c2d71`；工作树 `work/phase1-closure`。
- Python `3.12.13`，Node `v26.15.0`，kernel SHA-256 见上。
