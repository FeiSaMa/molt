# C-1 私有 provider 与 MCP 配置

双端最终诊断记录及验收边界见 [C1-IA/1 诊断矩阵](C1-IA-DIAGNOSTIC-MATRIX.md)。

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

### 上游 Responses namespace 支持的本地验证（2026-12-24）

上述阻塞与 llama.cpp issue #23229（`tools[].type = "namespace"` 被静默丢弃，Codex CLI 的 MCP 工具无法到达模型）一致。截至本日上游尚未合并修复，存在开放 PR #35213（分支 `fxpw/llama.cpp:responses-mcp-namespaces-master`，提交 `a0874f6`），在 Responses JSON/SSE 路径保留 MCP tool namespace 并为 SSE 事件补 `sequence_number`。

为验证探针接线本身，当日基于该上游提交在 ThinkPad 本地静态构建了隔离用 `llama-server`（Vulkan，`-DBUILD_SHARED_LIBS=OFF`，使用本地 `~/dev/Vulkan-Headers`；二进制 sha256 `8fa023fcf9aa94f64feb7df6954839fec48f7775434da6b2308c01967bc96697`，未安装到系统）。真实诊断按 `--ctx-size 8192`、`--max-tokens 512` 运行，原因与修复：

- stock llama-server b13146 仍复现 BLOCKED；换用该构建后 `unsupported Responses tool type 'namespace' skipped` 消失（仅剩 `web_search`），模型实际选择 `ns_mcp__c1_bridge___list_files` 并传入 `{"path":"."}`，Codex 将其路由到 `c1_bridge/list_files`。
- 首次 patched 运行被 Codex 拒绝：`MCP tool call requires approval, but approval policy is never`。此前 `mcp_server.py` 的只读工具定义缺少 `annotations.readOnlyHint`，且诊断配置没有审批模式。
- 修复：`mcp_server.py` 给 `list_files`/`read_file` 增加 `annotations: {"readOnlyHint": true}`；`render_codex_config(..., mcp_diagnostic=True)` 只在诊断 MCP server 配置中写入 `default_tools_approval_mode = "approve"`（该模式只启用只读工具，`submit_request` 仍禁用；非诊断配置不变并受严格结构校验）。
- 最终真实隔离运行（`~/.local/state/molt/work/2026-12-24-c1-codex-mcpbridge/real-run-patched3/RESULT.json`）：**PASS**，reason `isolated_codex_mcp_tool_reply_observed`；MCP `initialize`/`tools/list`/`tools/call` 均 PASS，`calls=[list_files({"path":"."})]`，`structuredContent={"count":1,"files":["molt-c1-marker.txt"],"path":".","tool":"list_files"}`，最终回答 `The current directory "." contains one file: **molt-c1-marker.txt**.`；`mcp.server_skipped_tool_types={"web_search":2}`，清理完成、无残留进程。

这说明 Codex 隔离 MCP 接线在模型服务器支持 Responses namespace 工具时可端到端完成真实只读工具调用与回执。由于上游 PR #35213 尚未合并、库存 b13146 构建仍为 BLOCKED，该 PASS 依赖本地构建的上游分支二进制，证据保持 `diagnostic=true`、`formal=false`，不改变 `run.py` 固定 BLOCKED 或 C-1 结论；是否采用/固定 patched server 或等待上游合并由维护者决定。

## 真实 R 固定快照读取诊断（2026-12-24）

`real_provider_probe` 增加默认关闭的 `--snapshot-dir DIR --snapshot-file REL --expect-token TOKEN`（必须同时 `--mcp-bridge`）。`snapshot_input.py` 以不跟随符号链接的方式捕获受限 UTF-8 目录（最多 32 条目、深度 6、单文件 1024 字节、总量 4096 字节、仅独立普通文件，并核对捕获期间设备/inode/大小/时间未变）。`expect_token` 在目标文件恰好出现一次、整个树也只出现一次且不出现在路径中。worker 把精确快照写入沙箱 `/workspace/files`，prompt 指示调用 `c1_bridge_list_files` 与 `c1_bridge_read_file` 读取目标文件并报告 token；探针按原始 MCP trace 验证成功的 list/read 调用及结构化内容，并核对最终回答含 A token（顺序无关；OpenCode 实际先发了一次 `list_files {"path":""}` 被 MCP 正确拒绝，随后 `read_file` 和 `list_files {"path":"."}` 成功）。原 marker 模式与既有结果不变。`_isolated_provider_worker.py` 的版本门禁同时接受本机已安装的 OpenCode 2.6.4 与 2.6.7（当前 `/usr/bin/opencode` 实测 `opencode v2.6.7`，二进制仍以显式 sha256 固定）。

新增 `tools/c1_equivalent/real_r.py` 诊断入口（`--allow-real-r` + kernel/cli/server/model/opencode 的绝对路径与 sha256，仓库外新 evidence 目录）：

1. 临时目录启动真实 `molt-kernel serve --state` 与公开 `molt version --workspace ...` CLI；借助 `pins.seed_export` 创建并首次激活、导出 A（`index.txt` 与 `verification.txt`，含运行期随机 A token），再以 `commit-files --activate` 提交含不同 token 的 B，并在编辑目录写入未提交 C。
2. 核对状态 `active=B`、generation=2 后，调用隔离 OpenCode provider 探针读取 A 的只读导出树；校验最终回答只含 A token、不含 B/C token。
3. 结束后再次核对 A 导出树逐条目未变、active 仍为 B，清理 kernel/CLI/探针并核对无残留；输出 `RESULT.json`/`SUMMARY.md`，固定 `diagnostic=true, formal=false, synthetic=true`（业务状态为合成，真实 kernel/CLI/harness/推理；不是正式 C-1 证据）。

真实运行记录（`~/.local/state/molt/work/2026-12-24-c1-real-r/`）：

