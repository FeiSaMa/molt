# Session metadata and checkpoint sidecar

`molt/session_state.py` 是 M5-S1 的独立应用层 sidecar，在
`<workspace>/session-state/` 下保存 Session 元数据与线性 Session Checkpoint：

- `<workspace>/session-state/sessions.jsonl`
- `<workspace>/session-state/checkpoints.jsonl`

状态为 Accepted（设计方向接受）；M5-S1 实现已随 PR #177 合并为 `1091529`（合并前曾暂缓），见 [ADR-0039](../decisions/0039-session-metadata-checkpoint.md)
（2026-12-31）。M5-S1 只实现本地记录、校验与只读恢复报告；不实现完整
Session Tree/fork、Memory、模型路由、Runtime、权限/审批、Run 派发，也不修改
kernel、schema 或 protocol。`restore_session` 严格只读，**不切换 Workspace
Snapshot**，也不执行文件回退。

本 sidecar 与 M4 `run-state` 完全分离：不读取或写入 `bindings.jsonl`、
`descriptors.jsonl`、`intents.jsonl`。`session-state` 与 `project-state`、
`run-state` 一样是 `project.json` `files` 的保留路径（保留错误短语
`reserved managed path`）。

## 存储与安全

- workspace 必须是当前用户所有、已存在的绝对路径目录。
- `session-state/` 必须是当前用户所有的真实目录，模式 `0700`。
- 两文件必须是当前用户所有的普通文件，模式 `0600`、单链接。
- 拒绝 symlink、硬链接、错误 owner、权限、类型和路径替换。
- 打开使用 `O_NOFOLLOW` 与目录 fd 相对路径，并将名称重新绑定到已打开对象。
- 两个文件各自维护独立的 canonical JSON（键排序、UTF-8、无多余空格）+ LF
  哈希链：`seq` 从 1 起连续递增；首条 `prev` 为 `null`，后续 `prev` 为前一条
  完整行（含 LF）的小写 hex SHA-256。
- 上限：每文件 10,000 条记录、64 MiB 总大小、单行 64 KiB。
- 写入持有非阻塞排他 `flock`，读取持有非阻塞共享 `flock`。写入先读取并完整
  校验现有链，再追加一行，`fsync` 文件与目录，并从同一 fd 读回完整内容核对
  等于追加前字节加新行；短写、同步失败或读回不一致均截断回滚到追加前实际
  长度（新建文件失败保留空 `0600` 文件）。锁忙抛 `SessionBusy`，不视为损坏。
- 只读查询不创建 `session-state/` 或任何文件。

## 记录格式

### `sessions.jsonl`

| 字段 | 值 |
| --- | --- |
| `format` | 固定 `molt.session/1` |
| `kind` | 固定 `session` |
| `session_id` | 严格 `sess-<小写标准连字符 UUID>` |
| `created_at` | UTC ISO 8601 时间戳 |
| `provenance` | 非空、最多 400 字符、无控制字符（规则同 M4） |
| `seq` | 从 1 起连续的整数 |
| `prev` | 首条 `null`，后续为前一行含 LF 的 SHA-256 hex |

### `checkpoints.jsonl`

| 字段 | 值 |
| --- | --- |
| `format` | 固定 `molt.session-checkpoint/1` |
| `kind` | 固定 `checkpoint` |
| `checkpoint_id` | 严格 `chk-<小写标准连字符 UUID>` |
| `session_id` | 必须引用存在的 `sess-<uuid>` |
| `parent_checkpoint_id` | `null` 或 `chk-<uuid>`；同 session 当前最新 checkpoint |
| `workspace_snapshot` | `null` 或 `sha256:<64 小写 hex>`；不透明引用，拒绝 `latest`/`active`/分支名/非法摘要 |
| `created_at` | UTC ISO 8601 时间戳 |
| `provenance` | 非空、最多 400 字符、无控制字符 |
| `seq` | 从 1 起连续的整数 |
| `prev` | 首条 `null`，后续为前一行含 LF 的 SHA-256 hex |

每个 session 的 checkpoint 历史必须是线性链：首条父节点为 `null`，后续每条父
节点必须是该 session 上一条 checkpoint。不支持分叉或树。

## API 与异常

```python
from molt.session_state import SessionStore

store = SessionStore(workspace, provenance="local")

session = store.create_session()                 # 生成 sess-<uuid4>
session = store.create_session("sess-...")       # 显式 ID；已存在同 provenance 幂等
existing = store.get_session("sess-...")         # dict 或 None
sessions = store.list_sessions()                 # list，按追加顺序

cp = store.create_checkpoint(
    session["session_id"],
    checkpoint_id=None,                          # None 生成 chk-<uuid4>
    parent_checkpoint_id=None,                   # None 自动取该 session 最新 checkpoint
    workspace_snapshot="sha256:...",             # 或 None
)
checkpoint = store.get_checkpoint("chk-...")     # dict 或 None
checkpoints = store.list_checkpoints(session_id=None)

result = store.restore_session(session["session_id"], checkpoint_id=None)
```

幂等与冲突：

- `create_session`：已有 `session_id` 且 `provenance` 相同返回原记录，不追加；
  不同 `provenance` 抛 `SessionConflict`。
- `create_checkpoint`：已有 `checkpoint_id` 且 `session_id`、`parent_checkpoint_id`
  （调用方指定时）、`workspace_snapshot`、`provenance` 相同返回原记录，不追加；
  不同载荷抛 `SessionConflict`。
