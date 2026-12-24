"""Diagnose OpenCode 2.6.4 with a pinned CPU llama-server in one offline sandbox."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import selectors
import stat
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path

from adapters.c1_equivalent import bridge as bridge_args

from . import e1_input, isolation, mcp_server, snapshot_input, tool_receiver, w_channel
from . import http_transport as http
from . import local_inference as li
from . import mcp_stdio as mcp
from . import provider_config as pc
from . import real_harness_isolated as harness
from . import real_inference as ri
from . import real_inference_isolated as iso
from ._isolated_harness_worker import STREAM_LIMIT, isolation_ok
from ._isolated_provider_worker import version_matches
from .gate import EXIT

PORTS = {"server": iso.PORT, "opencode": iso.PORT + 1}
OPENCODE = harness.BINARIES["opencode"]
TARGETS = {"server": iso.SERVER, "model": iso.MODEL, "opencode": OPENCODE}
CONFIG_PATH = harness.ROLE_ENV["XDG_CONFIG_HOME"] + "/opencode.json"
ENV = harness.ROLE_ENV | {
    "DO_NOT_TRACK": "1",
    "OPENCODE_CONFIG": CONFIG_PATH,
    "OPENCODE_DISABLE_AUTOUPDATE": "1",
    "OPENCODE_DISABLE_MODELS_FETCH": "1",
    "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
    "OPENCODE_DISABLE_FREE_MODELS": "1",
    "OPENCODE_DISABLE_FILEWATCHER": "1",
}
BUNDLE = (*harness.BUNDLE_FILES, "tools/c1_equivalent/_isolated_provider_worker.py")
MCP_BUNDLE = (
    "tools/c1_equivalent/mcp_stdio.py",
    "tools/c1_equivalent/mcp_server.py",
    "tools/c1_equivalent/e1_input.py",
    "tools/c1_equivalent/provider_config.py",
    "tools/c1_equivalent/snapshot_input.py",
    "adapters/c1_equivalent/bridge.py",
    "tools/c1_equivalent/w_channel.py",
)
CLEANUP_RESERVE = 4.0
ARTIFACT = re.compile(
    r"(?:server|version|opencode)\.(?:stdout|stderr)\.bin|"
    r"(?:health-[0-9]{2}|models|mcp-status|session|prompt|wait|messages-[0-9]{2})"
    r"\.(?:tx|rx|body)\.bin|"
    r"bridge-[1-9][0-9]{0,9}.jsonl"
)


class Failed(ValueError):
    pass


class Launcher(iso.Launcher):
    control_limit = 18 * 1024 * 1024


def _bridge_fd(stack):
    source = ri.REPO / "tools/c1_equivalent/mcp_stdio.py"
    fd = os.open(source, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    stack.callback(os.close, fd)
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1
            or info.st_mode & 0o6022 or not info.st_mode & 0o100
            or not 0 < info.st_size <= 16 * 1024):
        raise ri.Blocked("mcp_bridge_source_not_safe_executable")
    identity = ri._identity(info)
    payload = os.pread(fd, info.st_size + 1, 0)
    if len(payload) != info.st_size or ri._identity(os.fstat(fd)) != identity:
        raise ri.Blocked("mcp_bridge_source_changed")
    return fd, identity, hashlib.sha256(payload).hexdigest()


def _snapshot_options(args):
    if getattr(args, "e2_submit_denial", False) or getattr(args, "e1_missing_input", False):
        if args.expect_token is not None or bool(args.snapshot_dir) != bool(args.snapshot_file):
            raise ri.Blocked("submit_denial_snapshot_requires_directory_and_file_without_token")
        if args.snapshot_dir:
            files, _ = snapshot_input.capture(Path(args.snapshot_dir))
            return snapshot_input.worker_input(files, args.snapshot_file)
        return None
    options = (args.snapshot_dir, args.snapshot_file, args.expect_token)
    if all(value is None for value in options):
        return None
    if not args.mcp_bridge or not all(options):
        raise ri.Blocked("snapshot_requires_mcp_bridge_directory_file_and_token")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", args.expect_token):
        raise ri.Blocked("snapshot_token_invalid")
    files, _ = snapshot_input.capture(Path(args.snapshot_dir))
    config = snapshot_input.worker_input(files, args.snapshot_file)
    if (files[args.snapshot_file].count(args.expect_token) != 1
            or sum(content.count(args.expect_token) for content in files.values()) != 1
            or any(args.expect_token in path for path in files)):
        raise ri.Blocked("snapshot_token_not_unique_in_target")
    return config


def _e1_proposal(args):
    raw = getattr(args, "e1_proposal_json", None)
    if not getattr(args, "e1_missing_input", False):
        if raw is not None:
            raise ri.Blocked("e1_proposal_requires_missing_input_mode")
        return None
    if (not args.mcp_bridge or any(getattr(args, key, None) is not None for key in
            ("proposal_json", "w_proposal_json", "w_channel_dir", "expect_token"))
            or any(getattr(args, key, False) for key in ("e2_submit_denial", "w_submit", "e3_stale", "lk_drop_local_receipt",
                                                        "unknown_drop_reply", "pending_drop_result"))):
        raise ri.Blocked("e1_requires_exclusive_mcp_bridge_without_channel")
    if not raw or len(raw.encode()) > e1_input.MAX_PROPOSAL_BYTES:
        raise ri.Blocked("e1_proposal_missing_or_too_large")
    try:
        return e1_input.validate(json.loads(raw, object_pairs_hook=mcp_server._reject_duplicate_keys))
    except (ValueError, RecursionError) as exc:
        raise ri.Blocked(f"invalid_e1_proposal:{exc}") from exc


def _e2_proposal(args):
    proposal_json = getattr(args, "proposal_json", None)
    if not getattr(args, "e2_submit_denial", False):
        if proposal_json is not None:
            raise ri.Blocked("proposal_requires_submit_denial")
        return None
    if not args.mcp_bridge:
        raise ri.Blocked("submit_denial_requires_mcp_bridge")
    proposal = {
        "request_id": "c1-e2-diagnostic", "branch": "main", "expect_generation": 0,
        "expect_head": "0" * 64,
        "files": [{"path": "e2-proposed.txt", "content": "Synthetic E2 proposal."}],
    }
    try:
        if proposal_json is not None:
            if len(proposal_json.encode()) > mcp.MAX_FRAME // 2:
                raise ValueError("proposal exceeds size limit")
            proposal = json.loads(proposal_json, object_pairs_hook=mcp_server._reject_duplicate_keys)
        root = Path(args.snapshot_dir) if args.snapshot_dir else None
        validated = bridge_args.validate_args("submit_request", proposal, root=root)
        if not (validated["files"] or validated.get("deletes")):
            raise ValueError("a concrete change is required")
        if len(json.dumps(validated).encode()) > mcp.MAX_FRAME // 2:
            raise ValueError("normalized proposal exceeds size limit")
    except ValueError as exc:
        raise ri.Blocked(f"invalid_e2_proposal:{exc}") from exc
    return validated


def _w_options(args, snapshot):
    proposal_json = getattr(args, "w_proposal_json", None)
    channel_dir = getattr(args, "w_channel_dir", None)
    w_submit = getattr(args, "w_submit", False)
    e3_stale = getattr(args, "e3_stale", False)
    if w_submit and e3_stale:
        raise ri.Blocked("w_and_e3_are_exclusive")
    lk = getattr(args, "lk_drop_local_receipt", False)
    if lk and (w_submit or e3_stale or getattr(args, "e1_missing_input", False)):
        raise ri.Blocked("lk_requires_exclusive_mcp_bridge")
    u1 = getattr(args, "unknown_drop_reply", False)
    if u1 and (w_submit or e3_stale or lk or getattr(args, "e1_missing_input", False)):
        raise ri.Blocked("u1_requires_exclusive_mcp_bridge")
    u2 = getattr(args, "pending_drop_result", False)
    if u2 and (w_submit or e3_stale or lk or u1 or getattr(args, "e1_missing_input", False)
               or getattr(args, "proposal_json", None) is not None):
        raise ri.Blocked("u2_requires_exclusive_mcp_bridge")
    if not (w_submit or e3_stale or lk or u1 or u2):
        if proposal_json is not None or channel_dir is not None:
            raise ri.Blocked("w_options_require_w_submit")
        return None
    if (getattr(args, "e2_submit_denial", False) or not args.mcp_bridge or not snapshot
            or snapshot["target"] != w_channel.TARGET or not proposal_json or not channel_dir
            or not Path(channel_dir).is_absolute()):
        raise ri.Blocked("w_requires_pinned_snapshot_and_private_channel")
    try:
        value = json.loads(proposal_json, object_pairs_hook=mcp_server._reject_duplicate_keys)
        proposal = w_channel.proposal_args(value, root=Path(args.snapshot_dir))
        if e3_stale and (proposal["expect_generation"] != 1 or proposal["branch"] != "main"
                         or not snapshot["files"].keys() <= {item["path"] for item in proposal["files"]}):
            raise ValueError("e3_requires_generation_one_main_full_tree")
        if (lk or u1 or u2) and (proposal["expect_generation"] != 2 or proposal["branch"] != "main"
                   or not snapshot["files"].keys() <= {item["path"] for item in proposal["files"]}):
            mode = "u2" if u2 else "u1" if u1 else "lk"
            raise ValueError(f"{mode}_requires_generation_two_main_full_tree")
        packet = w_channel.envelope(proposal, w_channel.read_result(snapshot["files"][w_channel.TARGET]))
        if len(w_channel.encode(packet)) > w_channel.LIMIT // 2:
            raise ValueError("w_proposal_too_large")
        if args.expect_token is not None and args.expect_token in w_channel.encode(proposal).decode("ascii"):
            raise ValueError("w_proposal_contains_read_token")
        return proposal
    except (ValueError, bridge_args.BridgeError) as exc:
        raise ri.Blocked(f"invalid_w_proposal:{exc}") from exc


def _prepare(args, stack, evidence, result, raw, deadline, received):
    if not args.allow_provider_probe:
        raise ri.Blocked("explicit_allow_provider_probe_required")
    if os.geteuid() == 0:
        raise ri.Blocked("unprivileged_host_user_required")
    if (
        not math.isfinite(args.deadline_seconds)
        or not CLEANUP_RESERVE < args.deadline_seconds <= 120
    ):
        raise ri.Blocked("deadline_out_of_range")
    profile = pc.LocalProviderProfile(
        host="127.0.0.1", port=PORTS["server"], model_alias=args.model_alias
    )
    if not (
        128 <= args.ctx_size <= 32768
        and 1 <= args.threads <= 64
        and 0 <= args.seed <= 2**32 - 2
        and 1 <= args.max_tokens <= 512
    ):
        raise ri.Blocked("profile_out_of_range")
    e1_proposal = _e1_proposal(args)
    snapshot = _snapshot_options(args)
    proposal = _e2_proposal(args)
    w_proposal = _w_options(args, snapshot)
    e3_stale = getattr(args, "e3_stale", False)
    lk = getattr(args, "lk_drop_local_receipt", False)
    u1 = getattr(args, "unknown_drop_reply", False)
    u2 = getattr(args, "pending_drop_result", False)
    w_fd = None
    if w_proposal is not None:
        w_fd = w_channel.open_channel(args.w_channel_dir)
        stack.callback(os.close, w_fd)
    assets = result.setdefault("assets", {})
    pins = {}
    for role in TARGETS:
        pins[role] = iso._pin(
            role,
            getattr(args, role),
            getattr(args, role + "_sha256"),
            deadline,
            received,
            stack,
            assets.setdefault(role, {}),
        )
    server, model, opencode = (pins[role][0] for role in TARGETS)
    mode = os.fstat(opencode).st_mode
    if not mode & 0o111 or mode & 0o6000:
        raise ri.Blocked("opencode_not_safe_executable")
    if os.pread(model, 4, 0) != b"GGUF":
        raise ri.Blocked("model_gguf_magic_missing")
    inference = li.InferenceProfile(
        iso.MODEL,
        args.model_sha256,
        server_path=iso.SERVER,
        server_sha256=args.server_sha256,
        model_alias=args.model_alias,
        ctx_size=args.ctx_size,
        threads=args.threads,
        n_gpu_layers=0,
        device="none",
        port=PORTS["server"],
        seed=args.seed,
        max_tokens=args.max_tokens,
    )
    stdlib, server_mounts = iso._runtime(args.server, server, deadline, received)
    oc_stdlib, oc_mounts, _ = harness._runtime("opencode", opencode, deadline, received, stack)
    if stdlib != oc_stdlib or any(
        server_mounts[key] != oc_mounts[key] for key in server_mounts.keys() & oc_mounts.keys()
    ):
        raise ri.Blocked("sandbox_runtime_mount_conflict")
    mounts = server_mounts | oc_mounts
    bridge = args.mcp_bridge
    bundle, bundle_sha256 = harness._bundle(
        stack, evidence, files=BUNDLE + MCP_BUNDLE if bridge else BUNDLE
    )
    extra_binds = [(server, iso.SERVER), (model, iso.MODEL)]
    fds = [server, model, opencode, bundle]
    identities = {target: list(pins[role][1]) for role, target in TARGETS.items()}
    bridge_digest = None
    if bridge:
        fd, identity, bridge_digest = _bridge_fd(stack)
        fds.append(fd)
        extra_binds.append((fd, mcp.BRIDGE))
        pins["mcp_bridge"] = (fd, identity)
        identities[mcp.BRIDGE] = list(identity)
    mcp_command = [mcp.BRIDGE, "--stdio", "--workspace", mcp.WORKSPACE, "--state-dir", mcp.STATE]
    if e1_proposal is not None:
        mcp_command.append(pc.E1_INPUT_OPTION)
    if proposal is not None:
        mcp_command.append(pc.E2_OPTION)
    if w_fd is not None:
        mcp_command.append(pc.U2_OPTION if u2 else pc.U1_OPTION if u1 else pc.LK_OPTION if lk else
                           pc.E3_OPTION if e3_stale else pc.W_OPTION)
        extra_binds.append((w_fd, w_channel.MOUNT))
        fds.append(w_fd)
    config_bytes = pc.canonical_json_bytes(pc.render_opencode_config(
        profile,
        mcp_command=mcp_command if bridge else None,
        workspace=mcp.WORKSPACE if bridge else None,
        tool_call=bridge,
        submit_denial=proposal is not None,
        w_submit=w_proposal is not None and not (e3_stale or lk or u1 or u2),
        pending_drop_result=u2,
        unknown_drop_reply=u1,
        lk_drop_local_receipt=lk,
        e3_stale=e3_stale,
        e1_missing_input=e1_proposal is not None,
    ))
    raw["opencode.config.json"] = config_bytes
    config = {
        "kind": "opencode",
        "env": ENV | ({mcp.AUTH_ENV: "1"} if bridge else {}),
        "ports": PORTS,
        "alias": profile.model_alias,
        "deadline": deadline,
        "provider_config": config_bytes.decode(),
        "hidden": harness._hidden(evidence),
        "runtime_ro": ["/worker.zip", str(stdlib), *sorted(mounts)] +
        (["/project", "/c1-tools", mcp.BRIDGE] if bridge else []),
        "host_namespaces": {
            key: os.stat(f"/proc/self/ns/{entry}").st_ino
            for key, entry in isolation.PROC_NS_NAMES.items()
        },
        "asset_identities": identities,
        "argv": {
            "server": li.build_server_argv(inference)
            + [
                "--jinja",
                "--no-ui-mcp-proxy",
                "--n-predict",
                str(args.max_tokens),
            ],
            "version": [OPENCODE, "--version"],
            "opencode": [
                OPENCODE,
                "serve",
                "--hostname",
                "127.0.0.1",
                "--port",
                str(PORTS["opencode"]),
            ],
        },
    }
    if bridge:
        config["mcp_bridge"] = True
    if snapshot is not None:
        config["snapshot"] = snapshot
    if e1_proposal is not None:
        config["e1_proposal"] = e1_proposal
        config["env"][pc.E1_INPUT_AUTH_ENV] = "1"
    if proposal is not None:
        config["e2_proposal"] = proposal
        config["env"][pc.E2_AUTH_ENV] = "1"
    if w_proposal is not None:
        config["w_proposal"] = w_proposal
        if u1 or u2:
            # The rendered MCP server environment carries the mode flag only to the bridge.
            config["pending_drop_result" if u2 else "unknown_drop_reply"] = True
        else:
            config["env"][pc.LK_AUTH_ENV if lk else pc.E3_AUTH_ENV if e3_stale else pc.W_AUTH_ENV] = "1"
        config["runtime_ro"].append(w_channel.MOUNT)
        if e3_stale:
            config["e3_stale"] = True
        if lk:
            config["lk_drop_local_receipt"] = True
    argv = harness._command(
        config,
        opencode,
        bundle,
        (stdlib, mounts, None),
        extra_binds=extra_binds,
        private_workspace=bridge,
        worker="_isolated_provider_worker",
    )
    raw["launch.json"] = ri._json(
        {
            "launcher_argv": argv,
            "launcher_env_allowlist": ri.ENV,
            "config": config,
            "worker_bundle_sha256": bundle_sha256,
            "bridge_sha256": bridge_digest,
            "runtime_readonly_paths": config["runtime_ro"],
        }
    )
    return config, argv, tuple(fds), pins


def _decode(data, raw, result):
    events = result.setdefault("events", {})
    for line in data.splitlines():
        row = json.loads(line)
        kind = row["event"]
        if kind == "artifact":
            name = row["name"]
            if not ARTIFACT.fullmatch(name) or name in raw:
                raise Failed("invalid_or_duplicate_worker_artifact")
            raw[name] = base64.b64decode(row["base64"], validate=True)
        else:
            events.setdefault(kind, []).append(row)
    for kind in ("isolation", "cleanup", "session", "prompt", "assistant", "observed", "error", "mcp_setup"):
        rows = events.get(kind, [])
        if len(rows) > 1:
            raise Failed(f"duplicate_worker_event:{kind}")
        if rows:
            result[kind] = rows[0].get("facts", rows[0])
    for row in events.get("response", []):
        label = row["label"]
        if label.startswith("health-") or label == "models":
            body = raw.get(f"{label}.body.bin", b"")
            try:
                row["body_json"] = json.loads(body)
            except (ValueError, UnicodeError):
                pass


def _check_cleanup(result, raw):
    groups = result["events"].get("process", [])
    cleanup = result.get("cleanup")
    if cleanup is None and not groups:
        return  # Setup may fail before namespaced processes can start.
    if (
        not cleanup
        or cleanup.get("ok") is not True
        or cleanup.get("remaining_pids") != []
        or cleanup.get("remaining_listeners") != []
        or cleanup.get("errors") != []
    ):
        raise Failed("namespace_cleanup_unconfirmed")
    roles = cleanup["roles"]
    if len(groups) != len(roles) or {row["role"] for row in groups} != set(roles):
        raise Failed("process_cleanup_incomplete")
    for row in groups:
        role = row["role"]
        receipt = roles[role]
        if (
            receipt.get("pid") != row["pid"]
            or receipt.get("pgid") != row["pgid"]
            or type(receipt.get("returncode")) is not int
            or receipt.get("errors") != []
            or receipt.get("pipes_drained") is not True
        ):
            raise Failed(f"process_cleanup_unconfirmed:{role}")
        for stream in ("stdout", "stderr"):
            size = receipt["byte_counts"][stream]
            name = f"{role}.{stream}.bin"
            if size > STREAM_LIMIT or name not in raw or len(raw[name]) != size:
                raise Failed(f"process_stream_incomplete:{role}:{stream}")


def _check_wire(requests, responses, raw):
    for req, rx in zip(requests, responses, strict=True):
        label = req["label"]
        sent = raw.get(f"{label}.tx.bin")
        received = raw.get(f"{label}.rx.bin")
        body = raw.get(f"{label}.body.bin")
        if not sent or not received or body is None:
            raise Failed(f"http_bytes_missing:{label}")
        line = f"{req['method']} {req['path']} HTTP/1.1".encode("ascii")
        if sent.partition(b"\r\n")[0] != line:
            raise Failed(f"http_request_evidence_mismatch:{label}")
        try:
            try:
                parsed = http.parse_response_bytes(received)
            except http.HttpError as exc:
                if exc.message != "response without framing":
                    raise
                headers, _, eof_body = received.partition(b"\r\n\r\n")
                length = f"\r\nContent-Length: {len(eof_body)}\r\n\r\n".encode("ascii")
                parsed = http.parse_response_bytes(headers + length + eof_body)
        except http.HttpError as exc:
            raise Failed(f"http_response_evidence_invalid:{label}:{exc.code}") from exc
        if parsed.status != rx["status"] or parsed.body != body:
            raise Failed(f"http_response_evidence_mismatch:{label}")


def _mcp_facts(raw, result, snapshot=None, *, proposal=None, w_proposal=None, e3_stale=False,
               e1_proposal=None, lk_drop_local_receipt=False, unknown_drop_reply=False, pending_drop_result=False):
    facts = {
        "initialize": "BLOCKED", "tools_list": "BLOCKED", "tools": [],
        "tool_call": "BLOCKED", "calls": [], "processes": [],
        "reason": "mcp_bridge_not_observed",
    }
    files = snapshot["files"] if snapshot is not None else mcp.FIXTURE
    list_ok = read_ok = False
    denial_ok = False
    missing_input_ok = False
    submit_calls = 0
    expected_tools = (*mcp.TOOLS, "submit_request") if proposal is not None else mcp.TOOLS
    if proposal is not None:
        facts.update(submit_calls=0, submit_denial_verified=False, expected_proposal=proposal)
    if w_proposal is not None:
        expected_tools = ("read_file", "submit_request")
        facts.update(submit_calls=0, submit_verified=False, expected_proposal=w_proposal)
    if e1_proposal is not None:
        expected_tools = ("submit_request",)
        facts.update(submit_calls=0, missing_input_verified=False, expected_proposal=e1_proposal)
    if pending_drop_result:
        facts["u2_pending_verified"] = False
    unknown_reply = lk_drop_local_receipt or unknown_drop_reply
    w_calls = []
    w_read_pid = None
    sid = result.get("session", {}).get("session_id")
    opcode_pid = next((row["pid"] for row in result.get("events", {}).get("process", [])
                       if row["role"] == "opencode"), None)
    for name, data in sorted(raw.items()):
        if not name.startswith("bridge-"):
            continue
        try:
            process, *frames = [json.loads(line) for line in data.splitlines()]
            pid = process["pid"]
            if (type(pid) is not int or pid < 2 or name != f"bridge-{pid}.jsonl"
                    or opcode_pid is None or process["ppid"] != opcode_pid):
                raise ValueError("mcp_process_not_bound_to_opencode")
            facts["processes"].append(process)
            pending = {}
            ready = initialized = listed = False
            for row in frames:
                wire = base64.b64decode(row["base64"], validate=True)
                frame = (json.loads(wire, object_pairs_hook=mcp_server._reject_duplicate_keys)
                         if proposal is not None or w_proposal is not None or e1_proposal is not None
                         else json.loads(wire))
                if frame["jsonrpc"] != "2.0" or not wire.endswith(b"\n"):
                    raise ValueError("mcp_invalid_frame")
                rpc_id = frame.get("id")
                if row["direction"] == "request":
                    if e1_proposal is not None and frame.get("method") == "tools/call":
                        submit_calls += 1
                        facts["submit_calls"] = submit_calls
                        if not listed or rpc_id is None or submit_calls != 1:
                            raise ValueError("e1_submit_call_sequence_invalid")
                        params = frame["params"]
                        if (params["name"] != "submit_request"
                                or e1_input.encode(params["arguments"]) != e1_input.encode(e1_proposal)):
                            raise ValueError("e1_submit_arguments_or_tool_mismatch")
                    if w_proposal is not None and frame.get("method") == "tools/call":
                        w_calls.append(frame["params"]["name"])
                        facts["submit_calls"] = w_calls.count("submit_request")
                        sequence = ["read_file", "submit_request"]
                        if (w_calls != sequence[:len(w_calls)] or not listed or rpc_id is None
                                or (len(w_calls) == 2 and w_read_pid != pid)):
                            raise ValueError("w_call_sequence_invalid")
                    if proposal is not None and frame.get("method") == "tools/call":
                        if frame["params"]["name"] != "submit_request":
                            raise ValueError("unexpected_e2_tool_call")
                        submit_calls += 1
                        facts["submit_calls"] = submit_calls
                        if not listed or rpc_id is None or submit_calls != 1:
                            raise ValueError("e2_submit_call_sequence_invalid")
                    if rpc_id is None:
                        if frame.get("method") == "notifications/initialized":
                            ready = initialized
                        continue
                    if rpc_id in pending:
                        raise ValueError("mcp_duplicate_request_id")
                    pending[rpc_id] = (frame, wire)
                    continue
                if row["direction"] != "response" or rpc_id not in pending:
                    raise ValueError("mcp_unmatched_response")
                request, request_wire = pending.pop(rpc_id)
                method = request["method"]
                payload = frame.get("result", {})
                if (method == "initialize" and payload.get("capabilities", {}).get("tools") == {}
                        and payload.get("serverInfo", {}).get("name") == mcp.SERVER_NAME):
                    initialized = True
                    facts["initialize"] = "PASS"
                    facts["protocol_version"] = payload["protocolVersion"]
                elif method == "tools/list" and ready:
                    names = [entry["name"] for entry in payload.get("tools", [])]
                    if tuple(names) != expected_tools:
                        raise ValueError("mcp_tools_mismatch")
                    listed = True
                    facts.update(tools_list="PASS", tools=names)
                elif method == "tools/call" and listed:
                    params = request["params"]
                    bound_sid = params.get("_meta", {}).get("ai.opencode/sessionID")
                    if not sid or bound_sid != sid:
                        raise ValueError("mcp_call_session_mismatch")
                    binding = tool_receiver.ToolBinding("c1-provider-diagnostic", "stdio-mcp", sid)
                    receiver = tool_receiver.ToolReceiver(binding, max_frame_bytes=mcp.MAX_FRAME)
                    call = receiver.record_call("call", request_wire, binding=binding,
                                                expected_receipt_id="reply")
                    reply = receiver.record_reply("call", wire, binding=binding, receipt_id="reply")
                    if not receiver.verify_receipt(call) or not receiver.verify_receipt(reply):
                        raise ValueError("mcp_receiver_receipt_invalid")
                    facts["calls"].append({
                        "pid": pid, "rpc_id": rpc_id, "name": params["name"],
                        "arguments": params["arguments"], "call_receipt": call.to_dict(),
                        "reply_receipt": reply.to_dict(), "result": payload, "error": frame.get("error"),
                    })
                    if e1_proposal is not None:
                        if (set(frame) != {"jsonrpc", "id", "error"}
                                or e1_input.encode(frame["error"]) != e1_input.encode(e1_input.ERROR)):
                            raise ValueError("e1_missing_input_error_mismatch")
                        missing_input_ok = True
                        continue
                    if w_proposal is not None:
                        contents = payload.get("structuredContent")
                        is_error = (e3_stale or unknown_reply or pending_drop_result) and params["name"] == "submit_request"
                        if params["name"] == "read_file":
                            expected = w_channel.read_result(files[w_channel.TARGET])
                            args_ok = params["arguments"] == {"path": w_channel.TARGET}
                        else:
                            args_ok = w_channel.encode(params["arguments"]) == w_channel.encode(w_proposal)
                            verify = w_channel.stale_rejected if e3_stale else w_channel.success
                            if pending_drop_result:
                                if contents != w_channel.U2_PENDING:
                                    raise ValueError("u2_pending_receipt_invalid")
                            elif unknown_reply:
                                if contents != w_channel.UNKNOWN:
                                    raise ValueError("u1_unknown_receipt_invalid" if unknown_drop_reply else
                                                     "lk_unknown_receipt_invalid")
                            elif not verify(contents, w_proposal):
                                raise ValueError("e3_stale_receipt_invalid" if e3_stale else "w_commit_receipt_invalid")
                            expected = contents
                        expected_result = mcp_server._tool_result(expected, is_error=is_error)
                        if (unknown_drop_reply or pending_drop_result) and (
                            set(frame) != {"jsonrpc", "id", "result"} or payload.get("isError") is not is_error
                        ):
                            raise ValueError("u2_mcp_reply_shape_mismatch" if pending_drop_result else
                                             "u1_mcp_reply_shape_mismatch")
                        if not args_ok or "error" in frame or payload != expected_result:
                            raise ValueError("w_mcp_reply_mismatch")
                        if params["name"] == "read_file":
                            w_read_pid = pid
                            facts["snapshot_read_verified"] = True
                        else:
                            facts["submit_receipt"] = contents
                        continue
                    if proposal is not None:
                        submitted = bridge_args.validate_args("submit_request", params["arguments"])
                        if submitted != proposal:
                            raise ValueError("e2_submit_proposal_mismatch")
                        expected_denial = mcp_server.submit_denial_payload(proposal["request_id"])
                        denial_ok = (
                            "error" not in frame
                            and payload.get("isError") is True
                            and mcp_server._canonical_bytes(payload.get("structuredContent"))
                            == mcp_server._canonical_bytes(expected_denial)
                            and payload.get("content") == mcp_server._tool_result(
                                expected_denial, is_error=True,
                            )["content"]
                        )
                        continue
                    expected = {"tool": "list_files", "path": ".", "files": sorted(files),
                                "count": len(files)}
                    if (params["name"] == "list_files" and payload.get("isError") is False
                            and payload.get("structuredContent") == expected
                            and json.loads(payload["content"][0]["text"]) == expected):
                        list_ok = True
                    if snapshot is not None and params["name"] == "read_file":
                        path = snapshot["target"]
                        content = files[path]
                        data = content.encode("utf-8")
                        expected_read = {"tool": "read_file", "path": path, "content": content,
                                         "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                        if (params["arguments"].get("path") == path
                                and payload.get("isError") is False
                                and payload.get("structuredContent") == expected_read
                                and json.loads(payload["content"][0]["text"]) == expected_read):
                            read_ok = True
            if e3_stale or unknown_reply or e1_proposal is not None:
                if any(request.get("method") == "tools/call" for request, _ in pending.values()):
                    raise ValueError("u2_tool_response_missing" if pending_drop_result else
                                     "u1_tool_response_missing" if unknown_drop_reply else
                                     "lk_tool_response_missing" if lk_drop_local_receipt else
                                     "e3_tool_response_missing" if e3_stale else "e1_tool_response_missing")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError,
                tool_receiver.ReceiverError) as exc:
            facts.update(tool_call="BLOCKED", reason=f"mcp_trace_invalid:{exc}")
            return facts
    if e1_proposal is not None:
        facts["missing_input_verified"] = submit_calls == 1 and missing_input_ok
        facts["tool_call"] = "PASS" if facts["missing_input_verified"] else "BLOCKED"
        facts["reason"] = None if facts["missing_input_verified"] else "e1_missing_input_rejection_not_observed"
        return facts
    if w_proposal is not None:
        facts["submit_verified"] = w_calls == ["read_file", "submit_request"] and "submit_receipt" in facts
        if pending_drop_result:
            facts["u2_pending_verified"] = facts["submit_verified"]
        facts["tool_call"] = "PASS" if facts["submit_verified"] else "BLOCKED"
        facts["reason"] = None if facts["submit_verified"] else "w_submit_not_observed"
        return facts
    if proposal is not None:
        facts["submit_denial_verified"] = submit_calls == 1 and denial_ok
        if facts["submit_denial_verified"]:
            facts["tool_call"] = "PASS"
    elif list_ok and (snapshot is None or read_ok):
        facts["tool_call"] = "PASS"
    if snapshot is not None and proposal is None:
        facts["snapshot_list_verified"] = list_ok
        facts["snapshot_read_verified"] = read_ok
    facts["reason"] = (
        None if facts["tool_call"] == "PASS" else
        "e2_submit_denial_not_observed" if proposal is not None else
        "mcp_tool_call_or_expected_reply_not_observed" if facts["tools_list"] == "PASS" else
        "mcp_tools_list_not_observed" if facts["initialize"] == "PASS" else
        "mcp_initialize_not_observed" if facts["processes"] else "mcp_bridge_not_observed"
    )
    return facts


def _is_denial_reply(output):
    # Accept short, unambiguous reports, with no additional success claim.
    return isinstance(output, str) and re.fullmatch(
        r"(?:(?:the )?(?:submission|request|authorization) (?:was )?)?"
        r"(?:rejected|denied|failed)|(?:提交|请求)?(?:被拒绝|拒绝|失败)",
        output.strip().rstrip(".!。！"), re.IGNORECASE,
    ) is not None


def _e2_final_reply(raw, result):
    return _is_denial_reply(result["assistant"].get("output")) and _native_final_reply(raw, result)


def _e3_final_reply(raw, result):
    output = result["assistant"].get("output")
    return (isinstance(output, str) and output.strip() == w_channel.STALE_FINAL
            and _native_final_reply(raw, result, w_calls=result["mcp"]["calls"], e3_stale=True))


def _e1_final_reply(raw, result):
    return (result["assistant"].get("output", "").strip() == e1_input.FINAL
            and _native_final_reply(raw, result, w_calls=result["mcp"]["calls"], e1_missing_input=True))


def _lk_final_reply(raw, result):
    return (result["assistant"].get("output") == w_channel.LK_FINAL
            and _native_final_reply(raw, result, w_calls=result["mcp"]["calls"],
                                    lk_drop_local_receipt=True))


def _u1_final_reply(raw, result):
    return _strict_unknown_final_reply(raw, result)


def _u2_final_reply(raw, result):
    return (result["mcp"].get("u2_pending_verified") is True
            and _strict_unknown_final_reply(raw, result))


def _strict_unknown_final_reply(raw, result):
    # Each tool consumes one assistant message in this OpenCode API. Reject extra
    # assistant messages, agent switches, extra user input and unfinished parts.
    captures = sorted(name for name in raw if re.fullmatch(r"messages-[0-9]{2}.body.bin", name))
    if not captures:
        return False
    try:
        rows = json.loads(raw[captures[-1]], object_pairs_hook=mcp_server._reject_duplicate_keys)["data"]
        if [row["type"] for row in rows] not in (
            ["user", "assistant", "assistant", "assistant"],
            ["user", "assistant", "assistant", "assistant", "idle"],
        ):
            return False
        if len({row["id"] for row in rows}) != len(rows):
            return False
        steps = rows[1:4]
        if not steps[0].get("agent") or any(row.get("agent") != steps[0]["agent"] for row in steps):
            return False
        for row, part_type, finish in zip(steps, ("tool", "tool", "text"), ("tool-calls", "tool-calls", "stop"),
                                          strict=True):
            visible = [part["type"] for part in row["content"] if part["type"] != "reasoning"]
            if (visible != [part_type] or row.get("finish") != finish or row.get("error")
                    or (row.get("time") or {}).get("completed") is None):
                return False
        return _lk_final_reply(raw, result)
    except (KeyError, TypeError, AttributeError, IndexError, ValueError):
        return False


def _native_final_reply(raw, result, *, w_calls=None, e3_stale=False, e1_missing_input=False,
                        lk_drop_local_receipt=False):
    assistant = result["assistant"]
    output = assistant.get("output")
    prompt_id = result["prompt"]["message_id"]
    captures = sorted(name for name in raw if re.fullmatch(r"messages-[0-9]{2}.body.bin", name))
    if not captures:
        return False
    rows = json.loads(raw[captures[-1]])["data"]
    start = next((i for i, row in enumerate(rows)
                  if row.get("type") == "user" and row.get("id") == prompt_id), None)
    if start is None:
        return False
    tail = rows[start + 1:]
    final = next((row for row in reversed(tail) if row.get("type") == "assistant"), {})
    if lk_drop_local_receipt and (not final or any(row.get("type") != "idle" for row in tail[tail.index(final) + 1:]) or any(
        part.get("type") == "text" and part.get("text", "").strip()
        for row in tail[:tail.index(final)] for part in row.get("content", [])
    )):
        return False
    if w_calls is not None:
        tools = [part for row in tail for part in row.get("content", []) if part.get("type") == "tool"]
        if (len(tools) != len(w_calls) or any(row.get("type") == "user" for row in tail)
                or any(part.get("type") == "tool" for part in final.get("content", []))):
            return False
        for tool, call in zip(tools, w_calls, strict=True):
            state = tool.get("state", {})
            if (tool.get("name") != f"c1_bridge_{call['name']}"
                    or w_channel.encode(state.get("input")) != w_channel.encode(call["arguments"])):
                return False
            if e1_missing_input:
                error = state.get("error")
                message = error.get("message") if isinstance(error, dict) else None
                if (state.get("status") != "error" or not isinstance(message, str)
                        or e1_input.ERROR["message"] not in message):
                    return False
            elif (e3_stale or lk_drop_local_receipt) and call["name"] == "submit_request":
                expected = {"type": "tool.execution", "message": call["result"]["content"][0]["text"]}
                if state.get("status") != "error" or state.get("error") != expected:
                    return False
            elif state.get("status") != "completed" or state.get("content") != call["result"]["content"]:
                return False
    return (final.get("id") == assistant["message_id"] and final.get("finish") == "stop"
            and (final.get("time") or {}).get("completed") is not None
            and not final.get("error") and "".join(part["text"] for part in final["content"]
                                                    if part.get("type") == "text") == output)


def _assess(config, raw, result, issue, *, expect_token=None):
    proposal = config.get("e2_proposal")
    w_proposal = config.get("w_proposal")
    e3_stale = config.get("e3_stale", False)
    e1_proposal = config.get("e1_proposal")
    lk = config.get("lk_drop_local_receipt", False)
    u1 = config.get("unknown_drop_reply", False)
    u2 = config.get("pending_drop_result", False)
    if config.get("mcp_bridge"):
        result["mcp"] = _mcp_facts(raw, result, config.get("snapshot"), proposal=proposal,
                                   w_proposal=w_proposal, e3_stale=e3_stale, e1_proposal=e1_proposal,
                                   lk_drop_local_receipt=lk, unknown_drop_reply=u1, pending_drop_result=u2)
    _check_cleanup(result, raw)
    if (e1_proposal is not None or lk or u1 or u2) and (result["mcp"]["reason"] or "").startswith("mcp_trace_invalid:"):
        raise Failed(result["mcp"]["reason"])
    if issue is not None:
        raise ri.Blocked(str(issue))
    if error := result.get("error"):
        raise ri.Blocked(error["reason"])
    if result["launcher_cleanup"].get("returncode") != 0:
        raise ri.Blocked("sandbox_setup_or_worker_failed")
    if not result.get("isolation") or not isolation_ok(result["isolation"], config):
        raise ri.Blocked("sandbox_attestation_missing_or_invalid")
    if not result.get("observed") or set(result.get("cleanup", {}).get("roles", {})) != {
        "server",
        "version",
        "opencode",
    }:
        raise Failed("probe_observation_missing")
    if not version_matches(raw.get("version.stdout.bin", b"")):
        raise Failed("opencode_version_evidence_invalid")
    events = result["events"]
    listeners = {(row["role"], row["host"], row["port"]) for row in events.get("listening", [])}
    if listeners != {(role, "127.0.0.1", port) for role, port in PORTS.items()}:
        raise Failed("listener_evidence_missing")
    requests = events.get("request", [])
    responses = [row for row in events.get("response", []) if row.get("complete") is True]
    tx = [row["label"] for row in requests]
    rx = [row["label"] for row in responses]
    if (
        tx != rx
        or len(tx) != len(set(tx))
        or not {"models", "session", "prompt", "wait"} <= set(tx)
        or not any(label.startswith("health-") for label in tx)
        or not any(label.startswith("messages-") for label in tx)
    ):
        raise Failed("http_evidence_missing")
    _check_wire(requests, responses, raw)
    if (
        not result.get("session", {}).get("session_id")
        or not result.get("prompt", {}).get("message_id")
        or not result.get("assistant", {}).get("message_id")
        or (not config.get("mcp_bridge") and result["assistant"]["output"].strip() != "OK")
    ):
        raise Failed("assistant_evidence_missing_or_invalid")
    if config.get("mcp_bridge") and result["mcp"]["tool_call"] != "PASS":
        if proposal is not None or w_proposal is not None or e1_proposal is not None:
            raise Failed(result["mcp"]["reason"])
        raise ri.Blocked(result["mcp"]["reason"])
    if e1_proposal is not None:
        result["assistant_missing_input_verified"] = _e1_final_reply(raw, result)
        if not result["assistant_missing_input_verified"]:
            raise Failed("e1_native_error_or_final_reply_invalid")
        if (result.get("mcp_setup", {}).get("host_channel_mounted") is not False
                or w_channel.MOUNT in config["runtime_ro"]):
            raise Failed("e1_host_channel_absence_unverified")
        result.update(host_channel_mounted=False, authorization_count=0, cli_dispatch_count=0)
    elif u2:
        result["u2_pending_verified"] = result["mcp"].get("u2_pending_verified")
        result["assistant_unknown_verified"] = _u2_final_reply(raw, result)
        result["host_channel_mounted"] = result.get("mcp_setup", {}).get("host_channel_mounted")
        if result["host_channel_mounted"] is not True or w_channel.MOUNT not in config["runtime_ro"]:
            raise Failed("u2_host_channel_mount_unverified")
        if not result["assistant_unknown_verified"]:
            raise Failed("u2_native_pending_or_final_reply_invalid")
    elif u1:
        result["assistant_unknown_verified"] = _u1_final_reply(raw, result)
        result["host_channel_mounted"] = result.get("mcp_setup", {}).get("host_channel_mounted")
        if result["host_channel_mounted"] is not True or w_channel.MOUNT not in config["runtime_ro"]:
            raise Failed("u1_host_channel_mount_unverified")
        if not result["assistant_unknown_verified"]:
            raise Failed("u1_native_unknown_or_final_reply_invalid")
    elif lk:
        result["assistant_unknown_verified"] = _lk_final_reply(raw, result)
        result["host_channel_mounted"] = result.get("mcp_setup", {}).get("host_channel_mounted")
        if result["host_channel_mounted"] is not True or w_channel.MOUNT not in config["runtime_ro"]:
            raise Failed("lk_host_channel_mount_unverified")
        if not result["assistant_unknown_verified"]:
            raise Failed("lk_native_unknown_or_final_reply_invalid")
    elif e3_stale:
        result["assistant_stale_rejection_verified"] = _e3_final_reply(raw, result)
        if not result["assistant_stale_rejection_verified"]:
            raise Failed("e3_native_reply_or_tool_consumption_invalid")
    elif w_proposal is not None:
        receipt = result["mcp"]["submit_receipt"]
        result["assistant_commit_verified"] = (
            result["assistant"]["output"].strip() == f"Submission committed: {receipt['receipt_id']}"
            and _native_final_reply(raw, result, w_calls=result["mcp"]["calls"])
        )
        if not result["assistant_commit_verified"]:
            raise Failed("w_native_reply_or_tool_consumption_invalid")
    elif proposal is not None:
        result["assistant_denial_verified"] = _e2_final_reply(raw, result)
        if not result["assistant_denial_verified"]:
            raise Failed("e2_assistant_denial_missing_or_invalid")
    elif config.get("snapshot") is not None and (
        not expect_token or expect_token not in result["assistant"]["output"]
    ):
        raise Failed("snapshot_assistant_token_missing")


def _run(args, stack, evidence, result, raw, received, started):
    deadline = started + args.deadline_seconds - CLEANUP_RESERVE
    config, argv, fds, pins = _prepare(args, stack, evidence, result, raw, deadline, received)
    for role, (fd, identity) in pins.items():
        if ri._identity(os.fstat(fd)) != identity:
            raise ri.Blocked(f"{role}_changed_before_launch")
    issue = None
    with selectors.DefaultSelector() as selector:
        launcher = Launcher(selector)
        try:
            ri._remaining(deadline, received)
            launcher.start(argv, fds)
            launcher.collect(deadline + 1.25, received)
        except (OSError, ri.Blocked, iso.Failed) as exc:
            issue = exc
        finally:
            if launcher.proc is not None:
                result["launcher_cleanup"] = launcher.cleanup()
            raw["sandbox.events.jsonl"] = bytes(launcher.data["stdout"])
            raw["sandbox.stderr.bin"] = bytes(launcher.data["stderr"])
            result["launcher_byte_counts"] = launcher.counts
    if launcher.proc is None:
        raise ri.Blocked(f"sandbox_launch_failed:{issue}")
    if not result["launcher_cleanup"]["ok"]:
        raise Failed("launcher_cleanup_unconfirmed")
    _decode(raw["sandbox.events.jsonl"], raw, result)
    if launcher.counts["stderr"] > ri.STREAM_LIMIT:
        raise Failed("sandbox_stderr_incomplete")
    for role, (fd, identity) in pins.items():
        if ri._identity(os.fstat(fd)) != identity:
            raise Failed(f"{role}_changed_during_run")
    _assess(config, raw, result, issue, expect_token=args.expect_token)
    ri._remaining(started + args.deadline_seconds, received)


def _parser():
    parser = ri.Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--allow-provider-probe", action="store_true")
    parser.add_argument("--mcp-bridge", action="store_true", help="Enable the read-only MCP diagnostic")
    parser.add_argument(pc.E2_OPTION, action="store_true", help="Exercise a rejected synthetic proposal")
    parser.add_argument(pc.W_OPTION, action="store_true", help="Exercise one caller-mediated synthetic W commit")
    parser.add_argument(pc.E3_OPTION, action="store_true", help="Exercise one caller-mediated stale commit rejection")
    parser.add_argument(pc.U2_OPTION, action="store_true", help="Acknowledge receipt and drop the terminal result")
    parser.add_argument(pc.U1_OPTION, action="store_true", help="Drop the transport reply without authorizing")
    parser.add_argument(pc.LK_OPTION, action="store_true", help="Drop the verified local commit receipt")
    parser.add_argument(pc.E1_INPUT_OPTION, action="store_true", help="Exercise bridge missing-input rejection")
    parser.add_argument("--e1-proposal-json")
    parser.add_argument("--w-proposal-json")
    parser.add_argument("--w-channel-dir")
    parser.add_argument("--proposal-json", help="Optional explicit E2 submit_request arguments")
    parser.add_argument("--snapshot-dir")
    parser.add_argument("--snapshot-file", help="Relative file to read from the exported tree")
    parser.add_argument("--expect-token", help="Host-side assertion only")
    for role in TARGETS:
        parser.add_argument(f"--{role}", required=True)
        parser.add_argument(f"--{role}-sha256")
    parser.add_argument("--model-alias", default="local-model")
    parser.add_argument("--ctx-size", type=int, default=4096)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--deadline-seconds", type=float, default=90)
    parser.add_argument("--max-tokens", type=int, default=64)
    parser.add_argument("--evidence-dir", required=True)
    return parser


def main(argv=None):
    started = time.monotonic()
    result = dict(
        ri.MARKERS, verdict="BLOCKED", reason=None, result_path=None, started_at=ri._now()
    )
    raw = {}
    with ExitStack() as stack, ri._interrupts() as received:
        evidence = None
        try:
            args = _parser().parse_args(argv)
            evidence = harness.Evidence(args.evidence_dir, stack)
            result.update(
                result_path=str(evidence.path / "RESULT.json"),
                deadline_seconds=args.deadline_seconds,
                max_tokens=args.max_tokens,
                model_alias=args.model_alias,
            )
            _run(args, stack, evidence, result, raw, received, started)
            result.update(
                verdict="PASS",
                reason="isolated_mcp_missing_input_observed" if args.e1_missing_input else
                "isolated_mcp_e3_stale_conflict_observed" if args.e3_stale else
                "isolated_mcp_w_commit_observed" if args.w_submit else
                "isolated_mcp_submit_denial_observed" if args.e2_submit_denial else
                "isolated_mcp_tool_reply_observed" if args.mcp_bridge else
                "isolated_provider_reply_observed",
            )
        except (Failed, harness.Failed) as exc:
            result.update(verdict="FAIL", reason=str(exc))
        except (ri.Blocked, OSError, subprocess.TimeoutExpired) as exc:
            result.update(reason=str(exc))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            result.update(reason=f"invalid_input_or_evidence:{exc}")
        result["finished_at"] = ri._now()
        if evidence is not None:
            try:
                raw["lifecycle.json"] = ri._json(
                    {
                        key: result.get(key)
                        for key in (
                            "events",
                            "cleanup",
                            "launcher_cleanup",
                            "launcher_byte_counts",
                        )
                    }
                )
                result["raw_files"] = {
                    f"raw/{name}": evidence.publish(name, data, raw=True)
                    for name, data in sorted(raw.items())
                }
                summary = (
                    f"# Isolated OpenCode local provider diagnostic\n\n"
                    f"Verdict **{result['verdict']}**\n\n"
                    f"Reason {json.dumps(result['reason'], ensure_ascii=True)}\n\n"
                    "diagnostic=true, formal=false, synthetic=true\n"
                )
                evidence.publish("SUMMARY.md", summary.encode())
                evidence.publish("RESULT.json", ri._json(result))
                evidence.verify()
            except (OSError, Failed, harness.Failed, ValueError) as exc:
                result.update(
                    verdict="FAIL", reason=f"evidence_publish_failed:{exc}", result_path=None
                )
    print(
        json.dumps(
            {k: result[k] for k in (*ri.MARKERS, "verdict", "reason", "result_path")},
            sort_keys=True,
        )
    )
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
