# ADR-0035：Execution Descriptor 最小切片（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-30） |
| 日期 | 2026-12-30 |
| 基线 | `03575f8`（分支 `work/m4-run-binding`；原提案基线 `c92c710`） |
| 关联 | [M4 Run–Snapshot 绑定最小切片](0033-m4-run-binding-minimal-slice.md)、[Snapshot 有效引用与生命周期保护](0034-snapshot-reference-lifecycle.md)、[Run 绑定语义](0029-run-snapshot-binding.md)、[M4 最小 Run Contract](../research/run-contract.md)（R16）、[契约测试向量](../research/run-contract-vectors.md)、[Execution Descriptor 运维说明](../operations/run-descriptors.md)、[Run binding 运维说明](../operations/run-binding.md)、[Snapshot 引用运维说明](../operations/run-references.md) |

## 背景

ADR-0033 已接受并冻结最小 Binding v1 语义（`molt.run-binding/1`），并明确要求后续 Execution Descriptor 必须使用独立 sidecar 或新的 format 版本，不得向 v1 记录追加字段或破坏 v1 读取兼容。[Run Contract](../research/run-contract.md) R16 要求 Run 绑定除固定 Snapshot 外，还须固定 `config_ref` 身份、执行端身份与版本、Adapter 修订标识等执行输入描述；声明输入缺失、可变或无法核验时须显式报告，在 `input_status` 中标为 `unavailable`，并注明原因及类别；首次派发须 fail closed。

实施顺序第 4 项即本切片。本 ADR 提议一个**独立 sidecar 的最小可验收 Execution Descriptor 记录与查询切片**：它只保存不透明引用与摘要、单向关联到已有 binding，并提供 `evaluate` 的声明输入可用性判定。本切片不实现 Dispatch Intent、派发、恢复状态机或 GC，也不声明 M4 或 Phase 2 完成。

## 拟议决定

### D1：独立 sidecar，不破坏 Binding v1

在 `<workspace>/run-state/descriptors.jsonl` 保存 Execution Descriptor 事实，format 为 `molt.run-descriptor/1`、`kind` 为 `descriptor`。它与 `bindings.jsonl` 同处 `run-state/`，但为独立文件与独立 hash 链；不修改 `molt/run_binding.py`、不向 `molt.run-binding/1` 记录追加任何字段，也不改变其读取语义。实现为 `molt/run_descriptor.py`，只用标准库与仓库内部哈希工具，不修改 kernel、schema 或 protocol。

Descriptor 不得在 binding 之前独立创建：`register` 必须先通过 `RunBindingStore(workspace, scope=scope)` 取得同一 `run_id` 的有效 binding，缺失或不匹配时拒绝写入且不创建 descriptor 侧文件。

### D2：字段、哈希链、权限与存储安全

每条记录包含：

`format`、`kind`、`scope`、`run_id`、`binding_record_digest`、`binding_seq`、`snapshot`、`generation`、`content_digest`、`config_ref`、`executor`、`adapter`、`model`、`provider`、`created_at`、`provenance`、`seq`、`prev`。

其中 `binding_record_digest` 为该 Run 唯一 binding 的 canonical 记录行（含 LF）的 `sha256:<64hex>` 摘要，`binding_seq` 为该绑定记录序号；`scope`、`run_id`、`snapshot`、`generation`、`content_digest`、`binding_seq`、`binding_record_digest` 必须与该 binding 记录一致。

存储沿用 Binding v1 的安全模式：sidecar 目录 `0700`、文件 `0600`，仅当前用户所有；每行 canonical JSON 加 LF；`seq` 从 1 连续，首条 `prev` 为 `null`，后续为前一行含 LF 的 SHA-256 十六进制摘要；上限 10,000 条、64 MiB 总大小、单行 64 KiB；拒绝 symlink、硬链接、错误 owner/perms/类型与路径替换。写入持有排他非阻塞 `flock`，读取持有共享非阻塞 `flock`，争用报告忙碌；写入追加后 `fsync` 文件与目录，失败回滚截断到追加前实际长度，保留并发写入者已有记录；读取校验完整链，损坏、截断、坏 JSON、序号/链断裂、重复 `run_id` 或字段/身份 shape 非法均 fail closed，不返回部分结果。

### D3：单向 binding → descriptor 关联及其局限

