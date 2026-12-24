# C-1 私有 provider 与 MCP 配置

2026-12-22 离线检查本机软件包与二进制。帮助命令在无外部网卡的独立网络命名空间和临时 HOME 下运行。未读取真实配置或凭据，未启动 harness、MCP 或模型。

| 组件 | 本机观察与渲染约定 |
| --- | --- |
| OpenCode 2.6.4 | 自定义 provider 使用 `provider.local`，模型为 `local/<alias>`。用 `npm = "@ai-sdk/openai-compatible"`、`options.baseURL` 和 `models` 配置。二进制包含将 `enabled_providers` 转为 provider 使用规则的逻辑，以及 `autoupdate: false`、`share: "disabled"` 的处理。配置仅允许 `local`。 |
| OpenCode MCP | `mcp add --help` 支持 `-- <command...>`。本机声明的本地 MCP 字段为 `type: "local"`、`command` 数组，可选 `cwd`、`environment`、`disabled`。本模块以 `disabled: false` 启用，省略 environment。 |
| Codex 0.179.0 | `model_provider = "local"`，`[model_providers.local]` 包含 `name`、`base_url`、`wire_api = "responses"`。二进制明确提示 `chat` 已不受支持。`mcp add --help` 支持 `-- <COMMAND...>`、`--env`，渲染为 `[mcp_servers.c1_bridge]` 下的 `command`、`args`、空 `env`。 |
| llama-server b13146 | 安装包的服务器实现库包含 `/v1/chat/completions`、`/v1/models`、`/v1/responses` 路由字符串。该构建在指定模型下能否响应 `/v1/responses`，以及流式事件和工具调用 ABI 是否兼容 Codex，均需实测。 |

渲染器仅接受 `127.0.0.1`、明确端口和无斜线的模型 ID。OpenCode 可选用固定合成占位 `c1-synthetic-placeholder`。Codex 不输出认证字段。MCP 桥可执行文件应放在角色内的 `/c1-tools` 只读挂载，参数只接受 `--stdio` 或配有 `/workspace` 内绝对路径的 `--workspace`、`--socket`、`--state-dir`。OpenCode 传入 workspace 时会约束这些参数并设置桥的 `cwd`。路径校验仅检查文本。启动器须验证挂载、符号链接及桥的来源。

后续集成时，先验证两套配置在各自真实加载器中的合并结果。启动器需隔离 HOME、工作区配置、代理和凭据环境，并保持网络只在角色内回环。本机 OpenCode 二进制可见 `OPENCODE_DISABLE_MODELS_FETCH`、`OPENCODE_DISABLE_AUTOUPDATE` 和 `DO_NOT_TRACK`；下一步应在隔离启动器设置并实测生效范围。还需确认 SDK 已离线提供，以及没有额外的目录、插件、遥测或网络副作用。先独立验证 Chat Completions 和 Responses 的握手、SSE 及工具参数，再验证 MCP 初始化、工具枚举和调用回执。当前仅完成配置层离线验收。

## OpenCode 本地 provider 诊断

OpenCode 2.6.4 本机二进制的内嵌 API 说明列出以下顺序。探针使用新连接发出每次请求。

1. `POST /api/session` 使用 `model: {"providerID":"local","id":"<alias>"}` 创建会话。
2. `POST /api/session/{sid}/prompt` 提交 `text` 和 `resume: true`，从 `data` 读取入队消息 ID。
3. `POST /api/experimental/session/{sid}/wait` 等运行结束，随后 `GET /api/session/{sid}/message?order=asc` 读取含完成时间的 assistant 项。探针要求会话对应的用户消息、预期模型、停止原因和去除首尾空白后的 `OK`。

配置由 `render_opencode_config` 生成，`enabled_providers` 只含 `local`。CPU 服务使用
`--device none`、`-ngl 0` 和 `--n-predict`。该生成参数的实际执行及 OpenCode SDK 的离线加载仍待实测。
`raw/` 保存探针作为客户端发送和收到的 HTTP 字节、服务标准输出及标准错误；探针未在
OpenCode 与 llama-server 的连接上插入代理，因此该连接的原始字节与 SSE 兼容性未独立核验。

2026-12-22 的唯一一次实机校准在版本门禁处 BLOCKED。二进制返回 `opencode v2.6.4`，
初版只接受 `2.6.4`。隔离检查通过，命名空间和外层启动器均证实完成清理。已修正版本匹配
并用离线测试覆盖该格式，未再次真跑。证据在
`~/.local/state/molt/work/2026-12-22-c1-providerprobe/real/RESULT.json`。
OpenCode 配置实际生效、两服务接线和模型生成仍未确认。该诊断不会改变 C-1 正式门禁。

## OpenCode MCP stdio 真实接线诊断（2026-12-24）

在隔离沙箱（仅 lo、无默认路由、隐藏宿主路径/凭据、`/project` 与 `/c1-tools` 只读、`/workspace` 私有 tmpfs）内，真实 OpenCode 2.6.4 + CPU llama-server（qwen3.5-9B）通过 `real_provider_probe --mcp-bridge` 完成一次最小 MCP 工具闭环诊断：

