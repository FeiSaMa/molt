# Dispatch Intent 与恢复状态机（run-intent）

`molt/run_intent.py` 是 M4 Dispatch Intent 的**独立应用层 sidecar 最小切片**，在 `<workspace>/run-state/` 下维护两份独立哈希链文件：`intents.jsonl` 与 `dispatch-events.jsonl`。它只持久记录“拟派发”意图、最小发送/终态事件，并提供只读就绪评估与保守恢复视图；**本轮不发送任何真实请求、不调用外部 adapter**。它不修改 `bindings.jsonl`、`descriptors.jsonl`、`molt/run_binding.py`、`molt/run_reference.py`、`molt/run_descriptor.py`、冻结 schema、kernel 或 protocol。

状态：Accepted 最小切片，见 [ADR-0036](../decisions/0036-dispatch-intent-recovery.md)（维护者 FeiSaMa，2026-12-30）。它不声明 M4 或 Phase 2 完成，不授权执行或真实派发。

真实 Kernel 输入派生与 Harness pinned read 的只读桥接（第 6 项验证切片，不发送请求）见 [Run 集成验证](run-integration.md) 与 [ADR-0037](../decisions/0037-real-closure-verification.md)（Accepted，有限验证结论，2026-12-30）。

## 存储与文件安全

- 文件位置：
  - `<workspace>/run-state/intents.jsonl`（format `molt.dispatch-intent/1`，kind `dispatch_intent`）
  - `<workspace>/run-state/dispatch-events.jsonl`（format `molt.dispatch-event/1`，kind `dispatch_event`）
- 权限：`run-state/` 目录 `0700`、两文件 `0600`，仅当前用户所有，单链接；拒绝 symlink、硬链接、错误 owner/perms/类型与路径替换（`RunIntentCorrupt`）。
- 编码与链：每行 canonical JSON（键排序、UTF-8、无多余空格）加 LF；各自独立链，`seq` 从 1 连续，首条 `prev` 为 `null`，后续 `prev` 为前一行含 LF 的 SHA-256 十六进制摘要。
- 上限：各自 10,000 条、64 MiB 总大小、单行 64 KiB（超限 `RunIntentLimit`，读取超限按损坏拒绝）。
- 锁与写入：写入持有排他非阻塞 `flock`，读取持有共享非阻塞 `flock`，争用抛 `RunBindingBusy`。写入先读取并校验现有完整链再追加，随后 `fsync` 文件与 `run-state/` 目录，并从同一 fd 读回完整内容核对等于追加前字节加新行；短写、同步失败或读回不一致均截断回滚到追加前实际长度（读回不一致抛 `RunIntentCorrupt`），保留并发写入者已有记录；新建文件失败保留空 `0600` 文件。跨文件校验瞬态不一致最多完整重试 3 次，仍不一致才报损坏。
- 只读查询：`get_intent`、`list_intents`、`evaluate_dispatch_ready`、`recover`/`status` 严格只读，不创建 `run-state/` 或任何文件、不改写记录。

## 记录字段

### `intents.jsonl`（`molt.dispatch-intent/1`）

| 字段 | 值 |
| --- | --- |
| `format` | 恒为 `molt.dispatch-intent/1`。 |
| `kind` | 恒为 `dispatch_intent`。 |
| `scope` | `sha256:<64hex>`，与 binding/descriptor 一致。 |
| `run_id` | 同 Binding v1 规则（非空、≤200 字符、无控制字符、无首尾空白）；唯一。 |
| `binding_record_digest` | 当前有效 binding 的 canonical 记录行（含 LF）的 `sha256:<64hex>` 摘要。 |
| `binding_seq` | 该 binding 记录的 `seq`（正整数）。 |
| `descriptor_record_digest` | 当前有效 descriptor 的 canonical 记录行（含 LF）的 `sha256:<64hex>` 摘要。 |
| `descriptor_seq` | 该 descriptor 记录的 `seq`（正整数）。 |
| `snapshot` | 与 binding/descriptor 一致的确定性 Snapshot 摘要。 |
| `generation` | 与 binding/descriptor 一致的正整数 generation。 |
| `content_digest` | 与 binding/descriptor 一致的输入内容摘要。 |
| `dispatch_request_id` | 由 `(scope, run_id)` 确定性派生：`"dreq-" + sha256_hex(canonical_json({"domain":"molt.dispatch-request-id/1","scope":scope,"run_id":run_id}))`；调用方不可指定、不可重新分配。 |
| `created_at` | UTC ISO 8601 时间戳。 |
| `provenance` | 非空文本（≤400 字符，无控制字符）。 |
| `seq` | 从 1 连续的记录序号。 |
| `prev` | 首条 `null`，后续为前一行含 LF 的 SHA-256 十六进制。 |

