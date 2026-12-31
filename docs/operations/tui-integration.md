# TUI 集成契约与验收边界

TUI 是 molt 的一个可选调用方，不是 kernel 的组成部分，也不是 Agent runtime。TUI 可以为用户提供项目状态、版本、审计和恢复操作的交互界面，但所有持久状态和事务语义仍由现有 CLI、`KernelClient` 与 Rust kernel 提供。

面向使用者的安装、启动、键位、不可用原因、恢复入口和已知缺口见 [TUI 快速开始](tui-quickstart.md)。

## 分层约束

- TUI 通过 `molt` CLI 或 Python `KernelClient` 调用现有接口；不得直接读写 kernel state 目录、日志、HEAD 或对象库。
- kernel 只管理不透明对象、manifest、generation、分支、提交、恢复和审计记录；不运行 Agent，不解析业务含义，不持有模型、校园或其他业务凭据。
- TUI 可以展示配置、工具、版本和审计事件，但必须区分原始记录、可重算事实、模型 digest 和未验证推断。
- “提交已保存”只表示 molt 已持久化受管状态；“Agent 已执行”“外部业务已成功”必须来自独立调用方或业务系统证据。
- TUI 的临时缓存、筛选条件和视图状态不属于受管 snapshot，不得伪装成已提交版本。

## 必须保持的事务语义

1. 开始编辑时记录工作区、generation、分支头和固定的初始 snapshot。
2. 保存时使用原基线执行 CAS；过期 generation、分支头或脏编辑必须明确报错并保留编辑内容。
3. 提交响应超时、断线或进程退出后，先用原 request ID 查询或恢复；不得换新 ID 盲重试。
4. 切换或回退只改变本地活动版本。已经固定 snapshot 的旧读者继续读旧版本，新读者才读取新的活动版本。
5. 审计详情必须能从事件定位到版本、原始判断、证据引用和 digest 状态；digest 失败或不可用时原始记录仍可读。
6. TUI 关闭、重启或刷新不能改变 kernel 中已提交的结果，也不能清除待恢复的 request ID。

## 最小验收矩阵

| 场景 | 验收结果 |
| --- | --- |
| 首次连接 | 显示握手得到的 `state_id`，并拒绝连接到预期 state 不一致的服务 |
| 提交 | 通过现有 CLI/client 完成一次合成配置与工具提交，能显示 generation、snapshot 和 request ID |
| 固定读取 | 旧读者跨切换仍读取旧 snapshot；新读者读取新活动版本 |
| 回退 | 回退后新读者读取目标版本，旧读者不变；界面不声称外部业务被取消 |
| 冲突 | 过期基线或分支头提交失败，编辑内容保留，用户可查看冲突原因 |
| unknown 恢复 | 模拟提交前断线和提交后丢响应，重启后使用原 request ID 得到同一结果且不追加 generation |
| 审计 | 按事件查看原始判断、证据引用、版本和 digest；模型推断标明未验证或其证据状态 |
| 权限/完整性错误 | 明确停止并显示修复入口，不静默降级、不改写输入、不跳过校验 |

验收输入必须是合成或脱敏数据，证据放在仓库外独立目录，记录精确命令、工作目录、环境、退出码和源码状态。TUI 的真实热重载、多用户权限隔离、持久登录自启和正式环境接入属于另外的发布门禁，不能由本矩阵代替。

## 接入实现建议

优先复用项目级 CLI 的 `commit-files`、`read-tree`、`switch`、`rollback`、`audit` 和 `recover` 路径。需要更细粒度状态时使用 `KernelClient`，但仍遵守外部集成契约中的 request ID、业务 operation ID、checkpoint 和隐私要求。不得为 TUI 新增绕过既有事务接口的写入口。

## Live Diff（只读快照对比）

TUI 的 Live 模式在通过 `--version-workspace <path>` 连接已配置工作区后，Diff 面板可读取已提交受管快照的真实差异。`--mock` 与 `--selftest` 的 Diff 使用演示数据。

