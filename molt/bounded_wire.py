"""Synthetic OpenCode 2.6.7 wire profile. No transport."""

import json
from datetime import date

from molt.bounded_run import INPUT, _encode, _require, verify
from molt.core.hash import sha256_bytes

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
    _require(len(obj) == len(items))
    return obj


def decode(raw, *, limit=8192):
    _require(type(raw) is bytes and type(limit) is int and 0 < len(raw) <= limit <= 4 * 1024 * 1024)
    try:
        return json.loads(raw.decode("ascii"), object_pairs_hook=_unique)
    except RecursionError:
        raise ValueError("nested JSON") from None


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


def _tokens(n, limit):
    _require(type(n) is int and 0 <= n <= limit)
    return n


def completion(raw):
    obj = decode(raw)
    _require(
        type(obj) is dict
        and set(obj) - {"system_fingerprint"}
        == {"id", "object", "created", "model", "choices", "usage"}
    )
    for key in ("id", "system_fingerprint"):
        if key in obj:
            value = obj[key]
            _require(
                isinstance(value, str)
                and 1 <= len(value) <= 128
                and value.isascii()
                and value.isprintable()
            )
    _require(obj["object"] == "chat.completion" and obj["model"] == MODEL)
    _require(_tokens(obj["created"], 2**63 - 1) > 0)
    choices = obj["choices"]
    _require(type(choices) is list and len(choices) == 1)
    choice = choices[0]
    _require(
        type(choice) is dict
        and {"index", "message", "finish_reason"} <= choice.keys()
        <= {"index", "message", "finish_reason", "logprobs"}
    )
    if "logprobs" in choice:
        _require(choice["logprobs"] is None)
    _tokens(choice["index"], 0)
    msg = choice["message"]
    _require(
        choice["finish_reason"] == "stop"
        and type(msg) is dict
        and set(msg) == {"role", "content"}
        and msg["role"] == "assistant"
        and isinstance(msg["content"], str)
    )
    usage = obj["usage"]
    _require(
        type(usage) is dict
        and {"prompt_tokens", "completion_tokens", "total_tokens"}
        <= usage.keys()
        <= {
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "prompt_tokens_details",
            "prompt_cache_hit_tokens",
            "prompt_cache_miss_tokens",
            "completion_tokens_details",
        }
    )
    prompt = _tokens(usage["prompt_tokens"], 2048)
    output = _tokens(usage["completion_tokens"], 128)
    _require(prompt and output and prompt + output == _tokens(usage["total_tokens"], 2048))
    if "prompt_cache_hit_tokens" in usage or "prompt_cache_miss_tokens" in usage:
        _require("prompt_cache_hit_tokens" in usage and "prompt_cache_miss_tokens" in usage)
        _require(
            _tokens(usage["prompt_cache_hit_tokens"], prompt)
            + _tokens(usage["prompt_cache_miss_tokens"], prompt)
            == prompt
        )
    if "prompt_tokens_details" in usage:
        details = usage["prompt_tokens_details"]
        _require(type(details) is dict and set(details) == {"cached_tokens"})
        cached = _tokens(details["cached_tokens"], prompt)
        if "prompt_cache_hit_tokens" in usage:
            _require(cached == usage["prompt_cache_hit_tokens"])
    if "completion_tokens_details" in usage:
        _require(_encode(usage["completion_tokens_details"]) == b'{"reasoning_tokens":0}')
    content = msg["content"].encode()
    _require(verify(INPUT, content))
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
    _require(type(raw) is bytes and len(raw) <= 16384 and raw.endswith(b"data: [DONE]\n\n"))
    chunks = raw.split(b"\n\n")[:-2]
    _require(2 <= len(chunks) <= 130)
    content = ""
    for i, line in enumerate(chunks):
        _require(line.startswith(b"data: "))
        obj = decode(line[6:])
        _require(type(obj) is dict and obj.get("object") == "chat.completion.chunk")
        if i == 0:
            header = {k: v for k, v in obj.items() if k not in ("choices", "usage")}
        if i == len(chunks) - 1:
            final_choices = obj.get("choices")
            _require(type(final_choices) is list and len(final_choices) == 1)
            final_choice = final_choices[0]
            _require(
                type(final_choice) is dict
                and set(final_choice)
                in (
                    {"index", "delta", "finish_reason"},
                    {"index", "delta", "finish_reason", "logprobs"},
                )
            )
            if "logprobs" in final_choice:
                _require(final_choice["logprobs"] is None)
            expected_final = dict(index=0, delta={}, finish_reason="stop")
            if "logprobs" in final_choice:
                expected_final["logprobs"] = None
            _require(
                "usage" in obj
                and _encode(obj)
                == _encode(dict(header, choices=[expected_final], usage=obj["usage"]))
            )
            break
        choices = obj.get("choices")
        _require(type(choices) is list and len(choices) == 1 and isinstance(choices[0], dict))
        choice = choices[0]
        _require(
            set(choice) in (
                {"index", "delta", "finish_reason"},
                {"index", "delta", "finish_reason", "logprobs"},
            )
        )
        if "logprobs" in choice:
            _require(choice["logprobs"] is None)
        delta = choice.get("delta")
        _require(type(delta) is dict and isinstance(delta.get("content"), str))
        fragment = delta["content"]
        expected = {"content": fragment}
        if i == 0:
            expected["role"] = "assistant"
        expected_choice = dict(index=0, delta=expected, finish_reason=None)
        if "logprobs" in choice:
            expected_choice["logprobs"] = None
        _require(_encode(obj) == _encode(dict(header, choices=[expected_choice])))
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
