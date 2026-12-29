import crypto from "node:crypto";
import {
  canonicalizeRequestResources,
  escapeGlob,
  evaluatePermission,
  isKnownAction,
  isSafeText,
  parseIsoTimestampMs,
  resolveTrustedWorkspace,
  splitCommandResource,
  validateRule,
  type ApprovalDecision,
  type PermissionRule,
} from "./permissions.ts";

export type { ApprovalDecision, PermissionRule };

export interface ApprovalManagerOptions {
  session_id: string;
  workspace: string;
  /** Current caller-side rules used for deny gating and rule ordering. */
  existing_rules?: readonly PermissionRule[];
}

export interface ApprovalInput {
  request_id: string;
  tool_call_id: string;
  action: string;
  resource: string;
  payload?: unknown;
}

export interface ApprovalRecord {
  request_id: string;
  tool_call_id: string;
  action: string;
  resource: string;
  session_id: string;
  workspace: string;
  payload_fingerprint: string;
  payload_preview: unknown;
  status: "pending" | ApprovalDecision;
  decision: ApprovalDecision | null;
  created_at: string;
  expires_at: string;
  decided_at: string | null;
  saved_rule_id: string | null;
  allowed_tool_call_id?: string;
  decision_rule_fingerprint: string | null;
}

export interface AlwaysRuleOverride {
  rule_id?: string;
  action?: string;
  resource?: string;
  expires_at?: string;
  scope?: "session";
}

export interface ApprovalError {
  code: string;
  message: string;
}

export type CreateApprovalResult =
  | { ok: true; status: 200; record: ApprovalRecord; idempotent: boolean }
  | { ok: false; status: 400 | 409; error: ApprovalError };

export type DecideApprovalResult =
  | { ok: true; status: 200; record: ApprovalRecord; saved_rule: PermissionRule | null; idempotent: boolean }
  | { ok: false; status: 400 | 404 | 409; error: ApprovalError };

const TWENTY_FOUR_HOURS_MS = 24 * 60 * 60 * 1000;
const DECIDABLE = new Set(["once", "always", "reject"]);
const SENSITIVE_KEY_RE = /(key|token|secret|password|passwd|authorization|cookie|credential|signature)/i;
const INPUT_KEYS = new Set(["request_id", "tool_call_id", "action", "resource", "payload"]);
const OVERRIDE_KEYS = new Set(["rule_id", "action", "resource", "expires_at", "scope"]);

type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };

function setOwn(target: Record<string, JsonValue>, key: string, value: JsonValue): void {
  Object.defineProperty(target, key, { value, enumerable: true, writable: true, configurable: true });
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function normalizeJson(value: unknown, seen: Set<object>, depth: number): JsonValue {
  if (value === null || typeof value === "boolean") return value;
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new Error("non-finite number");
    return value;
  }
  if (typeof value === "string") {
    if (Buffer.from(value, "utf8").toString("utf8") !== value) throw new Error("invalid utf8");
    return value;
  }
  if (depth > 64) throw new Error("too deep");
  if (Array.isArray(value)) {
    if (seen.has(value)) throw new Error("cycle");
    seen.add(value);
    const result = value.map((item) => normalizeJson(item, seen, depth + 1));
    seen.delete(value);
    return result;
  }
  if (isPlainObject(value)) {
    if (seen.has(value)) throw new Error("cycle");
    seen.add(value);
    const out: Record<string, JsonValue> = {};
    for (const key of Object.keys(value)) {
      if (Buffer.from(key, "utf8").toString("utf8") !== key) throw new Error("invalid key");
      const item = normalizeJson(value[key], seen, depth + 1);
      setOwn(out, key, item);
    }
    seen.delete(value);
    return out;
  }
  throw new Error("not valid json");
}

