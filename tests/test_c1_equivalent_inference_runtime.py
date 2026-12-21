"""Offline tests for the C1-IA/1 S3 inference runtime and provider protocol.

Non-root, offline, no real llama-server, no model load, no HTTP/socket and no
subprocess. Fake spawners/probes are injected test doubles only.
"""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import gate  # noqa: E402
from tools.c1_equivalent import inference_runtime as ir  # noqa: E402
from tools.c1_equivalent import local_inference as li  # noqa: E402
from tools.c1_equivalent import provider_protocol as pp  # noqa: E402


def make_assets(tmp_path: Path) -> tuple[Path, Path]:
    model = tmp_path / "model.gguf"
    server = tmp_path / "llama-server"
    if not model.exists():
        model.write_bytes(b"weights")
    if not server.exists():
        server.write_bytes(b"binary")
    return model, server


def make_profile(tmp_path: Path, **overrides) -> li.InferenceProfile:
    model, server = make_assets(tmp_path)
    data = {
        "model_path": str(model),
        "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
        "server_path": str(server),
        "server_sha256": hashlib.sha256(server.read_bytes()).hexdigest(),
        "model_alias": "local-alias",
        "port": 18082,
    }
    data.update(overrides)
    return li.InferenceProfile(**data)


def make_budget(tmp_path: Path, **overrides) -> dict:
    del tmp_path
    data = {
        "case_seconds": 30,
        "batch_seconds": 120,
        "load_seconds": 10,
        "first_response_seconds": 5,
        "turn_seconds": 8,
        "cleanup_seconds": 5,
        "cpu_seconds": 10,
        "mem_bytes": 1024,
        "pid_limit": 8,
        "output_bytes": 2048,
        "raw_bytes": 4096,
        "disk_bytes": 8192,
        "request_limit": 4,
        "token_limit": 256,
    }
    data.update(overrides)
    return data


def make_binding(profile: li.InferenceProfile, **overrides) -> dict:
    data = {
        "role": "inference",
        "pid": 4321,
        "start_ticks": "12345",
        "exe_sha256": profile.server_sha256,
        "namespaces": {
            "user": "user:[100]",
            "net": "net:[101]",
            "mount": "mount:[102]",
            "pid": "pid:[103]",
            "ipc": "ipc:[104]",
            "uts": "uts:[105]",
        },
        "uid_map": "0 1000 1\n",
        "fds": [0, 1, 2],
        "sockets": [
            {
                "inode": "socket:[9001]",
                "local": f"127.0.0.1:{profile.port}",
                "peer": None,
                "state": "LISTEN",
            }
        ],
    }
    data.update(overrides)
    return data


def started_handle(tmp_path: Path, **profile_overrides) -> ir.InferenceHandle:
    profile = make_profile(tmp_path, **profile_overrides)
    handle = ir.start(
        profile,
        budget=make_budget(tmp_path),
        spawner=lambda plan: make_binding(profile),
    )
    assert handle.verdict == "PASS"
    return handle


def ready_facts(profile: li.InferenceProfile, **overrides) -> dict:
    facts = {
        "health": {"status": "ok", "model": profile.model_alias},
        "models": {"data": [{"id": profile.model_alias}]},
        "generation": {
            "model": profile.model_alias,
            "choices": [
                {
                    "message": {"role": "assistant", "content": "hello"},
                    "finish_reason": "stop",
                }
            ],
        },
        "elapsed_seconds": 1.0,
    }
    facts.update(overrides)
    return facts


def cleanup_facts(**overrides) -> dict:
    data = {
        "process_exited": True,
        "port_released": True,
        "model_listening": False,
        "budget_reclaimed": True,
        "cleanup_elapsed_seconds": 1.0,
    }
    data.update(overrides)
    return data


