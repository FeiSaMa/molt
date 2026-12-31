# ADR-0037：真实 Kernel 与 Harness 闭环验证（Accepted — 有限验证结论）

| 项 | 值 |
|---|---|
| 状态 | Accepted（有限验证结论，维护者 FeiSaMa，2026-12-30） |
| 日期 | 2026-12-30 |
| 基线 | `f60c7da`（分支 `work/m4-run-binding`） |
| 关联 | [M4 Run–Snapshot 绑定最小切片](0033-m4-run-binding-minimal-slice.md)、[Snapshot 有效引用与生命周期保护](0034-snapshot-reference-lifecycle.md)、[Execution Descriptor](0035-execution-descriptor.md)、[Dispatch Intent 与恢复状态机](0036-dispatch-intent-recovery.md)、[Run 绑定语义](0029-run-snapshot-binding.md)、[M4 最小 Run Contract](../research/run-contract.md)（R1–R16、身份模型、状态维度与恢复）、[Run 集成验证运维说明](../operations/run-integration.md)、[Run binding 运维说明](../operations/run-binding.md)、[Snapshot 引用运维说明](../operations/run-references.md)、[Execution Descriptor 运维说明](../operations/run-descriptors.md)、[Dispatch Intent 运维说明](../operations/run-intents.md) |

## 背景

实施顺序第 3–5 项已分别交付并冻结（或提议）最小的 Binding v1（ADR-0033）、只读 Snapshot 引用投影（ADR-0034）、独立 Execution Descriptor sidecar（ADR-0035）与 Dispatch Intent/恢复状态机最小切片（ADR-0036）。这些切片的 D4/D6/D5 都明确把“真实 Kernel Snapshot 存在/提交与内容核验”“真实 Harness 的 pinned read”“第 6 项能力与证据”留到实施顺序第 6 项；在它们完成之前，Binding 不得驱动真实派发。

维护者 FeiSaMa 2026-12-30 的实施顺序第 6 项要求：**接入真实 Kernel 和 Harness 验证完整闭环**，且只做验证/桥接，不发模型请求、不接真实外部副作用、不新增公开 CLI、不改冻结模块。本 ADR 提议一个**真实 kernel 与真实 OpenCode 无模型 pinned read 的只读闭环验证切片**，不声明 M4 或 Phase 2 完成。

## 拟议决定

### D1：边界与目标

- 目标是让 M4 的本地 sidecar 闭环（Run Binding → Snapshot 引用 → Execution Descriptor → Dispatch Intent → `send_started` → `terminal_recorded`）在**真实 `molt-kernel`** 与**真实项目工作区**上运行，并用**真实 `opencode debug agents`**在 pinned tree 上完成一次无模型读取验证。
- 仅新增只读桥接模块、集成测试与运维说明（导出树由调用方传入的父目录承载）；不修改 `molt/run_binding.py`、`molt/run_reference.py`、`molt/run_descriptor.py`、`molt/run_intent.py`、`molt/versioning.py`、`version_cli.py`、`project_cli.py`、`project_state.py`、冻结 schema/kernel/protocol 或既有 Accepted ADR。
- **不**发起模型请求或推理，**不**发送可能产生副作用的真实执行请求，**不**接入外部服务，**不**调用 adapter 发送路径，**不**新增公开 CLI 或改变现有 CLI 行为。
- 不声明 M4、Phase 2 或第 6 项的全部能力验证完成；按原 `dispatch_request_id` 查询、幂等重放、确认未发出、取消及 adapter 能力验证仍不实现。

### D2：M4 输入派生

新增 `molt/run_integration.py` 统一 M4 sidecar 与真实 kernel 输出之间的输入派生规则：

1. **scope**：`scope_from_status(status)` 取 `status["state_id"]`。`state_id` 必须是内核自身生成的 `sha256:<64 lowercase hex>` 摘要，原样返回，不得再次哈希、不得从裸 hex 归一化为 tagged，也不得用工作区路径或分支名代替 `scope`。
2. **snapshot**：`normalize_snapshot` 接受裸 64 位小写 hex 或 `sha256:<64 hex>`，返回 `sha256:<64 hex>`；`bare_snapshot` 返回裸 64 位 hex。`latest`、`active`、`HEAD`、分支名、空串、错误长度/大小写/字符一律抛 `RunIntegrationError`（R4：最新版本不能作为 Run 输入）。
3. **generation**：来自已提交回执 `current.generation` 的正整数，必须 `type(generation) is int` 且 `>= 1`。
4. **show 与 files**：`derive_snapshot_material(show, generation)` 要求 `show` 同时包含有效的 `snapshot`（裸或 tagged）与 `files` dict（受管文件快照）。无 `files` 的 echo 快照（`config`/`tool` echo 版本）被拒绝，避免把非文件版本误当 M4 文件输入。
5. **路径与条目**：逐路径复用 `molt.version_files.validate_paths`（相对、无 `..`/绝对路径、无 `.git`/`.env`、无目录冲突与重复、文件数上限）；每条 entry 的键必须精确为 `{"sha256", "size"}`，`sha256` 为 `sha256:<64 hex>`，`size` 为非负 `int`（拒绝 `bool`）。
6. **content_digest**：按 canonical JSON（键排序、UTF-8、无多余空格）计算：

   ```text
   "sha256:" + sha256_hex(canonical_json({
       "domain": "molt.snapshot-content/1",
       "files": {
           "<path>": {"sha256": "sha256:<64hex>", "size": <int>},
           ...
       }
   }))
   ```

   返回的 material 为 `{"snapshot", "generation", "content_digest", "files"}`，其中 `files` 已归一为 `{path: {"sha256": tagged, "size": int}}`。
