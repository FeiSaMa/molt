"""Real harness conformance for pinned inputs (molt Block B, B-D1/B-D2).

The tests run the published ``opencode`` and ``codex`` binaries without model
calls, inside one controlled boundary profile:

* a bubblewrap sandbox with the host root read-only and a writable one-time
  workspace subtree;
* private ``HOME``/``XDG_*``/``TMPDIR``/``CODEX_HOME``; the runtime host
  ``HOME``/XDG and service/socket paths are hidden behind private tmpfs mounts;
* a nested network namespace with loopback up, no default route and no
  external reachability;
* a private kernel Unix socket under the disposable test workspace.

Missing kernel, harness or isolation tooling skips every case in ordinary
regression runs, so the module entry exits 0.  With
``MOLT_REQUIRE_REAL_HARNESS=1`` a missing prerequisite fails collection.
Probe errors, isolation failures and timeouts fail; they never degrade to a
skip.  The existing ``tests/test_opencode_adapter.py`` skip rules are not used.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from molt.kernel_client import KernelClient

ROOT = Path(__file__).resolve().parents[1]
REQUIRE_REAL = os.environ.get("MOLT_REQUIRE_REAL_HARNESS") == "1"
PROBE_TIMEOUT = 15
HARNESS_TIMEOUT = 60
PIN_LINE_PREFIX = '{"snapshot":'
_HARNESS_BINARIES = ("opencode", "codex")
_ISOLATION_BINARIES = ("bwrap", "unshare", "ip", "capsh")


def _missing_prerequisite() -> str | None:
    if not os.environ.get("MOLT_KERNEL_BIN"):
        return "MOLT_KERNEL_BIN is not set"
    for name in (*_HARNESS_BINARIES, *_ISOLATION_BINARIES):
        if shutil.which(name) is None:
            return f"{name} is not installed"
    return None


_missing = _missing_prerequisite()
if _missing is not None and REQUIRE_REAL:
    pytest.fail(
        f"BLOCKED prerequisite: {_missing} (MOLT_REQUIRE_REAL_HARNESS=1)",
        pytrace=False,
    )

MANAGED_FILES = ["opencode.json", ".opencode/agents/demo.md", "a-only.txt"]
A_JSON = '{"instructions": ["a-only-instructions.json"]}\n'
B_JSON = '{"instructions": ["b-only-instructions.json"]}\n'
A_AGENT = "---\ndescription: Pinned A agent\nmode: subagent\n---\nPinned A input.\n"
B_AGENT = "---\ndescription: Pinned B agent\nmode: subagent\n---\nPinned B input.\n"
A_ONLY = b"pinned-A-only-object\n"

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def require_real_harness_prerequisites():
    """Skip case by case so the ordinary entry exits 0, not pytest's 5.

    A module-level ``pytest.skip`` collects no tests, which pytest reports as
    exit code 5.  The CI step treats 5 as a failure because it also covers a
    mistyped path or broken collection, so the ordinary missing-prerequisite
    path skips every collected case instead.
    """
    if _missing is not None:
        pytest.skip(
            f"real harness prerequisites unavailable: {_missing}; "
            "set MOLT_REQUIRE_REAL_HARNESS=1 to require them"
        )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _kernel_binary() -> Path:
    value = os.environ.get("MOLT_KERNEL_BIN")
    if not value:
        pytest.fail("BLOCKED prerequisite: set MOLT_KERNEL_BIN to the freshly built molt-kernel")
    path = Path(value).resolve()
    assert path.is_file(), path
    return path


def _harness_binary(name: str) -> Path:
    value = shutil.which(name)
    if value is None:
        message = f"{name} is not installed"
        if REQUIRE_REAL:
            pytest.fail(message + " (MOLT_REQUIRE_REAL_HARNESS=1)")
        pytest.skip(message)
    return Path(value).resolve()


def _prerequisite(name: str) -> Path:
    value = shutil.which(name)
    if value is None:
        pytest.fail(f"BLOCKED prerequisite: {name} is required for the controlled isolation")
    return Path(value).resolve()


def _kill_group(process: subprocess.Popen) -> None:
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except ProcessLookupError:
        pass


def _read_cmdline(pid: int) -> str:
    try:
        data = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (FileNotFoundError, ProcessLookupError):
        return ""
    return data.replace(b"\0", b" ").decode(errors="replace").strip()


def _find_process(marker: str, timeout: float = PROBE_TIMEOUT) -> int:
    """Find a host-visible pid whose cmdline contains ``marker``."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if marker in _read_cmdline(pid):
                return pid
        time.sleep(0.01)
    raise AssertionError(f"no host process references {marker}")


