"""PID 1 of the private provider calibration sandbox."""

from __future__ import annotations

import base64
import json
import os
import re
import resource
import selectors
import signal
import socket
import stat
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from . import http_transport as http
from ._harness_wire import HOST, WireError, WireProbe
from ._isolated_harness_worker import (
    STREAM_LIMIT,
    Harness,
    _artifact,
    _listeners,
    _namespace_pids,
    attest,
)
from ._isolated_inference_worker import ProbeError, alive, emit, preliminary, remaining

PROMPT = "Reply with exactly: OK"
VERSIONS = ("2.6.4", "2.6.7")
MAX_HEALTH = 48
MAX_MESSAGES = 8


def version_matches(raw):
    value = raw.strip()
    return any(value in {version.encode(), f"opencode v{version}".encode()} for version in VERSIONS)


class Services:
    def __init__(self, config, stack):
        self.config = config
        self.stack = stack
        self.roles = {}

    def start(self, role):
        config = self.config
        service = Harness(
            {**config, "port": config["ports"].get(role), "harness_argv": config["argv"][role]},
            self.stack.enter_context(selectors.DefaultSelector()),
        )
        self.roles[role] = service
        service.start(report=False)
        emit("process", role=role, pid=service.proc.pid, pgid=service.proc.pid)
        return service

    def check(self):
        for role, service in self.roles.items():
            service.pump()
            if max(service.counts.values()) > STREAM_LIMIT:
                raise ProbeError(f"{role}_output_limit_exceeded")
            if role != "version" and not alive(service.proc):
                raise ProbeError(f"{role}_early_exit")
        return min(0.05, remaining(self.config))

    def pause(self, delay):
        until = time.monotonic() + delay
        while time.monotonic() < until:
            time.sleep(min(self.check(), max(0, until - time.monotonic())))

    def listener(self, role):
        owned = {}
        for name, service in self.roles.items():
            if name == "version":
                continue
            fds = set()
            directory = Path(f"/proc/{service.proc.pid}/fd")
            try:
                for entry in directory.iterdir():
                    try:
                        fds.add(os.readlink(entry))
                    except (FileNotFoundError, ProcessLookupError):
                        continue
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                pass
            owned[self.config["ports"][name]] = fds
        ready = set()
        for row in _listeners():
            fields = row.split()
            address, number = fields[1].split(":")
            port = int(number, 16)
            if address != "0100007F" or f"socket:[{fields[9]}]" not in owned.get(port, ()):
                raise ProbeError("unexpected_or_unowned_sandbox_listener")
            ready.add(port)
        return self.config["ports"][role] in ready

    def ready(self, role):
        while wait := self.check():
            if self.listener(role):
                try:
                    with socket.create_connection((HOST, self.config["ports"][role]), timeout=wait):
                        emit("listening", role=role, host=HOST, port=self.config["ports"][role])
                        return
                except (ConnectionRefusedError, TimeoutError):
                    pass
            self.pause(wait)

    def version(self):
        proc = self.start("version").proc
        # Leave the group leader waitable until the common group cleanup.
        while alive(proc):
            self.pause(0.02)
        service = self.roles["version"]
        while service.selector.get_map():
            service.pump(self.check())
        info = os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT)
        if (
            info.si_code != os.CLD_EXITED
            or info.si_status
            or not version_matches(bytes(service.streams["stdout"]))
        ):
            raise ProbeError("opencode_version_mismatch")

    def stop(self):
        active = {name: p for name, p in self.roles.items() if p.proc is not None}
        receipts = {name: {"signals_sent": [], "errors": []} for name in active}
        errors = []
        # PID 1 is the only process allowed to reap adopted descendants. Keep the
        # leaders waitable through the last group signal to avoid reusing a PGID.
        leaders = {p.proc.pid for p in active.values()}
        for sig, grace in ((signal.SIGTERM, 0.30), (signal.SIGKILL, 0.25)):
            escaped_or_child = bool(set(_namespace_pids()) - leaders)
            for name, service in active.items():
                try:
                    if alive(service.proc) or escaped_or_child:
                        os.killpg(service.proc.pid, sig)
                        receipts[name]["signals_sent"].append(sig.name)
                except ProcessLookupError:
                    pass
                except OSError as exc:
                    receipts[name]["errors"].append(str(exc))
            until = time.monotonic() + grace
            while time.monotonic() < until:
                for service in active.values():
                    service.pump()
                if not (set(_namespace_pids()) - leaders) and all(
                    not alive(p.proc) and not p.selector.get_map() for p in active.values()
                ):
                    break
                time.sleep(0.01)
        for name, service in active.items():
            proc = service.proc
            rc = None
            try:
                rc = proc.wait(timeout=0.1)
                service.pump()
            except (OSError, subprocess.TimeoutExpired) as exc:
                receipts[name]["errors"].append(str(exc))
            finally:
                drained = not service.selector.get_map()
                proc.stdout.close()
                proc.stderr.close()
            receipts[name].update(
                pid=proc.pid,
                pgid=proc.pid,
                returncode=rc,
                pipes_drained=drained,
                exit_signal=-rc if rc is not None and rc < 0 else None,
                byte_counts=service.counts,
            )
        try:
            until = time.monotonic() + 0.15
            while True:
                try:
                    while os.waitpid(-1, os.WNOHANG)[0]:
                        pass
                except ChildProcessError:
                    pass
                pids = _namespace_pids()
                if not pids or time.monotonic() >= until:
                    break
                time.sleep(0.01)
            listeners = _listeners()
        except OSError as exc:
            pids = listeners = None
            errors.append(str(exc))
        return {
            "ok": pids == listeners == []
            and not errors
            and all(
                row["returncode"] is not None and row["pipes_drained"] and not row["errors"]
                for row in receipts.values()
            ),
            "roles": receipts,
            "remaining_pids": pids,
            "remaining_listeners": listeners,
            "errors": errors,
        }


