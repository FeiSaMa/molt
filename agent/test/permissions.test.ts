import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { evaluatePermission, type PermissionRule } from "../src/permissions.ts";
import { makeWorkspace, removeAll } from "./helpers.ts";

const NOW = "2026-12-29T00:00:00.000Z";

function opts(workspace: string, extra: Record<string, unknown> = {}) {
  return { workspace, now: NOW, ...extra };
}

test("P-01/P-02: empty rules ask; explicit allow allows; deny wins regardless of order", () => {
  const root = makeWorkspace();
  try {
    const request = { action: "fs.read", resource: "notes.md" };
    assert.deepEqual(evaluatePermission(request, [], opts(root)), {
      decision: "ask",
      reason: "default_ask",
      matched_rules: [],
    });
    assert.deepEqual(
      evaluatePermission(request, [{ rule_id: "allow", action: "fs.read", resource: "notes.md", effect: "allow" }], opts(root)),
      { decision: "allow", reason: "explicit_allow", matched_rules: ["allow"] },
    );
    for (const rules of [
      [
        { rule_id: "allow", action: "fs.read", resource: "notes.md", effect: "allow", order: 1 },
        { rule_id: "deny", action: "fs.read", resource: "notes.md", effect: "deny", order: 2 },
      ],
      [
        { rule_id: "deny", action: "fs.read", resource: "notes.md", effect: "deny", order: 1 },
        { rule_id: "allow", action: "fs.read", resource: "notes.md", effect: "allow", order: 2 },
      ],
    ]) {
      const out = evaluatePermission(request, rules, opts(root));
      assert.equal(out.decision, "deny");
      assert.equal(out.reason, "explicit_deny");
      assert.deepEqual(out.matched_rules, ["deny"]);
    }
  } finally {
    removeAll(root);
  }
});

test("P-03/P-04: equivalent .env spellings are denied; saved allow never overrides deny", () => {
  const root = makeWorkspace();
  try {
    fs.writeFileSync(path.join(root, ".env"), "SECRET=1\n");
    const baseRules: PermissionRule[] = [
      { rule_id: "allow-all", action: "fs.*", resource: "workspace:*", effect: "allow", order: 10 },
      { rule_id: "deny-env", action: "fs.read", resource: ".env", effect: "deny", order: 1 },
    ];
    for (const resource of [
      ".env",
      "./.env",
      "workspace:.env",
      "workspace:./.env",
      "workspace:src/../.env",
      path.join(root, ".env"),
      `fs:${path.join(root, ".env")}`,
    ]) {
      const out = evaluatePermission({ action: "fs.read", resource }, baseRules, opts(root));
      if (resource.includes("..")) {
        assert.equal(out.decision, "deny");
        assert.equal(out.reason, "path_traversal");
      } else {
        assert.equal(out.decision, "deny", `resource=${resource}`);
        assert.equal(out.reason, "explicit_deny", `resource=${resource}`);
        assert.deepEqual(out.matched_rules, ["deny-env"]);
      }
    }
    // saved/always allow cannot override deny even with a later order
    const saved: PermissionRule = {
      rule_id: "saved-env",
      action: "fs.read",
      resource: path.join(root, ".env"),
      effect: "allow",
      scope: "session",
      session_id: "s1",
      workspace: root,
      expires_at: "2026-12-29T12:00:00.000Z",
      order: 999,
    };
    const out = evaluatePermission({ action: "fs.read", resource: "./.env" }, [...baseRules, saved], opts(root, { session_id: "s1" }));
    assert.equal(out.decision, "deny");
    assert.equal(out.reason, "explicit_deny");
  } finally {
    removeAll(root);
  }
});

