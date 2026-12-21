"""Offline harness launch/runtime skeleton for C1-IA/1 S5.

Builds strictly validated launch plans for ``opencode serve --hostname
127.0.0.1 --port H`` and ``codex app-server --listen ws://127.0.0.1:H`` with a
private per-role environment (HOME/XDG/CODEX_HOME/TMPDIR) and no proxy or
credential variables. ``start_harness`` never spawns a real process: without an
injected fake spawner it returns a fixed BLOCKED handle
(``real_harness_execution_not_implemented``). Readiness and cleanup require
injected probe facts; missing evidence is BLOCKED and residue is FAIL. This is
not evidence; C-1 remains unmet.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HARNESS_KINDS = ("opencode", "codex")
LOOPBACK_HOST = "127.0.0.1"
BLOCKED_REASON_UNIMPLEMENTED = "real_harness_execution_not_implemented"
DEFAULT_PATH = "/usr/local/bin:/usr/bin:/bin"
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 3}
ALLOWED_CONFIG_KEYS = frozenset({"port", "hostname", "host", "env", "sandbox_root"})
EXTRA_ENV_ALLOWLIST = frozenset({"LANG", "LC_ALL", "NO_COLOR", "TZ"})
FORBIDDEN_ENV_MARKERS = (
    "PROXY",
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTH",
    "COOKIE",
    "BEARER",
)
FORBIDDEN_SANDBOX_PREFIXES = (
    "/etc",
    "/proc",
    "/sys",
    "/dev",
    "/run",
    "/usr",
    "/bin",
    "/sbin",
    "/lib",
    "/lib64",
    "/boot",
    "/root",
    "/var/tmp",
)
READY_REQUIRED_FACTS = (
    "pid",
    "host",
    "port",
    "connected",
    "independent_connection",
    "connection_id",
)
CLEANUP_REQUIRED_FACTS = ("pid_alive", "port_listening", "remaining_pids")


class HarnessLaunchError(ValueError):
    """Invalid launch plan/config; fail closed before any spawn."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.reason = code
        self.verdict = "BLOCKED"
        self.exit_code = EXIT["BLOCKED"]
        super().__init__(f"{code}: {message}")


def _is_int(value: object) -> bool:
    return type(value) is int


def _digest(obj: object) -> str:
    try:
        payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    except (TypeError, ValueError):
        payload = json.dumps({"unserializable": True}, sort_keys=True)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _verdict(gaps: list[str], failures: list[str]) -> str:
    if failures:
        return "FAIL"
    if gaps:
        return "BLOCKED"
    return "PASS"


@dataclass(frozen=True)
class HarnessLaunchPlan:
    kind: str
    argv: tuple[str, ...]
    host: str
    port: int
    cwd: str
    env_items: tuple[tuple[str, str], ...]
    private_dirs: tuple[tuple[str, str], ...]
    sandbox_root: str
    plan_sha256: str

    @property
    def env(self) -> dict[str, str]:
        return dict(self.env_items)

    @property
    def listen_url(self) -> str:
        scheme = "ws" if self.kind == "codex" else "http"
        return f"{scheme}://{self.host}:{self.port}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "argv": list(self.argv),
            "host": self.host,
            "port": self.port,
            "cwd": self.cwd,
            "env": dict(self.env_items),
            "private_dirs": dict(self.private_dirs),
            "sandbox_root": self.sandbox_root,
            "listen_url": self.listen_url,
            "plan_sha256": self.plan_sha256,
        }


@dataclass(frozen=True)
class HarnessReadyReceipt:
    verdict: str
    exit_code: int
    reason: str | None
    gaps: tuple[str, ...]
    failures: tuple[str, ...]
    kind: str | None
    pid: int | None
    host: str | None
    port: int | None
    connection_id: str | None
    probe_digest: str | None
    synthetic: bool
    lifecycle_state: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "reason": self.reason,
            "gaps": list(self.gaps),
            "failures": list(self.failures),
            "kind": self.kind,
            "pid": self.pid,
            "host": self.host,
            "port": self.port,
            "connection_id": self.connection_id,
            "probe_digest": self.probe_digest,
            "synthetic": self.synthetic,
            "lifecycle_state": self.lifecycle_state,
        }


