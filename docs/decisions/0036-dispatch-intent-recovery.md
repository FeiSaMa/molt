# ADR-0036：Dispatch Intent 与恢复状态机最小切片（Proposed，待维护者评审）

| 项 | 值 |
|---|---|
| 状态 | Proposed（待维护者评审） |
| 日期 | 2026-12-30 |
| 基线 | `1d08421`（分支 `work/m4-run-binding`） |
| 关联 | [M4 Run–Snapshot 绑定最小切片](0033-m4-run-binding-minimal-slice.md)、[Snapshot 有效引用与生命周期保护](0034-snapshot-reference-lifecycle.md)、[Execution Descriptor](0035-execution-descriptor.md)、[Run 绑定语义](0029-run-snapshot-binding.md)、[M4 最小 Run Contract](../research/run-contract.md)（R5/R11、身份模型、生命周期、状态维度、未知结果与恢复、持久化边界）、[契约测试向量](../research/run-contract-vectors.md)（V-CRASH、V-COV）、[Dispatch Intent 运维说明](../operations/run-intents.md)、[Run binding 运维说明](../operations/run-binding.md)、[Snapshot 引用运维说明](../operations/run-references.md)、[Execution Descriptor 运维说明](../operations/run-descriptors.md) |

## 背景

ADR-0033 冻结了最小 Binding v1 语义（`molt.run-binding/1`），ADR-0034 冻结了只读 Snapshot 引用投影，ADR-0035 冻结了独立 Execution Descriptor sidecar（`molt.run-descriptor/1`）及其五项不变量（身份关联、不可变性、内容身份、缺失语义、派发边界）。[Run Contract](../research/run-contract.md) R11 要求按 Run Binding（含 Snapshot 引用）→ Execution Descriptor → Dispatch Intent → 向执行端发出的顺序持久确认；R5 要求结果未知或启动失败不得静默创建第二次绑定或换新身份，必须按原标识查询或恢复；身份模型要求 `dispatch_request_id` 为每个 Run 稳定且 Run 终结后不得分配新身份。

实施顺序第 5 项即本切片。本 ADR 提议一个**不发送任何真实请求、不接入外部 adapter 的最小本地切片**：两个独立 sidecar 记录 Dispatch Intent 与最小派发/终态事件，提供确定性请求身份、进程内发送句柄、只读dispatch 就绪评估与保守恢复视图。本提议不声明 M4 或 Phase 2 完成，不授权真实派发。

## 拟议决定

### D1：双独立 sidecar、字段、链与文件安全

在 `<workspace>/run-state/` 下新增两个独立文件，各自独立 canonical JSON + LF 哈希链，不修改 `bindings.jsonl`、`descriptors.jsonl`、`molt/run_binding.py`、`molt/run_reference.py`、`molt/run_descriptor.py`、冻结 schema、kernel 或 protocol：

1. `intents.jsonl`：`format="molt.dispatch-intent/1"`、`kind="dispatch_intent"`。字段固定为 `format, kind, scope, run_id, binding_record_digest, binding_seq, descriptor_record_digest, descriptor_seq, snapshot, generation, content_digest, dispatch_request_id, created_at, provenance, seq, prev`。
   - `binding_record_digest` 与 `descriptor_record_digest` 分别为对应 canonical 记录行含 LF 的 `sha256:<64hex>` 摘要。
   - 每条 intent 必须与当前有效 binding 及 descriptor 在 `scope`、`run_id`、`binding_seq`/`descriptor_seq`、`snapshot`、`generation`、`content_digest` 及摘要上全部一致。
2. `dispatch-events.jsonl`：`format="molt.dispatch-event/1"`、`kind="dispatch_event"`。字段固定为 `format, kind, scope, run_id, dispatch_request_id, intent_record_digest, event, terminal_status, created_at, provenance, seq, prev`。
   - `event` 仅取 `send_started` 或 `terminal_recorded`。
   - `terminal_status` 仅取 `completed`/`failed`/`cancelled` 或 `null`；`send_started` 必须为 `null`，`terminal_recorded` 必须非 `null`。