读取时校验 `scope`、`run_id` 唯一、`dispatch_request_id` 唯一且等于重算的派生值，并逐条核对 intent 与当前有效 binding/descriptor 的 `scope`/`run_id`/`binding_seq`/`descriptor_seq`/`snapshot`/`generation`/`content_digest`/摘要全部一致；任一缺失、不匹配或损坏 fail closed。

### `dispatch-events.jsonl`（`molt.dispatch-event/1`）

| 字段 | 值 |
| --- | --- |
| `format` | 恒为 `molt.dispatch-event/1`。 |
| `kind` | 恒为 `dispatch_event`。 |
| `scope` | 与 intent 一致。 |
| `run_id` | 与 intent 一致。 |
| `dispatch_request_id` | 与 intent 一致，且等于由 `(scope, run_id)` 重算的派生值。 |
| `intent_record_digest` | 已存在 intent 的 canonical 记录行（含 LF）的 `sha256:<64hex>` 摘要。 |
| `event` | `send_started` 或 `terminal_recorded`。 |
| `terminal_status` | `send_started` 必须为 `null`；`terminal_recorded` 为 `completed`/`failed`/`cancelled`。 |
| `created_at` | UTC ISO 8601 时间戳。 |
| `provenance` | 非空文本（≤400 字符，无控制字符）。 |
| `seq` | 从 1 连续的记录序号。 |
| `prev` | 首条 `null`，后续为前一行含 LF 的 SHA-256 十六进制。 |

读取时校验完整事件链，并逐条核对：引用已存在 intent 的 `intent_record_digest`、`run_id`、`dispatch_request_id`；每 run 至多一次 `send_started`、至多一次 `terminal_recorded`；`completed` 前必须有 `send_started`；`failed`/`cancelled` 可在 `send_started` 前；终态后禁止任何新事件；同 run 事件身份一致。

## 状态机

| 当前状态 | 允许事件 | 说明 |
| --- | --- | --- |
| 无 intent | `create_intent`（仅前置条件全满足） | 需 binding、descriptor、active Snapshot 引用、`input_status=available`。 |
| 有 intent，无事件 | `send_started`（仅有效未消耗 handle）或 `terminal_recorded(failed/cancelled)` | `completed` 不允许。 |
| 有 intent + `send_started` | `terminal_recorded(completed/failed/cancelled)` | `send_started` 不得重复。 |
| 有终态 | 无（同状态 `record_terminal` 幂等返回原事件） | 禁止新事件、新 intent、新 `dispatch_request_id`；`mark_send_started` 冲突。 |

读取阶段对非法顺序直接按损坏拒绝（`RunIntentCorrupt`）；API 层对状态冲突抛 `RunIntentConflict`。

## API 与异常

```python
from molt.run_intent import DispatchIntentStore, derive_dispatch_request_id

store = DispatchIntentStore(workspace, scope="sha256:...", provenance="local")

creation = store.create_intent("run-1")
# creation.record: dict; creation.handle: IntentHandle | None; creation.created: bool
if creation.handle is not None:
    event = store.mark_send_started(creation.handle)
terminal = store.record_terminal("run-1", "completed")

intent = store.get_intent("run-1")          # dict 或 None（完整校验）
intents = store.list_intents()              # 追加顺序列表
ready = store.evaluate_dispatch_ready("run-1")
view = store.recover("run-1")               # 只读保守恢复视图
same = store.status("run-1")                # 等价别名
```

