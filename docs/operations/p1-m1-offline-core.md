# P1 M1 离线权限核心与审批状态机（首切片）

日期：2026-12-29。范围：纯离线、纯内存；不执行工具、不联网、不写持久化、不改 kernel/TUI。

## 交付
- `agent/src/permissions.ts`：请求/规则校验；路径 `..`、symlink、越出 workspace、畸形 UTF-8 拒绝；默认 ask；显式 deny 优先；同优先级 allow/ask 冲突转 ask；网络/MCP 默认 deny，需显式 `network_allowlisted` allow 规则。
- `agent/src/approvals.ts`：`pending -> once|always|reject|timeout|cancelled`；终态不可改；重复同决策幂等；同 `request_id` 异 payload `409 request_conflict`；`always` 仅写 session 规则、默认/可编辑、TTL ≤24h。
- `contracts/{schema.sql,openapi-v3.json,events.schema.json}`：M0 初始契约；SQLite schema 经 Node 24 `node:sqlite` 应用并通过 trigram FTS5 写入/查询/更新验证。
- `agent/test/*.test.ts`：Node 24 原生 TypeScript 运行；覆盖 M1 规格 7 组最小验收与契约解析。

## 运行
```sh
PATH=/var/lib/miyu-hub/home/.local/share/molt/toolchains/node-v24/bin:$PATH \
  npm test --prefix agent
```

## 明确未做
没有 Approval UI 接线、真实工具执行、沙箱/bwrap、SQLite 会话服务、TS broker、SSE/HTTP agent、配置 DAG/路由；不改变正式 C-1 `unmet` / `run.py` `BLOCKED`。
