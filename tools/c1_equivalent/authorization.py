"""Offline one-shot caller-mediated write authorization skeleton for C1-IA/1.

This module models the S6 W/E2/E3 authorization contract with pure standard
library code. It never imports ``molt``, never imports a network module, never
invokes a CLI, a kernel, a harness or a subprocess, and only persists an
authorization consumption record under the caller-supplied ``state_dir``. The
persisted record is offline test state, not C-1 evidence; ``run.py`` keeps its
fixed BLOCKED exit semantics.

A proposal binds the full final file tree (complete bytes or ``sha256`` +
``size``), the explicit deletion set, the canonical manifest digest, and the
target state/branch/generation/head/write-namespace and stage root. ``issue``
trusts only a separate independent receiver source receipt whose digest binds
the exact proposal; untrusted or model self-reported sources are refused.
``consume`` revalidates expiry, current state and the stage tree, then records
occupancy with an exclusive lock plus an atomically written, fsynced claim
receipt before returning a one-shot ``ClaimedWrite``. Concurrent, repeated,
expired, stale or mismatched consume attempts fail closed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

AUTHORIZATION_VERSION = 1
MAX_PATH_LENGTH = 4096
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
HEX40_64_RE = re.compile(r"^[0-9a-f]{40,64}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
GRANT_ID_RE = re.compile(r"^g-[0-9a-f]{32}$")

PROPOSAL_FIELDS = (
    "case_id",
    "branch",
    "state_id",
    "generation",
    "head",
    "files",
    "manifest_sha256",
    "deletes",
    "write_namespace_id",
    "state_dir",
    "stage_root",
    "caller",
    "request_id",
    "tool_request_id",
    "tool_request_ref",
    "expires_at",
)
SOURCE_FIELDS = (
    "role",
    "receipt_id",
    "case_id",
    "tool_request_id",
    "proposal_sha256",
    "independent",
)
CURRENT_FIELDS = (
    "state_id",
    "branch",
    "generation",
    "head",
    "write_namespace_id",
    "files",
)
POLICY_FIELDS = (
    "now",
    "max_ttl_seconds",
    "trusted_roles",
    "max_files",
    "max_total_bytes",
)
CLAIM_FIELDS = frozenset(
    (
        "v",
        "authorization_id",
        "grant_digest",
        "case_id",
        "state_id",
        "branch",
        "generation",
        "head",
        "write_namespace_id",
        "stage_root",
        "caller",
        "request_id",
        "tool_request_id",
        "manifest_sha256",
        "stage_tree_manifest_sha256",
        "consumed_at",
        "one_shot",
    )
)
CLAIM_SCHEMA_VERSION = 1
DENIAL_DECISIONS = frozenset(("deny", "denied", "reject", "rejected"))


class AuthorizationError(Exception):
    """Base failure for authorization issue/consume/verification."""

    verdict = "BLOCKED"

    def __init__(
        self,
        code: str,
        detail: str = "",
        *,
        failures: Iterable[str] = (),
    ) -> None:
        self.code = code
        self.detail = detail
        self.failures = tuple(failures)
        message = code if not detail else f"{code}: {detail}"
        super().__init__(message)


class AuthorizationBlocked(AuthorizationError):
    """Missing evidence, malformed input or uncertain IO; fail closed."""

    verdict = "BLOCKED"


class AuthorizationRejected(AuthorizationError):
    """Explicit policy, consistency, replay, expiry or race rejection."""

    verdict = "FAIL"


def _is_int(value: object) -> bool:
    return type(value) is int


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and HEX64_RE.fullmatch(value) is not None


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _nonempty_str(value: object, label: str, *, limit: int = 256) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise AuthorizationBlocked(f"invalid_{label}", "non-empty string required")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise AuthorizationBlocked(f"invalid_{label}", "control character")
    return value


def _identifier(value: object, label: str) -> str:
    if not isinstance(value, str) or ID_RE.fullmatch(value) is None:
        raise AuthorizationBlocked(f"invalid_{label}", "unsafe identifier")
    return value


def _clean_rel_path(raw: object, label: str = "path") -> str:
    if not isinstance(raw, str) or not raw or len(raw) > MAX_PATH_LENGTH:
        raise AuthorizationBlocked(f"invalid_{label}", "relative path required")
    if "\x00" in raw or "\\" in raw:
        raise AuthorizationRejected(f"unsafe_{label}", "forbidden character")
    if raw.startswith("/") or raw.startswith("~") or re.match(r"^[A-Za-z]:", raw):
        raise AuthorizationRejected(f"unsafe_{label}", "absolute or drive path")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise AuthorizationRejected(f"unsafe_{label}", "empty or traversal segment")
    return raw


def _clean_abs_path(raw: object, label: str) -> str:
    if isinstance(raw, os.PathLike):
        raw = os.fspath(raw)
    if not isinstance(raw, str) or not raw or len(raw) > MAX_PATH_LENGTH:
        raise AuthorizationBlocked(f"invalid_{label}", "absolute path required")
    if "\x00" in raw or "\\" in raw:
        raise AuthorizationRejected(f"unsafe_{label}", "forbidden character")
    if not raw.startswith("/"):
        raise AuthorizationRejected(f"unsafe_{label}", "path must be absolute")
    parts = raw.split("/")
    if parts[0] != "" or len(parts) < 2:
        raise AuthorizationRejected(f"unsafe_{label}", "invalid absolute path")
    segments = parts[1:]
    if any(seg in ("", ".", "..") for seg in segments):
        raise AuthorizationRejected(f"unsafe_{label}", "traversal or empty segment")
    return "/" + "/".join(segments)


def _paths_disjoint(a: str, b: str) -> bool:
    a_parts = a.strip("/").split("/")
    b_parts = b.strip("/").split("/")
    if a == b:
        return False
    if len(a_parts) <= len(b_parts) and b_parts[: len(a_parts)] == a_parts:
        return False
    if len(b_parts) <= len(a_parts) and a_parts[: len(b_parts)] == b_parts:
        return False
    return True


def _check_optional_real_dir(path_text: str, label: str) -> None:
    try:
        info = os.lstat(path_text)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise AuthorizationBlocked(
            f"{label}_io", f"cannot stat {label}: {type(exc).__name__}"
        ) from exc
    if stat.S_ISLNK(info.st_mode):
        raise AuthorizationRejected(
            f"{label}_symlink", f"{label} must not be a symlink"
        )
    if not stat.S_ISDIR(info.st_mode):
        raise AuthorizationRejected(
            f"{label}_not_directory", f"{label} must be a directory"
        )


@dataclass(frozen=True)
class ProposalFile:
    """One final-tree file: complete bytes or its declared sha256 and size."""

    path: str
    content: bytes | None = None
    sha256: str | None = None
    size: int | None = None


@dataclass(frozen=True)
class GrantFile:
    """Normalized final-tree file entry bound by a grant."""

    path: str
    sha256: str
    size: int

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "sha256": self.sha256, "size": self.size}


@dataclass(frozen=True)
class Proposal:
    """Closed proposal/change-set fields submitted for authorization."""

    case_id: str
    branch: str
    state_id: str
    generation: int
    head: str
    files: tuple[Any, ...]
    manifest_sha256: str
    deletes: tuple[str, ...]
    write_namespace_id: str
    state_dir: str
    stage_root: str
    caller: str
    request_id: str
    tool_request_id: str
    tool_request_ref: str
    expires_at: int


ChangeSet = Proposal


@dataclass(frozen=True)
class SourceReceipt:
    """Independent receiver reference that binds the exact proposal digest."""

    role: str
    receipt_id: str
    case_id: str
    tool_request_id: str
    proposal_sha256: str
    independent: bool


@dataclass(frozen=True)
class Policy:
    """Authorization limits, expiry ceiling and trusted independent roles."""

    now: int
    max_ttl_seconds: int = 300
    trusted_roles: tuple[str, ...] = ("receiver",)
    max_files: int = 4096
    max_total_bytes: int = 64 * 1024 * 1024


@dataclass(frozen=True)
class Grant:
    """Immutable one-shot authorization bound to all proposal fields."""

    authorization_id: str
    case_id: str
    branch: str
    state_id: str
    generation: int
    head: str
    files: tuple[GrantFile, ...]
    manifest_sha256: str
    deletes: tuple[str, ...]
    write_namespace_id: str
    state_dir: str
    stage_root: str
    caller: str
    request_id: str
    tool_request_id: str
    tool_request_ref: str
    expires_at: int
    source_role: str
    source_receipt_id: str
    proposal_sha256: str
    grant_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "authorization_id": self.authorization_id,
            "case_id": self.case_id,
            "branch": self.branch,
            "state_id": self.state_id,
            "generation": self.generation,
            "head": self.head,
            "files": [item.to_dict() for item in self.files],
            "manifest_sha256": self.manifest_sha256,
            "deletes": list(self.deletes),
            "write_namespace_id": self.write_namespace_id,
            "state_dir": self.state_dir,
            "stage_root": self.stage_root,
            "caller": self.caller,
            "request_id": self.request_id,
            "tool_request_id": self.tool_request_id,
            "tool_request_ref": self.tool_request_ref,
            "expires_at": self.expires_at,
            "source_role": self.source_role,
            "source_receipt_id": self.source_receipt_id,
            "proposal_sha256": self.proposal_sha256,
            "grant_digest": self.grant_digest,
        }


@dataclass(frozen=True)
class CurrentState:
    """Current state observed before a write; files is the baseline A tree."""

    state_id: str
    branch: str
    generation: int
    head: str
    write_namespace_id: str
    files: tuple[GrantFile, ...]


@dataclass(frozen=True)
class ClaimedWrite:
    """Persistent one-shot consumption receipt; never returned on failure."""

    authorization_id: str
    grant_digest: str
    case_id: str
    tool_request_id: str
    state_dir: str
    stage_root: str
    consumed_at: int
    manifest_sha256: str
    stage_tree_manifest_sha256: str
    claim_path: str
    claim_sha256: str
    one_shot: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "authorization_id": self.authorization_id,
            "grant_digest": self.grant_digest,
            "case_id": self.case_id,
            "tool_request_id": self.tool_request_id,
            "state_dir": self.state_dir,
            "stage_root": self.stage_root,
            "consumed_at": self.consumed_at,
            "manifest_sha256": self.manifest_sha256,
            "stage_tree_manifest_sha256": self.stage_tree_manifest_sha256,
            "claim_path": self.claim_path,
            "claim_sha256": self.claim_sha256,
            "one_shot": self.one_shot,
        }


@dataclass(frozen=True)
class StageTreeResult:
    """Strict stage-tree verification outcome against a grant."""

    ok: bool
    failures: tuple[str, ...]
    missing: tuple[str, ...]
    extra: tuple[str, ...]
    mismatch: tuple[str, ...]
    rejected: tuple[str, ...]
    manifest_sha256: str | None
    tree_digest_sha256: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "failures": list(self.failures),
            "missing": list(self.missing),
            "extra": list(self.extra),
            "mismatch": list(self.mismatch),
            "rejected": list(self.rejected),
            "manifest_sha256": self.manifest_sha256,
            "tree_digest_sha256": self.tree_digest_sha256,
        }


@dataclass(frozen=True)
class ConflictResult:
    """Pure E3/stale conflict result; refresh and resubmit stay forbidden."""

    conflict: bool
    conflict_kind: str | None
    failures: tuple[str, ...]
    refresh_allowed: bool = False
    resubmit_allowed: bool = False

    @property
    def ok(self) -> bool:
        return not self.conflict

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "conflict": self.conflict,
            "conflict_kind": self.conflict_kind,
            "failures": list(self.failures),
            "refresh_allowed": self.refresh_allowed,
            "resubmit_allowed": self.resubmit_allowed,
        }


# ------------------------------------------------------------------ parsing


@dataclass(frozen=True)
class _ParsedProposal:
    case_id: str
    branch: str
    state_id: str
    generation: int
    head: str
    files: tuple[GrantFile, ...]
    manifest_sha256: str
    deletes: tuple[str, ...]
    write_namespace_id: str
    state_dir: str
    stage_root: str
    caller: str
    request_id: str
    tool_request_id: str
    tool_request_ref: str
    expires_at: int


def _resolve_file_entry(item: object, label: str = "file") -> GrantFile:
    if isinstance(item, GrantFile):
        path = _clean_rel_path(item.path, "file_path")
        sha = item.sha256
        size = item.size
    elif isinstance(item, ProposalFile):
        path = _clean_rel_path(item.path, "file_path")
        if item.content is not None:
            if not isinstance(item.content, (bytes, bytearray)):
                raise AuthorizationBlocked("invalid_file_content", label)
            content = bytes(item.content)
            computed_sha = _sha256_hex(content)
            computed_size = len(content)
            if item.sha256 is not None and (
                not _is_hex64(item.sha256) or item.sha256 != computed_sha
            ):
                raise AuthorizationRejected("file_digest_mismatch", label)
            if item.size is not None and (
                not _is_int(item.size) or item.size != computed_size
            ):
                raise AuthorizationRejected("file_size_mismatch", label)
            return GrantFile(path, computed_sha, computed_size)
        sha = item.sha256
        size = item.size
    elif isinstance(item, Mapping):
        keys = set(item)
        if keys not in (
            {"path", "content"},
            {"path", "sha256", "size"},
            {"path", "content", "sha256", "size"},
        ):
            raise AuthorizationBlocked("invalid_file_fields", label)
        path = _clean_rel_path(item["path"], "file_path")
        if "content" in keys:
            content = item["content"]
            if not isinstance(content, (bytes, bytearray)):
                raise AuthorizationBlocked("invalid_file_content", label)
            content = bytes(content)
            computed_sha = _sha256_hex(content)
            computed_size = len(content)
            if "sha256" in keys and (
                not _is_hex64(item["sha256"]) or item["sha256"] != computed_sha
            ):
                raise AuthorizationRejected("file_digest_mismatch", path)
            if "size" in keys and (
                not _is_int(item["size"]) or item["size"] != computed_size
            ):
                raise AuthorizationRejected("file_size_mismatch", path)
            return GrantFile(path, computed_sha, computed_size)
        sha = item["sha256"]
        size = item["size"]
    else:
        raise AuthorizationBlocked("invalid_file_entry", label)
    if not _is_hex64(sha):
        raise AuthorizationBlocked("invalid_file_sha256", path if "path" in locals() else label)
    if not _is_int(size) or size < 0:
        raise AuthorizationBlocked("invalid_file_size", path if "path" in locals() else label)
    return GrantFile(path, sha, size)


def _parse_files(raw: object, label: str = "files") -> tuple[GrantFile, ...]:
    if not isinstance(raw, (list, tuple)):
        raise AuthorizationBlocked(f"invalid_{label}", "list of files required")
    seen: set[str] = set()
    files: list[GrantFile] = []
    for index, item in enumerate(raw):
        entry = _resolve_file_entry(item, f"{label}[{index}]")
        if entry.path in seen:
            raise AuthorizationRejected("duplicate_path", entry.path)
        seen.add(entry.path)
        files.append(entry)
    files.sort(key=lambda entry: entry.path)
    return tuple(files)


def _parse_deletes(raw: object) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        raise AuthorizationBlocked("invalid_deletes", "list of paths required")
    seen: set[str] = set()
    deletes: list[str] = []
    for item in raw:
        path = _clean_rel_path(item, "delete_path")
        if path in seen:
            raise AuthorizationRejected("duplicate_delete", path)
        seen.add(path)
        deletes.append(path)
    deletes.sort()
    return tuple(deletes)


def canonical_manifest_sha256(
    files: Iterable[object], deletes: Iterable[str]
) -> str:
    """Canonical digest over the sorted final file list plus explicit deletes."""

    normalized_files: list[dict[str, Any]] = []
    for item in files:
        entry = _resolve_file_entry(item, "manifest_file")
        normalized_files.append(
            {"path": entry.path, "sha256": entry.sha256, "size": entry.size}
        )
    normalized_files.sort(key=lambda item: item["path"])
    if len({item["path"] for item in normalized_files}) != len(normalized_files):
        raise AuthorizationRejected("duplicate_path", "manifest")
    normalized_deletes = sorted(_clean_rel_path(item, "delete_path") for item in deletes)
    if len(set(normalized_deletes)) != len(normalized_deletes):
        raise AuthorizationRejected("duplicate_delete", "manifest")
    payload = {
        "v": AUTHORIZATION_VERSION,
        "files": normalized_files,
        "deletes": normalized_deletes,
    }
    return _sha256_hex(_canonical_json_bytes(payload))


def _parse_proposal(raw: object) -> _ParsedProposal:
    if isinstance(raw, Proposal):
        data = {name: getattr(raw, name) for name in PROPOSAL_FIELDS}
    elif isinstance(raw, Mapping):
        keys = set(raw)
        expected = set(PROPOSAL_FIELDS)
        if keys != expected:
            missing = sorted(expected - keys)
            extra = sorted(str(key) for key in keys - expected)
            raise AuthorizationBlocked(
                "invalid_proposal_fields",
                f"missing={missing} extra={extra}",
            )
        data = dict(raw)
    else:
        raise AuthorizationBlocked("invalid_proposal", "Proposal required")

    case_id = _identifier(data["case_id"], "case_id")
    branch = _identifier(data["branch"], "branch")
    state_id = _identifier(data["state_id"], "state_id")
    generation = data["generation"]
    if not _is_int(generation) or generation < 0:
        raise AuthorizationBlocked("invalid_generation", "non-negative int required")
    head = data["head"]
    if not isinstance(head, str) or HEX40_64_RE.fullmatch(head) is None:
        raise AuthorizationBlocked("invalid_head", "40-64 lowercase hex required")
    files = _parse_files(data["files"])
    deletes = _parse_deletes(data["deletes"])
    manifest = data["manifest_sha256"]
    if not _is_hex64(manifest):
        raise AuthorizationBlocked("invalid_manifest_sha256", "64 lowercase hex required")
    file_paths = {item.path for item in files}
    overlap = sorted(file_paths & set(deletes))
    if overlap:
        raise AuthorizationRejected("delete_overlaps_file", ",".join(overlap))
    computed_manifest = canonical_manifest_sha256(files, deletes)
    if computed_manifest != manifest:
        raise AuthorizationRejected("manifest_mismatch", "manifest does not match files/deletes")
    write_namespace_id = _identifier(data["write_namespace_id"], "write_namespace_id")
    state_dir = _clean_abs_path(data["state_dir"], "state_dir")
    stage_root = _clean_abs_path(data["stage_root"], "stage_root")
    if not _paths_disjoint(state_dir, stage_root):
        raise AuthorizationRejected("state_stage_overlap", "state_dir and stage_root overlap")
    _check_optional_real_dir(state_dir, "state_dir")
    _check_optional_real_dir(stage_root, "stage_root")
    caller = _identifier(data["caller"], "caller")
    request_id = _identifier(data["request_id"], "request_id")
    tool_request_id = _identifier(data["tool_request_id"], "tool_request_id")
    tool_request_ref = _nonempty_str(data["tool_request_ref"], "tool_request_ref", limit=512)
    expires_at = data["expires_at"]
    if not _is_int(expires_at) or expires_at < 0:
        raise AuthorizationBlocked("invalid_expires_at", "non-negative int required")
    return _ParsedProposal(
        case_id=case_id,
        branch=branch,
        state_id=state_id,
        generation=generation,
        head=head,
        files=files,
        manifest_sha256=manifest,
        deletes=deletes,
        write_namespace_id=write_namespace_id,
        state_dir=state_dir,
        stage_root=stage_root,
        caller=caller,
        request_id=request_id,
        tool_request_id=tool_request_id,
        tool_request_ref=tool_request_ref,
        expires_at=expires_at,
    )


def _proposal_payload(parsed: _ParsedProposal) -> dict[str, Any]:
    return {
        "v": AUTHORIZATION_VERSION,
        "case_id": parsed.case_id,
        "branch": parsed.branch,
        "state_id": parsed.state_id,
        "generation": parsed.generation,
        "head": parsed.head,
        "files": [item.to_dict() for item in parsed.files],
        "manifest_sha256": parsed.manifest_sha256,
        "deletes": list(parsed.deletes),
        "write_namespace_id": parsed.write_namespace_id,
        "state_dir": parsed.state_dir,
        "stage_root": parsed.stage_root,
        "caller": parsed.caller,
        "request_id": parsed.request_id,
        "tool_request_id": parsed.tool_request_id,
        "tool_request_ref": parsed.tool_request_ref,
        "expires_at": parsed.expires_at,
    }


def canonical_proposal_digest(proposal: object) -> str:
    """Canonical digest used to bind an independent source receipt."""

    return _sha256_hex(_canonical_json_bytes(_proposal_payload(_parse_proposal(proposal))))


def _parse_source(raw: object) -> SourceReceipt:
    if raw is None:
        raise AuthorizationBlocked("missing_source", "independent receiver source required")
    if isinstance(raw, SourceReceipt):
        data = {name: getattr(raw, name) for name in SOURCE_FIELDS}
    elif isinstance(raw, Mapping):
        keys = set(raw)
        if keys != set(SOURCE_FIELDS):
            raise AuthorizationBlocked(
                "invalid_source_fields",
                f"expected exact fields, got {sorted(str(k) for k in keys)}",
            )
        data = dict(raw)
    else:
        raise AuthorizationBlocked("invalid_source", "SourceReceipt required")
    role = _identifier(data["role"], "source_role")
    receipt_id = _identifier(data["receipt_id"], "source_receipt_id")
    case_id = _identifier(data["case_id"], "source_case_id")
    tool_request_id = _identifier(data["tool_request_id"], "source_tool_request_id")
    proposal_sha256 = data["proposal_sha256"]
    if not _is_hex64(proposal_sha256):
        raise AuthorizationBlocked("invalid_source_digest", "64 lowercase hex required")
    independent = data["independent"]
    if not isinstance(independent, bool):
        raise AuthorizationBlocked("invalid_source_independent", "boolean required")
    if independent is not True:
        raise AuthorizationRejected("source_not_independent", "receiver must be independent")
    return SourceReceipt(
        role=role,
        receipt_id=receipt_id,
        case_id=case_id,
        tool_request_id=tool_request_id,
        proposal_sha256=proposal_sha256,
        independent=independent,
    )


def _parse_policy(raw: object) -> Policy:
    if isinstance(raw, Policy):
        policy = raw
    elif isinstance(raw, Mapping):
        unknown = set(raw) - set(POLICY_FIELDS)
        if unknown:
            raise AuthorizationBlocked(
                "invalid_policy_fields",
                f"unknown fields: {sorted(str(k) for k in unknown)}",
            )
        if "now" not in raw:
            raise AuthorizationBlocked("invalid_policy", "now is required")
        trusted_roles = raw.get("trusted_roles", ("receiver",))
        if not isinstance(trusted_roles, (list, tuple)):
            raise AuthorizationBlocked("invalid_policy", "trusted_roles must be a list")
        try:
            policy = Policy(
                now=raw["now"],
                max_ttl_seconds=raw.get("max_ttl_seconds", 300),
                trusted_roles=tuple(trusted_roles),
                max_files=raw.get("max_files", 4096),
                max_total_bytes=raw.get("max_total_bytes", 64 * 1024 * 1024),
            )
        except TypeError as exc:
            raise AuthorizationBlocked("invalid_policy", str(exc)) from exc
    else:
        raise AuthorizationBlocked("invalid_policy", "Policy required")
    if not _is_int(policy.now) or policy.now < 0:
        raise AuthorizationBlocked("invalid_policy_now", "non-negative int required")
    if not _is_int(policy.max_ttl_seconds) or policy.max_ttl_seconds <= 0:
        raise AuthorizationBlocked("invalid_policy_ttl", "positive int required")
    if (
        not isinstance(policy.trusted_roles, (tuple, list))
        or not policy.trusted_roles
        or any(not isinstance(role, str) or not role.strip() for role in policy.trusted_roles)
    ):
        raise AuthorizationBlocked("invalid_policy_roles", "trusted roles required")
    if not _is_int(policy.max_files) or policy.max_files <= 0:
        raise AuthorizationBlocked("invalid_policy_max_files", "positive int required")
    if not _is_int(policy.max_total_bytes) or policy.max_total_bytes < 0:
        raise AuthorizationBlocked("invalid_policy_max_bytes", "non-negative int required")
    return policy


def _parse_current_files(raw: object) -> tuple[GrantFile, ...]:
    if isinstance(raw, Mapping) and not (
        set(raw) == {"path", "sha256", "size"}
    ):
        entries: list[object] = []
        for path, meta in raw.items():
            if not isinstance(meta, Mapping):
                raise AuthorizationBlocked("invalid_current_files", "file metadata required")
            entries.append(
                {"path": path, "sha256": meta.get("sha256"), "size": meta.get("size")}
            )
        return _parse_files(entries, "current_files")
    return _parse_files(raw, "current_files")


def _parse_current(raw: object) -> CurrentState:
    if isinstance(raw, CurrentState):
        data = {name: getattr(raw, name) for name in CURRENT_FIELDS}
    elif isinstance(raw, Mapping):
        keys = set(raw)
        expected = set(CURRENT_FIELDS)
        if keys != expected:
            missing = sorted(expected - keys)
            extra = sorted(str(k) for k in keys - expected)
            raise AuthorizationBlocked(
                "invalid_current_fields", f"missing={missing} extra={extra}"
            )
        data = dict(raw)
    else:
        raise AuthorizationBlocked("invalid_current", "CurrentState required")
    state_id = _identifier(data["state_id"], "current_state_id")
    branch = _identifier(data["branch"], "current_branch")
    generation = data["generation"]
    if not _is_int(generation) or generation < 0:
        raise AuthorizationBlocked("invalid_current_generation", "non-negative int required")
    head = data["head"]
    if not isinstance(head, str) or HEX40_64_RE.fullmatch(head) is None:
        raise AuthorizationBlocked("invalid_current_head", "40-64 lowercase hex required")
    write_namespace_id = _identifier(
        data["write_namespace_id"], "current_write_namespace_id"
    )
    files = _parse_current_files(data["files"])
    return CurrentState(
        state_id=state_id,
        branch=branch,
        generation=generation,
        head=head,
        write_namespace_id=write_namespace_id,
        files=files,
    )


# ------------------------------------------------------------------ grant helpers


def _grant_core_payload(grant: Grant) -> dict[str, Any]:
    return {
        "v": AUTHORIZATION_VERSION,
        "case_id": grant.case_id,
        "branch": grant.branch,
        "state_id": grant.state_id,
        "generation": grant.generation,
        "head": grant.head,
        "files": [item.to_dict() for item in grant.files],
        "manifest_sha256": grant.manifest_sha256,
        "deletes": list(grant.deletes),
        "write_namespace_id": grant.write_namespace_id,
        "state_dir": grant.state_dir,
        "stage_root": grant.stage_root,
        "caller": grant.caller,
        "request_id": grant.request_id,
        "tool_request_id": grant.tool_request_id,
        "tool_request_ref": grant.tool_request_ref,
        "expires_at": grant.expires_at,
        "source_role": grant.source_role,
        "source_receipt_id": grant.source_receipt_id,
        "proposal_sha256": grant.proposal_sha256,
    }


def _expected_authorization_id(grant: Grant) -> str:
    return "g-" + _sha256_hex(_canonical_json_bytes(_grant_core_payload(grant)))[:32]


def canonical_grant_digest(grant: Grant) -> str:
    """SHA-256 over the canonical grant fields, excluding grant_digest itself."""

    if not isinstance(grant, Grant):
        raise AuthorizationBlocked("invalid_grant", "Grant required")
    payload = _grant_core_payload(grant)
    payload["authorization_id"] = grant.authorization_id
    return _sha256_hex(_canonical_json_bytes(payload))


def _validate_grant(grant: object) -> Grant:
    if not isinstance(grant, Grant):
        raise AuthorizationBlocked("invalid_grant", "Grant required")
    if not isinstance(grant.authorization_id, str) or GRANT_ID_RE.fullmatch(
        grant.authorization_id
    ) is None:
        raise AuthorizationRejected("invalid_authorization_id", "malformed grant id")
    if not isinstance(grant.files, tuple) or any(
        not isinstance(item, GrantFile) for item in grant.files
    ):
        raise AuthorizationRejected("tampered_grant", "files must be GrantFile tuples")
    normalized_files = _parse_files(list(grant.files))
    if normalized_files != grant.files:
        raise AuthorizationRejected("tampered_grant", "files not canonical")
    if not isinstance(grant.deletes, tuple) or any(
        not isinstance(item, str) for item in grant.deletes
    ):
        raise AuthorizationRejected("tampered_grant", "deletes must be strings")
    deletes = _parse_deletes(list(grant.deletes))
    if deletes != grant.deletes:
        raise AuthorizationRejected("tampered_grant", "deletes not canonical")
    if set(grant.deletes) & {item.path for item in grant.files}:
        raise AuthorizationRejected("tampered_grant", "delete overlaps file")
    try:
        _identifier(grant.case_id, "case_id")
        _identifier(grant.branch, "branch")
        _identifier(grant.state_id, "state_id")
        _identifier(grant.write_namespace_id, "write_namespace_id")
        _identifier(grant.caller, "caller")
        _identifier(grant.request_id, "request_id")
        _identifier(grant.tool_request_id, "tool_request_id")
        _identifier(grant.source_role, "source_role")
        _identifier(grant.source_receipt_id, "source_receipt_id")
        _nonempty_str(grant.tool_request_ref, "tool_request_ref", limit=512)
        if not _is_int(grant.generation) or grant.generation < 0:
            raise AuthorizationBlocked("invalid_generation", "grant")
        if not isinstance(grant.head, str) or HEX40_64_RE.fullmatch(grant.head) is None:
            raise AuthorizationBlocked("invalid_head", "grant")
        if not _is_hex64(grant.manifest_sha256):
            raise AuthorizationBlocked("invalid_manifest_sha256", "grant")
        if not _is_hex64(grant.proposal_sha256):
            raise AuthorizationBlocked("invalid_proposal_sha256", "grant")
        if not _is_int(grant.expires_at) or grant.expires_at < 0:
            raise AuthorizationBlocked("invalid_expires_at", "grant")
        state_dir = _clean_abs_path(grant.state_dir, "state_dir")
        stage_root = _clean_abs_path(grant.stage_root, "stage_root")
    except AuthorizationError as exc:
        raise AuthorizationRejected("tampered_grant", exc.code) from exc
    if state_dir != grant.state_dir or stage_root != grant.stage_root:
        raise AuthorizationRejected("tampered_grant", "paths not normalized")
    if not _paths_disjoint(state_dir, stage_root):
        raise AuthorizationRejected("tampered_grant", "state/stage overlap")
    if canonical_manifest_sha256(grant.files, grant.deletes) != grant.manifest_sha256:
        raise AuthorizationRejected("tampered_grant", "manifest mismatch")
    if not _is_hex64(grant.grant_digest):
        raise AuthorizationRejected("tampered_grant", "invalid grant digest")
    if _expected_authorization_id(grant) != grant.authorization_id:
        raise AuthorizationRejected("tampered_grant", "authorization id mismatch")
    if canonical_grant_digest(grant) != grant.grant_digest:
        raise AuthorizationRejected("tampered_grant", "canonical digest mismatch")
    return grant


# ------------------------------------------------------------------ issue


def issue(proposal: object, source: object, policy: object) -> Grant:
    """Validate a proposal against an independent source receipt and issue a Grant.

    Only the separate ``source`` receipt is trusted; model self-reported
    approval flags are not part of the closed proposal fields and are refused.
    """

    parsed = _parse_proposal(proposal)
    rules = _parse_policy(policy)
    proposal_sha256 = _sha256_hex(_canonical_json_bytes(_proposal_payload(parsed)))
    if len(parsed.files) > rules.max_files:
        raise AuthorizationRejected("too_many_files", f"limit={rules.max_files}")
    total_bytes = sum(item.size for item in parsed.files)
    if total_bytes > rules.max_total_bytes:
        raise AuthorizationRejected("total_bytes_exceeds_policy", f"limit={rules.max_total_bytes}")
    if parsed.expires_at <= rules.now:
        raise AuthorizationRejected("authorization_expired", "expires_at must be in future")
    if parsed.expires_at - rules.now > rules.max_ttl_seconds:
        raise AuthorizationRejected("expires_at_exceeds_policy", "ttl exceeds policy ceiling")

    receipt = _parse_source(source)
    if receipt.role not in rules.trusted_roles:
        raise AuthorizationRejected("untrusted_source", f"role={receipt.role!r}")
    if receipt.case_id != parsed.case_id:
        raise AuthorizationRejected("source_case_mismatch", "source case differs")
    if receipt.tool_request_id != parsed.tool_request_id:
        raise AuthorizationRejected("source_tool_request_mismatch", "source tool request differs")
    if receipt.proposal_sha256 != proposal_sha256:
        raise AuthorizationRejected("source_proposal_digest_mismatch", "source binds other proposal")

    core = {
        "v": AUTHORIZATION_VERSION,
        "case_id": parsed.case_id,
        "branch": parsed.branch,
        "state_id": parsed.state_id,
        "generation": parsed.generation,
        "head": parsed.head,
        "files": [item.to_dict() for item in parsed.files],
        "manifest_sha256": parsed.manifest_sha256,
        "deletes": list(parsed.deletes),
        "write_namespace_id": parsed.write_namespace_id,
        "state_dir": parsed.state_dir,
        "stage_root": parsed.stage_root,
        "caller": parsed.caller,
        "request_id": parsed.request_id,
        "tool_request_id": parsed.tool_request_id,
        "tool_request_ref": parsed.tool_request_ref,
        "expires_at": parsed.expires_at,
        "source_role": receipt.role,
        "source_receipt_id": receipt.receipt_id,
        "proposal_sha256": proposal_sha256,
    }
    authorization_id = "g-" + _sha256_hex(_canonical_json_bytes(core))[:32]
    grant = Grant(
        authorization_id=authorization_id,
        case_id=parsed.case_id,
        branch=parsed.branch,
        state_id=parsed.state_id,
        generation=parsed.generation,
        head=parsed.head,
        files=parsed.files,
        manifest_sha256=parsed.manifest_sha256,
        deletes=parsed.deletes,
        write_namespace_id=parsed.write_namespace_id,
        state_dir=parsed.state_dir,
        stage_root=parsed.stage_root,
        caller=parsed.caller,
        request_id=parsed.request_id,
        tool_request_id=parsed.tool_request_id,
        tool_request_ref=parsed.tool_request_ref,
        expires_at=parsed.expires_at,
        source_role=receipt.role,
        source_receipt_id=receipt.receipt_id,
        proposal_sha256=proposal_sha256,
        grant_digest="",
    )
    if _expected_authorization_id(grant) != authorization_id:
        raise AuthorizationBlocked("authorization_id_mismatch", "derived id changed")
    grant = Grant(
        **{**grant.to_dict(), "files": grant.files, "deletes": grant.deletes, "grant_digest": canonical_grant_digest(grant)}
    )
    return _validate_grant(grant)


# ------------------------------------------------------------------ stage tree


def _stage_failure(
    failures: list[str],
    missing: list[str] | None = None,
    extra: list[str] | None = None,
    mismatch: list[str] | None = None,
    rejected: list[str] | None = None,
    manifest: str | None = None,
    tree_digest: str | None = None,
) -> StageTreeResult:
    def _dedupe_sorted(items: list[str] | None) -> tuple[str, ...]:
        return tuple(sorted(dict.fromkeys(items or [])))

    return StageTreeResult(
        ok=False,
        failures=_dedupe_sorted(failures),
        missing=_dedupe_sorted(missing),
        extra=_dedupe_sorted(extra),
        mismatch=_dedupe_sorted(mismatch),
        rejected=_dedupe_sorted(rejected),
        manifest_sha256=manifest,
        tree_digest_sha256=tree_digest,
    )


def verify_stage_tree(grant: object, stage_root: object) -> StageTreeResult:
    """Strictly verify that the stage tree equals the granted final tree.

    Rejects root/entry symlinks, special files, hardlinks, unsafe names, extra
    or missing files/directories, type changes, size or sha256 mismatches,
    present deleted paths and manifest mismatches. Pure read-only walk.
    """

    try:
        validated = _validate_grant(grant)
    except AuthorizationError as exc:
        return _stage_failure([f"invalid_grant:{exc.code}"])
    try:
        root_text = _clean_abs_path(stage_root, "stage_root")
    except AuthorizationError as exc:
        return _stage_failure([f"invalid_stage_root:{exc.code}"])
    if root_text != validated.stage_root:
        return _stage_failure(["stage_root_mismatch"])

    expected = {item.path: item for item in validated.files}
    try:
        root_info = os.lstat(root_text)
    except FileNotFoundError:
        return _stage_failure(
            ["stage_root:missing"],
            missing=sorted(expected),
            rejected=["<root>:missing"],
        )
    except OSError as exc:
        return _stage_failure([f"walk_io:{type(exc).__name__}"])
    if stat.S_ISLNK(root_info.st_mode):
        return _stage_failure(
            ["stage_root:symlink"],
            missing=sorted(expected),
            rejected=["<root>:symlink"],
        )
    if not stat.S_ISDIR(root_info.st_mode):
        return _stage_failure(
            ["stage_root:not_directory"],
            missing=sorted(expected),
            rejected=["<root>:not_directory"],
        )

    actual: dict[str, tuple[str, int]] = {}
    rejected: list[str] = []
    seen_dirs: set[str] = set()
    stack: list[tuple[Path, str]] = [(Path(root_text), "")]
    try:
        while stack:
            directory, prefix = stack.pop()
            with os.scandir(directory) as entries:
                items = list(entries)
            for entry in items:
                rel = f"{prefix}{entry.name}"
                if _clean_rel_path(rel, "stage_path") != rel:
                    rejected.append(f"{rel}:unsafe_name")
                    continue
                info = entry.stat(follow_symlinks=False)
                mode = info.st_mode
                if stat.S_ISLNK(mode):
                    rejected.append(f"{rel}:symlink")
                elif stat.S_ISDIR(mode):
                    seen_dirs.add(rel)
                    stack.append((Path(entry.path), rel + "/"))
                elif stat.S_ISREG(mode):
                    if info.st_nlink != 1:
                        rejected.append(f"{rel}:hardlink")
                        continue
                    digest = hashlib.sha256()
                    size = 0
                    with open(entry.path, "rb") as handle:
                        while True:
                            chunk = handle.read(65536)
                            if not chunk:
                                break
                            size += len(chunk)
                            digest.update(chunk)
                    actual[rel] = (digest.hexdigest(), size)
                else:
                    rejected.append(f"{rel}:special_file")
    except AuthorizationRejected:
        rejected.append("<walk>:unsafe_name")
    except OSError as exc:
        return _stage_failure([f"walk_io:{type(exc).__name__}"])

    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    mismatch: list[str] = []
    failures: list[str] = []

    for item in rejected:
        rel, _, kind = item.partition(":")
        if rel.startswith("<"):
            failures.append(item)
            continue
        if rel in expected and rel not in missing:
            missing.append(rel)
        if rel in expected:
            mismatch.append(f"{rel}:{kind or 'rejected'}")
        elif not any(existing.startswith(rel + ":") for existing in extra):
            extra.append(item)
        failures.append(f"rejected:{item}")

    allowed_dirs: set[str] = set()
    for path in expected:
        parts = path.split("/")
        for index in range(1, len(parts)):
            allowed_dirs.add("/".join(parts[:index]))
    for directory in sorted(seen_dirs - allowed_dirs):
        extra.append(f"{directory}/")
    for deleted in validated.deletes:
        if deleted in actual or deleted in seen_dirs:
            failures.append(f"deleted_path_present:{deleted}")
            if deleted not in extra:
                extra.append(deleted)

    for rel in sorted(set(expected) & set(actual)):
        exp = expected[rel]
        act_sha, act_size = actual[rel]
        if act_size != exp.size:
            mismatch.append(f"{rel}:size")
            failures.append(f"size_mismatch:{rel}")
        if act_sha != exp.sha256:
            mismatch.append(f"{rel}:sha256")
            failures.append(f"sha256_mismatch:{rel}")
    for rel in missing:
        failures.append(f"missing:{rel}")
    for rel in extra:
        failures.append(f"extra:{rel}")

    actual_files = tuple(
        GrantFile(path, actual[path][0], actual[path][1]) for path in sorted(actual)
    )
    try:
        actual_manifest = canonical_manifest_sha256(actual_files, validated.deletes)
    except AuthorizationError as exc:
        return _stage_failure(
            [f"manifest_error:{exc.code}"],
            manifest=None,
        )
    if actual_manifest != validated.manifest_sha256:
        failures.append("manifest_mismatch")
    tree_digest = _sha256_hex(
        _canonical_json_bytes(
            {
                "files": [item.to_dict() for item in actual_files],
                "dirs": sorted(seen_dirs),
            }
        )
    )
    missing = sorted(dict.fromkeys(missing))
    extra = sorted(dict.fromkeys(extra))
    mismatch = sorted(dict.fromkeys(mismatch))
    rejected = sorted(dict.fromkeys(rejected))
    failures = sorted(dict.fromkeys(failures))
    ok = not (failures or missing or extra or mismatch or rejected)
    if not ok and not failures:
        failures = ["stage_tree_invalid"]
    return StageTreeResult(
        ok=ok,
        failures=tuple(failures),
        missing=tuple(missing),
        extra=tuple(extra),
        mismatch=tuple(mismatch),
        rejected=tuple(rejected),
        manifest_sha256=actual_manifest,
        tree_digest_sha256=tree_digest,
    )


# ------------------------------------------------------------------ consume


def _extract_now(policy_or_clock: object) -> int:
    value: object = policy_or_clock
    if isinstance(value, Policy):
        value = value.now
    elif isinstance(value, Mapping):
        if "now" not in value:
            raise AuthorizationBlocked("invalid_clock", "now required")
        value = value["now"]
    elif not _is_int(value):
        attr = getattr(value, "now", None)
        if callable(attr):
            try:
                value = attr()
            except Exception as exc:  # injected clock failure is fail-closed
                raise AuthorizationBlocked("clock_failed", type(exc).__name__) from exc
        elif attr is not None:
            value = attr
        elif callable(value):
            try:
                value = value()
            except Exception as exc:
                raise AuthorizationBlocked("clock_failed", type(exc).__name__) from exc
        else:
            value = None
    if not _is_int(value) or value < 0:
        raise AuthorizationBlocked("invalid_clock", "non-negative int now required")
    return value


def _conflict_from_parsed(current: CurrentState, grant: Grant) -> ConflictResult:
    failures: list[str] = []
    if current.state_id != grant.state_id:
        failures.append("state_mismatch")
    if current.branch != grant.branch:
        failures.append("branch_mismatch")
    if current.generation != grant.generation:
        failures.append("stale_generation")
    if current.head != grant.head:
        failures.append("stale_head")
    if current.write_namespace_id != grant.write_namespace_id:
        failures.append("write_namespace_mismatch")
    if not failures:
        return ConflictResult(False, None, ())
    kind = None
    for candidate in (
        "stale_generation",
        "stale_head",
        "state_mismatch",
        "branch_mismatch",
        "write_namespace_mismatch",
    ):
        if candidate in failures:
            kind = candidate
            break
    return ConflictResult(True, kind, tuple(failures))


def check_stale_conflict(current: object, grant: object) -> ConflictResult:
    """Pure E3 check: changed current generation/head is stale, never refreshed."""

    validated = _validate_grant(grant)
    parsed_current = _parse_current(current)
    return _conflict_from_parsed(parsed_current, validated)


def authorization_paths(grant: Grant) -> tuple[Path, Path]:
    """Return (lock_path, claim_path) under state_dir/authorization."""

    if not isinstance(grant, Grant):
        raise AuthorizationBlocked("invalid_grant", "Grant required")
    if not isinstance(grant.authorization_id, str) or GRANT_ID_RE.fullmatch(
        grant.authorization_id
    ) is None:
        raise AuthorizationRejected("invalid_authorization_id", "malformed grant id")
    try:
        state_dir = _clean_abs_path(grant.state_dir, "state_dir")
    except AuthorizationError as exc:
        raise AuthorizationRejected("invalid_state_dir", exc.code) from exc
    auth_dir = Path(state_dir) / "authorization"
    return (
        auth_dir / f"{grant.authorization_id}.lock",
        auth_dir / f"{grant.authorization_id}.claim.json",
    )


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        raise AuthorizationBlocked("dir_fsync_io", type(exc).__name__) from exc
    try:
        os.fsync(fd)
    except OSError as exc:
        raise AuthorizationBlocked("dir_fsync_io", type(exc).__name__) from exc
    finally:
        os.close(fd)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


def _ensure_auth_dir(state_dir: Path) -> Path:
    try:
        try:
            info = os.lstat(state_dir)
        except FileNotFoundError:
            state_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
            info = os.lstat(state_dir)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise AuthorizationBlocked("invalid_state_dir", "state_dir must be a real directory")
        auth_dir = state_dir / "authorization"
        try:
            auth_info = os.lstat(auth_dir)
        except FileNotFoundError:
            auth_dir.mkdir(mode=0o700, exist_ok=False)
            auth_info = os.lstat(auth_dir)
        if stat.S_ISLNK(auth_info.st_mode) or not stat.S_ISDIR(auth_info.st_mode):
            raise AuthorizationBlocked("invalid_auth_dir", "authorization dir must not be a symlink")
    except AuthorizationError:
        raise
    except OSError as exc:
        raise AuthorizationBlocked("state_dir_io", type(exc).__name__) from exc
    return auth_dir


def _claim_record(grant: Grant, now: int, stage_manifest: str) -> dict[str, Any]:
    return {
        "v": CLAIM_SCHEMA_VERSION,
        "authorization_id": grant.authorization_id,
        "grant_digest": grant.grant_digest,
        "case_id": grant.case_id,
        "state_id": grant.state_id,
        "branch": grant.branch,
        "generation": grant.generation,
        "head": grant.head,
        "write_namespace_id": grant.write_namespace_id,
        "stage_root": grant.stage_root,
        "caller": grant.caller,
        "request_id": grant.request_id,
        "tool_request_id": grant.tool_request_id,
        "manifest_sha256": grant.manifest_sha256,
        "stage_tree_manifest_sha256": stage_manifest,
        "consumed_at": now,
        "one_shot": True,
    }


def _read_existing_claim(claim_path: Path, grant: Grant) -> None:
    try:
        info = os.lstat(claim_path)
    except FileNotFoundError:
        raise AuthorizationBlocked(
            "occupancy_lock_leftover", "exclusive lock exists without claim record"
        ) from None
    except OSError as exc:
        raise AuthorizationBlocked("claim_io", type(exc).__name__) from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise AuthorizationBlocked("claim_corrupt", "claim is not a regular file")
    try:
        raw = claim_path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuthorizationBlocked("claim_corrupt", type(exc).__name__) from exc
    if not isinstance(data, dict) or set(data) != CLAIM_FIELDS:
        raise AuthorizationBlocked("claim_corrupt", "claim fields invalid")
    if (
        data.get("v") != CLAIM_SCHEMA_VERSION
        or data.get("one_shot") is not True
        or not _is_int(data.get("consumed_at"))
        or data.get("authorization_id") != grant.authorization_id
        or data.get("grant_digest") != grant.grant_digest
        or data.get("state_id") != grant.state_id
        or data.get("branch") != grant.branch
        or data.get("generation") != grant.generation
        or data.get("head") != grant.head
        or data.get("write_namespace_id") != grant.write_namespace_id
        or data.get("stage_root") != grant.stage_root
        or data.get("manifest_sha256") != grant.manifest_sha256
        or data.get("stage_tree_manifest_sha256") != grant.manifest_sha256
    ):
        raise AuthorizationBlocked("claim_corrupt", "claim binding invalid")
    raise AuthorizationRejected("authorization_already_consumed", "one-shot grant consumed")


def _persist_consumption(
    grant: Grant, now: int, stage_manifest: str
) -> tuple[Path, str, int]:
    state_dir = Path(grant.state_dir)
    try:
        auth_dir = _ensure_auth_dir(state_dir)
    except AuthorizationError:
        raise
    lock_path, claim_path = authorization_paths(grant)
    try:
        os.lstat(claim_path)
        claim_exists = True
    except FileNotFoundError:
        claim_exists = False
    except OSError as exc:
        raise AuthorizationBlocked("claim_io", type(exc).__name__) from exc
    if claim_exists:
        _read_existing_claim(claim_path, grant)

    try:
        lock_fd = os.open(
            lock_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
    except FileExistsError as exc:
        _read_existing_claim(claim_path, grant)
        raise AuthorizationBlocked("occupancy_lock_leftover", "lock exists") from exc
    except OSError as exc:
        raise AuthorizationBlocked("lock_io", type(exc).__name__) from exc

    lock_payload = _canonical_json_bytes(
        {
            "v": 1,
            "authorization_id": grant.authorization_id,
            "grant_digest": grant.grant_digest,
            "created_at": now,
        }
    ) + b"\n"
    try:
        try:
            _write_all(lock_fd, lock_payload)
            os.fsync(lock_fd)
        finally:
            os.close(lock_fd)
    except OSError as exc:
        # Lock remains in place: crash/IO failure stays occupied.
        raise AuthorizationBlocked("lock_io", type(exc).__name__) from exc

    record = _claim_record(grant, now, stage_manifest)
    claim_bytes = _canonical_json_bytes(record) + b"\n"
    tmp = auth_dir / (
        f".{grant.authorization_id}.{os.getpid()}.{os.urandom(8).hex()}.tmp"
    )
    try:
        tmp_fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
    except OSError as exc:
        raise AuthorizationBlocked("claim_io", type(exc).__name__) from exc
    try:
        try:
            _write_all(tmp_fd, claim_bytes)
            os.fsync(tmp_fd)
        finally:
            os.close(tmp_fd)
        try:
            os.link(tmp, claim_path)
        except FileExistsError as exc:
            # Never overwrite an existing claim; lock stays occupied.
            _read_existing_claim(claim_path, grant)
            raise AuthorizationBlocked("claim_exists", "claim appeared concurrently") from exc
        except OSError as exc:
            raise AuthorizationBlocked("claim_io", type(exc).__name__) from exc
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        _fsync_dir(auth_dir)
    except AuthorizationError:
        raise
    except OSError as exc:
        raise AuthorizationBlocked("claim_io", type(exc).__name__) from exc
    return claim_path, _sha256_hex(claim_bytes), len(claim_bytes)


def consume(
    grant: object,
    current: object,
    stage_root: object,
    policy_or_clock: object,
) -> ClaimedWrite:
    """Revalidate a grant and persist its one-shot consumption before returning."""

    validated = _validate_grant(grant)
    now = _extract_now(policy_or_clock)
    if now >= validated.expires_at:
        raise AuthorizationRejected("authorization_expired", "grant expired")
    parsed_current = _parse_current(current)
    conflict = _conflict_from_parsed(parsed_current, validated)
    if conflict.conflict:
        raise AuthorizationRejected(
            conflict.conflict_kind or "current_mismatch",
            f"current state conflicts: {list(conflict.failures)}",
            failures=conflict.failures,
        )
    try:
        stage_text = _clean_abs_path(stage_root, "stage_root")
    except AuthorizationError as exc:
        raise AuthorizationRejected("invalid_stage_root", exc.code) from exc
    if stage_text != validated.stage_root:
        raise AuthorizationRejected("stage_root_mismatch", "stage root does not match grant")

    baseline_paths = {item.path for item in parsed_current.files}
    final_paths = {item.path for item in validated.files}
    removed = baseline_paths - final_paths
    granted_deletes = set(validated.deletes)
    implicit = sorted(removed - granted_deletes)
    if implicit:
        raise AuthorizationRejected("implicit_delete", ",".join(implicit))
    over_deleted = sorted(granted_deletes - removed)
    if over_deleted:
        raise AuthorizationRejected("delete_not_in_baseline", ",".join(over_deleted))

    tree = verify_stage_tree(validated, stage_text)
    if not tree.ok:
        io_failures = tuple(
            failure
            for failure in tree.failures
            if failure.startswith(("walk_io", "root_io", "stage_root_io"))
        )
        if io_failures:
            raise AuthorizationBlocked("stage_tree_io", ",".join(io_failures))
        raise AuthorizationRejected(
            "stage_tree_invalid", ",".join(tree.failures), failures=tree.failures
        )
    if tree.manifest_sha256 != validated.manifest_sha256:
        raise AuthorizationRejected("manifest_mismatch", "stage manifest differs from grant")

    claim_path, claim_sha, _ = _persist_consumption(
        validated, now, tree.manifest_sha256 or validated.manifest_sha256
    )
    return ClaimedWrite(
        authorization_id=validated.authorization_id,
        grant_digest=validated.grant_digest,
        case_id=validated.case_id,
        tool_request_id=validated.tool_request_id,
        state_dir=validated.state_dir,
        stage_root=validated.stage_root,
        consumed_at=now,
        manifest_sha256=validated.manifest_sha256,
        stage_tree_manifest_sha256=tree.manifest_sha256 or validated.manifest_sha256,
        claim_path=str(claim_path),
        claim_sha256=claim_sha,
    )


# ------------------------------------------------------------------ E2 / denial


def evaluate_e2_rejection(
    proposal: object,
    source: object | None,
    policy: object,
    *,
    decision: str = "denied",
    reason: str = "authorizer_denied",
) -> dict[str, Any]:
    """Record an explicit E2 authorization denial; never writes or issues.

    ``source`` is accepted for symmetry with the proposal path but no grant is
    produced and no filesystem state is touched, so E2 denial yields zero CLI
    writes and zero retries.
    """

    if not isinstance(decision, str) or decision not in DENIAL_DECISIONS:
        raise AuthorizationRejected("invalid_denial_decision", f"decision={decision!r}")
    if not isinstance(reason, str) or not reason.strip():
        raise AuthorizationBlocked("missing_denial_reason", "reason required")
    parsed = _parse_proposal(proposal)
    rules = _parse_policy(policy)
    proposal_sha256 = _sha256_hex(_canonical_json_bytes(_proposal_payload(parsed)))
    # Source is optional for an explicit denial path, but if supplied it must
    # still have valid shape; denial never turns an untrusted source into a grant.
    if source is not None:
        _parse_source(source)
    return {
        "verdict": "PASS",
        "authorization_decision": "denied",
        "authorization_issued": False,
        "grant": None,
        "case_id": parsed.case_id,
        "tool_request_id": parsed.tool_request_id,
        "proposal_sha256": proposal_sha256,
        "checked_at": rules.now,
        "reason": reason,
        "cli_write_count": 0,
        "write_count": 0,
        "retry_count": 0,
        "native_tool_error": "authorization_denied",
        "refresh_allowed": False,
        "resubmit_allowed": False,
    }


__all__ = [
    "AUTHORIZATION_VERSION",
    "AuthorizationError",
    "AuthorizationBlocked",
    "AuthorizationRejected",
    "Proposal",
    "ChangeSet",
    "ProposalFile",
    "GrantFile",
    "Grant",
    "SourceReceipt",
    "Policy",
    "CurrentState",
    "ClaimedWrite",
    "StageTreeResult",
    "ConflictResult",
    "issue",
    "consume",
    "canonical_grant_digest",
    "canonical_proposal_digest",
    "canonical_manifest_sha256",
    "verify_stage_tree",
    "evaluate_e2_rejection",
    "check_stale_conflict",
    "authorization_paths",
]
