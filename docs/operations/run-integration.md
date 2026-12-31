# Run 集成验证（run-integration）

`molt/run_integration.py` 是 M4 Run sidecar 与**真实 Kernel / 真实 Harness**之间的**纯只读桥接模块**，用于验证完整闭环：真实 `molt-kernel` 的 Snapshot material 派生、Run Binding / 引用投影 / Execution Descriptor / Dispatch Intent / 事件的真实串联，以及真实 `opencode debug agents` 对 pinned tree 的无模型读取。

状态：Accepted 验证/桥接切片（有限验证结论），见 [ADR-0037](../decisions/0037-real-closure-verification.md)（维护者 FeiSaMa，2026-12-30）。它不声明 M4 或 Phase 2 完成，不授权执行或真实派发。

本模块不持久化任何 M4/kernel 状态记录、不自行创建或写入状态文件、不调用 adapter、不发送请求、不新增公开 CLI，也不导入 `kernel_client`、`versioning` 或 `adapters`（`export_verified_tree` 仅按调用方指定的父目录物化只读导出树）；调用方只需传入暴露 `show` / `export_tree` 的对象。所有错误统一为 `RunIntegrationError`（`ValueError` 子类）。

## API

| 函数 | 行为 |
| --- | --- |
| `normalize_snapshot(snapshot) -> str` | 接受裸 64 位小写 hex 或 `sha256:<64hex>`，返回 `sha256:<64hex>`；拒绝 `latest`、`active`、`HEAD`、分支名、空串、非确定性/非法 hex。 |
| `bare_snapshot(snapshot) -> str` | 返回裸 64 位小写 hex。 |
| `scope_from_status(status) -> str` | 取 `status["state_id"]`，要求其已经是 `sha256:<64hex>` 并**原样返回**（不再次哈希，也不把裸 hex 转 tagged）。 |
| `derive_snapshot_material(show, generation) -> dict` | 校验 `generation` 为正整数（拒绝 bool）、`show.snapshot` 为确定性摘要、`show.files` 为受管文件 dict；逐路径校验安全路径、entry 精确键 `{"sha256","size"}`、tagged 摘要与非负 int size，并按 `molt.version_files.validate_sizes` 限制单文件与总声明大小；返回 `{"snapshot","generation","content_digest","files"}`。无 `files` 的 echo 快照被拒绝。 |
| `verify_binding_matches_material(binding, material) -> None` | 要求 binding 的 `snapshot`/`generation`/`content_digest` 与 material 类型和值完全一致，否则抛错。 |
| `verify_export_tree(material, tree) -> None` | 导出根必须是真实目录且非 symlink；拒绝文件/目录 symlink 与特殊文件，只允许普通文件；按路径集合严格比较文件与目录（含拒绝额外空目录）、每个文件的 `sha256:` 摘要与 size；读取文件受单文件/总大小上限约束；缺/多/篡改/超限均失败。 |
| `read_kernel_material(sandbox, snapshot, generation) -> dict` | 调用 `sandbox.show(bare_snapshot(snapshot))` 并用 `derive_snapshot_material` 返回 material。 |
| `verify_kernel_material(sandbox, material) -> dict` | 重新 `sandbox.show(bare_snapshot(material["snapshot"]))`，以 `material["generation"]` 重新派生；仅当 `snapshot`/`generation`/`content_digest`/`files` 全部与传入 material 一致时返回新 material，否则失败。 |
| `export_verified_tree(sandbox, material, parent) -> Path` | 调用 `sandbox.export_tree(parent, snapshot=<bare>)`，校验 `export["snapshot"]` 与 bare 匹配、`tree` 存在，调用 `verify_export_tree` 后返回 tree `Path`。 |
| `descriptor_inputs(material, *, executor_identity, executor_version, executor_artifact_digest, adapter_revision, adapter_artifact_digest, config_path="opencode.json") -> dict` | 要求 material 文件包含 `config_path`；`executor_artifact_digest` 与 `adapter_artifact_digest` 均须为 tagged `sha256:<64hex>`；返回 `ExecutionDescriptorStore.register` 可用的 `config_ref`（`local_file`，source=`config_path`，content_digest=`files[config_path]["sha256"]`）、`executor`、`adapter={"revision": adapter_revision, "artifact_digest": adapter_artifact_digest}`、`model=None`、`provider=None`。 |

模块不提供任何 dispatch / authorize / send / kernel 写入函数。

## `content_digest` 公式

```text
content_digest = "sha256:" + sha256_hex(canonical_json({
    "domain": "molt.snapshot-content/1",
    "files": {
        "<relative path>": {"sha256": "sha256:<64hex>", "size": <non-negative int>},
        ...
    }
}))
```