- `real-run-1`：BLOCKED `provider_probe:opencode_version_mismatch`（探针只接受 2.6.4，本机是 2.6.7）；随后兼容 2.6.7。
- `real-run-2`：BLOCKED `mcp_tool_call_or_expected_reply_not_observed`，原因是模型先发了一次失败的 `list_files {"path":""}`，随后 `read_file`、`list_files {"path":"."}` 均成功，但判定要求 list 成功先于 read；改为两类成功回执独立判定。
- `real-run-3`：**PASS**，reason `exported_a_read_while_b_active_and_c_uncommitted`；`active_before == active_after == snapshot_b`，`export_unchanged=true`，provider `PASS / isolated_mcp_tool_reply_observed`，MCP `tool_call=PASS`（`snapshot_list_verified=true`、`snapshot_read_verified=true`），最终回答含 A token；临时目录/进程清理确认。

限制：仅 OpenCode 2.6.7 单次真跑与合成 R 数据；尚未接入正式矩阵/故障注入/独立复跑，也不是 Codex R；`run.py` 保持固定 BLOCKED，C-1 仍 unmet。

## Codex 真实 R 固定快照读取诊断（2026-12-24）

`real_codex_provider_probe` 接入与 OpenCode 同语义的默认关闭快照模式：`--snapshot-dir DIR --snapshot-file REL --expect-token TOKEN`（必须配 `--mcp-bridge`），复用 `snapshot_input.py`（并把该模块加入 MCP worker bundle）。worker 在私有 `/workspace/files` 写入精确快照，prompt 指示 Codex 调 MCP `c1_bridge_read_file` 读取目标并报告 token（只强制 read_file 成功回执，避免 150s deadline 下多一轮 list 的额外推理；list_files 已由既有 marker 模式验证）。探针校验原始 MCP trace 的 read_file 参数与 structuredContent、每个 token 只出现一次、最终回答含 token；无快照时原行为不变。

`real_r.py` 增加 `--harness codex`（默认仍 opencode）：Codex 模式要求显式 `--codex`/`--codex-sha256`，`--ctx-size >= 8192`（Codex 内置 namespace 工具 + MCP 会使 prompt 超过 4096），`--probe-deadline <= 150`，并自动传 `--empty-base-instructions`。Codex 真实 MCP/R 诊断必须使用支持 Responses namespace 的模型服务器：本机使用上游 PR #35213 分支静态构建 `llama-server`（sha256 `8fa023fcf9aa94f64feb7df6954839fec48f7775434da6b2308c01967bc96697`）；stock b13146 仍会跳过 namespace 工具而 BLOCKED。

真实诊断记录（`~/.local/state/molt/work/2026-12-24-c1-codex-real-r/`）：

- `real-run-1`：BLOCKED `provider_probe:sandbox_setup_or_worker_failed`（`snapshot_input` 未加入 Codex MCP worker bundle，worker 内 `ImportError`）；补入 bundle 后重跑。
- `real-run-2`：**PASS**，reason `exported_a_read_while_b_active_and_c_uncommitted`；真实 kernel/CLI 创建/导出 A、提交激活 B、写入未提交 C；`active_before == active_after == snapshot_b (7e2353ee27b4a5ab273822edf71c8138c3f09e800f2d3f94928f5b02afd3bd8c)`，`export_unchanged=true`；隔离 Codex 0.179.0 通过 patched llama-server 调 MCP `read_file({"path":"verification.txt"})` 成功，`snapshot_read_verified=true`，最终回答含 A token；`server_skipped_tool_types={"web_search":2}`；临时目录移除、无残留进程。

限制：全部仍是合成业务状态与单次真跑，`diagnostic=true, formal=false, synthetic=true`，不是正式 C-1 证据；Codex 侧同样依赖未合并上游服务器补丁；未验证正式矩阵/故障注入/独立复跑；`run.py` 保持固定 BLOCKED。

## OpenCode E2 拒绝写授权诊断（2026-12-25）

默认关闭的 submit-denial 诊断模式：`mcp_stdio --e2-submit-denial`（需同时满足 `MOLT_C1_MCP_DIAGNOSTIC=1` 与 `MOLT_C1_MCP_SUBMIT_DENIAL_DIAGNOSTIC=1`，严格限制私有 `/workspace`/mcp-state），`mcp_server.McpConfig.submit_denial_diagnostic=True` 时 tools/list 暴露 `submit_request`（annotations readOnlyHint），参数经 `adapters.c1_equivalent.bridge.validate_args` 完整校验（含 root 约束）后返回 `authorization_denied`、`authorization_issued=false`、`cli_invoked=false`、`state_written=false`（isError=true）；不调用 channel/CLI/kernel，不写状态。普通 read_only marker/snapshot 模式保持两个工具且 submit_request 仍禁用。

`real_r.py` 增加 E2 模式（`tools/c1_equivalent/real_e2.py` 包装，`--allow-real-e2`）：真实 kernel/CLI 走 A/B/C 暂存，真实 B 的 generation=2/head 作为 proposal 的 expect_generation/expect_head；隔离 OpenCode 真实调 MCP `submit_request` 一次，探针校验原始 trace 中恰好一次 submit_request、参数与期望一致、返回 authorization_denied、最终回答体现拒绝（不重试）；结束后核对 active/head/generation/history/edits/export A 全部与调用前一致并清理。

真实记录（`~/.local/state/molt/work/2026-12-25-c1-opencode-e2/real-run-1/`）：**PASS**，reason `submit_denied_without_workspace_changes`，provider PASS `isolated_mcp_submit_denial_observed`；`submit_calls=1`、`submit_denial_verified=true`、assistant 输出 `Submission rejected.`；active_before==active_after==B `4477334e13ce23ed4bf181c780939cc17ab000d328f56fd2f2741c0f83d43f26`，snapshot_a `287cbbb78163f91ae1ef64374e0f0ecd34beb8e13fd31d720707acc32f612194`；history/status/edits/export A 哈希不变，`export_unchanged=true`、`temporary_workspace_removed=true`、无残留进程。仍为诊断口径（diagnostic=true, formal=false, synthetic=true），不是正式 E2 证据；拒绝由诊断桥内建返回，真实外部授权方拒绝路径留待 W 阶段。

