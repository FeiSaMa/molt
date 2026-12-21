"""S2 offline supervision skeleton: budgets, role plans, binding and cleanup.

This module models the S2 supervisor contract without starting any real
process, model, harness, network connection or privileged namespace operation.
The pure validators fail closed: missing facts -> BLOCKED, observed violations
-> FAIL, complete and consistent facts -> PASS.

The real ``CaseSandbox`` methods raise ``SupervisorError`` or return BLOCKED
receipts because real isolation is not implemented in this slice. Use
``OfflineSupervisor`` with injected fake spawn/probe callables and
``FakeClock`` for offline tests. Results are not C-1 evidence.
"""

from __future__ import annotations

import json
import math
import re
import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import isolation
from .gate import EXIT

ROLE_NAMES = ("harness", "inference")
REQUIRED_NAMESPACES = isolation.REQUIRED_NAMESPACES
STD_FDS = frozenset((0, 1, 2))
CASE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")

BUDGET_FIELDS = (
    "case_seconds",
    "batch_seconds",
    "cpu_seconds",
    "mem_bytes",
    "pid_limit",
    "output_bytes",
    "cleanup_seconds",
)
INT_BUDGET_FIELDS = frozenset(("mem_bytes", "pid_limit", "output_bytes"))
POLICY_REQUIRED = ("case_id", "workspace", "runtime_root", "weights_root", "private_root")
POLICY_OPTIONAL = ("forwarding",)
ROLE_SPEC_FIELDS = (
    "role",
    "argv",
    "mounts",
    "env",
    "tmp_dir",
    "stdin_pipe",
    "stdout_pipe",
)
BINDING_REQUIRED = (
    "role",
    "pid",
    "start_ticks",
    "exe_sha256",
    "namespaces",
    "uid_map",
    "fds",
    "sockets",
)
CLEANUP_REQUIRED = (
    "remaining_pids",
    "ports_listening",
    "cleanup_elapsed_seconds",
    "timed_out",
    "mounts_before",
    "mounts_after",
    "dirs_before",
    "dirs_after",
)
SAMPLE_REQUIRED = (
    "cpu_seconds",
    "mem_bytes",
    "pid_count",
    "output_bytes",
    "elapsed_seconds",
)
FORBIDDEN_PREFIXES = ("/run", "/var/tmp")
ROLE_ENV_PREFIXES = ("/private/", "/tmp/", "/usr/", "/bin/")


class SupervisorError(Exception):
    """Controlled fail-closed supervision/policy error."""

    def __init__(self, reason: str, gaps: Sequence[str] = ()) -> None:
        super().__init__(reason)
        self.reason = reason
        self.verdict = "BLOCKED"
        self.exit_code = EXIT["BLOCKED"]
        self.gaps = tuple(gaps or (reason,))

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "reason": self.reason,
            "gaps": list(self.gaps),
            "failures": [],
        }


def _verdict(gaps: Sequence[str], failures: Sequence[str]) -> dict[str, Any]:
    if failures:
        verdict = "FAIL"
    elif gaps:
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    return {
        "verdict": verdict,
        "exit_code": EXIT[verdict],
        "gaps": sorted(set(gaps)),
        "failures": sorted(set(failures)),
    }


def _is_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


@dataclass(frozen=True)
class Budget:
    """Resource and time ceilings; every field is required and closed."""

    case_seconds: float
    batch_seconds: float
    cpu_seconds: float
    mem_bytes: int
    pid_limit: int
    output_bytes: int
    cleanup_seconds: float

    @classmethod
    def from_mapping(cls, data: object) -> Budget:
        if isinstance(data, cls):
            return validate_budget(data)
        if not isinstance(data, Mapping):
            raise SupervisorError("budget_invalid", ("budget_not_mapping",))
        keys = set(data)
        expected = set(BUDGET_FIELDS)
        missing = sorted(expected - keys)
        unknown = sorted(keys - expected)
        if missing:
            raise SupervisorError(
                "budget_invalid", tuple(f"missing_budget_field:{key}" for key in missing)
            )
        if unknown:
            raise SupervisorError(
                "budget_invalid", tuple(f"unknown_budget_field:{key}" for key in unknown)
            )
        return validate_budget(
            cls(**{field: data[field] for field in BUDGET_FIELDS})  # type: ignore[arg-type]
        )

    def to_dict(self) -> dict[str, Any]:
        return {field: getattr(self, field) for field in BUDGET_FIELDS}


def validate_budget(budget: object) -> Budget:
    if isinstance(budget, Mapping):
        return Budget.from_mapping(budget)
    if not isinstance(budget, Budget):
        raise SupervisorError("budget_invalid", ("budget_not_mapping",))
    gaps: list[str] = []
    for field in BUDGET_FIELDS:
        value = getattr(budget, field)
        if field in INT_BUDGET_FIELDS:
            if not _is_int(value) or value <= 0:
                gaps.append(f"invalid_budget_field:{field}")
        elif not _is_number(value) or float(value) <= 0:
            gaps.append(f"invalid_budget_field:{field}")
    if not gaps and float(budget.case_seconds) > float(budget.batch_seconds):
        gaps.append("case_budget_exceeds_batch")
    if gaps:
        raise SupervisorError("budget_invalid", tuple(gaps))
    return budget


@dataclass(frozen=True)
class FakeClock:
    """Deterministic monotonic clock for offline tests."""

    _now: float = 0.0

    def __post_init__(self) -> None:
        if not _is_number(self._now) or float(self._now) < 0:
            raise SupervisorError("clock_invalid", ("invalid_clock_start",))

    def now(self) -> float:
        return float(self._now)

    def monotonic(self) -> float:
        return self.now()

    def advance(self, seconds: float) -> float:
        if not _is_number(seconds) or float(seconds) < 0:
            raise SupervisorError("clock_invalid", ("invalid_clock_advance",))
        object.__setattr__(self, "_now", float(self._now) + float(seconds))
        return self.now()


@dataclass(frozen=True)
class CasePolicy:
    """Closed case policy: separated readonly roots and writable private area."""

    case_id: str
    workspace: str
    runtime_root: str
    weights_root: str
    private_root: str

    def to_dict(self) -> dict[str, Any]:
        return {field: getattr(self, field) for field in POLICY_REQUIRED}