`canonical_json` 使用 `molt.core.hash.canonical_json_bytes`（键排序、UTF-8、`separators=(",", ":")`）。路径与条目校验复用 `molt.version_files.validate_paths`：拒绝绝对路径、`..`、`.git`/`.env`、重复路径、文件/目录冲突与超限文件数。

## 真实 Kernel 集成步骤

1. 启动真实 kernel 与项目工作区，`project begin` 后写入受管文件（例如 `opencode.json`、`.opencode/agents/demo.md`），`project save --reason ...` 得到已提交回执 `receipt`：
   - `receipt["snapshot"]` 为裸 snapshot 摘要；
   - `receipt["current"]["generation"]` 为 generation。
2. `VersionSandbox(workspace).workspace_status()["state_id"]` → `scope_from_status(...)` 作为 Run binding 的 scope。
3. `read_kernel_material(sandbox, receipt["snapshot"], receipt["current"]["generation"])` 派生 material，并可重算 `content_digest` 复核。
4. `RunBindingStore(workspace, scope=scope, provenance="synthetic").bind(run_id, snapshot=material["snapshot"], generation=material["generation"], content_digest=material["content_digest"])`，随后用 `verify_binding_matches_material(binding, material)` 核对。
5. `SnapshotReferenceManager(workspace, scope).lookup(material["snapshot"])` 应为 `referenced` 并包含该 run。
6. `descriptor_inputs(material, executor_identity=..., executor_version=..., executor_artifact_digest=..., adapter_revision=..., adapter_artifact_digest=..., config_path="opencode.json")` → `ExecutionDescriptorStore.register(run_id, **inputs)`；`evaluate(run_id)["input_status"]` 应为 `available`。
7. 创建 intent 前调用 `verify_kernel_material(sandbox, material)` 重新核验；失败则 fail closed，不创建 intent：
   - `DispatchIntentStore.create_intent(run_id)` → `IntentHandle`；
   - `mark_send_started(handle)`；
   - 新 store `recover(run_id)` 应为 `unknown` / `possibly_sent` 且 `dispatch_request_id` 稳定；`evaluate_dispatch_ready(run_id)["ready"]` 仍为 `False`。
8. `export_verified_tree(sandbox, material, export_parent)` 或 `verify_export_tree(material, tree)` 校验导出树与 material 的路径、摘要和 size 精确一致。
9. 保存 Snapshot B 和/或 `project rollback` 到 A 后，A 的 `show`/material 与导出树仍应一致，B material 不同。
10. `record_terminal(run_id, "completed")` 前可再次 `verify_kernel_material`；新 store `recover` 应为 `completed`、保留原 `dispatch_request_id`。

## 真实 OpenCode（无模型 pinned read）集成步骤

参照 `tests/test_opencode_adapter.py` 的安全模式，`tests/test_run_integration_harness.py` 执行：

1. 前提：设置 `MOLT_KERNEL_BIN` 且 PATH 中可发现 `opencode`；否则显式 `pytest.skip` 并说明原因（普通 CI 可跳过，不影响 kernel 层用例）。
2. 用临时 HOME 与 `XDG_*` 目录，并设置 `OPENCODE_DISABLE_AUTOUPDATE=true`、`OPENCODE_DISABLE_MODELS_FETCH=true`，探测 `opencode --version` 作为 executor version，读取真实二进制 SHA-256 作为 `executor.artifact_digest`；adapter revision 取 `adapters/opencode/orchestrator._revision()`。
3. 真实 kernel 项目保存 Snapshot A（含 `opencode.json` 与 `.opencode/agents/demo.md` 合成 agent），随后在编辑目录写入一个未保存的 agent 改动以验证 leak 隔离；派生 material 并完成 M4 bind → descriptor（`config_ref` 为 `opencode.json` 摘要）→ intent → `send_started`。
4. 运行公开入口 `molt project --config <project.json> opencode -- debug agents`（不调用模型）。断言：
   - 退出码 0；
   - stdout 的 agent JSON 包含合成 demo agent（id=`demo`）且不含未保存编辑的 agent；
   - stderr 首行 pin JSON 的 `snapshot` 等于 A 的裸摘要；
   - pin `tree` 与 material 的文件路径、摘要和 size 一致（`verify_export_tree`）；
   - `record_terminal("completed")` 后新 store `recover` 为 `completed` 且保留原 `dispatch_request_id`。
5. 若真实 `opencode` / 环境无法安全运行（例如 `--version` 在临时环境失败），只能使用带 `BLOCKED:` 原因的明确 `pytest.skip` 并记录；**不得**改用 fake harness 或伪造输出冒充通过。**skip 不算通过**。

## Fail-closed 语义

