"""Deny-first permission evaluator and durable three-state approval store.

This module implements the M5-S2 slice of ADR-0040 with the standard library
only. It has two parts:

- a pure, no-I/O permission evaluator (``evaluate``, ``normalize_resource`` and
  ``policy_digest``) implementing explicit-deny-first semantics, per-layer
  last-match ordering, default deny and multi-resource ``deny > ask > allow``
  aggregation;
- an independent sidecar approval store (``ApprovalStore``) under
  ``<workspace>/permission-state/approvals.jsonl`` with a canonical JSON + LF
  hash chain, private permissions, non-blocking ``flock``, fsync/readback and
  rollback.

Capability, policy allow, human approval and actual execution authorization
are separate facts. Evaluation results and every approval record always carry
``execution_authorized=False``, ``dispatch_authorized=False`` and
``execution_proof=False``. This slice does not implement runtime enforcement,
real dispatch, ``always`` approvals, independent caller authentication or
symlink/TOCTOU protection beyond lexical resource normalization.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import unicodedata
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

STATE_NAME = "permission-state"
APPROVALS_NAME = "approvals.jsonl"
APPROVAL_FORMAT_V1 = "molt.approval/1"
APPROVAL_FORMAT_V2 = "molt.approval/2"
# New requests always write the S3b `molt.approval/2` record.
APPROVAL_FORMAT = APPROVAL_FORMAT_V2
POLICY_FORMAT = "molt.permission-policy/1"
REQUEST_DIGEST_FORMAT = "molt.permission-request/1"
EXECUTION_OBJECT_DOMAIN = "molt.execution-object/1"

ACTIONS = ("fs.read", "fs.write")
EFFECTS = ("allow", "ask", "deny")
SCOPES = ("global", "project", "session")
SCOPE_RANK = {"global": 0, "project": 1, "session": 2}
APPROVAL_DECISIONS = ("approve", "reject")
DENY_REASONS = ("reject", "expire", "cancel")

DEFAULT_TTL_SECONDS = 24 * 60 * 60
MAX_RECORDS = 10_000
MAX_STATE_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 64 * 1024
MAX_TEXT = 400
MAX_RESOURCES = 256

_HEX64 = re.compile(r"[0-9a-f]{64}")
_RULE_KEYS = frozenset({"id", "action", "resource", "effect", "scope", "order"})
_REQUEST_REQUIRED = frozenset({"subject_id", "session_id", "action", "resources"})
_REQUEST_ALLOWED = _REQUEST_REQUIRED | {"run_ref"}
_RECORD_KEYS_V1 = frozenset({
    "format", "event", "approval_id", "subject_id", "session_id", "action",
    "resources", "run_ref", "policy_digest", "request_digest", "status",
    "deny_reason", "approver_id", "ttl_seconds", "created_at", "expires_at",
    "decided_at", "execution_authorized", "dispatch_authorized",
    "execution_proof", "seq", "prev",
})
_RECORD_KEYS_V2 = _RECORD_KEYS_V1 | frozenset({"execution_object_digest"})
_RECORD_KEYS = _RECORD_KEYS_V2
_IMMUTABLE_KEYS = (
    "subject_id", "session_id", "action", "resources", "run_ref",
    "policy_digest", "request_digest", "ttl_seconds", "created_at", "expires_at",
)
_IMMUTABLE_KEYS_V2 = _IMMUTABLE_KEYS + ("execution_object_digest",)
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_RW_FLAGS = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
_MISSING = object()


class PermissionStateError(ValueError):
    """Base class for permission evaluator and approval store errors."""


class PermissionInvalid(PermissionStateError):
    """Invalid argument, rule, ambiguity, resource, action or configuration."""


class PermissionConflict(PermissionStateError):
    """An approval ID is reused with a different payload or terminal state."""


class PermissionCorrupt(PermissionStateError):
    """The store, file, chain or record is unsafe or corrupt."""


class PermissionBusy(PermissionStateError):
    """The approval store lock is held by another reader or writer."""


class PermissionNotFound(PermissionStateError):
    """The requested approval is absent."""


class PermissionLimit(PermissionStateError):
    """The approval store would exceed a record, line or byte limit."""


class PermissionExpired(PermissionStateError):
    """The approval is pending but past its recorded expiry."""


class PermissionPolicyMismatch(PermissionStateError):
    """The supplied policy digest does not match the approval's policy digest."""


def _canonical_json_bytes(value) -> bytes:
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fsync(fd: int) -> None:
    os.fsync(fd)


def _reject_constant(value: str):
    raise ValueError(value)


def _text_ok(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(unicodedata.category(char) == "Cc" for char in value)


def _safe_text(value, limit: int = MAX_TEXT) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and 1 <= len(value) <= limit
        and _text_ok(value)
    )


def _same_actor(approver: str, subject: str) -> bool:
    """Compare actor ids after trimming outer whitespace and NFKC."""
    return unicodedata.normalize("NFKC", approver.strip()) == unicodedata.normalize(
        "NFKC",
        subject.strip(),
    )


def _require_text(value, label: str, limit: int = MAX_TEXT) -> str:
    if not _safe_text(value, limit):
        raise PermissionInvalid(
            f"{label} must be non-empty text without control characters",
        )
    return value


def _tagged_digest(value) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("sha256:")
        and _HEX64.fullmatch(value[7:]) is not None
    )


def normalize_resource(resource) -> str:
    """Return a canonical ``workspace:<rel>`` resource.

    The path must be a non-empty relative path inside the workspace. Absolute
    paths, any ``..`` segment, NUL/control characters, backslashes (POSIX-only
    ``/`` separators) and an empty path are rejected with ``PermissionInvalid``.
    Empty segments and ``.`` segments are collapsed. Normalization is lexical
    only: it does not resolve symlinks or protect against TOCTOU races.
    """
    if not isinstance(resource, str):
        raise PermissionInvalid("resource must be a string")
    if not _text_ok(resource):
        raise PermissionInvalid("resource contains invalid characters")
    if "\\" in resource:
        raise PermissionInvalid("resource must use POSIX '/' separators")
    if not resource.startswith("workspace:"):
        raise PermissionInvalid("resource must start with workspace:")
    rel = resource[len("workspace:"):]
    if not rel or rel.startswith("/"):
        raise PermissionInvalid("resource must be a non-empty relative path")
    parts: list[str] = []
    for segment in rel.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise PermissionInvalid("resource must not contain '..' segments")
        parts.append(segment)
    if not parts:
        raise PermissionInvalid("resource must be a non-empty relative path")
    return "workspace:" + "/".join(parts)


