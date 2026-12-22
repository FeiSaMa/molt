"""S8 offline evidence collector and seal verifier (C1-IA/1 v2 skeleton).

Collector owns a brand-new evidence directory exclusively: symlinks and
overwrites are refused, raw bytes are written and fsync'ed before any index
is published, and all files stay 0600 inside 0700 directories. Nothing here
runs a harness, a model, the kernel or a network call; seals are local
digests and do not prove execution authenticity.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .gate import HARNESSES, REQUIRED_BEHAVIORS, ROW_VERDICTS

SCHEMA_ID = "C1-IA/1"
SCHEMA_VERSION = 2
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 3}

ROLES = (
    "harness",
    "caller",
    "gate",
    "kernel",
    "observer",
    "authorizer",
    "competitor",
    "receiver",
)
EVENT_KINDS = (
    "start",
    "tool_call",
    "response",
    "submit",
    "fault",
    "exit",
    "cleanup",
    "skip",
    "violation",
    "authorization",
    "deny",
    "receipt",
    "read",
    "error",
    "recovery",
    "competitor_commit",
    "resubmit",
    "retry",
    "redispatch",
    "timeout",
)
OPERATION_STATUSES = ("completed", "stopped", "unknown", "skipped")
STEP_RE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
CASE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
VARIANT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")
PART_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
IDS_KEYS = frozenset(
    (
        "case_id",
        "candidate_id",
        "synthetic",
        "violation",
        "attributed_to",
        "authentic",
        "forged_receipt",
        "redispatch_count",
        "budget_exceeded",
        "cleanup_complete",
        "harness",
        "tool",
        "intent",
        "authorization",
        "kernel_request",
        "receiver",
        "competitor",
    )
)
EVENT_KEYS = frozenset(
    (
        "schema",
        "schema_version",
        "seq",
        "case_id",
        "monotonic_ns",
        "step",
        "role",
        "kind",
        "behavior",
        "ids",
        "params_ref",
        "argv",
        "cwd",
        "env_allowlist",
        "exit_code",
        "signal",
        "fault",
        "raw_refs",
    )
)
MANIFEST_KEYS = frozenset(
    (
        "schema",
        "schema_version",
        "package_id",
        "profile",
        "synthetic",
        "candidate_id",
        "candidate_commit",
        "dirty",
        "source_files",
        "toolchain",
        "executables",
        "policy_sha256",
        "budget",
        "cases",
        "challenge_commitment",
        "workspace_provenance",
        "cleanup",
        "limits",
    )
)
SEAL_KEYS = frozenset(
    (
        "schema",
        "schema_version",
        "package_id",
        "manifest_sha256",
        "events_sha256",
        "results_sha256",
        "challenge_commitment",
        "anchor_digest",
    )
)


class EvidenceError(ValueError):
    """Refused collector write or malformed seal input."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )


def _hex(value: object) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def _raw_parts(rel: str) -> list[str]:
    if not isinstance(rel, str) or "\\" in rel or not rel.startswith("raw/"):
        raise EvidenceError(f"raw path must start with raw/: {rel!r}")
    parts = rel.split("/")[1:]
    if not parts or any(PART_RE.fullmatch(p) is None or p in (".", "..") for p in parts):
        raise EvidenceError(f"bad raw path: {rel!r}")
    return parts


def _normalize_source(source: str) -> str:
    if not isinstance(source, str) or not source or "\\" in source:
        raise EvidenceError(f"bad raw source: {source!r}")
    source = source.lstrip("/")
    if source.startswith("raw/"):
        source = source[4:]
    return source


def _no_symlink_under(root: Path, parts: Sequence[str]) -> Path:
    cursor = root
    for part in parts:
        cursor = cursor / part
        try:
            st = os.lstat(cursor)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            raise EvidenceError(f"refusing symlink: {cursor}")
    return cursor


def _atomic_write_new(path: Path, data: bytes) -> None:
    """Create a brand-new file, fsync its bytes, publish, fsync parent."""

    if path.is_symlink():
        raise EvidenceError(f"refusing symlink target: {path.name}")
    parent = path.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(parent, 0o700)
    tmp = parent / f".{path.name}.tmp"
    if tmp.exists() or tmp.is_symlink():
        raise EvidenceError(f"refusing leftover temp file: {tmp.name}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(tmp, path)
    except FileExistsError as exc:
        os.unlink(tmp)
        raise EvidenceError(f"refusing to overwrite: {path.name}") from exc
    os.unlink(tmp)
    os.chmod(path, 0o600)
    dir_fd = os.open(parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _write_new_exclusive(path: Path, data: bytes) -> None:
    if path.is_symlink():
        raise EvidenceError(f"refusing symlink target: {path.name}")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


@dataclass
class RawRef:
    path: str
    sha256: str
    size: int

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "sha256": self.sha256, "size": self.size}

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]


