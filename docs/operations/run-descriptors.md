# Execution Descriptor sidecar（run-descriptor）

`molt/run_descriptor.py` 是 M4 Execution Descriptor 的**独立应用层 sidecar**，把每个已绑定 Run 的执行输入描述保存在 `<workspace>/run-state/descriptors.jsonl`。它只保存不透明引用与摘要，为 `evaluate` 提供声明输入可用性判定；它不修改 `bindings.jsonl`、`molt/run_binding.py`、冻结 schema、kernel 或 protocol，也不实现 Dispatch Intent、派发、恢复状态机或 GC。

状态：Accepted 最小切片，见 [ADR-0035](../decisions/0035-execution-descriptor.md)（维护者 FeiSaMa，2026-12-30）。它不声明 M4 或 Phase 2 完成，不授权执行或派发。

## 存储与文件安全

- 文件位置：`<workspace>/run-state/descriptors.jsonl`；与 binding 共享 `run-state/` 目录，但为独立文件与独立 hash 链。
- 权限：`run-state/` 目录 `0700`、`descriptors.jsonl` 文件 `0600`，仅当前用户所有，文件单链接。symlink、硬链接、错误 owner/perms/类型与路径替换均拒绝（`RunDescriptorCorrupt`）。
- 编码：每行 canonical JSON（键排序、UTF-8、无多余空格）加 LF。
- 链：`seq` 从 1 连续；首条 `prev` 为 `null`，后续 `prev` 为前一行含 LF 的 SHA-256 十六进制摘要。
- 上限：10,000 条、64 MiB 总大小、单行 64 KiB。
- 锁与写入：写入持有排他非阻塞 `flock`，读取持有共享非阻塞 `flock`；争用抛 `RunBindingBusy`。写入先读取并校验现有完整链再追加，随后 `fsync` 文件与 sidecar 目录，并从同一 fd 读回完整内容核对等于追加前字节加新行；短写、同步失败或读回不一致均截断回滚到追加前实际长度（读回不一致抛 `RunDescriptorCorrupt`），保留并发写入者已有记录；新建文件失败时保留空 `0600` 文件，不删除名字。跨文件 `BINDING_MISMATCH` 读取最多完整重读 3 次以容忍并发提交，仍不一致才 fail closed。
- 只读查询：`get`、`list_descriptors`、`evaluate` 严格只读，不创建 `run-state/` 与 `descriptors.jsonl`，不写文件。

## 记录字段

| 字段 | 值 |
| --- | --- |
| `format` | 恒为 `molt.run-descriptor/1`。 |
| `kind` | 恒为 `descriptor`。 |
| `scope` | `sha256:<64hex>`，必须与 binding 的 `scope` 一致。 |
| `run_id` | 同 Binding v1 的 Run 标识规则（非空、≤200 字符、无控制字符、无首尾空白）。唯一。 |
| `binding_record_digest` | 该 Run 唯一 binding 的 canonical 记录行（含 LF）的 `sha256:<64hex>` 摘要；由 `register` 自动填充。 |
| `binding_seq` | 该 binding 记录的 `seq`（正整数）；由 `register` 自动填充。 |
| `snapshot` | 与 binding 一致的确定性 Snapshot 摘要。 |
| `generation` | 与 binding 一致的正整数 generation。 |
| `content_digest` | 与 binding 一致的输入内容摘要。 |
| `config_ref` | 见下节 shape；`null` 或对象。 |
| `executor` | 见下节 shape；`null` 或对象。 |
| `adapter` | 见下节 shape；`null` 或对象。 |
| `model` | 见下节 shape；`null` 或对象。 |
| `provider` | 见下节 shape；`null` 或对象。 |
| `created_at` | UTC ISO 8601 时间戳。 |
| `provenance` | 非空文本（≤400 字符，无控制字符）。 |
| `seq` | 从 1 连续的记录序号。 |
| `prev` | 首条为 `null`，后续为前一行含 LF 的 SHA-256 十六进制摘要。 |

读取时校验 descriptor 完整链，并逐条核对 descriptor 与当前 binding 记录：binding 缺失或 `scope`/`binding_record_digest`/`binding_seq`/`snapshot`/`generation`/`content_digest` 任一不一致均 fail closed（查询抛 `RunDescriptorCorrupt`，`evaluate` 返回 `indeterminate` / `BINDING_MISMATCH`）。

## 身份字段 shape

所有对象精确校验键集合（允许的可选键可缺省，禁止额外键）；非法类型/键/摘要抛 `RunDescriptorInvalid`。非空文本指非空白、有效 UTF-8、无控制字符、≤4096 字符。tagged 摘要指 `sha256:<64 位小写 hex>`。允许表达缺失/可变，供 `evaluate` 标 `unavailable`。