def _normalize_rule_resource(value) -> str:
    if not isinstance(value, str) or not value.startswith("workspace:"):
        raise PermissionInvalid("rule resource must start with workspace:")
    if not _text_ok(value):
        raise PermissionInvalid("rule resource contains invalid characters")
    if "\\" in value:
        raise PermissionInvalid("rule resource must use POSIX '/' separators")
    rel = value[len("workspace:"):]
    if not rel or rel.startswith("/"):
        raise PermissionInvalid("rule resource must be a non-empty relative path")
    segments = rel.split("/")
    if any(segment in ("", ".", "..") for segment in segments):
        raise PermissionInvalid("rule resource contains an invalid path segment")
    return "workspace:" + "/".join(segments)


def _compile_rule_resource(pattern: str) -> re.Pattern:
    pieces = []
    for char in pattern[len("workspace:"):]:
        if char == "*":
            pieces.append("[^/]*")
        elif char == "?":
            pieces.append("[^/]")
        else:
            pieces.append(re.escape(char))
    return re.compile("workspace:" + "".join(pieces) + r"\Z")


def _normalize_rules(rules) -> list[dict]:
    if not isinstance(rules, (list, tuple)):
        raise PermissionInvalid("rules must be a list of rule objects")
    normalized: list[dict] = []
    seen_ids: set[str] = set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or rule.keys() != _RULE_KEYS:
            raise PermissionInvalid(f"rule {index} has invalid fields")
        rule_id = _require_text(rule["id"], "rule.id")
        action = rule["action"]
        if not isinstance(action, str) or action not in ACTIONS:
            raise PermissionInvalid(f"rule {rule_id!r} has an unsupported action")
        resource = _normalize_rule_resource(rule["resource"])
        effect = rule["effect"]
        if not isinstance(effect, str) or effect not in EFFECTS:
            raise PermissionInvalid(f"rule {rule_id!r} has an invalid effect")
        scope = rule["scope"]
        if not isinstance(scope, str) or scope not in SCOPES:
            raise PermissionInvalid(f"rule {rule_id!r} has an invalid scope")
        order = rule["order"]
        if type(order) is not int:
            raise PermissionInvalid(f"rule {rule_id!r} order must be an integer")
        if rule_id in seen_ids:
            raise PermissionInvalid(f"duplicate rule id: {rule_id!r}")
        seen_ids.add(rule_id)
        normalized.append({
            "id": rule_id,
            "action": action,
            "resource": resource,
            "effect": effect,
            "scope": scope,
            "order": order,
        })
    return normalized


def _policy_digest_normalized(rules: list[dict]) -> str:
    ordered = sorted(
        rules,
        key=lambda rule: (
            SCOPE_RANK[rule["scope"]],
            rule["order"],
            rule["id"],
            rule["action"],
            rule["resource"],
            rule["effect"],
        ),
    )
    payload = {"format": POLICY_FORMAT, "rules": ordered}
    return "sha256:" + _sha256_bytes(_canonical_json_bytes(payload))


def policy_digest(rules) -> str:
    """Return the canonical ``sha256:<hex>`` digest of a normalized rule set."""
    return _policy_digest_normalized(_normalize_rules(rules))


def _normalize_resource_list(resources, *, sort: bool) -> list[str]:
    if not isinstance(resources, (list, tuple)):
        raise PermissionInvalid("resources must be a list of workspace resources")
    if not (1 <= len(resources) <= MAX_RESOURCES):
        raise PermissionInvalid("resources must contain between 1 and 256 items")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in resources:
        resource = normalize_resource(item)
        if resource in seen:
            raise PermissionInvalid(f"duplicate resource: {resource!r}")
        seen.add(resource)
        normalized.append(resource)
    if sort:
        normalized.sort()
    return normalized


def _normalize_request(request) -> dict:
    if not isinstance(request, dict):
        raise PermissionInvalid("request must be a mapping")
    keys = set(request)
    if not _REQUEST_REQUIRED <= keys or not keys <= _REQUEST_ALLOWED:
        raise PermissionInvalid("request has missing or unknown fields")
    return {
        "subject_id": _require_text(request["subject_id"], "subject_id"),
        "session_id": _require_text(request["session_id"], "session_id"),
        "action": _normalize_action(request["action"]),
        "resources": _normalize_resource_list(request["resources"], sort=False),
        "run_ref": (
            None if request.get("run_ref") is None
            else _require_text(request["run_ref"], "run_ref")
        ),
    }


def _normalize_action(action) -> str:
    if not isinstance(action, str) or action not in ACTIONS:
        raise PermissionInvalid("action must be fs.read or fs.write")
    return action


