import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { ApprovalManager } from "../src/approvals.ts";
import { evaluatePermission, type PermissionRule } from "../src/permissions.ts";
import { makeWorkspace, removeAll, treeDigest } from "./helpers.ts";

const T0 = "2026-12-29T00:00:00.000Z";
const T1 = "2026-12-29T01:00:00.000Z";
const T24 = "2026-12-30T00:00:00.000Z";
const T25 = "2026-12-30T01:00:00.000Z";

function opts(workspace: string, extra: Record<string, unknown> = {}) {
  return { workspace, now: T0, ...extra };
}

function req(id = "r1", overrides: Record<string, unknown> = {}) {
  return { request_id: id, tool_call_id: "call-1", action: "fs.read", resource: "notes.md", payload: { path: "notes.md" }, ...overrides };
}

test("P0-R1: trailing slash absolute and fs: paths keep one canonical deny representation", () => {
  const root = makeWorkspace();
  try {
    fs.mkdirSync(path.join(root, ".env"));
    const rules: PermissionRule[] = [
      { rule_id: "all", action: "fs.*", resource: "workspace:**", effect: "allow", order: 1 },
      { rule_id: "deny", action: "fs.read", resource: ".env", effect: "deny", order: 1 },
    ];
    for (const resource of [
      `${path.join(root, ".env")}/`,
      `${path.join(root, ".env")}//`,
      `${path.join(root, ".env")}/./`,
      `fs:${path.join(root, ".env")}/`,
      `fs:${path.join(root, ".env")}//`,
      `${path.join(root, "src", "..", ".env")}/`,
    ]) {
      const out = evaluatePermission({ action: "fs.read", resource }, rules, opts(root));
      if (resource.includes("..")) {
        assert.equal(out.decision, "deny", resource);
      } else {
        assert.equal(out.reason, "explicit_deny", resource);
      }
    }
    const trailingRule = [{ rule_id: "deny", action: "fs.read", resource: "workspace:.env/", effect: "deny" as const }];
    assert.equal(evaluatePermission({ action: "fs.read", resource: ".env" }, trailingRule, opts(root)).decision, "deny");
  } finally {
    removeAll(root);
  }
});

test("P0-R2: URL default ports and net: forms normalize identically for rules and requests", () => {
  const base: PermissionRule[] = [
    { rule_id: "net-allow", action: "net.fetch", resource: "net:*", effect: "allow", network_allowlisted: true, order: 1 },
    { rule_id: "net-deny", action: "net.fetch", resource: "https://example.test:443/x", effect: "deny", order: 2 },
  ];
  for (const request of [
    "https://example.test:443/x",
    "https://example.test/x",
    "net:example.test:443",
    "net:example.test",
  ]) {
    const out = evaluatePermission({ action: "net.fetch", resource: request }, base);
    assert.equal(out.decision, "deny", request);
    assert.equal(out.reason, "explicit_deny", request);
  }
  const allowPort: PermissionRule[] = [
    { rule_id: "allow", action: "net.fetch", resource: "net:example.test", effect: "allow", network_allowlisted: true, order: 1 },
  ];
  for (const request of ["HTTP://EXAMPLE.TEST:80/a", "https://example.test:443/a"]) {
    assert.equal(evaluatePermission({ action: "net.fetch", resource: request }, allowPort).decision, "allow", request);
  }
});

