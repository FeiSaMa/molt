import hashlib
import signal
import subprocess

import pytest

from molt import os_sandbox as sandbox
from molt.core.hash import content_hash


@pytest.fixture
def roots(tmp_path):
    dirs = {"snapshot_root": tmp_path / "snapshot", "workdir": tmp_path / "work"}
    for path in dirs.values():
        path.mkdir(mode=0o700)
    return dirs


def test_bwrap_options(monkeypatch):
    monkeypatch.setenv("MOLT_SENTINEL_TOKEN", "synthetic-sentinel")
    args = sandbox._bwrap_options("8", "9", {"TZ": "UTC"})
    for option in ("--die-with-parent", "--new-session", "--unshare-pid", "--unshare-net",
                   "--unshare-ipc", "--unshare-cgroup", "--unshare-uts", "--unshare-user"):
        assert option in args
    assert "--share-net" not in args
    assert args.index("--clearenv") < args.index("--setenv")
    env = {args[i+1]: args[i+2] for i, arg in enumerate(args) if arg == "--setenv"}
    assert env == sandbox._HOST_ENV | sandbox._PRIVATE | {"TZ": "UTC"}
    assert "synthetic-sentinel" not in args
    for i, arg in enumerate(args):
        if arg == "--ro-bind":
            assert args[i+1] == args[i+2] and args[i+1].startswith("/")
    for option, pair in (("--ro-bind-fd", ["8", "/snapshot"]), ("--bind-fd", ["9", "/workspace"])):
        assert args.count(option) == 1
        i = args.index(option)
        assert args[i+1:i+3] == pair
    assert args.count("0700") == len(sandbox._PRIVATE)
    for key in ("PATH", "HOME", "API_KEY", "SSH_AUTH_SOCK", "AWS_PROFILE", "ACCESS_TOKEN", "TZ"):
        with pytest.raises(ValueError):
            sandbox._bwrap_options("8", "9", {key: "unsafe"})


def test_missing_backend_never_executes(roots, monkeypatch):
    monkeypatch.setattr(sandbox.shutil, "which", lambda *a, **kw: None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("host command"))
    assert sandbox.probe_sandbox_capabilities()["reason_code"] == "sandbox_unavailable"
    with pytest.raises(sandbox.SandboxUnavailable, match="sandbox_unavailable"):
        sandbox.run_in_sandbox(["/usr/bin/true"], **roots)


def test_actual_probe_refuses_if_unavailable(roots):
    result = sandbox.probe_sandbox_capabilities()
    assert result["backend"] == "bwrap"
    if result["available"]:
        assert result["user_namespace"] and result["self_test"] and result["version"]
    else:
        assert result["reason_code"] == "sandbox_unavailable"
        marker = roots["workdir"] / "marker"
        with pytest.raises(sandbox.SandboxUnavailable):
            sandbox.run_in_sandbox(["/usr/bin/touch", str(marker)], **roots)
        assert not marker.exists()


@pytest.mark.parametrize("case", ["link", "shared", "populated", "overlap"])
def test_unsafe_roots_never_launch(roots, monkeypatch, case):
    monkeypatch.setattr(sandbox, "probe_sandbox_capabilities",
                        lambda: {"available": True, "executable": "/usr/bin/bwrap"})
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unsafe launch"))
    work = roots["workdir"]
    if case == "link":
        link = work.parent / "link"
        link.symlink_to(roots["snapshot_root"])
        roots["snapshot_root"] = link
    elif case == "shared":
        work.chmod(0o755)
    elif case == "populated":
        (work / ".git").mkdir()
    else:
        roots["snapshot_root"] = work.parent
    with pytest.raises(sandbox.SandboxUnavailable):
        sandbox.run_in_sandbox(["true"], **roots)


def test_capture_timeout_and_bounded_pipes():
    # Only exercise the pipe reader and process group cleanup, no sandbox claim.
    with subprocess.Popen(["/usr/bin/sleep", "10"], stdout=-1, stderr=-1,
                          start_new_session=True) as child:
        result = sandbox._capture(child, 0.05)
        assert result["timed_out"] and result["exit_code"] == -signal.SIGKILL
    with subprocess.Popen(["/usr/bin/head", "-c", "200000", "/dev/zero"], stdout=-1, stderr=-1,
                          start_new_session=True) as child:
        result = sandbox._capture(child, 5)
    assert len(result["stdout"]) == sandbox.OUTPUT_LIMIT and result["stdout_truncated"]
    assert result["stdout_digest"] == "sha256:" + hashlib.sha256(bytes(200000)).hexdigest()


@pytest.fixture
def live(roots):
    result = sandbox.probe_sandbox_capabilities()
    if not result["available"]:
        pytest.skip(f"sandbox_unavailable: {result}")
    return roots


def test_bwrap_true(live):
    result = sandbox.run_in_sandbox(["/usr/bin/true"], **live)
    assert result["exit_code"] == 0 and not result["timed_out"]
    receipt = result["sandbox_receipt"].copy()
    ref = receipt.pop("sandbox_receipt_ref")
    assert ref == "sha256:" + content_hash(receipt)
    assert receipt["argv_digest"] == "sha256:" + content_hash(["/usr/bin/true"])


def test_bwrap_boundaries(live):
    source = live["snapshot_root"] / "input"
    source.write_text("synthetic")
    result = sandbox.run_in_sandbox(["/bin/sh", "-c", """
        cat /snapshot/input > /workspace/output || exit 1
        echo forbidden >> /snapshot/input && exit 2
        echo forbidden > /outside && exit 3
        exit 0
    """], **live)
    assert result["exit_code"] == 0 and source.read_text() == "synthetic"
    assert (live["workdir"] / "output").read_text() == "synthetic"


def test_bwrap_child(live, monkeypatch):
    monkeypatch.setenv("MOLT_SENTINEL_TOKEN", "synthetic-sentinel")
    result = sandbox.probe_child_isolation(**live)
    assert result["passed"], result


def test_bwrap_timeout(live):
    result = sandbox.run_in_sandbox(["/usr/bin/sleep", "10"], timeout_seconds=0.3, **live)
    assert result["timed_out"] and result["exit_code"] == -signal.SIGKILL


@pytest.mark.parametrize("namespace_ok", [True, False])
def test_probe_requires_both_checks(roots, monkeypatch, namespace_ok):
    monkeypatch.setattr(sandbox.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(sandbox.shutil, "which", lambda *a, **kw: "/usr/bin/bwrap")

    def check(command, **kwargs):
        assert kwargs["env"] == {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
        if command[-1] == "--version":
            return subprocess.CompletedProcess(command, 0, "bubblewrap 0.13.1")
        assert command == ["unshare", "--user", "/usr/bin/true"]
        return subprocess.CompletedProcess(command, int(not namespace_ok))

    def self_test(binary, argv, *args):
        assert argv == ["/usr/bin/true"]
        return {"timed_out": False, "exit_code": int(namespace_ok)}

    monkeypatch.setattr(subprocess, "run", check)
    monkeypatch.setattr(sandbox, "_launch", self_test)
    result = sandbox.probe_sandbox_capabilities()
    assert not result["available"] and result["user_namespace"] is namespace_ok
    assert result["self_test"] is not namespace_ok
    with pytest.raises(sandbox.SandboxUnavailable):
        sandbox.run_in_sandbox(["/usr/bin/false"], **roots)
