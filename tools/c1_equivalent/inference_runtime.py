"""S3 offline local inference runtime skeleton: lifecycle and budget contract.

This module models the real ``llama-server`` lifecycle without ever starting
it: no subprocess is spawned, no HTTP/socket is opened, no network library is
imported and no model is loaded. ``start`` performs offline validation and
planning; without an injected fake ``spawner`` it always returns BLOCKED
(``real_inference_execution_not_implemented``). Injected probes/spawners are
test-only doubles for binding and receipt semantics. Results are not C-1
evidence; C-1 remains unmet.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import local_inference as li
from . import provider_protocol as pp
from . import supervisor as sup
from .gate import EXIT

ROLE_INFERENCE = "inference"
BLOCKED_REASON_UNIMPLEMENTED = "real_inference_execution_not_implemented"
INFERENCE_BUDGET_FIELDS = (
    "case_seconds",
    "batch_seconds",
    "load_seconds",
    "first_response_seconds",
    "turn_seconds",
    "cleanup_seconds",
    "cpu_seconds",
    "mem_bytes",
    "pid_limit",
    "output_bytes",
    "raw_bytes",
    "disk_bytes",
    "request_limit",
    "token_limit",
)
_INFERENCE_INT_FIELDS = frozenset(
    ("mem_bytes", "pid_limit", "output_bytes", "raw_bytes", "disk_bytes", "request_limit", "token_limit")
)
_BASE_BUDGET_FIELDS = sup.BUDGET_FIELDS
_USAGE_REQUIRED = (
    "elapsed_seconds",
    "load_seconds",
    "first_response_seconds",
    "turn_seconds",
    "cleanup_seconds",
    "cpu_seconds",
    "mem_bytes",
    "pid_count",
    "output_bytes",
    "raw_bytes",
    "disk_bytes",
    "request_count",
    "tokens_used",
)
_BINDING_REQUIRED = sup.BINDING_REQUIRED
_READY_PROBE_REQUIRED = ("health", "models", "generation")
_STOP_PROBE_REQUIRED = (
    "process_exited",
    "port_released",
    "model_listening",
    "budget_reclaimed",
    "cleanup_elapsed_seconds",
)


class InferenceRuntimeError(li.LocalInferenceError):
    """Fail-closed runtime validation error (maps to BLOCKED by default)."""

    def __init__(self, code: str, *, gaps: Sequence[str] = (), verdict: str = "BLOCKED") -> None:
        super().__init__(code)
        self.verdict = verdict
        self.exit_code = EXIT[verdict]
        self.gaps = tuple(gaps or (code,))

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "reason": self.code,
            "gaps": list(self.gaps),
        }


def _is_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and value == value
        and value not in (float("inf"), float("-inf"))
    )


def _is_int(value: object) -> bool:
    return type(value) is int


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and li.HEX64.fullmatch(value) is not None


@dataclass(frozen=True)
class InferenceBudget:
    """Closed S3 budget: supervisor ceilings plus lifecycle/throughput limits."""

    case_seconds: float
    batch_seconds: float
    load_seconds: float
    first_response_seconds: float
    turn_seconds: float
    cleanup_seconds: float
    cpu_seconds: float
    mem_bytes: int
    pid_limit: int
    output_bytes: int
    raw_bytes: int
    disk_bytes: int
    request_limit: int
    token_limit: int

    @classmethod
    def from_mapping(cls, data: object) -> InferenceBudget:
        if isinstance(data, cls):
            return validate_budget(data)
        if not isinstance(data, Mapping):
            raise InferenceRuntimeError("budget_invalid", gaps=("budget_not_mapping",))
        keys = set(data)
        expected = set(INFERENCE_BUDGET_FIELDS)
        missing = sorted(expected - keys)
        unknown = sorted(keys - expected)
        gaps: list[str] = []
        if missing:
            gaps.extend(f"missing_budget_field:{name}" for name in missing)
        if unknown:
            gaps.extend(f"unknown_budget_field:{name}" for name in unknown)
        if gaps:
            raise InferenceRuntimeError("budget_invalid", gaps=gaps)
        return validate_budget(cls(**{name: data[name] for name in INFERENCE_BUDGET_FIELDS}))

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in INFERENCE_BUDGET_FIELDS}

    def base_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in _BASE_BUDGET_FIELDS}


def validate_budget(budget: object) -> InferenceBudget:
    if isinstance(budget, Mapping):
        return InferenceBudget.from_mapping(budget)
    if not isinstance(budget, InferenceBudget):
        raise InferenceRuntimeError("budget_invalid", gaps=("budget_not_mapping",))
    gaps: list[str] = []
    for name in INFERENCE_BUDGET_FIELDS:
        value = getattr(budget, name)
        if name in _INFERENCE_INT_FIELDS:
            if not _is_int(value) or value <= 0:
                gaps.append(f"invalid_budget_field:{name}")
        elif not _is_number(value) or float(value) <= 0:
            gaps.append(f"invalid_budget_field:{name}")
    if gaps:
        raise InferenceRuntimeError("budget_invalid", gaps=gaps)
    try:
        sup.validate_budget(budget.base_dict())
    except sup.SupervisorError as exc:
        raise InferenceRuntimeError("budget_invalid", gaps=exc.gaps) from exc
    return budget


def _budget_required(budget: object) -> InferenceBudget:
    if budget is None:
        raise InferenceRuntimeError("budget_missing", gaps=("missing_budget",))
    return validate_budget(budget)


def _resolve_profile(profile: object) -> li.InferenceProfile:
    if isinstance(profile, li.InferenceProfile):
        li.validate_profile(profile)
        return profile
    if isinstance(profile, (str, Path)):
        return li.load_profile(profile)
    raise li.ProfileError("profile_type")


def _digest(obj: object) -> str:
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=repr)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _asset_fingerprints(profile: li.InferenceProfile) -> dict[str, str]:
    return {
        "model_sha256": profile.model_sha256,
        "server_sha256": profile.server_sha256,
    }


@dataclass
class InferenceHandle:
    """Lifecycle handle bound to an offline/planned inference process."""

    profile: li.InferenceProfile
    planned_argv: tuple[str, ...]
    bound_process: dict[str, Any] | None
    bound_role: str
    host: str
    port: int
    model_alias: str
    asset_fingerprints: dict[str, str]
    profile_fingerprint: str
    lifecycle_state: str
    verdict: str = "BLOCKED"
    reason: str | None = None
    gaps: tuple[str, ...] = ()
    failures: tuple[str, ...] = ()
    exit_code: int = EXIT["BLOCKED"]
    budget: dict[str, Any] = field(default_factory=dict)
    sandbox: Any = None
    spawned: bool = False
    ready_receipt: ReadyReceipt | None = None
    stop_receipt: StopReceipt | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_fingerprint": self.profile_fingerprint,
            "planned_argv": list(self.planned_argv),
            "bound_process": self.bound_process,
            "bound_role": self.bound_role,
            "host": self.host,
            "port": self.port,
            "model_alias": self.model_alias,
            "asset_fingerprints": dict(self.asset_fingerprints),
            "lifecycle_state": self.lifecycle_state,
            "verdict": self.verdict,
            "reason": self.reason,
            "gaps": list(self.gaps),
            "failures": list(self.failures),
            "exit_code": self.exit_code,
            "budget": dict(self.budget),
            "spawned": self.spawned,
        }


@dataclass(frozen=True)
class ReadyReceipt:
    verdict: str
    exit_code: int
    reason: str | None
    gaps: tuple[str, ...]
    failures: tuple[str, ...]
    model_alias: str | None
    health_status: str | None
    probe_digest: str | None
    probe_keys: tuple[str, ...]
    elapsed_seconds: float | None
    deadline: float | None
    lifecycle_state: str = "ready"

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "reason": self.reason,
            "gaps": list(self.gaps),
            "failures": list(self.failures),
            "model_alias": self.model_alias,
            "health_status": self.health_status,
            "probe_digest": self.probe_digest,
            "probe_keys": list(self.probe_keys),
            "elapsed_seconds": self.elapsed_seconds,
            "deadline": self.deadline,
            "lifecycle_state": self.lifecycle_state,
        }


@dataclass(frozen=True)
class StopReceipt:
    verdict: str
    exit_code: int
    reason: str | None
    gaps: tuple[str, ...]
    failures: tuple[str, ...]
    probe_digest: str | None
    cleanup_elapsed_seconds: float | None
    lifecycle_state: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "exit_code": self.exit_code,
            "reason": self.reason,
            "gaps": list(self.gaps),
            "failures": list(self.failures),
            "probe_digest": self.probe_digest,
            "cleanup_elapsed_seconds": self.cleanup_elapsed_seconds,
            "lifecycle_state": self.lifecycle_state,
        }


def _verdict(gaps: Sequence[str], failures: Sequence[str]) -> str:
    if gaps:
        return "BLOCKED"
    if failures:
        return "FAIL"
    return "PASS"


def _blocked_handle(
    profile: li.InferenceProfile,
    argv: list[str],
    *,
    state: str,
    reason: str,
    gaps: Sequence[str] = (),
    failures: Sequence[str] = (),
    budget: dict[str, Any] | None = None,
    sandbox: object = None,
    verdict: str | None = None,
) -> InferenceHandle:
    verdict = verdict or _verdict(gaps, failures)
    return InferenceHandle(
        profile=profile,
        planned_argv=tuple(argv),
        bound_process=None,
        bound_role=ROLE_INFERENCE,
        host=profile.host,
        port=profile.port,
        model_alias=profile.model_alias,
        asset_fingerprints=_asset_fingerprints(profile),
        profile_fingerprint=li.profile_fingerprint(profile),
        lifecycle_state=state,
        verdict=verdict,
        reason=reason,
        gaps=tuple(gaps),
        failures=tuple(failures),
        exit_code=EXIT[verdict],
        budget=dict(budget or {}),
        sandbox=sandbox,
    )


def _bound_process_dict(value: object) -> dict[str, Any] | None:
    if isinstance(value, sup.BoundProcess):
        return value.to_dict()
    if isinstance(value, Mapping):
        try:
            return dict(value)
        except Exception:
            return None
    if hasattr(value, "to_dict"):
        try:
            data = value.to_dict()
        except Exception:
            return None
        if isinstance(data, Mapping):
            return dict(data)
    return None


def _validate_binding(
    observed: Mapping[str, Any],
    profile: li.InferenceProfile,
) -> tuple[list[str], list[str]]:
    gaps: list[str] = []
    failures: list[str] = []
    for name in _BINDING_REQUIRED:
        if name not in observed or observed[name] is None:
            gaps.append(f"missing_binding_fact:{name}")
    if gaps:
        return gaps, failures
    role = observed.get("role")
    if role != ROLE_INFERENCE:
        failures.append("binding_role_mismatch")
    pid = observed.get("pid")
    if not _is_int(pid) or pid <= 0:
        gaps.append("invalid_binding_fact:pid")
    start = observed.get("start_ticks")
    if isinstance(start, bool) or not isinstance(start, (str, int)) or str(start) == "":
        gaps.append("invalid_binding_fact:start_ticks")
    digest = observed.get("exe_sha256")
    if not _is_hex64(digest):
        gaps.append("invalid_binding_fact:exe_sha256")
    elif digest != profile.server_sha256:
        failures.append("binding_exe_sha256_mismatch")
    namespaces = observed.get("namespaces")
    if not isinstance(namespaces, Mapping):
        gaps.append("invalid_binding_fact:namespaces")
    else:
        for name in sup.REQUIRED_NAMESPACES:
            value = namespaces.get(name)
            if not isinstance(value, str) or not value:
                gaps.append(f"missing_binding_fact:namespaces.{name}")
    uid_map = observed.get("uid_map")
    if not isinstance(uid_map, str) or not uid_map.strip():
        gaps.append("invalid_binding_fact:uid_map")
    fds = observed.get("fds")
    if not isinstance(fds, Sequence) or isinstance(fds, (str, bytes)):
        gaps.append("invalid_binding_fact:fds")
    else:
        normalized_fds = []
        for fd in fds:
            if not _is_int(fd) or fd < 0:
                gaps.append("invalid_binding_fact:fds")
                break
            normalized_fds.append(fd)
        else:
            if set(normalized_fds) - set(sup.STD_FDS):
                failures.append("inherited_fd")
    sockets = observed.get("sockets")
    if not isinstance(sockets, Sequence) or isinstance(sockets, (str, bytes)):
        gaps.append("invalid_binding_fact:sockets")
    else:
        expected_local = f"127.0.0.1:{profile.port}"
        listening_expected = False
        for item in sockets:
            if isinstance(item, sup.SocketFact):
                sock = item.to_dict()
            elif isinstance(item, Mapping):
                sock = dict(item)
            else:
                gaps.append("invalid_binding_fact:sockets")
                break
            local = sock.get("local")
            state = sock.get("state")
            if not isinstance(local, str) or not local or not isinstance(state, str) or not state:
                gaps.append("invalid_binding_fact:sockets")
                break
            if state == "LISTEN":
                host_port = local.rsplit(":", 1)
                if len(host_port) == 2 and host_port[1] == str(profile.port):
                    if host_port[0] != li.LOOPBACK_HOST:
                        failures.append("socket_not_loopback")
                    elif local == expected_local:
                        listening_expected = True
        if not gaps and not failures and not listening_expected:
            gaps.append("binding_socket_missing")
    return gaps, failures


def start(
    profile: object,
    sandbox: object = None,
    budget: object = None,
    spawner: Callable[[Mapping[str, Any]], object] | None = None,
) -> InferenceHandle:
    """Offline validation/planning; spawns only through an injected fake spawner."""

    parsed_profile = _resolve_profile(profile)
    parsed_budget = _budget_required(budget)
    argv = li.build_server_argv(parsed_profile)
    assets = li.verify_assets(parsed_profile)
    budget_dict = parsed_budget.to_dict()

    if assets.verdict == "BLOCKED":
        gaps = tuple(assets.facts.get("gaps") or ("asset_check_blocked",))
        return _blocked_handle(
            parsed_profile,
            argv,
            state="blocked",
            reason="assets_missing",
            gaps=gaps,
            budget=budget_dict,
            sandbox=sandbox,
        )
    if assets.verdict == "FAIL":
        failures = tuple(assets.facts.get("failures") or ("asset_mismatch",))
        return _blocked_handle(
            parsed_profile,
            argv,
            state="failed",
            reason="asset_mismatch",
            failures=failures,
            budget=budget_dict,
            sandbox=sandbox,
            verdict="FAIL",
        )

    plan: dict[str, Any] = {
        "role": ROLE_INFERENCE,
        "argv": argv,
        "profile_fingerprint": li.profile_fingerprint(parsed_profile),
        "host": parsed_profile.host,
        "port": parsed_profile.port,
        "model_alias": parsed_profile.model_alias,
        "asset_fingerprints": _asset_fingerprints(parsed_profile),
        "asset_check": assets.verdict,
        "budget": budget_dict,
        "sandbox": sandbox,
        "host_paths": {
            "model_path": parsed_profile.model_path,
            "server_path": parsed_profile.server_path,
        },
    }

    if spawner is None:
        return _blocked_handle(
            parsed_profile,
            argv,
            state="blocked",
            reason=BLOCKED_REASON_UNIMPLEMENTED,
            gaps=(BLOCKED_REASON_UNIMPLEMENTED,),
            budget=budget_dict,
            sandbox=sandbox,
        )

    try:
        bound_raw = spawner(plan)
    except Exception as exc:  # noqa: BLE001 - fail closed on injected spawner
        return _blocked_handle(
            parsed_profile,
            argv,
            state="blocked",
            reason="spawner_error",
            gaps=(f"spawner_error:{type(exc).__name__}",),
            budget=budget_dict,
            sandbox=sandbox,
        )
    bound = _bound_process_dict(bound_raw)
    if bound is None:
        return _blocked_handle(
            parsed_profile,
            argv,
            state="blocked",
            reason="binding_invalid",
            gaps=("bound_process_invalid",),
            budget=budget_dict,
            sandbox=sandbox,
        )
    gaps, failures = _validate_binding(bound, parsed_profile)
    verdict = _verdict(gaps, failures)
    if verdict != "PASS":
        return _blocked_handle(
            parsed_profile,
            argv,
            state="failed" if verdict == "FAIL" else "blocked",
            reason="binding_mismatch" if failures else "binding_missing",
            gaps=gaps,
            failures=failures,
            budget=budget_dict,
            sandbox=sandbox,
            verdict=verdict,
        )
    return InferenceHandle(
        profile=parsed_profile,
        planned_argv=tuple(argv),
        bound_process=bound,
        bound_role=str(bound.get("role")),
        host=parsed_profile.host,
        port=parsed_profile.port,
        model_alias=parsed_profile.model_alias,
        asset_fingerprints=_asset_fingerprints(parsed_profile),
        profile_fingerprint=li.profile_fingerprint(parsed_profile),
        lifecycle_state="spawned",
        verdict="PASS",
        reason=None,
        exit_code=EXIT["PASS"],
        budget=budget_dict,
        sandbox=sandbox,
        spawned=True,
    )


def _validate_models(models: object, profile: li.InferenceProfile) -> tuple[list[str], list[str]]:
    gaps: list[str] = []
    failures: list[str] = []
    if models is None:
        return ["missing_probe_fact:models"], []
    items: object = models
    if isinstance(models, Mapping):
        if "error" in models and models["error"]:
            return [], ["models_response_error"]
        items = models.get("data")
        if items is None:
            items = models.get("models")
    if not isinstance(items, list) or not items:
        return ["invalid_probe_fact:models"], []
    ids: list[str] = []
    for item in items:
        if isinstance(item, str):
            if not item.strip():
                gaps.append("invalid_probe_fact:models")
                return gaps, failures
            ids.append(item)
        elif isinstance(item, Mapping):
            model_id = item.get("id") or item.get("model") or item.get("name")
            if not isinstance(model_id, str) or not model_id.strip():
                gaps.append("invalid_probe_fact:models")
                return gaps, failures
            ids.append(model_id)
        else:
            gaps.append("invalid_probe_fact:models")
            return gaps, failures
    if profile.model_alias not in ids:
        failures.append("models_alias_missing")
    return gaps, failures


def _validate_generation(
    generation: object, profile: li.InferenceProfile
) -> tuple[list[str], list[str]]:
    gaps: list[str] = []
    failures: list[str] = []
    if generation is None:
        return ["missing_probe_fact:generation"], []
    try:
        if isinstance(generation, Mapping) and "raw" in generation:
            route = generation.get("route", pp.CHAT_ROUTE)
            if not isinstance(route, str):
                return ["invalid_probe_fact:generation.route"], []
            reply = pp.normalize_reply(route, generation["raw"], profile)
        else:
            reply = pp.normalize_reply(pp.CHAT_ROUTE, generation, profile)
    except li.ValidationError as exc:
        failures.append(f"generation_invalid:{exc.code}")
        return gaps, failures
    except li.LocalInferenceError as exc:
        gaps.append(f"generation_unsupported:{exc.code}")
        return gaps, failures
    if reply.model != profile.model_alias:
        failures.append("generation_model_mismatch")
    return gaps, failures


def wait_ready(
    handle: InferenceHandle,
    deadline: float | None = None,
    probe: Callable[[InferenceHandle], object] | None = None,
) -> ReadyReceipt:
    """Validate health/models/generation evidence from an injected probe."""

    if not isinstance(handle, InferenceHandle):
        return ReadyReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            "handle_invalid",
            ("handle_invalid",),
            (),
            None,
            None,
            None,
            (),
            None,
            None,
            "blocked",
        )
    base = {
        "model_alias": handle.model_alias,
        "health_status": None,
        "probe_digest": None,
        "probe_keys": (),
        "elapsed_seconds": None,
        "deadline": deadline if _is_number(deadline) else None,
    }
    if handle.lifecycle_state not in ("spawned", "ready"):
        return ReadyReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            "handle_not_running",
            ("handle_not_running",),
            (),
            lifecycle_state="blocked",
            **base,
        )
    gaps: list[str] = []
    failures: list[str] = []
    if not _is_number(deadline) or float(deadline) <= 0:
        gaps.append("deadline_invalid")
    if probe is None:
        gaps.append("probe_missing")
    if gaps:
        return ReadyReceipt(
            _verdict(gaps, failures),
            EXIT[_verdict(gaps, failures)],
            gaps[0],
            tuple(gaps),
            tuple(failures),
            lifecycle_state="blocked",
            **base,
        )

    assert deadline is not None
    try:
        raw = probe(handle)
    except Exception as exc:  # noqa: BLE001 - fail closed on injected probe
        gaps.append(f"probe_error:{type(exc).__name__}")
        return ReadyReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            gaps[0],
            tuple(gaps),
            (),
            lifecycle_state="blocked",
            **base,
        )
    if not isinstance(raw, Mapping):
        gaps.append("probe_facts_invalid")
        return ReadyReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            gaps[0],
            tuple(gaps),
            (),
            lifecycle_state="blocked",
            **base,
        )
    facts = dict(raw)
    probe_digest = _digest(facts)
    probe_keys = tuple(sorted(str(key) for key in facts))
    elapsed = facts.get("elapsed_seconds")
    if elapsed is None:
        gaps.append("missing_probe_fact:elapsed_seconds")
    elif not _is_number(elapsed) or float(elapsed) < 0:
        gaps.append("invalid_probe_fact:elapsed_seconds")
    elif float(elapsed) > float(deadline):
        gaps.append("ready_timeout")

    for name in _READY_PROBE_REQUIRED:
        if name not in facts or facts[name] is None:
            gaps.append(f"missing_probe_fact:{name}")

    health_status: str | None = None
    health = facts.get("health")
    if health is not None:
        try:
            parsed_health = li.validate_health(health, profile=handle.profile)
            health_status = parsed_health["status"]
        except li.ValidationError as exc:
            failures.append(f"health_invalid:{exc.code}")
        except li.LocalInferenceError as exc:
            gaps.append(f"health_unsupported:{exc.code}")

    if "models" in facts and facts["models"] is not None:
        gap_items, fail_items = _validate_models(facts["models"], handle.profile)
        gaps.extend(gap_items)
        failures.extend(fail_items)

    if "generation" in facts and facts["generation"] is not None:
        gap_items, fail_items = _validate_generation(facts["generation"], handle.profile)
        gaps.extend(gap_items)
        failures.extend(fail_items)

    verdict = _verdict(gaps, failures)
    reason = (gaps or failures or [None])[0]
    receipt = ReadyReceipt(
        verdict=verdict,
        exit_code=EXIT[verdict],
        reason=reason,
        gaps=tuple(gaps),
        failures=tuple(failures),
        model_alias=handle.model_alias,
        health_status=health_status,
        probe_digest=probe_digest,
        probe_keys=probe_keys,
        elapsed_seconds=float(elapsed) if _is_number(elapsed) and elapsed >= 0 else None,
        deadline=float(deadline),
        lifecycle_state="ready" if verdict == "PASS" else ("failed" if verdict == "FAIL" else "blocked"),
    )
    handle.ready_receipt = receipt
    if verdict == "PASS":
        handle.lifecycle_state = "ready"
        handle.verdict = "PASS"
        handle.reason = None
        handle.exit_code = EXIT["PASS"]
    elif verdict == "FAIL":
        handle.lifecycle_state = "failed"
        handle.verdict = "FAIL"
        handle.reason = reason
        handle.failures = tuple(failures)
        handle.exit_code = EXIT["FAIL"]
    else:
        handle.verdict = "BLOCKED"
        handle.reason = reason
        handle.gaps = tuple(gaps)
        handle.exit_code = EXIT["BLOCKED"]
    return receipt


def stop(
    handle: InferenceHandle,
    cleanup_probe: Callable[[InferenceHandle], object] | None = None,
) -> StopReceipt:
    """Validate cleanup facts; missing -> BLOCKED, residue -> FAIL, PASS clean."""

    if not isinstance(handle, InferenceHandle):
        return StopReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            "handle_invalid",
            ("handle_invalid",),
            (),
            None,
            None,
            "blocked",
        )
    if handle.stop_receipt is not None:
        return handle.stop_receipt
    gaps: list[str] = []
    failures: list[str] = []
    if cleanup_probe is None:
        gaps.append("cleanup_probe_missing")
    if gaps:
        receipt = StopReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            gaps[0],
            tuple(gaps),
            (),
            None,
            None,
            handle.lifecycle_state,
        )
        return receipt
    try:
        raw = cleanup_probe(handle)
    except Exception as exc:  # noqa: BLE001 - fail closed on injected probe
        receipt = StopReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            f"cleanup_probe_error:{type(exc).__name__}",
            (f"cleanup_probe_error:{type(exc).__name__}",),
            (),
            None,
            None,
            handle.lifecycle_state,
        )
        return receipt
    if not isinstance(raw, Mapping):
        receipt = StopReceipt(
            "BLOCKED",
            EXIT["BLOCKED"],
            "cleanup_facts_invalid",
            ("cleanup_facts_invalid",),
            (),
            None,
            None,
            handle.lifecycle_state,
        )
        return receipt
    facts = dict(raw)
    probe_digest = _digest(facts)
    for name in _STOP_PROBE_REQUIRED:
        if name not in facts or facts[name] is None:
            gaps.append(f"missing_cleanup_fact:{name}")
    process_exited = facts.get("process_exited")
    if process_exited is not None:
        if not isinstance(process_exited, bool):
            gaps.append("invalid_cleanup_fact:process_exited")
        elif not process_exited:
            failures.append("residual_process")
    port_released = facts.get("port_released")
    if port_released is not None:
        if not isinstance(port_released, bool):
            gaps.append("invalid_cleanup_fact:port_released")
        elif not port_released:
            failures.append("port_still_listening")
    model_listening = facts.get("model_listening")
    if model_listening is not None:
        if not isinstance(model_listening, bool):
            gaps.append("invalid_cleanup_fact:model_listening")
        elif model_listening:
            failures.append("model_still_listening")
    budget_reclaimed = facts.get("budget_reclaimed")
    if budget_reclaimed is not None:
        if not isinstance(budget_reclaimed, bool):
            gaps.append("invalid_cleanup_fact:budget_reclaimed")
        elif not budget_reclaimed:
            failures.append("budget_not_reclaimed")
    elapsed = facts.get("cleanup_elapsed_seconds")
    if elapsed is not None:
        if not _is_number(elapsed) or float(elapsed) < 0:
            gaps.append("invalid_cleanup_fact:cleanup_elapsed_seconds")
        else:
            try:
                parsed_budget = validate_budget(handle.budget)
            except li.LocalInferenceError as exc:
                gaps.append(f"invalid_budget:{exc.code}")
            else:
                if float(elapsed) > float(parsed_budget.cleanup_seconds):
                    failures.append("cleanup_time_exceeded")

    verdict = _verdict(gaps, failures)
    reason = (gaps or failures or [None])[0]
    receipt = StopReceipt(
        verdict=verdict,
        exit_code=EXIT[verdict],
        reason=reason,
        gaps=tuple(gaps),
        failures=tuple(failures),
        probe_digest=probe_digest,
        cleanup_elapsed_seconds=float(elapsed) if _is_number(elapsed) and elapsed >= 0 else None,
        lifecycle_state="stopped" if verdict == "PASS" else handle.lifecycle_state,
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
        # BLOCKED cleanup stays retryable; do not cache as terminal.
    return receipt


def check_budget_usage(usage: object, budget: object) -> dict[str, Any]:
    """Compare observed usage to budget: over -> FAIL, missing -> BLOCKED."""

    gaps: list[str] = []
    failures: list[str] = []
    parsed_budget: InferenceBudget | None = None
    if budget is None:
        gaps.append("missing_budget")
    else:
        try:
            parsed_budget = validate_budget(budget)
        except li.LocalInferenceError as exc:
            gaps.append(f"invalid_budget:{exc.code}")
            gaps.extend(getattr(exc, "gaps", ()) or ())
    if not isinstance(usage, Mapping):
        gaps.append("usage_not_mapping")
        verdict = _verdict(gaps, failures)
        return {"verdict": verdict, "exit_code": EXIT[verdict], "gaps": sorted(set(gaps)), "failures": []}
    data = dict(usage)
    for name in _USAGE_REQUIRED:
        if name not in data or data[name] is None:
            gaps.append(f"missing_usage_field:{name}")
    for name in ("elapsed_seconds", "load_seconds", "first_response_seconds", "turn_seconds", "cleanup_seconds", "cpu_seconds"):
        value = data.get(name)
        if value is not None and (not _is_number(value) or float(value) < 0):
            gaps.append(f"invalid_usage_field:{name}")
    for name in ("mem_bytes", "pid_count", "output_bytes", "raw_bytes", "disk_bytes", "request_count", "tokens_used"):
        value = data.get(name)
        if value is not None and (not _is_int(value) or value < 0):
            gaps.append(f"invalid_usage_field:{name}")
    if "batch_elapsed_seconds" in data and data["batch_elapsed_seconds"] is not None:
        value = data["batch_elapsed_seconds"]
        if not _is_number(value) or float(value) < 0:
            gaps.append("invalid_usage_field:batch_elapsed_seconds")
    if parsed_budget is not None:
        checks = (
            ("elapsed_seconds", parsed_budget.case_seconds, "case_time_exceeded"),
            ("batch_elapsed_seconds", parsed_budget.batch_seconds, "batch_time_exceeded"),
            ("load_seconds", parsed_budget.load_seconds, "load_time_exceeded"),
            ("first_response_seconds", parsed_budget.first_response_seconds, "first_response_time_exceeded"),
            ("turn_seconds", parsed_budget.turn_seconds, "turn_time_exceeded"),
            ("cleanup_seconds", parsed_budget.cleanup_seconds, "cleanup_time_exceeded"),
            ("cpu_seconds", parsed_budget.cpu_seconds, "cpu_limit_exceeded"),
            ("mem_bytes", parsed_budget.mem_bytes, "mem_limit_exceeded"),
            ("pid_count", parsed_budget.pid_limit, "pid_limit_exceeded"),
            ("output_bytes", parsed_budget.output_bytes, "output_limit_exceeded"),
            ("raw_bytes", parsed_budget.raw_bytes, "raw_bytes_limit_exceeded"),
            ("disk_bytes", parsed_budget.disk_bytes, "disk_limit_exceeded"),
            ("request_count", parsed_budget.request_limit, "request_limit_exceeded"),
            ("tokens_used", parsed_budget.token_limit, "token_limit_exceeded"),
        )
        for field_name, limit, failure in checks:
            value = data.get(field_name)
            if _is_number(value) and float(value) > float(limit):
                failures.append(failure)
    verdict = _verdict(gaps, failures)
    return {
        "verdict": verdict,
        "exit_code": EXIT[verdict],
        "gaps": sorted(set(gaps)),
        "failures": sorted(set(failures)),
    }