存储沿用 Binding/Descriptor 的安全模式：`run-state/` 目录 `0700`、文件 `0600`、当前用户所有、单链接；拒绝 symlink、硬链接、错误 owner/权限/类型与路径替换。两条链各自 `seq` 从 1 连续，首条 `prev=null`，后续 `prev` 为前一行含 LF 的 SHA-256 十六进制；共同上限 10,000 条、64 MiB 总大小、单行 64 KiB。写入持有排他非阻塞 `flock`，读取持有共享非阻塞 `flock`，争用抛 `RunBindingBusy`；追加后 `fsync` 文件与目录；失败截断回滚到追加前实际长度，保留并发写入者已有记录（新建失败保留空 `0600` 文件）。读取校验完整链、权限、字段 shape、顺序、唯一性与跨文件关联；损坏、锁忙 fail closed，不返回部分结果。查询、就绪评估与恢复严格只读，不创建 `run-state/` 或任何文件。

### D2：确定性 `dispatch_request_id` 与单向关联

`dispatch_request_id` 由 `(scope, run_id)` 确定性派生：

```text
"dreq-" + sha256_hex(canonical_json({"domain": "molt.dispatch-request-id/1", "scope": scope, "run_id": run_id}))
```

调用方不可指定、不可覆盖、不可重新分配。读取时重算并核对每条 intent/event 的请求身份；同一 `dispatch_request_id` 归属不同 run、或 intent 链重复 `run_id`/请求身份均判损坏。同一 run 重复创建且载荷一致幂等返回原记录（`handle=None`），不一致或已有合法终态则冲突。终态后禁止分配新身份或新 intent。

关联为单向：intent 指向 binding 与 descriptor 的 canonical 行摘要与序号；event 指向已存在 intent 的 `intent_record_digest` 与 `dispatch_request_id`。读取顺序固定为 binding → descriptor → intents → events；任何缺失、不匹配或损坏 fail closed。

### D3：最小状态机与崩溃窗口

每个 run 的事件序列满足：

- 至多一次 `send_started`；
- 至多一次 `terminal_recorded`；
- `completed` 之前必须有 `send_started`；
- `failed`/`cancelled` 可在 `send_started` 之前；
- 终态之后禁止任何新事件；
- 同 run 事件 `run_id`/`dispatch_request_id`/`intent_record_digest` 必须一致且匹配 intent。

崩溃窗口与恢复行为：

| 窗口 | 已持久事实 | 恢复视图 |
| --- | --- | --- |
| Intent 创建前中断 | 无 intent（已有 binding/descriptor 一致） | `run_status=unknown`、`dispatch_status=unknown`，附 `dispatch/DISPATCH_STATUS_UNVERIFIED`，输入状态独立取 descriptor `evaluate` 结果；无 intent 不证明未发出，不报告 `bound`/`not_sent` |
| Intent 已持久化、`send_started` 前中断 | intent 存在、无事件 | `run_status=unknown`、`dispatch_status=possibly_sent`，保留原 `dispatch_request_id`，禁止再次发送 |
| `send_started` 已持久化、终态未持久化 | intent + `send_started` | `run_status=unknown`、`dispatch_status=possibly_sent`，保留原身份；不臆造 `running` |
| 终态判定作出但未持久化 | 无终态事件（进程退出） | 只能看到上述 intent/可能已发出状态，`run_status=unknown`，禁止派发/重放 |
| 终态已持久化 | `terminal_recorded` | `run_status=completed|failed|cancelled`、`dispatch_status=possibly_sent`，保留原身份；输入不可用或 binding/descriptor 后续损坏不改变已持久终态（`input_status` 单独报告） |

本切片按“已持久 intent 即保守视为可能已发出”处理，**不**把缺少 `send_started` 或缺少 intent 单独当作未发出的证明；由于整文件删除、整链重写或尾截断在本地不可检测，无 intent 时 `recover` 报告 `run_status=unknown`、`dispatch_status=unknown`（附 `DISPATCH_STATUS_UNVERIFIED`），不报告 `bound`/`not_sent`，`input_status` 仍独立报告 descriptor evaluate 结果；有 intent 无终态报告 `possibly_sent`，有终态保留终态。精确区分 `not_sent`/`possibly_sent` 需第 6 项的适用且已验证能力（如 `confirm_not_dispatched`、`query_by_request_id`）及受控证据。

### D4：API、fail-closed 与 handle 语义

实现为 `molt/run_intent.py` 的 `DispatchIntentStore(workspace, *, scope, provenance="local")`：