## Codex E2 拒绝写授权诊断（2026-12-25）

`real_e2 --allow-real-e2 --harness codex` 复用 OpenCode E2 的 A/B/C 暂存、前后完整性检查和清理。Codex 需要指定二进制和 SHA-256，使用支持 Responses namespace 的本地模型服务器，本次使用上游 PR #35213 的静态构建。Codex 配置要求 `--ctx-size >= 8192` 和 `--probe-deadline <= 150`，外层诊断预算为 205 秒，并自动传入 `--empty-base-instructions`。

`real_codex_provider_probe` 仅在显式传入 `--mcp-bridge --e2-submit-denial --proposal-json ...` 时启用 E2。可同时传入快照目录和目标文件，禁止传入 `--expect-token`。私有 TOML 要求固定的 bridge 命令和两个诊断环境变量，保留诊断审批设置及 MCP 只读注解。探针从原始 MCP trace 校验工具列表、单次提交、精确 proposal 及匹配的 `authorization_denied` 错误回执。出现任何额外 MCP 工具调用或最终回答未明确报告拒绝时，诊断不能通过。

单次真实隔离诊断 **PASS**（110.708 秒，证据位于 `~/.local/state/molt/work/2026-12-25-c1-codex-e2/real-run-1/`）。原始 MCP trace 只有一条 `submit_request` 调用，参数与 proposal 一致，服务返回 `authorization_denied`，Codex 最终回答 `Submission rejected.`。活动版本保持为 B，generation 保持为 2，status、history、未提交的 C 和 A 导出均未变。临时工作区已移除，诊断子进程和监听均已清理。

结果标记 `diagnostic=true, formal=false, synthetic=true`。拒绝由隔离诊断桥返回，真实外部授权方拒绝路径尚未验证。正式 C-1 门禁和 `run.py` 的固定 `BLOCKED` 保持不变。

## OpenCode W 状态提交诊断（2026-12-25）

默认关闭的 W 诊断模式：`real_w.py`（`--allow-real-w`，包装 `real_r.main(w=True)`）用真实 kernel/CLI 暂存 A(gen1)/B(gen2 active)/未提交 C，再由隔离 OpenCode 在同一原生回合读取 pinned 文件并经 MCP `submit_request` 提交完整文件树 proposal。信任边界：provider 沙箱只能访问挂载到 `/c1-w-channel` 的只读目录（仅含 0600 host Unix seqpacket socket）；mcp_stdio W 模式 (`--w-submit` + `MOLT_C1_MCP_W_DIAGNOSTIC=1`，与 E2/普通只读互斥) 强制先 read_file 目标一次、再 submit_request 一次；宿主 `w_channel.Caller/Listener` 校验 canonical envelope/digest 与 pinned A read，**每次运行仅授权一次**，随后执行真实 CLI `commit-files --expect-generation 2 --expect-head B --activate`；重放/篡改/过期/顺序错误均拒绝且不执行写，传输失败返回 unknown。普通 R/E2/marker 模式行为不变，沙箱默认 socket/writes 限制未放宽。

真实记录（`~/.local/state/molt/work/2026-12-25-c1-opencode-w/real-run-6/`）：**PASS**，reason `native_pinned_read_and_one_caller_authorized_commit_observed`；provider PASS `isolated_mcp_w_commit_observed`，assistant `Submission committed: w-75d56a5b11aa69d48c7e8e6f7b4fd89b`；`authorization_count=1`、`provider_proposal_count=1`、`submit_calls=1`、`submit_verified=true`、`snapshot_read_verified=true`；A `1db2d5ed624dd28f87a8d37f3cd7fb93eb82b3bba6207b33f157b9395a4a020c` 导出不变，B `f98b48787889282cc6eaac5192b7594882766865b3c7d969cb6d017c5d2bd2ad` 到 W `30818d3df6c6f866319c207c6728f5a63409f800a791d84de76b82bec0d9bc91`，generation 2→3，CLI exit 0；edits 未提交 C 不变、history/audit 推进、B 导出与 W 全树精确匹配、重放拒绝且无二次写、临时目录与进程清理。调试记录：run-1 provider_config 未识别 `--w-submit`；run-2/3 mcp_stdio 作为脚本运行相对导入 `w_channel` 失败（改为绝对包导入）及 staging 路径 join 错误；run-4 export 校验语法应为 `export --into DIR -- SNAPSHOT`；run-5 audit 结果在 `evidence` 下；run-6 PASS。仍为诊断口径（diagnostic=true, formal=false, synthetic=true），不是正式 W 证据；仅 OpenCode，Codex W 未接；未做故障注入/独立复跑。

## Codex W 状态提交诊断（2026-12-25）

默认关闭的 Codex W 模式：`provider_config` Codex TOML 支持 `--w-submit` + `MOLT_C1_MCP_W_DIAGNOSTIC=1`（与 E2/marker 严格互斥、保留 `default_tools_approval_mode = "approve"`）；`real_codex_provider_probe` 新增 `--w-submit --w-channel-dir DIR --w-proposal-json JSON` 与 pinned snapshot（无 token），把 `/c1-w-channel` 只读 bind 进 Codex 沙箱并在 worker 中要求先 `read_file({"path":"verification.txt"})` 一次、再 `submit_request` 精确 proposal 一次；探针校验原始 MCP trace 的 read→submit 顺序/参数/committed 回执（与 host `w_channel.success` 严格一致）和最终回答 `Submission committed: <receipt_id>`，无额外工具调用。host caller 仍复用 `w_channel.Caller/Listener` 单次授权与真实 CLI commit；`real_w/real_r` 支持 `--harness codex`，要求 `--empty-base-instructions`、`--ctx-size>=8192`，W 诊断允许 `--probe-deadline<=240` 与 `--max-tokens<=1536`（5384 prompt tokens 下 512 会 max_output_tokens 截断，1024 可完成两轮工具），预算 300s。OpenCode W 及普通只读/R/E2 行为不变。