本切片只建立单向关联：descriptor 通过 `binding_record_digest` 与 `binding_seq` 指向一条具体不可变 binding 记录。读取 descriptor 时同时校验 descriptor 链，并核对每条 descriptor 与当前 binding 记录（binding 缺失或摘要/字段不一致按损坏/不一致 fail closed）。

Binding v1 已冻结且没有 `descriptor_digest` 或类似逆向指针，因此**本地无法检测**：descriptor 文件整体缺失、整链重写、尾部截断，或 binding 与 descriptor 属于同一 Run 但一方被完整替换为另一套自洽内容。哈希链只能发现格式错误、坏链、部分行、重复与跨文件不一致。`evaluate` 的可用性判定只表示当前已验证文件中声明输入固定且可核对，不是执行授权、不是执行发生证明，也不构成“历史上从未存在其他 descriptor”的证明。需要外部可信检查点才能检测截断或重写。

### D4：身份字段与固定性判定规则

身份字段允许表达缺失或可变，以便 `evaluate` 显式报告 `unavailable`；写入时校验类型、必填/可选键集合与摘要形状，非法 shape 抛 `RunDescriptorInvalid`。

- `config_ref`：`None` 或带 `kind` 的对象：
  - `local_file`：`source` 非空文本 + `content_digest` tagged 摘要。`source` 若为字面可变引用——按 `/`、`:`、`@`、`?`、`#`、`&`、`=` 分段出现 `latest`/`head` 词元（大小写不敏感），或以 `http://`/`https://`/`ftp://` 开头——则标 `unavailable` / `config` / `CONFIG_MUTABLE`（即使带 `content_digest`）；否则视为固定。
  - `git`：`repository`、`path` 非空文本，`commit` 为 7–64 位小写十六进制，可选 tagged `content_digest`，视为固定；`repository` 可为 URL（commit 固定内容）。
  - `external_service`：`service`、`resource`、`version_scope`、`version_id` 非空文本，可选 tagged `content_digest`，可选布尔 `version_binding_verified`。`version_id` 或 `version_scope` 命中同一字面可变引用规则（`latest`/`head` 词元或可变 URL 前缀）时标 `unavailable` / `config` / `CONFIG_MUTABLE`（即使带 `content_digest` 或 `version_binding_verified is True`）；否则仅在存在 tagged `content_digest` 时视为固定。`version_binding_verified` 只是调用方声明，不能替代独立核验或 `content_digest`，无论其为 true/false/缺失，无 `content_digest` 一律为 `unavailable` / `config` / `CONFIG_VERSION_BINDING_UNVERIFIED`。
  - `mutable`：`reference` 非空文本，始终 `unavailable`，category `config`，reason `CONFIG_MUTABLE`。
  - `unverifiable`：`note` 非空文本，始终 `unavailable`，category `config`，reason `CONFIG_UNVERIFIABLE`。
  - `config_ref=None`：`unavailable`，category `config`，reason `CONFIG_MISSING`；未知 `kind` 为非法 shape。
- `executor`：`None` 或 `{identity, version, artifact_digest}`（`identity`/`version` 非空文本，`artifact_digest` 可为 `null` 或 tagged，可选键缺省视为缺失）。`None` → `unavailable` / `executor` / `EXECUTOR_MISSING`；`artifact_digest` 缺失或 `null` → fail-closed `unavailable` / `executor` / `EXECUTOR_ARTIFACT_DIGEST_MISSING`（本地无法证明版本串唯一识别制品）。
- `adapter`：`None` 或 `{revision?, artifact_digest?}`（可选 `revision` 非空文本，可选 tagged `artifact_digest` 或 `null`；非法类型或额外键为非法 shape）。`None` → `ADAPTER_MISSING`；缺 `revision` → `ADAPTER_REVISION_MISSING`；有 `revision` 但 `artifact_digest` 缺失或 `null` → `ADAPTER_ARTIFACT_DIGEST_MISSING`；均 category `adapter`。仅 `revision` 不足以固定输入：只有 `revision` 与 tagged `artifact_digest` 同时存在才视为无 adapter issue（2026-12-30 架构审查澄清，对应五项不变量#3：版本字符串、可变路径或 `latest` 不能独立证明输入固定）。
- `model`：`None`（未纳入，不检查）或 `{identity, version, artifact_digest}`；提供时同 executor 规则，缺 `artifact_digest`/为 `null` → `unavailable` / `model` / `MODEL_ARTIFACT_DIGEST_MISSING`。
- `provider`：`None`（未纳入，不检查）或 `{identity, version, artifact_digest}`（`identity`/`version` 非空文本必需，`artifact_digest` 可选键，可为 `null` 或 tagged；缺 `identity`/`version` 为非法 shape）。提供时 `artifact_digest` 缺失或 `null` → fail-closed `unavailable` / `provider` / `PROVIDER_ARTIFACT_DIGEST_MISSING`（版本字符串不能独立证明输入固定）。

