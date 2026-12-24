"""PID 1 for a harness diagnostic role. Never invoke this worker on the host."""

from __future__ import annotations

import base64
import json
import os
import resource
import selectors
import signal
import stat
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from . import http_transport as http
from . import ws_transport as ws
from ._harness_wire import HOST, WireProbe
from ._isolated_inference_worker import (
    ProbeError,
    alive,
    collect_facts,
    emit,
    open_fds,
    owned_listener,
    remaining,
)

WIRE_LIMIT = 128 * 1024
STREAM_LIMIT = 128 * 1024
HTTP_ROUTES = (("/", "http-root"), ("/api/session", "http-session"))
PRIVATE_KEYS = (
    "HOME",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "XDG_RUNTIME_DIR",
    "CODEX_HOME",
)


def isolation_ok(facts, config):
    links, routes = facts["links"], facts["routes"]
    return (
        facts["pid"] == 1
        and facts["env"] == config["env"]
        and facts["open_fds"] == [0, 1, 2]
        and all(
            facts[key] is True
            for key in (
                "caps_dropped",
                "no_new_privs",
                "read_only_assets",
                "private_tmpfs",
                "root_read_only",
                "private_writable",
                "runtime_read_only",
            )
        )
        and set(facts["hidden"]) == set(config["hidden"])
        and all(value is True for value in facts["hidden"].values())
        and facts["asset_identities"] == config["asset_identities"]
        and all(
            facts["namespaces"][key] > 0 and facts["namespaces"][key] != inode
            for key, inode in config["host_namespaces"].items()
        )
        and len(links) == 1
        and links[0]["ifname"] == "lo"
        and "UP" in links[0]["flags"]
        and all(
            row.get("dev") == "lo"
            and row.get("dst")
            not in {
                "default",
                "0.0.0.0/0",
                "::/0",
            }
            for row in routes
        )
        and set(facts["private_modes"]) == set(PRIVATE_KEYS)
        and all(mode == 0o700 for mode in facts["private_modes"].values())
    )


def attest(config):
    if os.environ.get("PWD") == "/private-home":
        os.environ.pop("PWD")
    inherited = {fd: os.readlink(f"/proc/self/fd/{fd}") for fd in open_fds() if fd > 2}
    facts = collect_facts(config)
    facts["inherited_fd_targets"] = inherited
    facts["private_modes"] = {}
    facts["runtime_read_only"] = all(
        os.statvfs(path).f_flag & os.ST_RDONLY for path in config["runtime_ro"]
    )
    try:
        if facts["pid"] == 1 and facts["private_tmpfs"] and facts["root_read_only"]:
            for key in PRIVATE_KEYS:
                path = Path(config["env"][key])
                path.mkdir(mode=0o700)
                facts["private_modes"][key] = stat.S_IMODE(path.stat().st_mode)
                # The marker stays on the private tmpfs until namespace teardown.
                with (path / ".molt-writable").open("xb") as marker:
                    marker.write(b"private\n")
            facts["private_writable"] = True
    finally:
        emit("isolation", facts=facts)
    if not isolation_ok(facts, config):
        raise ProbeError("isolation_facts_rejected")


def _namespace_pids():
    return sorted(int(name) for name in os.listdir("/proc") if name.isdecimal() and name != "1")


def _listeners():
    paths = ("/proc/net/tcp", "/proc/net/tcp6")
    return [
        line.strip()
        for path in paths
        if Path(path).exists()
        for line in Path(path).read_text().splitlines()[1:]
        if line.split()[3] == "0A"
    ]


