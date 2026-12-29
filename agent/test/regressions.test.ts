import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { ApprovalManager } from "../src/approvals.ts";
import { escapeGlob, evaluatePermission, type PermissionRule } from "../src/permissions.ts";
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
  const expectExplicitDeny = (out: ReturnType<typeof evaluatePermission>, ruleId: string, message?: string) => {
    assert.equal(out.decision, "deny", message);
    assert.equal(out.reason, "explicit_deny", message);
    assert.deepEqual(out.matched_rules, [ruleId], message);
  };
  const expectBaseAllow = (out: ReturnType<typeof evaluatePermission>, message?: string) => {
    assert.equal(out.decision, "allow", message);
    assert.equal(out.reason, "network_allowlisted", message);
    assert.deepEqual(out.matched_rules, ["allow"], message);
  };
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
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://api1.example.test/" }, wildcardRules), "deny-wild");
  expectBaseAllow(evaluatePermission({ action: "net.fetch", resource: "https://api.example.test/" }, wildcardRules));
  const idnWild: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-idn-wild", action: "net.fetch", resource: "net:bücher?.test", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://bücher1.test/" }, idnWild), "deny-idn-wild");
  expectBaseAllow(evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, idnWild));
  const starIdn: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-star-idn", action: "net.fetch", resource: "net:bücher*.test", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, starIdn), "deny-star-idn");
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://bücher1.test/" }, starIdn), "deny-star-idn");
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://bücher123.test/" }, starIdn), "deny-star-idn");
  expectBaseAllow(evaluatePermission({ action: "net.fetch", resource: "https://other.test/" }, starIdn));
  const greek: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-greek", action: "net.fetch", resource: "https://ΟΣ.123.test/", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://ΟΣ.123.test/" }, greek), "deny-greek");
  const ideographicDot: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-dot", action: "net.fetch", resource: "net:*.bücher。test", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://api.bücher。test/" }, ideographicDot), "deny-dot");
  const punyGlob: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-puny", action: "net.fetch", resource: "net:xn--bcher-kva*.test", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, punyGlob), "deny-puny");
  expectBaseAllow(evaluatePermission({ action: "net.fetch", resource: "https://bücher1.test/" }, punyGlob));
  const mixedGlob: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-mixed", action: "net.fetch", resource: "net:xn--bcher-kva*.bücher.test", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://bücher.bücher.test/" }, mixedGlob), "deny-mixed");
  const punyUpper: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-upper", action: "net.fetch", resource: "net:XN--BCHER-KVA*.test", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, punyUpper), "deny-upper");
  const mixedScoped1: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-scope1", action: "net.fetch", resource: "net:xn--bcher-kva*.x*.test", effect: "deny", order: 2 },
  ];
  expectBaseAllow(evaluatePermission({ action: "net.fetch", resource: "https://bücher.bücher.test/" }, mixedScoped1));
  const mixedScoped2: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-scope2", action: "net.fetch", resource: "net:xn--bcher-kva*.bücher*.test", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://bücher.bücher1.test/" }, mixedScoped2), "deny-scope2");
  const xGlob: PermissionRule[] = [
    { rule_id: "allow-x", action: "net.fetch", resource: "net:x*.test", effect: "allow", network_allowlisted: true, order: 2 },
  ];
  const xMiss = evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, xGlob);
  assert.equal(xMiss.decision, "deny");
  assert.equal(xMiss.reason, "network_default_deny");
  const xHit = evaluatePermission({ action: "net.fetch", resource: "https://x1.test/" }, xGlob);
  assert.equal(xHit.decision, "allow");
  assert.equal(xHit.reason, "network_allowlisted");
  assert.deepEqual(xHit.matched_rules, ["allow-x"]);
  const greekGlob: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-greek-glob", action: "net.fetch", resource: "net:ΟΣ*.test", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://οσ1.test/" }, greekGlob), "deny-greek-glob");
  expectBaseAllow(evaluatePermission({ action: "net.fetch", resource: "https://ος1.test/" }, greekGlob));
  const fullwidth: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-fw", action: "net.fetch", resource: "net:*.１２３.test", effect: "deny", order: 2 },
  ];
  for (const resource of ["https://api.１２３.test/", "https://api.123.test/"]) {
    expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource }, fullwidth), "deny-fw", resource);
  }
  for (const bad of ["net:", "net:example.test/path", "net:example.test?x=1", "net:example.test#frag", "net:user@example.test", "net:example.test:65536"]) {
    const out = evaluatePermission({ action: "net.fetch", resource: bad }, baseAllow);
    assert.equal(out.decision, "deny", bad);
    assert.equal(out.reason, "invalid_request", bad);
    assert.deepEqual(out.matched_rules, [], bad);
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
    const badRuleOut = evaluatePermission({ action: "net.fetch", resource: "https://example.test/" }, badRulePort);
    assert.equal(badRuleOut.decision, "deny", badResource);
    assert.equal(badRuleOut.reason, "invalid_rule", badResource);
    assert.deepEqual(badRuleOut.matched_rules, [], badResource);
  }
  expectExplicitDeny(
    evaluatePermission(
      { action: "net.fetch", resource: "https://example.test/" },
      [...baseAllow, { rule_id: "leading-zero", action: "net.fetch", resource: "net:example.test:000443", effect: "deny", order: 2 }],
    ),
    "leading-zero",
  );
  const exactShorthand: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-short", action: "net.fetch", resource: "https://127.1/", effect: "deny", order: 2 },
  ];
  const exactPercent: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-pct", action: "net.fetch", resource: "https://b%C3%BCcher.test/", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://127.1/" }, exactShorthand), "deny-short");
  expectExplicitDeny(evaluatePermission({ action: "net.fetch", resource: "https://b%C3%BCcher.test/" }, exactPercent), "deny-pct");
  const questionGlob: PermissionRule[] = [
    ...baseAllow,
    { rule_id: "deny-qglob", action: "net.fetch", resource: "net:api.xn--bcher-kv?", effect: "deny", order: 2 },
  ];
  expectExplicitDeny(
    evaluatePermission({ action: "net.fetch", resource: "https://api.xn--bcher-kva/" }, questionGlob),
    "deny-qglob",
    "net: patterns treat ? as single-char glob, not a URL query delimiter",
  );
  expectBaseAllow(
    evaluatePermission({ action: "net.fetch", resource: "https://example.test/" }, [
      ...baseAllow,
      { rule_id: "q-only", action: "net.fetch", resource: "net:example.test?flag", effect: "deny", order: 2 },
    ]),
  );
  const crossRules: PermissionRule[] = [
    { rule_id: "cross-cmd", action: "*", resource: "cmd:echo *", effect: "allow", order: 1 },
    { rule_id: "cross-fs", action: "*", resource: "workspace:*.txt", effect: "allow", order: 1 },
  ];
  const crossCmd = evaluatePermission({ action: "proc.exec", resource: "cmd:echo hi", sandbox_mode: "bwrap" }, crossRules);
  assert.equal(crossCmd.decision, "deny");
  assert.equal(crossCmd.reason, "invalid_rule");
  assert.deepEqual(crossCmd.matched_rules, []);
  const crossRoot = makeWorkspace();
  try {
    const crossFs = evaluatePermission({ action: "fs.read", resource: "notes.txt" }, crossRules, opts(crossRoot));
    assert.equal(crossFs.decision, "deny");
    assert.equal(crossFs.reason, "invalid_rule");
    assert.deepEqual(crossFs.matched_rules, []);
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

test("P1-01: exec saved rules escape explicit approved commands exactly like default literal saves", () => {
  const root = makeWorkspace();
  try {
    const ask: PermissionRule[] = [{ rule_id: "ask", action: "proc.exec", resource: "cmd:*", effect: "ask", order: 1 }];
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: ask });
    assert.equal(m.create(req("r1", { action: "proc.exec", resource: "cmd:echo *" }), T0).ok, true);
    const defaultPreview = m.previewAlwaysRule("r1", T0);
    const explicitPreview = m.previewAlwaysRule("r1", T0, { resource: "cmd:echo *" });
    assert.equal(defaultPreview?.resource, "cmd:echo \\*");
    assert.deepEqual(explicitPreview, defaultPreview);

    const decided = m.decide("r1", "always", T0, { rule: { resource: "cmd:echo *" } });
    assert.equal(decided.ok, true);
    assert.equal(decided.ok && decided.saved_rule?.resource, "cmd:echo \\*");

    const rules = [...ask, ...m.listRules()];
    const exact = evaluatePermission(
      { action: "proc.exec", resource: "cmd:echo *", sandbox_mode: "bwrap" },
      rules,
      opts(root, { session_id: "s1" }),
    );
    assert.equal(exact.decision, "allow");
    assert.equal(exact.reason, "explicit_allow");
    assert.deepEqual(exact.matched_rules, ["saved-r1"]);
    const different = evaluatePermission(
      { action: "proc.exec", resource: "cmd:echo hi", sandbox_mode: "bwrap" },
      rules,
      opts(root, { session_id: "s1" }),
    );
    assert.equal(different.decision, "ask");

    const replay = m.decide("r1", "always", T0, { rule: { resource: "cmd:echo *" } });
    assert.equal(replay.ok, true);
    assert.equal(replay.ok && replay.idempotent, true);

    assert.equal(m.create(req("r2", { action: "proc.exec", resource: "cmd:echo *" }), T0).ok, true);
    const changed = m.decide("r2", "always", T0, { rule: { resource: "cmd:echo other" } });
    assert.equal(changed.ok, false);
    assert.equal(!changed.ok && changed.status, 400);
  } finally {
    removeAll(root);
  }
});

