import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import {
  evaluatePermission,
  isKnownAction,
  isSafeText,
  parseIsoTimestampMs,
  validateRule,
  type ApprovalDecision,
  type PermissionRule,
} from "./permissions.ts";

export type { ApprovalDecision, PermissionRule };

export interface ApprovalManagerOptions {
  session_id: string;
  workspace: string;
  /** Current caller-side rules, used only to place new saved rules after them. */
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
const SENSITIVE_KEY_RE = /(key|token|secret|password|passwd|authorization|cookie|credential)/i;
const OVERRIDE_KEYS = new Set(["rule_id", "action", "resource", "expires_at", "scope"]);

type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };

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
    const out: { [key: string]: JsonValue } = {};
    for (const key of Object.keys(value)) {
      if (Buffer.from(key, "utf8").toString("utf8") !== key) throw new Error("invalid key");
      out[key] = normalizeJson(value[key], seen, depth + 1);
    }
    seen.delete(value);
    return out;
  }
  throw new Error("not valid json");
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

function redact(value: JsonValue, depth = 0): JsonValue {
  if (depth > 8) return "[TRUNCATED]";
  if (value === null || typeof value !== "object") {
    if (typeof value === "string" && value.length > 256) {
      return `${value.slice(0, 256)}…[truncated]`;
    }
    return value;
  }
  if (Array.isArray(value)) {
    const items = value.slice(0, 50).map((item) => redact(item, depth + 1));
    if (value.length > 50) items.push("[TRUNCATED]");
    return items;
  }
  const out: { [key: string]: JsonValue } = {};
  for (const [key, item] of Object.entries(value)) {
    out[key] = SENSITIVE_KEY_RE.test(key) ? "[REDACTED]" : redact(item, depth + 1);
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
  return ["request_id", "tool_call_id", "action", "resource"].every((key) => isSafeText((input as Record<string, unknown>)[key]));
}

function validateContext(options: unknown): ApprovalManagerOptions {
  if (!isPlainObject(options)) throw new Error("invalid_approval_context");
  const session_id = options.session_id;
  const workspace = options.workspace;
  if (!isSafeText(session_id) || !isSafeText(workspace) || !path.isAbsolute(workspace)) {
    throw new Error("invalid_approval_context");
  }
  const root = path.resolve(workspace);
  try {
    const stat = fs.lstatSync(root);
    if (stat.isSymbolicLink() || !stat.isDirectory()) throw new Error("invalid_approval_context");
  } catch {
    throw new Error("invalid_approval_context");
  }
  return { session_id, workspace: root };
}

function shapeValid(record: { action: string; resource: string }, workspace: string, nowMs: number): boolean {
  const outcome = evaluatePermission(
    { action: record.action, resource: record.resource, sandbox_mode: "bwrap" },
    [],
    { workspace, now: new Date(nowMs).toISOString() },
  );
  return ["default_ask", "network_default_deny", "mcp_default_deny"].includes(outcome.reason);
}

export class ApprovalManager {
  readonly session_id: string;
  readonly workspace: string;
  private readonly records = new Map<string, ApprovalRecord>();
  private readonly rules: PermissionRule[] = [];
  private readonly baseMaxOrder: number;

  constructor(options: ApprovalManagerOptions) {
    const context = validateContext(options);
    this.session_id = context.session_id;
    this.workspace = context.workspace;
    let baseMaxOrder = 0;
    if (options.existing_rules !== undefined) {
      if (!Array.isArray(options.existing_rules)) throw new Error("invalid_approval_context");
      for (const rule of options.existing_rules) {
        if (validateRule(rule) !== null) throw new Error("invalid_approval_context");
        if (typeof rule.order === "number" && rule.order > baseMaxOrder) baseMaxOrder = rule.order;
      }
    }
    this.baseMaxOrder = baseMaxOrder;
  }

  create(input: ApprovalInput, now?: string): CreateApprovalResult {
    if (!validInput(input)) {
      return {
        ok: false,
        status: 400,
        error: { code: "invalid_request", message: "approval request is missing required fields" },
      };
    }
    if (!isKnownAction(input.action) || !shapeValid(input, this.workspace, parseIsoTimestampMs(now ?? new Date().toISOString()) ?? Date.now())) {
      return {
        ok: false,
        status: 400,
        error: { code: "invalid_request", message: "approval request action or resource is invalid" },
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
      if (existing.payload_fingerprint === fingerprint) {
        return { ok: true, status: 200, record: this.copy(existing), idempotent: true };
      }
      return {
        ok: false,
        status: 409,
        error: { code: "request_conflict", message: "request_id reused with different payload" },
      };
    }
    const record: ApprovalRecord = {
      request_id: input.request_id,
      tool_call_id: input.tool_call_id,
      action: input.action,
      resource: input.resource,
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
    this.applyDeadline(record, nowMs);
    return this.copy(record);
  }

  listRules(): PermissionRule[] {
    return this.rules.map((rule) => ({ ...rule }));
  }

  previewAlwaysRule(requestId: string, now?: string, override: AlwaysRuleOverride = {}): PermissionRule | null {
    const record = this.records.get(requestId);
    if (!record) return null;
    const nowMs = now === undefined ? Date.now() : parseIsoTimestampMs(now);
    if (nowMs === null) return null;
    if (record.status === "pending" && this.applyDeadline(record, nowMs)) return null;
    if (record.status !== "pending") return null;
    const createdMs = parseIsoTimestampMs(record.created_at);
    if (createdMs === null || nowMs < createdMs) return null;
    const nextOrder = this.nextOrder();
    const built = this.buildRule(record, override, nowMs, nextOrder, false);
    return built.ok ? { ...built.rule } : null;
  }

  private nextOrder(): number {
    let max = this.baseMaxOrder;
    for (const rule of this.rules) {
      if (typeof rule.order === "number" && rule.order > max) max = rule.order;
    }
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
    const invalid = (message: string) => ({
      ok: false as const,
      error: { code: "invalid_rule", message },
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
    if (options.resource !== undefined) {
      if (!isSafeText(options.resource) || options.resource.trim().length === 0) {
        return invalid("rule resource must be non-empty");
      }
    }
    let ruleId = `saved-${record.request_id}`;
    if (options.rule_id !== undefined) {
      if (!isSafeText(options.rule_id)) return invalid("rule id must be non-empty");
      ruleId = options.rule_id;
    }
    let expires = record.expires_at;
    if (options.expires_at !== undefined) {
      if (parseIsoTimestampMs(options.expires_at) === null) return invalid("rule TTL must be an ISO timestamp");
      expires = options.expires_at as string;
    }
    const expiresMs = parseIsoTimestampMs(expires);
    if (expiresMs === null) return invalid("rule TTL is invalid");
    if (expiresMs <= referenceMs || expiresMs > referenceMs + TWENTY_FOUR_HOURS_MS) {
      return invalid("always rule TTL must be within 24 hours and in the future");
    }
    const resource = options.resource !== undefined ? (options.resource as string) : record.resource;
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
    };
    if (this.rules.some((existing) => existing.rule_id === rule.rule_id)) {
      if (!(replay && record.saved_rule_id === rule.rule_id)) {
        return { ok: false, error: { code: "rule_id_conflict", message: "rule id already exists" } };
      }
    }
    // Validate the constructed rule with the same validator used by evaluation.
    const ruleCheck = evaluatePermission(
      { action: "fs.read", resource: "notes.md" },
      [rule],
      { workspace: this.workspace, session_id: this.session_id, now: new Date(referenceMs).toISOString() },
    );
    if (ruleCheck.reason === "invalid_rule") return invalid("constructed rule failed validation");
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
        error: { code: "invalid_decision", message: "decision must be once, always, or reject" },
      };
    }
    const nowMs = now === undefined ? Date.now() : parseIsoTimestampMs(now);
    if (nowMs === null) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must be an ISO timestamp" } };
    }
    if (record.status !== "pending") {
      if (record.decision !== decision) {
        return { ok: false, status: 409, error: { code: "already_decided", message: "approval is already terminal" } };
      }
      if (decision !== "always") {
        const suppliedRule = options.rule !== undefined;
        if (suppliedRule) {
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
          saved_rule: existingRule ? { ...existingRule } : null,
          idempotent: true,
        };
      }
      const savedRule = this.rules.find((rule) => rule.rule_id === record.saved_rule_id);
      if (!savedRule) {
        return { ok: false, status: 409, error: { code: "already_decided", message: "approval is already terminal" } };
      }
      const decidedMs = parseIsoTimestampMs(record.decided_at) ?? nowMs;
      const desired = this.buildRule(record, options.rule, decidedMs, savedRule.order ?? 1, true);
      if (!desired.ok) {
        return {
          ok: false,
          status: 409,
          error: { code: "request_conflict", message: "replay payload differs from recorded rule" },
        };
      }
      if (desired.fingerprint !== record.decision_rule_fingerprint) {
        return {
          ok: false,
          status: 409,
          error: { code: "request_conflict", message: "replay edited rule differs from recorded rule" },
        };
      }
      return {
        ok: true,
        status: 200,
        record: this.copy(record),
        saved_rule: { ...savedRule },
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
    const createdMs = parseIsoTimestampMs(record.created_at);
    if (createdMs === null || nowMs < createdMs) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must not precede creation" } };
    }

    let savedRule: PermissionRule | null = null;
    let ruleFingerprint: string;
    if (decision === "always") {
      const built = this.buildRule(record, options.rule, nowMs, this.nextOrder(), false);
      if (!built.ok) {
        return { ok: false, status: built.error.code === "rule_id_conflict" ? 409 : 400, error: built.error };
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
    return {
      ok: true,
      status: 200,
      record: this.copy(record),
      saved_rule: savedRule ? { ...savedRule } : null,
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
    return { ...record };
  }
}
