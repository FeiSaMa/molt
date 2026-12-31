"""Read-only project policy loading and deterministic change advice."""

from __future__ import annotations

import errno
import fnmatch
import json
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path
from typing import Any

from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.project_state import ProjectState, is_reserved_project_path
from molt.version_files import open_directory, validate_paths
from molt.versioning import VersionConflict

FORMAT_POLICY = "molt.policy/1"
FORMAT_ADVISE = "molt.advise/1"
FORMAT_ADVICE_MANIFEST = "molt.advice-manifest/1"
MAX_INPUT_BYTES = 64 * 1024
BUILTIN_SENSITIVE = [
    ".env*", "*.pem", "*.key", "*.p12", "*secret*", "*credential*",
    "id_rsa*", "id_ed25519*", ".ssh/**", ".aws/**", ".netrc", ".git-credentials",
]
BUILTIN_CONTRACT = [
    "schemas/**", "docs/decisions/**", "AGENTS.md", "CONTRIBUTING.md", ".github/**",
    "CODEOWNERS", "**/sudoers*", "**/*.service", "**/*.timer", "**/systemd/**",
]
DEFAULTS: dict[str, Any] = {
    "mode": "auto", "default_branch": "main", "require_reason": True,
    "require_advice": False,
    "files": {"ignore": [], "sensitive": [], "contract": []},
    "task_classes": ["unknown", "docs", "test", "code", "config", "infra"],
    "rules": {},
    "thresholds": {
        "small_files": 1, "small_lines": 10, "many_files": 5, "large_diff_lines": 50,
        "cross_modules": 2, "max_files_snapshot": 20,
        "max_changed_lines_snapshot": 400, "auto_confidence": 0.6,
    },
    "privacy": {"record_label": False, "record_session": False},
    "retention": {"draft_days": 0, "tree_days": 0}, "reason": "",
}
THRESHOLD_KEYS = frozenset(DEFAULTS["thresholds"])
SECRET_PATTERNS = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----|"
    r"(?<![A-Za-z0-9])(?:"
    r"AKIA[0-9A-Z]{16}|"
    r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,}"
    r")(?![A-Za-z0-9])"
)


def _has_control(value: str) -> bool:
    return any(ord(ch) < 32 or 0x7f <= ord(ch) <= 0x9f for ch in value)