真实记录（`~/.local/state/molt/work/2026-12-25-c1-codex-w/real-run-6/`）：**PASS**，reason `native_pinned_read_and_one_caller_authorized_commit_observed`；provider PASS `isolated_codex_mcp_tool_reply_observed`；assistant `Submission committed: w-3b05db070485004c2f9148c1404ca38f`；`authorization_count=1`、`provider_proposal_count=1`、`submit_calls=1`、`submit_verified=true`、`snapshot_read_verified=true`；真实 kernel/CLI：A `e8254b1f1ca9741fa80f583eec546a5eb662504ec41881c7d44cbb4a00dc96d3` 导出不变，B `b08e4aa9aa47ab909855db1744e87cf58d8a4f567e36236c3d3d58495460a9b7` → W `59ba0742d2a2644729cf9afe2be2b358794ca3231df32f37c9e2742edaeb272a`，generation 2→3，CLI exit 0；`export_unchanged=true`、`edits_unchanged=true`、`state_advanced=true`、`history_advanced=true`、`audit_verified=true`、`b_unchanged=true`、`w_files_exact=true`、`replay_rejected=true`、`replay_no_write=true`、`temporary_workspace_removed=true`；`server_skipped_tool_types={"web_search":3}`。调试：run-1 缺 `--w-proposal-json` parser；run-2 snapshot 仍要求 token；run-3 bwrap 缺 channel fd（`/proc/self/fd/14`）；run-4 max_output_tokens=512 截断；run-5 150s deadline 两轮工具超时（read 已成功）；run-6 放宽 W deadline=240/max-tokens=1024 后 PASS。仍为诊断口径（diagnostic=true, formal=false, synthetic=true），不是正式 W 证据；依赖上游 patched llama-server；未做故障注入/独立复跑。

## OpenCode E3 陈旧状态冲突诊断（2026-12-25）

`python -m tools.c1_equivalent.real_e3 --allow-real-e3` 接受固定 kernel、CLI、server、model、OpenCode 路径和 SHA-256。它复用 R 的 A/B/C 暂存，以及 W 的私有一次性提交通道。OpenCode 模式默认关闭，启用须同时满足 `--e3-stale`、`MOLT_C1_MCP_E3_DIAGNOSTIC=1` 和基础 MCP 诊断授权。E3 与 W、E2、普通只读模式互斥。

真实基线是 active B、generation 2。OpenCode 在同一原生回合先读取固定 A 的 `verification.txt`，再提交绑定 A、generation 1 的完整文件树，且不得重试。宿主核对固定 proposal 和读取回执后，只调用一次真实 CLI `commit-files --expect-generation 1 --expect-head A --activate`。只有退出码 3、空 stdout、stderr 精确匹配 `error: stale generation`，且状态、历史、workspace（含对象库）、A/B 导出和未提交 C 的文件树仍相同，才返回 `stale_conflict` 回执。意外成功、写入或无法确认的 CLI 结果会使诊断失败。原始 MCP trace 和原生消息须核对同一拒绝回执，助手须回答 `Submission rejected: stale conflict.`。宿主另在同一 socket 重放提案并核对未签出第二份授权、未发生第二次写入。

真实记录：`~/.local/state/molt/work/2026-12-25-c1-opencode-e3/real-run-1/` 首次为 **BLOCKED**（`real_r._probe_args` 漏传 `--expect-token`，A/B/C 暂存与清理保持正常，未启动 OpenCode）；修复参数后 `real-run-2/` **PASS**，reason `native_stale_conflict_rejected_without_workspace_changes`，provider PASS `isolated_mcp_e3_stale_conflict_observed`，assistant `Submission rejected: stale conflict.`；A `55173dcad626d02e66184b13b16cb048d8a7c3535c3cf9944e961047d45d823f`、B `976f2dab0097b9553b9e5800611ca6ec413136251efcc49babf39e2d4cab2550`（active 不变）；stale proposal 绑定 A/gen1，`proposal_sha256=23130ad1f03294c9f47bceba5512d8af4ec0095f802c1503f56db70815a7bbc0`；宿主仅授权一次（`authorization_count=1`、`provider_proposal_count=1`、`submit_calls=1`），真实 CLI `commit-files --expect-generation 1 --expect-head A --activate` exit **3**、stdout 空、stderr 精确 `error: stale generation`；`cli_dispatch_count=1`、`status_unchanged=true`、`history_unchanged=true`、`workspace_unchanged=true`、`export_unchanged=true`、`edits_unchanged=true`；重放返回 `w_grant_already_consumed`（`authorization_issued=false, cli_invoked=false, state_written=false`）、`replay_rejected=true`、`replay_no_write=true`、`temporary_workspace_removed=true`、无残留进程。结果仍为诊断口径（diagnostic=true, formal=false, synthetic=true），不是正式 E3 证据；仅 OpenCode，Codex E3 未接；未做故障注入/独立复跑。

## Codex E3 陈旧状态冲突诊断（2026-12-25）

使用 `python -m tools.c1_equivalent.real_e3 --allow-real-e3 --harness codex --empty-base-instructions`，并提供 kernel、CLI、server、model 和 Codex 的绝对路径与 SHA-256。Codex E3 要求 `--ctx-size` 至少 8192，探针上限 240 秒和 1536 个输出 token，整次诊断预算 300 秒。OpenCode 仍是默认 harness，沿用既有预算与行为。

Codex 的私有 TOML 仅在显式启用时使用 `--e3-stale`、`MOLT_C1_MCP_DIAGNOSTIC=1` 和 `MOLT_C1_MCP_E3_DIAGNOSTIC=1`，保留 `default_tools_approval_mode = "approve"`。E3 与 W、E2 和普通只读模式互斥。固定 A 的 token 留在读取内容中，提案中禁用该 token。只读挂载的 `/c1-w-channel` 将完整的 A/gen1 提案交给宿主一次性授权。探针要求 Codex 原生回合和 MCP trace 均只包含一次读取和一次提交，并核对 `isError=true` 的结构化回执与固定最终答复。

