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
import re
import stat
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from adapters.c1_equivalent import version_cli

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK
_REQUEST_ID = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}"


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
        request_id: str | None = None,
    ) -> None:
        super().__init__(f"{error_code} ({stage}): {detail}")
        self.error_code = error_code
        self.stage = stage
        self.detail = detail
        self.verdict = verdict
        self.receipt = receipt
        self.request_id = request_id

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
        if self.error_code == "seed_commit_unknown":
            data.update(operation_status="unknown", request_id=self.request_id)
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
    if parsed.synthetic is not True:
        raise SeedError("seed_not_authorized", "grant", "synthetic seed grant required")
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


class _UnsafeDirectory(OSError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _identity(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)


def _stamp(info: os.stat_result) -> tuple[int, int, int]:
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def _checked_open(
    parent: int, name: str, expected: os.stat_result, flags: int, *, unlinked: bool = False
) -> Iterator[int]:
    directory = bool(flags & os.O_DIRECTORY)
    is_expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not is_expected_type(expected.st_mode) or (not directory and expected.st_nlink != 1):
        raise OSError(f"unsafe entry: {name}")
    fd = os.open(name, flags, dir_fd=parent)
    try:
        opened = os.fstat(fd)
        if _identity(opened) != _identity(expected) or (not directory and opened.st_nlink != 1):
            raise OSError(f"entry replaced before open: {name}")
        yield fd
        if not unlinked:
            linked = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if _identity(linked) != _identity(opened) or (not directory and linked.st_nlink != 1):
                raise OSError(f"entry replaced during use: {name}")
    finally:
        os.close(fd)


@contextmanager
def _open_directory(path: Path) -> Iterator[int]:
    """Keep each component anchored until use ends and reject symlink ancestors."""

    path = path.absolute()
    with ExitStack() as stack:
        fd = os.open(path.anchor, _DIR_FLAGS)
        stack.callback(os.close, fd)
        for name in path.parts[1:]:
            if name == "..":
                raise _UnsafeDirectory("unsafe_path")
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError as exc:
                raise _UnsafeDirectory("missing") from exc
            if stat.S_ISLNK(info.st_mode):
                raise _UnsafeDirectory("symlink")
            if not stat.S_ISDIR(info.st_mode):
                raise _UnsafeDirectory("not_directory")
            fd = stack.enter_context(_checked_open(fd, name, info, _DIR_FLAGS))
        yield fd


@contextmanager
def _open_regular(path: Path) -> Iterator[int]:
    with _open_directory(path.parent) as parent:
        info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        with _checked_open(parent, path.name, info, os.O_RDONLY | _FILE_FLAGS) as fd:
            yield fd


def _measure_file(
    fd: int, copy_to: BinaryIO | None = None, *, limit: int | None = None
) -> tuple[str, int]:
    before = os.fstat(fd)
    digest = hashlib.sha256()
    size = 0
    while chunk := os.read(fd, 65536):
        size += len(chunk)
        if limit is not None and size > limit:
            raise OSError("file exceeds size limit")
        digest.update(chunk)
        if copy_to is not None:
            copy_to.write(chunk)
    if size != before.st_size or _stamp(os.fstat(fd)) != _stamp(before):
        raise OSError("file changed while reading")
    return digest.hexdigest(), size


def _walk_tree(
    directory: int,
    prefix: str,
    actual: dict[str, tuple[str, int]],
    rejected: list[str],
    seen_dirs: set[str],
    *,
    copy_to: int | None = None,
) -> None:
    before = os.fstat(directory)
    with os.scandir(directory) as entries:
        for entry in entries:
            name = entry.name
            rel = f"{prefix}{name}"
            if _valid_rel_path(rel) is None:
                rejected.append(f"{rel}:unsafe_name")
                continue
            info = entry.stat(follow_symlinks=False)
            mode = info.st_mode
            if stat.S_ISLNK(mode):
                rejected.append(f"{rel}:symlink")
            elif stat.S_ISDIR(mode):
                seen_dirs.add(rel)
                with ExitStack() as stack:
                    child = stack.enter_context(_checked_open(directory, name, info, _DIR_FLAGS))
                    child_copy = None
                    if copy_to is not None:
                        os.mkdir(name, mode=0o700, dir_fd=copy_to)
                        child_info = os.stat(name, dir_fd=copy_to, follow_symlinks=False)
                        child_copy = stack.enter_context(
                            _checked_open(copy_to, name, child_info, _DIR_FLAGS)
                        )
                    _walk_tree(child, rel + "/", actual, rejected, seen_dirs, copy_to=child_copy)
            elif stat.S_ISREG(mode):
                if info.st_nlink != 1:
                    rejected.append(f"{rel}:hardlink")
                    continue
                with _checked_open(directory, name, info, os.O_RDONLY | _FILE_FLAGS) as fd:
                    if copy_to is None:
                        actual[rel] = _measure_file(fd)
                    else:
                        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _FILE_FLAGS
                        with os.fdopen(os.open(name, flags, 0o600, dir_fd=copy_to), "wb") as out:
                            actual[rel] = _measure_file(fd, out)
            else:
                rejected.append(f"{rel}:special_file")
    if _stamp(os.fstat(directory)) != _stamp(before):
        raise OSError("directory changed during scan")


def verify_export(pin: Pin, export_dir: str | os.PathLike[str]) -> IntegrityReceipt:
    """Strictly verify a pinned tree using directory and file descriptors."""

    expected = _validate_pin_files(pin) if isinstance(pin, Pin) else None
    if expected is None:
        return _blocked_integrity("invalid_pin")
    expected_digest = pin.expected_tree_digest()
    actual: dict[str, tuple[str, int]] = {}
    rejected: list[str] = []
    seen_dirs: set[str] = set()
    try:
        with _open_directory(Path(export_dir)) as root:
            _walk_tree(root, "", actual, rejected, seen_dirs)
    except _UnsafeDirectory as exc:
        return _failed_integrity(
            checked=0,
            mismatch=[],
            missing=sorted(expected),
            extra=[],
            rejected=["<root>" if exc.reason == "missing" else f"<root>:{exc.reason}"],
            tree_digest=_sha256(b""),
            expected_digest=expected_digest,
        )
    except (OSError, RecursionError) as exc:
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
        rel, _, kind = item.rpartition(":")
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
    if stage == "commit" and receipt.signal is None and receipt.exit_code == 4:
        stderr = receipt.stderr.decode("utf-8", errors="replace").strip()
        match = re.fullmatch(
            rf"error: (?:request ({_REQUEST_ID}) needs recovery|"
            rf"pending request ({_REQUEST_ID}); query request-status or run recover)",
            stderr,
        )
        raise SeedError(
            "seed_commit_unknown",
            stage,
            "exit_code=4; stop before any further CLI call",
            receipt=receipt,
            request_id=(match.group(1) or match.group(2)) if match else None,
        )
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
    try:
        payload = _unique_json(receipt.stdout, stage)
    except SeedError as exc:
        exc.receipt = receipt
        raise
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


def _seed_file_table(spec: SeedSpec) -> dict[str, dict[str, Any]]:
    """Measure the manifest and listed seed bytes before the single commit."""

    # The public managed-file CLI caps each input at 256 KiB and the tree at 2 MiB.
    max_file = 256 * 1024
    try:
        with _open_regular(Path(spec.manifest)) as fd:
            before = os.fstat(fd)
            with os.fdopen(fd, "rb", closefd=False) as handle:
                raw = handle.read(max_file + 1)
            if len(raw) > max_file or len(raw) != before.st_size:
                raise ValueError("invalid manifest size")
            if _stamp(os.fstat(fd)) != _stamp(before):
                raise ValueError("manifest changed while reading")
        paths = json.loads(raw)
        if not isinstance(paths, list) or len(paths) > 64:
            raise ValueError("manifest must be a JSON array of managed paths")
        files: dict[str, dict[str, Any]] = {}
        total = 0
        with _open_directory(Path(spec.seed_root)) as root:
            for path in paths:
                parts = _valid_rel_path(path)
                if parts is None or path in files:
                    raise ValueError("unsafe or duplicate manifest path")
                with ExitStack() as stack:
                    parent = root
                    for part in parts[:-1]:
                        info = os.stat(part, dir_fd=parent, follow_symlinks=False)
                        parent = stack.enter_context(_checked_open(parent, part, info, _DIR_FLAGS))
                    name = parts[-1]
                    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                    fd = stack.enter_context(_checked_open(parent, name, info, os.O_RDONLY | _FILE_FLAGS))
                    digest, size = _measure_file(fd, limit=max_file)
                total += size
                if total > 2 * 1024 * 1024:
                    raise ValueError("seed tree exceeds size limit")
                files[path] = {"sha256": digest, "size": size}
    except (OSError, ValueError, RecursionError) as exc:
        raise SeedError("invalid_seed_inputs", "seed-capture", str(exc)) from exc
    return files


def _prefixed_digest(value: object) -> bool:
    return isinstance(value, str) and value.startswith("sha256:") and _is_hex64(value[7:])


def _is_generation(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _require_receipt_fact(
    condition: bool, stage: str, detail: str, receipt: version_cli.CliReceipt
) -> None:
    if not condition:
        raise SeedError("receipt_parse_error", stage, detail, receipt=receipt)


def seed_export(
    spec: SeedSpec,
    cli: Callable[[list[str]], version_cli.CliReceipt],
    seed_grant: SeedGrant | Mapping[str, Any] | None,
) -> Pin:
    """Bind a verified synthetic seed to its first activation and export."""

    if not isinstance(spec, SeedSpec):
        raise SeedError("invalid_spec", "spec", "SeedSpec required")
    _validate_grant(seed_grant)
    if not callable(cli):
        raise SeedError("invalid_cli", "spec", "cli callable required")

    workspace = Path(spec.workspace).resolve()
    initialized, init_receipt = _run_cli(
        cli, spec, "init", ("init", "--kernel", spec.kernel, "--synthetic")
    )
    _require_receipt_fact(
        initialized.get("workspace") == str(workspace)
        and initialized.get("state") == str(workspace / "state")
        and initialized.get("provenance") == "synthetic",
        "init", "expected the requested workspace, its state path and synthetic provenance", init_receipt,
    )
    ready, ready_receipt = _run_cli(cli, spec, "ready", ("status",))
    state_id = ready.get("state_id")
    _require_receipt_fact(
        _prefixed_digest(state_id)
        and ready.get("provenance") == "synthetic"
        and _is_generation(ready.get("generation"), 0)
        and ready.get("branches") == {}
        and all(key in ready and ready[key] is None for key in ("active", "current", "last_event", "pending_request")),
        "ready", "expected an empty synthetic state with a valid state_id", ready_receipt,
    )
    files = _seed_file_table(spec)
    committed, commit_receipt = _run_cli(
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
    current = committed.get("current")
    snapshot_a = committed.get("snapshot")
    event = committed.get("event")
    request_id = committed.get("request_id")
    _require_receipt_fact(
        committed.get("changed") is True
        and isinstance(request_id, str) and re.fullmatch(_REQUEST_ID, request_id) is not None
        and isinstance(current, dict) and _is_generation(current.get("generation"), 1)
        and _is_hex64(snapshot_a) and _prefixed_digest(event),
        "commit", "expected a first changed commit with snapshot, event and request_id", commit_receipt,
    )

    status, status_receipt = _run_cli(cli, spec, "status", ("status",))
    status_current = status.get("current")
    branches = status.get("branches")
    _require_receipt_fact(
        status.get("state_id") == state_id
        and status.get("provenance") == "synthetic"
        and _is_generation(status.get("generation"), 1)
        and isinstance(status_current, dict)
        and _is_generation(status_current.get("generation"), 1)
        and status_current == current
        and status.get("last_event") == event
        and isinstance(branches, dict) and branches.get("main") == snapshot_a
        and status.get("active") == snapshot_a
        and "pending_request" in status and status["pending_request"] is None,
        "status", "state, first commit, active snapshot or event disagrees with previous receipts", status_receipt,
    )

    shown, show_receipt = _run_cli(cli, spec, "show", ("show", "--", snapshot_a))
    descriptor = shown.get("descriptor")
    _require_receipt_fact(
        shown.get("snapshot") == snapshot_a and isinstance(descriptor, dict),
        "show", "snapshot and descriptor must identify the first commit", show_receipt,
    )
    try:
        top_files = _validate_files_payload(shown, "show")
        descriptor_files = _validate_files_payload(descriptor, "show")
    except SeedError as exc:
        exc.receipt = show_receipt
        raise
    _require_receipt_fact(
        top_files == descriptor_files == files,
        "show", "both file tables must match the independently measured seed", show_receipt,
    )

    export_parent = _check_outside_private_dir(
        spec.export_root, spec.workspace, "export", create=True
    )
    exported, export_receipt = _run_cli(
        cli,
        spec,
        "export",
        ("export", "--into", str(export_parent), "--", snapshot_a),
    )
    tree_value = exported.get("tree")
    _require_receipt_fact(
        exported.get("snapshot") == snapshot_a
        and isinstance(tree_value, str) and bool(tree_value) and "\x00" not in tree_value,
        "export", "snapshot mismatch or tree path missing", export_receipt,
    )
    tree_path = Path(tree_value).absolute()
    export_parent = export_parent.absolute()
    if tree_path == export_parent or not tree_path.is_relative_to(export_parent) or ".." in tree_path.parts:
        raise SeedError(
            "export_tree_invalid", "export", "tree must be inside export target", receipt=export_receipt,
        )
    pin = Pin(
        state_id=state_id,
        snapshot_id=snapshot_a,
        generation=1,
        branch="main",
        files=files,
        export_root=str(tree_path),
        export_tree=str(tree_path),
        export_parent=str(export_parent),
        active=snapshot_a,
        provenance="synthetic",
    )
    verification = verify_export(pin, tree_path)
    if verification.verdict != "PASS":
        raise SeedError(
            "seed_export_integrity_failed",
            "seed-verify",
            f"exported tree did not verify: {verification.to_dict()}",
            verdict=verification.verdict,
            receipt=export_receipt,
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

    rejected: list[str] = []
    with _open_directory(src) as source, _open_directory(dst.parent) as parent:
        os.mkdir(dst.name, mode=0o700, dir_fd=parent)
        info = os.stat(dst.name, dir_fd=parent, follow_symlinks=False)
        with _checked_open(parent, dst.name, info, _DIR_FLAGS) as target:
            _walk_tree(source, "", {}, rejected, set(), copy_to=target)
    if rejected:
        raise OSError(f"refusing unsafe source entries: {rejected}")


def _mutate_copy(copy_root: Path, pin: Pin, target_rel: str, variant: str) -> None:
    target = copy_root / target_rel
    expected = pin.files[target_rel]
    missing = variant == "missing"
    flags = os.O_RDONLY if missing else os.O_RDWR
    with _open_directory(target.parent) as parent:
        info = os.stat(target.name, dir_fd=parent, follow_symlinks=False)
        with _checked_open(parent, target.name, info, flags | _FILE_FLAGS, unlinked=missing) as fd:
            if _measure_file(fd, limit=expected["size"]) != (expected["sha256"], expected["size"]):
                raise OSError("mutation target differs from the verified control")
            linked = os.stat(target.name, dir_fd=parent, follow_symlinks=False)
            if _identity(linked) != _identity(info) or linked.st_nlink != 1:
                raise OSError("mutation target was replaced")
            if missing:
                os.unlink(target.name, dir_fd=parent)
                if os.fstat(fd).st_nlink != 0:
                    raise OSError("did not unlink the checked file")
            else:
                first = os.pread(fd, 1, 0)
                if not first:
                    raise OSError("mutation target is empty")
                replacement = bytes([first[0] ^ 1])
                if os.pwrite(fd, replacement, 0) != 1:
                    raise OSError("short mutation write")
                os.fsync(fd)
                if os.pread(fd, 1, 0) != replacement or os.fstat(fd).st_size != expected["size"]:
                    raise OSError("could not confirm equal-length mutation")


def _matches_e1_rejection(receipt: IntegrityReceipt, variant: str, target: str) -> bool:
    if receipt.verdict != "FAIL" or receipt.error_code != "input_unavailable":
        return False
    if receipt.extra or receipt.rejected:
        return False
    if variant == "missing":
        return receipt.missing == (target,) and not receipt.mismatch
    return not receipt.missing and receipt.mismatch == (f"{target}:sha256",)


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
        "case_id": spec.case_id,
        "variant": spec.variant,
        "operation_status": "completed",
        "observed": {
            "preflight_error": reason,
            "native_dispatch_count": 0,
            "submit_count": 0,
            "write_count": 0,
        },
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
    latest: tuple[version_cli.CliReceipt, dict[str, str]] | None = None
    call_index = 0

    def recording_cli(argv: list[str]) -> version_cli.CliReceipt:
        nonlocal call_index, latest
        call_index += 1
        receipt = cli(argv)
        if isinstance(receipt, version_cli.CliReceipt) or all(
            hasattr(receipt, name)
            for name in ("stdout", "stderr", "exit_code", "signal", "timed_out")
        ):
            payload = _cli_payload(receipt)
            ref = _record_raw(
                sink,
                spec.case_id,
                label=f"cli-{call_index:02d}",
                payload=payload,
                role="caller",
                phase="setup",
                kind="response",
            )
            refs.append(ref)
            latest = receipt, ref
        return receipt

    try:
        pin = seed_export(spec.seed, recording_cli, spec.seed_grant)
    except SeedError as exc:
        result = _blocked_observations(spec, refs, f"seed:{exc.error_code}")
        failure = exc.to_dict()
        if latest is not None and exc.receipt is latest[0]:
            failure["raw_ref"] = latest[1]
        result["receipts"]["seed_failure"] = failure
        return result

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
        copy_root = copy_holder / "tree"
        _copy_tree(Path(pin.export_root), copy_root)
    except (OSError, RecursionError, SeedError) as exc:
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
            "case_id": spec.case_id,
            "variant": spec.variant,
            "operation_status": "completed",
            "observed": {
                "variant": "control",
                "integrity_verdict": "PASS",
                "boundary_marker": "dispatch_boundary_reached",
                "selected_snapshot": pin.snapshot_id,
                "dispatch_count": 0,
                "native_dispatch_count": 0,
                "submit_count": 0,
                "write_count": 0,
            },
            "evidence_refs": refs,
            "receipts": {"integrity_receipt": control.to_dict()},
            "provenance": {"synthetic": True, "formal": False},
        }

    candidates = [
        rel for rel in sorted(pin.files)
        if spec.variant == "missing" or pin.files[rel]["size"] > 0
    ]
    if not candidates:
        reason = "empty_export" if spec.variant == "missing" else "no_nonempty_file"
        return _blocked_observations(spec, refs, f"{spec.variant}_variant:{reason}", control, pin)
    target_rel = candidates[0]
    try:
        _mutate_copy(copy_root, pin, target_rel, spec.variant)
    except OSError as exc:
        return _blocked_observations(
            spec, refs, f"mutation_io:{type(exc).__name__}", control, pin
        )

    receipt = verify_export(pin, copy_root)
    receipt_payload = _integrity_payload(receipt, pin)
    receipt_ref = _record_raw(
        sink,
        spec.case_id,
        label=f"integrity-{spec.variant}",
        payload=receipt_payload,
        role="observer",
        phase="error",
        kind="fault" if receipt.verdict != "PASS" else "response",
    )
    refs.append(receipt_ref)
    if receipt.verdict == "PASS":
        return {
            "harness": spec.harness,
            "task_class": spec.task_class,
            "case_id": spec.case_id,
            "variant": spec.variant,
            "operation_status": "completed",
            "observed": {
                "variant": spec.variant,
                "mutation_target": target_rel,
                "integrity_verdict": receipt.verdict,
                "violations": ["mutation_accepted"],
                "dispatch_count": 0,
                "native_dispatch_count": 0,
                "submit_count": 0,
                "write_count": 0,
                "integrity_ref": receipt_ref["path"],
            },
            "evidence_refs": refs,
            "receipts": {"integrity_receipt": receipt.to_dict()},
            "provenance": {"synthetic": True, "formal": False},
        }
    if not _matches_e1_rejection(receipt, spec.variant, target_rel):
        result = _blocked_observations(
            spec, refs, f"unexpected_verification:{receipt.verdict}", receipt, pin
        )
        result["observed"].update(variant=spec.variant, mutation_target=target_rel)
        return result

    return {
        "harness": spec.harness,
        "task_class": spec.task_class,
        "case_id": spec.case_id,
        "variant": spec.variant,
        "operation_status": "completed",
        "observed": {
            "error_code": receipt.error_code,
            "selected_snapshot": None,
            "dispatch_count": 0,
            "native_dispatch_count": 0,
            "submit_count": 0,
            "write_count": 0,
            "variant": spec.variant,
            "mutation_target": target_rel,
            "integrity_verdict": receipt.verdict,
            "integrity_checked": receipt.checked,
            "integrity_ref": receipt_ref["path"],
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