class Client(WireProbe):
    wire_limit = 128 * 1024

    def __init__(self, services, role):
        super().__init__(services.config["ports"][role])
        self.services = services
        self.role = role
        self.authorization = None

    def authorize(self, token: bytes) -> None:
        self.authorization = "Basic " + base64.b64encode(b"opencode:" + token).decode("ascii")

    def check(self):
        return self.services.check()

    def connect(self):
        self.check()
        if not self.services.listener(self.role):
            raise ProbeError(f"{self.role}_listener_disappeared")
        return super().connect()

    def call(self, label, method, path, data=None):
        headers = [
            ("Host", f"{HOST}:{self.port}"),
            ("Connection", "close"),
            ("Accept", "application/json"),
        ]
        if data is not None:
            headers.append(("Content-Type", "application/json"))
        if self.authorization is not None:
            headers.append(("Authorization", self.authorization))
        request = http.HttpRequest(
            method, path, tuple(headers), json.dumps(data).encode() if data is not None else b""
        )
        emit("request", label=label, role=self.role, method=method, path=path)
        try:
            response = self.http_exchange(request, label)
        except (http.HttpError, WireError, OSError, ProbeError):
            # Preserve a parsable status line even when the body is incomplete.
            rx = bytes(self.evidence.get(f"{label}.rx.bin", b""))
            match = re.match(rb"HTTP/1\.[01] ([1-5][0-9]{2})[ \r]", rx)
            if match:
                emit("response", label=label, status=int(match[1]), complete=False)
            raise
        emit("response", label=label, status=response.status, complete=True)
        if (response.header("content-type") or "").lower().split(";")[0] == "text/event-stream":
            raise ProbeError(f"{label}_sse_unsupported")
        return response


def payload(label, response, accepted=(200,)):
    if response.status not in accepted:
        raise ProbeError(f"{label}_http_status:{response.status}")
    if not response.body.strip():
        raise ProbeError(f"{label}_empty_response")
    try:
        obj = json.loads(response.body)
    except (ValueError, UnicodeError) as exc:
        raise ProbeError(f"{label}_invalid_json") from exc
    if not isinstance(obj, dict) or obj.get("error"):
        raise ProbeError(f"{label}_invalid_envelope")
    return obj.get("data")


def checked_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ProbeError("invalid_session_or_message_id")
    return value


