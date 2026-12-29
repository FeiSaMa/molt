-- molt P1 agent storage contract (M0 approved, initial M1 schema)
-- Timestamps are ISO-8601 UTC strings. Secrets must be redacted before storage.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
  id TEXT PRIMARY KEY,
  state_root TEXT NOT NULL UNIQUE,
  kernel_state_id TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  workspace_id TEXT NOT NULL REFERENCES workspaces(id),
  generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0),
  title TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS workspaces_state_root_immutable_update BEFORE UPDATE OF state_root ON workspaces
WHEN NEW.state_root IS NOT OLD.state_root
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: workspace state_root is immutable');
END;

CREATE TRIGGER IF NOT EXISTS sessions_workspace_binding_immutable_update BEFORE UPDATE OF workspace_id ON sessions
WHEN NEW.workspace_id IS NOT OLD.workspace_id
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: session workspace binding is immutable');
END;

CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  parent_id TEXT REFERENCES nodes(id),
  kind TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (session_id, id),
  CHECK (parent_id IS NULL OR parent_id <> id)
);

CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  node_id TEXT REFERENCES nodes(id),
  seq INTEGER NOT NULL CHECK (seq > 0),
  role TEXT NOT NULL,
  content_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (session_id, seq)
);

CREATE TABLE IF NOT EXISTS configs (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  parent_id TEXT REFERENCES configs(id),
  config_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  CHECK (parent_id IS NULL OR parent_id <> id)
);

CREATE TABLE IF NOT EXISTS config_edges (
  from_config TEXT NOT NULL REFERENCES configs(id) ON DELETE CASCADE,
  to_config TEXT NOT NULL REFERENCES configs(id) ON DELETE CASCADE,
  PRIMARY KEY (from_config, to_config),
  CHECK (from_config <> to_config)
);

CREATE TABLE IF NOT EXISTS event_seq_cursor (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  last_seq INTEGER NOT NULL CHECK (typeof(last_seq) = 'integer' AND last_seq >= 0)
);

INSERT INTO event_seq_cursor(id, last_seq)
SELECT 1, 0
WHERE NOT EXISTS (SELECT 1 FROM event_seq_cursor WHERE id = 1);

CREATE TRIGGER IF NOT EXISTS event_seq_cursor_no_replace_insert BEFORE INSERT ON event_seq_cursor
WHEN EXISTS (SELECT 1 FROM event_seq_cursor WHERE id = NEW.id)
BEGIN
  SELECT RAISE(ABORT, 'event seq cursor row cannot be replaced');
END;

CREATE TRIGGER IF NOT EXISTS event_seq_cursor_guard_update BEFORE UPDATE ON event_seq_cursor
BEGIN
  SELECT CASE
    WHEN NEW.id IS NOT OLD.id THEN
      RAISE(ABORT, 'event seq cursor id is immutable')
    WHEN typeof(NEW.last_seq) <> 'integer' OR NEW.last_seq < OLD.last_seq THEN
      RAISE(ABORT, 'event seq cursor must not decrease or be non-integer')
  END;
END;

CREATE TRIGGER IF NOT EXISTS event_seq_cursor_no_delete BEFORE DELETE ON event_seq_cursor
BEGIN
  SELECT RAISE(ABORT, 'event seq cursor cannot be deleted');
END;

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
  turn_id TEXT CHECK (turn_id IS NULL OR (typeof(turn_id) = 'text' AND length(trim(turn_id)) > 0)),
  seq INTEGER NOT NULL UNIQUE CHECK (typeof(seq) = 'integer' AND seq > 0),
  type TEXT NOT NULL CHECK (type IN (
    'turn.started',
    'message.completed',
    'tool.call',
    'tool.approval_required',
    'tool.result',
    'turn.completed',
    'turn.failed',
    'turn.cancelled',
    'fork.created',
    'rollback.applied',
    'config.applied',
    'memory.written'
  )),
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  redacted INTEGER NOT NULL CHECK (typeof(redacted) = 'integer' AND redacted = 1)
);

CREATE TRIGGER IF NOT EXISTS events_seq_monotonic_insert BEFORE INSERT ON events
BEGIN
  SELECT CASE
    WHEN typeof(NEW.seq) <> 'integer'
      OR NOT EXISTS (
        SELECT 1 FROM event_seq_cursor
        WHERE id = 1 AND typeof(last_seq) = 'integer' AND last_seq >= 0
      )
      OR NEW.seq <= (SELECT last_seq FROM event_seq_cursor WHERE id = 1)
    THEN RAISE(ABORT, 'event seq must be a globally monotonic integer')
  END;
  UPDATE event_seq_cursor SET last_seq = NEW.seq WHERE id = 1;
