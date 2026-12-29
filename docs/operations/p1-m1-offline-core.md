# P1 M1 离线权限核心与审批状态机（首切片）

日期：2026-12-29。范围：纯离线、纯内存；不执行工具、不联网、不写持久化、不改 kernel/TUI。
本文记录的是 **M1 离线核心原型**，不是 P1 验收通过记录，也不改变正式 C-1（仍为 `unmet`，
`tools/c1_equivalent/run.py` 仍为 `BLOCKED`）。

## 交付

- `agent/src/permissions.ts`
  - 请求按 `action + resource` 联合分类：`fs.read` / `fs.write` 只接受 workspace 内文件资源，
    `proc.exec` 只接受 `cmd:`，`net.fetch` 只接受 `net:<host>` 或 http(s) URL，
    `mcp.call` 只接受 `mcp:<server>/<tool>`；不匹配、未知或畸形组合拒绝。
  - workspace 只来自可信调用上下文 `options.workspace`；请求携带 `workspace` 字段直接拒绝；
    workspace 根必须真实存在且为目录，并检查祖先链 symlink；目标路径拒绝 `..`、反斜杠、
    祖先/末端 symlink 和越界路径。
  - 文件资源统一规范化为 `fs:<绝对路径>`；deny / ask / allow / saved rule 使用同一表示匹配。
  - 规则模型使用 `order` 做 last-match，`deny` 先扫描且不可被 allow / `always` 覆盖；
    同 `order` 的 allow/ask 冲突转 ask；glob 支持 `*` 与 `?`，正则元字符按字面量处理。
  - 多资源通过 `resources[]` 传入（可含多文件或 command 子命令拆分）；逐资源判定后按
    `deny > ask > allow` 聚合，任一资源 deny 则整体拒绝。`cmd:` 按 `;`、`&&`、`||`、`|` 拆分
    子命令（引号内不拆分）。
  - 网络与 MCP 默认拒绝；allow 规则需显式 `network_allowlisted: true`，与本地规则采用同一
    last-match/冲突规则；`scope` 支持 `global` / `project` / `session`，session 规则必须有
    `session_id`、`expires_at`，并绑定 workspace。
  - 策略层表达 P-09 沙箱要求：`proc.exec` 请求必须带 `sandbox_mode: "bwrap"`，否则返回
    `sandbox_unavailable`。这只是策略层要求，不包含真实 bwrap 执行。
  - 统一 UTF-8 / C1 控制字符 / 严格 ISO 时间戳校验。
  - 已知边界：`lstat` 检查与真实使用之间存在检查-使用竞态；M1 没有执行器，不提供 OS 级隔离。
    真实执行器阶段必须用 `openat` / `O_NOFOLLOW` 等重新校验。
- `agent/src/approvals.ts`
  - 构造时绑定可信 `session_id` 与 `workspace`；审批记录和 `always` 规则均带 session/workspace。
  - 审批创建时确定 24 h 截止时间；`get`、`previewAlwaysRule`、`decide`、`expire`、`cancel`
    都检查真实截止时间，到期进入不可逆 `timeout`；未到期调用 `expire` 返回 `not_expired`。
  - `payload_fingerprint` 为规范化 JSON 的 SHA-256 摘要；记录只返回脱敏后的 `payload_preview`，
    不保存原始 payload；非法 JSON payload 拒绝。
  - 终态幂等绑定完整决策与编辑后的规则；同决策异规则、异 payload 返回 `409 request_conflict`；
    规则 ID 唯一；空资源、非法 action/scope/TTL、非 session scope 拒绝。
  - 预览与提交共用同一构造/校验函数；默认过期时间由审批创建时间确定，不再随调用时间漂移。
  - 新 `always` 规则 `order` 排在调用方 `existing_rules` 与已有 saved rules 之后，可覆盖先前的
    ask，但仍不能覆盖 deny。
- `contracts/{schema.sql,openapi-v3.json,events.schema.json}`
  - SQLite schema：审批终态 CHECK 用 CASE 避免 NULL 穿透；once/always/reject/timeout/cancelled
    与 `decision`、`decided_at`、`saved_rule_id`、`allowed_tool_call_id` 一致；`approvals.session_id`
    与 `payload_preview_json`、`expires_at` 必填；`saved_rules` scope 为
    `global|project|session`，session 规则强制 `session_id` + `expires_at`；`events.seq`
    全局唯一且触发器保证单调递增。
  - OpenAPI：按 spec §8 对齐全部 29 条路径与模板 path 参数；fork/cancel/MCP/snapshot/SSE
    （`since`、`Last-Event-ID`、`410`）对齐；审批决策/规则编辑与权限规则 schema 带约束。
  - events schema：只允许 spec §9 的 12 类持久化事件，按类型约束必填 payload；`redacted`
    必填且必须为 `true`（脱敏必须在写事件前完成）。
- `agent/test/*.test.ts`：Node 24 原生 TypeScript 测试，覆盖 P-01…P-12 离线矩阵映射
  （P-09 真实 bwrap 除外）、P0 错误放行回归、审批超时/重放/脱敏/隔离、SQLite 正负例、
  OpenAPI 语义校验、事件 schema 正负例与文件系统树摘要零写入测试。

## P 矩阵覆盖映射（M1 离线部分）

| 用例 | M1 覆盖 |
| --- | --- |
| P-01 | 空规则 → ask |
| P-02 | 显式 allow → allow |
| P-03 | allow + deny `.env`（等价路径）→ deny，deny 不可被后续 allow/always 覆盖 |
| P-04 | saved always `.env` 与 deny 冲突 → deny |
| P-05 | ask all + allow git → `git status` allow |
| P-06 | `git status; rm -rf /` 逐子命令判定 → deny/ask 聚合 |
| P-07 | 多资源 deny 聚合 |
| P-08 | net 默认 deny、显式 allowlist、allow/ask 冲突 ask、deny 优先 |
| P-09 | 仅策略层：无 `sandbox_mode: "bwrap"` 拒绝；真实 bwrap 执行仍待 M3 |
| P-10 | session 规则跨 session / 跨 workspace → ask |
| P-11 | global deny → deny |
| P-12 | 24 h 超时 → timeout 且不可逆 |

## 运行

```sh
PATH=/var/lib/miyu-hub/home/.local/share/molt/toolchains/node-v24/bin:$PATH \
  npm test --prefix agent
```

## 明确未做

没有 Approval UI 接线、真实工具执行、沙箱/bwrap 真实执行、SQLite 会话服务、TS broker、
SSE/HTTP agent、配置 DAG/路由；M1 仍只是离线核心原型。P-09 真实执行验收仍 BLOCKED，
正式 C-1 仍 `unmet`，`tools/c1_equivalent/run.py` 仍 `BLOCKED`。
