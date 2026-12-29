import fs from "node:fs";
import path from "node:path";

export type Effect = "allow" | "deny" | "ask";
export type ApprovalDecision = "once" | "always" | "reject" | "timeout" | "cancelled";

export interface PermissionRequest {
  action?: unknown;
  resource?: unknown;
  effect?: unknown;
  workspace?: unknown;
  args?: unknown;
}

export interface PermissionRule {
  rule_id: string;
  action: string;
  resource: string;
  effect: Effect;
  scope?: "session" | "project" | "user";
  expires_at?: string;
  priority?: number;
  network_allowlisted?: boolean;
}

export interface EvaluateOptions {
  workspace?: string;
  now?: string;
}

export interface PermissionDecision {
  decision: Effect;
  reason: string;
  matched_rules: string[];
}

const EFFECTS = new Set<Effect>(["allow", "deny", "ask"]);
const SCOPES = new Set(["session", "project", "user"]);
const CONTROL_RE = /[\u0000-\u001f\u007f]/;
const URL_RE = /^(?:https?|mcp):\/\//i;
const NET_RE = /^net:/i;

function isNonEmptyString(value: unknown): value is string {
  return typeof value === "string" && value.length > 0;
}

function utf8RoundTrips(value: string): boolean {
  return Buffer.from(value, "utf8").toString("utf8") === value;
}

function isNetworkResource(resource: string): boolean {
  return URL_RE.test(resource) || NET_RE.test(resource);
}

function validateRule(rule: unknown): string | null {
  if (rule === null || typeof rule !== "object" || Array.isArray(rule)) {
    return "invalid_rule";
  }
  const r = rule as Record<string, unknown>;
  if (!isNonEmptyString(r.rule_id) || !isNonEmptyString(r.action) || !isNonEmptyString(r.resource)) {
    return "invalid_rule";
  }
  if (typeof r.effect !== "string" || !EFFECTS.has(r.effect as Effect)) {
    return "invalid_rule";
  }
  if (r.scope !== undefined && (typeof r.scope !== "string" || !SCOPES.has(r.scope))) {
    return "invalid_rule";
  }
  if (r.expires_at !== undefined) {
    if (typeof r.expires_at !== "string") return "invalid_rule";
    if (Number.isNaN(Date.parse(r.expires_at))) return "invalid_rule";
  }
  if (r.priority !== undefined && (typeof r.priority !== "number" || !Number.isFinite(r.priority))) {
    return "invalid_rule";
  }
  if (r.network_allowlisted !== undefined && typeof r.network_allowlisted !== "boolean") {
    return "invalid_rule";
  }
  return null;
}

function patternMatches(pattern: string, value: string): boolean {
  if (pattern === "*") return true;
  if (pattern.endsWith("*")) return value.startsWith(pattern.slice(0, -1));
  return pattern === value;
}

interface PathCheck {
  ok: boolean;
  reason?: string;
}

function checkWorkspacePath(resource: string, workspace: string): PathCheck {
  if (!utf8RoundTrips(resource)) return { ok: false, reason: "invalid_utf8" };
  if (CONTROL_RE.test(resource)) return { ok: false, reason: "invalid_path" };
  if (resource.split(/[\\/]/).includes("..")) {
    return { ok: false, reason: "path_traversal" };
  }
  if (!utf8RoundTrips(workspace) || CONTROL_RE.test(workspace)) {
    return { ok: false, reason: "invalid_workspace" };
  }
  const root = path.resolve(workspace);
  const absolute = path.isAbsolute(resource) ? path.normalize(resource) : path.resolve(root, resource);
  const relative = path.relative(root, absolute);
  if (relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
    return { ok: false, reason: "outside_workspace" };
  }

  const inspect = (candidate: string): PathCheck => {
    try {
      const stat = fs.lstatSync(candidate);
      if (stat.isSymbolicLink()) return { ok: false, reason: "symlink_rejected" };
      return { ok: true };
    } catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "ENOENT") return { ok: true };
      return { ok: false, reason: "invalid_path" };
    }
  };

  const rootCheck = inspect(root);
  if (!rootCheck.ok) return rootCheck;
  let current = root;
  for (const part of relative.split(path.sep).filter(Boolean)) {
    current = path.join(current, part);
    const partCheck = inspect(current);
    if (!partCheck.ok) return partCheck;
    if (!fs.existsSync(current)) break;
  }
  return { ok: true };
}