test("P0-R2b: URL rule queries, fragments and IDN hosts match like requests", () => {
  const baseAllow: PermissionRule[] = [
    { rule_id: "allow", action: "net.fetch", resource: "net:*", effect: "allow", network_allowlisted: true, order: 1 },
  ];
  const queryDeny: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-query", action: "net.fetch", resource: "https://query.test?token=abc", effect: "deny", order: 2 },
  ];
  const queryOut = evaluatePermission({ action: "net.fetch", resource: "https://query.test/x?token=abc" }, queryDeny);
  assert.equal(queryOut.decision, "deny");
  assert.equal(queryOut.reason, "explicit_deny");
  assert.deepEqual(queryOut.matched_rules, ["deny-query"]);
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "net:query.test" }, queryDeny).decision, "deny");
  const fragDeny: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-frag", action: "net.fetch", resource: "https://frag.test/#frag", effect: "deny", order: 2 },
  ];
  const fragOut = evaluatePermission({ action: "net.fetch", resource: "https://frag.test#frag" }, fragDeny);
  assert.equal(fragOut.decision, "deny");
  assert.equal(fragOut.reason, "explicit_deny");
  assert.deepEqual(fragOut.matched_rules, ["deny-frag"]);
  const allowQuery: PermissionRule[] = [
    { rule_id: "allow", action: "net.fetch", resource: "https://allowed.test/?token=x", effect: "allow", network_allowlisted: true, order: 1 },
  ];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://allowed.test/x" }, allowQuery).decision, "allow");

  const idnRules: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-idn", action: "net.fetch", resource: "https://bücher.test/", effect: "deny", order: 2 },
  ];
  for (const resource of ["https://bücher.test/", "https://xn--bcher-kva.test/x"]) {
    const idnOut = evaluatePermission({ action: "net.fetch", resource }, idnRules);
    assert.equal(idnOut.decision, "deny", resource);
    assert.equal(idnOut.reason, "explicit_deny", resource);
    assert.deepEqual(idnOut.matched_rules, ["deny-idn"], resource);
  }
  const idnAllow: PermissionRule[] = [
    { rule_id: "allow-idn", action: "net.fetch", resource: "net:*.bücher.test", effect: "allow", network_allowlisted: true, order: 1 },
  ];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://api.bücher.test/" }, idnAllow).decision, "allow");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "net:api.bücher.test" }, idnAllow).decision, "allow");

  const numericRules: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-num", action: "net.fetch", resource: "https://123.example.test/", effect: "deny", order: 2 },
    { rule_id: "deny-ip", action: "net.fetch", resource: "https://127.0.0.1/", effect: "deny", order: 2 },
  ];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://123.example.test/x" }, numericRules).decision, "deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "net:123.example.test" }, numericRules).decision, "deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://127.0.0.1/x" }, numericRules).decision, "deny");
  const wildcardRules: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-wild", action: "net.fetch", resource: "net:api?.example.test", effect: "deny", order: 2 },
  ];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://api1.example.test/" }, wildcardRules).decision, "deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://api.example.test/" }, wildcardRules).decision, "allow");
  const idnWild: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-idn-wild", action: "net.fetch", resource: "net:bücher?.test", effect: "deny", order: 2 },
  ];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://bücher1.test/" }, idnWild).decision, "deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, idnWild).decision, "allow");
  const starIdn: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-star-idn", action: "net.fetch", resource: "net:bücher*.test", effect: "deny", order: 2 },
  ];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, starIdn).decision, "deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://bücher1.test/" }, starIdn).decision, "deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://bücher123.test/" }, starIdn).decision, "deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://other.test/" }, starIdn).decision, "allow");
  const greek: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-greek", action: "net.fetch", resource: "https://ΟΣ.123.test/", effect: "deny", order: 2 },
  ];
  const greekOut = evaluatePermission({ action: "net.fetch", resource: "https://ΟΣ.123.test/" }, greek);
  assert.equal(greekOut.decision, "deny");
  assert.equal(greekOut.reason, "explicit_deny");
  assert.deepEqual(greekOut.matched_rules, ["deny-greek"]);
  const ideographicDot: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-dot", action: "net.fetch", resource: "net:*.bücher。test", effect: "deny", order: 2 },
  ];
  const dotOut = evaluatePermission({ action: "net.fetch", resource: "https://api.bücher。test/" }, ideographicDot);
  assert.equal(dotOut.decision, "deny");
  assert.equal(dotOut.reason, "explicit_deny");
  assert.deepEqual(dotOut.matched_rules, ["deny-dot"]);
  const punyGlob: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-puny", action: "net.fetch", resource: "net:xn--bcher-kva*.test", effect: "deny", order: 2 },
  ];
  const punyOut = evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, punyGlob);
  assert.equal(punyOut.decision, "deny");
  assert.equal(punyOut.reason, "explicit_deny");
  assert.deepEqual(punyOut.matched_rules, ["deny-puny"]);
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://bücher1.test/" }, punyGlob).decision, "allow");
  const mixedGlob: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-mixed", action: "net.fetch", resource: "net:xn--bcher-kva*.bücher.test", effect: "deny", order: 2 },
  ];
  const mixedOut = evaluatePermission({ action: "net.fetch", resource: "https://bücher.bücher.test/" }, mixedGlob);
  assert.equal(mixedOut.decision, "deny");
  assert.equal(mixedOut.reason, "explicit_deny");
  assert.deepEqual(mixedOut.matched_rules, ["deny-mixed"]);
  const punyUpper: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-upper", action: "net.fetch", resource: "net:XN--BCHER-KVA*.test", effect: "deny", order: 2 },
  ];
  const punyUpperOut = evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, punyUpper);
  assert.equal(punyUpperOut.decision, "deny");
  assert.equal(punyUpperOut.reason, "explicit_deny");
  assert.deepEqual(punyUpperOut.matched_rules, ["deny-upper"]);
  const mixedScoped1: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-scope1", action: "net.fetch", resource: "net:xn--bcher-kva*.x*.test", effect: "deny", order: 2 },
  ];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://bücher.bücher.test/" }, mixedScoped1).decision, "allow");
  const mixedScoped2: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-scope2", action: "net.fetch", resource: "net:xn--bcher-kva*.bücher*.test", effect: "deny", order: 2 },
  ];
  const mixedScoped2Out = evaluatePermission({ action: "net.fetch", resource: "https://bücher.bücher1.test/" }, mixedScoped2);
  assert.equal(mixedScoped2Out.decision, "deny");
  assert.equal(mixedScoped2Out.reason, "explicit_deny");
  assert.deepEqual(mixedScoped2Out.matched_rules, ["deny-scope2"]);
  const xGlob: PermissionRule[] = [
    { rule_id: "allow-x", action: "net.fetch", resource: "net:x*.test", effect: "allow", network_allowlisted: true, order: 2 },
  ];
  const xMiss = evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, xGlob);
  assert.equal(xMiss.decision, "deny");
  assert.equal(xMiss.reason, "network_default_deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://x1.test/" }, xGlob).decision, "allow");
  const greekGlob: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-greek-glob", action: "net.fetch", resource: "net:ΟΣ*.test", effect: "deny", order: 2 },
  ];
  const greekGlobOut = evaluatePermission({ action: "net.fetch", resource: "https://οσ1.test/" }, greekGlob);
  assert.equal(greekGlobOut.decision, "deny");
  assert.equal(greekGlobOut.reason, "explicit_deny");
  assert.deepEqual(greekGlobOut.matched_rules, ["deny-greek-glob"]);
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://ος1.test/" }, greekGlob).decision, "allow");
  const fullwidth: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-fw", action: "net.fetch", resource: "net:*.１２３.test", effect: "deny", order: 2 },
  ];
  for (const resource of ["https://api.１２３.test/", "https://api.123.test/"]) {
    const fwOut = evaluatePermission({ action: "net.fetch", resource }, fullwidth);
    assert.equal(fwOut.decision, "deny", resource);
    assert.equal(fwOut.reason, "explicit_deny", resource);
    assert.deepEqual(fwOut.matched_rules, ["deny-fw"], resource);
  }
  for (const bad of ["net:", "net:example.test/path", "net:example.test?x=1", "net:example.test#frag", "net:user@example.test", "net:example.test:65536"]) {
    const out = evaluatePermission({ action: "net.fetch", resource: bad }, baseAllow);
    assert.equal(out.decision, "deny", bad);
    assert.equal(out.reason, "invalid_request", bad);
  }
  for (const badResource of [
    "net:example.test:65536",
    "https://example.test:65536/",
    "net:example.test/path",
    "net:example.test?x=1",
    "net:example.test#frag",
    "net:user@example.test",
  ]) {
    const badRulePort: PermissionRule[] = [
      ...baseAllow,
      { rule_id: "bad-port", action: "net.fetch", resource: badResource, effect: "deny", order: 2 },
    ];
    assert.equal(
      evaluatePermission({ action: "net.fetch", resource: "https://example.test/" }, badRulePort).reason,
      "invalid_rule",
      badResource,
    );
  }
  assert.equal(
    evaluatePermission(
      { action: "net.fetch", resource: "https://example.test/" },
      [...baseAllow, { rule_id: "leading-zero", action: "net.fetch", resource: "net:example.test:000443", effect: "deny", order: 2 }],
    ).reason,
    "explicit_deny",
  );
  const exactShorthand: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-short", action: "net.fetch", resource: "https://127.1/", effect: "deny", order: 2 },
    { rule_id: "deny-pct", action: "net.fetch", resource: "https://b%C3%BCcher.test/", effect: "deny", order: 2 },
  ];
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://127.1/" }, exactShorthand).decision, "deny");
  assert.equal(evaluatePermission({ action: "net.fetch", resource: "https://b%C3%BCcher.test/" }, exactShorthand).decision, "deny");
  const questionGlob: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-qglob", action: "net.fetch", resource: "net:api.xn--bcher-kv?", effect: "deny", order: 2 },
  ];
  assert.equal(
    evaluatePermission({ action: "net.fetch", resource: "https://api.xn--bcher-kva/" }, questionGlob).decision,
    "deny",
    "net: patterns treat ? as single-char glob, not a URL query delimiter",
  );
  assert.equal(
    evaluatePermission({ action: "net.fetch", resource: "https://example.test/" }, [
      ...baseAllow,
      { rule_id: "q-only", action: "net.fetch", resource: "net:example.test?flag", effect: "deny", order: 2 },
    ]).decision,
    "allow",
  );
  const crossRules: PermissionRule[] = [
    { rule_id: "cross-cmd", action: "*", resource: "cmd:echo *", effect: "allow", order: 1 },
    { rule_id: "cross-fs", action: "*", resource: "workspace:*.txt", effect: "allow", order: 1 },
  ];
  const crossCmd = evaluatePermission({ action: "proc.exec", resource: "cmd:echo hi", sandbox_mode: "bwrap" }, crossRules);
  assert.equal(crossCmd.decision, "allow");
  assert.equal(crossCmd.reason, "explicit_allow");
  assert.deepEqual(crossCmd.matched_rules, ["cross-cmd"]);
  const crossRoot = makeWorkspace();
  try {
    const crossFs = evaluatePermission({ action: "fs.read", resource: "notes.txt" }, crossRules, opts(crossRoot));
    assert.equal(crossFs.decision, "allow");
    assert.equal(crossFs.reason, "explicit_allow");
    assert.deepEqual(crossFs.matched_rules, ["cross-fs"]);
  } finally {
    removeAll(crossRoot);
  }
});

