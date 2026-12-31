# M5-S3d 组合验收与独立复算

2026-12-31，[ADR-0044](../decisions/0044-m5-s3d-acceptance.md) 已接受。S3c 已合并于 `0e18434`，ThinkPad 四步验收已完成。
S3d 已合并（PR #184 → `89388cd`，CI 7/7）；**M5-S3 已 CLOSED**（2026-12-31，见[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。

## 覆盖与实跑状态

[测试](../../tests/test_s3d_acceptance.py)与[矩阵脚本](../../scripts/s3d_acceptance.py)使用独立的合成工作区。七文件指 `test_s3d_acceptance`、`test_opencode_wiring`、`test_consumption`、`test_authorization_gate`、`test_execution_receipt`、`test_permissions`、`test_session_run`。以下区分 DSH 复核修复前后的版本。

- **ThinkPad（修复前 `c927868`）**　七文件 `308 passed, 0 skipped`；无模型矩阵退出 0，8 项符合预期，含 V5 中断与 V8 读写；证据 `~/.local/state/molt/work/2026-12-31-s3d-thinkpad/matrix.json`。
- **ThinkPad（修复后 `6c2ad86`）**　七文件 `325 passed, 0 skipped`；无模型矩阵退出 0，8 项全部符合预期（V2 含 `silent_drift`/`rebind`，V8 含 `adapter_ref`/`executor_ref` 独立复算与 `linked_only` 标注）；证据 `~/.local/state/molt/work/2026-12-31-s3d-thinkpad/matrix-final.json`。
- **Router**　修复前七文件 `302 passed, 6 skipped`，修复后 `319 passed, 6 skipped`。两次矩阵均退出 1，V1–V4、V6、V7 为 `GOVERNANCE_PASS`，V5、V8 为 `SANDBOX_UNAVAILABLE`。下表列出修复后覆盖。

| 项目 | 测试名 | 脚本入口与判据 | Router |
|---|---|---|---|
| V1 策略变化 | `test_v1_replaced_ask_policy` | `drift(policy)` 更换规则后仍为 ASK，门禁与协调器均以 `approval_policy_mismatch` 拒绝，工作区零写入 | GOVERNANCE_PASS |
| V2 Snapshot 漂移 | `test_v2_snapshot_drift`、`test_v2_silent_drift`、`test_v2_rebind` | `drift` 覆盖更换 Snapshot、单改 snapshot、content_digest、checkpoint 及只改实际树的静默漂移。拒绝时工作区零写入。独立 `rebind` 变体验证旧 Run 绑定冲突、新 Run 绑定成功 | GOVERNANCE_PASS |
| V3 并发消费 | `test_v3_competing_consumers` | `race` 分别让四线程、四个 spawn 进程竞争同一审批。每组一人成功，三人收到 `approval_consumed`，仅一条消费、一个完成终态、一次合成写入 | GOVERNANCE_PASS |
| V4 崩溃窗口 | `test_v4_crash_windows` | `crash` 在子进程用 `os._exit(73)` 中断，父进程用原 Run 和派发 ID 检查只读恢复、消费、事件、合成副作用及不可重开性 | GOVERNANCE_PASS |
| V5 结果未知 | `test_v5_unknown_never_replayed`、`test_v5_v8_real_opencode` | `harness(interrupt)` 要求观察到真实 CLI 启动和事件流连接后中断。`unknown` 核对 unknown 回执、possibly_sent、无终态、无重放 | SANDBOX_UNAVAILABLE |
| V6 未验证能力 | `test_v6_unverified_capabilities` | `negative` 对 query_by_request_id、idempotent_replay、confirm_not_dispatched、cancel 分别返回 `capability_unverified` | GOVERNANCE_PASS |
| V7 资源不一致 | `test_v7_resource_mismatch`、`test_v7_replacement_at_pin` | `negative` 区分路径穿越的任务形状错误与读写错配、软硬链接、多余配置、替换源的资源拒绝。单测另在导出期间变更源树、私有副本或工作目录，检查消费前拒绝与外部哨兵不变 | GOVERNANCE_PASS |
| V8 回执关联 | `test_v8_standalone`、`test_v8_rewritten_evidence`、`test_v8_missing_or_truncated`、`test_v8_reanchored_consumption_still_bound_by_receipt`、`test_v8_matching_forged_execution_digests`、`test_v8_coordinated_artifact_forgery`、`test_v8_loose_copy`、`test_v8_foreign_owner`、`test_v8_missing_source_fails_closed`、`test_v5_v8_real_opencode` | `harness` 对 read_snapshot_digest 和 approved_write 分别检查真实完成与 `independent` 复算 PASS | SANDBOX_UNAVAILABLE |

