"""Helpers to build synthetic C1-IA/1 evidence packages in tests.

Writes only below the caller-provided root. Duplicate raw paths, path escapes,
duplicate case IDs, replayed input digests and duplicate case x behavior rows
are rejected instead of silently overwritten. Events get a strictly increasing
sequence number starting at 1.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .gate import (
    EVENT_KINDS,
    HARNESSES,
    PHASES,
    REQUIRED_BEHAVIORS,
    ROLES,
    ROW_VERDICTS,
    SCHEMA_ID,
    SCHEMA_VERSION,
)

CASE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
RAW_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,48}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


class EvidenceError(ValueError):
    """Refused write or inconsistent collector input."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_file_path(rel: str) -> list[str]:
    if not isinstance(rel, str) or not rel.startswith("raw/"):
        raise EvidenceError(f"raw path must start with raw/: {rel!r}")
    if "\\" in rel:
        raise EvidenceError(f"raw path must use forward slashes: {rel!r}")
    parts = rel.split("/")[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise EvidenceError(f"raw path escapes or is empty: {rel!r}")
    return parts


class EvidenceWriter:
    def __init__(
        self,
        root: Path,
        *,
        package_id: str,
        candidate_id: str,
        candidate_commit: str,
        binaries: list[dict],
        cases: list[dict],
        profile: str = "synthetic",
        isolation: dict | None = None,
        budget_limit: int = 60,
        max_events: int = 1000,
        max_cases: int = 16,
    ) -> None:
        if profile not in ("synthetic", "formal"):
            raise EvidenceError("profile must be synthetic or formal")
        if not package_id or not candidate_id:
            raise EvidenceError("package_id and candidate_id are required")
        if re.fullmatch(r"[0-9a-f]{40}", candidate_commit) is None:
            raise EvidenceError("candidate_commit must be 40 lowercase hex")
        if not isinstance(budget_limit, int) or budget_limit < 0:
            raise EvidenceError("budget_limit must be a non-negative integer")
        if not isinstance(max_events, int) or max_events < 1:
            raise EvidenceError("max_events must be positive")
        if not isinstance(max_cases, int) or max_cases < 1:
            raise EvidenceError("max_cases must be positive")

        self.root = Path(root)
        self.raw_dir = self.root / "raw"
        self.package_id = package_id
        self.profile = profile
        self.candidate_id = candidate_id
        self._commit = candidate_commit
        self.binaries: list[dict] = []
        binary_map: dict[str, dict] = {}
        for binary in binaries:
            keys = {"harness", "path", "version", "sha256"}
            if set(binary) != keys:
                raise EvidenceError("binary fields must be harness/path/version/sha256")
            harness = binary["harness"]
            if harness not in HARNESSES:
                raise EvidenceError(f"unknown harness: {harness!r}")
            if harness in binary_map:
                raise EvidenceError(f"duplicate binary harness: {harness}")
            if not isinstance(binary["path"], str) or not binary["path"].startswith("/"):
                raise EvidenceError("binary path must be absolute")
            if not binary["version"]:
                raise EvidenceError("binary version required")
            if HEX64.fullmatch(str(binary["sha256"])) is None:
                raise EvidenceError("binary sha256 must be 64 lowercase hex")
            binary_map[harness] = dict(binary)
            self.binaries.append(dict(binary))

        self.cases: dict[str, dict] = {}
        self.manifest_cases: list[dict] = []
        inputs: set[str] = set()
        for case in cases:
            if set(case) != {"case_id", "harness", "input_sha256"}:
                raise EvidenceError("case fields must be case_id/harness/input_sha256")
            case_id = case["case_id"]
            if not isinstance(case_id, str) or CASE_ID.fullmatch(case_id) is None:
                raise EvidenceError(f"bad case_id: {case_id!r}")
            if case_id in self.cases:
                raise EvidenceError(f"duplicate case_id: {case_id}")
            harness = case["harness"]
            if harness not in binary_map:
                raise EvidenceError(f"case {case_id} harness has no binary: {harness}")
            input_sha = case["input_sha256"]
            if HEX64.fullmatch(str(input_sha)) is None:
                raise EvidenceError("case input_sha256 must be 64 lowercase hex")
            if input_sha in inputs:
                raise EvidenceError(f"duplicate input_sha256 (replay refused): {input_sha}")
            inputs.add(input_sha)
            record = {
                "case_id": case_id,
                "harness": harness,
                "candidate_id": candidate_id,
                "binary_sha256": binary_map[harness]["sha256"],
                "input_sha256": input_sha,
            }
            self.cases[case_id] = record
            self.manifest_cases.append(dict(record))

        if isolation is None:
            isolation = {
                "policy": "p1-synthetic-no-isolation",
                "status": "absent",
                "receipt_ref": None,
                "receipt_sha256": None,
            }
        self.isolation = dict(isolation)
        self.budget_limit = budget_limit
        self.max_events = max_events
        self.max_cases = max_cases
        self._events: list[dict] = []
        self._rows: list[dict] = []
        self._raw_hashes: dict[str, str] = {}
        self._row_keys: set[tuple[str, str]] = set()
        self._finalized = False
        if self.root.is_symlink():
            raise EvidenceError("package root must not be a symlink")
        self.root.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        if self.raw_dir.is_symlink():
            raise EvidenceError("raw directory must not be a symlink")

    def write_raw(self, rel_path: str, data: bytes | str) -> dict:
        if self._finalized:
            raise EvidenceError("package already finalized")
        parts = _validate_file_path(rel_path)
        if rel_path in self._raw_hashes:
            raise EvidenceError(f"duplicate raw path: {rel_path}")
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        target = self.root / Path(*rel_path.split("/"))
        resolved = target.resolve()
        if not resolved.is_relative_to(self.raw_dir.resolve()):
            raise EvidenceError(f"raw path escapes package: {rel_path}")
        cursor = self.raw_dir
        for part in parts[:-1]:
            cursor = cursor / part
            if cursor.is_symlink():
                raise EvidenceError(f"raw path traverses symlink: {rel_path}")
        cursor.mkdir(parents=True, exist_ok=True)
        final = cursor / parts[-1]
        if final.is_symlink():
            raise EvidenceError(f"raw path is a symlink: {rel_path}")
        try:
            with final.open("xb") as handle:
                handle.write(payload)
        except FileExistsError as exc:
            raise EvidenceError(f"refusing to overwrite: {rel_path}") from exc
        digest = sha256_bytes(payload)
        self._raw_hashes[rel_path] = digest
        return {"path": rel_path, "sha256": digest}

    def append_event(
        self,
        case_id: str,
        *,
        role: str,
        phase: str,
        kind: str,
        raw_data: bytes | str,
        raw_name: str | None = None,
        behavior: str | None = None,
        fault_point: str | None = None,
        exit_code: int | None = None,
        signal: int | None = None,
    ) -> dict:
        if self._finalized:
            raise EvidenceError("package already finalized")
        case = self.cases.get(case_id)
        if case is None:
            raise EvidenceError(f"unknown case_id: {case_id}")
        if role not in ROLES:
            raise EvidenceError(f"invalid role: {role!r}")
        if phase not in PHASES:
            raise EvidenceError(f"invalid phase: {phase!r}")
        if kind not in EVENT_KINDS:
            raise EvidenceError(f"invalid kind: {kind!r}")
        if behavior is not None and behavior not in REQUIRED_BEHAVIORS:
            raise EvidenceError(f"invalid behavior: {behavior!r}")
        if kind == "exit":
            if (exit_code is None) == (signal is None):
                raise EvidenceError("exit event needs exactly one of exit_code/signal")
        elif exit_code is not None or signal is not None:
            raise EvidenceError("only exit events carry exit_code/signal")
        name = raw_name or kind
        if RAW_NAME.fullmatch(name) is None:
            raise EvidenceError(f"invalid raw_name: {name!r}")
        seq = len(self._events) + 1
        if seq > self.max_events:
            raise EvidenceError("max_events exceeded")
        ref = self.write_raw(f"raw/{seq:04d}-{name}.log", raw_data)
        event = {
            "seq": seq,
            "case_id": case_id,
            "candidate_id": case["candidate_id"],
            "binary_sha256": case["binary_sha256"],
            "role": role,
            "phase": phase,
            "kind": kind,
            "behavior": behavior,
            "fault_point": fault_point,
            "exit_code": exit_code,
            "signal": signal,
            "raw_ref": ref["path"],
            "raw_sha256": ref["sha256"],
        }
        self._events.append(event)
        return event

    def add_result(
        self,
        case_id: str,
        behavior: str,
        *,
        expected: str,
        observed: str,
        evidence_refs: list[dict],
        verdict: str = "PASS",
        operation_status: str = "completed",
        violations: list[str] | tuple[str, ...] = (),
        limitations: list[str] | tuple[str, ...] = (),
    ) -> dict:
        if self._finalized:
            raise EvidenceError("package already finalized")
        case = self.cases.get(case_id)
        if case is None:
            raise EvidenceError(f"unknown case_id: {case_id}")
        if behavior not in REQUIRED_BEHAVIORS:
            raise EvidenceError(f"invalid behavior: {behavior!r}")
        if verdict not in ROW_VERDICTS:
            raise EvidenceError(f"invalid verdict: {verdict!r}")
        if operation_status not in ("completed", "stopped", "unknown", "skipped"):
            raise EvidenceError(f"invalid operation_status: {operation_status!r}")
        key = (case_id, behavior)
        if key in self._row_keys:
            raise EvidenceError(f"duplicate result row: {case_id}:{behavior}")
        if not evidence_refs:
            raise EvidenceError("result row needs at least one evidence ref")
        refs = []
        for ref in evidence_refs:
            if set(ref) != {"path", "sha256"}:
                raise EvidenceError("evidence ref fields must be path/sha256")
            recorded = self._raw_hashes.get(ref["path"])
            if recorded is None:
                raise EvidenceError(f"evidence ref not collected: {ref['path']}")
            if ref["sha256"] != recorded:
                raise EvidenceError(f"evidence ref digest mismatch: {ref['path']}")
            refs.append({"path": ref["path"], "sha256": ref["sha256"]})
        row = {
            "case_id": case_id,
            "harness": case["harness"],
            "behavior": behavior,
            "candidate_id": case["candidate_id"],
            "binary_sha256": case["binary_sha256"],
            "verdict": verdict,
            "expected": expected,
            "observed": observed,
            "operation_status": operation_status,
            "evidence_refs": refs,
            "violations": list(violations),
            "limitations": list(limitations),
        }
        self._row_keys.add(key)
        self._rows.append(row)
        return row

    def manifest(self) -> dict:
        return {
            "schema": SCHEMA_ID,
            "schema_version": SCHEMA_VERSION,
            "package_id": self.package_id,
            "profile": self.profile,
            "synthetic": self.profile == "synthetic",
            "candidate": {
                "id": self.candidate_id,
                "commit": self._commit,
                "dirty": False,
            },
            "binaries": [dict(b) for b in self.binaries],
            "isolation": dict(self.isolation),
            "cases": [dict(c) for c in self.manifest_cases],
            "budget": {"limit_seconds": self.budget_limit, "used_seconds": 0},
            "limits": {"max_events": self.max_events, "max_cases": self.max_cases},
        }

    def finalize(self) -> Path:
        if self._finalized:
            raise EvidenceError("package already finalized")
        manifest = self.manifest()
        results = {
            "schema": SCHEMA_ID,
            "package_id": self.package_id,
            "candidate_id": self.candidate_id,
            "formal": self.profile == "formal",
            "rows": list(self._rows),
            "limitations": [],
            "untested": {"attempts": None, "ingress": None},
        }
        self._write_new(self.root / "manifest.json", json.dumps(manifest, indent=2) + "\n")
        lines = "".join(json.dumps(e, sort_keys=True) + "\n" for e in self._events)
        self._write_new(self.root / "events.jsonl", lines)
        self._write_new(self.root / "results.json", json.dumps(results, indent=2) + "\n")
        self._finalized = True
        return self.root

    @staticmethod
    def _write_new(path: Path, text: str) -> None:
        if path.is_symlink():
            raise EvidenceError(f"refusing symlink target: {path.name}")
        try:
            with path.open("x", encoding="utf-8") as handle:
                handle.write(text)
        except FileExistsError as exc:
            raise EvidenceError(f"refusing to overwrite: {path.name}") from exc
