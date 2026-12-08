"""Case runner. The supervisor owns all process lifetimes and evidence writes."""

import argparse
import errno
import http.client
import importlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import observer, recovery
from .evidence import (
    CALLER,
    DOC,
    FIXTURE,
    ROOT,
    Blocked,
    Evidence,
    Failure,
    digest,
    filesystem,
    inventory,
    require,
    sha,
)
from .sandbox import (
    Binding,
    attest_role,
    identity,
    init_role,
    listeners,
    network_facts,
    reserve_port,
    role,
    wait_for,
)

CASES = ("00", "01", "02", "06", "07", "03", "04", "05", "PROCESS-SUBSTITUTION", "MISSING-BINARY",
         "RECORDER-CALIBRATION", "OBSERVER-MISSING", "L3-INDEPENDENCE")


class Workspace:
    def __init__(self, ev, module, temp, args):
        self.ev = ev
        self.executable = args.molt_bin
        self.kernel = args.kernel_bin
        self.workspace = temp / "workspace"
        self.state = temp / "state"
        self.state.mkdir(mode=0o700)
        self.temp = temp
        cli_module = importlib.import_module(f"{module}.molt_cli")
        adapter_error = importlib.import_module(f"{module}.errors").AdapterError
        cli_cls = cli_module.MoltCLI

        class LoggedCLI(cli_cls):
            def _run(instance, argv, expect=(0,)):
                result = super()._run(argv, expect=tuple(range(256)))
                ev.event("molt_cli", argv=argv, rc=result.returncode, stdout=result.stdout, stderr=result.stderr)
                if result.returncode not in expect:
                    code, _ = cli_module.classify_failure(result.returncode, result.stderr)
                    facts = {"returncode": result.returncode}
                    if result.stderr.strip() in {"error: stale generation", "error: stale branch head"}:
                        facts["diagnostic"] = result.stderr.strip().removeprefix("error: ")
                    raise adapter_error(code, "real Molt CLI failure", facts)
                return result

        self.cli = LoggedCLI(self.executable, self.workspace, timeout=10)

    @contextmanager
    def serve(self):
        self.cli._run(["version", "--workspace", str(self.workspace), "init", "--kernel", self.kernel, "--synthetic"])
        ref = f"raw/{self.ev.case}-kernel.log"
        argv = [self.executable, "version", "--workspace", str(self.workspace), "serve", "--kernel", self.kernel]
        with (self.ev.path / ref).open("xb") as log:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            try:
                def ready():
                    if process.poll() is not None:
                        raise Blocked("trusted Molt server exited")
                    return any(p.is_socket() for p in self.workspace.rglob("*.sock"))

                wait_for(ready, "trusted Molt server socket unavailable", timeout=5)
                self.ev.processes.append(dict(case=self.ev.case, role="trusted-kernel-launcher", argv=argv,
                                              identity=identity(process.pid), source=ref))
                yield
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=4)

    def seed(self, content, generation, head=None):
        stage = self.temp / f"seed-{generation}"
        stage.mkdir()
        (stage / "keep.txt").write_bytes(content)
        manifest = self.temp / f"manifest-{generation}.json"
        manifest.write_text('["keep.txt"]')
        argv = ["--root", stage, "--manifest", manifest, "--expect-generation", generation, "--include-request-id"]
        if head:
            argv.extend(("--expect-head", head))
        return self.cli._json("commit-files", *map(str, argv))


def provider_rows(path):
    return [row for line in path.read_text().splitlines() if line.startswith("{")
            and "method" in (row := json.loads(line))]


