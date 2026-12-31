# M5-S3d 组合验收与独立复算

2026-12-31，[ADR-0044](../decisions/0044-m5-s3d-acceptance.md) 已接受。S3c 已合并于 `0e18434`。
`work/m5-s3d-acceptance` 上的 S3d 本地实现 **IN PROGRESS**，未合并。M5-S3 仍为 **PARTIAL**，整体验收待定。

## 覆盖与实跑状态

[测试](../../tests/test_s3d_acceptance.py)与[矩阵脚本](../../scripts/s3d_acceptance.py)使用独立的合成工作区。下表的 Router 结果来自矩阵实跑。ThinkPad 全矩阵待主循环重跑，S3c 四步历史结果只适用于原版本。

| 项目 | 测试名 | 脚本入口与判据 | Router |
|---|---|---|---|
| V1 策略变化 | `test_v1_replaced_ask_policy` | `drift(policy)` 更换规则后仍为 ASK，门禁与协调器均以 `approval_policy_mismatch` 拒绝，工作区零写入 | GOVERNANCE_PASS |
| V2 Snapshot 漂移 | `test_v2_snapshot_drift` | `drift` 换入重算过的合成 Snapshot，另测单独修改 snapshot、content_digest、checkpoint，拒绝并保持零写入 | GOVERNANCE_PASS |
| V3 并发消费 | `test_v3_competing_consumers` | `race` 分别让四线程、四个 spawn 进程竞争同一审批。每组一人成功，三人收到 `approval_consumed`，仅一条消费、一个完成终态、一次合成写入 | GOVERNANCE_PASS |
| V4 崩溃窗口 | `test_v4_crash_windows` | `crash` 在子进程用 `os._exit(73)` 中断，父进程用原 Run 和派发 ID 检查只读恢复、消费、事件、合成副作用及不可重开性 | GOVERNANCE_PASS |
| V5 结果未知 | `test_v5_unknown_never_replayed`、`test_v5_v8_real_opencode` | `harness(interrupt)` 要求观察到真实 CLI 启动和事件流连接后中断。`unknown` 核对 unknown 回执、possibly_sent、无终态、无重放 | SANDBOX_UNAVAILABLE |
| V6 未验证能力 | `test_v6_unverified_capabilities` | `negative` 对 query_by_request_id、idempotent_replay、confirm_not_dispatched、cancel 分别返回 `capability_unverified` | GOVERNANCE_PASS |
| V7 资源不一致 | `test_v7_resource_mismatch`、`test_v7_replacement_at_pin` | `negative` 检查读写错配、越界、软硬链接、多余配置、替换源。单测另在导出期间变更源树、私有副本或工作目录，检查消费前拒绝与外部哨兵不变 | GOVERNANCE_PASS |
| V8 回执关联 | `test_v8_standalone`、`test_v8_rewritten_evidence`、`test_v8_missing_or_truncated`、`test_v8_reanchored_consumption_still_bound_by_receipt`、`test_v8_matching_forged_execution_digests`、`test_v5_v8_real_opencode` | `harness` 对 read_snapshot_digest 和 approved_write 分别检查真实完成与 `independent` 复算 PASS | SANDBOX_UNAVAILABLE |

Router 的 bwrap 0.13.1 返回 `backend_setup_failed`，自检与子进程隔离未通过。`test_router_matrix_no_sandbox` 检查这种情况下的分层与退出码。V1/V2 走门禁和协调器，V3/V4 只使用真实协调器和合成副作用，V6/V7 只走离线预检。具备真实运行条件时 V1/V2/V6/V7 还会经过接线入口。治理层拒绝无法证明 OS 隔离。V5/V8 在 Router 上只有合成单测证据，真实用例保留 integration 标记并跳过。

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

1. 从 `task.json` 和 `snapshot/` 重建固定任务与树摘要。按 UTF-8、键排序、无多余空白、非 ASCII 原文重编码 JSON，逐字节检查规范形式。对象摘要使用 SHA-256，JSONL 行摘要包含末尾 LF。检查各账本格式、行数、序号及 prev。
2. 从 `session-state/` 的 sessions、checkpoints 和 `run-state/` 的 bindings、descriptors、session-bindings 重建身份及绑定。由固定规则、请求和绑定重新计算 policy、request 以及 `execution_object_digest`。由域 `molt.dispatch-request-id/1`、scope 和 Run ID 推导 `dispatch_request_id`。
3. 检查 `permission-state/approvals.jsonl` 的申请与批准、时序和有效期。用 `consumption-anchor.json` 的 ledger_id 重新计算 genesis，检查 `consumptions.jsonl` 的首行 prev、序号和锚点末端摘要。关联 `intents.jsonl` 与 `dispatch-events.jsonl` 的 send_started 和完成终态。
4. 根据任务推导 argv，校验 `execution-evidence.jsonl` 的沙箱字段。从流摘要复算 output_digest，移除自引用字段后复算 `sandbox_receipt_ref`。矩阵另存脱敏观察对象 `observation.json`，供复算观察摘要。逐项核对 `execution-receipts.jsonl` 中的身份、资源、时间、退出码及 Intent、消费、任务和观察引用。

取一次有完整 V8 证据的报告，将下方路径替换为该报告中的 workspace。每个任务单独验证，退出 0 表示关联一致，1 表示 FAIL，报告给出 `failed_check`。

```bash
root=/tmp/molt-t/molt-s3d-实际目录名
for task in read_snapshot_digest approved_write; do
  PYTHONDONTWRITEBYTECODE=1 python3 -I -S -B scripts/s3d_independent_verify.py "$root/V8/$task" || exit 1
done
```

单测覆盖缺失、截断、重复、字段篡改、改消费后重锚，以及同时改写三份执行对象摘要并修补链和回执引用。合成观察的 `harness_evidence=unverified` 仅能证明复算逻辑工作。矩阵还要求真实接线验证和 `real_opencode` 标记。

## 边界与非目标

验证器限于本矩阵的单 Run 已完成读写。临时挂载路径、原始日志流和执行制品未随证据保存，相关配置、流和制品摘要只能按已有材料核对关联。局部哈希链无法证明执行真实性，也无法排除整套证据被一致替换。导出前后复核只检测检查时可见的漂移，派发仍限私有副本。无真实模型、外部业务副作用、生产故障注入、冻结契约修改或跨系统恰好一次保证。