@dataclass(frozen=True)
class HarnessStopReceipt:
    verdict: str
    exit_code: int
    reason: str | None
    gaps: tuple[str, ...]
    failures: tuple[str, ...]
    kind: str | None
    pid: int | None
    pid_alive: bool | None
    port_listening: bool | None
    remaining_pids: tuple[int, ...]
    probe_digest: str | None
    synthetic: bool
    lifecycle_state: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "reason": self.reason,
            "gaps": list(self.gaps),
            "failures": list(self.failures),
            "kind": self.kind,
            "pid": self.pid,
            "pid_alive": self.pid_alive,
            "port_listening": self.port_listening,
            "remaining_pids": list(self.remaining_pids),
            "probe_digest": self.probe_digest,
            "synthetic": self.synthetic,
            "lifecycle_state": self.lifecycle_state,
        }


@dataclass
class HarnessHandle:
    kind: str | None
    plan: HarnessLaunchPlan | None = None
    planned_argv: tuple[str, ...] = ()
    host: str | None = None
    port: int | None = None
    pid: int | None = None
    verdict: str = "BLOCKED"
    reason: str | None = None
    gaps: tuple[str, ...] = ()
    failures: tuple[str, ...] = ()
    exit_code: int = EXIT["BLOCKED"]
    lifecycle_state: str = "blocked"
    spawned: bool = False
    synthetic: bool = True
    ready_receipt: HarnessReadyReceipt | None = None
    stop_receipt: HarnessStopReceipt | None = None
    sandbox: Any = field(default=None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "planned_argv": list(self.planned_argv),
            "host": self.host,
            "port": self.port,
            "pid": self.pid,
            "verdict": self.verdict,
            "reason": self.reason,
            "gaps": list(self.gaps),
            "failures": list(self.failures),
            "exit_code": self.exit_code,
            "lifecycle_state": self.lifecycle_state,
            "spawned": self.spawned,
            "synthetic": self.synthetic,
            "plan": self.plan.to_dict() if self.plan is not None else None,
        }


def _resolve_sandbox(sandbox: object, config: Mapping[str, Any]) -> Path:
    if sandbox is not None and config.get("sandbox_root") is not None:
        raise HarnessLaunchError("sandbox_conflict", "sandbox given twice")
    raw = sandbox if sandbox is not None else config.get("sandbox_root")
    if raw is None:
        raise HarnessLaunchError("missing_sandbox", "private sandbox root is required")
    if isinstance(raw, Path):
        path = raw
    elif isinstance(raw, str) and raw and "\x00" not in raw:
        path = Path(raw)
    else:
        raise HarnessLaunchError("invalid_sandbox", "sandbox root must be a path")
    if not path.is_absolute():
        raise HarnessLaunchError("invalid_sandbox", "sandbox root must be absolute")
    if ".." in path.parts:
        raise HarnessLaunchError("invalid_sandbox", "sandbox root must not contain ..")
    text = str(path)
    if text == "/":
        raise HarnessLaunchError("invalid_sandbox", "sandbox root must not be /")
    for prefix in FORBIDDEN_SANDBOX_PREFIXES:
        if text == prefix or text.startswith(prefix + "/"):
            raise HarnessLaunchError("invalid_sandbox", f"forbidden sandbox root: {prefix}")
    return path


