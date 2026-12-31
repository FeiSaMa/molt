# 最小隔离执行边界（M5-S3b D5，仅合成任务）

`molt/isolated_executor.py` 实现 [ADR-0042](../decisions/0042-m5-s3b-consumption-isolation.md)
D5/Q5 的**固定合成任务处理函数**与狭窄隔离边界。它不接受任意 shell、用户提供的
Python 代码或真实 Adapter；不是通用沙箱；真实 Harness 与不受信任程序需等待 S3c
的 OS 级隔离。

## 固定任务 schema（严格校验，未知字段拒绝）

- `read_files`：`{"type": "read_files", "files": ["workspace:<rel>", ...]}`；
  非空、无重复、规范化资源，且集合必须等于授权资源集合、授权动作须为 `fs.read`。
- `write_file`：`{"type": "write_file", "path": "workspace:<rel>", "content": "..."}`；
  单一授权资源、授权动作须为 `fs.write`、UTF-8 内容 ≤ 512 KiB。
  本实现约定申请时 `run_ref` 为该内容的 `sha256:<64 hex>`，执行时重算。缺失或不符返回
  `resource_mismatch`。仅写临时工作目录。
- 其他类型/未知字段/非字符串内容 → 拒绝（`IsolatedTaskInvalid`；执行入口返回
  `status="rejected"`, `reason="task_invalid"` 并记录终态 `failed`）。

## API

```python
from molt.isolated_executor import execute_authorized, compute_snapshot_tree_digest

content_digest = compute_snapshot_tree_digest(snapshot_root)  # 用于 binding.content_digest
receipt = execute_authorized(
    authorized,                          # consumption.AuthorizedExecution，仅一次
    {"type": "read_files", "files": ["workspace:src/a.txt"]},
    snapshot_root=snapshot_root,         # 固定 Snapshot 的导出树（只读视图来源）
    timeout_seconds=5.0,
)
```

`execute_authorized` 先 `claim_execution()`（同一 `AuthorizedExecution` 第二次调用
抛 `ConsumptionConflict`，禁止复制和跨进程使用），执行前重新核验实际对象与授权对象一致，执行结束记录唯一
终态（`completed`/`failed`）。回执最小字段：`status`、`reason`、`exit_code`、
`output_digest`、`started_at`、`finished_at`、`evidence`、`sandbox_receipt_ref`，
以及关联身份/摘要（`run_id`、`session_id`、`dispatch_request_id`、`approval_id`、
`snapshot`、`content_digest`、`descriptor_digest`、`policy_digest`、
`request_digest`、`execution_object_digest`）。`adapter_ref=None` 表示未使用真实
Adapter；`exit_code`/`output_digest` 缺失时按 `missing_semantics` 说明，不可当作
通过；回执是观察事实，不构成执行证明（三个授权/证明 flag 恒 `False`）。

## 隔离措施

- **固定 Snapshot 只读视图**：先校验 绝对路径 `snapshot_root` 树摘要等于授权
  `content_digest`（symlink/硬链接/非普通文件 → `resource_mismatch`），再复制到
  临时目录，置文件 `0400`、目录 `0500`（不可写）；复制后再次校验摘要，成功返回前复查源树身份与内容。树上限为 4096 项、48 层目录、单文件 16 MiB、总内容 64 MiB。
- **独立临时目录**：临时工作目录与 `HOME`/`XDG_CONFIG_HOME`/`XDG_CACHE_HOME`/
  `XDG_DATA_HOME`/`XDG_STATE_HOME`/`XDG_RUNTIME_DIR`/`TMPDIR` 均为 `0700`，
  执行结束清理。
- **env 白名单**：子进程经 Linux `/proc/self/fd` 关闭继承的无关描述符，清空环境，仅保留 `PATH=/usr/bin:/bin`、`LANG=C.UTF-8`、
  `HOME`、`TMPDIR` 与上述 `XDG_*`；不继承 `*_KEY`/`*_TOKEN` 等凭据。
- **无网络访问路径**：固定处理函数不调用任何网络；env 无代理/凭据变量。
- **rlimit + 墙钟超时**：子进程应用 `RLIMIT_CPU=2s`、`RLIMIT_FSIZE=1MiB`、
  `RLIMIT_NOFILE=64`、`RLIMIT_CORE=0`、`RLIMIT_AS=256MiB`；父进程墙钟超时
  （默认 5s，可配 0.05–30s）到期 `SIGKILL` 子进程并返回 `status="timeout"`。
- **目录 fd + `openat(..., O_NOFOLLOW)`**：逐级打开中间目录与最终文件，校验
  `st_dev/st_ino/类型/链接数/大小` 与计划时身份及内容摘要；symlink、硬链接
  （`nlink != 1`）、路径替换、中间目录替换、内容变化、声明资源与授权/实际动作
  不一致 → `resource_mismatch` 拒绝并返回证据。
- **必要原语缺失**：`check_sandbox_primitives()` 缺 `fork`/`dir_fd`/`O_NOFOLLOW`/
  `/proc/self/fd`/`O_DIRECTORY`/`fchdir`/`waitpid`/`resource`/`RLIMIT_*` 等 → 返回
  `status="sandbox_unavailable"`, `reason="sandbox_unavailable"`，**不降级为宿主机
  直接执行**。

## 能力声明与限制

- 仅固定、可信的合成任务处理函数；不接受任意代码/真实 Adapter。
- `rlimit` **不提供**文件系统权限隔离，也**不提供**网络隔离。
- 目录 fd 只约束经过该访问接口的操作（非该接口的系统调用不在约束内）。
- 这不是任意代码或外部 Harness 的安全沙箱；需要运行不受信任程序时必须等待 S3c
  的 OS 级隔离机制。
- 仅 dispatch 终态持久化，合成回执随调用返回。终态写入失败报告 `unknown`，须只读恢复。
- 回执记录观察事实，不自动构成独立真实性证明。

## 测试命令

```bash
TMPDIR=/tmp/molt-t PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$PWD \
  python -m pytest -q -p no:cacheprovider tests/test_isolated_executor.py
```