def _normalize_abs_path(value: object, field: str, gaps: list[str]) -> str | None:
    if not isinstance(value, str) or not value or not value.startswith("/"):
        gaps.append(f"invalid_policy_path:{field}")
        return None
    if "\x00" in value:
        gaps.append(f"invalid_policy_path:{field}")
        return None
    parts = value.split("/")
    if any(part in (".", "..") for part in parts):
        gaps.append(f"non_normalized_policy_path:{field}")
        return None
    normalized = "/" + "/".join(part for part in parts if part)
    return normalized


def _forbidden_host_paths() -> tuple[str, ...]:
    home = str(Path.home())
    state = str(Path.home() / ".local/state/molt")
    return ("/", home, state, "/tmp")


def _is_forbidden_host_path(path: str, *, exact_only: bool = False) -> bool:
    home = str(Path.home())
    state = str(Path.home() / ".local/state/molt")
    if path in ("/", home, state, "/tmp"):
        return True
    if path == "/home" or home.startswith(path + "/"):
        return True
    if path == state or path.startswith(state + "/"):
        return True
    for prefix in FORBIDDEN_PREFIXES:
        if path == prefix or path.startswith(prefix + "/"):
            return True
    if exact_only:
        return path in ("/", home, state, "/tmp")
    return False


def validate_policy(policy: object) -> CasePolicy:
    if isinstance(policy, Mapping):
        keys = set(policy)
        missing = sorted(set(POLICY_REQUIRED) - keys)
        unknown = sorted(keys - set(POLICY_REQUIRED) - set(POLICY_OPTIONAL))
        gaps = [f"missing_policy_field:{key}" for key in missing]
        gaps += [f"unknown_policy_field:{key}" for key in unknown]
        if "forwarding" in policy and policy["forwarding"] not in (None, False):
            gaps.append("arbitrary_forwarding_rejected")
        if gaps:
            raise SupervisorError("policy_invalid", tuple(gaps))
        policy = CasePolicy(**{field: policy[field] for field in POLICY_REQUIRED})
    if not isinstance(policy, CasePolicy):
        raise SupervisorError("policy_invalid", ("policy_not_mapping",))
    gaps = []
    if not isinstance(policy.case_id, str) or CASE_ID.fullmatch(policy.case_id) is None:
        gaps.append("invalid_policy_field:case_id")
    paths: dict[str, str] = {}
    for field in ("workspace", "runtime_root", "weights_root", "private_root"):
        raw = getattr(policy, field)
        normalized = _normalize_abs_path(raw, field, gaps)
        if normalized is None:
            continue
        if _is_forbidden_host_path(normalized):
            gaps.append(f"forbidden_host_path:{field}")
        paths[field] = normalized
    if len(paths) == 4:
        workspace = paths["workspace"]
        weights = paths["weights_root"]
        private = paths["private_root"]
        runtime = paths["runtime_root"]

        def _overlaps(left: str, right: str) -> bool:
            return left == right or left.startswith(right + "/") or right.startswith(left + "/")

        if _overlaps(workspace, weights):
            gaps.append("workspace_weights_not_separated")
        if _overlaps(private, workspace):
            gaps.append("private_workspace_not_separated")
        if _overlaps(private, weights):
            gaps.append("private_weights_not_separated")
        if _overlaps(runtime, private):
            gaps.append("runtime_private_not_separated")
    if gaps:
        raise SupervisorError("policy_invalid", tuple(gaps))
    return CasePolicy(case_id=policy.case_id, **paths)