END;

CREATE TRIGGER IF NOT EXISTS events_seq_immutable_update BEFORE UPDATE OF seq ON events
BEGIN
  SELECT RAISE(ABORT, 'event seq is immutable');
END;

CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,
  request_id TEXT NOT NULL UNIQUE,
  tool_call_id TEXT NOT NULL,
  action TEXT NOT NULL,
  resource TEXT NOT NULL,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  status TEXT NOT NULL CHECK (status IN ('pending', 'once', 'always', 'reject', 'timeout', 'cancelled')),
  decision TEXT CHECK (decision IS NULL OR decision IN ('once', 'always', 'reject', 'timeout', 'cancelled')),
  payload_fingerprint TEXT NOT NULL CHECK (length(payload_fingerprint) = 64),
  payload_preview_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  decided_at TEXT,
  saved_rule_id TEXT UNIQUE REFERENCES saved_rules(id) DEFERRABLE INITIALLY DEFERRED,
  allowed_tool_call_id TEXT,
  CONSTRAINT approvals_state_consistency CHECK (
    CASE
      WHEN status = 'pending' THEN
        decision IS NULL AND decided_at IS NULL AND saved_rule_id IS NULL AND allowed_tool_call_id IS NULL
      WHEN status = 'once' THEN
        decision IS NOT NULL AND decision = 'once' AND decided_at IS NOT NULL
        AND saved_rule_id IS NULL AND allowed_tool_call_id IS NOT NULL
        AND allowed_tool_call_id = tool_call_id
        AND julianday(decided_at) IS NOT NULL AND julianday(created_at) IS NOT NULL
        AND julianday(expires_at) IS NOT NULL
        AND julianday(decided_at) >= julianday(created_at)
        AND julianday(decided_at) < julianday(expires_at)
      WHEN status = 'always' THEN
        decision IS NOT NULL AND decision = 'always' AND decided_at IS NOT NULL
        AND saved_rule_id IS NOT NULL AND allowed_tool_call_id IS NULL
        AND julianday(decided_at) IS NOT NULL AND julianday(created_at) IS NOT NULL
        AND julianday(expires_at) IS NOT NULL
        AND julianday(decided_at) >= julianday(created_at)
        AND julianday(decided_at) < julianday(expires_at)
      WHEN status IN ('reject', 'cancelled') THEN
        decision IS NOT NULL AND decision = status AND decided_at IS NOT NULL
        AND saved_rule_id IS NULL AND allowed_tool_call_id IS NULL
        AND julianday(decided_at) IS NOT NULL AND julianday(created_at) IS NOT NULL
        AND julianday(expires_at) IS NOT NULL
        AND julianday(decided_at) >= julianday(created_at)
        AND julianday(decided_at) < julianday(expires_at)
      WHEN status = 'timeout' THEN
        decision IS NOT NULL AND decision = 'timeout' AND decided_at IS NOT NULL
        AND saved_rule_id IS NULL AND allowed_tool_call_id IS NULL
        AND julianday(decided_at) IS NOT NULL AND julianday(created_at) IS NOT NULL
        AND julianday(expires_at) IS NOT NULL
        AND julianday(decided_at) >= julianday(expires_at)
      ELSE 0
    END
  ),
  CONSTRAINT approvals_window CHECK (
    julianday(created_at) IS NOT NULL
    AND julianday(expires_at) IS NOT NULL
    AND julianday(created_at) < julianday(expires_at)
  )
);

CREATE TABLE IF NOT EXISTS saved_rules (
  id TEXT PRIMARY KEY,
  approval_id TEXT UNIQUE REFERENCES approvals(id),
  session_id TEXT REFERENCES sessions(id) ON DELETE CASCADE,
  workspace TEXT,
  action TEXT NOT NULL,
  resource TEXT NOT NULL,
  effect TEXT NOT NULL CHECK (effect IN ('allow', 'deny', 'ask')),
  scope TEXT NOT NULL CHECK (scope IN ('global', 'project', 'session')),
  expires_at TEXT,
  rule_order INTEGER NOT NULL DEFAULT 0 CHECK (typeof(rule_order) = 'integer' AND rule_order >= 0),
  network_allowlisted INTEGER NOT NULL DEFAULT 0 CHECK (network_allowlisted IN (0, 1)),
  created_at TEXT NOT NULL,
  CONSTRAINT saved_rules_session_required CHECK (
    scope <> 'session'
    OR (session_id IS NOT NULL AND expires_at IS NOT NULL AND workspace IS NOT NULL AND length(trim(workspace)) > 0)
  ),
  CONSTRAINT saved_rules_expiry_format CHECK (expires_at IS NULL OR julianday(expires_at) IS NOT NULL)
);

