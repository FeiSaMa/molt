import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

export function makeWorkspace(prefix = "molt-perm-"): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  fs.writeFileSync(path.join(root, "notes.md"), "ok\n");
  fs.mkdirSync(path.join(root, "src"), { recursive: true });
  fs.writeFileSync(path.join(root, "src", "app.txt"), "app\n");
  return root;
}

export function removeAll(...roots: (string | undefined)[]): void {
  for (const root of roots) {
    if (root) fs.rmSync(root, { recursive: true, force: true });
  }
}

/** Full filesystem tree digest: relative path, entry type, mode, and content/target. */
export function treeDigest(root: string): string {
  const entries: string[] = [];
  const walk = (dir: string, rel: string): void => {
    const names = fs.readdirSync(dir).sort();
    for (const name of names) {
      const abs = path.join(dir, name);
      const childRel = rel ? `${rel}/${name}` : name;
      const lstat = fs.lstatSync(abs);
      const mode = (lstat.mode & 0o7777).toString(8);
      if (lstat.isSymbolicLink()) {
        entries.push(`L ${childRel} ${mode} ${fs.readlinkSync(abs)}`);
      } else if (lstat.isDirectory()) {
        entries.push(`D ${childRel} ${mode}`);
        walk(abs, childRel);
      } else if (lstat.isFile()) {
        const digest = crypto.createHash("sha256").update(fs.readFileSync(abs)).digest("hex");
        entries.push(`F ${childRel} ${mode} ${lstat.size} ${digest}`);
      } else {
        entries.push(`O ${childRel} ${mode}`);
      }
    }
  };
  walk(root, "");
  return crypto.createHash("sha256").update(entries.join("\n")).digest("hex");
}
