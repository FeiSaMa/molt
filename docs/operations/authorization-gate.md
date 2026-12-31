# Runtime Authorization Gate（M5-S3a，纯离线只读）

`molt/authorization_gate.py` 实现 [ADR-0041](../decisions/0041-m5-s3-runtime-enforcement.md)
（Accepted，2026-12-31）的 **S3a Runtime Authorization Gate**。本切片纯离线、不执行、
不派发、不消费审批、不写任何文件；只把 Session/Checkpoint、Run Binding、Snapshot
引用视图、Execution Descriptor、当前权限规则、持久化审批与只读消费账本串成一个
可复算的执行前门禁判定。

本切片只授权 S3a 本地实现；S3b（一次性授权消费与隔离执行边界）、S3c（外部 Harness
接线）与 S3d（故障注入/恢复验收）均未授权，本模块不提供任何执行或消费写入能力。

## API

```python
from datetime import UTC, datetime
from pathlib import Path
from molt.authorization_gate import evaluate

result = evaluate(
    request={
        "subject_id": "agent-1",            # 首尾不得有空白
        "session_id": "sess-11111111-1111-4111-8111-111111111111",
        "checkpoint_id": "chk-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",  # 必填
        "run_id": "run-1",
        "action": "fs.read",               # 仅 fs.read / fs.write
        "resources": ["workspace:src/a.txt"],  # 非空 workspace:<rel>
        "run_ref": None,                   # 可空
        "approval_id": "apr-11111111-1111-4111-8111-111111111111",
        "rules": [...],                    # 当前策略规则集（唯一可信来源）
        "snapshot_material": {             # 必填，三个字段齐全
            "snapshot": "sha256:...",
            "content_digest": "sha256:...",
            "snapshot_committed": True,
        },
        # 可选断言字段：若提供且不等于由 rules 计算的 policy_digest → 拒绝
        # "policy_digest": "sha256:...",
    },
    workspace=Path("/absolute/private/workspace"),
    now=datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC),  # 必须显式传入
)
```

- `evaluate(request, *, workspace, now) -> dict`。
- `now` **必须由可信控制入口显式传入**，无默认值，必须是 tz-aware `datetime`
  （支持非 UTC 带时区时间，内部归一化为 UTC）；`request` 中禁止自带
  `now`/时间字段（任何未知字段均判 `request_invalid`）。
- 调用参数/编程错误抛 `GateInvalid(AuthorizationGateError, ValueError)`：
  仅用于 `workspace` 非绝对路径、`now` 缺失/非 `datetime`/naive 等。
- state 缺失、损坏、锁忙、无法核验一律返回 **denied 结果**，不抛未捕获异常。
- 模块只使用标准库与既有 M5 只读 sidecar API，不导入 kernel client、versioning、
  project_cli、subprocess、socket、网络或 adapter；为派生 `dispatch_request_id`
  只调用 `molt.run_intent.derive_dispatch_request_id`（纯函数，无写盘）。
  **零写入**：不建目录、不建文件、不改 state、不回写审批记录、不写消费账本。

### request 字段

必填键：`subject_id`、`session_id`、`checkpoint_id`、`run_id`、`action`、
`resources`、`approval_id`、`rules`；且必须提供 `snapshot_material`。
可选键：`run_ref`（可空/省略）、`policy_digest`（可选断言）。
其他键（包括 `now`、`scope` 等）一律 `request_invalid`。

- `snapshot_material` 在 `run_binding` 检查中校验，缺失/部分/类型非法返回
  `binding_*` 原因码（见下表），不存在任何 partial 允许路径。
- `subject_id` / `session_id` / `approval_id` / `checkpoint_id` / `run_ref`：安全文本
  （非空、无控制字符、≤400 字符）；`subject_id` 额外拒绝首尾空白
  （`value != value.strip()` → `request_invalid`）；`run_id` 同 M4 Binding 规则
  （≤200、无控制字符、无首尾空白）；`action` 仅 `fs.read` / `fs.write`。