- 构造：`workspace` 必须绝对路径，`scope` 必须 `sha256:<64hex>`，`provenance` 非空文本；非法抛 `RunIntentInvalid`。
- `create_intent(run_id) -> IntentCreation`：先只读验证 binding/descriptor 存在且一致、`SnapshotReferenceManager` 投影 `referenced` 且包含该 run、descriptor `evaluate(run_id).input_status == available`；任一不满足抛 `RunIntentNotReady` 且不创建/追加 sidecar。新创建返回 `IntentCreation(record, handle, created=True)`；同 run 同内容重复创建幂等返回原记录、`handle=None`、`created=False`；同 run 已有 intent 但与当前 binding/descriptor 不一致或损坏按 fail closed 抛 `RunIntentCorrupt`，已有终态等状态冲突抛 `RunIntentConflict`。并发同 run 最多一条 intent，另一方可抛 `RunBindingBusy` 或读到既有记录。
- `get_intent(run_id)` / `list_intents()`：校验 binding → descriptor → intents → events 完整链与关联；跨文件校验遇到并发提交造成的瞬态不一致时最多完整重读 3 次，仍不一致才抛 `RunIntentCorrupt`，结构损坏立即失败，锁忙抛 `RunBindingBusy`，不返回部分。
- `mark_send_started(handle) -> dict`：只接受本 store 实例新创建且未消耗的 `IntentHandle`。签发时保存不可变 `(run_id, record_digest)` 映射，校验时核对句柄字段与签发值完全一致；字段被篡改（如改成另一已存在 intent 的 `run_id`/摘要）也抛 `RunIntentInvalid`。伪造、`None`、旧 store、重复使用均抛 `RunIntentInvalid`（重复使用固定为拒绝，不幂等返回原事件）。追加前重新验证 binding/descriptor/引用/`input_status=available` 及与原 intent 一致性；不满足拒绝且不写事件。已有终态或已有 `send_started` 抛 `RunIntentConflict`。成功追加后消耗句柄并清理签发映射。同一 store 多线程并发使用同一 handle 时，进程内锁串行化校验与消耗，至多一个成功追加事件，其余 `RunIntentInvalid`。
- `record_terminal(run_id, status) -> dict`：`status ∈ {completed, failed, cancelled}`；必须已有 intent；`completed` 需已有 `send_started`；`failed`/`cancelled` 可在发送前；同状态重复幂等返回原事件，不同状态冲突。**不要求 input 仍 available**。
- `evaluate_dispatch_ready(run_id) -> dict`：只读；返回 `run_id, ready, intent_creation_ready, reasons, input_status, intent_exists, terminal_status, dispatch_authorized=False, execution_proof=False`。**`ready` 在本切片始终为 `False`**（真实派发未授权、无 adapter 能力，`reasons` 始终含 `{"category":"dispatch","reason_code":"DISPATCH_NOT_AUTHORIZED"}`）；`intent_creation_ready=True` 仅表示本地允许创建首个 Intent 的前置条件满足：无 intent、binding/descriptor/引用一致且 `input_status=available`，其余情况 `intent_creation_ready=False` 并给出 `reasons`（`{"category","reason_code"}`）。`reasons` 按 `(category, reason_code)` 稳定去重。始终 `dispatch_authorized=False`、`execution_proof=False`。

| 异常 | 含义 |
| --- | --- |
| `RunIntentError` | 公共基类，继承 `RunBindingError`。 |
| `RunIntentInvalid` | 非法参数、workspace/scope/provenance、handle 伪造/旧 store/已消耗/字段被篡改。 |
| `RunIntentConflict` | 已有终态仍创建/发送、终态重复不同状态、`completed` 前无 `send_started`、无 intent 记录终态等状态冲突。 |
| `RunIntentCorrupt` | 不安全/损坏/截断/坏 JSON/链断裂/重复 `run_id` 或请求身份/字段非法/跨文件关联缺失或不一致；同 run 已有 intent 但与当前 binding/descriptor 不一致（fail closed）。 |
| `RunIntentLimit` | 记录数、单行或总字节上限将超限。 |
| `RunIntentNotReady` | binding/descriptor 缺失、引用未激活/未包含该 run、`input_status != available` 等派发前置不满足。 |
| `RunBindingBusy` | `intents.jsonl`、`dispatch-events.jsonl` 或底层 binding/descriptor 锁被持有（复用 Binding v1 异常）。 |

## `IntentHandle` 语义

- `IntentHandle` 是**不可序列化**（`json.dumps`/`pickle` 均抛 `TypeError`）的进程内对象，绑定创建它的 store 实例、`run_id` 与 intent canonical 记录摘要。
- store 在签发时另行保存句柄→`(run_id, record_digest)` 的不可变映射；校验时不仅查成员与消耗状态，还要求句柄的 `_run_id`/`_record_digest` 精确等于签发值，篡改任一字段均拒绝（`RunIntentInvalid`）且不写入事件。
- 只有 `create_intent` 新创建 intent 时才返回句柄；重开 store 或重复创建同一 intent 返回 `handle=None`，恢复者/新进程不能取得发送句柄。
- 句柄只能成功用于一次 `mark_send_started`；成功后消耗并清理签发映射。失败（如锁忙、输入校验失败、状态冲突）不消耗，可按条件重试或放弃。
- 伪造对象、`None`、他 store 句柄、已消耗句柄、字段被篡改句柄均拒绝（`RunIntentInvalid`）。

