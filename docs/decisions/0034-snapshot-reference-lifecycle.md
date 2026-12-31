# ADR-0034：Snapshot 有效引用与生命周期保护的最小切片（Accepted）

| 项 | 值 |
|---|---|
| 状态 | Accepted（维护者 FeiSaMa，2026-12-30） |
| 日期 | 2026-12-30 |
| 基线 | `03575f8`（分支 `work/m4-run-binding`；原提案基线 `900f887`） |
| 关联 | [M4 Run–Snapshot 绑定最小切片](0033-m4-run-binding-minimal-slice.md)、[Run 绑定语义](0029-run-snapshot-binding.md)、[M4 最小 Run Contract](../research/run-contract.md)（R13）、[Tree Lifecycle 提案](../research/tree-lifecycle.md)、[Run binding 运维说明](../operations/run-binding.md)、[Snapshot 引用运维说明](../operations/run-references.md) |

## 背景

ADR-0033 已接受并冻结最小 Binding v1 语义（`molt.run-binding/1`），其中明确不实现“引用登记或回收”。[Run Contract](../research/run-contract.md) R13 要求生命周期与引用管理层能识别每个有效 Run Binding 对目标 Snapshot 的有效引用，绑定创建与引用登记须具备一致性及可恢复语义。实施顺序第 3 项即本切片。

本 ADR 提议一个**只读派生的 Snapshot 引用投影与保护层**，作为第 3 项的最小可验收切片。它不新增可写账本，不改冻结的记录布局、kernel、schema 或 protocol，不实现释放、tombstone、删除或 GC，也不声明 M4 或 Phase 2 完成。

## 拟议决定

### D1：派生引用，不设第二账本

引用集合完全从 `RunBindingStore(workspace, scope=scope).list_bindings()` 返回的、通过完整校验的 `molt.run-binding/1` 记录派生，关联键为 `(scope, run_id)`。每条引用来源至少包含 `run_id`、`snapshot`、`content_digest`、`generation`、`seq`、`record_digest`（`sha256:` + 该 canonical 记录行含 LF 的 sha256 摘要；实现还附带 `scope`），用于把引用绑定到具体不可变记录。同一 `snapshot` 的多条 binding 聚合为一个受保护 Snapshot，并列出全部来源；幂等重复 `bind` 不追加记录，也不产生重复引用。

不维护独立的 `references.jsonl` 或第二份可写引用目录，避免双写不一致和额外提交顺序。

### D2：绑定的 `fsync` 是唯一提交点

引用没有独立的“已登记未提交”中间态：`RunBindingStore.bind` 校验现有链、追加 canonical 记录行并 `fsync` 文件与 sidecar 目录，是该引用成立的唯一持久提交点。读取时只采用通过完整校验的记录；部分行截断、坏链或冲突重复不产生部分引用（整链尾截断见 D6）。

### D3：三值 fail-closed 与 active-only

`SnapshotReferenceManager` 提供：

- `protected_snapshots() -> list[str]`：排序的唯一受保护 Snapshot 列表；存储损坏/不安全/冲突抛 `RunBindingCorrupt`，锁繁忙抛 `RunBindingBusy`，不得把错误当作空列表。
- `references_for(snapshot) -> list[dict]`：校验 `sha256:<64hex>` 格式（非法抛 `RunBindingInvalid`），返回来源引用列表；未引用返回 `[]`，存储错误同样按 fail closed 抛出。
- `lookup(snapshot) -> dict`：三值判定，返回 `{"snapshot", "status", "reason_code", "references"}`：`referenced` / `unreferenced` / `indeterminate`。存储损坏/不安全/冲突为 `indeterminate` + `BINDINGS_CORRUPT`；锁繁忙为 `indeterminate` + `STORE_BUSY`；有效存储无匹配记录为 `unreferenced`（已有记录时 `UNREFERENCED`，无记录或整目录/文件缺失时 `NO_BINDINGS`）；有匹配为 `referenced` + `REFERENCED`。
- `assert_reclaimable(snapshot)`：仅 `unreferenced` 时通过并返回 lookup 结果；`referenced` 抛 `SnapshotReferenced`（携带全部来源）；`indeterminate` 抛 `SnapshotReferenceIndeterminate`（携带原因码）。两者均继承 `SnapshotReferenceError` 与 `RunBindingError`。

本切片所有有效绑定一律视为 active。**不提供** release、tombstone、终态释放、引用删除或 GC API。任何释放语义都需要另立决定（含已终止 Run 的判定、谁有权释放及可恢复性）。

### D4：不校验 kernel 存在或提交状态

本切片不查询 kernel、versioning 或 CAS，不校验 Snapshot 是否存在、是否已提交、内容是否匹配。引用只是“已记录的声明引用”（recorded declaration），不是 Snapshot 存在、提交或内容完整性的证明。真实 Kernel/Harness 校验按实施顺序留到第 6 项；该模块不改变 ADR-0033 `bind` 的声明语义。