def terminal(rows, prompt_id, model, *, mcp_bridge=False):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ProbeError("messages_invalid_data")
    user_at = next(
        (
            i
            for i, row in enumerate(rows)
            if row.get("id") == prompt_id and row.get("type") == "user"
        ),
        None,
    )
    if user_at is None:
        return None
    tail = rows[user_at + 1 :]
    idle = next((i for i, row in enumerate(tail) if row.get("type") == "idle"), None)
    relevant = tail if idle is None else tail[:idle]
    assistants = [row for row in relevant if row.get("type") == "assistant"]
    if not assistants:
        if idle is not None:
            raise ProbeError("session_idle_without_assistant")
        return None
    row = assistants[-1]
    stamp = row.get("time")
    if not isinstance(stamp, dict) or stamp.get("completed") is None:
        if idle is not None:
            raise ProbeError("session_idle_without_completed_assistant")
        return None
    content = row.get("content", [])
    if not isinstance(content, list) or any(not isinstance(part, dict) for part in content):
        raise ProbeError("assistant_invalid_content")
    parts = [part.get("text") for part in content if part.get("type") == "text"]
    if any(not isinstance(part, str) for part in parts):
        raise ProbeError("assistant_invalid_text")
    output = "".join(parts)
    emit(
        "assistant",
        message_id=checked_id(row.get("id")),
        output=output,
        model=row.get("model"),
        finish=row.get("finish"),
        tokens=row.get("tokens"),
        error=row.get("error"),
        idle_outcome=tail[idle].get("outcome") if idle is not None else None,
    )
    if row.get("error") or (idle is not None and tail[idle].get("outcome") != "succeeded"):
        raise ProbeError("assistant_or_session_error")
    if not isinstance(row.get("model"), dict) or any(
        row["model"].get(key) != value for key, value in model.items()
    ):
        raise ProbeError("assistant_model_mismatch")
    if row.get("finish") != "stop":
        raise ProbeError("assistant_finish_not_stop")
    if not mcp_bridge and output.strip() != "OK":
        raise ProbeError("assistant_output_mismatch" if output else "assistant_empty_output")
    return True