- `create_intent(run_id) -> IntentCreation(record, handle, created)`：先只读验证 binding/descriptor 存在且一致、`SnapshotReferenceManager` 引用投影为 `referenced` 且包含该 run、descriptor `evaluate(run_id).input_status == available`；任一不满足抛 `RunIntentNotReady` 且不创建/追加 sidecar。成功新创建返回不可序列化的进程内 `IntentHandle`；重复同内容返回既有记录、`handle=None`、`created=False`；同 run 已有 intent 但与当前 binding/descriptor 不一致或损坏按 fail closed 抛 `RunIntentCorrupt`，已有终态等状态冲突抛 `RunIntentConflict`。并发同 run 最多一条 intent，竞争者可得 `RunBindingBusy` 或既有记录。
- `get_intent(run_id)`、`list_intents()`：完整链与跨文件关联校验；损坏/不匹配抛 `RunIntentCorrupt`，锁忙抛 `RunBindingBusy`，不返回部分。
- `mark_send_started(handle)`：仅接受本 store 实例新创建且未消耗的句柄；issuance 时保存不可变 `(run_id, record_digest)` 映射，`_validate_handle` 核对句柄字段与签发值完全一致，字段被篡改（例如指向另一 run 的已存在 intent）同样抛 `RunIntentInvalid`；伪造、`None`、旧 store、重复使用抛 `RunIntentInvalid`（重复使用固定为拒绝，不幂等返回）。追加前重新验证 binding/descriptor/引用/`input_status=available` 及与原 intent 的一致性；不满足拒绝且不写事件。已有终态或已有 `send_started` 抛 `RunIntentConflict`。成功追加 `send_started` 后消耗句柄并清理映射。
- `record_terminal(run_id, status)`：`status ∈ {completed, failed, cancelled}`；必须已有 intent；`completed` 需已有 `send_started`；`failed`/`cancelled` 可在发送前；同状态重复幂等返回原事件，不同状态冲突；终态不重新要求输入可用。
- `evaluate_dispatch_ready(run_id)`：只读；返回 `ready` 与 `intent_creation_ready` 双字段。`ready` 在本切片**始终为 `False`**（真实派发尚未授权、无 adapter 能力，`reasons` 始终含 `dispatch/DISPATCH_NOT_AUTHORIZED`）；`intent_creation_ready=True` 仅在无 intent、binding/descriptor/引用一致且 `input_status=available` 时为真，其余情况 `False` 并给出 `reasons`；始终 `dispatch_authorized=False`、`execution_proof=False`。`reasons` 按 `(category, reason_code)` 稳定去重。
- `recover(run_id)`（`status(run_id)` 等价别名）：只读，返回 `run_id, run_status, input_status, dispatch_status, dispatch_request_id, intent, events, issues, dispatch_authorized=False, execution_proof=False`，`issues` 按 `(category, reason_code)` 保序去重。存储损坏/不安全/锁忙为 `unknown`/`unknown`/`indeterminate` + reason；无 intent（即使 binding/descriptor 一致）为 `run_status=unknown`、`dispatch_status=unknown` + `DISPATCH_STATUS_UNVERIFIED`，`input_status` 独立取 descriptor evaluate；binding/descriptor 缺失或不一致仍为 `unknown`/`unknown` + 对应原因（不报告 `not_sent`）；有 intent 无终态为 `unknown`/`possibly_sent` 并保留原身份；有终态保留终态与原身份。本切片不报告 `bound`/`not_sent`。

异常层级：`RunIntentError(RunBindingError)`，细分 `RunIntentInvalid`、`RunIntentConflict`、`RunIntentCorrupt`、`RunIntentLimit`、`RunIntentNotReady`；锁争用复用 `RunBindingBusy`。

### D5：不发送请求、不接 adapter、第 6 项能力留空

本切片**不发送任何真实请求**，不调用任何 adapter、harness、kernel、versioning 或外部服务；不实现 `dispatch()`/`send()`/`execute()`/`authorize()`。`dispatch_authorized` 与 `execution_proof` 恒为 `False`。本地 intent 仅表示控制器已持久记录“拟派发”意图，不证明请求已发出、已到达或被执行端消费。按原身份查询、重放、取消或确认未发出的能力（`query_by_request_id`、`idempotent_replay`、`confirm_not_dispatched`、`cancel`）与能力验证留待实施顺序第 6 项，本切片不臆造其结果。

### D6：存储缺失、链重写/尾截断与本地声明局限

