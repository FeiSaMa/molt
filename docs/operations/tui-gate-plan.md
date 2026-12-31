# TUI 完整可用门槛（G0 决策与计划）

- 日期：2026-12-29
- 基线：`work/gui-integration` @ `58a50d3`（本分支 `work/gui-g0-gate`）
- 状态：提议，待维护者确认；本文不是验收通过记录
- 依据：[TUI 集成契约](tui-integration.md)、[v3 Agent/TUI Spec](../v3-agent-tui-spec.md)、[架构](../architecture.md) 与当前 `crates/molt-tui/`、`scripts/` 实现

## A+ 独立原型（work/gui-aplus-proto，基于 8f000fa）

以下 G0 矩阵和缺口保留选项 A 基线。原型在该基线上追加以下验收范围，是否合入与正式门槛另行评审。

- Versions 用 `x` 选分支头、`z` 选历史目标，`j/k` 浏览、`y` 确认、`Esc/n` 取消。确认前复查工作区，CLI 校验 generation 和 switch 的 head。冲突须刷新，未知结果先查状态并按原请求恢复。
- Live Settings 按 `g` 只读预览 active 受管 `config.json`，仅放行已知 reply_format 枚举。配置 DAG、权限及其他未接入面板维持原有边界。详见[快速入门](tui-quickstart.md)。
- `scripts/tui_gate.sh` 中 Rust 矩阵的 `fixed_reader` 经真实 CLI/kernel 验证取消、确认、并发过期、分支头和固定读者、80×24 脱敏渲染。pending 故障场景检查恢复提示，单测覆盖未知回执与隐藏字段。真实 PTY 在恢复后另开会话验证回退、切换、CLI 状态及 Settings 脱敏。

## 1. 决策摘要

1. 本轮“完整可用 GUI/TUI”门禁**不以 TS agent / TS broker / 权限引擎为前置**。门槛建立在已交付的 Python `molt` CLI、Python `version` broker 与 Rust kernel 事务路径上。
2. 采用“现行路径完整可用”最小门槛（选项 A）：真实终端可用、Live 面板 fail closed、最小验收矩阵有仓外可重复证据、文档/安装/错误恢复入口齐全。
3. P1 能力保持现状并显式显示不可用：Approval、Settings 的 config DAG/diff/routing/apply、Live Tree 的 fork/rollback、Live Diff 的 apply/restore、工具执行/沙箱/记忆/MCP/SSE agent 不纳入本轮，另设 P1 门禁。
4. 本轮不产生、不替代、不声称 formal C-1 PASS；不触碰 `tools/c1_equivalent/run.py`、正式门禁/证据与 kernel 语义。验收只用合成/脱敏数据、临时 state 与关闭的 loopback endpoint，不调用真实模型或网络。

## 2. 当前覆盖矩阵

### 2.1 屏幕、入口与数据源

