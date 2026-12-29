import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "contracts");
const openapi = JSON.parse(fs.readFileSync(path.join(root, "openapi-v3.json"), "utf8"));
const eventsSchema = JSON.parse(fs.readFileSync(path.join(root, "events.schema.json"), "utf8"));
const schemaSql = fs.readFileSync(path.join(root, "schema.sql"), "utf8");

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };

function resolveRef<T = Record<string, unknown>>(doc: Record<string, unknown>, ref: string): T {
  assert.ok(ref.startsWith("#/"), `local ref expected: ${ref}`);
  let current: unknown = doc;
  for (const part of ref.slice(2).split("/")) {
    current = (current as Record<string, unknown>)?.[part];
    assert.ok(current !== undefined, `unresolved ref ${ref}`);
  }
  return current as T;
}

function typeOk(value: unknown, type: string): boolean {
  switch (type) {
    case "object":
      return value !== null && typeof value === "object" && !Array.isArray(value);
    case "array":
      return Array.isArray(value);
    case "string":
      return typeof value === "string";
    case "integer":
      return typeof value === "number" && Number.isInteger(value);
    case "number":
      return typeof value === "number" && Number.isFinite(value);
    case "boolean":
      return typeof value === "boolean";
    case "null":
      return value === null;
    default:
      return false;
  }
}

function validate(schema: Record<string, unknown>, value: unknown, doc: Record<string, unknown>, at = "$"): string | null {
  if (typeof schema.$ref === "string") {
    return validate(resolveRef(doc, schema.$ref), value, doc, at);
  }
  if (schema.allOf) {
    for (const sub of schema.allOf as Record<string, unknown>[]) {
      const error = validate(sub, value, doc, at);
      if (error) return error;
    }
  }
  if (schema.if) {
    const matches = validate(schema.if as Record<string, unknown>, value, doc, at) === null;
    if (matches && schema.then) {
      const error = validate(schema.then as Record<string, unknown>, value, doc, at);
      if (error) return error;
    } else if (!matches && schema.else) {
      const error = validate(schema.else as Record<string, unknown>, value, doc, at);
      if (error) return error;
    }
  }
  if (schema.oneOf) {
    let matches = 0;
    for (const sub of schema.oneOf as Record<string, unknown>[]) {
      if (validate(sub, value, doc, at) === null) matches += 1;
    }
    if (matches !== 1) return `${at}: oneOf matched ${matches}`;
  }
  if (schema.anyOf) {
    let matches = 0;
    for (const sub of schema.anyOf as Record<string, unknown>[]) {
      if (validate(sub, value, doc, at) === null) matches += 1;
    }
    if (matches === 0) return `${at}: anyOf matched 0`;
  }
  if (schema.const !== undefined && JSON.stringify(value) !== JSON.stringify(schema.const)) {
    return `${at}: expected const ${JSON.stringify(schema.const)}`;
  }
  if (schema.enum && !(schema.enum as unknown[]).some((item) => JSON.stringify(item) === JSON.stringify(value))) {
    return `${at}: not in enum`;
  }
  if (schema.type) {
    const types = Array.isArray(schema.type) ? (schema.type as string[]) : [schema.type as string];
    if (!types.some((type) => typeOk(value, type))) return `${at}: expected type ${types.join("|")}`;
  }
  if (typeof value === "string") {
    if (typeof schema.minLength === "number" && value.length < schema.minLength) return `${at}: minLength`;
    if (typeof schema.pattern === "string" && !new RegExp(schema.pattern).test(value)) return `${at}: pattern`;
    if (schema.format === "date-time" && Number.isNaN(Date.parse(value))) return `${at}: date-time`;
  }
  if (typeof value === "number" && typeof schema.minimum === "number" && value < schema.minimum) return `${at}: minimum`;
  if (Array.isArray(value) && schema.items) {
    for (let index = 0; index < value.length; index += 1) {
      const error = validate(schema.items as Record<string, unknown>, value[index], doc, `${at}[${index}]`);
      if (error) return error;
    }
  }
  if (value !== null && typeof value === "object" && !Array.isArray(value)) {
    const obj = value as Record<string, unknown>;
    for (const key of (schema.required as string[] | undefined) ?? []) {
      if (!(key in obj)) return `${at}: missing required ${key}`;
    }
    const properties = (schema.properties as Record<string, Record<string, unknown>> | undefined) ?? {};
    if (schema.additionalProperties === false) {
      for (const key of Object.keys(obj)) {
        if (!(key in properties)) return `${at}: unexpected property ${key}`;
      }
    }
    for (const [key, sub] of Object.entries(properties)) {
      if (key in obj) {
        const error = validate(sub, obj[key], doc, `${at}.${key}`);
        if (error) return error;
      }
    }
  }
  return null;
}