## `recover` 状态表

`recover(run_id)`（`status(run_id)` 等价）只读，返回 `run_id, run_status, input_status, dispatch_status, dispatch_request_id, intent, events, issues, dispatch_authorized=False, execution_proof=False`。

| 事实 | `run_status` | `input_status` | `dispatch_status` |
| --- | --- | --- | --- |
| intents/events 链损坏、不安全或锁忙 | `unknown` | `indeterminate` | `unknown` |
| 无 intent；binding 与 descriptor 一致且存在 | `unknown` | descriptor `evaluate` 结果（`available`/`unavailable`/`indeterminate`） | `unknown`（附 `DISPATCH_STATUS_UNVERIFIED`；不报告 `bound`/`not_sent`） |
| 无 intent；binding 或 descriptor 缺失/不一致 | `unknown` | `unavailable`/`indeterminate`（附原因） | `unknown`（附对应 `BINDING_NOT_FOUND`/`DESCRIPTOR_NOT_FOUND`/`BINDING_MISMATCH` 与 `DISPATCH_STATUS_UNVERIFIED`） |
| 有 intent、无终态（含仅有 intent 无 `send_started`） | `unknown` | 独立报告 | `possibly_sent`（保留原 `dispatch_request_id`，禁止再次发送） |
| 有终态事件 | `completed`/`failed`/`cancelled` | 独立报告；输入不可用不改变终态 | `possibly_sent`（保留原 id） |
| 有终态事件，但 binding/descriptor 后续损坏 | 保留原终态 | `indeterminate`（附原因） | `possibly_sent`（保留原 id） |

`issues` 为 `{"category","reason_code"}` 列表，按 `(category, reason_code)` 保序去重，列出导致非确定状态或输入不可用的原因（如 `STORE_BUSY`、`BINDINGS_CORRUPT`、`INTENT_STORE_CORRUPT`、`BINDING_NOT_FOUND`、`DESCRIPTOR_NOT_FOUND`、`BINDING_MISMATCH`、`DISPATCH_INTENT_PENDING`、`DISPATCH_STATUS_UNVERIFIED`、descriptor 的 `CONFIG_MUTABLE` 等）。`input_status` 始终独立于 `run_status`/`dispatch_status` 报告。`dispatch_authorized` 与 `execution_proof` 恒为 `False`。

## 崩溃窗口

| 窗口 | 崩溃后可见记录 | 恢复行为 |
| --- | --- | --- |
| Intent 创建前 | 无 intent | `unknown`/`unknown` + `DISPATCH_STATUS_UNVERIFIED`（缺少 intent 不证明未发出，尤其整文件缺失/链重写按空链处理）；输入状态独立报告；禁止在未重新核验前置条件时派发。 |
| Intent 已持久化、`send_started` 前 | intent，无事件 | `unknown`/`possibly_sent`，保留原 `dispatch_request_id`，禁止再次发送或新建 intent。 |
| `send_started` 已持久化、终态未持久化 | intent + `send_started` | `unknown`/`possibly_sent`，保留原 id；本切片不报告 `running`。 |
| 终态判定作出但未持久化（进程退出） | 同上一行（无终态事件） | 保持 `unknown`，只允许按原身份核对；本切片无重放/派发 API。 |
| 终态已持久化 | intent + 终态事件 | 保留 `completed`/`failed`/`cancelled` 与原 id；输入损坏/修复不改变终态。 |

## 与 binding / reference / descriptor 的关系

