"""Narrow stdio tool-bridge protocol for C1-IA/1 P3 preparation.

Pure JSON message builders and parsers only. The bridge exposes three logical
tools to a harness: read-only listing of the pinned tree, read-only file
reading, and submission *requests* (which never write molt directly; a trusted
supervisor later executes the authorized CLI write).

Path validation is lexical normalization plus optional symlink-aware root
confinement. Absolute paths, ``..`` segments, NUL/backslash paths, drive
prefixes and symlink escapes are rejected. No molt import, no network use.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = 1
MAX_PATH_LENGTH = 4096
MAX_TEXT_BYTES = 1 << 20
TOOLS = ("list_files", "read_file", "submit_request")
REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
HEX_HEAD = re.compile(r"^[0-9a-f]{40,64}$")

REQUEST_KEYS = frozenset(("v", "kind", "id", "tool", "args"))
RESPONSE_OK_KEYS = frozenset(("v", "kind", "id", "ok", "result"))
RESPONSE_ERR_KEYS = frozenset(("v", "kind", "id", "ok", "error"))
ERROR_KEYS = frozenset(("code", "message"))
RECEIPT_KEYS = frozenset(("accepted", "receipt_id", "request_id"))


class BridgeError(Exception):
    """Base protocol error with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class PathRejected(BridgeError):
    def __init__(self, message: str) -> None:
        super().__init__("path_rejected", message)


class RequestIdError(BridgeError):
    def __init__(self, message: str) -> None:
        super().__init__("invalid_request_id", message)


class CorrelationError(BridgeError):
    def __init__(self, message: str) -> None:
        super().__init__("correlation_mismatch", message)


@dataclass(frozen=True)
class ToolRequest:
    request_id: str
    tool: str
    args: dict[str, Any]


