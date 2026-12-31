# 持久化执行回执（M5-S3c 第 4 步基础）

`molt/execution_receipt.py` 落实 [ADR-0043 D4](../decisions/0043-m5-s3c-opencode-wiring.md) 的本地账本和只读核验。S3c 已合并 `0e18434`，[OpenCode 无模型接线](opencode-wiring.md) 已调用本模块，ThinkPad 真实 bwrap+OpenCode 无模型验收已完成；S3d 已合并 `89388cd`（PR #184），M5-S3 CLOSED（2026-12-31，[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。真实模型调用/外部副作用仍未授权。探测失败时 sandbox_receipt_ref 引用失败观察，缺少进程退出码或输出摘要不能通过一致性核验。回执只记录观察，不授予执行或重放权限。

## 存储与接口

工作区传绝对路径。`run-state/execution-receipts.jsonl` 与 `run-state/execution-evidence.jsonl` 分别按 canonical JSON + LF 追加。
目录和普通文件须归当前用户所有，分别为 `0700` 和 `0600`，拒绝符号链接和文件多重硬链。
非阻塞 flock 保护读写，写入持有排他锁，在锁内验证全链和唯一性。每行含 LF 最多 64 KiB，最多 10,000 行、64 MiB。
写后 fsync 文件与目录并完整读回，短写或校验失败尝试截断回原长度。损坏时拒绝读写，不修复或自动重建。内部链无法识别完整后缀删除或全链重写，需另有可信检查点。

- 接线先调用 `record_evidence(workspace, dispatch_request_id, sandbox_receipt, observation_digest)`，再写执行回执。证据行含 `format=molt.execution-evidence/1`、`dispatch_request_id`、`sandbox_receipt`、`observation_digest`、`seq`、`prev`，同 dispatch 同载荷幂等，异载荷冲突。`get_evidence(workspace, dispatch_request_id)` 只读，缺失返回 `None`。两次追加没有共同原子提交点，只有证据行时不能报告成功或重新执行。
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
| `sandbox_receipt_ref` | 不可空，引用[隔离回执](os-sandbox.md)。从证据账本按 dispatch 取出材料，删除同名引用后用 canonical JSON 重算摘要，与两处引用比对。缺失、损坏或不匹配均拒绝。 |
| `status`、`exit_code` | completed、failed、cancelled 对照同名终态。unknown 表示未确认，核验拒绝。退出码为整数，null 表示未观察到。completed 要求 0。 |
| `started_at`、`finished_at` | UTC ISO 8601，开始时间必填，核验要求 `send_started.created_at ≤ started_at ≤ finished_at ≤ terminal_recorded.created_at`。结束为 null 表示未观察到结束。 |
| `output_digest` | 输出摘要。null 表示缺少可复算摘要，空输出也应计算摘要。 |
| `evidence_refs` | 最多 256 个摘要的数组，核验须含消费行与 Intent 行的 tagged SHA-256（含 LF）。OpenCode 接线还须含描述符的 task 摘要与独立证据行里的观察摘要。矩阵从脱敏观察重算后比对。空数组表示缺证据。 |
| `provenance` | synthetic 或 live，须与 Intent 和终态来源一致。模拟用 synthetic。 |

沙箱材料仅保存 bwrap 后端及版本、配置与 argv 摘要、开始与结束时间、退出码、超时秒数及标志、stdout/stderr 摘要、组合输出摘要和引用。核验时重算组合摘要，对照执行回执时间、退出码和输出。未获得进程结果时只存后端、固定原因与详情代码及引用，不能通过完整核验。

`completed` 缺结束时间、输出摘要或证据时拒绝入账。其余状态允许保留这些缺失观察，核验时仍拒绝。只读核验不读取外部证据正文，不证明输出真实性。独立验收仍须按引用复算输入、隔离配置、输出及其他证据。

**不得保存 API Key、认证凭据、原始环境、命令行或输出正文。** 只接收固定键、受限标识符、枚举及摘要等类型。所有 ID 和引用字段均检查敏感词（包括 api_key、token、secret、password、passwd、credential、cookie、private_key、auth、bearer 等）。拒绝未定义字段及任意文本证据。调用方必须使用无敏感内容的标识符，格式检查无法识别伪装成普通 ID 或摘要的凭据。
