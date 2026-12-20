"""P3 local offline inference profile and response validation skeleton.

Pure logic only: fixed profile schema, deterministic llama-server argv,
asset SHA-256 verification, OpenAI-compatible payload construction and
offline response/health validation. This module never starts a server,
never performs HTTP or network I/O and never imports a network library.
A PASS here is not C-1 evidence; C-1 remains unmet.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from .gate import EXIT, SCHEMA_ID

HEX64 = re.compile(r"^[0-9a-f]{64}$")
LOOPBACK_HOST = "127.0.0.1"
DEFAULT_SERVER_PATH = "/usr/bin/llama-server"
FINISH_REASONS = ("stop", "length", "tool_calls")
ROLES = ("system", "user", "assistant")

REQUIRED_FIELDS = ("model_path", "model_sha256", "server_sha256")
PROFILE_FIELDS = (
    "server_path",
    "model_path",
    "model_sha256",
    "server_sha256",
    "model_alias",
    "ctx_size",
    "threads",
    "n_gpu_layers",
    "device",
    "host",
    "port",
    "seed",
    "parallel",
    "chat_template",
    "chat_template_file",
    "max_tokens",
)


class LocalInferenceError(ValueError):
    """Raised for a rejected profile, payload, response or health object."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ProfileError(LocalInferenceError):
    """Raised when a profile fails strict schema or safety validation."""


class ValidationError(LocalInferenceError):
    """Raised when an observed response or health object violates the contract."""


def _is_int(value: object) -> bool:
    return type(value) is int


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and HEX64.fullmatch(value) is not None


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


@dataclass(frozen=True)
class InferenceProfile:
    model_path: str
    model_sha256: str
    server_path: str = DEFAULT_SERVER_PATH
    server_sha256: str | None = None
    model_alias: str = "local-model"
    ctx_size: int = 4096
    threads: int = 4
    n_gpu_layers: int | None = None
    device: str | None = None
    host: str = LOOPBACK_HOST
    port: int = 18080
    seed: int = 0
    parallel: int = 1
    chat_template: str | None = None
    chat_template_file: str | None = None
    max_tokens: int = 512

    def __post_init__(self) -> None:
        validate_profile(self)


def validate_profile(profile: InferenceProfile) -> None:
    if not isinstance(profile, InferenceProfile):
        raise ProfileError("profile_type")
    if not _is_nonempty_str(profile.server_path) or not profile.server_path.startswith("/"):
        raise ProfileError("server_path")
    if not _is_nonempty_str(profile.model_path) or not profile.model_path.startswith("/"):
        raise ProfileError("model_path")
    if not _is_hex64(profile.model_sha256):
        raise ProfileError("model_sha256")
    if not _is_hex64(profile.server_sha256):
        raise ProfileError("server_sha256")
    if not _is_nonempty_str(profile.model_alias):
        raise ProfileError("model_alias")
    if profile.host != LOOPBACK_HOST:
        raise ProfileError("host_not_loopback")
    if not _is_int(profile.parallel) or profile.parallel != 1:
        raise ProfileError("parallel_must_be_one")
    if not _is_int(profile.port) or not 1 <= profile.port <= 65535:
        raise ProfileError("port")
    if not _is_int(profile.ctx_size) or profile.ctx_size <= 0:
        raise ProfileError("ctx_size")
    if not _is_int(profile.threads) or profile.threads <= 0:
        raise ProfileError("threads")
    if profile.n_gpu_layers is not None and (
        not _is_int(profile.n_gpu_layers) or profile.n_gpu_layers < 0
    ):
        raise ProfileError("n_gpu_layers")
    if profile.device is not None and not _is_nonempty_str(profile.device):
        raise ProfileError("device")
    if not _is_int(profile.seed) or profile.seed < 0:
        raise ProfileError("seed")
    if not _is_int(profile.max_tokens) or profile.max_tokens <= 0:
        raise ProfileError("max_tokens")
    if profile.chat_template is not None and not _is_nonempty_str(profile.chat_template):
        raise ProfileError("chat_template")
    if profile.chat_template_file is not None and not _is_nonempty_str(
        profile.chat_template_file
    ):
        raise ProfileError("chat_template_file")
    if profile.chat_template is not None and profile.chat_template_file is not None:
        raise ProfileError("chat_template_conflict")


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ProfileError("duplicate_key")
    return obj


