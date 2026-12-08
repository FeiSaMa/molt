"""Linux namespace and native image/listener attestation."""

import errno
import json
import os
import signal
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from .evidence import Blocked, sha

LO = "127.0.0.1"
STD = {"PATH": "/usr/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}


def proc(pid):
    return Path(f"/proc/{pid}")


def identity(pid):
    base = proc(pid)
    start = (base / "stat").read_text().rsplit(")", 1)[1].split()[19]
    return dict(pid=pid, start_ticks=start, exe=os.readlink(base / "exe"),
                sha256=sha(base / "exe"), namespaces={k: os.readlink(base / "ns" / k)
                    for k in ("pid", "mnt", "net", "user")})


def endpoints(pid="self"):
    rows = []
    for family in ("tcp", "tcp6"):
        for line in (proc(pid) / "net" / family).read_text().splitlines()[1:]:
            fields = line.split()
            rows.append((family, fields[1], fields[2], fields[3], fields[9]))
    return rows


def listeners():
    return sorted((family, local, inode) for family, local, _, state, inode in endpoints() if state == "0A")


def local_address(port):
    return f"0100007F:{port:04X}"


def reserve_port():
    with socket.socket() as sock:
        sock.bind((LO, 0))
        return sock.getsockname()[1]


def wait_for(check, reason, *, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(0.04)
    raise Blocked(reason)


def descendants(pid):
    children = (proc(pid) / "task" / str(pid) / "children")
    try:
        for child in map(int, children.read_text().split()):
            yield child
            yield from descendants(child)
    except FileNotFoundError:
        return


def network_facts():
    def ip(*args):
        return json.loads(subprocess.check_output(["/usr/bin/ip", "-j", *args], timeout=3))

    links = ip("link", "show")
    routes = [*ip("-4", "route", "show", "table", "all"), *ip("-6", "route", "show", "table", "all")]
    attempts = {}
    for family, address in ((socket.AF_INET, "192.0.2.1"), (socket.AF_INET6, "2001:db8::1")):
        with socket.socket(family) as sock:
            sock.settimeout(0.2)
            attempts[address] = sock.connect_ex((address, 443))
    if ([row["ifname"] for row in links] != ["lo"] or "UP" not in links[0]["flags"]
            or any(row.get("dst") == "default" for row in routes)
            or any(value != errno.ENETUNREACH for value in attempts.values())):
        raise Blocked("case network isolation could not be established")
    return dict(links=links, routes=routes, nonloopback=attempts, syscall_port_whitelist=False)


def role_environment():
    return {**STD, "HOME": "/private/home", "CODEX_HOME": "/private/codex", "TMPDIR": "/tmp",
            **{f"XDG_{key}_HOME": f"/private/{key.lower()}" for key in ("CONFIG", "DATA", "STATE", "CACHE")},
            "XDG_RUNTIME_DIR": "/private/runtime"}


def init_role(private):
    private.mkdir(mode=0o700)
    for value in role_environment().values():
        if value.startswith("/private/"):
            (private / Path(value).name).mkdir(mode=0o700)


# This check runs inside the role immediately before exec, with no open file
# descriptors other than stdin/stdout/stderr. The supervisor verifies /proc too.
BOOT = """
import errno, json, os, sys
assert all(not os.path.lexists(path) for path in sys.argv[1:4])
assert set(os.listdir('/proc/self/fd')) <= {'0', '1', '2', '3'}
try:
    fd = os.open('/project/.must-not-write', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
except OSError as exc:
    assert exc.errno == errno.EROFS
else:
    os.close(fd)
    raise RuntimeError('project writable')
for key in ('HOME', 'CODEX_HOME', 'TMPDIR', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME',
            'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'):
    with open(os.environ[key] + '/.l3-write-test', 'x'):
        pass
    os.unlink(os.environ[key] + '/.l3-write-test')
print(json.dumps({'pre_exec_isolation': True, 'pid': os.getpid()}), flush=True)
os.execv(sys.argv[4], sys.argv[4:])
"""


@contextmanager
def role(ev, name, project, private, command, *, hidden, extra_env=None, mounts=(), render_node=None, runtime_mounts=None, symlinks=()):
    argv = ["/usr/bin/bwrap", "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
            "--unshare-uts", "--cap-drop", "ALL", "--clearenv",
            *(["--ro-bind", "/usr", "/usr"] if runtime_mounts is None else []), "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64",
            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--dir", "/etc",
            "--bind", str(private), "/private", "--ro-bind", str(project), "/project", "--chdir", "/project"]
    for key, value in {**role_environment(), **(extra_env or {})}.items():
        argv.extend(("--setenv", key, value))
    if render_node is not None:
        if str(render_node) != "/dev/dri/renderD128":
            raise Blocked("unapproved render node")
        argv.extend(("--dev-bind", str(render_node), "/dev/dri/renderD128"))
    for source, target in [*(runtime_mounts or ()), *mounts]:
        argv.extend(("--ro-bind", str(source), target))
    for target, link in symlinks:
        argv.extend(("--symlink", target, link))
    argv += ["--", "/usr/bin/python3", "-c", BOOT, *map(str, hidden), *map(str, command)]
    ref = f"raw/{ev.case}-{name}.log"
    with (ev.path / ref).open("xb") as log:
        process = subprocess.Popen(argv, env=STD, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   close_fds=True)
        ev.event("role_launch", role=name, launcher_pid=process.pid, argv=argv, source=ref)
        try:
            yield process, ref
        finally:
            if process.poll() is None:
                for child in reversed(list(descendants(process.pid))):
                    try:
                        os.kill(child, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
            process.wait(timeout=4)
            ev.event("role_reaped", role=name, launcher_pid=process.pid, returncode=process.returncode)


def attest_role(ev, name, process, ref, port, expected_sha, *, expected_ports, timeout=15):
    def check():
        if process.poll() is not None:
            raise Blocked(f"{name} exited during sandbox or native startup ({ref})")
        if not (ev.path / ref).read_bytes().startswith(b'{"pre_exec_isolation": true,'):
            return None
        owners = {inode for family, local, inode in listeners() if (family, local) == ("tcp", local_address(port))}
        if not owners:
            return None
        for pid in descendants(process.pid):
            try:
                fds = {fd.name: os.readlink(fd) for fd in (proc(pid) / "fd").iterdir()}
                if any(f"socket:[{inode}]" in fds.values() for inode in owners):
                    return pid, fds
            except FileNotFoundError:
                continue
        return None

    pid, fds = wait_for(check, f"{name} listener ownership unavailable ({ref})", timeout=timeout)
    ident = identity(pid)
    self_ns = identity(os.getpid())["namespaces"]
    mounts = (proc(pid) / "mountinfo").read_text().splitlines()
    mount_opts = {line.split()[4]: line.split()[5] for line in mounts}
    if (ident["sha256"] != expected_sha or any(ident["namespaces"][k] == self_ns[k] for k in ("pid", "mnt"))
            or ident["namespaces"]["net"] != self_ns["net"]
            or "ro" not in mount_opts.get("/project", "").split(",")
            or set((family, address) for family, address, _ in listeners()) !=
            {("tcp", local_address(p)) for p in expected_ports}):
        raise Blocked(f"{name} process/sandbox binding inconsistent")
    ev.processes.append(dict(case=ev.case, role=name, launcher_pid=process.pid, identity=ident,
                             mounts=mounts, fds=fds, listeners=listeners(), source=ref))
    ev.event("role_attested", role=name, identity=ident, listeners=listeners())
    return ident


class Binding:
    """Verify the socket against the launched image, independent of wire payloads."""

    def __init__(self, ev, ident, port):
        self.ev, self.ident, self.port = ev, ident, port

    def verify(self, peer_port=None, *, pending=False):
        try:
            pid = self.ident["pid"]
            current = identity(pid)
            fds = {os.readlink(path) for path in (proc(pid) / "fd").iterdir() if path.is_symlink()}
            addresses = endpoints(pid)
        except OSError as exc:
            raise Blocked("process_binding: launched image unavailable") from exc
        owned = {(family, local, remote, state, inode) for family, local, remote, state, inode in addresses
                 if f"socket:[{inode}]" in fds and local == local_address(self.port)}
        if current != self.ident or not any(row[3] == "0A" for row in owned):
            raise Blocked("process_binding: image or listener identity changed")
        if peer_port is not None and not any(row[2:4] == (local_address(peer_port), "01") for row in owned):
            if pending:
                return False
            raise Blocked("process_binding: native connection not owned by launched image")
        self.ev.event("connection_bound" if peer_port else "listener_bound",
                      pid=pid, start_ticks=current["start_ticks"], exe_sha256=current["sha256"],
                      local_port=self.port, peer_port=peer_port, sockets=sorted(owned))
        return True
