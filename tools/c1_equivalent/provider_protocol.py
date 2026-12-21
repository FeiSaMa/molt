"""Offline provider protocol normalization skeleton for C1-IA/1 S3.

Pure decoding/normalization of OpenCode ``/v1/chat/completions`` and Codex
``/v1/responses`` reply payloads (plain JSON, SSE ``data:`` frames, aggregated
dicts). This module performs no network I/O, imports no network library and
never starts a process. A PASS is not C-1 evidence; C-1 remains unmet.

Error classification follows ``local_inference``:
``LocalInferenceError`` (or subclasses without ``ValidationError``) means the
input/route is unsupported or incomplete -> callers map to BLOCKED;
``ValidationError`` means an observed violation (canned, error, wrong model,
malformed, truncated, multiple choices) -> callers map to FAIL.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .local_inference import (
    FINISH_REASONS,
    InferenceProfile,
    LocalInferenceError,
    ValidationError,
    validate_profile,
)

CHAT_ROUTE = "opencode_chat_completions"
RESPONSES_ROUTE = "codex_responses"
ROUTES = (CHAT_ROUTE, RESPONSES_ROUTE)
CANNED_MARKERS = ("canned", "synthetic", "fixture")
MAX_FRAMES = 4096


@dataclass(frozen=True)
class ToolCall:
    """Normalized tool call; ``arguments`` is parsed JSON (an object)."""

    id: str
    name: str
    arguments: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass(frozen=True)
class ProviderReply:
    """Normalized provider reply across both harness routes."""

    route: str
    model: str
    text: str
    tool_calls: tuple[ToolCall, ...]
    reasoning: str | None
    finish: str
    streaming: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "model": self.model,
            "text": self.text,
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "reasoning": self.reasoning,
            "finish": self.finish,
            "streaming": self.streaming,
        }


def _reject_canned(obj: object) -> None:
    if isinstance(obj, dict):
        for marker in CANNED_MARKERS:
            if obj.get(marker):
                raise ValidationError("canned_response")


def _reject_error(obj: dict[str, Any]) -> None:
    if obj.get("error"):
        raise ValidationError("response_error")


def _check_model(value: object, profile: InferenceProfile) -> str:
    if not isinstance(value, str) or value != profile.model_alias:
        raise ValidationError("response_model_mismatch")
    return value


def _parse_arguments(value: object) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValidationError("tool_arguments_malformed") from exc
        if not isinstance(parsed, dict):
            raise ValidationError("tool_arguments_not_object")
        return parsed
    raise ValidationError("tool_arguments_missing")


def _tool_call(
    call_id: object,
    name: object,
    arguments: object,
    seen: set[str],
) -> ToolCall:
    if not isinstance(call_id, str) or not call_id.strip():
        raise ValidationError("tool_call_id_missing")
    if call_id in seen:
        raise ValidationError("tool_call_id_duplicate")
    seen.add(call_id)
    if not isinstance(name, str) or not name.strip():
        raise ValidationError("tool_call_name_missing")
    return ToolCall(id=call_id, name=name, arguments=_parse_arguments(arguments))


def _parse_json_text(raw: str) -> object:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError("malformed_json") from exc


def _decode_raw(raw: object) -> tuple[str, bool]:
    """Return (text, looks_like_sse) from bytes/str; reject other types."""

    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationError("invalid_utf8") from exc
    if not isinstance(raw, str):
        raise LocalInferenceError("unsupported_raw_type")
    if not raw.strip():
        raise ValidationError("empty_response")
    stripped = raw.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        return raw, False
    if any(
        line.startswith("data:") or line.startswith("event:") or not line.strip()
        for line in raw.splitlines()
    ):
        return raw, True
    raise ValidationError("malformed_json")


def _parse_sse(text: str) -> tuple[list[object], bool]:
    """Parse SSE frames; returns (payloads, saw_done)."""

    frames: list[object] = []
    saw_done = False
    current: list[str] = []
    current_event: str | None = None

    def flush() -> None:
        nonlocal current_event
        if not current:
            current_event = None
            return
        payload = "\n".join(current)
        if payload.strip() == "[DONE]":
            raise ValidationError("unexpected_done_position")
        obj = _parse_json_text(payload)
        if current_event and isinstance(obj, dict) and "type" not in obj:
            obj = {**obj, "type": current_event}
        frames.append(obj)
        if len(frames) > MAX_FRAMES:
            raise ValidationError("stream_too_many_frames")
        current.clear()
        current_event = None

    for line in text.splitlines():
        if not line.strip():
            flush()
            continue
        if line.startswith("event:"):
            current_event = line[len("event:") :].strip()
            continue
        if line.startswith("data:"):
            data = line[len("data:") :]
            if data.startswith(" "):
                data = data[1:]
            if data.strip() == "[DONE]":
                flush()
                saw_done = True
                continue
            current.append(data)
            continue
        if line.startswith(":") or line.startswith("id:") or line.startswith("retry:"):
            continue
        raise ValidationError("malformed_sse_frame")
    flush()
    if not frames and not saw_done:
        raise ValidationError("malformed_sse_frame")
    if saw_done:
        # Keep parsing strict: no frame may follow [DONE].
        data_lines = [
            line[len("data:") :].strip()
            for line in text.splitlines()
            if line.startswith("data:")
        ]
        if data_lines and data_lines[-1] != "[DONE]":
            raise ValidationError("frame_after_done")
    return frames, saw_done


# -- chat/completions -----------------------------------------------------


def _parse_chat_tool_calls(value: object) -> list[ToolCall]:
    if not isinstance(value, list) or not value:
        raise ValidationError("tool_calls_invalid")
    seen: set[str] = set()
    calls: list[ToolCall] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValidationError("tool_call_not_object")
        _reject_canned(item)
        kind = item.get("type", "function")
        if kind != "function":
            raise ValidationError("tool_call_type")
        function = item.get("function")
        if not isinstance(function, dict):
            raise ValidationError("tool_call_function_missing")
        _reject_canned(function)
        calls.append(
            _tool_call(
                item.get("id"),
                function.get("name"),
                function.get("arguments"),
                seen,
            )
        )
    return calls


def _normalize_chat_object(obj: object, profile: InferenceProfile) -> ProviderReply:
    if not isinstance(obj, dict):
        raise ValidationError("response_not_object")
    _reject_error(obj)
    _reject_canned(obj)
    if obj.get("object") not in (None, "chat.completion"):
        raise ValidationError("response_object_type")
    model = _check_model(obj.get("model"), profile)
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValidationError("choices_missing")
    if len(choices) != 1:
        raise ValidationError("choices_count")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise ValidationError("choice_not_object")
    _reject_canned(choice)
    _reject_error(choice)
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ValidationError("message_missing")
    _reject_canned(message)
    if message.get("role") != "assistant":
        raise ValidationError("message_role")
    finish = choice.get("finish_reason")
    if not isinstance(finish, str) or finish not in FINISH_REASONS:
        raise ValidationError("finish_reason")

    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise ValidationError("content_type")
    text = content or ""

    tool_calls: list[ToolCall] = []
    if "tool_calls" in message and message["tool_calls"] is not None:
        tool_calls = _parse_chat_tool_calls(message["tool_calls"])

    reasoning = message.get("reasoning")
    if reasoning is None and "reasoning_content" in message:
        reasoning = message.get("reasoning_content")
    if reasoning is not None and not isinstance(reasoning, str):
        raise ValidationError("reasoning_type")

    if content is None and not tool_calls:
        raise ValidationError("content_empty")
    if content is not None and not text.strip() and not tool_calls:
        raise ValidationError("content_empty")
    if tool_calls and finish != "tool_calls":
        # Strict: tool padding must be reported as tool_calls, not stop.
        if finish == "stop":
            raise ValidationError("finish_reason_tool_mismatch")

    return ProviderReply(
        route=CHAT_ROUTE,
        model=model,
        text=text,
        tool_calls=tuple(tool_calls),
        reasoning=reasoning,
        finish=finish,
        streaming=False,
    )


def _normalize_chat_sse(frames: list[object], profile: InferenceProfile) -> ProviderReply:
    if not frames:
        raise ValidationError("malformed_sse_frame")
    model: str | None = None
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_map: dict[int, dict[str, Any]] = {}
    finish: str | None = None
    saw_delta = False
    for frame in frames:
        if not isinstance(frame, dict):
            raise ValidationError("frame_not_object")
        _reject_error(frame)
        _reject_canned(frame)
        if "model" in frame and frame["model"] is not None:
            frame_model = _check_model(frame["model"], profile)
            if model is not None and model != frame_model:
                raise ValidationError("model_changed_mid_stream")
            model = frame_model
        choices = frame.get("choices")
        if choices is None:
            continue
        if not isinstance(choices, list) or len(choices) != 1:
            raise ValidationError("choices_count" if isinstance(choices, list) else "choices_missing")
        choice = choices[0]
        if not isinstance(choice, dict):
            raise ValidationError("choice_not_object")
        _reject_canned(choice)
        _reject_error(choice)
        delta = choice.get("delta")
        if delta is not None:
            if not isinstance(delta, dict):
                raise ValidationError("delta_not_object")
            _reject_canned(delta)
            role = delta.get("role")
            if role is not None and role != "assistant":
                raise ValidationError("message_role")
            piece = delta.get("content")
            if piece is not None:
                if not isinstance(piece, str):
                    raise ValidationError("content_type")
                content_parts.append(piece)
                saw_delta = True
            reason_piece = delta.get("reasoning")
            if reason_piece is None:
                reason_piece = delta.get("reasoning_content")
            if reason_piece is not None:
                if not isinstance(reason_piece, str):
                    raise ValidationError("reasoning_type")
                reasoning_parts.append(reason_piece)
            for item in delta.get("tool_calls") or []:
                if not isinstance(item, dict):
                    raise ValidationError("tool_call_not_object")
                _reject_canned(item)
                index = item.get("index")
                if type(index) is not int or index < 0:
                    raise ValidationError("tool_call_index")
                slot = tool_map.setdefault(
                    index, {"id": None, "name": None, "arguments": ""}
                )
                if item.get("id"):
                    if not isinstance(item["id"], str):
                        raise ValidationError("tool_call_id_missing")
                    slot["id"] = item["id"]
                function = item.get("function")
                if function is not None:
                    if not isinstance(function, dict):
                        raise ValidationError("tool_call_function_missing")
                    if function.get("name"):
                        if not isinstance(function["name"], str):
                            raise ValidationError("tool_call_name_missing")
                        slot["name"] = function["name"]
                    args_piece = function.get("arguments")
                    if args_piece is not None:
                        if not isinstance(args_piece, str):
                            raise ValidationError("tool_arguments_malformed")
                        slot["arguments"] += args_piece
        message = choice.get("message")
        if message is not None:
            # Some servers send the full message in the final chunk.
            if not isinstance(message, dict):
                raise ValidationError("message_missing")
            _reject_canned(message)
            if message.get("content") is not None:
                if not isinstance(message["content"], str):
                    raise ValidationError("content_type")
                if message["content"] and not content_parts:
                    content_parts.append(message["content"])
            for item in message.get("tool_calls") or []:
                if not isinstance(item, dict):
                    raise ValidationError("tool_call_not_object")
                function = item.get("function") or {}
                if not isinstance(function, dict):
                    raise ValidationError("tool_call_function_missing")
                index = len(tool_map)
                tool_map[index] = {
                    "id": item.get("id"),
                    "name": function.get("name"),
                    "arguments": function.get("arguments", ""),
                }
        chunk_finish = choice.get("finish_reason")
        if chunk_finish is not None:
            if not isinstance(chunk_finish, str) or chunk_finish not in FINISH_REASONS:
                raise ValidationError("finish_reason")
            finish = chunk_finish
    if model is None:
        raise ValidationError("response_model_mismatch")
    if finish is None:
        raise ValidationError("truncated_stream")
    seen: set[str] = set()
    calls: list[ToolCall] = []
    for index in sorted(tool_map):
        slot = tool_map[index]
        calls.append(
            _tool_call(slot["id"], slot["name"], slot["arguments"], seen)
        )
    text = "".join(content_parts)
    reasoning = "".join(reasoning_parts) if reasoning_parts else None
    if not text.strip() and not calls:
        raise ValidationError("content_empty")
    if calls and finish == "stop":
        raise ValidationError("finish_reason_tool_mismatch")
    if not saw_delta and not text and not calls:
        raise ValidationError("content_empty")
    return ProviderReply(
        route=CHAT_ROUTE,
        model=model,
        text=text,
        tool_calls=tuple(calls),
        reasoning=reasoning,
        finish=finish,
        streaming=True,
    )


# -- responses ------------------------------------------------------------


def _normalize_responses_object(obj: object, profile: InferenceProfile) -> ProviderReply:
    if not isinstance(obj, dict):
        raise ValidationError("response_not_object")
    _reject_error(obj)
    _reject_canned(obj)
    if obj.get("object") not in (None, "response"):
        raise ValidationError("response_object_type")
    status = obj.get("status")
    if status is not None:
        if not isinstance(status, str):
            raise ValidationError("response_status")
        if status == "incomplete":
            raise ValidationError("response_incomplete")
        if status != "completed":
            raise ValidationError("response_not_completed")
    model = _check_model(obj.get("model"), profile)
    output = obj.get("output")
    if not isinstance(output, list):
        raise ValidationError("output_missing")
    if not output:
        raise ValidationError("output_empty")
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    seen: set[str] = set()
    for item in output:
        if not isinstance(item, dict):
            raise ValidationError("output_item_not_object")
        _reject_canned(item)
        _reject_error(item)
        kind = item.get("type")
        if kind == "message":
            if item.get("role") != "assistant":
                raise ValidationError("message_role")
            content = item.get("content")
            if not isinstance(content, list):
                raise ValidationError("message_content")
            for part in content:
                if not isinstance(part, dict):
                    raise ValidationError("content_part_not_object")
                _reject_canned(part)
                if part.get("type") not in ("output_text", "text"):
                    raise ValidationError("content_part_type")
                value = part.get("text")
                if not isinstance(value, str):
                    raise ValidationError("content_type")
                text_parts.append(value)
        elif kind == "function_call":
            call_id = item.get("call_id") or item.get("id")
            tool_calls.append(
                _tool_call(call_id, item.get("name"), item.get("arguments"), seen)
            )
        elif kind == "reasoning":
            summary = item.get("summary")
            if summary is not None:
                if not isinstance(summary, list):
                    raise ValidationError("reasoning_summary")
                for part in summary:
                    if not isinstance(part, dict):
                        raise ValidationError("reasoning_part")
                    value = part.get("text")
                    if value is not None:
                        if not isinstance(value, str):
                            raise ValidationError("reasoning_type")
                        reasoning_parts.append(value)
            content = item.get("content")
            if content is not None:
                if not isinstance(content, list):
                    raise ValidationError("reasoning_content")
                for part in content:
                    if not isinstance(part, dict):
                        raise ValidationError("reasoning_part")
                    value = part.get("text")
                    if value is not None:
                        if not isinstance(value, str):
                            raise ValidationError("reasoning_type")
                        reasoning_parts.append(value)
        else:
            raise ValidationError("output_item_type")
    text = "".join(text_parts)
    if not text.strip() and not tool_calls:
        raise ValidationError("content_empty")
    finish = "tool_calls" if tool_calls and not text.strip() else "stop"
    if tool_calls:
        finish = "tool_calls"
    reasoning = "".join(reasoning_parts) if reasoning_parts else None
    return ProviderReply(
        route=RESPONSES_ROUTE,
        model=model,
        text=text,
        tool_calls=tuple(tool_calls),
        reasoning=reasoning,
        finish=finish,
        streaming=False,
    )


def _normalize_responses_sse(frames: list[object], profile: InferenceProfile) -> ProviderReply:
    if not frames:
        raise ValidationError("malformed_sse_frame")
    final: dict[str, Any] | None = None
    for frame in frames:
        if not isinstance(frame, dict):
            raise ValidationError("frame_not_object")
        _reject_error(frame)
        _reject_canned(frame)
        kind = frame.get("type")
        if not isinstance(kind, str) or not kind:
            raise ValidationError("frame_type_missing")
        if kind in ("error", "response.failed", "response.incomplete"):
            raise ValidationError("response_error")
        if kind == "response.completed":
            response = frame.get("response")
            if not isinstance(response, dict):
                raise ValidationError("completed_response_missing")
            if final is not None:
                raise ValidationError("duplicate_completed_response")
            final = response
    if final is None:
        raise ValidationError("truncated_stream")
    reply = _normalize_responses_object(final, profile)
    return ProviderReply(
        route=reply.route,
        model=reply.model,
        text=reply.text,
        tool_calls=reply.tool_calls,
        reasoning=reply.reasoning,
        finish=reply.finish,
        streaming=True,
    )


def normalize_reply(
    route: str,
    raw: object,
    profile: InferenceProfile,
) -> ProviderReply:
    """Normalize a provider reply; fail closed on unknown route/structure."""

    if route not in ROUTES:
        raise LocalInferenceError("unknown_route")
    if not isinstance(profile, InferenceProfile):
        raise LocalInferenceError("profile_type")
    validate_profile(profile)

    if isinstance(raw, dict):
        if route == CHAT_ROUTE:
            return _normalize_chat_object(raw, profile)
        return _normalize_responses_object(raw, profile)
    if isinstance(raw, list):
        # Sequence of already-decoded frames: treated as streaming frames.
        if route == CHAT_ROUTE:
            return _normalize_chat_sse(raw, profile)
        return _normalize_responses_sse(raw, profile)

    text, looks_like_sse = _decode_raw(raw)
    if not looks_like_sse:
        obj = _parse_json_text(text)
        if route == CHAT_ROUTE:
            return _normalize_chat_object(obj, profile)
        return _normalize_responses_object(obj, profile)

    frames, saw_done = _parse_sse(text)
    if route == CHAT_ROUTE:
        if not saw_done:
            raise ValidationError("truncated_stream")
        return _normalize_chat_sse(frames, profile)
    return _normalize_responses_sse(frames, profile)