def _validate_extra_env(env: object) -> dict[str, str]:
    if env is None:
        return {}
    if not isinstance(env, Mapping):
        raise HarnessLaunchError("invalid_config", "env must be an object")
    clean: dict[str, str] = {}
    for name, value in env.items():
        if not isinstance(name, str) or not name:
            raise HarnessLaunchError("invalid_config", "env names must be strings")
        if not all(ch.isalnum() or ch == "_" for ch in name):
            raise HarnessLaunchError("invalid_config", f"invalid env name: {name!r}")
        upper = name.upper()
        if any(marker in upper for marker in FORBIDDEN_ENV_MARKERS):
            raise HarnessLaunchError("forbidden_env", f"forbidden env var: {name}")
        if name not in EXTRA_ENV_ALLOWLIST:
            raise HarnessLaunchError("env_not_allowed", f"env var not allowlisted: {name}")
        if (
            not isinstance(value, str)
            or len(value) > 1024
            or any(ch in value for ch in "\r\n\x00")
        ):
            raise HarnessLaunchError("invalid_env_value", f"invalid value for {name}")
        clean[name] = value
    return clean


def build_launch_plan(
    kind: object, config: object, sandbox: object = None
) -> HarnessLaunchPlan:
    """Strictly validate harness kind/config and build a loopback-only plan."""

    if not isinstance(kind, str) or kind not in HARNESS_KINDS:
        raise HarnessLaunchError("unsupported_harness", f"unsupported kind: {kind!r}")
    if not isinstance(config, Mapping):
        raise HarnessLaunchError("invalid_config", "config must be an object")
    unknown = sorted(set(config) - ALLOWED_CONFIG_KEYS)
    if unknown:
        raise HarnessLaunchError("unknown_config_key", f"unknown config keys: {unknown}")
    port = config.get("port")
    if not _is_int(port) or port < 1 or port > 65535:
        raise HarnessLaunchError("invalid_port", f"port out of range: {port!r}")
    for host_key in ("hostname", "host"):
        if host_key in config and config[host_key] is not None:
            if config[host_key] != LOOPBACK_HOST:
                raise HarnessLaunchError(
                    "non_loopback_host", f"{host_key} must be {LOOPBACK_HOST}"
                )
    extra_env = _validate_extra_env(config.get("env"))
    root = _resolve_sandbox(sandbox, config)

    private_paths: dict[str, Path] = {
        "HOME": root / "home",
        "XDG_CONFIG_HOME": root / "config",
        "XDG_CACHE_HOME": root / "cache",
        "XDG_DATA_HOME": root / "data",
        "XDG_STATE_HOME": root / "state",
        "XDG_RUNTIME_DIR": root / "runtime",
        "TMPDIR": root / "tmp",
    }
    if kind == "codex":
        private_paths["CODEX_HOME"] = root / "codex-home"

    env: dict[str, str] = {"PATH": DEFAULT_PATH}
    for name, path in private_paths.items():
        env[name] = str(path)
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    env["NO_COLOR"] = "1"
    env.update(extra_env)

    for name, value in env.items():
        upper = name.upper()
        if any(marker in upper for marker in FORBIDDEN_ENV_MARKERS):
            raise HarnessLaunchError("forbidden_env", f"forbidden env var: {name}")
        if "\r" in value or "\n" in value or "\x00" in value:
            raise HarnessLaunchError("invalid_env_value", f"invalid value for {name}")
    for name in private_paths:
        candidate = Path(env[name])
        try:
            candidate.relative_to(root)
        except ValueError as exc:  # pragma: no cover - defensive
            raise HarnessLaunchError("env_not_isolated", f"{name} escapes sandbox") from exc

    if kind == "opencode":
        argv = (
            "opencode",
            "serve",
            "--hostname",
            LOOPBACK_HOST,
            "--port",
            str(port),
        )
    else:
        argv = (
            "codex",
            "app-server",
            "--listen",
            f"ws://{LOOPBACK_HOST}:{port}",
        )
    cwd = str(root / "home")
    env_items = tuple(sorted(env.items()))
    private_items = tuple(sorted((name, str(path)) for name, path in private_paths.items()))
    plan_body = {
        "kind": kind,
        "argv": list(argv),
        "host": LOOPBACK_HOST,
        "port": port,
        "cwd": cwd,
        "env": dict(env_items),
        "private_dirs": dict(private_items),
        "sandbox_root": str(root),
    }
    return HarnessLaunchPlan(
        kind=kind,
        argv=argv,
        host=LOOPBACK_HOST,
        port=port,
        cwd=cwd,
        env_items=env_items,
        private_dirs=private_items,
        sandbox_root=str(root),
        plan_sha256=_digest(plan_body),
    )