function walk(node: unknown, visit: (value: Record<string, unknown>, path: string) => void, path = "$"): void {
  if (Array.isArray(node)) {
    node.forEach((item, index) => walk(item, visit, `${path}[${index}]`));
  } else if (node && typeof node === "object") {
    const obj = node as Record<string, unknown>;
    visit(obj, path);
    for (const [key, value] of Object.entries(obj)) walk(value, visit, `${path}.${key}`);
  }
}

function checkRefs(node: unknown): void {
  if (Array.isArray(node)) {
    for (const item of node) checkRefs(item);
  } else if (node && typeof node === "object") {
    const obj = node as Record<string, unknown>;
    if (typeof obj.$ref === "string") resolveRef(openapi, obj.$ref);
    for (const value of Object.values(obj)) checkRefs(value);
  }
}

test("OpenAPI has all spec paths, methods, path parameters and expected semantics", () => {
  assert.equal(openapi.openapi, "3.0.3");
  assert.ok(openapi.components.securitySchemes.bearerAuth);
  assert.deepEqual(openapi.security, [{ bearerAuth: [] }]);
  checkRefs(openapi);

  const expected: Record<string, string[]> = {
    "/v1/health": ["get"],
    "/v1/sessions": ["get", "post"],
    "/v1/sessions/{id}": ["get", "patch"],
    "/v1/sessions/{id}/tree": ["get"],
    "/v1/sessions/{id}/nodes/{nid}": ["get"],
    "/v1/sessions/{id}/fork": ["post"],
    "/v1/sessions/{id}/leaf": ["post"],
    "/v1/sessions/{id}/rollback": ["post"],
    "/v1/sessions/{id}/messages": ["post"],
    "/v1/turns/{tid}/cancel": ["post"],
    "/v1/events": ["get"],
    "/v1/turns/{tid}": ["get"],
    "/v1/approvals": ["get"],
    "/v1/approvals/{id}": ["post"],
    "/v1/configs": ["get", "post"],
    "/v1/configs/{id}": ["get"],
    "/v1/configs/{id}/diff": ["get"],
    "/v1/configs/{id}/apply": ["post"],
    "/v1/workspaces/{id}/versions": ["get"],
    "/v1/workspaces/{id}/snapshots": ["post"],
    "/v1/workspaces/{id}/recover": ["post"],
    "/v1/memories": ["get"],
    "/v1/memories/search": ["get"],
    "/v1/memories/consolidate": ["post"],
    "/v1/mcp/servers": ["get"],
    "/v1/mcp/servers/{id}": ["put"],
    "/v1/mcp/servers/{id}/reconnect": ["post"],
    "/v1/tools": ["get"],
    "/v1/permissions/rules": ["get"],
  };
  const actualPaths = Object.keys(openapi.paths).sort();
  assert.deepEqual(actualPaths, Object.keys(expected).sort());
  assert.equal(openapi.paths["/v1/mcp-servers"], undefined);
  assert.ok(openapi.paths["/v1/approvals/{id}"].post);

  const operationIds = new Set<string>();
  for (const [route, methods] of Object.entries(expected)) {
    const pathItem = openapi.paths[route];
    assert.deepEqual(Object.keys(pathItem).filter((key) => key !== "parameters").sort(), [...methods].sort(), route);
    const templateVars = [...route.matchAll(/\{([^}]+)\}/g)].map((match) => match[1]);
    const declared = new Map<string, Record<string, unknown>>();
    for (const param of (pathItem.parameters as Record<string, unknown>[] | undefined) ?? []) {
      const resolved = typeof param.$ref === "string" ? resolveRef(openapi, param.$ref) : param;
      if (resolved.in === "path") declared.set(resolved.name as string, resolved);
    }
    for (const method of methods) {
      const operation = pathItem[method];
      assert.ok(operation.summary, `${method} ${route} summary`);
      assert.ok(operation.responses && Object.keys(operation.responses).length > 0, `${method} ${route} responses`);
      if (operation.operationId) {
        assert.ok(!operationIds.has(operation.operationId), `duplicate operationId ${operation.operationId}`);
        operationIds.add(operation.operationId);
      }
      const opParams = new Map(declared);
      for (const param of (operation.parameters as Record<string, unknown>[] | undefined) ?? []) {
        const resolved = typeof param.$ref === "string" ? resolveRef(openapi, param.$ref) : param;
        if (resolved.in === "path") opParams.set(resolved.name as string, resolved);
      }
      for (const variable of templateVars) {
        const param = opParams.get(variable);
        assert.ok(param, `${method} ${route} missing path parameter ${variable}`);
        assert.equal(param.required, true, `${method} ${route} ${variable} required`);
        assert.equal((param.schema as Record<string, unknown>).type, "string");
      }
      if (method === "post" || method === "patch" || method === "put") {
        assert.ok(operation.requestBody, `${method} ${route} requestBody`);
      }
    }
  }

  const ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV";
  const ULID_PATTERN = "^[0-9A-HJKMNP-TV-Z]{26}$";
  const approvals = openapi.paths["/v1/approvals/{id}"].post;
  const approvalBody = approvals.requestBody.content["application/json"].schema;
  assert.ok(Array.isArray(approvalBody.oneOf) && approvalBody.oneOf.length === 3);
  const validateApproval = (body: unknown) => validate(approvalBody, body, openapi);
  assert.equal(validateApproval({ request_id: ULID, decision: "once" }), null);
  assert.ok(validateApproval({ request_id: "r", decision: "once" }));
  assert.ok(validateApproval({ request_id: ULID, decision: "once", rule: { resource: "x" } }));
  assert.equal(validateApproval({ request_id: ULID, decision: "reject" }), null);
  assert.ok(validateApproval({ request_id: ULID, decision: "reject", rule: {} }));
  assert.equal(validateApproval({ request_id: ULID, decision: "always", rule: { resource: "x", scope: "session" } }), null);
  assert.ok(validateApproval({ request_id: ULID, decision: "always", rule: { scope: "project" } }));
  assert.ok(validateApproval({ request_id: ULID, decision: "bogus" }));
  assert.ok(approvals.responses["404"]);
  assert.ok(approvals.responses["409"]);
  assert.ok(approvals.responses["400"]);

  const rollbackSchema = openapi.paths["/v1/sessions/{id}/rollback"].post.requestBody.content["application/json"].schema;
  const validateRollback = (body: unknown) => validate(rollbackSchema, body, openapi);
  assert.equal(validateRollback({ request_id: ULID, targets: { session: true, config: true, files: false } }), null);
  assert.equal(validateRollback({ targets: { session: false, config: false, files: true } }), null);
  assert.equal(validateRollback({ request_id: ULID, targets: { session: true, config: false, files: false } }), null);
  assert.ok(validateRollback({ request_id: ULID, targets: { session: false, config: false, files: false } }));
  assert.ok(validateRollback({ request_id: ULID, targets: { session: true, config: false } }));
  assert.ok(validateRollback({ request_id: ULID, targets: { session: true, config: false, files: false, extra: true } }));
  assert.ok(validateRollback({ request_id: ULID, targets: { session: "yes", config: false, files: false } }));
  assert.ok(validateRollback({ request_id: "r", targets: { session: true, config: false, files: false } }));
  assert.ok(validateRollback({ request_id: ULID }));

  const mutations: Array<[string, string]> = [];
  let requestIdSchemas = 0;
  for (const [route, item] of Object.entries(openapi.paths)) {
    for (const method of ["post", "patch", "put"]) {
      if (!(item as Record<string, unknown>)[method]) continue;
      mutations.push([route, method]);
      const operation = (item as Record<string, Record<string, unknown>>)[method];
      const params = [
        ...(((item as Record<string, unknown>).parameters as Record<string, unknown>[] | undefined) ?? []),
        ...((operation.parameters as Record<string, unknown>[] | undefined) ?? []),
      ];
      const header = params.find((param) => param.name === "Idempotency-Key" && param.in === "header") as
        | Record<string, Record<string, unknown>>
        | undefined;
      assert.ok(header, `${method} ${route} header`);
      assert.equal(header.schema.pattern, ULID_PATTERN, `${method} ${route} header ULID`);
      assert.ok(operation.responses["400"], `${method} ${route} 400`);
      assert.ok(operation.responses["409"], `${method} ${route} 409`);
      const okResponse = operation.responses["200"];
      assert.ok(okResponse.headers?.["Idempotent-Replay"], `${method} ${route} replay header`);
      const bodySchema = operation.requestBody.content["application/json"].schema;
      assert.ok(
        typeof bodySchema.description === "string" &&
          bodySchema.description.includes("request_id") &&
          bodySchema.description.includes("Idempotency-Key"),
        `${method} ${route} header/body either-or note`,
      );
      walk(bodySchema, (node, path) => {
        const properties = node.properties as Record<string, Record<string, unknown>> | undefined;
        if (properties?.request_id) {
          requestIdSchemas += 1;
          assert.equal(properties.request_id.pattern, ULID_PATTERN, `${method} ${route} ${path} ULID`);
          assert.ok(!(node.required ?? []).includes("request_id"), `${method} ${route} body must allow header-only idempotency`);
        }
      });
    }
  }
  assert.ok(mutations.length >= 14);
  assert.ok(requestIdSchemas >= mutations.length);
  const createSessionSchema = openapi.paths["/v1/sessions"].post.requestBody.content["application/json"].schema;
  assert.equal(validate(createSessionSchema, { request_id: ULID }, openapi), null);
  assert.ok(validate(createSessionSchema, { request_id: "r" }, openapi));
  assert.ok(validate(createSessionSchema, { request_id: "01ARZ3NDEKTSV4RRFFQ69G5FAI" }, openapi));
  assert.ok(validate(createSessionSchema, { request_id: "01ARZ3NDEKTSV4RRFFQ69G5F" }, openapi));
  assert.ok(validate(createSessionSchema, { request_id: "01arz3ndektsv4rrffq69g5fav" }, openapi));
  walk(openapi, (node, path) => {
    if (Array.isArray(node.required)) {
      assert.ok(node.required.length > 0, `${path} required must be non-empty`);
    }
  });

  const events = openapi.paths["/v1/events"].get;
  const params = events.parameters as Record<string, unknown>[];
  assert.ok(params.some((param) => param.name === "since" && param.in === "query"));
  assert.ok(params.some((param) => param.name === "Last-Event-ID" && param.in === "header"));
  assert.ok(events.responses["200"].content["text/event-stream"]);
  assert.ok(events.responses["410"]);
  const goneSchema = events.responses["410"].content["application/json"].schema;
  assert.equal(validate(goneSchema, { error: { code: "gone", message: "resync" }, min_seq: 5 }, openapi), null);
  assert.ok(validate(goneSchema, { error: { error: { code: "gone", message: "resync" } }, min_seq: 5 }, openapi));
  assert.ok(validate(goneSchema, { error: { code: "gone", message: "resync" } }, openapi));

  const snapshots = openapi.paths["/v1/workspaces/{id}/snapshots"].post;
  assert.ok(snapshots.requestBody);
  const permissionsGet = openapi.paths["/v1/permissions/rules"].get;
  const rulesSchema = permissionsGet.responses["200"].content["application/json"].schema;
  const ruleItem = rulesSchema.properties.rules.items;
  assert.deepEqual(ruleItem.properties.scope.enum, ["global", "project", "session"]);
  assert.equal(ruleItem.properties.order.type, "integer");
  const baseRule = {
    id: "r1",
    action: "fs.read",
    resource: "workspace:*",
    effect: "allow",
    scope: "session",
    order: 1,
  };
  assert.equal(validate(ruleItem, { ...baseRule, session_id: "s1", expires_at: "2026-12-30T00:00:00Z", workspace: "/tmp/ws" }, openapi), null);
  assert.ok(validate(ruleItem, baseRule, openapi));
  assert.ok(validate(ruleItem, { ...baseRule, workspace: "/tmp/ws" }, openapi));
  assert.ok(validate(ruleItem, { ...baseRule, session_id: "s1", workspace: "/tmp/ws" }, openapi));
  assert.equal(validate(ruleItem, { ...baseRule, scope: "global" }, openapi), null);
  assert.ok(validate(ruleItem, { ...baseRule, order: 1.5 }, openapi));
});