- `checkpoint_id` 必填：checkpoint 必须存在且属于该 `session_id`，并且其
  `workspace_snapshot` 非空且等于 Binding 的 `snapshot`（也与
  `snapshot_material.snapshot` 一致）。
- `resources`：1–256 个 `workspace:<rel>`，按 `permissions.normalize_resource` 词法
  规范化，拒绝重复；门禁按排序后的规范化集合计算摘要和判定（与 `ApprovalStore`
  的规范化/排序一致）。
- `rules`：当前策略规则列表，原样交给 `permissions.evaluate` 完整校验；
  非法/歧义由权限检查判 `permission_invalid`。
- `policy_digest`（可选）：若提供必须是 tagged sha256 摘要，否则 `request_invalid`；
  若提供且不等于由 `rules` 计算的 `policy_digest` → `policy_digest_mismatch`。
  **`rules` 仍是唯一可信来源**，请求里的 `policy_digest` 不能替代规则计算。
- `snapshot_material`（必填）：映射键集合必须**精确等于** `snapshot`、`content_digest`
  （tagged sha256 摘要）与 `snapshot_committed`（bool）；缺失 → `binding_material_missing`，
  缺字段 → `binding_material_incomplete`，类型/未知字段非法 → `binding_material_invalid`。
  值必须与 Binding 一致（`binding_snapshot_mismatch` /
  `binding_content_digest_mismatch` / `binding_snapshot_not_committed`），并且按 M4
  `RunBindingStore.verify` 语义必须返回 `PASS`（非 `PASS` → 拒绝）。

### 返回结构

```python
{
    "allowed": bool,
    "reason": str,                # 顶层原因码；允许时为 gate_passed_ready_for_s3b
    "checks": [{"name": str, "passed": bool, "reason": str}, ...],
    "subject_id": str | None,
    "session_id": str | None,
    "run_id": str | None,
    "approval_id": str | None,
    "snapshot": str | None,       # binding.snapshot（读取 Binding 后填充）
    "scope": str | None,          # binding sidecar 的唯一 scope
    "binding_record_digest": str | None,
    "descriptor_record_digest": str | None,
    "dispatch_request_id": str | None,
    "policy_digest": str | None,  # 权限判定成功后可算
    "request_digest": str | None, # 权限判定成功后可算
    "execution_authorized": False,
    "dispatch_authorized": False,
    "execution_proof": False,
}
```

- 任一检查失败立即停止并返回 `allowed=False`、`reason=<失败原因码>`；`checks`
  只包含已执行的检查，最后一项是失败项。
- `allowed=True` 的 `reason` 固定为 `gate_passed_ready_for_s3b`，含义仅为
  **“已通过门禁、可进入 S3b”**，不表示执行已授权、派发已授权、审批已消费或已执行。
- 三个授权/证明布尔值在成功与失败结果中都恒为 `False`。
- `binding_record_digest` 为 Binding 记录的 canonical 行摘要
  （`"sha256:" + sha256(canonical_json(record) + "\n")`），与 `run_descriptor` 记录中
  `binding_record_digest` 字段及 `run_intent` 的 `_line_digest(binding)` 同构；
  `descriptor_record_digest` 为 Descriptor 记录的 canonical 行摘要，与
  `run_intent` 意图记录中的 `descriptor_record_digest` 字段同构
  （Descriptor 记录本身不存自摘要，故字段名沿用意图记录命名）。
- `dispatch_request_id` 由 `run_intent.derive_dispatch_request_id(scope, run_id)`
  派生（确定性、无写盘）；`scope` 来自只读读取的 binding sidecar。

## 检查顺序与原因码

