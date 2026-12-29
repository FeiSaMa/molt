# TUI 快速开始与操作手册

本文面向在真实终端里安装、启动和使用 `molt-tui` 的用户与维护者，集中记录当前实现的入口、键位、
Live/Mock 数据边界、不可用面板原因、错误恢复入口和已知缺口。事务与协议契约见
[TUI 集成契约](tui-integration.md)，版本工作区 CLI 见[个人工作区手册](version-cli.md)，
门槛范围见 [TUI 完整可用门槛](tui-gate-plan.md)。

当前范围是现行 Python CLI + 本地版本工作区 + Rust kernel 的 TUI 界面。它不包含 P1 TypeScript
agent/broker、权限引擎、工具执行器、配置 DAG、会话树事务或 SSE 记忆闭环；这些能力在 Live 下保持
明确不可用，不伪造通过。所有演示、测试和候选包 smoke 使用合成或脱敏数据，不调用真实模型、外部
账号或网络。

## 1. 安装与启动

### 1.1 从候选包安装（Linux x86_64）

候选包需要 Linux x86_64、`uv`、Python 3.12.13 和可用的 systemd 用户管理器。先校验归档，再在解包后
的顶层运行安装器：

```bash
cd /path/to/archive
sha256sum -c molt-*-linux-x86_64.tar.gz.sha256
tar -xzf molt-*-linux-x86_64.tar.gz
cd molt-*-linux-x86_64
bash ./install-user.sh
```

安装器把同源 CLI wheel、`molt-tui`、`molt-kernel` 和用户 unit 放到独立前缀
`$HOME/.local/share/molt/releases/<version>-linux-x86_64`，并切换 `$HOME/.local/bin/{molt,molt-tui,molt-kernel}`
入口。可用 `MOLT_INSTALL_PREFIX=/absolute/path` 指定其他前缀。安装器会检查 CLI 回执选项、TUI
自检和 kernel 启动探测；重复运行同一精确包会复核已安装版本。

安装后的离线验证与启动：

```bash
"$HOME/.local/bin/molt" tui --mock --selftest --width 80 --height 24
"$HOME/.local/bin/molt" tui --mock

# 可选：初始化并启动新状态（仅用于新状态目录）
"$HOME/.local/bin/molt-kernel" init --state "$HOME/.local/share/molt/kernel"
systemctl --user enable --now molt-kernel.service
export MOLT_KERNEL_SOCKET="$HOME/.local/share/molt/kernel/kernel.sock"
```

安装器生成的 `molt` launcher 默认把 `MOLT_TUI_BIN` 指向同前缀的 `molt-tui`；显式设置同名环境变量
可以覆盖。`molt-kernel` 的 systemd 安装、升级、备份与恢复分别见
[kernel 服务手册](molt-kernel-systemd.md)和[备份与恢复](v2-backup-restore.md)。

### 1.2 从源码工作树启动

Python 依赖只用 `uv`，基线解释器为 3.12.13，所有命令设置 `PYTHONDONTWRITEBYTECODE=1`：

```bash
export PYTHONDONTWRITEBYTECODE=1
uv sync --locked --python 3.12.13
cargo build --locked -p molt-tui -p molt-kernel
export MOLT_TUI_BIN="$PWD/target/debug/molt-tui"
PYTHONDONTWRITEBYTECODE=1 uv run --python 3.12.13 python -m molt tui --mock
```

没有本地 `.venv` 时，可使用主工作树或路由环境的 launcher，显式传 `--molt-bin`：

```bash
MOLT_TUI_BIN="$PWD/target/debug/molt-tui" \
  "$PWD/.venv/bin/molt" tui --mock --molt-bin "$PWD/.venv/bin/molt"
```

`--molt-bin` 只影响 Versions 面板调用的 `molt version` 路径；直接运行 `molt-tui` 二进制时，它默认
查找 `PATH` 中的 `molt`。

### 1.3 入口与启动模式

