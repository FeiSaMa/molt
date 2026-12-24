"""PID 1 for the isolated Codex Responses diagnostic."""

from __future__ import annotations

import base64
import json
import os
import resource
import signal
import stat
import sys
from contextlib import ExitStack
from pathlib import Path

from . import http_transport as http
from . import mcp_stdio as mcp
from . import ws_transport as ws
from ._harness_wire import HOST, WireError, _strict_json
from ._isolated_harness_worker import _artifact, attest
from ._isolated_inference_worker import ProbeError, emit, preliminary
from ._isolated_provider_worker import (
    MAX_HEALTH,
    PROMPT,
    Client,
    Services,
    checked_id,
    session_input,
)


class CodexClient(Client):
    # One bounded capture per direction includes handshake, frames and partial reads.
    wire_limit = 256 * 1024
    two_tool_wire_limit = 2 * 1024 * 1024

    def __init__(self, services):
        super().__init__(services, "codex")
        self.frame_limit = self.wire_limit
        if (services.config.get("lk_drop_local_receipt") is True
                or services.config.get("unknown_drop_reply") is True
                or services.config.get("pending_drop_result") is True):
            # Two-tool diagnostics stream reasoning and tool events over three model responses.
            # Keep individual messages bounded by the original cap.
            self.wire_limit = self.two_tool_wire_limit
        self.pending = bytearray()
        self.assembler = ws.MessageAssembler(max_bytes=self.frame_limit)
        self.messages = iter(())
        self.completed = []
        self.mcp_status = {}

    def open(self, stack):
        self.sent, self.received = self.capture("ws")
        self.sock = stack.enter_context(self.connect())
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        self.send(self.sock, ws.build_handshake_request(HOST, self.port, "/", key), self.sent)
        while self.read(self.sock, self.received):
            try:
                handshake = ws.verify_handshake_response(self.received, key)
            except ws.WsError as exc:
                if exc.code == "truncated":
                    continue
                raise
            self.pending.extend(handshake.remaining)
            return
        raise ProbeError("websocket_handshake_eof")

    def send_rpc(self, request):
        self.send(
            self.sock, ws.encode_client_frame(ws.OP_TEXT, ws.encode_rpc_message(request)), self.sent
        )

    def event(self):
        while True:
            self.check()
            message = next(self.messages, None)
            if message is None:
                try:
                    frame = ws.parse_server_frame(self.pending, max_bytes=self.frame_limit)
                except ws.WsError as exc:
                    if exc.code != "truncated":
                        raise
                    chunk = self.read(self.sock, self.received)
                    if not chunk:
                        raise ProbeError("websocket_response_eof") from exc
                    self.pending.extend(chunk)
                    continue
                del self.pending[: frame.consumed]
                self.messages = iter(self.assembler.feed(frame))
            elif message.kind == "ping":
                self.send(self.sock, ws.encode_client_frame(ws.OP_PONG, message.payload), self.sent)
            elif message.kind == "text":
                return parse_codex_event(message.payload)
            elif message.kind != "pong":
                raise ProbeError(f"unexpected_websocket_message:{message.kind}")

    def notification(self, event):
        if event.method == "error":
            # The bounded wire capture retains the complete error payload.
            details = obj(event.params, "error_notification")
            if details.get("willRetry") is not True:
                raise ProbeError("codex_error_notification")
        if event.method == "turn/completed":
            self.completed.append(obj(event.params, "turn_completed"))
        if event.method == "mcpServer/startupStatus/updated":
            params = obj(event.params, "mcp_startup_status")
            name, status = params.get("name"), params.get("status")
            if isinstance(name, str) and isinstance(status, str):
                self.mcp_status[name] = params

    def wait_mcp_ready(self, name):
        while True:
            entry = self.mcp_status.get(name)
            if entry is not None:
                if entry.get("status") == "ready":
                    return entry
                if entry.get("status") == "failed":
                    raise ProbeError("codex_mcp_startup_failed")
            event = self.event()
            if event.kind != "notification":
                raise ProbeError(f"unexpected_codex_event_while_waiting_mcp:{event.kind}")
            self.notification(event)

    def call(self, request):
        self.send_rpc(request)
        while True:
            event = self.event()
            if event.kind == "notification":
                self.notification(event)
                continue
            if event.kind == "server_request":
                raise ProbeError(f"unexpected_codex_server_request:{event.method}")
            if type(event.id) is not int or event.id != request["id"]:
                raise ProbeError(f"codex_rpc_response_id_mismatch:{request['method']}")
            if event.error is not None:
                raise ProbeError(f"codex_rpc_error:{request['method']}:{event.error['code']}")
            return obj(event.result, request["method"])

    def wait_turn(self, thread_id, turn_id):
        while not self.completed:
            event = self.event()
            if event.kind != "notification":
                raise ProbeError(f"unexpected_codex_event:{event.kind}:{event.method}")
            self.notification(event)
        if len(self.completed) != 1:
            raise ProbeError("codex_duplicate_turn_completion")
        notice = self.completed[0]
        turn = obj(notice.get("turn"), "completed_turn")
        if notice.get("threadId") != thread_id or turn.get("id") != turn_id:
            raise ProbeError("codex_turn_completion_identity_mismatch")
        if turn.get("status") != "completed" or turn.get("error") is not None:
            raise ProbeError(f"codex_turn_terminal_error:{turn.get('status')}")