| # | check name | 条件 | 失败原因码 |
| --- | --- | --- | --- |
| 1 | `request` | 字段形状、类型、未知/时间字段、资源规范化、`policy_digest` 格式、`subject_id` 首尾空白 | `request_invalid` |
| 2 | `session` | Session 存在且有效；`checkpoint_id` 必填，checkpoint 须存在且属于该 Session | `session_invalid`、`session_not_found`、`session_busy`、`session_corrupt`、`checkpoint_invalid`、`checkpoint_not_found`、`checkpoint_session_mismatch` |
| 3 | `run_binding` | 从 `run-state/bindings.jsonl` 只读取得唯一 scope，经 `RunBindingStore.get` 完整校验 `run_id` 存在有效 Binding；必填 `snapshot_material` 三字段齐全、类型合法、与 Binding 一致且 `RunBindingStore.verify` 为 `PASS` | `binding_invalid`、`binding_not_found`、`binding_busy`、`binding_corrupt`、`binding_material_missing`、`binding_material_incomplete`、`binding_material_invalid`、`binding_snapshot_mismatch`、`binding_content_digest_mismatch`、`binding_snapshot_not_committed`、`binding_material_mismatch` |
| 4 | `checkpoint_snapshot` | checkpoint 的 `workspace_snapshot` 必须非空且等于 Binding 的 `snapshot`（也与 `snapshot_material.snapshot` 一致） | `checkpoint_snapshot_missing`、`checkpoint_snapshot_mismatch` |
| 5 | `snapshot_reference` | `SnapshotReferenceManager(workspace, scope).lookup(binding.snapshot)` 必须为 `referenced` 且来源引用包含当前 `run_id` 与该 snapshot | `snapshot_reference_invalid`、`snapshot_reference_indeterminate`、`snapshot_reference_unreferenced`、`snapshot_reference_mismatch` |
| 6 | `descriptor` | `ExecutionDescriptorStore.evaluate(run_id)` 为 `available`，descriptor 存在、`run_id`/`scope` 与 Binding 一致且 `binding_record_digest` 等于当前 Binding 记录行摘要；关联唯一有效 Binding | `descriptor_invalid`、`descriptor_not_found`、`descriptor_binding_mismatch`、`descriptor_corrupt`、`descriptor_busy`、`descriptor_indeterminate`、`descriptor_unavailable` |
| 7 | `permission` | 用当前 `rules` 调 `permissions.evaluate`：仅 `ask` 继续；若请求提供 `policy_digest` 须等于规则计算结果 | `permission_invalid`、`policy_digest_mismatch`、`permission_denied`、`permission_allow_not_authorized` |
| 8 | `approval` | `ApprovalStore.get` 存在且最新状态 `approved`；先判过期（stored pending 且 `now >= expires_at`、stored denied(expire)、approved 且 `now >= expires_at` → `approval_expired`）；`policy_digest`、`request_digest` 与本次一致；`approver_id` 合法（无首尾空白）且 NFKC 规范化后 ≠ `subject_id` | `approval_invalid`、`approval_not_found`、`approval_busy`、`approval_corrupt`、`approval_pending`、`approval_denied`、`approval_expired`、`approval_policy_mismatch`、`approval_request_mismatch`、`approval_approver_invalid`、`approval_self_approved` |
| 9 | `consumption` | 只读检查 `<workspace>/permission-state/consumptions.jsonl` | `approval_consumed`、`consumption_unknown`、`consumption_busy` |

通过时各 check 的 `reason` 分别为：`request_valid`、`session_valid`、
`binding_valid`、`checkpoint_snapshot_match`、`snapshot_referenced`、
`descriptor_available`、`permission_ask`、`approval_valid`、`consumption_clear`。

### 关键语义说明

- **scope 获取**：Binding v1 的 sidecar 是单 scope 的，每条记录都带 `scope`。门禁以
  只读、无 symlink、权限校验方式读取 `bindings.jsonl` 第一行取得候选 scope，再完全
  依赖 `RunBindingStore` 校验完整链、记录与 scope 一致性；读取失败按
  `binding_not_found` / `binding_corrupt` / `binding_busy` 拒绝。