### `config_ref`

| `kind` | 必需键 | 可选键 | 固定性 |
| --- | --- | --- | --- |
| `local_file` | `source`（文本）、`content_digest`（tagged） | — | 固定；但 `source` 为字面 `latest`/`head` 词元（大小写不敏感，按 `/ : @ ? # & =` 分段）或以 `http://`/`https://`/`ftp://` 开头时 → `unavailable` / `config` / `CONFIG_MUTABLE`（即使带 `content_digest`）。 |
| `git` | `repository`（文本）、`commit`（7–64 位小写 hex）、`path`（文本） | `content_digest`（tagged） | 固定；`repository` 可为 URL，`commit` 固定内容。 |
| `external_service` | `service`、`resource`、`version_scope`、`version_id`（均文本） | `content_digest`（tagged）、`version_binding_verified`（布尔） | `version_id` 或 `version_scope` 命中字面 `latest`/`head` 词元或 `http(s)/ftp` URL → `unavailable` / `config` / `CONFIG_MUTABLE`（即使有 `content_digest` 或 `version_binding_verified is True`）；否则仅在存在 `content_digest` 时视为固定；`version_binding_verified` 只是调用方声明，不能替代 `content_digest` 或独立核验，无论其 true/false/缺失，无 `content_digest` 一律 `unavailable` / `config` / `CONFIG_VERSION_BINDING_UNVERIFIED`。 |
| `mutable` | `reference`（文本） | — | 始终 `unavailable` / `config` / `CONFIG_MUTABLE`。 |
| `unverifiable` | `note`（文本） | — | 始终 `unavailable` / `config` / `CONFIG_UNVERIFIABLE`。 |

`config_ref=None` → `unavailable` / `config` / `CONFIG_MISSING`。未知 `kind` → `RunDescriptorInvalid`。

可变引用检测为字面规则：对相应文本按 `/`、`:`、`@`、`?`、`#`、`&`、`=` 分段，任一分段为 `latest` 或 `head`（大小写不敏感）即视为可变；以 `http://`、`https://`、`ftp://` 开头同样视为可变。命中即标 `CONFIG_MUTABLE`，即使已提供 `content_digest`。

### `executor` / `adapter` / `model` / `provider`

- `executor`：`None` 或 `{identity, version, artifact_digest?}`（`identity`/`version` 文本，`artifact_digest` 可为 `null` 或 tagged）。`None` → `unavailable` / `executor` / `EXECUTOR_MISSING`；`artifact_digest` 缺失或 `null` → fail-closed `unavailable` / `executor` / `EXECUTOR_ARTIFACT_DIGEST_MISSING`。
- `adapter`：`None` 或可含 `revision`（文本）、`artifact_digest`（tagged 或 `null`）的对象；允许 `{}` 表达缺 `revision`，允许有 `revision` 但缺 `artifact_digest`。仅 `revision` 文本不能独立证明输入固定，必须同时有 tagged `artifact_digest` 才视为固定。`None` → `unavailable` / `adapter` / `ADAPTER_MISSING`；缺 `revision` → `ADAPTER_REVISION_MISSING`；有 `revision` 但 `artifact_digest` 缺失或 `null` → `ADAPTER_ARTIFACT_DIGEST_MISSING`。
- `model`：`None`（未纳入，不检查）或 `{identity, version, artifact_digest?}`；提供时同 executor 规则，`artifact_digest` 缺失或 `null` → `unavailable` / `model` / `MODEL_ARTIFACT_DIGEST_MISSING`。
- `provider`：`None`（未纳入，不检查）或 `{identity, version, artifact_digest?}`（`identity`/`version` 文本且必需，缺失字段为非法 shape；`artifact_digest` 可为 `null` 或 tagged）。提供时 `artifact_digest` 缺失或 `null` → fail-closed `unavailable` / `provider` / `PROVIDER_ARTIFACT_DIGEST_MISSING`（版本字符串不能独立证明输入固定）。

## API 与错误

```python
from molt.run_descriptor import ExecutionDescriptorStore

store = ExecutionDescriptorStore(workspace, scope="sha256:...", provenance="local")

record = store.register(
    "run-1",
    config_ref={"kind": "local_file", "source": "configs/agent.yaml",
                "content_digest": "sha256:..."},
    executor={"identity": "harness-a", "version": "1.0.0",
              "artifact_digest": "sha256:..."},
    adapter={"revision": "adapter-rev-1", "artifact_digest": "sha256:..."},
    model=None,
    provider=None,
)
existing = store.get("run-1")              # dict 或 None
records = store.list_descriptors()         # 追加顺序列表
result = store.evaluate("run-1")           # 声明输入可用性
```

