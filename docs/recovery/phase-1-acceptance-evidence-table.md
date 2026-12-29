```yaml
as_of: 2026-12-29
baseline: 2d4612f34a7bf103a805649d1a041ffb2a2c2d71
method: maintainer decision ADR-0031; C-1 evidence inventory; C-3/C-4 focused tests executed in work/phase1-closure; C-5 rule application recorded
scope: evidence inventory for the four remaining Phase 1 completion conditions after C-2 removal
does_not_own: C1-C10 native capability rows or formal C1-IA/1 collector status
```

# Phase 1 Acceptance Evidence Table（2026-12-29 收口）

本表按 [ADR-0031](../decisions/0031-phase1-closure-2026-12-29.md) 记录 Phase 1 的当前收口状态。独立参与者条件 C-2 已于 2026-12-29 从 Phase 1 完成条件中移除；保留条件为 **C-1、C-3、C-4、C-5**。C-1 使用双端 C1-IA/1 诊断矩阵，保留其诊断/合成口径与全部限制；不升级 C1–C10 原生能力行。

| 条件 | 要求 | 状态 | 证据与限制 | 维护者签署 |
| --- | --- | --- | --- | --- |
| **C-1** · 长期架构 Phase 1 | 至少两个不同外部 Harness 在无副作用路径实测覆盖固定快照读取、状态提交、错误与未知结果；记录版本、输入、命令和结果。 | **met（按 ADR-0031 的维护者范围决定）** | OpenCode `2.6.7` 与 Codex `0.179.0` 各 8 项、合计 16/16 PASS：R、E2、W、E3、E1、LK、U1、U2。路径、结果与 SHA-256 见[收口证据索引](phase-1-closure-2026-12-29.md#c-1双端-c1-ia1-诊断矩阵1616-pass)；来源[C1-IA 诊断矩阵](../operations/C1-IA-DIAGNOSTIC-MATRIX.md)。**限制：** 均为 `diagnostic=true, formal=false, synthetic=true`；无系统调用级后代观察器资格；不主张 native input attestation、原请求 ID、原生幂等重放、确认未发或 native support；C1–C10 仍 `unverified`。 | FeiSaMa · 2026-12-29 · 授权收口 |
| **C-3** · 长期架构 Phase 1 | 接入不修改被接入方内部代码；如有必要改动，说明属于适配层或暴露契约缺口。 | **met** | V8R-14 `tests/test_adapter_import_isolation.py`：2026-12-29 实跑 **5 passed, 0 skipped**；`adapters/**` 不导入 molt 内部模块、不打开 socket、不读取 broker state；adapter 仅通过公开 CLI 边界。限制：静态边界检查，不替代对所有运行期外部树改写的逐文件检测。 | FeiSaMa · 2026-12-29 · 授权收口 |
| **C-4** · 长期架构 Phase 1 | 跨语言 Reader：非 Python 程序能读取已提交快照并核对版本标识。 | **met** | Node `v26.15.0`；`tests/test_workspace_reader_contract.py` 于 2026-12-29 实跑 **6 passed, 0 skipped**，含 `test_node_reader_consumes_cli_pin`；使用本候选 kernel（SHA-256 `abca92a2…7a94`）与 Node Reader。 | FeiSaMa · 2026-12-29 · 授权收口 |
| **C-5** · 长期架构 Phase 1 | 既有窄范围试用不能替代验收；窄用例与固定输入复用不计为通用接入证据。 | **met（规则已应用）** | 排除旧窄 trial、固定输入复用、仅 synthetic-harness 的 L1/L2、端点/诊断计数及任何第三端/任意模型外推；C-1 接受范围仅限 ADR-0031；详见[收口证据](phase-1-closure-2026-12-29.md#c-5窄试用固定输入排除)。 | FeiSaMa · 2026-12-29 · 授权收口 |

## 执行记录（2026-12-29）

工作树：`work/phase1-closure` @ `2d4612f34a7bf103a805649d1a041ffb2a2c2d71`；Python `3.12.13`，Node `v26.15.0`。

```sh
# C-3
PATH=/var/lib/miyu-hub/home/bin:$PATH PYTHONDONTWRITEBYTECODE=1 \
  /var/lib/miyu-hub/home/var/molt/dev/.venv/bin/python -m pytest -q -rs \
  tests/test_adapter_import_isolation.py
# 5 passed in 0.98s

# C-4
PATH=/var/lib/miyu-hub/home/bin:$PATH \
  MOLT_KERNEL_BIN=/var/lib/miyu-hub/home/var/molt/worktrees/phase1-closure/target/debug/molt-kernel \
  PYTHONDONTWRITEBYTECODE=1 /var/lib/miyu-hub/home/var/molt/dev/.venv/bin/python \
  -m pytest -q -rs tests/test_workspace_reader_contract.py
# 6 passed in 4.34s
```

## 历史说明

独立参与者 C-2 与 M3 独立试用已按用户 2026-12-29 指示从 Phase 1 门槛删除；`docs/operations/independent-trial.md` 保留为可选产品反馈记录。ADR-0028 B2 与历史 readiness 快照中的未满足记录保留为历史，不再阻断 Phase 1；当前状态以本表与 ADR-0031 为准。`tools/c1_equivalent/run.py` 作为 formal C1-IA/1 收集器骨架仍保持 fail-closed 的 `BLOCKED`，不被伪装为 PASS，也不是本次维护者 C-1 收口依据。

## 签署

| 角色 | 姓名 | 日期 | 决定 | 备注 |
| --- | --- | --- | --- | --- |
| 维护者/所有者 | FeiSaMa | 2026-12-29 | Phase 1 完成（C-1/C-3/C-4/C-5） | 明确指示删除独立参与者并授权收口；不是独立第三方评审 |

本次收口不升级 C1–C10 原生能力行，不声称 B7、系统调用级观察器或 native support。
