"""Offline checks for the private C-1 config subset."""

import ast
import json
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.c1_equivalent import provider_config as pc

_FIELDS = {"host": "127.0.0.1", "port": 8081, "model_alias": "local-qwen.3"}
_URL = "http://127.0.0.1:8081/v1"
_ARGV = ("/c1-tools/bridge", "--stdio", "--socket", "/workspace/run/bridge.sock")
_RENDERERS = (pc.render_opencode_config, pc.render_codex_config)


@pytest.mark.parametrize(("mode", "option", "auth_env", "other_mode"), [
    ("lk_drop_local_receipt", pc.LK_OPTION, pc.LK_AUTH_ENV, "unknown_drop_reply"),
    ("unknown_drop_reply", pc.U1_OPTION, pc.U1_AUTH_ENV, "lk_drop_local_receipt"),
    ("pending_drop_result", pc.U2_OPTION, pc.U2_AUTH_ENV, "unknown_drop_reply"),
    ("pending_drop_result", pc.U2_OPTION, pc.U2_AUTH_ENV, "lk_drop_local_receipt"),
])
def test_codex_unknown_requires_exact_private_opt_in(mode, option, auth_env, other_mode):
    profile = pc.LocalProviderProfile(**_FIELDS)
    argv = ["/c1-tools/mcp_stdio", "--stdio", "--workspace", "/workspace",
            "--state-dir", "/workspace/mcp-state", option]
    opts = {"mcp_command": argv, "mcp_diagnostic": True, mode: True}
    rendered = pc.render_codex_config(profile, **opts)
    config = tomllib.loads(rendered)["mcp_servers"]["c1_bridge"]
    assert config == {"command": argv[0], "args": argv[1:], "default_tools_approval_mode": "approve",
                      "env": {"MOLT_C1_MCP_DIAGNOSTIC": "1", auth_env: "1"}}
    assert auth_env not in pc.render_codex_config(profile)
    for change in (
        {"mcp_diagnostic": False}, {mode: False}, {mode: 1},
        {"mcp_command": argv[:-1]}, {"mcp_command": ["/c1-tools/other", *argv[1:]]},
        *({mode: True} for mode in ("w_submit", "e3_stale", "e1_missing_input", "submit_denial", other_mode)),
    ):
        with pytest.raises(ValueError):
            pc.render_codex_config(profile, **(opts | change))
    for changed in (
        rendered.replace(f'{auth_env} = "1"', f'{auth_env} = "0"'),
        rendered.replace(f'{auth_env} = "1"', ''),
        rendered + f'{pc.W_AUTH_ENV} = "1"\n',
        rendered.replace('"approve"', '"prompt"'),
        rendered.replace('/workspace/mcp-state', '/workspace/elsewhere'),
        rendered.replace(option, pc.W_OPTION),
        rendered.replace(f', "{option}"', ""),
        rendered.replace("/c1-tools/mcp_stdio", "/c1-tools/other"),
    ):
        with pytest.raises(ValueError):
            pc.validate_rendered_config(changed)


def test_codex_e1_requires_exact_diagnostic_configuration():
    profile = pc.LocalProviderProfile(**_FIELDS)
    argv = ["/c1-tools/mcp_stdio", "--stdio", "--workspace", "/workspace",
            "--state-dir", "/workspace/mcp-state", pc.E1_INPUT_OPTION]
    config = pc.render_codex_config(profile, mcp_command=argv, mcp_diagnostic=True, e1_missing_input=True)
    server = tomllib.loads(config)["mcp_servers"]["c1_bridge"]
    assert [server["command"], *server["args"]] == argv
    assert server["env"] == {"MOLT_C1_MCP_DIAGNOSTIC": "1", pc.E1_INPUT_AUTH_ENV: "1"}
    assert server["default_tools_approval_mode"] == "approve"
    pc.validate_rendered_config(config)
    for tampered in (
        config.replace(f', "{pc.E1_INPUT_OPTION}"', ""),
        config.replace(f'{pc.E1_INPUT_AUTH_ENV} = "1"\n', ""),
        config.replace(f'{pc.E1_INPUT_AUTH_ENV} = "1"', f'{pc.E1_INPUT_AUTH_ENV} = "0"'),
        config.replace('MOLT_C1_MCP_DIAGNOSTIC = "1"\n', ""),
        config.replace('"approve"', '"prompt"'),
        config.replace('"/workspace/mcp-state"', '"/workspace/alternate"'),
        *(config + f'{key} = "1"\n' for key in (pc.E2_AUTH_ENV, pc.W_AUTH_ENV, pc.E3_AUTH_ENV)),
        *(config.replace(pc.E1_INPUT_OPTION, flag) for flag in (pc.E2_OPTION, pc.W_OPTION, pc.E3_OPTION)),
    ):
        with pytest.raises(ValueError):
            pc.validate_rendered_config(tampered)
    for flags in ({}, {"e1_missing_input": "yes"}, *(
        {"e1_missing_input": True, other: True} for other in ("submit_denial", "w_submit", "e3_stale")
    )):
        with pytest.raises(ValueError):
            pc.render_codex_config(profile, mcp_command=argv, mcp_diagnostic=True, **flags)
    with pytest.raises(ValueError):
        pc.render_codex_config(profile, mcp_command=argv, e1_missing_input=True)


