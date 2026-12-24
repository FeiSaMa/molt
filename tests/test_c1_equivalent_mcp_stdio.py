"""Offline MCP client and evidence checks with a disposable synthetic tree."""

import base64
import hashlib
import json
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

import pytest

from tools.c1_equivalent import mcp_stdio as mcp
from tools.c1_equivalent import real_provider_probe as probe


def request(method, rpc_id=None, **params):
    row = {"jsonrpc": "2.0", "method": method, "params": params}
    if rpc_id is not None:
        row["id"] = rpc_id
    return (json.dumps(row) + "\n").encode()


def handshake():
    return [
        request("initialize", 0, protocolVersion="2025-06-18", capabilities={},
                clientInfo={"name": "fake-opencode", "version": "2.6.4"}),
        request("notifications/initialized"),
        request("tools/list", 1),
    ]


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "files").mkdir()
    for name, value in mcp.FIXTURE.items():
        (tmp_path / "files" / name).write_text(value)
    (tmp_path / "mcp-state").mkdir(mode=0o700)
    return tmp_path


def fake_client(workspace, frames, *, authorized=True, extra=()):
    env = {"PYTHONDONTWRITEBYTECODE": "1"}
    if authorized:
        env[mcp.AUTH_ENV] = "1"
    # Substitute only the role root. Exercise the actual CLI in a separate process.
    source = (
        "from tools.c1_equivalent import mcp_stdio as m; "
        "import sys; m.WORKSPACE=sys.argv.pop(1); sys.exit(m.main())"
    )
    with subprocess.Popen(
        [sys.executable, "-B", "-c", source, str(workspace), "--stdio", *extra],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as proc:
        out, err = proc.communicate(b"".join(frames), timeout=4)
        assert proc.poll() is not None
        assert not Path(f"/proc/{proc.pid}").exists()
        return proc.returncode, out, err


def facts_for(workspace):
    path, = (workspace / "mcp-state").iterdir()
    data = path.read_bytes()
    process = json.loads(data.splitlines()[0])
    result = {"session": {"session_id": "s1"}, "events": {
        "process": [{"role": "opencode", "pid": process["ppid"]}],
    }}
    return path.name, data, result


def test_fake_mcp_handshake_call_and_receipts(workspace):
    call = request("tools/call", 2, name="list_files", arguments={},
                   _meta={"ai.opencode/sessionID": "s1", "progressToken": 2})
    rc, out, err = fake_client(workspace, [*handshake(), call])
    assert (rc, err) == (0, b"")
    name, trace, result = facts_for(workspace)
    facts = probe._mcp_facts({name: trace}, result)
    assert facts["initialize"] == facts["tools_list"] == facts["tool_call"] == "PASS"
    assert facts["tools"] == list(mcp.TOOLS)
    observed, = facts["calls"]
    assert observed["call_receipt"]["session"] == "s1"
    assert observed["call_receipt"]["raw_sha256"] == hashlib.sha256(call).hexdigest()
    reply = out.splitlines(keepends=True)[-1]
    assert observed["reply_receipt"]["raw_sha256"] == hashlib.sha256(reply).hexdigest()
    assert observed["result"]["structuredContent"]["files"] == sorted(mcp.FIXTURE)
    result["session"]["session_id"] = "other-session"
    assert probe._mcp_facts({name: trace}, result)["reason"].endswith("mcp_call_session_mismatch")
    result["events"]["process"][0]["pid"] = 1
    assert probe._mcp_facts({name: trace}, result)["reason"].endswith(
        "mcp_process_not_bound_to_opencode"
    )


def test_handshake_without_call_stays_blocked(workspace):
    assert fake_client(workspace, handshake())[0] == 0
    name, trace, result = facts_for(workspace)
    facts = probe._mcp_facts({name: trace}, result)
    assert facts["tools_list"] == "PASS"
    assert facts["tool_call"] == "BLOCKED" and facts["calls"] == []


@pytest.mark.parametrize("authorized,extra,reason", [
    (False, (), b"mcp_diagnostic_authorization_required"),
    (True, ("--workspace", "/etc"), b"canonical absolute path"),
    (True, ("--state-dir", "/etc"), b"canonical absolute path"),
    (True, ("--socket", "/workspace/c1.sock"), b"mcp_socket_and_writes_disabled"),
])
def test_refuses_without_private_authorization(workspace, authorized, extra, reason):
    rc, out, err = fake_client(workspace, [], authorized=authorized, extra=extra)
    assert rc == 2 and out == b"" and reason in err
    assert not list((workspace / "mcp-state").iterdir())


def test_read_confinement_and_no_fixture_writes(workspace):
    fixture = next(iter(mcp.FIXTURE))
    target = workspace / "outside"
    target.write_text("outside")
    (workspace / "files" / "link").symlink_to(target)
    before = (workspace / "files" / fixture).read_bytes()
    frames = [*handshake()]
    for rpc_id, path in enumerate((fixture, "../outside", str(target), "link"), start=2):
        frames.append(request("tools/call", rpc_id, name="read_file", arguments={"path": path}))
    frames.append(request("tools/call", 6, name="submit_request", arguments={}))
    rc, out, err = fake_client(workspace, frames)
    assert (rc, err) == (0, b"")
    responses = {item["id"]: item for item in map(json.loads, out.splitlines())}
    assert responses[2]["result"]["structuredContent"]["content"] == mcp.FIXTURE[fixture]
    assert all("error" in responses[rpc_id] for rpc_id in (3, 4, 5, 6))
    assert responses[6]["error"]["data"]["code"] == "submit_disabled"
    assert (workspace / "files" / fixture).read_bytes() == before
    assert target.read_text() == "outside"


def test_malformed_frame_retained_without_success(workspace):
    invalid = b"Content-Length: 3\r\n"
    rc, out, _ = fake_client(workspace, [invalid])
    assert rc == 2 and json.loads(out)["error"]["code"] == -32700
    name, trace, result = facts_for(workspace)
    assert json.loads(trace.splitlines()[1])["base64"] == base64.b64encode(invalid).decode()
    assert probe._mcp_facts({name: trace}, result)["initialize"] == "BLOCKED"


def test_sandbox_mounts_for_bridge():
    args = probe.harness._command(
        {"kind": "opencode"}, 3, 4, (Path("/stdlib"), {}, None),
        extra_binds=((5, mcp.BRIDGE),), private_workspace=True,
    )
    joined = " ".join(args)
    assert f"--ro-bind-fd 5 {mcp.BRIDGE}" in joined
    assert "--tmpfs /workspace" in joined and "--dir /project" in joined
    assert joined.index("--dir /project") < joined.index("--remount-ro / --chdir")
    with ExitStack() as stack:
        fd, identity, digest = probe._bridge_fd(stack)
        source = Path(mcp.__file__)
        assert os.access(source, os.X_OK)
        assert os.fstat(fd).st_nlink == 1
        assert identity == probe.ri._identity(source.stat())
        assert digest == hashlib.sha256(source.read_bytes()).hexdigest()