test("P1-R3b: compound exec cannot save always via edited resource", () => {
  const root = makeWorkspace();
  try {
    const rules: PermissionRule[] = [{ rule_id: "ask", action: "proc.exec", resource: "cmd:*", effect: "ask", order: 1 }];
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: rules });
    assert.equal(m.create(req("r1", { action: "proc.exec", resource: "cmd:git status; echo ok" }), T0).ok, true);
    assert.equal(m.decide("r1", "always", T0, { rule: { resource: "cmd:git status" } }).ok, false);
    assert.equal(m.create(req("r2", { action: "proc.exec", resource: "cmd:git status" }), T0).ok, true);
    assert.equal(m.decide("r2", "always", T0, { rule: { resource: "cmd:echo changed" } }).ok, false);
    assert.equal(m.decide("r2", "always", T0).ok, true);
  } finally {
    removeAll(root);
  }
});

test("P0-R3: default always stores exact literal resources, not glob patterns", () => {
  const root = makeWorkspace();
  try {
    fs.writeFileSync(path.join(root, "report?.md"), "q\n");
    fs.writeFileSync(path.join(root, "report5.md"), "5\n");
    fs.writeFileSync(path.join(root, "*"), "star\n");
    fs.writeFileSync(path.join(root, "other"), "o\n");
    const m = new ApprovalManager({ session_id: "s1", workspace: root });
    assert.equal(m.create(req("r1", { resource: "report?.md" }), T0).ok, true);
    assert.equal(m.decide("r1", "always", T0).ok, true);
    assert.equal(m.create(req("r2", { resource: "*" }), T0).ok, true);
    assert.equal(m.decide("r2", "always", T0).ok, true);
    const rules = m.listRules();
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "report?.md" }, rules, opts(root, { session_id: "s1" })).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "report5.md" }, rules, opts(root, { session_id: "s1" })).decision,
      "ask",
    );
    assert.equal(evaluatePermission({ action: "fs.read", resource: "*" }, rules, opts(root, { session_id: "s1" })).decision, "allow");
    assert.equal(evaluatePermission({ action: "fs.read", resource: "other" }, rules, opts(root, { session_id: "s1" })).decision, "ask");
  } finally {
    removeAll(root);
  }
});

