# P1 contracts (M0 approved, M1 initial slice)

Status: initial M0 contract files approved by FeiSaMa on 2026-12-29 for the P1 M0/M1 slice.
They describe the intended agent/broker persistence, HTTP/SSE, and event boundaries; only the
pure offline permission core and approval state machine (M1) are implemented in this change.
No kernel/CLI/TUI contract is changed by these files.

- `schema.sql`: SQLite schema for sessions/tree, events, approvals/saved rules, tool calls,
  memories/FTS5 (trigram), MCP servers, requests/idempotency and usage.
- `openapi-v3.json`: `/v1` loopback HTTP surface (Bearer runtime token, request IDs, error envelope).
- `events.schema.json`: persisted event envelope and event-type boundary.

Unresolved items remain tracked in `docs/operations/p1-agent-scope.md` and the M0 decision
packet; this directory does not claim P1 delivery or alter formal C-1 status.
