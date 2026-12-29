# P1 M0 决策记录（2026-12-29）

FeiSaMa 于 2026-12-29 回复“均允许”，批准 G 板块 A+、Q11/X2、推送/PR、P1 M0/M1 启动与用户级 Node 24 安装。本记录只覆盖 P1 M0/M1 边界，不改变正式 C-1 状态。

## 已批准 / 采用推荐值

- P0-1：启动 P1 M0，并进入 M1 首个离线切片。
- P0-2：按 spec §17 分阶段，P1 单独设门禁；不把 P2 写入引入 P1 验收。
- P0-3：用户级官方 Node 24 隔离目录；实测安装 `v24.24.0` 于 `~/.local/share/molt/toolchains/node-v24`，未改系统 `/usr/bin/node`。
- P0-4：M1 纯离线权限判定核心 + 审批状态机；不接 kernel/TUI/工具执行/网络/模型/持久化。
- P0-5：bwrap/真实沙箱仍待宿主 `systempaths=unconfined` 或合格机，不在 router 内降级裸跑。

## 开放项推荐值（按“均允许”采纳，实现前复核）

| ID | 采用值 |
|---|---|
| Q1 | agent 数据根 `~/.local/share/molt/agent/`；token 放 `$XDG_RUNTIME_DIR/molt/agent-<uid>.json` |
| Q2 | Node 24 `node:sqlite` 实测通过 FTS5 + trigram（Node 24.24.0 / SQLite 3.54.1）；无需 `better-sqlite3` |
| Q5 | fork 复制行 |
| Q7 | auto 路由 N=5；成功=turn 完成且无用户回退 |
| Q8 | provider 在沙箱外；remote MCP 默认关、显式 allowlist |
| Q9 | `always` 作用域 session + 24h TTL |
| Q12 | 单 TUI 多 workspace；多客户端 P2 |
| A5 | `test_project_cli.py` 可作 golden 夹具来源，复用范围在接线前复核 |
| A6 | kernel manifest 额外 root 键与 Python 忽略未知 root 需回归验证后再定稿 |

## 当前实现 / 非声明

- M1 代码在 `agent/src/`，契约在 `contracts/`；首切片后 Node 24 测试覆盖扩展为权限 P 矩阵离线用例、审批超时/重放/隔离、SQLite 正负例、OpenAPI 语义与事件 schema 负例（测试数见执行记录）。
- 仅纯离线判定与内存状态机；没有工具执行、bwrap、SQLite 会话服务、TS broker、SSE/HTTP agent、TUI 接线。
- 正式 C-1 仍 `unmet`，`tools/c1_equivalent/run.py` 仍 `BLOCKED`；既有正式门禁/证据未改。
