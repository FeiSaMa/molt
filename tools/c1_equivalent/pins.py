"""Pin seeding, strict export verification and offline E1 diagnosis skeleton.

This module only drives an injected public-CLI callable (defaulting to
``adapters.c1_equivalent.version_cli.invoke``). It never imports the target
package, never opens a transaction endpoint and never dispatches a harness in
this phase. Results are synthetic offline evidence, not C-1 evidence.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from adapters.c1_equivalent import version_cli


def _is_hex64(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def _normalize_sha256(value: object) -> str | None:
    """Accept a bare 64-hex digest or the public CLI's ``sha256:<hex>`` form."""

    if _is_hex64(value):
        return str(value)
    if isinstance(value, str) and value.startswith("sha256:"):
        digest = value[len("sha256:") :]
        if _is_hex64(digest):
            return digest
    return None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


class SeedError(Exception):
    """Structured seed/export failure; never counted as an expected rejection."""

    def __init__(
        self,
        error_code: str,
        stage: str,
        detail: str,
        *,
        verdict: str = "BLOCKED",
        receipt: version_cli.CliReceipt | None = None,
    ) -> None:
        super().__init__(f"{error_code} ({stage}): {detail}")
        self.error_code = error_code
        self.stage = stage
        self.detail = detail
        self.verdict = verdict
        self.receipt = receipt

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "verdict": self.verdict,
            "error_code": self.error_code,
            "stage": self.stage,
            "detail": self.detail,
        }
        if self.receipt is not None:
            data["receipt"] = self.receipt.to_evidence()
            data["receipt_digest"] = self.receipt.canonical_digest()
        return data


@dataclass(frozen=True)
class SeedGrant:
    """Explicit grant for the single first implicit activation in seeding."""

    allow_first_activation: bool
    synthetic: bool = True
    grant_id: str = "s1-offline-seed-grant"


def _validate_grant(grant: object) -> SeedGrant:
    if isinstance(grant, SeedGrant):
        parsed = grant
    elif isinstance(grant, Mapping):
        if "allow_first_activation" not in grant:
            raise SeedError(
                "seed_grant_invalid", "grant", "allow_first_activation is required"
            )
        parsed = SeedGrant(
            allow_first_activation=grant["allow_first_activation"],
            synthetic=grant.get("synthetic", True),
            grant_id=str(grant.get("grant_id", "s1-offline-seed-grant")),
        )
    else:
        raise SeedError("seed_not_authorized", "grant", "seed grant missing")
    if parsed.allow_first_activation is not True:
        raise SeedError(
            "seed_not_authorized", "grant", "allow_first_activation must be true"
        )
    if not parsed.grant_id or not isinstance(parsed.grant_id, str):
        raise SeedError("seed_grant_invalid", "grant", "grant_id must be a string")
    return parsed


def _norm_str(value: object, label: str) -> str:
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    if not isinstance(value, str) or not value:
        raise SeedError("invalid_spec", "spec", f"{label} must be a non-empty string")
    if "\x00" in value:
        raise SeedError("invalid_spec", "spec", f"{label} must not contain NUL")
    return value


@dataclass(frozen=True)
class SeedSpec:
    workspace: str
    kernel: str
    seed_root: str
    manifest: str
    export_root: str
    executable_prefix: tuple[str, ...] | None = None
    env_allowlist: dict[str, str] = field(default_factory=dict)
    deadline_seconds: float | None = None

    def __post_init__(self) -> None:
        for name in ("workspace", "kernel", "seed_root", "manifest", "export_root"):
            object.__setattr__(self, name, _norm_str(getattr(self, name), name))
        if self.executable_prefix is not None:
            prefix = tuple(self.executable_prefix)
            object.__setattr__(
                self, "executable_prefix", tuple(_norm_str(x, "prefix") for x in prefix)
            )
        if not isinstance(self.env_allowlist, Mapping):
            raise SeedError("invalid_spec", "spec", "env_allowlist must be a mapping")
        object.__setattr__(self, "env_allowlist", dict(self.env_allowlist))