| 能力 | 当前实现 | 真实源 / 写路径 | 已知限制 | 现有覆盖 |
| --- | --- | --- | --- | --- |
| `molt` / `molt tui` 入口 | 双 TTY 无参进入 TUI；显式 `molt tui`；`MOLT_NO_TUI=1` 关闭；仅 Linux x86_64 | 无（启动器） | 双 TTY 缺 `molt-tui` 为 stderr 诊断 + exit 2；非 TTY / `MOLT_NO_TUI=1` 为 help + exit 0；显式 `molt tui` 缺 binary 为 exit 2（Q11/X2 已确认并收口） | `tests/test_cli_tui.py`、PTY launcher 场景 |
| 终端与布局 | 80x24/120x40、启动居中、侧栏断点、`TERM=dumb`/非 TTY 提示、运行中 resize、Ctrl+Q 退出、`--selftest` | 无 | 无鼠标/主题 CLI；真交互仅由独立 PTY 脚本覆盖 | render/interaction 测试、`scripts/tui_pty_acceptance.py` 11 场景 |
| Chat | Live 直连 DeepSeek provider；Mock `t` 演示流；Ctrl+N/O 管理本地 JSONL 会话；`y` OSC 52 复制 | provider HTTP（当前仅内存 key）；`~/.local/share/molt/sessions/<id>.jsonl` | TUI 进程持 provider key（C1 边界现状）；无 agent loop、工具调用、审批、记忆、SSE | provider 单测、interaction/PTY 离线场景 |
| Versions 工作区 | `--version-workspace` 经子进程 `molt version` → Python broker → kernel；Ctrl+V 面板：refresh、draft 编辑、`commit-files` 合成提交、回执、history/filter、audit、`p`/`l` pin/read、`b` 文件恢复（前向 commit）、`u` pending recover、`t` 切到固定树视图 | `molt version status/show/export/commit-files/history/audit/recover` 等现有 CLI | 无 TUI 发起的 active `switch`/`rollback`；draft 只编辑 `config.json`，`tool.json` 固定 echo；PTY 已覆盖真实工作区主闭环，但不替代 Rust 矩阵的故障与错误分支 | `tests/tui_acceptance.rs` 14 场景（含权限/导出与 audit digest 回退）、`scripts/tui_pty_acceptance.py` 2 个真实工作区场景、fake-CLI interaction 测试、render 测试 |
| Live Tree | 未连接工作区时只读本地 JSONL 会话/事件，支持展开、过滤、刷新、格式错误计数；连接 `--version-workspace` 时展示固定 snapshot 文件树 | 本地 JSONL（非事务）/ 固定 snapshot 导出 | JSONL append-only，`f` fork / `r` rollback 明确拒绝；不是 kernel 事务历史或外部事实证据 | interaction/render 测试、PTY 离线场景 |
| Live Settings | 只读 provider 视图：model、脱敏 endpoint、配置状态、凭据已配置但隐藏；单独显示 WORKSPACE state/generation/active | TUI 已解析 provider 配置 + workspace `status` | 无 config backend；config DAG/diff/routing/apply 逐项声明不可用并拒绝按键；无字段编辑 | interaction/render 测试、PTY 离线场景 |
| Live Diff | 只读比较活动受管快照与 descriptor 单父；hunk、unified/split、刷新；二进制/非文本/超限摘要；私有导出校验后清理 | `molt version status/show/export`（只读） | merge 多父/根/非受管快照显式不支持；apply/restore/pager 拒绝；当前 PTY 只覆盖“无工作区 unavailable”，未覆盖真实工作区 diff | interaction/render 测试、Diff 集成测试 |
| Approval | Mock 完整 modal（once/always/reject、saved rules） | MockData | Live 无真实权限引擎，面板显式 unavailable 并拒绝决策；`a` 在 Live 不打开真实审批 | interaction/render 测试、Live fail-closed 测试 |
| 帮助与恢复入口 | `?` 帮助覆盖；`u` recover pending、`b` 前向恢复；文档见 `version-cli.md`、`tui-integration.md` | 现有 CLI 恢复路径 | 帮助仍偏主键位；安装/快速开始、不可用原因、错误恢复和已知缺口未集中成单页；候选包 smoke 仅跑 `selftest` 而非真实交互 TUI | 单测、文档、CI packaging smoke |
| 验收入口 | `scripts/tui_acceptance.py`（真实 CLI + fault-injection kernel，14 场景）；`scripts/tui_pty_acceptance.py`（真 PTY，11 场景，含 2 个临时 `--version-workspace` 工作区场景与 Q11/X2 缺失入口场景）；`scripts/tui_gate.sh` 统一门禁；cargo fmt/test/clippy | 均在仓库外临时目录运行 | 没有按门槛要求归档的合并后仓外证据；PTY 工作区场景未在候选包安装环境重复；未覆盖 TUI 内 active switch/rollback | 脚本本身与 board 记录（本文不声明 PASS） |

### 2.2 对 `tui-integration.md` 最小验收矩阵的对照