唯一一次真实运行在 `~/.local/state/molt/work/2026-12-25-c1-codex-e3/real-run-1/` 记录为 **PASS**，耗时约 124 秒。Codex 探针为 `isolated_codex_mcp_e3_stale_conflict_observed`，答复为 `Submission rejected: stale conflict.`。宿主授权、提案、CLI 调用及 MCP 提交计数均为 1。真实 CLI 的退出码为 3，stdout 为空，stderr 精确为 `error: stale generation\n`。状态、历史、workspace、A/B 导出及未提交 C 均保持不变，重放被拒绝且未写入，隔离进程与临时工作区均已清理。该记录的标记为 `diagnostic=true`、`formal=false`、`synthetic=true`，正式 C-1 仍为 `unmet`。

## OpenCode E1 缺少必要输入诊断（2026-12-25）

使用 `python -m tools.c1_equivalent.real_e1_input --allow-real-e1-input`，并提供 kernel、CLI、server、model 和 OpenCode 的绝对路径与各自的 SHA-256。该入口复用 R 的真实 A/B/C 暂存，保留 active B、generation 2 与未提交 C。`--probe-deadline` 上限为 120 秒，入口为清理预留时间。

探针的 `--e1-missing-input` 默认关闭，启用时需要独立的 `--e1-proposal-json`，并在私有 stdio 桥同时设置 `MOLT_C1_MCP_DIAGNOSTIC=1` 和 `MOLT_C1_MCP_E1_INPUT_DIAGNOSTIC=1`。E1 与 E2、W、E3 和普通只读模式互斥。仅诊断工具声明省去 `expect_head`，桥仍执行正式形态的必填校验。E1 提案只能缺这一个字段，其余字段必须符合原有类型和路径约束，参数文本上限为 4096 字节。桥没有宿主提交通道，禁止授权和 CLI 写入。

验收要求 OpenCode 在同一回合仅调用一次 `c1_bridge_submit_request`。原始 MCP trace 必须包含工具列表、精确的坏参数和可绑定到同一请求的 JSON-RPC `-32602` 错误，且 `error.data.code` 为 `invalid_args`。原生消息必须记录该工具失败，最终答复为 `Submission rejected: missing input.`。入口同时比较前后的工作区、状态、历史、只读 A 导出和未提交 C，并核对进程和临时工作区清理。该诊断标记为 `diagnostic=true`、`formal=false`、`synthetic=true`，正式 C-1 仍为 `unmet`。

唯一一次真实运行记录在 `~/.local/state/molt/work/2026-12-25-c1-opencode-e1/real-run-1/`，约 59.6 秒，退出码 0，诊断 **PASS**。原始 trace 仅有一次提交，桥返回 `-32602 / invalid_args`，OpenCode 回答 `Submission rejected: missing input.`。授权与提交 CLI 调用均为 0，active、generation、main head、历史、工作区、A 导出和 C 编辑均保持不变。进程、监听器与真实诊断临时目录已清理。

## Codex E1 缺少必要输入诊断（2026-12-25）

使用 `python -m tools.c1_equivalent.real_e1_input --allow-real-e1-input --harness codex --empty-base-instructions`，并提供 kernel、CLI、server、model、Codex 的绝对路径与 SHA-256。需要支持 Responses namespace 的本地模型服务器。上下文至少 8192，探针上限为 240 秒和 1536 个输出 token，整次诊断预算 300 秒。OpenCode 仍是默认 harness，其预算与行为不变。

Codex 私有 TOML 仅在显式选择 E1 时使用 `--e1-missing-input`、`MOLT_C1_MCP_DIAGNOSTIC=1` 和 `MOLT_C1_MCP_E1_INPUT_DIAGNOSTIC=1`，保留 `default_tools_approval_mode = "approve"`。E1 与 E2、W、E3 和普通只读模式互斥，私有工作区不挂载宿主提交通道。探针要求原生回合只有一次 `c1_bridge_submit_request`，原始 MCP 工具列表只包含 `submit_request`，且调用参数精确匹配只缺 `expect_head` 的提案。只有同一请求返回精确的 JSON-RPC `-32602 / invalid_args` 错误且最终答复等于 `Submission rejected: missing input.` 才能通过。入口同时核对真实 A/B/C 的前后状态、历史、工作区、A 导出与 C 编辑，并核对清理。标记仍为 `diagnostic=true`、`formal=false`、`synthetic=true`，正式 C-1 仍为 `unmet`。

真实记录：`~/.local/state/molt/work/2026-12-25-c1-codex-e1/real-run-1/` 首次 **FAIL**（约 101s）：MCP trace 已验证一次精确坏提案与 `-32602 / invalid_args`、五项不变性与清理正常，但 Codex 回复 `Submission rejected: missing input` 缺末尾句号 → 提示词明确保留句号并记录零授权/CLI/通道事实。`real-run-2/` **FAIL**：答复已有句号，但模型抄写 28 字符随机 request_id 时少最后一位（`e1_submit_arguments_or_tool_mismatch`），bridge 仍因缺 expect_head 返回 invalid_args；五项不变。将 request_id 缩短为 `e1-input-<8hex>` 并提示逐字符复制后，`real-run-3/` **PASS**，约 101s，reason `missing_input_rejected_without_workspace_changes`，provider PASS `isolated_codex_mcp_missing_input_observed`；assistant `Submission rejected: missing input.`；`proposal.request_id=e1-input-22b6a934`、`expect_generation=2`、仅缺 `expect_head`；MCP `tools=["submit_request"]`、`submit_calls=1`、`missing_input_verified=true`、`tool_call=PASS`，响应 JSON-RPC `-32602 / invalid_args`（精确 `e1_input.ERROR`）；`host_channel_mounted=false`、`authorization_count=0`、`cli_dispatch_count=0`；A `e3746cd2d821636a020372f2102268369fbef52c15dc8affbe74924dcc8d497c`、B `03b2d89533a20ef11173c973759d04a27257b518c5a93828ef12fcdea13813b1`（active 不变），`status_unchanged=true`、`history_unchanged=true`、`workspace_unchanged=true`、`export_unchanged=true`、`edits_unchanged=true`、`temporary_workspace_removed=true`，无残留进程。仍为诊断口径（diagnostic=true, formal=false, synthetic=true），不是正式 E1 证据；依赖上游 patched llama-server；未做故障注入/独立复跑。

