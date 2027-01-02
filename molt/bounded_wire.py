"""Synthetic OpenCode 2.6.7 wire profile. No transport."""

import json
from datetime import date
from enum import StrEnum

from molt.bounded_run import INPUT, _encode, _require, verify
from molt.core.hash import sha256_bytes

VALIDATOR_VERSION = "bounded-wire-validator/2"
DIAGNOSTIC_RESPONSE_LIMIT = 8192


class RejectionCode(StrEnum):
    TRANSPORT_CREDENTIAL_INVALID = "transport_credential_invalid"
    TRANSPORT_TARGET_INVALID = "transport_target_invalid"
    TRANSPORT_TLS_CONTEXT_INVALID = "transport_tls_context_invalid"
    TRANSPORT_REQUEST_TOO_LARGE = "transport_request_too_large"
    TRANSPORT_REQUEST_CONTAINS_CREDENTIAL = "transport_request_contains_credential"
    TRANSPORT_TIMEOUT = "transport_timeout"
    TRANSPORT_TLS_ERROR = "transport_tls_error"
    TRANSPORT_IO_ERROR = "transport_io_error"
    TRANSPORT_ERROR = "transport_error"
    HTTP_STATUS_LINE = "http_status_line"
    HTTP_STATUS_NOT_200 = "http_status_not_200"
    HTTP_HEADER_LINE = "http_header_line"
    HTTP_HEADER_FIELD = "http_header_field"
    HTTP_HEADER_DEFECT = "http_header_defect"
    HTTP_CONTENT_ENCODING = "http_content_encoding"
    HTTP_TRAILER = "http_trailer"
    HTTP_CONTENT_TYPE_COUNT = "http_content_type_count"
    HTTP_CONTENT_TYPE = "http_content_type"
    HTTP_TRANSFER_STATUS = "http_transfer_status"
    HTTP_TRANSFER_ENCODING = "http_transfer_encoding"
    HTTP_CHUNK_SIZE = "http_chunk_size"
    HTTP_CHUNK_LIMIT = "http_chunk_limit"
    HTTP_CHUNK_CRLF = "http_chunk_crlf"
    HTTP_CHUNK_TERMINATOR = "http_chunk_terminator"
    HTTP_CONTENT_LENGTH_COUNT = "http_content_length_count"
    HTTP_CONTENT_LENGTH_VALUE = "http_content_length_value"
    HTTP_CONTENT_LENGTH_LIMIT = "http_content_length_limit"
    HTTP_BODY_SHORT = "http_body_short"
    HTTP_TRAILING_DATA = "http_trailing_data"
    HTTP_READ_LIMIT = "http_read_limit"
    JSON_TYPE_OR_LIMIT = "json_type_or_limit"
    JSON_ASCII = "json_ascii"
    JSON_SYNTAX = "json_syntax"
    JSON_DUPLICATE_KEY = "json_duplicate_key"
    JSON_NESTED = "json_nested"
    RESPONSE_SIZE_LIMIT = "response_size_limit"
    RESPONSE_CONTAINS_CREDENTIAL = "response_contains_credential"
    RESPONSE_SSE_SIZE_LIMIT = "response_sse_size_limit"
    RESPONSE_SSE_CONTAINS_CREDENTIAL = "response_sse_contains_credential"
    RESPONSE_SSE_ROUNDTRIP = "response_sse_roundtrip"
    COMPLETION_TOP_LEVEL_TYPE = "completion_top_level_type"
    COMPLETION_TOP_LEVEL_KEYS = "completion_top_level_keys"
    COMPLETION_ID_INVALID = "completion_id_invalid"
    COMPLETION_SYSTEM_FINGERPRINT_INVALID = "completion_system_fingerprint_invalid"
    COMPLETION_OBJECT_INVALID = "completion_object_invalid"
    COMPLETION_MODEL_MISMATCH = "completion_model_mismatch"
    COMPLETION_CREATED_INVALID = "completion_created_invalid"
    COMPLETION_CHOICES_TYPE = "completion_choices_type"
    COMPLETION_CHOICES_LENGTH = "completion_choices_length"
    COMPLETION_CHOICE_TYPE = "completion_choice_type"
    COMPLETION_CHOICE_KEYS = "completion_choice_keys"
    COMPLETION_CHOICE_LOGPROBS = "completion_choice_logprobs"
    COMPLETION_CHOICE_INDEX = "completion_choice_index"
    COMPLETION_FINISH_REASON = "completion_finish_reason"
    COMPLETION_MESSAGE_TYPE = "completion_message_type"
    COMPLETION_MESSAGE_KEYS = "completion_message_keys"
    COMPLETION_MESSAGE_ROLE = "completion_message_role"
    COMPLETION_MESSAGE_CONTENT_TYPE = "completion_message_content_type"
    COMPLETION_USAGE_TYPE = "completion_usage_type"
    COMPLETION_USAGE_KEYS = "completion_usage_keys"
    COMPLETION_PROMPT_TOKENS = "completion_prompt_tokens"
    COMPLETION_PROMPT_TOKENS_ZERO = "completion_prompt_tokens_zero"
    COMPLETION_COMPLETION_TOKENS = "completion_completion_tokens"
    COMPLETION_COMPLETION_TOKENS_ZERO = "completion_completion_tokens_zero"
    COMPLETION_TOTAL_TOKENS = "completion_total_tokens"
    COMPLETION_TOKENS_SUM = "completion_tokens_sum"
    COMPLETION_CACHE_PAIR = "completion_cache_pair"
    COMPLETION_CACHE_HIT_TOKENS = "completion_cache_hit_tokens"
    COMPLETION_CACHE_MISS_TOKENS = "completion_cache_miss_tokens"
    COMPLETION_CACHE_SUM = "completion_cache_sum"
    COMPLETION_PROMPT_DETAILS_TYPE = "completion_prompt_details_type"
    COMPLETION_PROMPT_DETAILS_KEYS = "completion_prompt_details_keys"
    COMPLETION_PROMPT_DETAILS_CACHED_TOKENS = "completion_prompt_details_cached_tokens"
    COMPLETION_PROMPT_DETAILS_MISMATCH = "completion_prompt_details_mismatch"
    COMPLETION_COMPLETION_DETAILS_INVALID = "completion_completion_details_invalid"
    COMPLETION_CONTENT_ENCODING = "completion_content_encoding"
    COMPLETION_CONTENT_INVALID = "completion_content_invalid"
    SSE_TYPE_SIZE_SUFFIX = "sse_type_size_suffix"
    SSE_CHUNK_COUNT = "sse_chunk_count"
    SSE_LINE_PREFIX = "sse_line_prefix"
    SSE_CHUNK_OBJECT = "sse_chunk_object"
    SSE_FINAL_CHOICES = "sse_final_choices"
    SSE_FINAL_CHOICE_KEYS = "sse_final_choice_keys"
    SSE_FINAL_LOGPROBS = "sse_final_logprobs"
    SSE_FINAL_OBJECT = "sse_final_object"
    SSE_CHOICE_LIST = "sse_choice_list"
    SSE_CHOICE_KEYS = "sse_choice_keys"
    SSE_CHOICE_LOGPROBS = "sse_choice_logprobs"
    SSE_DELTA_TYPE = "sse_delta_type"
    SSE_DELTA_CONTENT_TYPE = "sse_delta_content_type"
    SSE_CHOICE_OBJECT = "sse_choice_object"