# -- module hygiene -------------------------------------------------------


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_modules_have_no_network_or_process_imports() -> None:
    forbidden = {
        "socket",
        "subprocess",
        "http",
        "https",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "asyncio",
        "ssl",
        "ftplib",
        "smtplib",
        "multiprocessing",
    }
    for name in ("inference_runtime.py", "provider_protocol.py"):
        imports = _imports(ROOT / "tools" / "c1_equivalent" / name)
        assert not (imports & forbidden), (name, imports & forbidden)


# -- budget and start -----------------------------------------------------


def test_start_requires_valid_budget(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    with pytest.raises(ir.InferenceRuntimeError) as exc:
        ir.start(profile, budget=None)
    assert exc.value.code == "budget_missing"
    assert exc.value.verdict == "BLOCKED"

    missing = make_budget(tmp_path)
    missing.pop("token_limit")
    with pytest.raises(ir.InferenceRuntimeError) as exc:
        ir.start(profile, budget=missing)
    assert exc.value.code == "budget_invalid"

    unknown = make_budget(tmp_path, surprise=1)
    with pytest.raises(ir.InferenceRuntimeError):
        ir.start(profile, budget=unknown)

    for field, value in (
        ("case_seconds", 0),
        ("mem_bytes", 0),
        ("request_limit", 1.5),
        ("case_seconds", 500),  # > batch_seconds
    ):
        bad = make_budget(tmp_path, **{field: value})
        with pytest.raises(ir.InferenceRuntimeError):
            ir.start(profile, budget=bad)


def test_start_without_spawner_is_fixed_blocked(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    handle = ir.start(profile, budget=make_budget(tmp_path))
    assert handle.verdict == "BLOCKED"
    assert handle.exit_code == gate.EXIT["BLOCKED"]
    assert handle.reason == "real_inference_execution_not_implemented"
    assert handle.lifecycle_state == "blocked"
    assert handle.spawned is False
    assert handle.bound_process is None
    assert handle.planned_argv == tuple(li.build_server_argv(profile))
    assert handle.asset_fingerprints == {
        "model_sha256": profile.model_sha256,
        "server_sha256": profile.server_sha256,
    }
    assert handle.profile_fingerprint == li.profile_fingerprint(profile)


def test_start_with_fake_spawner_binds_argv_and_assets(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    seen: list[dict] = []

    def spawner(plan: dict) -> dict:
        seen.append(plan)
        return make_binding(profile)

    handle = ir.start(profile, budget=make_budget(tmp_path), spawner=spawner)
    assert handle.verdict == "PASS"
    assert handle.lifecycle_state == "spawned"
    assert handle.spawned is True
    assert handle.bound_role == "inference"
    assert handle.bound_process is not None
    assert handle.bound_process["pid"] == 4321
    assert len(seen) == 1
    plan = seen[0]
    assert plan["role"] == "inference"
    assert plan["argv"] == li.build_server_argv(profile)
    assert plan["host"] == "127.0.0.1"
    assert plan["port"] == profile.port
    assert plan["model_alias"] == profile.model_alias
    assert plan["asset_fingerprints"] == {
        "model_sha256": profile.model_sha256,
        "server_sha256": profile.server_sha256,
    }
    assert plan["asset_check"] == "PASS"


def test_start_rejects_asset_mismatch_and_missing_without_spawning(tmp_path: Path) -> None:
    bad = make_profile(tmp_path, model_sha256="0" * 64)
    called = []
    handle = ir.start(
        bad,
        budget=make_budget(tmp_path),
        spawner=lambda plan: called.append(plan) or make_binding(bad),
    )
    assert handle.verdict == "FAIL"
    assert handle.reason == "asset_mismatch"
    assert called == []

    missing = make_profile(tmp_path, model_path=str(tmp_path / "absent.gguf"))
    handle = ir.start(missing, budget=make_budget(tmp_path), spawner=lambda plan: {})
    assert handle.verdict == "BLOCKED"
    assert handle.reason == "assets_missing"


def test_start_binding_failures(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    budget = make_budget(tmp_path)

    wrong_exe = ir.start(
        profile,
        budget=budget,
        spawner=lambda plan: make_binding(profile, exe_sha256="f" * 64),
    )
    assert wrong_exe.verdict == "FAIL"
    assert "binding_exe_sha256_mismatch" in wrong_exe.failures

    wrong_role = ir.start(
        profile,
        budget=budget,
        spawner=lambda plan: make_binding(profile, role="harness"),
    )
    assert wrong_role.verdict == "FAIL"
    assert "binding_role_mismatch" in wrong_role.failures

    missing_socket = ir.start(
        profile,
        budget=budget,
        spawner=lambda plan: make_binding(profile, sockets=[]),
    )
    assert missing_socket.verdict == "BLOCKED"
    assert "binding_socket_missing" in missing_socket.gaps

    extra_fd = ir.start(
        profile,
        budget=budget,
        spawner=lambda plan: make_binding(profile, fds=[0, 1, 2, 7]),
    )
    assert extra_fd.verdict == "FAIL"
    assert "inherited_fd" in extra_fd.failures

    missing_fact = make_binding(profile)
    missing_fact.pop("namespaces")
    incomplete = ir.start(profile, budget=budget, spawner=lambda plan: missing_fact)
    assert incomplete.verdict == "BLOCKED"

    non_loopback = make_binding(
        profile,
        sockets=[
            {
                "inode": "socket:[9002]",
                "local": f"0.0.0.0:{profile.port}",
                "peer": None,
                "state": "LISTEN",
            }
        ],
    )
    bad_host = ir.start(profile, budget=budget, spawner=lambda plan: non_loopback)
    assert bad_host.verdict == "FAIL"
    assert "socket_not_loopback" in bad_host.failures

    def raise_spawner(plan: dict) -> dict:
        raise RuntimeError("boom")

    errored = ir.start(profile, budget=budget, spawner=raise_spawner)
    assert errored.verdict == "BLOCKED"
    assert errored.reason == "spawner_error"


# -- wait_ready -----------------------------------------------------------


def test_wait_ready_pass_and_raw_summary(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    handle = started_handle(tmp_path)
    receipt = ir.wait_ready(
        handle, deadline=5.0, probe=lambda h: ready_facts(profile)
    )
    assert receipt.verdict == "PASS"
    assert receipt.exit_code == 0
    assert receipt.health_status == "ok"
    assert receipt.model_alias == profile.model_alias
    assert receipt.probe_digest is not None
    assert len(receipt.probe_digest) == 64
    assert "health" in receipt.probe_keys
    assert receipt.elapsed_seconds == 1.0
    assert handle.lifecycle_state == "ready"


def test_wait_ready_accepts_responses_tool_generation(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    handle = started_handle(tmp_path)
    generation = {
        "route": pp.RESPONSES_ROUTE,
        "raw": {
            "object": "response",
            "model": profile.model_alias,
            "status": "completed",
            "output": [
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "write_file",
                    "arguments": '{"path": "a.txt"}',
                }
            ],
        },
    }
    receipt = ir.wait_ready(
        handle,
        deadline=5.0,
        probe=lambda h: ready_facts(profile, generation=generation),
    )
    assert receipt.verdict == "PASS"


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda facts: facts.pop("health"), "BLOCKED"),
        (lambda facts: facts.pop("models"), "BLOCKED"),
        (lambda facts: facts.pop("generation"), "BLOCKED"),
        (lambda facts: facts.update(health={"status": "loading", "model": "local-alias"}), "FAIL"),
        (lambda facts: facts.update(health={"status": "ok", "model": "other"}), "FAIL"),
        (lambda facts: facts.update(models={"data": [{"id": "other"}]}), "FAIL"),
        (
            lambda facts: facts.update(
                generation={
                    "model": "local-alias",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "x"},
                            "finish_reason": "stop",
                            "canned": True,
                        }
                    ],
                }
            ),
            "FAIL",
        ),
        (lambda facts: facts.update(elapsed_seconds=99.0), "BLOCKED"),
        (lambda facts: facts.pop("elapsed_seconds"), "BLOCKED"),
    ],
)
def test_wait_ready_negative_sets(tmp_path: Path, mutate, expected: str) -> None:
    profile = make_profile(tmp_path)
    handle = started_handle(tmp_path)
    facts = ready_facts(profile)
    mutate(facts)
    receipt = ir.wait_ready(handle, deadline=5.0, probe=lambda h: facts)
    assert receipt.verdict == expected
    assert receipt.to_dict()["verdict"] == expected


