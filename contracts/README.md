# P1 contracts (M0 approved, M1 initial slice)

Status: initial M0 contract files approved by FeiSaMa on 2026-12-29 for the P1 M0/M1 slice.
They describe the intended agent/broker persistence, HTTP/SSE, and event boundaries; only the
pure offline permission core and approval state machine (M1) are implemented in this change.
No kernel/CLI/TUI contract is changed by these files, and these drafts are not frozen or wired
to a real SQLite/HTTP/SSE implementation.

- `schema.sql`: SQLite schema for sessions/tree (sessions require workspace; `sessions.workspace_id`
  and `workspaces.state_root` are immutable after INSERT via UPDATE triggers), events (`session_id`,
  nullable `turn_id` — M1 has no event writer/mapper yet; M2 writers populate it from event payload
  when applicable, required `redacted = 1` CHECK, 12-type spec §9 CHECK; persistent integer cursor:
  global, monotonic, immutable and non-reusable `seq`; INSERT fails closed when the cursor row is
  missing/invalid, and the cursor row rejects replacement reset, decrease/id change and DELETE),
  approvals (terminal-state CHECK, trusted session, hashed fingerprint, redacted preview, 24 h
  deadline, `created_at < expires_at`, non-timeout `created_at <= decided_at < expires_at`, timeout
  `decided_at >= expires_at`), saved rules (session identity/expiry/workspace constraints matching
  the session workspace on INSERT and UPDATE, immutable session binding, approval-linked rules
  frozen by UPDATE triggers and rejected on the BEFORE INSERT path for `INSERT OR REPLACE` when the
  existing row is approval-linked or referenced by `approvals.saved_rule_id`, unique bidirectional
  approval link, and approval-linked rule semantics on INSERT/UPDATE: `effect='allow'`,
  `scope='session'`, action matching the approval action, and non-null `expires_at` in the
  `(decided_at, decided_at + 24h]` window; rules without approval provenance keep ordinary
  global/project capability, integer `rule_order`, global/project/session scopes). Supported
  approval/rule link write orders are (a) pre-decided `always`: `INSERT approvals` with deferred
  `saved_rule_id` then `INSERT saved_rules` in one transaction, and (b) pending→always: in one
  transaction `UPDATE approvals` to terminal `always` with `saved_rule_id` then `INSERT saved_rules`;
  inserting a linked rule before the approval link is visible, or committing a missing deferred rule,
  is rejected. Also covers tool calls, memories/FTS5 (trigram), MCP servers, requests/idempotency
  and usage.
- `openapi-v3.json`: `/v1` loopback HTTP surface aligned with spec §8 by the offline semantic
  tests (29 paths with declared path parameters, Crockford ULID pattern on mutation `request_id`
  and the Idempotency-Key header alias, retained header/body either-or runtime note,
  Idempotent-Replay, error envelope, approval decision/rule branching, structured rollback
  `targets` (`session`/`config`/`files`, at least one true) in the request and the
  `rollback.applied` event, SSE `since` / `Last-Event-ID` / `410` body; unused component schemas
  removed and every mutation endpoint checked for its own `request_id` ULID schema). This is still
  an M0/M1 draft: no third-party full OpenAPI 3.0 validator or M2 freeze yet.
- `events.schema.json`: spec §9 persisted event set (12 types) with per-type required payload
  fields; `redacted` is required and must be true because redaction happens before persistence.

Unresolved items remain tracked in `docs/operations/p1-agent-scope.md` and the M0 decision
packet; this directory does not claim P1 delivery or alter formal C-1 status.