test("events schema enforces spec persisted event set, required payloads and completed redaction", () => {
  const expectedTypes = [
    "turn.started",
    "message.completed",
    "tool.call",
    "tool.approval_required",
    "tool.result",
    "turn.completed",
    "turn.failed",
    "turn.cancelled",
    "fork.created",
    "rollback.applied",
    "config.applied",
    "memory.written",
  ];
  assert.deepEqual([...eventsSchema.properties.type.enum].sort(), [...expectedTypes].sort());
  for (const removed of ["message.persisted", "approval.decided", "memory.consolidated", "error"]) {
    assert.ok(!eventsSchema.properties.type.enum.includes(removed), removed);
  }
  assert.ok(eventsSchema.required.includes("redacted"));
  assert.equal(eventsSchema.properties.redacted.const, true);

  const now = "2026-12-29T00:00:00Z";
  const validPayloads: Record<string, Record<string, Json>> = {
    "turn.started": { turn_id: "t1", node_id: "n1", config_id: "c1" },
    "message.completed": { message_id: "m1", node_id: "n1", usage_id: "u1" },
    "tool.call": { tool_call_id: "tc1", name: "read", tier: "read", input_digest: "sha256:abc" },
    "tool.approval_required": { approval_id: "a1", action: "fs.write", resource: "workspace:a.txt", preview: "write a.txt" },
    "tool.result": { tool_call_id: "tc1", status: "ok", exit_code: 0, output_preview: "ok", output_ref: "blob:1" },
    "turn.completed": { turn_id: "t1", usage: {}, node_id: "n1" },
    "turn.failed": { turn_id: "t1", code: "provider_error", message: "failed" },
    "turn.cancelled": { turn_id: "t1" },
    "fork.created": { session_id: "s2", from_session_id: "s1", boundary_node_id: "n1" },
    "rollback.applied": {
      targets: { session: true, config: true, files: false },
      snapshot_id: "snap1",
      generation: 2,
      files_restored: 1,
    },
    "config.applied": { session_id: "s1", config_id: "c2", from_config_id: "c1" },
    "memory.written": { scope: "project", path: "memory.md", id: "mem1", action: "write" },
  };
  const requiredByType: Record<string, string[]> = {};
  for (const branch of eventsSchema.allOf as Record<string, unknown>[]) {
    const type = branch.if.properties.type.const as string;
    requiredByType[type] = branch.then.properties.payload.required as string[];
  }
  for (const type of expectedTypes) {
    const event = { seq: 1, type, created_at: now, payload: validPayloads[type], redacted: true };
    assert.equal(validate(eventsSchema, event, eventsSchema), null, type);
    const required = Object.keys(validPayloads[type]);
    assert.deepEqual([...requiredByType[type]].sort(), [...required].sort(), `${type} required fields`);
    for (const key of required) {
      const missing = { ...validPayloads[type] };
      delete missing[key];
      const bad = { ...event, payload: missing };
      assert.ok(validate(eventsSchema, bad, eventsSchema), `${type} missing ${key} should fail`);
    }
  }
  const rollbackBase = { seq: 1, type: "rollback.applied", created_at: now, redacted: true };
  assert.ok(
    validate(
      eventsSchema,
      {
        ...rollbackBase,
        payload: { ...validPayloads["rollback.applied"], targets: { session: false, config: false, files: false } },
      },
      eventsSchema,
    ),
    "rollback targets must select at least one target",
  );
  assert.ok(
    validate(
      eventsSchema,
      {
        ...rollbackBase,
        payload: { ...validPayloads["rollback.applied"], targets: { session: true, config: false } },
      },
      eventsSchema,
    ),
    "rollback targets must include all three target fields",
  );
  const base = { seq: 1, type: "turn.cancelled", created_at: now, payload: { turn_id: "t1" } };
  assert.ok(validate(eventsSchema, base, eventsSchema), "missing redacted must fail");
  assert.ok(validate(eventsSchema, { ...base, redacted: false }, eventsSchema), "redacted=false must fail");
  assert.ok(validate(eventsSchema, { ...base, redacted: true, type: "message.persisted" }, eventsSchema), "unknown type must fail");
  assert.ok(validate(eventsSchema, { ...base, redacted: true, payload: "raw" }, eventsSchema), "non-object payload must fail");
  assert.ok(validate(eventsSchema, { ...base, redacted: true, extra: 1 }, eventsSchema), "extra envelope field must fail");
  assert.ok(validate(eventsSchema, { ...base, redacted: true, seq: 0 }, eventsSchema), "seq minimum must fail");
});

