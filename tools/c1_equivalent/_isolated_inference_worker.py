"""Private stdlib-only worker copied into the role sandbox by bwrap."""

from __future__ import annotations

import base64
import http.client
import io
import json
import os
import signal
import socket
import subprocess
import sys
import time


class ProbeError(Exception):
    pass


def emit(event, **fields):
    print(json.dumps(dict(fields, event=event), separators=(",", ":")), flush=True)


def remaining(config):
    timeout = config["deadline"] - time.monotonic()
    if timeout <= 0:
        raise ProbeError("deadline_exceeded")
    return timeout


def text_file(path):
    with open(path, encoding="utf-8") as stream:
        return stream.read()


def absent(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    return False


def private_writable():
    for directory in (os.environ["HOME"], os.environ["TMPDIR"]):
        path = directory + "/.probe-" + os.urandom(12).hex()
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, b"private\n")
        finally:
            os.close(fd)
            os.unlink(path)
    return True


def open_fds():
    actual = []
    for name in os.listdir("/proc/self/fd"):
        try:
            os.fstat(int(name))
        except OSError:
            continue  # The fd used by listdir itself has closed.
        actual.append(int(name))
    return sorted(actual)


def namespace_facts(config):
    names = {"mount": "mnt"}
    return {
        name: os.stat(f"/proc/self/ns/{names.get(name, name)}").st_ino
        for name in config["host_namespaces"]
    }


def collect_facts(config):
    def ip(*args):
        raw = subprocess.check_output(
            ["/usr/bin/ip", "-j", *args], timeout=min(2, remaining(config))
        )
        return json.loads(raw)

    status = dict(
        line.split(":", 1) for line in text_file("/proc/self/status").splitlines() if ":" in line
    )
    mounts = {}
    for line in text_file("/proc/self/mountinfo").splitlines():
        left, right = line.split(" - ", 1)
        fields = left.split()
        mounts[fields[4]] = (right.split()[0], fields[5].split(","))
    private = ("/private-home", "/tmp", "/var/tmp", "/run")
    identities = {}
    for path in config["asset_identities"]:
        info = os.stat(path)
        identities[path] = [
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        ]
    return {
        "pid": os.getpid(),
        "env": dict(os.environ),
        "open_fds": open_fds(),
        "namespaces": namespace_facts(config),
        "links": ip("link", "show"),
        "routes": ip("-4", "route", "show", "table", "all")
        + ip("-6", "route", "show", "table", "all"),
        "hidden": {path: absent(path) for path in config["hidden"]},
        "asset_identities": identities,
        "caps_dropped": all(
            int(status[key], 16) == 0 for key in ("CapEff", "CapPrm", "CapAmb", "CapBnd")
        ),
        "no_new_privs": status["NoNewPrivs"].strip() == "1",
        "read_only_assets": all(os.statvfs(path).f_flag & os.ST_RDONLY for path in identities),
        "private_tmpfs": all(mounts.get(path, (None, []))[0] == "tmpfs" for path in private),
        "root_read_only": "ro" in mounts["/"][1],
        "private_writable": False,
    }


def attest(config):
    # bwrap supplies PWD for --chdir. Remove this known value before any subprocess.
    pwd = os.environ.get("PWD")
    if pwd == config["env"]["HOME"]:
        os.environ.pop("PWD")
    facts = collect_facts(config)
    facts["launcher_pwd"] = pwd
    ok = False
    try:
        links, routes = facts["links"], facts["routes"]
        ok = (
            facts["pid"] == 1
            and facts["env"] == config["env"]
            and facts["open_fds"] == [0, 1, 2]
            and all(
                facts[key]
                for key in (
                    "caps_dropped",
                    "no_new_privs",
                    "read_only_assets",
                    "private_tmpfs",
                    "root_read_only",
                )
            )
            and all(facts["hidden"].values())
            and facts["asset_identities"] == config["asset_identities"]
            and all(
                facts["namespaces"][key] != host for key, host in config["host_namespaces"].items()
            )
            and len(links) == 1
            and links[0]["ifname"] == "lo"
            and "UP" in links[0]["flags"]
            and all(
                row.get("dev") == "lo" and row.get("dst") not in {"default", "0.0.0.0/0", "::/0"}
                for row in routes
            )
        )
        if ok:
            facts["private_writable"] = private_writable()
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", config["port"]))
                sock.listen(1)
    finally:
        emit("isolation", facts=facts)
    if not ok:
        raise ProbeError("isolation_facts_rejected")


def alive(proc):
    return os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None


def owned_listener(proc, port):
    inodes = set()
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = text_file(path).splitlines()[1:]
        except FileNotFoundError:
            continue
        for row in rows:
            fields = row.split()
            address, number = fields[1].split(":")
            if fields[3] != "0A":
                continue
            if path != "/proc/net/tcp" or address != "0100007F" or int(number, 16) != port:
                raise ProbeError("unexpected_sandbox_listener")
            inodes.add(f"socket:[{fields[9]}]")
    if not inodes:
        return False
    owned = set()
    directory = f"/proc/{proc.pid}/fd"
    for name in os.listdir(directory):
        try:
            owned.add(os.readlink(f"{directory}/{name}"))
        except FileNotFoundError:
            continue
    if not inodes <= owned:
        raise ProbeError("unexpected_listener_owner")
    return True


