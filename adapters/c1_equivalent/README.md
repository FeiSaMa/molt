# C1-IA/1 P3 offline preparation skeleton

This package contains only the offline P3 preparation skeleton for the
C1-IA/1 plan: pure protocol message builders/parsers and a persistent
single-intent claim store.

- `claims.py`: file-backed claim store rooted at a caller-supplied
  `state_dir`; exclusive creation, closed fields, corruption fail-closed,
  caller/record mismatch rejection, and occupied `sent_unknown`/`resolved`
  claims that forbid blind re-dispatch.
- `bridge.py`: narrow stdio tool-bridge messages for read-only pinned-tree
  listing/reading and submission requests; lexical path validation plus
  symlink-aware root confinement; request/response correlation IDs.
- `opencode.py`: OpenCode public HTTP API request builders and response
  parsers (`POST /api/session`, `POST /api/session/{sid}/prompt`,
  `GET /api/session/{sid}/message`) with injected transport callable.
- `codex.py`: Codex app-server JSON-RPC builders and parsers (`initialize` /
  `initialized`, `thread/start`, `turn/start`, `thread/read` with
  `includeTurns`) with injected transport callable.

Constraints honored: no `molt` imports, no network module imports, no real
network or filesystem transport, no root, and no access to formal user state.
Tests use fake transports and `tmp_path` only.

This skeleton does not run a real harness, a local model, isolation or the P3
matrix. It is not evidence; formal evidence remains BLOCKED and C-1 is still
unmet. `tools/c1_equivalent/run.py` keeps its fixed BLOCKED exit semantics.