def _blocked_handle(
    kind: object,
    *,
    plan: HarnessLaunchPlan | None = None,
    reason: str,
    gaps: tuple[str, ...],
    failures: tuple[str, ...] = (),
    verdict: str = "BLOCKED",
    lifecycle_state: str = "blocked",
    sandbox: object = None,
) -> HarnessHandle:
    return HarnessHandle(
        kind=plan.kind if plan is not None else (kind if isinstance(kind, str) else None),
        plan=plan,
        planned_argv=plan.argv if plan is not None else (),
        host=plan.host if plan is not None else None,
        port=plan.port if plan is not None else None,
        verdict=verdict,
        reason=reason,
        gaps=gaps,
        failures=failures,
        exit_code=EXIT[verdict],
        lifecycle_state=lifecycle_state,
        spawned=False,
        sandbox=sandbox,
    )


def _binding_problems(raw: object, plan: HarnessLaunchPlan) -> tuple[str, list[str]]:
    if not isinstance(raw, Mapping):
        return "binding_invalid", []
    allowed = {"pid", "argv", "cwd", "env", "host", "port", "kind", "listen_url"}
    unexpected = sorted(set(raw) - allowed)
    if unexpected:
        return "binding_invalid", []
    pid = raw.get("pid")
    if not _is_int(pid) or pid <= 0:
        return "binding_invalid", []
    failures: list[str] = []
    if "argv" in raw:
        argv = raw.get("argv")
        if not isinstance(argv, (list, tuple)) or tuple(argv) != plan.argv:
            failures.append("binding_mismatch:argv")
    if "cwd" in raw and raw.get("cwd") != plan.cwd:
        failures.append("binding_mismatch:cwd")
    if "env" in raw:
        env = raw.get("env")
        if not isinstance(env, Mapping) or dict(env) != plan.env:
            failures.append("binding_mismatch:env")
    if "host" in raw and raw.get("host") != plan.host:
        failures.append("binding_mismatch:host")
    if "port" in raw and raw.get("port") != plan.port:
        failures.append("binding_mismatch:port")
    if "kind" in raw and raw.get("kind") != plan.kind:
        failures.append("binding_mismatch:kind")
    if "listen_url" in raw and raw.get("listen_url") != plan.listen_url:
        failures.append("binding_mismatch:listen_url")
    return "ok" if not failures else "binding_mismatch", failures