def test_wait_ready_probe_errors_and_missing_probe(tmp_path: Path) -> None:
    handle = started_handle(tmp_path)
    no_probe = ir.wait_ready(handle, deadline=5.0, probe=None)
    assert no_probe.verdict == "BLOCKED"
    assert "probe_missing" in no_probe.gaps

    no_deadline = ir.wait_ready(handle, deadline=None, probe=lambda h: {})
    assert no_deadline.verdict == "BLOCKED"

    def raise_probe(h):
        raise RuntimeError("no network")

    raised = ir.wait_ready(handle, deadline=5.0, probe=raise_probe)
    assert raised.verdict == "BLOCKED"
    assert any(gap.startswith("probe_error:") for gap in raised.gaps)

    bad_type = ir.wait_ready(handle, deadline=5.0, probe=lambda h: "nope")
    assert bad_type.verdict == "BLOCKED"

    blocked = ir.start(make_profile(tmp_path), budget=make_budget(tmp_path))
    not_running = ir.wait_ready(
        blocked, deadline=5.0, probe=lambda h: ready_facts(blocked.profile)
    )
    assert not_running.verdict == "BLOCKED"
    assert not_running.reason == "handle_not_running"


# -- stop -----------------------------------------------------------------


def test_stop_pass_and_idempotent(tmp_path: Path) -> None:
    handle = started_handle(tmp_path)
    calls = []

    def probe(h):
        calls.append(h)
        return cleanup_facts()

    first = ir.stop(handle, cleanup_probe=probe)
    assert first.verdict == "PASS"
    assert first.exit_code == 0
    assert first.cleanup_elapsed_seconds == 1.0
    assert handle.lifecycle_state == "stopped"
    assert len(calls) == 1

    def forbidden_probe(h):
        raise AssertionError("must not re-probe after terminal stop")

    second = ir.stop(handle, cleanup_probe=forbidden_probe)
    assert second == first
    assert len(calls) == 1


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda facts: facts.pop("process_exited"), "BLOCKED"),
        (lambda facts: facts.pop("budget_reclaimed"), "BLOCKED"),
        (lambda facts: facts.update(process_exited=False), "FAIL"),
        (lambda facts: facts.update(port_released=False), "FAIL"),
        (lambda facts: facts.update(model_listening=True), "FAIL"),
        (lambda facts: facts.update(budget_reclaimed=False), "FAIL"),
        (lambda facts: facts.update(cleanup_elapsed_seconds=99.0), "FAIL"),
        (lambda facts: facts.update(cleanup_elapsed_seconds=-1), "BLOCKED"),
    ],
)
def test_stop_negative_sets(tmp_path: Path, mutate, expected: str) -> None:
    handle = started_handle(tmp_path)
    facts = cleanup_facts()
    mutate(facts)
    receipt = ir.stop(handle, cleanup_probe=lambda h: facts)
    assert receipt.verdict == expected