class EvidenceSink:
    """Exclusive collector. ``root`` must be a brand-new directory."""

    def __init__(
        self,
        root: Path | str,
        *,
        package_id: str,
        candidate_id: str,
        candidate_commit: str,
        binaries: Sequence[Mapping[str, Any]],
        cases: Sequence[Mapping[str, Any]],
        profile: str = "synthetic",
        policy_sha256: str | None = None,
        toolchain: Mapping[str, str] | None = None,
        source_files: Sequence[Mapping[str, str]] = (),
        challenge_commitment: str | None = None,
        workspace_provenance: str | None = None,
        budget_limit: int = 60,
        max_events: int = 1000,
        max_cases: int = 16,
        max_raw_bytes: int = 1_000_000,
        max_raw_files: int = 256,
        clock: Any = None,
    ) -> None:
        if profile not in ("synthetic", "formal"):
            raise EvidenceError("profile must be synthetic or formal")
        if not isinstance(package_id, str) or not 1 <= len(package_id) <= 128:
            raise EvidenceError("package_id required")
        if not isinstance(candidate_id, str) or not 1 <= len(candidate_id) <= 128:
            raise EvidenceError("candidate_id required")
        if not isinstance(candidate_commit, str) or HEX40.fullmatch(candidate_commit) is None:
            raise EvidenceError("candidate_commit must be 40 lowercase hex")
        for label, value in (
            ("budget_limit", budget_limit),
            ("max_events", max_events),
            ("max_cases", max_cases),
            ("max_raw_bytes", max_raw_bytes),
            ("max_raw_files", max_raw_files),
        ):
            if type(value) is not int or value < 0:
                raise EvidenceError(f"{label} must be a non-negative integer")
        if max_events < 1 or max_cases < 1 or max_raw_bytes < 1 or max_raw_files < 1:
            raise EvidenceError("limits must be positive")

        self.root = Path(root)
        if self.root.is_symlink() or os.path.lexists(self.root):
            raise EvidenceError(f"refusing existing or symlink evidence dir: {self.root}")
        try:
            os.mkdir(self.root, 0o700)
        except FileExistsError as exc:
            raise EvidenceError(f"evidence dir already exists: {self.root}") from exc
        os.chmod(self.root, 0o700)
        self.raw_dir = self.root / "raw"
        os.mkdir(self.raw_dir, 0o700)
        os.chmod(self.raw_dir, 0o700)

        self.package_id = package_id
        self.candidate_id = candidate_id
        self.profile = profile
        self.synthetic = profile == "synthetic"
        self.candidate_commit = candidate_commit
        self.policy_sha256 = policy_sha256 or sha256_bytes(b"policy:unspecified")
        if not _hex(self.policy_sha256):
            raise EvidenceError("policy_sha256 must be 64 lowercase hex")
        self.challenge_commitment = challenge_commitment or sha256_bytes(
            b"challenge:unspecified"
        )
        if not _hex(self.challenge_commitment):
            raise EvidenceError("challenge_commitment must be 64 lowercase hex")
        if workspace_provenance is None:
            workspace_provenance = "synthetic" if self.profile == "synthetic" else "real"
        if workspace_provenance not in ("real", "synthetic"):
            raise EvidenceError("workspace_provenance must be real or synthetic")
        self.workspace_provenance = workspace_provenance
        self.budget_limit = budget_limit
        self.max_events = max_events
        self.max_cases = max_cases
        self.max_raw_bytes = max_raw_bytes
        self.max_raw_files = max_raw_files
        self._clock = clock or (lambda: 0)

        self.executables: list[dict[str, Any]] = []
        binary_map: dict[str, dict[str, Any]] = {}
        for binary in binaries:
            if set(binary) != {"harness", "path", "version", "sha256"}:
                raise EvidenceError("binary fields must be harness/path/version/sha256")
            harness = binary["harness"]
            if harness not in HARNESSES:
                raise EvidenceError(f"unknown harness: {harness!r}")
            if harness in binary_map:
                raise EvidenceError(f"duplicate binary harness: {harness}")
            if not isinstance(binary["path"], str) or not binary["path"].startswith("/"):
                raise EvidenceError("binary path must be absolute")
            if not isinstance(binary["version"], str) or not binary["version"]:
                raise EvidenceError("binary version required")
            if not _hex(binary["sha256"]):
                raise EvidenceError("binary sha256 must be 64 lowercase hex")
            record = {
                "harness": harness,
                "path": binary["path"],
                "version": binary["version"],
                "sha256": binary["sha256"],
            }
            binary_map[harness] = record
            self.executables.append(record)
        if not self.executables:
            raise EvidenceError("at least one executable is required")

        self.cases: dict[str, dict[str, Any]] = {}
        self.manifest_cases: list[dict[str, Any]] = []
        inputs: set[str] = set()
        if not cases or len(cases) > max_cases:
            raise EvidenceError("cases missing or exceed max_cases")
        for case in cases:
            allowed = {
                "case_id",
                "harness",
                "behavior",
                "input_sha256",
            }
            optional = {"variant", "task_class"}
            keys = set(case)
            if not allowed <= keys or not keys <= allowed | optional:
                raise EvidenceError(
                    "case fields must be case_id/harness/behavior/input_sha256[/variant/task_class]"
                )
            case_id = case["case_id"]
            if not isinstance(case_id, str) or CASE_ID.fullmatch(case_id) is None:
                raise EvidenceError(f"bad case_id: {case_id!r}")
            if case_id in self.cases:
                raise EvidenceError(f"duplicate case_id: {case_id}")
            harness = case["harness"]
            if harness not in binary_map:
                raise EvidenceError(f"case {case_id} harness has no binary: {harness}")
            behavior = case["behavior"]
            if behavior not in REQUIRED_BEHAVIORS:
                raise EvidenceError(f"bad case behavior: {behavior!r}")
            input_sha = case["input_sha256"]
            if not _hex(input_sha):
                raise EvidenceError("case input_sha256 must be 64 lowercase hex")
            if input_sha in inputs:
                raise EvidenceError(f"duplicate input_sha256: {input_sha}")
            inputs.add(input_sha)
            variant = case.get("variant", "default")
            if not isinstance(variant, str) or VARIANT_RE.fullmatch(variant) is None:
                raise EvidenceError("bad variant")
            task_class = case.get("task_class", "T1")
            if task_class not in ("T1", "T2"):
                raise EvidenceError("bad task_class")
            record = {
                "task_class": task_class,
                "case_id": case_id,
                "harness": harness,
                "behavior": behavior,
                "candidate_id": candidate_id,
                "binary_sha256": binary_map[harness]["sha256"],
                "input_sha256": input_sha,
                "variant": variant,
            }
            self.cases[case_id] = record
            self.manifest_cases.append(record)

        self.source_files: list[dict[str, str]] = []
        for item in source_files:
            if set(item) != {"path", "sha256"}:
                raise EvidenceError("source_files entries need path/sha256")
            if not isinstance(item["path"], str) or not item["path"]:
                raise EvidenceError("source_files path required")
            if not _hex(item["sha256"]):
                raise EvidenceError("source_files sha256 must be 64 lowercase hex")
            self.source_files.append({"path": item["path"], "sha256": item["sha256"]})

        tc = dict(toolchain or {})
        self.toolchain = {
            "python": str(tc.get("python", "3.12.13")),
            "rust": str(tc.get("rust", "unspecified")),
            "uv": str(tc.get("uv", "unspecified")),
        }
        for value in self.toolchain.values():
            if not 1 <= len(value) <= 64:
                raise EvidenceError("toolchain values must be 1..64 chars")

        self._raw: dict[str, dict[str, Any]] = {}
        self._total_raw_bytes = 0
        self._events: dict[str, list[dict[str, Any]]] = {cid: [] for cid in self.cases}
        self._seq: dict[str, int] = {cid: 0 for cid in self.cases}
        self._last_ns: dict[str, int] = {cid: -1 for cid in self.cases}
        self._rows: list[dict[str, Any]] = []
        self._row_keys: set[tuple[str, str]] = set()
        self._finalized = False

    # -------------------------------------------------------------- raw

    def record_raw(self, source: str, data: bytes) -> RawRef:
        if self._finalized:
            raise EvidenceError("package already finalized")
        if not isinstance(data, bytes):
            raise EvidenceError("raw data must be bytes")
        source = _normalize_source(source)
        parts = source.split("/")
        if any(PART_RE.fullmatch(p) is None or p in (".", "..") for p in parts):
            raise EvidenceError(f"bad raw source: {source!r}")
        rel = "raw/" + source
        if rel in self._raw:
            raise EvidenceError(f"duplicate raw path: {rel}")
        if len(self._raw) >= self.max_raw_files:
            raise EvidenceError("max_raw_files exceeded")
        if len(data) > self.max_raw_bytes:
            raise EvidenceError("max_raw_bytes exceeded")
        if self._total_raw_bytes + len(data) > self.max_raw_bytes:
            raise EvidenceError("total max_raw_bytes exceeded")
        target = _no_symlink_under(self.raw_dir, parts)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # do not walk through or replace existing directories/files
        cursor = self.raw_dir
        for part in parts[:-1]:
            cursor = cursor / part
            if os.path.lexists(cursor):
                st = os.lstat(cursor)
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                    raise EvidenceError(f"refusing non-directory raw component: {cursor}")
            else:
                os.mkdir(cursor, 0o700)
                os.chmod(cursor, 0o700)
        if os.path.lexists(target):
            raise EvidenceError(f"refusing to overwrite raw file: {rel}")
        try:
            fd = os.open(
                target,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
        except FileExistsError as exc:
            raise EvidenceError(f"refusing to overwrite raw file: {rel}") from exc
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(target, 0o600)
        digest = sha256_bytes(data)
        info = {"sha256": digest, "size": len(data)}
        self._raw[rel] = info
        self._total_raw_bytes += len(data)
        return RawRef(path=rel, sha256=digest, size=len(data))

    # ------------------------------------------------------------- events

    def append_event(
        self,
        case_id: str,
        step: str,
        role: str,
        kind: str,
        *,
        behavior: str | None = None,
        ids: Mapping[str, Any] | None = None,
        params_ref: Mapping[str, Any] | RawRef | None = None,
        argv: Sequence[str] | None = None,
        cwd: str | None = None,
        env_allowlist: Sequence[str] | None = None,
        exit_code: int | None = None,
        signal: int | None = None,
        fault: str | None = None,
        raw_refs: Sequence[Mapping[str, Any] | RawRef] = (),
    ) -> dict[str, Any]:
        if self._finalized:
            raise EvidenceError("package already finalized")
        case = self.cases.get(case_id)
        if case is None:
            raise EvidenceError(f"unknown case_id: {case_id}")
        if self._seq[case_id] >= self.max_events:
            raise EvidenceError("max_events exceeded")
        if not isinstance(step, str) or STEP_RE.fullmatch(step) is None:
            raise EvidenceError(f"bad step: {step!r}")
        if role not in ROLES:
            raise EvidenceError(f"bad role: {role!r}")
        if kind not in EVENT_KINDS:
            raise EvidenceError(f"bad kind: {kind!r}")
        if behavior is None:
            behavior = case["behavior"]
        if behavior != case["behavior"]:
            raise EvidenceError("event behavior must match case behavior")
        id_obj = dict(ids or {})
        if not set(id_obj) <= IDS_KEYS:
            raise EvidenceError("unknown ids field")
        for key, value in id_obj.items():
            if key in ("synthetic", "authentic", "forged_receipt", "budget_exceeded", "cleanup_complete"):
                if value is not None and not isinstance(value, bool):
                    raise EvidenceError(f"ids.{key} must be bool or null")
            elif key == "redispatch_count":
                if value is not None and (type(value) is not int or value < 0):
                    raise EvidenceError("ids.redispatch_count must be non-negative int or null")
            elif value is not None and not isinstance(value, str):
                raise EvidenceError(f"ids.{key} must be string or null")
        refs = [
            self._checked_ref(ref) for ref in raw_refs
        ]
        pref = None if params_ref is None else self._checked_ref(params_ref)
        if argv is not None:
            if not isinstance(argv, Sequence) or isinstance(argv, (str, bytes)):
                raise EvidenceError("argv must be list of strings or null")
            argv = list(argv)
            if any(not isinstance(a, str) for a in argv):
                raise EvidenceError("argv items must be strings")
        if env_allowlist is not None:
            if not isinstance(env_allowlist, Sequence) or isinstance(env_allowlist, (str, bytes)):
                raise EvidenceError("env_allowlist must be list of strings")
            env_allowlist = list(env_allowlist)
            if any(not isinstance(a, str) for a in env_allowlist):
                raise EvidenceError("env_allowlist items must be strings")
        if cwd is not None and (not isinstance(cwd, str) or not cwd.startswith("/")):
            raise EvidenceError("cwd must be absolute or null")
        if exit_code is not None and (type(exit_code) is not int or not 0 <= exit_code <= 255):
            raise EvidenceError("exit_code out of range")
        if signal is not None and (type(signal) is not int or not 1 <= signal <= 64):
            raise EvidenceError("signal out of range")
        if fault is not None and (not isinstance(fault, str) or not fault):
            raise EvidenceError("fault must be non-empty string or null")

        seq = self._seq[case_id] + 1
        raw_now = int(self._clock())
        if raw_now <= self._last_ns[case_id]:
            raw_now = self._last_ns[case_id] + 1
        self._seq[case_id] = seq
        self._last_ns[case_id] = raw_now
        event = {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "seq": seq,
            "case_id": case_id,
            "monotonic_ns": raw_now,
            "step": step,
            "role": role,
            "kind": kind,
            "behavior": behavior,
            "ids": id_obj,
            "params_ref": pref,
            "argv": argv,
            "cwd": cwd,
            "env_allowlist": env_allowlist or [],
            "exit_code": exit_code,
            "signal": signal,
            "fault": fault,
            "raw_refs": refs,
        }
        if set(event) != EVENT_KEYS:
            raise EvidenceError("internal event keys mismatch")
        self._events[case_id].append(event)
        return dict(event)

    def _checked_ref(self, ref: Mapping[str, Any] | RawRef) -> dict[str, Any]:
        if isinstance(ref, RawRef):
            raw = ref.to_dict()
        else:
            raw = dict(ref)
        if set(raw) != {"path", "sha256", "size"}:
            raise EvidenceError("raw ref fields must be path/sha256/size")
        rel = raw["path"]
        _raw_parts(rel)
        recorded = self._raw.get(rel)
        if recorded is None:
            raise EvidenceError(f"raw ref not collected: {rel}")
        if raw["sha256"] != recorded["sha256"]:
            raise EvidenceError(f"raw ref digest mismatch: {rel}")
        if type(raw["size"]) is not int or raw["size"] != recorded["size"]:
            raise EvidenceError(f"raw ref size mismatch: {rel}")
        return {"path": rel, "sha256": raw["sha256"], "size": raw["size"]}

    # ------------------------------------------------------------- results

    def add_result(
        self,
        case_id: str,
        *,
        verdict: str,
        expected: Mapping[str, Any],
        observed: Mapping[str, Any],
        operation_status: str,
        unknown_stage: str | None = None,
        behavior_verdict: str | None = None,
        evidence_refs: Sequence[Mapping[str, Any] | RawRef],
        violations: Sequence[str] = (),
        limitations: Sequence[str] = (),
        untested: Sequence[str] = (),
    ) -> dict[str, Any]:
        if self._finalized:
            raise EvidenceError("package already finalized")
        case = self.cases.get(case_id)
        if case is None:
            raise EvidenceError(f"unknown case_id: {case_id}")
        if verdict not in ROW_VERDICTS:
            raise EvidenceError(f"invalid verdict: {verdict!r}")
        if operation_status not in OPERATION_STATUSES:
            raise EvidenceError(f"invalid operation_status: {operation_status!r}")
        if behavior_verdict is None:
            behavior_verdict = verdict
        if behavior_verdict not in ROW_VERDICTS:
            raise EvidenceError("invalid behavior_verdict")
        if not isinstance(expected, Mapping) or not expected:
            raise EvidenceError("expected must be a non-empty structured mapping")
        if not isinstance(observed, Mapping) or not observed:
            raise EvidenceError("observed must be a non-empty structured mapping")
        if unknown_stage is not None and (
            not isinstance(unknown_stage, str) or not unknown_stage
        ):
            raise EvidenceError("unknown_stage must be non-empty string or null")
        key = (case_id, case["behavior"])
        if key in self._row_keys:
            raise EvidenceError(f"duplicate result row: {case_id}:{case['behavior']}")
        if not evidence_refs:
            raise EvidenceError("result row needs at least one evidence ref")
        refs = [self._checked_ref(ref) for ref in evidence_refs]
        for name, values in (
            ("violations", violations),
            ("limitations", limitations),
            ("untested", untested),
        ):
            if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
                raise EvidenceError(f"{name} must be a sequence of strings")
            if any(not isinstance(v, str) or not v for v in values):
                raise EvidenceError(f"{name} items must be non-empty strings")
        row = {
            "case_id": case_id,
            "harness": case["harness"],
            "task_class": case["task_class"],
            "behavior": case["behavior"],
            "candidate_id": case["candidate_id"],
            "binary_sha256": case["binary_sha256"],
            "variant": case["variant"],
            "verdict": verdict,
            "expected": dict(expected),
            "observed": dict(observed),
            "operation_status": operation_status,
            "unknown_stage": unknown_stage,
            "behavior_verdict": behavior_verdict,
            "evidence_refs": refs,
            "violations": list(violations),
            "limitations": list(limitations),
            "untested": list(untested),
        }
        self._row_keys.add(key)
        self._rows.append(row)
        return dict(row)

    # ------------------------------------------------------------ finalize

    def manifest_dict(self, cleanup: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(cleanup, Mapping) or set(cleanup) != {"complete", "residuals"}:
            raise EvidenceError("cleanup must be {complete, residuals}")
        if not isinstance(cleanup["complete"], bool):
            raise EvidenceError("cleanup.complete must be bool")
        residuals = cleanup["residuals"]
        if not isinstance(residuals, Sequence) or isinstance(residuals, (str, bytes)):
            raise EvidenceError("cleanup.residuals must be a list")
        if any(not isinstance(r, str) or not r for r in residuals):
            raise EvidenceError("cleanup.residuals items must be strings")
        manifest = {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "package_id": self.package_id,
            "profile": self.profile,
            "synthetic": self.synthetic,
            "candidate_id": self.candidate_id,
            "candidate_commit": self.candidate_commit,
            "dirty": False,
            "source_files": [dict(x) for x in self.source_files],
            "toolchain": dict(self.toolchain),
            "executables": [dict(x) for x in self.executables],
            "policy_sha256": self.policy_sha256,
            "budget": {"limit_seconds": self.budget_limit, "used_seconds": 0},
            "cases": [dict(c) for c in self.manifest_cases],
            "challenge_commitment": self.challenge_commitment,
            "workspace_provenance": self.workspace_provenance,
            "cleanup": {"complete": cleanup["complete"], "residuals": list(residuals)},
            "limits": {
                "max_events": self.max_events,
                "max_cases": self.max_cases,
                "max_raw_bytes": self.max_raw_bytes,
            },
        }
        if set(manifest) != MANIFEST_KEYS:
            raise EvidenceError("internal manifest keys mismatch")
        return manifest

    def results_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "package_id": self.package_id,
            "candidate_id": self.candidate_id,
            "formal": self.profile == "formal",
            "rows": [dict(row) for row in self._rows],
            "limitations": [],
            "untested": {"attempts": None, "ingress": None},
        }

    def finalize_batch(
        self,
        cleanup: Mapping[str, Any] | None = None,
        *,
        anchor_path: Path | str | None = None,
    ) -> Seal:
        if self._finalized:
            raise EvidenceError("package already finalized")
        if cleanup is None:
            cleanup = {"complete": False, "residuals": ["cleanup_not_reported"]}
        manifest = self.manifest_dict(cleanup)
        results = self.results_dict()
        manifest_bytes = (
            json.dumps(manifest, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")
        results_bytes = (
            json.dumps(results, sort_keys=True, indent=2) + "\n"
        ).encode("utf-8")

        cases_root = self.root / "cases"
        os.mkdir(cases_root, 0o700)
        os.chmod(cases_root, 0o700)
        for case_id in sorted(self.cases):
            case_dir = cases_root / case_id
            os.mkdir(case_dir, 0o700)
            os.chmod(case_dir, 0o700)
            chunks = []
            for event in self._events[case_id]:
                if set(event) != EVENT_KEYS:
                    raise EvidenceError("internal event keys mismatch")
                chunks.append(json.dumps(event, sort_keys=True) + "\n")
            _write_new_exclusive(case_dir / "events.jsonl", "".join(chunks).encode("utf-8"))
        _write_new_exclusive(self.root / "manifest.json", manifest_bytes)
        _write_new_exclusive(self.root / "results.json", results_bytes)
        # fsync root directory after publishing all index files
        root_fd = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(root_fd)
        finally:
            os.close(root_fd)
        self._finalized = True

        digests = compute_package_digests(self.root)
        anchor_digest = _anchor_digest(
            package_id=self.package_id,
            manifest_sha256=digests["manifest_sha256"],
            events_sha256=digests["events_sha256"],
            results_sha256=digests["results_sha256"],
            challenge_commitment=self.challenge_commitment,
        )
        seal = Seal(
            schema=SCHEMA_ID,
            schema_version=SCHEMA_VERSION,
            package_id=self.package_id,
            manifest_sha256=digests["manifest_sha256"],
            events_sha256=digests["events_sha256"],
            results_sha256=digests["results_sha256"],
            challenge_commitment=self.challenge_commitment,
            anchor_digest=anchor_digest,
        )
        if anchor_path is None:
            anchor_path = self.root.parent / f"{self.root.name}.seal.json"
        else:
            anchor_path = Path(anchor_path)
        if anchor_path.is_symlink():
            raise EvidenceError("refusing symlink anchor path")
        try:
            if anchor_path.resolve().is_relative_to(self.root.resolve()):
                raise EvidenceError("seal anchor must be outside evidence dir")
        except OSError as exc:
            raise EvidenceError("bad anchor path") from exc
        _write_new_exclusive(
            anchor_path, (json.dumps(seal.to_dict(), sort_keys=True, indent=2) + "\n").encode("utf-8")
        )
        parent_fd = os.open(anchor_path.parent, os.O_RDONLY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
        return seal


@dataclass(frozen=True)
class Seal:
    schema: str
    schema_version: int
    package_id: str
    manifest_sha256: str
    events_sha256: str
    results_sha256: str
    challenge_commitment: str
    anchor_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "schema_version": self.schema_version,
            "package_id": self.package_id,
            "manifest_sha256": self.manifest_sha256,
            "events_sha256": self.events_sha256,
            "results_sha256": self.results_sha256,
            "challenge_commitment": self.challenge_commitment,
            "anchor_digest": self.anchor_digest,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Seal:
        if not isinstance(data, Mapping) or set(data) != SEAL_KEYS:
            raise EvidenceError("seal fields mismatch")
        for key in (
            "manifest_sha256",
            "events_sha256",
            "results_sha256",
            "challenge_commitment",
            "anchor_digest",
        ):
            if not _hex(data[key]):
                raise EvidenceError(f"seal {key} must be 64 lowercase hex")
        if data["schema"] != SCHEMA_ID:
            raise EvidenceError("seal schema mismatch")
        if not isinstance(data["package_id"], str) or not data["package_id"].strip():
            raise EvidenceError("seal package_id must be a non-empty string")
        if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION:
            raise EvidenceError("seal schema_version mismatch")
        return cls(**dict(data))


def _anchor_digest(
    *,
    package_id: str,
    manifest_sha256: str,
    events_sha256: str,
    results_sha256: str,
    challenge_commitment: str,
) -> str:
    payload = {
        "schema": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "package_id": package_id,
        "manifest_sha256": manifest_sha256,
        "events_sha256": events_sha256,
        "results_sha256": results_sha256,
        "challenge_commitment": challenge_commitment,
    }
    return sha256_bytes(_canonical_json(payload))


def _read_regular(path: Path) -> bytes:
    cursor = path
    if cursor.is_symlink() or not cursor.is_file():
        raise EvidenceError(f"regular file required: {path}")
    return path.read_bytes()


def compute_package_digests(root: Path | str) -> dict[str, Any]:
    root = Path(root)
    manifest = _read_regular(root / "manifest.json")
    results = _read_regular(root / "results.json")
    cases_root = root / "cases"
    case_hashes: dict[str, str] = {}
    if cases_root.is_dir() and not cases_root.is_symlink():
        entries = sorted(cases_root.iterdir(), key=lambda p: p.name)
    else:
        entries = []
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        events_path = entry / "events.jsonl"
        if events_path.is_symlink():
            raise EvidenceError(f"symlink refused: {events_path}")
        if events_path.is_file():
            case_hashes[entry.name] = sha256_bytes(events_path.read_bytes())
    lines = "".join(
        f"cases/{case_id}/events.jsonl:{sha}\n"
        for case_id, sha in sorted(case_hashes.items())
    )
    return {
        "manifest_sha256": sha256_bytes(manifest),
        "events_sha256": sha256_bytes(lines.encode("utf-8")),
        "results_sha256": sha256_bytes(results),
        "case_event_sha256": case_hashes,
    }


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate_key")
    return obj


def _safe_raw_read(raw_root: Path, ref: Mapping[str, Any], gaps: list[str]) -> bytes | None:
    if not isinstance(ref, Mapping) or set(ref) != {"path", "sha256", "size"}:
        gaps.append("bad_raw_ref")
        return None
    rel = ref["path"]
    try:
        parts = _raw_parts(rel)
        _no_symlink_under(raw_root, parts)
    except EvidenceError:
        gaps.append(f"bad_raw_ref:{rel}")
        return None
    if not _hex(ref["sha256"]):
        gaps.append(f"bad_sha256:{rel}")
        return None
    if type(ref["size"]) is not int or ref["size"] < 0:
        gaps.append(f"bad_raw_size:{rel}")
        return None
    base = raw_root.resolve()
    path = (raw_root / Path(*parts)).resolve()
    if not path.is_relative_to(base):
        gaps.append(f"raw_escape:{rel}")
        return None
    if not path.is_file():
        gaps.append(f"missing_raw:{rel}")
        return None
    data = path.read_bytes()
    if sha256_bytes(data) != ref["sha256"]:
        gaps.append(f"raw_sha256_mismatch:{rel}")
        return None
    if len(data) != ref["size"]:
        gaps.append(f"raw_size_mismatch:{rel}")
        return None
    return data


class SealVerifier:
    """Verify an external anchor against the on-disk package and references."""

    def __init__(self, evidence_dir: Path | str) -> None:
        self.root = Path(evidence_dir)

    def verify(self, seal: Seal | Mapping[str, Any] | Path | str) -> dict[str, Any]:
        gaps: list[str] = []
        if isinstance(seal, (str, Path)):
            try:
                raw_seal = _read_regular(Path(seal))
            except (OSError, EvidenceError, ValueError):
                gaps.append("seal_unreadable")
                return self._report(gaps, {})
            try:
                seal_obj = json.loads(raw_seal.decode("utf-8"), object_pairs_hook=_unique_keys)
            except (UnicodeDecodeError, ValueError):
                gaps.append("seal_parse")
                return self._report(gaps, {})
        elif isinstance(seal, Seal):
            seal_obj = seal.to_dict()
        else:
            seal_obj = dict(seal) if isinstance(seal, Mapping) else None
        if not isinstance(seal_obj, Mapping) or set(seal_obj) != SEAL_KEYS:
            gaps.append("seal_fields")
            return self._report(gaps, {})
        try:
            seal_data = Seal.from_dict(seal_obj)
        except EvidenceError as exc:
            gaps.append(f"seal_invalid:{exc}")
            return self._report(gaps, {})
        if seal_data.schema != SCHEMA_ID or seal_data.schema_version != SCHEMA_VERSION:
            gaps.append("version_mix")
            return self._report(gaps, {})

        expected_anchor = _anchor_digest(
            package_id=seal_data.package_id,
            manifest_sha256=seal_data.manifest_sha256,
            events_sha256=seal_data.events_sha256,
            results_sha256=seal_data.results_sha256,
            challenge_commitment=seal_data.challenge_commitment,
        )
        if expected_anchor != seal_data.anchor_digest:
            gaps.append("anchor_digest_mismatch")

        try:
            digests = compute_package_digests(self.root)
        except (OSError, EvidenceError) as exc:
            gaps.append(f"package_unreadable:{exc}")
            return self._report(gaps, {})
        if digests["manifest_sha256"] != seal_data.manifest_sha256:
            gaps.append("manifest_sha256_mismatch")
        if digests["events_sha256"] != seal_data.events_sha256:
            gaps.append("events_sha256_mismatch")
        if digests["results_sha256"] != seal_data.results_sha256:
            gaps.append("results_sha256_mismatch")

        manifest = self._load_json(self.root / "manifest.json", "manifest", gaps)
        results = self._load_json(self.root / "results.json", "results", gaps)
        if not isinstance(manifest, Mapping):
            gaps.append("manifest_schema")
        if not isinstance(results, Mapping):
            gaps.append("results_schema")
        case_list = manifest.get("cases") if isinstance(manifest, Mapping) else None
        if not isinstance(case_list, list) or not case_list or not all(isinstance(c, Mapping) for c in case_list):
            gaps.append("manifest_cases")
            case_list = []
        if isinstance(manifest, Mapping):
            if manifest.get("schema") != SCHEMA_ID or manifest.get("schema_version") != 2:
                gaps.append(
                    "version_downgrade" if manifest.get("schema_version") == 1 else "version_mix"
                )
            if manifest.get("package_id") != seal_data.package_id:
                gaps.append("package_id_mismatch")
            if manifest.get("challenge_commitment") != seal_data.challenge_commitment:
                gaps.append("challenge_commitment_mismatch")
            manifest_case_ids = sorted(
                str(c.get("case_id"))
                for c in case_list
                if isinstance(c, Mapping)
            )
            actual_case_ids = sorted(digests["case_event_sha256"])
            if manifest_case_ids != actual_case_ids:
                gaps.append("case_set_mismatch")
            for required_key in (
                "schema",
                "schema_version",
                "package_id",
                "profile",
                "synthetic",
                "candidate_id",
                "candidate_commit",
                "dirty",
                "source_files",
                "toolchain",
                "executables",
                "policy_sha256",
                "budget",
                "cases",
                "challenge_commitment",
                "workspace_provenance",
                "cleanup",
                "limits",
            ):
                if required_key not in manifest:
                    gaps.append(f"manifest_missing:{required_key}")
            if set(manifest) != MANIFEST_KEYS:
                gaps.append("manifest_extra_fields")
        if isinstance(results, Mapping):
            if results.get("schema") != SCHEMA_ID or results.get("schema_version") != 2:
                gaps.append(
                    "version_downgrade" if results.get("schema_version") == 1 else "version_mix"
                )
            if results.get("package_id") != seal_data.package_id:
                gaps.append("package_id_mismatch")
            if not isinstance(results.get("rows"), list):
                gaps.append("results_rows")
                results = None
        else:
            results = None

        raw_root = self.root / "raw"
        refs: list[Mapping[str, Any]] = []
        if isinstance(results, Mapping):
            for row in results.get("rows", []):
                if isinstance(row, Mapping) and isinstance(row.get("evidence_refs"), list):
                    refs.extend(
                        ref for ref in row["evidence_refs"] if isinstance(ref, Mapping)
                    )
        # per-case event files: schema/version, seq monotonicity, raw refs
        manifest_cases = {}
        if isinstance(manifest, Mapping):
            for case in case_list:
                if isinstance(case, Mapping) and isinstance(case.get("case_id"), str):
                    manifest_cases[case["case_id"]] = case
        for case_id in sorted(digests["case_event_sha256"]):
            path = self.root / "cases" / case_id / "events.jsonl"
            try:
                text = _read_regular(path).decode("utf-8")
            except (OSError, UnicodeDecodeError, EvidenceError):
                gaps.append(f"events_unreadable:{case_id}")
                continue
            seqs: list[int] = []
            for lineno, line in enumerate(text.splitlines(), start=1):
                if not line.strip():
                    gaps.append(f"empty_event_line:{case_id}:{lineno}")
                    continue
                try:
                    event = json.loads(line, object_pairs_hook=_unique_keys)
                except ValueError:
                    gaps.append(f"event_parse:{case_id}:{lineno}")
                    continue
                if not isinstance(event, Mapping):
                    gaps.append(f"event_schema:{case_id}:{lineno}")
                    continue
                if event.get("schema") != SCHEMA_ID or event.get("schema_version") != 2:
                    gaps.append(
                        "version_downgrade"
                        if event.get("schema_version") == 1
                        else "version_mix"
                    )
                if set(event) != EVENT_KEYS:
                    gaps.append(f"event_fields:{case_id}:{lineno}")
                seq = event.get("seq")
                if type(seq) is not int or seq < 1:
                    gaps.append(f"event_seq:{case_id}:{lineno}")
                else:
                    seqs.append(seq)
                if event.get("case_id") != case_id:
                    gaps.append(f"event_case_mismatch:{case_id}:{lineno}")
                params_ref = event.get("params_ref")
                if isinstance(params_ref, Mapping):
                    refs.append(params_ref)
                elif params_ref is not None:
                    gaps.append(f"event_params_ref_schema:{case_id}:{lineno}")
                raw_refs = event.get("raw_refs")
                if isinstance(raw_refs, list):
                    refs.extend(r for r in raw_refs if isinstance(r, Mapping))
                    if len(raw_refs) != len(
                        [r for r in raw_refs if isinstance(r, Mapping)]
                    ):
                        gaps.append(f"event_raw_ref_schema:{case_id}:{lineno}")
                else:
                    gaps.append(f"event_raw_refs:{case_id}:{lineno}")
            if seqs != list(range(1, len(seqs) + 1)):
                gaps.append(f"event_sequence:{case_id}")
        seen_refs: set[tuple[str, str, int]] = set()
        for ref in refs:
            if set(ref) != {"path", "sha256", "size"}:
                gaps.append("bad_raw_ref")
                continue
            size = ref.get("size")
            if type(size) is not int or size < 0:
                gaps.append("bad_raw_size")
                continue
            key = (str(ref.get("path")), str(ref.get("sha256")), size)
            if key in seen_refs:
                continue
            seen_refs.add(key)
            _safe_raw_read(raw_root, ref, gaps)
        # manifest↔results consistency (when both parsed)
        if isinstance(manifest, Mapping) and isinstance(results, Mapping):
            row_cases = [
                r for r in results.get("rows", []) if isinstance(r, Mapping)
            ]
            if len(row_cases) != len(results.get("rows", [])):
                gaps.append("results_row_schema")
            row_ids = [r.get("case_id") for r in row_cases if isinstance(r.get("case_id"), str)]
            if len(row_ids) != len(row_cases):
                gaps.append("results_case_id_schema")
            if len(row_ids) != len(set(row_ids)):
                gaps.append("duplicate_result_case")
            if sorted(str(x) for x in row_ids) != sorted(manifest_cases):
                gaps.append("results_case_set_mismatch")
            for row in row_cases:
                cid = row.get("case_id")
                case = manifest_cases.get(cid) if isinstance(cid, str) else None
                if case is None:
                    continue
                for field in ("harness", "task_class", "behavior", "candidate_id", "binary_sha256", "variant"):
                    if row.get(field) != case.get(field):
                        gaps.append(f"result_manifest_mismatch:{field}:{case.get('case_id')}")
        return self._report(gaps, digests)

    def _load_json(self, path: Path, label: str, gaps: list[str]) -> object:
        try:
            raw = _read_regular(path)
        except (OSError, EvidenceError):
            gaps.append(f"missing:{label}")
            return None
        try:
            return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
        except (UnicodeDecodeError, ValueError):
            gaps.append(f"parse:{label}")
            return None

    @staticmethod
    def _report(gaps: list[str], digests: dict[str, Any]) -> dict[str, Any]:
        unique = list(dict.fromkeys(gaps))
        verdict = "PASS" if not unique else "BLOCKED"
        return {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "verdict": verdict,
            "ok": verdict == "PASS",
            "failures": [],
            "gaps": unique,
            "digests": digests,
            "exit_code": EXIT[verdict],
        }


def verify_seal(
    seal: Seal | Mapping[str, Any] | Path | str, evidence_dir: Path | str
) -> dict[str, Any]:
    return SealVerifier(evidence_dir).verify(seal)