def start_harness(
    kind: object,
    config: object,
    sandbox: object = None,
    spawner: Callable[[HarnessLaunchPlan], object] | None = None,
) -> HarnessHandle:
    """Plan and (only via injected fake spawner) bind a harness process."""

    try:
        plan = build_launch_plan(kind, config, sandbox)
    except HarnessLaunchError as exc:
        return _blocked_handle(
            kind,
            reason=exc.code,
            gaps=(exc.code,),
            sandbox=sandbox,
        )
    if spawner is None:
        return _blocked_handle(
            kind,
            plan=plan,
            reason=BLOCKED_REASON_UNIMPLEMENTED,
            gaps=(BLOCKED_REASON_UNIMPLEMENTED,),
            sandbox=sandbox,
        )
    if not callable(spawner):
        return _blocked_handle(
            kind,
            plan=plan,
            reason="spawner_invalid",
            gaps=("spawner_invalid",),
            sandbox=sandbox,
        )
    try:
        bound = spawner(plan)
    except Exception as exc:  # noqa: BLE001 - fail closed on injected spawner
        return _blocked_handle(
            kind,
            plan=plan,
            reason=f"spawner_error:{type(exc).__name__}",
            gaps=(f"spawner_error:{type(exc).__name__}",),
            sandbox=sandbox,
        )
    status, failures = _binding_problems(bound, plan)
    if status == "binding_invalid":
        return _blocked_handle(
            kind,
            plan=plan,
            reason="binding_invalid",
            gaps=("binding_invalid",),
            sandbox=sandbox,
        )
    if status == "binding_mismatch":
        return _blocked_handle(
            kind,
            plan=plan,
            reason="binding_mismatch",
            gaps=(),
            failures=tuple(failures),
            verdict="FAIL",
            lifecycle_state="failed",
            sandbox=sandbox,
        )
    assert isinstance(bound, Mapping)
    return HarnessHandle(
        kind=plan.kind,
        plan=plan,
        planned_argv=plan.argv,
        host=plan.host,
        port=plan.port,
        pid=bound["pid"],
        verdict="PASS",
        reason=None,
        gaps=(),
        failures=(),
        exit_code=EXIT["PASS"],
        lifecycle_state="spawned",
        spawned=True,
        synthetic=True,
        sandbox=sandbox,
    )


def _ready_failure(
    handle: HarnessHandle,
    reason: str,
    gaps: list[str],
    *,
    digest: str | None = None,
) -> HarnessReadyReceipt:
    verdict = "BLOCKED"
    receipt = HarnessReadyReceipt(
        verdict=verdict,
        exit_code=EXIT[verdict],
        reason=reason,
        gaps=tuple(gaps),
        failures=(),
        kind=handle.plan.kind if handle.plan is not None else handle.kind,
        pid=handle.pid,
        host=handle.plan.host if handle.plan is not None else handle.host,
        port=handle.plan.port if handle.plan is not None else handle.port,
        connection_id=None,
        probe_digest=digest,
        synthetic=handle.synthetic,
        lifecycle_state=handle.lifecycle_state,
    )
    handle.verdict = verdict
    handle.reason = reason
    handle.gaps = tuple(gaps)
    handle.exit_code = EXIT[verdict]
    return receipt