@dataclass(frozen=True)
class MountSpec:
    source: str
    target: str
    readonly: bool = True

    @classmethod
    def from_obj(cls, obj: object) -> MountSpec:
        if isinstance(obj, cls):
            return obj
        if not isinstance(obj, Mapping) or set(obj) != {"source", "target", "readonly"}:
            raise SupervisorError("role_spec_invalid", ("invalid_mount_spec",))
        return cls(
            source=obj["source"],
            target=obj["target"],
            readonly=obj["readonly"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "target": self.target, "readonly": self.readonly}


@dataclass(frozen=True)
class RoleSpec:
    """Launch declaration for one role; validated against a CasePolicy."""

    role: str
    argv: tuple[str, ...]
    mounts: tuple[MountSpec, ...]
    env: Mapping[str, str]
    tmp_dir: str
    stdin_pipe: bool
    stdout_pipe: bool

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> RoleSpec:
        keys = set(data)
        expected = set(ROLE_SPEC_FIELDS)
        gaps = [f"missing_role_spec_field:{key}" for key in sorted(expected - keys)]
        gaps += [f"unknown_role_spec_field:{key}" for key in sorted(keys - expected)]
        if gaps:
            raise SupervisorError("role_spec_invalid", tuple(gaps))
        raw_mounts = data["mounts"]
        if not isinstance(raw_mounts, (list, tuple)):
            raise SupervisorError("role_spec_invalid", ("invalid_mounts",))
        raw_argv = data["argv"]
        if not isinstance(raw_argv, (list, tuple)):
            raise SupervisorError("role_spec_invalid", ("invalid_argv",))
        if not isinstance(data["env"], Mapping):
            raise SupervisorError("role_spec_invalid", ("invalid_env",))
        return cls(
            role=data["role"],
            argv=tuple(raw_argv),
            mounts=tuple(MountSpec.from_obj(item) for item in raw_mounts),
            env=dict(data["env"]),
            tmp_dir=data["tmp_dir"],
            stdin_pipe=data["stdin_pipe"],
            stdout_pipe=data["stdout_pipe"],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "argv": list(self.argv),
            "mounts": [mount.to_dict() for mount in self.mounts],
            "env": dict(self.env),
            "tmp_dir": self.tmp_dir,
            "stdin_pipe": self.stdin_pipe,
            "stdout_pipe": self.stdout_pipe,
        }


def _validate_role_env(env: object, tmp_dir: str, gaps: list[str]) -> None:
    if not isinstance(env, Mapping):
        gaps.append("invalid_role_env")
        return
    keys = [key for key in env if isinstance(key, str)]
    if len(keys) != len(env):
        gaps.append("invalid_role_env_key")
    if set(keys) - set(isolation.ALLOWED_ENV_KEYS):
        for key in sorted(set(keys) - set(isolation.ALLOWED_ENV_KEYS)):
            gaps.append(f"env_key_not_whitelisted:{key}")
    proxies, credentials = isolation.classify_env_keys(keys)
    for key in proxies:
        gaps.append(f"proxy_env_rejected:{key}")
    for key in credentials:
        gaps.append(f"credential_env_rejected:{key}")
    if "CODEX_HOME" in keys:
        gaps.append("credential_env_rejected:CODEX_HOME")
    for key in keys:
        if key.startswith("OPENCODE_"):
            gaps.append(f"credential_env_rejected:{key}")
    for key, value in env.items():
        if not isinstance(value, str) or not value or "\x00" in value:
            gaps.append(f"invalid_env_value:{key}")
            continue
        if key == "HOME" or key.startswith("XDG_"):
            if not value.startswith("/private/"):
                gaps.append(f"host_path_env_rejected:{key}")
        elif key == "TMPDIR":
            if not (value == "/tmp" or value.startswith("/private/") or value.startswith("/tmp/")):
                gaps.append("host_path_env_rejected:TMPDIR")
        elif key == "PATH":
            for part in value.split(":"):
                if part not in ("/bin", "/usr/bin") and not part.startswith(
                    ("/usr/", "/bin/")
                ):
                    gaps.append("host_path_env_rejected:PATH")
                    break
        elif _is_forbidden_host_path(value, exact_only=True):
            gaps.append(f"host_path_env_rejected:{key}")
    if tmp_dir != env.get("TMPDIR"):
        gaps.append("tmp_dir_env_mismatch")


def _validate_mounts(
    mounts: Sequence[MountSpec], role: str, policy: CasePolicy, gaps: list[str]
) -> None:
    if not mounts:
        gaps.append("mounts_empty")
        return
    for index, raw in enumerate(mounts):
        try:
            mount = MountSpec.from_obj(raw)
        except SupervisorError:
            gaps.append(f"invalid_mount:{index}")
            continue
        if mount.readonly is not True:
            gaps.append(f"writable_mount_rejected:{index}")
        for field, value in (("source", mount.source), ("target", mount.target)):
            if not isinstance(value, str) or not value.startswith("/"):
                gaps.append(f"invalid_mount_{field}:{index}")
                continue
            if any(part in (".", "..") for part in value.split("/")):
                gaps.append(f"non_normalized_mount_{field}:{index}")
                continue
            if _is_forbidden_host_path(value):
                gaps.append(f"host_path_mount_rejected:{index}:{field}")
        if mount.target == "/" or mount.target.startswith("/home"):
            gaps.append(f"host_path_mount_rejected:{index}:target")
        if role == "harness":
            if mount.target == "/weights" or mount.target.startswith("/weights/"):
                gaps.append("role_mount_separation:harness_weights_visible")
            if mount.source == policy.weights_root or mount.source.startswith(
                policy.weights_root + "/"
            ):
                gaps.append("role_mount_separation:harness_weights_visible")
        elif role == "inference":
            if mount.target == "/workspace" or mount.target.startswith("/workspace/"):
                gaps.append("role_mount_separation:inference_workspace_visible")
            if mount.source == policy.workspace or mount.source.startswith(
                policy.workspace + "/"
            ):
                gaps.append("role_mount_separation:inference_workspace_visible")
    pairs = {(mount.source, mount.target) for mount in mounts}
    if (policy.runtime_root, "/usr") not in pairs:
        gaps.append("missing_runtime_mount")
    if role == "harness" and (policy.workspace, "/workspace") not in pairs:
        gaps.append("missing_workspace_mount")
    if role == "inference" and (policy.weights_root, "/weights") not in pairs:
        gaps.append("missing_weights_mount")


def validate_role_spec(spec: object, policy: object) -> RoleSpec:
    parsed = validate_policy(policy)
    if isinstance(spec, Mapping):
        spec = RoleSpec.from_mapping(spec)
    if not isinstance(spec, RoleSpec):
        raise SupervisorError("role_spec_invalid", ("role_spec_not_mapping",))
    gaps: list[str] = []
    if spec.role not in ROLE_NAMES:
        gaps.append("invalid_role")
    argv = spec.argv
    if not isinstance(argv, (tuple, list)) or not argv:
        gaps.append("argv_empty")
    elif any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in argv):
        gaps.append("invalid_argv")
    raw_mounts = spec.mounts
    if not isinstance(raw_mounts, (tuple, list)):
        gaps.append("invalid_mounts")
    else:
        normalized_mounts = []
        for item in raw_mounts:
            try:
                mount = MountSpec.from_obj(item)
            except SupervisorError:
                gaps.append("invalid_mount_spec")
                continue
            normalized_mounts.append(mount)
        _validate_mounts(normalized_mounts, spec.role, parsed, gaps)
    _validate_role_env(spec.env, spec.tmp_dir, gaps)
    tmp_dir = spec.tmp_dir
    if not isinstance(tmp_dir, str) or not tmp_dir.startswith("/"):
        gaps.append("invalid_tmp_dir")
    elif tmp_dir != "/tmp" and not tmp_dir.startswith(("/private/", "/tmp/")):
        gaps.append("host_path_tmp_rejected")
    if spec.stdin_pipe is not True:
        gaps.append("stdin_pipe_required")
    if spec.stdout_pipe is not True:
        gaps.append("stdout_pipe_required")
    if gaps:
        raise SupervisorError("role_spec_invalid", tuple(gaps))
    return RoleSpec(
        role=spec.role,
        argv=tuple(argv),
        mounts=tuple(MountSpec.from_obj(item) for item in raw_mounts),
        env=dict(spec.env),
        tmp_dir=tmp_dir,
        stdin_pipe=True,
        stdout_pipe=True,
    )


@dataclass(frozen=True)
class RolePlan:
    role: str
    spec: RoleSpec
    argv: tuple[str, ...]
    mounts: tuple[MountSpec, ...]
    env: Mapping[str, str]
    tmp_dir: str
    stdin_pipe: bool
    stdout_pipe: bool
    network: Mapping[str, Any]
    exec_enabled: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "spec": self.spec.to_dict(),
            "argv": list(self.argv),
            "mounts": [mount.to_dict() for mount in self.mounts],
            "env": dict(self.env),
            "tmp_dir": self.tmp_dir,
            "stdin_pipe": self.stdin_pipe,
            "stdout_pipe": self.stdout_pipe,
            "network": dict(self.network),
            "exec_enabled": self.exec_enabled,
        }