function freshDb(): DatabaseSync {
  const db = new DatabaseSync(":memory:");
  db.exec(schemaSql);
  db.prepare("INSERT INTO workspaces(id, state_root, kernel_state_id, created_at) VALUES (?,?,?,?)").run(
    "w1", "/tmp/ws-synthetic", "ks1", "2026-12-29T00:00:00Z",
  );
  for (const id of ["s1", "s2"]) {
    db.prepare("INSERT INTO sessions(id, workspace_id, generation, created_at, updated_at) VALUES (?,?,?,?,?)").run(
      id, "w1", 0, "2026-12-29T00:00:00Z", "2026-12-29T00:00:00Z",
    );
  }
  return db;
}

function insertApproval(db: DatabaseSync, overrides: Record<string, unknown> = {}): void {
  const row: Record<string, unknown> = {
    id: "a1",
    request_id: "req-1",
    tool_call_id: "call-1",
    action: "fs.read",
    resource: "notes.md",
    status: "pending",
    decision: null,
    payload_fingerprint: "0".repeat(64),
    payload_preview_json: "{}",
    created_at: "2026-12-29T00:00:00Z",
    expires_at: "2026-12-30T00:00:00Z",
    decided_at: null,
    saved_rule_id: null,
    allowed_tool_call_id: null,
    session_id: "s1",
    ...overrides,
  };
  const keys = Object.keys(row);
  db.prepare(
    `INSERT INTO approvals(${keys.join(",")}) VALUES (${keys.map(() => "?").join(",")})`,
  ).run(...(Object.values(row) as (string | number | null)[]));
}