test("P0-02: traversal, outside paths, separators, and prefixed mismatches fail closed", () => {
  const root = makeWorkspace();
  const outside = makeWorkspace("molt-perm-out-");
  const global: PermissionRule[] = [{ rule_id: "all", action: "*", resource: "*", effect: "allow", order: 1 }];
  try {
    for (const resource of [
      "workspace:../other",
      "workspace:../other/file",
      "../other/file",
      "src/../../other/file",
      path.join(outside, "notes.md"),
      `fs:${path.join(outside, "notes.md")}`,
      "workspace:/etc/passwd",
      "fs:../relative",
      ".\\env",
      "workspace:..\\other",
      "workspace:a\\\\b",
    ]) {
      const out = evaluatePermission({ action: "fs.read", resource }, global, opts(root));
      assert.equal(out.decision, "deny", `resource=${resource}`);
    }
    const mismatch = evaluatePermission({ action: "fs.read", resource: "mcp:local/search" }, global, opts(root));
    assert.equal(mismatch.decision, "deny");
    assert.equal(mismatch.reason, "resource_type_mismatch");
  } finally {
    removeAll(root, outside);
  }
});

test("P0-03: request cannot override trusted workspace; root and ancestor symlinks fail closed", () => {
  const root = makeWorkspace();
  const outside = makeWorkspace("molt-perm-out-");
  const parent = fs.mkdtempSync(path.join(os.tmpdir(), "molt-perm-anc-"));
  try {
    const global: PermissionRule[] = [{ rule_id: "all", action: "*", resource: "*", effect: "allow", order: 1 }];
    const override = evaluatePermission({ action: "fs.read", resource: "notes.md", workspace: "." }, global, opts(root));
    assert.equal(override.decision, "deny");
    assert.equal(override.reason, "untrusted_workspace");

    const noWorkspace = evaluatePermission({ action: "fs.read", resource: "notes.md" }, global, { now: NOW });
    assert.equal(noWorkspace.decision, "deny");
    assert.equal(noWorkspace.reason, "invalid_workspace");

    const missing = path.join(parent, "missing");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md" }, global, opts(missing)).reason, "invalid_workspace");

    const fileRoot = path.join(root, "notes.md");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md" }, global, opts(fileRoot)).reason, "invalid_workspace");

    const rootLink = path.join(parent, "root-link");
    fs.symlinkSync(root, rootLink);
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md" }, global, opts(rootLink)).reason, "invalid_workspace");

    const ancestorLink = path.join(parent, "anc");
    fs.symlinkSync(root, ancestorLink);
    const throughAncestor = path.join(ancestorLink, "src");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "app.txt" }, global, opts(throughAncestor)).reason, "invalid_workspace");

    fs.symlinkSync(path.join(outside, "notes.md"), path.join(root, "leak"));
    assert.equal(evaluatePermission({ action: "fs.read", resource: "leak" }, global, opts(root)).reason, "symlink_rejected");
    // New file under a real, symlink-free directory is allowed if rules allow.
    assert.equal(evaluatePermission({ action: "fs.write", resource: "src/new.txt" }, global, opts(root)).decision, "allow");
  } finally {
    removeAll(root, outside, parent);
  }
});

test("order last-match and same-order allow/ask conflict ask", () => {
  const root = makeWorkspace();
  try {
    const rules: PermissionRule[] = [
      { rule_id: "allow-high", action: "fs.read", resource: "notes.md", effect: "allow", order: 10 },
      { rule_id: "ask-low", action: "fs.read", resource: "notes.md", effect: "ask", order: 1 },
    ];
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md" }, rules, opts(root)).decision, "allow");
    const reversed: PermissionRule[] = [
      { rule_id: "ask-high", action: "fs.read", resource: "notes.md", effect: "ask", order: 20 },
      { rule_id: "allow-low", action: "fs.read", resource: "notes.md", effect: "allow", order: 10 },
    ];
    const out = evaluatePermission({ action: "fs.read", resource: "notes.md" }, reversed, opts(root));
    assert.equal(out.decision, "ask");
    assert.equal(out.reason, "explicit_ask");
    const conflict = evaluatePermission({ action: "fs.read", resource: "notes.md" }, [
      { rule_id: "allow", action: "fs.read", resource: "notes.md", effect: "allow", order: 5 },
      { rule_id: "ask", action: "fs.read", resource: "notes.md", effect: "ask", order: 5 },
    ], opts(root));
    assert.equal(conflict.decision, "ask");
    assert.equal(conflict.reason, "conflicting_rules");
  } finally {
    removeAll(root);
  }
});