def test_stop_missing_probe_and_probe_error(tmp_path: Path) -> None:
    handle = started_handle(tmp_path)
    missing = ir.stop(handle, cleanup_probe=None)
    assert missing.verdict == "BLOCKED"
    assert missing.gaps == ("cleanup_probe_missing",)

    def boom(h):
        raise RuntimeError("boom")

    errored = ir.stop(handle, cleanup_probe=boom)
    assert errored.verdict == "BLOCKED"
    assert handle.stop_receipt is None


# -- budget usage ---------------------------------------------------------


def usage_ok() -> dict:
    return {
        "elapsed_seconds": 10.0,
        "load_seconds": 2.0,
        "first_response_seconds": 1.0,
        "turn_seconds": 1.0,
        "cleanup_seconds": 1.0,
        "cpu_seconds": 3.0,
        "mem_bytes": 512,
        "pid_count": 2,
        "output_bytes": 512,
        "raw_bytes": 1024,
        "disk_bytes": 2048,
        "request_count": 2,
        "tokens_used": 100,
    }


def test_check_budget_usage_pass_fail_blocked(tmp_path: Path) -> None:
    budget = make_budget(tmp_path)
    ok = ir.check_budget_usage(usage_ok(), budget)
    assert ok["verdict"] == "PASS"
    assert ok["exit_code"] == 0

    for field, value, failure in (
        ("elapsed_seconds", 31.0, "case_time_exceeded"),
        ("load_seconds", 11.0, "load_time_exceeded"),
        ("first_response_seconds", 6.0, "first_response_time_exceeded"),
        ("turn_seconds", 9.0, "turn_time_exceeded"),
        ("cleanup_seconds", 6.0, "cleanup_time_exceeded"),
        ("cpu_seconds", 11.0, "cpu_limit_exceeded"),
        ("mem_bytes", 1025, "mem_limit_exceeded"),
        ("pid_count", 9, "pid_limit_exceeded"),
        ("output_bytes", 2049, "output_limit_exceeded"),
        ("raw_bytes", 4097, "raw_bytes_limit_exceeded"),
        ("disk_bytes", 8193, "disk_limit_exceeded"),
        ("request_count", 5, "request_limit_exceeded"),
        ("tokens_used", 257, "token_limit_exceeded"),
    ):
        bad = usage_ok()
        bad[field] = value
        result = ir.check_budget_usage(bad, budget)
        assert result["verdict"] == "FAIL", field
        assert failure in result["failures"], field
        assert result["exit_code"] == gate.EXIT["FAIL"]

    missing = usage_ok()
    missing.pop("tokens_used")
    result = ir.check_budget_usage(missing, budget)
    assert result["verdict"] == "BLOCKED"
    assert "missing_usage_field:tokens_used" in result["gaps"]

    negative = usage_ok()
    negative["cpu_seconds"] = -1
    assert ir.check_budget_usage(negative, budget)["verdict"] == "BLOCKED"

    assert ir.check_budget_usage(usage_ok(), None)["verdict"] == "BLOCKED"
    assert ir.check_budget_usage(usage_ok(), {"case_seconds": 1})["verdict"] == "BLOCKED"
    assert ir.check_budget_usage("nope", budget)["verdict"] == "BLOCKED"


