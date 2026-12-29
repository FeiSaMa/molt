# molt agent — M1 offline permission core (prototype)

This package contains the approved M1 slice only:

- pure deterministic permission evaluation (`src/permissions.ts`)
- in-memory approval state machine (`src/approvals.ts`)
- Node 24 contract/schema checks (`test/contracts.test.ts`)

It does **not** execute tools, call models, touch the network, write persistence, expose SSE/HTTP,
or modify kernel/TUI behavior. It does not complete P1 or change formal C-1 (`unmet` /
`tools/c1_equivalent/run.py` remains `BLOCKED`).

## Run

```sh
/var/lib/miyu-hub/home/.local/share/molt/toolchains/node-v24/bin/node --test agent/test/*.test.ts
```

or with Node 24 on `PATH`:

```sh
cd agent && npm test
```

`node:sqlite` was verified on Node 24.24.0 to provide FTS5 with the trigram tokenizer (Q2).