Router 的 bwrap 0.13.1 返回 `backend_setup_failed`，自检与子进程隔离未通过。`test_router_matrix_no_sandbox` 检查这种情况下的分层与退出码。V1 与 V2 的显式漂移走门禁和协调器，V3/V4 只使用真实协调器和合成副作用，V6/V7 只走离线预检。具备真实运行条件时 V1/V2 的漂移与 V6/V7 还会经过接线入口。治理层拒绝无法证明 OS 隔离。V5/V8 在 Router 上只有合成单测证据，真实用例保留 integration 标记并跳过。

V2 的 `silent_drift` 只改 `snapshot/input.txt`，请求和绑定不变，门禁仍允许。Router 离线调用导出检查，具备沙箱条件时调用真实接线。两条路径均要求 `denied / resource_mismatch / source_changed`，检查没有消费、Intent 或工作区写入。`rebind` 在另一工作区验证 `RunBindingConflict` 和拒绝前后树一致，再为新 Run 写入并回读新绑定，旧绑定不变。新绑定不授予执行权限。

V7 的 `traversal` 在构造 argv 时抛出 `ValueError`，矩阵记录 `outcome=ValueError`、`reason=invalid controlled task`。其他变体记录 `outcome=denied`、`reason=resource_mismatch`。`detail` 区分 `action_or_resource_mismatch`、`symlink`、`hardlink` 和 `source_changed`。单测另注入导出中途的替换，检查 `source_changed`、`snapshot_changed` 和 `work_changed`。所有拒绝均比较工作区树快照。

V4 的 `before_intent`、`after_intent`、`after_consumed` 依次恢复为 `no_intent`、`intent_unconsumed`、`consumed_not_started`。
`after_send_started` 与 `before_terminal` 均恢复为 `possibly_sent_unknown`，前者没有合成写入，后者已有一次。`after_terminal` 保留完成终态。所有窗口均禁止自动执行、释放审批或补造回执。只读恢复和拒绝前后比较文件系统树。首次 Intent 前只查门禁，之后用同一请求检查协调器拒绝重开。

## 运行与证据

在仓库根用普通账户运行。沿用[无模型接线](opencode-wiring.md)的受信二进制和[沙箱](os-sandbox.md)要求。ThinkPad 需可用的 bwrap、子进程隔离以及允许列表内的 `/usr/bin/opencode` 2.6.7。脚本只依赖 Python 标准库和当前源码，使用 Python 3.11+。

```bash
mkdir -p /tmp/molt-t
PYTHONDONTWRITEBYTECODE=1 python3 scripts/s3d_acceptance.py --workspace /tmp/molt-t
```

每次在仓库外新建 `molt-s3d-*` 私有子目录。标准输出的 `workspace` 指向本次证据根，`matrix.json` 保存相同报告及沙箱探测、分层、拒绝原因和各变体结果。原始状态在 `V编号/变体/` 下。V3 保留 worker 文件，V3/V4 有副作用时保留 `synthetic-effects.jsonl`。子进程由脚本等待回收，超时终止。持久归档时一同保存命令、退出码、解释器版本、源码摘要和测试日志，临时路径可能失效。

退出码 0 要求六项治理检查均为 `GOVERNANCE_PASS`，且 V5/V8 均为 `PASS`。V5 的 PASS 仅表示未知结果处理符合预期。缺沙箱为 `SANDBOX_UNAVAILABLE`，沙箱可用但二进制未验证为 `UNVERIFIED`，判据失败为 `FAIL`。任一未满足时退出 1。Router 本次为 1。新跑矩阵会创建全新的合成审批，不能用于重试旧请求。

## V8 如何独立复算