# -- provider protocol ----------------------------------------------------


def chat_obj(**overrides) -> dict:
    obj = {
        "object": "chat.completion",
        "model": "local-alias",
        "choices": [
            {
                "message": {"role": "assistant", "content": "hello"},
                "finish_reason": "stop",
            }
        ],
    }
    obj.update(overrides)
    return obj


def responses_obj(**overrides) -> dict:
    obj = {
        "object": "response",
        "model": "local-alias",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "hello"}],
            }
        ],
    }
    obj.update(overrides)
    return obj


def test_provider_chat_json_text_and_reasoning(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    obj = chat_obj()
    obj["choices"][0]["message"]["reasoning_content"] = "thinking"
    reply = pp.normalize_reply(pp.CHAT_ROUTE, obj, profile)
    assert reply.route == pp.CHAT_ROUTE
    assert reply.model == "local-alias"
    assert reply.text == "hello"
    assert reply.tool_calls == ()
    assert reply.reasoning == "thinking"
    assert reply.finish == "stop"
    assert reply.streaming is False


def test_provider_chat_json_tool_calls_and_null_content(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    obj = chat_obj()
    obj["choices"][0]["finish_reason"] = "tool_calls"
    obj["choices"][0]["message"] = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "write_file",
                    "arguments": '{"path": "a.txt", "text": "hi"}',
                },
            }
        ],
    }
    reply = pp.normalize_reply(pp.CHAT_ROUTE, obj, profile)
    assert reply.text == ""
    assert len(reply.tool_calls) == 1
    call = reply.tool_calls[0]
    assert call.id == "call_1"
    assert call.name == "write_file"
    assert call.arguments == {"path": "a.txt", "text": "hi"}
    assert reply.finish == "tool_calls"
    assert reply.to_dict()["tool_calls"][0]["name"] == "write_file"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda o: o.update(canned=True),
        lambda o: o.update(synthetic=True),
        lambda o: o.update(fixture=True),
        lambda o: o.update(error={"message": "boom"}),
        lambda o: o.update(model="other"),
        lambda o: o.update(choices=[]),
        lambda o: o["choices"].append(dict(o["choices"][0])),
        lambda o: o["choices"][0].update(canned=True),
        lambda o: o["choices"][0]["message"].update(role="user"),
        lambda o: o["choices"][0]["message"].update(content="   "),
        lambda o: o["choices"][0].update(finish_reason="weird"),
        lambda o: o["choices"][0].update(finish_reason="stop", message={
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c",
                    "type": "function",
                    "function": {"name": "t", "arguments": "{}"},
                }
            ],
        }),
        lambda o: o["choices"][0]["message"].update(tool_calls=[
            {
                "id": "c",
                "type": "function",
                "function": {"name": "t", "arguments": "{bad"},
            }
        ], content=None),
    ],
)
def test_provider_chat_rejections(tmp_path: Path, mutate) -> None:
    profile = make_profile(tmp_path)
    obj = chat_obj()
    mutate(obj)
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.CHAT_ROUTE, obj, profile)