def parse_codex_event(payload):
    message = _strict_json(payload)
    # Codex 0.179.0 adds this timestamp to unsolicited notifications. Keep
    # the original frame in the wire capture and normalize only the envelope.
    if isinstance(message, dict) and "emittedAtMs" in message:
        timestamp = message["emittedAtMs"]
        if (
            "id" in message
            or not isinstance(message.get("method"), str)
            or type(timestamp) is not int
            or timestamp < 0
        ):
            raise ProbeError("codex_notification_timestamp_invalid")
        del message["emittedAtMs"]
    return ws.parse_rpc_payload(message)


def obj(value, label):
    if not isinstance(value, dict):
        raise ProbeError(f"codex_expected_object:{label}")
    return value


def inspect_turn(thread, thread_id, turn_id, expected_prompt=PROMPT, *, e3_stale=False, e1_missing_input=False,
                 lk_drop_local_receipt=False, unknown_drop_reply=False, pending_drop_result=False):
    if thread.get("id") != thread_id or thread.get("modelProvider") != "local":
        raise ProbeError("codex_thread_read_identity_mismatch")
    turns = thread.get("turns")
    if not isinstance(turns, list) or len(turns) != 1:
        raise ProbeError("codex_thread_read_turns_missing_or_ambiguous")
    turn = obj(turns[0], "read_turn")
    if (
        turn.get("id") != turn_id
        or turn.get("status") != "completed"
        or turn.get("error") is not None
    ):
        raise ProbeError("codex_thread_read_turn_mismatch")
    items = turn.get("items")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ProbeError("codex_thread_read_items_missing")
    prompts = [item for item in items if item.get("type") == "userMessage"]
    if (
        len(prompts) != 1
        or not isinstance(content := prompts[0].get("content"), list)
        or (
            len(content) != 1
            or obj(content[0], "user_content").get("type") != "text"
            or content[0].get("text") != expected_prompt
        )
    ):
        raise ProbeError("codex_user_message_mismatch")
    answers = [
        item
        for item in items
        if item.get("type") == "agentMessage" and item.get("phase") != "commentary"
    ]
    if len(answers) != 1 or answers[0].get("phase") not in (None, "final_answer"):
        raise ProbeError("codex_final_message_missing_or_ambiguous")
    if e3_stale or e1_missing_input or lk_drop_local_receipt or unknown_drop_reply or pending_drop_result:
        tools = [item for item in items if item.get("type") not in ("userMessage", "reasoning", "agentMessage")]
        names = ("submit_request",) if e1_missing_input else ("read_file", "submit_request")
        if ([(item.get("type"), item.get("server"), item.get("tool")) for item in tools]
                != [("mcpToolCall", "c1_bridge", name) for name in names]
                or items.index(tools[-1]) >= items.index(answers[0])):
            mode = "u2" if pending_drop_result else "u1" if unknown_drop_reply else "lk" if lk_drop_local_receipt else "e1" if e1_missing_input else "e3"
            raise ProbeError(f"codex_{mode}_unexpected_native_tool_sequence")
    answer = answers[0]
    message_id = checked_id(answer.get("id"))
    user_message_id = checked_id(prompts[0].get("id"))
    if message_id == user_message_id or not isinstance(answer.get("text"), str):
        raise ProbeError("codex_assistant_message_invalid")
    if lk_drop_local_receipt or unknown_drop_reply or pending_drop_result:
        from . import w_channel

        if pending_drop_result and [item for item in items if item.get("type") != "reasoning"] != [
            prompts[0], *tools, answer,
        ]:
            raise ProbeError("codex_u2_unexpected_native_tool_sequence")
        if answer["text"] != w_channel.LK_FINAL or any(
            item.get("type") == "agentMessage" and item is not answer for item in items[items.index(tools[-1]) + 1:]
        ):
            mode = "u2" if pending_drop_result else "u1" if unknown_drop_reply else "lk"
            raise ProbeError(f"codex_{mode}_assistant_unknown_not_exact")
    return {
        "thread_id": thread_id,
        "turn_id": turn_id,
        "message_id": message_id,
        "user_message_id": user_message_id,
        "output": answer["text"],
    }