| 命令 | 行为 |
| --- | --- |
| `molt tui [flags]` | 显式启动 TUI；Linux x86_64 上不检查 TTY（便于 `--selftest`），但二进制自身拒绝非 TTY 和 `TERM=dumb`。找不到二进制时退出 2 并在 stderr 说明 `MOLT_TUI_BIN`。 |
| `molt`（无参数） | Linux x86_64 上，stdin 和 stdout 都是 TTY 且未设置 `MOLT_NO_TUI=1` 时，找到 `molt-tui` 即进入默认 Live Chat，缺失则向 stderr 输出诊断并退出 2。任一端非 TTY 或设置了 `MOLT_NO_TUI=1` 时打印 CLI 帮助并退出 0。 |
| `MOLT_NO_TUI=1` | 关闭 `molt tui` 显式入口（退出 2，stderr 说明原因）和无参自动进入 TUI。 |
| `MOLT_TUI_BIN=/path/to/molt-tui` | 指定要执行的二进制；必须是可执行文件，否则显式入口退出 2。 |
| `molt tui --mock` | 使用内置确定性演示数据，不读 provider 凭据、不访问网络。 |
| `molt tui --version-workspace PATH` | 连接已初始化的本地版本工作区；Live 下启用 Versions、只读快照 Diff 和固定快照 Tree。 |
| `molt tui --mock --version-workspace PATH` | Mock 只控制演示数据。连接时会调用真实本地工作区的 `recover` 和 `status`，Versions 的保存、切换、回退和文件恢复会写入该工作区。Tree 只读显示固定快照，Diff 仍为演示。 |
| `molt tui --mock --selftest --width 80 --height 24` | 离屏渲染所有屏幕和状态，成功打印 `SELFTEST OK` 并退出 0；不需要 TTY。 |
| `molt tui --base-url http://127.0.0.1:9` | 离线 Live 验证：无凭据且连接关闭的 loopback 端口，不调用真实模型。 |

其他选项：`--model <id>`（默认 `deepseek-flash`）、`--color 16|256|truecolor`（默认 256）、
`--transparent`（当前默认即无背景，保留为显式别名）。`--width`/`--height` 只允许和 `--selftest`
一起使用。`--logo` 仅保留旧 logo 预览，不在交互 shell 中显示，始终为 Mock。

Live Chat 的 provider 凭据来源依次为 `DEEPSEEK_API_KEY` 和 `MOLT_API_KEY_HELPER`（shell 命令，
stdout 输出 key）。值永不打印；缺少凭据时 TUI 仍启动，但 header 显示 `provider unavailable · ...`，
Chat 显示系统消息，Enter 发送会被拒绝并提示 `not sent: ...`。

终端限制：非 TTY 输出 `molt-tui requires a TTY; use --selftest`；`TERM=dumb` 输出
`molt-tui cannot run with TERM=dumb; use a real terminal or --selftest`。两者都在进入 raw mode 或
alternate screen 之前退出 0。Ctrl+Q 退出并恢复终端；Ctrl+C 在流式响应中取消当前轮，否则按两次退出。

## 2. Live 与 Mock 数据边界

| 面板 | Live（默认） | Mock（`--mock`/`--selftest`） | Live fail-closed 行为 |
| --- | --- | --- | --- |
| Chat | 直连 DeepSeek 流式 Chat；会话以 JSONL 保存到 `$HOME/.local/share/molt/sessions/` | 内置演示会话和消息；`t` 触发 1.5 秒假流 | 无凭据/发送失败时显示 `provider unavailable` / `not sent`，不把 mock 消息当真实 |
| Versions（Ctrl+V） | 连接本地 `--version-workspace` 后经现有 `molt version` CLI 操作 | 未连接工作区时拒绝；连接后同样操作真实本地工作区 | 未连接时状态提示 `start with --version-workspace to connect molt`；写路径仍走 CLI/kernel |
| Tree | 未连接工作区时读取本地 JSONL 会话（只读）；连接 `--version-workspace` 时显示固定 snapshot 文件树（只读） | 未连接时模拟会话树和 rollback，连接后只读显示固定快照 | 无真实会话存储且无工作区时显示不可用及原因；不展示 Mock 节点 |
| Settings | 只读 provider 配置和本地 workspace 元数据，A+ 可按 g 预览活动配置 | 模拟 CONFIG DAG、diff、routing、apply | config DAG/diff/routing/apply 逐项显示不可用并拒绝按键 |
| Diff | 连接 `--version-workspace` 后只读对比活动 snapshot 与其 descriptor 单父 | 模拟 2 文件 / 3 hunk / restore modal | 无工作区或不可计算时显示不可用/不支持/错误原因；不显示 mock 或部分 diff |
| Approval | 显式不可用面板（无真实权限引擎） | 完整模拟审批 modal 和 saved rules | 所有决策被拒绝，不修改 Mock 状态；`Esc` 返回 Chat |