交互模式下，`--mock --version-workspace PATH` 会连接真实本地版本工作区，启动时调用 `recover` 和 `status`。Mock 只控制演示数据。Versions 的保存、切换、回退、文件恢复和 pending 恢复均可写入工作区。混合模式的 `s`、`x`、`z` 确认框标明「将修改真实本地版本工作区」，按 `y` 执行，`Esc` 或 `n` 取消；`b`（前向文件恢复）与 `u`（pending 恢复）为直接执行的真实写入，不弹确认框。

- 读取路径只调用现有 `molt version --workspace <path>` 的只读命令：`status`、`show <snapshot>`、`export <snapshot> --into <private-dir>`。不调用 `commit*`、`switch`、`rollback`、`merge` 或 `recover`。
- 对比对象是当前活动快照与其 `show` descriptor 中的父快照：单父关系来自活动快照 descriptor，完整显示 parent / active snapshot ID 与父关系；多父（merge）或根快照显式标为 `UNSUPPORTED`，非受管快照也不伪装成文件 diff。
- 列出新增、删除、修改的路径，未变化路径不显示；文本差异由两棵已校验只读导出树中的真实文件行计算 unified / split hunk。二进制、非 UTF-8 文本、超过 64 KiB 预览上限、超过 2 000 行或比较预算的文件只显示带大小/原因的有界摘要，不生成假 hunk。受管快照仍受 64 文件 / 单文件 256 KiB / 总 2 MiB 限制。
- 每次导出使用独立 0700 临时父目录，先校验快照回显、绝对树路径、导出树位于私有父目录内、权限/文件集合/大小与符号链接约束，再读取；结束后删除导出并记录清理结果，删除失败会 fail closed 并留待退出重试。
- 无连接工作区、未加载、generation 0 空工作区、不支持、CLI/校验/导出不匹配错误均显式显示对应状态，不展示 mock 内容，也不保留上次或部分 diff。Diff 面板只提供只读操作（`j/k` 逐行滚动、`PgUp/PgDn` 翻页浏览长 hunk 和无 hunk 摘要、`n/N` 跳转 hunk、`s` 分栏、`R` 重新读取）；`a` apply、`r` restore 与 `o` pager 在 Live 下明确拒绝，不声称写入成功，也不声称从 git HEAD 恢复。

## Live Tree（只读 JSONL 会话与版本树）

Live 模式下的 Tree 面板按实际连接的数据源展示真实数据，不把 Mock 节点显示为真实状态；未连接工作区的 `--mock` 与 `--selftest` 使用演示树。

- **Live + 未连接 `--version-workspace`**：读取现有本地会话存储（默认 `$HOME/.local/share/molt/sessions/<id>.jsonl`），按修改时间列出真实会话与首条用户消息预览；`l` 展开真实事件（`role`、`created_at`、content），`h` 折叠，`/` 同时过滤会话与已读取事件内容，`R` 重新读取磁盘。JSONL 是本地聊天记录，不是 kernel 事务历史，也不能作为外部事实证据；Tree 不创建、改写或删除会话文件。
- 格式错误行会跳过并在会话详情中计数；会话目录或文件读取失败显式显示 `SESSION STORE ERROR` / `load failed`，不回落展示 Mock 节点。
- `p` / `Space` 只标记或固定当前真实事件，状态保存在 TUI 进程内、不写入会话文件；`f` fork 与 `r` rollback 在 Live Tree 明确拒绝并说明没有对应后端（JSONL 是 append-only 会话日志，现有接口没有会话 fork/rollback 事务），且不修改 Mock 状态。
- **Live 或 Mock + `--version-workspace`**：Tree 继续展示固定 snapshot 的只读导出文件树（由 Versions 面板固定并读取），不展示 Mock 节点；版本提交、历史与审计仍通过 Versions 面板完成。
- 既没有会话存储也没有连接版本工作区的 Live 调用方显示显式 unavailable，说明没有真实 session-tree store；不展示 Mock 数据。