| 矩阵项 | 已有覆盖路径 | 本轮门禁前缺口 |
| --- | --- | --- |
| 首次连接 | `first_connect_status_handshake`、`state_id_mismatch_rejected` 验证握手 `state_id`、篡改身份 exit 2、缺失工作区拒绝；PTY 工作区场景显示握手 `state_id` | state 不符/缺失工作区尚未在真 PTY 中覆盖退出与错误文案 |
| 提交 | `commit_files_tui_save` 验证 draft + `commit-files`、generation/snapshot/request ID、回执；PTY 工作区场景经 `Ctrl+V`、编辑、`s`、`v` 完成提交并核对回执/request ID | 未在 PTY 中覆盖提交响应未知后的查询/恢复文案（由 unknown 场景与 Rust 矩阵覆盖） |
| 固定读取 | `fixed_reader` 验证旧 pin 在后续提交后仍读旧树，新 pin 读新树；PTY 工作区场景在真终端验证 `p`/`l`/Tree 展示 | 无 |
| 回退 | `file_recovery` 验证 `b` 前向 commit 恢复 `main` 直接前任；`rollback_fixed_reads` 验证 CLI rollback 后新旧读者与 TUI 状态；PTY 工作区场景验证 `r` 后 `b` 恢复前任树 | TUI 无 active `switch`/`rollback` 操作；若门槛要求“界面内完成回退”，需新增按键与测试（A+），否则明确为 CLI 边界 |
| 冲突 | `conflict_stale` 验证 stale generation/head exit 3、编辑保留、TUI 基线漂移拒绝且不写；TUI stale save 报冲突并保留 draft，refresh 后一次提交成功；PTY 工作区场景验证 stale `s` 显示错误并保留草稿 | 无 |
| unknown 恢复 | `unknown_pending_precommit`/`postcommit`（fault-injection kernel）验证原 request ID、重启后 `recover`、不追加 generation、禁止新 ID 盲重试；PTY 工作区场景以 `journal.persisted` 制造 pending 后重启并验证 `r` 显示与 `u` 恢复 | postcommit 丢响应的真 PTY 重启路径尚未单独覆盖（Rust 矩阵已覆盖） |
| 审计 | `history_audit` 验证 reason、after 文件哈希、digest pending、事件定位；PTY 工作区场景经 `h`/`a` 展示 history 与 audit 回执；`audit_digest_fallback` 验证失败 worker 保持 pending/原始记录可读、确定性 digest 变为 available 且原始证据保留 | 未覆盖模型推断类 digest 的未验证声明；损坏/缺失 digest 对象的失败回退无法只经公开 CLI 构造；未在真 PTY 验证审计界面 |
| 权限/完整性错误 | `state_id_mismatch_rejected`、`input_integrity_refusal`、`state_permission_refusal`（只读 state/workspace、不可读 broker lock）、`export_permission_refusal`（非私有导出父目录、只读 TMPDIR 下的 TUI 导出）、导出校验/清理失败测试 | 未在真 PTY 验证错误退出与修复入口；只读文件系统/配额不足等宿主级故障未覆盖 |

## 3. 明确缺口

1. **证据门禁未收口**：两个脚本未形成单一命令，也未进入 CI；没有按门槛要求保存到仓库外的完整证据（精确命令、cwd、环境、退出码、日志、源码摘要/脏树标记）。现有 board 记录不等于正式门禁证据。
2. **UI/API 覆盖断层**：Rust 矩阵仍覆盖更多故障与错误分支；PTY 脚本现已覆盖 mock 入口、离线 Live、不可用面板、resize 与真实 `--version-workspace` 内核工作区主闭环（提交、回执、history/audit、固定读取、stale 冲突保留、`b` 恢复、pending `u` 恢复），但 TUI 内 active `switch`/`rollback` 与权限/完整性错误文案仍未覆盖。
3. **TUI 核心操作边界未裁决**：TUI 可提交、审计、pin/read、前向文件恢复和 recover pending，但不能在界面内发起 active switch/rollback；Settings 不能编辑配置。需明确这是本轮 CLI 边界还是必须补齐。
4. **P1 能力缺失且必须保持不可用**：无 `agent/`、TS、`package.json`、SQLite 会话树、权限引擎、bwrap 工具执行器、SSE/HTTP agent、config DAG/routing；Live Approval/fork/rollback/apply 等已 fail closed，但必须在文档与验收中持续声明。
5. **C1 凭据边界现状**：Chat 直连把 provider key 放在 TUI 进程内存；INV-6 脱敏与 INV-2 不直连 kernel 保持不变，但本轮不能声称目标态密钥隔离。
6. **决策与文档缺口**：Q11/X2 缺 `molt-tui` 时双 TTY 行为已确认（exit 2）并完成 PTY/单测覆盖；帮助/安装/错误恢复/不可用面板原因/已知缺口未集中；候选包安装验收未覆盖真实交互 TUI（仅 `selftest` 与入口 smoke）。

## 4. 最小可接受门槛选项