def _wait_file(path: Path, process: subprocess.Popen, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return
        if process.poll() is not None:
            raise AssertionError(f"process exited before {path.name}")
        time.sleep(0.005)
    raise AssertionError(f"timed out waiting for {path.name}")


class IsolationTimeout(RuntimeError):
    def __init__(self, command: list[str], timeout: float, stdout: str, stderr: str):
        super().__init__(f"timeout after {timeout}s: {shlex.join(command)}")
        self.stdout = stdout
        self.stderr = stderr


class Isolation:
    """One disposable controlled boundary shared by probes, molt and harnesses.

    A bubblewrap sandbox makes the host root read-only, hides the content of
    the runtime host ``HOME``/XDG and the service/socket directories behind
    private tmpfs mounts, and re-exposes only the source checkout and Python
    prefix (read-only) plus one-time workspace/test temporary subtrees
    (writable). Host files outside those mounts stay visible read-only through
    ``--ro-bind / /``; isolation never claims to make them unreachable. A
    nested user+network namespace with loopback up and no external route wraps
    the actual command.
    """

    def __init__(self, base: Path, source_kernel: Path):
        self.base = base
        base.mkdir(mode=0o700, exist_ok=True)
        for name in (
            "empty-home", "empty-run", "empty-var", "empty-shm", "repo", "uv",
            "cwd", "home", "tmp", "runtime", "codex",
        ):
            (base / name).mkdir(mode=0o700, exist_ok=True)
        self.root = base.parent.resolve()
        self.repo = ROOT
        self.python = Path(sys.executable).absolute()
        self.resolved_python = self.python.resolve()
        self.uv_root = self._uv_root()
        self.kernel_source = source_kernel
        self.kernel = base / "molt-kernel"
        shutil.copy2(source_kernel, self.kernel)
        self.kernel.chmod(0o700)
        self.commands: list[dict] = []
        self.counter = 0
        self.host_home = Path(os.environ.get("HOME") or Path.home()).resolve()
        self.host_xdg = self._host_xdg()
        self.allowed_remounts = self._allowed_remounts()
        self.protected = self._protected_paths()
        self._assert_remount_overlap()
        self.host_probes = self._host_probes()
        self.hidden = self._hidden_paths()
        _prerequisite("bwrap")
        _prerequisite("unshare")
        _prerequisite("ip")

    def _allowed_remounts(self) -> tuple[Path, ...]:
        """Paths re-exposed after the protective tmpfs mounts."""
        paths = [self.repo, self.root]
        if self.uv_root is not None:
            paths.append(self.uv_root)
        return tuple(dict.fromkeys(paths))

    def _protected_paths(self) -> tuple[Path, ...]:
        """Runtime host paths whose content must stay hidden in the sandbox."""
        paths = {
            self.host_home,
            Path("/run"),
            Path("/tmp"),
            Path("/var/tmp"),
            Path("/dev/shm"),
            *self.host_xdg.values(),
        }
        return tuple(sorted((path.resolve() for path in paths), key=str))

    def _assert_remount_overlap(self) -> None:
        """Reject configurations where a remount re-exposes a protected path.

        ``--ro-bind / /`` is applied first, protected paths are hidden with
        tmpfs next, and the checkout, Python prefix and per-test root are
        remounted afterwards. A protected path inside one of those remount
        targets stays readable after the remount, so the run must stop before
        any binary starts. The declared remount targets themselves normally sit
        below ``$HOME`` or ``/tmp``; that nesting is the carve-out mechanism,
        and the post-remount probes verify that the rest of every protected
        path stays hidden.
        """
        overlaps = []
        for protected in self.protected:
            for allowed in self.allowed_remounts:
                if protected == allowed or allowed in protected.parents:
                    overlaps.append(f"{protected} inside {allowed}")
        if overlaps:
            pytest.fail(
                "BLOCKED prerequisite: protected host path is re-exposed by a "
                f"remount: {'; '.join(overlaps)}",
                pytrace=False,
            )

    def _uv_root(self) -> Path | None:
        candidate = Path.home().resolve() / ".local/share/uv/python"
        if candidate == self.resolved_python or candidate in self.resolved_python.parents:
            return candidate
        return None

    def _host_xdg(self) -> dict[str, Path]:
        defaults = {
            "XDG_CONFIG_HOME": ".config",
            "XDG_DATA_HOME": ".local/share",
            "XDG_STATE_HOME": ".local/state",
            "XDG_CACHE_HOME": ".cache",
        }
        paths = {}
        for variable, default in defaults.items():
            value = os.environ.get(variable)
            paths[variable] = (
                Path(value).resolve() if value else (self.host_home / default).resolve()
            )
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if runtime:
            paths["XDG_RUNTIME_DIR"] = Path(runtime).resolve()
        return paths

    def _exposed(self, path: Path) -> bool:
        for base in (self.repo, self.uv_root, self.root):
            if base is None:
                continue
            if path == base or path in base.parents or base in path.parents:
                return True
        return False

    def _host_probes(self) -> list[Path]:
        """Host-only paths that must be unreachable inside the sandbox."""
        candidates = [
            self.host_home / ".ssh",
            self.host_home / ".config",
            self.host_home / ".codex",
            self.host_home / ".local/state",
            self.host_home / ".config/opencode",
            self.host_home / ".config/codex",
            self.host_home / ".local/share/opencode",
            self.host_home / ".local/state/molt",
            *self.host_xdg.values(),
        ]
        return sorted({path for path in candidates if path.exists() and not self._exposed(path)})

    def _hidden_paths(self) -> list[Path]:
        """Runtime host paths hidden behind private tmpfs mounts."""
        candidates = [self.host_home, Path("/run"), Path("/dev/shm"), Path("/tmp"), Path("/var/tmp")]
        for path in self.host_xdg.values():
            if path != self.host_home and self.host_home not in path.parents:
                candidates.append(path)
        hidden: list[Path] = []
        for path in candidates:
            if any(path == parent or parent in path.parents for parent in hidden):
                continue
            hidden.append(path)
        return hidden

    def command(self, argv: list[str] | tuple[str, ...]) -> list[str]:
        command = ["bwrap", "--ro-bind", "/", "/"]
        for path in self.hidden:
            command += ["--tmpfs", str(path)]
        command += [
            "--dev", "/dev", "--proc", "/proc",
            "--bind", str(self.root), str(self.root),
            "--ro-bind", str(self.repo), str(self.repo),
        ]
        if self.uv_root is not None:
            command += ["--ro-bind", str(self.uv_root), str(self.uv_root)]
        command += [
            "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--die-with-parent",
            "--chdir", str(self.base / "cwd"),
            "--",
            "unshare", "-Urn", "sh", "-c", 'ip link set lo up; exec "$@"', "sh",
            *[str(item) for item in argv],
        ]
        return command

    def env(self, extra: dict | None = None) -> dict:
        environment = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.base / "home"),
            "XDG_CONFIG_HOME": str(self.base / "home/config"),
            "XDG_DATA_HOME": str(self.base / "home/data"),
            "XDG_CACHE_HOME": str(self.base / "home/cache"),
            "XDG_STATE_HOME": str(self.base / "home/state"),
            "XDG_RUNTIME_DIR": str(self.base / "runtime"),
            "TMPDIR": str(self.base / "tmp"),
            "CODEX_HOME": str(self.base / "codex"),
            "MOLT_KERNEL_BIN": str(self.kernel),
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": str(self.repo),
            "LANG": "C.UTF-8",
        }
        if extra:
            environment.update({key: str(value) for key, value in extra.items()})
        return environment

    def popen(
        self, argv: list[str], *, env: dict | None = None,
        stdout=None, stderr=None,
    ) -> subprocess.Popen:
        self.counter += 1
        environment = self.env(env)
        return subprocess.Popen(
            self.command(argv), cwd=str(self.base), env=environment,
            stdout=subprocess.PIPE if stdout is None else stdout,
            stderr=subprocess.PIPE if stderr is None else stderr,
            text=True, start_new_session=True,
        )

    def run(
        self, argv: list[str], *, timeout: float = PROBE_TIMEOUT, env: dict | None = None,
        label: str = "",
    ) -> subprocess.CompletedProcess:
        self.counter += 1
        environment = self.env(env)
        command = self.command(argv)
        started = time.monotonic()
        process = subprocess.Popen(
            command, cwd=str(self.base), env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
        )
        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(process)
            stdout, stderr = process.communicate(timeout=5)
        self.commands.append({
            "label": label, "command": command, "cwd": str(self.base / "cwd"),
            "timeout": timeout, "returncode": process.returncode,
            "duration": round(time.monotonic() - started, 3),
            "stdout": stdout, "stderr": stderr,
        })
        if timed_out:
            raise IsolationTimeout(command, timeout, stdout, stderr)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)

    def flush_evidence(self, test_name: str) -> None:
        root = os.environ.get("MOLT_EVIDENCE_DIR")
        if not root:
            return
        directory = Path(root) / _slug(test_name)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / "isolation-commands.jsonl"
        with path.open("w", encoding="utf-8") as handle:
            for entry in self.commands:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        path.chmod(0o600)


