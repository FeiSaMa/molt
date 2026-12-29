import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { ApprovalManager } from "../src/approvals.ts";
import { evaluatePermission } from "../src/permissions.ts";

const T0 = "2026-12-29T00:00:00.000Z";

function makeRequest(id = "req-1") {
  return { request_id: id, tool_call_id: "call-1", action: "fs.read", resource: "notes.md", payload: { path: "notes.md" } };
}

test("once, always, reject transitions and terminal immutability", () => {
  const manager = new ApprovalManager();
  assert.equal(manager.create(makeRequest("r1"), T0).ok, true);
  const once = manager.decide("r1", "once", T0);
  assert.equal(once.ok && once.record.status, "once");
  assert.equal(once.ok && once.record.allowed_tool_call_id, "call-1");
  assert.equal(once.ok && once.saved_rule, null);
  const again = manager.decide("r1", "once", T0);
  assert.equal(again.ok && again.idempotent, true);
  const changed = manager.decide("r1", "reject", T0);
  assert.equal(changed.ok, false);
  assert.equal(!changed.ok && changed.status, 409);

  assert.equal(manager.create(makeRequest("r2"), T0).ok, true);
  const rejected = manager.decide("r2", "reject", T0);
  assert.equal(rejected.ok && rejected.record.status, "reject");
  assert.equal(rejected.ok && rejected.record.decision, "reject");

  assert.equal(manager.create(makeRequest("r3"), T0).ok, true);
  assert.equal(manager.expire("r3", T0).ok, true);
  assert.equal(manager.cancel("r3", T0).ok, false);
});

test("same request_id with different payload returns 409 request_conflict", () => {
  const manager = new ApprovalManager();
  assert.equal(manager.create(makeRequest("r1"), T0).ok, true);
  const replay = manager.create(makeRequest("r1"), T0);
  assert.equal(replay.ok && replay.idempotent, true);
  const conflict = manager.create({ ...makeRequest("r1"), payload: { path: "other.md" } }, T0);
  assert.equal(conflict.ok, false);
  assert.equal(!conflict.ok && conflict.status, 409);
  assert.equal(!conflict.ok && conflict.error.code, "request_conflict");
});

test("always writes only a session rule with 24h TTL, is previewable/editable, and expires", () => {
  const manager = new ApprovalManager();
  assert.equal(manager.create(makeRequest("r1"), T0).ok, true);
  const preview = manager.previewAlwaysRule("r1", T0);
  assert.equal(preview?.scope, "session");
  assert.equal(preview?.effect, "allow");
  assert.equal(preview?.expires_at, "2026-12-30T00:00:00.000Z");

  const tooLong = manager.decide("r1", "always", T0, { rule: { expires_at: "2026-12-31T00:00:00.000Z" } });
  assert.equal(tooLong.ok, false);
  assert.equal(!tooLong.ok && tooLong.status, 400);

  const tooLongProject = manager.decide("r1", "always", T0, { rule: { scope: "project" } });
  assert.equal(tooLongProject.ok, false);

  const edited = manager.decide("r1", "always", T0, { rule: { expires_at: "2026-12-29T01:00:00.000Z" } });
  assert.equal(edited.ok, true);
  if (!edited.ok) return;
  assert.equal(edited.saved_rule?.rule_id, "saved-r1");
  assert.equal(edited.record.saved_rule_id, "saved-r1");
  const rules = manager.listRules();
  assert.equal(rules.length, 1);
  const request = { action: "fs.read", resource: "notes.md", workspace: "/tmp/x" };
  // Permission path exists check needs a real temp root; use a temporary workspace below.
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "molt-approval-"));
  fs.writeFileSync(path.join(root, "notes.md"), "ok\n");
  try {
    const withWorkspace = { ...request, workspace: root };
    assert.equal(evaluatePermission(withWorkspace, rules, { now: "2026-12-29T00:30:00Z" }).decision, "allow");
    assert.equal(evaluatePermission(withWorkspace, rules, { now: "2026-12-30T00:00:01Z" }).decision, "ask");
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("approval operations do not write to the workspace filesystem", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "molt-approval-fs-"));
  try {
    fs.writeFileSync(path.join(root, "notes.md"), "ok\n");
    const before = fs.readdirSync(root).sort();
    const manager = new ApprovalManager();
    manager.create(makeRequest("r1"), T0);
    manager.decide("r1", "always", T0);
    manager.create(makeRequest("r2"), T0);
    manager.decide("r2", "once", T0);
    manager.expire("r2", T0);
    assert.deepEqual(fs.readdirSync(root).sort(), before);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