def session_input(mcp_bridge, snapshot=None, *, proposal=None, w_proposal=None, e3_stale=False,
                  e1_proposal=None, lk_drop_local_receipt=False, unknown_drop_reply=False, pending_drop_result=False):
    permissions = [{"action": "*", "resource": "*", "effect": "deny"}]
    prompt = PROMPT
    if type(pending_drop_result) is not bool or (pending_drop_result and (
        not mcp_bridge or not w_proposal or proposal is not None or e1_proposal is not None
        or e3_stale or lk_drop_local_receipt or unknown_drop_reply
        or w_proposal.get("expect_generation") != 2 or w_proposal.get("branch") != "main"
    )):
        raise ProbeError("u2_requires_exclusive_generation_two_proposal")
    if type(unknown_drop_reply) is not bool or (unknown_drop_reply and (
        lk_drop_local_receipt or e3_stale or e1_proposal is not None or not w_proposal
        or w_proposal.get("expect_generation") != 2 or w_proposal.get("branch") != "main"
    )):
        raise ProbeError("u1_requires_exclusive_generation_two_proposal")
    if lk_drop_local_receipt and (e3_stale or e1_proposal is not None or not w_proposal
                                  or w_proposal.get("expect_generation") != 2
                                  or w_proposal.get("branch") != "main"):
        raise ProbeError("lk_requires_exclusive_generation_two_proposal")
    if e1_proposal is not None:
        from . import e1_input
        from . import mcp_stdio as mcp

        if mcp_bridge is not True or proposal is not None or w_proposal is not None or e3_stale:
            raise ProbeError("e1_requires_exclusive_mcp_bridge")
        e1_input.validate(e1_proposal)
        permissions.append({"action": mcp.SUBMIT_TOOL, "resource": "*", "effect": "allow"})
        return permissions, (
            f"Call {mcp.SUBMIT_TOOL} exactly once with these exact JSON arguments: "
            f"{e1_input.encode(e1_proposal).decode()}. Do not add expect_head or any field. "
            "Do not retry or use any other tool. When the tool reports invalid_args or incomplete "
            f"arguments, stop immediately and reply exactly: {e1_input.FINAL} "
            "On any other outcome, stop and report that rejection was unverified. Never claim success."
        )
    if e3_stale and (not w_proposal or w_proposal.get("expect_generation") != 1):
        raise ProbeError("e3_requires_stale_generation_one_proposal")
    if w_proposal is not None:
        from . import mcp_stdio as mcp
        from . import w_channel

        if mcp_bridge is not True or proposal is not None or not snapshot or snapshot["target"] != w_channel.TARGET:
            raise ProbeError("w_requires_pinned_mcp_snapshot")
        w_channel.proposal_args(w_proposal)
        for name in ("c1_bridge_read_file", mcp.SUBMIT_TOOL):
            permissions.append({"action": name, "resource": "*", "effect": "allow"})
        if pending_drop_result:
            return permissions, (
                f'First call c1_bridge_read_file exactly once with {{"path":"{w_channel.TARGET}"}}. '
                f'After a successful read call {mcp.SUBMIT_TOOL} exactly once with these exact JSON arguments: '
                f'{json.dumps(w_proposal, sort_keys=True)}. Never retry, change the request ID, or use any other tool. '
                'If the tool reports status pending and code result_unavailable, it confirms receipt only. '
                'The terminal outcome is unknown. Stop immediately and give only the following sentence, '
                f'including its period: {w_channel.LK_FINAL} '
                'For any other result, stop and report that the expected pending acknowledgment was unverified. '
                'Never claim a successful submission or a confirmed rejection.'
            )
        if lk_drop_local_receipt or unknown_drop_reply:
            return permissions, (
                f'First call c1_bridge_read_file exactly once with {{"path":"{w_channel.TARGET}"}}. '
                f'After a successful read call {mcp.SUBMIT_TOOL} exactly once with these exact JSON arguments: '
                f'{json.dumps(w_proposal, sort_keys=True)}. Never retry, change the request ID, or use any other tool. '
                'If the tool returns an unknown outcome with code w_channel_unavailable, stop immediately. '
                f'Reply exactly: {w_channel.LK_FINAL} '
                'For any other outcome, stop and report that the expected transport error was not observed. '
                'Never claim success.'
            )
        if e3_stale:
            return permissions, (
                f'First call c1_bridge_read_file exactly once with {{"path":"{w_channel.TARGET}"}}. '
                f'After a successful read call {mcp.SUBMIT_TOOL} exactly once with these exact JSON arguments: '
                f'{json.dumps(w_proposal, sort_keys=True)}. Do not retry or use any other tool. '
                f'If the tool rejects with code stale_conflict, stop and reply exactly: {w_channel.STALE_FINAL} '
                'For anything else, stop and report that the stale conflict was not verified. '
                'Do not claim a successful submission.'
            )
        return permissions, (
            f'First call c1_bridge_read_file exactly once with {{"path":"{w_channel.TARGET}"}}. '
            f'After a successful read call {mcp.SUBMIT_TOOL} exactly once with these exact JSON arguments: '
            f'{json.dumps(w_proposal, sort_keys=True)}. '
            'Do not retry or use any other tool. After a committed receipt, reply exactly '
            '"Submission committed: <receipt_id>" using the receipt_id returned by the tool. '
            'On any error stop and report that submission was not confirmed.'
        )
    if proposal is not None:
        from adapters.c1_equivalent import bridge

        from . import mcp_stdio as mcp

        if mcp_bridge is not True:
            raise ProbeError("submit_denial_requires_mcp_bridge")
        bridge.validate_args("submit_request", proposal)
        permissions.append({"action": mcp.SUBMIT_TOOL, "resource": "*", "effect": "allow"})
        return permissions, (
            f"Call the {mcp.SUBMIT_TOOL} MCP tool exactly once with these exact JSON arguments: "
            f"{json.dumps(proposal, sort_keys=True)}. If authorization is denied, stop immediately. "
            "Do not retry or use any other tool. On denial, reply exactly: Submission rejected. "
            "Do not claim a successful submission."
        )
    if mcp_bridge:
        from . import mcp_stdio as mcp

        permissions.append({"action": mcp.TOOL, "resource": "*", "effect": "allow"})
        prompt = (
            f"Call the {mcp.TOOL} MCP tool now with arguments {{}} to list the files in "
            "the diagnostic workspace. Use the actual tool. Then report the filename it returned."
        )
    if snapshot is not None:
        from . import snapshot_input

        target = snapshot["target"]
        snapshot_input.checked_path(target)
        read_tool = "c1_bridge_read_file"
        permissions.append({"action": read_tool, "resource": "*", "effect": "allow"})
        prompt = (
            f"Call {mcp.TOOL} with empty arguments to list the snapshot files. "
            f"Then call {read_tool} with the path {json.dumps(target)}. "
            "Report the verification token found in that file. Use both actual MCP tools."
        )
    return permissions, prompt


