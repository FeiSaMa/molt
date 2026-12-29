# molt agent — M1 offline permission core (prototype)

This package contains the approved M1 slice only:

- pure deterministic permission evaluation (`src/permissions.ts`)
- in-memory approval state machine with trusted session/workspace binding (`src/approvals.ts`)
- Node 24 contract/schema checks (`test/contracts.test.ts`)

Scope notes: file resources are canonicalized as `fs:<abs>` and matched with one representation
across deny/ask/allow/saved rules; `order` last-match with deny-first scanning; multi-resource
aggregation (`resources[]` and command subcommands); network/MCP default deny requiring explicit
`network_allowlisted`; policy-layer `sandbox_mode: "bwrap"` requirement for `proc.exec`; strict
24 h approval deadlines with irreversible timeout; SHA-256 payload fingerprints and separate
redacted previews. `lstat` checks are policy validation only — there is no executor, no OS-level
isolation, and check-to-use races must be closed by the real executor (openat/O_NOFOLLOW).

It does **not** execute tools, run bwrap, call models, touch the network, write persistence,
expose SSE/HTTP, or modify kernel/TUI behavior. It does not complete P1 or change formal C-1
(`unmet` / `tools/c1_equivalent/run.py` remains `BLOCKED`).

## Run

```sh
/var/lib/miyu-hub/home/.local/share/molt/toolchains/node-v24/bin/node --test agent/test/*.test.ts
```

or with Node 24 on `PATH`:

```sh
cd agent && npm test
```

`node:sqlite` was verified on Node 24.24.0 to provide FTS5 with the trigram tokenizer (Q2).