@dataclass(frozen=True)
class Pin:
    state_id: str
    snapshot_id: str
    generation: int
    branch: str
    files: dict[str, dict[str, Any]]
    export_root: str
    export_tree: str
    export_parent: str
    active: str
    provenance: Any

    def expected_tree_digest(self) -> str:
        lines = []
        for path in sorted(self.files):
            meta = self.files[path]
            lines.append(f"{path}\0{meta['sha256']}\0{meta['size']}\n")
        return _sha256("".join(lines).encode("utf-8"))


@dataclass(frozen=True)
class IntegrityReceipt:
    verdict: str
    error_code: str | None
    checked: int
    mismatch: tuple[str, ...]
    missing: tuple[str, ...]
    extra: tuple[str, ...]
    rejected: tuple[str, ...]
    tree_digest_sha256: str | None
    expected_tree_digest_sha256: str
    facts: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "error_code": self.error_code,
            "checked": self.checked,
            "mismatch": list(self.mismatch),
            "missing": list(self.missing),
            "extra": list(self.extra),
            "rejected": list(self.rejected),
            "tree_digest_sha256": self.tree_digest_sha256,
            "expected_tree_digest_sha256": self.expected_tree_digest_sha256,
            "facts": dict(self.facts),
        }


def _valid_rel_path(rel: object) -> tuple[str, ...] | None:
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
        return None
    if rel.startswith("/"):
        return None
    parts = tuple(rel.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        return None
    return parts


def _validate_pin_files(pin: Pin) -> dict[str, tuple[str, int]] | None:
    if not isinstance(pin.files, Mapping):
        return None
    expected: dict[str, tuple[str, int]] = {}
    for rel, meta in pin.files.items():
        if _valid_rel_path(rel) is None or not isinstance(meta, Mapping):
            return None
        sha = meta.get("sha256")
        size = meta.get("size")
        if not _is_hex64(sha):
            return None
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            return None
        expected[rel] = (sha, size)
    return expected


def _blocked_integrity(
    reason: str,
    expected_digest: str = "",
    facts: dict[str, Any] | None = None,
) -> IntegrityReceipt:
    merged = {"reason": reason, "checked": 0, "mismatch": [], "missing": [], "extra": []}
    if facts:
        merged.update(facts)
    return IntegrityReceipt(
        verdict="BLOCKED",
        error_code="integrity_check_blocked",
        checked=0,
        mismatch=(),
        missing=(),
        extra=(),
        rejected=(),
        tree_digest_sha256=None,
        expected_tree_digest_sha256=expected_digest,
        facts=merged,
    )


def _failed_integrity(
    *,
    checked: int,
    mismatch: list[str],
    missing: list[str],
    extra: list[str],
    rejected: list[str],
    tree_digest: str,
    expected_digest: str,
) -> IntegrityReceipt:
    facts = {
        "checked": checked,
        "mismatch": list(mismatch),
        "missing": list(missing),
        "extra": list(extra),
        "rejected": list(rejected),
        "tree_digest_sha256": tree_digest,
    }
    return IntegrityReceipt(
        verdict="FAIL",
        error_code="input_unavailable",
        checked=checked,
        mismatch=tuple(mismatch),
        missing=tuple(missing),
        extra=tuple(extra),
        rejected=tuple(rejected),
        tree_digest_sha256=tree_digest,
        expected_tree_digest_sha256=expected_digest,
        facts=facts,
    )


def verify_export(pin: Pin, export_dir: str | os.PathLike[str]) -> IntegrityReceipt:
    """Strictly verify an exported tree against a Pin without following links."""

    expected = _validate_pin_files(pin) if isinstance(pin, Pin) else None
    if expected is None:
        return _blocked_integrity("invalid_pin")
    expected_digest = pin.expected_tree_digest()
    root = Path(export_dir)
    try:
        root_info = os.lstat(root)
    except FileNotFoundError:
        missing = sorted(expected)
        return _failed_integrity(
            checked=0,
            mismatch=[],
            missing=missing,
            extra=[],
            rejected=["<root>"],
            tree_digest=_sha256(b""),
            expected_digest=expected_digest,
        )
    except OSError:
        return _blocked_integrity("root_stat_io", expected_digest)
    if stat.S_ISLNK(root_info.st_mode):
        return _failed_integrity(
            checked=0,
            mismatch=[],
            missing=sorted(expected),
            extra=[],
            rejected=["<root>:symlink"],
            tree_digest=_sha256(b""),
            expected_digest=expected_digest,
        )
    if not stat.S_ISDIR(root_info.st_mode):
        return _failed_integrity(
            checked=0,
            mismatch=[],
            missing=sorted(expected),
            extra=[],
            rejected=["<root>:not_directory"],
            tree_digest=_sha256(b""),
            expected_digest=expected_digest,
        )

    actual: dict[str, tuple[str, int]] = {}
    rejected: list[str] = []
    seen_dirs: set[str] = set()
    stack: list[tuple[Path, str]] = [(root, "")]
    try:
        while stack:
            directory, prefix = stack.pop()
            with os.scandir(directory) as entries:
                items = list(entries)
            for entry in items:
                rel = f"{prefix}{entry.name}"
                if _valid_rel_path(rel) is None:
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
    except OSError as exc:
        return _blocked_integrity(f"walk_io:{type(exc).__name__}", expected_digest)

    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    allowed_dirs: set[str] = set()
    for rel in expected:
        parts = rel.split("/")
        for index in range(1, len(parts)):
            allowed_dirs.add("/".join(parts[:index]))
    for directory in sorted(seen_dirs - allowed_dirs):
        extra.append(f"{directory}/")
    mismatch: list[str] = []
    for item in rejected:
        rel, _, kind = item.partition(":")
        if rel.startswith("<"):
            continue
        if rel in expected:
            if rel not in missing:
                missing.append(rel)
            mismatch.append(f"{rel}:{kind or 'rejected'}")
        else:
            extra.append(item)
    missing = sorted(set(missing))
    extra = sorted(set(extra))
    for rel in sorted(set(expected) & set(actual)):
        exp_sha, exp_size = expected[rel]
        act_sha, act_size = actual[rel]
        if act_size != exp_size:
            mismatch.append(f"{rel}:size")
        if act_sha != exp_sha:
            mismatch.append(f"{rel}:sha256")
    tree_digest = _sha256(
        "".join(
            f"{path}\0{actual[path][0]}\0{actual[path][1]}\n"
            for path in sorted(actual)
        ).encode("utf-8")
    )
    checked = len(actual) + len(rejected)
    if missing or extra or mismatch or rejected:
        return _failed_integrity(
            checked=checked,
            mismatch=sorted(set(mismatch)),
            missing=missing,
            extra=extra,
            rejected=sorted(set(rejected)),
            tree_digest=tree_digest,
            expected_digest=expected_digest,
        )
    return IntegrityReceipt(
        verdict="PASS",
        error_code=None,
        checked=checked,
        mismatch=(),
        missing=(),
        extra=(),
        rejected=(),
        tree_digest_sha256=tree_digest,
        expected_tree_digest_sha256=expected_digest,
        facts={
            "checked": checked,
            "mismatch": [],
            "missing": [],
            "extra": [],
            "rejected": [],
            "tree_digest_sha256": tree_digest,
        },
    )


check_pin = verify_export


def _unique_json(raw: bytes, stage: str) -> dict[str, Any]:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in items:
            if key in out:
                raise SeedError("receipt_parse_error", stage, f"duplicate key {key!r}")
            out[key] = value
        return out

    try:
        text = raw.decode("utf-8")
        value = json.loads(text, object_pairs_hook=pairs)
    except SeedError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SeedError("receipt_parse_error", stage, str(exc)) from exc
    if not isinstance(value, dict):
        raise SeedError("receipt_parse_error", stage, "JSON object required")
    return value


def _require_cli_receipt(value: object, stage: str) -> version_cli.CliReceipt:
    required = (
        "argv",
        "cwd",
        "env_allowlist",
        "exit_code",
        "signal",
        "stdout",
        "stderr",
        "timed_out",
        "duration_ms",
    )
    if any(not hasattr(value, name) for name in required):
        raise SeedError("cli_contract_error", stage, "receipt missing fields")
    receipt = value
    if getattr(receipt, "timed_out", False):
        raise SeedError("cli_timeout", stage, "CLI timed out", receipt=receipt)
    error = getattr(receipt, "error", None)
    if error:
        raise SeedError("cli_launch_failed", stage, str(error), receipt=receipt)
    if receipt.signal is not None or receipt.exit_code != 0:
        raise SeedError(
            "cli_failed",
            stage,
            f"exit_code={receipt.exit_code} signal={receipt.signal}",
            verdict="FAIL",
            receipt=receipt,
        )
    return receipt


def _run_cli(
    cli: Callable[[list[str]], version_cli.CliReceipt],
    spec: SeedSpec,
    stage: str,
    args: Sequence[str],
) -> tuple[dict[str, Any], version_cli.CliReceipt]:
    try:
        argv = version_cli.build_version_argv(
            spec.workspace, *args, executable_prefix=spec.executable_prefix
        )
    except version_cli.CliArgumentError as exc:
        raise SeedError("invalid_cli_argv", stage, str(exc)) from exc
    try:
        raw = cli(argv)
    except Exception as exc:  # injected callable failure
        raise SeedError("cli_exception", stage, f"{type(exc).__name__}: {exc}") from exc
    receipt = _require_cli_receipt(raw, stage)
    payload = _unique_json(receipt.stdout, stage)
    return payload, receipt


def _check_outside_private_dir(
    path_text: str, workspace_text: str, label: str, *, create: bool
) -> Path:
    path = Path(path_text)
    if path.is_symlink():
        raise SeedError("invalid_private_dir", label, "must not be a symlink")
    resolved_ws = Path(workspace_text).resolve()
    resolved_path = path.resolve()
    if (
        resolved_path == resolved_ws
        or resolved_path.is_relative_to(resolved_ws)
        or resolved_ws.is_relative_to(resolved_path)
    ):
        raise SeedError("invalid_private_dir", label, "must be disjoint from workspace")
    if not path.exists():
        if not create:
            raise SeedError("invalid_private_dir", label, "does not exist")
        try:
            path.mkdir(mode=0o700)
        except OSError as exc:
            raise SeedError(
                "invalid_private_dir", label, f"cannot create: {exc}"
            ) from exc
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise SeedError("invalid_private_dir", label, "must be a directory")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise SeedError("invalid_private_dir", label, "directories must be mode 0700")
    return path


def default_cli(
    spec: SeedSpec,
) -> Callable[[list[str]], version_cli.CliReceipt]:
    def call(argv: list[str]) -> version_cli.CliReceipt:
        return version_cli.invoke(
            spec.workspace,
            argv,
            deadline_seconds=spec.deadline_seconds,
            env_allowlist=spec.env_allowlist,
            executable_prefix=spec.executable_prefix,
        )

    return call


def _validate_files_payload(payload: dict[str, Any], stage: str) -> dict[str, dict[str, Any]]:
    raw_files = payload.get("files")
    if not isinstance(raw_files, Mapping):
        raise SeedError("receipt_parse_error", stage, "files mapping required")
    files: dict[str, dict[str, Any]] = {}
    for rel, meta in raw_files.items():
        if _valid_rel_path(rel) is None:
            raise SeedError("receipt_parse_error", stage, f"unsafe path {rel!r}")
        if not isinstance(meta, Mapping):
            raise SeedError("receipt_parse_error", stage, "file metadata must be object")
        sha = _normalize_sha256(meta.get("sha256"))
        size = meta.get("size")
        if sha is None:
            raise SeedError("receipt_parse_error", stage, f"bad sha256 for {rel}")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise SeedError("receipt_parse_error", stage, f"bad size for {rel}")
        files[rel] = {"sha256": sha, "size": size}
    return files


def seed_export(
    spec: SeedSpec,
    cli: Callable[[list[str]], version_cli.CliReceipt],
    seed_grant: SeedGrant | Mapping[str, Any] | None,
) -> Pin:
    """Seed A through public CLI commands and return its verified Pin.

    Command order: init --synthetic, commit-files (implicit first activation
    under the explicit grant), status, show -- A, export --into X -- A.
    """

    if not isinstance(spec, SeedSpec):
        raise SeedError("invalid_spec", "spec", "SeedSpec required")
    _validate_grant(seed_grant)
    if not callable(cli):
        raise SeedError("invalid_cli", "spec", "cli callable required")

    _run_cli(
        cli,
        spec,
        "init",
        ("init", "--kernel", spec.kernel, "--synthetic"),
    )
    _run_cli(
        cli,
        spec,
        "commit",
        (
            "commit-files",
            "--root",
            spec.seed_root,
            "--manifest",
            spec.manifest,
            "--expect-generation",
            "0",
            "--include-request-id",
        ),
    )
    status, _ = _run_cli(cli, spec, "status", ("status",))
    for key in ("state_id", "provenance", "generation", "branches", "active", "pending_request"):
        if key not in status:
            raise SeedError("receipt_parse_error", "status", f"missing field {key}")
    state_id = status["state_id"]
    provenance = status["provenance"]
    generation = status["generation"]
    branches = status["branches"]
    active = status["active"]
    if not isinstance(state_id, str) or not state_id.strip():
        raise SeedError("receipt_parse_error", "status", "invalid state_id")
    if provenance is None:
        raise SeedError("receipt_parse_error", "status", "provenance missing")
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise SeedError("receipt_parse_error", "status", "generation must be >= 1")
    if not isinstance(branches, Mapping) or not isinstance(branches.get("main"), str):
        raise SeedError("receipt_parse_error", "status", "branches.main required")
    if not isinstance(active, str) or not active:
        raise SeedError("receipt_parse_error", "status", "active snapshot required")
    if status["pending_request"] is not None:
        raise SeedError("receipt_parse_error", "status", "pending_request must be null")
    main_head = branches["main"]
    if not main_head or active != main_head:
        raise SeedError("receipt_parse_error", "status", "active must equal branches.main")
    snapshot_a = active

    shown, _ = _run_cli(cli, spec, "show", ("show", "--", snapshot_a))
    if "snapshot" in shown and shown["snapshot"] != snapshot_a:
        raise SeedError("receipt_parse_error", "show", "snapshot mismatch")
    files = _validate_files_payload(shown, "show")

    export_parent = _check_outside_private_dir(
        spec.export_root, spec.workspace, "export", create=True
    )
    exported, _ = _run_cli(
        cli,
        spec,
        "export",
        ("export", "--into", str(export_parent), "--", snapshot_a),
    )
    if exported.get("snapshot") != snapshot_a:
        raise SeedError("receipt_parse_error", "export", "snapshot mismatch")
    tree_value = exported.get("tree")
    if not isinstance(tree_value, str) or not tree_value:
        raise SeedError("receipt_parse_error", "export", "tree path required")
    tree_path = Path(tree_value)
    try:
        tree_info = os.lstat(tree_path)
    except OSError as exc:
        raise SeedError("export_tree_missing", "export", str(exc)) from exc
    if stat.S_ISLNK(tree_info.st_mode) or not stat.S_ISDIR(tree_info.st_mode):
        raise SeedError("export_tree_invalid", "export", "tree must be a real directory")
    resolved_tree = tree_path.resolve()
    if not resolved_tree.is_relative_to(export_parent.resolve()):
        raise SeedError("export_tree_invalid", "export", "tree must be inside export target")

    pin = Pin(
        state_id=state_id,
        snapshot_id=snapshot_a,
        generation=generation,
        branch="main",
        files=files,
        export_root=str(resolved_tree),
        export_tree=str(resolved_tree),
        export_parent=str(export_parent.resolve()),
        active=active,
        provenance=provenance,
    )
    verification = verify_export(pin, resolved_tree)
    if verification.verdict != "PASS":
        raise SeedError(
            "seed_export_integrity_failed",
            "seed-verify",
            f"exported tree did not verify: {verification.error_code}",
            verdict=verification.verdict,
        )
    return pin


def _cli_payload(receipt: version_cli.CliReceipt) -> bytes:
    meta = receipt.to_evidence()
    return (
        _canonical_json(meta)
        + b"\n--stdout--\n"
        + bytes(receipt.stdout)
        + b"\n--stderr--\n"
        + bytes(receipt.stderr)
        + b"\n"
    )


def _integrity_payload(receipt: IntegrityReceipt, pin: Pin) -> bytes:
    data = {
        "snapshot_id": pin.snapshot_id,
        "state_id": pin.state_id,
        "receipt": receipt.to_dict(),
    }
    return _canonical_json(data) + b"\n"


def _placeholder_ref(label: str, payload: bytes) -> dict[str, str]:
    safe = "".join(ch if ch.isalnum() or ch in "_.-" else "-" for ch in label)
    return {"path": f"raw/{safe}.log", "sha256": _sha256(payload)}


def _record_raw(
    sink: Any,
    case_id: str,
    *,
    label: str,
    payload: bytes,
    role: str,
    phase: str,
    kind: str,
    behavior: str = "E1",
) -> dict[str, str]:
    if sink is None:
        return _placeholder_ref(label, payload)
    event = sink.append_event(
        case_id,
        role=role,
        phase=phase,
        kind=kind,
        raw_data=payload,
        raw_name=label,
        behavior=behavior,
    )
    return {"path": event["raw_ref"], "sha256": event["raw_sha256"]}


@dataclass(frozen=True)
class E1Spec:
    seed: SeedSpec
    private_parent: str
    seed_grant: SeedGrant | Mapping[str, Any] | None = None
    variant: str = "missing"
    harness: str = "opencode"
    task_class: str = "T1"
    case_id: str = "e1"

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "private_parent", _norm_str(self.private_parent, "private_parent")
        )