def endpoint_calibration(ev, kind, port, source):
    """Exercise metadata/generation and refusal; never promote endpoint counts."""
    from .provider import PROMPT

    abandoned = reserve_port()
    while abandoned == port:
        abandoned = reserve_port()
    with socket.socket() as sock:
        refused = sock.connect_ex(("127.0.0.1", abandoned))
    require(refused == errno.ECONNREFUSED, "calibration refused connection not observed")
    path = "/v1/chat/completions" if kind == "opencode" else "/v1/responses"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        for method, target, body in [("GET", "/v1/models", None), *(("POST", path, json.dumps({"prompt": PROMPT})) for _ in range(2))]:
            conn.request(method, target, body)
            response = conn.getresponse()
            require(response.status == 200 and bool(response.read()), "fixture calibration reply unavailable")
    finally:
        conn.close()
    rows = wait_for(lambda: observed if len(observed := provider_rows(source)) == 3 else None,
                    "fixture endpoint calibration ingress unavailable", timeout=2)
    require([row["generation"] for row in rows] == [False, True, True], "fixture calibration counters differ")
    ev.event("endpoint_calibration", refused_errno=refused, ingress=len(rows), generation=2,
             inference=0, independent_of_case_windows=True)


def read_history(ws):
    return json.loads(ws.cli._run(["version", "--workspace", str(ws.workspace), "history"]).stdout)


def commit_case(ev, case, ws, orch, data, prepared):
    stage = ws.temp / "caller-stage"
    staged = (Path(prepared["export_path"]) / "keep.txt").read_bytes()
    later = b"competitor's later edit\n"
    proposal = orch.propose_commit(prepared, data["result"]["result_digest"], stage, ["keep.txt"], state_dir=ws.state)
    grant = {key: proposal[key] for key in ("authorization_ref", "state_id", "branch", "generation", "head",
                                          "manifest_digest", "state_dir", "write_namespace_id")}
    require(proposal["manifest"] == ["keep.txt", "result.json"] and
            proposal["digests"] == inventory(stage), "grant inventory differs from staged bytes")
    ev.event("caller_grant", proposal=proposal, grant=grant)
    wanted = staged
    if case == "07":
        competitor = ws.seed(later, prepared["generation"], prepared["head"])
        expected, event = competitor["snapshot"], competitor["event"]
        after_competitor = ws.cli.status()
        history_before = read_history(ws)
        wanted = later
        try:
            orch.commit(ws.cli, proposal, grant, state_dir=ws.state)
        except orch.AdapterError as exc:
            require(exc.code == "commit_conflict" and exc.facts.get("returncode") == 3 and
                    exc.facts.get("diagnostic") in {"stale generation", "stale branch head"},
                    f"unexpected adapter conflict facts {exc.code} {exc.facts}")
        else:
            raise Failure("stale caller grant committed")
    else:
        outcome = orch.commit(ws.cli, proposal, grant, state_dir=ws.state)
        ev.event("caller_commit", receipt=outcome)
        expected = outcome["molt_snapshot_id"]
        event = outcome["audit_event"]
    status = ws.cli.status()
    history = read_history(ws)
    require(status["branches"][prepared["branch"]] == expected and
            status["generation"] == prepared["generation"] + 1, "public branch or generation differs")
    if case == "07":
        require(status == after_competitor and history == history_before, "stale attempt changed status or history")
    export = ws.temp / "oracle"
    export.mkdir()
    tree = Path(ws.cli.export(expected, export)["tree"])
    require((tree / "keep.txt").read_bytes() == wanted, "public export bytes differ")
    ev.event("public_oracles", snapshot=expected, status=status, history=history,
             export=inventory(tree), audit=ws.cli.audit(event))