def test_provider_chat_malformed_json_and_unknown_route(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    for raw in ('{"model": "local-alias", "choices": [', b"\xff\xfe", "not json", ""):
        with pytest.raises(li.ValidationError):
            pp.normalize_reply(pp.CHAT_ROUTE, raw, profile)
    with pytest.raises(li.LocalInferenceError) as exc:
        pp.normalize_reply("unknown_route", chat_obj(), profile)
    assert not isinstance(exc.value, li.ValidationError)
    assert exc.value.code == "unknown_route"


def test_provider_chat_sse_text_and_tools(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    frames = [
        {"model": "local-alias", "choices": [{"delta": {"role": "assistant", "content": "hel"}}]},
        {"model": "local-alias", "choices": [{"delta": {"content": "lo", "reasoning_content": "why"}}]},
        {"model": "local-alias", "choices": [{"delta": {}, "finish_reason": "stop"}]},
    ]
    raw = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames) + "data: [DONE]\n\n"
    for payload in (raw, raw.encode("utf-8"), frames):
        reply = pp.normalize_reply(pp.CHAT_ROUTE, payload, profile)
        assert reply.text == "hello"
        assert reply.reasoning == "why"
        assert reply.finish == "stop"
        assert reply.streaming is True

    tool_frames = [
        {
            "model": "local-alias",
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_9",
                                "type": "function",
                                "function": {"name": "write_file", "arguments": '{"path":'},
                            }
                        ]
                    }
                }
            ],
        },
        {
            "model": "local-alias",
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": ' "b.txt"}'}}
                        ]
                    }
                }
            ],
        },
        {"model": "local-alias", "choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    raw_tools = "".join(
        f"data: {json.dumps(frame)}\n\n" for frame in tool_frames
    ) + "data: [DONE]\n\n"
    reply = pp.normalize_reply(pp.CHAT_ROUTE, raw_tools, profile)
    assert reply.text == ""
    assert len(reply.tool_calls) == 1
    assert reply.tool_calls[0].arguments == {"path": "b.txt"}
    assert reply.finish == "tool_calls"


