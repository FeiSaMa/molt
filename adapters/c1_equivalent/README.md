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

## S5 offline transports (not connected to a real harness)

`tools/c1_equivalent/http_transport.py` and `ws_transport.py` add pure HTTP/1.1
and RFC6455 client framing/parsing around the builders in this package using
injected byte transports only (no socket/ssl/http client import, no real I/O).
`tools/c1_equivalent/harness_runtime.py` only builds validated loopback launch
plans with private role env isolation; without an injected fake spawner it
returns fixed BLOCKED (`real_harness_execution_not_implemented`). These are
offline skeletons, not evidence; C-1 remains unmet and `run.py` stays BLOCKED.

## S6 offline caller-mediated authorization

`tools/c1_equivalent/authorization.py` adds an offline one-shot write
authorization skeleton (`issue` / `consume`, closed `Proposal`/`Grant`/
`ClaimedWrite`, strict `verify_stage_tree`, `evaluate_e2_rejection`,
`check_stale_conflict`). It only trusts a separate independent receiver source
receipt, binds the full final tree and explicit deletes in a canonical
manifest, revalidates current state and stage bytes at consume time, and
persists an exclusive lock plus atomically fsynced claim before returning once.
It does not call any CLI, kernel or harness, is not evidence, and C-1 remains
unmet; `run.py` stays fixed BLOCKED.