- `normalize_snapshot` / `scope_from_status` / `derive_snapshot_material` 对任一无效输入直接抛 `RunIntegrationError`，不返回降级值。
- `verify_kernel_material` 在 kernel `show` 缺失/失败、material 字段缺失或重新派生结果不一致时失败；调用方必须将其作为 intent/终态门的必过步骤。
- `verify_export_tree` 对目录 symlink、文件 symlink、FIFO/socket/设备等特殊文件、缺文件、多文件、字段摘要或 size 不匹配、读取中变化一律失败。
- 本地 sidecar 失效与 kernel 状态指纹不因桥接模块改变：该模块只读，`run-state/` 仅由现有 store API 按各自契约写入 `bindings.jsonl`、`descriptors.jsonl`、`intents.jsonl`、`dispatch-events.jsonl`。

## 示例

```python
from pathlib import Path
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.run_integration import (
    descriptor_inputs,
    read_kernel_material,
    scope_from_status,
    verify_binding_matches_material,
    verify_kernel_material,
)
from molt.run_intent import DispatchIntentStore
from molt.versioning import VersionSandbox

sandbox = VersionSandbox(workspace)
scope = scope_from_status(sandbox.workspace_status())
material = read_kernel_material(sandbox, receipt["snapshot"], receipt["current"]["generation"])
verify_kernel_material(sandbox, material)

binding = RunBindingStore(workspace, scope=scope, provenance="synthetic").bind(
    run_id, snapshot=material["snapshot"], generation=material["generation"],
    content_digest=material["content_digest"],
)
verify_binding_matches_material(binding, material)

inputs = descriptor_inputs(
    material,
    executor_identity="opencode",
    executor_version=version,
    executor_artifact_digest="sha256:<binary sha256>",
    adapter_revision=revision,
    adapter_artifact_digest="sha256:<adapter artifact sha256>",
    config_path="opencode.json",
)
ExecutionDescriptorStore(workspace, scope=scope, provenance="synthetic").register(run_id, **inputs)

intents = DispatchIntentStore(workspace, scope=scope, provenance="synthetic")
creation = intents.create_intent(run_id)
intents.mark_send_started(creation.handle)

verify_kernel_material(sandbox, material)
intents.record_terminal(run_id, "completed")
```

## 限制

- **不调用模型**，不做推理；不发送真实派发请求，不产生外部副作用，不调用 adapter 发送路径。真实 OpenCode 用例通过临时 HOME/`XDG_*` 目录并设置 `OPENCODE_DISABLE_AUTOUPDATE=true`、`OPENCODE_DISABLE_MODELS_FETCH=true` 作为环境控制，禁用自动更新与模型拉取；这是环境隔离措施，不是“零网络流量”的独立证明。
- **不验证 adapter 能力**：`query_by_request_id`、`idempotent_replay`、`confirm_not_dispatched`、`cancel` 与能力验证仍留待后续授权；`evaluate_dispatch_ready.ready` 保持 `False`。
- **`generation` 来源限制**：`VersionSandbox.show` 不包含 generation；`verify_kernel_material` 只能用调用方提供的 generation 重新派生并核对 material 字段，无法凭 `show` 独立证明该 Snapshot 首次提交时的 generation。提交事实/generation 仍以 kernel 提交回执及 kernel 日志证据为准。
- `content_digest` 验证的是 kernel `show` 清单与绑定/描述符/导出树的一致性，不构成外部可信检查点或独立第三方复核；本地哈希链的整链重写、整文件删除、尾截断限制不变。
- **skip 不算通过**：缺少 `MOLT_KERNEL_BIN`、`opencode` 或环境明确阻塞时测试会 skip 并记录原因，报告中不得把 skip 计为已验证通过。
- 不改冻结模块、冻结 schema/kernel/protocol、既有 Accepted ADR 或真实 HOME/XDG；不向 kernel 注入 Run 表或业务校验。
- 错误 owner 等权限检查在常规非 root 测试不可构造。

## 测试命令

```bash
cd <repo-root>
MOLT_KERNEL_BIN=<path/to/molt-kernel> PATH="$HOME/bin:$PATH" \
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD \
  python -m pytest -q -rs \
  tests/test_run_integration.py tests/test_run_integration_harness.py \
  tests/test_run_binding.py tests/test_run_reference.py \
  tests/test_run_descriptor.py tests/test_run_intent.py
PYTHONDONTWRITEBYTECODE=1 ruff check \
  molt/run_integration.py tests/test_run_integration.py tests/test_run_integration_harness.py
```

测试使用真实 kernel 与真实 OpenCode 时均在私有临时目录进行；若 `TMPDIR` 嵌套过深使 Unix socket 路径超过 108 字节，测试回退到 `/tmp` 下一次性私有目录并清理。