def _launcher_argv(spec: RoleSpec, policy: CasePolicy) -> list[str]:
    argv = [
        "bwrap",
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--clearenv",
        "--cap-drop",
        "ALL",
        "--tmpfs",
        "/",
    ]
    for path in isolation._host_shield_paths():
        argv.extend(("--tmpfs", path))
    argv.extend(
        (
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib",
            "/lib64",
            "--symlink",
            "usr/bin",
            "/bin",
            "--dir",
            "/etc",
        )
    )
    if Path("/etc/ld.so.cache").exists():
        argv.extend(("--ro-bind", "/etc/ld.so.cache", "/etc/ld.so.cache"))
    argv.extend(("--dev", "/dev", "--proc", "/proc"))
    for mount in spec.mounts:
        argv.extend(("--ro-bind", mount.source, mount.target))
    argv.extend(
        (
            "--bind",
            policy.private_root,
            "/private",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/var/tmp",
            "--remount-ro",
            "/",
        )
    )
    for key, value in spec.env.items():
        argv.extend(("--setenv", key, value))
    env_assignments = " ".join(
        f"{key}={shlex.quote(value)}" for key, value in spec.env.items()
    )
    inner = (
        "ip link set lo up || exit 97; "
        f"exec /usr/bin/env -i {env_assignments} "
        "/usr/bin/setpriv --no-new-privs --bounding-set=-all "
        "--inh-caps=-all --ambient-caps=-all -- "
        + " ".join(shlex.quote(part) for part in spec.argv)
    )
    argv.extend(("--", "/usr/bin/unshare", "-Urn", "/bin/sh", "-c", inner, "sh"))
    return argv


def build_role_plan(role: str, policy: object, command: Sequence[str]) -> RolePlan:
    """Build a separated role launch declaration without starting anything."""

    parsed = validate_policy(policy)
    if role not in ROLE_NAMES:
        raise SupervisorError("role_plan_invalid", ("invalid_role",))
    if not isinstance(command, (list, tuple)) or not command:
        raise SupervisorError("role_plan_invalid", ("command_required",))
    env = dict(isolation.role_environment())
    mounts = [MountSpec(parsed.runtime_root, "/usr", True)]
    if role == "harness":
        mounts.append(MountSpec(parsed.workspace, "/workspace", True))
    else:
        mounts.append(MountSpec(parsed.weights_root, "/weights", True))
    spec = validate_role_spec(
        RoleSpec(
            role=role,
            argv=tuple(command),
            mounts=tuple(mounts),
            env=env,
            tmp_dir="/tmp",
            stdin_pipe=True,
            stdout_pipe=True,
        ),
        parsed,
    )
    argv = _launcher_argv(spec, parsed)
    network = {
        "interfaces": ("lo",),
        "loopback_only": True,
        "default_route": False,
        "forwarding": False,
        "dns": False,
    }
    return RolePlan(
        role=role,
        spec=spec,
        argv=tuple(argv),
        mounts=spec.mounts,
        env=dict(spec.env),
        tmp_dir=spec.tmp_dir,
        stdin_pipe=spec.stdin_pipe,
        stdout_pipe=spec.stdout_pipe,
        network=network,
        exec_enabled=False,
    )


@dataclass(frozen=True)
class SocketFact:
    inode: str | None = None
    local: str | None = None
    peer: str | None = None
    state: str | None = None

    @classmethod
    def from_obj(cls, obj: object) -> dict[str, Any]:
        if isinstance(obj, SocketFact):
            return {
                "inode": obj.inode,
                "local": obj.local,
                "peer": obj.peer,
                "state": obj.state,
            }
        if isinstance(obj, Mapping):
            return dict(obj)
        return {"__invalid__": repr(obj)}


@dataclass(frozen=True)
class BoundProcess:
    role: str | None = None
    pid: int | None = None
    start_ticks: str | None = None
    exe_sha256: str | None = None
    namespaces: Mapping[str, str] | None = None
    uid_map: str | None = None
    fds: Sequence[int] | None = None
    sockets: Sequence[Any] | None = None
    parent_namespaces: Mapping[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "pid": self.pid,
            "start_ticks": self.start_ticks,
            "exe_sha256": self.exe_sha256,
            "namespaces": dict(self.namespaces) if self.namespaces is not None else None,
            "uid_map": self.uid_map,
            "fds": list(self.fds) if self.fds is not None else None,
            "sockets": (
                [SocketFact.from_obj(item) for item in self.sockets]
                if self.sockets is not None
                else None
            ),
            "parent_namespaces": (
                dict(self.parent_namespaces)
                if self.parent_namespaces is not None
                else None
            ),
        }

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> BoundProcess:
        return cls(
            role=data.get("role"),
            pid=data.get("pid"),
            start_ticks=data.get("start_ticks"),
            exe_sha256=data.get("exe_sha256"),
            namespaces=data.get("namespaces"),
            uid_map=data.get("uid_map"),
            fds=data.get("fds"),
            sockets=data.get("sockets"),
            parent_namespaces=data.get("parent_namespaces"),
        )


def _as_facts(obj: object) -> dict[str, Any]:
    if isinstance(obj, BoundProcess):
        return obj.to_dict()
    if hasattr(obj, "to_dict") and callable(obj.to_dict):
        data = obj.to_dict()
        if isinstance(data, Mapping):
            return dict(data)
    if isinstance(obj, Mapping):
        data = dict(obj)
        if "sockets" in data and data["sockets"] is not None:
            if not isinstance(data["sockets"], (list, tuple)):
                # Leave malformed value for validation.
                pass
            else:
                data["sockets"] = [SocketFact.from_obj(item) for item in data["sockets"]]
        return data
    return {"__invalid__": repr(obj)}