function cloneJson(value: JsonValue): JsonValue {
  if (value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(cloneJson);
  const out: Record<string, JsonValue> = {};
  for (const key of Object.keys(value)) setOwn(out, key, cloneJson(value[key]));
  return out;
}

function stable(value: JsonValue): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(stable).join(",")}]`;
  return `{${Object.keys(value)
    .sort()
    .map((key) => `${JSON.stringify(key)}:${stable(value[key])}`)
    .join(",")}}`;
}

function sha256(value: JsonValue | string): string {
  const data = typeof value === "string" ? value : stable(value);
  return crypto.createHash("sha256").update(data).digest("hex");
}

function redactSensitiveText(input: string): string {
  let out = input;
  out = out.replace(/\b([a-z][a-z0-9+.-]*:\/\/)([^/\s?#@]+)@/gi, "$1[REDACTED]@");
  out = out.replace(
    /([?&](?:token|access_token|api_key|apikey|api-key|key|secret|password|passwd|authorization|signature)=)[^&#\s]+/gi,
    "$1[REDACTED]",
  );
  out = out.replace(
    /\b((?:proxy-)?authorization)\s*[:=]\s*(?:[A-Za-z][A-Za-z0-9_-]*\s+)?[^\s,;"']+/gi,
    "$1=[REDACTED]",
  );
  out = out.replace(/\bBearer\s+[^\s"']+/gi, "Bearer [REDACTED]");
  out = out.replace(
    /\b(token|access_token|api_key|apikey|api-key|secret|password|passwd|authorization)\s*[:=]\s*[^\s,;"']+/gi,
    "$1=[REDACTED]",
  );
  return out;
}

function redactedRule(rule: PermissionRule): PermissionRule {
  return {
    ...rule,
    rule_id: redactSensitiveText(rule.rule_id),
    resource: redactSensitiveText(rule.resource),
  };
}

function redactHeaders(value: JsonValue): JsonValue {
  if (Array.isArray(value)) return value.map(() => "[REDACTED]");
  if (value !== null && typeof value === "object") {
    const out: Record<string, JsonValue> = {};
    for (const key of Object.keys(value)) setOwn(out, key, "[REDACTED]");
    return out;
  }
  return "[REDACTED]";
}

function redact(value: JsonValue, depth = 0): JsonValue {
  if (depth > 8) return "[TRUNCATED]";
  if (value === null || typeof value !== "object") {
    if (typeof value === "string") {
      const clean = redactSensitiveText(value);
      return clean.length > 256 ? `${clean.slice(0, 256)}…[truncated]` : clean;
    }
    return value;
  }
  if (Array.isArray(value)) {
    const items = value.slice(0, 50).map((item) => redact(item, depth + 1));
    if (value.length > 50) items.push("[TRUNCATED]");
    return items;
  }
  const out: Record<string, JsonValue> = {};
  for (const [key, item] of Object.entries(value)) {
    let redactedItem: JsonValue;
    if (SENSITIVE_KEY_RE.test(key)) redactedItem = "[REDACTED]";
    else if (/^headers?$/i.test(key)) redactedItem = redactHeaders(item);
    else redactedItem = redact(item, depth + 1);
    setOwn(out, key, redactedItem);
  }
  return out;
}

function payloadFingerprint(input: ApprovalInput, normalizedPayload: JsonValue): string {
  return sha256({
    tool_call_id: input.tool_call_id,
    action: input.action,
    resource: input.resource,
    payload: normalizedPayload,
  });
}

function validInput(input: unknown): input is ApprovalInput {
  if (!isPlainObject(input)) return false;
  for (const key of Object.keys(input)) {
    if (!INPUT_KEYS.has(key)) return false;
  }
  return ["request_id", "tool_call_id", "action", "resource"].every((key) => {
    const value = (input as Record<string, unknown>)[key];
    return isSafeText(value) && value.trim().length > 0;
  });
}

function validateContext(options: unknown): { session_id: string; workspace: string; existing_rules: PermissionRule[] } {
  if (!isPlainObject(options)) throw new Error("invalid_approval_context");
  const session_id = options.session_id;
  if (!isSafeText(session_id)) throw new Error("invalid_approval_context");
  const workspaceResult = resolveTrustedWorkspace(options.workspace);
  if (!workspaceResult.ok) throw new Error("invalid_approval_context");
  const existing: PermissionRule[] = [];
  if (options.existing_rules !== undefined) {
    if (!Array.isArray(options.existing_rules)) throw new Error("invalid_approval_context");
    for (const rule of options.existing_rules) {
      if (validateRule(rule) !== null) throw new Error("invalid_approval_context");
      existing.push({ ...(rule as PermissionRule) });
    }
  }
  return { session_id, workspace: workspaceResult.root, existing_rules: existing };
}

export class ApprovalManager {
  readonly session_id: string;
  readonly workspace: string;
  private readonly records = new Map<string, ApprovalRecord>();
  private readonly rules: PermissionRule[] = [];
  private readonly baseRules: PermissionRule[];
  private readonly previews = new Map<string, string>();
  private readonly baseMaxOrder: number;

  constructor(options: ApprovalManagerOptions) {
    const context = validateContext(options);
    this.session_id = context.session_id;
    this.workspace = context.workspace;
    this.baseRules = context.existing_rules;
    let baseMaxOrder = 0;
    this.baseRules.forEach((rule, index) => {
      const order = rule.order ?? index;
      if (order > baseMaxOrder) baseMaxOrder = order;
    });
    this.baseMaxOrder = baseMaxOrder;
  }

  private contextOutcome(
    action: string,
    resource: string,
    rules: readonly PermissionRule[],
    nowMs: number,
  ) {
    return evaluatePermission(
      { action, resource, sandbox_mode: "bwrap" },
      rules,
      { workspace: this.workspace, session_id: this.session_id, now: new Date(nowMs).toISOString() },
    );
  }

  private restrictedCoverage(
    action: string,
    resource: string,
    nowMs: number,
  ): { covered: boolean; expiresMs: number | null } {
    const allowlisted = this.baseRules.filter((rule) => rule.effect === "allow" && rule.network_allowlisted === true);
    if (allowlisted.length === 0) return { covered: false, expiresMs: null };
    if (this.contextOutcome(action, resource, allowlisted, nowMs).decision !== "allow") {
      return { covered: false, expiresMs: null };
    }
    let found = false;
    let latestExpiry: number | null = null;
    for (const rule of allowlisted) {
      if (this.contextOutcome(action, resource, [rule], nowMs).decision !== "allow") continue;
      found = true;
      if (rule.expires_at === undefined) return { covered: true, expiresMs: null };
      const ruleExpiry = parseIsoTimestampMs(rule.expires_at);
      if (ruleExpiry === null) continue;
      if (latestExpiry === null || ruleExpiry > latestExpiry) latestExpiry = ruleExpiry;
    }
    if (!found) return { covered: false, expiresMs: null };
    return { covered: true, expiresMs: latestExpiry };
  }

  create(input: ApprovalInput, now?: string): CreateApprovalResult {
    if (!validInput(input)) {
      return {
        ok: false,
        status: 400,
        error: { code: "invalid_request", message: "approval request is missing required fields or has unknown fields" },
      };
    }
    const nowMs = now === undefined ? Date.now() : parseIsoTimestampMs(now);
    if (nowMs === null) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must be an ISO timestamp" } };
    }
    let normalizedPayload: JsonValue;
    try {
      normalizedPayload = input.payload === undefined ? null : normalizeJson(input.payload, new Set(), 0);
    } catch {
      return {
        ok: false,
        status: 400,
        error: { code: "invalid_request", message: "payload must be JSON-serializable" },
      };
    }
    const fingerprint = payloadFingerprint(input, normalizedPayload);
    const existing = this.records.get(input.request_id);
    if (existing) {
      const createdMs = parseIsoTimestampMs(existing.created_at);
      if (createdMs === null || nowMs < createdMs) {
        return { ok: false, status: 400, error: { code: "invalid_now", message: "now must not precede creation" } };
      }
      if (existing.payload_fingerprint === fingerprint) {
        this.applyDeadline(existing, nowMs);
        return { ok: true, status: 200, record: this.copy(existing), idempotent: true };
      }
      return {
        ok: false,
        status: 409,
        error: { code: "request_conflict", message: "request_id reused with different payload" },
      };
    }
    if (!isKnownAction(input.action) || !isSafeText(input.resource) || input.resource.trim().length === 0) {
      return {
        ok: false,
        status: 400,
        error: { code: "invalid_request", message: "approval request action or resource is invalid" },
      };
    }
    const canonical = canonicalizeRequestResources(input.action, input.resource, this.workspace);
    if (!canonical.ok) {
      return {
        ok: false,
        status: 400,
        error: { code: "invalid_request", message: `approval request resource is invalid: ${canonical.reason}` },
      };
    }
    const storedResource = canonical.canonical.length === 1 ? canonical.canonical[0] : input.resource;
    const outcome = this.contextOutcome(input.action, storedResource, this.baseRules, nowMs);
    if (outcome.decision !== "ask") {
      const code = outcome.reason === "explicit_deny" ? "explicit_deny" : "invalid_request";
      return {
        ok: false,
        status: 400,
        error: { code, message: `approval cannot be created for policy outcome ${outcome.decision}/${outcome.reason}` },
      };
    }
    const record: ApprovalRecord = {
      request_id: input.request_id,
      tool_call_id: input.tool_call_id,
      action: input.action,
      resource: storedResource,
      session_id: this.session_id,
      workspace: this.workspace,
      payload_fingerprint: fingerprint,
      payload_preview: redact(normalizedPayload),
      status: "pending",
      decision: null,
      created_at: new Date(nowMs).toISOString(),
      expires_at: new Date(nowMs + TWENTY_FOUR_HOURS_MS).toISOString(),
      decided_at: null,
      saved_rule_id: null,
      decision_rule_fingerprint: null,
    };
    this.records.set(input.request_id, record);
    return { ok: true, status: 200, record: this.copy(record), idempotent: false };
  }

  get(requestId: string, now?: string): ApprovalRecord | null {
    const record = this.records.get(requestId);
    if (!record) return null;
    const nowMs = now === undefined ? Date.now() : parseIsoTimestampMs(now);
    if (nowMs === null) return null;
    const createdMs = parseIsoTimestampMs(record.created_at);
    if (createdMs === null || nowMs < createdMs) return null;
    this.applyDeadline(record, nowMs);
    return this.copy(record);
  }

  listRules(): PermissionRule[] {
    return this.rules.map(redactedRule);
  }

  previewAlwaysRule(requestId: string, now?: string, override: AlwaysRuleOverride = {}): PermissionRule | null {
    const record = this.records.get(requestId);
    if (!record) return null;
    const nowMs = now === undefined ? Date.now() : parseIsoTimestampMs(now);
    if (nowMs === null) return null;
    if (record.status === "pending" && this.applyDeadline(record, nowMs)) {
      this.previews.delete(requestId);
      return null;
    }
    if (record.status !== "pending") return null;
    const createdMs = parseIsoTimestampMs(record.created_at);
    if (createdMs === null || nowMs < createdMs) return null;
    const built = this.buildRule(record, override, nowMs, this.nextOrder(), false);
    if (!built.ok) {
      this.previews.delete(requestId);
      return null;
    }
    this.previews.set(requestId, built.fingerprint);
    return redactedRule(built.rule);
  }

  private nextOrder(): number {
    let max = this.baseMaxOrder;
    this.rules.forEach((rule, index) => {
      const order = rule.order ?? index;
      if (order > max) max = order;
    });
    return max + 1;
  }

  private buildRule(
    record: ApprovalRecord,
    override: unknown,
    referenceMs: number,
    order: number,
    replay: boolean,
  ):
    | { ok: true; rule: PermissionRule; fingerprint: string }
    | { ok: false; error: ApprovalError } {
    const invalid = (message: string, code = "invalid_rule") => ({
      ok: false as const,
      error: { code, message },
    });
    if (override !== undefined && !isPlainObject(override)) return invalid("rule override must be an object");
    const options = (override ?? {}) as Record<string, unknown>;
    for (const key of Object.keys(options)) {
      if (!OVERRIDE_KEYS.has(key)) return invalid(`unsupported rule field ${key}`);
    }
    if (options.scope !== undefined && options.scope !== "session") {
      return invalid("always approvals only write session rules");
    }
    if (options.action !== undefined && options.action !== record.action) {
      return invalid("rule action cannot change the approved action");
    }
    if (options.action !== undefined && !isKnownAction(options.action)) {
      return invalid("invalid rule action");
    }
    let explicitResource: string | undefined;
    if (options.resource !== undefined) {
      if (!isSafeText(options.resource) || options.resource.trim().length === 0) {
        return invalid("rule resource must be non-empty");
      }
      if ((record.action === "net.fetch" || record.action === "mcp.call") && options.resource !== record.resource) {
        return invalid("network/MCP rules cannot widen the approved resource");
      }
      explicitResource = options.resource;
    }
    let ruleId = `saved-${record.request_id}`;
    if (options.rule_id !== undefined) {
      if (!isSafeText(options.rule_id) || options.rule_id.trim().length === 0) {
        return invalid("rule id must be non-empty");
      }
      ruleId = options.rule_id;
    }
    if (redactSensitiveText(ruleId) !== ruleId) {
      return invalid("rule id contains sensitive data");
    }
    let expires = record.expires_at;
    let expiresExplicit = false;
    if (options.expires_at !== undefined) {
      if (parseIsoTimestampMs(options.expires_at) === null) return invalid("rule TTL must be an ISO timestamp");
      expires = options.expires_at as string;
      expiresExplicit = true;
    }
    let expiresMs = parseIsoTimestampMs(expires);
    if (expiresMs === null) return invalid("rule TTL is invalid");
    let networkAllowlisted: boolean | undefined;
    if (record.action === "net.fetch" || record.action === "mcp.call") {
      const coverage = this.restrictedCoverage(record.action, record.resource, referenceMs);
      if (!coverage.covered) {
        return invalid("network/MCP always rule requires an existing explicit allowlist policy");
      }
      networkAllowlisted = true;
      if (coverage.expiresMs !== null) {
        if (expiresExplicit && expiresMs > coverage.expiresMs) {
          return invalid("rule TTL must not exceed source allowlist expiry");
        }
        if (!expiresExplicit && expiresMs > coverage.expiresMs) {
          expiresMs = coverage.expiresMs;
          expires = new Date(expiresMs).toISOString();
        }
      }
    }
    if (expiresMs <= referenceMs || expiresMs > referenceMs + TWENTY_FOUR_HOURS_MS) {
      return invalid("always rule TTL must be within 24 hours and in the future");
    }
    if (record.action === "proc.exec") {
      if (options.resource !== undefined && options.resource !== record.resource) {
        return invalid("exec rule cannot change the approved command");
      }
      const approved = splitCommandResource(record.resource);
      if (approved === null) return invalid("exec rule resource must be a cmd: resource");
      if (approved.length > 1) return invalid("always cannot express a compound command");
    }
    const literalResource = escapeGlob(record.resource);
    // An explicit value equal to the approved resource is not an edit: keep
    // literal escaping so a literal `*`/`?` in the approved resource cannot
    // become an unescaped glob pattern that widens authorization.
    const resource =
      record.action === "proc.exec" || explicitResource === undefined || explicitResource === record.resource
        ? literalResource
        : explicitResource;
    if (redactSensitiveText(record.resource) !== record.resource || redactSensitiveText(resource) !== resource) {
      return invalid("rule resource contains sensitive data");
    }
    if (record.action === "proc.exec") {
      const subcommands = splitCommandResource(resource);
      if (subcommands === null) return invalid("exec rule resource must be a cmd: resource");
      if (subcommands.length > 1) return invalid("always cannot express a compound command");
    }
    const rule: PermissionRule = {
      rule_id: ruleId,
      action: record.action,
      resource,
      effect: "allow",
      scope: "session",
      order,
      expires_at: expires,
      session_id: record.session_id,
      workspace: record.workspace,
      ...(networkAllowlisted === undefined ? {} : { network_allowlisted: networkAllowlisted }),
    };
    const ruleProblem = validateRule(rule);
    if (ruleProblem !== null) return invalid("constructed rule failed validation");
    const usedByBase = this.baseRules.some((existing) => existing.rule_id === rule.rule_id);
    const usedBySaved = this.rules.some((existing) => existing.rule_id === rule.rule_id);
    if (usedByBase || (usedBySaved && !(replay && record.saved_rule_id === rule.rule_id))) {
      return { ok: false, error: { code: "rule_id_conflict", message: "rule id already exists" } };
    }
    const fingerprint = sha256({ ...rule } as unknown as JsonValue);
    return { ok: true, rule, fingerprint };
  }

  private applyDeadline(record: ApprovalRecord, nowMs: number): boolean {
    if (record.status !== "pending") return false;
    const expiresMs = parseIsoTimestampMs(record.expires_at);
    if (expiresMs === null || nowMs < expiresMs) return false;
    record.status = "timeout";
    record.decision = "timeout";
    record.decided_at = new Date(nowMs).toISOString();
    record.decision_rule_fingerprint = sha256({ decision: "timeout", rule: null });
    return true;
  }

  decide(
    requestId: string,
    decision: "once" | "always" | "reject",
    now?: string,
    options: { rule?: AlwaysRuleOverride } = {},
  ): DecideApprovalResult {
    const record = this.records.get(requestId);
    if (!record) {
      return { ok: false, status: 404, error: { code: "unknown_request", message: "approval request not found" } };
    }
    if (!DECIDABLE.has(decision)) {
      return {
        ok: false,
        status: 400,
        error: { code: "invalid_request", message: "decision must be once, always, or reject" },
      };
    }
    const nowMs = now === undefined ? Date.now() : parseIsoTimestampMs(now);
    if (nowMs === null) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must be an ISO timestamp" } };
    }
    const createdMs = parseIsoTimestampMs(record.created_at);
    if (createdMs === null || nowMs < createdMs) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must not precede creation" } };
    }
    if (record.status !== "pending") {
      if (record.decision !== decision) {
        return { ok: false, status: 409, error: { code: "already_decided", message: "approval is already terminal" } };
      }
      if (decision !== "always") {
        if (options.rule !== undefined) {
          return {
            ok: false,
            status: 409,
            error: { code: "request_conflict", message: "replay payload differs from recorded decision" },
          };
        }
        const existingRule = record.saved_rule_id
          ? this.rules.find((rule) => rule.rule_id === record.saved_rule_id) ?? null
          : null;
        return {
          ok: true,
          status: 200,
          record: this.copy(record),
          saved_rule: existingRule ? redactedRule(existingRule) : null,
          idempotent: true,
        };
      }
      const savedRule = this.rules.find((rule) => rule.rule_id === record.saved_rule_id);
      if (!savedRule) {
        return { ok: false, status: 409, error: { code: "already_decided", message: "approval is already terminal" } };
      }
      const decidedMs = parseIsoTimestampMs(record.decided_at) ?? nowMs;
      const desired = this.buildRule(record, options.rule, decidedMs, savedRule.order ?? 1, true);
      if (!desired.ok || desired.fingerprint !== record.decision_rule_fingerprint) {
        return {
          ok: false,
          status: 409,
          error: { code: "request_conflict", message: "replay payload differs from recorded rule" },
        };
      }
      return {
        ok: true,
        status: 200,
        record: this.copy(record),
        saved_rule: redactedRule(savedRule),
        idempotent: true,
      };
    }
    if (this.applyDeadline(record, nowMs)) {
      return {
        ok: false,
        status: 409,
        error: { code: "approval_expired", message: "approval deadline has passed" },
      };
    }
    if (decision !== "reject") {
      const outcome = this.contextOutcome(record.action, record.resource, [...this.baseRules, ...this.rules], nowMs);
      if (outcome.decision === "deny") {
        const code = outcome.reason === "explicit_deny" ? "explicit_deny" : "permission_denied";
        return {
          ok: false,
          status: 409,
          error: { code, message: `approval blocked by policy: ${outcome.reason}` },
        };
      }
    }

    let savedRule: PermissionRule | null = null;
    let ruleFingerprint: string;
    if (decision === "always") {
      const built = this.buildRule(record, options.rule, nowMs, this.nextOrder(), false);
      if (!built.ok) {
        return { ok: false, status: built.error.code === "rule_id_conflict" ? 409 : 400, error: built.error };
      }
      const previewed = this.previews.get(requestId);
      if (previewed !== undefined && previewed !== built.fingerprint) {
        return {
          ok: false,
          status: 409,
          error: { code: "preview_mismatch", message: "rules changed since preview; preview again before deciding" },
        };
      }
      savedRule = built.rule;
      ruleFingerprint = built.fingerprint;
      this.rules.push({ ...built.rule });
      record.saved_rule_id = built.rule.rule_id;
    } else {
      if (options.rule !== undefined) {
        return {
          ok: false,
          status: 400,
          error: { code: "invalid_rule", message: "only always decisions accept a rule edit" },
        };
      }
      ruleFingerprint = sha256({ decision, rule: null });
    }

    record.decision = decision;
    record.status = decision;
    record.decided_at = new Date(nowMs).toISOString();
    record.decision_rule_fingerprint = ruleFingerprint;
    if (decision === "once") {
      record.allowed_tool_call_id = record.tool_call_id;
    }
    this.previews.delete(requestId);
    return {
      ok: true,
      status: 200,
      record: this.copy(record),
      saved_rule: savedRule ? redactedRule(savedRule) : null,
      idempotent: false,
    };
  }

  expire(requestId: string, now?: string): DecideApprovalResult {
    const record = this.records.get(requestId);
    if (!record) {
      return { ok: false, status: 404, error: { code: "unknown_request", message: "approval request not found" } };
    }
    const nowMs = now === undefined ? Date.now() : parseIsoTimestampMs(now);
    if (nowMs === null) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must be an ISO timestamp" } };
    }
    const createdMs = parseIsoTimestampMs(record.created_at);
    if (createdMs === null || nowMs < createdMs) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must not precede creation" } };
    }
    if (record.status === "timeout") {
      return { ok: true, status: 200, record: this.copy(record), saved_rule: null, idempotent: true };
    }
    if (record.status !== "pending") {
      return { ok: false, status: 409, error: { code: "already_decided", message: "approval is already terminal" } };
    }
    const expiresMs = parseIsoTimestampMs(record.expires_at);
    if (expiresMs === null || nowMs < expiresMs) {
      return { ok: false, status: 409, error: { code: "not_expired", message: "approval has not reached its deadline" } };
    }
    this.applyDeadline(record, nowMs);
    return { ok: true, status: 200, record: this.copy(record), saved_rule: null, idempotent: false };
  }

  cancel(requestId: string, now?: string): DecideApprovalResult {
    const record = this.records.get(requestId);
    if (!record) {
      return { ok: false, status: 404, error: { code: "unknown_request", message: "approval request not found" } };
    }
    const nowMs = now === undefined ? Date.now() : parseIsoTimestampMs(now);
    if (nowMs === null) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must be an ISO timestamp" } };
    }
    const createdMs = parseIsoTimestampMs(record.created_at);
    if (createdMs === null || nowMs < createdMs) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must not precede creation" } };
    }
    if (record.status === "cancelled") {
      return { ok: true, status: 200, record: this.copy(record), saved_rule: null, idempotent: true };
    }
    if (record.status !== "pending") {
      return { ok: false, status: 409, error: { code: "already_decided", message: "approval is already terminal" } };
    }
    if (this.applyDeadline(record, nowMs)) {
      return { ok: false, status: 409, error: { code: "approval_expired", message: "approval deadline has passed" } };
    }
    record.decision = "cancelled";
    record.status = "cancelled";
    record.decided_at = new Date(nowMs).toISOString();
    record.decision_rule_fingerprint = sha256({ decision: "cancelled", rule: null });
    return { ok: true, status: 200, record: this.copy(record), saved_rule: null, idempotent: false };
  }

  private copy(record: ApprovalRecord): ApprovalRecord {
    return {
      ...record,
      resource: redactSensitiveText(record.resource),
      payload_preview: record.payload_preview === null ? null : cloneJson(record.payload_preview as JsonValue),
    };
  }
}