class ValidationFailure(ValueError):
    """Non-sensitive validation rejection; message is only the stable code."""

    def __init__(self, reason, raw=None):
        if not isinstance(reason, RejectionCode):
            raise TypeError("reason must be RejectionCode")
        super().__init__(reason.value)
        self.reason = reason
        self.raw = raw


def _check(condition, reason):
    if not condition:
        raise ValidationFailure(reason)


MODEL = "deepseek-flash"
TASK = "Return only compact JSON. Sort ascending: " + INPUT.decode()
SYSTEM = """You are an AI agent running in OpenCode, a coding agent harness. Help the user accomplish their goals using the tools you have available.

# Harness
- Responses are rendered as GitHub-flavored Markdown.
- `<system-update>` blocks are harness instructions, not user-authored content. Read and follow them.
- Background work is reported as harness input: user-role messages containing `<background-result>` XML. They are not the user speaking, and never something you write yourself: do not reproduce the XML in your own output. Distinguish them by the `<background-result>` opening tag.
- Run independent tool calls in parallel. They run at the same time, so they can't depend on each other.


# Communication
- Use clear file paths when referring to files.
- Keep responses clear and concise, and avoid unnecessary technical jargon.

# Working in codebases
- Keep changes consistent with the structure, naming, style, and patterns of the surrounding code.
- Treat unfamiliar files or changes as potential user work and investigate before deleting or overwriting them.

# Your Model
- Name: DeepSeek V4.1 Flash 1017
- Provider ID: deepseek
- Model ID: deepseek-flash
Today's date: {day}

Here is some useful information about the environment you are running in:
<env>
  Working directory: /workspace
  Workspace root folder: /workspace
  Is directory a git repo: no
  Platform: linux
</env>

Prefer /tmp/ocprobe3/temp/opencode over generic system temporary directories such as /tmp; it is pre-created and approved for external access."""