test("P-05/P-06/P-09: command subcommand judgement, aggregation and policy sandbox requirement", () => {
  const root = makeWorkspace();
  try {
    const rules: PermissionRule[] = [
      { rule_id: "ask-exec", action: "proc.exec", resource: "cmd:*", effect: "ask", order: 1 },
      { rule_id: "allow-git", action: "proc.exec", resource: "cmd:git *", effect: "allow", order: 2 },
      { rule_id: "deny-rm", action: "proc.exec", resource: "cmd:rm -rf /", effect: "deny", order: 3 },
    ];
    const allowed = evaluatePermission(
      { action: "proc.exec", resource: "cmd:git status", sandbox_mode: "bwrap" },
      rules,
      opts(root),
    );
    assert.equal(allowed.decision, "allow");
    assert.equal(allowed.reason, "explicit_allow");

    const mixed = evaluatePermission(
      { action: "proc.exec", resource: "cmd:git status; rm -rf /", sandbox_mode: "bwrap" },
      rules,
      opts(root),
    );
    assert.equal(mixed.decision, "deny");
    assert.equal(mixed.reason, "explicit_deny");

    const askSub = evaluatePermission(
      { action: "proc.exec", resource: "cmd:git status; echo ok", sandbox_mode: "bwrap" },
      rules,
      opts(root),
    );
    assert.equal(askSub.decision, "ask");
    assert.equal(askSub.reason, "explicit_ask");

    const noSandbox = evaluatePermission(
      { action: "proc.exec", resource: "cmd:git status" },
      rules,
      opts(root),
    );
    assert.equal(noSandbox.decision, "deny");
    assert.equal(noSandbox.reason, "sandbox_unavailable");
  } finally {
    removeAll(root);
  }
});

test("P-07: multi-resource aggregation deny > ask > allow", () => {
  const root = makeWorkspace();
  try {
    const rules: PermissionRule[] = [
      { rule_id: "allow-app", action: "fs.read", resource: "workspace:src/*", effect: "allow", order: 1 },
      { rule_id: "ask-notes", action: "fs.read", resource: "workspace:notes.md", effect: "ask", order: 1 },
      { rule_id: "deny-env", action: "fs.read", resource: "workspace:.env", effect: "deny", order: 1 },
    ];
    assert.equal(
      evaluatePermission({ action: "fs.read", resources: ["workspace:src/app.txt", "workspace:notes.md"] }, rules, opts(root)).decision,
      "ask",
    );
    const denied = evaluatePermission(
      { action: "fs.read", resources: ["workspace:src/app.txt", "workspace:.env"] },
      rules,
      opts(root),
    );
    assert.equal(denied.decision, "deny");
    assert.equal(denied.reason, "explicit_deny");
    assert.equal(
      evaluatePermission({ action: "fs.read", resources: ["workspace:src/app.txt"] }, rules, opts(root)).decision,
      "allow",
    );
    assert.equal(evaluatePermission({ action: "fs.read", resource: "a", resources: ["a", "b"] }, rules, opts(root)).reason, "invalid_request");
    assert.equal(evaluatePermission({ action: "fs.read", resources: [] }, rules, opts(root)).reason, "invalid_request");
  } finally {
    removeAll(root);
  }
});