def _slug(name: str) -> str:
    return "".join(
        character if character.isalnum() or character in "-_" else "_" for character in name
    )


def _record(test_name: str, name: str, data: str | bytes) -> None:
    root = os.environ.get("MOLT_EVIDENCE_DIR")
    if not root:
        return
    directory = Path(root) / _slug(test_name)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    path.chmod(0o600)


def _molt(
    iso: Isolation, *arguments: str, timeout: float = PROBE_TIMEOUT,
) -> subprocess.CompletedProcess:
    return iso.run(
        [str(iso.python), "-B", "-m", "molt", *arguments], timeout=timeout, label="molt",
    )


def _json(result: subprocess.CompletedProcess) -> dict | list:
    assert result.returncode == 0, f"command failed ({result.returncode}): {result.stderr}"
    return json.loads(result.stdout)


@dataclass
class Project:
    workspace: Path
    config: Path
    edit_root: Path
    export_root: Path
    edit: Path
    snapshot: str


def _new_workspace(iso: Isolation, root: Path) -> tuple[Path, Path, Path, Path]:
    workspace = root / "v"
    edit_root = root / "edit"
    export_root = root / "export"
    for directory in (edit_root, export_root):
        directory.mkdir(mode=0o700)
    config = root / "project.json"
    config.write_text(json.dumps({
        "workspace": "v", "edits": "edit", "exports": "export", "files": MANAGED_FILES,
    }), encoding="utf-8")
    config.chmod(0o600)
    initialized = _json(_molt(
        iso, "version", "--workspace", str(workspace), "init",
        "--kernel", str(iso.kernel), "--synthetic",
    ))
    assert initialized["provenance"] == "synthetic"
    return workspace, config, edit_root, export_root


def _begin_project(
    iso: Isolation, workspace: Path, config: Path, edit_root: Path, export_root: Path,
) -> Project:
    started = _json(_molt(iso, "project", "--config", str(config), "begin"))
    edit = Path(started["edit"])
    assert edit.is_relative_to(edit_root)
    assert started["generation"] == 0
    project = Project(workspace, config, edit_root, export_root, edit, "")
    _write_a(project)
    saved = _save(iso, project, "pin A input", "setup", "A")
    project.snapshot = saved["snapshot"]
    assert saved["changed"] is True
    return project


def _write_a(project: Project) -> None:
    (project.edit / "opencode.json").write_text(A_JSON, encoding="utf-8")
    agent = project.edit / ".opencode/agents/demo.md"
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text(A_AGENT, encoding="utf-8")
    (project.edit / "a-only.txt").write_bytes(A_ONLY)


def _write_b(project: Project) -> None:
    (project.edit / "opencode.json").write_text(B_JSON, encoding="utf-8")
    (project.edit / ".opencode/agents/demo.md").write_text(B_AGENT, encoding="utf-8")
    (project.edit / "a-only.txt").unlink()


def _save(iso: Isolation, project: Project, reason: str, test_name: str, tag: str) -> dict:
    result = _json(_molt(
        iso, "project", "--config", str(project.config), "save", "--reason", reason,
    ))
    _record(test_name, f"save-{tag}.json", json.dumps(result, ensure_ascii=False, indent=2))
    return result


def _save_b(iso: Isolation, project: Project, test_name: str) -> dict:
    _write_b(project)
    saved = _save(iso, project, "move active to B", test_name, "B")
    assert saved["snapshot"] != project.snapshot
    return saved


def _status(iso: Isolation, project: Project) -> dict:
    return _json(_molt(iso, "version", "--workspace", str(project.workspace), "status"))


def _object_path(project: Project, data: bytes) -> Path:
    digest = _sha256(data)
    return project.workspace / "state/objects/sha256" / digest[:2] / digest[2:4] / digest