Live Chat 侧栏仍保留 `MCP · demo only`、`TODOS · demo only`、`CONFIG · demo only` 三个模拟区块，
这样不会把演示数据伪装成真实状态。它们不是 Live 配置或工具状态。不可用面板不会渲染这些演示内容。

Live 模式的顶部标题会说明当前视图的数据性质，例如 `molt · v3 · live · settings read-only`、
`molt · v3 · live · session tree read-only`、`molt · v3 · live · version tree read-only`、
`molt · v3 · live · snapshot diff read-only`。不可用面板显示 `UNAVAILABLE · <SCREEN>`、具体原因、
`nothing on this screen reflects real state` 和启用真实数据源的提示。

## 3. 帮助与键位

在 TUI 内按 `?` 打开帮助，`?` 或 `Esc` 关闭。帮助浮层会根据当前 Live 数据源列出哪些面板只读、哪些
不可用以及原因；`--mock` 下显示演示键位。CLI 帮助用 `molt tui --help` 或 `molt-tui --help` 查看，
其中也标注了 Live 下会被拒绝的按键。

### 3.1 全局键位

| 按键 | 作用 |
| --- | --- |
| `Ctrl+Q` | 退出 TUI 并恢复终端 |
| `Ctrl+C` | 取消当前 Live 流；不在流中时连按两次退出 |
| `Tab` | 循环 `Chat -> Tree -> Settings -> Diff -> Chat`；Approval 只通过 `a` 打开 |
| `?` / `Esc` | 打开/关闭帮助（帮助打开时其它按键先被帮助层消费） |
| `Ctrl+N` | 新建 Live JSONL 会话（Mock 下 no-op） |
| `Ctrl+O` | 打开 Live 会话选择器；Mock 下提示仅 Live 可用 |
| `Ctrl+V` | 打开已连接 `--version-workspace` 的 Versions 面板；未连接时提示加参数 |
| `y` | 在 Chat 普通模式复制最后一条回答（OSC 52） |
| `Up`/`Down` | 滚动主面板/详情 |
| `Esc` | 离开 composer 或返回 composer；在 Approval 面板返回 Chat |

### 3.2 Chat

| 模式 | 键位 |
| --- | --- |
| Live | 直接输入后 `Enter` 发送；`Esc` 切到普通模式；`a` 打开不可用 Approval 面板；`t` 不会启动 mock 流；`y` 复制；`Ctrl+N/O/V`、`Ctrl+C` 按全局规则 |
| Mock | 输入后 `Enter` 追加演示消息；`t` 触发 1.5 秒 mock 流；`a` 打开模拟 Approval；`y` 复制 |

### 3.3 Tree

| 数据源 | 键位与限制 |
| --- | --- |
| Live JSONL 会话（无 `--version-workspace`） | `j/k`/`PgUp`/`PgDn` 移动，`h/l` 折叠/展开，`/` 过滤，`R` 重新读取磁盘，`p`/`Space` 进程内 pin/mark；`f` 显示 `fork unavailable in live session tree · no session fork backend`，`r` 显示 `rollback unavailable in live session tree · JSONL history is append-only`；不写会话文件 |
| Live 或 Mock 固定快照树（连接 `--version-workspace`） | 只读显示 Versions 中 `p`/`l` 固定的 snapshot 文件与文本预览；`j/k`、`PgUp`/`PgDn` 浏览；`f`/`r` 显示 `fork/rollback unavailable in live version tree · read-only snapshot`，`p`/`Space`/`/`/`h`/`l` 显示 `unavailable in live version tree · read-only snapshot · Ctrl+V Versions` |
| Mock（未连接工作区） | `j/k` 移动，`h/l` 折叠，`f` fork，`r` 打开 rollback modal，`p` pin，`Space` mark，`/` 搜索；rollback 确认面板支持 session/config/files 选项和 `cannot_restore_files` 提示 |