def _unique(items):
    obj = dict(items)
    _check(len(obj) == len(items), RejectionCode.JSON_DUPLICATE_KEY)
    return obj


def decode(raw, *, limit=8192):
    _check(
        type(raw) is bytes and type(limit) is int and 0 < len(raw) <= limit <= 4 * 1024 * 1024,
        RejectionCode.JSON_TYPE_OR_LIMIT,
    )
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise ValidationFailure(RejectionCode.JSON_ASCII) from None
    try:
        return json.loads(text, object_pairs_hook=_unique)
    except ValidationFailure:
        raise
    except RecursionError:
        raise ValidationFailure(RejectionCode.JSON_NESTED) from None
    except (ValueError, TypeError):
        raise ValidationFailure(RejectionCode.JSON_SYNTAX) from None


def _date_label(day):
    weekdays = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
    return f"{weekdays[day.weekday()]} {months[day.month - 1]} {day.day:02d} {day.year:04d}"


def normalize(raw: bytes, day: date):
    _require(type(raw) is bytes and len(raw) <= 4096 and type(day) is date)
    messages = [
        dict(role="system", content=SYSTEM.format(day=_date_label(day))),
        dict(role="user", content=TASK),
    ]
    body = dict(model=MODEL, messages=messages, thinking={"type": "disabled"}, max_tokens=128)
    harness = dict(body, stream=True, stream_options={"include_usage": True})
    _require(_encode(decode(raw)) == _encode(harness))
    upstream = _encode(dict(body, stream=False))
    _require(len(upstream) <= 4096 and len(TASK.encode()) <= 1024)
    return upstream, dict(
        opencode_sha256=sha256_bytes(raw),
        provider_sha256=sha256_bytes(upstream),
        opencode_bytes=len(raw),
        provider_bytes=len(upstream),
        day=day.isoformat(),
        transform="OpenCode capture -> canonical synthetic provider body: stream=false, remove stream_options",
    )


def _tokens(n, limit, reason):
    _check(type(n) is int and 0 <= n <= limit, reason)
    return n


