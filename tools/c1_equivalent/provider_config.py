"""Pure rendering for private C-1 harness configs. No process or file access."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass

_SYNTHETIC_KEY = "c1-synthetic-placeholder"
_BRIDGE = "c1_bridge"
_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_PATH_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
_BASE_URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1")
_PATH_OPTIONS = {"--workspace", "--socket", "--state-dir"}
W_OPTION = "--w-submit"
W_AUTH_ENV = "MOLT_C1_MCP_W_DIAGNOSTIC"
E2_OPTION = "--e2-submit-denial"
E2_AUTH_ENV = "MOLT_C1_MCP_SUBMIT_DENIAL_DIAGNOSTIC"
U1_OPTION = "--unknown-drop-reply"
U1_AUTH_ENV = "MOLT_C1_MCP_UNKNOWN_DIAGNOSTIC"
U2_OPTION = "--pending-drop-result"
U2_AUTH_ENV = "MOLT_C1_MCP_U2_DIAGNOSTIC"
LK_OPTION = "--lk-drop-local-receipt"
LK_AUTH_ENV = "MOLT_C1_MCP_LK_DIAGNOSTIC"
E3_OPTION = "--e3-stale"
E3_AUTH_ENV = "MOLT_C1_MCP_E3_DIAGNOSTIC"
E1_INPUT_OPTION = "--e1-missing-input"
E1_INPUT_AUTH_ENV = "MOLT_C1_MCP_E1_INPUT_DIAGNOSTIC"
_E2_COMMAND = ["/c1-tools/mcp_stdio", "--stdio", "--workspace", "/workspace",
               "--state-dir", "/workspace/mcp-state", E2_OPTION]

_W_COMMAND = [*_E2_COMMAND[:-1], W_OPTION]
_U1_COMMAND = [*_E2_COMMAND[:-1], U1_OPTION]
_U2_COMMAND = [*_E2_COMMAND[:-1], U2_OPTION]
_LK_COMMAND = [*_E2_COMMAND[:-1], LK_OPTION]
_E3_COMMAND = [*_E2_COMMAND[:-1], E3_OPTION]
_E1_INPUT_COMMAND = [*_E2_COMMAND[:-1], E1_INPUT_OPTION]


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalProviderProfile:
    """Accept a loopback address, a single model ID and one optional literal placeholder."""

    host: str
    port: int
    model_alias: str
    api_key: str | None = None

    def __post_init__(self) -> None:
        if type(self.host) is not str or self.host != "127.0.0.1":
            raise ValueError("host must be 127.0.0.1")
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("port must be an integer in 1..65535")
        if (
            type(self.model_alias) is not str
            or not _ALIAS.fullmatch(self.model_alias)
            or ".." in self.model_alias
            or self.model_alias.lower().startswith(("sk-", "ghp_", "github_pat_", "xoxb-"))
        ):
            raise ValueError("model_alias must be a simple model ID")
        if self.api_key is not None and (
            type(self.api_key) is not str or self.api_key != _SYNTHETIC_KEY
        ):
            raise ValueError("api_key must be omitted or the C-1 synthetic placeholder")

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}/v1"


def _role_path(value: str, root: str, *, allow_root: bool = False) -> str:
    if type(value) is str and len(value) <= 256 and ".." not in value:
        if allow_root and value == root:
            return value
        if value.startswith(root + "/") and all(
            _PATH_PART.fullmatch(part) for part in value[len(root) + 1 :].split("/")
        ):
            return value
    raise ValueError("expected a canonical absolute path inside the designated role mount")


def _mcp_argv(
    command: Sequence[str] | None, workspace: str | None = None, *, submit_denial: bool = False, w_submit: bool = False,
    e3_stale: bool = False, e1_missing_input: bool = False, lk_drop_local_receipt: bool = False,
    unknown_drop_reply: bool = False,
    pending_drop_result: bool = False,
) -> list[str] | None:
    if workspace is not None:
        _role_path(workspace, "/workspace", allow_root=True)
    if command is None:
        return None
    if not isinstance(command, Sequence) or isinstance(command, (str, bytes, bytearray)):
        raise ValueError("MCP command must be an argv sequence")
    if not 1 <= len(command) <= 8:
        raise ValueError("MCP command must contain 1..8 elements")
    argv = list(command)
    _role_path(argv[0], "/c1-tools")
    seen = set()
    index = 1
    while index < len(argv):
        option = argv[index]
        if type(option) is not str or option in seen:
            raise ValueError("invalid or repeated MCP option")
        seen.add(option)
        index += 1
        if option == "--stdio" or option in (
            E2_OPTION if submit_denial else None, W_OPTION if w_submit else None, E3_OPTION if e3_stale else None,
            U1_OPTION if unknown_drop_reply else None, U2_OPTION if pending_drop_result else None,
            E1_INPUT_OPTION if e1_missing_input else None, LK_OPTION if lk_drop_local_receipt else None,
        ):
            continue
        if option not in _PATH_OPTIONS or index >= len(argv):
            raise ValueError("MCP arguments must use the approved options")
        path = _role_path(argv[index], "/workspace", allow_root=option == "--workspace")
        if workspace is not None and (
            (option == "--workspace" and path != workspace)
            or (option != "--workspace" and not path.startswith(workspace + "/"))
        ):
            raise ValueError("MCP path does not match the private workspace")
        index += 1
    return argv


def render_opencode_config(
    profile: LocalProviderProfile,
    *,
    mcp_command: Sequence[str] | None = None,
    workspace: str | None = None,
    tool_call: bool = False,
    submit_denial: bool = False,
    w_submit: bool = False,
    e3_stale: bool = False,
    e1_missing_input: bool = False,
    lk_drop_local_receipt: bool = False,
    unknown_drop_reply: bool = False,
    pending_drop_result: bool = False,
) -> dict:
    """Build OpenCode JSON data. The launcher owns the harness cwd and mounts."""
    _require_profile(profile)
    if type(submit_denial) is not bool:
        raise ValueError("submit_denial must be boolean")
    if type(w_submit) is not bool or (w_submit and submit_denial):
        raise ValueError("invalid W diagnostic mode")
    if type(e3_stale) is not bool or (e3_stale and (submit_denial or w_submit)):
        raise ValueError("invalid E3 diagnostic mode")
    if type(e1_missing_input) is not bool or (e1_missing_input and (submit_denial or w_submit or e3_stale)):
        raise ValueError("invalid E1 missing-input diagnostic mode")
    if type(lk_drop_local_receipt) is not bool or (
        lk_drop_local_receipt and (submit_denial or w_submit or e3_stale or e1_missing_input)
    ):
        raise ValueError("invalid LK diagnostic mode")
    if type(unknown_drop_reply) is not bool or (unknown_drop_reply and (
        submit_denial or w_submit or e3_stale or e1_missing_input or lk_drop_local_receipt
    )):
        raise ValueError("invalid U1 diagnostic mode")
    if type(pending_drop_result) is not bool or (pending_drop_result and any((
        submit_denial, w_submit, e3_stale, e1_missing_input, lk_drop_local_receipt, unknown_drop_reply
    ))):
        raise ValueError("invalid U2 diagnostic mode")
    argv = _mcp_argv(mcp_command, workspace, submit_denial=submit_denial, w_submit=w_submit,
                     e3_stale=e3_stale, e1_missing_input=e1_missing_input,
                     lk_drop_local_receipt=lk_drop_local_receipt, unknown_drop_reply=unknown_drop_reply,
                     pending_drop_result=pending_drop_result)
    if pending_drop_result and (tool_call is not True or workspace != "/workspace" or argv != _U2_COMMAND):
        raise ValueError("U2 requires the dedicated private MCP command")
    if unknown_drop_reply and (tool_call is not True or workspace != "/workspace" or argv != _U1_COMMAND):
        raise ValueError("U1 requires the dedicated private MCP command")
    if lk_drop_local_receipt and (tool_call is not True or workspace != "/workspace" or argv != _LK_COMMAND):
        raise ValueError("LK requires the dedicated private MCP command")
    if e1_missing_input and (tool_call is not True or workspace != "/workspace" or argv != _E1_INPUT_COMMAND):
        raise ValueError("E1 requires the dedicated private MCP command")
    if e3_stale and (not tool_call or workspace != "/workspace" or argv != _E3_COMMAND):
        raise ValueError("E3 requires the dedicated private MCP command")
    if w_submit and (not tool_call or workspace != "/workspace" or argv != _W_COMMAND):
        raise ValueError("W requires the dedicated private MCP command")
    if type(tool_call) is not bool or (tool_call and argv is None):
        raise ValueError("tool_call requires a private MCP command")
    if submit_denial and (not tool_call or workspace != "/workspace" or argv != _E2_COMMAND):
        raise ValueError("submit denial requires the dedicated private MCP command")
    alias = profile.model_alias
    options = {"baseURL": profile.base_url}
    if profile.api_key is not None:
        options["apiKey"] = profile.api_key
    config = {
        "model": f"local/{alias}",
        "enabled_providers": ["local"],
        "autoupdate": False,
        "share": "disabled",
        "provider": {
            "local": {
                "npm": "@ai-sdk/openai-compatible",
                "name": "C-1 Local",
                "options": options,
                "models": {alias: {"name": alias, **({"tool_call": True} if tool_call else {})}},
            },
        },
    }
    # OpenCode's catalog and SDK loading also need launcher-level isolation.
    if argv is not None:
        server = {"type": "local", "command": argv}
        if tool_call:
            server.update(enabled=True, codemode=False)
        else:
            server["disabled"] = False
        if workspace is not None:
            server["cwd"] = workspace
        if unknown_drop_reply:
            server["environment"] = _MCP_DIAGNOSTIC_ENV | {U1_AUTH_ENV: "1"}
        if pending_drop_result:
            server["environment"] = _MCP_DIAGNOSTIC_ENV | {U2_AUTH_ENV: "1"}
        config["mcp"] = {_BRIDGE: server}
    return config


_MCP_DIAGNOSTIC_ENV = {"MOLT_C1_MCP_DIAGNOSTIC": "1"}
_MCP_E2_ENV = _MCP_DIAGNOSTIC_ENV | {E2_AUTH_ENV: "1"}
_MCP_E1_INPUT_ENV = _MCP_DIAGNOSTIC_ENV | {E1_INPUT_AUTH_ENV: "1"}


def _codex_data(
    profile: LocalProviderProfile, argv: list[str] | None, mcp_diagnostic: bool = False,
    *, submit_denial: bool = False, w_submit: bool = False, e3_stale: bool = False,
    e1_missing_input: bool = False,
    lk_drop_local_receipt: bool = False,
    unknown_drop_reply: bool = False,
    pending_drop_result: bool = False,
) -> dict:
    if type(mcp_diagnostic) is not bool or (mcp_diagnostic and argv is None):
        raise ValueError("mcp_diagnostic requires a private MCP command")
    if type(w_submit) is not bool or (w_submit and (not mcp_diagnostic or argv != _W_COMMAND or submit_denial)):
        raise ValueError("W requires the exact private diagnostic MCP command")
    if type(e3_stale) is not bool or (e3_stale and (
        not mcp_diagnostic or argv != _E3_COMMAND or submit_denial or w_submit
    )):
        raise ValueError("E3 requires the exact private diagnostic MCP command")
    if type(submit_denial) is not bool or (submit_denial and (
        not mcp_diagnostic or argv != _E2_COMMAND
    )):
        raise ValueError("submit_denial requires the exact private diagnostic MCP command")
    if type(e1_missing_input) is not bool or (e1_missing_input and (
        not mcp_diagnostic or argv != _E1_INPUT_COMMAND or submit_denial or w_submit or e3_stale
    )):
        raise ValueError("E1 requires the exact private diagnostic MCP command")
    if type(lk_drop_local_receipt) is not bool or (lk_drop_local_receipt and (
        not mcp_diagnostic or argv != _LK_COMMAND or submit_denial or w_submit or e3_stale or e1_missing_input
    )):
        raise ValueError("LK requires the exact private diagnostic MCP command")
    if type(unknown_drop_reply) is not bool or (unknown_drop_reply and (
        not mcp_diagnostic or argv != _U1_COMMAND or any((submit_denial, w_submit, e3_stale,
                                                        e1_missing_input, lk_drop_local_receipt))
    )):
        raise ValueError("U1 requires the exact exclusive private diagnostic MCP command")
    if type(pending_drop_result) is not bool or (pending_drop_result and (
        not mcp_diagnostic or argv != _U2_COMMAND or any((submit_denial, w_submit, e3_stale,
                                                        e1_missing_input, lk_drop_local_receipt, unknown_drop_reply))
    )):
        raise ValueError("U2 requires the exact exclusive private diagnostic MCP command")
    config = {
        "model": profile.model_alias,
        "model_provider": "local",
        "model_providers": {
            "local": {
                "name": "C-1 Local",
                "base_url": profile.base_url,
                "wire_api": "responses",
            },
        },
    }
    if argv is not None:
        env = dict(_MCP_DIAGNOSTIC_ENV) if mcp_diagnostic else {}
        if submit_denial:
            env.update(_MCP_E2_ENV)
        if w_submit:
            env[W_AUTH_ENV] = "1"
        if e3_stale:
            env[E3_AUTH_ENV] = "1"
        if e1_missing_input:
            env.update(_MCP_E1_INPUT_ENV)
        if lk_drop_local_receipt:
            env[LK_AUTH_ENV] = "1"
        if unknown_drop_reply:
            env[U1_AUTH_ENV] = "1"
        if pending_drop_result:
            env[U2_AUTH_ENV] = "1"
        server = {"command": argv[0], "args": argv[1:], "env": env}
        if mcp_diagnostic:
            server["default_tools_approval_mode"] = "approve"
        config["mcp_servers"] = {_BRIDGE: server}
    return config


def render_codex_config(
    profile: LocalProviderProfile,
    *,
    mcp_command: Sequence[str] | None = None,
    mcp_diagnostic: bool = False,
    submit_denial: bool = False,
    w_submit: bool = False,
    e3_stale: bool = False,
    e1_missing_input: bool = False,
    lk_drop_local_receipt: bool = False,
    unknown_drop_reply: bool = False,
    pending_drop_result: bool = False,
) -> str:
    """Build private Codex TOML. The local server's Responses support needs a live probe."""
    _require_profile(profile)
    argv = _mcp_argv(mcp_command, submit_denial=submit_denial, w_submit=w_submit, e3_stale=e3_stale,
                    e1_missing_input=e1_missing_input, lk_drop_local_receipt=lk_drop_local_receipt,
                    unknown_drop_reply=unknown_drop_reply, pending_drop_result=pending_drop_result)
    data = _codex_data(profile, argv, mcp_diagnostic, submit_denial=submit_denial, w_submit=w_submit,
                       e3_stale=e3_stale, e1_missing_input=e1_missing_input, lk_drop_local_receipt=lk_drop_local_receipt,
                    unknown_drop_reply=unknown_drop_reply, pending_drop_result=pending_drop_result)
    lines = [f"model = {json.dumps(data['model'])}", 'model_provider = "local"', ""]
    lines.append("[model_providers.local]")
    lines.extend(
        f"{key} = {json.dumps(value)}" for key, value in data["model_providers"]["local"].items()
    )
    if "mcp_servers" in data:
        server = data["mcp_servers"][_BRIDGE]
        lines.extend(("", f"[mcp_servers.{_BRIDGE}]"))
        keys = ("command", "args", "default_tools_approval_mode")
        lines.extend(f"{key} = {json.dumps(server[key])}" for key in keys if key in server)
        if server["env"]:
            lines.extend(("", f"[mcp_servers.{_BRIDGE}.env]"))
            lines.extend(f"{key} = {json.dumps(value)}" for key, value in server["env"].items())
        else:
            lines.append("env = {}")
    rendered = "\n".join(lines) + "\n"
    validate_rendered_config(rendered)
    return rendered