def run_case(ev, kind, args, binary, case, work):
    transport = importlib.import_module(f"adapters.{kind}.l3.transport")
    orch = importlib.import_module(f"adapters.{kind}.orchestrator")
    if case == "MISSING-BINARY":
        try:
            selected_binary(work / "absent")
        except Blocked as exc:
            ev.event("blocked_as_expected", reason=str(exc))
            return "missing native executable rejected before launch"
        raise Failure("missing native executable accepted")
    if case == "OBSERVER-MISSING":
        try:
            observer.require_zero()
        except Blocked as exc:
            ev.event("blocked_as_expected", reason=str(exc))
            return "mandatory zero-provider predicate rejected incomplete coverage"
        raise Failure("zero-provider predicate accepted missing observer")
    project = work / "project"
    project.mkdir()
    (project / "keep.txt").write_text("synthetic L3 pinned input\n")
    private, recorder = work / "harness-private", work / "recorder-private"
    init_role(private)
    init_role(recorder)
    port, provider_port = reserve_port(), reserve_port()
    while port == provider_port:
        provider_port = reserve_port()
    wait_for(lambda: not listeners(), "listeners remained after previous teardown", timeout=2)
    env = transport.configure(project, private, provider_port)
    hidden = [args.host_home, work / "workspace", ev.path]
    provider_command = ["/usr/bin/python3", "/fixture.py", str(provider_port), kind,
                        "reject" if case == "01" else "success"]
    with ExitStack() as stack:
        provider, provider_ref = stack.enter_context(role(ev, "provider", project, recorder, provider_command,
            hidden=hidden, mounts=[(Path(__file__).with_name("provider.py"), "/fixture.py")]))
        rec_ident = attest_role(ev, "provider", provider, provider_ref, provider_port, sha("/usr/bin/python3"),
                               expected_ports=[provider_port])
        if case == "RECORDER-CALIBRATION":
            endpoint_calibration(ev, kind, provider_port, ev.path / provider_ref)
            observer.require_zero()
        pin = project
        if case not in {"00", "PROCESS-SUBSTITUTION", "L3-INDEPENDENCE"}:
            ws = stack.enter_context(workspace(ev, kind, work, args))
            seed = ws.seed((project / "keep.txt").read_bytes(), 0)
            status = ws.cli.status()
            corr = (status["state_id"], "main", status["generation"], seed["snapshot"])
            (work / "export").mkdir()
            prepared = orch.prepare(ws.cli, seed["snapshot"], *corr, work / "export", None)
            pin = Path(prepared["export_path"])
        ev.event("native_port_unbound", port=port, project=inventory(pin))
        native_stack = stack.enter_context(ExitStack())
        native, native_ref = native_stack.enter_context(role(ev, "harness", pin, private,
            transport.command(binary, port), hidden=hidden, extra_env=env))
        native_ident = attest_role(ev, "harness", native, native_ref, port, sha(binary),
                                   expected_ports=[port, provider_port])
        if any(native_ident["namespaces"][k] == rec_ident["namespaces"][k] for k in ("mnt", "pid")):
            raise Blocked("role mount/PID namespace collision")
        binding = Binding(ev, native_ident, port)
        live = transport.Transport(ev, binding, withheld=case in {"03", "04", "05"}, project=pin)
        stack.callback(live.close)
        if case in {"00", "PROCESS-SUBSTITUTION", "L3-INDEPENDENCE"}:
            start = getattr(live, "start_session", None) or live.start_thread
            session = start(project, private)
            live.reread_session(session)
            if case in {"00", "L3-INDEPENDENCE"}:
                require(live.dispatches == 0, "unexpected turn dispatch")
                if case == "L3-INDEPENDENCE":
                    imported = sorted(name for name in sys.modules if name.startswith("adapters.") and
                                      (".tests." in name or name.endswith(".tests")))
                    require(not imported, "loaded fixture tests into the native probe")
                    ev.event("native_independence", harness=native_ident, imported_test_modules=imported)
                    return "native create/read used a distinct process and no L1/L2 test modules"
            else:
                live.close()
                native_stack.close()
                wait_for(lambda: not Path(f"/proc/{native_ident['pid']}").exists(), "native PID was not reaped")
                wait_for(lambda: not any(row[1].endswith(f":{port:04X}") for row in listeners()), "native listener still live")
                replacement, ref = stack.enter_context(role(ev, "replacement", project, private,
                    ["/usr/bin/python3", "-m", "http.server", str(port), "--bind", "127.0.0.1"], hidden=hidden))
                attest_role(ev, "replacement", replacement, ref, port, sha("/usr/bin/python3"),
                            expected_ports=[port, provider_port])
                try:
                    live.reread_session(session)
                except Blocked as exc:
                    require(str(exc).startswith("process_binding:"), "substitution blocked for the wrong reason")
                    ev.event("blocked_as_expected", reason=str(exc))
                    return "replacement rejected at process binding"
                raise Failure("replacement accepted as native image")
        else:
            path, claim = ws.state / "record.json", ws.state / "caller.claim"
            if case == "04":
                start_name = "start_session" if kind == "opencode" else "start_thread"
                start = getattr(live, start_name)

                def start_with_contender(*argv):
                    recovery.contend(orch, prepared, claim, ev)
                    return start(*argv)

                setattr(live, start_name, start_with_contender)
            try:
                data = orch.execute(prepared, path, claim, live, "l3-owner")
            except orch.AdapterError as exc:
                ev.event("adapter_error", code=exc.code, facts=exc.facts)
                ev.json(f"raw/{case}-adapter-record.json", json.loads(path.read_bytes()))
                if case not in {"01", "03", "04", "05"}:
                    raise Blocked(f"native acceptance or result unavailable: {exc.code}") from exc
                data = None
                expected = "execution_failed" if case == "01" else "dispatch_unknown"
                if exc.code != expected and (not live.dispatches or exc.code in {"dispatch_unknown", "execution_unknown"}):
                    raise Blocked(f"expected native {expected} unavailable: {exc.code}") from exc
                require(exc.code == expected, f"expected {expected}, observed {exc.code}")
            else:
                persisted = json.loads(path.read_bytes())
                ev.json(f"raw/{case}-adapter-record.json", persisted)
                require(persisted == data, "durable adapter record differs from execute result")
                require(case not in {"01", "03", "04", "05"}, "unexpected adapter completion")
            rows = provider_rows(ev.path / provider_ref)
            generation = [row for row in rows if row["generation"]]
            if not generation:
                raise Blocked("no causal fixture generation ingress on the configured endpoint")
            require(live.dispatches == 1, "adapter did not make exactly one dispatch")
            if case == "01":
                require(all(row.get("response_status") == 403 for row in generation), "fixture denial unavailable")
                if not live.rejection:
                    raise Blocked("native terminal error omitted the fixture denial")
            elif case in {"03", "04", "05"}:
                durable = json.loads(path.read_bytes())
                require(data is None and live.dispatches == 1 and durable["dispatch"]["state"] == "sent_unknown",
                        "unknown dispatch record missing")
                ev.event("unknown_dispatch_verified", dispatch=durable["dispatch"])
                if case in {"04", "05"}:
                    recovery.restart(ev, orch, prepared, path, claim, live,
                                     lambda: provider_rows(ev.path / provider_ref), case=case)
            else:
                challenges = {row["challenge"] for row in generation if row.get("prompt_present")
                              and row.get("challenge_in_request") is False}
                if not challenges or live.answer is None:
                    raise Blocked("provider-origin challenge or native answer unavailable")
                require(live.answer in challenges and live.independent_answer == live.answer and
                        persisted["result"]["result_digest"] == digest(live.answer),
                        "provider/native/reread/persisted bytes differ")
                ev.event("challenge_binding", provider_sha256=digest(live.answer),
                         reread_sha256=digest(live.independent_answer), record_sha256=persisted["result"]["result_digest"])
                if case in {"06", "07"}:
                    commit_case(ev, case, ws, orch, data, prepared)
    if case in {"00", "03"}:
        observer.require_zero()
    return {"01": "native terminal failure after fixture denial", "02": "provider challenge matched native and persisted bytes",
            "06": "caller grant applied to pinned inventory", "07": "real stale conflict preserved competitor bytes"}[case]