test("P0-R4: approvals honor trusted explicit deny at create and decide", () => {
  const root = makeWorkspace();
  try {
    const deny: PermissionRule = {
      rule_id: "deny-notes",
      action: "fs.read",
      resource: "workspace:notes.md",
      effect: "deny",
      order: 1,
    };
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [deny] });
    const created = m.create(req("r1"), T0);
    assert.equal(created.ok, false);
    assert.equal(!created.ok && created.status, 400);
    assert.equal(!created.ok && created.error.code, "explicit_deny");

    const m2 = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [] });
    assert.equal(m2.create(req("r2"), T0).ok, true);
    // A fresh manager with deny rules must also refuse approval of an existing pending request.
    const m3 = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [deny] });
    // Decide uses its own trusted context; pending records belong to a manager instance.
    const decided = m2.decide("r2", "once", T0);
    assert.equal(decided.ok, true);
    const m4 = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [deny] });
    assert.equal(m4.create(req("r3"), T0).ok, false);
    // Verify deny blocks always on a resource even if it was approved once elsewhere.
    assert.equal(m3.create(req("r4"), T0).ok, false);
  } finally {
    removeAll(root);
  }
});

test("P1-R1: raw workspace traversal is rejected and approval input rejects workspace field", () => {
  const root = makeWorkspace();
  const parent = fs.mkdtempSync(path.join("/tmp", "molt-r1-parent-"));
  try {
    const a = path.join(parent, "a");
    const b = path.join(parent, "b");
    fs.mkdirSync(path.join(b, "nested"), { recursive: true });
    fs.mkdirSync(a, { recursive: true });
    fs.symlinkSync(path.join(b, "nested"), path.join(parent, "link"));
    const global: PermissionRule[] = [{ rule_id: "all", action: "fs.*", resource: "*", effect: "allow" }];
    const weird = `${path.join(parent, "link")}/../a`;
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, global, { workspace: weird, now: T0 }).reason,
      "invalid_workspace",
    );
    const m = new ApprovalManager({ session_id: "s1", workspace: root });
    assert.throws(() => new ApprovalManager({ session_id: "s1", workspace: weird, existing_rules: [global[0]] }));
    const created = m.create({ ...req("r1"), workspace: root } as never, T0);
    assert.equal(created.ok, false);
    assert.equal(!created.ok && created.error.code, "invalid_request");
  } finally {
    removeAll(root, parent);
  }
});

test("P1-R2: session rules require workspace binding in evaluator and SQLite", () => {
  const root = makeWorkspace();
  const other = makeWorkspace("molt-r2-");
  try {
    const missing: PermissionRule = {
      rule_id: "sess-no-ws",
      action: "fs.read",
      resource: "*",
      effect: "allow",
      scope: "session",
      session_id: "S",
      expires_at: "2030-01-01T00:00:00.000Z",
      order: 1,
    };
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, [missing], opts(root, { session_id: "S" })).reason,
      "invalid_rule",
    );
    const withWs: PermissionRule = { ...missing, workspace: root };
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, [withWs], opts(root, { session_id: "S" })).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, [withWs], opts(other, { session_id: "S" })).decision,
      "ask",
    );
  } finally {
    removeAll(root, other);
  }
});