def wait_ready(
    handle: HarnessHandle,
    probe: Callable[[HarnessHandle], object] | None = None,
) -> HarnessReadyReceipt:
    """Require injected independent-connection readiness facts; missing -> BLOCKED."""

    if not isinstance(handle, HarnessHandle):
        return HarnessReadyReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            "handle_invalid",
            ("handle_invalid",),
            (),
            None,
            None,
            None,
            None,
            None,
            None,
            True,
            "blocked",
        )
    if handle.ready_receipt is not None and handle.ready_receipt.verdict == "PASS":
        return handle.ready_receipt
    if handle.stop_receipt is not None or handle.lifecycle_state == "stopped":
        return _ready_failure(handle, "handle_stopped", ["handle_stopped"])
    plan = handle.plan
    if handle.lifecycle_state not in ("spawned", "ready") or plan is None or handle.pid is None:
        return _ready_failure(handle, "handle_not_running", ["handle_not_running"])
    if probe is None:
        return _ready_failure(handle, "probe_missing", ["probe_missing"])
    if not callable(probe):
        return _ready_failure(handle, "probe_invalid", ["probe_invalid"])
    try:
        raw = probe(handle)
    except Exception as exc:  # noqa: BLE001 - fail closed on injected probe
        reason = f"probe_error:{type(exc).__name__}"
        return _ready_failure(handle, reason, [reason])
    if not isinstance(raw, Mapping):
        return _ready_failure(handle, "probe_facts_invalid", ["probe_facts_invalid"])
    facts = dict(raw)
    try:
        digest = hashlib.sha256(
            json.dumps(facts, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
                "ascii"
            )
        ).hexdigest()
    except (TypeError, ValueError):
        return _ready_failure(handle, "probe_facts_invalid", ["probe_facts_invalid"])

    gaps: list[str] = []
    for name in READY_REQUIRED_FACTS:
        if name not in facts or facts[name] is None:
            gaps.append(f"missing_probe_fact:{name}")
    if not gaps:
        if not _is_int(facts["pid"]) or facts["pid"] != handle.pid:
            gaps.append("probe_fact_mismatch:pid")
        if facts["host"] != plan.host or facts["host"] != LOOPBACK_HOST:
            gaps.append("probe_fact_mismatch:host")
        if not _is_int(facts["port"]) or facts["port"] != plan.port:
            gaps.append("probe_fact_mismatch:port")
        if facts["connected"] is not True:
            gaps.append("probe_fact_mismatch:connected")
        if facts["independent_connection"] is not True:
            gaps.append("probe_fact_mismatch:independent_connection")
        connection_id = facts["connection_id"]
        if (
            not isinstance(connection_id, str)
            or not connection_id
            or len(connection_id) > 128
            or any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in connection_id)
        ):
            gaps.append("invalid_probe_fact:connection_id")
        if "kind" in facts and facts["kind"] != plan.kind:
            gaps.append("probe_fact_mismatch:kind")
        if "process_alive" in facts:
            if type(facts["process_alive"]) is not bool:
                gaps.append("invalid_probe_fact:process_alive")
            elif not facts["process_alive"]:
                gaps.append("probe_fact_mismatch:process_alive")
    if gaps:
        return _ready_failure(handle, gaps[0], gaps, digest=digest)

    receipt = HarnessReadyReceipt(
        verdict="PASS",
        exit_code=EXIT["PASS"],
        reason=None,
        gaps=(),
        failures=(),
        kind=plan.kind,
        pid=handle.pid,
        host=plan.host,
        port=plan.port,
        connection_id=str(facts["connection_id"]),
        probe_digest=digest,
        synthetic=handle.synthetic,
        lifecycle_state="ready",
    )
    handle.verdict = "PASS"
    handle.reason = None
    handle.gaps = ()
    handle.failures = ()
    handle.exit_code = EXIT["PASS"]
    handle.lifecycle_state = "ready"
    handle.ready_receipt = receipt
    return receipt


def _stop_receipt(
    handle: HarnessHandle,
    verdict: str,
    reason: str | None,
    gaps: tuple[str, ...],
    failures: tuple[str, ...],
    *,
    digest: str | None,
    pid_alive: bool | None = None,
    port_listening: bool | None = None,
    remaining_pids: tuple[int, ...] = (),
) -> HarnessStopReceipt:
    return HarnessStopReceipt(
        verdict=verdict,
        exit_code=EXIT[verdict],
        reason=reason,
        gaps=gaps,
        failures=failures,
        kind=handle.plan.kind if handle.plan is not None else handle.kind,
        pid=handle.pid,
        pid_alive=pid_alive,
        port_listening=port_listening,
        remaining_pids=remaining_pids,
        probe_digest=digest,
        synthetic=handle.synthetic,
        lifecycle_state="stopped" if verdict == "PASS" else "failed" if verdict == "FAIL" else handle.lifecycle_state,
    )