export function evaluatePermission(
  request: PermissionRequest,
  rules: readonly unknown[],
  options: EvaluateOptions = {},
): PermissionDecision {
  const fail = (reason: string): PermissionDecision => ({
    decision: "deny",
    reason,
    matched_rules: [],
  });

  if (request === null || typeof request !== "object" || Array.isArray(request)) {
    return fail("invalid_request");
  }
  if (!isNonEmptyString(request.action) || !isNonEmptyString(request.resource)) {
    return fail("invalid_request");
  }
  if (request.effect !== undefined && (typeof request.effect !== "string" || !EFFECTS.has(request.effect as Effect))) {
    return fail("invalid_request");
  }
  if (!isNonEmptyString(request.action) || CONTROL_RE.test(request.action)) {
    return fail("invalid_request");
  }
  if (!isNonEmptyString(request.resource) || !utf8RoundTrips(request.resource) || CONTROL_RE.test(request.resource)) {
    return fail("invalid_request");
  }
  if (!Array.isArray(rules)) return fail("invalid_rule");
  for (const rule of rules) {
    const problem = validateRule(rule);
    if (problem) return fail(problem);
  }
  if (options.now !== undefined && Number.isNaN(Date.parse(options.now))) {
    return fail("invalid_now");
  }
  const nowMs = Date.parse(options.now ?? new Date().toISOString());
  const network = isNetworkResource(request.resource);
  if (!network) {
    const workspace = typeof request.workspace === "string" ? request.workspace : options.workspace;
    if (!isNonEmptyString(workspace)) return fail("invalid_workspace");
    const checked = checkWorkspacePath(request.resource, workspace);
    if (!checked.ok) return fail(checked.reason ?? "invalid_path");
  }

  const typedRules = rules as PermissionRule[];
  const active = typedRules.filter((rule) => {
    if (!patternMatches(rule.action, request.action)) return false;
    if (!patternMatches(rule.resource, request.resource)) return false;
    if (rule.expires_at !== undefined && Date.parse(rule.expires_at) <= nowMs) return false;
    return true;
  });
  const denyRules = active.filter((rule) => rule.effect === "deny");
  if (denyRules.length > 0) {
    return {
      decision: "deny",
      reason: "explicit_deny",
      matched_rules: denyRules.map((rule) => rule.rule_id),
    };
  }

  if (network) {
    const allowed = active.filter((rule) => rule.effect === "allow" && rule.network_allowlisted === true);
    if (allowed.length === 0) {
      return fail("network_default_deny");
    }
    const asks = active.filter((rule) => rule.effect === "ask");
    const maxAllow = Math.max(...allowed.map((rule) => rule.priority ?? 0));
    const maxAsk = asks.length > 0 ? Math.max(...asks.map((rule) => rule.priority ?? 0)) : -Infinity;
    if (maxAsk > maxAllow) {
      return {
        decision: "ask",
        reason: "explicit_ask",
        matched_rules: asks.map((rule) => rule.rule_id),
      };
    }
    return {
      decision: "allow",
      reason: "network_allowlisted",
      matched_rules: allowed.map((rule) => rule.rule_id),
    };
  }

  if (active.length === 0) {
    return { decision: "ask", reason: "default_ask", matched_rules: [] };
  }
  const maxPriority = Math.max(...active.map((rule) => rule.priority ?? 0));
  const top = active.filter((rule) => (rule.priority ?? 0) === maxPriority);
  const allows = top.filter((rule) => rule.effect === "allow");
  const asks = top.filter((rule) => rule.effect === "ask");
  if (allows.length > 0 && asks.length > 0) {
    return {
      decision: "ask",
      reason: "conflicting_rules",
      matched_rules: top.map((rule) => rule.rule_id),
    };
  }
  if (asks.length > 0) {
    return {
      decision: "ask",
      reason: "explicit_ask",
      matched_rules: asks.map((rule) => rule.rule_id),
    };
  }
  return {
    decision: "allow",
    reason: "explicit_allow",
    matched_rules: allows.map((rule) => rule.rule_id),
  };
}