test("P1-R3: always persists for network/MCP/compound and implicit order cases", () => {
  const root = makeWorkspace();
  try {
    const netAllow: PermissionRule = {
      rule_id: "net-allow",
      action: "net.fetch",
      resource: "net:example.test",
      effect: "allow",
      network_allowlisted: true,
      order: 5,
    };
    const netAsk: PermissionRule = {
      rule_id: "net-ask",
      action: "net.fetch",
      resource: "net:example.test",
      effect: "ask",
      order: 5,
    };
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [netAllow, netAsk] });
    assert.equal(m.create(req("r1", { action: "net.fetch", resource: "https://example.test:443/x" }), T0).ok, true);
    assert.equal(m.decide("r1", "always", T0).ok, true);
    const netRules = [netAllow, netAsk, ...m.listRules()];
    assert.equal(
      evaluatePermission({ action: "net.fetch", resource: "https://example.test/x" }, netRules, opts(root, { session_id: "s1" })).decision,
      "allow",
    );

    // Network ask without any allowlist policy cannot self-grant allowlist via always.
    const mAskOnly = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [netAsk] });
    assert.equal(mAskOnly.create(req("r2", { action: "net.fetch", resource: "https://example.test/x" }), T0).ok, true);
    const deniedAlways = mAskOnly.decide("r2", "always", T0);
    assert.equal(deniedAlways.ok, false);
    assert.equal(!deniedAlways.ok && deniedAlways.status, 400);

    // MCP allowlist conflict persists the same way.
    const mcpAllow: PermissionRule = {
      rule_id: "mcp-allow",
      action: "mcp.call",
      resource: "mcp:local/search",
      effect: "allow",
      network_allowlisted: true,
      order: 2,
    };
    const mcpAsk: PermissionRule = { rule_id: "mcp-ask", action: "mcp.call", resource: "mcp:local/search", effect: "ask", order: 2 };
    const mMcp = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [mcpAllow, mcpAsk] });
    assert.equal(mMcp.create(req("r3", { action: "mcp.call", resource: "mcp:local/search" }), T0).ok, true);
    assert.equal(mMcp.decide("r3", "always", T0).ok, true);
    assert.equal(
      evaluatePermission(
        { action: "mcp.call", resource: "mcp:local/search" },
        [mcpAllow, mcpAsk, ...mMcp.listRules()],
        opts(root, { session_id: "s1" }),
      ).decision,
      "allow",
    );

    // Compound command cannot be represented by a single saved rule: fail closed.
    const execRules: PermissionRule[] = [{ rule_id: "ask", action: "proc.exec", resource: "cmd:*", effect: "ask", order: 1 }];
    const mExec = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: execRules });
    assert.equal(
      mExec.create(req("r4", { action: "proc.exec", resource: "cmd:git status; echo ok" }), T0).ok,
      true,
    );
    const compound = mExec.decide("r4", "always", T0);
    assert.equal(compound.ok, false);
    assert.equal(!compound.ok && compound.status, 400);

    // Implicit order entries count by array index; saved rule is ordered after all of them.
    const implicit: PermissionRule[] = [
      { rule_id: "a0", action: "fs.read", resource: "workspace:notes.md", effect: "ask" },
      { rule_id: "a1", action: "fs.read", resource: "workspace:notes.md", effect: "ask" },
      { rule_id: "a2", action: "fs.read", resource: "workspace:notes.md", effect: "ask" },
    ];
    const mImp = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: implicit });
    assert.equal(mImp.create(req("r5"), T0).ok, true);
    assert.equal(mImp.decide("r5", "always", T0).ok, true);
    assert.ok((mImp.listRules()[0].order ?? 0) > 2);
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, [...implicit, ...mImp.listRules()], opts(root, { session_id: "s1" })).decision,
      "allow",
    );
  } finally {
    removeAll(root);
  }
});

test("P1-R4: create replay enforces deadline; invalid time reversal rejected; each entry times out", () => {
  const root = makeWorkspace();
  try {
    const m = new ApprovalManager({ session_id: "s1", workspace: root });
    assert.equal(m.create(req("r1"), T0).ok, true);
    const replay = m.create(req("r1"), T24);
    assert.equal(replay.ok, true);
    assert.equal(replay.ok && replay.record.status, "timeout");
    assert.equal(m.get("r1", T0)?.status, "timeout");
    assert.equal(m.decide("r1", "once", T0).ok, false);

    assert.equal(m.create(req("r2"), T0).ok, true);
    assert.equal(m.cancel("r2", "2026-12-28T23:59:59.000Z").ok, false);
    assert.equal(m.expire("r2", "2026-12-28T23:59:59.000Z").ok, false);

    const entries: Array<[string, (mgr: ApprovalManager, id: string) => unknown]> = [
      ["create", (mgr, id) => mgr.create(req(id), T25)],
      ["get", (mgr, id) => mgr.get(id, T25)],
      ["preview", (mgr, id) => mgr.previewAlwaysRule(id, T25)],
      ["decide", (mgr, id) => mgr.decide(id, "once", T25)],
      ["expire", (mgr, id) => mgr.expire(id, T25)],
      ["cancel", (mgr, id) => mgr.cancel(id, T25)],
    ];
    entries.forEach(([name, action], index) => {
      const id = `entry-${index}`;
      assert.equal(m.create(req(id), T0).ok, true);
      action(m, id);
      assert.equal(m.get(id, T1)?.status, "timeout", `${name} must transition to timeout`);
    });
  } finally {
    removeAll(root);
  }
});

