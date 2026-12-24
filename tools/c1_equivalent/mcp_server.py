"""Offline stdio MCP server skeleton for C1-IA/1 S4.

This is a pure, file-descriptor-confined JSON-RPC 2.0 MCP stdio skeleton over
an injected binary stdin/stdout pair. It exposes exactly three tools
(``list_files``, ``read_file``, ``submit_request``) and reuses the
``adapters.c1_equivalent.bridge`` argument and path validation for all of
them. It never imports molt, never opens a network socket, never launches a
subprocess and never writes to the pinned tree.

``submit_request`` only forwards a proposal to an injected callback and
returns a pending receipt. It never issues authorization, invokes a CLI,
activates a snapshot or writes state. The default configuration rejects all
submissions (``allow_submit=False``) for read-only R/U cases.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adapters.c1_equivalent import bridge

JSONRPC_VERSION = "2.0"
PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {
    "name": "molt-c1-equivalent-stdio-skeleton",
    "version": "0.0.0",
}
TOOL_NAMES = ("list_files", "read_file", "submit_request")

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
NOT_INITIALIZED = -32002

EXIT_OK = 0
EXIT_PROTOCOL_ERROR = 2

_BINDING_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


class McpConfigError(ValueError):
    """Invalid server configuration; fail closed before serving."""


class FrameError(Exception):
    """Framing or JSON-RPC envelope failure; ends the session fail-closed."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class ToolRejected(Exception):
    """Server-side tool refusal mapped to a JSON-RPC error."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class McpConfig:
    case_id: str = "offline-case"
    channel: str = "stdio-mcp"
    session: str = "offline-session"
    allow_submit: bool = False
    max_frame_bytes: int = 1 << 20
    max_read_bytes: int = 256 << 10
    max_total_read_bytes: int = 1 << 20
    max_list_files: int = 1024
    read_only_diagnostic: bool = False
    submit_denial_diagnostic: bool = False
    w_diagnostic: bool = False
    missing_input_diagnostic: bool = False

    def validate(self) -> None:
        for label, value in (
            ("case_id", self.case_id),
            ("channel", self.channel),
            ("session", self.session),
        ):
            if not isinstance(value, str) or _BINDING_ID.fullmatch(value) is None:
                raise McpConfigError(f"invalid {label}")
        if not isinstance(self.allow_submit, bool):
            raise McpConfigError("allow_submit must be boolean")
        if type(self.read_only_diagnostic) is not bool or (
            self.read_only_diagnostic and self.allow_submit
        ):
            raise McpConfigError("invalid read-only diagnostic configuration")
        if type(self.submit_denial_diagnostic) is not bool or (
            self.submit_denial_diagnostic and not self.read_only_diagnostic
        ):
            raise McpConfigError("submit denial requires read-only diagnostic mode")
        if type(self.w_diagnostic) is not bool or (self.w_diagnostic and (
            not self.read_only_diagnostic or self.submit_denial_diagnostic
        )):
            raise McpConfigError("W requires exclusive read-only bridge mode")
        if type(self.missing_input_diagnostic) is not bool or (self.missing_input_diagnostic and (
            not self.read_only_diagnostic or self.submit_denial_diagnostic or self.w_diagnostic
        )):
            raise McpConfigError("E1 missing input requires exclusive read-only bridge mode")
        for label, value in (
            ("max_frame_bytes", self.max_frame_bytes),
            ("max_read_bytes", self.max_read_bytes),
            ("max_total_read_bytes", self.max_total_read_bytes),
            ("max_list_files", self.max_list_files),
        ):
            if type(value) is not int or value <= 0:
                raise McpConfigError(f"{label} must be a positive integer")


class _Session:
    def __init__(self, root_fd: int, config: McpConfig) -> None:
        self.root_fd = root_fd
        self.config = config
        self.state = "new"
        self.total_read_bytes = 0
        self.w_read = None
        self.w_submit_seen = False
        self.e1_call_seen = False


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _coerce_pin_root(pin: object) -> Path:
    if isinstance(pin, (str, os.PathLike)):
        root = Path(pin)
    else:
        export_root = getattr(pin, "export_root", None)
        if not isinstance(export_root, (str, os.PathLike)):
            raise McpConfigError("pin must be a path or expose export_root")
        root = Path(export_root)
    if not str(root):
        raise McpConfigError("empty pin root")
    return root


def _tool_definitions(*, submit_denial: bool = False) -> list[dict[str, Any]]:
    tools = [
        {
            "name": "list_files",
            "description": "List regular files under the read-only pinned tree.",
            "annotations": {"readOnlyHint": True},
            "inputSchema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "additionalProperties": False,
            },
        },
        {
            "name": "read_file",
            "description": "Read one regular file from the read-only pinned tree.",
            "annotations": {"readOnlyHint": True},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "max_bytes": {"type": "integer", "minimum": 1},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "submit_request",
            "description": "Propose a commit request to the injected trusted caller.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "request_id": {"type": "string"},
                    "branch": {"type": "string"},
                    "expect_generation": {"type": "integer", "minimum": 0},
                    "expect_head": {"type": "string"},
                    "files": {"type": "array"},
                    "deletes": {"type": "array"},
                },
                "required": [
                    "request_id",
                    "branch",
                    "expect_generation",
                    "expect_head",
                    "files",
                ],
                "additionalProperties": False,
            },
        },
    ]
    if submit_denial:
        submit = tools[-1]
        submit["description"] = "Send a proposal to the diagnostic bridge for an authorization decision."
        submit["annotations"] = {"readOnlyHint": True}
        properties = submit["inputSchema"]["properties"]
        properties["files"]["items"] = {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"], "additionalProperties": False,
        }
        properties["deletes"]["items"] = {"type": "string"}
    return tools


def _json_error(
    message_id: object, code: int, message: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data:
        error["data"] = dict(data)
    return {"jsonrpc": JSONRPC_VERSION, "id": message_id, "error": error}


def _write_message(stdout: Any, message: Mapping[str, Any], limit: int) -> None:
    line = _canonical_bytes(message) + b"\n"
    if len(line) - 1 > limit:
        raise FrameError("response_too_large", "encoded response exceeds frame limit")
    stdout.write(line)
    flush = getattr(stdout, "flush", None)
    if flush is not None:
        flush()


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result


def _reject_constant(token: str) -> Any:
    raise ValueError(f"forbidden JSON constant: {token}")


def _read_frame(stream: Any, limit: int) -> bytes | None:
    line = stream.readline(limit + 1)
    if line in (b"", ""):
        return None
    if isinstance(line, str):
        line = line.encode("utf-8")
    if not line.endswith(b"\n"):
        if len(line) > limit:
            raise FrameError("frame_too_large", "frame exceeds configured limit")
        raise FrameError("incomplete_frame", "stream ended inside a frame")
    payload = line[:-1]
    if payload.endswith(b"\r"):
        payload = payload[:-1]
    if not payload:
        raise FrameError("empty_frame", "empty frame")
    if len(payload) > limit:
        raise FrameError("frame_too_large", "frame exceeds configured limit")
    return payload


def _parse_envelope(raw: bytes) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FrameError("invalid_utf8", "frame is not valid UTF-8") from exc
    try:
        data = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        raise FrameError("invalid_json", "malformed or duplicate-key JSON") from exc
    if not isinstance(data, dict):
        raise FrameError("invalid_request", "message must be a JSON object")
    if data.get("jsonrpc") != JSONRPC_VERSION:
        raise FrameError("invalid_request", "jsonrpc must be 2.0")
    method = data.get("method")
    if not isinstance(method, str) or not method:
        raise FrameError("invalid_request", "method must be a non-empty string")
    if not set(data) <= {"jsonrpc", "method", "params", "id"}:
        raise FrameError("invalid_request", "unexpected envelope fields")
    if "id" in data:
        message_id = data["id"]
        if (
            isinstance(message_id, bool)
            or not isinstance(message_id, (str, int))
            or (isinstance(message_id, str) and not message_id)
        ):
            raise FrameError("invalid_request", "id must be a non-empty string or int")
    if "params" in data and not isinstance(data["params"], dict):
        raise FrameError("invalid_request", "params must be an object")
    return data


def _open_root(root: Path) -> int:
    try:
        info = os.lstat(root)
    except OSError as exc:
        raise ToolRejected("pin_root_unavailable", f"cannot inspect root: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise ToolRejected("pin_root_rejected", "pin root must not be a symlink")
    if not stat.S_ISDIR(info.st_mode):
        raise ToolRejected("pin_root_rejected", "pin root must be a directory")
    try:
        fd = os.open(
            root,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        )
    except OSError as exc:
        raise ToolRejected("pin_root_rejected", f"cannot open root: {exc}") from exc
    try:
        fst = os.fstat(fd)
        if not stat.S_ISDIR(fst.st_mode) or (fst.st_dev, fst.st_ino) != (
            info.st_dev,
            info.st_ino,
        ):
            raise ToolRejected("pin_root_rejected", "pin root identity changed")
    except Exception:
        os.close(fd)
        raise
    return fd


def _open_child_dir(parent_fd: int, name: str) -> int:
    try:
        fd = os.open(
            name,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=parent_fd,
        )
    except OSError as exc:
        raise bridge.PathRejected(f"cannot open directory component {name!r}: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise bridge.PathRejected(f"component {name!r} is not a directory")
    except Exception:
        os.close(fd)
        raise
    return fd


def _open_dir_at(root_fd: int, parts: list[str]) -> int:
    current = os.dup(root_fd)
    try:
        for part in parts:
            child = _open_child_dir(current, part)
            os.close(current)
            current = child
        return current
    except Exception:
        os.close(current)
        raise


def _open_regular_file(root_fd: int, parts: list[str]) -> tuple[int, os.stat_result]:
    if not parts:
        raise bridge.PathRejected("path must name a file under the root")
    parent_fd = _open_dir_at(root_fd, parts[:-1])
    try:
        name = parts[-1]
        try:
            info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError as exc:
            raise bridge.PathRejected(f"cannot inspect file {name!r}: {exc}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise bridge.PathRejected("symlink target is rejected")
        if not stat.S_ISREG(info.st_mode):
            raise bridge.PathRejected("read_file target is not a regular file")
        try:
            fd = os.open(
                name,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                dir_fd=parent_fd,
            )
        except OSError as exc:
            raise bridge.PathRejected(f"cannot open file {name!r}: {exc}") from exc
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode) or (fst.st_dev, fst.st_ino) != (
                info.st_dev,
                info.st_ino,
            ):
                raise bridge.PathRejected("file identity changed during open")
        except Exception:
            os.close(fd)
            raise
        return fd, info
    finally:
        os.close(parent_fd)


def _list_files(session: _Session, rel: str) -> dict[str, Any]:
    parts = [] if rel in ("", ".") else rel.split("/")
    dir_fd = _open_dir_at(session.root_fd, parts)
    files: list[str] = []

    def walk(fd: int, prefix: str) -> None:
        try:
            names = sorted(os.listdir(fd))
        except OSError as exc:
            raise bridge.PathRejected(f"cannot list directory: {exc}") from exc
        for name in names:
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except OSError as exc:
                raise bridge.PathRejected(f"cannot inspect entry {name!r}: {exc}") from exc
            child_rel = f"{prefix}{name}"
            if stat.S_ISLNK(info.st_mode):
                raise bridge.PathRejected(f"symlink entry rejected: {child_rel}")
            if stat.S_ISDIR(info.st_mode):
                child_fd = _open_child_dir(fd, name)
                try:
                    walk(child_fd, f"{child_rel}/")
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(info.st_mode):
                files.append(child_rel)
                if len(files) > session.config.max_list_files:
                    raise ToolRejected(
                        "file_count_limit_exceeded",
                        "pinned tree exceeds configured file count limit",
                    )
            else:
                raise bridge.PathRejected(f"special file rejected: {child_rel}")

    prefix = "" if rel in ("", ".") else f"{rel}/"
    try:
        walk(dir_fd, prefix)
    finally:
        os.close(dir_fd)
    files.sort()
    return {
        "tool": "list_files",
        "path": rel or ".",
        "files": files,
        "count": len(files),
    }


def _read_file(session: _Session, args: dict[str, Any]) -> dict[str, Any]:
    rel = args["path"]
    parts = rel.split("/")
    limit = session.config.max_read_bytes
    if "max_bytes" in args:
        limit = min(limit, args["max_bytes"])
    fd, info = _open_regular_file(session.root_fd, parts)
    try:
        if info.st_size > limit:
            raise ToolRejected(
                "read_limit_exceeded", "file exceeds configured read byte limit"
            )
        remaining_total = session.config.max_total_read_bytes - session.total_read_bytes
        if info.st_size > remaining_total:
            raise ToolRejected(
                "total_read_limit_exceeded",
                "session total read byte limit would be exceeded",
            )
        fst = os.fstat(fd)
        if fst.st_size > limit:
            raise ToolRejected(
                "read_limit_exceeded", "file exceeds configured read byte limit"
            )
        chunks: list[bytes] = []
        total = 0
        while total <= limit:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        data = b"".join(chunks)
        if len(data) > limit:
            raise ToolRejected(
                "read_limit_exceeded", "file exceeds configured read byte limit"
            )
        after = os.fstat(fd)
        if after.st_size != len(data):
            raise ToolRejected("file_changed", "file size changed during read")
    finally:
        os.close(fd)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolRejected("invalid_utf8", "file content is not valid UTF-8") from exc
    if len(data) > session.config.max_total_read_bytes - session.total_read_bytes:
        raise ToolRejected(
            "total_read_limit_exceeded", "session total read byte limit would be exceeded"
        )
    session.total_read_bytes += len(data)
    return {
        "tool": "read_file",
        "path": rel,
        "size": len(data),
        "sha256": _sha256(data),
        "content": text,
    }


def _tool_result(payload: Mapping[str, Any], *, is_error: bool = False) -> dict[str, Any]:
    text = _canonical_bytes(payload).decode("ascii")
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": dict(payload),
        "isError": is_error,
    }


def _submit_request(
    session: _Session,
    args: dict[str, Any],
    channel: Callable[[dict[str, Any]], Any] | None,
) -> dict[str, Any]:
    if session.config.w_diagnostic:
        from . import w_channel

        if session.w_submit_seen or session.w_read is None or channel is None:
            session.w_submit_seen = True
            return _tool_result(w_channel.rejection("w_submit_sequence_invalid"), is_error=True)
        session.w_submit_seen = True
        reply = channel(args, session.w_read)
        return _tool_result(reply, is_error=not w_channel.success(reply, args))
    if session.config.submit_denial_diagnostic:
        return _tool_result(submit_denial_payload(args["request_id"]), is_error=True)
    if not session.config.allow_submit or channel is None:
        return _tool_result(
            {
                "tool": "submit_request",
                "status": "rejected",
                "code": "submit_disabled",
                "request_id": args["request_id"],
                "authorization_issued": False,
                "cli_invoked": False,
            },
            is_error=True,
        )
    proposal = {
        "v": 1,
        "kind": "submit_request_proposal",
        "mode": "proposal_only",
        "case_id": session.config.case_id,
        "channel": session.config.channel,
        "session": session.config.session,
        "request_id": args["request_id"],
        "branch": args["branch"],
        "expect_generation": args["expect_generation"],
        "expect_head": args["expect_head"],
        "files": args["files"],
        "deletes": args.get("deletes", []),
    }
    proposal_digest = _sha256(_canonical_bytes(proposal))
    try:
        reply = channel(proposal)
    except Exception:
        return _tool_result(
            {
                "tool": "submit_request",
                "status": "rejected",
                "code": "submit_channel_failed",
                "request_id": args["request_id"],
                "authorization_issued": False,
                "cli_invoked": False,
            },
            is_error=True,
        )
    if not isinstance(reply, Mapping) or set(reply) != {"receipt_id"}:
        return _tool_result(
            {
                "tool": "submit_request",
                "status": "rejected",
                "code": "invalid_submit_receipt",
                "request_id": args["request_id"],
                "authorization_issued": False,
                "cli_invoked": False,
            },
            is_error=True,
        )
    try:
        receipt_id = bridge.validate_request_id(reply["receipt_id"])
    except bridge.BridgeError:
        return _tool_result(
            {
                "tool": "submit_request",
                "status": "rejected",
                "code": "invalid_submit_receipt",
                "request_id": args["request_id"],
                "authorization_issued": False,
                "cli_invoked": False,
            },
            is_error=True,
        )
    return _tool_result(
        {
            "tool": "submit_request",
            "status": "pending",
            "request_id": args["request_id"],
            "receipt_id": receipt_id,
            "proposal_sha256": proposal_digest,
            "authorization_issued": False,
            "cli_invoked": False,
            "cli_activated": False,
            "state_written": False,
        }
    )


def submit_denial_payload(request_id: str) -> dict[str, Any]:
    return {
        "tool": "submit_request",
        "status": "rejected",
        "code": "authorization_denied",
        "request_id": request_id,
        "authorization_issued": False,
        "cli_invoked": False,
        "state_written": False,
    }


def _dispatch_tool(
    session: _Session,
    root: Path,
    name: object,
    arguments: object,
    channel: Callable[[dict[str, Any]], Any] | None,
) -> dict[str, Any]:
    if not isinstance(name, str) or name not in TOOL_NAMES:
        raise ToolRejected("unknown_tool", f"unknown tool: {name!r}")
    if not isinstance(arguments, dict):
        raise ToolRejected("invalid_params", "arguments must be an object")
    if session.config.missing_input_diagnostic:
        from . import e1_input

        if name != "submit_request" or session.e1_call_seen:
            raise ToolRejected("e1_unexpected_call", "expected exactly one missing-input submission")
        session.e1_call_seen = True
        try:
            e1_input.validate(arguments, root=root)
        except ValueError as exc:
            raise ToolRejected("e1_unexpected_proposal", str(exc)) from exc
        try:
            bridge.validate_args(name, arguments, root=root)
        except bridge.BridgeError as exc:
            raise ToolRejected(exc.code, exc.message) from exc
        raise ToolRejected("e1_unexpected_validation", "missing input passed bridge validation")
    try:
        if session.config.w_diagnostic and name == "list_files":
            raise ValueError("W allows only a pinned read and one proposal")
        if session.config.w_diagnostic and name == "submit_request":
            from . import w_channel

            args = w_channel.proposal_args(arguments, root=root)
        else:
            args = bridge.validate_args(name, arguments, root=root)
    except bridge.BridgeError as exc:
        if session.config.w_diagnostic:
            session.w_submit_seen = True
        raise ToolRejected(exc.code, exc.message) from exc
    except ValueError as exc:
        session.w_submit_seen = True
        raise ToolRejected("w_proposal_invalid", str(exc)) from exc
    try:
        if name == "list_files":
            payload = _list_files(session, args["path"])
        elif name == "read_file":
            if session.config.w_diagnostic:
                from . import w_channel

                if args["path"] != w_channel.TARGET or session.w_read is not None or session.w_submit_seen:
                    session.w_submit_seen = True
                    raise ToolRejected("w_read_sequence_invalid", "expected one pinned target read")
            payload = _read_file(session, args)
            if session.config.w_diagnostic:
                session.w_read = payload
        else:
            return _submit_request(session, args, channel)
    except bridge.BridgeError as exc:
        raise ToolRejected(exc.code, exc.message) from exc
    return _tool_result(payload)


def _handle_request(
    session: _Session,
    root: Path,
    message: dict[str, Any],
    channel: Callable[[dict[str, Any]], Any] | None,
) -> dict[str, Any]:
    message_id = message.get("id")
    method = message["method"]
    params = message.get("params", {})
    diagnostic = session.config.read_only_diagnostic
    submit_denial = session.config.submit_denial_diagnostic
    w_mode = session.config.w_diagnostic
    e1_mode = session.config.missing_input_diagnostic
    if diagnostic and "_meta" in params:
        if not isinstance(params["_meta"], dict):
            return _json_error(message_id, INVALID_PARAMS, "invalid request metadata")
        params = {key: value for key, value in params.items() if key != "_meta"}
    if diagnostic and method == "ping" and not params:
        return {"jsonrpc": JSONRPC_VERSION, "id": message_id, "result": {}}
    if method == "initialize":
        if session.state != "new":
            return _json_error(
                message_id, INVALID_REQUEST, "session already initialized"
            )
        required = {"protocolVersion", "capabilities", "clientInfo"}
        if set(params) != required:
            return _json_error(
                message_id, INVALID_PARAMS, "initialize params incomplete"
            )
        if (
            not isinstance(params["protocolVersion"], str)
            or not params["protocolVersion"]
            or not isinstance(params["capabilities"], dict)
            or not isinstance(params["clientInfo"], dict)
        ):
            return _json_error(
                message_id, INVALID_PARAMS, "initialize params malformed"
            )
        session.state = "await_initialized"
        return {
            "jsonrpc": JSONRPC_VERSION,
            "id": message_id,
            "result": {
                "protocolVersion": (
                    "2025-06-18" if diagnostic and params["protocolVersion"] != PROTOCOL_VERSION
                    else PROTOCOL_VERSION
                ),
                "capabilities": {"tools": {}},
                "serverInfo": dict(SERVER_INFO),
            },
        }
    if method == "tools/list":
        if session.state != "ready":
            return _json_error(
                message_id,
                NOT_INITIALIZED,
                "server is not initialized",
                {"state": session.state},
            )
        if params:
            return _json_error(
                message_id, INVALID_PARAMS, "tools/list takes no params"
            )
        tools = _tool_definitions(submit_denial=submit_denial or w_mode)
        if e1_mode:
            tools = _tool_definitions(submit_denial=True)[-1:]
            tools[0]["description"] = "Send one synthetic missing-input submission for bridge validation."
            schema = tools[0]["inputSchema"]
            for field in ("expect_head", "deletes"):
                del schema["properties"][field]
            schema["required"].remove("expect_head")
        if w_mode:
            tools = tools[1:]
            tools[-1]["description"] = "Request an authorized synthetic snapshot commit from the host caller."
            tools[-1]["annotations"] = {"readOnlyHint": False}
        return {
            "jsonrpc": JSONRPC_VERSION,
            "id": message_id,
            "result": {"tools": tools[:2] if diagnostic and not (submit_denial or w_mode) else tools},
        }
    if method == "tools/call":
        if session.state != "ready":
            return _json_error(
                message_id,
                NOT_INITIALIZED,
                "server is not initialized",
                {"state": session.state},
            )
        if set(params) != {"name", "arguments"}:
            return _json_error(
                message_id, INVALID_PARAMS, "tools/call params must be name/arguments"
            )
        if diagnostic and not (submit_denial or w_mode or e1_mode) and params["name"] == "submit_request":
            return _json_error(
                message_id, INVALID_PARAMS, "submissions disabled", {"code": "submit_disabled"}
            )
        try:
            result = _dispatch_tool(
                session, root, params["name"], params["arguments"], channel
            )
        except ToolRejected as exc:
            return _json_error(
                message_id, INVALID_PARAMS, exc.message, {"code": exc.code}
            )
        return {
            "jsonrpc": JSONRPC_VERSION,
            "id": message_id,
            "result": result,
        }
    if method == "notifications/initialized":
        return _json_error(
            message_id, INVALID_REQUEST, "initialized must be a notification"
        )
    return _json_error(message_id, METHOD_NOT_FOUND, f"unknown method: {method}")


def _handle_notification(session: _Session, message: dict[str, Any]) -> bool:
    if message["method"] != "notifications/initialized":
        return session.config.read_only_diagnostic and message["method"].startswith("notifications/")
    if session.state != "await_initialized":
        return False
    session.state = "ready"
    return True


def serve(
    stdin: Any,
    stdout: Any,
    pin: object,
    submit_channel: Callable[[dict[str, Any]], Any] | None = None,
    *,
    config: McpConfig | None = None,
) -> int:
    """Serve newline-delimited JSON-RPC 2.0 MCP messages over injected streams."""

    active = config or McpConfig()
    if not isinstance(active, McpConfig):
        raise McpConfigError("config must be McpConfig")
    active.validate()
    if active.missing_input_diagnostic and submit_channel is not None:
        raise McpConfigError("E1 missing input forbids a submit channel")
    root = _coerce_pin_root(pin)
    try:
        root_fd = _open_root(root)
    except ToolRejected:
        return EXIT_PROTOCOL_ERROR
    session = _Session(root_fd, active)
    try:
        while True:
            try:
                raw = _read_frame(stdin, active.max_frame_bytes)
            except FrameError as exc:
                try:
                    _write_message(
                        stdout,
                        _json_error(None, PARSE_ERROR, exc.message, {"code": exc.code}),
                        active.max_frame_bytes,
                    )
                except (FrameError, OSError):
                    pass
                return EXIT_PROTOCOL_ERROR
            if raw is None:
                return EXIT_OK
            try:
                message = _parse_envelope(raw)
            except FrameError as exc:
                code = PARSE_ERROR if exc.code in ("invalid_json", "invalid_utf8") else INVALID_REQUEST
                try:
                    _write_message(
                        stdout,
                        _json_error(None, code, exc.message, {"code": exc.code}),
                        active.max_frame_bytes,
                    )
                except (FrameError, OSError):
                    pass
                return EXIT_PROTOCOL_ERROR
            try:
                if "id" not in message:
                    if not _handle_notification(session, message):
                        return EXIT_PROTOCOL_ERROR
                    continue
                response = _handle_request(session, root, message, submit_channel)
                _write_message(stdout, response, active.max_frame_bytes)
            except FrameError:
                return EXIT_PROTOCOL_ERROR
            except OSError:
                return EXIT_PROTOCOL_ERROR
    finally:
        os.close(root_fd)


if __name__ == "__main__":
    import sys

    raise SystemExit(serve(sys.stdin.buffer, sys.stdout.buffer, sys.argv[1]))