def exchange(config, request):
    data = bytearray()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(remaining(config))
        sock.connect(("127.0.0.1", config["port"]))
        sock.settimeout(remaining(config))
        sock.sendall(request)
        while True:
            sock.settimeout(remaining(config))
            chunk = sock.recv(min(65536, config["wire_limit"] + 1 - len(data)))
            if not chunk:
                return bytes(data)
            data.extend(chunk)
            if len(data) > config["wire_limit"]:
                raise ProbeError("sandbox_response_limit_exceeded")


class InMemorySocket:
    def __init__(self, data):
        self.data = data

    def makefile(self, _mode):
        return io.BytesIO(self.data)


def response_parts(raw):
    with http.client.HTTPResponse(InMemorySocket(raw)) as message:
        message.begin()
        return message.status, message.read()


def preliminary(label, status, body, config):
    if status != 200:
        raise ProbeError(f"{label}_http_status:{status}")
    if label == "chat":
        return  # The host performs full protocol and completion-budget validation.
    obj = json.loads(body)
    if not isinstance(obj, dict) or any(
        obj.get(key) for key in ("error", "canned", "synthetic", "fixture")
    ):
        raise ProbeError(f"{label}_response_rejected")
    alias = config["alias"]
    if label == "health" and (
        obj.get("status") != "ok"
        or obj.get("model", alias) != alias
        or any(obj.get(key, True) is not True for key in ("loaded", "model_loaded"))
    ):
        raise ProbeError("health_not_ok")
    if label == "models":
        rows = obj.get("data")
        if (
            not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], dict)
            or rows[0].get("id") != alias
            or any(rows[0].get(key) for key in ("canned", "synthetic", "fixture"))
        ):
            raise ProbeError("models_alias_mismatch")


def probes(proc, config):
    for label in ("health", "models", "chat"):
        request = base64.b64decode(config["requests"][label])
        reported = False
        raw = None
        try:
            while True:
                remaining(config)
                if not alive(proc):
                    raise ProbeError("server_early_exit")
                if not owned_listener(proc, config["port"]):
                    if label != "health":
                        raise ProbeError("server_listener_disappeared")
                    time.sleep(0.04)
                    continue
                if not reported:
                    emit("request", label=label)
                    reported = True
                raw = exchange(config, request)
                status, body = response_parts(raw)
                if label == "health" and status == 503:
                    time.sleep(0.05)
                    continue
                preliminary(label, status, body, config)
                break
        finally:
            if raw is not None:
                emit("response", label=label, base64=base64.b64encode(raw).decode())


def stop_server(proc):
    # Keep the leader waitable while signaling, reserving its process group ID.
    signals, errors = [], []
    try:
        if alive(proc):
            os.killpg(proc.pid, signal.SIGTERM)
            signals.append("SIGTERM")
            until = time.monotonic() + 0.3
            while alive(proc) and time.monotonic() < until:
                time.sleep(0.01)
        # Also stop descendants if the server exited before its children.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            signals.append("SIGKILL")
        except ProcessLookupError:
            pass
    except OSError as exc:
        errors.append(f"signal:{exc.errno}")
    rc = None
    try:
        rc = proc.wait(timeout=0.25)
    except (subprocess.TimeoutExpired, OSError) as exc:
        errors.append(f"wait:{type(exc).__name__}")
    until = time.monotonic() + 0.15
    while True:
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            pass
        remaining_pids = sorted(
            int(name) for name in os.listdir("/proc") if name.isdecimal() and name != "1"
        )
        if not remaining_pids or time.monotonic() >= until:
            break
        time.sleep(0.01)
    emit(
        "cleanup",
        facts={
            "ok": rc is not None and not remaining_pids and not errors,
            "signals_sent": signals,
            "remaining_pids": remaining_pids,
            "returncode": rc,
            "exit_signal": -rc if rc is not None and rc < 0 else None,
            "errors": errors,
        },
    )


def main(config):
    proc = None
    error = None
    try:
        attest(config)
        try:
            proc = subprocess.Popen(
                config["server_argv"],
                stdin=subprocess.DEVNULL,
                stdout=2,
                stderr=2,
                start_new_session=True,
            )
        except OSError as exc:
            print(f"server_start_failed: {exc}", file=sys.stderr, flush=True)
            raise ProbeError("server_start_failed") from exc
        emit("server", pid=proc.pid)
        probes(proc, config)
    except (TimeoutError, subprocess.TimeoutExpired):
        error = "deadline_exceeded"
    except ProbeError as exc:
        error = str(exc)
    except (
        OSError,
        ValueError,
        KeyError,
        http.client.HTTPException,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"worker_error: {exc}", file=sys.stderr, flush=True)
        error = f"sandbox_probe_error:{type(exc).__name__}"
    finally:
        if proc is not None:
            stop_server(proc)
    if error:
        emit("error", reason=error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(json.loads(sys.argv[1])))