- **Session↔Run 关联限制（Binding v1）**：Binding v1 记录**没有 `session_id` 字段**，
  因此门禁无法从 Binding 本身证明它属于某个 Session。当前唯一可核验关联是
  **checkpoint.workspace_snapshot == binding.snapshot**（且 checkpoint 属于请求的
  session_id）；本门禁要求该等式成立且 checkpoint 的 `workspace_snapshot` 非空。
  已知限制：两个不同 Session 各自拥有相同 `workspace_snapshot`（同一 snapshot）的
  checkpoint 时，门禁无法区分它们，Binding 本身也不能证明 Session 归属。本切片不
  夸大这一点，也不声称建立了独立身份认证或完整 Session 关联。
- **Snapshot 引用视图**：`run_reference.lookup` 只有 `referenced`、`unreferenced`、
  `indeterminate` 三值（没有“已回收”状态）。门禁要求 `referenced` 且包含该 `run_id`；
  `unreferenced`（例如活动 Binding 未被引用，状态不一致）与 `indeterminate`（损坏或锁忙）
  都 fail-closed 拒绝。
- **D1 有效期与可信时间**：门禁只接受调用方注入的 tz-aware `now`；`now < expires_at`
  才算未过期，`now == expires_at` 视为过期（`approval_expired`）。过期**不回写、不翻转**
  原 `APPROVED` 记录，只报告不可用；审批状态与当前可用性分离。过期原因码优先于状态
  细分：存储 `pending` 但 `now >= expires_at` 报 `approval_expired`；存储
  `denied(deny_reason="expire")` 报 `approval_expired`（`denied(reject/cancel)` 仍报
  `approval_denied`）。
- **自批与身份变体**：门禁拒绝 `subject_id` 与 approved 记录的 `approver_id` 首尾空白；
  比较 approver 与 subject（请求主体及审批记录主体）时先做
  `unicodedata.normalize("NFKC", ...)`，相等即判 `approval_self_approved`。
  `ApprovalStore.decide` 具有同等严格性：approver 首尾空白或 NFKC 后等于主体 →
  `PermissionInvalid`。注：存储链校验（`ApprovalStore.get` 的 `_validate_record`）会先以
  `PermissionCorrupt` 拒绝带首尾空白或 NFKC 后与主体相等的 `approver_id`（及 denied(reject) 同理），
  因此篡改记录通常表现为 `approval_corrupt`；门禁自身的显式自批/空白检查是纵深防御。
- **摘要规则**：`policy_digest` 来自 `permissions.evaluate`；`request_digest` 按
  `permissions._make_request_digest` 同规则计算（复用该函数，字段为
  `subject_id/session_id/action/resources/run_ref/policy_digest`，resources 为排序后的
  规范化列表），与 `ApprovalStore` 记录的 `request_digest` 一致。
- **`run_ref` 一致性**：审批记录的 `run_ref` 必须与请求一致，否则
  `approval_request_mismatch`。
- **`policy_digest` 请求字段**：仅作为可选一致性断言；不匹配返回
  `policy_digest_mismatch`，规则本身始终以 `rules` 重新计算。

## D2：权限判定 × 审批 × 执行门禁（首版保守范围）

| 权限判定 | 审批 | 门禁结果 |
| --- | --- | --- |
| `deny` | 任意 | 拒绝（`permission_denied`） |
| `ask` | 无 | 拒绝（`approval_not_found`） |
| `ask` | pending（未过期） | 拒绝（`approval_pending`） |
| `ask` | pending（已过期）或 denied(expire) | 拒绝（`approval_expired`） |
| `ask` | denied（reject/cancel） | 拒绝（`approval_denied`） |
| `ask` | approved 且过期 | 拒绝（`approval_expired`） |
| `ask` | 已消费 | 拒绝（`approval_consumed`） |
| `ask` | 有效 `APPROVED` 且其余前置条件全部通过 | 允许进入 S3b（`gate_passed_ready_for_s3b`） |
| `allow` | 不适用 | 首版不授权（`permission_allow_not_authorized`） |