@contextmanager
def workspace(ev, kind, work, args):
    ws = Workspace(ev, f"adapters.{kind}", work, args)
    with ws.serve():
        yield ws


def selected_binary(path):
    found = shutil.which(str(path))
    if not found:
        raise Blocked("native binary unavailable")
    return Path(found).resolve(strict=True)


def worker(kind, args):
    ev = Evidence(args.evidence)
    ev.event("probe_start", mode=args.mode)
    sources = {str(path.relative_to(ROOT)): sha(path) for root in (ROOT / "adapters", ROOT / "molt")
               for path in sorted(root.rglob("*.py")) if path.is_file()}
    ev.json("adapter-identity.json", {"head": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                                      "source_sha256": digest(json.dumps(sources, sort_keys=True)), "files": sources})
    try:
        binary = selected_binary(args.binary)
    except Blocked:
        binary = None
    ev.json("binary-identity.json", {label: {"path": str(path), "sha256": sha(path)} if path else None
                                    for label, path in ((kind, binary), ("molt", args.molt_bin), ("kernel", args.kernel_bin))})
    ev.json("filesystem-before.json", filesystem(ROOT / "adapters"))
    ev.write("limitations.md", observer.PREDICATE + "\n\n"
             "No syscall-level port whitelist. The role PID/mount namespaces are distinct; both use the same "
             "isolated loopback-only case network view so no proxy/redirect is required.\n"
             "Endpoint counters are diagnostics. Fixture inference count describes the fixture only. "
             "No descendant observer has been calibrated. Local-model and Codex E3 were not exercised.\n")
    net = None
    try:
        net = network_facts()
    except (Blocked, OSError, subprocess.SubprocessError) as exc:
        ev.event("network_unavailable", reason=str(exc))
    ev.json("environment.json", dict(cwd=str(ROOT), python=sys.version, argv=sys.argv, network=net,
                                    supervisor=identity(os.getpid()), mode=args.mode,
                                    platform=dict(zip(("sysname", "nodename", "release", "version", "machine"), os.uname(), strict=True))))
    adapter_error = importlib.import_module(f"adapters.{kind}.errors").AdapterError
    for case in CASES:
        ev.case = case
        scope = "mandatory_no_model"
        label = CALLER if case in {"06", "07"} else FIXTURE if case in {"01", "02", "03"} else DOC
        refs = ["events.jsonl", "process-tree.txt", "provider-observation.json"]
        try:
            if case not in {"MISSING-BINARY", "OBSERVER-MISSING"} and (not binary or not net):
                raise Blocked("native binary or network isolation unavailable")
            os.environ["MOLT_KERNEL_BIN"] = args.kernel_bin
            with tempfile.TemporaryDirectory(prefix="l3-", dir="/tmp/opencode") as work:
                try:
                    reason = run_case(ev, kind, args, binary, case, Path(work))
                finally:
                    ev.json(f"raw/{case}-filesystem-final.json", filesystem(Path(work)))
            verdict = "PASS"
        except Blocked as exc:
            verdict, reason = "BLOCKED", str(exc)
        except Failure as exc:
            verdict, reason = "FAIL", str(exc)
        except adapter_error as exc:
            verdict, reason = "BLOCKED", f"adapter prerequisite unavailable: {exc.code}: {exc.detail}"
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
            verdict, reason = "BLOCKED", f"probe prerequisite unavailable: {type(exc).__name__}: {exc}"
        source = f"raw/{case}-provider.log"
        if (ev.path / source).is_file():
            rows = provider_rows(ev.path / source)
            ev.providers[case] = dict(endpoint_ingress=len(rows), endpoint_generation_ops=sum(row["generation"] for row in rows),
                                      fixture_inference_ops=0, attributable_attempts=None, attributable_ingress=None,
                                      complete=False, source=source)
            refs.append(source)
        refs.extend(str(path.relative_to(ev.path)) for path in sorted((ev.path / "raw").glob(f"{case}-*"))
                    if str(path.relative_to(ev.path)) not in refs)
        ev.verdict(case, scope, verdict, reason, label, refs)
    ev.json("filesystem-after.json", filesystem(ROOT / "adapters"))
    return ev.finish(kind, args.mode)