7. **binding 一致性**：`verify_binding_matches_material(binding, material)` 要求 binding 的 `snapshot`、`generation`、`content_digest` 与 material 三者类型与值完全一致，否则抛 `RunIntegrationError`。

### D3：真实核验门禁与 fail closed

- `read_kernel_material(sandbox, snapshot, generation)` 对 kernel 执行 `sandbox.show(bare_snapshot(snapshot))` 后按 D2 派生 material。`sandbox` 只需暴露 `show` 方法，桥接模块不直接导入 `kernel_client`/`versioning`。
- `verify_kernel_material(sandbox, material)` 是 intent 创建前与终态记录前的真实核验门禁：重新向 kernel 请求同一 snapshot，使用 material 的 generation 重新派生，并核对 `snapshot`/`generation`/`content_digest`/`files` 全部一致；任一不一致、snapshot 缺失、错误 digest、show 失败或畸形 material 均抛 `RunIntegrationError`。调用方在核验失败时不得继续创建 intent。
- `verify_export_tree(material, tree)` 要求导出根是真实目录且非 symlink；遍历中拒绝文件/目录 symlink 与 FIFO、socket、设备等特殊文件，只允许普通文件；精确比较相对路径集合、每个文件的 `sha256:` 摘要与 `size`；缺失、多出、篡改均抛 `RunIntegrationError`。检查以 `O_NOFOLLOW` 打开并核对文件未在读取期间变化。
- `export_verified_tree(sandbox, material, parent)` 通过 `sandbox.export_tree(parent, snapshot=<bare>)` 导出，校验回执 `snapshot` 与请求 bare 一致、`tree` 路径存在，随后调用 `verify_export_tree` 并返回 tree `Path`。
- 所有失败统一为 `RunIntegrationError(ValueError)`；不存在降级为 warning、空结果、假造 show 数据或跳过核验后继续的路径。

### D4：纯只读桥接模块边界

`molt/run_integration.py` 提供并导出以下纯函数与异常，**不自行创建或持久化 M4/kernel 状态文件、不修改任何记录、不调用 adapter**；其中 `export_verified_tree` 按调用方指定的导出父目录物化只读导出树：

- `RunIntegrationError(ValueError)`
- `normalize_snapshot(snapshot) -> str`、`bare_snapshot(snapshot) -> str`
- `scope_from_status(status) -> str`
- `derive_snapshot_material(show, generation) -> dict`
- `verify_binding_matches_material(binding, material) -> None`
- `verify_export_tree(material, tree) -> None`
- `read_kernel_material(sandbox, snapshot, generation) -> dict`
- `verify_kernel_material(sandbox, material) -> dict`
- `export_verified_tree(sandbox, material, parent) -> Path`
- `descriptor_inputs(material, *, executor_identity, executor_version, executor_artifact_digest, adapter_revision, adapter_artifact_digest, config_path="opencode.json") -> dict`

`descriptor_inputs` 要求 material 的文件中包含 `config_path`，返回 `ExecutionDescriptorStore.register` 可直接使用的关键字参数：`config_ref={"kind":"local_file","source":config_path,"content_digest":files[config_path]["sha256"]}`、`executor={"identity","version","artifact_digest"}`、`adapter={"revision", "artifact_digest"}`、`model=None`、`provider=None`。executor 与 adapter 的版本/修订字符串都必须与实际制品摘要分开记录（R16/五项不变量：版本号或任意 revision 文本不能独立证明输入固定）。

模块仅依赖标准库、`molt.core.hash` 与 `molt.version_files.validate_paths`；不导入 `kernel_client`、`versioning` 或 `adapters`，不提供任何 dispatch/authorize/send 或 kernel 写入函数，也不新增 CLI。

### D5：Harness 安全模式与 skip 语义

真实 harness 验证仅做**无模型 pinned read**：

