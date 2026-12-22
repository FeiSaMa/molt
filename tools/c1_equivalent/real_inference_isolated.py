"""Run an explicitly authorized CPU inference diagnostic in a Linux role sandbox."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import selectors
import signal
import stat
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path

from . import http_transport as http
from . import isolation
from . import local_inference as li
from . import provider_protocol as pp
from . import real_inference as ri
from .gate import EXIT

WORKER = Path(__file__).with_name("_isolated_inference_worker.py")
ROLE_ENV = ri.ENV | {"HOME": "/private-home", "TMPDIR": "/tmp"}
SERVER = "/candidate/llama-server"
MODEL = "/candidate/model.gguf"
PORT = 18080  # Dedicated network namespace. No host port allocation.
WIRE_LIMIT = 128 * 1024
CONTROL_LIMIT = 640 * 1024
CLEANUP_RESERVE = 2.5
ROUTES = {"health": "/health", "models": "/v1/models", "chat": "/v1/chat/completions"}
TOOLS = {
    name: f"/usr/bin/{name}" for name in ("bwrap", "unshare", "ip", "sh", "readelf", "python3")
}


class Failed(ValueError):
    pass


def _evidence(raw, stack):
    if not raw:
        raise ri.Blocked("evidence_dir_required")
    path = Path(raw).absolute()
    if path == Path("/") or ".." in path.parts or path.is_relative_to(ri.REPO):
        raise ri.Blocked("evidence_dir_unsafe")
    if any((p / ".git").is_file() or (p / ".git" / "HEAD").is_file() for p in path.parents):
        raise ri.Blocked("evidence_dir_inside_repository")
    with ExitStack() as parents:
        fd = os.open("/", ri.DIR_FLAGS)
        parents.callback(os.close, fd)
        for name in path.parts[1:-1]:
            fd = os.open(name, ri.DIR_FLAGS, dir_fd=fd)
            parents.callback(os.close, fd)
        os.mkdir(path.name, 0o700, dir_fd=fd)
        root = os.open(path.name, ri.DIR_FLAGS, dir_fd=fd)
        stack.callback(os.close, root)
        os.fsync(fd)
    return path, root


def _pin(role, raw, expected, deadline, received, stack, facts):
    if not raw or not Path(raw).is_absolute():
        raise ri.Blocked(f"{role}_absolute_path_required")
    if not expected or li.HEX64.fullmatch(expected) is None:
        raise ri.Blocked(f"{role}_sha256_required")
    if not stat.S_ISREG(os.lstat(raw).st_mode):
        raise ri.Blocked(f"{role}_not_regular")
    fd = os.open(raw, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    stack.callback(os.close, fd)
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode):
        raise ri.Blocked(f"{role}_not_regular")
    if role == "server" and (not before.st_mode & 0o111 or before.st_mode & 0o6000):
        raise ri.Blocked("server_not_safe_executable")
    digest = hashlib.sha256()
    while chunk := os.read(fd, 1024 * 1024):
        ri._remaining(deadline, received)
        digest.update(chunk)
    os.lseek(fd, 0, os.SEEK_SET)
    identity = ri._identity(before)
    facts.update(
        path=raw,
        expected_sha256=expected,
        actual_sha256=digest.hexdigest(),
        bytes=before.st_size,
        identity=identity,
    )
    if ri._identity(os.fstat(fd)) != identity:
        raise ri.Blocked(f"{role}_changed_during_verification")
    if digest.hexdigest() != expected:
        raise ri.Blocked(f"{role}_sha256_mismatch")
    return fd, identity


def _runtime(server_path, server_fd, deadline, received, *, extra_extensions=()):
    """Resolve the Arch ELF dependency closure without executing the candidate."""
    if any(not os.access(path, os.X_OK) for path in TOOLS.values()):
        raise ri.Blocked("isolation_runtime_tool_missing")
    python = Path(TOOLS["python3"]).resolve(strict=True)
    stdlib = Path("/usr/lib") / python.name
    loader = Path("/usr/lib/ld-linux-x86-64.so.2")
    if (
        not (stdlib / "encodings/__init__.py").is_file()
        or not loader.is_file()
        or stdlib.stat().st_uid != 0
        or stdlib.stat().st_mode & 0o022
    ):
        raise ri.Blocked("unsupported_system_runtime")
    vendor = Path(server_path).resolve().parent
    vendor = vendor if vendor.parent == Path("/usr/lib") and vendor.stat().st_uid == 0 else None
    mounts = {TOOLS["python3"]: python, TOOLS["ip"]: Path(TOOLS["ip"]), str(loader): loader}
    pending = [(source, target, False) for target, source in mounts.items()]
    pending.append((Path(f"/proc/self/fd/{server_fd}"), SERVER, True))
    # These backends are loaded dynamically by llama.cpp and have no DT_NEEDED edge.
    if vendor:
        pending.extend(
            (lib, f"/candidate/{lib.name}", True) for lib in sorted(vendor.glob("libggml-cpu-*.so"))
        )
    ext = re.compile(
        r"^(?:_socket|select|math|_struct|binascii|_posixsubprocess|fcntl|_json|_ssl)\."
    )
    pending.extend(
        (lib, str(lib), False)
        for lib in sorted((stdlib / "lib-dynload").glob("*.so"))
        if ext.match(lib.name) or lib.name.partition(".")[0] in extra_extensions
    )
    visited = set()
    while pending:
        source, target, is_vendor = pending.pop()
        if target in visited:
            continue
        if len(visited) >= 128:
            raise ri.Blocked("runtime_dependency_limit")
        visited.add(target)
        result = subprocess.run(
            [TOOLS["readelf"], "-dW", str(source)],
            capture_output=True,
            text=True,
            env=ri.ENV,
            timeout=min(3, ri._remaining(deadline, received)),
            pass_fds=(server_fd,) if target == SERVER else (),
            check=False,
        )
        if result.returncode:
            raise ri.Blocked(f"runtime_elf_unreadable:{target}")
        if target != SERVER:
            actual = source.resolve(strict=True)
            allowed = actual.parent in (
                Path("/usr/lib"),
                Path("/usr/bin"),
                vendor,
                stdlib / "lib-dynload",
            )
            info = actual.stat()
            if (
                not allowed
                or info.st_uid != 0
                or info.st_mode & 0o022
                or not stat.S_ISREG(info.st_mode)
            ):
                raise ri.Blocked(f"runtime_file_untrusted:{target}")
            if not target.startswith(f"{stdlib}/lib-dynload/"):
                mounts[target] = actual
        for name in re.findall(r"\(NEEDED\).*?\[([^]]+)\]", result.stdout):
            if not re.fullmatch(r"[a-zA-Z0-9_.+-]+\.so(?:\.[a-zA-Z0-9_.+-]+)?", name):
                raise ri.Blocked("runtime_dependency_name_invalid")
            if is_vendor and vendor and (vendor / name).is_file():
                pending.append((vendor / name, f"/candidate/{name}", True))
            elif (Path("/usr/lib") / name).is_file():
                pending.append((Path("/usr/lib") / name, f"/usr/lib/{name}", False))
            else:
                raise ri.Blocked(f"runtime_dependency_missing:{name}")
    return stdlib, mounts


def _command(config, server_fd, model_fd, worker_fd, runtime):
    stdlib, mounts = runtime
    bwrap = [
        TOOLS["bwrap"],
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
    for directory in ("/private-home", "/tmp", "/var/tmp", "/run"):
        bwrap += ["--size", "16777216", "--tmpfs", directory]
    for target, source in sorted(mounts.items()):
        bwrap += ["--ro-bind", str(source), target]
    for fd, target in ((server_fd, SERVER), (model_fd, MODEL)):
        bwrap += ["--ro-bind-fd", str(fd), target]
    bwrap += [
        "--ro-bind-data",
        str(worker_fd),
        "/probe.py",
        "--remount-ro",
        "/",
        "--chdir",
        "/private-home",
    ]
    for key, value in ROLE_ENV.items():
        bwrap += ["--setenv", key, value]
    bwrap += ["--", TOOLS["python3"], "-I", "-S", "-B", "/probe.py", json.dumps(config)]
    return [
        TOOLS["unshare"],
        "--user",
        "--map-root-user",
        "--net",
        "--fork",
        "--kill-child",
        "--",
        TOOLS["sh"],
        "-c",
        '/usr/bin/ip link set lo up && exec "$@"',
        "sh",
        *bwrap,
    ]


def _requests(profile):
    payload = li.build_chat_completions_payload(
        profile,
        [{"role": "user", "content": "Name one color in one word."}],
    )
    payload["chat_template_kwargs"] = {"enable_thinking": False}
    requests = {}
    for label, route in ROUTES.items():
        headers = (("Host", f"127.0.0.1:{PORT}"), ("Connection", "close"))
        post = label == "chat"
        body = ri._json(payload) if post else b""
        if post:
            headers += (("Content-Type", "application/json"), ("Content-Length", str(len(body))))
        requests[label] = http.serialize_request(
            http.HttpRequest(
                "POST" if post else "GET",
                route,
                headers,
                body,
            )
        )
    return requests


def _net_ok(facts):
    links = facts["links"]
    routes = facts["routes"]
    return (
        len(links) == 1
        and isolation.links_only_loopback_up(links) == (True, True)
        and not isolation.has_default_route(routes)
        and all(row.get("dev") == "lo" for row in routes)
    )


def _isolation_ok(facts, config):
    return (
        facts["pid"] == 1
        and facts["env"] == ROLE_ENV
        and _net_ok(facts)
        and facts["open_fds"] == [0, 1, 2]
        and facts["root_read_only"] is True
        and facts["asset_identities"] == config["asset_identities"]
        and facts["caps_dropped"] is True
        and facts["no_new_privs"] is True
        and facts["read_only_assets"] is True
        and facts["private_tmpfs"] is True
        and facts["private_writable"] is True
        and set(facts["hidden"]) == set(config["hidden"])
        and all(value is True for value in facts["hidden"].values())
        and all(
            facts["namespaces"][key] != inode and facts["namespaces"][key] > 0
            for key, inode in config["host_namespaces"].items()
        )
    )


def _response(label, data, profile):
    response = http.parse_response_bytes(data, max_bytes=WIRE_LIMIT)
    if response.status != 200:
        raise Failed(f"{label}_http_status:{response.status}")
    obj = ri._decode(response.body)
    if label == "health":
        return li.validate_health(
            obj, expected_model=profile.model_alias if "model" in obj else None
        )
    if label == "models":
        if obj.get("error") or any(obj.get(key) for key in pp.CANNED_MARKERS):
            raise Failed("models_response_rejected")
        items = obj.get("data")
        if (
            not isinstance(items, list)
            or len(items) != 1
            or not isinstance(items[0], dict)
            or items[0].get("id") != profile.model_alias
        ):
            raise Failed("models_alias_mismatch")
        if any(items[0].get(key) for key in pp.CANNED_MARKERS):
            raise Failed("models_response_rejected")
        return {"id": profile.model_alias}
    reply = pp.normalize_reply(pp.CHAT_ROUTE, obj, profile)
    usage = obj.get("usage")
    tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    if type(tokens) is not int or not 1 <= tokens <= profile.max_tokens:
        raise Failed("completion_tokens_missing_or_out_of_budget")
    if reply.tool_calls or reply.finish not in {"stop", "length"} or not reply.text.strip():
        raise Failed("chat_generation_missing")
    return {"model": reply.model, "finish": reply.finish, "completion_tokens": tokens}


class Launcher(ri.Server):
    control_limit = CONTROL_LIMIT

    def start(self, argv, fds):
        self.proc = subprocess.Popen(
            argv,
            cwd="/",
            env=ri.ENV,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            pass_fds=fds,
        )
        for name in self.data:
            pipe = getattr(self.proc, name)
            os.set_blocking(pipe.fileno(), False)
            self.selector.register(pipe, selectors.EVENT_READ, name)

    def drain(self, timeout=0):
        for key, _ in self.selector.select(timeout):
            chunk = os.read(key.fd, 65536)
            label = key.data
            if not chunk:
                self.selector.unregister(key.fileobj)
                key.fileobj.close()
            else:
                limit = self.control_limit if label == "stdout" else ri.STREAM_LIMIT
                self.counts[label] += len(chunk)
                self.data[label].extend(chunk[: max(0, limit - len(self.data[label]))])

    def collect(self, deadline, received):
        while True:
            if (
                self.counts["stdout"] > self.control_limit
                or self.counts["stderr"] > ri.STREAM_LIMIT
            ):
                raise Failed("sandbox_output_limit_exceeded")
            exited = self.exited()
            if exited and not self.selector.get_map():
                return
            if exited and time.monotonic() >= deadline:
                raise Failed("sandbox_descendants_held_pipes")
            self.drain(min(0.05, ri._remaining(deadline, received)))

    def cleanup(self):
        proc = self.proc
        receipt = {
            "pid": proc.pid,
            "pgid": proc.pid,
            "signals_sent": [],
            "errors": [],
            "remaining_pids": None,
            "pipes_drained": False,
            "reaped": False,
        }

        def observe():
            self.drain()
            receipt["remaining_pids"] = ri._group_members(proc.pid)
            receipt["pipes_drained"] = not self.selector.get_map()
            return self.exited() and receipt["remaining_pids"] == [] and receipt["pipes_drained"]

        done = False
        try:
            for sig, grace in ((signal.SIGTERM, ri.TERM_GRACE), (signal.SIGKILL, ri.KILL_GRACE)):
                try:
                    if observe():
                        done = True
                        break
                except (OSError, ValueError, IndexError) as exc:
                    receipt["errors"].append(f"observe:{type(exc).__name__}")
                try:
                    os.killpg(proc.pid, sig)
                    receipt["signals_sent"].append(sig.name)
                except ProcessLookupError:
                    pass
                except OSError as exc:
                    receipt["errors"].append(f"signal:{exc.errno}")
                until = time.monotonic() + grace
                try:
                    while not (done := observe()) and time.monotonic() < until:
                        time.sleep(0.015)
                except (OSError, ValueError, IndexError) as exc:
                    receipt["errors"].append(f"observe:{type(exc).__name__}")
                if done:
                    break
            rc = proc.wait(timeout=0.15)
            receipt.update(reaped=True, returncode=rc, exit_signal=-rc if rc < 0 else None)
        except (OSError, subprocess.TimeoutExpired) as exc:
            receipt["errors"].append(f"reap:{type(exc).__name__}")
        finally:
            proc.stdout.close()
            proc.stderr.close()
        receipt["ok"] = done and receipt["reaped"] and not receipt["errors"]
        return receipt


def _consume(data, config, requests, profile, root, result, *, complete):
    artifacts = result["artifacts"]
    results = result["probes"]
    started = ended = False
    error = isolation_error = validation_error = None
    for line in data.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            if complete:
                raise Failed("sandbox_control_truncated")
            break
        event = ri._decode(line)
        kind = event["event"]
        if ended and kind != "error":
            raise Failed("sandbox_control_after_cleanup")
        if kind == "isolation" and "isolation" not in result:
            result["isolation"] = event["facts"]
            if not _isolation_ok(event["facts"], config):
                isolation_error = "isolation_facts_rejected"
        elif kind == "server" and "isolation" in result and not isolation_error and not started:
            if type(event["pid"]) is not int or event["pid"] <= 1:
                raise Failed("invalid_server_pid")
            result["server_pid_in_namespace"] = event["pid"]
            started = True
        elif kind == "request" and started:
            label = event["label"]
            name = f"{label}.request.http"
            if label not in requests or name in artifacts:
                raise Failed("invalid_request_event")
            artifacts[name] = ri._publish(root, name, requests[label])
        elif kind == "response" and started:
            label = event["label"]
            name = f"{label}.response.http"
            if (
                label not in requests
                or name in artifacts
                or f"{label}.request.http" not in artifacts
            ):
                raise Failed("invalid_response_event")
            raw = base64.b64decode(event["base64"], validate=True)
            if len(raw) > WIRE_LIMIT:
                raise Failed("sandbox_response_limit_exceeded")
            artifacts[name] = ri._publish(root, name, raw)
            try:
                results[label] = _response(label, raw, profile)
            except (Failed, li.LocalInferenceError, http.HttpError) as exc:
                validation_error = validation_error or str(exc)
        elif kind == "cleanup" and started:
            result["server_cleanup"] = event["facts"]
            ended = True
        elif kind == "error" and error is None:
            error = event["reason"]
            result["worker_error"] = error
        else:
            raise Failed("unexpected_sandbox_event")
    if ended:
        cleanup = result["server_cleanup"]
        if (
            cleanup.get("ok") is not True
            or cleanup.get("remaining_pids") != []
            or type(cleanup.get("returncode")) is not int
        ):
            raise Failed("server_cleanup_unconfirmed")
    if not complete:
        return
    if isolation_error:
        raise ri.Blocked(isolation_error)
    if validation_error:
        result["validation_error"] = validation_error
    if validation_error and error != "deadline_exceeded":
        raise Failed(validation_error)
    if error:
        if (
            error in {"deadline_exceeded", "server_start_failed", "server_early_exit"}
            or not started
        ):
            raise ri.Blocked(error)
        raise Failed(error)
    if not started:
        raise ri.Blocked("sandbox_unavailable_or_no_attestation")
    if not ended or set(results) != set(ROUTES):
        raise Failed("incomplete_probe_or_cleanup")


def _run(args, stack, root, path, result, received):
    if not args.allow_isolated_inference:
        raise ri.Blocked("explicit_allow_isolated_inference_required")
    if os.geteuid() == 0:
        raise ri.Blocked("unprivileged_host_user_required")
    if (
        not math.isfinite(args.deadline_seconds)
        or not CLEANUP_RESERVE < args.deadline_seconds <= 120
    ):
        raise ri.Blocked("deadline_out_of_range")
    deadline = time.monotonic() + args.deadline_seconds - CLEANUP_RESERVE
    profile = li.InferenceProfile(
        MODEL,
        args.model_sha256,
        server_path=SERVER,
        server_sha256=args.server_sha256,
        model_alias=args.model_alias,
        ctx_size=args.ctx_size,
        threads=args.threads,
        n_gpu_layers=0,
        device=args.device,
        port=PORT,
        seed=args.seed,
        max_tokens=args.max_tokens,
    )
    if (
        profile.ctx_size > 32768
        or profile.threads > 64
        or profile.max_tokens > 512
        or profile.seed > 2**32 - 2
        or len(profile.model_alias) > 128
        or not profile.model_alias.isprintable()
        or profile.model_alias.startswith("-")
    ):
        raise ri.Blocked("profile_out_of_range")
    pins = {}
    for role in ("server", "model"):
        pins[role] = _pin(
            role,
            getattr(args, role),
            getattr(args, role + "_sha256"),
            deadline,
            received,
            stack,
            result["assets"].setdefault(role, {}),
        )
    server_fd, model_fd = pins["server"][0], pins["model"][0]
    runtime = _runtime(args.server, server_fd, deadline, received)
    worker_fd = os.open(WORKER, os.O_RDONLY | os.O_NOFOLLOW)
    stack.callback(os.close, worker_fd)
    worker_stat = os.fstat(worker_fd)
    if not stat.S_ISREG(worker_stat.st_mode) or not 0 < worker_stat.st_size < 64 * 1024:
        raise ri.Blocked("probe_worker_invalid")
    result["worker_sha256"] = hashlib.sha256(
        os.pread(worker_fd, worker_stat.st_size, 0)
    ).hexdigest()
    result["artifacts"]["host-sentinel"] = ri._publish(root, "host-sentinel", os.urandom(32))
    hidden = {
        str(path),
        str(path / "host-sentinel"),
        str(ri.REPO),
        str(Path.home()),
        "/dev/dri",
        "/root",
        "/sys",
        str(Path.home() / ".local/state/molt"),
    }
    hidden.update(
        value
        for key, value in os.environ.items()
        if key
        in {
            "XDG_CONFIG_HOME",
            "XDG_STATE_HOME",
            "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            "XDG_RUNTIME_DIR",
            "CODEX_HOME",
        }
        and value.startswith("/")
        and len(value) <= 4096
    )
    requests = _requests(profile)
    config = {
        "hidden": sorted(hidden),
        "env": ROLE_ENV,
        "port": PORT,
        "wire_limit": WIRE_LIMIT,
        "deadline": deadline - 0.7,
        "alias": profile.model_alias,
        "host_namespaces": {
            key: os.stat(f"/proc/self/ns/{entry}").st_ino
            for key, entry in isolation.PROC_NS_NAMES.items()
        },
        "asset_identities": {SERVER: list(pins["server"][1]), MODEL: list(pins["model"][1])},
        "server_argv": li.build_server_argv(profile) + ["--jinja", "--no-ui-mcp-proxy"],
        "requests": {label: base64.b64encode(raw).decode() for label, raw in requests.items()},
    }
    result.update(
        host_namespaces=config["host_namespaces"],
        server_argv=config["server_argv"],
        role_environment=ROLE_ENV,
        readonly_mounts=sorted(runtime[1]),
        private_storage="namespace_tmpfs_only",
    )
    argv = _command(config, server_fd, model_fd, worker_fd, runtime)
    with selectors.DefaultSelector() as selector:
        launcher = Launcher(selector)
        issue = None
        try:
            ri._remaining(deadline, received)
            launcher.start(argv, (server_fd, model_fd, worker_fd))
            launcher.collect(deadline, received)
        except (ri.Blocked, Failed, OSError) as exc:
            issue = exc
        finally:
            if launcher.proc is not None:
                result["launcher_cleanup"] = launcher.cleanup()
    if launcher.proc is None:
        raise ri.Blocked(f"sandbox_launch_failed:{issue}")
    result["byte_counts"] = launcher.counts
    result["artifacts"]["sandbox.stderr.log"] = ri._publish(
        root, "sandbox.stderr.log", bytes(launcher.data["stderr"])
    )
    result["artifacts"]["sandbox.events.jsonl"] = ri._publish(
        root, "sandbox.events.jsonl", bytes(launcher.data["stdout"])
    )
    try:
        _consume(
            bytes(launcher.data["stdout"]),
            config,
            requests,
            profile,
            root,
            result,
            complete=issue is None,
        )
    finally:
        cleanup = result["launcher_cleanup"]
        if not cleanup["ok"] or (issue is None and cleanup["signals_sent"]):
            raise Failed("sandbox_cleanup_unconfirmed")
    if issue:
        raise issue
    if cleanup["returncode"] != 0:
        raise Failed(f"unexpected_sandbox_exit:{cleanup['returncode']}")
    for role, (fd, identity) in pins.items():
        if ri._identity(os.fstat(fd)) != identity:
            raise Failed(f"{role}_changed_during_run")
    ri._remaining(deadline, received)


def _parser():
    parser = ri.Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--allow-isolated-inference", action="store_true")
    for name in ("server", "server-sha256", "model", "model-sha256", "evidence-dir"):
        parser.add_argument(f"--{name}")
    parser.add_argument("--model-alias", default="local-model")
    parser.add_argument("--ctx-size", type=int, default=2048)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max-tokens", type=int, default=32)
    parser.add_argument("--deadline-seconds", type=float, default=115)
    parser.add_argument("--device", choices=("none",), default="none")
    return parser


def main(argv=None):
    result = dict(
        ri.MARKERS,
        verdict="BLOCKED",
        reason=None,
        started_at=ri._now(),
        artifacts={},
        assets={},
        probes={},
    )
    with ExitStack() as stack, ri._interrupts() as received:
        root = None
        try:
            args = _parser().parse_args(argv)
            path, root = _evidence(args.evidence_dir, stack)
            result["result_path"] = str(path / "RESULT.json")
            _run(args, stack, root, path, result, received)
            result["verdict"] = "PASS"
        except (Failed, http.HttpError, li.ValidationError, KeyError, TypeError) as exc:
            result.update(verdict="FAIL", reason=str(exc))
        except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
            result["reason"] = str(exc)
        result["finished_at"] = ri._now()
        if root is not None:
            try:
                ri._publish(root, "RESULT.json", ri._json(result))
            except OSError as exc:
                result.update(
                    verdict="FAIL", reason=f"evidence_publish_failed:{exc}", result_path=None
                )
    print(
        json.dumps(
            {
                key: value
                for key, value in result.items()
                if key in (*ri.MARKERS, "verdict", "reason", "result_path")
            },
            sort_keys=True,
        )
    )
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    raise SystemExit(main())