test("P1-2: explicit same-resource always keeps literal escaping for fs and generic actions", () => {
  const root = makeWorkspace();
  try {
    fs.writeFileSync(path.join(root, "report?.md"), "q\n");
    fs.writeFileSync(path.join(root, "report5.md"), "5\n");
    fs.writeFileSync(path.join(root, "*"), "star\n");
    fs.writeFileSync(path.join(root, "other"), "o\n");
    const cases = [
      { action: "fs.read", resource: "report?.md", sibling: "report5.md" },
      { action: "fs.write", resource: "*", sibling: "other" },
      { action: "memory.write", resource: "report?.md", sibling: "report5.md" },
      { action: "agent.spawn", resource: "*", sibling: "other" },
    ];
    for (const [index, entry] of cases.entries()) {
      const defaultReq = `default-${index}`;
      const explicitReq = `explicit-${index}`;
      const mDefault = new ApprovalManager({ session_id: "s1", workspace: root });
      assert.equal(mDefault.create(req(defaultReq, { action: entry.action, resource: entry.resource }), T0).ok, true);
      const defaultRecord = mDefault.get(defaultReq, T0);
      assert.ok(defaultRecord);
      const literal = escapeGlob(defaultRecord!.resource);
      const defaultPreview = mDefault.previewAlwaysRule(defaultReq, T0);
      assert.equal(defaultPreview?.resource, literal, entry.action);
      const defaultSaved = mDefault.decide(defaultReq, "always", T0);
      assert.equal(defaultSaved.ok, true, entry.action);
      assert.equal(defaultSaved.ok && defaultSaved.saved_rule?.resource, literal, entry.action);
      const defaultReplay = mDefault.decide(defaultReq, "always", T0);
      assert.equal(defaultReplay.ok && defaultReplay.idempotent, true, entry.action);

      const mExplicit = new ApprovalManager({ session_id: "s1", workspace: root });
      assert.equal(mExplicit.create(req(explicitReq, { action: entry.action, resource: entry.resource }), T0).ok, true);
      const explicitRecord = mExplicit.get(explicitReq, T0);
      assert.ok(explicitRecord);
      assert.equal(explicitRecord!.resource, defaultRecord!.resource);
      const explicitSamePreview = mExplicit.previewAlwaysRule(explicitReq, T0, { resource: explicitRecord!.resource });
      assert.equal(explicitSamePreview?.resource, literal, entry.action);
      assert.deepEqual(
        { ...explicitSamePreview, rule_id: null },
        { ...defaultPreview, rule_id: null },
        entry.action,
      );
      const explicitSaved = mExplicit.decide(explicitReq, "always", T0, { rule: { resource: explicitRecord!.resource } });
      assert.equal(explicitSaved.ok, true, entry.action);
      assert.equal(explicitSaved.ok && explicitSaved.saved_rule?.resource, literal, entry.action);
      const explicitReplay = mExplicit.decide(explicitReq, "always", T0, { rule: { resource: explicitRecord!.resource } });
      assert.equal(explicitReplay.ok, true, entry.action);
      assert.equal(explicitReplay.ok && explicitReplay.idempotent, true, entry.action);
      assert.equal(explicitReplay.ok && explicitReplay.saved_rule?.resource, literal, entry.action);

      for (const saved of [defaultSaved, explicitSaved]) {
        assert.equal(saved.ok, true, entry.action);
        if (!saved.ok || !saved.saved_rule) continue;
        const rules = [saved.saved_rule];
        const exact = evaluatePermission({ action: entry.action, resource: entry.resource }, rules, opts(root, { session_id: "s1" }));
        assert.equal(exact.decision, "allow", `${entry.action} exact`);
        assert.deepEqual(exact.matched_rules, [saved.saved_rule.rule_id], `${entry.action} exact`);
        const sibling = evaluatePermission({ action: entry.action, resource: entry.sibling }, rules, opts(root, { session_id: "s1" }));
        assert.equal(sibling.decision, "ask", `${entry.action} sibling ${entry.sibling}`);
      }
    }
  } finally {
    removeAll(root);
  }
});