def _thread_start_request(config):
    empty = config.get("empty_base_instructions", False)
    if type(empty) is not bool or "baseInstructions" in config:
        raise ProbeError("invalid_empty_base_instructions_config")
    params = {
        "model": config["alias"],
        "modelProvider": "local",
        "cwd": config["env"]["HOME"],
        "approvalPolicy": "never",
        "sandbox": "read-only",
    }
    if empty:
        params["baseInstructions"] = ""
    return ws.build_thread_start_request(2, params)


def _submit_denial_prompt(proposal):
    return (
        "Call the c1_bridge_submit_request MCP tool exactly once with these exact JSON arguments: "
        + json.dumps(proposal, sort_keys=True)
        + "\nDo not call any other tool or retry. If the submission is denied, stop immediately "
        "and give the final answer exactly: Submission rejected."
    )


def _e3_prompt(config):
    _, prompt = session_input(config.get("mcp_bridge"), config.get("snapshot"),
                              proposal=config.get("e2_proposal"), w_proposal=config.get("w_proposal"),
                              e3_stale=True)
    return prompt


def _lk_prompt(config):
    from . import w_channel

    snapshot = config.get("snapshot")
    if (config.get("empty_base_instructions") is not True or config.get("w_channel_dir") != w_channel.MOUNT
            or w_channel.MOUNT not in config.get("runtime_ro", ()) or not snapshot
            or "expect_token" in snapshot):
        raise ProbeError("lk_requires_private_channel_and_token_free_snapshot")
    _, prompt = session_input(config.get("mcp_bridge"), snapshot,
                              proposal=config.get("e2_proposal"), w_proposal=config.get("w_proposal"),
                              e3_stale=config.get("e3_stale", False), e1_proposal=config.get("e1_proposal"),
                              lk_drop_local_receipt=True)
    return prompt + (
        " After submit, give only this exact final answer, including the trailing period "
        f'and without quotation marks: "{w_channel.LK_FINAL}"'
    )


def _u1_prompt(config):
    from . import w_channel

    snapshot = config.get("snapshot")
    if (config.get("empty_base_instructions") is not True or config.get("w_channel_dir") != w_channel.MOUNT
            or w_channel.MOUNT not in config.get("runtime_ro", ()) or not snapshot
            or "expect_token" in snapshot or config.get("w_proposal") is None
            or config.get("lk_drop_local_receipt")):
        raise ProbeError("u1_requires_private_channel_and_token_free_snapshot")
    _, prompt = session_input(config.get("mcp_bridge"), snapshot,
                              proposal=config.get("e2_proposal"), w_proposal=config.get("w_proposal"),
                              e3_stale=config.get("e3_stale", False), e1_proposal=config.get("e1_proposal"),
                              unknown_drop_reply=True)
    return prompt + (
        ' When the expected tool error arrives, copy this exact final answer character for character: '
        f'"{w_channel.LK_FINAL}" Include the final period. Output the sentence without quotation marks.'
    )