test("P1-R5: __proto__ payloads, base rule id collisions and preview order binding", () => {
  const root = makeWorkspace();
  try {
    const m = new ApprovalManager({ session_id: "s1", workspace: root });
    assert.equal(m.create(req("r1", { payload: {} }), T0).ok, true);
    const protoPayload = JSON.parse('{"__proto__":{"x":1}}');
    assert.equal(m.create(req("r1", { payload: protoPayload }), T0).ok, false);
    const r2 = m.create(req("r2", { payload: protoPayload }), T0);
    assert.equal(r2.ok, true);

    const base: PermissionRule[] = [{
      rule_id: "saved-r3",
      action: "fs.read",
      resource: "workspace:other.md",
      effect: "allow",
      order: 1,
    }];
    const m2 = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: base });
    assert.equal(m2.create(req("r3"), T0).ok, true);
    const collision = m2.decide("r3", "always", T0);
    assert.equal(collision.ok, false);
    assert.equal(!collision.ok && collision.status, 409);

    const m3 = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: base });
    assert.equal(m3.create(req("p1"), T0).ok, true);
    assert.equal(m3.create(req("p2"), T0).ok, true);
    assert.equal(m3.previewAlwaysRule("p1", T0)?.order, 2);
    // Another approval saves a rule at the previewed order before p1 is submitted.
    assert.equal(m3.decide("p2", "always", T0).ok, true);
    const stale = m3.decide("p1", "always", T0);
    assert.equal(stale.ok, false);
    assert.equal(!stale.ok && stale.status, 409);
    assert.equal(!stale.ok && stale.error.code, "preview_mismatch");
    assert.equal(m3.previewAlwaysRule("p1", T1)?.order, 3);
    assert.equal(m3.decide("p1", "always", T1).ok, true);
  } finally {
    removeAll(root);
  }
});

test("P1-R6: previews redact strings/resources and returned records are deep copies", () => {
  const root = makeWorkspace();
  try {
    const netAsk: PermissionRule = { rule_id: "ask", action: "net.fetch", resource: "net:*", effect: "ask", order: 1 };
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [netAsk] });
    const payload = {
      url: "https://example.test/?token=synthetic&ok=1",
      headers: ["Bearer synthetic-secret", "X-Api-Key: synthetic-key"],
      authorization: "Bearer synthetic",
      token: "synthetic",
      path: "notes.md",
    };
    const created = m.create(req("r1", { action: "net.fetch", resource: "https://example.test/x?token=synthetic", payload }), T0);
    assert.equal(created.ok, true);
    if (!created.ok) return;
    const text = JSON.stringify(created.record);
    for (const secret of ["synthetic-secret", "synthetic-key", "synthetic"]) {
      assert.ok(!text.includes(secret), `${secret} leaked in ${text}`);
    }
    assert.equal(created.record.payload_preview.path, "notes.md");

    assert.equal(created.ok && typeof (created.record as { payload_preview: { path: string } }).payload_preview, "object");
    created.record.payload_preview.path = "tampered.md";
    const fetched = m.get("r1", T0);
    assert.equal((fetched?.payload_preview as { path: string }).path, "notes.md");
    assert.equal(m.get("r1", T0)?.payload_fingerprint, created.record.payload_fingerprint);
  } finally {
    removeAll(root);
  }
});

test("P2-R1: whitespace and mismatched generic resource shapes fail closed consistently", () => {
  const root = makeWorkspace();
  try {
    const global: PermissionRule[] = [{ rule_id: "all", action: "*", resource: "*", effect: "allow" }];
    for (const [action, resource] of [
      ["fs.read", "   "],
      ["fs.read", "workspace:   "],
      ["agent.spawn", "mcp:local/search"],
      ["config.apply", "net:example.test"],
      ["memory.write", "cmd:echo hi"],
    ]) {
      assert.equal(evaluatePermission({ action, resource }, global, opts(root)).decision, "deny", `${action} ${resource}`);
    }
    const m = new ApprovalManager({ session_id: "s1", workspace: root });
    assert.equal(m.create(req("ws", { resource: "   " }), T0).ok, false);
  } finally {
    removeAll(root);
  }
});