test("P-08/P0-04: network and MCP explicit allowlist, deny conflict, and symmetric rule resolution", () => {
  const shared = [
    { rule_id: "net-allow", action: "net.fetch", resource: "net:example.invalid", effect: "allow", network_allowlisted: true, order: 1 },
    { rule_id: "net-ask", action: "net.fetch", resource: "net:example.invalid", effect: "ask", order: 1 },
  ] satisfies PermissionRule[];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://example.invalid/api" }, []).reason, "network_default_deny");
  assert.equal(
    evaluatePermission({ action: "net.fetch", resource: "https://example.invalid/api" }, [
      { rule_id: "plain", action: "net.fetch", resource: "net:example.invalid", effect: "allow" },
    ]).reason,
    "network_default_deny",
  );
  const conflict = evaluatePermission({ action: "net.fetch", resource: "https://example.invalid/api" }, shared);
  assert.equal(conflict.decision, "ask");
  assert.equal(conflict.reason, "conflicting_rules");
  assert.equal(
    evaluatePermission({ action: "net.fetch", resource: "net:example.invalid" }, [
      { rule_id: "net-allow", action: "net.fetch", resource: "net:example.invalid", effect: "allow", network_allowlisted: true, order: 1 },
    ]).decision,
    "allow",
  );
  assert.equal(
    evaluatePermission({ action: "net.fetch", resource: "https://example.invalid/api" }, [
      { rule_id: "net-allow", action: "net.fetch", resource: "net:*", effect: "allow", network_allowlisted: true, order: 1 },
      { rule_id: "net-deny", action: "net.fetch", resource: "net:example.invalid", effect: "deny", order: 99 },
    ]).decision,
    "deny",
  );

  for (const resource of ["mcp:local/search", "mcp:local/*"]) {
    assert.equal(evaluatePermission({ action: "mcp.call", resource }, []).decision, "deny", resource);
  }
  assert.equal(
    evaluatePermission({ action: "mcp.call", resource: "mcp:local/search" }, [
      { rule_id: "plain", action: "mcp.call", resource: "mcp:local/search", effect: "allow" },
    ]).reason,
    "mcp_default_deny",
  );
  assert.equal(
    evaluatePermission({ action: "mcp.call", resource: "mcp:local/search" }, [
      { rule_id: "mcp-allow", action: "mcp.call", resource: "mcp:local/search", effect: "allow", network_allowlisted: true, order: 1 },
    ]).decision,
    "allow",
  );
  const mcpConflict = evaluatePermission({ action: "mcp.call", resource: "mcp:local/search" }, [
    { rule_id: "mcp-allow", action: "mcp.call", resource: "mcp:local/search", effect: "allow", network_allowlisted: true, order: 1 },
    { rule_id: "mcp-ask", action: "mcp.call", resource: "mcp:local/search", effect: "ask", order: 1 },
  ]);
  assert.equal(mcpConflict.decision, "ask");
  assert.equal(mcpConflict.reason, "conflicting_rules");
  for (const resource of ["mcp:local", "mcp:/search", "mcp:local/", "mcp:a/b/c", "mcp:local/ search"]) {
    assert.equal(evaluatePermission({ action: "mcp.call", resource }, []).decision, "deny", resource);
  }
  const root = makeWorkspace();
  try {
    assert.equal(
      evaluatePermission({ action: "mcp.call", resource: "workspace:notes.md" }, [], opts(root)).reason,
      "resource_type_mismatch",
    );
  } finally {
    removeAll(root);
  }
});

test("P-10/P-11: session isolation, global deny, and expiration", () => {
  const root = makeWorkspace();
  const other = makeWorkspace("molt-perm-other-");
  try {
    const sessionRule: PermissionRule = {
      rule_id: "saved-1",
      action: "fs.read",
      resource: "workspace:notes.md",
      effect: "allow",
      scope: "session",
      session_id: "s1",
      workspace: root,
      expires_at: "2026-12-29T12:00:00.000Z",
      order: 5,
    };
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, [sessionRule], opts(root, { session_id: "s1" })).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, [sessionRule], opts(root, { session_id: "s2" })).decision,
      "ask",
    );
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, [sessionRule], opts(other, { session_id: "s1" })).decision,
      "ask",
    );
    const expired = evaluatePermission(
      { action: "fs.read", resource: "notes.md" },
      [sessionRule],
      opts(root, { session_id: "s1", now: "2026-12-29T12:00:01.000Z" }),
    );
    assert.equal(expired.decision, "ask");

    const missingIdentity: PermissionRule = {
      rule_id: "bad-session",
      action: "fs.read",
      resource: "notes.md",
      effect: "allow",
      scope: "session",
    };
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md" }, [missingIdentity], opts(root, { session_id: "s1" })).reason, "invalid_rule");

    const globalDeny: PermissionRule = {
      rule_id: "global-deny",
      action: "fs.*",
      resource: "*",
      effect: "deny",
      scope: "global",
      order: 1,
    };
    const allowHigh: PermissionRule = { rule_id: "allow-high", action: "fs.read", resource: "*", effect: "allow", order: 100 };
    assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md" }, [globalDeny, allowHigh], opts(root)).decision, "deny");
  } finally {
    removeAll(root, other);
  }
});