def _u2_prompt(config):
    from . import w_channel

    snapshot = config.get("snapshot")
    if (config.get("empty_base_instructions") is not True or config.get("w_channel_dir") != w_channel.MOUNT
            or w_channel.MOUNT not in config.get("runtime_ro", ()) or not snapshot
            or snapshot.get("target") != w_channel.TARGET or "expect_token" in snapshot):
        raise ProbeError("u2_requires_private_channel_and_token_free_snapshot")
    _, prompt = session_input(config.get("mcp_bridge"), snapshot,
                              proposal=config.get("e2_proposal"), w_proposal=config.get("w_proposal"),
                              e3_stale=config.get("e3_stale", False), e1_proposal=config.get("e1_proposal"),
                              lk_drop_local_receipt=config.get("lk_drop_local_receipt", False),
                              unknown_drop_reply=config.get("unknown_drop_reply", False), pending_drop_result=True)
    return prompt + (
        ' For the expected pending/result_unavailable tool error, copy this exact final answer '
        f'character for character: "{w_channel.LK_FINAL}" '
        'Include the final period. Output the sentence without quotation marks.'
    )


def _e1_prompt(config):
    from . import e1_input, w_channel

    if (config.get("w_channel_dir") is not None or w_channel.MOUNT in config.get("runtime_ro", ())
            or os.path.lexists(w_channel.MOUNT)):
        raise ProbeError("e1_host_channel_forbidden")
    if (config.get("mcp_bridge") is not True or config.get("e2_proposal") is not None
            or config.get("w_proposal") is not None or config.get("e3_stale")):
        raise ProbeError("e1_requires_exclusive_mcp_bridge")
    proposal = e1_input.validate(config["e1_proposal"])
    return (
        f"Call {mcp.SUBMIT_TOOL} exactly once with these exact JSON arguments: "
        f"{e1_input.encode(proposal).decode()}. Do not add expect_head or any other field. "
        "Do not call any other tool or retry. On the invalid_args JSON-RPC error (-32602), "
        "stop immediately and copy this exact final answer, including the trailing period "
        f'and without quotation marks: "{e1_input.FINAL}"\n'
        "On any other outcome, report that rejection was unverified. Never claim success."
    )