| 选项 | 范围 | 成本 | 风险 | 结论 |
| --- | --- | --- | --- | --- |
| **A. 现行路径完整可用（推荐）** | 在 Python CLI + kernel + 现有 TUI 上补齐证据、PTY 真实工作区闭环、fail-closed 审计、文档与发布入口；不实现 P1 | 低到中 | 低；不新增 kernel/协议语义，只复用既有 CLI 写路径 | **推荐作为本轮门槛** |
| A+ 现行路径 + TUI 版本操作 | 选项 A + TUI 内 active `switch`/`rollback` 按键，以及只读活动 `config.json` 预览 | 中 | 中；新增 UI 写入口与确认/冲突/刷新测试 | 仅在评审坚持“版本操作也必须在界面内完成”时纳入 |
| B. P1 完整闭环 | TS agent + broker + SQLite + 权限/审批 + bwrap 工具执行 + SSE + 配置 DAG/路由 + 记忆 | 高（多阶段） | 高；依赖 ADR-0020…0025、Q1/Q2/Q8/Q9 与安全/契约评审 | 不作为本轮前置；单独 P1 门禁 |
| C. 仅 Mock 原型 | 只验收 mock 屏幕、selftest 与入口 | 低 | 高；不满足真实工作流与 fail-closed，不能支撑 H01/H02 邀请 | 拒绝 |

### 选项 A 的退出条件

1. **单一门禁与仓外证据**：一条可重复命令依次跑 `cargo fmt --all -- --check`、`cargo test -p molt-tui --offline`、`cargo clippy -p molt-tui --all-targets --offline -- -D warnings`、`scripts/tui_acceptance.py`（带 fault-injection kernel）、扩展后的 `scripts/tui_pty_acceptance.py` 与 `--selftest` 80x24/120x40；证据落在仓库外独立目录，记录完整命令、cwd、环境、退出码、日志与源码摘要（脏树时记录 diff 摘要）。
2. **最小验收矩阵 8/8 有自动覆盖**：首次连接、提交、固定读取、回退、冲突、unknown 恢复、审计、权限/完整性错误均无 BLOCKED；补齐 EACCES/只读 state 场景；unknown 至少由 fault-injection 测试覆盖并在 TUI 路径/渲染中可验证；回退采用 `b` 前向恢复 + CLI active rollback 的已声明边界，或经确认采用 A+。
3. **真实终端核心闭环**：在隔离临时 HOME/state 下经 `molt tui --version-workspace`（或 `--molt-bin` 指向目标入口）完成连接、提交、查看回执/request ID、history/audit、固定读取、文件恢复、冲突保留、unknown 恢复与明确错误退出；无真实模型/网络请求，使用合成工作区。
4. **Live fail closed**：所有无真实后端的面板显示不可用及原因并拒绝动作；Mock 只在 `--mock`/`--selftest` 显式出现；Live 不把 Mock 数据标为真实；不新增绕过 `KernelClient`/CLI 的写入口。
5. **文档与发布入口**：安装/启动（`molt`、`molt tui`、`MOLT_TUI_BIN`、候选包路径）、完整键位/帮助、不可用面板原因、错误恢复（pending、state 不符、导出失败、权限拒绝）、已知缺口与 CLI-only 边界集中记录；候选包在外仓库外安装后验证 `molt-tui --selftest` 与入口 smoke，记录精确路径、SHA-256 与源码绑定。
6. **非声明**：不声称 P1 agent 闭环、不声称 formal C-1 PASS、不声称外部业务成功或真实模型调用。

选项 A 的主要取舍是用户仍会遇到明确的不可用面板（Approval、config DAG、fork/rollback、Diff apply），但所有核心受管状态工作流可通过现有 TUI Versions 与 CLI 完成。选项 B 才需要把这些面板变成真实能力。

## 5. 无需 TS agent 与真正需要 P1 的边界