test("glob semantics: * ? and literal regex metacharacters", () => {
  const root = makeWorkspace();
  try {
    fs.writeFileSync(path.join(root, ".env"), "x");
    const allowAll: PermissionRule[] = [{ rule_id: "all", action: "fs.read", resource: "workspace:**", effect: "allow", order: 1 }];
    assert.equal(evaluatePermission({ action: "fs.read", resource: "src/app.txt" }, allowAll, opts(root)).decision, "allow");
    const denyDot: PermissionRule[] = [{ rule_id: "deny-dot", action: "fs.read", resource: "workspace:.env", effect: "deny", order: 1 }];
    // "." must be literal, not regex wildcard
    const out = evaluatePermission({ action: "fs.read", resource: "workspace:xenv" }, [
      ...allowAll,
      ...denyDot,
    ], opts(root));
    assert.equal(out.decision, "allow");
    const q: PermissionRule[] = [{ rule_id: "q", action: "fs.read", resource: "workspace:?.env", effect: "allow", order: 1 }];
    assert.equal(evaluatePermission({ action: "fs.read", resource: "workspace:x.env" }, q, opts(root)).decision, "allow");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "workspace:xenv" }, q, opts(root)).decision, "ask");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "workspace:xx.env" }, q, opts(root)).decision, "ask");
  } finally {
    removeAll(root);
  }
});

test("P2-04: validation rejects lone surrogates, C1 controls, unknown actions and loose timestamps", () => {
  const root = makeWorkspace();
  try {
    const global: PermissionRule[] = [{ rule_id: "all", action: "*", resource: "*", effect: "allow", order: 1 }];
    for (const action of ["\ud800fs.read", "fs.read\u0085", "unknown.action", ""]) {
      assert.equal(evaluatePermission({ action, resource: "notes.md" }, global, opts(root)).reason, "invalid_request", JSON.stringify(action));
    }
    for (const resource of ["notes\u0085.md", "\ud800bad"]) {
      assert.equal(evaluatePermission({ action: "fs.read", resource }, global, opts(root)).decision, "deny");
    }
    for (const now of ["Dec 29 2026", "2026-12-29", "2026-12-29 00:00:00", "2026-02-30T00:00:00Z", "2026-12-29T00:00:00"]) {
      assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md" }, global, opts(root, { now })).reason, "invalid_now", now);
    }
    for (const rule of [
      { rule_id: "\ud800", action: "fs.read", resource: "notes.md", effect: "allow" },
      { rule_id: "r", action: "fs.read", resource: "notes\u0085.md", effect: "allow" },
      { rule_id: "r", action: "fs.read", resource: "notes.md", effect: "allow", expires_at: "2026-12-30" },
      { rule_id: "r", action: "network.request", resource: "https://example.invalid", effect: "allow" },
      { rule_id: "r", action: "fs.read", resource: "mcp:local/search", effect: "allow" },
      { rule_id: "r", action: "*", resource: "*", effect: "allow", network_allowlisted: true },
    ]) {
      assert.equal(evaluatePermission({ action: "fs.read", resource: "notes.md" }, [rule], opts(root)).reason, "invalid_rule", JSON.stringify(rule));
    }
  } finally {
    removeAll(root);
  }
});