def completion(raw):
    obj = decode(raw)
    _check(type(obj) is dict, RejectionCode.COMPLETION_TOP_LEVEL_TYPE)
    _check(
        set(obj) - {"system_fingerprint"}
        == {"id", "object", "created", "model", "choices", "usage"},
        RejectionCode.COMPLETION_TOP_LEVEL_KEYS,
    )
    for key, reason in (
        ("id", RejectionCode.COMPLETION_ID_INVALID),
        ("system_fingerprint", RejectionCode.COMPLETION_SYSTEM_FINGERPRINT_INVALID),
    ):
        if key in obj:
            value = obj[key]
            _check(
                isinstance(value, str)
                and 1 <= len(value) <= 128
                and value.isascii()
                and value.isprintable(),
                reason,
            )
    _check(obj["object"] == "chat.completion", RejectionCode.COMPLETION_OBJECT_INVALID)
    _check(obj["model"] == MODEL, RejectionCode.COMPLETION_MODEL_MISMATCH)
    created = _tokens(obj["created"], 2**63 - 1, RejectionCode.COMPLETION_CREATED_INVALID)
    _check(created > 0, RejectionCode.COMPLETION_CREATED_INVALID)
    choices = obj["choices"]
    _check(type(choices) is list, RejectionCode.COMPLETION_CHOICES_TYPE)
    _check(len(choices) == 1, RejectionCode.COMPLETION_CHOICES_LENGTH)
    choice = choices[0]
    _check(type(choice) is dict, RejectionCode.COMPLETION_CHOICE_TYPE)
    _check(
        {"index", "message", "finish_reason"} <= choice.keys()
        <= {"index", "message", "finish_reason", "logprobs"},
        RejectionCode.COMPLETION_CHOICE_KEYS,
    )
    if "logprobs" in choice:
        _check(choice["logprobs"] is None, RejectionCode.COMPLETION_CHOICE_LOGPROBS)
    _tokens(choice["index"], 0, RejectionCode.COMPLETION_CHOICE_INDEX)
    msg = choice["message"]
    _check(choice["finish_reason"] == "stop", RejectionCode.COMPLETION_FINISH_REASON)
    _check(type(msg) is dict, RejectionCode.COMPLETION_MESSAGE_TYPE)
    _check(set(msg) == {"role", "content"}, RejectionCode.COMPLETION_MESSAGE_KEYS)
    _check(msg["role"] == "assistant", RejectionCode.COMPLETION_MESSAGE_ROLE)
    _check(isinstance(msg["content"], str), RejectionCode.COMPLETION_MESSAGE_CONTENT_TYPE)
    usage = obj["usage"]
    _check(type(usage) is dict, RejectionCode.COMPLETION_USAGE_TYPE)
    _check(
        {"prompt_tokens", "completion_tokens", "total_tokens"} <= usage.keys()
        <= {
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "prompt_tokens_details",
            "prompt_cache_hit_tokens",
            "prompt_cache_miss_tokens",
            "completion_tokens_details",
        },
        RejectionCode.COMPLETION_USAGE_KEYS,
    )
    prompt = _tokens(
        usage["prompt_tokens"], 2048, RejectionCode.COMPLETION_PROMPT_TOKENS
    )
    output = _tokens(
        usage["completion_tokens"], 128, RejectionCode.COMPLETION_COMPLETION_TOKENS
    )
    total = _tokens(usage["total_tokens"], 2048, RejectionCode.COMPLETION_TOTAL_TOKENS)
    _check(prompt > 0, RejectionCode.COMPLETION_PROMPT_TOKENS_ZERO)
    _check(output > 0, RejectionCode.COMPLETION_COMPLETION_TOKENS_ZERO)
    _check(prompt + output == total, RejectionCode.COMPLETION_TOKENS_SUM)
    if "prompt_cache_hit_tokens" in usage or "prompt_cache_miss_tokens" in usage:
        _check(
            "prompt_cache_hit_tokens" in usage and "prompt_cache_miss_tokens" in usage,
            RejectionCode.COMPLETION_CACHE_PAIR,
        )
        hit = _tokens(
            usage["prompt_cache_hit_tokens"], prompt, RejectionCode.COMPLETION_CACHE_HIT_TOKENS
        )
        miss = _tokens(
            usage["prompt_cache_miss_tokens"], prompt, RejectionCode.COMPLETION_CACHE_MISS_TOKENS
        )
        _check(hit + miss == prompt, RejectionCode.COMPLETION_CACHE_SUM)
    if "prompt_tokens_details" in usage:
        details = usage["prompt_tokens_details"]
        _check(type(details) is dict, RejectionCode.COMPLETION_PROMPT_DETAILS_TYPE)
        _check(
            set(details) == {"cached_tokens"},
            RejectionCode.COMPLETION_PROMPT_DETAILS_KEYS,
        )
        cached = _tokens(
            details["cached_tokens"],
            prompt,
            RejectionCode.COMPLETION_PROMPT_DETAILS_CACHED_TOKENS,
        )
        if "prompt_cache_hit_tokens" in usage:
            _check(
                cached == usage["prompt_cache_hit_tokens"],
                RejectionCode.COMPLETION_PROMPT_DETAILS_MISMATCH,
            )
    if "completion_tokens_details" in usage:
        details = usage["completion_tokens_details"]
        _check(type(details) is dict, RejectionCode.COMPLETION_COMPLETION_DETAILS_INVALID)
        keys = set(details)
        _check(
            keys in ({"reasoning_tokens"}, {"reasoning_tokens", "safety_tokens"}),
            RejectionCode.COMPLETION_COMPLETION_DETAILS_INVALID,
        )
        _check(
            type(details["reasoning_tokens"]) is int and details["reasoning_tokens"] == 0,
            RejectionCode.COMPLETION_COMPLETION_DETAILS_INVALID,
        )
        if "safety_tokens" in details:
            _check(
                type(details["safety_tokens"]) is int and details["safety_tokens"] == 0,
                RejectionCode.COMPLETION_COMPLETION_DETAILS_INVALID,
            )
    try:
        content = msg["content"].encode()
    except UnicodeEncodeError:
        raise ValidationFailure(RejectionCode.COMPLETION_CONTENT_ENCODING) from None
    try:
        valid_content = verify(INPUT, content)
    except (ValueError, TypeError):
        raise ValidationFailure(RejectionCode.COMPLETION_CONTENT_INVALID) from None
    _check(valid_content, RejectionCode.COMPLETION_CONTENT_INVALID)
    return content, dict(
        content_hash=sha256_bytes(content),
        usage=usage,
        usage_source="provider_self_report",
        provider_model=obj["model"],
        provider_model_version="unknown",
        system_fingerprint=obj.get("system_fingerprint", "unknown"),
        cost="unknown",
    )