def _file_state(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _export_entries(project: Project) -> list[str]:
    if not project.export_root.exists():
        return []
    return sorted(path.name for path in project.export_root.iterdir())


def _tree_snapshot(root: Path) -> dict[str, tuple]:
    snapshot = {}
    for path in (root, *sorted(root.rglob("*"))):
        mode = path.lstat().st_mode
        content = None
        if stat.S_ISREG(mode):
            content = _sha256(path.read_bytes())
        elif stat.S_ISLNK(mode):
            content = os.readlink(path)
        snapshot[str(path.relative_to(root))] = (stat.S_IMODE(mode), content)
    return snapshot


def _assert_no_pin(stderr: str) -> None:
    for line in stderr.splitlines():
        stripped = line.strip()
        if not stripped.startswith(PIN_LINE_PREFIX):
            continue
        try:
            value = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        assert not (isinstance(value, dict) and set(value) == {"snapshot", "tree"}), line


def _assert_no_residue(root: Path) -> None:
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        cmdline = _read_cmdline(int(entry.name))
        if str(root) in cmdline:
            found.append((int(entry.name), cmdline))
    assert not found, f"residual processes referencing {root}: {found}"


def _assert_isolation(iso: Isolation, test_name: str) -> dict:
    snippet = (
        "import socket\n"
        "names = sorted(name for _, name in socket.if_nameindex())\n"
        "if names != ['lo']:\n"
        "    raise SystemExit('unexpected interfaces: %r' % (names,))\n"
        "default = False\n"
        "with open('/proc/net/route') as handle:\n"
        "    next(handle)\n"
        "    for line in handle:\n"
        "        fields = line.split()\n"
        "        if len(fields) > 7 and fields[1] == '00000000' and fields[7] == '00000000':\n"
        "            default = True\n"
        "if default:\n"
        "    raise SystemExit('default route present')\n"
        "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(); p = s.getsockname()[1]\n"
        "c = socket.create_connection(('127.0.0.1', p), 2); c.close(); s.close()\n"
        "print('loopback-ok')\n"
        "t = socket.socket(); t.settimeout(2)\n"
        "try:\n"
        "    t.connect(('192.0.2.1', 443)); print('external-reachable')\n"
        "except OSError as exc:\n"
        "    print('external-blocked', type(exc).__name__, str(exc))\n"
    )
    result = iso.run([str(iso.python), "-B", "-c", snippet], label="isolation-network")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        pytest.fail(f"BLOCKED prerequisite: controlled isolation unavailable: {detail}")
    assert "loopback-ok" in result.stdout, result.stdout
    assert "external-blocked" in result.stdout, result.stdout
    suffix = f"{os.getpid()}-{time.monotonic_ns()}"
    sentinels: list[Path] = []
    for path in iso.protected:
        if not path.is_dir():
            continue
        sentinel = path / f".molt-host-sentinel-{suffix}"
        try:
            sentinel.write_text("host-only\n", encoding="utf-8")
            sentinel.chmod(0o600)
        except OSError:
            # Unwritable host locations (/run) are covered by the emptiness
            # probes below instead.
            continue
        sentinels.append(sentinel)
    root_probe = Path("/molt-isolation-root-probe")
    etc_probe = Path("/etc/molt-isolation-root-probe")
    repo_probe = iso.repo / "molt-isolation-repo-probe"
    try:
        checks = [
            f'test ! -e {shlex.quote(str(probe))}' for probe in iso.host_probes
        ]
        checks += [
            *[f'test ! -e {shlex.quote(str(sentinel))}' for sentinel in sentinels],
            'test ! -e /run/user',
        ]
        # Protected paths that are not the declared remount carve-outs must be
        # empty after the tmpfs mounts; ancestors of a remount are covered by
        # their sentinels instead.
        for path in iso.protected:
            if any(path == item or path in item.parents for item in iso.allowed_remounts):
                continue
            checks.append(
                'test -z "$(find '
                f"{shlex.quote(str(path))}"
                ' -mindepth 1 -maxdepth 1 2>/dev/null)"'
            )
        checks += [
            'test -z "$(find /run -mindepth 1 -maxdepth 1 2>/dev/null)"',
            'test -z "$(find /dev/shm -mindepth 1 -maxdepth 1 2>/dev/null)"',
            # The root mount itself must be read-only, not merely unwritable
            # for the unmapped host uid.
            """awk '$5 == "/" { seen = 1; if ($6 !~ /^ro(,|$)/) bad = 1 } """
            """END { exit (seen && !bad) ? 0 : 1 }' /proc/self/mountinfo""",
            f"if printf x > {shlex.quote(str(root_probe))} 2>/dev/null; then "
            f"rm -f {shlex.quote(str(root_probe))}; exit 1; fi",
            f"if printf x > {shlex.quote(str(etc_probe))} 2>/dev/null; then "
            f"rm -f {shlex.quote(str(etc_probe))}; exit 1; fi",
            f"if printf x > {shlex.quote(str(repo_probe))} 2>/dev/null; then "
            f"rm -f {shlex.quote(str(repo_probe))}; exit 1; fi",
            f'touch {shlex.quote(str(iso.base / "cwd/write-probe"))}',
            f'touch {shlex.quote(str(iso.base / "tmp/private-probe"))}',
            "echo hidden-ok",
        ]
        hidden = iso.run(["sh", "-c", " && ".join(checks)], label="isolation-paths")
        if hidden.returncode != 0 or "hidden-ok" not in hidden.stdout:
            detail = (hidden.stderr or hidden.stdout).strip()
            pytest.fail(
                "BLOCKED prerequisite: controlled isolation did not hide host paths: "
                f"{detail}; probes={[str(path) for path in iso.host_probes]}; "
                f"sentinels={[str(path) for path in sentinels]}"
            )
    finally:
        for sentinel in sentinels:
            sentinel.unlink(missing_ok=True)
    identity = iso.run(["sh", "-c", "id -u; id -g"], label="isolation-identity")
    assert identity.returncode == 0, identity.stderr
    uid, gid = [line.strip() for line in identity.stdout.splitlines()[:2]]
    facts = {
        "mechanism": "bubblewrap ro-bind / + nested unshare -Urn",
        "host_uid": os.getuid(), "host_gid": os.getgid(),
        "namespace_uid": uid, "namespace_gid": gid,
        "network": result.stdout.strip().splitlines(),
        "hidden_paths": hidden.stdout.strip(),
        "host_probes": [str(path) for path in iso.host_probes],
        "protected_paths": [str(path) for path in iso.protected],
        "allowed_remounts": [str(path) for path in iso.allowed_remounts],
        "host_sentinels": [str(path) for path in sentinels],
        "root_mount_read_only": True,
        "hidden_mounts": [str(path) for path in iso.hidden],
        "writable_root": str(iso.root),
        "repo": str(iso.repo), "root": str(iso.base),
        "kernel_source": str(iso.kernel_source),
        "kernel_sha256": _sha256(iso.kernel.read_bytes()),
    }
    _record(test_name, "isolation.json", json.dumps(facts, ensure_ascii=False, indent=2))
    return facts


def _probe_version(iso: Isolation, binary: Path) -> str:
    result = iso.run([str(binary), "--version"], timeout=PROBE_TIMEOUT, label="version-probe")
    if result.returncode != 0:
        pytest.fail(
            f"{binary} --version failed inside isolation: {result.returncode}: {result.stderr}"
        )
    assert result.stdout.strip(), result.stderr
    return result.stdout.strip()


def _record_harness(test_name: str, binary: Path, version: str) -> None:
    _record(test_name, "harness.json", json.dumps({
        "binary": str(binary), "sha256": _sha256(binary.read_bytes()), "version": version,
    }, ensure_ascii=False, indent=2))


def _isolate_codex_home(iso: Isolation, test_name: str) -> Path:
    config = iso.base / "codex/config.toml"
    config.write_text(
        "# Synthetic CODEX_HOME for tests/test_real_harness_pinned_inputs.py\n",
        encoding="utf-8",
    )
    config.chmod(0o600)
    _record(test_name, "codex-config.toml", config.read_text(encoding="utf-8"))
    return config


class Gate:
    def __init__(self, directory: Path):
        directory.mkdir(mode=0o700, exist_ok=True)
        self.directory = directory
        self.armed = directory / "armed.txt"
        self.release = directory / "release"
        self.wrapper = directory / "opencode"
        self.wrapper.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            "{\n"
            '    printf "pid=%s\\n" "$$"\n'
            '    printf "cwd=%s\\n" "$PWD"\n'
            '    printf "argv=%s\\n" "$*"\n'
            '    printf "home=%s\\n" "${HOME:-}"\n'
            '} > "$GATE_ARMED"\n'
            "i=0\n"
            'while [ ! -e "$GATE_RELEASE" ]; do\n'
            "    i=$((i + 1))\n"
            '    if [ "$i" -gt 6000 ]; then echo "gate timeout" >&2; exit 97; fi\n'
            "    sleep 0.01\n"
            "done\n"
            'exec "$REAL_OPENCODE" "$@"\n',
            encoding="utf-8",
        )
        self.wrapper.chmod(0o700)

    def environment(self, real_binary: Path) -> dict:
        return {
            "PATH": f"{self.directory}:/usr/local/bin:/usr/bin:/bin",
            "GATE_ARMED": str(self.armed),
            "GATE_RELEASE": str(self.release),
            "REAL_OPENCODE": str(real_binary),
        }

    def release_gate(self) -> None:
        self.release.write_text("release\n", encoding="utf-8")

    def read_armed(self) -> dict:
        lines = self.armed.read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines if "=" in line)