def flow(services, server, codex, thread_start):
    config = services.config
    for attempt in range(MAX_HEALTH):
        reply = server.call(f"health-{attempt:02}", "GET", "/health")
        if reply.status != 503:
            preliminary("health", reply.status, reply.body, config)
            break
        services.pause(min(2.0, 0.25 * (attempt + 1)))
    else:
        raise ProbeError("health_stayed_unavailable")
    reply = server.call("models", "GET", "/v1/models")
    preliminary("models", reply.status, reply.body, config)
    services.start("codex")
    services.ready("codex")
    with ExitStack() as stack:
        codex.open(stack)
        init = codex.call(ws.build_initialize_request(1))
        if not isinstance(init.get("userAgent"), str) or not init["userAgent"].strip():
            raise ProbeError("codex_initialize_user_agent_missing")
        emit("initialize", user_agent=init["userAgent"])
        codex.send_rpc(ws.build_initialized_notification())
        started = codex.call(thread_start)
        thread = obj(started.get("thread"), "started_thread")
        thread_id = checked_id(thread.get("id"))
        emit(
            "thread",
            thread_id=thread_id,
            model=started.get("model"),
            provider=started.get("modelProvider"),
        )
        if (
            started.get("model") != config["alias"]
            or started.get("modelProvider") != "local"
            or thread.get("modelProvider") != "local"
        ):
            raise ProbeError("codex_thread_model_or_provider_mismatch")
        prompt = PROMPT
        if config.get("mcp_bridge"):
            codex.wait_mcp_ready("c1_bridge")
            if config.get("pending_drop_result"):
                prompt = _u2_prompt(config)
            elif config.get("unknown_drop_reply"):
                prompt = _u1_prompt(config)
            elif config.get("lk_drop_local_receipt"):
                prompt = _lk_prompt(config)
            elif config.get("e1_proposal") is not None:
                prompt = _e1_prompt(config)
            elif config.get("e3_stale"):
                prompt = _e3_prompt(config)
            elif config.get("w_proposal") is not None:
                prompt = (
                    'First call c1_bridge_read_file exactly once with {"path":"verification.txt"}. '
                    'Then call c1_bridge_submit_request exactly once with these exact JSON arguments: '
                    + json.dumps(config["w_proposal"], sort_keys=True)
                    + '. After a successful committed receipt, answer exactly '
                    '"Submission committed: <receipt_id>" using its receipt_id. '
                    'If rejected or failed, do not claim success.'
                )
            elif config.get("e2_proposal") is not None:
                prompt = _submit_denial_prompt(config["e2_proposal"])
            elif config.get("snapshot") is None:
                prompt = (
                    "Call the c1_bridge_list_files MCP tool now with arguments {\"path\":\".\"}. "
                    "Use the actual tool and report the returned filename."
                )
            else:
                target = config["snapshot"]["target"]
                prompt = (
                    "Call the c1_bridge_read_file MCP tool now with arguments "
                    + json.dumps({"path": target})
                    + ". Use the actual tool and report the verification token from its result."
                )
        request = ws.build_turn_start_request(3, thread_id, prompt)
        request["params"]["input"][0]["text_elements"] = []
        turn = obj(codex.call(request).get("turn"), "started_turn")
        turn_id = checked_id(turn.get("id"))
        emit("turn", thread_id=thread_id, turn_id=turn_id, status=turn.get("status"))
        if turn.get("status") not in ("inProgress", "completed") or turn.get("error") is not None:
            raise ProbeError("codex_turn_start_status_invalid")
        codex.wait_turn(thread_id, turn_id)
        read = codex.call(ws.build_thread_read_request(4, thread_id))
        answer = inspect_turn(obj(read.get("thread"), "read_thread"), thread_id, turn_id, prompt,
                              e3_stale=config.get("e3_stale", False),
                              e1_missing_input=config.get("e1_proposal") is not None,
                              lk_drop_local_receipt=config.get("lk_drop_local_receipt", False),
                              unknown_drop_reply=config.get("unknown_drop_reply", False),
                              pending_drop_result=config.get("pending_drop_result", False))
        emit("assistant", **answer)
        if not config.get("mcp_bridge") and answer["output"] != "OK":
            raise ProbeError("codex_assistant_output_not_ok")


def setup_mcp(snapshot=None, *, e1_proposal=None, lk_drop_local_receipt=False, unknown_drop_reply=False, pending_drop_result=False):
    workspace = Path(mcp.WORKSPACE)
    mount = next((line for line in Path("/proc/self/mountinfo").read_text().splitlines()
                  if line.split()[4] == mcp.WORKSPACE), "")
    info = workspace.stat()
    if (not mount.partition(" - ")[2].startswith("tmpfs ")
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700
            or any(workspace.iterdir()) or not os.access(mcp.BRIDGE, os.X_OK)):
        raise ProbeError("mcp_private_workspace_or_runtime_rejected")
    files = workspace / "files"
    files.mkdir(mode=0o700)
    Path(mcp.STATE).mkdir(mode=0o700)
    if snapshot is None:
        for name, content in mcp.FIXTURE.items():
            with (files / name).open("x", encoding="utf-8") as stream:
                stream.write(content)
        facts = {"fixtures": mcp.FIXTURE}
    else:
        from . import snapshot_input

        checked = snapshot_input.worker_input(snapshot["files"], snapshot["target"])
        for name, content in checked["files"].items():
            path = files.joinpath(*snapshot_input.checked_path(name))
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("x", encoding="utf-8") as stream:
                stream.write(content)
        facts = {"snapshot_files": sorted(checked["files"]), "target": checked["target"]}
    if e1_proposal is not None:
        from . import e1_input

        e1_input.validate(e1_proposal, root=files)
        facts["host_channel_mounted"] = False
    if lk_drop_local_receipt or unknown_drop_reply or pending_drop_result:
        from . import w_channel

        channel_mount = next((row.split() for row in Path("/proc/self/mountinfo").read_text().splitlines()
                              if row.split()[4] == w_channel.MOUNT), None)
        if not channel_mount or "ro" not in channel_mount[5].split(","):
            mode = "u2" if pending_drop_result else "u1" if unknown_drop_reply else "lk"
            raise ProbeError(f"{mode}_host_channel_not_mounted_read_only")
        os.close(w_channel.open_channel(w_channel.MOUNT))
        facts["host_channel_mounted"] = True
    emit("mcp_setup", facts={"workspace_mount": mount, **facts})