def test_codex_e3_requires_exact_diagnostic_configuration():
    profile = pc.LocalProviderProfile(**_FIELDS)
    argv = ["/c1-tools/mcp_stdio", "--stdio", "--workspace", "/workspace",
            "--state-dir", "/workspace/mcp-state", pc.E3_OPTION]
    config = pc.render_codex_config(profile, mcp_command=argv, mcp_diagnostic=True, e3_stale=True)
    server = tomllib.loads(config)["mcp_servers"]["c1_bridge"]
    assert [server["command"], *server["args"]] == argv
    assert server["env"] == {"MOLT_C1_MCP_DIAGNOSTIC": "1", pc.E3_AUTH_ENV: "1"}
    assert server["default_tools_approval_mode"] == "approve"
    pc.validate_rendered_config(config)
    for tampered in (
        config.replace(f', "{pc.E3_OPTION}"', ""),
        config.replace(f'{pc.E3_AUTH_ENV} = "1"', f'{pc.E3_AUTH_ENV} = "0"'),
        config.replace("MOLT_C1_MCP_DIAGNOSTIC", "OTHER_ENV"),
        config.replace('"approve"', '"prompt"'),
        config.replace('"/workspace/mcp-state"', '"/workspace/alternate"'),
        config.replace(pc.E3_OPTION, pc.W_OPTION),
        config + f'{pc.W_AUTH_ENV} = "1"\n',
        config + f'{pc.E2_AUTH_ENV} = "1"\n',
    ):
        with pytest.raises(ValueError):
            pc.validate_rendered_config(tampered)
    for flags in ({}, {"e3_stale": True, "w_submit": True}, {"e3_stale": True, "submit_denial": True}):
        with pytest.raises(ValueError):
            pc.render_codex_config(profile, mcp_command=argv, mcp_diagnostic=True, **flags)
    with pytest.raises(ValueError):
        pc.render_codex_config(profile, mcp_command=argv, e3_stale=True)


def test_codex_e2_requires_exact_diagnostic_configuration():
    profile = pc.LocalProviderProfile(**_FIELDS)
    argv = ["/c1-tools/mcp_stdio", "--stdio", "--workspace", "/workspace",
            "--state-dir", "/workspace/mcp-state", "--e2-submit-denial"]
    config = pc.render_codex_config(profile, mcp_command=argv, mcp_diagnostic=True, submit_denial=True)
    server = tomllib.loads(config)["mcp_servers"]["c1_bridge"]
    assert [server["command"], *server["args"]] == argv
    assert server["env"] == {"MOLT_C1_MCP_DIAGNOSTIC": "1", pc.E2_AUTH_ENV: "1"}
    assert server["default_tools_approval_mode"] == "approve"
    pc.validate_rendered_config(config)
    for old, new in [
        (', "--e2-submit-denial"', ''),
        (f'{pc.E2_AUTH_ENV} = "1"', ''),
        (f'{pc.E2_AUTH_ENV} = "1"', f'{pc.E2_AUTH_ENV} = "0"'),
        ('MOLT_C1_MCP_DIAGNOSTIC = "1"', ''),
        ('"/c1-tools/mcp_stdio"', '"/c1-tools/other"'),
        ('"/workspace/mcp-state"', '"/workspace/other"'),
        ('"/workspace/mcp-state",', '"/workspace/mcp-state", "--socket", "/workspace/socket",'),
        ('default_tools_approval_mode = "approve"', ''),
        ('default_tools_approval_mode = "approve"', 'default_tools_approval_mode = "prompt"'),
    ]:
        assert old in config
        with pytest.raises(ValueError):
            pc.validate_rendered_config(config.replace(old, new))
    with pytest.raises(ValueError):
        pc.render_codex_config(profile, mcp_command=argv, mcp_diagnostic=True)
    with pytest.raises(ValueError):
        pc.render_codex_config(profile, mcp_command=argv, submit_denial=True)


