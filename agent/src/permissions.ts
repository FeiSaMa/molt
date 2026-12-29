import fs from "node:fs";
import path from "node:path";
import { domainToASCII, domainToUnicode } from "node:url";

export type Effect = "allow" | "deny" | "ask";
export type ApprovalDecision = "once" | "always" | "reject" | "timeout" | "cancelled";
export type Scope = "global" | "project" | "session";

export const ACTIONS = [
  "fs.read",
  "fs.write",
  "proc.exec",
  "net.fetch",
  "mcp.call",
  "agent.spawn",
  "memory.write",
  "config.apply",
  "workspace.rollback",
] as const;

const ACTION_SET = new Set<string>(ACTIONS);
const FS_ACTIONS = new Set<string>(["fs.read", "fs.write"]);
const RESTRICTED_ACTIONS = new Set<string>(["net.fetch", "mcp.call"]);
const EFFECTS = new Set<Effect>(["allow", "deny", "ask"]);
const SCOPES = new Set<Scope>(["global", "project", "session"]);
const CONTROL_RE = /[\u0000-\u001f\u007f-\u009f\u2028\u2029]/;
const ISO_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,9})?(?:Z|([+-])(\d{2}):(\d{2}))$/;
const RULE_KEYS = new Set([
  "rule_id",
  "action",
  "resource",
  "effect",
  "scope",
  "order",
  "expires_at",
  "session_id",
  "workspace",
  "network_allowlisted",
]);

export interface PermissionRequest {
  action?: unknown;
  resource?: unknown;
  resources?: unknown;
  effect?: unknown;
  args?: unknown;
  // Requests are untrusted input; carrying a workspace field is rejected.
  workspace?: unknown;
  sandbox_mode?: unknown;
}

export interface PermissionRule {
  rule_id: string;
  action: string;
  resource: string;
  effect: Effect;
  scope?: Scope;
  order?: number;
  expires_at?: string;
  session_id?: string;
  workspace?: string;
  network_allowlisted?: boolean;
}

export interface EvaluateOptions {
  workspace?: string;
  now?: string;
  session_id?: string;
}

export interface PermissionDecision {
  decision: Effect;
  reason: string;
  matched_rules: string[];
}

export function isKnownAction(value: unknown): value is string {
  return typeof value === "string" && ACTION_SET.has(value);
}

export function isSafeText(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    Buffer.from(value, "utf8").toString("utf8") === value &&
    !CONTROL_RE.test(value)
  );
}

export function parseIsoTimestampMs(value: unknown): number | null {
  if (typeof value !== "string") return null;
  const match = ISO_RE.exec(value);
  if (!match) return null;
  const [, year, month, day, hour, minute, second, , offsetHour, offsetMinute] = match;
  const y = Number(year);
  const m = Number(month);
  const d = Number(day);
  const h = Number(hour);
  const mi = Number(minute);
  const s = Number(second);
  if (m < 1 || m > 12 || h > 23 || mi > 59 || s > 59) return null;
  const daysInMonth = new Date(Date.UTC(y, m, 0)).getUTCDate();
  if (d < 1 || d > daysInMonth) return null;
  if (offsetHour !== undefined) {
    const oh = Number(offsetHour);
    const om = Number(offsetMinute);
    if (oh > 23 || om > 59) return null;
  }
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
}