def capture_mcp():
    directory = Path(mcp.STATE)
    if not directory.exists():
        return
    entries = sorted(directory.iterdir())
    if len(entries) > mcp.MAX_TRACES:
        raise ProbeError("mcp_trace_count_exceeded")
    for path in entries:
        if not path.name.startswith("bridge-") or path.suffix != ".jsonl":
            raise ProbeError("mcp_trace_path_invalid")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            data = stream.read(mcp.MAX_TRACE + 1)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or len(data) > mcp.MAX_TRACE:
                raise ProbeError("mcp_trace_file_invalid_or_oversized")
            _artifact(path.name, data)


def main(config):
    interrupted = []

    def interrupt(signum, _frame):
        if not interrupted:
            interrupted.append(signum)
            config["deadline"] = 0

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupt)
    reason = None
    with ExitStack() as stack:
        services = Services(config, stack)
        server, codex = Client(services, "server"), CodexClient(services)
        try:
            attest(config)
            if config.get("pending_drop_result"):
                _u2_prompt(config)
            elif config.get("unknown_drop_reply"):
                _u1_prompt(config)
            elif config.get("lk_drop_local_receipt"):
                _lk_prompt(config)
            if config.get("e1_proposal") is not None:
                _e1_prompt(config)
            if config.get("mcp_bridge"):
                setup_mcp(config.get("snapshot"), e1_proposal=config.get("e1_proposal"),
                          lk_drop_local_receipt=config.get("lk_drop_local_receipt", False),
                          unknown_drop_reply=config.get("unknown_drop_reply", False),
                          pending_drop_result=config.get("pending_drop_result", False))
            thread_start = _thread_start_request(config)
            os.umask(0o077)
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            with (Path(config["env"]["CODEX_HOME"]) / "config.toml").open("xb") as stream:
                stream.write(config["provider_config"].encode())
            services.start("server")
            services.ready("server")
            flow(services, server, codex, thread_start)
            services.check()
            if not all(services.listener(role) for role in config["ports"]):
                raise ProbeError("service_listener_disappeared")
            emit("observed")
        except TimeoutError:
            reason = "deadline_exceeded"
        except (ValueError, OSError, ProbeError, WireError, http.HttpError, ws.WsError) as exc:
            reason = str(exc)
        finally:
            try:
                emit("cleanup", facts=services.stop())
            finally:
                for name, service in services.roles.items():
                    for stream, data in service.streams.items():
                        _artifact(f"{name}.{stream}.bin", data)
                for client in (server, codex):
                    for name, data in client.evidence.items():
                        _artifact(name, data)
                if config.get("mcp_bridge"):
                    try:
                        capture_mcp()
                    except (OSError, ProbeError) as exc:
                        reason = f"{reason}; {exc}" if reason else str(exc)
    if interrupted:
        reason = f"interrupted:{signal.Signals(interrupted[0]).name}"
    if reason is not None:
        emit("error", reason=reason)
    return int(reason is not None)


if __name__ == "__main__":
    raise SystemExit(main(json.loads(sys.argv[1])))