未固定任何快照时，Live 固定快照 Tree 显示 `TREE · snapshot none loaded` 和
`no snapshot loaded` / `Ctrl+V Versions (p, l)`，提示先在 Versions 按 `p` 再按 `l`。

### 3.4 Settings

| 模式 | 键位 |
| --- | --- |
| Live | 只读显示 provider（model、脱敏 endpoint、credential configured）和 workspace 元数据；连接工作区后按 `g` 只读预览活动受管 `config.json`；`j/k`、`a`、`d`、`r`、`Enter` 均显示不可用原因并拒绝，不切换面板、不写配置 |
| Mock | `j/k` 选择，`a` apply，`d` 跳到 Diff，`r` 切换 routing，`Enter` 打开详情 |

### 3.5 Diff

| 模式 | 键位 |
| --- | --- |
| Live（需要 `--version-workspace`） | `j/k` 或方向键上下逐行滚动，`PgUp/PgDn` 翻页，可浏览长 hunk 和无 hunk 的文件摘要。`n/N` 跳到下一处/上一处 hunk，`s` 切换 unified/split（终端宽度 `<120` 时拒绝分栏并提示），`R` 重新读取活动快照与单父；`a` apply、`r` restore、`o` pager 分别显示 `... unavailable in live Diff · read-only snapshot diff` 并拒绝 |
| Mock | `n/N` 切换 hunk，`s` 分栏，`a` 显示 mock apply 回执，`r` 打开 mock restore 确认，`o` 显示 mock pager 回执 |

### 3.6 Approval

| 模式 | 键位 |
| --- | --- |
| Live | 整个面板显示 `UNAVAILABLE · APPROVAL`；`y`/`A`/`x` 等决策一律被拒绝并显示原因；`Esc` 返回 Chat，`Tab` 切到下一屏 |
| Mock | `y` once，`A` always（session/24h saved rule），`x` reject，`Esc` later |

### 3.7 Versions 面板（Ctrl+V，需 `--version-workspace`）

| 按键 | 作用 |
| --- | --- |
| `r` | 刷新 workspace 状态、历史、pending 与 detail |
| `e` | 编辑 `config.json` 草稿（输入字符、`Backspace`、`Enter` 换行、`Esc` 取消编辑）；草稿默认是 `[tui synthetic gN]` 合成配置，`tool.json` 固定为内置 echo |
| `s` | 混合模式先提示「将修改真实本地版本工作区」，按 `y` 确认，`Esc` 或 `n` 取消。通过现有 `molt version commit-files` 提交当前草稿和固定 echo 工具，带 `--expect-generation`、`--expect-head`、`--include-request-id` 和合成 reason；旧基线会拒绝并保留草稿 |
| `v` | 查看本次会话最后一次成功保存的 generation、snapshot ID、event ID、request ID；`Esc` 返回 |
| `p` | 固定当前 active snapshot 为读者快照（不提交） |
| `l` | 将已固定快照只读导出为私有临时树并载入预览；旧 pin 在后续提交后仍读旧树 |
| `t` | 在 Tree 面板显示已固定快照文件树 |
| `b` | 直接执行（不弹确认框）：通过前向 commit-files 恢复当前 `main` 的直接前任文件树；拒绝、无变化和结果未知分别显示对应 headline |
| `x` / `z` | A+ 原型：选择分支头切换 active / 从历史选择快照回退 active；`j/k` 或方向键选目标，`y` 确认，`Esc` 或 `n` 取消 |
| `u` | 直接执行（不弹确认框）：使用原 request ID 查询/恢复 pending 请求，不追加新 generation |
| `h` | 读取 history；`/` 输入 event ID/generation/action 过滤，`c` 清空过滤，`j/k` 与 `PgUp`/`PgDn`/`[`/`]` 移动 |
| `a` | 读取选中事件的 audit，显示 reason、after 文件摘要与 digest 状态 |
| `Esc` / `q` | 关闭面板返回原视图 |