class Harness(WireProbe):
    wire_limit = WIRE_LIMIT

    def __init__(self, config, selector):
        super().__init__(config["port"])
        self.config = config
        self.selector = selector
        self.proc = None
        self.streams = {name: bytearray() for name in ("stdout", "stderr")}
        self.counts = dict.fromkeys(self.streams, 0)
        self.stderr_tail = bytearray()

    def start(self, *, report=True):
        self.proc = subprocess.Popen(
            self.config["harness_argv"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            cwd=self.config.get("cwd", self.config["env"]["HOME"]),
            env=self.config["env"],
        )
        if report:
            emit("process", pid=self.proc.pid, pgid=self.proc.pid)
        for name in self.streams:
            pipe = getattr(self.proc, name)
            os.set_blocking(pipe.fileno(), False)
            self.selector.register(pipe, selectors.EVENT_READ, name)

    def pump(self, wait=0):
        for key, _ in self.selector.select(wait):
            chunk = os.read(key.fd, 16384)
            if not chunk:
                self.selector.unregister(key.fileobj)
                continue
            name = key.data
            self.counts[name] += len(chunk)
            stream = self.streams[name]
            stream.extend(chunk[: STREAM_LIMIT - len(stream)])
            if name == "stderr":
                self.stderr_tail.extend(chunk)
                del self.stderr_tail[:-4096]

    def check(self):
        self.pump()
        if max(self.counts.values()) > STREAM_LIMIT:
            raise ProbeError("harness_output_limit_exceeded")
        if not alive(self.proc):
            raise ProbeError("process_exited_early")
        return min(0.05, remaining(self.config))

    def connect(self):
        self.check()
        if not owned_listener(self.proc, self.port):
            raise ProbeError("listener_changed")
        return super().connect()

    def ready(self):
        while wait := self.check():
            if owned_listener(self.proc, self.port):
                try:
                    with self.connect():
                        return
                except (ConnectionRefusedError, TimeoutError):
                    pass
            self.pump(wait)

    def stop(self):
        proc = self.proc
        signals, errors = [], []
        rc = None
        try:
            # Keep the leader waitable until the final group signal.
            for sig, grace in ((signal.SIGTERM, 0.25), (signal.SIGKILL, 0.25)):
                other_pids = set(_namespace_pids()) - {proc.pid}
                if not alive(proc) and not other_pids:
                    break
                try:
                    os.killpg(proc.pid, sig)
                    signals.append(sig.name)
                except ProcessLookupError:
                    pass
                until = time.monotonic() + grace
                while (alive(proc) or self.selector.get_map()) and time.monotonic() < until:
                    self.pump(0.01)
        except (OSError, ValueError) as exc:
            errors.append(f"signal_or_drain:{exc}")
        try:
            rc = proc.wait(timeout=0.2)
            until = time.monotonic() + 0.15
            while True:
                self.pump()
                try:
                    while os.waitpid(-1, os.WNOHANG)[0]:
                        pass
                except ChildProcessError:
                    pass
                pids = _namespace_pids()
                if not pids or time.monotonic() >= until:
                    break
                time.sleep(0.01)
            listeners = _listeners()
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(f"reap:{exc}")
            pids, listeners = None, None
        finally:
            proc.stdout.close()
            proc.stderr.close()
        drained = not self.selector.get_map()
        return {
            "ok": rc is not None and pids == [] and listeners == [] and drained and not errors,
            "pid": proc.pid,
            "pgid": proc.pid,
            "returncode": rc,
            "exit_signal": -rc if rc is not None and rc < 0 else None,
            "signals_sent": signals,
            "remaining_pids": pids,
            "remaining_listeners": listeners,
            "pipes_drained": drained,
            "errors": errors,
            "byte_counts": self.counts,
        }


def _artifact(name, data):
    emit("artifact", name=name, base64=base64.b64encode(data).decode("ascii"))


def main(config):
    reason = None
    harness = None
    with ExitStack() as stack:
        try:
            # Attest before opening the worker's own epoll FD.
            attest(config)
            selector = stack.enter_context(selectors.DefaultSelector())
            harness = Harness(config, selector)
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            harness.start()
            harness.ready()
            emit("listening", host=HOST, port=config["port"], tcp_connected=True)
            probes = {}
            if config["public_probe"]:
                if config["kind"] == "opencode":
                    probes["http"] = []
                    for path, name in HTTP_ROUTES:
                        probes["http"].append(harness.http_get(path, name))
                else:
                    harness.initialize(probes)
            harness.check()
            if not owned_listener(harness.proc, harness.port):
                raise ProbeError("listener_changed")
            emit("observed", probes=probes)
        except (TimeoutError, subprocess.TimeoutExpired):
            reason = "deadline_exceeded"
        except (
            ValueError,
            OSError,
            ProbeError,
            http.HttpError,
            ws.WsError,
            subprocess.CalledProcessError,
        ) as exc:
            reason = getattr(exc, "reason", getattr(exc, "code", str(exc)))
            print(f"worker: {exc}", file=sys.stderr, flush=True)
        finally:
            if harness is not None and harness.proc is not None:
                cleanup = harness.stop()
                emit("cleanup", facts=cleanup)
                if max(harness.counts.values()) > STREAM_LIMIT:
                    reason = "harness_output_limit_exceeded"
                for name, data in harness.streams.items():
                    _artifact(f"{name}.bin", data)
                _artifact("stderr-tail.bin", harness.stderr_tail)
            if harness is not None:
                for name, data in harness.evidence.items():
                    _artifact(name, data)
    if reason is not None:
        emit("error", reason=reason)
    return int(reason is not None)


if __name__ == "__main__":
    raise SystemExit(main(json.loads(sys.argv[1])))
