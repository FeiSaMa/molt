"""Real harness conformance for pinned inputs (molt Block B, B-D1/B-D2).

The tests run the published ``opencode`` and ``codex`` binaries without model
calls, inside one controlled boundary profile:

* a bubblewrap sandbox with the host root read-only and a writable one-time
  workspace subtree;
* private ``HOME``/``XDG_*``/``TMPDIR``/``CODEX_HOME``; every runtime host
  protected path (HOME, all XDG base directories, ``/run``, ``/tmp``,
  ``/var/tmp``, ``/dev/shm``) is shadowed by an empty tmpfs, and only the
  declared carve-outs (checkout, uv Python prefix, one-time test root) are
  re-mounted after the shields;
* a nested network namespace with loopback up and no default route; the
  self-check verifies only loopback connectivity and never dials external
  addresses;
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
from isolation_plan import (
    BlockedPrerequisite,
    MountPlan,
    PathOrigin,
    ProtectedPath,
    Remount,
    normalize_path,
    path_expectations,
    plan_mounts,
)

from molt.kernel_client import KernelClient

ROOT = Path(__file__).resolve().parents[1]
REQUIRE_REAL = os.environ.get("MOLT_REQUIRE_REAL_HARNESS") == "1"
PROBE_TIMEOUT = 15
HARNESS_TIMEOUT = 60
PIN_LINE_PREFIX = '{"snapshot":'
ARMED_KEYS = frozenset({"pid", "cwd", "argv", "home"})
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


def parse_armed(text: str) -> dict[str, str] | None:
    """Parse the gate handshake, or ``None`` until it is complete.

    The wrapper publishes ``armed.txt`` with an atomic rename, but the reader
    still must not trust a path that merely exists: a previous run may have
    left a stray file, and a filesystem may expose the in-flight temporary
    name.  Only the exact key set with a non-empty value for every key counts.
    """
    armed: dict[str, str] = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        if not separator or key in armed:
            return None
        armed[key] = value
    if armed.keys() != ARMED_KEYS or not all(armed.values()):
        return None
    return armed


def _read_complete_armed(path: Path) -> dict[str, str] | None:
    try:
        return parse_armed(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None


def _wait_file(path: Path, process: subprocess.Popen, timeout: float) -> dict[str, str]:
    """Wait until ``path`` holds the complete gate handshake.

    ``Path.exists()`` is not enough: the four lines are only usable once the
    whole key set is present, so poll the parsed content instead of a fixed
    sleep.  Completion is checked before the exit status so a process that
    armed and then exited still yields its handshake.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        armed = _read_complete_armed(path)
        if armed is not None:
            return armed
        if process.poll() is not None:
            raise AssertionError(f"process exited before {path.name} was complete")
        time.sleep(0.005)
    raise AssertionError(f"timed out waiting for a complete {path.name}")


def _remount_flag(item: Remount) -> str:
    return "--ro-bind" if item.readonly else "--bind"


class IsolationTimeout(BlockedPrerequisite):
    def __init__(self, command: list[str], timeout: float, stdout: str, stderr: str):
        super().__init__(
            f"BLOCKED prerequisite: controlled isolation timed out after {timeout}s: "
            f"{shlex.join(command)}"
        )
        self.stdout = stdout
        self.stderr = stderr


