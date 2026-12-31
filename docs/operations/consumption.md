# 一次性授权消费、完整性锚点与恢复（M5-S3b D3/D4/D6）

`molt/consumption.py` 实现 [ADR-0042](../decisions/0042-m5-s3b-consumption-isolation.md)
D3/D4/D6：独立消费账本、完整性锚点、显式初始化、协调器（持久化顺序）、
纯只读恢复接口。

## 账本与锚点

### 账本 `<workspace>/permission-state/consumptions.jsonl`

- `format = "molt.approval-consumption/2"`；精确键集：
  `format`、`approval_id`、`dispatch_request_id`、`consumed_at`、
  `policy_digest`、`request_digest`、`binding_record_digest`、
  `execution_object_digest`、`seq`、`prev`。
  `/1` 记录不再视为有效执行授权证据（按损坏处理 fail-closed）。
- canonical JSON + LF 哈希链；`0700/0600`、flock、fsync + 读回、短写回滚、上限。
- 首条 `prev` 必须等于锚点的 `genesis_digest`；后续 `prev` 为前一行含 LF 的
  SHA-256 十六进制。
- 同一 `approval_id` 或 `dispatch_request_id` 最多一条消费记录；一次性（锁内检查）。

### 锚点 `<workspace>/permission-state/consumption-anchor.json`

- `format = "molt.approval-consumption-anchor/1"`，canonical JSON（无 LF），`0600`。
- 字段：`format`、`ledger_id`（`cons-<uuid>`）、`genesis_digest`（由 `ledger_id`
  经域分隔哈希派生）、`last_seq`、`last_record_digest`、`created_at`。
- 空账本：`last_seq=0` 且 `last_record_digest == genesis_digest`。
- 每次成功追加顺序：写账本 → fsync 账本/目录 → 原子重写锚点（临时文件 + rename +
  fsync 目录）→ fsync。锚点不得超前账本。
- **不自动创建**：门禁/消费绝不自动初始化；仅受控入口显式调用
  `initialize_consumption_ledger(workspace, ledger_id=None, now=None)`。已存在且
  一致则幂等返回；部分/矛盾状态 fail-closed，不重建、不修复。

## 完整性判定（`inspect_ledger(workspace)`，只读）

| 状态 | 情形 | 原因码 |
| --- | --- | --- |
| `uninitialized` | 无锚点、无账本 | `consumption_uninitialized` |
| `intact` | 锚点/账本一致（含空的已初始化账本） | `consumption_intact` |
| `history_lost` | 锚点存在账本缺失；或锚点 `last_seq >` 账本记录数（完整尾部记录被删） | `consumption_history_lost` |
| `inconsistent` | 账本存在锚点缺失；链/JSON/格式/字段损坏；首条 `prev != genesis`；锚点 `last_seq <` 账本记录数；同序尾摘要不符 | `consumption_inconsistent` |
| `busy` | 账本锁被占用 | `consumption_busy` |

不一致一律 fail-closed：只读报告，不自动重建空账本、不自动修锚点。

**威胁模型边界**：本切片只防账本缺失、清空、截断、完整尾部删除、首条 prev 篡改与
锚点/账本不一致；不解决整个 workspace 被恶意回滚/整目录快照回退。

## 持久化顺序与协调器

`AuthorizationCoordinator(workspace, provenance=...).authorize_and_begin(request, *, now)`
持有消费账本排他锁，按不可交换顺序执行：

> **可信时间（`now`）**：可信控制入口应传入零参 callable（可信时钟）或带时区 datetime（确定性测试）。
> coordinator **在取得排他锁之后**调用 `resolve_trusted_now(now)` 采样用于**首次核验**；Intent 后的二次核验
> **再次采样**（距过期极近时若二次发现已过期则拒绝），且该二次采样值同时写入 `consumed_at`（审计时间与最终复核一致，
> 供 M6 独立复算）。`now` 为 `None`（或 callable 返回 `None`）一律拒绝、不回退系统时间。锁等待期间过期不会被旧时间掩盖。
> **真实执行路径必须传动态可信时钟（零参 callable）；固定 datetime 仅限确定性测试。**

