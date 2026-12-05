# Workspace API / Reader v1 契约

**状态** `v1`

稳定范围包括项目级 `molt project read-tree` 的调用方式、成功输出、固定快照和本机导出目录的读取语义。任何能执行 CLI 并读取本机文件的语言都可实现 Reader，无需 Python SDK。此契约位于 project 应用层，kernel v1 schema 和冻结协议仍按原约定使用。参见 [ADR-0027](../decisions/0027-project-mode-and-advise.md)。

## 术语

| 术语 | 含义 |
| --- | --- |
| Workspace | `project.json` 的 `workspace` 指向的本地版本工作区，持有版本和事务状态。 |
| Branch | 项目层命名指针，例如 `main`。 |
| Head | Branch 当前指向的已提交 Snapshot。Reader 不应从导出目录推断 Branch 或 Head。 |
| Generation | 写路径用于乐观并发控制的计数，`read-tree` 不输出该值。 |
| Snapshot | 已提交版本的标识。`read-tree` 固定活动快照。`rollback` 后活动快照可以与所有分支的 Head 不同。 |
| Export tree | 从一个 Snapshot 导出的本机只读目录，由 `tree` 指向。 |
| Reader | 调用 `read-tree`、从返回目录读取受管文件并记录 Snapshot 的程序。 |

## 调用与输出

```sh
molt project --config <path> read-tree
```

`<path>` 指向使用现有四键 `workspace`、`edits`、`exports`、`files` 的 `project.json`，相对目录以配置文件所在目录为基准。读取已提交版本无需 `project begin` 或 `project-session.json`。

成功时退出码为 `0`，stdout 为单个 JSON 对象。对象包含以下必需字段。

| 键 | JSON 类型 | 含义 |
| --- | --- | --- |
| `contract` | string | 固定值 `molt.workspace-reader/1`。 |
| `snapshot` | string | 本次固定的已提交活动快照 ID。 |
| `tree` | string | 本次发布的导出树的绝对路径。 |

Reader 必须忽略未知键。键序、空白和未来是否添加字段均不属于契约。

失败时退出码非 `0`，stderr 提供人类可读诊断，v1 不承诺错误 JSON。Reader 只需区分 `0` 和非 `0`。排查时可参考 project CLI 当前的退出码 `2`（参数、配置或请求校验失败）、`3`（冲突或锁占用）、`4`（需要恢复请求）、`1`（I/O 或其他运行失败）。

## 导出、并发与生命周期

- `files` 是配置中的读取白名单。保存时允许某些白名单路径缺失，路径也可能已从快照删除，因此导出树只包含该快照中实际存在的受管文件。Reader 可以只请求导出树中存在的文件；若请求路径不在导出树中，必须报错，不得回退到其他版本或读取白名单外路径。
- CLI 逐文件从 kernel 取对象，校验 size 和 SHA-256，全部通过后才发布完整树。每次成功调用在 `exports` 下新建目录并发布完整树。失败时可能留下未发布的目录，不得使用任何残留目录。
- `exports` 的权限必须是 `0700`，且属主为当前用户。`tree` 在版本 workspace 外。树中的文件为普通文件，权限为 `0400`，树根和子目录权限为 `0500`，树中没有符号链接。
- `read-tree` 对已提交状态只读，在 workspace 中可能创建或更新 `project-session.lock`。`read-tree` 使用非阻塞独占锁，锁被占用时本次调用以退出码 `3` 失败。
- 已返回的 pin 核心字段为 `snapshot` 和 `tree`，`contract` 是契约标识。后续或并发的 `switch`、`rollback`，以及未来的 `promote`，都不会改写已返回的 pin 或其目录。只要调用方保留该目录，旧作业便能继续读取。再次读取同一个活动快照也会发布新目录。
- 发布与保护分离：成功发布导出树只表示本次 pin 的目录已交付，不构成 reservation、lease、pin、保留期或防删除保护。v1 不提供 GC；调用方需在读者结束后自行清理，并在保留期间负责目录不被外部移动或改写。
- 导出目录会累积。调用方负责在读者结束后清理，v1 不提供 GC。