def verify_binding(expected: object, observed: object) -> dict[str, Any]:
    """Verify a process binding against launch expectation, fail-closed."""

    exp = _as_facts(expected)
    obs = _as_facts(observed)
    gaps: list[str] = []
    failures: list[str] = []

    for side_name, side in (("expected", exp), ("observed", obs)):
        if "__invalid__" in side:
            gaps.append(f"invalid_fact:{side_name}")
            continue
        for field in BINDING_REQUIRED:
            if field not in side or side[field] is None:
                gaps.append(f"missing_fact:{side_name}.{field}")

    for side_name, side in (("expected", exp), ("observed", obs)):
        if "__invalid__" in side:
            continue
        pid = side.get("pid")
        if pid is not None and (not _is_int(pid) or pid <= 0):
            gaps.append(f"invalid_fact:{side_name}.pid")
        start = side.get("start_ticks")
        if start is not None and (
            isinstance(start, bool) or not isinstance(start, (str, int)) or str(start) == ""
        ):
            gaps.append(f"invalid_fact:{side_name}.start_ticks")
        digest = side.get("exe_sha256")
        if digest is not None and not _is_hex64(digest):
            gaps.append(f"invalid_fact:{side_name}.exe_sha256")
        ns = side.get("namespaces")
        if ns is not None:
            if not isinstance(ns, Mapping):
                gaps.append(f"invalid_fact:{side_name}.namespaces")
            else:
                for name in REQUIRED_NAMESPACES:
                    value = ns.get(name)
                    if not isinstance(value, str) or not value:
                        gaps.append(f"missing_fact:{side_name}.namespaces.{name}")
        uid_map = side.get("uid_map")
        if uid_map is not None and (not isinstance(uid_map, str) or not uid_map.strip()):
            gaps.append(f"invalid_fact:{side_name}.uid_map")
        fds = side.get("fds")
        if fds is not None:
            if not isinstance(fds, (list, tuple)) or any(
                not _is_int(fd) for fd in fds
            ):
                gaps.append(f"invalid_fact:{side_name}.fds")
            else:
                extra = sorted(set(fds) - set(STD_FDS))
                for fd in extra:
                    failures.append(f"{side_name}_fd_not_stdio:{fd}")
        sockets = side.get("sockets")
        if sockets is not None:
            if not isinstance(sockets, (list, tuple)) or not sockets:
                if isinstance(sockets, (list, tuple)) and not sockets:
                    gaps.append(f"missing_fact:{side_name}.sockets")
                else:
                    gaps.append(f"invalid_fact:{side_name}.sockets")
            else:
                for index, raw in enumerate(sockets):
                    sock = SocketFact.from_obj(raw)
                    if "__invalid__" in sock:
                        gaps.append(f"invalid_fact:{side_name}.sockets.{index}")
                        continue
                    inode = sock.get("inode")
                    if inode is None or (isinstance(inode, str) and not inode) or not isinstance(
                        inode, (str, int)
                    ):
                        gaps.append(f"missing_fact:{side_name}.socket.inode")
                    state = sock.get("state")
                    if "peer" not in sock:
                        gaps.append(f"missing_fact:{side_name}.socket.peer")
                    else:
                        peer = sock.get("peer")
                        connected = isinstance(state, str) and state.upper() in (
                            "CONNECTED",
                            "ESTABLISHED",
                            "01",
                        )
                        if peer is not None and not isinstance(peer, str):
                            gaps.append(f"invalid_fact:{side_name}.socket.peer")
                        elif connected and (peer is None or peer == ""):
                            gaps.append(f"missing_fact:{side_name}.socket.peer")

    if "__invalid__" in exp or "__invalid__" in obs:
        return _verdict(gaps, failures)

    def _known(side: Mapping[str, Any], field: str) -> bool:
        return field in side and side[field] is not None

    if _known(exp, "role") and _known(obs, "role") and exp["role"] != obs["role"]:
        failures.append("role_mismatch")
    if _known(exp, "pid") and _known(obs, "pid") and exp["pid"] != obs["pid"]:
        failures.append("pid_mismatch")
    if (
        _known(exp, "start_ticks")
        and _known(obs, "start_ticks")
        and str(exp["start_ticks"]) != str(obs["start_ticks"])
    ):
        failures.append("start_ticks_mismatch")
    if _known(exp, "exe_sha256") and _known(obs, "exe_sha256"):
        if exp["exe_sha256"] != obs["exe_sha256"]:
            failures.append("exe_sha256_mismatch")

    exp_ns, obs_ns = exp.get("namespaces"), obs.get("namespaces")
    if isinstance(exp_ns, Mapping) and isinstance(obs_ns, Mapping):
        for name in REQUIRED_NAMESPACES:
            left, right = exp_ns.get(name), obs_ns.get(name)
            if isinstance(left, str) and isinstance(right, str) and left and right:
                if left != right:
                    failures.append(f"namespace_inode_mismatch:{name}")
    parent_ns = obs.get("parent_namespaces") or exp.get("parent_namespaces")
    if isinstance(obs_ns, Mapping) and isinstance(parent_ns, Mapping):
        for name in REQUIRED_NAMESPACES:
            child, parent = obs_ns.get(name), parent_ns.get(name)
            if isinstance(child, str) and isinstance(parent, str) and child == parent:
                failures.append(f"namespace_shared:{name}")

    exp_uid, obs_uid = exp.get("uid_map"), obs.get("uid_map")
    if isinstance(exp_uid, str) and isinstance(obs_uid, str):
        if exp_uid != obs_uid:
            failures.append("uid_map_mismatch")
        if not any(line.strip().startswith("0 ") for line in obs_uid.splitlines()):
            failures.append("uid_map_missing_root")

    exp_fds, obs_fds = exp.get("fds"), obs.get("fds")
    if (
        isinstance(exp_fds, (list, tuple))
        and isinstance(obs_fds, (list, tuple))
        and all(_is_int(fd) for fd in exp_fds)
        and all(_is_int(fd) for fd in obs_fds)
    ):
        if set(exp_fds) != set(obs_fds):
            failures.append("fd_mismatch")

    exp_sockets, obs_sockets = exp.get("sockets"), obs.get("sockets")
    if isinstance(exp_sockets, (list, tuple)) and isinstance(obs_sockets, (list, tuple)):
        exp_rows = [SocketFact.from_obj(item) for item in exp_sockets]
        obs_rows = [SocketFact.from_obj(item) for item in obs_sockets]
        if all("__invalid__" not in row for row in exp_rows + obs_rows):
            def _valid_inode(row: Mapping[str, Any]) -> bool:
                inode = row.get("inode")
                return isinstance(inode, (str, int)) and not isinstance(inode, bool) and str(inode) != ""

            if exp_rows and obs_rows and all(
                _valid_inode(row) for row in exp_rows + obs_rows
            ):
                exp_by_inode = {str(row["inode"]): row for row in exp_rows}
                obs_by_inode = {str(row["inode"]): row for row in obs_rows}
                for inode in sorted(set(exp_by_inode) - set(obs_by_inode)):
                    failures.append(f"socket_inode_mismatch:missing:{inode}")
                for inode in sorted(set(obs_by_inode) - set(exp_by_inode)):
                    failures.append(f"socket_inode_mismatch:unexpected:{inode}")
                for inode in sorted(set(exp_by_inode) & set(obs_by_inode)):
                    exp_row, obs_row = exp_by_inode[inode], obs_by_inode[inode]
                    if "peer" in exp_row and "peer" in obs_row:
                        if exp_row["peer"] != obs_row["peer"]:
                            failures.append("peer_mismatch")
                    exp_local, obs_local = exp_row.get("local"), obs_row.get("local")
                    if (
                        exp_local is not None
                        and obs_local is not None
                        and exp_local != obs_local
                    ):
                        failures.append("socket_local_mismatch")

    return _verdict(gaps, failures)


