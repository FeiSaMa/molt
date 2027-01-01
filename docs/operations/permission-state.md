# Permission evaluator and approval store

`molt/permissions.py` 是 M5-S2 的应用层权限判定器与审批 sidecar，依据
[ADR-0040](../decisions/0040-permission-evaluator-approval-store.md)（Accepted，
2026-12-31）实现 Deny-first 判定、三态审批与独立持久化审批存储。

S3b 按 [ADR-0042](../decisions/0042-m5-s3b-consumption-isolation.md) 增加具体执行对象绑定。
审批保存在 `<workspace>/permission-state/approvals.jsonl`。执行前重判、一次性消费和合成
任务执行分别见[门禁](authorization-gate.md)、[消费账本](consumption.md)和[隔离边界](isolated-executor.md)。
`permission-state` 与此前
`project-state`、`run-state`、`session-state` 一样是 `project.json` `files`
的保留路径（保留错误短语 `reserved managed path`）。

`molt/permissions.py` 只使用 Python 标准库，不导入 kernel、`versioning`、
`project_cli`、`run_intent` 或 `session_state`。

## 原则：四件事彼此独立

**能力存在、策略允许、人工批准、实际执行授权是四件不同的事。**
`allow` 不是真实执行授权；`APPROVED` 也不是执行授权。判定结果与审批记录中
恒有：

```python
"execution_authorized": False
"dispatch_authorized": False
"execution_proof": False
```

## 规则模型与判定语义

请求字段（`request` 映射）：

| 字段 | 说明 |
| --- | --- |
| `subject_id` | 请求主体，非空文本、无控制字符、拒绝首尾空白 |
| `session_id` | 会话标识，非空文本、无控制字符 |
| `action` | 首版仅 `fs.read`、`fs.write` |
| `resources` | `workspace:<rel>` 列表，至少 1 项，规范化后不可重复 |
| `run_ref` | 可空；非空时须为安全文本 |

规则字段（`rules` 列表中的对象，键集合必须精确匹配）：

