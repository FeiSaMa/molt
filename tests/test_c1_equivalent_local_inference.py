"""Offline tests for the P3 local inference profile/validation skeleton.

No server is started, no HTTP/network call is made and no model is loaded.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import gate  # noqa: E402
from tools.c1_equivalent import local_inference as li  # noqa: E402

MODEL_HEX = "1" * 64
SERVER_HEX = "2" * 64


def make_assets(tmp_path: Path, *, model_text: str = "weights") -> tuple[Path, Path, str]:
    model = tmp_path / "model.gguf"
    server = tmp_path / "llama-server"
    model.write_bytes(model_text.encode())
    server.write_bytes(b"binary")
    model_sha = hashlib.sha256(model.read_bytes()).hexdigest()
    return model, server, model_sha


def make_profile(tmp_path: Path, **overrides) -> li.InferenceProfile:
    model, server, model_sha = make_assets(tmp_path)
    defaults = {
        "model_path": str(model),
        "model_sha256": model_sha,
        "server_path": str(server),
        "server_sha256": hashlib.sha256(server.read_bytes()).hexdigest(),
    }
    defaults.update(overrides)
    return li.InferenceProfile(**defaults)


_PROFILE_COUNTER = iter(range(1000))


def write_profile(tmp_path: Path, obj: dict) -> Path:
    path = tmp_path / f"profile-{next(_PROFILE_COUNTER)}.json"
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path


def profile_dict(tmp_path: Path, **overrides) -> dict:
    model, server, model_sha = make_assets(tmp_path)
    obj = {
        "model_path": str(model),
        "model_sha256": model_sha,
        "server_path": str(server),
        "server_sha256": hashlib.sha256(server.read_bytes()).hexdigest(),
        "model_alias": "local-test",
        "ctx_size": 2048,
        "threads": 2,
        "port": 18081,
        "seed": 7,
    }
    obj.update(overrides)
    return obj


def test_argv_deterministic_and_loopback(tmp_path: Path) -> None:
    profile = make_profile(tmp_path, model_alias="m1", ctx_size=2048, threads=2,
                           port=18081, seed=7)
    argv = li.build_server_argv(profile)
    assert argv[0] == str(tmp_path / "llama-server")
    assert argv[argv.index("--host") + 1] == "127.0.0.1"
    assert argv[argv.index("--port") + 1] == "18081"
    assert argv[argv.index("-m") + 1] == str(tmp_path / "model.gguf")
    assert argv[argv.index("-a") + 1] == "m1"
    assert argv[argv.index("-c") + 1] == "2048"
    assert argv[argv.index("-t") + 1] == "2"
    assert argv[argv.index("--seed") + 1] == "7"
    assert argv[argv.index("--parallel") + 1] == "1"
    assert "--no-webui" in argv
    assert li.build_server_argv(profile) == argv


def test_optional_argv_flags(tmp_path: Path) -> None:
    profile = make_profile(
        tmp_path,
        n_gpu_layers=0,
        device="Vulkan0",
        chat_template_file="/tmp/template.jinja",
    )
    argv = li.build_server_argv(profile)
    assert argv[argv.index("-ngl") + 1] == "0"
    assert argv[argv.index("--device") + 1] == "Vulkan0"
    assert argv[argv.index("--chat-template-file") + 1] == "/tmp/template.jinja"


@pytest.mark.parametrize(
    "field,value",
    [
        ("host", "0.0.0.0"),
        ("host", "192.168.1.10"),
        ("host", "localhost"),
        ("parallel", 2),
        ("port", 0),
        ("port", 70000),
        ("model_sha256", "nothex"),
        ("model_sha256", "A" * 64),
        ("server_sha256", "zz"),
        ("server_sha256", None),
        ("ctx_size", 0),
        ("threads", -1),
        ("max_tokens", 0),
        ("seed", -1),
        ("chat_template", "x"),
    ],
)
def test_profile_rejects_unsafe_values(tmp_path: Path, field: str, value) -> None:
    kwargs = {field: value}
    if field == "chat_template":
        kwargs["chat_template_file"] = "/tmp/x.jinja"
    with pytest.raises(li.ProfileError):
        make_profile(tmp_path, **kwargs)


def test_load_profile_strict_schema(tmp_path: Path) -> None:
    good = profile_dict(tmp_path)
    profile = li.load_profile(write_profile(tmp_path, good))
    assert profile.host == "127.0.0.1"
    assert profile.parallel == 1
    assert profile.max_tokens == 512

    unknown = dict(good)
    unknown["extra"] = 1
    with pytest.raises(li.ProfileError) as exc:
        li.load_profile(write_profile(tmp_path, unknown))
    assert exc.value.code.startswith("unknown_field")

    missing = dict(good)
    missing.pop("model_sha256")
    with pytest.raises(li.ProfileError) as exc:
        li.load_profile(write_profile(tmp_path, missing))
    assert exc.value.code == "missing_field:model_sha256"

    missing_server = dict(good)
    missing_server.pop("server_sha256")
    with pytest.raises(li.ProfileError) as exc:
        li.load_profile(write_profile(tmp_path, missing_server))
    assert exc.value.code == "missing_field:server_sha256"

    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe{")
    with pytest.raises(li.ProfileError) as exc:
        li.load_profile(bad_utf8)
    assert exc.value.code == "profile_unreadable"

    nonloop = dict(good)
    nonloop["host"] = "0.0.0.0"
    with pytest.raises(li.ProfileError) as exc:
        li.load_profile(write_profile(tmp_path, nonloop))
    assert exc.value.code == "host_not_loopback"

    dup = tmp_path / "dup.json"
    dup.write_text('{"model_path": "/a", "model_path": "/b"}', encoding="utf-8")
    with pytest.raises(li.ProfileError) as exc:
        li.load_profile(dup)
    assert exc.value.code == "duplicate_key"


def test_fingerprint_changes_with_fields(tmp_path: Path) -> None:
    base = make_profile(tmp_path)
    other = make_profile(tmp_path, seed=1)
    assert li.profile_fingerprint(base) != li.profile_fingerprint(other)
    assert li.profile_fingerprint(base) == li.profile_fingerprint(
        li.InferenceProfile(
            model_path=str(tmp_path / "model.gguf"),
            model_sha256=base.model_sha256,
            server_path=str(tmp_path / "llama-server"),
            server_sha256=base.server_sha256,
        )
    )


def test_verify_assets_pass_fail_blocked(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    check = li.verify_assets(profile)
    assert check.verdict == "PASS"
    assert check.facts["network_used"] is False

    mismatch = make_profile(tmp_path, model_sha256="3" * 64)
    check = li.verify_assets(mismatch)
    assert check.verdict == "FAIL"
    assert "model_sha256_mismatch" in check.facts["failures"]

    server_mismatch = make_profile(tmp_path, server_sha256="4" * 64)
    assert li.verify_assets(server_mismatch).verdict == "FAIL"

    missing = make_profile(tmp_path, model_path=str(tmp_path / "absent.gguf"))
    check = li.verify_assets(missing)
    assert check.verdict == "BLOCKED"
    assert "model_missing" in check.facts["gaps"]


def test_payload_construction(tmp_path: Path) -> None:
    profile = make_profile(tmp_path, model_alias="alias-x", max_tokens=64, seed=3)
    payload = li.build_chat_completions_payload(
        profile, [{"role": "user", "content": "hello"}]
    )
    assert payload == {
        "model": "alias-x",
        "messages": [{"role": "user", "content": "hello"}],
        "max_tokens": 64,
        "seed": 3,
        "stream": False,
    }
    with pytest.raises(li.LocalInferenceError):
        li.build_chat_completions_payload(profile, [])
    with pytest.raises(li.LocalInferenceError):
        li.build_chat_completions_payload(profile, [{"role": "tool", "content": "x"}])
    with pytest.raises(li.LocalInferenceError):
        li.build_chat_completions_payload(
            profile, [{"role": "user", "content": "  \n\t "}]
        )


def valid_response(profile: li.InferenceProfile) -> dict:
    return {
        "model": profile.model_alias,
        "choices": [
            {
                "message": {"role": "assistant", "content": "answer"},
                "finish_reason": "stop",
            }
        ],
    }


def test_validate_chat_response_positive_and_negative(tmp_path: Path) -> None:
    profile = make_profile(tmp_path, model_alias="alias-x")
    result = li.validate_chat_response(valid_response(profile), profile)
    assert result["ok"] is True
    assert result["content"] == "answer"

    bad_cases = [
        {**valid_response(profile), "canned": True},
        {**valid_response(profile), "model": "other"},
        {**valid_response(profile), "error": "boom"},
        {**valid_response(profile), "choices": []},
        {
            **valid_response(profile),
            "choices": valid_response(profile)["choices"] * 2,
        },
        {
            **valid_response(profile),
            "choices": [
                {
                    "message": {"role": "assistant", "content": "  "},
                    "finish_reason": "stop",
                }
            ],
        },
        {
            **valid_response(profile),
            "choices": [
                {
                    "message": {"role": "assistant", "content": "x"},
                    "finish_reason": "weird",
                }
            ],
        },
        {
            **valid_response(profile),
            "choices": [
                {
                    "message": {"role": "assistant", "content": "x", "synthetic": True},
                    "finish_reason": "stop",
                }
            ],
        },
        {
            **valid_response(profile),
            "choices": [
                {"message": {"role": "user", "content": "x"}, "finish_reason": "stop"}
            ],
        },
    ]
    for obj in bad_cases:
        with pytest.raises(li.LocalInferenceError):
            li.validate_chat_response(obj, profile)
    with pytest.raises(li.LocalInferenceError):
        li.validate_chat_response([], profile)


def test_validate_health_positive_and_negative(tmp_path: Path) -> None:
    profile = make_profile(tmp_path, model_alias="alias-x")
    assert li.validate_health({"status": "ok"})["ok"] is True
    assert li.validate_health({"status": "ok", "model": "alias"})["model"] == "alias"
    assert (
        li.validate_health(
            {"status": "ok", "model": "alias-x", "model_loaded": True},
            profile=profile,
        )["model"]
        == "alias-x"
    )
    assert (
        li.validate_health(
            {"status": "ok", "model": "alias-x"}, expected_model="alias-x"
        )["ok"]
        is True
    )
    for bad in (
        {},
        {"status": "loading model"},
        {"status": "error"},
        {"status": "ok", "error": "x"},
        {"status": "ok", "model_loaded": False},
        {"status": "ok", "canned": True},
        {"status": "ok", "synthetic": True},
        {"status": "ok", "fixture": True},
        {"status": "ok"},
        {"status": "ok", "model": ""},
        {"status": "ok", "model": "other-alias"},
        [],
    ):
        with pytest.raises(li.ValidationError):
            li.validate_health(bad, profile=profile)
    with pytest.raises(li.ProfileError):
        li.validate_health({"status": "ok", "model": "alias-x"}, expected_model="")
    with pytest.raises(li.ProfileError):
        li.validate_health(
            {"status": "ok", "model": "alias-x"},
            profile=profile,
            expected_model="other-alias",
        )


def run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run(
        [sys.executable, "-m", "tools.c1_equivalent.local_inference", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_print_argv_and_exit_codes(tmp_path: Path) -> None:
    good = profile_dict(tmp_path)
    profile_path = write_profile(tmp_path, good)

    printed = run_cli("--profile", str(profile_path), "--print-argv")
    assert printed.returncode == 0, printed.stderr
    out = json.loads(printed.stdout)
    assert out["launched"] is False
    assert out["network_used"] is False
    assert out["argv"][out["argv"].index("--host") + 1] == "127.0.0.1"
    assert len(out["fingerprint"]) == 64

    assets = run_cli("--profile", str(profile_path), "--check-assets")
    assert assets.returncode == 0, assets.stderr
    assert json.loads(assets.stdout)["verdict"] == "PASS"

    bad = dict(good, model_sha256="5" * 64)
    fail = run_cli("--profile", str(write_profile(tmp_path, bad)), "--check-assets")
    assert fail.returncode == 1

    missing = dict(good, model_path=str(tmp_path / "missing.gguf"))
    blocked = run_cli(
        "--profile", str(write_profile(tmp_path, missing)), "--check-assets"
    )
    assert blocked.returncode == 3

    bad_host = dict(good, host="0.0.0.0")
    rejected = run_cli(
        "--profile", str(write_profile(tmp_path, bad_host)), "--print-argv"
    )
    assert rejected.returncode == 3
    assert "launched" not in json.loads(rejected.stdout)

    resp_file = tmp_path / "response.json"
    resp_file.write_text(
        json.dumps(valid_response(li.load_profile(profile_path))), encoding="utf-8"
    )
    ok = run_cli(
        "--profile", str(profile_path), "--validate-response", str(resp_file)
    )
    assert ok.returncode == 0, ok.stderr
    resp_file.write_text(json.dumps({"choices": []}), encoding="utf-8")
    bad_resp = run_cli(
        "--profile", str(profile_path), "--validate-response", str(resp_file)
    )
    assert bad_resp.returncode == 1
    assert json.loads(bad_resp.stdout)["verdict"] == "FAIL"

    bad_utf8 = tmp_path / "bad-utf8-profile.json"
    bad_utf8.write_bytes(b"\xff\xfe{")
    bad_profile = run_cli("--profile", str(bad_utf8), "--print-argv")
    assert bad_profile.returncode == 3
    assert "Traceback" not in bad_profile.stderr

    alias = li.load_profile(profile_path).model_alias
    health_file = tmp_path / "health.json"
    health_file.write_text(
        json.dumps({"status": "ok", "model": alias, "model_loaded": True}),
        encoding="utf-8",
    )
    assert (
        run_cli("--profile", str(profile_path), "--validate-health", str(health_file)).returncode
        == 0
    )
    assert (
        run_cli(
            "--expected-model", alias, "--validate-health", str(health_file)
        ).returncode
        == 0
    )
    assert run_cli("--validate-health", str(health_file)).returncode == 3
    assert (
        run_cli("--expected-model", "other-alias", "--validate-health", str(health_file)).returncode
        == 1
    )
    health_file.write_text(json.dumps({"status": "ok"}), encoding="utf-8")
    assert (
        run_cli("--profile", str(profile_path), "--validate-health", str(health_file)).returncode
        == 1
    )
    health_file.write_text(
        json.dumps({"status": "ok", "model": alias, "canned": True}), encoding="utf-8"
    )
    assert (
        run_cli("--profile", str(profile_path), "--validate-health", str(health_file)).returncode
        == 1
    )
    health_file.write_text(json.dumps({"status": "loading model"}), encoding="utf-8")
    assert (
        run_cli("--profile", str(profile_path), "--validate-health", str(health_file)).returncode
        == 1
    )

    assert gate.EXIT == {"PASS": 0, "FAIL": 1, "BLOCKED": 3}


def test_module_has_no_network_imports() -> None:
    source = (ROOT / "tools" / "c1_equivalent" / "local_inference.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    forbidden = {
        "http",
        "urllib",
        "requests",
        "socket",
        "httpx",
        "aiohttp",
        "ssl",
        "ftplib",
        "webbrowser",
        "asyncio",
    }
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not (imported & forbidden), imported & forbidden
    for token in ("subprocess", "Popen", "os.system", "urlopen", "create_connection"):
        assert token not in source