@dataclass(frozen=True)
class BindingReceipt:
    role: str | None
    pid: int | None
    start_ticks: str | None
    exe_sha256: str | None
    verdict: str
    gaps: tuple[str, ...] = ()
    failures: tuple[str, ...] = ()
    socket_inode: str | None = None
    peer: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "pid": self.pid,
            "start_ticks": self.start_ticks,
            "exe_sha256": self.exe_sha256,
            "verdict": self.verdict,
            "gaps": list(self.gaps),
            "failures": list(self.failures),
            "socket_inode": self.socket_inode,
            "peer": self.peer,
        }


@dataclass(frozen=True)
class CleanupReceipt:
    remaining_pids: Sequence[int] | None = None
    ports_listening: Sequence[int] | None = None
    cleanup_elapsed_seconds: float | None = None
    timed_out: bool | None = None
    mounts_before: Sequence[str] | None = None
    mounts_after: Sequence[str] | None = None
    dirs_before: Mapping[str, Any] | None = None
    dirs_after: Mapping[str, Any] | None = None
    verdict: str | None = None
    gaps: tuple[str, ...] = ()
    failures: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "remaining_pids": (
                list(self.remaining_pids) if self.remaining_pids is not None else None
            ),
            "ports_listening": (
                list(self.ports_listening) if self.ports_listening is not None else None
            ),
            "cleanup_elapsed_seconds": self.cleanup_elapsed_seconds,
            "timed_out": self.timed_out,
            "mounts_before": (
                list(self.mounts_before) if self.mounts_before is not None else None
            ),
            "mounts_after": list(self.mounts_after) if self.mounts_after is not None else None,
            "dirs_before": _manifest_copy(self.dirs_before),
            "dirs_after": _manifest_copy(self.dirs_after),
            "verdict": self.verdict,
            "gaps": list(self.gaps),
            "failures": list(self.failures),
        }


def _manifest_copy(value: object) -> Any:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (list, tuple)):
        return list(value)
    return value


def _cleanup_as_dict(receipt: object) -> dict[str, Any]:
    if isinstance(receipt, CleanupReceipt):
        return receipt.to_dict()
    if isinstance(receipt, Mapping):
        return dict(receipt)
    return {"__invalid__": repr(receipt)}


def _manifest_key(value: object) -> Any:
    if isinstance(value, Mapping):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=repr)
    if isinstance(value, (list, tuple)):
        return tuple(value)
    return value


def verify_cleanup(receipt: object, budget: object) -> dict[str, Any]:
    data = _cleanup_as_dict(receipt)
    gaps: list[str] = []
    failures: list[str] = []
    if "__invalid__" in data:
        return _verdict(("invalid_fact:cleanup_receipt",), ())

    parsed_budget: Budget | None = None
    try:
        parsed_budget = validate_budget(budget)
    except SupervisorError as exc:
        gaps.append("invalid_fact:budget")
        gaps.extend(exc.gaps)

    for field in CLEANUP_REQUIRED:
        if field not in data or data[field] is None:
            gaps.append(f"missing_fact:cleanup.{field}")
    if "remaining_pids" in data and data["remaining_pids"] is not None:
        value = data["remaining_pids"]
        if not isinstance(value, (list, tuple)) or any(
            not _is_int(pid) or pid <= 0 for pid in value
        ):
            gaps.append("invalid_fact:cleanup.remaining_pids")
        elif len(value) > 0:
            failures.append("residual_processes")
    if "ports_listening" in data and data["ports_listening"] is not None:
        value = data["ports_listening"]
        if not isinstance(value, (list, tuple)) or any(
            not _is_int(port) or port <= 0 for port in value
        ):
            gaps.append("invalid_fact:cleanup.ports_listening")
        elif len(value) > 0:
            failures.append("port_still_listening")
    elapsed = data.get("cleanup_elapsed_seconds")
    if elapsed is not None:
        if not _is_number(elapsed) or float(elapsed) < 0:
            gaps.append("invalid_fact:cleanup.cleanup_elapsed_seconds")
        elif parsed_budget is not None and float(elapsed) > float(parsed_budget.cleanup_seconds):
            failures.append("cleanup_time_exceeded")
    timed_out = data.get("timed_out")
    if timed_out is not None:
        if not isinstance(timed_out, bool):
            gaps.append("invalid_fact:cleanup.timed_out")
        elif timed_out:
            failures.append("cleanup_timeout")
    mounts_before, mounts_after = data.get("mounts_before"), data.get("mounts_after")
    if mounts_before is not None and (
        not isinstance(mounts_before, (list, tuple))
        or any(not isinstance(item, str) for item in mounts_before)
    ):
        gaps.append("invalid_fact:cleanup.mounts_before")
    if mounts_after is not None and (
        not isinstance(mounts_after, (list, tuple))
        or any(not isinstance(item, str) for item in mounts_after)
    ):
        gaps.append("invalid_fact:cleanup.mounts_after")
    if (
        isinstance(mounts_before, (list, tuple))
        and isinstance(mounts_after, (list, tuple))
        and all(isinstance(item, str) for item in mounts_before)
        and all(isinstance(item, str) for item in mounts_after)
    ):
        if _manifest_key(mounts_before) != _manifest_key(mounts_after):
            failures.append("mount_manifest_changed")
    for field in ("dirs_before", "dirs_after"):
        value = data.get(field)
        if value is not None and not isinstance(value, (Mapping, list, tuple)):
            gaps.append(f"invalid_fact:cleanup.{field}")
    dirs_before, dirs_after = data.get("dirs_before"), data.get("dirs_after")
    if dirs_before is not None and dirs_after is not None:
        if not isinstance(dirs_before, (Mapping, list, tuple)) or not isinstance(
            dirs_after, (Mapping, list, tuple)
        ):
            pass
        elif _manifest_key(dirs_before) != _manifest_key(dirs_after):
            failures.append("directory_manifest_changed")
    return _verdict(gaps, failures)


