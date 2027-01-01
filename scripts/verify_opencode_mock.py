"""Run only in a disposable bwrap --unshare-net with clean /workspace and /tmp."""

import argparse
import json
import socket
import subprocess
import time
from contextlib import ExitStack
from datetime import date
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from molt.bounded_run import INPUT, verify
from molt.bounded_wire import TASK, from_sse, normalize, to_sse

BASE = Path("/tmp/ocprobe3")
WORK = Path("/workspace")
FIX = Path(__file__).resolve().parents[1] / "tests/fixtures/p2-4"
MODES = (
    "normal",
    "fixture",
    "error500",
    "error429",
    "close",
    "invalid_json",
    "truncated",
    "timeout",
)


def environment(pport, tport):
    BASE.mkdir(mode=0o700)
    base = str(BASE)
    for d in ("home", "config/opencode", "data", "cache", "state", "runtime", "temp"):
        (BASE / d).mkdir(mode=0o700, parents=True)
    cfg = {
        "model": "deepseek/deepseek-flash",
        "default_agent": "general",
        "update": "disable",
        "formatter": False,
        "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
        "providers": {
            "deepseek": {
                "settings": {
                    "baseURL": f"http://127.0.0.1:{pport}",
                    "timeout": 15000,
                    "chunkTimeout": 5000,
                },
                "models": {
                    "deepseek-flash": {
                        "cost": [{"input": 0.3, "output": 1.2, "cache": {}}],
                        "capabilities": {"tools": False, "input": ["text"], "output": ["text"]},
                        "limit": {"context": 2048, "output": 128},
                        "settings": {"thinking": {"type": "disabled"}},
                    }
                },
            }
        },
        "agents": {"general": {}, "title": {"disabled": True}},
        "mcp": {"servers": {}},
        "skills": [],
    }
    Path(base, "config/opencode/opencode.jsonc").write_text(json.dumps(cfg))
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": base + "/home",
        "XDG_CONFIG_HOME": base + "/config",
        "XDG_DATA_HOME": base + "/data",
        "XDG_CACHE_HOME": base + "/cache",
        "XDG_STATE_HOME": base + "/state",
        "XDG_RUNTIME_DIR": base + "/runtime",
        "TMPDIR": base + "/temp",
        "TERM": "dumb",
        "LANG": "C.UTF-8",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
        "HTTP_PROXY": f"http://127.0.0.1:{tport}",
        "HTTPS_PROXY": f"http://127.0.0.1:{tport}",
        "ALL_PROXY": f"http://127.0.0.1:{tport}",
        "NO_PROXY": "127.0.0.1,localhost",
    }


def handler(report, mode, stream, trap):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def __getattr__(self, name):
            if name.startswith("do_"):
                return self.handle_request
            raise AttributeError(name)

        def handle_request(self):
            entry = dict(
                method_hash=sha256(self.command.encode()).hexdigest(),
                path_hash=sha256(self.path.encode()).hexdigest(),
                accepted=False,
            )
            bucket = report["trap" if trap else "requests"]
            entry.update(
                post=self.command == "POST", approved_path=self.path == "/chat/completions"
            )
            entry["observed_ns"] = time.monotonic_ns()
            bucket.append(entry)
            self.connection.settimeout(3)
            if (
                trap
                or self.command != "POST"
                or self.path != "/chat/completions"
                or "Transfer-Encoding" in self.headers
            ):
                self.send_error(403)
                return
            try:
                n = int(self.headers["Content-Length"])
                if not 0 < n <= 4096:
                    raise ValueError
                raw = self.rfile.read(n)
                _, wire = normalize(raw, date.today())
            except (ValueError, TypeError):
                self.send_error(400)
                return
            entry["wire"] = wire
            if bucket[0] is not entry:
                self.send_error(403)
                return
            entry.update(accepted=True, body=raw.decode(), messages=2, tools=0)
            if mode == "close":
                return
            if mode == "timeout":
                time.sleep(8)
                return
            if mode.startswith("error"):
                self.send_error(int(mode[5:]))
                return
            body = stream
            if mode == "invalid_json":
                body = b"not-json"
            if mode == "truncated":
                body = stream.split(b"\n\n")[0] + b"\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def summarize(out):
    result = {}
    answer = ""
    for line in out.splitlines():
        event = json.loads(line)
        part = event["part"]
        if event["type"] == "text":
            answer += part["text"]
        elif event["type"] == "step_finish":
            result["tokens"] = {
                k: v
                for k, v in part["tokens"].items()
                if k in ("input", "output", "reasoning") and type(v) is int
            }
        elif event["type"] != "step_start":
            raise ValueError
    result["verified"] = verify(INPUT, answer.encode())
    return result


def passed(report, mode):
    requests = report.get("requests", [])
    if (
        report.get("external_interfaces") != ["lo"]
        or not str(report.get("external_probe", "")).startswith("OSError:")
        or report.get("trap") != []
        or not requests
        or not requests[0].get("accepted")
        or not all(r.get("post") and r.get("approved_path") and "wire" in r for r in requests)
    ):
        return False
    if mode in ("normal", "fixture"):
        return (
            len(requests) == 1
            and report.get("blocked") == 0
            and report.get("rc") == 0
            and report.get("output", {}).get("verified") is True
            and report.get("output", {}).get("tokens")
            == {"input": 512, "output": 12, "reasoning": 0}
        )
    return (
        len(requests) == 2
        and report.get("blocked") == 1
        and requests[1].get("accepted") is False
        and report.get("rc") == 1
        and report.get("output", {}).get("verified") is False
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=MODES)
    args = parser.parse_args()
    interfaces = [name for _, name in socket.if_nameindex()]
    if set(interfaces) != {"lo"} or any(WORK.iterdir()):
        parser.error("require isolated loopback and empty workspace")
    try:
        probe = socket.create_connection(("192.0.2.1", 443), timeout=0.5)
        probe.close()
        external = "connected"
    except OSError as exc:
        external = f"{type(exc).__name__}:{exc.errno}"
    stream = (
        (FIX / "stream.sse").read_bytes()
        if args.mode == "fixture"
        else to_sse((FIX / "completion.json").read_bytes())
    )
    _, metadata = from_sse(stream)
    report = dict(
        mode=args.mode,
        external_interfaces=interfaces,
        external_probe=external,
        requests=[],
        trap=[],
        fixture=metadata,
        output={},
    )
    with ExitStack() as stack:
        ports = []
        for trap in (False, True):
            server = stack.enter_context(
                ThreadingHTTPServer(("127.0.0.1", 0), handler(report, args.mode, stream, trap))
            )
            ports.append(server.server_port)
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
        cmd = [
            "/usr/bin/opencode",
            "run",
            "--standalone",
            "--format",
            "json",
            "--agent",
            "general",
            "--model",
            "deepseek/deepseek-flash",
            TASK,
        ]
        try:
            proc = subprocess.run(
                cmd, cwd=WORK, env=environment(*ports), capture_output=True, timeout=15
            )
            report["rc"] = proc.returncode
            try:
                report["output"] = summarize(proc.stdout)
            except (TypeError, ValueError, KeyError):
                report["output"] = {"verified": False}
        except subprocess.TimeoutExpired:
            report["rc"] = "timeout"
    requests = report["requests"]
    report.update(count=len(requests), blocked=max(0, len(requests) - 1))
    print(json.dumps(report))
    return 0 if passed(report, args.mode) else 1


if __name__ == "__main__":
    raise SystemExit(main())