| 能力 | 无需 TS agent？ | 说明 |
| --- | --- | --- |
| 入口、布局、resize、`TERM=dumb`/非 TTY、帮助、selftest、主题/logo | 是（已有） | 纯 TUI/Rust 层 |
| Live Chat 基础流式对话与 JSONL 会话 | 是（已有，边界需如实记录） | 当前直连 provider；不包含工具循环/权限/记忆 |
| Versions 工作区提交、回执、history/audit、pin/read、`b` 前向恢复、`u` recover | 是（已有） | 复用现有 `molt version` CLI 与 kernel 语义 |
| Live Diff 只读单父对比、Live Settings 只读 provider 视图、Live Tree JSONL/固定树只读 | 是（已有） | 只读；不改变受管状态 |
| TUI active switch/rollback、活动 config.json 只读预览 | 是（可新增，需确认范围） | 复用现有读/写 CLI，不要求 P1；属于 A+ 可选切片 |
| Approval 真实决策、saved rules、工具执行、bwrap 沙箱、MCP、子 agent、记忆 | 否，需要 P1 agent/权限引擎/工具执行器 | 没有真实工具调用与权限引擎时，Approval 只能是 Mock；不得伪造 |
| Settings 的结构化配置 DAG、diff、routing、apply | 否，需要配置后端（按 ADR-0025 由 agent 侧承担） | Versions 的 `config.json` 纯文本提交不等同于配置 DAG |
| Live Tree fork/rollback、SQLite 会话树与事件恢复 | 否，需要 P1 会话存储 | 现有 JSONL 是 append-only 本地聊天记录，不应发明 fork/rollback 事务 |
| Diff 单 hunk apply / restore | restore 已有替代（Versions `b`）；通用 apply 需要工作区写路径与权限模型（P1 或另立 ADR） | 本轮保持 Diff 只读 |
| TUI 不持 provider key（目标态 C1） | 否，需要 P1 agent | 本轮继续按“TUI 进程持 key”评估信任边界 |
| TS broker golden、SSE 断线重放、跨进程状态恢复 | 否，属于 P1/P2 | 需 `agent/`、Node 工具链与 golden 门禁 |

## 6. 优先工作分解

1. **W1（P0，门禁骨架）**：建立单一 TUI 门禁脚本/命令并产出仓库外证据目录；把 `scripts/tui_acceptance.py`、`scripts/tui_pty_acceptance.py` 及 cargo 检查串起来，记录环境与源码摘要。可在 CI 增加报告性步骤，但不替换或伪造正式 C-1 门禁。
2. **W2（P0，真实工作区 PTY 闭环）**：扩展现有 PTY 脚本，在临时内核工作区上经 `molt tui --version-workspace` 驱动 `Ctrl+V`、draft 提交、回执、history/audit、pin/read、`b` 恢复、冲突/错误显示与 80x24/120x40 resize；不调用模型/网络。当前已在 `scripts/tui_pty_acceptance.py` 加入两个真实工作区 PTY 场景（覆盖至 pending `u` 恢复；详见 `tui-integration.md`），仍需在门禁运行中保存仓外证据并由维护者复核。
3. **W3（P0，矩阵补齐）**：补显式权限（EACCES/只读 state）场景、PTY 冲突与错误文案、audit digest 失败回退（如 CLI 可构造）、unknown 重启后 TUI 路径；重跑矩阵并把结果落入 W1 证据。
4. **W4（P0，fail-closed 与文档）**：审计 Live 下所有 Mock/演示标签与按键拒绝路径；集中更新安装/启动、键位/帮助、不可用原因、错误恢复、CLI-only 边界、已知缺口；保存候选包外仓库安装 smoke 记录。
5. **W5（已确认）**：Q11/X2 双 TTY 缺 binary 行为确认并收口为 exit 2（非 TTY 保持 help + exit 0）；A+ 原型已合入并补齐 TUI switch/rollback 与活动 config.json 只读预览及测试。
6. **W6（P1，单独门禁）**：按 ADR/契约推进 agent/broker/权限引擎、工具执行与 bwrap、配置 DAG/路由、SQLite 会话树、记忆/MCP/SSE；在 P1 验收前保持 Live 相应面板不可用。

## 7. 明确不做 / 不声称

- 不把 `tools/c1_equivalent/run.py`、正式门禁、既有证据或 kernel 语义纳入本轮改动；不标记 formal C-1 PASS。
- 不调用真实模型、网络、外部账号或正式用户 state；所有验收使用合成数据与临时目录。
- 不把 MockData、JSONL 会话、本地摘要或工具自报结果当作真实外部业务证据。
- 不因本轮门槛通过而声称 P1 agent、权限引擎、配置 DAG、会话 fork/rollback 或 TUI 目标态密钥隔离已交付。
