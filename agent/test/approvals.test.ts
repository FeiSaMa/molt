import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { ApprovalManager } from "../src/approvals.ts";
import { evaluatePermission } from "../src/permissions.ts";
import { makeWorkspace, removeAll, treeDigest } from "./helpers.ts";

const T0 = "2026-12-29T00:00:00.000Z";
const T0_PLUS_1H = "2026-12-29T01:00:00.000Z";
const T0_PLUS_2H = "2026-12-29T02:00:00.000Z";
const T0_PLUS_23H = "2026-12-29T23:00:00.000Z";
const T0_PLUS_24H = "2026-12-30T00:00:00.000Z";
const T0_PLUS_25H = "2026-12-30T01:00:00.000Z";

function makeRequest(id = "req-1", overrides: Record<string, unknown> = {}) {
  return {
    request_id: id,
    tool_call_id: "call-1",
    action: "fs.read",
    resource: "notes.md",
    payload: { path: "notes.md", nested: { api_key: "synthetic-secret" }, token: "synthetic-token" },
    ...overrides,
  };
}

function manager(root: string, session = "s1") {
  return new ApprovalManager({ session_id: session, workspace: root });
}

test("once, always, reject transitions and terminal immutability", () => {
  const root = makeWorkspace();
  try {
    const m = manager(root);
    assert.equal(m.create(makeRequest("r1"), T0).ok, true);
    const once = m.decide("r1", "once", T0);
    assert.equal(once.ok && once.record.status, "once");
    assert.equal(once.ok && once.record.allowed_tool_call_id, "call-1");
    assert.equal(once.ok && once.saved_rule, null);
    const again = m.decide("r1", "once", T0);
    assert.equal(again.ok && again.idempotent, true);
    const changed = m.decide("r1", "reject", T0);
    assert.equal(changed.ok, false);
    assert.equal(!changed.ok && changed.status, 409);

    assert.equal(m.create(makeRequest("r2"), T0).ok, true);
    const rejected = m.decide("r2", "reject", T0);
    assert.equal(rejected.ok && rejected.record.status, "reject");
    assert.equal(rejected.ok && rejected.record.decision, "reject");

    assert.equal(m.create(makeRequest("r3"), T0).ok, true);
    assert.equal(m.cancel("r3", T0).ok, true);
    assert.equal(m.decide("r3", "once", T0).ok, false);
  } finally {
    removeAll(root);
  }
});

test("P-12: real 24h deadline is enforced by preview, decide, get and expire", () => {
  const root = makeWorkspace();
  try {
    const m = manager(root);
    assert.equal(m.create(makeRequest("r1"), T0).ok, true);
    const record = m.get("r1", T0);
    assert.equal(record?.expires_at, T0_PLUS_24H);
    assert.equal(record?.created_at, T0);

    assert.equal(m.previewAlwaysRule("r1", T0_PLUS_23H)?.expires_at, T0_PLUS_24H);
    const earlyExpire = m.expire("r1", T0_PLUS_1H);
    assert.equal(earlyExpire.ok, false);
    assert.equal(!earlyExpire.ok && earlyExpire.status, 409);
    assert.equal(!earlyExpire.ok && earlyExpire.error.code, "not_expired");
    assert.equal(m.get("r1", T0_PLUS_1H)?.status, "pending");

    // Exactly at deadline preview/view/expire see timeout.
    assert.equal(m.get("r1", T0_PLUS_24H)?.status, "timeout");
    assert.equal(m.previewAlwaysRule("r1", T0_PLUS_24H), null);
    assert.equal(m.decide("r1", "once", T0_PLUS_24H).ok, false);
    assert.equal(m.get("r1", T0_PLUS_25H)?.status, "timeout");
    assert.equal(m.cancel("r1", T0_PLUS_25H).ok, false);

    assert.equal(m.create(makeRequest("r2"), T0).ok, true);
    const late = m.decide("r2", "once", T0_PLUS_25H);
    assert.equal(late.ok, false);
    assert.equal(!late.ok && late.status, 409);
    assert.equal(!late.ok && late.error.code, "approval_expired");
    assert.equal(m.get("r2", T0_PLUS_25H)?.status, "timeout");
    assert.equal(m.get("r2", T0_PLUS_25H)?.decided_at, T0_PLUS_25H);
    assert.equal(m.decide("r2", "once", T0_PLUS_25H).ok, false);
  } finally {
    removeAll(root);
  }
});