@dataclass(frozen=True)
class ToolResponse:
    request_id: str
    ok: bool
    result: dict[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None


def validate_request_id(request_id: object) -> str:
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise RequestIdError(f"invalid request id: {request_id!r}")
    return request_id


def normalize_relative_path(raw: object, *, allow_root: bool = False) -> str:
    """Lexically normalize a relative POSIX path, rejecting any escape form."""

    if not isinstance(raw, str):
        raise PathRejected("path must be a string")
    if not raw or len(raw) > MAX_PATH_LENGTH:
        raise PathRejected("path is empty or too long")
    if "\x00" in raw or "\\" in raw:
        raise PathRejected("path contains forbidden characters")
    if raw.startswith("~") or re.match(r"^[A-Za-z]:", raw):
        raise PathRejected("path must not use ~ or drive prefix")
    if raw.startswith("/"):
        raise PathRejected("absolute paths are rejected")
    if raw in (".", "./") and allow_root:
        return ""
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise PathRejected("parent traversal is rejected")
        parts.append(part)
    if not parts:
        if allow_root:
            return ""
        raise PathRejected("path must name a file under the root")
    return "/".join(parts)


def resolve_under_root(
    raw: object, root: Path, *, allow_root: bool = False, must_exist: bool = False
) -> tuple[str, Path]:
    """Validate a relative path and confine it under ``root`` without symlinks."""

    rel = normalize_relative_path(raw, allow_root=allow_root)
    root_resolved = Path(root).resolve()
    if not root_resolved.is_dir():
        raise PathRejected("root is not a directory")
    cur = root_resolved
    for part in rel.split("/") if rel else ():
        cur = cur / part
        try:
            info = os.lstat(cur)
        except FileNotFoundError:
            break
        except OSError as exc:
            raise PathRejected(f"cannot inspect path component: {exc}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise PathRejected("symlink components are rejected")
    resolved = root_resolved / rel if rel else root_resolved
    try:
        common = os.path.commonpath((str(root_resolved), str(resolved)))
    except ValueError as exc:
        raise PathRejected("path escapes root") from exc
    if common != str(root_resolved):
        raise PathRejected("path escapes root")
    if must_exist and not resolved.exists():
        raise PathRejected("path does not exist")
    if resolved.is_symlink():
        raise PathRejected("symlink target is rejected")
    return rel, resolved


def _validate_text(value: object, *, field: str, limit: int = MAX_TEXT_BYTES) -> str:
    if not isinstance(value, str):
        raise BridgeError("invalid_args", f"{field} must be a string")
    if len(value.encode("utf-8")) > limit:
        raise BridgeError("invalid_args", f"{field} exceeds size limit")
    return value


def _validate_file_entry(entry: object) -> dict[str, str]:
    if not isinstance(entry, Mapping) or set(entry) != {"path", "content"}:
        raise BridgeError("invalid_args", "file entry needs path and content")
    rel = normalize_relative_path(entry["path"], allow_root=False)
    content = _validate_text(entry["content"], field="content")
    return {"path": rel, "content": content}


def validate_args(
    tool: str,
    args: object,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    if not isinstance(args, Mapping):
        raise BridgeError("invalid_args", "args must be an object")
    keys = set(args)
    if tool == "list_files":
        if not keys <= {"path"}:
            raise BridgeError("invalid_args", "unexpected list_files arguments")
        raw_path = args.get("path", ".")
        rel = normalize_relative_path(raw_path, allow_root=True)
        if root is not None:
            rel, _ = resolve_under_root(
                raw_path, root, allow_root=True, must_exist=True
            )
        return {"path": rel or "."}
    if tool == "read_file":
        if not keys <= {"path", "max_bytes"} or "path" not in keys:
            raise BridgeError("invalid_args", "read_file needs path")
        raw_path = args["path"]
        rel = normalize_relative_path(raw_path, allow_root=False)
        if root is not None:
            rel, resolved = resolve_under_root(
                raw_path, root, allow_root=False, must_exist=True
            )
            if not resolved.is_file():
                raise PathRejected("read_file target is not a regular file")
        out: dict[str, Any] = {"path": rel}
        if "max_bytes" in args:
            max_bytes = args["max_bytes"]
            if type(max_bytes) is not int or max_bytes <= 0 or max_bytes > MAX_TEXT_BYTES:
                raise BridgeError("invalid_args", "invalid max_bytes")
            out["max_bytes"] = max_bytes
        return out
    if tool == "submit_request":
        required = {"request_id", "branch", "expect_generation", "expect_head", "files"}
        allowed = required | {"deletes"}
        if not required <= keys or not keys <= allowed:
            raise BridgeError("invalid_args", "submit_request arguments incomplete")
        validate_request_id(args["request_id"])
        branch = args["branch"]
        if not isinstance(branch, str) or not branch or len(branch) > 128:
            raise BridgeError("invalid_args", "invalid branch")
        expect_generation = args["expect_generation"]
        if type(expect_generation) is not int or expect_generation < 0:
            raise BridgeError("invalid_args", "invalid expect_generation")
        expect_head = args["expect_head"]
        if not isinstance(expect_head, str) or not HEX_HEAD.fullmatch(expect_head):
            raise BridgeError("invalid_args", "invalid expect_head")
        files_raw = args["files"]
        if not isinstance(files_raw, list):
            raise BridgeError("invalid_args", "files must be a list")
        files = [_validate_file_entry(item) for item in files_raw]
        deletes_raw = args.get("deletes", [])
        if not isinstance(deletes_raw, list):
            raise BridgeError("invalid_args", "deletes must be a list")
        deletes = [
            normalize_relative_path(item, allow_root=False) for item in deletes_raw
        ]
        seen: set[str] = set()
        for rel in [f["path"] for f in files] + deletes:
            if rel in seen:
                raise BridgeError("invalid_args", f"duplicate path: {rel}")
            seen.add(rel)
        if root is not None:
            for rel in list(seen):
                resolve_under_root(rel, root, allow_root=False)
        out = {
            "request_id": args["request_id"],
            "branch": branch,
            "expect_generation": expect_generation,
            "expect_head": expect_head,
            "files": files,
        }
        if deletes:
            out["deletes"] = deletes
        return out
    raise BridgeError("unknown_tool", f"unknown tool: {tool!r}")


def build_request(
    request_id: str,
    tool: str,
    args: Mapping[str, Any],
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    validate_request_id(request_id)
    if tool not in TOOLS:
        raise BridgeError("unknown_tool", f"unknown tool: {tool!r}")
    clean = validate_args(tool, args, root=root)
    return {
        "v": PROTOCOL_VERSION,
        "kind": "request",
        "id": request_id,
        "tool": tool,
        "args": clean,
    }


def encode_message(message: Mapping[str, Any]) -> str:
    return (
        json.dumps(message, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
    )


def decode_message(payload: str | bytes) -> dict[str, Any]:
    if isinstance(payload, bytes):
        try:
            payload = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BridgeError("invalid_json", "non-utf8 payload") from exc
    if not isinstance(payload, str):
        raise BridgeError("invalid_json", "payload must be text")
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise BridgeError("invalid_json", "malformed JSON") from exc
    if not isinstance(data, dict):
        raise BridgeError("invalid_json", "message must be an object")
    return data


def parse_request(
    payload: str | bytes | Mapping[str, Any],
    *,
    root: Path | None = None,
) -> ToolRequest:
    data = dict(payload) if isinstance(payload, Mapping) else decode_message(payload)
    if set(data) != REQUEST_KEYS:
        raise BridgeError("invalid_request", "unexpected request fields")
    if data["v"] != PROTOCOL_VERSION:
        raise BridgeError("unsupported_version", "unsupported protocol version")
    if data["kind"] != "request":
        raise BridgeError("invalid_request", "kind must be request")
    request_id = validate_request_id(data["id"])
    tool = data["tool"]
    if not isinstance(tool, str) or tool not in TOOLS:
        raise BridgeError("unknown_tool", f"unknown tool: {tool!r}")
    args = validate_args(tool, data["args"], root=root)
    return ToolRequest(request_id, tool, args)


def build_response(request_id: str, result: Mapping[str, Any]) -> dict[str, Any]:
    validate_request_id(request_id)
    if not isinstance(result, Mapping):
        raise BridgeError("invalid_response", "result must be an object")
    return {
        "v": PROTOCOL_VERSION,
        "kind": "response",
        "id": request_id,
        "ok": True,
        "result": dict(result),
    }


def build_error_response(
    request_id: str, code: str, message: str
) -> dict[str, Any]:
    validate_request_id(request_id)
    if not isinstance(code, str) or not code:
        raise BridgeError("invalid_response", "error code must be non-empty")
    if not isinstance(message, str):
        raise BridgeError("invalid_response", "error message must be a string")
    return {
        "v": PROTOCOL_VERSION,
        "kind": "response",
        "id": request_id,
        "ok": False,
        "error": {"code": code, "message": message},
    }


def parse_response(
    payload: str | bytes | Mapping[str, Any],
) -> ToolResponse:
    data = dict(payload) if isinstance(payload, Mapping) else decode_message(payload)
    if data.get("v") != PROTOCOL_VERSION:
        raise BridgeError("unsupported_version", "unsupported protocol version")
    if data.get("kind") != "response":
        raise BridgeError("invalid_response", "kind must be response")
    request_id = validate_request_id(data.get("id"))
    ok = data.get("ok")
    if ok is True:
        if set(data) != RESPONSE_OK_KEYS:
            raise BridgeError("invalid_response", "unexpected response fields")
        result = data["result"]
        if not isinstance(result, Mapping):
            raise BridgeError("invalid_response", "result must be an object")
        return ToolResponse(request_id, True, result=dict(result))
    if ok is False:
        if set(data) != RESPONSE_ERR_KEYS:
            raise BridgeError("invalid_response", "unexpected error fields")
        error = data["error"]
        if not isinstance(error, Mapping) or set(error) != ERROR_KEYS:
            raise BridgeError("invalid_response", "invalid error object")
        code = error["code"]
        message = error["message"]
        if not isinstance(code, str) or not code or not isinstance(message, str):
            raise BridgeError("invalid_response", "invalid error code or message")
        return ToolResponse(
            request_id, False, error_code=code, error_message=message
        )
    raise BridgeError("invalid_response", "ok must be boolean")


def correlate(response: ToolResponse, request_id: str) -> ToolResponse:
    validate_request_id(request_id)
    if response.request_id != request_id:
        raise CorrelationError(
            f"response id {response.request_id!r} does not match {request_id!r}"
        )
    return response


def build_submit_receipt(
    request_id: str, receipt_id: str, *, accepted: bool = True
) -> dict[str, Any]:
    validate_request_id(request_id)
    validate_request_id(receipt_id)
    if not isinstance(accepted, bool):
        raise BridgeError("invalid_receipt", "accepted must be boolean")
    return {
        "accepted": accepted,
        "receipt_id": receipt_id,
        "request_id": request_id,
    }


def parse_submit_receipt(
    result: Mapping[str, Any], request_id: str
) -> dict[str, Any]:
    if not isinstance(result, Mapping) or set(result) != RECEIPT_KEYS:
        raise BridgeError("invalid_receipt", "unexpected receipt fields")
    if result["request_id"] != request_id:
        raise CorrelationError("receipt request id mismatch")
    validate_request_id(result["receipt_id"])
    if not isinstance(result["accepted"], bool):
        raise BridgeError("invalid_receipt", "accepted must be boolean")
    return dict(result)