test("P1-02: network/MCP saved rule TTL is capped by source allowlist coverage", () => {
  const root = makeWorkspace();
  const sourceExpiry = "2026-12-29T02:00:00.000Z";
  try {
    const netAllow: PermissionRule = {
      rule_id: "net-allow",
      action: "net.fetch",
      resource: "net:example.test",
      effect: "allow",
      network_allowlisted: true,
      order: 1,
      expires_at: sourceExpiry,
    };
    const netAsk: PermissionRule = {
      rule_id: "net-ask",
      action: "net.fetch",
      resource: "net:example.test",
      effect: "ask",
      order: 1,
    };
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [netAllow, netAsk] });
    assert.equal(m.create(req("r1", { action: "net.fetch", resource: "https://example.test/x" }), T0).ok, true);
    // Source expires before the approval request TTL: default save is truncated.
    assert.equal(m.previewAlwaysRule("r1", T0)?.expires_at, sourceExpiry);
    // Explicit TTL longer than the source coverage is rejected in preview and decide.
    assert.equal(m.previewAlwaysRule("r1", T0, { expires_at: "2026-12-29T03:00:00.000Z" }), null);
    const tooLong = m.decide("r1", "always", T0, { rule: { expires_at: "2026-12-29T03:00:00.000Z" } });
    assert.equal(tooLong.ok, false);
    assert.equal(!tooLong.ok && tooLong.status, 400);
    // Explicit TTL inside both the 24h window and source coverage is accepted.
    const preview = m.previewAlwaysRule("r1", T0, { expires_at: "2026-12-29T01:00:00.000Z" });
    assert.equal(preview?.expires_at, "2026-12-29T01:00:00.000Z");
    const decided = m.decide("r1", "always", T0, { rule: { expires_at: "2026-12-29T01:00:00.000Z" } });
    assert.equal(decided.ok, true);
    assert.equal(decided.ok && decided.saved_rule?.expires_at, "2026-12-29T01:00:00.000Z");

    assert.equal(m.create(req("r2", { action: "net.fetch", resource: "https://example.test/x" }), T0).ok, true);
    const defaultPreview = m.previewAlwaysRule("r2", T0);
    assert.equal(defaultPreview?.expires_at, sourceExpiry);
    const defaultSave = m.decide("r2", "always", T0);
    assert.equal(defaultSave.ok, true);
    assert.equal(defaultSave.ok && defaultSave.saved_rule?.expires_at, sourceExpiry);
    const replay = m.decide("r2", "always", T1);
    assert.equal(replay.ok, true);
    assert.equal(replay.ok && replay.idempotent, true);

    const savedRules = m.listRules();
    const live = evaluatePermission(
      { action: "net.fetch", resource: "https://example.test/x" },
      [...m.listRules(), netAllow],
      opts(root, { session_id: "s1", now: "2026-12-29T02:30:00.000Z" }),
    );
    assert.equal(live.decision, "deny");
    assert.equal(live.reason, "network_default_deny");
    const savedR2 = savedRules.filter((rule) => rule.rule_id === "saved-r2");
    assert.equal(savedR2.length, 1);
    const before = evaluatePermission(
      { action: "net.fetch", resource: "https://example.test/x" },
      savedR2,
      opts(root, { session_id: "s1", now: "2026-12-29T01:30:00.000Z" }),
    );
    assert.equal(before.decision, "allow");
    assert.equal(before.reason, "network_allowlisted");
    assert.deepEqual(before.matched_rules, ["saved-r2"]);
    const afterExpiry = evaluatePermission(
      { action: "net.fetch", resource: "https://example.test/x" },
      savedR2,
      opts(root, { session_id: "s1", now: "2026-12-29T02:30:00.000Z" }),
    );
    assert.equal(afterExpiry.decision, "deny");
    assert.equal(afterExpiry.reason, "network_default_deny");
    assert.deepEqual(afterExpiry.matched_rules, []);

    // No source expiry: the saved rule uses the approval request TTL (default 24h).
    const noExpiryAllow: PermissionRule = { ...netAllow, expires_at: undefined };
    const mNoExpiry = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [noExpiryAllow, netAsk] });
    assert.equal(mNoExpiry.create(req("r3", { action: "net.fetch", resource: "https://example.test/x" }), T0).ok, true);
    assert.equal(mNoExpiry.previewAlwaysRule("r3", T0)?.expires_at, T24);
    const noExpiryDecided = mNoExpiry.decide("r3", "always", T0);
    assert.equal(noExpiryDecided.ok, true);
    assert.equal(noExpiryDecided.ok && noExpiryDecided.saved_rule?.expires_at, T24);

    const mcpAllow: PermissionRule = {
      rule_id: "mcp-allow",
      action: "mcp.call",
      resource: "mcp:local/search",
      effect: "allow",
      network_allowlisted: true,
      order: 1,
      expires_at: sourceExpiry,
    };
    const mcpAsk: PermissionRule = { rule_id: "mcp-ask", action: "mcp.call", resource: "mcp:local/search", effect: "ask", order: 1 };
    const mMcp = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [mcpAllow, mcpAsk] });
    assert.equal(mMcp.create(req("r4", { action: "mcp.call", resource: "mcp:local/search" }), T0).ok, true);
    assert.equal(mMcp.previewAlwaysRule("r4", T0)?.expires_at, sourceExpiry);
    assert.equal(mMcp.decide("r4", "always", T0, { rule: { expires_at: "2026-12-29T03:00:00.000Z" } }).ok, false);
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