| 字段 | 值 |
| --- | --- |
| `id` | 非空文本、无控制字符；全规则集内必须唯一 |
| `action` | `fs.read` 或 `fs.write` |
| `resource` | `workspace:<rel>` 模式，支持**单段**通配 `*` 与 `?`（不跨 `/`，不引入 `**`）；拒绝绝对路径、`..` 段、空段、反斜杠 `\`、NUL/控制字符 |
| `effect` | `allow`、`ask`、`deny` |
| `scope` | `global`、`project`、`session` |
| `order` | 整数（`bool` 不算整数） |

资源规范化（`normalize_resource`）：按 `workspace:<rel>` 做词法规范化，折叠空
段与 `.` 段，拒绝绝对路径、任意 `..` 段、空路径、NUL/控制字符和反斜杠 `\`
（POSIX-only，只用 `/` 分隔）。规则资源同样拒绝反斜杠。**规范化只是
词法比较，不等于解决真实 symlink 或 TOCTOU（M5-S3）。**

通配符为单段语义：`*` 匹配单段内任意字符（不跨 `/`），`?` 匹配单段内单个字符
（不跨 `/`）；未引入 `**`。所以 `workspace:src/*` 命中 `workspace:src/x.py`，
但不命中 `workspace:src/sub/x.py`。

判定语义（ADR-0040 D2）：

| 规则 | 判定 |
| --- | --- |
| 显式 `deny` 全局优先 | 任一 `deny` 规则命中任一资源 → 整请求 `deny`（不被更高层或更高 `order` 覆盖） |
| 逐资源命中 | 其余按层序 `global → project → session`；同一层取 `order` 最大的命中规则 |
| 默认 `deny` | 规则为空或某资源无任何命中 → 该资源 `deny`（与 spec P-01 历史的「空规则 ask」不同） |
| 多资源聚合 | `deny > ask > allow`：任一资源 `deny` 则整请求 `deny`；否则任一 `ask` 则 `ask`；否则 `allow` |
| 歧义拒绝 | 同层重复 `order` 的命中规则、重复规则 `id`、非法字段/资源/动作/效果/层 → **抛 `PermissionInvalid` 拒绝整请求**（fail-closed，不做猜测性排序） |

判定器在发现歧义或非法规则/请求时**抛出 `PermissionInvalid`**，不返回猜测性
决策；这是本切片选定的 fail-closed 表达方式，测试同样断言异常。

`policy_digest(rules)` 只绑定规范化规则集（按层序、`order`、`id`、动作、模式、
效果排序）的 canonical JSON SHA-256，格式为 `sha256:<64 小写 hex>`；与规则列表
输入顺序无关，规则变化会改变摘要。审批记录中的 `request_digest` 绑定请求载荷
（`subject_id`、`session_id`、`action`、规范化排序的 `resources`、`run_ref`），
并包含 `policy_digest`。

### 判定结果结构

```python
{
    "action": "fs.read" | "fs.write",
    "decision": "allow" | "ask" | "deny",
    "reason": "rule_allow" | "rule_ask" | "explicit_deny" | "default_deny",
    "resources": [
        {
            "resource": "workspace:src/main.py",
            "decision": "allow" | "ask" | "deny",
            "reason": "rule_allow" | "rule_ask" | "explicit_deny" | "default_deny",
            "matched_rule_id": str | None,
            "matched_scope": "global" | "project" | "session" | None,
            "matched_order": int | None,
        },
    ],
    "policy_digest": "sha256:<64 hex>",
    "execution_authorized": False,
    "dispatch_authorized": False,
    "execution_proof": False,
}
```

聚合 `reason`：任一资源 `explicit_deny` → `explicit_deny`；否则任一资源
`default_deny` 且整体为 `deny` → `default_deny`；整体 `ask` → `rule_ask`；
整体 `allow` → `rule_allow`。

## 审批状态机与对外 API

状态：`PENDING → APPROVED | DENIED`，**终态不可翻转**。
`DENIED` 原因码：`reject`、`expire`、`cancel`。

| 操作 | 语义 |
| --- | --- |
| `request(approval_id, *, subject_id, session_id, action, resources, evaluation, policy_digest, execution_object_digest, run_ref=None, ttl_seconds=None, now=None)` | 创建 `PENDING` 审批；`evaluation` 必须为 `evaluate()` 返回的 dict，且 `decision == "ask"`、`action` 与请求一致、规范化资源集合与请求 `resources` 一致、`policy_digest` 与传入值一致；缺失或不符抛 `PermissionInvalid`。`approval_id` 由调用方提供稳定值。同 `approval_id` 同载荷幂等返回原记录且**不刷新 `expires_at`**、不追加；异载荷抛 `PermissionConflict`。 |
| `get(approval_id, *, now=None)` | 返回最新记录视图或 `None`；只读，不创建目录/文件。 |
| `list_pending(*, now=None)` | 按请求顺序返回持久状态为 `pending` 的记录视图（含已到期但未显式 `expire` 的计算态记录，带 `expired=true`）；终态不返回。 |
| `decide(approval_id, *, approver_id, decision, policy_digest, now=None)` | `decision ∈ approve/reject`；在同一把排他锁内校验状态、策略摘要、自批与到期。批准 → `APPROVED`；拒绝 → `DENIED(reject)`。`approver_id` 必须存在、不得带首尾空白，且与请求 `subject_id` 经 NFKC 规范化（双方先去首尾空白）比较不得相等；`request` 的 `subject_id` 同样不得带首尾空白（否则 `PermissionInvalid`）；`policy_digest` 与记录不一致抛 `PermissionPolicyMismatch`；`now` 早于记录 `created_at` 抛 `PermissionInvalid`；已终态抛 `PermissionConflict`；已到期抛 `PermissionExpired`（不追加事件）。 |
| `cancel(approval_id, *, now=None)` | `PENDING` 且未到期 → `DENIED(cancel)`，`approver_id` 为 `null`；`now` 早于记录 `created_at` 抛 `PermissionInvalid`；已终态抛 `PermissionConflict`；已到期抛 `PermissionExpired`。 |
| `expire(approval_id, *, now=None)` | 显式持久化到期：仅当记录 `PENDING` 且 `now >= expires_at` → `DENIED(expire)`；尚未到期抛 `PermissionInvalid`；已终态抛 `PermissionConflict`。 |
| `check_approval(approval_id, *, policy_digest, now=None)` | 返回 `{"usable": bool, "reason": ...}`。只读、不写事件。 |

### 期限（TTL）

- 默认 24 小时（`DEFAULT_TTL_SECONDS = 86400`）。
- 创建时只可显式**缩短**：`ttl_seconds` 必须是 `1..86400` 的整数；更长、非正、
  `bool` 或非整数抛 `PermissionInvalid`。
- 创建时持久化确定的 UTC `created_at` 与 `expires_at`（`now` 可注入，默认当前
  UTC 时间）。
- 幂等重复申请不比较 `ttl_seconds`，也不刷新 `expires_at`；载荷比较字段为
  `subject_id`、`session_id`、`action`、`resources`、`run_ref`、`policy_digest`
  与请求摘要、执行对象摘要。
- 到期检查与入口决策在同一把排他锁内完成。查询可报告计算态到期（`expired=true`、
  `effective_status="denied"`）但**不隐式写事件**；只有 `expire()` 显式持久化
  `PENDING → DENIED(expire)`。
- 决策和消费均要求 `now < expires_at`。已批准后到期不翻转历史终态。

### 执行对象绑定

可信控制入口先验证 [Session–Run 关联](session-run-binding.md)、快照材料、Binding 和
Descriptor。用实际请求和当前规则生成 `policy_digest` 和 `compute_request_digest(request,
policy_digest=...)`，再调用 `compute_execution_object_digest`。摘要体包含下例各关键字参数及
`format="molt.execution-object/1"`，采用规范 JSON，资源规范化后排序，返回 `sha256:<64 hex>`。
`request` 要求显式传入此不可变摘要，不能采信申请者自报值。门禁与协调器依据实际材料重算。

`molt.approval/1` 保持历史键集，`/2` 仅增加必填 `execution_object_digest`。按版本分别校验
精确键集，同一申请的后续事件必须沿用原版本。历史审批可查，不自动升级，执行须重新申请并审批。

### 审批可用性校验

`check_approval` 仅报告历史审批与策略匹配情况。即使 `usable=True`，也须经执行门禁检查版本、有效期和消费状态。

| `usable` | `reason` | 含义 |
| --- | --- | --- |
| `true` | `approved` | 记录已批准且策略摘要匹配 |
| `false` | `not_found` | 缺少 sidecar/文件/记录（不创建任何文件） |
| `false` | `policy_mismatch` | 策略摘要已变化，旧批准不可复用 |
| `false` | `pending` | 仍在等待决策 |
| `false` | `expired` | 计算态已到期，或终态 `DENIED(expire)` |
| `false` | `rejected` | 终态 `DENIED(reject)` |
| `false` | `cancelled` | 终态 `DENIED(cancel)` |

### 返回记录视图

所有方法返回的审批记录是持久记录的副本，额外带以下计算字段

- `record_version` 为 `"1"` 或 `"2"`。`execution_eligible` 仅表示版本资格，/1 恒为 False，/2 为 True。

- `expired`：记录持久状态为 `pending` 且 `now >= expires_at`；
- `effective_status`：`expired` 为真时为 `denied`，否则等于持久 `status`。

## 存储格式与权限

- 位置：`<workspace>/permission-state/approvals.jsonl`，与 `run-state`、
  `session-state` 完全分离。
- workspace 必须是当前用户所有、已存在的绝对路径目录。
- `permission-state/` 必须是当前用户所有的真实目录，模式 `0700`。
- `approvals.jsonl` 必须是当前用户所有的普通文件，模式 `0600`、单链接。
- 拒绝 symlink、硬链接、错误 owner、错误权限、错误类型和路径替换；使用
  `O_NOFOLLOW` 与目录 fd 相对路径，并将名称重新绑定到已打开对象。
- 事件流为 canonical JSON（键排序、UTF-8、无多余空格）+ LF 哈希链：
  新申请 `format = "molt.approval/2"`，保留 /1 历史记录。首条 `seq=1`、`prev=null`；后续 `seq` 连续递增，
  `prev` 为前一行完整字节（含 LF）的小写 hex SHA-256。
- 上限：每文件 10,000 条记录、64 MiB 总大小、单行 64 KiB。记录数上限对
  `request`/`decide`/`cancel`/`expire` 所有追加路径统一检查，超限抛
  `PermissionLimit`，在写入前拒绝、不留半写。
- 写入持有非阻塞排他 `flock`，读取持有非阻塞共享 `flock`。写入先读取并完整
  校验现有链再追加，`fsync` 文件与目录，并从同一 fd 读回核对等于追加前字节加
  新行；短写、同步失败或读回不一致均截断回滚到追加前实际长度（新建文件失败保留
  空 `0600` 文件）。锁忙抛 `PermissionBusy`，不归类为损坏。
- 只读查询（`get`、`list_pending`、`check_approval`）不创建
  `permission-state/` 或任何文件；缺失时 `get → None`、`list_pending → []`、
  `check_approval → {"usable": False, "reason": "not_found"}`。
- 写路径发现已有链损坏时不得追加；损坏/截断/半行/非法记录一律 fail-closed。

### 记录字段

每条事件记录包含以下键：

| 字段 | 说明 |
| --- | --- |
| `format` | `molt.approval/1` 或 `molt.approval/2` |
| `execution_object_digest` | 仅 /2 必填，/1 禁止出现 |
| `event` | `requested` 或 `decided` |
| `approval_id` | 调用方提供的稳定 ID |
| `subject_id`、`session_id`、`action` | 请求载荷 |
| `resources` | 规范化后排序去重的资源列表 |
| `run_ref` | 可空 |
| `policy_digest`、`request_digest` | `sha256:<64 hex>`；请求摘要绑定请求载荷。
| `status` | `pending`、`approved`、`denied` |
| `deny_reason` | `null` 或 `reject` / `expire` / `cancel` |
| `approver_id` | `approved`/`denied(reject)` 时为审批人；`expire`/`cancel` 为 `null` |
| `ttl_seconds` | `1..86400` |
| `created_at`、`expires_at`、`decided_at` | UTC ISO 8601；`decided_at` 在请求事件为 `null` |
| `execution_authorized`、`dispatch_authorized`、`execution_proof` | 恒为 `false` |
| `seq`、`prev` | 哈希链序号与链接 |

链校验还会检查：`requested` 事件后同 ID 只能有至多一个 `decided` 事件；`decided` 必须
接在 `pending` 之后且不可变载荷与请求一致；`decided_at >= created_at`；
`expires_at == created_at + ttl_seconds`；`approver_id` 无首尾空白，且 NFKC(去空白后 `approver_id`) != NFKC(去空白后 `subject_id`)。

## 异常

公共基类 `PermissionStateError(ValueError)`，细分为：

| 异常 | 含义 |
| --- | --- |
| `PermissionInvalid` | 参数、规则、歧义、资源（含反斜杠）、动作、TTL、ID、策略摘要或相对 workspace 非法；`request` 缺失或不符合 `evaluation`（非 `ask`、动作/资源/`policy_digest` 不一致）；`approve/reject` 取值非法；自批；`decide`/`cancel` 的 `now < created_at`；`expire` 尚未到期 |
| `PermissionConflict` | 同 `approval_id` 异载荷；对终态记录再次 `decide`/`cancel`/`expire` |
| `PermissionCorrupt` | workspace/sidecar/文件不安全，owner/权限/类型/链接数错误，symlink/硬链接，截断、半行、畸形/非 canonical 链，seq 缺口、prev 断链、重复请求、决策无请求/接在终态后、载荷被改写、记录字段非法 |
| `PermissionBusy` | 非阻塞文件锁被其他读者或写者持有（不转成 `PermissionCorrupt`） |
| `PermissionNotFound` | 请求的 approval 不存在（`decide`/`cancel`/`expire`） |
| `PermissionLimit` | 将超过记录数（所有追加路径）、单行或总字节上限 |
| `PermissionExpired` | `decide`/`cancel` 面对 `PENDING` 但已过期的审批 |
| `PermissionPolicyMismatch` | `decide` 传入的 `policy_digest` 与记录不一致 |

追加 I/O 失败（如短写）在回滚后向上抛出底层 `OSError`；读回不一致抛
`PermissionCorrupt`。

## 示例

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD python - <<'PY'
from datetime import UTC, datetime, timedelta
from pathlib import Path
from molt.permissions import (ApprovalStore, evaluate, policy_digest,
                              compute_request_digest, compute_execution_object_digest)

rules = [
    {"id": "r-deny-env", "action": "fs.read", "resource": "workspace:.env",
     "effect": "deny", "scope": "global", "order": 100},
    {"id": "r-ask-src", "action": "fs.read", "resource": "workspace:src/*",
     "effect": "ask", "scope": "project", "order": 1},
]
request = {
    "subject_id": "agent-a", "session_id": "sess-1",
    "action": "fs.read", "resources": ["workspace:src/main.py"], "run_ref": None,
}
result = evaluate(request, rules)
assert result["decision"] == "ask"
assert result["execution_authorized"] is False

store = ApprovalStore(Path("/absolute/private/workspace"))
created = datetime(2026, 12, 31, tzinfo=UTC)
# 合成示例，实际调用须使用已核验的材料
example = lambda i: "sha256:" + (f"{i:02x}" * 32)
policy = policy_digest(rules)
execution_digest = compute_execution_object_digest(
    **request, scope=example(1), checkpoint_id="chk-example", run_id="run-1",
    snapshot=example(2), content_digest=example(3),
    binding_record_digest=example(4), descriptor_record_digest=example(5),
    request_digest=compute_request_digest(request, policy_digest=policy), policy_digest=policy,
)
record = store.request(
    "apr-1", subject_id="agent-a", session_id="sess-1",
    action="fs.read", resources=["workspace:src/main.py"],
    evaluation=result, policy_digest=policy, execution_object_digest=execution_digest,
    ttl_seconds=60, now=created,
)
approved = store.decide(
    "apr-1", approver_id="human-reviewer", decision="approve",
    policy_digest=record["policy_digest"], now=created + timedelta(seconds=5),
)
assert approved["status"] == "approved"
assert approved["execution_authorized"] is False
check = store.check_approval(
    "apr-1", policy_digest=record["policy_digest"],
    now=created + timedelta(seconds=10),
)
assert check == {"usable": True, "reason": "approved"}
PY
```

## 测试命令

```bash
TMPDIR=/tmp/molt-t PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD \
MOLT_KERNEL_BIN=/path/to/molt-kernel \
python -m pytest -q -p no:cacheprovider \
  tests/test_permissions.py tests/test_project_state.py tests/test_session_state.py
```

Linux Unix socket 路径上限约 108 字节；临时目录路径过长会触发
`workspace path is too long for the Linux Unix socket`，测试须使用短 `TMPDIR`
（如 `/tmp/molt-t`）。

## 保留边界与限制

- 调用者身份（`subject_id`、`approver_id`）依赖可信入口，本切片**不提供独立
  身份认证**；`run_ref` 是调用方自报引用，不能作为已认证身份。
- 资源规范化是词法处理，**不等于解决真实 symlink 或 TOCTOU**（M5-S3）。
- 审批通过 `APPROVED` **不是执行授权**，也不代表一次性执行授权已被消费
  （M5-S3）。
- 首版只支持 `fs.read` / `fs.write` 与 `workspace:<rel>` 资源；`proc.exec`、
  `net.fetch`、沙箱等不在本切片；`always` 审批延期。
- Runtime Enforcement / Real Dispatch 属 M5-S3 或未授权范围；本切片不接线
  真实执行，`dispatch_authorized` 与 `execution_proof` 恒为 `False`。
- 本地哈希链只能检测记录不一致、断链和部分行，不能检测整链重写或完整尾部
  截断，也不证明记录真实性或防篡改。
- 错误 owner 分支依赖文件系统 stat 比较；普通用户无法在不改属主的情况下构造
  并直接测试该场景（测试通过替换 stat 观察值覆盖）。
- S3b 已合并 `4050b4b` 并正式 CLOSE（2026-12-31）；S3c 已合并 `0e18434`（PR #183），ThinkPad 四步验收已完成；S3d 已合并 `89388cd`（PR #184），M5-S3 CLOSED（2026-12-31，[关闭记录](../recovery/m5-s3-closure-2026-12-31.md)）。真实模型调用与外部副作用仍未授权。

### P2-3 合成动作

独立合成工作区的文件审批仍按此格式读取。动作审批、预留及动作结果的版本与回执见
[P2-3 离线动作的操作、状态与降级](offline-actions.md)。

[ADR-0049 离线演练](bounded-real-run.md) 仅在独立合成目录使用 bounded-mock-v1。
其排他目录和模拟证据不授予权限，不参与旧审批、消费、动作与回执账本。