A+ 原型的目标列表排除当前 active；回退列表按最近事件倒序对目标快照去重，独立于 history 过滤。核对 generation、来源和目标 ID 后再确认。两项操作都追加事件、保留分支头和固定读者；`b` 仍是独立的前向文件恢复。遇到 stale/conflict 按 `r` 刷新后重新核对；pending/unknown 禁止盲重试，用 `r` 查询状态，按第 5 节用原请求恢复。对应 CLI 示例

```bash
molt version --workspace "$workspace" switch main --expect-generation N --expect-head SNAPSHOT
molt version --workspace "$workspace" rollback SNAPSHOT --expect-generation N
```

回退只改变本地活动版本；TUI 不声称取消任何外部业务。

Live Settings 的 `g` 每次经 status/show/export 读取活动快照，使用私有临时导出并复查状态。只显示 generation、快照短 ID 和 `reply_format` 的 `plain` / `json` 枚举，其余字段（含 prefix）隐藏。下一次按键清除预览。无受管文件、超过 64 KiB、非 JSON 对象、pending、读取失败或状态变化时不展示内容。此入口不加载草稿或固定读者，不提供配置 DAG 编辑。

## 4. 不可用面板与拒绝原因

| 面板/区域 | 触发条件 | 显示或拒绝文本 | 仍然可用 |
| --- | --- | --- | --- |
| Tree | Live 且既无本地会话存储也无 `--version-workspace` | `UNAVAILABLE · TREE`、`no real session-tree store is connected`、`session store unavailable · start with --version-workspace for the read-only Versions tree`；按键状态显示 `tree unavailable in live · no real session-tree store is connected` | Chat、Settings、连接工作区后的 Versions |
| Diff | Live 且未连接 `--version-workspace` | `UNAVAILABLE · DIFF`、`no real diff backend is connected`、`start with --version-workspace for the read-only snapshot Diff`；按键状态追加同样原因 | Chat、Settings、Tree |
| Diff（已连接工作区） | 未加载 | `LIVE DIFF · UNAVAILABLE`、`no snapshot pair is loaded`、`press R ... (read-only)` | `R` 重新读取 |
| Diff（已连接工作区） | generation 0/无活动快照/无父快照/merge 多父/非受管 snapshot | `LIVE DIFF · EMPTY` 或 `UNSUPPORTED` 或 `ERROR` 并带具体原因；不保留上次或部分 diff | `R` 重试或修正工作区 |
| Settings provider | 缺少 `DEEPSEEK_API_KEY` / `MOLT_API_KEY_HELPER` 或 key 解析失败 | `status unavailable`、`reason ...`、`model/endpoint/credential unavailable`；header 显示 `provider unavailable · ...` | 只读状态、Chat（不能发送） |
| Settings 写/配置项 | Live 模式下任意操作 | `config DAG unavailable ...`、`config diff unavailable ...`、`routing unavailable ...`、`apply unavailable ...`、`config detail unavailable ...` | provider 与 workspace 只读信息、Tab 导航 |
| Approval | Live 模式 | `UNAVAILABLE · APPROVAL`、`no real permission engine is connected`；决策状态显示 `approval unavailable in live · no real permission engine is connected` | `Esc` 返回 Chat |
| Live JSONL Tree 写入 | `f`/`r` | 明确的 fork/rollback 不可用原因（见 3.3） | 只读浏览、过滤、进程内 pin/mark |
| Live 固定快照 Tree 写动作 | `f`/`r`/`p`/`Space`/`/`/`h`/`l` | 明确的只读快照/版本树不可用原因（见 3.3） | `j/k`、`PgUp/PgDn`、`Ctrl+V` |
| 全部不可用面板上的其它按键 | 例如 Tab 外的普通键 | 状态栏显示 `<panel> unavailable in live · <具体原因>`，不修改 Mock 状态 | `Tab` 切屏、`Esc`（Approval 返回 Chat）、`?` 帮助 |