- 新 checkpoint：`parent_checkpoint_id=None` 自动取该 session 当前最新 checkpoint
  （无则 `null`）；指定父节点必须等于当前最新且属于同 session；跨 session 父节点
  抛 `SessionInvalid`，非最新父节点抛 `SessionConflict`。`session_id` 不存在抛
  `SessionNotFound`。
- 非法 ID、非法 `workspace_snapshot`、非法 `provenance`、相对 workspace 等抛
  `SessionInvalid`。

异常：

| 异常 | 含义 |
| --- | --- |
| `SessionInvalid` | 参数、ID、`workspace_snapshot`、`provenance`、相对 workspace 或配置非法；checkpoint 不属于请求的 session |
| `SessionConflict` | 同一 ID 载荷/来源不同；父节点不是该 session 当前最新 checkpoint |
| `SessionCorrupt` | workspace/sidecar/文件不安全，owner/权限/类型/链接数错误，symlink/硬链接，截断或畸形链，seq 缺口/prev 断链，重复 ID，引用未知 session，父节点错误/跨 session/非线性 |
| `SessionBusy` | 非阻塞文件锁被其他读者或写者持有（不转成 `SessionCorrupt`） |
| `SessionNotFound` | 请求的 session/checkpoint 不存在；`restore_session` 时 session 无 checkpoint |
| `SessionLimit` | 将超过记录数、单行或总字节上限 |
| `SessionError` | 公共基类（`ValueError` 子类）；追加 I/O 失败回滚后抛底层 `OSError` |

## `restore_session` 语义

`restore_session(session_id, checkpoint_id=None)` **严格只读**：

- 完整校验两文件与跨引用；不创建目录/文件，不修改 workspace 文件、活动指针或
  任何 snapshot 状态；不导入或调用 kernel、`versioning`、`project_cli` 或
  `run_intent`。
- `checkpoint_id=None` 取该 session 最新 checkpoint；指定 checkpoint 必须属于该
  session。
- 返回：

```python
{
    "session_id": "sess-...",
    "checkpoint_id": "chk-...",
    "checkpoint": {...},          # 完整 checkpoint 记录
    "workspace_snapshot": "sha256:..." | None,
    "snapshot_switched": False,
    "applied": False,
}
```

- `snapshot_switched` 与 `applied` 恒为 `False`：会话恢复不隐式切换 Workspace
  Snapshot，也不应用任何文件变更。
- 缺失 session、缺失 checkpoint、或 session 没有任何 checkpoint 时抛
  `SessionNotFound`（fail-closed，无部分成功结果）。

## 只读、缺失、损坏与锁忙

- `get_session` / `list_sessions` 只校验 `sessions.jsonl` 完整链；缺 sidecar 或
  文件返回 `None` / `[]`，不创建任何目录或文件。
- `get_checkpoint` / `list_checkpoints` / `restore_session` / `create_checkpoint`
  校验两文件各自链与全部跨引用；任何损坏或不一致抛 `SessionCorrupt`。
- 缺失 workspace、sidecar 或文件损坏/越权/类型错误均 fail-closed；锁争用抛
  `SessionBusy`。写入路径不会在既有链损坏时追加。
- 本地哈希链只能检测记录不一致、断链和部分行，不能检测整链重写或完整尾部截断，
  也不证明记录真实性或防篡改；它不证明任何文件快照已提交或已应用。

## 示例

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD python - <<'PY'
from pathlib import Path
from molt.session_state import SessionStore

workspace = Path("/absolute/private/workspace")
store = SessionStore(workspace, provenance="local")
session = store.create_session()
checkpoint = store.create_checkpoint(
    session["session_id"], workspace_snapshot="sha256:" + "1" * 64,
)
restored = store.restore_session(session["session_id"])
assert restored["checkpoint_id"] == checkpoint["checkpoint_id"]
assert restored["snapshot_switched"] is False
assert restored["applied"] is False
print(restored)
PY
```

## 测试命令

```bash
MOLT_KERNEL_BIN=/path/to/molt-kernel \
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD \
python -m pytest -q -rs tests/test_session_state.py \
  tests/test_project_state.py::test_project_rejects_reserved_managed_path
```

## P2-2 扩展

显式点分叉、按子 ID 查询来源及只读恢复准备见[操作与故障核查](session-fork-restore.md)。
首次分叉增加独立的 `forks.jsonl` 与 `fork-head.json`，备份时成套保留。
原有入口只校验其原有文件。来源故障期间应暂停所有写者。

## M5-S1 切片限制

- 只实现最小 Session 元数据与线性 checkpoint；不实现完整 Session Tree/fork、
  leaf 指针、Memory、模型路由、Runtime、权限/审批、Run 派发或真实文件恢复。
- `workspace_snapshot` 只是不透明引用格式校验，不查询 kernel 或验证快照存在、
  已提交或内容匹配；本模块不改变 kernel、schema 或 protocol。
- 错误 owner 检查依赖文件系统 stat 比较，普通用户无法在不改属主的情况下构造并
  直接测试该分支；整链重写与尾截断在本地不可检测。
- 本模块不声明 M5-S1、M5 或 Phase 2 完成；ADR-0039 已 Accepted，独立 Critic 审查通过，M5-S1 实现已随 PR #177 合并为 `1091529`（合并前曾暂缓等待 PR 链）。
- 保留限制：Checkpoint 引用不等于 Snapshot 生命周期保护；`restore_session` 当前仅解析并返回恢复材料，不代表 Runtime 会话已经恢复；哈希链与本地持久化记录不构成独立真实性证明；M5-S1 不代表完整 Session Tree 或 M5 验收完成。