test("P0-R4: approvals honor explicit deny at create and reachable policy deny at decide", () => {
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

    // Within one manager instance base rules are immutable, so a pending request cannot
    // become explicitly denied later. Exercise the reachable decide-stage deny instead:
    // an expiring ask rule on a restricted action leaves default network deny at decide.
    const expiringAsk: PermissionRule = {
      rule_id: "net-ask-expiring",
      action: "net.fetch",
      resource: "net:example.test",
      effect: "ask",
      order: 1,
      expires_at: T1,
    };
    const m2 = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [expiringAsk] });
    const pending = m2.create(req("r2", { action: "net.fetch", resource: "https://example.test/x" }), T0);
    assert.equal(pending.ok, true);
    const blocked = m2.decide("r2", "always", T1);
    assert.equal(blocked.ok, false);
    assert.equal(!blocked.ok && blocked.status, 409);
    assert.equal(!blocked.ok && blocked.error.code, "permission_denied");
    const after = m2.get("r2", T1);
    assert.equal(after?.status, "pending");
    assert.equal(after?.decision, null);
    assert.equal(after?.saved_rule_id, null);
    assert.equal(m2.listRules().length, 0);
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

test("P1-R4: time semantics for state changes, idempotent replay and queries; each entry times out", () => {
  const root = makeWorkspace();
  const beforeCreated = "2026-12-28T23:59:59.000Z";
  try {
    const m = new ApprovalManager({ session_id: "s1", workspace: root });
    assert.equal(m.create(req("r1"), T0).ok, true);
    const reverseReplay = m.create(req("r1"), beforeCreated);
    assert.equal(reverseReplay.ok, false);
    assert.equal(!reverseReplay.ok && reverseReplay.status, 400);
    assert.equal(!reverseReplay.ok && reverseReplay.error.code, "invalid_now");
    assert.equal(m.get("r1", beforeCreated), null);
    assert.equal(m.previewAlwaysRule("r1", beforeCreated), null);
    assert.equal(m.get("r1", T0)?.status, "pending");
    const replay = m.create(req("r1"), T24);
    assert.equal(replay.ok, true);
    assert.equal(replay.ok && replay.record.status, "timeout");
    assert.equal(m.get("r1", T0)?.status, "timeout");
    assert.equal(m.decide("r1", "once", T0).ok, false);

    assert.equal(m.create(req("r2"), T0).ok, true);
    for (const [name, result] of [
      ["cancel", m.cancel("r2", beforeCreated)],
      ["expire", m.expire("r2", beforeCreated)],
      ["decide", m.decide("r2", "once", beforeCreated)],
    ] as const) {
      assert.equal(result.ok, false, name);
      assert.equal(!result.ok && result.status, 400, name);
      assert.equal(!result.ok && result.error.code, "invalid_now", name);
    }

    assert.equal(m.create(req("r3"), T0).ok, true);
    assert.equal(m.decide("r3", "once", T0).ok, true);
    const terminalReplay = m.decide("r3", "once", beforeCreated);
    assert.equal(terminalReplay.ok, false);
    assert.equal(!terminalReplay.ok && terminalReplay.error.code, "invalid_now");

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
    db.prepare(
      "INSERT INTO events(id, session_id, turn_id, seq, type, payload_json, created_at, redacted) VALUES (?,?,?,?,?,?,?,?)",
    ).run(id, session, "turn-synthetic", seq, "turn.cancelled", "{}", "2026-12-29T00:00:00Z", 1);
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

test("P2-R3: relative fs: rules are invalid and cannot bypass deny", () => {
  const root = makeWorkspace();
  try {
    fs.mkdirSync(path.join(root, ".env"));
    const allowAll: PermissionRule = { rule_id: "allow-all", action: "fs.*", resource: "workspace:**", effect: "allow", order: 1 };
    for (const badResource of ["fs:.env", "fs:./.env"]) {
      const rules: PermissionRule[] = [
        allowAll,
        { rule_id: "deny-rel-fs", action: "fs.read", resource: badResource, effect: "deny", order: 1 },
      ];
      const out = evaluatePermission({ action: "fs.read", resource: ".env" }, rules, opts(root));
      assert.equal(out.decision, "deny", badResource);
      assert.equal(out.reason, "invalid_rule", badResource);
      assert.deepEqual(out.matched_rules, [], badResource);
    }
    const absoluteRules: PermissionRule[] = [
      allowAll,
      {
        rule_id: "deny-abs-fs",
        action: "fs.read",
        resource: `fs:${path.join(root, ".env")}`,
        effect: "deny",
        order: 1,
      },
    ];
    const denied = evaluatePermission({ action: "fs.read", resource: ".env" }, absoluteRules, opts(root));
    assert.equal(denied.decision, "deny");
    assert.equal(denied.reason, "explicit_deny");
    assert.deepEqual(denied.matched_rules, ["deny-abs-fs"]);
    const workspaceAbsolute = evaluatePermission(
      { action: "fs.read", resource: ".env" },
      [allowAll, { rule_id: "deny-ws-abs", action: "fs.read", resource: "workspace:/abs", effect: "deny", order: 1 }],
      opts(root),
    );
    assert.equal(workspaceAbsolute.decision, "deny");
    assert.equal(workspaceAbsolute.reason, "invalid_rule");
  } finally {
    removeAll(root);
  }
});

test("P2-R4: U+2028 and U+2029 file resources and rules fail closed", () => {
  const root = makeWorkspace();
  try {
    fs.mkdirSync(path.join(root, "private"));
    const rules: PermissionRule[] = [
      { rule_id: "allow-any", action: "fs.read", resource: "*", effect: "allow", order: 1 },
      { rule_id: "deny-private", action: "fs.read", resource: "workspace:private/*", effect: "deny", order: 2 },
    ];
    for (const separator of ["\u2028", "\u2029"]) {
      for (const resource of [`private/a${separator}b`, `workspace:private/a${separator}b`]) {
        const out = evaluatePermission({ action: "fs.read", resource }, rules, opts(root));
        assert.equal(out.decision, "deny", JSON.stringify({ separator, resource }));
        assert.equal(out.reason, "invalid_request", JSON.stringify({ separator, resource }));
        assert.deepEqual(out.matched_rules, [], JSON.stringify({ separator, resource }));
      }
      const badRules: PermissionRule[] = [
        rules[0],
        { rule_id: "deny-sep", action: "fs.read", resource: `workspace:private/a${separator}b`, effect: "deny", order: 2 },
      ];
      const out = evaluatePermission({ action: "fs.read", resource: "workspace:private/clean.txt" }, badRules, opts(root));
      assert.equal(out.decision, "deny", JSON.stringify(separator));
      assert.equal(out.reason, "invalid_rule", JSON.stringify(separator));
    }
  } finally {
    removeAll(root);
  }
});

test("P2-R5: percent-encoded host rules normalize; invalid encodings and multi-level wildcards are explicit", () => {
  const baseAllow: PermissionRule = {
    rule_id: "allow-net",
    action: "net.fetch",
    resource: "net:*",
    effect: "allow",
    network_allowlisted: true,
    order: 1,
  };
  const percentRules: PermissionRule[] = [
    baseAllow,
    { rule_id: "deny-pct", action: "net.fetch", resource: "net:blo%63ked.*", effect: "deny", order: 2 },
  ];
  for (const resource of ["net:blocked.test", "https://blocked.test/x", "net:blocked.a.test"]) {
    const out = evaluatePermission({ action: "net.fetch", resource }, percentRules);
    assert.equal(out.decision, "deny", resource);
    assert.equal(out.reason, "explicit_deny", resource);
    assert.deepEqual(out.matched_rules, ["deny-pct"], resource);
  }
  const idnGlob: PermissionRule[] = [
    baseAllow,
    { rule_id: "deny-idn-pct", action: "net.fetch", resource: "net:b%C3%BCcher.*", effect: "deny", order: 2 },
  ];
  const idnOut = evaluatePermission({ action: "net.fetch", resource: "https://bücher.test/" }, idnGlob);
  assert.equal(idnOut.decision, "deny");
  assert.equal(idnOut.reason, "explicit_deny");
  assert.deepEqual(idnOut.matched_rules, ["deny-idn-pct"]);
  const invalidRules: Array<[string, string]> = [
    ["net:blo%zzked.test", "net:blocked.test"],
    ["net:blo%6.test", "net:blocked.test"],
    ["net:blo%2Aked.test", "net:blocked.test"],
    ["https://blo%zzked.test/", "https://blocked.test/"],
  ];
  for (const [ruleResource, requestResource] of invalidRules) {
    const out = evaluatePermission({ action: "net.fetch", resource: requestResource }, [
      baseAllow,
      { rule_id: "bad-pct", action: "net.fetch", resource: ruleResource, effect: "deny", order: 2 },
    ]);
    assert.equal(out.decision, "deny", ruleResource);
    assert.equal(out.reason, "invalid_rule", ruleResource);
    assert.deepEqual(out.matched_rules, [], ruleResource);
  }
  const invalidRequest = evaluatePermission(
    { action: "net.fetch", resource: "net:blocked%zz.test" },
    [baseAllow],
  );
  assert.equal(invalidRequest.decision, "deny");
  assert.equal(invalidRequest.reason, "invalid_request");
  assert.deepEqual(invalidRequest.matched_rules, []);
  const multiRules: PermissionRule[] = [
    baseAllow,
    { rule_id: "deny-star-test", action: "net.fetch", resource: "net:*.test", effect: "deny", order: 2 },
  ];
  for (const resource of ["net:a.test", "net:bad.a.test", "https://bad.a.test/x"]) {
    const out = evaluatePermission({ action: "net.fetch", resource }, multiRules);
    assert.equal(out.decision, "deny", resource);
    assert.equal(out.reason, "explicit_deny", resource);
    assert.deepEqual(out.matched_rules, ["deny-star-test"], resource);
  }
  const unrelated = evaluatePermission({ action: "net.fetch", resource: "net:bad.example" }, multiRules);
  assert.equal(unrelated.decision, "allow");
  assert.equal(unrelated.reason, "network_allowlisted");
});

test("P2-R6: PermissionRequest.args is rejected instead of silently ignored", () => {
  const root = makeWorkspace();
  try {
    const execRules: PermissionRule[] = [{ rule_id: "allow-exec", action: "proc.exec", resource: "cmd:*", effect: "allow", order: 1 }];
    const withArgs = evaluatePermission(
      { action: "proc.exec", resource: "cmd:git status", args: "; echo synthetic", sandbox_mode: "bwrap" },
      execRules,
      opts(root),
    );
    assert.equal(withArgs.decision, "deny");
    assert.equal(withArgs.reason, "invalid_request");
    assert.deepEqual(withArgs.matched_rules, []);
    const fsRules: PermissionRule[] = [{ rule_id: "allow-read", action: "fs.read", resource: "notes.md", effect: "allow", order: 1 }];
    const fsArgs = evaluatePermission({ action: "fs.read", resource: "notes.md", args: {} }, fsRules, opts(root));
    assert.equal(fsArgs.decision, "deny");
    assert.equal(fsArgs.reason, "invalid_request");
    assert.equal(evaluatePermission({ action: "proc.exec", resource: "cmd:git status", sandbox_mode: "bwrap" }, execRules, opts(root)).decision, "allow");
  } finally {
    removeAll(root);
  }
});

test("P2-R7: rules must be family-compatible with every matched action", () => {
  const root = makeWorkspace();
  try {
    const invalidCases: Array<[string, PermissionRule]> = [
      ["proc.exec", { rule_id: "r", action: "*", resource: "cmd:*", effect: "allow" }],
      ["fs.read", { rule_id: "r", action: "*", resource: "workspace:*", effect: "allow" }],
      ["net.fetch", { rule_id: "r", action: "*", resource: "net:*", effect: "deny" }],
      ["proc.exec", { rule_id: "r", action: "fs.*", resource: "cmd:*", effect: "allow" }],
      ["fs.read", { rule_id: "r", action: "proc.exec", resource: "workspace:*", effect: "allow" }],
    ];
    for (const [action, rule] of invalidCases) {
      const resource = action === "proc.exec" ? "cmd:echo hi" : action === "net.fetch" ? "net:blocked.test" : "notes.md";
      const request: Record<string, unknown> = { action, resource };
      if (action === "proc.exec") request.sandbox_mode = "bwrap";
      const out = evaluatePermission(request, [rule], opts(root));
      assert.equal(out.decision, "deny", `${action} ${JSON.stringify(rule)}`);
      assert.equal(out.reason, "invalid_rule", `${action} ${JSON.stringify(rule)}`);
      assert.deepEqual(out.matched_rules, [], `${action} ${JSON.stringify(rule)}`);
    }
    assert.equal(
      evaluatePermission(
        { action: "fs.read", resource: "notes.md" },
        [{ rule_id: "fs", action: "fs.*", resource: "workspace:*", effect: "allow" }],
        opts(root),
      ).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission(
        { action: "proc.exec", resource: "cmd:echo hi", sandbox_mode: "bwrap" },
        [{ rule_id: "cmd", action: "proc.exec", resource: "cmd:*", effect: "allow" }],
        opts(root),
      ).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission(
        { action: "net.fetch", resource: "net:blocked.test" },
        [{ rule_id: "net", action: "net.fetch", resource: "net:*", effect: "allow", network_allowlisted: true }],
      ).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission(
        { action: "mcp.call", resource: "mcp:local/search" },
        [{ rule_id: "mcp", action: "mcp.call", resource: "mcp:*", effect: "allow", network_allowlisted: true }],
      ).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission(
        { action: "fs.read", resource: "notes.md" },
        [{ rule_id: "all", action: "*", resource: "*", effect: "allow" }],
        opts(root),
      ).decision,
      "allow",
    );
  } finally {
    removeAll(root);
  }
});

test("P2-7: workspace root glob metacharacters are escaped and exec backslashes stay literal", () => {
  const root = fs.mkdtempSync(path.join("/tmp", "molt-root?-"));
  try {
    fs.writeFileSync(path.join(root, "notes.md"), "ok\n");
    fs.writeFileSync(path.join(root, "notesX.md"), "x\n");
    const literalRules: PermissionRule[] = [
      { rule_id: "literal", action: "fs.read", resource: "workspace:notes.md", effect: "allow", order: 2 },
    ];
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, literalRules, opts(root)).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notesX.md" }, literalRules, opts(root)).decision,
      "ask",
    );
    const globRules: PermissionRule[] = [
      { rule_id: "glob", action: "fs.read", resource: "workspace:*.md", effect: "allow", order: 2 },
    ];
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notes.md" }, globRules, opts(root)).decision,
      "allow",
    );
    assert.equal(
      evaluatePermission({ action: "fs.read", resource: "notesX.md" }, globRules, opts(root)).decision,
      "allow",
    );

    const ask: PermissionRule[] = [{ rule_id: "ask", action: "proc.exec", resource: "cmd:*", effect: "ask", order: 1 }];
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: ask });
    assert.equal(m.create(req("r1", { action: "proc.exec", resource: "cmd:echo C:\\tmp\\*" }), T0).ok, true);
    const record = m.get("r1", T0);
    assert.ok(record);
    const defaultPreview = m.previewAlwaysRule("r1", T0);
    const explicitPreview = m.previewAlwaysRule("r1", T0, { resource: record!.resource });
    assert.deepEqual(explicitPreview, defaultPreview);
    const decided = m.decide("r1", "always", T0, { rule: { resource: record!.resource } });
    assert.equal(decided.ok, true);
    if (!decided.ok || !decided.saved_rule) return;
    const exact = evaluatePermission(
      { action: "proc.exec", resource: "cmd:echo C:\\tmp\\*", sandbox_mode: "bwrap" },
      [...ask, decided.saved_rule],
      opts(root, { session_id: "s1" }),
    );
    assert.equal(exact.decision, "allow");
    assert.deepEqual(exact.matched_rules, ["saved-r1"]);
    const other = evaluatePermission(
      { action: "proc.exec", resource: "cmd:echo C:\\tmp\\other", sandbox_mode: "bwrap" },
      [...ask, decided.saved_rule],
      opts(root, { session_id: "s1" }),
    );
    assert.equal(other.decision, "ask");
  } finally {
    removeAll(root);
  }
});