test("SQLite schema applies and keeps FTS5 trigram behavior", () => {
  const db = freshDb();
  db.prepare("INSERT INTO memories(id, content, created_at) VALUES (?, ?, ?)").run(
    "m1", "南开大学计算机", "2026-12-29T00:00:00Z",
  );
  const row = db.prepare("SELECT count(*) AS n FROM memories_fts WHERE memories_fts MATCH ?").get("南开大学") as { n: number };
  assert.equal(row.n, 1);
  db.prepare("INSERT INTO memories(id, content, created_at) VALUES (?, ?, ?)").run(
    "m2", "hello world", "2026-12-29T00:00:01Z",
  );
  const updated = db.prepare("UPDATE memories SET content = ? WHERE id = ?").run("深度学习", "m2");
  assert.equal(Number(updated.changes), 1);
  const row2 = db.prepare("SELECT count(*) AS n FROM memories_fts WHERE memories_fts MATCH ?").get("深度学习") as { n: number };
  assert.equal(row2.n, 1);
  db.prepare("DELETE FROM memories WHERE id = ?").run("m2");
  const row3 = db.prepare("SELECT count(*) AS n FROM memories_fts WHERE memories_fts MATCH ?").get("深度学习") as { n: number };
  assert.equal(row3.n, 0);
});