class Isolation:
    """One disposable controlled boundary shared by probes, molt and harnesses.

    A bubblewrap sandbox makes the host root read-only, shadows every runtime
    host protected path (``HOME``, all XDG base directories, ``/run``,
    ``/tmp``, ``/var/tmp``, ``/dev/shm``) with an empty tmpfs, and re-exposes
    only the declared carve-outs after the shields: the source checkout and uv
    Python prefix (read-only) plus the one-time workspace/test root
    (writable). Host files outside those mounts stay visible read-only through
    ``--ro-bind / /``; isolation never claims to make them unreachable. A
    nested user+network namespace with loopback up and no default route wraps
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
        try:
            self.host_home = normalize_path(Path(os.environ.get("HOME") or Path.home()))
            self.host_xdg, self.xdg_origins = self._host_xdg()
            self.uv_root = self._uv_root()
            self.remounts = self._remounts()
            self.protections = self._protected_paths()
            self.protected = tuple(item.path for item in self.protections)
            self.plan = self._plan()
        except BlockedPrerequisite as error:
            pytest.fail(str(error), pytrace=False)
        self.host_probes = self._host_probes()
        self._assert_runtime_visible()
        _prerequisite("bwrap")
        _prerequisite("unshare")
        _prerequisite("ip")

    def _remounts(self) -> tuple[Remount, ...]:
        """Carve-outs re-exposed after every protective tmpfs shield.

        The one-time test root is writable so molten workspaces, private
        ``TMPDIR`` and harness scratch space work. The source checkout and the
        uv Python prefix are read-only: Python (including a symlinked ``.venv``
        interpreter), the stdlib and the test module have to stay readable,
        but the host copies must not be modified.
        """
        items = [Remount(self.root, readonly=False), Remount(self.repo, readonly=True)]
        if self.uv_root is not None:
            items.append(Remount(self.uv_root, readonly=True))
        return tuple(dict.fromkeys(items))

    def _protected_paths(self) -> tuple[ProtectedPath, ...]:
        """Runtime host paths whose content must stay hidden in the sandbox.

        The origin is kept because only ordinary HOME/default-XDG/system
        locations may carry the documented carve-outs; a custom XDG directory
        above a remount is rejected by :func:`plan_mounts`.
        """
        entries = [
            ProtectedPath(self.host_home, PathOrigin.HOME),
            ProtectedPath(Path("/run"), PathOrigin.SYSTEM),
            ProtectedPath(Path("/tmp"), PathOrigin.SYSTEM),
            ProtectedPath(Path("/var/tmp"), PathOrigin.SYSTEM),
            ProtectedPath(Path("/dev/shm"), PathOrigin.SYSTEM),
        ]
        entries.extend(
            ProtectedPath(path, self.xdg_origins[variable])
            for variable, path in self.host_xdg.items()
        )
        return tuple(sorted(entries, key=lambda item: str(item.path)))

    def _plan(self) -> MountPlan:
        return plan_mounts(self.protections, self.remounts)

    def _assert_runtime_visible(self) -> None:
        """The interpreter, stdlib and checkout must survive the shields."""
        needed = [
            self.python,
            self.resolved_python,
            Path(sys.prefix).resolve(),
            self.repo,
        ]
        hidden = []
        for path in needed:
            for shield in self.plan.shields:
                if shield == path or shield in path.parents:
                    if not any(
                        item.path == path or item.path in path.parents
                        for item in self.plan.remounts
                    ):
                        hidden.append(f"{path} hidden by {shield}")
                    break
        if hidden:
            pytest.fail(
                "BLOCKED prerequisite: runtime paths would be hidden by the "
                f"protective shields: {'; '.join(hidden)}",
                pytrace=False,
            )

    def _uv_root(self) -> Path | None:
        candidate = normalize_path(Path.home() / ".local/share/uv/python")
        if candidate == self.resolved_python or candidate in self.resolved_python.parents:
            return candidate
        return None

    def _host_xdg(self) -> tuple[dict[str, Path], dict[str, PathOrigin]]:
        """Return every XDG base directory and whether it is custom.

        A variable that is unset or resolves to its default (``$HOME/...`` for
        the four data directories, ``/run/user/<uid>`` for the runtime
        directory) keeps the documented carve-out allowance.  Any other value
        is user-selected private state and blocks remounts below it.
        """
        defaults = {
            "XDG_CONFIG_HOME": ".config",
            "XDG_DATA_HOME": ".local/share",
            "XDG_STATE_HOME": ".local/state",
            "XDG_CACHE_HOME": ".cache",
        }
        paths: dict[str, Path] = {}
        origins: dict[str, PathOrigin] = {}
        for variable, default in defaults.items():
            default_path = normalize_path(self.host_home / default)
            value = os.environ.get(variable)
            if value:
                path = normalize_path(Path(value))
                origin = (
                    PathOrigin.XDG_DEFAULT
                    if path == default_path
                    else PathOrigin.XDG_CUSTOM
                )
            else:
                path, origin = default_path, PathOrigin.XDG_DEFAULT
            paths[variable] = path
            origins[variable] = origin
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if runtime:
            path = normalize_path(Path(runtime))
            default_runtime = normalize_path(Path("/run/user") / str(os.getuid()))
            paths["XDG_RUNTIME_DIR"] = path
            origins["XDG_RUNTIME_DIR"] = (
                PathOrigin.XDG_DEFAULT
                if path == default_runtime
                else PathOrigin.XDG_CUSTOM
            )
        return paths, origins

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

    def command(self, argv: list[str] | tuple[str, ...]) -> list[str]:
        command = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
        # Apply the carve-outs once, then shadow *every* protected host path,
        # then apply the carve-outs again.  The first pass is fully covered by
        # the shields; the second pass is the only one left visible, so a
        # remount below HOME or /tmp cannot keep the rest of that protected
        # tree readable.  bwrap applies mounts in order.
        for item in self.plan.remounts:
            command += [_remount_flag(item), str(item.path), str(item.path)]
        for path in self.plan.shields:
            command += ["--tmpfs", str(path)]
        for item in self.plan.remounts:
            command += [_remount_flag(item), str(item.path), str(item.path)]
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
        try:
            process = subprocess.Popen(
                command, cwd=str(self.base), env=environment,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                start_new_session=True,
            )
        except OSError as error:
            raise BlockedPrerequisite(
                "BLOCKED prerequisite: cannot start controlled isolation: "
                f"{shlex.join(command)}: {error}"
            ) from error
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


_ISOLATION_CHECK = """\
import json
import os
import socket
import sys