test("P1-06: fingerprint is a digest and preview is redacted; invalid payloads fail closed", () => {
  const root = makeWorkspace();
  try {
    const m = manager(root);
    assert.equal(m.create(makeRequest("r1"), T0).ok, true);
    const record = m.get("r1", T0);
    assert.ok(record);
    assert.match(record.payload_fingerprint, /^[0-9a-f]{64}$/);
    assert.ok(!record.payload_fingerprint.includes("synthetic-secret"));
    const previewText = JSON.stringify(record.payload_preview);
    assert.ok(!previewText.includes("synthetic-secret"));
    assert.ok(!previewText.includes("synthetic-token"));
    assert.ok(previewText.includes("notes.md"));
    assert.deepEqual(record.payload_preview, {
      nested: { api_key: "[REDACTED]" },
      path: "notes.md",
      token: "[REDACTED]",
    });

    const cycle: Record<string, unknown> = {};
    cycle.self = cycle;
    for (const payload of [() => 1, { n: Number.NaN }, { n: Infinity }, { big: 1n }, cycle, { bad: "\ud800" }]) {
      const result = m.create(makeRequest("bad", { payload }), T0);
      assert.equal(result.ok, false, JSON.stringify(String(payload)));
      assert.equal(!result.ok && result.status, 400);
    }
    assert.equal(m.create(makeRequest("r2", { payload: { path: "other.md" } }), T0).ok, true);
    assert.equal(m.create(makeRequest("r2"), T0).ok, false);
    const conflict = m.create(makeRequest("r1", { payload: { path: "other.md" } }), T0);
    assert.equal(!conflict.ok && conflict.status, 409);
    assert.equal(!conflict.ok && conflict.error.code, "request_conflict");
    const replayId = m.create(makeRequest("r1"), T0);
    assert.equal(replayId.ok && replayId.idempotent, true);
  } finally {
    removeAll(root);
  }
});

test("always writes bound session rule with shared preview validation and TTL", () => {
  const root = makeWorkspace();
  try {
    const m = manager(root);
    assert.equal(m.create(makeRequest("r1"), T0).ok, true);
    const preview = m.previewAlwaysRule("r1", T0);
    assert.equal(preview?.scope, "session");
    assert.equal(preview?.effect, "allow");
    assert.equal(preview?.expires_at, T0_PLUS_24H);
    assert.equal(preview?.session_id, "s1");
    assert.equal(preview?.workspace, root);

    for (const rule of [
      { expires_at: T0_PLUS_25H },
      { expires_at: T0 },
      { expires_at: "2026-12-29" },
      { scope: "project" },
      { scope: "global" },
      { action: "fs.write" },
      { resource: "   " },
      { resource: "notes\u0085.md" },
      { rule_id: "" },
      { rule_id: "bad\u0000id" },
      { unknown: true },
    ]) {
      assert.equal(m.previewAlwaysRule("r1", T0, rule as never), null, JSON.stringify(rule));
      const attempt = m.decide("r1", "always", T0, { rule: rule as never });
      assert.equal(attempt.ok, false, JSON.stringify(rule));
      assert.equal(!attempt.ok && attempt.status, 400, JSON.stringify(rule));
    }

    // Preview at T0+1h without override matches what decide saves (stable default).
    const previewLater = m.previewAlwaysRule("r1", T0_PLUS_1H);
    assert.equal(previewLater?.expires_at, T0_PLUS_24H);
    const previewEdited = m.previewAlwaysRule("r1", T0_PLUS_1H, { expires_at: T0_PLUS_23H });
    assert.equal(previewEdited?.expires_at, T0_PLUS_23H);
    const edited = m.decide("r1", "always", T0_PLUS_1H, { rule: { expires_at: T0_PLUS_23H } });
    assert.equal(edited.ok, true);
    if (!edited.ok) return;
    assert.equal(edited.saved_rule?.rule_id, "saved-r1");
    assert.equal(edited.saved_rule?.expires_at, T0_PLUS_23H);
    assert.equal(edited.saved_rule?.session_id, "s1");
    assert.equal(edited.saved_rule?.workspace, root);
    assert.equal(edited.record.saved_rule_id, "saved-r1");
    assert.equal(m.listRules().length, 1);
    assert.equal(m.listRules()[0].session_id, "s1");

    const idempotent = m.decide("r1", "always", T0_PLUS_1H, { rule: { expires_at: T0_PLUS_23H } });
    assert.equal(idempotent.ok && idempotent.idempotent, true);
    const diffRule = m.decide("r1", "always", T0_PLUS_1H, { rule: { expires_at: T0_PLUS_2H } });
    assert.equal(diffRule.ok, false);
    assert.equal(!diffRule.ok && diffRule.status, 409);
    assert.equal(!diffRule.ok && diffRule.error.code, "request_conflict");
    const diffDecision = m.decide("r1", "once", T0_PLUS_1H);
    assert.equal(!diffDecision.ok && diffDecision.status, 409);
    assert.equal(!diffDecision.ok && diffDecision.error.code, "already_decided");
  } finally {
    removeAll(root);
  }
});