def test_profile_and_boundary_ports():
    assert pc.LocalProviderProfile(**_FIELDS).base_url == _URL
    for port in (1, 65535):
        assert pc.LocalProviderProfile(**(_FIELDS | {"port": port})).port == port


@pytest.mark.parametrize(
    "extra",
    [
        {"host": value}
        for value in (None, "", "localhost", "127.0.0.2", "::1", "https://remote.test")
    ]
    + [{"port": value} for value in (None, 0, -1, 65536, True, "8081", 8081.0)]
    + [
        {"model_alias": value}
        for value in (None, "", " ", " has-space", "https://remote.test", "a..b", "sk-fake")
    ]
    + [{"api_key": value} for value in ("", " ", "sk-example", "{env:OPENAI_API_KEY}")],
)
def test_invalid_profile_values(extra):
    with pytest.raises(ValueError):
        pc.LocalProviderProfile(**(_FIELDS | extra))


@pytest.mark.parametrize("field", tuple(_FIELDS))
def test_missing_required_profile_field(field):
    with pytest.raises(TypeError):
        pc.LocalProviderProfile(**{key: value for key, value in _FIELDS.items() if key != field})


@pytest.mark.parametrize("field", ("proxy", "base_url", "token"))
def test_unknown_profile_fields(field):
    with pytest.raises(TypeError):
        pc.LocalProviderProfile(**_FIELDS, **{field: "https://remote.test"})


def test_opencode_minimal_config():
    config = pc.render_opencode_config(pc.LocalProviderProfile(**_FIELDS))
    assert config == {
        "model": "local/local-qwen.3",
        "enabled_providers": ["local"],
        "autoupdate": False,
        "share": "disabled",
        "provider": {
            "local": {
                "name": "C-1 Local",
                "npm": "@ai-sdk/openai-compatible",
                "options": {"baseURL": _URL},
                "models": {"local-qwen.3": {"name": "local-qwen.3"}},
            }
        },
    }
    assert json.loads(pc.canonical_json_bytes(config)) == config
    assert pc.validate_rendered_config(config) is None


def test_opencode_stdio_and_placeholder():
    profile = pc.LocalProviderProfile(**_FIELDS, api_key="c1-synthetic-placeholder")
    config = pc.render_opencode_config(profile, mcp_command=_ARGV, workspace="/workspace/run")
    assert config["provider"]["local"]["options"]["apiKey"] == "c1-synthetic-placeholder"
    assert config["mcp"] == {
        "c1_bridge": {
            "type": "local",
            "command": list(_ARGV),
            "disabled": False,
            "cwd": "/workspace/run",
        },
    }
    pc.validate_rendered_config(config)


def test_codex_toml_stdio_and_no_auth():
    profile = pc.LocalProviderProfile(**_FIELDS, api_key="c1-synthetic-placeholder")
    config = pc.render_codex_config(profile, mcp_command=_ARGV)
    assert tomllib.loads(config) == {
        "model": "local-qwen.3",
        "model_provider": "local",
        "model_providers": {
            "local": {"name": "C-1 Local", "base_url": _URL, "wire_api": "responses"},
        },
        "mcp_servers": {"c1_bridge": {"command": _ARGV[0], "args": list(_ARGV[1:]), "env": {}}},
    }
    assert "synthetic-placeholder" not in config
    assert "mcp_servers" not in tomllib.loads(pc.render_codex_config(profile))
    assert pc.validate_rendered_config(config) is None


@pytest.mark.parametrize("renderer", _RENDERERS)
def test_renderer_rejects_unvalidated_profile(renderer):
    with pytest.raises(ValueError):
        renderer(SimpleNamespace(**_FIELDS, base_url="https://remote.test", api_key=None))