spec = json.loads(sys.argv[1])
problems = []
observations = []


def fail(message):
    problems.append(message)


def unescape(value):
    out = []
    index = 0
    while index < len(value):
        if (
            value[index] == chr(92)
            and index + 3 < len(value)
            and all(char in "01234567" for char in value[index + 1:index + 4])
        ):
            out.append(chr(int(value[index + 1:index + 4], 8)))
            index += 4
        else:
            out.append(value[index])
            index += 1
    return "".join(out)


def mounts():
    table = {}
    with open("/proc/self/mountinfo", encoding="utf-8") as handle:
        for line in handle:
            left, separator, _right = line.partition(" - ")
            if not separator:
                continue
            fields = left.split()
            if len(fields) < 6:
                continue
            table.setdefault(unescape(fields[4]), []).append(fields[5].split(","))
    return table


table = mounts()
root_entries = table.get("/", [])
if not root_entries:
    fail("no mount entry for /")
elif any("ro" not in options for options in root_entries):
    fail("root mount is not read-only: %r" % (root_entries,))

for mount_point in spec["readonly"]:
    entries = table.get(mount_point)
    if not entries:
        fail("no mount entry for %s" % mount_point)
    elif "ro" not in entries[-1]:
        fail("mount %s is not read-only: %r" % (mount_point, entries[-1]))

for mount_point in spec["writable"]:
    entries = table.get(mount_point)
    if not entries:
        fail("no mount entry for %s" % mount_point)
    elif "ro" in entries[-1]:
        fail("mount %s is read-only: %r" % (mount_point, entries[-1]))

for probe in spec["absent"]:
    if os.path.lexists(probe):
        fail("host path is reachable: %s" % probe)

for case in spec["paths"]:
    path = case["path"]
    try:
        listed = sorted(os.listdir(path))
    except FileNotFoundError:
        listed = None
    except OSError as error:
        fail("cannot list %s: %s" % (path, error))
        continue
    if listed is None:
        if case["entries"]:
            fail("carve-out path is missing: %s" % path)
            observations.append({"path": path, "state": "missing-carve-out"})
        else:
            observations.append({"path": path, "state": "ENOENT"})
    else:
        expected = sorted(case["entries"])
        if listed != expected:
            fail(
                "protected path is not shadowed: %s lists %r, expected %r"
                % (path, listed, expected)
            )
        observations.append({
            "path": path,
            "state": "empty" if not listed else "carve-out-chain",
            "entries": listed,
        })
    for child in case["children"]:
        child_path = child["path"]
        try:
            child_listed = sorted(os.listdir(child_path))
        except OSError as error:
            fail("cannot list carve-out chain %s: %s" % (child_path, error))
            continue
        expected = sorted(child["entries"])
        if child_listed != expected:
            fail(
                "carve-out chain leaks at %s: %r, expected %r"
                % (child_path, child_listed, expected)
            )

for probe in spec["writable_files"]:
    try:
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("fixture-write-ok\\n")
        os.unlink(probe)
    except OSError as error:
        fail("fixture path is not writable: %s: %s" % (probe, error))

names = sorted(name for _, name in socket.if_nameindex())
if names != ["lo"]:
    fail("unexpected interfaces: %r" % (names,))

default_route = False
with open("/proc/net/route", encoding="utf-8") as handle:
    handle.readline()
    for line in handle:
        fields = line.split()
        if len(fields) > 7 and fields[1] == "00000000" and fields[7] == "00000000":
            default_route = True
if default_route:
    fail("default route present")

loopback = False
server = socket.socket()
try:
    server.bind(("127.0.0.1", 0))
    server.listen()
    client = socket.create_connection(("127.0.0.1", server.getsockname()[1]), 2)
    client.close()
    loopback = True
except OSError as error:
    fail("loopback connect failed: %s" % error)
finally:
    server.close()

