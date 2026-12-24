"""Calibrate an explicitly authorized harness inside an isolated Linux role."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import selectors
import subprocess
import time
import zipfile
from contextlib import ExitStack
from pathlib import Path

from . import http_transport as http
from . import isolation
from . import real_inference as ri
from . import real_inference_isolated as iso
from . import ws_transport as ws
from ._harness_wire import HOST, _strict_json
from ._isolated_harness_worker import HTTP_ROUTES, STREAM_LIMIT, WIRE_LIMIT, isolation_ok
from .gate import EXIT

CODEX_RUNTIME = Path("/opt/openai-codex")
BINARIES = {"codex": str(CODEX_RUNTIME / "bin/codex"), "opencode": "/usr/bin/opencode"}
PORT = 18080  # Only in the dedicated network namespace.
CLEANUP_RESERVE = 3.0
ROLE_ENV = (
    ri.ENV
    | {
        "NO_COLOR": "1",
        "HOME": "/private-home/home",
        "TMPDIR": "/tmp/private",
        "CODEX_HOME": "/private-home/codex",
    }
    | {
        key: f"/private-home/{name}"
        for key, name in isolation.ROLE_PRIVATE_DIRS.items()
        if key != "HOME"
    }
)
BUNDLE_FILES = (
    "tools/c1_equivalent/__init__.py",
    "tools/c1_equivalent/_isolated_harness_worker.py",
    "tools/c1_equivalent/_isolated_inference_worker.py",
    "tools/c1_equivalent/_harness_wire.py",
    "tools/c1_equivalent/http_transport.py",
    "tools/c1_equivalent/ws_transport.py",
    "adapters/__init__.py",
    "adapters/c1_equivalent/__init__.py",
    "adapters/c1_equivalent/codex.py",
    "adapters/c1_equivalent/opencode.py",
)
CAPTURE_NAMES = {"stdout.bin", "stderr.bin", "stderr-tail.bin", "ws.message.bin"} | {
    f"{name}.{direction}.bin"
    for name, direction in (
        ("ws", "rx"),
        ("ws", "tx"),
        *((name, direction) for _, name in HTTP_ROUTES for direction in ("rx", "tx", "body")),
    )
}


class Failed(ValueError):
    pass


class Launcher(iso.Launcher):
    control_limit = 2 * 1024 * 1024


class Evidence:
    """Hold both directory FDs. Only publish new files in the created directories."""

    def __init__(self, raw, stack):
        if not raw:
            raise ri.Blocked("evidence_dir_required")
        self.path = path = Path(raw).absolute()
        if path == Path("/") or ".." in path.parts or path.is_relative_to(ri.REPO):
            raise ri.Blocked("evidence_dir_unsafe")
        if any((p / ".git").is_file() or (p / ".git" / "HEAD").is_file() for p in path.parents):
            raise ri.Blocked("evidence_dir_inside_repository")
        with ExitStack() as parents:
            fd = os.open("/", ri.DIR_FLAGS)
            parents.callback(os.close, fd)
            for part in path.parts[1:-1]:
                fd = os.open(part, ri.DIR_FLAGS, dir_fd=fd)
                parents.callback(os.close, fd)
            self.parent = os.dup(fd)
            stack.callback(os.close, self.parent)
        os.mkdir(path.name, 0o700, dir_fd=self.parent)
        self.root = os.open(path.name, ri.DIR_FLAGS, dir_fd=self.parent)
        stack.callback(os.close, self.root)
        os.fsync(self.parent)
        os.mkdir("raw", 0o700, dir_fd=self.root)
        self.raw = os.open("raw", ri.DIR_FLAGS, dir_fd=self.root)
        stack.callback(os.close, self.raw)
        os.fsync(self.root)

    def verify(self):
        for current, name, parent in (
            (self.parent, self.path.parent, None),
            (self.root, self.path.name, self.parent),
            (self.raw, "raw", self.root),
        ):
            fd = os.open(name, ri.DIR_FLAGS, dir_fd=parent)
            try:
                if not os.path.samestat(os.fstat(current), os.fstat(fd)):
                    raise Failed("evidence_identity_changed")
            finally:
                os.close(fd)

    def publish(self, name, data, *, raw=False):
        self.verify()
        return ri._publish(self.raw if raw else self.root, name, data)


def _bundle(stack, evidence, *, files=BUNDLE_FILES):
    # Anonymous inode. Closing the last FD removes it without a path walk.
    fd = os.open(".", os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600, dir_fd=evidence.root)
    stack.callback(os.close, fd)
    with os.fdopen(os.dup(fd), "wb") as stream, zipfile.ZipFile(stream, "w") as bundle:
        # Add a package entry for the host namespace package, for zipimport.
        bundle.writestr("tools/__init__.py", b"")
        for name in files:
            data = (ri.REPO / name).read_bytes()
            if not 0 < len(data) < 128 * 1024:
                raise ri.Blocked("worker_source_size_invalid")
            bundle.writestr(name, data)
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256(os.pread(fd, os.fstat(fd).st_size, 0)).hexdigest()
    return fd, digest


def _runtime(kind, binary_fd, deadline, received, stack):
    # Discover DT_NEEDED without running the candidate. No binary-local library
    # lookup is done on the host. Codex's installed auxiliary tree is explicit.
    stdlib, mounts = iso._runtime(
        "/candidate/harness",
        binary_fd,
        deadline,
        received,
        extra_extensions=(
            "_hashlib",
            "_bisect",
            "_random",
            "_sha2",
            "_blake2",
            "array",
            "resource",
        ),
    )
    vendor_fd = None
    if kind == "codex":
        vendor_fd = os.open(CODEX_RUNTIME, ri.DIR_FLAGS)
        stack.callback(os.close, vendor_fd)
        info = os.fstat(vendor_fd)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ri.Blocked("codex_runtime_untrusted")
    return stdlib, mounts, vendor_fd


def _command(
    config, binary_fd, bundle_fd, runtime, *, extra_binds=(), private_workspace=False,
    worker="_isolated_harness_worker"
):
    stdlib, mounts, vendor_fd = runtime
    tools = iso.TOOLS
    argv = [
        tools["bwrap"],
        "--die-with-parent",
        "--unshare-user",
        "--disable-userns",
        "--unshare-pid",
        "--as-pid-1",
        "--unshare-ipc",
        "--unshare-uts",
        "--cap-drop",
        "ALL",
        "--clearenv",
        "--tmpfs",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--tmpfs",
        "/proc/sys",
        "--remount-ro",
        "/proc/sys",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib",
        "/lib64",
        "--ro-bind",
        str(stdlib),
        str(stdlib),
        "--tmpfs",
        f"{stdlib}/site-packages",
        "--remount-ro",
        f"{stdlib}/site-packages",
    ]
    for path in ("/private-home", "/tmp", "/var/tmp", "/run"):
        argv += ["--size", "33554432", "--perms", "0700", "--tmpfs", path]
    if private_workspace:
        argv += ["--size", "4194304", "--perms", "0700", "--tmpfs", "/workspace"]
        argv += ["--dir", "/project"]
        argv += ["--dir", "/c1-tools"]
    for target, source in sorted(mounts.items()):
        argv += ["--ro-bind", str(source), target]
    if vendor_fd is not None:
        argv += ["--ro-bind-fd", str(vendor_fd), str(CODEX_RUNTIME)]
    for fd, target in extra_binds:
        argv += ["--ro-bind-fd", str(fd), target]
    argv += [
        "--ro-bind-fd",
        str(binary_fd),
        BINARIES[config["kind"]],
        "--ro-bind-data",
        str(bundle_fd),
        "/worker.zip",
        "--remount-ro",
        "/",
        "--chdir",
        "/private-home",
    ]
    for key, value in config.get("env", ROLE_ENV).items():
        argv += ["--setenv", key, value]
    return [
        tools["unshare"],
        "--user",
        "--map-root-user",
        "--net",
        "--fork",
        "--kill-child",
        "--",
        tools["sh"],
        "-c",
        '/usr/bin/ip link set lo up && exec "$@"',
        "sh",
        *argv,
        "--",
        tools["python3"],
        "-I",
        "-S",
        "-B",
        "-c",
        "import runpy,sys;sys.path.insert(0,'/worker.zip');"
        f"runpy.run_module('tools.c1_equivalent.{worker}',run_name='__main__')",
        json.dumps(config),
    ]


def _hidden(evidence):
    home = Path.home()
    hidden = {
        evidence.path,
        evidence.path / "host-sentinel",
        ri.REPO,
        home,
        home / ".local/state/molt",
        Path("/dev/dri"),
        Path("/root"),
        Path("/sys"),
    }
    # The top-level /run, /tmp and /var/tmp are independently checked as tmpfs.
    hidden.update(
        Path(value)
        for key in (*isolation.ROLE_PRIVATE_DIRS, "CODEX_HOME", "TMPDIR")
        if key != "HOME"
        and (value := os.environ.get(key, "")).startswith("/")
        and len(value) <= 4096
        and value not in ("/tmp", "/var/tmp", "/run")
    )
    return sorted(map(str, hidden))


def _decode_events(data, raw, result):
    """Publish complete bounded events even after an interrupted run."""
    capture = {}
    for line in data.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            break
        event = _strict_json(line)
        label = event["event"]
        if label == "artifact":
            name = event["name"]
            if name not in CAPTURE_NAMES or name in raw:
                raise Failed("unexpected_or_duplicate_artifact")
            payload = base64.b64decode(event["base64"], validate=True)
            limit = (
                4096
                if name == "stderr-tail.bin"
                else (STREAM_LIMIT if name in ("stdout.bin", "stderr.bin") else WIRE_LIMIT)
            )
            if len(payload) > limit:
                raise Failed("artifact_output_limit_exceeded")
            raw[name] = payload
        elif label in {"isolation", "process", "listening", "observed", "cleanup", "error"}:
            if label in capture:
                raise Failed("duplicate_worker_event")
            capture[label] = event
            result[label] = event.get("facts", {k: v for k, v in event.items() if k != "event"})
        else:
            raise Failed("unexpected_worker_event")
    return capture


def _public_ok(config, probes, raw):
    if not config["public_probe"]:
        return probes == {}
    if config["kind"] == "opencode":
        expected = []
        for path, name in HTTP_ROUTES:
            rx = raw[f"{name}.rx.bin"]
            request = http.HttpRequest(
                "GET", path, (("Host", f"{HOST}:{config['port']}"), ("Connection", "close"))
            )
            if raw[f"{name}.tx.bin"] != http.serialize_request(request):
                return False
            try:
                response = http.parse_response_bytes(rx, max_bytes=WIRE_LIMIT)
            except http.HttpError as exc:
                if exc.message != "response without framing":
                    raise
                headers, _, body = rx.partition(b"\r\n\r\n")
                response = http.parse_response_bytes(
                    headers + f"\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body,
                    max_bytes=WIRE_LIMIT,
                )
            if response.status < 200 or response.body != raw[f"{name}.body.bin"]:
                return False
            expected.append(
                {"path": path, "status": response.status, "body_ref": f"raw/{name}.body.bin"}
            )
        return probes == {"http": expected}
    tx = raw["ws.tx.bin"]
    key = re.search(rb"\r\nSec-WebSocket-Key: ([^\r\n]+)\r\n", tx)
    if key is None:
        return False
    handshake = ws.verify_handshake_response(raw["ws.rx.bin"], key[1].decode("ascii"))
    remaining = handshake.remaining
    assembler = ws.MessageAssembler(max_bytes=WIRE_LIMIT)
    while remaining:
        frame = ws.parse_server_frame(remaining, max_bytes=WIRE_LIMIT)
        remaining = remaining[frame.consumed :]
        for message in assembler.feed(frame):
            if message.kind != "text":
                continue
            event = ws.parse_rpc_payload(_strict_json(message.payload))
            if event.kind == "notification":
                continue
            return (
                event.kind == "response"
                and type(event.id) is int
                and event.id == 1
                and event.error is None
                and message.payload == raw["ws.message.bin"]
                and probes
                == {
                    "websocket_handshake_status": handshake.status,
                    "initialize": {"id": event.id, "result": event.result, "error": None},
                }
            )
    return False


def _assess(config, raw, result, issue):
    outer = result["launcher_cleanup"]
    if not outer["ok"]:
        raise Failed("sandbox_cleanup_unconfirmed")
    cleanup = result.get("cleanup")
    if cleanup is not None and (
        cleanup.get("ok") is not True
        or cleanup.get("remaining_pids") != []
        or cleanup.get("remaining_listeners") != []
        or cleanup.get("errors") != []
        or cleanup.get("pipes_drained") is not True
        or type(cleanup.get("returncode")) is not int
    ):
        raise Failed("harness_cleanup_unconfirmed")
    if issue is not None:
        raise ri.Blocked(str(issue))
    if "isolation" not in result:
        raise ri.Blocked("sandbox_failed_before_attestation")
    if not isolation_ok(result["isolation"], config):
        raise ri.Blocked("isolation_facts_rejected")
    if "error" in result:
        raise ri.Blocked(result["error"]["reason"])
    if outer["returncode"] != 0 or outer["signals_sent"]:
        raise ri.Blocked("sandbox_exit_unconfirmed")
    process = result.get("process", {})
    pid = process.get("pid")
    if (
        type(pid) is not int
        or pid <= 1
        or process.get("pgid") != pid
        or cleanup is None
        or cleanup.get("pid") != pid
        or cleanup.get("pgid") != pid
        or "SIGTERM" not in cleanup.get("signals_sent", ())
    ):
        raise ri.Blocked("harness_lifecycle_evidence_missing")
    for name in ("stdout", "stderr"):
        if cleanup["byte_counts"][name] != len(raw[f"{name}.bin"]):
            raise ri.Blocked("harness_stream_incomplete")
    if raw["stderr-tail.bin"] != raw["stderr.bin"][-4096:]:
        raise ri.Blocked("harness_stderr_tail_mismatch")
    if result.get("listening") != {"host": HOST, "port": config["port"], "tcp_connected": True}:
        raise ri.Blocked("loopback_listener_not_observed")
    if not _public_ok(config, result["observed"]["probes"], raw):
        raise ri.Blocked("public_probe_evidence_rejected")


def _run(args, stack, evidence, result, raw, received):
    if not args.allow_isolated_harness:
        raise ri.Blocked("explicit_allow_isolated_harness_required")
    if os.geteuid() == 0:
        raise ri.Blocked("unprivileged_host_user_required")
    if (
        not math.isfinite(args.deadline_seconds)
        or not CLEANUP_RESERVE < args.deadline_seconds <= 120
    ):
        raise ri.Blocked("deadline_out_of_range")
    started = time.monotonic()
    deadline = started + args.deadline_seconds - CLEANUP_RESERVE
    result.update(
        harness_kind=args.harness_kind,
        deadline_seconds=args.deadline_seconds,
        asset={},
        public_probe_requested=args.probe_public_service,
    )
    binary_fd, identity = iso._pin(
        "server",
        args.binary,
        args.binary_sha256,
        deadline,
        received,
        stack,
        result["asset"],
    )
    runtime = _runtime(args.harness_kind, binary_fd, deadline, received, stack)
    bundle_fd, bundle_sha256 = _bundle(stack, evidence)
    target = BINARIES[args.harness_kind]
    harness_argv = [target] + (
        ["serve", "--hostname", HOST, "--port", str(PORT)]
        if args.harness_kind == "opencode"
        else ["app-server", "--listen", f"ws://{HOST}:{PORT}"]
    )
    evidence.publish("host-sentinel", os.urandom(32))
    config = {
        "kind": args.harness_kind,
        "env": ROLE_ENV,
        "hidden": _hidden(evidence),
        "runtime_ro": ["/worker.zip", str(runtime[0]), *sorted(runtime[1])]
        + ([str(CODEX_RUNTIME)] if runtime[2] is not None else []),
        "host_namespaces": {
            key: os.stat(f"/proc/self/ns/{entry}").st_ino
            for key, entry in isolation.PROC_NS_NAMES.items()
        },
        "asset_identities": {target: list(identity)},
        "harness_argv": harness_argv,
        "port": PORT,
        "public_probe": args.probe_public_service,
        "deadline": deadline - 0.25,
    }
    argv = _command(config, binary_fd, bundle_fd, runtime)
    raw["launch.json"] = ri._json(
        {
            "launcher_argv": argv,
            "launcher_env_allowlist": ri.ENV,
            "harness_argv": harness_argv,
            "env_allowlist": ROLE_ENV,
            "worker_bundle_sha256": bundle_sha256,
            "runtime_readonly_paths": config["runtime_ro"],
            "host_namespaces": config["host_namespaces"],
            "private_storage": "namespace_tmpfs_only",
        }
    )
    fds = (binary_fd, bundle_fd) + ((runtime[2],) if runtime[2] is not None else ())
    if ri._identity(os.fstat(binary_fd)) != identity:
        raise ri.Blocked("binary_changed_before_launch")
    issue = None
    with selectors.DefaultSelector() as selector:
        launcher = Launcher(selector)
        try:
            ri._remaining(deadline, received)
            launcher.start(argv, fds)
            launcher.collect(deadline + 1.0, received)
        except (OSError, ri.Blocked, iso.Failed) as exc:
            issue = exc
        finally:
            if launcher.proc is not None:
                result["launcher_cleanup"] = launcher.cleanup()
    raw["sandbox.events.jsonl"] = bytes(launcher.data["stdout"])
    raw["sandbox.stderr.bin"] = bytes(launcher.data["stderr"])
    result["launcher_byte_counts"] = launcher.counts
    if launcher.proc is None:
        raise ri.Blocked(f"sandbox_launch_failed:{issue}")
    if (
        launcher.counts["stdout"] > launcher.control_limit
        or launcher.counts["stderr"] > ri.STREAM_LIMIT
    ):
        issue = ri.Blocked("sandbox_output_limit_exceeded")
    try:
        _decode_events(raw["sandbox.events.jsonl"], raw, result)
    finally:
        tail = raw.get("stderr-tail.bin", raw["sandbox.stderr.bin"][-4096:])
        result["stderr_tail"] = tail.decode("utf-8", errors="replace")
        if not result["launcher_cleanup"]["ok"]:
            raise Failed("sandbox_cleanup_unconfirmed")
    _assess(config, raw, result, issue)
    if ri._identity(os.fstat(binary_fd)) != identity:
        raise Failed("binary_changed_during_run")
    ri._remaining(started + args.deadline_seconds, received)


def _parser():
    parser = ri.Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--allow-isolated-harness", action="store_true")
    parser.add_argument("--harness-kind", choices=tuple(BINARIES), required=True)
    parser.add_argument("--binary", required=True)
    parser.add_argument("--binary-sha256", required=True)
    parser.add_argument("--evidence-dir", required=True)
    parser.add_argument("--deadline-seconds", type=float, default=10)
    parser.add_argument("--probe-public-service", action="store_true")
    return parser


def main(argv=None):
    result = dict(
        ri.MARKERS, verdict="BLOCKED", reason=None, result_path=None, started_at=ri._now()
    )
    raw = {}
    with ExitStack() as stack, ri._interrupts() as received:
        evidence = None
        try:
            args = _parser().parse_args(argv)
            evidence = Evidence(args.evidence_dir, stack)
            result["result_path"] = str(evidence.path / "RESULT.json")
            _run(args, stack, evidence, result, raw, received)
            result.update(verdict="PASS", reason="isolated_calibration_observed")
        except Failed as exc:
            result.update(verdict="FAIL", reason=str(exc))
        except (ri.Blocked, OSError, ws.WsError, http.HttpError, subprocess.TimeoutExpired) as exc:
            result.update(reason=str(exc))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            result.update(reason=f"evidence_invalid_or_missing:{exc}")
        result["finished_at"] = ri._now()
        if evidence is not None:
            try:
                raw["lifecycle.json"] = ri._json(
                    {
                        k: result.get(k)
                        for k in (
                            "isolation",
                            "process",
                            "listening",
                            "cleanup",
                            "launcher_cleanup",
                        )
                    }
                )
                result["raw_files"] = {
                    f"raw/{name}": evidence.publish(name, data, raw=True)
                    for name, data in sorted(raw.items())
                }
                summary = (
                    f"# Isolated harness startup diagnostic\n\nVerdict **{result['verdict']}**\n\n"
                    f"Reason {json.dumps(result['reason'], ensure_ascii=True)}\n\n"
                    "diagnostic=true, formal=false, synthetic=true\n\n"
                    "See RESULT.json and raw/ for observations and cleanup. "
                    "This diagnostic does not satisfy C-1.\n"
                )
                evidence.publish("SUMMARY.md", summary.encode())
                evidence.publish("RESULT.json", ri._json(result))
                evidence.verify()
            except (OSError, Failed, ValueError) as exc:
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