- 整个 `run-state/`、`intents.jsonl` 或 `dispatch-events.jsonl` 缺失按空链处理（只读查询不创建文件）；但 intents/events 文件一旦存在，读取必须完整校验。intents 缺失而 events 存在将因事件引用未知 intent 判损坏。
- 本地哈希链只能检查所提供文件的内部链接与跨文件摘要，**不能检测整链重写、整文件删除或尾截断**；需要外部可信检查点或独立覆盖证据。intent/event 链缺失或不完整时，本切片不声称“未发出”：无 intent 时 `recover` 报 `unknown`/`unknown` + `DISPATCH_STATUS_UNVERIFIED`，不报 `bound`/`not_sent`。
- 本切片只做本地记录、格式、链、关联与保守恢复视图，不校验真实 kernel Snapshot 存在/提交、不验证内容摘要真实性、不验证 adapter 能力、不证明外部执行或副作用。
- `recover` 仅报告最小状态：不报告 `running`（需要持久化的执行开始事实与排除未持久化终态的覆盖证据），不对外确认终态以外的外部结果；`failed`/`cancelled` 即使本地在发送前记录，`dispatch_status` 仍保守报告 `possibly_sent`。

## 非声明与边界

- 不声明 M4 或 Phase 2 完成，不替代后续 M4 正式裁决、验收或路线图门槛。
- 不授权真实派发；不发送任何真实请求；不接外部 adapter；不实现 Runtime、Session、GC、引用释放或删除。
- 不修改 `molt/run_binding.py`、`molt/run_reference.py`、`molt/run_descriptor.py`、冻结 schema、kernel、protocol 或既有 Accepted ADR。
- 不把 intent/event 链校验通过、`send_started` 记录或 `dispatch_status=possibly_sent` 当作执行发生、执行端实际消费、恰一次执行或 tamper-proof 证明。
- 不实现跨 workspace 共享 scope、多 scope 混合文件或迁移；错误 owner 检查已实现但常规非 root 测试不可构造。

## 待维护者裁决

1. 是否接受两个独立 sidecar 文件（`intents.jsonl`、`dispatch-events.jsonl`）与上述字段集合、链/权限/上限/回滚语义（D1）并冻结为最小 Dispatch Intent v1。
2. 是否接受 `dispatch_request_id` 的确定性派生格式与 domain 分隔（D2），以及调用方不可指定/不可重新分配。
3. 是否接受 `mark_send_started` 重复使用句柄固定为拒绝（`RunIntentInvalid`），已有 `send_started`/终态按 `RunIntentConflict` 处理；是否接受句柄仅进程内、新 store 幂等创建返回 `handle=None`（D4）。
4. 是否接受保守恢复中“无 intent 报 `unknown`/`unknown`（`DISPATCH_STATUS_UNVERIFIED`），不报告 `bound`/`not_sent`；有 intent 即 `unknown`/`possibly_sent`；`failed`/`cancelled` 在发送前记录也报告 `possibly_sent`”（D3/D6），并接受精确 `not_sent` 与 `running` 留待第 6 项能力与证据；是否接受 `evaluate_dispatch_ready` 以 `ready=False` + `intent_creation_ready` 双字段表达（D4）。
5. 是否接受 `recover` 在终态已持久后即使 binding/descriptor 后续损坏仍保留终态与原 `dispatch_request_id`（仅将 `input_status` 报为 `indeterminate`/不可用并列出 reason）。
6. 是否接受本切片不实现任何真实发送与 adapter 调用，并接受 ADR 维持 Proposed 直至维护者评审通过。

## 被否决的备选方案

| 方案 | 未采用原因 |
| --- | --- |
| 把 intent 与 event 混在单个 `run-state/intents.jsonl` 多 `kind` 文件中 | 破坏独立提交边界与独立链校验；事件追加会与 intent 不可变记录共享锁与链，难以分别校验顺序/唯一性并与 Binding/Descriptor 独立 sidecar 模式不一致。 |
| 由调用方指定或随机生成 `dispatch_request_id` | 违反 R5/身份模型：恢复不得更换或重新分配身份；调用方可控或随机身份在崩溃/并发下可能产生两个身份或碰撞，无法从 `(scope, run_id)` 稳定重建。 |
| 把“没有 intent 记录”直接当作请求未发出的证明 | R11/V-CRASH 明确一条 Intent 缺席本身不能证明未发出；恢复与对账仍需 `confirm_not_dispatched` 或等效可信证据（第 6 项）。 |
| 恢复时自动重发或用新请求 ID 重试 | 违反 R5、R11、R15 与未知结果语义；可能形成第二次执行或分叉身份，本切片只报告保守状态并禁止再次发送。 |
| 用本切片同时实现真实派发、adapter 调用与能力验证 | 超出当前最小切片授权与可验收范围；能力声明与验证留待第 6 项，且真实派发需另行授权与验收。 |