## Reader 步骤

配置中的 `files` 由相对 POSIX 路径组成，是读取白名单。Reader 可以请求白名单中的全部或部分路径，但请求路径必须存在于本次固定的导出树中。下列伪代码检查目录边界时按路径分量比较。

```text
result = run("molt project --config <path> read-tree")
require result.exit_code == 0
pin = parse_single_json_object(result.stdout)
require pin.contract == "molt.workspace-reader/1"
require pin.snapshot is a non-empty string and pin.tree is an absolute path string

require lstat(pin.tree) is a directory and not a symlink
tree = realpath(pin.tree)
require tree is strictly inside realpath(config.exports)
require tree is outside realpath(config.workspace)

for path in requested_files (default config.files):
    require path in config.files and path is a relative POSIX path
    require path has no empty, "." or ".." components
    target = join(tree, path)
    require target is strictly inside tree
    require each intermediate directory under tree is a directory and not a symlink (lstat)
    if any required path component is missing from the export tree (lstat reports ENOENT):
        fail; do not skip the path or fall back to another snapshot
    require lstat(target) is a regular file and not a symlink
    actual = realpath(target)
    require actual is strictly inside tree
    read(actual)

record pin.snapshot with the job
```

## 信任边界

v1 没有自包含 manifest 或签名。`snapshot` 由 CLI 声明，CLI 在导出时核对对象的 size 和 SHA-256。Reader 应在作业记录中保存 `snapshot` 以便核对，单凭导出树无法重算快照 ID。需要独立核验时，可用 `molt version --workspace <workspace> show <snapshot>` 查看快照，或用 `molt version --workspace <workspace> audit <event>` 查看相关事件。不得把本地哈希链当作执行真实性证明。

v1 的发布、`snapshot` 记录和 `tree` 路径都不构成保留或防删除保护；契约只约定已交付目录的只读内容语义，不承诺目录在调用方保留期内不被同一 OS 用户的其他进程移动、改写或删除。

Reader 的 `lstat`、`realpath` 和逐级路径检查用于发现读取时已存在的符号链接、非普通文件和路径逃逸。v1 假设导出目录在读取期间不被并发修改；若同一 OS 用户或其他进程能在检查与读取之间替换目录或文件，Reader 不能提供 race-free 保证。需要更强隔离时，应使用独立用户、命名空间或只读挂载，并在读者结束前保持导出树为 `0400`/`0500` 且不被改写。

## 兼容性、暂不承诺与非目标

v1 保持已记录字段的语义。新增字段必须文档化，Reader 必须忽略未知键。破坏性变更使用新的 contract ID。v1 暂不承诺 Windows、跨机器共享、稳定的 writer API 或内部目录布局。

本轮契约的非目标包括 policy/advise、sidecar、promote、kernel `ext`、LLM 决策和新的写路径；树索引已由 #42 后续切片实现，GC、去重与删除仍不在本契约范围。

## 验收清单

| 验收项 | `tests/test_workspace_reader_contract.py` 测试名 |
| --- | --- |
| `contract`、保存回执、绝对路径、导出边界、文件集合、缺失文件行为、内容、文件与目录权限、无符号链接 | `test_read_tree_exports_committed_managed_files` |
| 回退后的活动快照、分支头、旧 pin 仍可读和同快照的新目录 | `test_read_tree_pins_survive_rollback` |
| 无编辑会话也可读取，已提交状态保持原值 | `test_read_tree_without_project_session` |
| Node 示例能消费新增字段后的 CLI 输出，并返回同一个 pin 的快照、目录和内容 | `test_node_reader_consumes_cli_pin` |
| Node Reader 拒绝无效 contract、pin/tree 符号链接、越界 tree、中间目录符号链接、缺失请求文件、白名单外请求路径和不安全配置路径 | `test_node_reader_rejects_invalid_pins_and_missing_files` |
| 契约关键条款与架构文档链接 | `test_workspace_reader_contract_is_documented` |