## 5. 错误恢复入口

### 5.1 提交冲突（stale generation / head）

`s` 保存时使用开始编辑时的基线和 `--expect-generation` / `--expect-head`。若期间有外部提交，状态栏和
Versions detail 显示 `operation failed: ...`（包含 stale/冲突原因），草稿保留，不静默覆盖。处理顺序：按
`r` 刷新握手/generation，核对 history，再按 `s` 用新基线重试。PTY 与 Rust 矩阵都覆盖了 stale 冲突保留
草稿和刷新后重试。

### 5.2 提交结果未知 / pending 请求

如果保存或恢复在持久化前后断线/丢响应，绝不换新 request ID 盲重试：

1. 按 `r` 刷新，Versions detail 会显示 pending request ID；或按 `u` 使用原 request ID 恢复。
2. 需要独立只读查询时运行 `molt version --workspace "$workspace" request-status <request-id>`；
   `unknown` 不等于失败。
3. 恢复后核对 generation 未重复追加、snapshot/event 与原回执一致；`v` 可再次查看最后一次成功回执。

Rust 矩阵在 fault-injection kernel 的 `journal.persisted` 前后构造 unknown；工作区 PTY 场景重启 kernel
后验证 `r` 显示 pending、`u` 用原 request ID 恢复且不追加 generation。

### 5.3 文件前向恢复（`b`）

`b` 只恢复当前 `main` 的直接前任文件树，通过一次新的 `commit-files` 前向提交完成，不重写历史。若
`main` 不是 active snapshot、没有 active snapshot、导出校验不匹配或无法确认结果，会显示
`file recovery rejected · not submitted`、`no effect ...` 或
`file recovery result unknown · do not retry`，并保留 request ID/细节。结果未知时先 `u` 或
`request-status`，不要重复提交。

### 5.4 连接、权限与完整性错误

- 启动时 `--version-workspace` 指向未初始化、损坏或不可读的工作区，`molt-tui` 以非零退出并打印
  CLI/连接错误；不会进入一个看似可用的空 TUI。检查路径和权限后重试，或先按
  [个人工作区手册](version-cli.md)初始化工作区。
- state 身份不匹配、输入完整性校验失败、只读 state/workspace、不可读 `broker.lock`、非私有导出父目录、
  只读 `TMPDIR` 等场景下，CLI/kernel 返回非零且 TUI 不降级写入；修复文件权限或更换私有目录后再操作。
- 导出校验或清理失败会 fail closed，不读取或保留部分树；Diff 显示 `ERROR` 并保留清理结果，退出时重试。
- JSONL 会话文件格式错误行会被跳过并在 Tree 详情计数；目录/文件读取失败显示
  `SESSION STORE ERROR` / `load failed`，不会回退显示 Mock 节点。

## 6. 验收与诊断命令

相关子集优先，日志与状态目录放在仓库外：

```bash
PYTHONDONTWRITEBYTECODE=1 ./scripts/tui_gate.sh
```

该门禁依次执行 `cargo fmt --all -- --check`、`cargo test -p molt-tui --offline`、
`cargo clippy -p molt-tui --all-targets --offline -- -D warnings`、
`scripts/tui_pty_acceptance.py --molt-bin <PATH>`（真实 PTY 与 `molt tui` launcher）和
`scripts/tui_acceptance.py --molt-bin <PATH>`（版本工作区验收矩阵）。所有步骤离线，`TMPDIR` 使用
私有临时目录并检查清理。