- 构造：`workspace` 必须是绝对路径，`scope` 必须是 `sha256:<64hex>`，`provenance` 非空文本；非法抛 `RunDescriptorInvalid`。
- `register`：先校验参数与 identity shape；随后必须经 `RunBindingStore(workspace, scope=scope)` 取得同一 `run_id` 的有效 binding，缺失抛 `RunDescriptorConflict`（不创建 `run-state/` 或 `descriptors.jsonl`），binding 损坏抛 `RunDescriptorCorrupt`，锁忙抛 `RunBindingBusy`。自动填充 `binding_record_digest`、`binding_seq`、`snapshot`、`generation`、`content_digest`。同 `run_id` 同载荷幂等返回原记录，不追加不改写；不同载荷抛 `RunDescriptorConflict` 且不覆盖；并发同 `run_id` 最多一条有效记录，竞争方可抛 `RunBindingBusy` 或观察到既有记录。
- `get` / `list_descriptors`：校验完整 descriptor 链与每条记录和当前 binding 的一致性；损坏/不一致抛 `RunDescriptorCorrupt`，锁忙抛 `RunBindingBusy`，不返回部分结果。缺失 descriptor 返回 `None` / `[]`（binding 存在但尚未 register 是合法状态）。
- `evaluate`：严格只读，见下表；非法 `run_id` 抛 `RunDescriptorInvalid`。

| 异常 | 含义 |
| --- | --- |
| `RunDescriptorError` | 公共基类，继承 `RunBindingError`。 |
| `RunDescriptorInvalid` | 非法参数、workspace/scope/provenance 或 identity shape。 |
| `RunDescriptorConflict` | 同 `run_id` 异载荷，或缺少有效 binding（binding 缺失/目标 binding 未建立）。原记录保留。 |
| `RunDescriptorCorrupt` | 不安全/损坏/截断/链断裂/重复 `run_id`/字段 shape 非法，或 binding 缺失/损坏/与 descriptor 不一致。 |
| `RunDescriptorLimit` | 记录数、单行或总字节上限将超限。 |
| `RunBindingBusy` | `descriptors.jsonl` 或 `bindings.jsonl` 的非阻塞锁被其他读写者持有（复用 Binding v1 异常）。 |

## `evaluate` 状态、category 与 reason_code

`evaluate(run_id)` 返回：

```python
{
    "run_id": run_id,
    "input_status": "available" | "unavailable" | "indeterminate",
    "issues": [{"category": ..., "reason_code": ...}, ...],
    "descriptor": record_or_None,
    "execution_authorized": False,
    "dispatch_authorized": False,
    "execution_proof": False,
}
```

| 条件 | `input_status` | issue `category` / `reason_code` | `descriptor` |
| --- | --- | --- | --- |
| 所有声明输入固定且可核对 | `available` | `input` / `INPUT_AVAILABLE` | record |
| descriptor 不存在（含 binding 存在但尚未 register） | `unavailable` | `descriptor` / `DESCRIPTOR_NOT_FOUND` | `None` |
| 存储损坏/不安全、字段或链非法 | `indeterminate` | `store` / `DESCRIPTORS_CORRUPT` | `None` |
| binding 存储损坏/不安全 | `indeterminate` | `store` / `BINDINGS_CORRUPT` | `None` |
| descriptor 与当前 binding 缺失/摘要或字段不一致 | `indeterminate` | `store` / `BINDING_MISMATCH` | `None` |
| `descriptors.jsonl` 或 `bindings.jsonl` 锁忙 | `indeterminate` | `store` / `STORE_BUSY` | `None` |
| `config_ref=None` | `unavailable` | `config` / `CONFIG_MISSING` | record |
| `config_ref.kind=mutable` | `unavailable` | `config` / `CONFIG_MUTABLE` | record |
| `local_file.source` 或 `external_service.version_id`/`version_scope` 为字面 `latest`/`head` 词元或 `http(s)/ftp` URL | `unavailable` | `config` / `CONFIG_MUTABLE` | record |
| `config_ref.kind=unverifiable` | `unavailable` | `config` / `CONFIG_UNVERIFIABLE` | record |
| `external_service` 无 `content_digest`（无论 `version_binding_verified` 为 true/false/缺失，且未命中可变引用） | `unavailable` | `config` / `CONFIG_VERSION_BINDING_UNVERIFIED` | record |
| `executor=None` | `unavailable` | `executor` / `EXECUTOR_MISSING` | record |
| `executor.artifact_digest` 缺失或 `null` | `unavailable` | `executor` / `EXECUTOR_ARTIFACT_DIGEST_MISSING` | record |
| `adapter=None` | `unavailable` | `adapter` / `ADAPTER_MISSING` | record |
| `adapter` 缺 `revision` | `unavailable` | `adapter` / `ADAPTER_REVISION_MISSING` | record |
| `adapter` 有 `revision` 但 `artifact_digest` 缺失或 `null` | `unavailable` | `adapter` / `ADAPTER_ARTIFACT_DIGEST_MISSING` | record |
| `model.artifact_digest` 缺失或 `null` | `unavailable` | `model` / `MODEL_ARTIFACT_DIGEST_MISSING` | record |
| `provider.artifact_digest` 缺失或 `null` | `unavailable` | `provider` / `PROVIDER_ARTIFACT_DIGEST_MISSING` | record |

