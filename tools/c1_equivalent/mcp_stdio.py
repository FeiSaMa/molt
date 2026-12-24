#!/usr/bin/python3 -IBS
"""Read-only MCP bridge with an optional isolated submit-denial diagnostic."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from functools import partial
from pathlib import Path

# The launcher mounts the allowlisted module archive read-only.
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, "/worker.zip")

from tools.c1_equivalent import mcp_server, provider_config

BRIDGE = "/c1-tools/mcp_stdio"
WORKSPACE = "/workspace"
STATE = "/workspace/mcp-state"
AUTH_ENV = "MOLT_C1_MCP_DIAGNOSTIC"
MAX_FRAME = 16 * 1024
MAX_TRACE = 128 * 1024
MAX_TRACES = 4
FIXTURE = {"molt-c1-marker.txt": "synthetic C-1 MCP marker\n"}
TOOL = "c1_bridge_list_files"
TOOLS = ("list_files", "read_file")
SUBMIT_TOOL = "c1_bridge_submit_request"
SERVER_NAME = mcp_server.SERVER_INFO["name"]


def _private_dir(path: Path) -> int:
    fd = mcp_server._open_root(path)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError("mcp_private_state_directory_required")
    return fd


class Trace:
    def __init__(self, stream):
        self.stream = stream
        self.size = 0

    def record(self, row):
        line = (json.dumps(row, separators=(",", ":")) + "\n").encode("ascii")
        if self.size + len(line) > MAX_TRACE:
            raise OSError("mcp_trace_limit_exceeded")
        self.stream.write(line)
        self.stream.flush()
        self.size += len(line)

    def frame(self, direction, data):
        self.record({"direction": direction, "base64": base64.b64encode(data).decode("ascii")})


class Input:
    def __init__(self, stream, trace):
        self.stream = stream
        self.trace = trace

    def readline(self, size):
        frame = self.stream.readline(size)
        if frame:
            self.trace.frame("request", frame)
        return frame


class Output:
    def __init__(self, stream, trace):
        self.stream = stream
        self.trace = trace

    def write(self, frame):
        self.stream.write(frame)
        self.stream.flush()
        self.trace.frame("response", frame)


def serve_stdio(stdin, stdout, workspace: Path, state: Path, *, submit_denial=False,
                w_submit=False, e3_stale=False, e1_missing_input=False, lk_drop_local_receipt=False,
                unknown_drop_reply=False, pending_drop_result=False) -> int:
    modes = (submit_denial, w_submit, e3_stale, e1_missing_input, lk_drop_local_receipt,
             unknown_drop_reply, pending_drop_result)
    host_channel = any((w_submit, e3_stale, lk_drop_local_receipt, unknown_drop_reply, pending_drop_result))
    if any(type(mode) is not bool for mode in modes) or sum(modes) > 1:
        raise ValueError("mcp_diagnostic_modes_are_exclusive")
    submit_channel = None
    if host_channel:
        from tools.c1_equivalent import w_channel

        os.close(w_channel.open_channel(w_channel.MOUNT))
        if not os.statvfs(w_channel.MOUNT).f_flag & os.ST_RDONLY:
            raise ValueError("w_channel_mount_must_be_readonly")
        submit_channel = partial(w_channel.exchange, w_channel.MOUNT, e3_stale=e3_stale)
        if unknown_drop_reply:
            submit_channel = partial(submit_channel, unknown_drop_reply=True)
        if pending_drop_result:
            submit_channel = partial(submit_channel, pending_drop_result=True)
    dir_fd = _private_dir(state)
    try:
        pid = os.getpid()
        fd = os.open(
            f"bridge-{pid}.jsonl",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
            0o600,
            dir_fd=dir_fd,
        )
    finally:
        os.close(dir_fd)
    with os.fdopen(fd, "wb") as stream:
        trace = Trace(stream)
        trace.record({"pid": pid, "ppid": os.getppid()})
        return mcp_server.serve(
            Input(stdin, trace),
            Output(stdout, trace),
            workspace / "files",
            submit_channel,
            config=mcp_server.McpConfig(
                read_only_diagnostic=True,
                submit_denial_diagnostic=submit_denial,
                missing_input_diagnostic=e1_missing_input,
                w_diagnostic=host_channel,
                max_frame_bytes=MAX_FRAME - 1,
                max_read_bytes=1024,
                max_total_read_bytes=4096,
                max_list_files=128,
            ),
        )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--stdio", action="store_true")
    parser.add_argument("--workspace", default=WORKSPACE)
    parser.add_argument("--state-dir")
    parser.add_argument("--socket")
    parser.add_argument(provider_config.E2_OPTION, action="store_true")
    parser.add_argument(provider_config.W_OPTION, action="store_true")
    parser.add_argument(provider_config.E3_OPTION, action="store_true")
    parser.add_argument(provider_config.E1_INPUT_OPTION, action="store_true")
    parser.add_argument(provider_config.LK_OPTION, action="store_true")
    parser.add_argument(provider_config.U1_OPTION, action="store_true")
    parser.add_argument(provider_config.U2_OPTION, action="store_true")
    args = parser.parse_args(argv)
    try:
        if not args.stdio or os.environ.get(AUTH_ENV) != "1":
            raise ValueError("mcp_diagnostic_authorization_required")
        if (os.environ.get(provider_config.LK_AUTH_ENV) != ("1" if args.lk_drop_local_receipt else None)
                or args.lk_drop_local_receipt and (args.w_submit or args.e3_stale or args.e1_missing_input
                                                   or args.e2_submit_denial)):
            raise ValueError("mcp_lk_authorization_mismatch")
        if (os.environ.get(provider_config.U1_AUTH_ENV) != ("1" if args.unknown_drop_reply else None)
                or args.unknown_drop_reply and (args.e2_submit_denial or args.w_submit or args.e3_stale
                                                 or args.e1_missing_input or args.lk_drop_local_receipt)):
            raise ValueError("mcp_u1_diagnostic_mode_mismatch")
        if (os.environ.get(provider_config.U2_AUTH_ENV) != ("1" if args.pending_drop_result else None)
                or args.pending_drop_result and any((args.e2_submit_denial, args.w_submit, args.e3_stale,
                                                     args.e1_missing_input, args.lk_drop_local_receipt,
                                                     args.unknown_drop_reply))):
            raise ValueError("mcp_u2_diagnostic_mode_mismatch")
        if args.socket is not None:
            raise ValueError("mcp_socket_and_writes_disabled")
        if (os.environ.get(provider_config.E1_INPUT_AUTH_ENV) != ("1" if args.e1_missing_input else None)
                or args.e1_missing_input and (args.e2_submit_denial or args.w_submit or args.e3_stale)):
            raise ValueError("mcp_e1_input_authorization_mismatch")
        if os.environ.get(provider_config.E2_AUTH_ENV) != ("1" if args.e2_submit_denial else None):
            raise ValueError("mcp_submit_denial_authorization_mismatch")
        if (args.w_submit and args.e2_submit_denial or
                os.environ.get(provider_config.W_AUTH_ENV) != ("1" if args.w_submit else None)):
            raise ValueError("mcp_w_authorization_mismatch")
        if (args.e3_stale and (args.w_submit or args.e2_submit_denial) or
                os.environ.get(provider_config.E3_AUTH_ENV) != ("1" if args.e3_stale else None)):
            raise ValueError("mcp_e3_authorization_mismatch")
        workspace = provider_config._role_path(args.workspace, WORKSPACE, allow_root=True)
        state = provider_config._role_path(args.state_dir or f"{workspace}/mcp-state", workspace)
        if state != f"{workspace}/mcp-state":
            raise ValueError("mcp_private_state_directory_required")
        if args.e1_missing_input:
            if workspace != WORKSPACE or state != STATE or args.state_dir != STATE:
                raise ValueError("mcp_e1_input_requires_private_workspace")
            return serve_stdio(sys.stdin.buffer, sys.stdout.buffer, Path(workspace), Path(state),
                               e1_missing_input=True)
        if args.pending_drop_result:
            if workspace != WORKSPACE or args.state_dir != STATE:
                raise ValueError("mcp_u2_requires_private_workspace")
            return serve_stdio(sys.stdin.buffer, sys.stdout.buffer, Path(workspace), Path(state),
                               pending_drop_result=True)
        if args.unknown_drop_reply:
            if workspace != WORKSPACE or state != STATE or args.state_dir != STATE:
                raise ValueError("mcp_u1_requires_private_workspace")
            return serve_stdio(sys.stdin.buffer, sys.stdout.buffer, Path(workspace), Path(state),
                               unknown_drop_reply=True)
        if args.lk_drop_local_receipt:
            if workspace != WORKSPACE or state != STATE or args.state_dir != STATE:
                raise ValueError("mcp_lk_requires_private_workspace")
            return serve_stdio(sys.stdin.buffer, sys.stdout.buffer, Path(workspace), Path(state),
                               lk_drop_local_receipt=True)
        if args.e3_stale:
            if workspace != WORKSPACE or state != STATE or args.state_dir != STATE:
                raise ValueError("mcp_e3_requires_private_workspace")
            return serve_stdio(sys.stdin.buffer, sys.stdout.buffer, Path(workspace), Path(state), e3_stale=True)
        if args.w_submit:
            if workspace != WORKSPACE or state != STATE:
                raise ValueError("mcp_w_requires_private_workspace")
            return serve_stdio(sys.stdin.buffer, sys.stdout.buffer, Path(workspace), Path(state), w_submit=True)
        if args.e2_submit_denial:
            if workspace != WORKSPACE or state != STATE:
                raise ValueError("mcp_submit_denial_requires_private_workspace")
            return serve_stdio(sys.stdin.buffer, sys.stdout.buffer, Path(workspace), Path(state),
                               submit_denial=True)
        return serve_stdio(sys.stdin.buffer, sys.stdout.buffer, Path(workspace), Path(state))
    except (ValueError, OSError, mcp_server.ToolRejected) as exc:
        print(str(exc), file=sys.stderr)
        return mcp_server.EXIT_PROTOCOL_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