test("P1-05: duplicate rule IDs conflict and replay checks full payload", () => {
  const root = makeWorkspace();
  try {
    const m = manager(root);
    assert.equal(m.create(makeRequest("r1"), T0).ok, true);
    assert.equal(m.create(makeRequest("r2"), T0).ok, true);
    const first = m.decide("r1", "always", T0, { rule: { rule_id: "shared-id" } });
    assert.equal(first.ok, true);
    const second = m.decide("r2", "always", T0, { rule: { rule_id: "shared-id" } });
    assert.equal(second.ok, false);
    assert.equal(!second.ok && second.status, 409);
    assert.equal(!second.ok && second.error.code, "rule_id_conflict");
    const replay = m.decide("r1", "always", T0, { rule: { rule_id: "shared-id" } });
    assert.equal(replay.ok && replay.idempotent, true);
    assert.equal(replay.ok && replay.saved_rule?.rule_id, "shared-id");
    assert.equal(m.listRules().length, 1);

    // once replay with an edited rule payload is a conflict, not a silent 200.
    assert.equal(m.create(makeRequest("r3"), T0).ok, true);
    assert.equal(m.decide("r3", "once", T0).ok, true);
    const onceReplayRule = m.decide("r3", "once", T0, { rule: { resource: "other.md" } });
    assert.equal(onceReplayRule.ok, false);
    assert.equal(!onceReplayRule.ok && onceReplayRule.status, 409);
    assert.equal(!onceReplayRule.ok && onceReplayRule.error.code, "request_conflict");
  } finally {
    removeAll(root);
  }
});