多个输入 issue 时返回全部 issues，顺序固定为 `config → executor → adapter → model → provider`。`execution_authorized`、`dispatch_authorized`、`execution_proof` 在任何状态下恒为 `False`；`available` 只表示“本地记录中声明的输入固定且形状可核对”，不是执行/派发授权，也不是执行事实或独立复核证明。

## 与 binding / reference 的关系

- 每个 descriptor 必须对应一条已存在的 `molt.run-binding/1` 记录，通过 `binding_record_digest`（binding canonical 行含 LF 的 SHA-256）与 `binding_seq` 单向绑定；绑定 v1 没有逆向指针。
- 本模块不写 `bindings.jsonl`，不改变 [Run binding](run-binding.md) 的 `bind`/`verify` 语义；也不改变 [Snapshot 引用保护](run-references.md) 的只读投影。删除 binding 或修改 binding 会使已有 descriptor 查询 fail closed（`BINDING_MISMATCH`），但本切片不自动迁移或重绑。
- Snapshot 引用保护只需 `bindings.jsonl`；descriptor 的存在不会新增或改变 Snapshot 有效引用，也不参与 release/GC。
- Dispatch Intent 创建要求 descriptor 存在、与 binding 一致且 `evaluate(run_id).input_status == available`，并通过 `descriptor_record_digest`/`descriptor_seq` 单向关联该 descriptor；本模块不写 `descriptors.jsonl`，不改变 `register`/`evaluate` 语义。见 [Dispatch Intent 与恢复状态机](run-intents.md) 与 [ADR-0036](../decisions/0036-dispatch-intent-recovery.md)（Accepted，2026-12-30）。
- 真实 Kernel 输入派生、导出树核验与 Harness pinned read 的只读桥接（含 `descriptor_inputs` 生成 `register` 参数）见 [Run 集成验证](run-integration.md) 与 [ADR-0037](../decisions/0037-real-closure-verification.md)（Accepted，有限验证结论，2026-12-30）。

## 只读、缺失与损坏限制

- `get`/`list_descriptors`/`evaluate` 不创建 `run-state/` 或 `descriptors.jsonl`；空 workspace 上调用返回空/未找到，不产生文件。
- 整文件删除、整链重写、尾截断以及 binding/descriptor 成对替换在本地**不可检测**；哈希链只检查所提供文件的内部链接与跨文件摘要。需要外部可信检查点才能发现截断/重写。
- descriptor 文件缺失而 binding 存在时按“尚未登记 descriptor”处理（`get=None`、`evaluate` 为 `DESCRIPTOR_NOT_FOUND`）；descriptor 文件存在但对应 binding 缺失/被改写时 fail closed（`BINDING_MISMATCH`）。
- 不校验真实 kernel/versioning/CAS/外部配置服务，不验证 `content_digest` 内容真实性；`version_binding_verified` 与 `provenance` 只是调用方声明，`version_binding_verified` 不能替代独立核验或 `content_digest` 单独放行 `available`。真实 Kernel/Harness 校验留待实施顺序第 6 项。
- 固定性判定按 shape 与字面可变引用检测进行；已识别 `local_file.source` 及 `external_service.version_id`/`version_scope` 中的字面 `latest`/`head` 词元与可变 URL，但仍不校验真实内容/外部服务，也不能识别其它被误声明为固定 shape 的可变引用，需第 6 项的真实 Kernel/Harness 或独立材料核验。
- 错误 owner 检查已实现，但常规非 root 测试无法构造。

## 非声明

- 不声明 M4 或 Phase 2 完成；不实现 Dispatch Intent、派发、恢复状态机、Run 终态、Event History、Session/Runtime、引用释放、tombstone 或 GC。
- 不修改 `molt/run_binding.py`、`molt/run_reference.py`、Binding v1 记录格式、冻结 schema、kernel 或 protocol。
- 不把 `available`、链校验通过或任一记录当作执行授权、派发授权、执行证明或 tamper-proof 证据。