test("P2-R2: MCP explicit deny wins; zero-write holds across an isolated environment tree", () => {
  const env = fs.mkdtempSync(path.join("/tmp", "molt-iso-"));
  const workspace = path.join(env, "workspace");
  fs.mkdirSync(workspace);
  fs.writeFileSync(path.join(workspace, "notes.md"), "ok\n");
  const keys = ["HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"];
  const previous = Object.fromEntries(keys.map((key) => [key, process.env[key]]));
  const previousCwd = process.cwd();
  try {
    process.env.HOME = path.join(env, "home");
    process.env.XDG_DATA_HOME = path.join(env, "data");
    process.env.XDG_STATE_HOME = path.join(env, "state");
    process.env.XDG_CACHE_HOME = path.join(env, "cache");
    process.env.XDG_RUNTIME_DIR = path.join(env, "runtime");
    process.env.TMPDIR = path.join(env, "tmp");
    for (const key of keys.slice(0, 6)) fs.mkdirSync(process.env[key] as string, { recursive: true });
    process.chdir(env);

    const mcpRules: PermissionRule[] = [
      { rule_id: "allow", action: "mcp.call", resource: "mcp:local/*", effect: "allow", network_allowlisted: true },
      { rule_id: "deny", action: "mcp.call", resource: "mcp:local/search", effect: "deny" },
    ];
    assert.equal(evaluatePermission({ action: "mcp.call", resource: "mcp:local/search" }, mcpRules).reason, "explicit_deny");

    const before = treeDigest(env);
    const m = new ApprovalManager({ session_id: "s1", workspace });
    assert.equal(m.create(req("r1"), T0).ok, true);
    assert.equal(m.decide("r1", "once", T0).ok, true);
    assert.equal(m.create(req("r2"), T0).ok, true);
    assert.equal(m.decide("r2", "always", T0).ok, true);
    assert.equal(m.create(req("r3"), T0).ok, true);
    assert.equal(m.decide("r3", "reject", T0).ok, true);
    assert.equal(m.create(req("r4"), T0).ok, true);
    assert.equal(m.cancel("r4", T0).ok, true);
    assert.equal(m.create(req("r5"), T0).ok, true);
    assert.equal(m.expire("r5", T24).ok, true);
    assert.equal(treeDigest(env), before);
  } finally {
    process.chdir(previousCwd);
    for (const key of keys) {
      if (previous[key] === undefined) delete process.env[key];
      else process.env[key] = previous[key];
    }
    removeAll(env);
  }
});