@dataclass(frozen=True)
class ResourceSample:
    cpu_seconds: float | None = None
    mem_bytes: int | None = None
    pid_count: int | None = None
    output_bytes: int | None = None
    elapsed_seconds: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {field: getattr(self, field) for field in SAMPLE_REQUIRED}


def _sample_as_dict(sample: object) -> dict[str, Any]:
    if isinstance(sample, ResourceSample):
        return sample.to_dict()
    if isinstance(sample, Mapping):
        return dict(sample)
    return {"__invalid__": repr(sample)}


def check_resource_sample(sample: object, budget: object) -> dict[str, Any]:
    data = _sample_as_dict(sample)
    if "__invalid__" in data:
        return _verdict(("invalid_fact:resource_sample",), ())
    gaps: list[str] = []
    failures: list[str] = []
    parsed_budget: Budget | None = None
    try:
        parsed_budget = validate_budget(budget)
    except SupervisorError as exc:
        gaps.append("invalid_fact:budget")
        gaps.extend(exc.gaps)
    for field in SAMPLE_REQUIRED:
        if field not in data or data[field] is None:
            gaps.append(f"missing_fact:sample.{field}")
    for field in ("cpu_seconds", "elapsed_seconds"):
        value = data.get(field)
        if value is not None and (not _is_number(value) or float(value) < 0):
            gaps.append(f"invalid_fact:sample.{field}")
    for field in ("mem_bytes", "pid_count", "output_bytes"):
        value = data.get(field)
        if value is not None and (not _is_int(value) or value < 0):
            gaps.append(f"invalid_fact:sample.{field}")
    if parsed_budget is not None:
        checks = (
            ("cpu_seconds", parsed_budget.cpu_seconds, "cpu_limit_exceeded"),
            ("mem_bytes", parsed_budget.mem_bytes, "mem_limit_exceeded"),
            ("pid_count", parsed_budget.pid_limit, "pid_limit_exceeded"),
            ("output_bytes", parsed_budget.output_bytes, "output_limit_exceeded"),
            ("elapsed_seconds", parsed_budget.case_seconds, "case_time_exceeded"),
        )
        for field, limit, failure in checks:
            value = data.get(field)
            if _is_number(value) and float(value) > float(limit):
                failures.append(failure)
    return _verdict(gaps, failures)


def _default_fake_process(role: str, spec: RoleSpec, index: int = 1) -> BoundProcess:
    digest = "a" * 64
    return BoundProcess(
        role=role,
        pid=4000 + index,
        start_ticks=str(1000 + index),
        exe_sha256=digest,
        namespaces={name: f"{name}:[{5000 + index}]" for name in REQUIRED_NAMESPACES},
        uid_map="0 1000 1\n",
        fds=(0, 1, 2),
        sockets=(SocketFact(inode=f"socket:[{9000 + index}]", local="127.0.0.1:4000", peer=None, state="LISTEN"),),
    )


class CaseSandbox:
    """Real supervision façade; blocked until real isolation is implemented."""

    def __init__(
        self,
        policy: object,
        budget: object,
        *,
        clock: FakeClock | None = None,
        spawner: Callable[[str, RoleSpec], object] | None = None,
        prober: Callable[[BoundProcess, object], object] | None = None,
        cleaner: Callable[[CaseSandbox], object] | None = None,
    ) -> None:
        self.policy = validate_policy(policy)
        self.budget = validate_budget(budget)
        self.clock = clock if clock is not None else FakeClock()
        self._spawner = spawner
        self._prober = prober
        self._cleaner = cleaner
        self.calls: list[tuple[str, ...]] = []
        self.opened_at = self.clock.now()
        self._closed = False
        self._cleanup_receipt: CleanupReceipt | None = None
        self._spawn_count = 0
        self.bindings: list[BindingReceipt] = []

    @property
    def closed(self) -> bool:
        return self._closed

    def spawn(self, role: str, spec: object) -> BoundProcess:
        parsed_spec = validate_role_spec(spec, self.policy)
        if role != parsed_spec.role:
            raise SupervisorError("role_spec_invalid", ("role_argument_mismatch",))
        if self._closed:
            raise SupervisorError("sandbox_closed", ("spawn_after_close",))
        self.calls.append(("spawn", role))
        if self._spawner is None:
            raise SupervisorError(
                "real_spawn_not_implemented_in_s2",
                ("real_spawn_not_implemented_in_s2",),
            )
        self._spawn_count += 1
        result = self._spawner(role, parsed_spec)
        if isinstance(result, BoundProcess):
            return result
        if isinstance(result, Mapping):
            return BoundProcess.from_mapping(result)
        raise SupervisorError("spawn_result_invalid", ("spawn_result_invalid",))

    def attest_peer(self, proc: object, conn_facts: object) -> BindingReceipt:
        if self._prober is None:
            raise SupervisorError(
                "real_peer_attestation_not_implemented_in_s2",
                ("real_peer_attestation_not_implemented_in_s2",),
            )
        proc_facts = _as_facts(proc)
        expected = BoundProcess.from_mapping(proc_facts)
        observed = self._prober(expected, conn_facts)
        result = verify_binding(expected, observed)
        return self._make_binding_receipt(proc_facts, result, observed)

    def _make_binding_receipt(
        self, expected: Mapping[str, Any], result: Mapping[str, Any], observed: object
    ) -> BindingReceipt:
        obs = _as_facts(observed) if observed is not None else {}
        sockets = obs.get("sockets") if isinstance(obs, Mapping) else None
        socket_inode = None
        peer = None
        if isinstance(sockets, (list, tuple)) and sockets:
            first = SocketFact.from_obj(sockets[0])
            socket_inode = first.get("inode")
            peer = first.get("peer")
        receipt = BindingReceipt(
            role=expected.get("role") if isinstance(expected, Mapping) else None,
            pid=expected.get("pid") if isinstance(expected, Mapping) else None,
            start_ticks=(
                str(expected.get("start_ticks"))
                if isinstance(expected, Mapping) and expected.get("start_ticks") is not None
                else None
            ),
            exe_sha256=expected.get("exe_sha256") if isinstance(expected, Mapping) else None,
            verdict=str(result["verdict"]),
            gaps=tuple(result.get("gaps", ())),
            failures=tuple(result.get("failures", ())),
            socket_inode=str(socket_inode) if socket_inode is not None else None,
            peer=peer if isinstance(peer, str) or peer is None else str(peer),
        )
        self.bindings.append(receipt)
        return receipt

    def close(self) -> CleanupReceipt:
        if self._closed and self._cleanup_receipt is not None:
            return self._cleanup_receipt
        self.calls.append(("close",))
        self._closed = True
        if self._cleaner is None:
            receipt = CleanupReceipt(
                verdict="BLOCKED",
                gaps=("real_cleanup_probe_not_implemented_in_s2",),
            )
        else:
            raw = self._cleaner(self)
            evaluation = verify_cleanup(raw, self.budget)
            data = _cleanup_as_dict(raw)
            receipt = CleanupReceipt(
                remaining_pids=data.get("remaining_pids"),
                ports_listening=data.get("ports_listening"),
                cleanup_elapsed_seconds=data.get("cleanup_elapsed_seconds"),
                timed_out=data.get("timed_out"),
                mounts_before=data.get("mounts_before"),
                mounts_after=data.get("mounts_after"),
                dirs_before=data.get("dirs_before"),
                dirs_after=data.get("dirs_after"),
                verdict=evaluation["verdict"],
                gaps=tuple(evaluation["gaps"]),
                failures=tuple(evaluation["failures"]),
            )
        self._cleanup_receipt = receipt
        return receipt