1. **重新核验**：调用门禁全量检查（含 Session–Run 绑定、审批 v2
   `execution_object_digest` 重算比对、有效期/已消费检查），使用锁内已读取的
   账本状态；
2. **持久化 Dispatch Intent**（`run-state/intents.jsonl`，同一确定性
   `dispatch_request_id`）；已有 unconsumed intent 时拒绝（`intent_already_exists`），
   不自动派发；
3. **持久化 `consumed`**（v2 账本，绑定原 `dispatch_request_id` 与
   `execution_object_digest`，随后同步锚点）；
4. **持久化 `send_started`**（`run-state/dispatch-events.jsonl`）；
5. 返回 `AuthorizedExecution`，由 `molt/isolated_executor.py` 执行（D5）并记录终态。

首次门禁拒绝 → `ConsumptionDenied(reason=...)`（`approval_consumed`
/冲突为 `ConsumptionConflict`），不写入。Intent 持久化后复核门禁和账本，失败时保留原 Intent。
账本短写回滚。消费落盘后即使锚点发布失败也不截断已落盘记录，后续检查拒绝不一致状态。
协调器在 `send_started` 前再次核对消费与关联材料。并发消费者有限等待排他锁（最多 5 秒），
同一审批的竞争者在获锁后得到 `approval_consumed`，锁超时返回 `consumption_busy`。

## 已知限制（实现阶段确认）

- **跨文件一致性范围**：门禁与 `recover_authorization` 对账本记录做**当前 run** 范围的跨文件交叉校验
  （本条消费记录 ↔ 当前 approval / intent / dispatch-events / session-binding / 锚点）；其他 run 的消费记录
  即使与其引用矛盾，也只在该 run 被检查时报告，不阻断无关 run；账本整体仍做哈希链/锚点/格式/唯一性校验，
  且无关 run 的异常不得导致当前 run 的审批被重复消费。全局一致性审计留给独立审计/故障诊断/M6 证据验收。
- **`intent_unconsumed` 窗口保守拒绝**：Intent 已持久化但尚未消费时，再次调用协调器/门禁会以
  `intent_already_exists` 保守拒绝；不提供自动或受控续接入口，该 run 需人工处置（不释放、不重建、不换 ID）。
  这比 D3 表格的“重新核验”更保守，符合“宁可损失一次执行机会”的原则；“人工处置”不允许人工删除 Intent、
  重置账本或绕过门禁。

## 只读恢复（`recover_authorization(workspace, run_id, *, scope=None)`）

**纯只读**：不写任何文件、不释放审批、不补写、不重放、不执行。状态：

| status | 含义 |
| --- | --- |
| `no_intent` | 尚未建立执行意图 |
| `intent_unconsumed` | 有 Intent 未消费，需重新核验，不得自动派发 |
| `consumed_not_started` | 已消费未 `send_started`，保留原身份，不释放审批 |
| `possibly_sent_unknown` | 已 `send_started` 无终态 → `unknown/possibly_sent` |
| `terminal` | 返回原终态（`terminal_status`）及证据 |
| `inconsistent` | 账本完整性失败、跨文件矛盾（`intents`/`events`/`consumptions`/`approvals`/`session-bindings`）或缺记录 |

恢复会核对原 `dispatch_request_id`、当前 Session/Checkpoint、Binding、Descriptor、消费时有效期和重算的执行对象摘要。矛盾时 `reason_code=authorization_inconsistent`，`issues` 给出具体原因。

返回恒带 `read_only=True`、`auto_execute=False`、`release_approval=False`、
`dispatch_authorized=False`、`execution_authorized=False`、`execution_proof=False`。
原则：宁可损失一次执行机会，也不能因恢复歧义产生第二次未经授权的执行。

## 异常层级

`ConsumptionError(ValueError)` → `ConsumptionInvalid`、`ConsumptionStateError`
（带 `reason_code`/`status`）、`ConsumptionBusy(ConsumptionStateError)`、
`ConsumptionLimit`、`ConsumptionDenied`（带 `reason`/`decision`）、
`ConsumptionConflict(ConsumptionDenied)`、`ConsumptionIncomplete`。

## 测试命令

```bash
TMPDIR=/tmp/molt-t PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD \
  python -m pytest -q -p no:cacheprovider tests/test_consumption.py
```