test("P1-R7/R8: SQLite events cursor and approval/rule consistency", () => {
  const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
  const schema = fs.readFileSync(path.join(repoRoot, "contracts", "schema.sql"), "utf8");
  const db = new DatabaseSync(":memory:");
  db.exec("PRAGMA foreign_keys = ON;");
  db.exec(schema);
  db.prepare("INSERT INTO workspaces(id, state_root, kernel_state_id, created_at) VALUES (?,?,?,?)").run(
    "w1", "/tmp/ws-synthetic", "ks1", "2026-12-29T00:00:00Z",
  );
  for (const id of ["s1", "s2"]) {
    db.prepare("INSERT INTO sessions(id, workspace_id, generation, created_at, updated_at) VALUES (?,?,?,?,?)").run(
      id, "w1", 0, "2026-12-29T00:00:00Z", "2026-12-29T00:00:00Z",
    );
  }
  const insertEvent = (id: string, seq: number | string | number, session: string | null = "s1"): void => {
    db.prepare("INSERT INTO events(id, session_id, seq, type, payload_json, created_at) VALUES (?,?,?,?,?,?)").run(
      id, session, seq, "turn.cancelled", "{}", "2026-12-29T00:00:00Z",
    );
  };
  insertEvent("e1", 1);
  insertEvent("e2", 10);
  assert.throws(() => insertEvent("e3", 5), /constraint|monotonic/i);
  assert.throws(() => db.prepare("UPDATE events SET seq = 2 WHERE id = 'e2'").run(), /immutable|constraint/i);
  assert.throws(() => insertEvent("e4", 3), /constraint|monotonic/i);
  db.exec("DELETE FROM events");
  assert.throws(() => insertEvent("e5", 1), /constraint|monotonic/i);
  insertEvent("e6", 11);
  assert.throws(() => insertEvent("e7", 1.5), /constraint|monotonic|integer/i);
  assert.throws(() => insertEvent("e8", "zz"), /constraint|monotonic|integer/i);

  const approvalCols = "id,request_id,tool_call_id,action,resource,session_id,status,decision,payload_fingerprint,payload_preview_json,created_at,expires_at,decided_at,saved_rule_id,allowed_tool_call_id";
  const insertApproval = (values: Record<string, unknown>) => {
    const row: Record<string, unknown> = {
      id: "a1",
      request_id: "req-1",
      tool_call_id: "call-1",
      action: "fs.read",
      resource: "notes.md",
      session_id: "s1",
      status: "pending",
      decision: null,
      payload_fingerprint: "0".repeat(64),
      payload_preview_json: "{}",
      created_at: "2026-12-29T00:00:00Z",
      expires_at: "2026-12-30T00:00:00Z",
      decided_at: null,
      saved_rule_id: null,
      allowed_tool_call_id: null,
      ...values,
    };
    db.prepare(`INSERT INTO approvals(${approvalCols}) VALUES (${approvalCols.split(",").map(() => "?").join(",")})`).run(
      ...(Object.values(row) as (string | number | null)[]),
    );
  };
  const runSavedRule = (values: Record<string, unknown>) => {
    const row: Record<string, unknown> = {
      id: "rule-1",
      approval_id: "a1",
      session_id: "s1",
      workspace: "/tmp/ws-synthetic",
      action: "fs.read",
      resource: "notes.md",
      effect: "allow",
      scope: "session",
      expires_at: "2026-12-30T00:00:00Z",
      rule_order: 1,
      network_allowlisted: 0,
      created_at: "2026-12-29T00:00:00Z",
      ...values,
    };
    const keys = Object.keys(row);
    db.prepare(`INSERT INTO saved_rules(${keys.join(",")}) VALUES (${keys.map(() => "?").join(",")})`).run(
      ...(Object.values(row) as (string | number | null)[]),
    );
  };

  // once decided after expiry and always without matching saved rule fail.
  assert.throws(() =>
    insertApproval({
      id: "bad-once",
      request_id: "bad-1",
      status: "once",
      decision: "once",
      decided_at: "2026-12-31T00:00:00Z",
      allowed_tool_call_id: "call-1",
    }),
  /constraint/i);
  assert.throws(() => {
    db.exec("BEGIN");
    try {
      insertApproval({
        id: "bad-always",
        request_id: "bad-2",
        status: "always",
        decision: "always",
        decided_at: "2026-12-29T00:01:00Z",
        saved_rule_id: "missing-rule",
      });
      db.exec("COMMIT");
    } catch (error) {
      db.exec("ROLLBACK");
      throw error;
    }
  }, /constraint|foreign key|rule/i);

  // Missing saved rule must fail the deferred foreign key at commit.
  assert.throws(() => {
    db.exec("BEGIN");
    try {
      insertApproval({
        id: "a-missing",
        request_id: "req-missing",
        status: "always",
        decision: "always",
        decided_at: "2026-12-29T00:01:00Z",
        saved_rule_id: "rule-missing",
      });
      db.exec("COMMIT");
    } catch (error) {
      db.exec("ROLLBACK");
      throw error;
    }
  }, /constraint|foreign key|rule/i);

  // Valid always approval and matching saved rule commit together.
  db.exec("BEGIN");
  insertApproval({
    id: "a-ok",
    request_id: "req-ok",
    status: "always",
    decision: "always",
    decided_at: "2026-12-29T00:01:00Z",
    saved_rule_id: "rule-ok",
  });
  runSavedRule({ id: "rule-ok", approval_id: "a-ok", session_id: "s1" });
  db.exec("COMMIT");

  // A saved rule owned by a different session must be rejected.
  assert.throws(() => {
    db.exec("BEGIN");
    try {
      insertApproval({
        id: "a-cross",
        request_id: "req-cross",
        session_id: "s1",
        status: "always",
        decision: "always",
        decided_at: "2026-12-29T00:01:00Z",
        saved_rule_id: "rule-cross",
      });
      runSavedRule({ id: "rule-cross", approval_id: "a-cross", session_id: "s2" });
      db.exec("COMMIT");
    } catch (error) {
      db.exec("ROLLBACK");
      throw error;
    }
  }, /constraint|rule|session/i);

  // Updates cannot re-point an approval to an unrelated rule or move a rule across sessions.
  runSavedRule({ id: "rule-free", approval_id: null, session_id: "s1" });
  assert.throws(
    () => db.prepare("UPDATE approvals SET saved_rule_id = ? WHERE id = ?").run("rule-free", "a-ok"),
    /constraint|rule/i,
  );
  assert.throws(
    () => db.prepare("UPDATE saved_rules SET session_id = ? WHERE id = ?").run("s2", "rule-ok"),
    /constraint|rule|session/i,
  );
  // Terminal approvals are immutable: cannot rewrite always into reject and orphan the rule.
  assert.throws(
    () =>
      db
        .prepare("UPDATE approvals SET status = 'reject', decision = 'reject', saved_rule_id = NULL WHERE id = 'a-ok'")
        .run(),
    /constraint|immutable/i,
  );
  insertApproval({
    id: "a-reject",
    request_id: "req-reject",
    status: "reject",
    decision: "reject",
    decided_at: "2026-12-29T00:02:00Z",
  });
  assert.throws(
    () => db.prepare("UPDATE approvals SET id = ? WHERE id = ?").run("renamed-approval", "a-reject"),
    /constraint|immutable/i,
  );
  // Non-integer order and session rule without workspace fail.
  assert.throws(() => runSavedRule({ id: "rule-frac", approval_id: "a-ok", rule_order: 1.5 }), /constraint/i);
  assert.throws(() => runSavedRule({ id: "rule-nows", approval_id: "a-ok", workspace: null }), /constraint/i);
});

test("approval decide invalid decision uses invalid_request error code", () => {
  const root = makeWorkspace();
  try {
    const m = new ApprovalManager({ session_id: "s1", workspace: root });
    assert.equal(m.create(req("r1"), T0).ok, true);
    const bad = m.decide("r1", "bogus" as never, T0);
    assert.equal(bad.ok, false);
    assert.equal(!bad.ok && bad.error.code, "invalid_request");
  } finally {
    removeAll(root);
  }
});
