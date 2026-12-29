import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { evaluatePermission } from "../src/permissions.ts";

function workspace(): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "molt-perm-"));
  fs.writeFileSync(path.join(root, "notes.md"), "ok\n");
  return root;
}

test("allow / deny / ask are deterministic", () => {
  const root = workspace();
  try {
    const request = { action: "fs.read", resource: "notes.md", workspace: root };
    const allow = [{ rule_id: "r-allow", action: "fs.read", resource: "notes.md", effect: "allow" }];
    const deny = [{ rule_id: "r-deny", action: "fs.read", resource: "notes.md", effect: "deny" }];
    const ask = [{ rule_id: "r-ask", action: "fs.read", resource: "notes.md", effect: "ask" }];
    assert.deepEqual(evaluatePermission(request, allow, { now: "2026-12-29T00:00:00Z" }), {
      decision: "allow", reason: "explicit_allow", matched_rules: ["r-allow"],
    });
    assert.deepEqual(evaluatePermission(request, deny, { now: "2026-12-29T00:00:00Z" }), {
      decision: "deny", reason: "explicit_deny", matched_rules: ["r-deny"],
    });
    assert.deepEqual(evaluatePermission(request, ask, { now: "2026-12-29T00:00:00Z" }), {
      decision: "ask", reason: "explicit_ask", matched_rules: ["r-ask"],
    });
    assert.deepEqual(evaluatePermission(request, [], { now: "2026-12-29T00:00:00Z" }), {
      decision: "ask", reason: "default_ask", matched_rules: [],
    });
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("missing fields, unknown effects, and malformed rules fail closed", () => {
  const root = workspace();
  try {
    assert.equal(evaluatePermission({ action: "fs.read", workspace: root }, []).reason, "invalid_request");
    assert.equal(evaluatePermission({ resource: "notes.md", workspace: root }, []).reason, "invalid_request");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md", effect: "maybe", workspace: root }, []).reason, "invalid_request");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md", workspace: root }, [{ rule_id: "r", action: "fs.read", resource: "notes.md" }]).reason, "invalid_rule");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md", workspace: root }, [{ rule_id: "r", action: "fs.read", resource: "notes.md", effect: "bogus" }]).reason, "invalid_rule");
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("path traversal, symlinks, outside workspace, and malformed UTF-16 fail closed", () => {
  const root = workspace();
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), "molt-perm-outside-"));
  try {
    fs.writeFileSync(path.join(outside, "secret.txt"), "secret\n");
    fs.symlinkSync(path.join(outside, "secret.txt"), path.join(root, "leak"));
    const rule = [{ rule_id: "r-allow", action: "fs.*", resource: "*", effect: "allow" }];
    assert.equal(evaluatePermission({ action: "fs.read", resource: "../secret.txt", workspace: root }, rule).reason, "path_traversal");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "leak", workspace: root }, rule).reason, "symlink_rejected");
    assert.equal(evaluatePermission({ action: "fs.read", resource: path.join(outside, "secret.txt"), workspace: root }, rule).reason, "outside_workspace");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "\ud800bad", workspace: root }, rule).reason, "invalid_request");
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
    fs.rmSync(outside, { recursive: true, force: true });
  }
});

test("deny wins over allow; same-priority allow/ask conflict asks", () => {
  const root = workspace();
  try {
    const request = { action: "fs.read", resource: "notes.md", workspace: root };
    const denyWins = evaluatePermission(request, [
      { rule_id: "allow-high", action: "fs.read", resource: "notes.md", effect: "allow", priority: 10 },
      { rule_id: "deny-low", action: "fs.read", resource: "notes.md", effect: "deny", priority: 1 },
    ]);
    assert.equal(denyWins.decision, "deny");
    assert.deepEqual(denyWins.matched_rules, ["deny-low"]);

    const conflict = evaluatePermission(request, [
      { rule_id: "allow", action: "fs.read", resource: "notes.md", effect: "allow", priority: 5 },
      { rule_id: "ask", action: "fs.read", resource: "notes.md", effect: "ask", priority: 5 },
    ]);
    assert.equal(conflict.decision, "ask");
    assert.equal(conflict.reason, "conflicting_rules");
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("network and MCP resources deny by default unless explicitly allowlisted", () => {
  const request = { action: "network.request", resource: "https://example.invalid/api" };
  assert.equal(evaluatePermission(request, []).reason, "network_default_deny");
  assert.equal(evaluatePermission(request, [
    { rule_id: "allow-no-flag", action: "network.request", resource: "https://example.invalid/api", effect: "allow" },
  ]).reason, "network_default_deny");
  assert.equal(evaluatePermission(request, [
    { rule_id: "allow-list", action: "network.request", resource: "https://example.invalid/api", effect: "allow", network_allowlisted: true },
  ]).decision, "allow");
});