## Live Settings（只读 provider 信息）

Live 模式下的 Settings 面板只展示 TUI 已解析的 provider 配置，不读取或修改 config DAG。

- 展示 model、credential-safe endpoint 与 provider 配置状态。endpoint 只显示校验后的 authority；包含 userinfo 或无法解析的 URL 显示 `<provider endpoint>`。API key 永不回显，只显示 `credential configured · value redacted`。
- provider 未解析时显式显示 `status unavailable` 与脱敏原因（例如 `set DEEPSEEK_API_KEY or MOLT_API_KEY_HELPER`），不展示 mock model/endpoint。
- 连接 `--version-workspace` 时，本地 workspace 的 state、generation 与 active snapshot 在单独的 `WORKSPACE` 区域展示；未连接时显式显示未连接。
- config DAG、config diff、routing、apply 在 Live 下不可用：面板逐项说明，按键（`j/k`、`d`、`r`、`a`、`Enter`）明确拒绝且不切换面板、不改动 Mock 状态，也不声称写入。`Tab` 导航与 `--mock` 的完整演示行为保持不变。

## 真实 PTY 与入口验收

`scripts/tui_pty_acceptance.py` 在真实伪终端中验收交互终端，同时覆盖直接启动 `target/debug/molt-tui` 和经由 `molt tui` 入口启动两种路径。

- 脚本默认离线构建 `molt-tui`，并按 `--molt-bin` / `MOLT_BIN`、当前工作树 `.venv/bin/molt`、主工作树 `.venv/bin/molt` 的顺序发现 `molt` 入口。可显式指向路由环境，例如 `PYTHONDONTWRITEBYTECODE=1 python3 scripts/tui_pty_acceptance.py --molt-bin /path/to/router/.venv/bin/molt`。`--bin` 指定已有 `molt-tui`，`--no-build` 复用已构建的 `target/debug/molt-tui`。工作区 PTY 场景默认在临时目录离线构建 fault-injection `molt-kernel`；也可用 `--kernel-bin` / `--fault-kernel-bin` 复用已有可执行文件。
- 子进程使用临时 `HOME` / XDG 目录、`PYTHONDONTWRITEBYTECODE=1`、无 API 凭据和关闭的 loopback endpoint；`molt tui` 场景通过 `MOLT_TUI_BIN` 指向受测二进制，并把 `PYTHONPATH` 固定到当前 checkout（仍使用入口所在 Python 解释器）。每个工作区场景另建独立临时合成工作区（`molt version --workspace <temp> init --synthetic`）和临时 kernel 进程，运行结束后停止进程并删除全部临时状态。
- 覆盖 80x24 与 120x40 启动、Tab 循环 `Chat -> Tree -> Settings -> Diff -> Chat`、帮助开关、Ctrl+Q 恢复终端并以 0 退出、`TERM=dumb` 和非 TTY 的明确提示且不进入 raw/alt-screen、Live 离线模式不把 mock 展示为真实状态，以及运行中 `TIOCSWINSZ` 在 80x24 与 120x40 之间调整大小（Chat 侧栏重排、Diff split 要求 ≥120、缩回后恢复 unified）。
- 真实工作区 PTY 场景经 `molt tui --version-workspace <temp-workspace>` 覆盖：Ctrl+V 进入 Versions 并显示握手 `state_id`/generation 0；编辑草稿并提交合成配置，查看回执快照/事件/request ID 并用 CLI 核对 `status`/`request-status`/`audit`；history 与 audit 展示 reason、after 文件摘要与 `digest pending`；`p`/`l` 固定并读取旧快照，在后续提交后旧 pin 仍读取旧树、新 pin 读取新树，并在 Tree 中显示固定快照文件；外部提交造成 stale generation 时，TUI `s` 拒绝写入并保留草稿；`b` 以前向 commit 恢复 `main` 直接前任树；通过 fault-injection kernel 在 `journal.persisted` 处制造 pending 请求并重启 kernel 后，`r` 显示 pending ID，`u` 用原 request ID 恢复且不追加额外 generation；面板运行中从 120x40 resize 到 80x24 后仍可操作并正常退出。
- 当前限制：该脚本不随 `cargo test` 自动运行，由 `scripts/tui_gate.sh` 和 CI 的 TUI 质量门禁步骤调用；PTY 场景不调用真实模型或网络。工作区场景通过现有 `molt version` CLI 写路径验证 `b` 前向文件恢复与 pending recover，并在 A+ 原型范围内经 TUI 的 `z` 回退、`x` 切换与 `y` 确认验证 generation、active snapshot 和 main head；入口覆盖依赖项目 Python 环境或显式 `--molt-bin`，不替代候选包的安装验收。