test("P2-R8: approval previews and returned rules do not leak userinfo, auth credentials or secret resources", () => {
  const root = makeWorkspace();
  try {
    const netAsk: PermissionRule = { rule_id: "ask-net", action: "net.fetch", resource: "net:*", effect: "ask", order: 1 };
    const m = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [netAsk] });
    const payload = {
      url: "https://synthetic:dummy@example.test/path?ok=1",
      line: "Authorization: Basic ZHVtbXk=",
      note: "Bearer synthetic-token",
    };
    const created = m.create(req("r1", { action: "net.fetch", resource: "https://example.test/x", payload }), T0);
    assert.equal(created.ok, true);
    if (!created.ok) return;
    const previewText = JSON.stringify(created.record);
    for (const secret of ["synthetic", "dummy", "ZHVtbXk=", "Basic ZHVtbXk", "synthetic-token"]) {
      assert.ok(!previewText.includes(secret), `${secret} leaked in ${previewText}`);
    }
    assert.equal(created.record.payload_preview.url, "https://[REDACTED]@example.test/path?ok=1");
    assert.equal(created.record.payload_preview.line, "Authorization=[REDACTED]");
    assert.ok(JSON.stringify(created.record.payload_preview.note).includes("[REDACTED]"));

    const secret = "synthetic-secret-value";
    const secretResource = `token=${secret}.md`;
    const secretCreated = m.create(req("r2", { resource: secretResource }), T0);
    assert.equal(secretCreated.ok, true);
    if (!secretCreated.ok) return;
    const recordText = JSON.stringify(secretCreated.record);
    assert.ok(!recordText.includes(secret), `secret resource leaked in ${recordText}`);
    assert.equal(secretCreated.record.resource, `fs:${path.join(root, "token=[REDACTED]")}`);
    assert.equal(m.previewAlwaysRule("r2", T0), null);
    const decidedSecret = m.decide("r2", "always", T0);
    assert.equal(decidedSecret.ok, false);
    assert.ok(!JSON.stringify(decidedSecret).includes(secret));

    // Explicit sensitive rule IDs are rejected instead of leaking into previews/rules.
    const mRule = new ApprovalManager({ session_id: "s1", workspace: root });
    assert.equal(mRule.create(req("r-rule", { payload: {} }), T0).ok, true);
    assert.equal(mRule.previewAlwaysRule("r-rule", T0, { rule_id: "token=synthetic-rule" }), null);
    const secretRuleId = mRule.decide("r-rule", "always", T0, { rule: { rule_id: "token=synthetic-rule" } });
    assert.equal(secretRuleId.ok, false);
    assert.ok(!JSON.stringify(secretRuleId).includes("synthetic-rule"));

    const execAsk: PermissionRule = { rule_id: "ask-exec", action: "proc.exec", resource: "cmd:*", effect: "ask", order: 1 };
    const mExec = new ApprovalManager({ session_id: "s1", workspace: root, existing_rules: [execAsk] });
    const execResource = "cmd:curl https://synthetic:dummy@example.test -H 'Authorization: Basic ZHVtbXk='";
    const execCreated = mExec.create(req("r3", { action: "proc.exec", resource: execResource }), T0);
    assert.equal(execCreated.ok, true);
    if (!execCreated.ok) return;
    const execText = JSON.stringify(execCreated.record);
    for (const leaked of ["synthetic", "dummy", "ZHVtbXk="]) {
      assert.ok(!execText.includes(leaked), `${leaked} leaked in ${execText}`);
    }
    assert.equal(mExec.previewAlwaysRule("r3", T0), null);
    const execDecision = mExec.decide("r3", "always", T0);
    assert.equal(execDecision.ok, false);
    assert.ok(!JSON.stringify(execDecision).includes("ZHVtbXk="));
  } finally {
    removeAll(root);
  }
});