- 创建 intent 前必须存在当前有效的 `molt.run-binding/1` 记录与 `molt.run-descriptor/1` 记录，且 descriptor 与 binding 一致、`evaluate(run_id).input_status == available`。
- 创建 intent 前必须通过 [Snapshot 引用保护](run-references.md) 确认该 binding 的 Snapshot 处于 `referenced` 且包含该 run；引用投影完全由 binding 派生，不新增引用账本。
- intent 通过 `binding_record_digest`/`binding_seq` 与 `descriptor_record_digest`/`descriptor_seq` 单向关联到具体不可变记录；不向 Binding v1 或 Descriptor 追加逆向字段。删除或篡改 binding/descriptor 会使既有 intent 读取 fail closed（终态 `recover` 仍保留终态与原 id，但 `input_status` 报告不可用/未决）。`record_terminal` 只依赖 intents/events 链与合法顺序，不加载或要求当前 binding/descriptor 有效，因此 binding/descriptor 之后缺失、损坏或不匹配时仍可追加已观察终态并保留原 `dispatch_request_id`。
- 本模块不写 `bindings.jsonl`/`descriptors.jsonl`，不改变 [Run binding](run-binding.md) 的 `bind`/`verify` 与 [Execution Descriptor](run-descriptors.md) 的 `register`/`evaluate` 语义。

## 示例

```python
from pathlib import Path
from molt.run_binding import RunBindingStore
from molt.run_descriptor import ExecutionDescriptorStore
from molt.run_intent import DispatchIntentStore

workspace = Path("/tmp/example-workspace")
scope = "sha256:" + "11" * 32

RunBindingStore(workspace, scope=scope, provenance="local").bind(
    "run-1", snapshot="sha256:" + "22" * 32, generation=1,
    content_digest="sha256:" + "44" * 32,
)
ExecutionDescriptorStore(workspace, scope=scope, provenance="local").register(
    "run-1",
    config_ref={"kind": "local_file", "source": "configs/agent.yaml",
                "content_digest": "sha256:" + "66" * 32},
    executor={"identity": "harness-a", "version": "1.0.0",
              "artifact_digest": "sha256:" + "77" * 32},
    adapter={"revision": "adapter-rev-1",
             "artifact_digest": "sha256:" + "77" * 32},
)

intents = DispatchIntentStore(workspace, scope=scope, provenance="local")
ready = intents.evaluate_dispatch_ready("run-1")
print(ready["ready"])                    # False（本切片不授权真实派发）
print(ready["intent_creation_ready"])    # True（仅本地可创建 intent 前置条件满足）

creation = intents.create_intent("run-1")
intents.mark_send_started(creation.handle)   # 仅本进程新创建句柄；不发送请求
intents.record_terminal("run-1", "completed")

view = intents.recover("run-1")
assert view["run_status"] == "completed"
assert view["dispatch_status"] == "possibly_sent"
assert view["dispatch_authorized"] is False
assert view["execution_proof"] is False
```

## 限制

- **不发送任何真实请求**，不调用 adapter/harness/kernel/versioning/外部服务；`dispatch_authorized`/`execution_proof` 恒 `False`。
- 整文件缺失、整链重写、尾截断在本地不可检测；intents/events 整文件缺失按空链处理，不证明从未发生派发；需要外部可信检查点。
- 缺少 intent 本身不证明未发出：无 intent 时 `recover` 报告 `unknown`/`unknown` + `DISPATCH_STATUS_UNVERIFIED`，不报告 `bound`/`not_sent`；`possibly_sent` 为保守视图。`evaluate_dispatch_ready` 的 `ready` 恒为 `False`，仅 `intent_creation_ready` 表示本地可创建首个 Intent 的前置条件。按原身份查询、重放、取消、确认未发出与能力验证留待实施顺序第 6 项。
- 重启/新 store 后 `IntentHandle` 不可得（`IntentHandle` 为进程内不可序列化对象），因此无法再 `mark_send_started`，也无法走完 `send_started` → `record_terminal("completed")`；Run 停在 `unknown/possibly_sent`，需要第 6 项的外部恢复/查询能力后才能继续确认或推进。
- `failed`/`cancelled` 在发送前记录时，本切片仍报告 `dispatch_status=possibly_sent`，精确 `not_sent` 判定留待第 6 项能力与受控证据。
- 本切片只校验本地记录、链、关联与声明输入可用性；不校验真实 kernel Snapshot 存在/提交、不验证内容摘要真实性、不证明执行发生或执行端消费。
- 错误 owner 检查已实现，但常规非 root 测试无法构造。

## 非声明

- 不声明 M4 或 Phase 2 完成；不授权执行或真实派发；不实现 Runtime、Session、GC、引用释放、tombstone 或删除。
- 不修改 `molt/run_binding.py`、`molt/run_reference.py`、`molt/run_descriptor.py`、Binding/Descriptor v1 记录格式、冻结 schema、kernel 或 protocol。
- 不把 intent/event 链校验通过、`send_started` 或 `possibly_sent` 当作执行事实、执行端消费或 tamper-proof 证明。