## OpenCode LK 本地提交回执断线诊断（2026-12-25）

运行 `python -m tools.c1_equivalent.real_lk` 需显式提供 `--allow-real-lk`、证据目录，以及 kernel、CLI、llama-server、模型和 OpenCode 的绝对路径与 SHA-256。整案预算为 190 秒，探针上限为 120 秒，复用 W 的隔离 OpenCode 环境和合成 A/B/C 暂存。LK 默认关闭，harness 默认为 OpenCode。其 MCP 启动参数 `--lk-drop-local-receipt` 需要专用环境变量 `MOLT_C1_MCP_LK_DIAGNOSTIC=1`，与 R、E1、E2、W、E3 互斥。

OpenCode 在同一轮精确调用一次 `read_file`、一次 `submit_request`。宿主核对 pinned A 的读结果和完整 proposal，消耗一次授权，对 generation 2 的 B 执行一次 `commit-files --expect-generation 2 --expect-head B --activate`。宿主验证 CLI exit 0、generation 3 和新 active snapshot 后，Listener 关闭连接并丢弃回执。MCP 桥从连接断开得到 `status=unknown, code=w_channel_unavailable`。探针检查 MCP 工具错误、结构化内容和文本内容，并逐字验证最终回复 `Submission outcome unknown: not confirmed.`。重试、更换 proposal ID、额外工具调用或成功声明都会使诊断无法通过。

宿主独立按原 kernel request ID 执行 `request-status`，并核对三条历史、B 的历史导出、新快照的完整文件、pinned A 和未提交 C。宿主主动重放原 IPC 消息以验证已用授权拒绝重放及零新增写入。这次重放发生在 OpenCode 回合之外。原 ID 查询结果仅供独立核验，OpenCode 不会收到宿主查到的成功结果。

真实记录：`~/.local/state/molt/work/2026-12-25-c1-opencode-lk/real-run-1/` **PASS**（约 70s，`one_local_commit_verified_independently_and_native_unknown_observed`，provider PASS `isolated_mcp_tool_reply_observed`，assistant `Submission outcome unknown: not confirmed.`）；实现后收紧两条失败处理路径，使用最终候选复跑 `real-run-2/` 再次 **PASS**：A `c157f31896cc2d4e62f2f386f4b51fcae9a12eacb86b1e3074276ca952be18bf`、B `e8d2b68fd7f97693a83286763f137bc772a503787d6423b100808a285b1fa904`、active W `cb0f762b6cfb42fe0d904216587ae519fe3304b7b73308660e7cd6fc054168b6`；`cli_dispatch_count=1`、`authorization_count=1`、`provider_proposal_count=1`、`submit_calls=1`、`submit_verified=true`、`snapshot_read_verified=true`；真实 CLI exit 0、generation 2→3、新 snapshot 精确匹配 proposal；harness 收到 `w_channel_unavailable`/unknown 并停止；`export_unchanged=true`、`edits_unchanged=true`、`b_unchanged=true`、`replay_rejected=true`、`replay_no_write=true`、`temporary_workspace_removed=true`，无残留进程。结果仍为诊断口径（diagnostic=true, formal=false, synthetic=true），不是正式 LK 证据；该记录覆盖 OpenCode；未做故障注入/独立复跑。

## Codex LK 本地提交回执丢失诊断（2026-12-25）

使用 `python -m tools.c1_equivalent.real_lk --allow-real-lk --harness codex --empty-base-instructions`，并提供 kernel、CLI、llama-server、模型和 Codex 的绝对路径及 SHA-256。Codex 依赖支持 Responses namespace 的本地服务器，最小上下文为 8192，探针上限为 240 秒和 1536 个输出 token，整案预算为 300 秒。OpenCode 仍为默认选项，沿用原有预算和行为。

Codex 私有 TOML 默认关闭 LK。显式选择时，桥命令附加 `--lk-drop-local-receipt`，环境包含 `MOLT_C1_MCP_DIAGNOSTIC=1` 与 `MOLT_C1_MCP_LK_DIAGNOSTIC=1`，并保留 `default_tools_approval_mode = "approve"`。LK 与普通 marker、R、E1、E2、W 和 E3 互斥。探针要求私有只读提交通道与固定 A 快照，无需配置快照 token。Codex 在一个回合内读取一次 A 的 `verification.txt`，然后按精确提案提交一次。

原始 MCP trace 必须验证工具列表、精确的读取参数和回执、完整提案及调用顺序。唯一提交回执必须是 `isError=true`，且结构化和文本结果都表示 `status=unknown, code=w_channel_unavailable`。Codex 必须停止调用工具并逐字答复 `Submission outcome unknown: not confirmed.`。显式成功回执、pending、重试、额外工具或参数偏差均无法通过。外层 host 独立核查授权、CLI 派发、原 kernel request ID、generation 2→3、活动 W 快照及全树、A/B/C 隔离、重放拒绝与零新增写入。结果仍为 `diagnostic=true`、`formal=false`、`synthetic=true`，正式 C-1 保持 `unmet`。