所有身份对象均精确校验键集合（允许的可选键可缺省，禁止额外键）。所有声明输入固定且无 issue 才返回 `input_status=available`；任一 issue 则 `unavailable` 并列出全部 issues，按 `config → executor → adapter → model → provider` 稳定排序。

### D5：API 与 fail-closed 三值判定

`ExecutionDescriptorStore(workspace, *, scope, provenance="local")` 提供：

- `register(run_id, *, config_ref=None, executor=None, adapter=None, model=None, provider=None) -> dict`：先校验 identity shape，再经 `RunBindingStore(workspace, scope=scope)` 取得 binding 并自动填充 `binding_record_digest`、`binding_seq`、`snapshot`、`generation`、`content_digest`。同 `run_id` 同载荷幂等返回原记录不追加；不同载荷抛 `RunDescriptorConflict` 且不覆盖；并发同 `run_id` 最多一条有效记录；binding 缺失抛 `RunDescriptorConflict`，binding 损坏抛 `RunDescriptorCorrupt`，锁忙复用 `RunBindingBusy`。
- `get(run_id) -> dict | None`、`list_descriptors() -> list[dict]`：同时校验 descriptor 链与 binding 关联；损坏或不一致抛 `RunDescriptorCorrupt`，锁忙抛 `RunBindingBusy`，不返回部分结果。
- `evaluate(run_id) -> dict`：返回 `{"run_id", "input_status", "issues", "descriptor", "execution_authorized": False, "dispatch_authorized": False, "execution_proof": False}`。`input_status`：
  - `available`：所有声明输入固定且可核对，issues 为 `[{"category": "input", "reason_code": "INPUT_AVAILABLE"}]`。
  - `unavailable`：descriptor 不存在（category `descriptor` / `DESCRIPTOR_NOT_FOUND`），或存在但有一个或多个身份输入 issue（列出全部 issues）。config 的 `CONFIG_MUTABLE` 覆盖 `kind=mutable` 以及 `local_file`/`external_service` 的字面可变引用检测。
  - `indeterminate`：存储损坏/不安全（`DESCRIPTORS_CORRUPT`）、binding 损坏（`BINDINGS_CORRUPT`）、binding-descriptor 不一致/缺失（`BINDING_MISMATCH`）或锁忙（`STORE_BUSY`），category 为 `store`，descriptor 为 `None`。
  - `evaluate` 严格只读，不创建 `run-state/`；永远不授权执行或派发，`execution_authorized`、`dispatch_authorized`、`execution_proof` 恒为 `False`。

异常层级：`RunDescriptorError(RunBindingError)`，细分为 `RunDescriptorInvalid`、`RunDescriptorConflict`、`RunDescriptorCorrupt`、`RunDescriptorLimit`；锁忙复用 `RunBindingBusy`。读取/查询不创建目录、不修改文件。

### D6：不校验真实 kernel/外部服务，不做派发/Intent/恢复/GC

本切片只校验本地记录格式、hash 链、跨文件一致性与声明身份的固定性规则；固定性判定按 shape 与字面可变引用检测进行，已能识别 `local_file` `source` 及 `external_service` `version_id`/`version_scope` 中字面 `latest`/`head` 词元与 `http(s)/ftp` URL，但仍不校验真实内容或外部服务，也不能识别其它被误声明为固定 shape 的可变引用，这需要第 6 项的外部核验。它不查询 kernel、versioning、CAS、外部配置服务或执行端，不校验 Snapshot 是否存在/已提交，不验证 `content_digest` 真实性，也不验证 `version_binding_verified` 的独立来源（该值只是调用方声明）。真实 Kernel/Harness 校验留待实施顺序第 6 项。