单独运行：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 scripts/tui_pty_acceptance.py --molt-bin "$molt_bin"
PYTHONDONTWRITEBYTECODE=1 python3 scripts/tui_acceptance.py --molt-bin "$molt_bin"
"$molt_bin" tui --mock --selftest --width 80 --height 24
"$molt_bin" tui --mock --selftest --width 120 --height 40
```

候选包离线 smoke（不覆盖已有归档，输出到仓库外独立目录）：

```bash
out=$(mktemp -d /tmp/molt-tui-bundle.XXXXXX)
CARGO_NET_OFFLINE=true UV_OFFLINE=1 \
  packaging/release/build-linux-x86_64.sh "$out"
(cd "$out" && sha256sum -c molt-*-linux-x86_64.tar.gz.sha256)
mkdir -p "$out/extract"
tar -xzf "$out"/molt-*-linux-x86_64.tar.gz -C "$out/extract"
bundle=$(find "$out/extract" -mindepth 1 -maxdepth 1 -type d)
tmp_home=$(mktemp -d /tmp/molt-tui-home.XXXXXX)
HOME="$tmp_home" MOLT_TUI_BIN="$bundle/bin/molt-tui" \
  "$bundle/bin/molt-tui" --mock --selftest --width 80 --height 24
```

若当前离线环境缺少 uv/cargo 构建缓存，记录失败命令与该环境限制，并至少运行已安装入口或仓库外二进制
的 `--selftest`/`--mock` 入口 smoke；不要把离线跳过写成候选包验收通过。证据应记录精确路径、SHA-256、
隔离安装位置、完整命令、cwd、环境、退出码和源码状态（可用仓库外
`~/.local/state/molt/work/<本次唯一目录>/`）。

## 7. 已知缺口与 CLI-only 边界

- **P1 能力未交付**：没有 TypeScript agent/broker、真实权限/审批引擎、bwrap 工具执行器、MCP 客户端、
  子 agent、记忆、SSE/HTTP agent 或 config DAG/routing 后端。Live Approval、config DAG/diff/routing/apply、
  Tree fork/rollback、Diff apply/restore/pager 保持明确不可用，不得演示为真实能力。
- **A+ 原型范围**：Versions 的 active 操作仅作用于显式连接的本地工作区，Live Settings 仅提供脱敏摘要。是否纳入正式门槛待评审。
- **草稿范围有限**：Versions 的 `e`/`s` 只编辑并提交 `config.json` 草稿，`tool.json` 固定为内置 echo；
  这不是通用配置编辑器。
- **凭据边界是 C1 现状**：Live Chat 的 provider key 由 TUI 进程内存持有（`molt-tui` 直接调用 provider），
  不是目标态 agent 隔离；脱敏展示不等于密钥隔离。
- **JSONL 不是事务历史**：`$HOME/.local/share/molt/sessions/*.jsonl` 是本地聊天日志，append-only，
  不是 kernel 事务历史或外部事实证据；其 pin/mark 仅在 TUI 进程内有效。
- **验收范围**：PTY 与验收矩阵不调用真实模型/网络；Live 场景使用关闭的 loopback 与缺失凭据。
  `scripts/tui_pty_acceptance.py` 由 `scripts/tui_gate.sh` 和 CI TUI 步骤调用，不随 `cargo test` 自动运行。
  候选包 smoke 验证 CLI/TUI/kernel 入口和 selftest，不等同于每个真实终端尺寸的人工试用记录。
- **入口行为（Q11/X2 已确认）**：裸 `molt` 在双 TTY 且缺失 `molt-tui` 时向 stderr 输出诊断并退出 2；
  非 TTY 或 `MOLT_NO_TUI=1` 时打印 help 并退出 0；显式 `molt tui` 缺失二进制退出 2。
- **平台与安装包**：TUI 仅支持 Linux x86_64；候选 tarball 与系统包安装器不同，原生 deb/rpm/Arch 包
  有各自安装说明和验证入口，不由此文档替代。

## 8. 非声明

本文不声称 P1 agent 闭环、formal C-1 PASS、真实模型调用、外部业务成功或跨系统事务原子性。
`molt` 的提交只证明受管本地状态已持久化；外部业务是否执行、是否取消必须由外部系统或独立证据确认。