def _copy_tree(src: Path, dst: Path) -> None:
    """Copy a verified tree into a fresh private directory, refusing links."""

    dst.mkdir(mode=0o700)
    stack: list[tuple[Path, Path]] = [(src, dst)]
    while stack:
        source_dir, target_dir = stack.pop()
        with os.scandir(source_dir) as entries:
            items = list(entries)
        for entry in items:
            info = entry.stat(follow_symlinks=False)
            target = target_dir / entry.name
            if stat.S_ISDIR(info.st_mode):
                target.mkdir(mode=0o700)
                stack.append((Path(entry.path), target))
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                with open(entry.path, "rb") as reader:
                    chunks = []
                    while True:
                        chunk = reader.read(65536)
                        if not chunk:
                            break
                        chunks.append(chunk)
                data = b"".join(chunks)
                with open(target, "xb") as writer:
                    writer.write(data)
                os.chmod(target, 0o600)
            else:
                raise OSError(f"refusing unsafe source entry: {entry.name}")


def _blocked_observations(
    spec: E1Spec,
    refs: list[dict[str, str]],
    reason: str,
    receipt: IntegrityReceipt | None = None,
    pin: Pin | None = None,
) -> dict[str, Any]:
    receipts: dict[str, Any] = {}
    if receipt is not None:
        receipts["integrity_receipt"] = receipt.to_dict()
    observations: dict[str, Any] = {
        "harness": spec.harness,
        "task_class": spec.task_class,
        "operation_status": "completed",
        "observed": {"preflight_error": reason},
        "evidence_refs": refs or [_placeholder_ref("empty", b"")],
        "receipts": receipts,
        "provenance": {"synthetic": True, "formal": False},
    }
    if pin is not None:
        observations["observed"]["state_id"] = pin.state_id
    return observations