def evaluate(request, rules) -> dict:
    """Evaluate a permission request against a rule set without I/O.

    Rules are validated completely first; invalid fields, duplicate rule IDs or
    same-scope duplicate ``order`` hits for a resource fail closed by raising
    ``PermissionInvalid`` (they never produce a guessed ordering). Explicit
    ``deny`` has global priority over every layer and order. Otherwise the
    highest matching scope (``global -> project -> session``) wins and within a
    scope the largest ``order`` wins. Missing matches and empty rules default
    to ``deny``. Multi-resource results aggregate as ``deny > ask > allow``.
    """
    normalized_rules = _normalize_rules(rules)
    normalized_request = _normalize_request(request)
    digest = _policy_digest_normalized(normalized_rules)
    compiled = [
        (rule, _compile_rule_resource(rule["resource"])) for rule in normalized_rules
    ]
    action = normalized_request["action"]
    resource_results: list[dict] = []
    for resource in normalized_request["resources"]:
        matches = [
            rule for rule, pattern in compiled
            if rule["action"] == action and pattern.fullmatch(resource)
        ]
        by_scope: dict[str, list[dict]] = {}
        for rule in matches:
            by_scope.setdefault(rule["scope"], []).append(rule)
        for scope, scoped in by_scope.items():
            orders = [rule["order"] for rule in scoped]
            if len(orders) != len(set(orders)):
                raise PermissionInvalid(
                    f"ambiguous rule order in scope {scope!r} for {resource!r}",
                )
        deny_matches = [rule for rule in matches if rule["effect"] == "deny"]
        if deny_matches:
            selected = max(
                deny_matches,
                key=lambda rule: (SCOPE_RANK[rule["scope"]], rule["order"]),
            )
            resource_results.append({
                "resource": resource,
                "decision": "deny",
                "reason": "explicit_deny",
                "matched_rule_id": selected["id"],
                "matched_scope": selected["scope"],
                "matched_order": selected["order"],
            })
            continue
        if not matches:
            resource_results.append({
                "resource": resource,
                "decision": "deny",
                "reason": "default_deny",
                "matched_rule_id": None,
                "matched_scope": None,
                "matched_order": None,
            })
            continue
        top_rank = max(SCOPE_RANK[rule["scope"]] for rule in matches)
        layer = [
            rule for rule in matches if SCOPE_RANK[rule["scope"]] == top_rank
        ]
        selected = max(layer, key=lambda rule: rule["order"])
        decision = selected["effect"]
        reason = "rule_allow" if decision == "allow" else "rule_ask"
        resource_results.append({
            "resource": resource,
            "decision": decision,
            "reason": reason,
            "matched_rule_id": selected["id"],
            "matched_scope": selected["scope"],
            "matched_order": selected["order"],
        })
    decisions = [item["decision"] for item in resource_results]
    if "deny" in decisions:
        decision = "deny"
        reason = (
            "explicit_deny"
            if any(item["reason"] == "explicit_deny" for item in resource_results)
            else "default_deny"
        )
    elif "ask" in decisions:
        decision = "ask"
        reason = "rule_ask"
    else:
        decision = "allow"
        reason = "rule_allow"
    return {
        "action": action,
        "decision": decision,
        "reason": reason,
        "resources": resource_results,
        "policy_digest": digest,
        "execution_authorized": False,
        "dispatch_authorized": False,
        "execution_proof": False,
    }


def _make_request_digest(payload: dict) -> str:
    body = {
        "format": REQUEST_DIGEST_FORMAT,
        "subject_id": payload["subject_id"],
        "session_id": payload["session_id"],
        "action": payload["action"],
        "resources": list(payload["resources"]),
        "run_ref": payload["run_ref"],
        "policy_digest": payload["policy_digest"],
    }
    return "sha256:" + _sha256_bytes(_canonical_json_bytes(body))


def compute_request_digest(request: dict, *, policy_digest: str) -> str:
    """Compute ApprovalStore.request's digest from the evaluated input."""
    if not _tagged_digest(policy_digest):
        raise PermissionInvalid("invalid policy_digest")
    normalized = _normalize_request(request)
    normalized["resources"].sort()
    return _make_request_digest({**normalized, "policy_digest": policy_digest})


def compute_execution_object_digest(
    *,
    scope: str,
    subject_id: str,
    session_id: str,
    checkpoint_id: str,
    run_id: str,
    snapshot: str,
    content_digest: str,
    binding_record_digest: str,
    descriptor_record_digest: str,
    action: str,
    resources,
    run_ref: str | None,
    request_digest: str,
    policy_digest: str,
) -> str:
    """Return the canonical digest of one concrete execution object.

    This is the trusted control-entry computation for the S3b
    ``execution_object_digest``. Every field is validated or normalized the
    same way the authorization gate validates its own inputs: tagged digests
    must be ``sha256:<64 lowercase hex>``, text fields must be safe text, and
    ``resources`` are normalized and sorted into a canonical list. The domain
    separator prevents the digest from colliding with request or policy
    digests. Callers must compute this from material they actually verified;
    an applicant-supplied digest is never trusted on its own.
    """
    for label, value in (
        ("scope", scope),
        ("snapshot", snapshot),
        ("content_digest", content_digest),
        ("binding_record_digest", binding_record_digest),
        ("descriptor_record_digest", descriptor_record_digest),
        ("request_digest", request_digest),
        ("policy_digest", policy_digest),
    ):
        if not _tagged_digest(value):
            raise PermissionInvalid(f"{label} must be sha256:<64 lowercase hex>")
    subject = _require_text(subject_id, "subject_id")
    if subject != subject.strip():
        raise PermissionInvalid(
            "subject_id must not have leading or trailing whitespace",
        )
    session = _require_text(session_id, "session_id")
    checkpoint = _require_text(checkpoint_id, "checkpoint_id")
    run = _require_text(run_id, "run_id")
    normalized_action = _normalize_action(action)
    normalized_resources = _normalize_resource_list(resources, sort=True)
    if run_ref is not None:
        run_ref = _require_text(run_ref, "run_ref")
    body = {
        "format": EXECUTION_OBJECT_DOMAIN,
        "scope": scope,
        "subject_id": subject,
        "session_id": session,
        "checkpoint_id": checkpoint,
        "run_id": run,
        "snapshot": snapshot,
        "content_digest": content_digest,
        "binding_record_digest": binding_record_digest,
        "descriptor_record_digest": descriptor_record_digest,
        "action": normalized_action,
        "resources": normalized_resources,
        "run_ref": run_ref,
        "request_digest": request_digest,
        "policy_digest": policy_digest,
    }
    return "sha256:" + _sha256_bytes(_canonical_json_bytes(body))


def _parse_utc_text(value) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.utcoffset() != timedelta(0):
        return None
    return parsed