def stop(
    handle: HarnessHandle,
    cleanup: Callable[[HarnessHandle], object] | None = None,
) -> HarnessStopReceipt:
    """Validate cleanup facts; missing -> BLOCKED, residue -> FAIL, idempotent."""

    if not isinstance(handle, HarnessHandle):
        return HarnessStopReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            "handle_invalid",
            ("handle_invalid",),
            (),
            None,
            None,
            None,
            None,
            (),
            None,
            True,
            "blocked",
        )
    if handle.stop_receipt is not None:
        return handle.stop_receipt
    if cleanup is None:
        receipt = _stop_receipt(
            handle,
            "BLOCKED",
            "cleanup_probe_missing",
            ("cleanup_probe_missing",),
            (),
            digest=None,
        )
        handle.verdict = "BLOCKED"
        handle.reason = receipt.reason
        handle.gaps = receipt.gaps
        handle.exit_code = EXIT["BLOCKED"]
        return receipt
    if not callable(cleanup):
        return _stop_receipt(
            handle,
            "BLOCKED",
            "cleanup_probe_invalid",
            ("cleanup_probe_invalid",),
            (),
            digest=None,
        )
    try:
        raw = cleanup(handle)
    except Exception as exc:  # noqa: BLE001 - fail closed on injected probe
        reason = f"cleanup_probe_error:{type(exc).__name__}"
        return _stop_receipt(handle, "BLOCKED", reason, (reason,), (), digest=None)
    if not isinstance(raw, Mapping):
        return _stop_receipt(
            handle,
            "BLOCKED",
            "cleanup_facts_invalid",
            ("cleanup_facts_invalid",),
            (),
            digest=None,
        )
    facts = dict(raw)
    try:
        digest = hashlib.sha256(
            json.dumps(facts, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
                "ascii"
            )
        ).hexdigest()
    except (TypeError, ValueError):
        return _stop_receipt(
            handle,
            "BLOCKED",
            "cleanup_facts_invalid",
            ("cleanup_facts_invalid",),
            (),
            digest=None,
        )
    gaps: list[str] = []
    failures: list[str] = []
    for name in CLEANUP_REQUIRED_FACTS:
        if name not in facts or facts[name] is None:
            gaps.append(f"missing_cleanup_fact:{name}")
    pid_alive = facts.get("pid_alive")
    if pid_alive is not None:
        if type(pid_alive) is not bool:
            gaps.append("invalid_cleanup_fact:pid_alive")
        elif pid_alive:
            failures.append("residual_process")
    port_listening = facts.get("port_listening")
    if port_listening is not None:
        if type(port_listening) is not bool:
            gaps.append("invalid_cleanup_fact:port_listening")
        elif port_listening:
            failures.append("port_still_listening")
    remaining_raw = facts.get("remaining_pids")
    remaining: tuple[int, ...] = ()
    if remaining_raw is not None:
        if not isinstance(remaining_raw, (list, tuple)):
            gaps.append("invalid_cleanup_fact:remaining_pids")
        else:
            bad = False
            collected: list[int] = []
            for item in remaining_raw:
                if not _is_int(item) or item <= 0:
                    bad = True
                    break
                collected.append(item)
            if bad:
                gaps.append("invalid_cleanup_fact:remaining_pids")
            else:
                remaining = tuple(collected)
                if remaining:
                    failures.append("residual_pids")
    verdict = _verdict(gaps, failures)
    reason = (gaps or failures or [None])[0]
    receipt = _stop_receipt(
        handle,
        verdict,
        reason,
        tuple(gaps),
        tuple(failures),
        digest=digest,
        pid_alive=pid_alive if type(pid_alive) is bool else None,
        port_listening=port_listening if type(port_listening) is bool else None,
        remaining_pids=remaining,
    )
    if verdict == "PASS":
        handle.lifecycle_state = "stopped"
        handle.verdict = "PASS"
        handle.reason = None
        handle.gaps = ()
        handle.failures = ()
        handle.exit_code = EXIT["PASS"]
        handle.stop_receipt = receipt
    elif verdict == "FAIL":
        handle.lifecycle_state = "failed"
        handle.verdict = "FAIL"
        handle.reason = reason
        handle.failures = tuple(failures)
        handle.exit_code = EXIT["FAIL"]
        handle.stop_receipt = receipt
    else:
        handle.verdict = "BLOCKED"
        handle.reason = reason
        handle.gaps = tuple(gaps)
        handle.exit_code = EXIT["BLOCKED"]
    return receipt
