# OpenCode adapter v0 runbook

Run `python -m adapters.opencode.main` from the source checkout using Python 3.12.
The adapter reads committed snapshots through the public molt CLI and dispatches
only to a trusted JSON-lines fixture. Operations include no activation or model
calls. Use an already seeded workspace with an existing branch.

- `execute --molt-bin BIN --workspace W --snapshot S --state-id ID --branch B --generation G --head H --export-dir E --record R --claim C --transport CMD_JSON --owner-token OWNER`
  verifies and exports the pin, then attempts one fixture send. Use a private
  `0700` export parent. Pass a JSON argv array for the local stub, such as
  `'["python", "adapters/opencode/tests/stub_opencode.py"]'`. The adapter
  supplies the counter path beside `C`.
- `inspect --record R --json` reports the outcome and observed facts. Keep each
  state's claims and records in private, durable storage. Retain the same claim
  directory and original pin on restart. A spent or corrupt claim blocks a
  repeat. A new claim directory is outside same-attempt recovery.
- `propose --record R --stage STAGE --files-json '["seed.txt"]'` creates a new
  stage and prints a proposal with a digest-only `result.json`. Omitted branch
  head paths are deletions. Save the proposal JSON for review.
- `commit --molt-bin BIN --workspace W --proposal P --grant G --stage STAGE`
  requires caller approval of the complete write. The grant binds the
  proposal's `authorization_ref`, `state_id`, `branch`, `generation`, `head`,
  and `manifest_digest`. A conflict or ambiguity never triggers another write.
- `probe-no-model` reports blocked by default. With `MOLT_OPENCODE_PROBE=1` it
  runs only `${OPENCODE_BIN:-opencode} --version`. Provider requests are not
  measured and L3 no-turn and fixture-turn verification remain blocked.

Identity issuers and lookup authority are defined in the [identity table](adapter-v0-contract.md#identity-contract).
OpenCode's `harness_request_id` is null because an original request identity has
not been verified. Session and item IDs are separate handles.

L1 covers seven groups with fakes and a local subprocess fixture. L2 real-kernel
coverage is pending batch 2b. L4 is blocked. Native capability claims are
unverified, including actual input consumption, original-ID query, idempotent
replay, confirmation of non-dispatch, effective cancellation, and live
reattachment. External business results and exactly-once effects are unverified.