CREATE TRIGGER IF NOT EXISTS saved_rules_approval_semantics_insert BEFORE INSERT ON saved_rules
WHEN NEW.approval_id IS NOT NULL AND EXISTS (
  SELECT 1 FROM approvals a
  WHERE a.id = NEW.approval_id
    AND a.saved_rule_id = NEW.id
    AND a.session_id = NEW.session_id
)
BEGIN
  SELECT CASE
    WHEN NEW.effect <> 'allow' OR NEW.scope <> 'session' THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule must be allow and session')
    WHEN NOT EXISTS (
      SELECT 1 FROM approvals a WHERE a.id = NEW.approval_id AND a.action = NEW.action
    ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule action must match approval action')
    WHEN NEW.expires_at IS NULL
      OR julianday(NEW.expires_at) IS NULL
      OR NOT EXISTS (
        SELECT 1 FROM approvals a
        WHERE a.id = NEW.approval_id
          AND julianday(a.decided_at) IS NOT NULL
          AND julianday(NEW.expires_at) > julianday(a.decided_at)
          AND julianday(NEW.expires_at) <= julianday(a.decided_at, '+24 hours')
      ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule expires_at must be within 24h after approval decision')
  END;
END;

CREATE TRIGGER IF NOT EXISTS saved_rules_approval_semantics_update BEFORE UPDATE ON saved_rules
WHEN NEW.approval_id IS NOT NULL AND EXISTS (
  SELECT 1 FROM approvals a
  WHERE a.id = NEW.approval_id
    AND a.saved_rule_id = NEW.id
    AND a.session_id = NEW.session_id
)
BEGIN
  SELECT CASE
    WHEN NEW.effect <> 'allow' OR NEW.scope <> 'session' THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule must be allow and session')
    WHEN NOT EXISTS (
      SELECT 1 FROM approvals a WHERE a.id = NEW.approval_id AND a.action = NEW.action
    ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule action must match approval action')
    WHEN NEW.expires_at IS NULL
      OR julianday(NEW.expires_at) IS NULL
      OR NOT EXISTS (
        SELECT 1 FROM approvals a
        WHERE a.id = NEW.approval_id
          AND julianday(a.decided_at) IS NOT NULL
          AND julianday(NEW.expires_at) > julianday(a.decided_at)
          AND julianday(NEW.expires_at) <= julianday(a.decided_at, '+24 hours')
      ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule expires_at must be within 24h after approval decision')
  END;
END;

CREATE TRIGGER IF NOT EXISTS approvals_saved_rule_semantics_insert BEFORE INSERT ON approvals
WHEN NEW.saved_rule_id IS NOT NULL AND EXISTS (
  SELECT 1 FROM saved_rules r
  WHERE r.id = NEW.saved_rule_id
    AND r.approval_id = NEW.id
    AND r.session_id = NEW.session_id
)
BEGIN
  SELECT CASE
    WHEN NOT EXISTS (
      SELECT 1 FROM saved_rules r WHERE r.id = NEW.saved_rule_id AND r.effect = 'allow' AND r.scope = 'session'
    ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule must be allow and session')
    WHEN NOT EXISTS (
      SELECT 1 FROM saved_rules r WHERE r.id = NEW.saved_rule_id AND r.action = NEW.action
    ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule action must match approval action')
    WHEN NOT EXISTS (
      SELECT 1 FROM saved_rules r
      WHERE r.id = NEW.saved_rule_id
        AND r.expires_at IS NOT NULL
        AND julianday(r.expires_at) IS NOT NULL
        AND julianday(NEW.decided_at) IS NOT NULL
        AND julianday(r.expires_at) > julianday(NEW.decided_at)
        AND julianday(r.expires_at) <= julianday(NEW.decided_at, '+24 hours')
    ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule expires_at must be within 24h after approval decision')
  END;
END;

CREATE TRIGGER IF NOT EXISTS approvals_saved_rule_semantics_update BEFORE UPDATE ON approvals
WHEN NEW.saved_rule_id IS NOT NULL AND EXISTS (
  SELECT 1 FROM saved_rules r
  WHERE r.id = NEW.saved_rule_id
    AND r.approval_id = NEW.id
    AND r.session_id = NEW.session_id
)
BEGIN
  SELECT CASE
    WHEN NOT EXISTS (
      SELECT 1 FROM saved_rules r WHERE r.id = NEW.saved_rule_id AND r.effect = 'allow' AND r.scope = 'session'
    ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule must be allow and session')
    WHEN NOT EXISTS (
      SELECT 1 FROM saved_rules r WHERE r.id = NEW.saved_rule_id AND r.action = NEW.action
    ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule action must match approval action')
    WHEN NOT EXISTS (
      SELECT 1 FROM saved_rules r
      WHERE r.id = NEW.saved_rule_id
        AND r.expires_at IS NOT NULL
        AND julianday(r.expires_at) IS NOT NULL
        AND julianday(NEW.decided_at) IS NOT NULL
        AND julianday(r.expires_at) > julianday(NEW.decided_at)
        AND julianday(r.expires_at) <= julianday(NEW.decided_at, '+24 hours')
    ) THEN
      RAISE(ABORT, 'constraint failed: approval-linked saved rule expires_at must be within 24h after approval decision')
  END;
END;

CREATE TRIGGER IF NOT EXISTS saved_rules_approval_consistency_insert AFTER INSERT ON saved_rules
WHEN (
  NEW.approval_id IS NOT NULL
  OR EXISTS (SELECT 1 FROM approvals a WHERE a.saved_rule_id = NEW.id)
) AND NOT EXISTS (
  SELECT 1 FROM approvals a
  WHERE a.id = NEW.approval_id
    AND a.saved_rule_id = NEW.id
    AND a.session_id = NEW.session_id
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: saved rule must match owning approval and session');
END;

CREATE TRIGGER IF NOT EXISTS saved_rules_approval_consistency_update AFTER UPDATE ON saved_rules
WHEN (
  NEW.approval_id IS NOT NULL
  OR EXISTS (SELECT 1 FROM approvals a WHERE a.saved_rule_id = NEW.id)
) AND NOT EXISTS (
  SELECT 1 FROM approvals a
  WHERE a.id = NEW.approval_id
    AND a.saved_rule_id = NEW.id
    AND a.session_id = NEW.session_id
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: saved rule must match owning approval and session');
END;

CREATE TRIGGER IF NOT EXISTS approvals_saved_rule_consistency_insert AFTER INSERT ON approvals
WHEN NEW.saved_rule_id IS NOT NULL AND EXISTS (
  SELECT 1 FROM saved_rules r WHERE r.id = NEW.saved_rule_id
) AND NOT EXISTS (
  SELECT 1 FROM saved_rules r
  WHERE r.id = NEW.saved_rule_id
    AND r.approval_id = NEW.id
    AND r.session_id = NEW.session_id
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: approval must match owning saved rule and session');
END;

CREATE TRIGGER IF NOT EXISTS approvals_terminal_immutable_update BEFORE UPDATE ON approvals
WHEN OLD.status <> 'pending' AND (
  NEW.id IS NOT OLD.id
  OR NEW.status IS NOT OLD.status
  OR NEW.decision IS NOT OLD.decision
  OR NEW.decided_at IS NOT OLD.decided_at
  OR NEW.saved_rule_id IS NOT OLD.saved_rule_id
  OR NEW.allowed_tool_call_id IS NOT OLD.allowed_tool_call_id
  OR NEW.session_id IS NOT OLD.session_id
  OR NEW.request_id IS NOT OLD.request_id
  OR NEW.tool_call_id IS NOT OLD.tool_call_id
  OR NEW.action IS NOT OLD.action
  OR NEW.resource IS NOT OLD.resource
  OR NEW.payload_fingerprint IS NOT OLD.payload_fingerprint
  OR NEW.payload_preview_json IS NOT OLD.payload_preview_json
  OR NEW.created_at IS NOT OLD.created_at
  OR NEW.expires_at IS NOT OLD.expires_at
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: terminal approval is immutable');
END;

CREATE TRIGGER IF NOT EXISTS approvals_saved_rule_consistency_update AFTER UPDATE ON approvals
WHEN NEW.saved_rule_id IS NOT NULL AND EXISTS (
  SELECT 1 FROM saved_rules r WHERE r.id = NEW.saved_rule_id
) AND NOT EXISTS (
  SELECT 1 FROM saved_rules r
  WHERE r.id = NEW.saved_rule_id
    AND r.approval_id = NEW.id
    AND r.session_id = NEW.session_id
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: approval must match owning saved rule and session');
END;

CREATE TRIGGER IF NOT EXISTS saved_rules_session_workspace_insert AFTER INSERT ON saved_rules
WHEN NEW.scope = 'session' AND NOT EXISTS (
  SELECT 1 FROM sessions s JOIN workspaces w ON w.id = s.workspace_id
  WHERE s.id = NEW.session_id AND w.state_root = NEW.workspace
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: session rule workspace must match trusted session workspace');
END;

CREATE TRIGGER IF NOT EXISTS saved_rules_session_workspace_update BEFORE UPDATE ON saved_rules
WHEN NEW.scope = 'session' AND NOT EXISTS (
  SELECT 1 FROM sessions s JOIN workspaces w ON w.id = s.workspace_id
  WHERE s.id = NEW.session_id AND w.state_root = NEW.workspace
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: session rule workspace must match trusted session workspace');
END;

CREATE TRIGGER IF NOT EXISTS saved_rules_session_scope_update BEFORE UPDATE ON saved_rules
WHEN OLD.scope = 'session' AND (
  NEW.scope IS NOT 'session'
  OR NEW.session_id IS NOT OLD.session_id
  OR NEW.workspace IS NOT OLD.workspace
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: session rule session/workspace binding is immutable');
END;

CREATE TRIGGER IF NOT EXISTS saved_rules_approval_linked_immutable_update BEFORE UPDATE ON saved_rules
WHEN (
  OLD.approval_id IS NOT NULL
  OR EXISTS (SELECT 1 FROM approvals a WHERE a.saved_rule_id = OLD.id)
) AND (
  NEW.id IS NOT OLD.id
  OR NEW.approval_id IS NOT OLD.approval_id
  OR NEW.session_id IS NOT OLD.session_id
  OR NEW.workspace IS NOT OLD.workspace
  OR NEW.action IS NOT OLD.action
  OR NEW.resource IS NOT OLD.resource
  OR NEW.effect IS NOT OLD.effect
  OR NEW.scope IS NOT OLD.scope
  OR NEW.expires_at IS NOT OLD.expires_at
  OR NEW.rule_order IS NOT OLD.rule_order
  OR NEW.network_allowlisted IS NOT OLD.network_allowlisted
  OR NEW.created_at IS NOT OLD.created_at
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: approval-linked saved rule is immutable');
END;

-- INSERT OR REPLACE deletes the conflicting row without firing the UPDATE
-- triggers above; reject replacement on the BEFORE INSERT path as well.
CREATE TRIGGER IF NOT EXISTS saved_rules_approval_linked_no_replace_insert BEFORE INSERT ON saved_rules
WHEN EXISTS (
  SELECT 1 FROM saved_rules old
  WHERE old.id = NEW.id
    AND (
      old.approval_id IS NOT NULL
      OR EXISTS (SELECT 1 FROM approvals a WHERE a.saved_rule_id = old.id)
    )
)
BEGIN
  SELECT RAISE(ABORT, 'constraint failed: approval-linked saved rule cannot be replaced');
END;

CREATE TABLE IF NOT EXISTS tool_calls (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  tool_name TEXT NOT NULL,
  args_json TEXT NOT NULL,
  status TEXT NOT NULL,
  result_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
  model TEXT,
  input_tokens INTEGER CHECK (input_tokens IS NULL OR input_tokens >= 0),
  output_tokens INTEGER CHECK (output_tokens IS NULL OR output_tokens >= 0),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  session_id TEXT REFERENCES sessions(id) ON DELETE SET NULL,
  content TEXT NOT NULL,
  verified TEXT NOT NULL DEFAULT 'unverified' CHECK (verified IN ('unverified', 'user_confirmed', 'repo_checked', 'tool_verified')),
  created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  content,
  content='memories',
  content_rowid='rowid',
  tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, content) VALUES (new.rowid, new.content);
END;

CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content) VALUES ('delete', old.rowid, old.content);
  INSERT INTO memories_fts(rowid, content) VALUES (new.rowid, new.content);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, content) VALUES ('delete', old.rowid, old.content);
END;

CREATE TABLE IF NOT EXISTS mcp_servers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  config_json TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS requests (
  request_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  payload_hash TEXT NOT NULL,
  status_code INTEGER,
  response_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_candidates (
  id TEXT PRIMARY KEY,
  content TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected')),
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_rules_lifecycle (
  rule_id TEXT PRIMARY KEY REFERENCES saved_rules(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL,
  expires_at TEXT,
  revoked_at TEXT
);