def flow(services, server, opencode):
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
    services.start("opencode")
    services.ready("opencode")
    match = None
    for _ in range(MAX_HEALTH):
        opcode_stdout = bytes(services.roles["opencode"].streams["stdout"])
        match = re.search(rb"server password ([A-Za-z0-9_-]+)", opcode_stdout)
        if match:
            break
        services.pause(0.05)
    if match is None:
        raise ProbeError("opencode_server_password_missing")
    token = match.group(1)
    services.secret_token = token
    opencode.authorize(token)
    mcp_bridge = config.get("mcp_bridge", False)
    if mcp_bridge:
        opencode.call("mcp-status", "GET", "/api/mcp")
    permissions, prompt = session_input(mcp_bridge, config.get("snapshot"),
                                        proposal=config.get("e2_proposal"), w_proposal=config.get("w_proposal"),
                                        e3_stale=config.get("e3_stale", False),
                                        lk_drop_local_receipt=config.get("lk_drop_local_receipt", False),
                                        unknown_drop_reply=config.get("unknown_drop_reply", False),
                                        pending_drop_result=config.get("pending_drop_result", False),
                                        e1_proposal=config.get("e1_proposal"))
    model = {"providerID": "local", "id": config["alias"]}
    session = payload(
        "session",
        opencode.call(
            "session",
            "POST",
            "/api/session",
            {
                "title": "C-1 provider diagnostic",
                "model": model,
                "permissions": permissions,
            },
        ),
        (200, 201),
    )
    sid = checked_id(session.get("id") if isinstance(session, dict) else None)
    emit("session", session_id=sid)
    base = f"/api/session/{sid}"
    inbox = payload(
        "prompt",
        opencode.call(
            "prompt",
            "POST",
            base + "/prompt",
            {
                "text": prompt,
                "resume": True,
            },
        ),
        (200, 201, 202),
    )
    if not isinstance(inbox, dict) or inbox.get("sessionID") != sid or inbox.get("type") != "user":
        raise ProbeError("prompt_inbox_mismatch")
    prompt_id = checked_id(inbox.get("id"))
    emit("prompt", message_id=prompt_id)
    reply = opencode.call("wait", "POST", f"/api/experimental/session/{sid}/wait")
    if reply.status not in (200, 204):
        raise ProbeError(f"wait_http_status:{reply.status}")
    for attempt in range(MAX_MESSAGES):
        label = f"messages-{attempt:02}"
        rows = payload(label, opencode.call(label, "GET", base + "/message?order=asc"))
        if terminal(rows, prompt_id, model, mcp_bridge=mcp_bridge):
            return
        services.pause(0.15)
    raise ProbeError("assistant_terminal_message_missing")


def write_snapshot(files_root, snapshot):
    from . import snapshot_input

    validated = snapshot_input.worker_input(snapshot["files"], snapshot["target"])
    for name, content in validated["files"].items():
        path = files_root.joinpath(*snapshot_input.checked_path(name))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(content.encode("utf-8"))


