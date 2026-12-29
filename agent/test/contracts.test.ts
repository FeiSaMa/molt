import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "contracts");

test("contracts parse and schema applies on Node 24 node:sqlite (FTS5 trigram)", () => {
  const openapi = JSON.parse(fs.readFileSync(path.join(root, "openapi-v3.json"), "utf8"));
  assert.equal(openapi.openapi, "3.0.3");
  assert.ok(openapi.paths["/v1/approvals/{approval_id}"]);
  const events = JSON.parse(fs.readFileSync(path.join(root, "events.schema.json"), "utf8"));
  assert.ok(events.properties.type.enum.includes("tool.approval_required"));

  const db = new DatabaseSync(":memory:");
  db.exec(fs.readFileSync(path.join(root, "schema.sql"), "utf8"));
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
});
