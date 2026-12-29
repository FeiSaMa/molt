import type { Effect, PermissionRule, ApprovalDecision } from "./permissions.ts";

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
  payload_fingerprint: string;
  status: "pending" | ApprovalDecision;
  decision: ApprovalDecision | null;
  created_at: string;
  decided_at: string | null;
  saved_rule_id: string | null;
  allowed_tool_call_id?: string;
}

export interface AlwaysRuleOverride {
  rule_id?: string;
  action?: string;
  resource?: string;
  expires_at?: string;
  scope?: "session" | "project" | "user";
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

const TERMINAL = new Set(["once", "always", "reject", "timeout", "cancelled"]);
const DECIDABLE = new Set(["once", "always", "reject"]);
const TWENTY_FOUR_HOURS_MS = 24 * 60 * 60 * 1000;

function stable(value: unknown): string {
  if (value === undefined) return "null";
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(stable).join(",")}]`;
  const object = value as Record<string, unknown>;
  return `{${Object.keys(object).sort().map((key) => `${JSON.stringify(key)}:${stable(object[key])}`).join(",")}}`;
}

function fingerprint(input: ApprovalInput): string {
  return stable({
    tool_call_id: input.tool_call_id,
    action: input.action,
    resource: input.resource,
    payload: input.payload ?? null,
  });
}

function parseNow(now: string | undefined): number | null {
  const ms = Date.parse(now ?? new Date().toISOString());
  return Number.isNaN(ms) ? null : ms;
}

function validInput(input: unknown): input is ApprovalInput {
  if (input === null || typeof input !== "object" || Array.isArray(input)) return false;
  const x = input as Record<string, unknown>;
  return ["request_id", "tool_call_id", "action", "resource"].every(
    (key) => typeof x[key] === "string" && (x[key] as string).length > 0 && !/[\u0000-\u001f\u007f]/.test(x[key] as string),
  );
}

export class ApprovalManager {
  private readonly records = new Map<string, ApprovalRecord>();
  private readonly rules: PermissionRule[] = [];

  create(input: ApprovalInput, now?: string): CreateApprovalResult {
    if (!validInput(input)) {
      return { ok: false, status: 400, error: { code: "invalid_request", message: "approval request is missing required fields" } };
    }
    const nowMs = parseNow(now);
    if (nowMs === null) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must be an ISO timestamp" } };
    }
    const fp = fingerprint(input);
    const existing = this.records.get(input.request_id);
    if (existing) {
      if (existing.payload_fingerprint === fp) {
        return { ok: true, status: 200, record: this.copy(existing), idempotent: true };
      }
      return { ok: false, status: 409, error: { code: "request_conflict", message: "request_id reused with different payload" } };
    }
    const record: ApprovalRecord = {
      request_id: input.request_id,
      tool_call_id: input.tool_call_id,
      action: input.action,
      resource: input.resource,
      payload_fingerprint: fp,
      status: "pending",
      decision: null,
      created_at: new Date(nowMs).toISOString(),
      decided_at: null,
      saved_rule_id: null,
    };
    this.records.set(input.request_id, record);
    return { ok: true, status: 200, record: this.copy(record), idempotent: false };
  }

  get(requestId: string): ApprovalRecord | null {
    const record = this.records.get(requestId);
    return record ? this.copy(record) : null;
  }

  listRules(): PermissionRule[] {
    return this.rules.map((rule) => ({ ...rule }));
  }

  previewAlwaysRule(requestId: string, now?: string, override: AlwaysRuleOverride = {}): PermissionRule | null {
    const record = this.records.get(requestId);
    const nowMs = parseNow(now);
    if (!record || record.status !== "pending" || nowMs === null) return null;
    return this.buildRule(record, nowMs, override);
  }

  private buildRule(record: ApprovalRecord, nowMs: number, override: AlwaysRuleOverride = {}): PermissionRule {
    const expires = override.expires_at ?? new Date(nowMs + TWENTY_FOUR_HOURS_MS).toISOString();
    return {
      rule_id: override.rule_id ?? `saved-${record.request_id}`,
      action: override.action ?? record.action,
      resource: override.resource ?? record.resource,
      effect: "allow",
      scope: override.scope ?? "session",
      expires_at: expires,
      priority: 0,
    };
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
      return { ok: false, status: 400, error: { code: "invalid_decision", message: "decision must be once, always, or reject" } };
    }
    if (TERMINAL.has(record.status)) {
      if (record.decision === decision) {
        const existingRule = record.saved_rule_id
          ? this.rules.find((rule) => rule.rule_id === record.saved_rule_id) ?? null
          : null;
        return { ok: true, status: 200, record: this.copy(record), saved_rule: existingRule ? { ...existingRule } : null, idempotent: true };
      }
      return { ok: false, status: 409, error: { code: "already_decided", message: "approval is already terminal" } };
    }
    const nowMs = parseNow(now);
    if (nowMs === null) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must be an ISO timestamp" } };
    }

    let savedRule: PermissionRule | null = null;
    if (decision === "always") {
      const rule = this.buildRule(record, nowMs, options.rule);
      if (rule.scope !== "session") {
        return { ok: false, status: 400, error: { code: "invalid_rule", message: "always approvals only write session rules" } };
      }
      const expiresMs = Date.parse(rule.expires_at ?? "");
      if (Number.isNaN(expiresMs) || expiresMs <= nowMs || expiresMs > nowMs + TWENTY_FOUR_HOURS_MS) {
        return { ok: false, status: 400, error: { code: "invalid_rule", message: "always rule TTL must be within 24 hours" } };
      }
      if (rule.effect !== "allow") {
        return { ok: false, status: 400, error: { code: "invalid_rule", message: "always rule must be allow" } };
      }
      savedRule = rule;
      this.rules.push({ ...rule });
      record.saved_rule_id = rule.rule_id;
    }

    record.decision = decision;
    record.status = decision;
    record.decided_at = new Date(nowMs).toISOString();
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
    return this.terminate(requestId, "timeout", now);
  }

  cancel(requestId: string, now?: string): DecideApprovalResult {
    return this.terminate(requestId, "cancelled", now);
  }

  private terminate(requestId: string, decision: "timeout" | "cancelled", now?: string): DecideApprovalResult {
    const record = this.records.get(requestId);
    if (!record) {
      return { ok: false, status: 404, error: { code: "unknown_request", message: "approval request not found" } };
    }
    const nowMs = parseNow(now);
    if (nowMs === null) {
      return { ok: false, status: 400, error: { code: "invalid_now", message: "now must be an ISO timestamp" } };
    }
    if (record.status !== "pending") {
      if (record.decision === decision) {
        return { ok: true, status: 200, record: this.copy(record), saved_rule: null, idempotent: true };
      }
      return { ok: false, status: 409, error: { code: "already_decided", message: "approval is already terminal" } };
    }
    record.decision = decision;
    record.status = decision;
    record.decided_at = new Date(nowMs).toISOString();
    return { ok: true, status: 200, record: this.copy(record), saved_rule: null, idempotent: false };
  }

  private copy(record: ApprovalRecord): ApprovalRecord {
    return { ...record };
  }
}