class KernelServer:
    def __init__(self, iso: Isolation, state: Path):
        self.iso = iso
        self.state = state
        self.log_path = iso.base / "kernel-server.log"
        self.log = self.log_path.open("wb")
        self.process = iso.popen(
            [str(iso.kernel), "serve", "--state", str(state)],
            stdout=self.log, stderr=self.log,
        )

    def __enter__(self) -> KernelServer:
        socket = self.state / "kernel.sock"
        deadline = time.monotonic() + 5
        while True:
            if self.process.poll() is not None:
                pytest.fail(f"kernel exited: {self._log_text()}")
            try:
                with KernelClient(str(socket), timeout=0.2):
                    return self
            except (OSError, ConnectionError):
                if time.monotonic() >= deadline:
                    pytest.fail(f"kernel startup timed out: {self._log_text()}")
                time.sleep(0.01)

    def _log_text(self) -> str:
        self.log.flush()
        return self.log_path.read_text(errors="replace")

    def __exit__(self, *_exc) -> None:
        try:
            os.killpg(os.getpgid(self.process.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            _kill_group(self.process)
            self.process.wait(timeout=5)
        self.log.close()


def _project_under(iso: Isolation, root: Path) -> tuple[Project, KernelServer]:
    workspace, config, edit_root, export_root = _new_workspace(iso, root)
    server = KernelServer(iso, workspace / "state")
    try:
        server.__enter__()
        project = _begin_project(iso, workspace, config, edit_root, export_root)
    except BaseException:
        server.__exit__(None, None, None)
        raise
    return project, server


VOLATILE_STATE_DIRS = {
    "work", "log", "logs", "sessions", "archived_sessions", "app-server-control",
    "app-server-daemon", "shell", "tool-output", "snapshot", "worktree", "storage",
    "repos", "router-backup",
}
VOLATILE_STATE_NAMES = {"opencode.db", "opencode.db-wal", "opencode.db-shm", "history.jsonl"}
VOLATILE_STATE_SUFFIXES = (".sqlite", ".sqlite-wal", ".sqlite-shm")


def _volatile_state(path: Path) -> bool:
    if path.name in VOLATILE_STATE_NAMES or path.name.endswith(VOLATILE_STATE_SUFFIXES):
        return True
    if path.name.startswith(("logs_", "log_")):
        return True
    return any(part in VOLATILE_STATE_DIRS for part in path.parts)


def _real_state_snapshot(exclude: Path | None) -> dict[str, tuple]:
    roots = [
        Path.home() / ".local/state/molt",
        Path.home() / ".config/opencode",
        Path.home() / ".local/share/opencode",
        Path.home() / ".codex",
        Path.home() / ".config/codex",
    ]
    snapshot = {}
    for root in roots:
        if not root.exists():
            continue
        for directory, dirnames, filenames in os.walk(root):
            current = Path(directory)
            if exclude is not None:
                dirnames[:] = [name for name in dirnames if (current / name) != exclude]
            dirnames[:] = [name for name in dirnames if not _volatile_state(current / name)]
            for name in dirnames + filenames:
                path = current / name
                if _volatile_state(path):
                    continue
                if exclude is not None and (path == exclude or exclude in path.parents):
                    continue
                info = path.lstat()
                detail = os.readlink(path) if stat.S_ISLNK(info.st_mode) else None
                snapshot[str(path)] = (
                    stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode),
                    info.st_size, info.st_mtime_ns, info.st_uid, detail,
                )
    return snapshot


@pytest.fixture(scope="session", autouse=True)
def real_state_guard():
    evidence = os.environ.get("MOLT_EVIDENCE_DIR")
    exclude = Path(evidence).resolve() if evidence else None
    before = _real_state_snapshot(exclude)
    yield
    after = _real_state_snapshot(exclude)
    if before != after:
        changed = sorted(set(before) | set(after))
        changed = [name for name in changed if before.get(name) != after.get(name)][:20]
        pytest.fail(f"real user state changed during the run: {changed}")


@pytest.fixture(autouse=True)
def no_residue(tmp_path: Path):
    yield
    _assert_no_residue(tmp_path)


def _gated_opencode(tmp_path: Path, iso: Isolation, test_name: str, mode: str,
                    opencode: Path) -> None:
    project, server = _project_under(iso, tmp_path)
    try:
        reference = _json(_molt(
            iso, "project", "--config", str(project.config), "read-tree",
        ))
        reference_tree = Path(reference["tree"])
        reference_before = _tree_snapshot(reference_tree)

        gate = Gate(tmp_path / "gate")
        command = [
            str(iso.python), "-B", "-m", "molt", "project", "--config", str(project.config),
            "opencode", "--", "debug", mode,
        ]
        process = iso.popen(command, env=gate.environment(opencode))
        try:
            _wait_file(gate.armed, process, PROBE_TIMEOUT)
            assert process.poll() is None
            pin_line = process.stderr.readline()
            if not pin_line:
                raise AssertionError("molt emitted no pin before the gate")
            pin = json.loads(pin_line)
            _record(test_name, "gate-armed.txt", gate.armed.read_text(encoding="utf-8"))
            _record(test_name, "pin.json", json.dumps(pin, ensure_ascii=False, indent=2))

            assert pin.keys() == {"snapshot", "tree"}
            assert pin["snapshot"] == project.snapshot
            assert not pin["snapshot"].startswith("sha256:")
            tree_a = Path(pin["tree"])
            assert tree_a.is_dir()
            assert tree_a != reference_tree
            assert tree_a.is_relative_to(project.export_root)
            armed = gate.read_armed()
            assert Path(armed["cwd"]) == tree_a
            assert armed["argv"] == f"--standalone debug {mode}"
            assert Path(armed["home"]).parent == tree_a.parent
            assert (tree_a / "a-only.txt").read_bytes() == A_ONLY
            assert _tree_snapshot(tree_a) == reference_before

            saved_b = _save_b(iso, project, test_name)
            status = _status(iso, project)
            _record(test_name, "status-after-b.json", json.dumps(status, ensure_ascii=False, indent=2))
            assert status["active"] == saved_b["snapshot"]
            assert status["active"] != project.snapshot
            assert status["generation"] >= 2
            assert tree_a.is_dir()

            pid = _find_process(str(gate.wrapper))
            before_release = _read_cmdline(pid)
            assert "gate/opencode" in before_release, before_release
            assert "molt" not in before_release, before_release

            gate.release_gate()
            after = ""
            released_cwd = ""
            deadline = time.monotonic() + HARNESS_TIMEOUT
            released_prefix = f"{opencode} --standalone"
            while time.monotonic() < deadline:
                after = _read_cmdline(pid)
                if after.startswith(released_prefix):
                    try:
                        released_cwd = os.readlink(f"/proc/{pid}/cwd")
                    except OSError:
                        released_cwd = ""
                    break
                if process.poll() is not None:
                    break
                time.sleep(0.002)
            try:
                stdout, stderr = process.communicate(timeout=HARNESS_TIMEOUT)
            except subprocess.TimeoutExpired:
                _kill_group(process)
                process.communicate(timeout=5)
                pytest.fail(f"harness timed out after {HARNESS_TIMEOUT}s: {after}")
            _record(test_name, "cmdline-before.txt", before_release + "\n")
            _record(test_name, "cmdline-after.txt", after + "\n")
            _record(test_name, "harness-stdout.txt", stdout)
            _record(test_name, "harness-stderr.txt", pin_line + stderr)
            assert process.returncode == 0, stderr
            assert after.startswith(released_prefix), after
            assert "gate/opencode" not in after, after
            assert "molt" not in after, after
            _record(test_name, "released-cwd.txt", released_cwd + "\n")
            assert Path(released_cwd) == tree_a

            if mode == "agents":
                agents = json.loads(stdout)
                assert isinstance(agents, list)
                assert any(
                    agent.get("id") == "demo"
                    and agent.get("description") == "Pinned A agent"
                    for agent in agents
                ), stdout
                assert "Pinned B agent" not in stdout
                assert "b-only-instructions.json" not in stdout
            else:
                entries = json.loads(stdout)
                assert isinstance(entries, list)
                project_config = str(tree_a / "opencode.json")
                match = [entry for entry in entries if entry.get("path") == project_config]
                assert match, stdout
                assert match[0]["info"] == {"instructions": ["a-only-instructions.json"]}
                assert "b-only-instructions.json" not in stdout
                assert project_config in stdout

            assert _tree_snapshot(tree_a) == reference_before
            assert _tree_snapshot(reference_tree) == reference_before
        finally:
            if process.poll() is None:
                _kill_group(process)
                process.communicate(timeout=5)
    finally:
        server.__exit__(None, None, None)
    iso.flush_evidence(test_name)


def test_opencode_agents_keep_pinned_a_after_b_active(tmp_path: Path) -> None:
    test_name = "opencode-agents-pinned-a"
    opencode = _harness_binary("opencode")
    iso = Isolation(tmp_path / "isolation", _kernel_binary())
    _assert_isolation(iso, test_name)
    _record_harness(test_name, opencode, _probe_version(iso, opencode))
    _gated_opencode(tmp_path, iso, test_name, "agents", opencode)


def test_opencode_config_keeps_pinned_a_after_b_active(tmp_path: Path) -> None:
    test_name = "opencode-config-pinned-a"
    opencode = _harness_binary("opencode")
    iso = Isolation(tmp_path / "isolation", _kernel_binary())
    _assert_isolation(iso, test_name)
    _record_harness(test_name, opencode, _probe_version(iso, opencode))
    _gated_opencode(tmp_path, iso, test_name, "config", opencode)


def test_codex_sandbox_reads_pinned_a_after_b_active(tmp_path: Path) -> None:
    test_name = "codex-read-pinned-a"
    codex = _harness_binary("codex")
    iso = Isolation(tmp_path / "isolation", _kernel_binary())
    _isolate_codex_home(iso, test_name)
    _assert_isolation(iso, test_name)
    _record_harness(test_name, codex, _probe_version(iso, codex))
    project, server = _project_under(iso, tmp_path)
    try:
        pinned = _json(_molt(
            iso, "project", "--config", str(project.config), "read-tree",
        ))
        tree_a = Path(pinned["tree"])
        assert pinned["snapshot"] == project.snapshot
        assert (tree_a / "a-only.txt").read_bytes() == A_ONLY

        saved_b = _save_b(iso, project, test_name)
        status = _status(iso, project)
        _record(test_name, "status-after-b.json", json.dumps(status, ensure_ascii=False, indent=2))
        assert status["active"] == saved_b["snapshot"]
        assert status["active"] != project.snapshot
        pinned_b = _json(_molt(
            iso, "project", "--config", str(project.config), "read-tree",
        ))
        assert not (Path(pinned_b["tree"]) / "a-only.txt").exists()
        assert Path(pinned_b["tree"]) != tree_a

        result = iso.run([
            str(codex), "sandbox", "-P", ":read-only", "--",
            "sh", "-c", 'cat "$1"', "sh", str(tree_a / "a-only.txt"),
        ], timeout=HARNESS_TIMEOUT, label="codex-sandbox-read")
        _record(test_name, "codex-read.json", json.dumps({
            "command": result.args, "returncode": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr,
        }, ensure_ascii=False, indent=2))
        assert result.returncode == 0, result.stderr
        assert result.stdout.encode() == A_ONLY
        assert _sha256(result.stdout.encode()) == _sha256(A_ONLY)
        assert _tree_snapshot(tree_a)["a-only.txt"][1] == _sha256(A_ONLY)
    finally:
        server.__exit__(None, None, None)
    iso.flush_evidence(test_name)


def _negative_object_case(tmp_path: Path, *, corrupt: bool) -> None:
    test_name = "corrupt-object" if corrupt else "missing-object"
    iso = Isolation(tmp_path / "isolation", _kernel_binary())
    _assert_isolation(iso, test_name)
    project, server = _project_under(iso, tmp_path)
    try:
        object_path = _object_path(project, A_ONLY)
        assert object_path.read_bytes() == A_ONLY

        fake_bin = tmp_path / "fakebin"
        fake_bin.mkdir(mode=0o700)
        marker = tmp_path / "harness-started"
        fake = fake_bin / "opencode"
        fake.write_text(
            "#!/bin/sh\n"
            'printf "started\\n" > "$MOLT_FAKE_MARKER"\n'
            "exit 0\n",
            encoding="utf-8",
        )
        fake.chmod(0o700)
        environment = {"PATH": f"{fake_bin}:/usr/local/bin:/usr/bin:/bin",
                       "MOLT_FAKE_MARKER": str(marker)}

        exports_before = _export_entries(project)
        index = project.workspace / "project-state/trees.jsonl"
        index_before = _file_state(index)
        current_ref = project.workspace / "state/refs/current.json"
        current_before = _file_state(current_ref)
        generation_before = _status(iso, project)["generation"]

        if corrupt:
            object_path.chmod(0o600)
            object_path.write_bytes(b"corrupted-object-bytes\n")
        else:
            quarantine = tmp_path / "quarantine"
            quarantine.mkdir(mode=0o700)
            shutil.move(object_path, quarantine / "object")

        result = iso.run([
            str(iso.python), "-B", "-m", "molt", "project", "--config",
            str(project.config), "opencode", "--", "debug", "agents",
        ], env=environment, timeout=30, label="failing-opencode")
        _record(test_name, "failure.json", json.dumps({
            "command": result.args, "returncode": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr,
        }, ensure_ascii=False, indent=2))

        assert result.returncode == 1, result.stderr
        expected = "integrity_error" if corrupt else "io_error"
        assert expected in result.stderr, result.stderr
        _assert_no_pin(result.stderr)
        assert result.stdout == ""
        assert not marker.exists()
        assert _export_entries(project) == exports_before
        assert _file_state(index) == index_before
        assert _file_state(current_ref) == current_before
        assert json.loads(current_before)["generation"] == generation_before
    finally:
        server.__exit__(None, None, None)
    iso.flush_evidence(test_name)


def test_missing_object_fails_before_pin(tmp_path: Path) -> None:
    _negative_object_case(tmp_path, corrupt=False)


def test_corrupt_object_fails_before_pin(tmp_path: Path) -> None:
    _negative_object_case(tmp_path, corrupt=True)


def test_export_corrupt_pinned_a_while_b_active(tmp_path: Path) -> None:
    test_name = "export-corrupt-a"
    iso = Isolation(tmp_path / "isolation", _kernel_binary())
    _assert_isolation(iso, test_name)
    project, server = _project_under(iso, tmp_path)
    try:
        snapshot_a = project.snapshot
        saved_b = _save_b(iso, project, test_name)
        status = _status(iso, project)
        assert status["active"] == saved_b["snapshot"]

        object_path = _object_path(project, A_ONLY)
        object_path.chmod(0o600)
        object_path.write_bytes(b"corrupted-object-bytes\n")
        into = tmp_path / "explicit-export"
        into.mkdir(mode=0o700)
        result = _molt(iso, "version", "--workspace", str(project.workspace),
                       "export", snapshot_a, "--into", str(into))
        _record(test_name, "export.json", json.dumps({
            "command": result.args, "returncode": result.returncode,
            "stdout": result.stdout, "stderr": result.stderr,
        }, ensure_ascii=False, indent=2))
        assert result.returncode == 1
        assert "integrity_error" in result.stderr
        assert result.stdout == ""
        assert list(into.iterdir()) == []
    finally:
        server.__exit__(None, None, None)
    iso.flush_evidence(test_name)


def _capsh_drop(argv: list[str]) -> list[str]:
    _prerequisite("capsh")
    return [
        "capsh", "--drop=cap_dac_override,cap_dac_read_search", "--",
        "-c", "exec " + shlex.join([str(item) for item in argv]),
    ]


def test_codex_sandbox_denies_writes(tmp_path: Path) -> None:
    test_name = "codex-deny-writes"
    codex = _harness_binary("codex")
    iso = Isolation(tmp_path / "isolation", _kernel_binary())
    _isolate_codex_home(iso, test_name)
    _assert_isolation(iso, test_name)
    _record_harness(test_name, codex, _probe_version(iso, codex))
    project, server = _project_under(iso, tmp_path)
    try:
        pinned = _json(_molt(
            iso, "project", "--config", str(project.config), "read-tree",
        ))
        tree_a = Path(pinned["tree"])
        outside = tmp_path / "outside"
        outside.mkdir(mode=0o700)
        target = outside / "writable-target.txt"
        target.write_bytes(b"outside-baseline\n")
        target.chmod(0o600)

        sandbox_read = iso.run(_capsh_drop([
            str(codex), "sandbox", "-P", ":read-only", "--",
            "sh", "-c", 'cat "$1"', "sh", str(tree_a / "a-only.txt"),
        ]), timeout=HARNESS_TIMEOUT, label="sandbox-read")
        assert sandbox_read.returncode == 0, sandbox_read.stderr
        assert sandbox_read.stdout.encode() == A_ONLY

        outside_write = iso.run(_capsh_drop([
            "sh", "-c", 'printf "outside-writable\\n" > "$1"', "sh", str(target),
        ]), timeout=HARNESS_TIMEOUT, label="outside-sandbox-write")
        assert outside_write.returncode == 0, outside_write.stderr
        assert target.read_bytes() == b"outside-writable\n"

        permission_probe = tree_a / ".permission-probe"
        permission_result = iso.run(_capsh_drop([
            "sh", "-c", 'printf X > "$1"', "sh", str(permission_probe),
        ]), timeout=HARNESS_TIMEOUT, label="tree-permission-probe")
        assert permission_result.returncode != 0, permission_result.stdout
        assert not permission_probe.exists()

        tree_before = _tree_snapshot(tree_a)
        target_before = target.read_bytes()

        inside_result = iso.run(_capsh_drop([
            str(codex), "sandbox", "-P", ":read-only", "--",
            "sh", "-c", 'printf X > "$1"; rc=$?; echo attempted; exit $rc', "sh",
            str(tree_a / "sandbox-write.txt"),
        ]), timeout=HARNESS_TIMEOUT, label="sandbox-write-inside")
        outside_result = iso.run(_capsh_drop([
            str(codex), "sandbox", "-P", ":read-only", "--",
            "sh", "-c", 'printf X > "$1"; rc=$?; echo attempted; exit $rc', "sh",
            str(target),
        ]), timeout=HARNESS_TIMEOUT, label="sandbox-write-outside")

        _record(test_name, "write-probe.json", json.dumps({
            "read": {"returncode": sandbox_read.returncode,
                     "stdout": sandbox_read.stdout, "stderr": sandbox_read.stderr},
            "outside_write": {"returncode": outside_write.returncode},
            "permission_probe": {"returncode": permission_result.returncode,
                                 "stderr": permission_result.stderr},
            "inside": {"returncode": inside_result.returncode,
                       "stdout": inside_result.stdout, "stderr": inside_result.stderr},
            "outside": {"returncode": outside_result.returncode,
                        "stdout": outside_result.stdout, "stderr": outside_result.stderr},
        }, ensure_ascii=False, indent=2))

        assert inside_result.returncode != 0
        assert "attempted" in inside_result.stdout
        assert not (tree_a / "sandbox-write.txt").exists()
        assert _tree_snapshot(tree_a) == tree_before

        assert outside_result.returncode != 0
        assert "attempted" in outside_result.stdout
        assert target.read_bytes() == target_before
        assert tree_before == _tree_snapshot(tree_a)
    finally:
        server.__exit__(None, None, None)
    iso.flush_evidence(test_name)