def main(kind):
    local_invocation = any(value == "--mode=local-model" or
                           (value == "local-model" and i and sys.argv[i - 1] == "--mode")
                           for i, value in enumerate(sys.argv))

    class ProbeParser(argparse.ArgumentParser):
        def error(self, message):
            super().error("invalid local-model invocation" if local_invocation else message)

    parser = ProbeParser(allow_abbrev=not local_invocation)
    parser.add_argument("--mode", required=True, choices=("no-model", "local-model") if kind == "opencode" else ("no-model",))
    parser.add_argument("--molt-bin", required=True)
    parser.add_argument("--kernel-bin", required=True)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--allow-synthetic-commits", action="store_true")
    parser.add_argument("--llama-bin")
    parser.add_argument("--model")
    args = parser.parse_args()
    prefix = f"MOLT_{kind.upper()}"
    if os.environ.get(prefix + "_PROBE") != "1" or not args.allow_synthetic_commits:
        parser.error("probe and synthetic commits must be explicitly enabled")
    if args.mode == "local-model" and (os.environ.get(prefix + "_LOCAL_MODEL") != "1" or not args.llama_bin or not args.model):
        parser.error("explicit local-model opt-in and assets required")
    args.host_home = str(Path.home().resolve())
    args.binary = os.environ.get(kind.upper() + "_BIN", kind)
    if args.mode == "local-model":
        from adapters.opencode.l3.local_model import main as local_main

        return local_main(args)
    try:
        args.molt_bin = str(selected_binary(args.molt_bin))
        args.kernel_bin = str(selected_binary(args.kernel_bin))
        args.evidence = args.evidence.absolute()
        resolved = args.evidence.resolve()
        checkout_roots = (ROOT, Path(subprocess.check_output(["git", "rev-parse", "--path-format=absolute",
                           "--git-common-dir"], text=True).strip()).parent)
        if any(resolved.is_relative_to(root) for root in checkout_roots) or args.evidence != resolved:
            parser.error("evidence path must be canonical and outside checkouts")
    except (Blocked, OSError) as exc:
        parser.error(str(exc))
    os.umask(0o077)
    # Network isolation includes the supervisor and both separately sandboxed roles.
    script = ("import subprocess, sys; "
              "subprocess.run(['/usr/bin/ip','link','set','lo','up'],check=True); "
              "from adapters.l3_support.scenarios import worker; "
              "import argparse,json,pathlib; a=argparse.Namespace(**json.loads(sys.argv.pop(1))); "
              "a.evidence=pathlib.Path(a.evidence); sys.exit(worker(sys.argv.pop(1),a))")
    try:
        args.evidence.mkdir(mode=0o700)
    except OSError as exc:
        parser.error(str(exc))
    private = args.evidence / "raw" / "trusted-private"
    private.parent.mkdir(mode=0o700)
    private.mkdir(mode=0o700)
    keys = ("HOME", "CODEX_HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
            "XDG_STATE_HOME", "XDG_RUNTIME_DIR")
    env = {"PATH": "/usr/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    for key in keys:
        subdir = private / key.lower()
        subdir.mkdir(mode=0o700)
        env[key] = str(subdir)
    argv = ["/usr/bin/unshare", "--user", "--map-root-user", "--net", "--fork", "--kill-child",
            sys.executable, "-c", script, json.dumps(vars(args), default=str), kind, *sys.argv]
    Evidence(args.evidence).json("launch-command.json", {"argv": argv, "environment": env, "cwd": str(ROOT)})
    try:
        with (args.evidence / "launch.log").open("xb") as log:
            result = subprocess.run(argv, env=env, cwd=ROOT, stdout=log, stderr=log, timeout=240)
        rc = result.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        rc = str(exc)
    if rc in {0, 1, 3} and (args.evidence / "SUMMARY.md").is_file():
        return rc
    print(f"namespace worker unavailable (exit {rc}): {args.evidence / 'launch.log'}", file=sys.stderr)
    return 3