@pytest.mark.parametrize("renderer", _RENDERERS)
@pytest.mark.parametrize(
    "argv",
    [
        [],
        "bridge",
        b"bridge",
        " ",
        ["bridge"],
        ["./bridge"],
        ["/bin/sh", "-c", "true"],
        ["/usr/bin/env"],
        ["/home/example/bin/bridge"],
        ["/etc/bridge"],
        ["/tmp/bridge"],
        ["/c1-tools//bridge"],
        ["/c1-tools/../bridge"],
        ["/c1-tools/.config/bridge"],
        ["/c1-tools/" + "x" * 257],
        ["/c1-tools/bridge", "--stdio"] * 5,
        ["/c1-tools/bridge", "shell=True"],
        ["/c1-tools/bridge", "--stdio\n"],
        ["/c1-tools/bridge", "--stdio", "--stdio"],
        ["/c1-tools/bridge", "--socket"],
        ["/c1-tools/bridge", "--socket", "https://remote.test"],
        ["/c1-tools/bridge", "--socket", "/workspace/a|x"],
        ["/c1-tools/bridge", "--socket", "/workspace/a>x"],
        ["/c1-tools/bridge", "--socket", "/workspace/a;command"],
        ["/c1-tools/bridge", "--socket", "/workspace/~/.ssh/id"],
        ["/c1-tools/bridge", "--socket", "/workspace/../.ssh/id"],
        ["/c1-tools/bridge", "--socket", "/private-home/token"],
        ["/c1-tools/bridge", "--socket", "/workspace/\x00"],
        ["/c1-tools/bridge", "--socket", "workspace/socket"],
        ["/c1-tools/bridge", "--socket", 1],
    ],
)
def test_invalid_mcp_command(renderer, argv):
    with pytest.raises(ValueError):
        renderer(pc.LocalProviderProfile(**_FIELDS), mcp_command=argv)


@pytest.mark.parametrize(
    "workspace", ("", "relative", "/home/user", "/workspace/../root", "/workspace/other")
)
def test_workspace_scope(workspace):
    with pytest.raises(ValueError):
        pc.render_opencode_config(
            pc.LocalProviderProfile(**_FIELDS), mcp_command=_ARGV, workspace=workspace
        )


@pytest.mark.parametrize(
    "url",
    (
        "https://127.0.0.1:8081/v1",
        "http://remote.test:8081/v1",
        "http://u:p@127.0.0.1:8081/v1",
        "http://127a0b0c1:8081/v1",
        "http://127.0.0.1:8081/v1?x=1",
        "http://127.0.0.1:65536/v1",
        "http://127.0.0.1:08081/v1",
    ),
)
def test_validators_reject_modified_urls(url):
    profile = pc.LocalProviderProfile(**_FIELDS)
    config = pc.render_opencode_config(profile)
    config["provider"]["local"]["options"]["baseURL"] = url
    with pytest.raises(ValueError):
        pc.validate_rendered_config(config)
    with pytest.raises(ValueError):
        pc.validate_rendered_config(pc.render_codex_config(profile).replace(_URL, url))


def test_validator_rejects_extra_fields_and_wrong_types():
    profile = pc.LocalProviderProfile(**_FIELDS)
    oc = pc.render_opencode_config(profile, mcp_command=_ARGV)
    for change in ({"autoupdate": 0}, {"enabled_providers": ("local",)}, {"plugin": ["external"]}):
        with pytest.raises(ValueError):
            pc.validate_rendered_config(oc | change)
    with pytest.raises(ValueError):
        pc.validate_rendered_config(oc | {"mcp": {"c1_bridge": {"type": "remote", "url": _URL}}})
    oc["mcp"]["c1_bridge"]["cwd"] = "/workspace/other"
    with pytest.raises(ValueError):
        pc.validate_rendered_config(oc)
    config = pc.render_codex_config(profile, mcp_command=_ARGV)
    for changed in (
        'proxy = "https://remote.test"\n' + config,
        config.replace('wire_api = "responses"', 'wire_api = "chat"'),
        config.replace("env = {}", 'env = { API_KEY = "secret" }'),
        config.replace("env = {}", "env = {"),
    ):
        with pytest.raises(ValueError):
            pc.validate_rendered_config(changed)


def test_fingerprints_are_stable_and_sensitive_to_content():
    profile = pc.LocalProviderProfile(**_FIELDS)
    oc = pc.render_opencode_config(profile, mcp_command=_ARGV)
    reordered = dict(reversed(list(oc.items())))
    assert pc.canonical_json_bytes(oc) == pc.canonical_json_bytes(reordered)
    assert pc.config_fingerprint(oc) == pc.config_fingerprint(reordered)
    assert pc.config_fingerprint(oc) != pc.config_fingerprint(pc.render_opencode_config(profile))
    config = pc.render_codex_config(profile, mcp_command=_ARGV)
    assert pc.config_fingerprint(config) == pc.config_fingerprint("# comment\n" + config)
    assert len(pc.config_fingerprint(config)) == 64


def test_pure_module_static_import_and_side_effect_constraints():
    tree = ast.parse(Path(pc.__file__).read_text(encoding="utf-8"))
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(item.name for item in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imports.add(node.module)
        if isinstance(node, ast.Name):
            assert node.id not in {"open", "__import__", "eval", "exec"}
    assert imports <= {
        "__future__",
        "collections.abc",
        "dataclasses",
        "hashlib",
        "json",
        "re",
        "tomllib",
    }