- OpenCode 用 `render_opencode_config(..., mcp_command=["/c1-tools/mcp_stdio", "--stdio", "--workspace", "/workspace", "--state-dir", "/workspace/mcp-state"], workspace="/workspace", tool_call=True)` 渲染私有配置。实际加载器需要模型条目 `tool_call: true`（模型能力开关），以及 MCP 条目 `enabled: true`、`codemode: false`，才会把该本地 MCP 的工具暴露给模型。
- `mcp_stdio.py` 是只读诊断桥入口，只提供 `list_files` / `read_file`（`submit_request` 返回 `submit_disabled`），要求环境变量 `MOLT_C1_MCP_DIAGNOSTIC=1`，原始 JSON-RPC 帧及 PID/PPID 记录在 `/workspace/mcp-state/bridge-<pid>.jsonl`，运行后回收为证据。
- 2026-12-24 真实真跑（`~/.local/state/molt/work/2026-12-24-c1-mcpbridge/real-mcp2/RESULT.json`）：`PASS`，reason `isolated_mcp_tool_reply_observed`；`initialize`、`tools/list`（`list_files`、`read_file`）和 `tools/call` 全部成立。Qwen3.5 实际调用 `c1_bridge_list_files({"path": "."})`，返回的 `structuredContent` 列出预置文件 `molt-c1-marker.txt`，tool_receiver 回执与桥 trace 一致，OpenCode、llama-server 与桥进程/监听全部清理。
- 限制：这是**诊断**（`diagnostic=true, formal=false`），只覆盖一次 `list_files` 真实工具调用；`read_file` 只有离线测试，未验证写/提交、多轮或其他模型。不改变 `run.py` 固定 `BLOCKED`、正式门禁、证据等级或 C-1 结论。
- 首次尝试因实现中途的启动器 fd 传递缺陷得到 `sandbox_setup_or_worker_failed`（记录保留在 `real-mcp/`，不作为结论）；修正后 `real-mcp2` 通过。

## Codex 空基础指令诊断

`python -m tools.c1_equivalent.real_codex_provider_probe` 默认省略
`thread/start.params.baseInstructions`，保留 Codex 默认编码指令。显式传入
`--empty-base-instructions` 时，该字段固定为空字符串，移除默认编码指令。
开关不接受值，探针不会自动重试或切换模式。隔离、文件摘要锁定和
`--allow-codex-provider-probe` 授权仍然有效。

`RESULT.json` 和 `SUMMARY.md` 将此模式标为 `base_instructions_mode=empty`，缺省标为
`default`。空指令模式仅验证最小单轮连通性。llama-server 可能仍警告跳过 namespace 工具和
`web_search`，因此不验证工具可用性或默认 Agent 工作负载。结果保持 `diagnostic=true`、
`formal=false`，正式 C-1 仍未达标。

## Codex MCP stdio 真实接线诊断

`real_codex_provider_probe --mcp-bridge` 为隔离 Codex app-server 增加默认关闭的只读 MCP 诊断。该模式仅在角色沙箱中创建 0700 私有 tmpfs `/workspace`，写入合成 marker 文件和 MCP trace 状态目录，并通过只读 fd 将 bridge 绑定到 `/c1-tools/mcp_stdio`。`render_codex_config(..., mcp_diagnostic=True)` 在私有 `[mcp_servers.c1_bridge]` 中只注入 `MOLT_C1_MCP_DIAGNOSTIC=1`（实测 Codex 启动 MCP 时不会继承 worker 的该变量，缺它会握手前退出）；其他宿主凭据不进入角色环境，网络仍限制在隔离网络命名空间的回环。诊断提示要求 Codex 调用 `c1_bridge_list_files`，探针核验 MCP `initialize`、`tools/list`、`tools/call` 的原始帧、进程与 Codex PID/PPID 关系、预置文件的 `structuredContent`、tool_receiver 回执和最终回答。必须配合 `--empty-base-instructions` 使用，以避开默认编码指令已知的模板错误。

**2026-12-24 真实隔离诊断结果：BLOCKED**（`~/.local/state/molt/work/2026-12-24-c1-codex-mcpbridge/real-run-final4/RESULT.json`；`diagnostic=true, formal=false`）：

- MCP 桥在隔离沙箱内成功启动：`initialize=PASS`（protocolVersion `2025-06-18`）、`tools/list=PASS`（`["list_files", "read_file"]`），桥进程与 Codex PID/PPID 绑定成立；`tools/call` 未发生。
- 在 thread/start 后等待 `mcpServer/startupStatus/updated=ready` 再发 turn/start，Codex 发往 llama-server 的 `/v1/responses` 请求中因此多了一组工具，但 llama-server 日志记录跳过 **4** 个 `unsupported Responses tool type 'namespace' skipped`（无 MCP 基线为 3 个）及 1 个 `web_search`。模型最终回答明确说当前工具集中没有 `c1_bridge_list_files`，只列出 `list_mcp_resources` 等通用工具。
- 结论：Codex 0.179.0 把 MCP 工具暴露为 Responses 请求中的 `namespace` 类型工具，而本机 llama-server b13146 的 `/v1/responses` 尚不支持该工具类型并静默跳过；模型因此看不到 `c1_bridge` 工具，无法发起 `tools/call`。探针结果 `BLOCKED`、reason `mcp_tool_call_or_expected_reply_not_observed`，`mcp.server_skipped_tool_types={"namespace":4,"web_search":1}`。
- 这是协议/服务器能力阻塞，不能靠探针配置绕过；需维护者决定后续路线（例如升级/修改 llama-server 支持 Responses namespace 工具，或引入/评审 Responses→Chat 转接层，或换用兼容 Responses 工具类型的模型服务器）。
- 该路径仍是诊断，结果标记 `diagnostic=true`、`formal=false`，不影响 `run.py` 的固定 BLOCKED 或 C-1 正式结论。协议不兼容、没有实际工具调用或隔离条件不成立时，结果保留原始证据并报告 BLOCKED/FAIL，不进行自动重试或降级。离线单测只能验证本地逻辑，不能替代真实 Codex 与 llama-server 的校准。
