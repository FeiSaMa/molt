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