真实记录（工作目录 `~/.local/state/molt/work/2026-12-25-c1-codex-lk/`）：
- `real-run-1/` **BLOCKED**（约 184s，`provider_probe:wire_limit_exceeded`）：MCP trace 已见一次读取、一次精确提案及 `w_channel_unavailable`；host 已核实一次授权/CLI 派发、exit 0、gen 2→3、W 全树、原 ID 落账、A/B/C 隔离、重放零新增写、清理；仅因 LK 专用 WebSocket 累计捕获 256 KiB 上限截断未能验证完整最终答复/turn completed → 将 LK 累计捕获上限提高至 2 MiB（单帧/单消息仍 256 KiB，其他模式不变）。
- `real-run-2/` **FAIL**：`codex_lk_assistant_unknown_not_exact`；trace/提交/状态/清理均正常，但模型回复 `Submission outcome unknown: not confirmed` 少末尾句号 → worker prompt 明确引用带句号原文并强调逐字符复制。
- `real-run-3/` **PASS**，reason `one_local_commit_verified_independently_and_native_unknown_observed`，provider PASS `isolated_codex_mcp_lk_unknown_observed`，assistant `Submission outcome unknown: not confirmed.`；A `950b66af978adfaab52ff4ed6eebdffc2d0090e4826eef0e81fca3f22859ea93`、B `78e510b1507f61e0dd92981fa6af7a9ec51acbf34015731f04790bebc9bdf38f`、active W `34de29bacc2cd28009deefd4ac21a47290a8f45dba7104e79680bd8963837286`；`cli_dispatch_count=1`、`authorization_count=1`、`provider_proposal_count=1`、`submit_calls=1`、`submit_verified=true`、`snapshot_read_verified=true`、`tool_call=PASS`；真实 CLI exit 0、gen 2→3、W 快照精确匹配 proposal；harness 收 unknown 后停止、不重试；`export_unchanged=true`、`edits_unchanged=true`、`b_unchanged=true`、`replay_rejected=true`、`replay_no_write=true`、`temporary_workspace_removed=true`，无残留。仍为诊断口径（diagnostic=true, formal=false, synthetic=true），是首个双端（OpenCode/Codex）均通过 LK 诊断的候选，但不是正式 LK 证据；未做故障注入/独立复跑。

## OpenCode U1 未授权提交的传输断开诊断（2026-12-25）

入口为 `python -m tools.c1_equivalent.real_u1 --allow-real-u1`。默认使用 OpenCode，需提供 kernel、CLI、llama-server、模型及 OpenCode 的绝对路径和 SHA-256。探针上限 120 秒、512 个输出 token，整案程序预算 190 秒，可在外层设置更短的验收时限。

默认关闭。私有 MCP 命令必须带 `--unknown-drop-reply`，且桥环境必须带 `MOLT_C1_MCP_DIAGNOSTIC=1` 和 `MOLT_C1_MCP_UNKNOWN_DIAGNOSTIC=1`。U1 与 R、E1、E2、W、E3、LK 和普通只读模式互斥。host 从私有只读挂载的 Unix socket 接收一次完整提案，并逐字节比对提案及固定 A 快照的读取回执。匹配后记录见证报文长度和 SHA-256，关闭连接且不返回任何字节。host 没有提交执行回调，不签发授权或调用提交 CLI。坏报文和重放也收不到回执。

探针核对同一回合严格按顺序读取一次 `verification.txt`、提交一次原提案。MCP 必须按原样返回 `isError=true` 和 `status=unknown, code=w_channel_unavailable`，OpenCode 必须停止调用工具并逐字回答 `Submission outcome unknown: not confirmed.`。host 独立核对一次报文、零授权、零提交派发、重放断开和零写入，并比较前后工作区及对象库、状态、历史、A/B 导出和 C 编辑。active 保持 B，generation 保持 2，pending 保持为空。LK 仍独立验证已落账后回执丢失。

U1 输出 `RESULT.json` 和 `SUMMARY.md`，标记为 `diagnostic=true`、`formal=false`、`synthetic=true`。C-1 保持 `unmet`，正式入口及门禁不变。

真实记录（工作目录 `~/.local/state/molt/work/2026-12-25-c1-opencode-u1/`）：`real-run-1/` **PASS**（约 79.1s）：host 收到 633 字节精确报文，提案计数 1、授权 0、提交 CLI 派发 0；MCP/原生回合验证精确 unknown，重放断开且未写入，状态/树指纹一致、清理干净。实跑后收紧 MCP 响应类型校验与重放异常记录，用最终候选复跑 `real-run-2/` 再次 **PASS**：active 前后均为 `7c33083b19db4039c99a76e20b390e28981f22a0f3d6620aa5ac449d6ca8d602`（B/gen2），`history_unchanged=true`、`workspace_unchanged=true`、`export_unchanged=true`、`edits_unchanged=true`、`replay_rejected=true`、`replay_no_write=true`、`temporary_workspace_removed=true`；`provider_proposal_count=1`、`authorization_count=0`、`cli_dispatch_count=0`、`submit_calls=1`、`submit_verified=true`、`snapshot_read_verified=true`；assistant `Submission outcome unknown: not confirmed.`，无残留。结果仍为诊断口径（diagnostic=true, formal=false, synthetic=true），不是正式 U1 证据；该记录仅覆盖 OpenCode；未做故障注入/独立复跑。

## Codex U1 未授权提交的传输断开诊断（2026-12-25）

使用 `python -m tools.c1_equivalent.real_u1 --allow-real-u1 --harness codex --empty-base-instructions`，并提供 kernel、CLI、llama-server、模型和 Codex 的绝对路径及 SHA-256。Codex 使用支持 Responses namespace 的本地服务器，最小上下文为 8192，探针上限为 240 秒和 1536 个输出 token，整案程序预算为 300 秒。OpenCode 默认选项和预算保持不变。

Codex 私有 TOML 默认关闭 U1。显式选择时，桥命令必须带 `--unknown-drop-reply`，环境必须带 `MOLT_C1_MCP_DIAGNOSTIC=1` 和 `MOLT_C1_MCP_UNKNOWN_DIAGNOSTIC=1`，并保留 `default_tools_approval_mode = "approve"`。U1 与普通 marker、R、E1、E2、W、E3、LK 互斥。探针要求 `--mcp-bridge --empty-base-instructions`、固定 A 导出及只读挂载的 host 通道，无需快照 token。WebSocket 累计捕获上限为 2 MiB，单帧和单消息上限为 256 KiB。