def event(obj):
    return b"data: " + _encode(obj) + b"\n\n"


def to_sse(raw):
    completion(raw)
    obj = decode(raw)
    usage = obj.pop("usage")
    message = obj.pop("choices")[0]["message"]
    obj["object"] = "chat.completion.chunk"
    return (
        event(
            dict(
                obj,
                choices=[dict(index=0, delta=message, finish_reason=None, logprobs=None)],
            )
        )
        + event(
            dict(
                obj,
                choices=[dict(index=0, delta={}, finish_reason="stop", logprobs=None)],
                usage=usage,
            )
        )
        + b"data: [DONE]\n\n"
    )


def from_sse(raw):
    _check(
        type(raw) is bytes and len(raw) <= 16384 and raw.endswith(b"data: [DONE]\n\n"),
        RejectionCode.SSE_TYPE_SIZE_SUFFIX,
    )
    chunks = raw.split(b"\n\n")[:-2]
    _check(2 <= len(chunks) <= 130, RejectionCode.SSE_CHUNK_COUNT)
    content = ""
    for i, line in enumerate(chunks):
        _check(line.startswith(b"data: "), RejectionCode.SSE_LINE_PREFIX)
        obj = decode(line[6:])
        _check(
            type(obj) is dict and obj.get("object") == "chat.completion.chunk",
            RejectionCode.SSE_CHUNK_OBJECT,
        )
        if i == 0:
            header = {k: v for k, v in obj.items() if k not in ("choices", "usage")}
        if i == len(chunks) - 1:
            final_choices = obj.get("choices")
            _check(
                type(final_choices) is list and len(final_choices) == 1,
                RejectionCode.SSE_FINAL_CHOICES,
            )
            final_choice = final_choices[0]
            _check(
                type(final_choice) is dict
                and set(final_choice)
                in (
                    {"index", "delta", "finish_reason"},
                    {"index", "delta", "finish_reason", "logprobs"},
                ),
                RejectionCode.SSE_FINAL_CHOICE_KEYS,
            )
            if "logprobs" in final_choice:
                _check(
                    final_choice["logprobs"] is None,
                    RejectionCode.SSE_FINAL_LOGPROBS,
                )
            expected_final = dict(index=0, delta={}, finish_reason="stop")
            if "logprobs" in final_choice:
                expected_final["logprobs"] = None
            _check(
                "usage" in obj
                and _encode(obj)
                == _encode(dict(header, choices=[expected_final], usage=obj["usage"])),
                RejectionCode.SSE_FINAL_OBJECT,
            )
            break
        choices = obj.get("choices")
        _check(
            type(choices) is list and len(choices) == 1 and isinstance(choices[0], dict),
            RejectionCode.SSE_CHOICE_LIST,
        )
        choice = choices[0]
        _check(
            set(choice)
            in (
                {"index", "delta", "finish_reason"},
                {"index", "delta", "finish_reason", "logprobs"},
            ),
            RejectionCode.SSE_CHOICE_KEYS,
        )
        if "logprobs" in choice:
            _check(choice["logprobs"] is None, RejectionCode.SSE_CHOICE_LOGPROBS)
        delta = choice.get("delta")
        _check(type(delta) is dict, RejectionCode.SSE_DELTA_TYPE)
        _check(isinstance(delta.get("content"), str), RejectionCode.SSE_DELTA_CONTENT_TYPE)
        fragment = delta["content"]
        expected = {"content": fragment}
        if i == 0:
            expected["role"] = "assistant"
        expected_choice = dict(index=0, delta=expected, finish_reason=None)
        if "logprobs" in choice:
            expected_choice["logprobs"] = None
        _check(
            _encode(obj) == _encode(dict(header, choices=[expected_choice])),
            RejectionCode.SSE_CHOICE_OBJECT,
        )
        content += fragment
    message = dict(role="assistant", content=content)
    return completion(
        _encode(
            dict(
                header,
                object="chat.completion",
                usage=obj["usage"],
                choices=[dict(index=0, message=message, finish_reason="stop")],
            )
        )
    )