def _as_utc(value, label: str = "now") -> datetime:
    if value is None:
        return datetime.now(UTC)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise PermissionInvalid(f"{label} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _normalize_approval_id(value) -> str:
    if not _safe_text(value, MAX_TEXT):
        raise PermissionInvalid("approval_id must be non-empty text")
    return value


def _normalize_ttl(value) -> int:
    if value is None:
        return DEFAULT_TTL_SECONDS
    if type(value) is not int or not (1 <= value <= DEFAULT_TTL_SECONDS):
        raise PermissionInvalid(
            "ttl_seconds must be an integer between 1 and 86400",
        )
    return value


def _decode(raw: bytes) -> dict:
    try:
        value = json.loads(raw, parse_constant=_reject_constant)
        if isinstance(value, dict) and _canonical_json_bytes(value) == raw:
            return value
    except PermissionCorrupt:
        raise
    except (ValueError, RecursionError, UnicodeEncodeError):
        pass
    raise PermissionCorrupt("approval record is not canonical JSON") from None


def _validate_record(record) -> dict:
    if not isinstance(record, dict):
        raise PermissionCorrupt("approval record is invalid")
    record_format = record.get("format")
    if record_format == APPROVAL_FORMAT_V1:
        record_keys = _RECORD_KEYS_V1
        record_version = 1
    elif record_format == APPROVAL_FORMAT_V2:
        record_keys = _RECORD_KEYS_V2
        record_version = 2
    else:
        raise PermissionCorrupt("approval record is invalid")
    if record.keys() != record_keys:
        raise PermissionCorrupt("approval record is invalid")
    if record_version == 2 and not _tagged_digest(record["execution_object_digest"]):
        raise PermissionCorrupt("approval record is invalid")
    if (
        record["event"] not in ("requested", "decided")
        or not _safe_text(record["approval_id"])
        or not _safe_text(record["subject_id"])
        or not _safe_text(record["session_id"])
        or record["action"] not in ACTIONS
        or not (record["run_ref"] is None or _safe_text(record["run_ref"]))
        or not _tagged_digest(record["policy_digest"])
        or not _tagged_digest(record["request_digest"])
        or record["status"] not in ("pending", "approved", "denied")
        or not (
            record["deny_reason"] is None
            or record["deny_reason"] in DENY_REASONS
        )
        or not (
            record["approver_id"] is None or _safe_text(record["approver_id"])
        )
        or type(record["ttl_seconds"]) is not int
        or not (1 <= record["ttl_seconds"] <= DEFAULT_TTL_SECONDS)
        or record["execution_authorized"] is not False
        or record["dispatch_authorized"] is not False
        or record["execution_proof"] is not False
        or type(record["seq"]) is not int
        or record["seq"] < 1
        or not (
            record["prev"] is None
            or (
                isinstance(record["prev"], str)
                and _HEX64.fullmatch(record["prev"]) is not None
            )
        )
    ):
        raise PermissionCorrupt("approval record is invalid")
    resources = record["resources"]
    if (
        not isinstance(resources, list)
        or not (1 <= len(resources) <= MAX_RESOURCES)
        or not all(isinstance(resource, str) for resource in resources)
        or resources != sorted(set(resources))
    ):
        raise PermissionCorrupt("approval record is invalid")
    for resource in resources:
        try:
            normalized = normalize_resource(resource)
        except PermissionInvalid:
            raise PermissionCorrupt("approval record is invalid") from None
        if normalized != resource:
            raise PermissionCorrupt("approval record is invalid")
    created = _parse_utc_text(record["created_at"])
    expires = _parse_utc_text(record["expires_at"])
    if created is None or expires is None:
        raise PermissionCorrupt("approval record is invalid")
    if expires != created + timedelta(seconds=record["ttl_seconds"]):
        raise PermissionCorrupt("approval record expiry does not match ttl")
    decided = None
    if record["decided_at"] is not None:
        decided = _parse_utc_text(record["decided_at"])
        if decided is None or decided < created:
            raise PermissionCorrupt("approval record has an invalid decision time")
    event = record["event"]
    status = record["status"]
    deny_reason = record["deny_reason"]
    approver_id = record["approver_id"]
    if event == "requested":
        if (
            status != "pending"
            or deny_reason is not None
            or approver_id is not None
            or record["decided_at"] is not None
        ):
            raise PermissionCorrupt("approval request record is invalid")
    elif status == "approved":
        if (
            deny_reason is not None
            or not _safe_text(approver_id)
            or decided is None
        ):
            raise PermissionCorrupt("approval decision record is invalid")
        if (
            not _safe_text(approver_id)
            or approver_id != approver_id.strip()
            or _same_actor(approver_id, record["subject_id"])
        ):
            raise PermissionCorrupt("approval decision record is invalid")
        if decided >= expires:
            raise PermissionCorrupt("approval decision time is not before expiry")
    elif status == "denied":
        if deny_reason not in DENY_REASONS or decided is None:
            raise PermissionCorrupt("approval decision record is invalid")
        if deny_reason == "reject":
            if (
                not _safe_text(approver_id)
                or approver_id != approver_id.strip()
                or _same_actor(approver_id, record["subject_id"])
            ):
                raise PermissionCorrupt("approval decision record is invalid")
            if decided >= expires:
                raise PermissionCorrupt("approval decision time is not before expiry")
        elif deny_reason == "cancel":
            if approver_id is not None:
                raise PermissionCorrupt("approval decision record is invalid")
            if decided >= expires:
                raise PermissionCorrupt("approval decision time is not before expiry")
        else:
            if approver_id is not None:
                raise PermissionCorrupt("approval decision record is invalid")
            if decided < expires:
                raise PermissionCorrupt("approval expiry time is before expiry")
    else:
        raise PermissionCorrupt("approval decision record is invalid")
    expected_digest = _make_request_digest(record)
    if record["request_digest"] != expected_digest:
        raise PermissionCorrupt("approval request digest does not match")
    return record


def _validate_chain(raw: bytes) -> tuple[dict[str, dict], int]:
    if len(raw) > MAX_STATE_BYTES:
        raise PermissionCorrupt("approval chain exceeds the byte limit")
    if raw and not raw.endswith(b"\n"):
        raise PermissionCorrupt("approval chain is truncated")
    latest: dict[str, dict] = {}
    count = 0
    prev: str | None = None
    for seq, line in enumerate(raw.split(b"\n")[:-1], 1):
        if not line or len(line) + 1 > MAX_JSON_BYTES:
            raise PermissionCorrupt("approval chain contains an invalid line")
        if count >= MAX_RECORDS:
            raise PermissionCorrupt("approval chain exceeds the record limit")
        record = _validate_record(_decode(line))
        if record["seq"] != seq:
            raise PermissionCorrupt("approval sequence is not contiguous")
        if record["prev"] != prev:
            raise PermissionCorrupt("approval chain link does not match")
        approval_id = record["approval_id"]
        prior = latest.get(approval_id)
        if record["event"] == "requested":
            if prior is not None:
                raise PermissionCorrupt("approval chain repeats a request")
        else:
            if prior is None:
                raise PermissionCorrupt("approval decision has no request")
            if prior["status"] != "pending":
                raise PermissionCorrupt(
                    "approval decision follows a terminal state",
                )
            immutable = (
                _IMMUTABLE_KEYS_V2
                if prior["format"] == APPROVAL_FORMAT_V2
                else _IMMUTABLE_KEYS
            )
            if record["format"] != prior["format"] or any(
                prior[key] != record[key] for key in immutable
            ):
                raise PermissionCorrupt("approval decision changed its request")
        latest[approval_id] = record
        count += 1
        prev = _sha256_bytes(line + b"\n")
    return latest, count


def _chain_prev(raw: bytes) -> str | None:
    if not raw:
        return None
    start = raw.rfind(b"\n", 0, len(raw) - 1) + 1
    return _sha256_bytes(raw[start:])


def _check_dir(info: os.stat_result) -> bool:
    return (
        stat.S_ISDIR(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o700
        and info.st_uid == os.getuid()
    )


def _check_regular(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_uid == os.getuid()
        and info.st_nlink == 1
    )


def _check_name(directory_fd: int, name: str, fd: int) -> None:
    try:
        named = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        opened = os.fstat(fd)
    except OSError:
        raise PermissionCorrupt("approval path is unsafe") from None
    if not os.path.samestat(named, opened):
        raise PermissionCorrupt("approval path is unsafe")


def _read_fd(fd: int, limit: int) -> bytes:
    chunks: list[bytes] = []
    offset = 0
    while True:
        try:
            chunk = os.pread(fd, min(1 << 20, limit + 1 - offset), offset)
        except OSError:
            raise PermissionCorrupt("approval file cannot be read") from None
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
        if offset > limit:
            break
    return b"".join(chunks)


def _flock(fd: int, operation: int) -> None:
    try:
        fcntl.flock(fd, operation)
    except BlockingIOError:
        raise PermissionBusy("approval store is busy") from None
    except OSError:
        raise PermissionCorrupt("approval store cannot be locked") from None


def _open_read(sidecar_fd: int, name: str) -> int | None:
    try:
        fd = os.open(name, _READ_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        return None
    except OSError:
        raise PermissionCorrupt("approval file is unsafe") from None
    try:
        if not _check_regular(os.fstat(fd)):
            raise PermissionCorrupt("approval file is unsafe")
        _check_name(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _check_opened(sidecar_fd: int, name: str, fd: int) -> None:
    if not _check_regular(os.fstat(fd)):
        raise PermissionCorrupt("approval file is unsafe")
    _check_name(sidecar_fd, name, fd)


def _open_write(sidecar_fd: int, name: str) -> tuple[int, bool]:
    created = False
    try:
        fd = os.open(name, _RW_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        try:
            fd = os.open(
                name, _RW_FLAGS | os.O_CREAT | os.O_EXCL, 0o600,
                dir_fd=sidecar_fd,
            )
            created = True
        except FileExistsError:
            try:
                fd = os.open(name, _RW_FLAGS, dir_fd=sidecar_fd)
            except OSError:
                raise PermissionCorrupt("approval file is unsafe") from None
        except OSError:
            raise PermissionCorrupt("approval file is unsafe") from None
    except OSError:
        raise PermissionCorrupt("approval file is unsafe") from None
    try:
        if created:
            try:
                os.fchmod(fd, 0o600)
            except OSError:
                raise PermissionCorrupt("approval file is unsafe") from None
        _check_opened(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd, created


def _open_existing_write(sidecar_fd: int, name: str, approval_id: str) -> int:
    try:
        fd = os.open(name, _RW_FLAGS, dir_fd=sidecar_fd)
    except FileNotFoundError:
        raise PermissionNotFound(f"approval not found: {approval_id!r}") from None
    except OSError:
        raise PermissionCorrupt("approval file is unsafe") from None
    try:
        _check_opened(sidecar_fd, name, fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read_checked(fd: int, sidecar_fd: int, name: str) -> bytes:
    try:
        info = os.fstat(fd)
    except OSError:
        raise PermissionCorrupt("approval file is unsafe") from None
    if not _check_regular(info):
        raise PermissionCorrupt("approval file is unsafe")
    _check_name(sidecar_fd, name, fd)
    raw = _read_fd(fd, MAX_STATE_BYTES)
    try:
        after = os.fstat(fd)
    except OSError:
        raise PermissionCorrupt("approval file is unsafe") from None
    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
        info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    ):
        raise PermissionCorrupt("approval file changed during the read")
    _check_name(sidecar_fd, name, fd)
    return raw


def _rollback(fd: int, sidecar_fd: int, created: bool, start: int | None) -> None:
    if start is not None:
        with suppress(BaseException):
            os.ftruncate(fd, start)
        with suppress(BaseException):
            _fsync(fd)
    if created:
        with suppress(BaseException):
            _fsync(sidecar_fd)


def _append_record(
    fd: int,
    sidecar_fd: int,
    created: bool,
    raw: bytes,
    record: dict,
) -> dict:
    _validate_record(record)
    if record["seq"] > MAX_RECORDS:
        raise PermissionLimit("approval record limit exceeded")
    line = _canonical_json_bytes(record) + b"\n"
    if len(line) > MAX_JSON_BYTES:
        raise PermissionLimit("approval record exceeds the line size limit")
    if len(raw) + len(line) > MAX_STATE_BYTES:
        raise PermissionLimit("approval chain exceeds the byte limit")
    start: int | None = None
    written = False
    try:
        start = len(raw)
        if os.write(fd, line) != len(line):
            raise OSError("short append")
        _fsync(fd)
        _fsync(sidecar_fd)
        expected = raw + line
        readback = _read_fd(fd, MAX_STATE_BYTES)
        if readback != expected:
            raise PermissionCorrupt(
                "approval append readback does not match the written record",
            )
        _check_opened(sidecar_fd, APPROVALS_NAME, fd)
        written = True
        return record
    finally:
        if not written and start is not None:
            _rollback(fd, sidecar_fd, created, start)


def _view(record: dict, now: datetime) -> dict:
    view = dict(record)
    expires = _parse_utc_text(record["expires_at"])
    expired = (
        record["status"] == "pending"
        and expires is not None
        and now >= expires
    )
    view["expired"] = expired
    view["effective_status"] = "denied" if expired else record["status"]
    if record["format"] == APPROVAL_FORMAT_V2:
        view["record_version"] = "2"
        view["execution_eligible"] = True
    else:
        view["record_version"] = "1"
        view["execution_eligible"] = False
    return view


def _validate_ask_evaluation(
    evaluation,
    *,
    action: str,
    resources: list[str],
    policy_digest: str,
) -> None:
    if not isinstance(evaluation, dict):
        raise PermissionInvalid("evaluation must be a dict returned by evaluate()")
    if evaluation.get("decision") != "ask":
        raise PermissionInvalid("only ask conclusions can request approval")
    if evaluation.get("action") != action:
        raise PermissionInvalid("evaluation action does not match request action")
    if evaluation.get("policy_digest") != policy_digest:
        raise PermissionInvalid(
            "evaluation policy_digest does not match policy_digest",
        )
    entries = evaluation.get("resources")
    if not isinstance(entries, list):
        raise PermissionInvalid("evaluation resources must be a list")
    evaluation_resources: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("resource"), str):
            raise PermissionInvalid("evaluation resources are invalid")
        try:
            normalized = normalize_resource(entry["resource"])
        except PermissionInvalid:
            raise PermissionInvalid("evaluation resources are invalid") from None
        evaluation_resources.append(normalized)
    if (
        len(evaluation_resources) != len(set(evaluation_resources))
        or sorted(set(evaluation_resources)) != resources
    ):
        raise PermissionInvalid(
            "evaluation resources do not match request resources",
        )


class ApprovalStore:
    """Private local three-state approval store under ``<workspace>/permission-state``.

    The store opens the workspace and sidecar without following symbolic links,
    requires private permissions, validates the whole hash chain before any
    read or append, and never appends to a corrupt chain. Read-only queries do
    not create directories or files. Expiry of a still-pending record is
    reported as computed state; only ``expire()`` persists the ``expire``
    transition. Every returned record carries the three authorization flags as
    ``False`` and adds computed ``expired`` / ``effective_status`` fields.
    """

    def __init__(self, workspace_root: Path | str):
        workspace_path = Path(workspace_root)
        if not workspace_path.is_absolute():
            raise PermissionInvalid("permission workspace must be an absolute path")
        self.workspace = workspace_path

    @property
    def approvals_path(self) -> Path:
        return self.workspace / STATE_NAME / APPROVALS_NAME

    def _open_workspace(self) -> int:
        try:
            fd = os.open(self.workspace, _DIR_FLAGS)
        except OSError:
            raise PermissionCorrupt(
                "permission workspace is missing or unsafe",
            ) from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise PermissionCorrupt(
                    "permission workspace is missing or unsafe",
                )
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _open_sidecar(self, workspace_fd: int, *, create: bool) -> int | None:
        created = False
        if create:
            try:
                os.mkdir(STATE_NAME, mode=0o700, dir_fd=workspace_fd)
                created = True
            except FileExistsError:
                pass
            except OSError:
                raise PermissionCorrupt("permission sidecar is unsafe") from None
        try:
            fd = os.open(STATE_NAME, _DIR_FLAGS, dir_fd=workspace_fd)
        except FileNotFoundError:
            if create:
                raise PermissionCorrupt("permission sidecar is missing") from None
            return None
        except OSError:
            raise PermissionCorrupt("permission sidecar is unsafe") from None
        try:
            if created:
                try:
                    os.fchmod(fd, 0o700)
                except OSError:
                    raise PermissionCorrupt(
                        "permission sidecar is unsafe",
                    ) from None
            if not _check_dir(os.fstat(fd)):
                raise PermissionCorrupt("permission sidecar is unsafe")
            _check_name(workspace_fd, STATE_NAME, fd)
            if created:
                _fsync(workspace_fd)
        except BaseException:
            os.close(fd)
            raise
        return fd

    def _load_latest(self) -> dict[str, dict]:
        workspace_fd = self._open_workspace()
        try:
            sidecar_fd = self._open_sidecar(workspace_fd, create=False)
            if sidecar_fd is None:
                return {}
            try:
                fd = _open_read(sidecar_fd, APPROVALS_NAME)
                if fd is None:
                    return {}
                try:
                    _flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    raw = _read_checked(fd, sidecar_fd, APPROVALS_NAME)
                    latest, _ = _validate_chain(raw)
                    return latest
                finally:
                    os.close(fd)
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    @contextmanager
    def _exclusive(self, approval_id: str, *, create: bool):
        workspace_fd = self._open_workspace()
        try:
            sidecar_fd = self._open_sidecar(workspace_fd, create=create)
            if sidecar_fd is None:
                raise PermissionNotFound(f"approval not found: {approval_id!r}")
            try:
                if create:
                    fd, created = _open_write(sidecar_fd, APPROVALS_NAME)
                else:
                    fd = _open_existing_write(
                        sidecar_fd, APPROVALS_NAME, approval_id,
                    )
                    created = False
                try:
                    _flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    raw = _read_checked(fd, sidecar_fd, APPROVALS_NAME)
                    latest, count = _validate_chain(raw)
                    yield fd, sidecar_fd, created, raw, latest, count
                finally:
                    os.close(fd)
            finally:
                os.close(sidecar_fd)
        finally:
            os.close(workspace_fd)

    def get(self, approval_id: str, *, now: datetime | None = None) -> dict | None:
        """Return the latest approval record view, or ``None`` if absent."""
        _normalize_approval_id(approval_id)
        now_dt = _as_utc(now)
        record = self._load_latest().get(approval_id)
        return None if record is None else _view(record, now_dt)

    def list_pending(self, *, now: datetime | None = None) -> list[dict]:
        """Return stored-pending approval views in request order.

        Records whose stored status is ``pending`` are included even when
        computed ``expired`` is true, so callers can persist expiration with
        ``expire()``. Terminal records are excluded.
        """
        now_dt = _as_utc(now)
        latest = self._load_latest()
        return [
            _view(record, now_dt)
            for record in latest.values()
            if record["status"] == "pending"
        ]

    def request(
        self,
        approval_id: str,
        *,
        subject_id: str,
        session_id: str,
        action: str,
        resources,
        evaluation=_MISSING,
        policy_digest: str,
        execution_object_digest: str,
        run_ref: str | None = None,
        ttl_seconds: int | None = None,
        now: datetime | None = None,
    ) -> dict:
        """Create or idempotently return a pending ``molt.approval/2`` request.

        ``evaluation`` must be the dict returned by ``evaluate()``; it must
        report ``decision == "ask"``, the same ``action``, the same normalized
        resource set and the same ``policy_digest`` as the request, otherwise
        ``PermissionInvalid`` is raised. ``execution_object_digest`` is
        required and must be the tagged digest computed by a trusted control
        entry (see ``compute_execution_object_digest``); the record is written
        as ``molt.approval/2``. An existing ``molt.approval/1`` record is never
        upgraded or reused for a v2 request: reusing its ``approval_id``
        raises ``PermissionConflict``. The payload excludes TTL on repeat: the
        same ``approval_id`` with the same v2 payload returns the original
        record without appending and without refreshing ``expires_at``. Any
        payload difference raises ``PermissionConflict``.
        """
        _normalize_approval_id(approval_id)
        subject = _require_text(subject_id, "subject_id")
        if subject != subject.strip():
            raise PermissionInvalid(
                "subject_id must not have leading or trailing whitespace",
            )
        session = _require_text(session_id, "session_id")
        normalized_action = _normalize_action(action)
        normalized_resources = _normalize_resource_list(resources, sort=True)
        if run_ref is not None:
            run_ref = _require_text(run_ref, "run_ref")
        if not _tagged_digest(policy_digest):
            raise PermissionInvalid("policy_digest must be sha256:<64 lowercase hex>")
        if not _tagged_digest(execution_object_digest):
            raise PermissionInvalid(
                "execution_object_digest must be sha256:<64 lowercase hex>",
            )
        _validate_ask_evaluation(
            evaluation,
            action=normalized_action,
            resources=normalized_resources,
            policy_digest=policy_digest,
        )
        ttl = _normalize_ttl(ttl_seconds)
        now_dt = _as_utc(now)
        request_digest = _make_request_digest({
            "subject_id": subject,
            "session_id": session,
            "action": normalized_action,
            "resources": normalized_resources,
            "run_ref": run_ref,
            "policy_digest": policy_digest,
        })
        with self._exclusive(approval_id, create=True) as (
            fd, sidecar_fd, created, raw, latest, count,
        ):
            existing = latest.get(approval_id)
            if existing is not None:
                if (
                    existing["format"] == APPROVAL_FORMAT_V2
                    and existing["request_digest"] == request_digest
                    and existing["subject_id"] == subject
                    and existing["session_id"] == session
                    and existing["action"] == normalized_action
                    and existing["resources"] == normalized_resources
                    and existing["run_ref"] == run_ref
                    and existing["policy_digest"] == policy_digest
                    and existing["execution_object_digest"] == execution_object_digest
                ):
                    return _view(existing, now_dt)
                raise PermissionConflict(
                    f"approval conflict for approval_id {approval_id!r}",
                )
            created_at = now_dt.isoformat()
            expires_at = (now_dt + timedelta(seconds=ttl)).isoformat()
            record = {
                "format": APPROVAL_FORMAT_V2,
                "event": "requested",
                "approval_id": approval_id,
                "subject_id": subject,
                "session_id": session,
                "action": normalized_action,
                "resources": normalized_resources,
                "run_ref": run_ref,
                "policy_digest": policy_digest,
                "execution_object_digest": execution_object_digest,
                "request_digest": request_digest,
                "status": "pending",
                "deny_reason": None,
                "approver_id": None,
                "ttl_seconds": ttl,
                "created_at": created_at,
                "expires_at": expires_at,
                "decided_at": None,
                "execution_authorized": False,
                "dispatch_authorized": False,
                "execution_proof": False,
                "seq": count + 1,
                "prev": _chain_prev(raw),
            }
            appended = _append_record(fd, sidecar_fd, created, raw, record)
            return _view(appended, now_dt)

    def _decided_record(
        self,
        prior: dict,
        *,
        count: int,
        raw: bytes,
        status: str,
        deny_reason: str | None,
        approver_id: str | None,
        decided_at: datetime,
    ) -> dict:
        record = dict(prior)
        record.update({
            "event": "decided",
            "status": status,
            "deny_reason": deny_reason,
            "approver_id": approver_id,
            "decided_at": decided_at.isoformat(),
            "seq": count + 1,
            "prev": _chain_prev(raw),
        })
        return record

    def decide(
        self,
        approval_id: str,
        *,
        approver_id: str,
        decision: str,
        policy_digest: str,
        now: datetime | None = None,
    ) -> dict:
        """Approve or reject a pending, unexpired approval under one lock."""
        _normalize_approval_id(approval_id)
        approver = _require_text(approver_id, "approver_id")
        if approver != approver.strip():
            raise PermissionInvalid(
                "approver_id must not have leading or trailing whitespace",
            )
        if not isinstance(decision, str) or decision not in APPROVAL_DECISIONS:
            raise PermissionInvalid("decision must be approve or reject")
        if not _tagged_digest(policy_digest):
            raise PermissionInvalid("policy_digest must be sha256:<64 lowercase hex>")
        now_dt = _as_utc(now)
        with self._exclusive(approval_id, create=False) as (
            fd, sidecar_fd, created, raw, latest, count,
        ):
            record = latest.get(approval_id)
            if record is None:
                raise PermissionNotFound(f"approval not found: {approval_id!r}")
            created = _parse_utc_text(record["created_at"])
            if created is not None and now_dt < created:
                raise PermissionInvalid("now must not precede created_at")
            if record["policy_digest"] != policy_digest:
                raise PermissionPolicyMismatch(
                    "approval policy digest does not match the current policy",
                )
            if record["status"] != "pending":
                raise PermissionConflict(
                    f"approval {approval_id!r} is already terminal",
                )
            if _same_actor(approver, record["subject_id"]):
                raise PermissionInvalid("approver_id must differ from subject_id")
            expires = _parse_utc_text(record["expires_at"])
            if expires is not None and now_dt >= expires:
                raise PermissionExpired(
                    f"approval {approval_id!r} has expired",
                )
            if decision == "approve":
                status, deny_reason = "approved", None
            else:
                status, deny_reason = "denied", "reject"
            updated = self._decided_record(
                record,
                count=count,
                raw=raw,
                status=status,
                deny_reason=deny_reason,
                approver_id=approver,
                decided_at=now_dt,
            )
            appended = _append_record(fd, sidecar_fd, created, raw, updated)
            return _view(appended, now_dt)

    def cancel(self, approval_id: str, *, now: datetime | None = None) -> dict:
        """Cancel a pending, unexpired approval and persist ``DENIED(cancel)``."""
        _normalize_approval_id(approval_id)
        now_dt = _as_utc(now)
        with self._exclusive(approval_id, create=False) as (
            fd, sidecar_fd, created, raw, latest, count,
        ):
            record = latest.get(approval_id)
            if record is None:
                raise PermissionNotFound(f"approval not found: {approval_id!r}")
            created = _parse_utc_text(record["created_at"])
            if created is not None and now_dt < created:
                raise PermissionInvalid("now must not precede created_at")
            if record["status"] != "pending":
                raise PermissionConflict(
                    f"approval {approval_id!r} is already terminal",
                )
            expires = _parse_utc_text(record["expires_at"])
            if expires is not None and now_dt >= expires:
                raise PermissionExpired(
                    f"approval {approval_id!r} has expired",
                )
            updated = self._decided_record(
                record,
                count=count,
                raw=raw,
                status="denied",
                deny_reason="cancel",
                approver_id=None,
                decided_at=now_dt,
            )
            appended = _append_record(fd, sidecar_fd, created, raw, updated)
            return _view(appended, now_dt)

    def expire(self, approval_id: str, *, now: datetime | None = None) -> dict:
        """Persist ``PENDING -> DENIED(expire)`` for a due approval."""
        _normalize_approval_id(approval_id)
        now_dt = _as_utc(now)
        with self._exclusive(approval_id, create=False) as (
            fd, sidecar_fd, created, raw, latest, count,
        ):
            record = latest.get(approval_id)
            if record is None:
                raise PermissionNotFound(f"approval not found: {approval_id!r}")
            if record["status"] != "pending":
                raise PermissionConflict(
                    f"approval {approval_id!r} is already terminal",
                )
            expires = _parse_utc_text(record["expires_at"])
            if expires is None or now_dt < expires:
                raise PermissionInvalid(
                    f"approval {approval_id!r} has not expired",
                )
            updated = self._decided_record(
                record,
                count=count,
                raw=raw,
                status="denied",
                deny_reason="expire",
                approver_id=None,
                decided_at=now_dt,
            )
            appended = _append_record(fd, sidecar_fd, created, raw, updated)
            return _view(appended, now_dt)

    def check_approval(
        self,
        approval_id: str,
        *,
        policy_digest: str,
        now: datetime | None = None,
    ) -> dict:
        """Report whether an approval is usable under the given policy digest."""
        _normalize_approval_id(approval_id)
        if not _tagged_digest(policy_digest):
            raise PermissionInvalid("policy_digest must be sha256:<64 lowercase hex>")
        now_dt = _as_utc(now)
        record = self._load_latest().get(approval_id)
        if record is None:
            return {"usable": False, "reason": "not_found"}
        if record["policy_digest"] != policy_digest:
            return {"usable": False, "reason": "policy_mismatch"}
        if record["status"] == "approved":
            return {"usable": True, "reason": "approved"}
        if record["status"] == "denied":
            reason = {
                "reject": "rejected",
                "expire": "expired",
                "cancel": "cancelled",
            }[record["deny_reason"]]
            return {"usable": False, "reason": reason}
        expires = _parse_utc_text(record["expires_at"])
        if expires is not None and now_dt >= expires:
            return {"usable": False, "reason": "expired"}
        return {"usable": False, "reason": "pending"}


__all__ = [
    "ACTIONS",
    "APPROVALS_NAME",
    "APPROVAL_DECISIONS",
    "APPROVAL_FORMAT",
    "APPROVAL_FORMAT_V1",
    "APPROVAL_FORMAT_V2",
    "ApprovalStore",
    "DEFAULT_TTL_SECONDS",
    "DENY_REASONS",
    "EFFECTS",
    "EXECUTION_OBJECT_DOMAIN",
    "MAX_JSON_BYTES",
    "MAX_RECORDS",
    "MAX_RESOURCES",
    "MAX_STATE_BYTES",
    "SCOPES",
    "STATE_NAME",
    "PermissionBusy",
    "PermissionConflict",
    "PermissionCorrupt",
    "PermissionExpired",
    "PermissionInvalid",
    "PermissionLimit",
    "PermissionNotFound",
    "PermissionPolicyMismatch",
    "PermissionStateError",
    "compute_execution_object_digest",
    "compute_request_digest",
    "evaluate",
    "normalize_resource",
    "policy_digest",
]