test("P1-04/P-10: session rule does not leak to another session or workspace", () => {
  const root = makeWorkspace();
  const otherRoot = makeWorkspace("molt-approval-other-");
  try {
    const m1 = manager(root, "s1");
    assert.equal(m1.create(makeRequest("r1"), T0).ok, true);
    const decided = m1.decide("r1", "always", T0);
    assert.equal(decided.ok, true);
    const rules = m1.listRules();
    const inSession = evaluatePermission(
      { action: "fs.read", resource: "notes.md" },
      rules,
      { workspace: root, session_id: "s1", now: T0_PLUS_1H },
    );
    assert.equal(inSession.decision, "allow");
    const otherSession = evaluatePermission(
      { action: "fs.read", resource: "notes.md" },
      rules,
      { workspace: root, session_id: "s2", now: T0_PLUS_1H },
    );
    assert.equal(otherSession.decision, "ask");
    const noSession = evaluatePermission(
      { action: "fs.read", resource: "notes.md" },
      rules,
      { workspace: root, now: T0_PLUS_1H },
    );
    assert.equal(noSession.decision, "ask");
    const otherWorkspace = evaluatePermission(
      { action: "fs.read", resource: "notes.md" },
      rules,
      { workspace: otherRoot, session_id: "s1", now: T0_PLUS_1H },
    );
    assert.equal(otherWorkspace.decision, "ask");
    const afterExpiry = evaluatePermission(
      { action: "fs.read", resource: "notes.md" },
      rules,
      { workspace: root, session_id: "s1", now: T0_PLUS_24H },
    );
    assert.equal(afterExpiry.decision, "ask");

    const m2 = manager(root, "s2");
    assert.equal(m2.listRules().length, 0);
  } finally {
    removeAll(root, otherRoot);
  }
});

test("approval operations do not write anywhere in the workspace tree", () => {
  const root = makeWorkspace();
  try {
    const before = treeDigest(root);
    const m = manager(root);
    assert.equal(m.create(makeRequest("r1"), T0).ok, true);
    assert.equal(m.decide("r1", "always", T0).ok, true);
    assert.equal(m.create(makeRequest("r2"), T0).ok, true);
    assert.equal(m.decide("r2", "once", T0).ok, true);
    assert.equal(m.create(makeRequest("r3"), T0).ok, true);
    assert.equal(m.expire("r3", T0_PLUS_25H).ok, true);
    assert.equal(m.previewAlwaysRule("r1", T0), null);
    assert.equal(treeDigest(root), before);
    // No stray files were created next to the workspace root either.
    assert.deepEqual(fs.readdirSync(path.dirname(root)).filter((name) => name.includes(path.basename(root))), [path.basename(root)]);
  } finally {
    removeAll(root);
  }
});

test("P2-04: approval field validation rejects surrogates, controls and loose timestamps", () => {
  const root = makeWorkspace();
  try {
    const m = manager(root);
    for (const bad of [
      makeRequest("bad\ud800"),
      makeRequest("r", { tool_call_id: "call\u0085" }),
      makeRequest("r", { action: "bogus.action" }),
      makeRequest("r", { resource: "" }),
      makeRequest("r", { resource: "notes\u0085.md" }),
    ]) {
      assert.equal(m.create(bad as never, T0).ok, false);
    }
    assert.equal(m.create(makeRequest("r1"), T0).ok, true);
    for (const now of ["Dec 29 2026", "2026-12-29", "2026-12-29T00:00:00"]) {
      assert.equal(m.decide("r1", "once", now).ok, false);
      assert.equal(m.previewAlwaysRule("r1", now), null);
    }
    assert.equal(m.decide("r1", "bogus" as never, T0).ok, false);
  } finally {
    removeAll(root);
  }
});

test("P1-02: always rule is ordered after existing ask rules and keeps authorizing", () => {
  const root = makeWorkspace();
  try {
    const askRule = {
      rule_id: "ask-notes",
      action: "fs.read",
      resource: "workspace:notes.md",
      effect: "ask" as const,
      order: 10,
    };
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [askRule] });
    assert.equal(m.create(makeRequest("r1"), T0).ok, true);
    const preview = m.previewAlwaysRule("r1", T0);
    assert.equal(preview?.order, 11);
    const decided = m.decide("r1", "always", T0);
    assert.equal(decided.ok, true);
    const rules = [askRule, ...m.listRules()];
    const decision = evaluatePermission(
      { action: "fs.read", resource: "notes.md" },
      rules,
      { workspace: root, session_id: "s1", now: T0_PLUS_1H },
    );
    assert.equal(decision.decision, "allow");
    assert.equal(
      evaluatePermission(
        { action: "fs.read", resource: "notes.md" },
        rules,
        { workspace: root, session_id: "s1", now: T0_PLUS_24H },
      ).decision,
      "ask",
    );
  } finally {
    removeAll(root);
  }
});