### D5：与 kernel GC / Tree lifecycle 的边界

当前 kernel `gc`（`crates/molt-kernel/src/state.rs`）从全部已确认 log 记录的 payload、全部 commit manifest 与全部 archive 推导可达集合，只标记并清扫不可达 CAS 对象；不删除 commits、archives 或 generation。本模块不触发 GC，也不改变 kernel gc。

未来 Snapshot、CAS 对象或 Tree 的回收若以本模块为依据，必须把 `assert_reclaimable` / `lookup` 作为**前置条件之一**（而不是唯一条件），并仍须满足 [Tree Lifecycle](../research/tree-lifecycle.md) 的决策持久化、活动/预留/pin/保留期核验等通用门槛。由于 D6 的本地检测局限，整体缺失或损坏时无法本地证明从未存在引用；任何调用方不得把 `unreferenced` 当作删除授权。

### D6：整文件缺失与哈希链损坏的检测限制

沿用 Binding v1 读语义：`run-state/` 目录或 `bindings.jsonl` 整体缺失视为无记录，`lookup` 返回 `unreferenced` / `NO_BINDINGS`，`protected_snapshots()` 与 `references_for()` 返回空。**整文件删除、整链重写与尾截断在本地不可检测**；哈希链只能发现格式错误、坏链、部分行与冲突重复。因此 `unreferenced` 与空列表只表示“当前已验证文件中没有该引用”，不构成删除授权，也不证明引用历史为空。需要外部可信检查点才能检测截断或重写。

### D7：严格只读

`SnapshotReferenceManager(workspace, scope)` 内部仅调用 `RunBindingStore(workspace, scope=scope).list_bindings()` 及其完整校验语义。任何查询或断言都不得创建 `run-state/`、不得写文件、不得修改绑定记录。构造时验证 workspace 绝对路径与 scope 摘要格式（非法抛 `RunBindingInvalid`）。

## 非声明与边界

- 不声明 M4 或 Phase 2 完成，不替代后续 M4 正式裁决、验收或路线图门槛。
- 不实现 release、tombstone、Run 终态、引用删除、GC、清理或保留期限；不实现 Execution Descriptor、Dispatch Intent、Event History、恢复状态机或 Session/Runtime。
- 不修改 `molt/run_binding.py`、冻结记录布局、kernel、versioning、schema 或 protocol；不向 kernel 注入引用或 pin/refcount。
- 不校验 Snapshot 在 kernel 中存在或已提交，不验证内容摘要真实性；真实 Kernel/Harness 校验留到实施顺序第 6 项。
- 不把 `unreferenced` 或空列表当作删除授权；不声称 tamper-proof。
- 不实现跨 workspace 共享 scope、多 scope 混合文件或引用迁移。

## 维护者裁决（2026-12-30）

维护者 FeiSaMa 明确“接受”ADR-0034，裁决如下：

1. 接受 D1–D7，冻结最小 Snapshot 引用投影与保护语义：引用从已完整校验的 Binding 只读派生，不设独立可写账本（D1）；绑定的 `fsync` 为唯一提交点（D2）；三值 fail-closed 与 active-only 保护（D3）；不校验 kernel 存在或提交状态（D4）；不触发或改变 kernel GC（D5）；整文件缺失与哈希链损坏的本地检测限制，`unreferenced` 不构成删除授权（D6）；严格只读（D7）。
2. 本切片不查询 kernel 的 Snapshot 存在/提交状态，真实 Kernel/Harness 校验留到实施顺序第 6 项。
3. `run-state/` 或 `bindings.jsonl` 整体缺失按无记录处理、返回 `unreferenced`/`NO_BINDINGS`，并明确该结果不构成删除授权。
4. ADR-0034 升格为 Accepted，冻结该最小引用投影语义。release、tombstone、终态释放、引用删除与 GC 继续留待后续独立 ADR。

## 被否决的备选方案

| 方案 | 未采用原因 |
| --- | --- |
| 在 `run-state/references.jsonl` 或独立目录维护第二份可写引用账本并与 binding 双写 | 两份账本在崩溃、并发或回滚窗口可能不一致；引入第二提交点与恢复问题，超出最小切片授权。 |
| 在 kernel 中新增 pin、引用计数或 Snapshot 引用表 | 违反 kernel 只管理不透明对象和事务的边界（ADR-0029、ADR-0033），需改冻结 schema/protocol。 |
| 本切片直接提供 release、tombstone、删除或 GC API | 需要先定义终态判定、释放权限、并发与可恢复语义；active-only 保护更安全且可独立验收。 |
| 把 `unreferenced` 或本地链校验通过当作删除授权或 tamper-proof 证明 | 整文件缺失、整链重写与尾截断本地不可检测，本地哈希链不证明完整性或执行事实。 |
| 在引用层校验 Snapshot 存在或提交状态 | 超出应用层记录边界，涉及 kernel/versioning 查询与业务判断，应按实施顺序留到第 6 项。 |
