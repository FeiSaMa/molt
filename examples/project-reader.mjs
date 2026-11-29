#!/usr/bin/env node

import { spawnSync } from "node:child_process";
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { isAbsolute, relative, resolve, sep } from "node:path";
import { pathToFileURL } from "node:url";

function isInside(root, candidate) {
  const path = relative(root, candidate);
  return path === "" || (path !== ".." && !path.startsWith(`..${sep}`) && !isAbsolute(path));
}

function isStrictlyInside(root, candidate) {
  return candidate !== root && isInside(root, candidate);
}

function isSafeRelativePosixPath(file) {
  if (typeof file !== "string" || file.length === 0 || file.includes("\\") || /[\u0000-\u001f\u007f-\u009f]/u.test(file)) {
    return false;
  }
  if (isAbsolute(file)) return false;
  const parts = file.split("/");
  return parts.every((part) => part.length > 0 && part !== "." && part !== "..");
}

export function readPinnedProject(moltBin, configPath, requestedFiles) {
  if (typeof moltBin !== "string" || moltBin.length === 0) {
    throw new TypeError("moltBin must be a non-empty executable path");
  }

  const absoluteConfig = resolve(configPath);
  const config = JSON.parse(readFileSync(absoluteConfig, "utf8"));
  if (config === null || typeof config !== "object") {
    throw new TypeError("project config must be an object");
  }
  if (typeof config.workspace !== "string" || config.workspace.length === 0) {
    throw new TypeError("project config must contain a workspace path");
  }
  if (typeof config.exports !== "string" || config.exports.length === 0) {
    throw new TypeError("project config must contain an exports path");
  }
  let workspace;
  let exportsRoot;
  try {
    workspace = realpathSync(resolve(absoluteConfig, "..", config.workspace));
    exportsRoot = realpathSync(resolve(absoluteConfig, "..", config.exports));
  } catch (error) {
    throw new Error(`project config paths must resolve: ${error instanceof Error ? error.message : String(error)}`);
  }
  if (!Array.isArray(config.files) || config.files.length === 0 || !config.files.every(isSafeRelativePosixPath)) {
    throw new TypeError("project config must contain a files array of relative paths");
  }

  const files = requestedFiles ?? config.files;
  if (!Array.isArray(files) || files.length === 0) {
    throw new TypeError("at least one project file must be selected");
  }
  for (const file of files) {
    if (!isSafeRelativePosixPath(file) || !config.files.includes(file)) {
      throw new Error(`file is not listed in project config: ${file}`);
    }
  }

  const result = spawnSync(
    moltBin,
    ["project", "--config", absoluteConfig, "read-tree"],
    { encoding: "utf8", timeout: 15_000, maxBuffer: 1024 * 1024 },
  );
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(result.stderr.trim() || `molt exited with status ${result.status}`);
  }

  const pin = JSON.parse(result.stdout);
  if (pin === null || typeof pin !== "object" || pin.contract !== "molt.workspace-reader/1"
      || typeof pin.snapshot !== "string" || pin.snapshot.length === 0
      || typeof pin.tree !== "string" || !isAbsolute(pin.tree)) {
    throw new TypeError("molt project read-tree returned an invalid pin");
  }

  // These checks assume the export tree is not modified during reading; v1 does not guarantee race-free access.
  const treeStat = lstatSync(pin.tree);
  if (!treeStat.isDirectory() || treeStat.isSymbolicLink()) {
    throw new Error("pinned tree must be a non-symlink directory");
  }
  const tree = realpathSync(pin.tree);
  if (!isStrictlyInside(exportsRoot, tree) || isInside(workspace, tree)) {
    throw new Error("pinned tree is outside the configured export boundary");
  }

  const contents = Object.create(null);
  for (const file of files) {
    const parts = file.split("/");
    let parent = tree;
    for (const part of parts.slice(0, -1)) {
      parent = resolve(parent, part);
      const parentStat = lstatSync(parent);
      if (!parentStat.isDirectory() || parentStat.isSymbolicLink()) {
        throw new Error(`project path contains a non-directory or symlink: ${file}`);
      }
    }

    const target = resolve(parent, parts.at(-1));
    if (!isStrictlyInside(tree, target)) throw new Error(`project file escapes pinned tree: ${file}`);
    const stat = lstatSync(target);
    if (!stat.isFile() || stat.isSymbolicLink()) {
      throw new Error(`project file is not a regular file in the pinned tree: ${file}`);
    }
    const actual = realpathSync(target);
    if (!isStrictlyInside(tree, actual)) {
      throw new Error(`project file is not a regular file in the pinned tree: ${file}`);
    }
    contents[file] = readFileSync(actual, "utf8");
  }

  return { snapshot: pin.snapshot, tree, files: contents };
}

function main() {
  const [moltBin, configPath, ...files] = process.argv.slice(2);
  if (!moltBin || !configPath) {
    console.error("Usage: node examples/project-reader.mjs /path/to/molt project.json [relative-file ...]");
    process.exitCode = 2;
    return;
  }

  try {
    const pin = readPinnedProject(moltBin, configPath, files.length ? files : undefined);
    process.stdout.write(`${JSON.stringify(pin, null, 2)}\n`);
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) main();