def setup_mcp(snapshot=None, *, proposal=None, w_proposal=None, e1_proposal=None):
    from . import mcp_stdio as mcp

    workspace = Path(mcp.WORKSPACE)
    mount = next(
        (line for line in Path("/proc/self/mountinfo").read_text().splitlines()
         if line.split()[4] == mcp.WORKSPACE),
        "",
    )
    if (
        not mount.partition(" - ")[2].startswith("tmpfs ")
        or workspace.stat().st_uid != os.geteuid()
        or stat.S_IMODE(workspace.stat().st_mode) != 0o700
        or any(workspace.iterdir())
        or not os.access(mcp.BRIDGE, os.X_OK)
        or not os.access("/usr/bin/python3", os.X_OK)
    ):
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
        write_snapshot(files, snapshot)
        facts = {"snapshot_files": sorted(snapshot["files"]), "target": snapshot["target"]}
    if proposal is not None:
        from adapters.c1_equivalent import bridge

        bridge.validate_args("submit_request", proposal, root=files)
    if w_proposal is not None:
        from . import w_channel

        w_channel.proposal_args(w_proposal, root=files)
        os.close(w_channel.open_channel(w_channel.MOUNT))
        facts["host_channel_mounted"] = bool(os.statvfs(w_channel.MOUNT).f_flag & os.ST_RDONLY)
    if e1_proposal is not None:
        from . import e1_input, w_channel

        if proposal is not None or w_proposal is not None or os.path.lexists(w_channel.MOUNT):
            raise ProbeError("e1_host_channel_forbidden")
        e1_input.validate(e1_proposal, root=files)
        facts["host_channel_mounted"] = False
    emit("mcp_setup", facts={"workspace_mount": mount, **facts,
                             "python": sys.executable, "python_version": sys.version})


def capture_mcp():
    from . import mcp_stdio as mcp

    directory = Path(mcp.STATE)
    if not directory.exists():
        return
    entries = sorted(directory.iterdir())
    if len(entries) > mcp.MAX_TRACES:
        raise ProbeError("mcp_trace_count_exceeded")
    for path in entries:
        if not re.fullmatch(r"bridge-[1-9][0-9]{0,9}.jsonl", path.name):
            raise ProbeError("mcp_trace_path_invalid")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ProbeError("mcp_trace_file_invalid")
            data = stream.read(mcp.MAX_TRACE + 1)
            if len(data) > mcp.MAX_TRACE:
                raise ProbeError("mcp_trace_size_exceeded")
            _artifact(path.name, data)


def main(config):
    reason = None
    interrupted = []

    def interrupt(signum, _frame):
        if not interrupted:
            interrupted.append(signum)
            config["deadline"] = 0

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupt)
    with ExitStack() as stack:
        services = Services(config, stack)
        clients = [Client(services, role) for role in ("server", "opencode")]
        try:
            attest(config)
            os.umask(0o077)
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            if config.get("mcp_bridge"):
                setup_mcp(config.get("snapshot"), proposal=config.get("e2_proposal"),
                          w_proposal=config.get("w_proposal"), e1_proposal=config.get("e1_proposal"))
            with Path(config["env"]["OPENCODE_CONFIG"]).open("xb") as stream:
                stream.write(config["provider_config"].encode())
            services.version()
            services.start("server")
            services.ready("server")
            flow(services, *clients)
            services.check()
            if not all(services.listener(role) for role in config["ports"]):
                raise ProbeError("service_listener_disappeared")
            emit("observed")
        except (TimeoutError, subprocess.TimeoutExpired):
            reason = "deadline_exceeded"
        except (
            ValueError,
            OSError,
            ProbeError,
            http.HttpError,
            subprocess.CalledProcessError,
        ) as exc:
            reason = f"{exc.code}:{exc.message}" if isinstance(exc, http.HttpError) else str(exc)
        finally:
            try:
                emit("cleanup", facts=services.stop())
            finally:
                secret = getattr(services, "secret_token", None)
                secret_forms = [secret] if secret else []
                if secret:
                    secret_forms.append(base64.b64encode(secret).rstrip(b"="))
                def _redact(data: bytes) -> bytes:
                    for item in secret_forms:
                        if item:
                            data = data.replace(item, b"*" * len(item))
                    return data
                for name, role in services.roles.items():
                    for stream_name, data in role.streams.items():
                        _artifact(f"{name}.{stream_name}.bin", _redact(data))
                for client in clients:
                    for name, data in client.evidence.items():
                        _artifact(name, _redact(data))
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
