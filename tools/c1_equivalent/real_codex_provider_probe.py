"""Diagnose Codex Responses with a pinned CPU llama-server in one offline sandbox."""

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

from adapters.c1_equivalent.bridge import BridgeError

from . import e1_input, isolation, mcp_server, snapshot_input, tool_receiver, w_channel
from . import local_inference as li
from . import mcp_stdio as mcp
from . import provider_config as pc
from . import real_harness_isolated as harness
from . import real_inference as ri
from . import real_inference_isolated as iso
from . import real_provider_probe as provider
from ._harness_wire import WireError, _strict_json
from ._isolated_harness_worker import isolation_ok
from ._isolated_inference_worker import ProbeError, preliminary
from ._isolated_provider_worker import checked_id
from .gate import EXIT

PORTS = {"server": iso.PORT, "codex": iso.PORT + 1}
CODEX = harness.BINARIES["codex"]
TARGETS = {"server": iso.SERVER, "model": iso.MODEL, "codex": CODEX}
BUNDLE = (
    *harness.BUNDLE_FILES,
    "tools/c1_equivalent/_isolated_provider_worker.py",
    "tools/c1_equivalent/_isolated_codex_provider_worker.py",
)
MCP_BUNDLE = (
    "tools/c1_equivalent/e1_input.py",
    "tools/c1_equivalent/mcp_stdio.py",
    "tools/c1_equivalent/mcp_server.py",
    "tools/c1_equivalent/provider_config.py",
    "tools/c1_equivalent/snapshot_input.py",
    "tools/c1_equivalent/w_channel.py",
    "adapters/c1_equivalent/bridge.py",
)
CLEANUP_RESERVE = 4.0
ARTIFACT = re.compile(
    r"(?:server|codex)\.(?:stdout|stderr)\.bin|ws\.(?:tx|rx)\.bin|"
    r"(?:health-[0-9]{2}|models)\.(?:tx|rx|body)\.bin|bridge-[1-9][0-9]{0,9}\.jsonl"
)
Failed = provider.Failed
EMPTY_BASE_LIMITATION = (
    "Codex default coding instructions are removed. llama-server may warn about skipped tools, "
    "including namespace tools and web_search. This measures only minimal single-turn "
    "connectivity. Default agent workload and formal C-1 remain unverified."
)


def _worker_env(mcp_bridge):
    return harness.ROLE_ENV | ({mcp.AUTH_ENV: "1"} if mcp_bridge else {})


def _snapshot_options(args):
    u2 = getattr(args, "pending_drop_result", False)
    if u2 or getattr(args, "unknown_drop_reply", False) or getattr(args, "lk_drop_local_receipt", False):
        if (not args.mcp_bridge or not args.snapshot_dir or args.snapshot_file != w_channel.TARGET
                or args.expect_token is not None):
            mode = "u2" if u2 else "u1" if getattr(args, "unknown_drop_reply", False) else "lk"
            raise ri.Blocked(f"{mode}_requires_pinned_snapshot_without_token")
        files, _ = snapshot_input.capture(args.snapshot_dir)
        return snapshot_input.worker_input(files, args.snapshot_file)
    if getattr(args, "e2_submit_denial", False) or getattr(args, "e1_missing_input", False):
        return provider._snapshot_options(args)
    if getattr(args, "w_submit", False):
        if (args.expect_token is not None or not args.snapshot_dir or not args.snapshot_file):
            raise ri.Blocked("w_requires_pinned_snapshot_without_token")
        files, _ = snapshot_input.capture(args.snapshot_dir)
        return snapshot_input.worker_input(files, args.snapshot_file)
    values = (args.snapshot_dir, args.snapshot_file, args.expect_token)
    if all(value is None for value in values):
        if getattr(args, "e3_stale", False):
            raise ri.Blocked("e3_requires_pinned_snapshot_and_token")
        return None
    if not args.mcp_bridge or not all(values):
        raise ri.Blocked("snapshot_requires_mcp_bridge_directory_file_and_token")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", args.expect_token):
        raise ri.Blocked("snapshot_token_invalid")
    files, _ = snapshot_input.capture(args.snapshot_dir)
    config = snapshot_input.worker_input(files, args.snapshot_file)
    if (files[args.snapshot_file].count(args.expect_token) != 1
            or sum(content.count(args.expect_token) for content in files.values()) != 1
            or any(args.expect_token in path for path in files)):
        raise ri.Blocked("snapshot_token_not_unique_in_target")
    config["expect_token"] = args.expect_token
    return config


def _e2_proposal(args):
    if args.e2_submit_denial and args.proposal_json is None:
        raise ri.Blocked("submit_denial_requires_proposal_json")
    try:
        return provider._e2_proposal(args)
    except BridgeError as exc:
        raise ri.Blocked(f"invalid_e2_proposal:{exc}") from exc


def _w_proposal(args, snapshot=None):
    proposal_json = getattr(args, "w_proposal_json", None)
    if any(getattr(args, key, False) for key in ("e3_stale", "lk_drop_local_receipt", "unknown_drop_reply", "pending_drop_result")):
        if getattr(args, "proposal_json", None) is not None:
            raise ri.Blocked("proposal_requires_submit_denial")
        return provider._w_options(args, snapshot)
    if not getattr(args, "w_submit", False):
        if proposal_json is not None or getattr(args, "w_channel_dir", None) is not None:
            raise ri.Blocked("w_options_require_w_submit")
        return None
    if (getattr(args, "e2_submit_denial", False) or not args.mcp_bridge
            or not args.w_channel_dir or not proposal_json):
        raise ri.Blocked("w_requires_mcp_bridge_channel_and_proposal")
    try:
        return w_channel.proposal_args(json.loads(proposal_json))
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise ri.Blocked(f"invalid_w_proposal:{exc}") from exc


class Launcher(iso.Launcher):
    control_limit = 16 * 1024 * 1024