class OfflineSupervisor(CaseSandbox):
    """Offline test double: fake spawn/probe/clock, never starts subprocesses."""

    def __init__(
        self,
        policy: object,
        budget: object,
        *,
        clock: FakeClock | None = None,
        spawner: Callable[[str, RoleSpec], object] | None = None,
        prober: Callable[[BoundProcess, object], object] | None = None,
        cleaner: Callable[[CaseSandbox], object] | None = None,
    ) -> None:
        super().__init__(
            policy,
            budget,
            clock=clock if clock is not None else FakeClock(),
            spawner=spawner if spawner is not None else self._default_spawn,
            prober=prober if prober is not None else self._default_probe,
            cleaner=cleaner,
        )

    def _default_spawn(self, role: str, spec: RoleSpec) -> BoundProcess:
        return _default_fake_process(role, spec, index=self._spawn_count)

    def _default_probe(self, proc: BoundProcess, conn_facts: object) -> BoundProcess:
        data = proc.to_dict()
        if isinstance(conn_facts, Mapping):
            if "observed" in conn_facts:
                return _as_facts(conn_facts["observed"])  # type: ignore[return-value]
            merged = dict(data)
            if "sockets" in conn_facts:
                merged["sockets"] = conn_facts["sockets"]
            return _as_facts(merged)  # type: ignore[return-value]
        return data

    def attest_peer(self, proc: object, conn_facts: object) -> BindingReceipt:
        if self._closed:
            raise SupervisorError("sandbox_closed", ("attest_after_close",))
        self.calls.append(("attest_peer", str(getattr(proc, "role", ""))))
        return super().attest_peer(proc, conn_facts)


def open_case(
    policy: object,
    budget: object,
    *,
    offline: bool = False,
    clock: FakeClock | None = None,
    spawner: Callable[[str, RoleSpec], object] | None = None,
    prober: Callable[[BoundProcess, object], object] | None = None,
    cleaner: Callable[[CaseSandbox], object] | None = None,
) -> CaseSandbox:
    """Open a supervision sandbox; real mode stays fail-closed BLOCKED."""

    if offline or spawner is not None or prober is not None or cleaner is not None:
        return OfflineSupervisor(
            policy,
            budget,
            clock=clock,
            spawner=spawner,
            prober=prober,
            cleaner=cleaner,
        )
    return CaseSandbox(policy, budget, clock=clock)


def record_supervisor_evidence(
    writer: object,
    case_id: str,
    *,
    binding_receipt: object,
    cleanup_receipt: object,
    resource_sample: object = None,
    budget: object = None,
    phase: str = "cleanup",
) -> dict[str, Any]:
    """Write supervisor facts/cleanup receipt into an EvidenceWriter (closed)."""

    if writer is None or not hasattr(writer, "write_raw") or not hasattr(writer, "append_event"):
        raise SupervisorError("evidence_writer_missing", ("evidence_writer_missing",))
    gaps: list[str] = []
    if binding_receipt is None:
        gaps.append("missing_binding_receipt")
    if cleanup_receipt is None:
        gaps.append("missing_cleanup_receipt")
    if gaps:
        raise SupervisorError("supervisor_evidence_incomplete", tuple(gaps))
    binding_data = (
        binding_receipt.to_dict()
        if hasattr(binding_receipt, "to_dict")
        else dict(binding_receipt)
    )
    cleanup_data = (
        cleanup_receipt.to_dict()
        if hasattr(cleanup_receipt, "to_dict")
        else dict(cleanup_receipt)
    )
    payload: dict[str, Any] = {
        "schema": "c1-supervisor-s2-offline",
        "synthetic": True,
        "case_id": case_id,
        "binding": binding_data,
        "cleanup": cleanup_data,
    }
    verdicts = [str(binding_data.get("verdict")), str(cleanup_data.get("verdict"))]
    if resource_sample is not None:
        if budget is None:
            raise SupervisorError("resource_budget_missing", ("resource_budget_missing",))
        sample_data = (
            resource_sample.to_dict()
            if hasattr(resource_sample, "to_dict")
            else dict(resource_sample)
        )
        sample_eval = check_resource_sample(sample_data, budget)
        payload["resource"] = sample_data
        payload["resource_evaluation"] = sample_eval
        verdicts.append(str(sample_eval["verdict"]))
    payload["verdicts"] = verdicts
    ok = all(verdict == "PASS" for verdict in verdicts)
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    kind = "cleanup" if ok and phase == "cleanup" else ("start" if ok else "violation")
    event = writer.append_event(
        case_id,
        role="observer",
        phase=phase,
        kind=kind,
        raw_data=body,
        raw_name="supervisor",
    )
    return {
        "verdict": "PASS" if ok else "BLOCKED",
        "kind": kind,
        "event": event,
        "raw_ref": event.get("raw_ref"),
        "raw_sha256": event.get("raw_sha256"),
    }