本切片不实现或定义 Dispatch Intent、派发、Runtime、Run 生命周期状态、未知结果恢复、Session、引用释放、tombstone、删除或 GC，也不提供 release/delete/gc API。

## 非声明与边界

- 不声明 M4 或 Phase 2 完成，不替代后续 M4 正式裁决、验收或路线图门槛。
- 不声明 Execution Descriptor 的不可变性已获独立复核，也不把 `available`、链校验通过或任何记录当作执行授权、派发授权或执行事实证明。
- 不修改 `molt/run_binding.py`、`molt/run_reference.py`、Binding v1 记录格式、冻结 schema、kernel 或 protocol；不向 kernel 注入业务字段或 Run 表。
- 不实现 Dispatch Intent、派发、恢复状态机、Run 终态、引用释放、tombstone、删除或 GC。
- 不校验真实 kernel/versioning/CAS 或外部服务，不验证声明摘要的内容真实性；`version_binding_verified` 与 `provenance` 均为调用方声明。
- 本地哈希链不声称 tamper-proof；整文件缺失、整链重写、尾截断与成对替换不可本地检测。
- 不实现跨 workspace 共享 scope、多 scope 混合文件或迁移；错误 owner 检查已实现但常规非 root 测试不可构造。

## 维护者裁决（2026-12-30）

维护者 FeiSaMa 明确“接受”ADR-0035，裁决如下：

1. 接受 D1–D6，冻结 Execution Descriptor 最小语义；接受独立 sidecar `run-state/descriptors.jsonl`（`molt.run-descriptor/1`）与 binding 单向关联方案（D1、D3），不改 Binding v1 增加逆向字段。
2. 接受 `evaluate` 的三值 `input_status`、reason/category 命名与固定顺序（D4、D5），包括 `available` 使用 issue `{"category": "input", "reason_code": "INPUT_AVAILABLE"}`，以及 `indeterminate` 使用 category `store`。
3. 接受 `adapter` 允许缺 `revision`、`executor`/`model`/`provider` 允许缺 `artifact_digest` 表达缺失并在 `evaluate` 标 `unavailable`，而不是在 `register` 时直接拒绝该 shape。
4. 接受本切片不校验真实 kernel/外部服务、不验证 `version_binding_verified` 独立来源，并留待第 6 项（D6）。
5. ADR-0035 升格为 Accepted，冻结该最小 Descriptor 语义；Dispatch Intent、恢复状态机与 GC 另立独立 ADR。
6. 同时明确五项不变量（原文）：
   - 身份关联：Descriptor 必须关联唯一且有效的 Binding
   - 不可变性：同一 Run 不允许静默替换已登记的 Descriptor
   - 内容身份：版本字符串、可变路径或 `latest` 不能独立证明输入固定
   - 缺失语义：缺失或无法核验的必要输入明确标为 `unavailable`
   - 派发边界：输入不可用时不得进入真实 Dispatch

## 被否决的备选方案

| 方案 | 未采用原因 |
| --- | --- |
| 修改 Binding v1 记录或在 `bindings.jsonl` 追加 descriptor 字段/逆向指针 | 违反 ADR-0033 冻结约束与 v1 读取兼容要求，需改冻结 schema/协议语义。 |
| 只在 binding 中保存一个 descriptor 摘要，不保存独立 descriptor 记录 | 无法承载 `config_ref`/执行端/Adapter/模型身份细节，也无法支持后续独立复核与 `evaluate`。 |
| 在 kernel 中新增 Run Descriptor 表或业务字段 | 违反 kernel 只管理不透明对象和事务的边界（ADR-0029、ADR-0033），且需改冻结 schema。 |
| 允许 descriptor 在 binding 之前独立创建 | 违反 R11 持久化顺序与 R9 唯一绑定语义，无法保证 descriptor 指向唯一不可变 binding。 |
| 在 `register` 时直接拒绝缺失/可变 identity shape，而不落库供 `evaluate` 报告 | 无法表达 R16 要求的 `input_status=unavailable` 及原因类别，也会阻止记录历史声明输入。 |
| 把 `evaluate` 的 `available` 当作执行/派发授权或执行证明 | 超出本地声明记录范围，违反 R12/R16 与独立复核要求。 |
| 用本切片同时引入 Dispatch Intent、派发、恢复状态机或 GC | 超出当前最小切片授权与可验收范围，应另行裁决。 |