def test_provider_chat_sse_truncated_and_errors(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    frame = {"model": "local-alias", "choices": [{"delta": {"content": "hi"}}]}
    no_done = f"data: {json.dumps(frame)}\n\n"
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.CHAT_ROUTE, no_done, profile)
    after_done = f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\ndata: {json.dumps(frame)}\n\n"
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.CHAT_ROUTE, after_done, profile)
    err_frame = {"model": "local-alias", "error": {"message": "x"}}
    raw = f"data: {json.dumps(err_frame)}\n\ndata: [DONE]\n\n"
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.CHAT_ROUTE, raw, profile)
    bad_sse = 'data: {"broken"\n\n'
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.CHAT_ROUTE, bad_sse, profile)


def test_provider_responses_json_text_tools_reasoning(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    reply = pp.normalize_reply(pp.RESPONSES_ROUTE, responses_obj(), profile)
    assert reply.route == pp.RESPONSES_ROUTE
    assert reply.text == "hello"
    assert reply.finish == "stop"
    assert reply.tool_calls == ()
    assert reply.streaming is False

    obj = responses_obj()
    obj["output"] = [
        {
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "plan"}],
        },
        {
            "type": "function_call",
            "id": "fc_1",
            "call_id": "call_2",
            "name": "write_file",
            "arguments": '{"path": "c.txt"}',
        },
    ]
    reply = pp.normalize_reply(pp.RESPONSES_ROUTE, obj, profile)
    assert reply.text == ""
    assert reply.reasoning == "plan"
    assert reply.tool_calls[0].id == "call_2"
    assert reply.tool_calls[0].arguments == {"path": "c.txt"}
    assert reply.finish == "tool_calls"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda o: o.update(canned=True),
        lambda o: o.update(error={"message": "x"}),
        lambda o: o.update(model="other"),
        lambda o: o.update(status="incomplete"),
        lambda o: o.update(status="in_progress"),
        lambda o: o.update(output=[]),
        lambda o: o.pop("output"),
        lambda o: o.update(output=[{"type": "unknown"}]),
        lambda o: o.update(output=[{"type": "message", "role": "user", "content": []}]),
        lambda o: o.update(
            output=[
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "  "}],
                }
            ]
        ),
        lambda o: o.update(
            output=[
                {
                    "type": "function_call",
                    "call_id": "c",
                    "name": "t",
                    "arguments": "[1, 2]",
                }
            ]
        ),
    ],
)
def test_provider_responses_rejections(tmp_path: Path, mutate) -> None:
    profile = make_profile(tmp_path)
    obj = responses_obj()
    mutate(obj)
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.RESPONSES_ROUTE, obj, profile)


def test_provider_responses_sse(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    events = [
        {"type": "response.output_text.delta", "delta": "hel"},
        {"type": "response.output_text.delta", "delta": "lo"},
        {"type": "response.completed", "response": responses_obj()},
    ]
    raw = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    for payload in (raw, raw.encode("utf-8"), events):
        reply = pp.normalize_reply(pp.RESPONSES_ROUTE, payload, profile)
        assert reply.text == "hello"
        assert reply.streaming is True
        assert reply.finish == "stop"

    truncated = f"data: {json.dumps(events[0])}\n\n"
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.RESPONSES_ROUTE, truncated, profile)
    failed = f"data: {json.dumps({'type': 'response.failed'})}\n\n"
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.RESPONSES_ROUTE, failed, profile)
    duplicate = (
        f"data: {json.dumps(events[-1])}\n\n"
        f"data: {json.dumps(events[-1])}\n\n"
    )
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.RESPONSES_ROUTE, duplicate, profile)
    canned_completed = {
        "type": "response.completed",
        "response": responses_obj(canned=True),
    }
    with pytest.raises(li.ValidationError):
        pp.normalize_reply(pp.RESPONSES_ROUTE, json.dumps(canned_completed), profile)
