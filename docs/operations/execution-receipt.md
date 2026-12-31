# 持久化执行回执（M5-S3c 第 4 步基础）

`molt/execution_receipt.py` 落实 [ADR-0043 D4](../decisions/0043-m5-s3c-opencode-wiring.md) 的本地账本和只读核验。当前 IN PROGRESS，[OpenCode 无模型接线](opencode-wiring.md) 已调用本模块，待 ThinkPad 真实验收。探测失败时 sandbox_receipt_ref 引用失败观察，缺少进程退出码或输出摘要不能通过一致性核验。回执只记录观察，不授予执行或重放权限。

## 存储与接口

工作区传绝对路径。`run-state/execution-receipts.jsonl` 按 canonical JSON + LF 追加。
目录和普通文件须归当前用户所有，分别为 `0700` 和 `0600`，拒绝符号链接和文件多重硬链。
非阻塞 flock 保护读写，写入持有排他锁，在锁内验证全链和唯一性。每行含 LF 最多 64 KiB，最多 10,000 行、64 MiB。
写后 fsync 文件与目录并完整读回，短写或校验失败尝试截断回原长度。损坏时拒绝读写，不修复或自动重建。内部链无法识别完整后缀删除或全链重写，需另有可信检查点。

- `record_receipt(workspace, payload)` 传入下表除 `seq`、`prev` 外的精确字段，返回完整记录。相同 dispatch 同载荷返回原记录，异载荷抛 `ReceiptConflict`。`unknown` 也是不可变观察，不能用第二条覆盖。
- `get_receipt(workspace, dispatch_request_id)` 缺记录返回 `None`，`list_receipts(workspace)` 返回顺序列表，缺账本返回空列表。查询与核验均不创建目录、锁文件或账本。
- `verify_receipt_consistency(workspace, dispatch_request_id)` 对当前 Run 调用 [recover_authorization](consumption.md)，检查消费 v2 及锚点、审批 v2 和重算的执行对象、Session–Run 绑定、Intent、send_started 与 terminal_recorded。再对照回执、描述符制品、来源、终态和证据引用。缺失或矛盾抛 `ReceiptInconsistent`，存储异常同样拒绝。成功返回 `consistent=true`、`status`、`execution_proof=false`、`auto_execute=false` 等。失败终态也可一致，不能据此判为成功。跨文件读取无共同原子事务。
- **执行后写回失败时禁止报告完整验收成功，禁止自动重新执行或换 ID 重试。** 捕获 `ReceiptError`（含 `ReceiptInvalid`、`ReceiptCorrupt`、`ReceiptPersistenceError` 和冲突等），保留原 dispatch，先按原 ID 查询和恢复。写入成功也必须另做核验。账本不主动发起派发或释放审批。

## 字段与缺失语义

以下所有键均必填，缺键、多余键、类型错误均拒绝。摘要与制品引用统一为 `sha256:<64 位小写十六进制>`，`prev` 除外。

| 字段 | 含义及判定 |
|---|---|
| `format`、`seq`、`prev` | 固定 `molt.execution-receipt/1`。存储层生成从 1 连续递增的序号和前一行含 LF 的裸 SHA-256，只有首行 `prev=null`。 |
| `run_id`、`session_id`、`dispatch_request_id`、`approval_id` | 不可空。Run 与审批 ID 限 1–200 位 ASCII 字母数字及点、下划线、连字符，以字母数字开头。Session 为 `sess-<uuid>`，dispatch 为派生的 `dreq-<64 hex>`。 |
| `snapshot_id`、`content_digest`、`binding_record_digest`、`descriptor_digest` | 不可空。固定 Snapshot、内容及绑定行、描述符行摘要，逐项与 Intent 或消费记录比对。 |
| `execution_object_digest`、`policy_digest`、`request_digest` | 不可空，须对应同一消费与审批。 |
| `executor_ref`、`adapter_ref` | 固定制品摘要，不能填版本字符串。仅 adapter 可为 null，表示没有可确认的 Adapter 制品，不能通过一致性核验。 |
| `sandbox_receipt_ref` | 不可空，引用[隔离回执](os-sandbox.md)。须另保存对应脱敏材料供独立复算。 |
| `status`、`exit_code` | completed、failed、cancelled 对照同名终态。unknown 表示未确认，核验拒绝。退出码为整数，null 表示未观察到。completed 要求 0。 |
| `started_at`、`finished_at` | UTC ISO 8601，开始时间必填，结束不得早于开始。结束为 null 表示未观察到结束。 |
| `output_digest` | 输出摘要。null 表示缺少可复算摘要，空输出也应计算摘要。 |
| `evidence_refs` | 最多 256 个摘要的数组，核验须含消费行与 Intent 行的 tagged SHA-256（含 LF）。空数组表示缺证据。 |
| `provenance` | synthetic 或 live，须与 Intent 和终态来源一致。模拟用 synthetic。 |

`completed` 缺结束时间、输出摘要或证据时拒绝入账。其余状态允许保留这些缺失观察，核验时仍拒绝。只读核验不读取外部证据正文，不证明输出真实性。独立验收仍须按引用复算输入、隔离配置、输出及其他证据。

**不得保存 API Key、认证凭据、原始环境、命令行或输出正文。** 只接收固定键、受限标识符、枚举及摘要等类型。敏感键（api_key、token、secret、password、authorization 等）、嵌套对象和任意文本证据均拒绝。调用方必须使用无敏感内容的标识符，格式检查无法识别伪装成普通 ID 或摘要的凭据。