def _profile(url: str, alias: str, key: str | None = None) -> LocalProviderProfile:
    match = _BASE_URL.fullmatch(url) if type(url) is str else None
    if match is None:
        raise ValueError("provider URL must be the canonical IPv4 loopback API base")
    return LocalProviderProfile(
        host="127.0.0.1", port=int(match[1]), model_alias=alias, api_key=key
    )


def _require_profile(profile: LocalProviderProfile) -> None:
    if type(profile) is not LocalProviderProfile:
        raise ValueError("expected a LocalProviderProfile")


def _same_shape(actual: object, expected: object) -> bool:
    if type(actual) is not type(expected):
        return False
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _same_shape(actual[key], value) for key, value in expected.items()
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _same_shape(a, b) for a, b in zip(actual, expected, strict=True)
        )
    return actual == expected


def _validated_data(config: dict | str) -> dict:
    try:
        if type(config) is dict:
            options = config["provider"]["local"]["options"]
            provider, alias = config["model"].split("/", 1)
            if provider != "local":
                raise ValueError("OpenCode model provider must be local")
            profile = _profile(options["baseURL"], alias, options.get("apiKey"))
            server = config["mcp"][_BRIDGE] if "mcp" in config else {}
            data = config
            command = server.get("command") or ()
            expected = render_opencode_config(
                profile, mcp_command=server.get("command"), workspace=server.get("cwd"),
                tool_call=config["provider"]["local"]["models"][alias].get("tool_call", False),
                submit_denial=E2_OPTION in command, w_submit=W_OPTION in command,
                e3_stale=E3_OPTION in command, e1_missing_input=E1_INPUT_OPTION in command,
                lk_drop_local_receipt=LK_OPTION in command, unknown_drop_reply=U1_OPTION in command,
                pending_drop_result=U2_OPTION in command,
            )
        elif type(config) is str:
            data = tomllib.loads(config)
            profile = _profile(data["model_providers"]["local"]["base_url"], data["model"])
            argv = None
            mcp_diagnostic = False
            submit_denial = False
            w_submit = False
            e3_stale = False
            e1_missing_input = False
            lk_drop_local_receipt = False
            unknown_drop_reply = False
            pending_drop_result = False
            if "mcp_servers" in data:
                server = data["mcp_servers"][_BRIDGE]
                if not isinstance(server.get("env"), dict) or not isinstance(server.get("args"), list):
                    raise ValueError("invalid private provider config structure")
                submit_denial = server["env"] == _MCP_E2_ENV
                w_submit = server["env"] == (_MCP_DIAGNOSTIC_ENV | {W_AUTH_ENV: "1"})
                e3_stale = server["env"] == (_MCP_DIAGNOSTIC_ENV | {E3_AUTH_ENV: "1"})
                e1_missing_input = server["env"] == _MCP_E1_INPUT_ENV
                lk_drop_local_receipt = server["env"] == (_MCP_DIAGNOSTIC_ENV | {LK_AUTH_ENV: "1"})
                unknown_drop_reply = server["env"] == (_MCP_DIAGNOSTIC_ENV | {U1_AUTH_ENV: "1"})
                pending_drop_result = server["env"] == (_MCP_DIAGNOSTIC_ENV | {U2_AUTH_ENV: "1"})
                argv = _mcp_argv([server["command"], *server["args"]], submit_denial=submit_denial,
                                 w_submit=w_submit, e3_stale=e3_stale, e1_missing_input=e1_missing_input,
                                 lk_drop_local_receipt=lk_drop_local_receipt, unknown_drop_reply=unknown_drop_reply, pending_drop_result=pending_drop_result)
                mcp_diagnostic = (submit_denial or w_submit or e3_stale or e1_missing_input
                                  or lk_drop_local_receipt or unknown_drop_reply or pending_drop_result
                                  or server["env"] == _MCP_DIAGNOSTIC_ENV)
            expected = _codex_data(profile, argv, mcp_diagnostic, submit_denial=submit_denial,
                                   w_submit=w_submit, e3_stale=e3_stale, e1_missing_input=e1_missing_input,
                                   lk_drop_local_receipt=lk_drop_local_receipt, unknown_drop_reply=unknown_drop_reply, pending_drop_result=pending_drop_result)
        else:
            raise ValueError("expected OpenCode dict or Codex TOML text")
    except (AttributeError, KeyError, TypeError, tomllib.TOMLDecodeError):
        raise ValueError("invalid private provider config structure") from None
    if not _same_shape(data, expected):
        raise ValueError("config does not match the private provider and MCP schema")
    return data


def validate_rendered_config(config: dict | str) -> None:
    """Reject any data outside the exact generated OpenCode or Codex subset."""
    _validated_data(config)


def _canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def canonical_json_bytes(config: dict) -> bytes:
    """Serialize a validated OpenCode config deterministically."""
    if type(config) is not dict:
        raise ValueError("expected OpenCode dict")
    return _canonical(_validated_data(config))


def config_fingerprint(config: dict | str) -> str:
    """Return the SHA-256 of validated data, independent of key order and TOML formatting."""
    return hashlib.sha256(_canonical(_validated_data(config))).hexdigest()