- 使用 `shutil.which("opencode")` 发现真实二进制；缺少 `MOLT_KERNEL_BIN` 或 `opencode` 时用明确 `pytest.skip` 说明原因，普通 CI 可跳过而不影响 kernel 层测试。
- 临时 HOME、`XDG_CONFIG_HOME`/`XDG_DATA_HOME`/`XDG_CACHE_HOME`/`XDG_STATE_HOME` 全部位于测试私有目录，`OPENCODE_DISABLE_AUTOUPDATE=true` 与 `OPENCODE_DISABLE_MODELS_FETCH=true` 显式设置；不修改真实 HOME/XDG。
- 通过现有公开入口 `molt project --config <config> opencode -- debug agents` 在 pinned tree 上运行；不调用 `run`，不发送模型请求，不接触外部网络服务。
- 真实 opencode 无法产生安全读取（如 `--version` 在该临时环境无法运行）时，只能使用带 `BLOCKED:` 原因的明确 `pytest.skip`；不得改用 fake transport、fake opencode 或伪造 stdout 冒充真实 harness 通过。**skip 不等于通过**，报告中必须列出 skip 原因。

### D6：测试矩阵、命令与证据

新增测试均为 integration 标记，真实 kernel 用例通过 `MOLT_KERNEL_BIN` 发现 `molt-kernel`，无该变量时按仓库既有 `_binary()` 语义 skip。测试使用私有临时目录；当 `TMPDIR` 嵌套过深导致 `sockaddr_un` 路径超过 Linux 108 字节限制时，测试回退到 `/tmp` 下带前缀的一次性私有目录并在退出时递归清理（不修改真实 HOME/XDG 或 kernel 用户状态）。

1. **`tests/test_run_integration.py::test_real_kernel_binding_descriptor_intent_closed_loop`**
   - 启动真实 kernel + 项目工作区，保存含 `opencode.json` 与 `.opencode/agents/demo.md` 的 Snapshot A，取 `state_id` 作为 scope，派生并核对 material 与 `content_digest` 重算一致；
   - `RunBindingStore.bind`、`SnapshotReferenceManager.lookup` 为 `referenced`、`ExecutionDescriptorStore.register`（`descriptor_inputs`，executor/adapter 为合成标识 + 真实摘要）且 `evaluate` 为 `available`；
   - `DispatchIntentStore.create_intent` → `handle` → `mark_send_started`，新 store `recover` 为 `unknown` / `possibly_sent` 且 `dispatch_request_id` 稳定，`evaluate_dispatch_ready.ready` 为 `False`；
   - 通过 `export_verified_tree`/`verify_export_tree` 校验导出树与 material 精确一致；
   - 保存 Snapshot B 并 rollback 到 A，确认 A 的 show/material 与导出树仍一致、B material 不同；
   - `record_terminal("completed")` 后新 store `recover` 为 `completed` 且保留原 `dispatch_request_id`，`verify_kernel_material` 仍通过；
   - 用内核 state 目录文件指纹确认 M4 读写与核验不修改 kernel snapshot 文件；确认 `run-state/` 仅按各 store 预期依次出现 `bindings.jsonl`、`descriptors.jsonl`、`intents.jsonl`、`dispatch-events.jsonl`。
2. **`tests/test_run_integration.py::test_integration_fail_closed_on_missing_or_tampered_snapshot`**
   - 拒绝 `latest`/`active`/`HEAD`/分支名/空串/非法 hex 等 snapshot；拒绝 generation `0`/非正整数、缺失或非法的 show/files、echo 快照（无 files）、畸形 entry、非法/不安全路径；
   - 篡改导出文件、增删文件、symlink（文件/目录/根）、FIFO 特殊文件、非目录根与 size 不匹配均被 `verify_export_tree` 拒绝；
   - 真实 kernel 上错误 snapshot 调 `VersionSandbox.show` 失败且 `read_kernel_material` 包装为 `RunIntegrationError`；错误 material/binding 被 `verify_kernel_material`/`verify_binding_matches_material` 拒绝；
   - 在 `create_intent` 前以错误 material 验证失败后不调用创建，确认 `intents.jsonl` 未产生，缺失 binding 的 `create_intent` 抛 `RunIntentNotReady` 且仍不写 sidecar。
3. **`tests/test_run_integration_harness.py::test_real_opencode_pinned_read_closes_m4_loop`**
   - 真实 kernel 保存 Snapshot A，派生 material；M4 bind → descriptor（executor=`opencode` 的版本与二进制 SHA-256，adapter revision 来自 `adapters/opencode/orchestrator._revision()`，`config_ref` 为 `opencode.json` 摘要）→ intent → `send_started`；
   - 在临时 HOME/XDG 下运行真实 `opencode debug agents`：断言退出码 0、stdout 包含合成 demo agent 且不含未保存编辑的 agent、stderr pin `snapshot` 等于 A、pin tree 与 material 文件摘要/size 一致；
   - `record_terminal("completed")` 后新 store `recover` 为 `completed` 并保留原 `dispatch_request_id`。