test("SQLite approvals constraints reject illegal terminal states and NULL bypasses", () => {
  const db = freshDb();
  insertApproval(db);
  insertApproval(db, {
    id: "a2",
    request_id: "req-2",
    status: "once",
    decision: "once",
    decided_at: "2026-12-29T00:01:00Z",
    allowed_tool_call_id: "call-1",
  });
  db.exec("BEGIN");
  insertApproval(db, {
    id: "a3",
    request_id: "req-3",
    status: "always",
    decision: "always",
    decided_at: "2026-12-29T00:02:00Z",
    saved_rule_id: "saved-req-3",
  });
  db.prepare(
    "INSERT INTO saved_rules(id, approval_id, session_id, workspace, action, resource, effect, scope, expires_at, rule_order, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
  ).run("saved-req-3", "a3", "s1", "/tmp/ws-synthetic", "fs.read", "notes.md", "allow", "session", "2026-12-30T00:00:00Z", 1, "2026-12-29T00:02:00Z");
  db.exec("COMMIT");
  insertApproval(db, {
    id: "a4",
    request_id: "req-4",
    status: "reject",
    decision: "reject",
    decided_at: "2026-12-29T00:03:00Z",
  });

  const invalid: Record<string, unknown>[] = [
    { status: "always", decision: null },
    { status: "timeout", decision: null },
    { status: "cancelled", decision: null },
    { status: "once", decision: null },
    { status: "pending", decision: "once", decided_at: "2026-12-29T00:01:00Z" },
    { status: "pending", decided_at: "2026-12-29T00:01:00Z" },
    { status: "once", decision: "always" },
    { status: "once", decision: "once", decided_at: "2026-12-29T00:01:00Z" },
    { status: "once", decision: "once", decided_at: "2026-12-29T00:01:00Z", allowed_tool_call_id: "other-call" },
    { status: "once", decision: "once", allowed_tool_call_id: "call-1" },
    { status: "once", decision: "once", decided_at: "2026-12-31T00:00:00Z", allowed_tool_call_id: "call-1" },
    { status: "timeout", decision: "timeout", decided_at: "2026-12-29T00:01:00Z" },
    { status: "always", decision: "always", decided_at: "2026-12-29T00:01:00Z" },
    { status: "always", decision: "always", saved_rule_id: "saved-req-3" },
    { status: "reject", decision: "reject", decided_at: "2026-12-29T00:01:00Z", saved_rule_id: "saved-req-3" },
    { status: "reject", decision: "reject", decided_at: "2026-12-29T00:01:00Z", allowed_tool_call_id: "call-1" },
    { status: "bogus", decision: "bogus" },
    { session_id: null },
    { expires_at: null },
    { created_at: null },
    { payload_preview_json: null },
  ];
  invalid.forEach((override, index) => {
    assert.throws(
      () => insertApproval(db, { id: `bad-${index}`, request_id: `bad-req-${index}`, ...override }),
      /constraint|NOT NULL/i,
      JSON.stringify(override),
    );
  });
});