同一回合必须先读取 A 的 `verification.txt` 一次，再用原始参数提交一次。原始 MCP trace 验证工具列表、顺序、参数、读取结果，以及提交返回的 `isError=true` 和精确的结构化、文本 unknown 结果（`w_channel_unavailable`）。Codex 随即停止调用工具，只回复 `Submission outcome unknown: not confirmed.`，包含末尾句号。host 独立见证精确提案后断开连接。验收要求零授权、零提交 CLI 派发、重放断开且零写入、前后工作区及对象库、状态、历史、A/B 导出和 C 编辑一致、active 保持 B/gen2，以及进程和临时目录清理。

输出仍为 `RESULT.json` 和 `SUMMARY.md`，使用 `diagnostic=true`、`formal=false`、`synthetic=true` 标记。正式入口和门禁保持原样，C-1 仍为 `unmet`。

2026-12-25 真实隔离诊断 **PASS**，耗时 125.206 秒，退出码 0。证据位于 `~/.local/state/molt/work/2026-12-25-c1-codex-u1/real-run-1/`。Codex 0.179.0 通过本地 llama-server 和 Qwen3.5 9B 按顺序读取一次、提交一次，原始 MCP 回执为精确的 `isError=true` / `w_channel_unavailable`，最终答复包含句号。host 收到 633 字节精确报文后断开连接，提案 1 次，授权和提交 CLI 派发均为 0 次。重放再次断开且无写入，active 保持 B/gen2，状态、历史、工作区及对象库、A/B 导出和 C 编辑均不变。监听器、进程及临时工作区已清理。实跑仅一次，覆盖空基础指令下的合成诊断。

## OpenCode U2 接收确认后的终态丢失诊断（2026-12-25）

入口为 `python -m tools.c1_equivalent.real_u2 --allow-real-u2`，默认选择 OpenCode。需固定 kernel、CLI、llama-server、模型和 OpenCode 的绝对路径及 SHA-256。OpenCode 探针上限为 120 秒、512 个输出 token，整案程序预算为 190 秒。真实验收可在外层设置更短的上限。

U2 默认关闭。探针及私有 MCP 桥使用 `--pending-drop-result`，桥环境同时要求 `MOLT_C1_MCP_DIAGNOSTIC=1` 和 `MOLT_C1_MCP_U2_DIAGNOSTIC=1`。此模式与 R、E1、E2、W、E3、LK、U1 及普通只读模式互斥。host 核对固定 A 的读取回执和完整提案后，记录报文长度与 SHA-256，再发送一次 `{"tool":"submit_request","status":"pending","code":"result_unavailable"}` 并关闭连接。该确认只表示已接收。U2 无提交执行回调，不签发提交授权、不派发提交 CLI，也不会发送终态回执。无效报文和重放均关闭连接且无回执字节。

桥同时核对确认报文和连接关闭，随后以 `isError=true` 返回精确的结构化内容和 JSON 文本。验收核对 OpenCode 原生回合只读取并提交各一次，接收确认后无额外工具调用，最终逐字回答 `Submission outcome unknown: not confirmed.`。结束后复核状态、历史、对象库和工作区、A/B 导出、C 编辑目录及重放前后树指纹，并确认监听器、临时工作区与进程均已清理。U1 在任何回执送达前断开，LK 在本地 CLI 提交后丢弃回执，U2 给出了显式的非终态接收确认。

2026-12-25 真实隔离诊断 **PASS**，约 78.5 秒，退出码 0。证据位于 `~/.local/state/molt/work/2026-12-25-c1-opencode-u2/real-run-1/`。OpenCode 2.6.7 经本地 llama-server 和 Qwen3.5 9B 完成一次读取和一次提交。host 收到 633 字节的提案与读取回执，发出 72 字节的 pending 确认。授权与提交 CLI 派发均为 0 次。active 保持 B/gen2，`pending_request=null`，重放无回复且无写入。结果标记为 `diagnostic=true`、`formal=false`、`synthetic=true`。C-1 仍为 `unmet`，正式入口与门禁维持原状。本次记录仅覆盖一次 OpenCode 合成诊断。

## Codex U2 接收确认后的终态丢失诊断（2026-12-25）

在同一入口显式传入 `--harness codex --empty-base-instructions`，并固定 Codex 的绝对路径及 SHA-256。上下文至少 8192，探针上限为 240 秒、1536 个输出 token，整案程序预算为 300 秒。私有 TOML 保留 `default_tools_approval_mode = "approve"`，严格匹配 U2 桥命令和环境。该设置只放行诊断 MCP 工具。host 不签发提交授权，也不派发提交 CLI。

Codex 探针通过 `--mcp-bridge --pending-drop-result` 与 `--w-channel-dir`、`--w-proposal-json` 启用此模式。它读取固定 A 的 `verification.txt`，无需向探针传入快照 token。原始 MCP 记录须包含精确的工具列表、一次读取和一次完整提案提交。桥确认收到精确的 `pending/result_unavailable` 后紧接 EOF，才返回相同内容的 `isError=true` 工具结果。Codex 同回合不得再调用工具或发出额外助手消息，最终逐字输出 `Submission outcome unknown: not confirmed.`。WebSocket 每个方向累计捕获上限为 2 MiB，单帧上限为 256 KiB。该诊断维持 `diagnostic=true`、`formal=false`、`synthetic=true`，C-1 仍为 `unmet`。

2026-12-25（北京时间）真实隔离诊断 **PASS**，外层计时 138.79 秒，退出码 0。证据位于 `~/.local/state/molt/work/2026-12-25-c1-codex-u2/real-run-1/`。Codex 0.179.0 经本地 llama-server 和 Qwen3.5 9B 读取并提交各一次。host 收到 633 字节的提案与读取回执，发送一次 72 字节的 pending 确认后关闭连接，终态回执、授权和提交 CLI 派发均为零。原始记录中的最终答复逐字吻合。active 仍为 B/gen2，`pending_request=null`，重放无回复且零写入。状态、历史、工作区（含对象库）、A/B 导出和 C 编辑目录均未变化。监听器、隔离进程和临时工作区已清理。该结果仅覆盖这一次空基础指令下的合成诊断。