def load_profile(path: str | Path) -> InferenceProfile:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError("profile_unreadable") from exc
    try:
        obj = json.loads(raw, object_pairs_hook=_unique_keys)
    except ProfileError:
        raise
    except json.JSONDecodeError as exc:
        raise ProfileError("profile_json") from exc
    if not isinstance(obj, dict):
        raise ProfileError("profile_not_object")
    unknown = sorted(set(obj) - set(PROFILE_FIELDS))
    if unknown:
        raise ProfileError(f"unknown_field:{unknown[0]}")
    missing = [name for name in REQUIRED_FIELDS if name not in obj]
    if missing:
        raise ProfileError(f"missing_field:{missing[0]}")
    for name in ("chat_template", "chat_template_file"):
        if name in obj and obj[name] is None:
            obj.pop(name)
    try:
        return InferenceProfile(**obj)
    except TypeError as exc:
        raise ProfileError("profile_fields") from exc


def build_server_argv(profile: InferenceProfile) -> list[str]:
    argv = [
        profile.server_path,
        "--host",
        profile.host,
        "--port",
        str(profile.port),
        "-m",
        profile.model_path,
        "-a",
        profile.model_alias,
        "-c",
        str(profile.ctx_size),
        "-t",
        str(profile.threads),
        "--seed",
        str(profile.seed),
        "--parallel",
        "1",
        "--no-webui",
    ]
    if profile.n_gpu_layers is not None:
        argv += ["-ngl", str(profile.n_gpu_layers)]
    if profile.device is not None:
        argv += ["--device", profile.device]
    if profile.chat_template is not None:
        argv += ["--chat-template", profile.chat_template]
    if profile.chat_template_file is not None:
        argv += ["--chat-template-file", profile.chat_template_file]
    return argv