## 单一 TUI 质量门禁

`scripts/tui_gate.sh` 是 TUI 变更的统一离线回归入口，从当前仓库工作树运行，并按以下顺序执行五项检查。任一项失败都会让脚本以非零退出码结束，同时继续执行其余步骤并打印汇总。

| 步骤 | 命令 |
| --- | --- |
| 格式 | `cargo fmt --all -- --check` |
| TUI 测试 | `cargo test -p molt-tui --offline` |
| TUI lint | `cargo clippy -p molt-tui --all-targets --offline -- -D warnings` |
| 真实 PTY 与 launcher | `scripts/tui_pty_acceptance.py --molt-bin <PATH>` |
| 验收矩阵 | `scripts/tui_acceptance.py --molt-bin <PATH>` |

- 入口解析顺序为 `--molt-bin PATH`、`MOLT_BIN`、当前工作树 `.venv/bin/molt`、主工作树 `.venv/bin/molt`。工作树缺少本地 `.venv` 时，脚本会自动使用主工作树或 router 环境的 launcher，例如 `scripts/tui_gate.sh --molt-bin /path/to/router/.venv/bin/molt`。
- Python 解释器解析顺序为 `PYTHON_BIN`、当前工作树 `.venv/bin/python`、主工作树 `.venv/bin/python`、`python3`。脚本固定 `PYTHONPATH` 指向当前 checkout，使其他工作树或 router 的 launcher 也执行当前分支的 Python 代码。
- `scripts/tui_acceptance.py` 要求 14 个预期合成场景各出现一次且全部 PASS。缺失、重复、未知场景、FAIL、BLOCKED 或 Cargo 失败均返回非零退出码。场景覆盖最小验收矩阵、只读 state/workspace 与不可读 broker lock、非私有导出父目录与只读临时根下的 TUI 导出拒绝、冲突后 draft 保留与刷新重试，以及 audit 在 digest 不可用/生成失败时仍保留原始记录、确定性 digest 可用后的展示。
- 所有 cargo 步骤离线运行。PTY 的 Live 场景移除模型凭据并把 endpoint 指向关闭的 loopback 端口，验收矩阵使用临时合成工作区与临时 fault-injection kernel，不调用真实模型、外部网络或正式用户服务。
- 每次运行在 `/tmp/molt-tui-gate.*` 创建私有 `TMPDIR`，退出时删除；两个验收脚本各自清理临时状态，脚本在退出前检查门禁临时目录是否残留并计入失败。
- CI 的 `kernel` 作业在 `uv sync` 之后运行 `bash scripts/tui_gate.sh`，作为 TUI 回归门禁步骤。该入口不修改、不替代正式 C1 门禁与 C1 证据，也不替代候选包在仓库外的安装验收。
- 全工作区 `cargo clippy --workspace --all-targets --offline -- -D warnings` 过去会在未启用 `fault-injection` 特性时报告 `crates/molt-kernel/tests/ipc_e2e.rs` 的 `wait_for_marker` 为 dead code。该 helper 仅由故障注入崩溃矩阵调用，现已加测试专用的 `cfg_attr(not(feature = "fault-injection"), allow(dead_code))`，不改变 kernel 行为。