`allow` 只是策略允许，不是执行授权；`APPROVED` 也不等于执行授权或已消费。

## 消费账本只读契约（writer = S3b）

- 路径：`<workspace>/permission-state/consumptions.jsonl`。
- 目录 `0700`、文件 `0600`、仅当前用户所有、单链接；拒绝 symlink/路径替换/不安全权限；
  缺失目录或缺失文件 = 无消费记录（继续放行）。
- 每行 canonical JSON（键排序、UTF-8、无多余空格）+ LF；独立哈希链：
  `seq` 从 1 连续，首行 `prev: null`，后续 `prev` 为前一行含 LF 的 SHA-256 十六进制。
- 每行键集合精确为：
  `format`（恒为 `molt.approval-consumption/1`）、`approval_id`、
  `dispatch_request_id`、`consumed_at`（UTC ISO 8601）、`policy_digest`、
  `request_digest`、`binding_record_digest`（tagged sha256，与门禁校验的
  `binding_record_digest` 同一定义）、`seq`、`prev`。
- 门禁只读校验：文件存在但损坏、截断、非 canonical、链断/`seq` 不连续、字段非法、
  同一 `approval_id` 出现多条有效消费、或读取时路径不安全 → `consumption_unknown`
  拒绝（fail-closed）；读取锁忙 → `consumption_busy` 拒绝；命中本次 `approval_id` →
  `approval_consumed` 拒绝；全部有效且未命中 → 通过（`consumption_clear`）。
- 命中当前 `approval_id` 的记录还必须与本轮门禁结果一致：`dispatch_request_id`（格式须为
  `dreq-<64hex>`）、`policy_digest`、`request_digest`、`binding_record_digest` 任一不一致 →
  `consumption_unknown`（fail-closed）；仅“未命中当前 `approval_id`”的记录不比较这些摘要，
  但仍做完整结构/链校验（含 `dispatch_request_id` 格式）。
- **S3a 不写消费账本、不消费审批、不创建任何文件**；消费与持久化顺序由 S3b 实现
  （ADR-0041 D3）。

## 非声明与限制

- 不声明执行授权、派发授权、执行证明或审批已消费；门禁通过只是可进入 S3b。
- 不实现 S3b：一次性消费、Dispatch Intent 协调、崩溃恢复、隔离边界、TOCTOU/symlink
  真实防护、沙箱。
- 不实现 S3c/S3d：外部 Harness 接入、回执、故障注入与端到端验收。
- 不提供独立身份认证；`subject_id`/`approver_id` 来自可信入口；资源规范化仅为词法
  比较；Binding v1 无 `session_id`，Session↔Run 关联仅能经
  `checkpoint.workspace_snapshot == binding.snapshot` 证明，不同 Session 的同 snapshot
  checkpoint 无法区分属已知限制。
- 不调用 kernel/versioning 校验 Snapshot 内容真实性或 commit 状态；哈希链只发现本地
  记录不一致、断链与部分行，不能检测整链重写或完整尾部截断。
- 本切片不代表 M5-S3、M5 或 Phase 2 完成。

## 测试命令

```bash
mkdir -p /tmp/molt-t
TMPDIR=/tmp/molt-t PYTHONDONTWRITEBYTECODE=1 \
uv run --python 3.12.13 --extra dev pytest -q \
  tests/test_authorization_gate.py tests/test_permissions.py tests/test_session_state.py
```
（`TMPDIR` 使用短路径，避免 Unix socket 路径超过约 108 字节；若本机需要真实 kernel，按 `CONTRIBUTING.md` 设 `MOLT_KERNEL_BIN`。）