test("SQLite saved_rules enforces session identity/expiry and valid scopes", () => {
  const db = freshDb();
  const insertRule = (overrides: Record<string, unknown> = {}): void => {
    const row: Record<string, unknown> = {
      id: `rule-${Math.random()}`,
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
      ...overrides,
    };
    const keys = Object.keys(row);
    db.prepare(`INSERT INTO saved_rules(${keys.join(",")}) VALUES (${keys.map(() => "?").join(",")})`).run(
      ...(Object.values(row) as (string | number | null)[]),
    );
  };
  insertRule();
  insertRule({ scope: "global", session_id: null, workspace: null, expires_at: null });
  insertRule({ scope: "project", session_id: "s1", workspace: "/tmp/ws-synthetic", expires_at: null });
  for (const bad of [
    { scope: "session", session_id: null },
    { scope: "session", expires_at: null },
    { scope: "session", workspace: null },
    { scope: "session", workspace: "/tmp/wrong" },
    { scope: "user" },
    { effect: "bogus" },
    { network_allowlisted: 2 },
    { rule_order: -1 },
    { rule_order: 1.5 },
  ]) {
    assert.throws(() => insertRule(bad), /constraint|NOT NULL/i, JSON.stringify(bad));
  }
});

test("SQLite approval-linked saved_rules bind allow/session/action/TTL semantics", () => {
  const baseApproval = {
    id: "a1",
    request_id: "req-1",
    tool_call_id: "call-1",
    action: "fs.read",
    resource: "notes.md",
    session_id: "s1",
    status: "always",
    decision: "always",
    created_at: "2026-12-29T00:00:00Z",
    expires_at: "2026-12-30T00:00:00Z",
    decided_at: "2026-12-29T00:01:00Z",
    saved_rule_id: "rule-1",
  };
  const baseRule = {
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
    created_at: "2026-12-29T00:01:00Z",
  };
  const attemptRule = (overrides: Record<string, unknown>): Error | null => {
    const db = freshDb();
    try {
      db.exec("BEGIN");
      try {
        insertApproval(db, baseApproval);
        const row = { ...baseRule, ...overrides };
        const keys = Object.keys(row);
        db.prepare(`INSERT INTO saved_rules(${keys.join(",")}) VALUES (${keys.map(() => "?").join(",")})`).run(
          ...(Object.values(row) as (string | number | null)[]),
        );
        db.exec("COMMIT");
        return null;
      } catch (error) {
        db.exec("ROLLBACK");
        return error as Error;
      }
    } finally {
      db.close();
    }
  };
  assert.equal(attemptRule({}), null);
  const failures: Array<[string, Record<string, unknown>, RegExp]> = [
    ["effect deny", { effect: "deny" }, /approval-linked saved rule must be allow and session/],
    ["scope project", { scope: "project" }, /approval-linked saved rule must be allow and session/],
    ["action mismatch", { action: "fs.write" }, /approval-linked saved rule action must match approval action/],
    ["expires null", { expires_at: null }, /approval-linked saved rule expires_at must be within 24h/],
    ["expires at decision", { expires_at: "2026-12-29T00:01:00Z" }, /approval-linked saved rule expires_at must be within 24h/],
    [
      "expires beyond 24h",
      { expires_at: "2026-12-30T00:01:00.001Z" },
      /approval-linked saved rule expires_at must be within 24h/,
    ],
    ["expires malformed", { expires_at: "not-a-time" }, /approval-linked saved rule expires_at must be within 24h/],
  ];
  for (const [name, overrides, expected] of failures) {
    const error = attemptRule(overrides);
    assert.ok(error, name);
    assert.match(error!.message, expected, `${name}: ${error!.message}`);
  }

  // Rules without approval provenance still allow ordinary global/project shapes.
  const db = freshDb();
  try {
    db.prepare(
      "INSERT INTO saved_rules(id, approval_id, session_id, workspace, action, resource, effect, scope, expires_at, rule_order, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
    ).run("global-deny", null, null, null, "fs.read", "workspace:.env", "deny", "global", null, 0, "2026-12-29T00:00:00Z");
    db.prepare(
      "INSERT INTO saved_rules(id, approval_id, session_id, workspace, action, resource, effect, scope, expires_at, rule_order, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
    ).run("project-ask", null, "s1", "/tmp/ws-synthetic", "fs.write", "workspace:notes.md", "ask", "project", null, 1, "2026-12-29T00:00:00Z");
    const count = db.prepare("SELECT count(*) AS n FROM saved_rules").get() as { n: number };
    assert.equal(count.n, 2);
  } finally {
    db.close();
  }
});