print(json.dumps({
    "problems": problems,
    "root_mount_read_only": bool(root_entries)
    and all("ro" in options for options in root_entries),
    "readonly_mounts": spec["readonly"],
    "writable_mounts": spec["writable"],
    "protected": observations,
    "absent_probes": spec["absent"],
    "interfaces": names,
    "default_route": default_route,
    "loopback": loopback,
    "external_connect": "not attempted",
}, ensure_ascii=False))
raise SystemExit(1 if problems else 0)
"""


def _isolation_spec(iso: Isolation) -> dict:
    expectations = path_expectations(iso.protected, iso.plan.remounts)
    return {
        "paths": [
            {
                "path": str(case.path),
                "entries": sorted(case.entries),
                "children": [
                    {"path": str(child), "entries": sorted(names)}
                    for child, names in case.children
                ],
            }
            for case in expectations
        ],
        "absent": [str(path) for path in iso.host_probes],
        "readonly": [str(item.path) for item in iso.plan.remounts if item.readonly],
        "writable": [str(item.path) for item in iso.plan.remounts if not item.readonly],
        "writable_files": [
            str(iso.base / "cwd/write-probe"),
            str(iso.base / "tmp/private-probe"),
        ],
    }


def _assert_isolation(iso: Isolation, test_name: str) -> dict:
    """Non-writing isolation check inside the sandbox.

    The check reads ``/proc/self/mountinfo`` and directory listings only. It
    never writes, creates or removes a path under a host protected path, and it
    does not dial external addresses. The only fixture write is a one-time
    file under the disposable test root, removed by the check itself.
    """
    script = iso.base / "isolation-check.py"
    script.write_text(_ISOLATION_CHECK, encoding="utf-8")
    script.chmod(0o700)
    try:
        try:
            spec = _isolation_spec(iso)
            result = iso.run(
                [str(iso.python), "-B", str(script), json.dumps(spec)],
                label="isolation-check",
            )
        except BlockedPrerequisite as error:
            pytest.fail(str(error), pytrace=False)
    finally:
        script.unlink(missing_ok=True)
        for name in ("cwd/write-probe", "tmp/private-probe"):
            (iso.base / name).unlink(missing_ok=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        pytest.fail(
            "BLOCKED prerequisite: controlled isolation unavailable: "
            f"{detail}; protected={[str(path) for path in iso.protected]}; "
            f"shields={[str(path) for path in iso.plan.shields]}",
            pytrace=False,
        )
    try:
        facts = json.loads(result.stdout)
    except json.JSONDecodeError:
        pytest.fail(
            "BLOCKED prerequisite: isolation self-check emitted no report: "
            f"stdout={result.stdout!r} stderr={result.stderr!r}",
            pytrace=False,
        )
    problems = facts.pop("problems")
    if problems:
        pytest.fail(
            "BLOCKED prerequisite: controlled isolation did not hide host paths: "
            + "; ".join(problems),
            pytrace=False,
        )
    identity = iso.run(["sh", "-c", "id -u; id -g"], label="isolation-identity")
    if identity.returncode != 0:
        pytest.fail(
            f"BLOCKED prerequisite: cannot read namespace identity: {identity.stderr}",
            pytrace=False,
        )
    uid, gid = [line.strip() for line in identity.stdout.splitlines()[:2]]
    facts.update({
        "mechanism": (
            "bubblewrap ro-bind / + tmpfs shields for every protected host path "
            "+ carve-out remounts + nested unshare -Urn"
        ),
        "host_uid": os.getuid(), "host_gid": os.getgid(),
        "namespace_uid": uid, "namespace_gid": gid,
        "host_probes": [str(path) for path in iso.host_probes],
        "protected_paths": [str(path) for path in iso.protected],
        "protected_origins": {
            str(item.path): item.origin.value for item in iso.protections
        },
        "allowed_remounts": [str(item.path) for item in iso.plan.remounts],
        "hidden_mounts": [str(path) for path in iso.plan.shields],
        "writable_root": str(iso.root),
        "repo": str(iso.repo), "root": str(iso.base),
        "kernel_source": str(iso.kernel_source),
        "kernel_sha256": _sha256(iso.kernel.read_bytes()),
        "fixture_writes": "only under the one-time pytest test root",
    })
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
            'armed_tmp="$GATE_ARMED.tmp.$$"\n'
            'trap \'rm -f "$armed_tmp"\' EXIT\n'
            "{\n"
            '    printf "pid=%s\\n" "$$"\n'
            '    printf "cwd=%s\\n" "$PWD"\n'
            '    printf "argv=%s\\n" "$*"\n'
            '    printf "home=%s\\n" "${HOME:-}"\n'
            '} > "$armed_tmp"\n'
            'mv "$armed_tmp" "$GATE_ARMED"\n'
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

    def read_armed(self, timeout: float = PROBE_TIMEOUT) -> dict[str, str]:
        """Return the complete handshake, retrying until ``timeout``."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            armed = _read_complete_armed(self.armed)
            if armed is not None:
                return armed
            time.sleep(0.005)
        raise AssertionError(f"gate handshake never completed: {self.armed}")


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