验收命令（在仓库根执行，日志与临时目录在仓库外）：

```bash
MOLT_KERNEL_BIN=/path/to/molt-kernel PATH="$HOME/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD \
  python -m pytest -q -rs tests/test_run_integration.py tests/test_run_integration_harness.py \
  tests/test_run_binding.py tests/test_run_reference.py tests/test_run_descriptor.py tests/test_run_intent.py
PYTHONDONTWRITEBYTECODE=1 ruff check molt/run_integration.py tests/test_run_integration.py tests/test_run_integration_harness.py
```

### D7：维护者裁决（2026-12-30）

维护者 FeiSaMa 接受 ADR-0037 的**有限验证结论**：

1. 接受 `molt/run_integration.py` 的纯只读桥接定位与函数/异常集合，暂不提供公开 CLI。
2. 接受 `scope` 原样取内核 `state_id`、`snapshot` 归一化与 `content_digest` 的 `molt.snapshot-content/1` 公式；接受 `generation` 仅由提交回执提供且 `verify_kernel_material` 不能独立证明 generation 的限制。
3. 接受真实 harness 的无模型 `opencode debug agents` 安全模式、临时 HOME/XDG 约束与“skip 不算通过”。
4. 本结论仅覆盖真实 Kernel + 真实 OpenCode 无模型 pinned read 的有限闭环验证；不声明 M4、Phase 2、真实派发、模型执行或 adapter 能力验证完成。Adapter 尚不支持的恢复能力保持不可用，不为实现全能力矩阵长期阻塞。
5. ADR-0037 升格为 Accepted（有限验证结论），上述边界与限制继续生效。

## 非声明与边界

- 不声明 M4、Phase 2 或第 6 项全部验收完成；不替代后续 M4 正式裁决、独立复核或路线图门槛。
- 不授权、不执行真实派发或模型推理，不产生外部副作用，不调用 adapter 发送路径；`dispatch_authorized`、`execution_authorized`、`execution_proof` 仍恒为 `False`。
- 不验证 adapter 能力（`query_by_request_id`、`idempotent_replay`、`confirm_not_dispatched`、`cancel`）；不改变 `evaluate_dispatch_ready.ready=False` 的保守语义。
- `content_digest` 由内核 `show` 返回的文件清单派生，能验证绑定/描述符/导出树与该清单一致，但不构成外部可信检查点或独立第三方复核；本地哈希链的整链重写、整文件删除与尾截断限制仍适用。
- `VersionSandbox.show` 不携带 generation；`verify_kernel_material` 只能用调用方提供的 generation 重新派生并核对 material 字段一致，无法仅凭 `show` 独立证明该 Snapshot 首次提交时的 generation。提交事实与 generation 仍以 kernel 提交回执及 kernel 日志证据为准。
- 不修改冻结模块、冻结 schema/kernel/protocol 或既有 Accepted ADR；不向 kernel 注入 Run 表、业务字段或校验逻辑。
- 不修改真实 HOME/XDG、真实 kernel 用户状态或正式服务；harness 用例在缺失真实二进制或环境无法安全运行时显式 skip，skip 不构成通过证据。
- 错误 owner 检查已实现，但常规非 root 测试不可构造。

## 被否决的备选方案

| 方案 | 未采用原因 |
| --- | --- |
| 用 fake transport / fake opencode 脚本冒充真实 harness 验证 | 不能验证真实 `opencode debug agents` 对 pinned tree 的读取；违反“不要伪造通过”的验证要求，应保留为单元测试而非闭环证据。 |
| 修改 kernel 增加 Run 校验、业务字段或 Run 表 | 违反 kernel 只管理不透明对象和事务的边界（ADR-0029/0033），需改冻结 schema/protocol。 |
| 用 fake show 数据或 mock kernel 代替真实 kernel 派生 material | 无法验证真实 `show`/`export_tree` 输出与 sidecar 闭环的一致性；真实 kernel 用例应在 `MOLT_KERNEL_BIN` 存在时运行，缺失时 skip 并说明。 |
| 对 `state_id` 再次哈希或把裸 hex 当 scope | 会破坏与 kernel state identity 的稳定对账语义；scope 必须就是 `sha256:<64hex>` 的 `state_id` 原样。 |
| 新增公开 CLI 子命令或改变现有 CLI 输出 | 超出“只做验证/桥接”的授权，且需独立合约与验收。 |
| 在真实 debug 命令失败时降级 skip 或接受非零退出码 | 会把真实回归或输入不一致伪装成环境阻塞；只有明确的前置/环境阻塞才允许带 `BLOCKED:` 原因 skip，其余必须失败。 |