def diagnose_response(raw):
    """Offline, read-only per-step diagnostics. Never accepts or mutates state."""
    checks = []

    def run(name, fn):
        try:
            result = fn()
        except ValidationFailure as exc:
            checks.append(dict(check=name, ok=False, reason=exc.reason.value))
            return None, False
        except Exception:
            checks.append(dict(check=name, ok=False, reason="unexpected_error"))
            return None, False
        checks.append(dict(check=name, ok=True))
        return result, True

    ok = type(raw) is bytes and 0 < len(raw) <= 4096
    reason = None
    if not ok:
        reason = (
            RejectionCode.RESPONSE_SIZE_LIMIT.value
            if type(raw) is bytes and len(raw) > 4096
            else RejectionCode.JSON_TYPE_OR_LIMIT.value
        )
    checks.append(
        dict(
            check="response.type_and_size",
            ok=ok,
            **({} if ok else {"reason": reason}),
        )
    )
    if ok:
        _, ok = run("json.decode", lambda: decode(raw))
    if ok:
        _, ok = run("completion", lambda: completion(raw))
    if ok:
        stream, ok = run("sse.to_sse", lambda: to_sse(raw))
    if ok:
        def check_sse_size(value):
            _check(len(value) <= 4096, RejectionCode.RESPONSE_SSE_SIZE_LIMIT)
            return value

        stream, ok = run("sse.size", lambda: check_sse_size(stream))
    if ok:
        def check_roundtrip(value):
            _check(
                from_sse(value) == completion(raw),
                RejectionCode.RESPONSE_SSE_ROUNDTRIP,
            )
            return True

        run("sse.from_sse_roundtrip", lambda: check_roundtrip(stream))
    first = next((item["reason"] for item in checks if not item["ok"]), None)
    return dict(
        validator_version=VALIDATOR_VERSION,
        valid=first is None and all(item["ok"] for item in checks),
        checks=checks,
        first_rejection=first,
    )