def _prepare(args, stack, evidence, result, raw, deadline, received):
    if not args.allow_codex_provider_probe:
        raise ri.Blocked("explicit_allow_codex_provider_probe_required")
    if os.geteuid() == 0:
        raise ri.Blocked("unprivileged_host_user_required")
    u2 = getattr(args, "pending_drop_result", False)
    if u2 and (not args.mcp_bridge or any(getattr(args, mode, False) for mode in (
        "w_submit", "e2_submit_denial", "e3_stale", "e1_missing_input", "lk_drop_local_receipt",
        "unknown_drop_reply",
    ))):
        raise ri.Blocked("u2_requires_exclusive_mcp_bridge")
    if u2 and not args.empty_base_instructions:
        raise ri.Blocked("codex_u2_requires_empty_base_instructions")
    u1 = getattr(args, "unknown_drop_reply", False)
    if u1 and (not args.mcp_bridge or any(getattr(args, mode, False) for mode in (
        "w_submit", "e2_submit_denial", "e3_stale", "e1_missing_input", "lk_drop_local_receipt"
    ))):
        raise ri.Blocked("u1_requires_exclusive_mcp_bridge")
    if u1 and not args.empty_base_instructions:
        raise ri.Blocked("codex_u1_requires_empty_base_instructions")
    lk = getattr(args, "lk_drop_local_receipt", False)
    if lk and (not args.mcp_bridge or any(getattr(args, mode, False) for mode in (
        "w_submit", "e2_submit_denial", "e3_stale", "e1_missing_input"
    ))):
        raise ri.Blocked("lk_requires_exclusive_mcp_bridge")
    if lk and not args.empty_base_instructions:
        raise ri.Blocked("codex_lk_requires_empty_base_instructions")
    e1_proposal = provider._e1_proposal(args)
    if e1_proposal is not None and not args.empty_base_instructions:
        raise ri.Blocked("codex_e1_requires_empty_base_instructions")
    e3_stale = getattr(args, "e3_stale", False)
    if e3_stale and (getattr(args, "w_submit", False) or getattr(args, "e2_submit_denial", False)):
        raise ri.Blocked("e3_diagnostic_modes_are_exclusive")
    if e3_stale and not args.empty_base_instructions:
        raise ri.Blocked("codex_e3_requires_empty_base_instructions")
    extended_diagnostic = u2 or u1 or lk or getattr(args, "w_submit", False) or e3_stale or e1_proposal is not None
    if (
        not math.isfinite(args.deadline_seconds)
        or not CLEANUP_RESERVE < args.deadline_seconds <= (240 if extended_diagnostic else 150)
    ):
        raise ri.Blocked("deadline_out_of_range")
    profile = pc.LocalProviderProfile(
        host="127.0.0.1", port=PORTS["server"], model_alias=args.model_alias
    )
    if not (
        (8192 if u2 or u1 or lk or e3_stale or e1_proposal is not None else 128) <= args.ctx_size <= 32768
        and 1 <= args.threads <= 64
        and 0 <= args.seed <= 2**32 - 2
        and 1 <= args.max_tokens <= (1536 if extended_diagnostic else 512)
    ):
        raise ri.Blocked("profile_out_of_range")
    snapshot = _snapshot_options(args) if e3_stale or lk or u1 or u2 else None
    w_proposal = _w_proposal(args, snapshot)
    proposal = None if w_proposal is not None else _e2_proposal(args)
    if not (e3_stale or lk or u1 or u2):
        snapshot = _snapshot_options(args)
    assets = result.setdefault("assets", {})
    pins = {
        role: iso._pin(
            role,
            getattr(args, role),
            getattr(args, role + "_sha256"),
            deadline,
            received,
            stack,
            assets.setdefault(role, {}),
        )
        for role in TARGETS
    }
    server, model, codex = (pins[role][0] for role in TARGETS)
    mode = os.fstat(codex).st_mode
    if not mode & 0o111 or mode & 0o6000:
        raise ri.Blocked("codex_not_safe_executable")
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
    codex_stdlib, codex_mounts, vendor = harness._runtime("codex", codex, deadline, received, stack)
    if stdlib != codex_stdlib or any(
        server_mounts[key] != codex_mounts[key]
        for key in server_mounts.keys() & codex_mounts.keys()
    ):
        raise ri.Blocked("sandbox_runtime_mount_conflict")
    mounts = server_mounts | codex_mounts
    if vendor is None or "/usr/bin/codex" in mounts:
        raise ri.Blocked("codex_runtime_mount_invalid")
    bridge = args.mcp_bridge
    bundle, bundle_sha256 = harness._bundle(
        stack, evidence, files=BUNDLE + MCP_BUNDLE if bridge else BUNDLE
    )
    codex_usr = os.dup(codex)
    stack.callback(os.close, codex_usr)
    extra_binds = [(server, iso.SERVER), (model, iso.MODEL), (codex_usr, "/usr/bin/codex")]
    bridge_fd = None
    identities = {target: list(pins[role][1]) for role, target in TARGETS.items()}
    if bridge:
        bridge_path = ri.REPO / "tools/c1_equivalent/mcp_stdio.py"
        bridge_fd = os.open(bridge_path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        stack.callback(os.close, bridge_fd)
        bridge_stat = os.fstat(bridge_fd)
        if (not stat.S_ISREG(bridge_stat.st_mode) or bridge_stat.st_uid != os.geteuid()
                or bridge_stat.st_nlink != 1 or bridge_stat.st_mode & 0o6022
                or not bridge_stat.st_mode & 0o100 or not 0 < bridge_stat.st_size <= 16 * 1024):
            raise ri.Blocked("mcp_bridge_source_not_safe_executable")
        bridge_identity = ri._identity(bridge_stat)
        if len(os.pread(bridge_fd, bridge_stat.st_size + 1, 0)) != bridge_stat.st_size:
            raise ri.Blocked("mcp_bridge_source_changed")
        extra_binds.append((bridge_fd, mcp.BRIDGE))
        pins["mcp_bridge"] = (bridge_fd, bridge_identity)
        identities[mcp.BRIDGE] = list(bridge_identity)
    bridge_command = [mcp.BRIDGE, "--stdio", "--workspace", mcp.WORKSPACE,
                      "--state-dir", mcp.STATE]
    if proposal is not None:
        bridge_command.append(pc.E2_OPTION)
    if w_proposal is not None:
        bridge_command.append(pc.U2_OPTION if u2 else pc.U1_OPTION if u1 else pc.LK_OPTION if lk else
                              pc.E3_OPTION if e3_stale else pc.W_OPTION)
    if e1_proposal is not None:
        bridge_command.append(pc.E1_INPUT_OPTION)
    config_toml = pc.render_codex_config(
        profile, mcp_command=bridge_command if bridge else None,
        mcp_diagnostic=bridge, submit_denial=proposal is not None,
        w_submit=w_proposal is not None and not (e3_stale or lk or u1 or u2), e3_stale=e3_stale,
        e1_missing_input=e1_proposal is not None, lk_drop_local_receipt=lk, unknown_drop_reply=u1,
        pending_drop_result=u2,
    )
    raw["codex.config.toml"] = config_toml.encode()
    channel_fd = None
    evidence.publish("host-sentinel", os.urandom(32))
    config = {
        "kind": "codex",
        "env": _worker_env(bridge),
        "ports": PORTS,
        "alias": profile.model_alias,
        "empty_base_instructions": args.empty_base_instructions,
        "mcp_bridge": bridge,
        "snapshot": snapshot,
        "deadline": deadline,
        "provider_config": config_toml,
        "hidden": harness._hidden(evidence),
        "runtime_ro": ["/worker.zip", str(stdlib), str(harness.CODEX_RUNTIME), *sorted(mounts)]
        + (["/project", "/c1-tools", mcp.BRIDGE] if bridge else []),
        "host_namespaces": {
            key: os.stat(f"/proc/self/ns/{entry}").st_ino
            for key, entry in isolation.PROC_NS_NAMES.items()
        },
        "asset_identities": {
            **identities,
            "/usr/bin/codex": list(pins["codex"][1]),
        },
        "argv": {
            "server": li.build_server_argv(inference)
            + ["--jinja", "--no-ui-mcp-proxy", "--n-predict", str(args.max_tokens)],
            "codex": [CODEX, "app-server", "--listen", f"ws://127.0.0.1:{PORTS['codex']}"],
        },
    }
    if proposal is not None:
        config["e2_proposal"] = proposal
    if e1_proposal is not None:
        config["e1_proposal"] = e1_proposal
    if w_proposal is not None:
        config["w_proposal"] = w_proposal
        if e3_stale:
            config["e3_stale"] = True
            config["env"][pc.E3_AUTH_ENV] = "1"
        if lk:
            config["lk_drop_local_receipt"] = True
        if u1:
            config["unknown_drop_reply"] = True
        if u2:
            config["pending_drop_result"] = True
        config["w_channel_dir"] = w_channel.MOUNT
        channel_fd = (w_channel.open_channel(args.w_channel_dir) if e3_stale or lk or u1 or u2 else
                      os.open(args.w_channel_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW))
        stack.callback(os.close, channel_fd)
        extra_binds.append((channel_fd, w_channel.MOUNT))
        config["runtime_ro"].append(w_channel.MOUNT)
    argv = harness._command(
        config,
        codex,
        bundle,
        (stdlib, mounts, vendor),
        extra_binds=extra_binds,
        private_workspace=bridge,
        worker="_isolated_codex_provider_worker",
    )
    raw["launch.json"] = ri._json(
        {
            "launcher_argv": argv,
            "launcher_env_allowlist": ri.ENV,
            "config": config,
            "worker_bundle_sha256": bundle_sha256,
            "private_storage": "namespace_tmpfs_only",
        }
    )
    fds = (server, model, codex, codex_usr, vendor, bundle)
    if bridge_fd is not None:
        fds += (bridge_fd,)
    if channel_fd is not None:
        fds += (channel_fd,)
    return config, argv, fds, pins


def _decode(data, raw, result):
    events = result.setdefault("events", {})
    for line in data.splitlines():
        try:
            row = json.loads(line)
            kind = row["event"]
            if kind == "artifact":
                name = row["name"]
                if not ARTIFACT.fullmatch(name) or name in raw:
                    raise Failed("invalid_or_duplicate_worker_artifact")
                raw[name] = base64.b64decode(row["base64"], validate=True)
            else:
                events.setdefault(kind, []).append(row)
        except (ValueError, KeyError, TypeError) as exc:
            raise Failed(f"invalid_worker_event:{exc}") from exc
    for kind in (
        "isolation",
        "cleanup",
        "initialize",
        "thread",
        "turn",
        "assistant",
        "observed",
        "error",
    ):
        rows = events.get(kind, [])
        if len(rows) > 1:
            raise Failed(f"duplicate_worker_event:{kind}")
        if rows:
            result[kind] = rows[0].get("facts", rows[0])
    for row in events.get("response", []):
        try:
            row["body_json"] = json.loads(raw.get(f"{row['label']}.body.bin", b""))
        except (ValueError, UnicodeError):
            pass


def _mcp_facts(raw, result, snapshot=None, *, proposal=None, w_proposal=None, e3_stale=False,
               e1_proposal=None, lk_drop_local_receipt=False, unknown_drop_reply=False, pending_drop_result=False):
    facts = {"initialize": "BLOCKED", "tools_list": "BLOCKED", "tools": [],
             "tool_call": "BLOCKED", "calls": [], "processes": [],
             "reason": "mcp_bridge_not_observed"}
    e2 = proposal is not None
    w = w_proposal is not None
    e1 = e1_proposal is not None
    lk = lk_drop_local_receipt
    u1 = unknown_drop_reply
    u2 = pending_drop_result
    unknown_reply = lk or u1 or u2
    mode = "u2" if u2 else "u1" if u1 else "lk"
    strict = e1 or e2 or w or u1 or u2
    denial_ok = False
    if u2:
        facts.update(u2_pending_verified=False, provider_proposal_count=0)
    if e1:
        facts.update(submit_calls=0, missing_input_verified=False, expected_proposal=e1_proposal)
    if e2:
        facts.update(submit_calls=0, submit_denial_verified=False, expected_proposal=proposal)
    if w:
        facts.update(submit_calls=0, submit_verified=False, expected_proposal=w_proposal)
    if e3_stale or unknown_reply:
        facts["snapshot_read_verified"] = False
        if (not w or e2 or e1 or (sum((e3_stale, lk, u1, u2)) > 1) or snapshot is None
                or snapshot.get("target") != w_channel.TARGET):
            constraint_mode = mode if unknown_reply else "e3"
            facts["reason"] = f"{constraint_mode}_requires_pinned_snapshot_and_proposal"
            return facts
    w_calls = []
    w_read_pid = None
    unknown_list_requested = False
    skipped = {}
    for tool_type in re.findall(
        rb"unsupported Responses tool type '([^']+)' skipped", raw.get("server.stderr.bin", b"")
    ):
        key = tool_type.decode("ascii", "replace")
        skipped[key] = skipped.get(key, 0) + 1
    facts["server_skipped_tool_types"] = dict(sorted(skipped.items()))
    codex_pid = next((r["pid"] for r in result.get("events", {}).get("process", [])
                      if r.get("role") == "codex"), None)
    for name, data in sorted(raw.items()):
        if not name.startswith("bridge-"):
            continue
        try:
            process, *rows = [json.loads(line) for line in data.splitlines()]
            pid = process["pid"]
            if (type(pid) is not int or process.get("ppid") != codex_pid
                    or (strict and type(codex_pid) is not int) or name != f"bridge-{pid}.jsonl"):
                raise ValueError("mcp_process_not_bound_to_codex")
            if u2 and facts["processes"]:
                raise ValueError("u2_multiple_mcp_processes")
            facts["processes"].append(process)
            pending, initialized, ready, listed = {}, False, False, False
            methods = []
            discover_seen = False
            for row in rows:
                wire = base64.b64decode(row["base64"], validate=True)
                frame = _strict_json(wire) if strict else json.loads(wire)
                if frame.get("jsonrpc") != "2.0" or not wire.endswith(b"\n"):
                    raise ValueError("mcp_invalid_frame")
                rpc_id = frame.get("id")
                if row["direction"] == "request":
                    method = frame.get("method")
                    if u1 or u2:
                        # Codex may issue a startup discovery request before MCP initialize.
                        if method != "server/discover" or methods or (u2 and discover_seen):
                            expected = ("initialize", "notifications/initialized", "tools/list",
                                        "tools/call", "tools/call")
                            methods.append(method)
                            if (methods != list(expected[:len(methods)]) or pending
                                    or (rpc_id is None) != (method == "notifications/initialized")
                                    or (method == "notifications/initialized" and not initialized)):
                                raise ValueError(f"{mode}_mcp_request_sequence_invalid")
                        else:
                            discover_seen = True
                    if unknown_reply and method == "tools/list":
                        if not ready or unknown_list_requested or rpc_id is None:
                            raise ValueError(f"{mode}_tools_list_sequence_invalid")
                        unknown_list_requested = True
                    if e1 and method == "tools/call":
                        facts["submit_calls"] += 1
                        if not listed or rpc_id is None or facts["submit_calls"] != 1:
                            raise ValueError("e1_submit_call_sequence_invalid")
                        params = frame["params"]
                        if (params["name"] != "submit_request"
                                or e1_input.encode(params["arguments"]) != e1_input.encode(e1_proposal)):
                            raise ValueError("e1_submit_arguments_or_tool_mismatch")
                    if w and method == "tools/call":
                        if unknown_reply:
                            params = frame["params"]
                            if (set(frame) != {"jsonrpc", "id", "method", "params"}
                                    or set(params) - {"_meta"} != {"name", "arguments"}
                                    or not isinstance(params.get("_meta", {}), dict)):
                                raise ValueError(f"{mode}_tool_call_shape_invalid")
                        name_value = frame.get("params", {}).get("name")
                        w_calls.append(name_value)
                        facts["submit_calls"] = w_calls.count("submit_request")
                        if (w_calls not in (["read_file"], ["read_file", "submit_request"])
                                or not listed or rpc_id is None):
                            raise ValueError("w_call_sequence_invalid")
                        if len(w_calls) == 2 and w_read_pid != pid:
                            raise ValueError("w_call_sequence_invalid")
                    if e2 and method == "tools/call":
                        if frame.get("params", {}).get("name") != "submit_request":
                            raise ValueError("e2_unexpected_tool_call")
                        facts["submit_calls"] += 1
                        if not listed or rpc_id is None or facts["submit_calls"] != 1:
                            raise ValueError("e2_submit_call_sequence_invalid")
                    if rpc_id is None:
                        if method == "notifications/initialized":
                            ready = initialized if strict else facts["initialize"] == "PASS"
                    else:
                        if strict and rpc_id in pending:
                            raise ValueError("mcp_duplicate_pending_request")
                        pending[rpc_id] = (frame, wire)
                    continue
                if strict and row["direction"] != "response":
                    raise ValueError("mcp_invalid_direction")
                pending_item = pending.pop(rpc_id, None)
                if pending_item is None:
                    raise ValueError("mcp_unmatched_response")
                request, request_wire = pending_item
                method, payload = request.get("method"), frame.get("result", {})
                if (e1 or unknown_reply) and method in ("initialize", "tools/list") and set(frame) != {"jsonrpc", "id", "result"}:
                    raise ValueError(f"{mode}_mcp_setup_result_invalid" if unknown_reply else "e1_mcp_setup_result_invalid")
                if u2 and method == "server/discover":
                    if (set(frame) != {"jsonrpc", "id", "error"} or frame["error"] != {
                        "code": -32601, "message": "unknown method: server/discover",
                    }):
                        raise ValueError("u2_discovery_reply_invalid")
                    continue
                if method == "initialize" and payload.get("serverInfo", {}).get("name") == mcp.SERVER_NAME:
                    initialized = True
                    facts.update(initialize="PASS", protocol_version=payload.get("protocolVersion"))
                elif method == "tools/list" and ready:
                    if unknown_reply and set(payload) != {"tools"}:
                        raise ValueError(f"{mode}_tools_list_result_invalid")
                    names = [tool.get("name") for tool in payload.get("tools", [])]
                    expected_tools = (("submit_request",) if e1 else ("read_file", "submit_request") if w else
                                      mcp_server.TOOL_NAMES if e2 else mcp.TOOLS)
                    if u2:
                        tools = mcp_server._tool_definitions(submit_denial=True)[1:]
                        tools[-1].update(description="Request an authorized synthetic snapshot commit from the host caller.",
                                         annotations={"readOnlyHint": False})
                        if ri._json(payload["tools"]) != ri._json(tools):
                            raise ValueError("u2_tool_definitions_mismatch")
                    if tuple(names) != expected_tools:
                        raise ValueError("mcp_tools_mismatch")
                    listed = True
                    facts.update(tools_list="PASS", tools=names)
                elif method == "tools/call" and (listed or snapshot is not None):
                    params = request.get("params", {})
                    binding = tool_receiver.ToolBinding("c1-codex-diagnostic", "stdio-mcp", str(pid))
                    receiver = tool_receiver.ToolReceiver(binding, max_frame_bytes=mcp.MAX_FRAME)
                    call_receipt = receiver.record_call("call", request_wire, binding=binding, expected_receipt_id="reply")
                    reply_receipt = receiver.record_reply("call", wire, binding=binding, receipt_id="reply")
                    if not receiver.verify_receipt(call_receipt) or not receiver.verify_receipt(reply_receipt):
                        raise ValueError("mcp_receiver_receipt_invalid")
                    facts["calls"].append({"pid": pid, "rpc_id": rpc_id, "name": params.get("name"),
                                              "arguments": params.get("arguments"), "result": payload,
                                              "call_receipt": call_receipt.to_dict(),
                                              "reply_receipt": reply_receipt.to_dict()})
                    if e1:
                        facts["calls"][-1]["error"] = frame.get("error")
                        if (set(frame) != {"jsonrpc", "id", "error"}
                                or e1_input.encode(frame["error"]) != e1_input.encode(e1_input.ERROR)):
                            raise ValueError("e1_missing_input_error_mismatch")
                        continue
                    if w:
                        if unknown_reply and set(frame) != {"jsonrpc", "id", "result"}:
                            raise ValueError(f"{mode}_tool_result_shape_invalid")
                        name_value = params.get("name")
                        contents = payload.get("structuredContent")
                        files = snapshot["files"] if snapshot is not None else mcp.FIXTURE
                        path = snapshot["target"] if snapshot is not None else w_channel.TARGET
                        if name_value == "read_file":
                            expected_read = w_channel.read_result(files[path])
                            expected_reply = mcp_server._tool_result(expected_read)
                            if (params.get("arguments") != {"path": path} or "error" in frame
                                    or payload != expected_reply
                                    or ((e3_stale or unknown_reply) and ri._json(payload) != ri._json(expected_reply))):
                                raise ValueError("w_read_reply_mismatch")
                            facts["snapshot_read_verified"] = True
                            w_read_pid = pid
                            continue
                        if name_value == "submit_request":
                            if w_calls != ["read_file", "submit_request"] or w_read_pid != pid:
                                raise ValueError("w_call_sequence_invalid")
                            if ri._json(params.get("arguments")) != ri._json(w_proposal):
                                raise ValueError("w_submit_proposal_mismatch")
                            if unknown_reply:
                                expected_content = w_channel.U2_PENDING if u2 else w_channel.UNKNOWN
                                expected_unknown = mcp_server._tool_result(expected_content, is_error=True)
                                if ri._json(payload) != ri._json(expected_unknown):
                                    raise ValueError(f"{mode}_unknown_receipt_invalid")
                                facts["submit_receipt"] = contents
                                continue
                            verify = w_channel.stale_rejected if e3_stale else w_channel.success
                            if (payload.get("isError") is not e3_stale or "error" in frame
                                    or not verify(contents, w_proposal)
                                    or payload != mcp_server._tool_result(contents, is_error=e3_stale)):
                                raise ValueError("e3_stale_receipt_invalid" if e3_stale else "w_commit_receipt_invalid")
                            facts["submit_receipt"] = contents
                            continue
                        raise ValueError("w_unexpected_tool_call")
                    if e2:
                        if ri._json(params.get("arguments")) != ri._json(proposal):
                            raise ValueError("e2_submit_proposal_mismatch")
                        expected_denial = mcp_server.submit_denial_payload(proposal["request_id"])
                        if (payload.get("isError") is not True or "error" in frame
                                or ri._json(payload.get("structuredContent")) != ri._json(expected_denial)):
                            raise ValueError("e2_submit_denial_result_mismatch")
                        denial_ok = True
                        continue
                    files = snapshot["files"] if snapshot is not None else mcp.FIXTURE
                    expected = {"tool": "list_files", "path": ".", "files": sorted(files),
                                "count": len(files)}
                    if (params.get("name") == "list_files" and params.get("arguments") == {"path": "."}
                            and payload.get("isError") is False
                            and payload.get("structuredContent") == expected):
                        facts["tool_call"] = "PASS"
                    if snapshot is not None and params.get("name") == "read_file":
                        path = snapshot["target"]
                        content = files[path]
                        data = content.encode("utf-8")
                        expected_read = {"tool": "read_file", "path": path,
                                         "content": content, "size": len(data),
                                         "sha256": hashlib.sha256(data).hexdigest()}
                        if (params.get("arguments") == {"path": path}
                                and payload.get("isError") is False
                                and payload.get("structuredContent") == expected_read):
                            facts["tool_call"] = "PASS"
                            facts["snapshot_read_verified"] = True
            if (u1 or u2) and pending:
                raise ValueError(f"{mode}_mcp_response_missing")
            if (e1 or unknown_reply) and any(frame.get("method") == "tools/call" for frame, _ in pending.values()):
                raise ValueError(f"{mode}_tool_response_missing" if unknown_reply else "e1_tool_response_missing")
        except (ValueError, TypeError, KeyError, AttributeError, IndexError, WireError) as exc:
            facts["reason"] = f"mcp_trace_invalid:{exc}"
            return facts
    if e1:
        verified = facts["submit_calls"] == len(facts["calls"]) == 1
        facts.update(missing_input_verified=verified, tool_call="PASS" if verified else "BLOCKED",
                     reason=None if verified else "e1_missing_input_rejection_not_observed")
        return facts
    if w:
        facts["submit_verified"] = w_calls == ["read_file", "submit_request"] and "submit_receipt" in facts
        if u2 and facts["submit_verified"]:
            # The U2 bridge only produces this exact result after one canonical pending packet and EOF.
            facts.update(u2_pending_verified=True, provider_proposal_count=1,
                         authorization_count=0, cli_dispatch_count=0)
        facts["tool_call"] = "PASS" if facts["submit_verified"] else "BLOCKED"
        facts["reason"] = (None if facts["submit_verified"] else
                           f"{mode}_unknown_submit_not_observed" if unknown_reply else
                           "e3_stale_submit_not_observed" if e3_stale else "w_submit_not_observed")
        return facts
    if e2:
        facts["submit_denial_verified"] = facts["submit_calls"] == 1 and denial_ok
        if facts["submit_denial_verified"]:
            facts.update(tool_call="PASS", reason=None)
        else:
            facts["reason"] = "e2_submit_denial_not_observed"
        return facts
    if snapshot is not None:
        facts.setdefault("snapshot_read_verified", False)
    facts["reason"] = None if facts["tool_call"] == "PASS" else (
        "mcp_tool_call_or_expected_reply_not_observed" if facts["tools_list"] == "PASS" else
        "mcp_tools_list_not_observed" if facts["initialize"] == "PASS" else
        "mcp_initialize_not_observed" if facts["processes"] else "mcp_bridge_not_observed")
    return facts


def _assess(config, raw, result, issue):
    proposal = config.get("e2_proposal")
    w_proposal = config.get("w_proposal")
    e3_stale = config.get("e3_stale", False)
    e1_proposal = config.get("e1_proposal")
    lk = config.get("lk_drop_local_receipt", False)
    u1 = config.get("unknown_drop_reply", False)
    u2 = config.get("pending_drop_result", False)
    mode = "u2" if u2 else "u1" if u1 else "lk"
    if config.get("mcp_bridge"):
        result["mcp"] = _mcp_facts(raw, result, config.get("snapshot"), proposal=proposal,
                                   w_proposal=w_proposal, e3_stale=e3_stale, e1_proposal=e1_proposal,
                                   lk_drop_local_receipt=lk, unknown_drop_reply=u1, pending_drop_result=u2)
    if e1_proposal is not None:
        result["assistant_missing_input_verified"] = False
    if proposal is not None:
        result["assistant_denial_verified"] = False
    if lk or u1 or u2:
        result["assistant_unknown_verified"] = False
        setups = result.get("events", {}).get("mcp_setup", [])
        mounted = (len(setups) == 1 and setups[0].get("facts", {}).get("host_channel_mounted") is True
                   and w_channel.MOUNT in config.get("runtime_ro", ())
                   and config.get("w_channel_dir") == w_channel.MOUNT)
        result["mcp"]["host_channel_mounted"] = result["host_channel_mounted"] = mounted
    elif e3_stale:
        result["assistant_stale_rejection_verified"] = False
    elif w_proposal is not None:
        result["assistant_commit_verified"] = False
    provider._check_cleanup(result, raw)
    if (e1_proposal is not None or lk or u1 or u2) and (result["mcp"]["reason"] or "").startswith("mcp_trace_invalid:"):
        raise Failed(result["mcp"]["reason"])
    if issue is not None:
        raise ri.Blocked(str(issue))
    if error := result.get("error"):
        error_reason = error["reason"]
        if error_reason in ("codex_assistant_output_not_ok", "codex_e1_unexpected_native_tool_sequence",
                            "codex_lk_unexpected_native_tool_sequence", "codex_lk_assistant_unknown_not_exact",
                            "codex_u1_unexpected_native_tool_sequence", "codex_u1_assistant_unknown_not_exact",
                            "codex_u2_unexpected_native_tool_sequence", "codex_u2_assistant_unknown_not_exact"):
            raise Failed(error_reason)
        raise ri.Blocked(error_reason)
    if result["launcher_cleanup"].get("returncode") != 0:
        raise ri.Blocked("sandbox_setup_or_worker_failed")
    if not result.get("isolation") or not isolation_ok(result["isolation"], config):
        raise ri.Blocked("sandbox_attestation_missing_or_invalid")
    if config.get("mcp_bridge") and result["mcp"]["tool_call"] != "PASS":
        raise ri.Blocked(result["mcp"]["reason"] or "mcp_tool_call_not_observed")
    if not result.get("observed") or set(result.get("cleanup", {}).get("roles", {})) != set(PORTS):
        raise Failed("probe_observation_missing")
    events = result["events"]
    listeners = [(row["role"], row["host"], row["port"]) for row in events.get("listening", [])]
    if sorted(listeners) != [(role, "127.0.0.1", port) for role, port in sorted(PORTS.items())]:
        raise Failed("listener_evidence_missing")
    requests, responses = events.get("request", []), events.get("response", [])
    labels = [row["label"] for row in requests]
    if (
        len(labels) < 2
        or labels[-1] != "models"
        or labels[:-1] != [f"health-{i:02}" for i in range(len(labels) - 1)]
        or labels != [row["label"] for row in responses if row.get("complete") is True]
        or len(requests) != len(responses)
    ):
        raise Failed("http_evidence_missing")
    provider._check_wire(requests, responses, raw)
    for req, response in zip(requests, responses, strict=True):
        label = req["label"]
        path = "/v1/models" if label == "models" else "/health"
        if (req["method"], req["path"], req["role"]) != ("GET", path, "server"):
            raise Failed("http_probe_route_invalid")
        if label in labels[-2:]:
            try:
                preliminary(
                    path.rsplit("/", 1)[-1], response["status"], raw[f"{label}.body.bin"], config
                )
            except (ProbeError, ValueError) as exc:
                raise Failed("http_readiness_evidence_invalid") from exc
        elif response["status"] != 503:
            raise Failed("http_readiness_retry_invalid")
    thread, turn, answer = (result.get(key, {}) for key in ("thread", "turn", "assistant"))
    if (
        not result.get("initialize", {}).get("user_agent")
        or not raw.get("ws.tx.bin")
        or not raw.get("ws.rx.bin")
        or thread.get("model") != config["alias"]
        or thread.get("provider") != "local"
        or (not config.get("mcp_bridge") and answer.get("output") != "OK")
        or (e1_proposal is None and proposal is None and w_proposal is None and config.get("mcp_bridge")
            and config.get("snapshot") is None and "molt-c1-marker.txt" not in answer.get("output", ""))
        or (e1_proposal is None and proposal is None and w_proposal is None and config.get("snapshot") is not None
            and config["snapshot"]["expect_token"] not in answer.get("output", ""))
        or thread.get("thread_id") != turn.get("thread_id")
        or thread.get("thread_id") != answer.get("thread_id")
        or turn.get("turn_id") != answer.get("turn_id")
    ):
        raise Failed("codex_wire_or_identity_evidence_invalid")
    try:
        for key in ("thread_id", "turn_id", "message_id", "user_message_id"):
            checked_id(answer.get(key))
    except ProbeError as exc:
        raise Failed("codex_identity_evidence_missing") from exc
    if proposal is not None:
        result["assistant_denial_verified"] = provider._is_denial_reply(answer.get("output"))
        if not result["assistant_denial_verified"]:
            raise Failed("codex_assistant_denial_not_observed")
    if e1_proposal is not None:
        result["assistant_missing_input_verified"] = answer.get("output") == e1_input.FINAL
        setups = result.get("events", {}).get("mcp_setup", [])
        if (len(setups) != 1 or setups[0].get("facts", {}).get("host_channel_mounted") is not False
                or w_channel.MOUNT in config.get("runtime_ro", ()) or config.get("w_channel_dir") is not None):
            raise Failed("e1_host_channel_absence_unverified")
        result.update(authorization_count=0, cli_dispatch_count=0, host_channel_mounted=False)
        if not result["assistant_missing_input_verified"]:
            raise Failed("codex_assistant_missing_input_rejection_not_observed")
    elif lk or u1 or u2:
        if not result["host_channel_mounted"]:
            raise Failed(f"{mode}_host_channel_mount_unverified")
        result["assistant_unknown_verified"] = answer.get("output") == w_channel.LK_FINAL
        if not result["assistant_unknown_verified"]:
            raise Failed(f"codex_{mode}_assistant_unknown_not_exact")
        if u2:
            result.update({key: result["mcp"][key] for key in (
                "provider_proposal_count", "u2_pending_verified", "authorization_count", "cli_dispatch_count",
                "submit_calls", "submit_verified", "snapshot_read_verified",
            )})
    elif e3_stale:
        output = answer.get("output")
        result["assistant_stale_rejection_verified"] = (
            isinstance(output, str) and output.strip() == w_channel.STALE_FINAL
        )
        if not result["assistant_stale_rejection_verified"]:
            raise Failed("codex_assistant_stale_rejection_not_observed")
    elif w_proposal is not None:
        receipt = (result.get("mcp") or {}).get("submit_receipt")
        output = answer.get("output")
        receipt_id = receipt.get("receipt_id") if isinstance(receipt, dict) else None
        result["assistant_commit_verified"] = (
            isinstance(receipt_id, str) and isinstance(output, str)
            and ("Submission committed: " + receipt_id) in output
        )
        if not result["assistant_commit_verified"]:
            raise Failed("codex_assistant_commit_not_observed")
    if config.get("mcp_bridge") and result["mcp"]["tool_call"] != "PASS":
        raise ri.Blocked(result["mcp"]["reason"] or "mcp_tool_call_not_observed")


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
            try:
                if launcher.proc is not None:
                    result["launcher_cleanup"] = launcher.cleanup()
            finally:
                raw["sandbox.events.jsonl"] = bytes(launcher.data["stdout"])
                raw["sandbox.stderr.bin"] = bytes(launcher.data["stderr"])
                result["launcher_byte_counts"] = launcher.counts
    if launcher.proc is None:
        raise ri.Blocked(f"sandbox_launch_failed:{issue}")
    if not result["launcher_cleanup"]["ok"]:
        raise Failed("launcher_cleanup_unconfirmed")
    if (
        launcher.counts["stdout"] > launcher.control_limit
        or launcher.counts["stderr"] > ri.STREAM_LIMIT
    ):
        raise Failed("sandbox_stream_incomplete")
    _decode(raw["sandbox.events.jsonl"], raw, result)
    for role, (fd, identity) in pins.items():
        if ri._identity(os.fstat(fd)) != identity:
            raise Failed(f"{role}_changed_during_run")
    _assess(config, raw, result, issue)
    ri._remaining(started + args.deadline_seconds, received)


def _parser():
    parser = ri.Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--allow-codex-provider-probe", action="store_true")
    parser.add_argument(
        "--empty-base-instructions",
        action="store_true",
        help="send empty Codex base instructions for a minimal single-turn diagnostic",
    )
    parser.add_argument("--mcp-bridge", action="store_true", help="enable read-only MCP bridge diagnostic")
    parser.add_argument("--snapshot-dir")
    parser.add_argument("--snapshot-file")
    parser.add_argument("--expect-token")
    parser.add_argument("--e2-submit-denial", action="store_true")
    parser.add_argument("--proposal-json")
    parser.add_argument(pc.E1_INPUT_OPTION, action="store_true")
    parser.add_argument("--e1-proposal-json")
    parser.add_argument("--w-submit", action="store_true")
    parser.add_argument("--e3-stale", action="store_true")
    parser.add_argument(pc.LK_OPTION, action="store_true")
    parser.add_argument(pc.U1_OPTION, action="store_true")
    parser.add_argument(pc.U2_OPTION, action="store_true")
    parser.add_argument("--w-channel-dir")
    parser.add_argument("--w-proposal-json")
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


def _next_step(reason):
    if "cleanup" in reason:
        return (
            "Inspect lifecycle.json and confirm namespace and launcher teardown before another run."
        )
    if any(word in reason for word in ("sha256", "regular", "absolute", "allow")):
        return "Supply explicit CLI authorization and independently verify the three pinned files."
    if any(word in reason for word in ("sandbox", "runtime", "unprivileged")):
        return "Inspect sandbox.stderr.bin and the namespace/runtime requirements before retrying."
    if reason.startswith(("health", "models", "server")):
        return "Inspect llama-server logs and raw HTTP readiness replies for the pinned model."
    return (
        "Inspect raw WS bytes and both service logs for config/authentication, model catalog, "
        "Responses compatibility, and the observed terminal reply before retrying."
    )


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
                base_instructions_mode="empty" if args.empty_base_instructions else "default",
                mcp_bridge_mode=bool(args.mcp_bridge), diagnostic=True, formal=False,
                e2_submit_denial_mode=args.e2_submit_denial,
            )
            if args.e3_stale:
                result["e3_stale_mode"] = True
            if args.pending_drop_result:
                result["pending_drop_result_mode"] = True
            if args.unknown_drop_reply:
                result["unknown_drop_reply_mode"] = True
            if args.lk_drop_local_receipt:
                result["lk_drop_local_receipt_mode"] = True
            if args.e1_missing_input:
                result["e1_missing_input_mode"] = True
            if args.empty_base_instructions:
                result["base_instructions_limitation"] = EMPTY_BASE_LIMITATION
            _run(args, stack, evidence, result, raw, received, started)
            if args.mcp_bridge and result.get("mcp", {}).get("tool_call") != "PASS":
                raise ri.Blocked(result.get("mcp", {}).get("reason") or "mcp_tool_call_not_observed")
            reason = (
                "isolated_codex_mcp_u2_pending_unknown_observed" if args.pending_drop_result else
                "isolated_codex_mcp_u1_unknown_observed" if args.unknown_drop_reply else
                "isolated_codex_mcp_lk_unknown_observed" if args.lk_drop_local_receipt else
                "isolated_codex_mcp_missing_input_observed" if args.e1_missing_input else
                "isolated_codex_mcp_e3_stale_conflict_observed" if args.e3_stale else
                "isolated_codex_mcp_submit_denial_observed" if args.e2_submit_denial else
                "isolated_codex_mcp_tool_reply_observed" if args.mcp_bridge else
                "isolated_codex_responses_reply_observed"
            )
            result.update(verdict="PASS", reason=reason)
        except (Failed, harness.Failed) as exc:
            result.update(verdict="FAIL", reason=str(exc))
        except (ri.Blocked, OSError, subprocess.TimeoutExpired) as exc:
            result.update(reason=str(exc))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            result.update(reason=f"invalid_input_or_evidence:{exc}")
        if result["verdict"] != "PASS":
            result["next_step"] = _next_step(result["reason"])
        result["finished_at"] = ri._now()
        if evidence is not None:
            try:
                raw["lifecycle.json"] = ri._json(
                    {
                        key: result.get(key)
                        for key in ("events", "cleanup", "launcher_cleanup", "launcher_byte_counts")
                    }
                )
                result["raw_files"] = {
                    f"raw/{name}": evidence.publish(name, data, raw=True)
                    for name, data in sorted(raw.items())
                }
                limitation = result.get("base_instructions_limitation")
                limitation_note = f"{limitation}\n\n" if limitation else ""
                evidence.publish(
                    "SUMMARY.md",
                    (
                        "# Isolated Codex Responses provider diagnostic\n\n"
                        f"Verdict **{result['verdict']}**\n\n"
                        f"Reason {json.dumps(result['reason'], ensure_ascii=True)}\n\n"
                        f"{result.get('next_step', 'Exact assistant output observed.')}\n\n"
                        f"base_instructions_mode={result['base_instructions_mode']}\n\n"
                        f"{limitation_note}"
                        "diagnostic=true, formal=false, synthetic=true\n"
                    ).encode(),
                )
                evidence.publish("RESULT.json", ri._json(result))
                evidence.verify()
            except (OSError, ValueError) as exc:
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
