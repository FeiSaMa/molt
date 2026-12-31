# Snapshot 引用与保护（run-reference）

`molt/run_reference.py` 是基于 `molt.run-binding/1` 的**只读 Snapshot 引用投影与保护层**。它从已完整校验的本地 Run Binding 记录派生引用，回答“某个 Snapshot 当前是否仍被有效绑定引用”。本模块不新增可写账本，不修改 `run-state/bindings.jsonl`，不修改 kernel、versioning、schema 或 protocol。

状态：Accepted 最小切片，见 [ADR-0034](../decisions/0034-snapshot-reference-lifecycle.md)（维护者 FeiSaMa，2026-12-30）。它不声明 M4 或 Phase 2 完成，不实现 release、tombstone、删除或 GC。

Execution Descriptor 是独立的 `run-state/descriptors.jsonl` sidecar（不修改绑定记录，也不改变本模块的引用投影），见 [Execution Descriptor sidecar](run-descriptors.md) 与 [ADR-0035](../decisions/0035-execution-descriptor.md)（Accepted，2026-12-30）。

Dispatch Intent 创建前要求本模块的引用投影为 `referenced` 且包含该 run，但 Dispatch Intent/事件写入不新增、不修改也不释放本模块的 Snapshot 引用投影；见 [Dispatch Intent 与恢复状态机](run-intents.md) 与 [ADR-0036](../decisions/0036-dispatch-intent-recovery.md)（Accepted，2026-12-30）。

真实 Kernel 输入派生与 OpenCode pinned read 的只读桥接见 [Run 集成验证](run-integration.md) 与 [ADR-0037](../decisions/0037-real-closure-verification.md)（Accepted，有限验证结论，2026-12-30）。

## 引用模型

- 引用完全派生自 `RunBindingStore(workspace, scope=scope).list_bindings()` 返回的有效记录；任何查询都复用其完整链、顺序、scope、权限与文件安全校验。
- 关联键为 `(scope, run_id)`。每条引用来源：

  | 字段 | 含义 |
  | --- | --- |
  | `scope` | 记录所属绑定边界（`sha256:<64hex>`）。 |
  | `run_id` | 引用该 Snapshot 的 Run 标识。 |
  | `snapshot` | 被引用的确定性 Snapshot 摘要。 |
  | `content_digest` | 绑定声明的输入内容摘要。 |
  | `generation` | 绑定声明的正整数 generation。 |
  | `seq` | 该记录在绑定链中的序号。 |
  | `record_digest` | `sha256:` + 该条 canonical 记录行（含 LF）的 SHA-256，把引用绑定到具体不可变记录。 |

- 同一 `snapshot` 的多条 binding 聚合为一个受保护 Snapshot，`references_for` 按追加顺序列出全部来源；幂等重复 `bind` 返回原记录、不追加，也不产生重复引用。
- `bind` 的追加 + `fsync` 文件与 sidecar 目录是唯一提交点；不存在“引用已登记但绑定未提交”的中间态。
- 引用只是**已记录的声明引用**（recorded declaration），不是 Snapshot 在 kernel 中存在、已提交或内容完整的证明。本模块不调用 kernel/versioning，真实 Kernel 校验留到实施顺序第 6 项。

## API

```python
from molt.run_reference import SnapshotReferenceManager

manager = SnapshotReferenceManager(workspace, scope="sha256:...")

protected = manager.protected_snapshots()       # 排序的唯一受保护 Snapshot 列表
refs = manager.references_for("sha256:...")     # 来源引用列表；未引用为 []
view = manager.lookup("sha256:...")             # 三值 fail-closed 视图
guard = manager.assert_reclaimable("sha256:...")  # 仅 unreferenced 时返回 view 字典
```

- 构造参数 `(workspace, scope)`：workspace 必须是绝对路径，scope 必须是 `sha256:<64hex>`；非法抛 `RunBindingInvalid`。
- `snapshot` 参数必须是 `sha256:<64 lowercase hex>`；`latest`、分支、标签、空值或畸形摘要抛 `RunBindingInvalid`。
- 严格只读：任何查询/断言都不会创建 `run-state/`、写文件或修改状态。

### 三值判定

`lookup` 返回 `{"snapshot", "status", "reason_code", "references"}`：

| status | reason_code | 条件 |
| --- | --- | --- |
| `referenced` | `REFERENCED` | 有效存储中存在匹配该 `snapshot` 的绑定记录，`references` 列出全部来源。 |
| `unreferenced` | `NO_BINDINGS` | `run-state/` 目录或 `bindings.jsonl` 缺失，或文件为空（沿用 Binding v1 读语义，视为无记录）。 |
| `unreferenced` | `UNREFERENCED` | 有效存储中已有记录，但没有引用该 `snapshot` 的记录。 |
| `indeterminate` | `BINDINGS_CORRUPT` | 存储损坏、不安全、scope/链/权限违规或冲突重复记录（fail closed）。 |
| `indeterminate` | `STORE_BUSY` | `bindings.jsonl` 锁被其他读写者持有。 |

`protected_snapshots()` 与 `references_for()` 在存储损坏时抛 `RunBindingCorrupt`、锁繁忙时抛 `RunBindingBusy`，**不会**把错误当作空列表或“未引用”。

### 断言回收前置条件

`assert_reclaimable(snapshot)`：

- `unreferenced`：通过，返回 lookup 结果字典。
- `referenced`：抛 `SnapshotReferenced`，携带 `snapshot` 与全部 `references`（来源列表）。
- `indeterminate`：抛 `SnapshotReferenceIndeterminate`，携带 `snapshot` 与 `reason_code`。

两个异常继承 `SnapshotReferenceError`，再继承 `RunBindingError`。

本切片所有有效绑定一律视为 active，**没有** release、tombstone、终态释放、引用删除或 GC 接口。

## 只读、缺失与损坏限制

- 整文件删除、整链重写与尾截断在本地**不可检测**；`run-state/` 或 `bindings.jsonl` 整体缺失按 Binding v1 读语义视为无记录，返回 `unreferenced` / `NO_BINDINGS`。
- 哈希链只能发现格式错误、坏链、部分行、scope/顺序违规与冲突重复，不能证明引用历史为空或记录未被篡改。
- 因此 `unreferenced`、空列表或 `assert_reclaimable` 通过只是“当前已验证文件中未观察到该引用”，**不构成删除授权**；需要外部可信检查点才能检测缺失或重写。

## 与 kernel GC / 未来回收的边界

- 当前 kernel `gc`（`crates/molt-kernel/src/state.rs`）从全部已确认 log、commit manifest 与 archive 推导可达集合，只清扫不可达 CAS 对象，不删除 commits、archives 或 generation。本模块不触发 GC，也不改变 kernel gc。
- 未来 Snapshot、CAS 对象或 Tree 回收必须把 `assert_reclaimable` / `lookup` 作为**前置条件之一**（不是唯一条件），并同时满足 [Tree Lifecycle](../research/tree-lifecycle.md) 的持久决策、活动/预留/pin/保留期等通用门槛；任何无法验证的条件都应保留对象。
- 由于整体缺失/损坏无法本地证明，回收方不得仅凭本地 `unreferenced` 删除对象。

## 非声明

- 不声明 M4 或 Phase 2 完成；不实现 Execution Descriptor、Dispatch Intent、Event History、Run 终态、恢复状态机或 Session/Runtime。
- 不校验 Snapshot 在 kernel 中存在或已提交，不验证内容摘要；真实 Kernel/Harness 校验留第 6 项。
- 不修改 Binding v1 记录格式、`molt/run_binding.py`、kernel、versioning、schema 或 protocol。