function regexLiteral(ch: string): string {
  return ch.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

export function escapeGlob(value: string): string {
  return value.replace(/[\\*?]/g, "\\$&");
}

function validGlobPattern(pattern: string): boolean {
  for (let index = 0; index < pattern.length; index += 1) {
    if (pattern[index] === "\\") {
      const next = pattern[index + 1];
      if (next !== "*" && next !== "?" && next !== "\\") return false;
      index += 1;
    }
  }
  return true;
}

function globToRegExp(pattern: string): RegExp {
  let source = "^";
  for (let index = 0; index < pattern.length; index += 1) {
    const ch = pattern[index];
    if (ch === "\\") {
      if (index + 1 < pattern.length) {
        index += 1;
        source += regexLiteral(pattern[index]);
      } else {
        source += "\\\\";
      }
    } else if (ch === "*") source += ".*";
    else if (ch === "?") source += ".";
    else source += regexLiteral(ch);
  }
  return new RegExp(`${source}$`, "u");
}

function explicitFamily(value: string): "fs" | "cmd" | "net" | "mcp" | null {
  if (value.startsWith("workspace:") || value.startsWith("fs:")) return "fs";
  if (value.startsWith("cmd:")) return "cmd";
  if (value.startsWith("net:") || /^https?:\/\//i.test(value)) return "net";
  if (value.startsWith("mcp:")) return "mcp";
  return null;
}

function actionsMatching(actionPattern: string): string[] {
  const regex = globToRegExp(actionPattern);
  return ACTIONS.filter((action) => regex.test(action));
}

function actionFamilies(actions: string[]): Set<string> {
  const families = new Set<string>();
  for (const action of actions) {
    if (FS_ACTIONS.has(action)) families.add("fs");
    else if (action === "proc.exec") families.add("cmd");
    else if (action === "net.fetch") families.add("net");
    else if (action === "mcp.call") families.add("mcp");
    else families.add("other");
  }
  return families;
}

export function validateRule(rule: unknown): string | null {
  if (rule === null || typeof rule !== "object" || Array.isArray(rule)) return "invalid_rule";
  const r = rule as Record<string, unknown>;
  for (const key of Object.keys(r)) {
    if (!RULE_KEYS.has(key)) return "invalid_rule";
  }
  if (!isSafeText(r.rule_id) || !isSafeText(r.action) || !isSafeText(r.resource)) return "invalid_rule";
  if (r.rule_id.trim().length === 0 || r.action.trim().length === 0 || r.resource.trim().length === 0) {
    return "invalid_rule";
  }
  if (!validGlobPattern(r.action) || !validGlobPattern(r.resource)) return "invalid_rule";
  if (typeof r.effect !== "string" || !EFFECTS.has(r.effect as Effect)) return "invalid_rule";
  if (r.scope !== undefined && (typeof r.scope !== "string" || !SCOPES.has(r.scope as Scope))) {
    return "invalid_rule";
  }
  if (r.order !== undefined && (typeof r.order !== "number" || !Number.isInteger(r.order) || r.order < 0)) {
    return "invalid_rule";
  }
  if (r.expires_at !== undefined && parseIsoTimestampMs(r.expires_at) === null) return "invalid_rule";
  if (r.session_id !== undefined && !isSafeText(r.session_id)) return "invalid_rule";
  if (r.workspace !== undefined) {
    if (!isSafeText(r.workspace) || !path.isAbsolute(r.workspace)) return "invalid_rule";
  }
  if (r.network_allowlisted !== undefined && typeof r.network_allowlisted !== "boolean") {
    return "invalid_rule";
  }
  const actionRegex = globToRegExp(r.action);
  const matchedActions = ACTIONS.filter((action) => actionRegex.test(action));
  if (matchedActions.length === 0) return "invalid_rule";
  // Reject unknown action patterns such as "fs.*" that match no known action;
  // also reject patterns that mix action families with an explicit mismatch.
  if (r.action !== "*" && matchedActions.length === 0) return "invalid_rule";

  const pattern = r.resource as string;
  const family = explicitFamily(pattern);
  const families = actionFamilies(matchedActions);
  if (family !== null) {
    const compatible = matchedActions.every((action) => {
      if (family === "fs") return FS_ACTIONS.has(action);
      if (family === "cmd") return action === "proc.exec";
      if (family === "net") return action === "net.fetch";
      if (family === "mcp") return action === "mcp.call";
      return false;
    });
    if (!compatible) return "invalid_rule";
  }
  if (family === null && matchedActions.length === 1 && matchedActions[0] === "mcp.call" && pattern !== "*") {
    return "invalid_rule";
  }
  if (family === "fs" || (families.size === 1 && families.has("fs"))) {
    const remainder = pattern.startsWith("workspace:")
      ? pattern.slice("workspace:".length)
      : pattern.startsWith("fs:")
        ? pattern.slice("fs:".length)
        : pattern;
    if (remainder.trim().length === 0) return "invalid_rule";
    if (remainder.split("/").includes("..")) return "invalid_rule";
    if (pattern.startsWith("workspace:") && remainder.startsWith("/")) return "invalid_rule";
    if (pattern.startsWith("fs:") && !remainder.startsWith("/")) return "invalid_rule";
  }
  if (r.scope === "session") {
    if (!isSafeText(r.session_id)) return "invalid_rule";
    if (r.expires_at === undefined) return "invalid_rule";
    if (!isSafeText(r.workspace) || !path.isAbsolute(r.workspace) || r.workspace.includes("\\")) return "invalid_rule";
    if (r.workspace.split("/").some((segment) => segment === ".." || segment === ".")) return "invalid_rule";
  }
  if (families.has("net") && pattern !== "*" && pattern !== "**") {
    const patternFamily = explicitFamily(pattern);
    if (patternFamily === "net" || (patternFamily === null && families.size === 1)) {
      if (!validNetworkPatternAuthority(pattern)) return "invalid_rule";
    }
  }
  if (r.network_allowlisted === true) {
    if (matchedActions.length === 0) return "invalid_rule";
    if (matchedActions.some((action) => !RESTRICTED_ACTIONS.has(action))) return "invalid_rule";
  }
  return null;
}

interface TrustedWorkspace {
  ok: true;
  root: string;
}
interface WorkspaceFailure {
  ok: false;
  reason: string;
}

export function resolveTrustedWorkspace(workspace: unknown): TrustedWorkspace | WorkspaceFailure {
  if (!isSafeText(workspace) || !path.isAbsolute(workspace)) {
    return { ok: false, reason: "invalid_workspace" };
  }
  if (workspace.includes("\\")) return { ok: false, reason: "invalid_workspace" };
  const rawSegments = workspace.split("/");
  if (rawSegments.some((segment) => segment === ".." || segment === ".")) {
    return { ok: false, reason: "invalid_workspace" };
  }
  const parts = rawSegments.filter((segment) => segment.length > 0);
  let root = "/";
  for (const part of parts) {
    root = path.join(root, part);
    try {
      const stat = fs.lstatSync(root);
      if (stat.isSymbolicLink() || !stat.isDirectory()) {
        return { ok: false, reason: "invalid_workspace" };
      }
    } catch {
      return { ok: false, reason: "invalid_workspace" };
    }
  }
  return { ok: true, root: root === "/" ? "/" : root };
}

function canonicalFsPath(value: string): string {
  let normalized = path.normalize(value);
  while (normalized.length > 1 && normalized.endsWith("/")) normalized = normalized.slice(0, -1);
  return normalized;
}

function checkTargetPath(root: string, rawPath: string): { ok: true; absolute: string } | { ok: false; reason: string } {
  if (rawPath.includes("\\")) return { ok: false, reason: "invalid_path" };
  const segments = rawPath.split("/");
  if (segments.includes("..")) return { ok: false, reason: "path_traversal" };
  if (rawPath.includes("\u0000")) return { ok: false, reason: "invalid_path" };
  const normalizedRel = path.posix.normalize(rawPath);
  if (normalizedRel === ".." || normalizedRel.startsWith("../")) {
    return { ok: false, reason: "path_traversal" };
  }
  const absolute = path.isAbsolute(rawPath)
    ? canonicalFsPath(rawPath)
    : canonicalFsPath(path.resolve(root, normalizedRel));
  const relative = path.relative(root, absolute);
  if (relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
    return { ok: false, reason: "outside_workspace" };
  }
  // Note: these lstat checks are best-effort policy validation, not OS-level
  // isolation. A real executor must re-open/re-check without following
  // symlinks (e.g. openat/O_NOFOLLOW) to close the check-to-use race.
  let current = root;
  const pieces = relative.split(path.sep).filter(Boolean);
  for (const piece of pieces) {
    current = path.join(current, piece);
    try {
      const stat = fs.lstatSync(current);
      if (stat.isSymbolicLink()) return { ok: false, reason: "symlink_rejected" };
      if (current !== absolute && !stat.isDirectory()) return { ok: false, reason: "invalid_path" };
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") break;
      return { ok: false, reason: "invalid_path" };
    }
  }
  return { ok: true, absolute };
}

function parseFileResource(raw: string, root: string): { ok: true; canonical: string } | { ok: false; reason: string } {
  let candidate: string;
  if (raw.startsWith("workspace:")) {
    const remainder = raw.slice("workspace:".length);
    if (remainder.length === 0 || remainder.trim().length === 0) return { ok: false, reason: "invalid_request" };
    if (remainder.includes("\\")) return { ok: false, reason: "invalid_path" };
    if (remainder.split("/").includes("..")) return { ok: false, reason: "path_traversal" };
    if (remainder.startsWith("/")) return { ok: false, reason: "outside_workspace" };
    candidate = remainder;
  } else if (raw.startsWith("fs:")) {
    const remainder = raw.slice("fs:".length);
    if (remainder.length === 0 || !path.isAbsolute(remainder)) {
      return { ok: false, reason: "invalid_path" };
    }
    if (remainder.includes("\\")) return { ok: false, reason: "invalid_path" };
    if (remainder.split("/").includes("..")) return { ok: false, reason: "path_traversal" };
    candidate = remainder;
  } else if (explicitFamily(raw) !== null) {
    return { ok: false, reason: "resource_type_mismatch" };
  } else {
    candidate = raw;
  }
  const checked = checkTargetPath(root, candidate);
  if (!checked.ok) return checked;
  return { ok: true, canonical: `fs:${checked.absolute}` };
}

function splitSubcommands(command: string): string[] | null {
  const parts: string[] = [];
  let current = "";
  let quote: "'" | '"' | null = null;
  let escaped = false;
  for (let index = 0; index < command.length; index += 1) {
    const ch = command[index];
    if (escaped) {
      current += ch;
      escaped = false;
      continue;
    }
    if (ch === "\\" && quote !== "'") {
      current += ch;
      escaped = true;
      continue;
    }
    if (quote !== null) {
      current += ch;
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      current += ch;
      continue;
    }
    if (ch === ";") {
      parts.push(current);
      current = "";
      continue;
    }
    if (ch === "&") {
      if (command[index + 1] === "&") {
        parts.push(current);
        current = "";
        index += 1;
        continue;
      }
      return null;
    }
    if (ch === "|") {
      parts.push(current);
      current = "";
      if (command[index + 1] === "|") index += 1;
      continue;
    }
    current += ch;
  }
  if (quote !== null || escaped) return null;
  parts.push(current);
  const trimmed = parts.map((part) => part.trim());
  if (trimmed.some((part) => part.length === 0)) return null;
  return trimmed;
}

export function splitCommandResource(raw: string): string[] | null {
  if (!raw.startsWith("cmd:")) return null;
  const command = raw.slice("cmd:".length).trim();
  if (command.length === 0) return null;
  return splitSubcommands(command);
}

function parseCommandResource(raw: string): { ok: true; canonical: string[] } | { ok: false; reason: string } {
  if (!raw.startsWith("cmd:")) return { ok: false, reason: "resource_type_mismatch" };
  const subcommands = splitCommandResource(raw);
  if (subcommands === null) return { ok: false, reason: "invalid_request" };
  return { ok: true, canonical: subcommands.map((sub) => `cmd:${sub}`) };
}

function stripHostPort(value: string): string {
  const match = /^(.*):\d+$/.exec(value);
  return match ? match[1] : value;
}

function canonicalHost(value: string): string | null {
  if (value.length === 0 || value.includes("/") || value.includes("@") || /[\s?*#]/.test(value)) return null;
  if (!/^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$/.test(value)) return null;
  return value.toLowerCase();
}

function toUnicodeHost(asciiHost: string): string {
  const unicode = domainToUnicode(asciiHost);
  return (unicode.length > 0 ? unicode : asciiHost).normalize("NFC").toLowerCase();
}

function hasForbiddenDecodedByte(hex: string): boolean {
  const byte = Number.parseInt(hex, 16);
  if (byte < 0x20 || byte === 0x7f) return true;
  return [
    0x20, // space
    0x23, // #
    0x25, // %
    0x2a, // *
    0x2f, // /
    0x3a, // :
    0x3d, // =
    0x3f, // ?
    0x40, // @
    0x5b, // [
    0x5c, // \
    0x5d, // ]
  ].includes(byte);
}

function decodePercentEncodedText(value: string): string | null {
  let hasPercent = false;
  for (let index = 0; index < value.length; index += 1) {
    if (value[index] !== "%") continue;
    hasPercent = true;
    const hex = value.slice(index + 1, index + 3);
    if (!/^[0-9A-Fa-f]{2}$/.test(hex)) return null;
    if (hasForbiddenDecodedByte(hex)) return null;
  }
  if (!hasPercent) return value;
  try {
    return decodeURIComponent(value);
  } catch {
    return null;
  }
}

function decodeHostPatternText(value: string): string | null {
  const decoded = decodePercentEncodedText(value);
  if (decoded === null) return null;
  if (CONTROL_RE.test(decoded)) return null;
  if (/[\s\\/@#=]/.test(decoded)) return null;
  return decoded;
}

function foldIdnaLoose(label: string): string {
  // UTS46 maps uppercase Sigma to sigma (not final sigma); keep literal ς distinct.
  return label
    .normalize("NFKC")
    .replace(/\u03a3/g, "\u03c3")
    .toLowerCase();
}

function normalizeRuleLabel(label: string): string {
  const folded = label.normalize("NFKC");
  if (/[*?]/.test(folded)) return foldIdnaLoose(folded);
  if (/^[\x00-\x7f]+$/.test(folded)) {
    const lower = folded.toLowerCase();
    return lower.startsWith("xn--") ? toUnicodeHost(lower) : lower;
  }
  try {
    return toUnicodeHost(new URL(`http://${folded}`).hostname);
  } catch {
    return foldIdnaLoose(folded);
  }
}

function matchHostPattern(authority: string, canonical: string): boolean {
  const decoded = decodeHostPatternText(authority);
  if (decoded === null) return false;
  const mapped = decoded.normalize("NFKC").replace(/[\u3002\uff0e\uff61]/g, ".");
  if (mapped === "*" || mapped === "**") return true;
  if (!/[*?]/.test(mapped)) {
    try {
      const exact = toUnicodeHost(new URL(`http://${mapped}`).hostname);
      return canonical === `net:${exact}`;
    } catch {
      return false;
    }
  }
  const host = canonical.startsWith("net:") ? canonical.slice("net:".length) : canonical;
  let asciiHost = host;
  try {
    const ascii = domainToASCII(host);
    if (ascii.length > 0) asciiHost = ascii;
  } catch {
    // keep host as-is
  }
  const unicodeLabels = host.toLowerCase().split(".");
  const asciiLabels = asciiHost.toLowerCase().split(".");
  const patternLabels = mapped.split(".");
  const labelMatches = (label: string, index: number): boolean => {
    const punyGlob = /^xn--/i.test(label) && /[*?]/.test(label);
    if (punyGlob) {
      return globToRegExp(foldIdnaLoose(label)).test(asciiLabels[index]);
    }
    return globToRegExp(normalizeRuleLabel(label)).test(unicodeLabels[index]);
  };
  // A standalone `*` label matches one or more subdomain labels; other
  // label patterns match exactly one label.
  const failedStates = new Set<string>();
  const matchLabels = (patternIndex: number, hostIndex: number): boolean => {
    const state = `${patternIndex}:${hostIndex}`;
    if (failedStates.has(state)) return false;
    let result = false;
    if (patternIndex === patternLabels.length) {
      result = hostIndex === unicodeLabels.length;
    } else {
      const label = patternLabels[patternIndex];
      if (label === "*") {
        for (let end = hostIndex + 1; end <= unicodeLabels.length; end += 1) {
          if (matchLabels(patternIndex + 1, end)) {
            result = true;
            break;
          }
        }
      } else if (hostIndex < unicodeLabels.length && labelMatches(label, hostIndex)) {
        result = matchLabels(patternIndex + 1, hostIndex + 1);
      }
    }
    if (!result) failedStates.add(state);
    return result;
  };
  return matchLabels(0, 0);
}

function networkRuleAuthority(pattern: string): string | null {
  if (/^https?:\/\//i.test(pattern)) {
    const rest = pattern.replace(/^https?:\/\//i, "");
    const rawAuthority = rest.split(/[/?#]/)[0];
    if (rawAuthority.includes("@") || rawAuthority.length === 0) return null;
    return rawAuthority;
  }
  if (pattern.startsWith("net:")) {
    const authority = pattern.slice("net:".length);
    if (authority.length === 0 || /[/#@\s\\=]/.test(authority)) return null;
    return authority;
  }
  if (/[/#@\s\\=]/.test(pattern) || pattern.length === 0) return null;
  return pattern;
}

function validNetworkPatternAuthority(pattern: string): boolean {
  const authority = networkRuleAuthority(pattern);
  if (authority === null) return false;
  const portMatch = /^(.*):(\d+)$/.exec(authority);
  let hostPart = authority;
  if (portMatch) {
    if (portMatch[1].length === 0 || Number(portMatch[2]) > 65535) return false;
    if (portMatch[1].includes(":")) return false;
    hostPart = portMatch[1];
  } else if (authority.includes(":")) {
    return false;
  }
  const decoded = decodeHostPatternText(hostPart);
  if (decoded === null || decoded.length === 0) return false;
  if (!/[*?]/.test(decoded)) {
    try {
      if (new URL(`http://${decoded}`).hostname.length === 0) return false;
    } catch {
      return false;
    }
  }
  return true;
}

function parseNetworkResource(raw: string): { ok: true; canonical: string } | { ok: false; reason: string } {
  let host: string;
  if (/^https?:\/\//i.test(raw)) {
    let url: URL;
    try {
      url = new URL(raw);
    } catch {
      return { ok: false, reason: "invalid_request" };
    }
    if (url.username.length > 0 || url.password.length > 0) return { ok: false, reason: "invalid_request" };
    host = url.hostname;
  } else if (raw.startsWith("net:")) {
    const authority = raw.slice("net:".length);
    if (authority.length === 0 || /[/?#@\s\\*]/.test(authority)) {
      return { ok: false, reason: "invalid_request" };
    }
    const portMatch = /^(.*):(\d+)$/.exec(authority);
    if (portMatch && Number(portMatch[2]) > 65535) {
      return { ok: false, reason: "invalid_request" };
    }
    const stripped = stripHostPort(authority);
    if (stripped.length === 0 || stripped.includes(":")) {
      return { ok: false, reason: "invalid_request" };
    }
    try {
      host = new URL(`http://${stripped}`).hostname;
    } catch {
      return { ok: false, reason: "invalid_request" };
    }
  } else {
    return { ok: false, reason: "resource_type_mismatch" };
  }
  const canonical = canonicalHost(host);
  if (canonical === null) return { ok: false, reason: "invalid_request" };
  return { ok: true, canonical: `net:${toUnicodeHost(canonical)}` };
}

function parseMcpResource(raw: string): { ok: true; canonical: string } | { ok: false; reason: string } {
  if (!raw.startsWith("mcp:")) return { ok: false, reason: "resource_type_mismatch" };
  const match = /^mcp:([A-Za-z0-9][A-Za-z0-9._-]*)\/([A-Za-z0-9][A-Za-z0-9._-]*)$/.exec(raw);
  if (!match) return { ok: false, reason: "invalid_request" };
  return { ok: true, canonical: raw };
}

export type ResourceFamily = "fs" | "cmd" | "net" | "mcp" | "generic";

interface ClassifiedGroup {
  family: ResourceFamily;
  canonical: string[];
}

export function canonicalizeRequestResources(
  action: string,
  resource: string,
  workspaceRoot: string,
): { ok: true; canonical: string[] } | { ok: false; reason: string } {
  if (!isKnownAction(action) || !isSafeText(resource) || resource.trim().length === 0) {
    return { ok: false, reason: "invalid_request" };
  }
  const result = classifyRequestResources(action, [resource], workspaceRoot);
  if (!result.ok) return result;
  return { ok: true, canonical: result.groups.flatMap((group) => group.canonical) };
}

function classifyRequestResources(
  action: string,
  rawResources: string[],
  workspaceRoot: string | undefined,
): { ok: true; groups: ClassifiedGroup[] } | { ok: false; reason: string } {
  if (FS_ACTIONS.has(action)) {
    if (workspaceRoot === undefined) return { ok: false, reason: "invalid_workspace" };
    const canonical: string[] = [];
    for (const raw of rawResources) {
      const parsed = parseFileResource(raw, workspaceRoot);
      if (!parsed.ok) return parsed;
      canonical.push(parsed.canonical);
    }
    return { ok: true, groups: [{ family: "fs", canonical }] };
  }
  if (action === "proc.exec") {
    const canonical: string[] = [];
    for (const raw of rawResources) {
      const parsed = parseCommandResource(raw);
      if (!parsed.ok) return parsed;
      canonical.push(...parsed.canonical);
    }
    return { ok: true, groups: [{ family: "cmd", canonical }] };
  }
  if (action === "net.fetch") {
    const canonical: string[] = [];
    for (const raw of rawResources) {
      const parsed = parseNetworkResource(raw);
      if (!parsed.ok) return parsed;
      canonical.push(parsed.canonical);
    }
    return { ok: true, groups: [{ family: "net", canonical }] };
  }
  if (action === "mcp.call") {
    const canonical: string[] = [];
    for (const raw of rawResources) {
      const parsed = parseMcpResource(raw);
      if (!parsed.ok) return parsed;
      canonical.push(parsed.canonical);
    }
    return { ok: true, groups: [{ family: "mcp", canonical }] };
  }
  const canonical: string[] = [];
  for (const raw of rawResources) {
    if (raw.trim().length === 0) return { ok: false, reason: "invalid_request" };
    if (explicitFamily(raw) !== null) return { ok: false, reason: "resource_type_mismatch" };
    canonical.push(raw);
  }
  return { ok: true, groups: [{ family: "generic", canonical }] };
}

function normalizeGlobPath(value: string): string {
  const absolute = value.startsWith("/");
  const segments = value.split("/").filter((segment) => segment.length > 0 && segment !== ".");
  return `${absolute ? "/" : ""}${segments.join("/")}`;
}

function ruleResourceMatcher(
  rule: PermissionRule,
  family: ResourceFamily,
  root: string | undefined,
): (canonical: string) => boolean {
  const pattern = rule.resource;
  if (pattern === "*" || pattern === "**") return () => true;
  if (family === "fs") {
    if (root === undefined) return () => false;
    const normalizedRoot = normalizeGlobPath(root);
    const rootSegments = normalizedRoot.split("/").filter(Boolean).map(escapeGlob);
    const joinUnderRoot = (value: string): string => {
      const remainder = normalizeGlobPath(value).split("/").filter(Boolean);
      return `/${[...rootSegments, ...remainder].join("/")}`;
    };
    let candidate: string;
    if (pattern.startsWith("fs:")) candidate = normalizeGlobPath(pattern.slice("fs:".length));
    else if (pattern.startsWith("workspace:")) {
      candidate = joinUnderRoot(pattern.slice("workspace:".length).replace(/^\.\/+/, ""));
    } else if (!path.isAbsolute(pattern)) {
      candidate = joinUnderRoot(pattern);
    } else {
      candidate = normalizeGlobPath(pattern);
    }
    const regex = globToRegExp(`fs:${candidate}`);
    return (canonical) => regex.test(canonical);
  }
  if (family === "cmd") {
    const body = pattern.startsWith("cmd:") ? pattern.slice("cmd:".length) : pattern;
    const regex = globToRegExp(`cmd:${body}`);
    return (canonical) => regex.test(canonical);
  }
  if (family === "net") {
    let body = pattern;
    if (/^https?:\/\//i.test(body)) {
      // Host-level normalization: strip scheme, userinfo, path/query/fragment
      // and port; a `?` in a URL query is not a glob wildcard.
      body = body.replace(/^https?:\/\//i, "");
      body = body.split(/[/?#]/)[0];
      body = body.replace(/^[^@]*@/, "");
    } else if (body.startsWith("net:")) {
      body = body.slice("net:".length);
    }
    const authority = stripHostPort(body);
    return (canonical) => matchHostPattern(authority, canonical);
  }
  if (family === "mcp") {
    const body = pattern.startsWith("mcp:") ? pattern : `mcp:${pattern}`;
    const regex = globToRegExp(body);
    return (canonical) => regex.test(canonical);
  }
  const regex = globToRegExp(pattern);
  return (canonical) => regex.test(canonical);
}

interface EvaluatedResource {
  decision: Effect;
  reason: string;
  matched_rules: string[];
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
  if (Object.prototype.hasOwnProperty.call(request, "workspace")) {
    return fail("untrusted_workspace");
  }
  if (Object.prototype.hasOwnProperty.call(request, "args")) {
    return fail("invalid_request");
  }
  if (!isSafeText(request.action) || !isKnownAction(request.action)) {
    return fail("invalid_request");
  }
  if (request.effect !== undefined && (typeof request.effect !== "string" || !EFFECTS.has(request.effect as Effect))) {
    return fail("invalid_request");
  }
  const rawResources: string[] = [];
  if (request.resources !== undefined) {
    if (request.resource !== undefined || !Array.isArray(request.resources) || request.resources.length === 0) {
      return fail("invalid_request");
    }
    for (const item of request.resources) {
      if (!isSafeText(item) || item.trim().length === 0) return fail("invalid_request");
      rawResources.push(item);
    }
  } else {
    if (!isSafeText(request.resource) || request.resource.trim().length === 0) return fail("invalid_request");
    rawResources.push(request.resource);
  }
  if (!Array.isArray(rules)) return fail("invalid_rule");
  for (const rule of rules) {
    const problem = validateRule(rule);
    if (problem) return fail(problem);
  }
  const nowMs = options.now === undefined ? Date.now() : parseIsoTimestampMs(options.now);
  if (nowMs === null) return fail("invalid_now");
  if (options.session_id !== undefined && !isSafeText(options.session_id)) return fail("invalid_session");

  const action = request.action;
  if (action === "proc.exec" && request.sandbox_mode !== "bwrap") {
    return fail("sandbox_unavailable");
  }

  let workspaceRoot: string | undefined;
  if (options.workspace !== undefined || FS_ACTIONS.has(action)) {
    const trusted = resolveTrustedWorkspace(options.workspace);
    if (!trusted.ok) {
      if (FS_ACTIONS.has(action) || options.workspace !== undefined) {
        return fail(trusted.reason);
      }
    } else {
      workspaceRoot = trusted.root;
    }
  }

  const classified = classifyRequestResources(action, rawResources, workspaceRoot);
  if (!classified.ok) return fail(classified.reason);
  const family = classified.groups[0].family;
  const restricted = RESTRICTED_ACTIONS.has(action);
  const defaultDenyReason = action === "mcp.call" ? "mcp_default_deny" : "network_default_deny";

  const typedRules = rules as PermissionRule[];
  const prepared = typedRules.map((rule, index) => ({
    rule,
    order: rule.order ?? index,
    actionRegex: globToRegExp(rule.action),
    resourceMatcher: ruleResourceMatcher(rule, family, workspaceRoot),
    expiresMs: rule.expires_at === undefined ? null : parseIsoTimestampMs(rule.expires_at),
    scope: rule.scope ?? "project",
  }));

  const isActive = (entry: (typeof prepared)[number], canonical: string): boolean => {
    const rule = entry.rule;
    if (!entry.actionRegex.test(action)) return false;
    if (!entry.resourceMatcher(canonical)) return false;
    if (entry.expiresMs !== null && entry.expiresMs <= nowMs) return false;
    if (entry.scope === "session") {
      if (typeof options.session_id !== "string" || rule.session_id !== options.session_id) return false;
    }
    if (rule.workspace !== undefined) {
      if (workspaceRoot === undefined || path.resolve(rule.workspace) !== workspaceRoot) return false;
    }
    return true;
  };

  const evaluateOne = (canonical: string): EvaluatedResource => {
    const active = prepared.filter((entry) => isActive(entry, canonical));
    const denied = active.filter((entry) => entry.rule.effect === "deny");
    if (denied.length > 0) {
      return {
        decision: "deny",
        reason: "explicit_deny",
        matched_rules: denied.map((entry) => entry.rule.rule_id),
      };
    }
    const nonDeny = active.filter((entry) => entry.rule.effect !== "deny");
    if (nonDeny.length === 0) {
      if (restricted) return { decision: "deny", reason: defaultDenyReason, matched_rules: [] };
      return { decision: "ask", reason: "default_ask", matched_rules: [] };
    }
    const maxOrder = Math.max(...nonDeny.map((entry) => entry.order));
    const top = nonDeny.filter((entry) => entry.order === maxOrder);
    const allows = top.filter((entry) => entry.rule.effect === "allow");
    const asks = top.filter((entry) => entry.rule.effect === "ask");
    if (allows.length > 0 && asks.length > 0) {
      return {
        decision: "ask",
        reason: "conflicting_rules",
        matched_rules: top.map((entry) => entry.rule.rule_id),
      };
    }
    if (asks.length > 0) {
      return {
        decision: "ask",
        reason: "explicit_ask",
        matched_rules: asks.map((entry) => entry.rule.rule_id),
      };
    }
    if (restricted) {
      const allowlisted = allows.filter((entry) => entry.rule.network_allowlisted === true);
      if (allowlisted.length === 0) {
        return { decision: "deny", reason: defaultDenyReason, matched_rules: [] };
      }
      return {
        decision: "allow",
        reason: action === "mcp.call" ? "mcp_allowlisted" : "network_allowlisted",
        matched_rules: allowlisted.map((entry) => entry.rule.rule_id),
      };
    }
    return {
      decision: "allow",
      reason: "explicit_allow",
      matched_rules: allows.map((entry) => entry.rule.rule_id),
    };
  };

  const results: EvaluatedResource[] = [];
  for (const group of classified.groups) {
    for (const canonical of group.canonical) {
      results.push(evaluateOne(canonical));
    }
  }
  const collect = (decision: Effect): string[] => {
    const ids: string[] = [];
    for (const result of results) {
      if (result.decision !== decision) continue;
      for (const id of result.matched_rules) {
        if (!ids.includes(id)) ids.push(id);
      }
    }
    return ids;
  };
  const deny = results.find((result) => result.decision === "deny");
  if (deny) {
    const explicit = results.find((result) => result.decision === "deny" && result.reason === "explicit_deny");
    return {
      decision: "deny",
      reason: explicit ? "explicit_deny" : deny.reason,
      matched_rules: collect("deny"),
    };
  }
  const ask = results.find((result) => result.decision === "ask");
  if (ask) {
    const conflict = results.find((result) => result.decision === "ask" && result.reason === "conflicting_rules");
    return {
      decision: "ask",
      reason: conflict ? "conflicting_rules" : ask.reason,
      matched_rules: collect("ask"),
    };
  }
  const first = results[0];
  return {
    decision: "allow",
    reason: first?.reason ?? "explicit_allow",
    matched_rules: collect("allow"),
  };
}