test("P2-R9: SQLite freezes approval-linked rules and tightens approval time windows", () => {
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
  const approvalCols = "id,request_id,tool_call_id,action,resource,session_id,status,decision,payload_fingerprint,payload_preview_json,created_at,expires_at,decided_at,saved_rule_id,allowed_tool_call_id";
  const insertApproval = (values: Record<string, unknown>): void => {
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
  const insertRule = (values: Record<string, unknown>): void => {
    const row: Record<string, unknown> = {
      id: "rule-1",
      approval_id: null,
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

  db.exec("BEGIN");
  insertApproval({
    id: "a-ok",
    request_id: "req-ok",
    status: "always",
    decision: "always",
    decided_at: "2026-12-29T00:01:00Z",
    saved_rule_id: "rule-ok",
  });
  insertRule({ id: "rule-ok", approval_id: "a-ok", session_id: "s1" });
  db.exec("COMMIT");

  assert.throws(
    () => db.prepare("UPDATE saved_rules SET workspace = ? WHERE id = ?").run("/tmp/other", "rule-ok"),
    /constraint|immutable|workspace/i,
  );
  assert.throws(
    () =>
      db
        .prepare(
          "UPDATE saved_rules SET scope = 'global', action = 'net.fetch', resource = 'net:*', expires_at = NULL, workspace = NULL WHERE id = ?",
        )
        .run("rule-ok"),
    /constraint|immutable|workspace/i,
  );
  assert.throws(
    () => db.prepare("UPDATE saved_rules SET action = 'net.fetch', resource = 'net:*' WHERE id = ?").run("rule-ok"),
    /constraint|immutable/i,
  );
  assert.throws(
    () => db.prepare("UPDATE saved_rules SET approval_id = NULL WHERE id = ?").run("rule-ok"),
    /constraint|immutable/i,
  );

  insertRule({ id: "rule-session", approval_id: null, session_id: "s1" });
  assert.throws(
    () => db.prepare("UPDATE saved_rules SET workspace = ? WHERE id = ?").run("/tmp/other", "rule-session"),
    /constraint|immutable|workspace/i,
  );
  assert.throws(
    () =>
      db
        .prepare("UPDATE saved_rules SET scope = 'global', session_id = NULL, workspace = NULL WHERE id = ?")
        .run("rule-session"),
    /constraint|immutable|workspace|session/i,
  );

  // Time-window negatives: all non-time fields are valid independent fixtures.
  const assertApprovalFailure = (
    name: string,
    overrides: Record<string, unknown>,
    expected: RegExp,
  ): void => {
    assert.throws(
      () => insertApproval({ id: `bad-${name}`, request_id: `bad-req-${name}`, ...overrides }),
      expected,
      name,
    );
  };
  assertApprovalFailure(
    "once-before-created",
    { status: "once", decision: "once", decided_at: "2026-12-28T23:59:59Z", allowed_tool_call_id: "call-1" },
    /approvals_state_consistency/,
  );
  assertApprovalFailure(
    "once-at-expiry",
    { status: "once", decision: "once", decided_at: "2026-12-30T00:00:00Z", allowed_tool_call_id: "call-1" },
    /approvals_state_consistency/,
  );
  assertApprovalFailure(
    "reject-at-expiry",
    { status: "reject", decision: "reject", decided_at: "2026-12-30T00:00:00Z" },
    /approvals_state_consistency/,
  );
  assertApprovalFailure(
    "reject-before-created",
    { status: "reject", decision: "reject", decided_at: "2026-12-28T23:00:00Z" },
    /approvals_state_consistency/,
  );
  assertApprovalFailure(
    "timeout-before-expiry",
    { status: "timeout", decision: "timeout", decided_at: "2026-12-29T23:59:59Z" },
    /approvals_state_consistency/,
  );
  assertApprovalFailure(
    "created-equals-expires",
    { created_at: "2026-12-29T00:00:00Z", expires_at: "2026-12-29T00:00:00Z" },
    /approvals_window/,
  );
  assertApprovalFailure(
    "created-after-expires",
    { created_at: "2026-12-29T00:02:00Z", expires_at: "2026-12-29T00:01:00Z" },
    /approvals_window/,
  );

  // Bidirectional link negatives: rule and approval fields are otherwise valid.
  assertApprovalFailure(
    "approval-links-unowned-rule",
    {
      status: "always",
      decision: "always",
      decided_at: "2026-12-29T00:01:00Z",
      saved_rule_id: "rule-session",
    },
    /approval must match owning saved rule and session/,
  );
  // rule-session is a valid session rule; link the rule side to an approval that does not own it.
  insertApproval({ id: "a-unlinked", request_id: "req-unlinked", status: "pending" });
  assert.throws(
    () => insertRule({ id: "rule-link-bad", approval_id: "a-unlinked", session_id: "s1" }),
    /saved rule must match owning approval and session/,
  );
  insertApproval({
    id: "a-timeout",
    request_id: "req-timeout",
    status: "timeout",
    decision: "timeout",
    decided_at: "2026-12-30T00:00:00Z",
  });
  db.close();
});