def normalize_path(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("invalid path")
    value = unicodedata.normalize("NFC", value)
    if value.startswith("/") or "\\" in value or _has_control(value):
        raise ValueError("invalid path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("invalid path")
    return value


def _only_keys(obj: dict, keys: set[str], label: str) -> None:
    if set(obj) - keys:
        raise ValueError(f"unknown {label} field")


def _valid_text(value: Any, maximum: int, label: str, *, nonempty: bool = False) -> str:
    if not isinstance(value, str) or (nonempty and not value) or len(value) > maximum or _has_control(value):
        raise ValueError(f"invalid {label}")
    return value


def validate_policy(data: Any) -> dict:
    if not isinstance(data, dict):
        raise ValueError("policy must be a JSON object")
    allowed = {"format", "version", *DEFAULTS}
    _only_keys(data, allowed, "policy")
    if data.get("format") != FORMAT_POLICY or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("unsupported policy format or version")
    for group in ("files", "thresholds", "privacy", "retention"):
        if group in data and not isinstance(data[group], dict):
            raise ValueError(f"invalid policy {group}")
    policy = {**DEFAULTS, **data}
    policy["files"] = {**DEFAULTS["files"], **data.get("files", {})}
    policy["thresholds"] = {**DEFAULTS["thresholds"], **data.get("thresholds", {})}
    policy["privacy"] = {**DEFAULTS["privacy"], **data.get("privacy", {})}
    policy["retention"] = {**DEFAULTS["retention"], **data.get("retention", {})}
    if not isinstance(policy["mode"], str) or policy["mode"] not in {"off", "draft", "auto", "on"}:
        raise ValueError("invalid policy mode")
    _valid_text(policy["default_branch"], 120, "default_branch", nonempty=True)
    for key in ("require_reason", "require_advice"):
        if type(policy[key]) is not bool:
            raise ValueError(f"invalid {key}")
    files = policy["files"]
    if not isinstance(files, dict):
        raise ValueError("invalid policy files")
    _only_keys(files, {"ignore", "sensitive", "contract"}, "files")
    for key in ("ignore", "sensitive", "contract"):
        values = files.get(key, [])
        if not isinstance(values, list) or len(values) > 64:
            raise ValueError("invalid policy patterns")
        files[key] = [normalize_path(item) for item in values]
    classes = policy["task_classes"]
    if not isinstance(classes, list) or not classes:
        raise ValueError("invalid task_classes")
    for item in classes:
        _valid_text(item, 64, "task class", nonempty=True)
    if len(classes) != len(set(classes)):
        raise ValueError("invalid task_classes")
    rules = policy["rules"]
    if not isinstance(rules, dict):
        raise ValueError("invalid rules")
    if rules:
        raise ValueError("rules are reserved")
    thresholds = policy["thresholds"]
    if not isinstance(thresholds, dict):
        raise ValueError("invalid thresholds")
    _only_keys(thresholds, THRESHOLD_KEYS, "thresholds")
    for key, value in thresholds.items():
        if key == "auto_confidence":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise ValueError("invalid threshold")
        elif type(value) is not int or value < 1:
            raise ValueError("invalid threshold")
    for group, keys in (("privacy", {"record_label", "record_session"}), ("retention", {"draft_days", "tree_days"})):
        values = policy[group]
        if not isinstance(values, dict):
            raise ValueError(f"invalid {group}")
        _only_keys(values, keys, group)
        for _, value in values.items():
            if group == "privacy" and type(value) is not bool:
                raise ValueError("invalid privacy value")
            if group == "retention" and (type(value) is not int or value < 0):
                raise ValueError("invalid retention value")
    _valid_text(policy["reason"], 200, "reason")
    return policy


class _MissingInput(ValueError):
    """An input was absent when first inspected."""


def _absolute_path(path: Path) -> Path:
    absolute = os.path.abspath(path)
    return Path(absolute[1:] if absolute.startswith("//") else absolute)


def _read_regular(path: Path, label: str) -> bytes:
    regular_error = f"{label} must be a regular non-symlink file"
    read_error = f"cannot read {label}"
    if not path.name:
        raise ValueError(regular_error)
    if "\0" in str(path):
        raise ValueError(read_error)
    present = False
    try:
        with open_directory(path.parent) as parent_fd:
            if not stat.S_ISREG(os.lstat(path.name, dir_fd=parent_fd).st_mode):
                raise ValueError(regular_error)
            present = True
            # Avoid blocking if the leaf becomes a FIFO after lstat.
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            descriptor = os.open(path.name, flags, dir_fd=parent_fd)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(regular_error)
                if info.st_size > MAX_INPUT_BYTES:
                    raise ValueError(f"{label} exceeds 64 KiB")
                with os.fdopen(descriptor, "rb", closefd=False) as handle:
                    data = handle.read(MAX_INPUT_BYTES + 1)
            finally:
                os.close(descriptor)
    except OSError as error:
        if error.errno in {errno.ENOTDIR, errno.ELOOP}:
            raise ValueError(regular_error) from None
        if error.errno == errno.ENOENT and not present:
            raise _MissingInput(read_error) from None
        raise ValueError(read_error) from None
    except UnicodeError:
        raise ValueError(read_error) from None
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError(f"{label} exceeds 64 KiB")
    return data


def _unique_object(pairs: list[tuple[str, Any]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def _reject_policy_credentials(value: Any) -> None:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and SECRET_PATTERNS.search(item):
            raise ValueError("policy contains a credential-like value")
        if isinstance(item, dict):
            pending.extend(item)
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


def _safe_json(data: bytes, label: str) -> dict:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{label} must be UTF-8 JSON") from None
    if label == "policy":
        _reject_policy_credentials(text)
    try:
        value = json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ValueError(f"invalid {label} JSON") from None
    if label == "policy":
        _reject_policy_credentials(value)
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _stable_advice(result: dict, policy_sha256: str) -> dict:
    stable = {
        key: result[key]
        for key in (
            "format", "decision", "mode", "mode_source", "task_class", "files", "stats", "branch",
            "confidence", "confidence_penalties", "reasons", "requires_human", "save_allowed", "guard", "managed",
        )
    }
    stable["policy_sha256"] = policy_sha256
    return stable


def rules_sha256(policy: dict) -> str:
    payload = {
        "builtin": {"sensitive": BUILTIN_SENSITIVE, "contract": BUILTIN_CONTRACT},
        "user": policy["files"],
        "thresholds": policy["thresholds"],
        "task_classes": policy["task_classes"],
    }
    return "sha256:" + sha256_bytes(canonical_json_bytes(payload))


def load_advice(path: str, cwd: Path) -> dict:
    try:
        data = (sys.stdin.buffer.read(MAX_INPUT_BYTES + 1) if path == "-"
                else _read_regular(_absolute_path(cwd / path), "advice"))
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError("advice exceeds 64 KiB")
        advice = _safe_json(data, "advice")
        keys = {"format", "decision", "mode", "mode_source", "task_class", "files", "stats", "branch",
                "confidence", "confidence_penalties", "reasons", "requires_human", "save_allowed", "guard",
                "managed", "policy", "advice_id"}
        if set(advice) != keys or advice.get("format") != FORMAT_ADVISE:
            raise ValueError("invalid advice")
        return advice
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise ValueError("invalid advice") from None


def validate_advice(advice: dict, *, policy_identity: dict, rules_sha256: str, mode: str, mode_source: str, branch: str,
                    changed: list[str], contents: dict[str, bytes]) -> None:
    try:
        if (not isinstance(advice, dict) or set(advice) != {
                "format", "decision", "mode", "mode_source", "task_class", "files", "stats", "branch",
                "confidence", "confidence_penalties", "reasons", "requires_human", "save_allowed", "guard",
                "managed", "policy", "advice_id"}):
            raise ValueError
        policy = advice["policy"]
        guard = advice["guard"]
        if (
            not isinstance(policy, dict) or set(policy) != {"source", "path", "version", "sha256"}
            or not isinstance(guard, dict)
            or set(guard) != {
                "policy_sha256", "rules_sha256", "mode", "branch", "files_sha256", "manifest_sha256",
            }
        ):
            raise ValueError
        if (
            policy["source"] not in {"builtin", "file"}
            or not isinstance(policy["sha256"], str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", policy["sha256"])
            or type(policy["version"]) is not int or policy["version"] != 1
            or (policy["path"] is not None and (not isinstance(policy["path"], str) or not policy["path"]))
        ):
            raise ValueError
        if advice["format"] != FORMAT_ADVISE:
            raise ValueError
        stable = _stable_advice(advice, policy["sha256"])
        expected_id = "sha256:" + sha256_bytes(canonical_json_bytes(stable))
        if advice["advice_id"] != expected_id:
            raise ValueError
        if (not isinstance(guard["rules_sha256"], str)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", guard["rules_sha256"])
                or guard["rules_sha256"] != rules_sha256):
            raise VersionConflict("advice rules no longer match current policy")
        if (guard["policy_sha256"] != policy["sha256"] or guard["mode"] != advice["mode"]
                or guard["branch"] != advice["branch"]
                or guard["files_sha256"] != "sha256:" + sha256_bytes(canonical_json_bytes(advice["files"]))
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", guard["manifest_sha256"])):
            raise ValueError
        if (policy["source"] != policy_identity["source"]
                or policy["sha256"] != policy_identity["sha256"]
                or policy["path"] != policy_identity["path"]
                or policy["version"] != policy_identity["version"]
                or advice["mode"] != mode or advice["mode_source"] != mode_source or advice["branch"] != branch):
            raise VersionConflict("advice no longer matches current project state")
        if advice["decision"] != "snapshot" or advice["save_allowed"] is not True or advice["requires_human"] is not False:
            raise ValueError
        files = advice["files"]
        if (
            not isinstance(files, list) or [normalize_path(path) for path in files] != files
            or files != sorted(set(files))
        ):
            raise ValueError
        managed = advice["managed"]
        if not isinstance(managed, dict):
            raise ValueError
        changed_paths = [normalize_path(path) for path in changed]
        if any(path not in files or managed.get(path) is not True for path in changed_paths):
            raise ValueError
        manifest = {"files": {path: "sha256:" + sha256_bytes(data) for path, data in contents.items()}}
        actual_manifest = "sha256:" + sha256_bytes(canonical_json_bytes(manifest))
        if guard["manifest_sha256"] != actual_manifest:
            raise VersionConflict("advice content is stale")
    except VersionConflict:
        raise
    except (KeyError, TypeError, UnicodeError, ValueError, RecursionError):
        raise ValueError("invalid advice") from None


def _relative_path(path: Path, cwd: Path) -> str:
    try:
        return unicodedata.normalize("NFC", path.relative_to(cwd).as_posix())
    except ValueError:
        return str(path)


def _repo_key(path: Path, repo_root: Path) -> str | None:
    try:
        relative = path.relative_to(repo_root)
    except ValueError:
        return None
    if relative.is_absolute() or ".." in relative.parts:
        return None
    return unicodedata.normalize("NFC", relative.as_posix())


def _config_data(config_path: Path) -> dict:
    data = _safe_json(_read_regular(config_path, "config"), "config")
    if set(data) != {"workspace", "edits", "exports", "files"}:
        raise ValueError("config must contain exactly workspace, edits, exports, files")
    for key in ("workspace", "edits", "exports"):
        if not isinstance(data[key], str) or not data[key]:
            raise ValueError("invalid config directory field")
    files = data["files"]
    if not isinstance(files, list) or not files:
        raise ValueError("invalid config files")
    try:
        validate_paths(files)
    except ValueError:
        raise ValueError("invalid config files") from None
    if any(is_reserved_project_path(path) for path in files):
        raise ValueError(
            "project-state, run-state, session-state and permission-state are reserved managed paths",
        )
    return data


def load_policy(cwd: Path, config_path: Path | None, explicit_path: Path | None, *,
                config_data: dict | None) -> tuple[dict, dict, Path | None]:
    if explicit_path is not None:
        candidate = _absolute_path(cwd / explicit_path)
        raw = _read_regular(candidate, "policy")
    else:
        roots = [cwd, *cwd.parents]
        if config_path is not None and config_data is not None:
            roots.insert(0, config_path.parent)
        for root in dict.fromkeys(roots):
            candidate = _absolute_path(root / ".molt" / "policy.json")
            try:
                raw = _read_regular(candidate, "policy")
            except _MissingInput:
                continue
            break
        else:
            raw = canonical_json_bytes({"format": FORMAT_POLICY, "version": 1, **DEFAULTS})
            return validate_policy({"format": FORMAT_POLICY, "version": 1}), {
                "source": "builtin", "path": None, "version": 1, "sha256": "sha256:" + sha256_bytes(raw),
            }, None
    policy = validate_policy(_safe_json(raw, "policy"))
    return policy, {"source": "file", "path": _relative_path(candidate, cwd), "version": 1,
                    "sha256": "sha256:" + sha256_bytes(raw)}, candidate


def _matches(path: str, patterns: list[str]) -> bool:
    basename = path.rsplit("/", 1)[-1]
    return any(
        fnmatch.fnmatchcase(path, pattern)
        or ("/" not in pattern and fnmatch.fnmatchcase(basename, pattern))
        or (pattern.startswith("**/") and (fnmatch.fnmatchcase(path, pattern[3:])
                                           or fnmatch.fnmatchcase(basename, pattern[3:])))
        for pattern in patterns
    )


def _read_diffstat(path: str | None, cwd: Path) -> dict[str, tuple[int, int]] | None:
    if path is None:
        return None
    if path == "-":
        data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError("diff-stat exceeds 64 KiB")
    else:
        data = _read_regular(_absolute_path(cwd / path), "diff-stat")
    payload = _safe_json(data, "diff-stat")
    if set(payload) != {"files"} or not isinstance(payload["files"], list):
        raise ValueError("invalid diff-stat schema")
    stats = {}
    for item in payload["files"]:
        if not isinstance(item, dict) or set(item) != {"path", "added", "deleted"}:
            raise ValueError("invalid diff-stat entry")
        name = normalize_path(item["path"])
        if name in stats or type(item["added"]) is not int or item["added"] < 0 or type(item["deleted"]) is not int or item["deleted"] < 0:
            raise ValueError("invalid diff-stat values")
        stats[name] = (item["added"], item["deleted"])
    return stats


def _read_manifest(path: str, cwd: Path, managed_files: set[str] | None) -> str:
    if path == "-":
        data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError("manifest exceeds 64 KiB")
    else:
        data = _read_regular(_absolute_path(cwd / path), "manifest")
    try:
        payload = _safe_json(data, "manifest")
        if (set(payload) != {"format", "version", "files"}
                or payload.get("format") != FORMAT_ADVICE_MANIFEST
                or type(payload.get("version")) is not int or payload["version"] != 1
                or not isinstance(payload.get("files"), dict)
                or len(payload["files"]) > 64):
            raise ValueError
        files = {}
        for raw_path, digest in payload["files"].items():
            name = normalize_path(raw_path)
            if name in files or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise ValueError
            if managed_files is not None and name not in managed_files:
                raise ValueError
            files[name] = digest
        digest = "sha256:" + sha256_bytes(canonical_json_bytes({"files": files}))
    except (TypeError, UnicodeError, ValueError):
        raise ValueError("invalid manifest") from None
    return digest


def _read_project_mode(config: Path | None, config_data: dict | None) -> dict | None:
    if config is None or config_data is None:
        return None
    workspace = config.parent / config_data["workspace"]
    try:
        with open_directory(workspace) as workspace_fd:
            return ProjectState(workspace_fd, "advise").read_mode_file()
    except FileNotFoundError:
        if ".." in workspace.parts:
            raise ValueError("project-state is corrupt or unsafe") from None
        return None
    except (OSError, ValueError):
        raise ValueError("project-state is corrupt or unsafe") from None


def _resolve_advice_mode(mode: str | None, policy: dict, policy_info: dict,
                         config: Path | None, config_data: dict | None) -> tuple[str, str]:
    environment_mode = os.environ.get("MOLT_PROJECT_MODE")
    if environment_mode == "":
        environment_mode = None
    if environment_mode is not None and environment_mode not in {"off", "draft", "auto", "on"}:
        raise ValueError("invalid MOLT_PROJECT_MODE")

    mode_record = _read_project_mode(config, config_data)
    if mode is not None:
        if mode not in {"off", "draft", "auto", "on"}:
            raise ValueError("invalid mode")
        return mode, "cli"
    if environment_mode is not None:
        return environment_mode, "env"
    if mode_record is not None:
        return mode_record["mode"], "mode-file"
    return policy["mode"], "policy" if policy_info["source"] == "file" else "default"


def advise(*, task: str, task_class: str | None = None, changed: list[str] | None = None,
           diff_stat: str | None = None, request: str = "auto", branch: str | None = None,
           mode: str | None = None, cwd: Path | None = None, config_path: Path | None = None,
           policy_path: Path | None = None, manifest: str | None = None) -> dict:
    if not isinstance(task, str) or not task or len(task) > 2000 or "\0" in task:
        raise ValueError("invalid task")
    if request not in {"auto", "snapshot"}:
        raise ValueError("invalid request")
    if manifest == "-" and diff_stat == "-":
        raise ValueError("manifest and diff-stat cannot both read stdin")
    if task_class is not None:
        _valid_text(task_class, 64, "task class", nonempty=True)
    cwd = Path.cwd() if cwd is None else _absolute_path(cwd)
    paths = [normalize_path(item) for item in (changed or [])]
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate changed path")
    paths.sort()
    config = _absolute_path(cwd / config_path) if config_path is not None else None
    config_data = _config_data(config) if config is not None else None
    policy, policy_info, policy_abs = load_policy(cwd, config, policy_path, config_data=config_data)
    if config is not None:
        repo_root = config.parent
    elif policy_abs is not None:
        repo_root = policy_abs.parent
        if repo_root.name == ".molt":
            repo_root = repo_root.parent
    else:
        repo_root = cwd
    effective_mode, mode_source = _resolve_advice_mode(mode, policy, policy_info, config, config_data)
    branch_value = branch if branch is not None else policy["default_branch"]
    _valid_text(branch_value, 120, "branch", nonempty=True)
    managed_files = set(config_data["files"]) if config_data is not None else None
    manifest_sha256 = _read_manifest(manifest, cwd, managed_files) if manifest is not None else None
    policy_paths = {".molt/policy.json"}
    policy_candidates = [policy_abs] if policy_abs is not None else []
    if config is not None:
        policy_candidates.append(config.parent / ".molt" / "policy.json")
    for candidate in policy_candidates:
        key = _repo_key(candidate, repo_root)
        if key is not None:
            policy_paths.add(key)
    managed = {item: (item in managed_files if managed_files is not None else None) for item in paths}
    ignored_patterns = policy["files"]["ignore"]
    sensitive_patterns = BUILTIN_SENSITIVE + policy["files"]["sensitive"]
    contract_patterns = BUILTIN_CONTRACT + policy["files"]["contract"]
    ignored = {item for item in paths if _matches(item, ignored_patterns)}
    active = [item for item in paths if item not in ignored]
    diff = _read_diffstat(diff_stat, cwd)
    incomplete = bool(paths) and (diff is None or any(item not in diff for item in paths))
    lines = {item: sum(row) for item, row in (diff or {}).items()}
    changed_lines = sum(lines.get(item, 0) for item in paths)
    active_lines = sum(lines.get(item, 0) for item in active)
    modules = {item.split("/", 1)[0] if "/" in item else "." for item in active}
    counts = {"files": len(active), "changed_lines": changed_lines, "modules": len(modules),
              "ignored": len(ignored), "managed": sum(value is True for value in managed.values()),
              "unmanaged": sum(value is False for value in managed.values()),
              "unknown": sum(value is None for value in managed.values())}
    penalties = []
    confidence = 1.0
    if task_class is None or task_class == "unknown" or task_class not in policy["task_classes"]:
        penalties.append("unknown_task_class")
        confidence -= 0.15
    if diff is None:
        penalties.append("missing_diffstat")
        confidence -= 0.15
    elif set(diff) != set(paths):
        penalties.append("diffstat_mismatch")
        confidence -= 0.05
    if any(value is False for value in managed.values()):
        penalties.append("unmanaged_files")
        confidence -= 0.20
    confidence = round(max(0.0, min(1.0, confidence)), 3)
    thresholds = policy["thresholds"]
    reasons = []
    def add(rule: str, decision: str, priority: int, human: bool, detail: str) -> None:
        reasons.append({"rule": rule, "decision": decision, "priority": priority,
                        "requires_human": human, "detail": detail})
    if not active:
        add("R0", "skip", 10, False, "no non-ignored changes")
    sensitive = any(_matches(item, sensitive_patterns) for item in paths)
    contract = any(_matches(item, contract_patterns) for item in paths)
    policy_changed = any(item in policy_paths for item in paths)
    if sensitive:
        add("R1", "ask", 100, True, "sensitive path matched")
    if policy_changed:
        add("R2", "ask" if effective_mode == "off" else "snapshot", 90, True, "policy path changed")
    if contract:
        add("R3", "ask" if effective_mode == "off" else "snapshot", 80, effective_mode == "off", "contract path matched")
    if request == "snapshot":
        add("R4", "snapshot", 60, False, "snapshot requested")
    if counts["files"] > thresholds["max_files_snapshot"] or changed_lines > thresholds["max_changed_lines_snapshot"]:
        add("R5", "ask", 70, True, "snapshot limit exceeded")
    if counts["files"] and counts["modules"] >= thresholds["cross_modules"]:
        add("R6", "snapshot", 50, False, "multiple modules changed")
    if counts["files"] >= thresholds["many_files"]:
        add("R7", "snapshot", 40, False, "many files changed")
    if changed_lines >= thresholds["large_diff_lines"]:
        add("R8", "snapshot", 30, False, "large diff")
    if (counts["files"] <= thresholds["small_files"] and active_lines <= thresholds["small_lines"]
            and not incomplete
            and not any(reason["rule"] in {"R1", "R2", "R3", "R5"} for reason in reasons)):
        add("R9", "skip", 20, False, "small change")
    if incomplete:
        add("R12", "ask", 95, True, "change statistics incomplete")
    if not reasons:
        add("R10", "draft", 5, False, "ordinary change")
    if confidence < thresholds["auto_confidence"]:
        add("R11", "ask", 200, True, "confidence below threshold")
    severity = {"skip": 0, "draft": 1, "snapshot": 2, "ask": 3}
    reasons.sort(key=lambda reason: (-severity[reason["decision"]], -reason["priority"], reason["rule"]))
    decision = reasons[0]["decision"]
    requires_human = any(reason["requires_human"] for reason in reasons)
    save_allowed = decision in {"draft", "snapshot"} and not requires_human
    guard = {"policy_sha256": policy_info["sha256"],
             "rules_sha256": rules_sha256(policy),
             "mode": effective_mode, "branch": branch_value,
             "files_sha256": "sha256:" + sha256_bytes(canonical_json_bytes(paths))}
    if manifest_sha256 is not None:
        guard["manifest_sha256"] = manifest_sha256
    result = {"format": FORMAT_ADVISE, "decision": decision, "mode": effective_mode,
              "mode_source": mode_source, "task_class": task_class or "unknown", "files": paths,
              "stats": counts, "branch": branch_value, "confidence": confidence,
              "confidence_penalties": penalties, "reasons": reasons,
              "requires_human": requires_human, "save_allowed": save_allowed, "guard": guard,
              "managed": managed, "policy": policy_info}
    stable = _stable_advice(result, policy_info["sha256"])
    result["advice_id"] = "sha256:" + sha256_bytes(canonical_json_bytes(stable))
    return result