def profile_fingerprint(profile: InferenceProfile) -> str:
    canonical = json.dumps(asdict(profile), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class AssetCheck:
    verdict: str
    facts: dict


def verify_assets(profile: InferenceProfile) -> AssetCheck:
    facts: dict[str, object] = {
        "model_path": profile.model_path,
        "model_sha256_expected": profile.model_sha256,
        "model_sha256_actual": None,
        "server_path": profile.server_path,
        "server_sha256_expected": profile.server_sha256,
        "server_sha256_actual": None,
        "model_present": False,
        "server_present": False,
        "network_used": False,
    }
    failures: list[str] = []
    gaps: list[str] = []
    for key, path in (("model", profile.model_path), ("server", profile.server_path)):
        candidate = Path(path)
        if not candidate.is_file():
            gaps.append(f"{key}_missing")
            continue
        facts[f"{key}_present"] = True
        try:
            facts[f"{key}_sha256_actual"] = sha256_file(candidate)
        except OSError:
            gaps.append(f"{key}_unreadable")
    if any(gap.endswith("_missing") or gap.endswith("_unreadable") for gap in gaps):
        return AssetCheck("BLOCKED", {**facts, "failures": failures, "gaps": gaps})
    if facts["model_sha256_actual"] != profile.model_sha256:
        failures.append("model_sha256_mismatch")
    if facts["server_sha256_actual"] != profile.server_sha256:
        failures.append("server_sha256_mismatch")
    if failures:
        return AssetCheck("FAIL", {**facts, "failures": failures, "gaps": gaps})
    return AssetCheck("PASS", {**facts, "failures": failures, "gaps": gaps})


def build_chat_completions_payload(
    profile: InferenceProfile, messages: list[dict]
) -> dict:
    if not isinstance(messages, list) or not messages:
        raise LocalInferenceError("messages_empty")
    normalized = []
    for message in messages:
        if not isinstance(message, dict) or set(message) != {"role", "content"}:
            raise LocalInferenceError("message_fields")
        if message["role"] not in ROLES:
            raise LocalInferenceError("message_role")
        if not isinstance(message["content"], str) or not message["content"].strip():
            raise LocalInferenceError("message_content")
        normalized.append({"role": message["role"], "content": message["content"]})
    return {
        "model": profile.model_alias,
        "messages": normalized,
        "max_tokens": profile.max_tokens,
        "seed": profile.seed,
        "stream": False,
    }


def _reject_canned(obj: dict) -> None:
    for marker in ("canned", "synthetic", "fixture"):
        if obj.get(marker):
            raise ValidationError("canned_response")


def validate_chat_response(obj: object, profile: InferenceProfile) -> dict:
    if not isinstance(obj, dict):
        raise ValidationError("response_not_object")
    if "error" in obj and obj["error"]:
        raise ValidationError("response_error")
    _reject_canned(obj)
    model = obj.get("model")
    if not isinstance(model, str) or model != profile.model_alias:
        raise ValidationError("response_model_mismatch")
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValidationError("choices_missing")
    if len(choices) != 1:
        raise ValidationError("choices_count")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ValidationError("choice_not_object")
    _reject_canned(choice)
    if "error" in choice and choice["error"]:
        raise ValidationError("choice_error")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ValidationError("message_missing")
    _reject_canned(message)
    if message.get("role") != "assistant":
        raise ValidationError("message_role")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValidationError("content_empty")
    finish = choice.get("finish_reason")
    if not isinstance(finish, str) or finish not in FINISH_REASONS:
        raise ValidationError("finish_reason")
    return {
        "ok": True,
        "model": model,
        "content": content,
        "finish_reason": finish,
    }


def validate_health(
    obj: object,
    *,
    profile: InferenceProfile | None = None,
    expected_model: str | None = None,
) -> dict:
    if expected_model is not None and not _is_nonempty_str(expected_model):
        raise ProfileError("expected_model")
    if profile is not None:
        if expected_model is not None and expected_model != profile.model_alias:
            raise ProfileError("expected_model_mismatch")
        expected_model = profile.model_alias
    if not isinstance(obj, dict):
        raise ValidationError("health_not_object")
    if "error" in obj and obj["error"]:
        raise ValidationError("health_error")
    _reject_canned(obj)
    status = obj.get("status")
    if not isinstance(status, str) or not status:
        raise ValidationError("health_status_missing")
    if status != "ok":
        raise ValidationError("health_not_ok")
    if "model_loaded" in obj and obj["model_loaded"] is not True:
        raise ValidationError("health_model_not_loaded")
    if "loaded" in obj and obj["loaded"] is not True:
        raise ValidationError("health_model_not_loaded")
    model = obj.get("model")
    if "model" in obj:
        if not _is_nonempty_str(model):
            raise ValidationError("health_model")
        if expected_model is not None and model != expected_model:
            raise ValidationError("health_model_mismatch")
    elif expected_model is not None:
        raise ValidationError("health_model_missing")
    return {"ok": True, "status": status, "model": model}


def _read_json_file(path: str) -> object:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    except LocalInferenceError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise LocalInferenceError("file_unreadable") from exc
    except json.JSONDecodeError as exc:
        raise LocalInferenceError("file_json") from exc


def _emit(obj: object) -> None:
    sys.stdout.write(json.dumps(obj, sort_keys=True) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="path to strict JSON inference profile")
    parser.add_argument(
        "--expected-model", help="expected model alias for --validate-health"
    )
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--print-argv", action="store_true")
    action.add_argument("--check-assets", action="store_true")
    action.add_argument("--validate-response", metavar="FILE")
    action.add_argument("--validate-health", metavar="FILE")
    args = parser.parse_args(argv)

    try:
        if args.validate_health:
            if not args.profile and not args.expected_model:
                raise ProfileError("profile_or_expected_model_required")
            health_profile = load_profile(args.profile) if args.profile else None
            result = validate_health(
                _read_json_file(args.validate_health),
                profile=health_profile,
                expected_model=args.expected_model,
            )
            _emit({"schema": SCHEMA_ID, "verdict": "PASS", "result": result})
            return EXIT["PASS"]

        if not args.profile:
            raise ProfileError("profile_required")
        profile = load_profile(args.profile)

        if args.print_argv:
            _emit(
                {
                    "schema": SCHEMA_ID,
                    "action": "print_argv",
                    "argv": build_server_argv(profile),
                    "fingerprint": profile_fingerprint(profile),
                    "launched": False,
                    "network_used": False,
                }
            )
            return EXIT["PASS"]

        if args.check_assets:
            check = verify_assets(profile)
            _emit(
                {
                    "schema": SCHEMA_ID,
                    "action": "check_assets",
                    "verdict": check.verdict,
                    "facts": check.facts,
                }
            )
            return EXIT[check.verdict]

        result = validate_chat_response(_read_json_file(args.validate_response), profile)
        _emit({"schema": SCHEMA_ID, "verdict": "PASS", "result": result})
        return EXIT["PASS"]
    except ValidationError as exc:
        _emit(
            {
                "schema": SCHEMA_ID,
                "verdict": "FAIL",
                "error": exc.code,
                "exit_code": EXIT["FAIL"],
            }
        )
        sys.stderr.write(f"FAIL: {exc.code}\n")
        return EXIT["FAIL"]
    except LocalInferenceError as exc:
        _emit(
            {
                "schema": SCHEMA_ID,
                "verdict": "BLOCKED",
                "error": exc.code,
                "exit_code": EXIT["BLOCKED"],
            }
        )
        sys.stderr.write(f"BLOCKED: {exc.code}\n")
        return EXIT["BLOCKED"]


if __name__ == "__main__":
    raise SystemExit(main())
