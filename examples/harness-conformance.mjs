#!/usr/bin/env node
import { spawnSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';

function fail(message) {
  process.stderr.write(`harness-conformance.mjs: ${message}\n`);
  process.exit(1);
}

if (process.argv.length !== 4) {
  fail('usage: harness-conformance.mjs <molt-bin> <project-config>');
}

const moltBin = process.argv[2];
const config = path.resolve(process.argv[3]);
const configDir = path.dirname(config);
const projectConfig = JSON.parse(readFileSync(config, 'utf8'));
if (typeof projectConfig.workspace !== 'string') {
  fail('project config must contain a workspace string');
}
const workspace = path.resolve(configDir, projectConfig.workspace);
const stateContent = 'synthetic harness state\n';
const unsavedContent = 'unsaved harness state\n';

function run(args) {
  const result = spawnSync(moltBin, args, { encoding: 'utf8' });
  if (result.error) {
    fail(result.error.message);
  }
  if (result.status !== 0) {
    process.stderr.write(result.stderr || `command exited ${result.status}\n`);
    process.exit(result.status || 1);
  }
  return result.stdout;
}

function json(args) {
  try {
    return JSON.parse(run(args));
  } catch (error) {
    fail(`command returned invalid JSON: ${error.message}`);
  }
}

const moltVersion = run(['--version']).trim();
let result = json(['project', '--config', config, 'begin']);
writeFileSync(path.join(result.edit, 'harness-state.json'), stateContent);

const commit = json([
  'project', '--config', config, 'save',
  '--reason', 'synthetic harness state',
  '--reason-source', 'harness-conformance',
]);
const read = json(['project', '--config', config, 'read-tree']);
const readContent = readFileSync(path.join(read.tree, 'harness-state.json'), 'utf8');
if (readContent !== stateContent) {
  fail('read-tree content did not match the synthetic state');
}

result = json(['project', '--config', config, 'begin']);
writeFileSync(path.join(result.edit, 'harness-state.json'), unsavedContent);
const stale = spawnSync(moltBin, [
  'version', '--workspace', workspace, 'branch', 'harness-stale', result.head,
  '--expect-generation', String(result.generation),
], { encoding: 'utf8' });
if (stale.error) {
  fail(stale.error.message);
}
if (stale.status !== 0) {
  process.stderr.write(stale.stderr);
  process.exit(stale.status || 1);
}

const staleSave = spawnSync(moltBin, [
  'project', '--config', config, 'save',
  '--reason', 'synthetic harness state',
  '--reason-source', 'harness-conformance',
], { encoding: 'utf8' });
const staleDiagnostic = staleSave.stderr.trim().split('\n')[0] || '';
if (staleSave.status !== 3 || !staleSave.stderr.includes('stale generation')) {
  process.stderr.write(staleSave.stderr || `stale save exited ${staleSave.status}\n`);
  process.exit(1);
}
const staleEditContent = readFileSync(path.join(result.edit, 'harness-state.json'), 'utf8');
if (staleEditContent !== unsavedContent) {
  fail('stale save did not preserve the later unsaved bytes');
}

const recovered = json(['project', '--config', config, 'recover']);
const recoverEditContent = readFileSync(path.join(result.edit, 'harness-state.json'), 'utf8');
if (recoverEditContent !== unsavedContent) {
  fail('recover did not preserve the later unsaved bytes');
}
const record = {
  harness: 'node',
  molt_version: moltVersion,
  contract: read.contract,
  read_snapshot: read.snapshot,
  read_content: readContent,
  commit_snapshot: commit.snapshot,
  commit_generation: commit.current.generation,
  commit_event: commit.event,
  stale_exit: staleSave.status,
  stale_diagnostic: staleDiagnostic,
  stale_edit_content: staleEditContent,
  recover_edit_content: recoverEditContent,
  recover_generation: recovered.current.generation,
};
process.stdout.write(`${JSON.stringify(record)}\n`);