test("SQLite events seq is globally unique, monotonic and immutable", () => {
  const db = freshDb();
  const insertEvent = (id: string, session: string | null, seq: number | string, type = "turn.cancelled"): void => {
    db.prepare(
      "INSERT INTO events(id, session_id, seq, type, payload_json, created_at) VALUES (?,?,?,?,?,?)",
    ).run(id, session, seq, type, "{}", "2026-12-29T00:00:00Z");
  };
  insertEvent("e1", "s1", 1);
  insertEvent("e2", "s2", 2);
  assert.throws(() => insertEvent("e3", "s2", 2), /constraint|monotonic/i);
  assert.throws(() => insertEvent("e4", "s1", 1), /constraint|monotonic/i);
  assert.throws(() => insertEvent("e5", "s1", 0), /constraint|monotonic/i);
  insertEvent("e6", null, 3);
  assert.throws(() => db.prepare("UPDATE events SET seq = 4 WHERE id = 'e6'").run(), /immutable|constraint/i);
  assert.throws(() => insertEvent("e7", "s1", 1.5), /constraint|monotonic|integer/i);
  assert.throws(() => insertEvent("e8", "s1", "zz"), /constraint|monotonic|integer/i);
  db.exec("DELETE FROM events");
  assert.throws(() => insertEvent("e9", "s1", 1), /constraint|monotonic/i);
  insertEvent("e10", "s1", 4);
});