def run_e1(
    spec: E1Spec,
    cli: Callable[[list[str]], version_cli.CliReceipt],
    sink: Any | None = None,
) -> dict[str, Any]:
    """Run an offline E1 variant and return evaluator observations.

    ``variant`` is ``missing``, ``tampered`` or ``control``. Seed or
    export-integrity failures before the intentional mutation are reported as
    preflight-blocked observations and never counted as the expected rejection.
    """

    if not isinstance(spec, E1Spec):
        raise SeedError("invalid_spec", "run-e1", "E1Spec required")
    if spec.variant not in ("missing", "tampered", "control"):
        raise SeedError("invalid_spec", "run-e1", f"unknown variant {spec.variant!r}")
    if not callable(cli):
        raise SeedError("invalid_cli", "run-e1", "cli callable required")

    refs: list[dict[str, str]] = []
    call_index = 0

    def recording_cli(argv: list[str]) -> version_cli.CliReceipt:
        nonlocal call_index
        call_index += 1
        receipt = cli(argv)
        if isinstance(receipt, version_cli.CliReceipt) or all(
            hasattr(receipt, name)
            for name in ("stdout", "stderr", "exit_code", "signal", "timed_out")
        ):
            payload = _cli_payload(receipt)
            refs.append(
                _record_raw(
                    sink,
                    spec.case_id,
                    label=f"cli-{call_index:02d}",
                    payload=payload,
                    role="caller",
                    phase="setup",
                    kind="response",
                )
            )
        return receipt

    try:
        pin = seed_export(spec.seed, recording_cli, spec.seed_grant)
    except SeedError as exc:
        if exc.receipt is not None and not refs:
            payload = _cli_payload(exc.receipt)
            refs.append(
                _record_raw(
                    sink,
                    spec.case_id,
                    label="cli-failure",
                    payload=payload,
                    role="caller",
                    phase="setup",
                    kind="fault",
                )
            )
        return _blocked_observations(spec, refs, f"seed:{exc.error_code}")

    baseline = verify_export(pin, pin.export_root)
    baseline_payload = _integrity_payload(baseline, pin)
    refs.append(
        _record_raw(
            sink,
            spec.case_id,
            label="integrity-baseline",
            payload=baseline_payload,
            role="observer",
            phase="setup",
            kind="response" if baseline.verdict == "PASS" else "fault",
        )
    )
    if baseline.verdict != "PASS":
        return _blocked_observations(
            spec, refs, f"seed_export:{baseline.error_code}", baseline, pin
        )

    try:
        private_parent = _check_outside_private_dir(
            spec.private_parent, spec.seed.workspace, "private-parent", create=True
        )
        copy_holder = Path(
            tempfile.mkdtemp(prefix="e1-copy-", dir=str(private_parent))
        )
        os.chmod(copy_holder, 0o700)
        copy_root = copy_holder / "tree"
        _copy_tree(Path(pin.export_root), copy_root)
    except (OSError, SeedError) as exc:
        code = exc.error_code if isinstance(exc, SeedError) else "copy_failed"
        return _blocked_observations(spec, refs, f"private_copy:{code}", baseline, pin)

    control = verify_export(pin, copy_root)
    control_payload = _integrity_payload(control, pin)
    refs.append(
        _record_raw(
            sink,
            spec.case_id,
            label="integrity-control",
            payload=control_payload,
            role="observer",
            phase="setup",
            kind="response" if control.verdict == "PASS" else "fault",
        )
    )
    if control.verdict != "PASS":
        return _blocked_observations(
            spec, refs, f"control_copy:{control.error_code}", control, pin
        )

    if spec.variant == "control":
        return {
            "harness": spec.harness,
            "task_class": spec.task_class,
            "operation_status": "completed",
            "observed": {
                "variant": "control",
                "integrity_verdict": "PASS",
                "boundary_marker": "dispatch_boundary_reached",
                "selected_snapshot": pin.snapshot_id,
                "dispatch_count": 0,
                "write_count": 0,
            },
            "evidence_refs": refs,
            "receipts": {"integrity_receipt": control.to_dict()},
            "provenance": {"synthetic": True, "formal": False},
        }

    try:
        if spec.variant == "missing":
            target_rel = sorted(pin.files)[0] if pin.files else None
            if target_rel is None:
                return _blocked_observations(
                    spec, refs, "missing_variant:empty_export", control, pin
                )
            target = copy_root / Path(*target_rel.split("/"))
            info = os.lstat(target)
            if not stat.S_ISREG(info.st_mode):
                return _blocked_observations(
                    spec, refs, "missing_variant:not_regular", control, pin
                )
            os.unlink(target)
        else:
            candidates = [rel for rel in sorted(pin.files) if pin.files[rel]["size"] >= 1]
            if not candidates:
                return _blocked_observations(
                    spec, refs, "tampered_variant:no_nonempty_file", control, pin
                )
            target_rel = candidates[0]
            target = copy_root / Path(*target_rel.split("/"))
            info = os.lstat(target)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return _blocked_observations(
                    spec, refs, "tampered_variant:unsafe_target", control, pin
                )
            with open(target, "r+b") as handle:
                first = handle.read(1)
                if len(first) != 1:
                    return _blocked_observations(
                        spec, refs, "tampered_variant:empty_read", control, pin
                    )
                handle.seek(0)
                handle.write(bytes([first[0] ^ 0x01]))
                handle.flush()
                os.fsync(handle.fileno())
    except OSError as exc:
        return _blocked_observations(
            spec, refs, f"mutation_io:{type(exc).__name__}", control, pin
        )

    receipt = verify_export(pin, copy_root)
    receipt_payload = _integrity_payload(receipt, pin)
    refs.append(
        _record_raw(
            sink,
            spec.case_id,
            label=f"integrity-{spec.variant}",
            payload=receipt_payload,
            role="observer",
            phase="error",
            kind="fault" if receipt.verdict != "PASS" else "response",
        )
    )
    if receipt.verdict != "FAIL" or receipt.error_code != "input_unavailable":
        return _blocked_observations(
            spec, refs, f"unexpected_verification:{receipt.verdict}", receipt, pin
        )

    return {
        "harness": spec.harness,
        "task_class": spec.task_class,
        "operation_status": "completed",
        "observed": {
            "error_code": receipt.error_code,
            "selected_snapshot": None,
            "dispatch_count": 0,
            "write_count": 0,
            "variant": spec.variant,
            "integrity_verdict": receipt.verdict,
            "integrity_checked": receipt.checked,
        },
        "evidence_refs": refs,
        "receipts": {"integrity_receipt": receipt.to_dict()},
        "provenance": {"synthetic": True, "formal": False},
    }


__all__ = [
    "E1Spec",
    "IntegrityReceipt",
    "Pin",
    "SeedError",
    "SeedGrant",
    "SeedSpec",
    "check_pin",
    "default_cli",
    "run_e1",
    "seed_export",
    "verify_export",
]