[独立验证器](../../scripts/s3d_independent_verify.py)只导入标准库。矩阵通过 `-I -S -B` 在独立解释器中调用它，隔离项目导入路径与 site 包。生产者的自检结果、`matrix.json` 和先前的 `verification.json` 均不参与复算。这样可发现生产者和各账本共同引用了同一个错误值的情况。

1. 要求工作区、三个 `*-state` 目录、`snapshot/` 权限为 0700，读取的证据文件为单链接普通文件且权限为 0600。以上属主均须为当前 UID。用静止、私有的证据副本复核。从 `task.json` 和 `snapshot/` 重建固定任务与树摘要。按 UTF-8、键排序、无多余空白、非 ASCII 原文重编码 JSON，逐字节检查规范形式。对象摘要使用 SHA-256，JSONL 行摘要包含末尾 LF。检查各账本格式、行数、序号及 prev。
2. 从 `session-state/` 的 sessions、checkpoints 和 `run-state/` 的 bindings、descriptors、session-bindings 重建身份及绑定。从调用方提供的受信源码根独立读取 `adapters/opencode/**/*.py`（相对该目录的 POSIX 路径，排除缓存目录），以及 `molt/opencode_wiring.py` 和 `molt/os_sandbox.py`（文件名）。分别将路径到文件 SHA-256 裸十六进制的映射做 canonical JSON 哈希，加 `sha256:` 前缀，核对描述符与回执中的 `adapter_ref`、`executor_ref`。由固定规则、请求和绑定重新计算 policy、request 以及 `execution_object_digest`。由域 `molt.dispatch-request-id/1`、scope 和 Run ID 推导 `dispatch_request_id`。
3. 检查 `permission-state/approvals.jsonl` 的申请与批准、时序和有效期。用 `consumption-anchor.json` 的 ledger_id 重新计算 genesis，检查 `consumptions.jsonl` 的首行 prev、序号和锚点末端摘要。关联 `intents.jsonl` 与 `dispatch-events.jsonl` 的 send_started 和完成终态。
4. 根据任务推导 argv，读场景从固定输入复算 `stdout_digest`，校验 `execution-evidence.jsonl` 的沙箱字段。从流摘要复算 output_digest，移除自引用字段后复算 `sandbox_receipt_ref`。矩阵另存脱敏观察对象 `observation.json`，供复算观察摘要。逐项核对 `execution-receipts.jsonl` 中的身份、资源、时间、退出码及 Intent、消费、任务和观察引用。

取一次有完整 V8 证据的报告，将下方路径替换为该报告中的 workspace。`--source-root` 必须指向与本次执行匹配的独立受信源码，示例假定当前工作树仍是该版本。每个任务单独验证，退出 0 表示关联一致，1 表示 FAIL，报告给出 `failed_check`。

```bash
root=/tmp/molt-t/molt-s3d-实际目录名
for task in read_snapshot_digest approved_write; do
  PYTHONDONTWRITEBYTECODE=1 python3 -I -S -B scripts/s3d_independent_verify.py --source-root "$PWD" "$root/V8/$task" || exit 1
done
```

单测覆盖缺失、截断、重复、字段篡改、改消费后重锚，以及同时改写三份执行对象摘要并修补链和回执引用。制品负例用替换后的摘要重建描述符、审批、消费、链、锚点和回执，整套证据能匹配替换源码，用原源码则必须失败。另测缺失源码、宽松权限副本与属主不符。合成观察的 `harness_evidence=unverified` 仅能证明复算逻辑工作。矩阵还要求真实接线验证和 `real_opencode` 标记。

## 边界与非目标

验证器限于本矩阵的单 Run 已完成读写。报告的 `linked_only` 列出仅查格式和关联的摘要。`config_digest` 包含运行时临时目录的绝对路径和按宿主机生成的 bwrap 选项，证据缺少这些原值。两种任务均未保存原始 stderr，写任务未保存 CLI 的原始 stdout 响应字节，写入内容无法推导响应序列化。因此 `stderr_digest` 和写任务的 `stdout_digest` 也无法独立复算。OpenCode 二进制摘要仅核对允许列表。源码比对依赖调用方独立确认源码版本。局部哈希链无法证明执行真实性，也无法排除整套证据被一致替换。导出前后复核只检测检查时可见的漂移，派发仍限私有副本。无真实模型、外部业务副作用、生产故障注入、冻结契约修改或跨系统恰好一次保证。
