"""Opt-in caller-mediated smoke; private observations are never bundle inputs by default."""

import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path

from adapters.l3_support.evidence import ROOT, Blocked, Evidence, Failure, digest, require, sha
from adapters.l3_support.sandbox import (
    LO,
    STD,
    Binding,
    attest_role,
    endpoints,
    identity,
    init_role,
    listeners,
    local_address,
    network_facts,
    proc,
    reserve_port,
    role,
    wait_for,
)
from adapters.l3_support.scenarios import read_history, selected_binary, workspace

from .. import orchestrator as orch
from .transport import (
    ACK_SECONDS,
    LOCAL_MODEL,
    REREAD_SECONDS,
    ROLE_ENV,
    TURN_SECONDS,
    WIRE_SECONDS,
    LocalTransport,
    command,
    provider_config,
)

APPROVED = {
    "opencode": "1224552c2037c231e7a1647b6b08e6ac9060178e0ee4e2446c3c13116b581058",
    "llama": "3d86ec8664937c55c48007e47acc48b6deb6ee5654eb3029215f193aee330df5",
    "gguf": "745def087c9ec34d12a94eb9b31eb52dba958b36def510b7e8f6f2e6bf1be123",
}
RENDER = Path("/dev/dri/renderD128")
ICD = Path("/usr/share/vulkan/icd.d/intel_icd.json")
LLAMA_PACKAGE = Path("/usr/lib/llama.cpp-vulkan")
MODEL_MOUNT = "/model/" + LOCAL_MODEL
GGUF_SIZE = 17_486_174_848
LLAMA_STARTUP_SECONDS = 180
# Retained 8k/one-slot trial: projected 16,457 MiB, actual 16,150.32 MiB
# model buffer plus KV/recurrent/compute. Round upward with >2.5 GiB margin
# for startup/runtime allocations and contention on the shared iGPU.
MIN_FREE_MIB = 19 * 1024
CPU_BACKEND = re.compile(r"^.*\bload_backend: loaded CPU backend from /usr/lib/llama\.cpp-vulkan/"
                         r"libggml-cpu-[a-z0-9-]+\.so[ \t]*$", re.M)
VULKAN_BACKEND = re.compile(r"^.*\bload_backend: loaded Vulkan backend from /usr/lib/llama\.cpp-vulkan/"
                            r"libggml-vulkan\.so[ \t]*$", re.M)
DEVICE_SELECTED = re.compile(r"^.*\busing device Vulkan0 \(.*$", re.M)
FULL_OFFLOAD = re.compile(
    r"^(?P<offload>[^\n]*\bload_tensors: offloaded (?P<count>\d+)/(?P<total>\d+) layers to GPU)[ \t]*\n"
    r"(?P<buffer>[^\n]*\bload_tensors:[ \t]+Vulkan0 model buffer size = [ \t]*(?P<mib>\d+\.\d+) MiB)[ \t]*$", re.M)
MODEL_LOADED = re.compile(r"^.*\bsrv\s+server_run_i\w*:\s+model loaded[ \t]*$", re.M)
# Lower-level loader errors can be emitted by the optional memory-fit probe.
LOAD_ERROR = re.compile(r"^[\d.]+ E srv\s+\w+:\s+failed to load model(?:s on startup)?[,:]", re.M)
GRANT_KEYS = ("authorization_ref", "state_id", "branch", "generation", "head", "manifest_digest",
              "state_dir", "write_namespace_id")
STALE = {"stale generation", "stale branch head"}
LIMITATIONS = """Caller-mediated only; inputs and state are synthetic. Not an attestation of model input consumption.
One formal adapter send is distinct from an observed positive generation request. No provider exact count,
zero-provider, native write, native original recovery, replay or cancellation claim. No B7/L4 promotion.
O5/O6 remain BLOCKED: no complete attributable descendant/provider observer or authorized native-original query.
Inner finalization is not a teardown receipt; match the outer invocation and independently verify cleanup.
"""
OUTCOMES = {"complete", "input_unavailable", "dispatch_not_sent", "dispatch_unknown", "execution_unknown",
            "execution_failed", "result_unavailable"}
REFS = ("dispatch-events.jsonl", "result.json", "commit-receipt.json", "audit.json",
        "limitations.md", "limitations.md")
REASONS = {"not_attempted", "observer_unavailable", "setup_unavailable", "observed_invariant_breach",
           "outer_containment_or_release_unavailable", "incumbent_release_unavailable", "namespace_unavailable", "native_turn_unavailable",
           "native_result_unavailable", "native_positive_mismatch", "independent_result_agrees",
           "scoped_generation_unavailable", "positive_generation", "o3_receipt_unavailable", "o4_rejection_unavailable",
           "o3_verified", "o4_verified_stale", "capacity_unavailable", "postrun_binding_unavailable",
           "postrun_binding_mismatch"}
ROSTER = {"SUMMARY.md", "environment.json", "binary-identity.json", "model-identity.json",
          "provider-config-redacted.json", "snapshot.json", "dispatch-events.jsonl", "result.json",
          "commit-receipt.json", "audit.json", "test-results.txt", "limitations.md"}


def token(value, pattern=r"[a-f0-9]{64}"):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def number(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def canonical_json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False)


def fingerprint(value):
    return digest(canonical_json(value))


def files(value, *, staged=False):
    names = ("keep.txt", "opencode.json", "result.json") if staged else ("keep.txt", "opencode.json")
    return {key: token(value.get(key)) for key in names}


def public_pin(prepared):
    return {"state_id": token(prepared["state_id"], r"sha256:[a-f0-9]{64}"),
            "branch": "main" if prepared["branch"] == "main" else None,
            "snapshot": token(prepared["snapshot"]), "head": token(prepared["head"]),
            "generation": number(prepared["generation"]), "export_read_only": True,
            "digests": files(prepared["digests"])}


def public_attempt(path, live):
    if not path.is_file():
        return {}, []
    value = orch.inspect(path)
    fact = value["facts"]
    result = fact["result"]
    terminal = result.get("terminal")
    state = fact["dispatch"].get("state")
    outcome = value["outcome"]
    assistant_id = token(fact.get("opencode_assistant_result_id"), r"msg_[A-Za-z0-9]{1,80}")
    assistant = digest(assistant_id) if assistant_id else None
    events = [{"event": "durable_record", "sequence": 1,
               "record_id": token(fact.get("adapter_record_id"), r"[a-f0-9]{32}"), "record_sha256": sha(path),
               "state": state if state in ("intent", "not_sent", "sent_unknown", "accepted") else None,
               "session_sha256": digest(live.sid) if live.sid and fact.get("opencode_session_id") == live.sid else None,
               "user_sha256": digest(live.user) if live.user and fact.get("opencode_user_item_id") == live.user else None,
               "assistant_sha256": assistant, "prompt_deliveries_attempted": number(live.dispatches),
               "request_digest": token(fact["dispatch"].get("request_digest")),
               "acceptance_source": live.ack_source if state == "accepted" else None}]
    return {"terminal": terminal if terminal in ("failed", "completed") else None,
            "outcome": outcome if outcome in OUTCOMES else None, "assistant_sha256": assistant,
            "result_sha256": token(result.get("result_digest")),
            "independent_read_matches": result.get("verified") is True, "contradiction": live.contradiction}, events


class Report:
    """Only fixed fields of explicitly projected observations cross this boundary."""

    def __init__(self):
        self.rows = [("BLOCKED", "not_attempted")] * 4 + [("BLOCKED", "observer_unavailable")] * 2
        self.env = {"os": "Linux", "python": list(sys.version_info[:3]),
                    "kernel": token(os.uname().release, r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z._+-]{1,64})?"),
                    "bounds_seconds": [WIRE_SECONDS, ACK_SECONDS, TURN_SECONDS, REREAD_SECONDS],
                    "containment": "unverified", "cleanup": "outer_receipt_required",
                    "invocation": ["--mode", "local-model", "--allow-synthetic-commits"],
                    "network": None, "incumbent_disposition": None, "minimum_free_mib": MIN_FREE_MIB}
        self.binary = {"expected": dict(APPROVED)}
        self.model = {"alias": LOCAL_MODEL, "modelID": LOCAL_MODEL, "mount_alias": MODEL_MOUNT}
        self.config = {}
        self.pin = {}
        self.dispatch = []
        self.result = {}
        self.receipt = {}
        self.audit = {}
        self.binary["postrun_binding"] = "not_checked"

    def finalize(self, root):
        gate = self.binary["postrun_binding"]
        if gate != "verified":
            # Operation facts remain in the typed files; an unbound candidate
            # cannot publish any of those provisional observations as PASS.
            self.rows[:4] = [("BLOCKED", "postrun_binding_unavailable") if verdict == "PASS" else (verdict, reason)
                             for verdict, reason in self.rows[:4]]
            if gate == "mismatch" and not any(verdict == "FAIL" for verdict, _ in self.rows):
                self.rows[0] = ("FAIL", "postrun_binding_mismatch")
        require(all(verdict in {"PASS", "FAIL", "BLOCKED"} and reason in REASONS for verdict, reason in self.rows),
                "unrecognized verdict or publication diagnostic")
        rc = 1 if any(v == "FAIL" for v, _ in self.rows) else 3
        stage = root / "private" / "publication"
        stage.mkdir(mode=0o700)
        ev = Evidence(stage)
        for name, value in (("environment", self.env), ("binary-identity", self.binary), ("model-identity", self.model),
                            ("provider-config-redacted", self.config), ("snapshot", self.pin), ("result", self.result),
                            ("commit-receipt", self.receipt), ("audit", self.audit)):
            ev.json(name + ".json", value)
        ev.write("dispatch-events.jsonl", "".join(canonical_json(row) + "\n" for row in self.dispatch))
        rows = [(f"O{i}", verdict, reason, ref) for i, ((verdict, reason), ref) in enumerate(zip(self.rows, REFS, strict=True), 1)]
        ev.write("test-results.txt", "".join(f"{key} {v} {reason} {ref}\n" for key, v, reason, ref in rows))
        ev.write("SUMMARY.md", "# OpenCode L3 local-model supplement\n\nfinalized: true\n\n"
                 f"provenance: caller_mediated; input: synthetic\n\nexit: {rc}\n\nVerify: pending\n\n"
                 "| Obligation | Verdict | Code | Evidence |\n|---|---|---|---|\n" +
                 "".join(f"| {key} | {v} | {reason} | [{ref}]({ref}) |\n" for key, v, reason, ref in rows))
        ev.write("limitations.md", LIMITATIONS)
        require({p.name for p in stage.iterdir() if p.is_file() and not p.is_symlink()} == ROSTER and
                len(list(stage.iterdir())) == len(ROSTER), "publication roster differed")
        stage.rename(root / "bundle")
        return rc


def candidate():
    paths = [*[p for directory in (ROOT / "adapters", ROOT / "molt") for p in directory.rglob("*.py")],
             *(ROOT / "crates").rglob("*.rs"), *(ROOT / "crates").rglob("Cargo.toml"),
             *(ROOT / name for name in ("pyproject.toml", "uv.lock", "Cargo.toml", "Cargo.lock", "rust-toolchain.toml"))]
    require(all(p.is_file() and p.resolve() == p for p in paths), "candidate source is not a regular tree")
    contents = {str(p.relative_to(ROOT)): sha(p) for p in sorted(paths)}
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=3).strip()
    if not token(head, r"(?:[a-f0-9]{40}|[a-f0-9]{64})"):
        raise Blocked("candidate HEAD unavailable")
    return {"head": head, "working_sources_sha256": fingerprint(contents),
            "working_source_count": len(contents)}, contents


def exact_alias(value):
    return (isinstance(value, dict) and isinstance(value.get("data"), list) and len(value["data"]) == 1
            and isinstance(value["data"][0], dict) and value["data"][0].get("id") == LOCAL_MODEL)


def verify_effective(entries, expected):
    if not isinstance(entries, list) or not entries:
        raise Blocked("effective profile unavailable")
    native = {**expected, "model": {"providerID": "local", "model": LOCAL_MODEL}}
    configured = False
    for entry in entries:
        if not isinstance(entry, dict):
            raise Blocked("effective profile entry unavailable")
        if entry == {"type": "directory", "path": "/private/config/opencode"}:
            continue
        require(entry.get("type") == "document" and entry.get("path") == "/project/opencode.json" and
                entry.get("info") == native, "effective provider profile differs from pin")
        configured = True
    if not configured:
        raise Blocked("pinned native profile not returned")


def provider_read(binding, route, *, deadline=None):
    stop = min(time.monotonic() + WIRE_SECONDS, deadline if deadline is not None else float("inf"))

    def remaining():
        seconds = stop - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("llama read deadline expired")
        return seconds

    binding.verify()
    conn = http.client.HTTPConnection(LO, binding.port, timeout=remaining())
    timer = None
    try:
        conn.connect()
        sock = conn.sock
        peer = sock.getsockname()[1]
        wait_for(lambda: binding.verify(peer, pending=True), "llama connection ownership unavailable",
                 timeout=min(2, remaining()))

        def expire():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(remaining(), expire)
        timer.start()
        conn.request("GET", route, headers={"Connection": "keep-alive"})
        with conn.getresponse() as response:
            binding.verify(peer)
            if response.status != 200:
                raise Blocked("llama metadata not ready")
            raw = response.read(65537)
            remaining()
            if len(raw) > 65536:
                raise Blocked("llama metadata exceeds read bound")
            return json.loads(raw)
    finally:
        if timer is not None:
            timer.cancel()
        conn.close()


def startup_log(path, *, offset=0, allow_partial=False):
    with path.open("rb") as file:
        file.seek(offset)
        payload = file.read(8 * 1024 * 1024 + 1)
    if len(payload) > 8 * 1024 * 1024:
        raise Blocked("llama log exceeds read bound")
    if payload and not payload.endswith(b"\n"):
        if not allow_partial:
            raise Blocked("llama log unavailable or incomplete")
        payload = payload.rpartition(b"\n")[0]
    return payload.decode("utf-8", errors="replace")


def wait_llama_ready(process, binding, path, *, deadline):
    """Require logs and health from the same already-attested server before dispatch."""
    missing = ["CPU backend", "Vulkan backend", "Vulkan0 selection", "full Vulkan offload", "model loaded", "/health ok"]
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise Blocked("llama exited before model readiness")
        log = startup_log(path, allow_partial=True)
        if LOAD_ERROR.search(log):
            raise Blocked("llama reported a terminal model load error")
        loaded = MODEL_LOADED.search(log)
        startup = log[:loaded.start()] if loaded else log
        cpu, vulkan = (pattern.search(startup) for pattern in (CPU_BACKEND, VULKAN_BACKEND))
        # If auto-fit ran, only a selection in the actual load after its final
        # timing marker can supply the offload pair below.
        fit_done = list(re.finditer(r"^.*\bcommon_fit_params: fitting params to free memory took .*?$", startup, re.M))
        selected = next(reversed(list(DEVICE_SELECTED.finditer(startup, fit_done[-1].end() if fit_done else 0))), None)
        offload = next(reversed(list(FULL_OFFLOAD.finditer(startup, selected.end()))), None) if selected else None
        # Offload and the selected device's model buffer must be the same
        # load_tensors block. The fit probe has an adjacent 0.00 MiB buffer.
        checks = (cpu, vulkan, selected, offload and 0 < int(offload["count"]) == int(offload["total"])
                  and 0 < float(offload["mib"]) < 65536, loaded)
        required = ("CPU backend", "Vulkan backend", "Vulkan0 selection", "full Vulkan offload", "model loaded")
        missing = [name for name, ok in zip(required, checks, strict=True) if not ok]
        if not missing:
            missing = ["/health ok"]
            try:
                health = provider_read(binding, "/health", deadline=deadline)
            except (Blocked, OSError, ValueError, http.client.HTTPException):
                health = None
            if (isinstance(health, dict) and health.get("status") == "ok" and
                    time.monotonic() < deadline and process.poll() is None):
                binding.verify()
                return int(offload["count"]), float(offload["mib"]), [cpu[0], vulkan[0], selected[0], offload["offload"],
                                                           offload["buffer"], loaded[0]]
        time.sleep(max(0, min(0.25, deadline - time.monotonic())))
    raise Blocked("llama startup deadline expired; missing " + ", ".join(missing))


def generation_witness(log, *, isolated_sole_client, accepted, selected):
    """A finished chat SSE response and a completed positive slot task, in the sole-turn window."""
    if not (isolated_sole_client and accepted and selected == LocalTransport.selection):
        raise Blocked("no attributable generation window")
    tasks = re.findall(r"\bid\s+0\s+\| task\s+(\d+)\s+\| processing task, is_child = 0\s*$", log, re.M)
    evals = re.findall(r"\bid\s+0\s+\| task\s+(\d+)\s+\|\s+eval time =\s+[0-9.]+ ms /\s+(\d+) tokens", log)
    releases = re.findall(r"\bid\s+0\s+\| task\s+(\d+)\s+\| stop processing:", log)
    chunks = {}
    for line in log.splitlines():
        prefix = re.match(r"^.*\bsrv\s+\S+: http: streamed chunk: (?:data: )?(\{.*\})\s*$", line)
        if not prefix:
            continue
        try:
            row = json.loads(prefix[1])
        except (ValueError, RecursionError) as exc:
            raise Blocked("generation chunk unavailable") from exc
        if not isinstance(row, dict) or row.get("object") != "chat.completion.chunk":
            continue
        if row.get("model") != LOCAL_MODEL:
            if isinstance(row.get("model"), str):
                raise Failure("generation route used a different model")
            raise Blocked("generation model unavailable")
        rid = token(row.get("id"), r"chatcmpl-[A-Za-z0-9_-]{1,128}")
        if rid is None:
            raise Blocked("generation stream identity unavailable")
        choices = row.get("choices")
        finished = isinstance(choices, list) and any(isinstance(c, dict) and c.get("finish_reason") in
                                                     ("stop", "length") for c in choices)
        chunks[rid] = chunks.get(rid, False) or finished
    if (len(tasks) != 1 or len(evals) != 1 or releases != tasks or evals[0][0] != tasks[0]
            or not 0 < int(evals[0][1]) < 2**31 or len(chunks) != 1 or not all(chunks.values())):
        raise Blocked("positive chat generation completion unavailable")
    return {"route": "/v1/chat/completions", "route_source": "pinned_provider_derived",
            "observed_stream_object": "chat.completion.chunk", "alias": LOCAL_MODEL, "tokens_generated": int(evals[0][1]),
            "association": "isolated_sole_client_turn", "request_id_sha256": digest(next(iter(chunks)))}


def write_pin(ws, profile):
    stage = ws.temp / "seed"
    stage.mkdir()
    (stage / "keep.txt").write_text("synthetic F02 input\n")
    (stage / "opencode.json").write_text(canonical_json(profile) + "\n")
    approved = orch._inventory(stage)
    manifest = ws.temp / "seed-manifest.json"
    manifest.write_text(canonical_json(sorted(approved)))
    seed = ws.cli._json("commit-files", "--root", str(stage), "--manifest", str(manifest),
                        "--expect-generation", "0", "--activate")
    status = ws.cli.status()
    require(status["provenance"] == "synthetic" and status["active"] == seed["snapshot"], "seed is not synthetic")
    export = ws.temp / "pin"
    export.mkdir(mode=0o700)
    return orch.prepare(ws.cli, seed["snapshot"], status["state_id"], "main", status["generation"],
                        seed["snapshot"], export, approved)


def post_write_oracles(ws, receipt, directory):
    directory.mkdir(mode=0o700)
    cli = ws.cli
    status = cli.status()
    history = read_history(ws)
    audits = [cli.audit(row["event"]) for row in history]
    request = cli.request_status(receipt["molt_kernel_request_id"])
    snapshot = receipt["molt_snapshot_id"]
    tree = Path(cli.export(snapshot, directory)["tree"])
    require(tree == tree.resolve() and tree.is_relative_to(directory) and tree != directory,
            "public export escaped its intended oracle root")
    return {"status": status, "history": history, "audits": audits, "request": request, "files": orch._inventory(tree)}


def guarded_writes(ev, report, ws, prepared, result_sha):
    """Caller only. O3 is the sole competing write. No O4 grant on unknown O3."""
    cli = ws.cli
    before_status, before_history = cli.status(), read_history(ws)
    expected_files = {**prepared["digests"], "result.json": digest(canonical_json({"result_text_digest": result_sha}) + "\n")}
    require(set(prepared["digests"]) == {"keep.txt", "opencode.json"}, "caller inventory differs")

    def authorize(step):
        proposal = orch.propose_commit(prepared, result_sha, ws.temp / f"stage-{step}",
                                       sorted(prepared["digests"]), state_dir=ws.state)
        require(proposal["deletions"] == [] and proposal["manifest"] == sorted(expected_files) and
                proposal["digests"] == expected_files and orch._inventory(Path(proposal["stage"])) == expected_files and
                all(proposal[k] == prepared[k] for k in ("state_id", "branch", "generation", "head")) and
                proposal["state_dir"] == str(ws.state.resolve()), "caller proposal differs from pinned bytes or guards")
        grant = {key: proposal[key] for key in GRANT_KEYS}
        ev.event("caller_grant", step=step, proposal=proposal, grant=grant)
        report.receipt[step] = {"grant_ref": token(grant["authorization_ref"], r"write:[a-f0-9]{32}"),
                                "manifest_sha256": token(grant["manifest_digest"]), "deletions": [],
                                "namespace": token(grant["write_namespace_id"], r"[a-f0-9]{32}"),
                                "guards": public_pin(prepared), "inventory": files(expected_files, staged=True)}
        return proposal, grant

    report.rows[2] = ("BLOCKED", "o3_receipt_unavailable")
    proposal, grant = authorize("O3")
    receipt = orch.commit(cli, proposal, grant, state_dir=proposal["state_dir"])
    require(receipt.get("changed") is True, "O3 did not advance the original guards")
    ev.event("caller_commit", step="O3", receipt=receipt)
    baseline = post_write_oracles(ws, receipt, ws.temp / "post-o3")
    status, request, history = baseline["status"], baseline["request"], baseline["history"]
    snapshot, event = receipt["molt_snapshot_id"], receipt["audit_event"]
    require(status["generation"] == prepared["generation"] + 1 and status["active"] == before_status["active"] and
            status["last_event"] == event and status["branches"] == {**before_status["branches"], "main": snapshot} and
            status["state_id"] == prepared["state_id"] and status["pending_request"] is None and
            history[:-1] == before_history and history[-1]["event"] == event and
            baseline["audits"][-1]["evidence"]["to"] == snapshot and
            request.get("status") == "committed" and request.get("result") == status["current"] and
            baseline["files"] == expected_files, "O3 public status, audit, original request or export disagrees")
    ev.event("public_oracles", step="O3", facts=baseline)
    report.receipt["O3"].update(changed=True, original_request_sha256=digest(receipt["molt_kernel_request_id"]),
                                request_status="committed", snapshot=token(snapshot), generation=number(status["generation"]))
    report.audit["before_stale"] = {name + "_sha256": fingerprint(value) for name, value in baseline.items()}
    report.audit["O3"] = {"event": token(event, r"sha256:[a-f0-9]{64}"), "snapshot": token(snapshot),
                          "active_unchanged": True, "activated": False, "history_count": len(history),
                          "full_export": files(baseline["files"], staged=True)}
    report.rows[2] = ("PASS", "o3_verified")
    report.rows[3] = ("BLOCKED", "o4_rejection_unavailable")
    stale, approval = authorize("O4")
    require(approval["authorization_ref"] != grant["authorization_ref"] and stale["stage"] != proposal["stage"],
            "O4 did not receive a distinct grant and stage")
    try:
        orch.commit(cli, stale, approval, state_dir=stale["state_dir"])
    except orch.AdapterError as exc:
        if exc.code != "commit_conflict":
            raise
        diagnostic = exc.facts.get("diagnostic")
        require(exc.facts.get("returncode") == 3 and isinstance(diagnostic, str) and diagnostic in STALE,
                "O4 conflict did not match an atomic stale guard")
        report.receipt["O4"].update(exit=3, diagnostic=diagnostic, changed=False, success_receipt=False)
    else:
        raise Failure("O4 stale write unexpectedly returned a receipt")
    after = post_write_oracles(ws, receipt, ws.temp / "post-o4")
    ev.event("public_oracles", step="O4", facts=after)
    report.audit["after_stale"] = {name + "_sha256": fingerprint(value) for name, value in after.items()}
    require(after == baseline, "O4 changed the full post-O3 public state")
    report.rows[3] = ("PASS", "o4_verified_stale")


def package_runtime_mount(package):
    """One same-path RO package bind for build-selected dynamic backends."""
    if (not package.is_dir() or package.resolve() != package or
            not (package / "libggml-vulkan.so").is_file() or
            not any(path.is_file() for path in package.glob("libggml-cpu-*.so"))):
        raise Blocked("llama package backend directory incomplete")
    return package, str(package)


def runtime_mounts(llama):
    """Allow only the chosen runner, its boot interpreter, Vulkan ICD and resolved runtime dependencies."""
    bootstrap = Path("/usr/bin/python3").resolve(strict=True)
    pyroot = Path("/usr/lib") / ("python" + bootstrap.name.removeprefix("python"))
    if not (pyroot / "encodings").is_dir():
        raise Blocked("narrow role runtime unavailable")
    require(llama.parent == LLAMA_PACKAGE, "llama image is outside the approved runtime package")
    package_source, package_target = package_runtime_mount(LLAMA_PACKAGE)
    vulkan_plugin = LLAMA_PACKAGE / "libggml-vulkan.so"
    essentials = [bootstrap, ICD, Path("/usr/lib/libvulkan.so.1"), Path("/usr/lib/libvulkan_intel.so"),
                  *[pyroot / f for f in ("encodings", "json", "re", "lib-dynload",
                               "enum.py", "copyreg.py", "types.py", "functools.py", "keyword.py", "operator.py",
                               "reprlib.py", "collections", "weakref.py", "_weakrefset.py", "linecache.py",
                               "tokenize.py", "token.py", "traceback.py", "textwrap.py", "os.py")]]
    mounts = {package_target: package_source, **{str(p): p.resolve(strict=True) for p in essentials}}
    mounts["/usr/bin/python3"] = bootstrap
    backend_images = [vulkan_plugin, *sorted(LLAMA_PACKAGE.glob("libggml-cpu-*.so"))]
    for image in [llama, bootstrap, *essentials[2:4], *backend_images]:
        linked = subprocess.check_output(["/usr/bin/ldd", str(image)], env=STD, text=True, timeout=4)
        if "not found" in linked:
            raise Blocked("narrow runtime dependency unavailable")
        for value in re.findall(r"(?:=>\s+|^\s+)(/usr/lib(?:64)?/[^\s]+)\s+\(", linked, re.M):
            target = Path(value.replace("/usr/lib64/", "/usr/lib/"))
            if not target.is_relative_to(LLAMA_PACKAGE):
                mounts[str(target)] = target.resolve(strict=True)
        # The interpreter is sometimes printed as /lib64, which is a role symlink to /usr/lib.
        for value in re.findall(r"^\s+/lib64/(ld-[^\s]+)\s+\(", linked, re.M):
            target = Path("/usr/lib") / value
            mounts[str(target)] = target.resolve(strict=True)
    pci = Path("/sys/class/drm/renderD128/device").resolve(strict=True)
    if pci.name != "0000:00:02.0" or not pci.is_relative_to("/sys/devices"):
        raise Blocked("render node PCI metadata unavailable")
    # libdrm resolves these aliases back to the selected PCI device. Expose only
    # that read-only subtree and the render node's own udev entry, never /sys or /dev/dri.
    mounts[str(pci)] = pci
    udev = Path("/run/udev/data/c226:128")
    mounts[str(udev)] = udev
    return [(source, target) for target, source in mounts.items()]



def gpu_links():
    real = str(Path("/sys/class/drm/renderD128").resolve(strict=True))
    return [(real, alias) for alias in ("/sys/class/drm/renderD128", "/sys/dev/char/226:128")]

def file_identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def verify_mount(who, target, source_identity):
    root = proc(who["pid"]) / "root"
    mounted = root / target.lstrip("/")
    options = {line.split()[4]: line.split()[5] for line in (proc(who["pid"]) / "mountinfo").read_text().splitlines()}
    flags, observed = options.get(target, "").split(","), file_identity(mounted)
    require("ro" in flags and observed == source_identity, "live role mount differs from approved read-only file")
    return flags, observed



def model_proc_facts(base, expected):
    """Only this process, bounded reads and diagnostic rows; names never establish identity."""
    facts = {"mount_stat": None, "map_rows": [], "fd_targets": []}
    try:
        facts["mount_stat"] = file_identity(base / "root" / MODEL_MOUNT.lstrip("/"))
    except OSError:
        pass
    with_maps, conflicting_maps = False, False
    try:
        with (base / "maps").open("rb") as maps:
            raw = maps.read(1024 * 1024 + 1)
        facts["maps_truncated"] = len(raw) > 1024 * 1024
        for row in raw[:1024 * 1024].rpartition(b"\n")[0].decode(errors="replace").splitlines():
            fields = row.split(maxsplit=5)
            if len(fields) < 5:
                continue
            try:
                major, minor = (int(part, 16) for part in fields[3].split(":"))
                reference = (os.makedev(major, minor), int(fields[4]))
            except (ValueError, OverflowError):
                continue
            if not reference[1]:
                continue
            name = fields[5] if len(fields) == 6 else ""
            is_gguf = ".gguf" in name.lower()
            with_maps |= reference == expected[:2]
            conflicting_maps |= is_gguf and reference != expected[:2]
            if (is_gguf or reference[1] == expected[1]) and len(facts["map_rows"]) < 24:
                facts["map_rows"].append(row[:320])
    except OSError:
        facts["maps_unavailable"] = True
    with_fd, conflicting_fds = False, False
    try:
        with os.scandir(base / "fd") as fds:
            for index, fd in enumerate(fds):
                if index >= 256:
                    facts["fds_truncated"] = True
                    break
                try:
                    target = Path(os.readlink(fd.path)).name[:160]
                    st = os.stat(fd.path)
                except OSError:
                    continue
                reference = st.st_dev, st.st_ino, st.st_size
                regular = stat.S_ISREG(st.st_mode)
                with_fd |= regular and reference == expected[:3]
                conflicting_fds |= regular and ".gguf" in target.lower() and reference != expected[:3]
                if len(facts["fd_targets"]) < 32:
                    facts["fd_targets"].append({"name": target, "dev": st.st_dev, "ino": st.st_ino, "size": st.st_size})
    except OSError:
        facts["fds_unavailable"] = True
    # maps provides device/inode, not file size. Cross-check that inode's size at
    # the required same-object live mount below, never from a VMA's length.
    mechanism = "maps" if with_maps else "fd" if with_fd else "root"
    return facts, mechanism, conflicting_maps or conflicting_fds


def verify_live_model(ev, who, model, model_stat):
    base = proc(who["pid"])
    facts, mechanism, conflict = model_proc_facts(base, model_stat)
    try:
        require(model_stat[2] == GGUF_SIZE and file_identity(model) == model_stat, "live model source identity changed")
        require(not conflict, "live llama has a contradictory GGUF mapping or descriptor")
        if facts["mount_stat"] is None:
            raise Blocked("live llama model root stat unavailable")
        mount_flags, mount_stat = verify_mount(who, MODEL_MOUNT, model_stat)
        # Bind root-only evidence to the actual owned executable's single model
        # selection; the ready/offload and exact listener alias gates are separate.
        with (base / "cmdline").open("rb") as command_line:
            args = command_line.read(8193).split(b"\0")
        model_flag = b"--model"
        require(args.count(model_flag) == 1 and
                args[args.index(model_flag) + 1:args.index(model_flag) + 2] == [os.fsencode(MODEL_MOUNT)],
                "live llama command does not select the bound GGUF")
    except (Blocked, Failure, OSError):
        ev.event("llama_model_identity_unavailable", pid=who["pid"], expected=list(model_stat[:3]), **facts)
        raise
    ev.event("llama_model_identity_bound", pid=who["pid"], mechanism=mechanism, size=model_stat[2],
             mount_flags=mount_flags, mount_stat=mount_stat)
    return mechanism


def kernel_image(ws, ev, expected):
    pid = next(row["identity"]["pid"] for row in ev.processes if row["role"] == "trusted-kernel-launcher")
    live = identity(pid)
    require(live["sha256"] == expected and ws.cli.status()["provenance"] == "synthetic",
            "live candidate kernel identity differs")
    return live["sha256"]


def run_trial(args, private, ev, report, assets):
    opencode, llama, model, model_stat = assets
    report.env["network"] = "isolated_loopback" if network_facts() else None
    require(not listeners(), "unexpected socket listeners in fresh case namespace")
    port, provider = reserve_port(), reserve_port()
    while provider == port:
        provider = reserve_port()
    profile = provider_config(provider, local=True)
    work = private / "case"
    work.mkdir()
    empty = work / "llama-project"
    empty.mkdir()
    llama_scratch, opencode_scratch = work / "llama-private", work / "opencode-private"
    for scratch in (llama_scratch, opencode_scratch):
        init_role(scratch)
    hidden = [args.host_home, work / "workspace", private]
    runtime = runtime_mounts(llama)
    llama_env = {"VK_DRIVER_FILES": str(ICD), "LD_LIBRARY_PATH": str(LLAMA_PACKAGE),
                 "LLAMA_ARG_LOG_VERBOSITY": "5"}
    with role(ev, "gpu-preflight", empty, llama_scratch, [llama, "--list-devices"], hidden=hidden,
              extra_env=llama_env, render_node=RENDER, runtime_mounts=runtime, symlinks=gpu_links()) as (probe, ref):
        if probe.wait(timeout=12) != 0:
            raise Blocked("nested Vulkan enumeration failed")
        preflight_log = startup_log(ev.path / ref)
        if not CPU_BACKEND.search(preflight_log) or not VULKAN_BACKEND.search(preflight_log):
            raise Blocked("nested preflight did not load CPU and Vulkan package backends")
        device = re.search(r"^  Vulkan0: Intel\(R\) Graphics .*\(\d+ MiB, (\d+) MiB free\)$", preflight_log, re.M)
        free = int(device[1]) if device else None
        report.env["nested_free_mib"] = free
        if not capacity_sufficient(free):
            report.rows[0] = ("BLOCKED", "capacity_unavailable")
            raise Blocked("nested Vulkan headroom below fixed startup minimum")
    argv = [str(llama), "--model", MODEL_MOUNT, "--alias", LOCAL_MODEL, "--host", LO, "--port", str(provider),
            "--device", "Vulkan0", "--n-gpu-layers", "999", "--ctx-size", "8192", "--parallel", "1",
            "--no-ui", "--jinja", "--reasoning", "off", "--flash-attn", "on", "--log-verbose", "--log-prefix"]
    with ExitStack() as stack:
        ws = stack.enter_context(workspace(ev, "opencode", work, args))
        report.binary["kernel_live"] = kernel_image(ws, ev, report.binary["observed"]["kernel"])
        prepared = write_pin(ws, profile)
        tree = Path(prepared["export_path"])
        started = time.monotonic()
        deadline = started + LLAMA_STARTUP_SECONDS
        server, source = stack.enter_context(role(ev, "llama", empty, llama_scratch, argv, hidden=hidden,
                                               extra_env=llama_env, mounts=[(model, MODEL_MOUNT)], render_node=RENDER,
                                               runtime_mounts=runtime, symlinks=gpu_links()))
        llama_id = attest_role(ev, "llama", server, source, provider, APPROVED["llama"],
                               expected_ports=[provider], timeout=max(0, deadline - time.monotonic()))
        owned = Binding(ev, llama_id, provider)
        path = ev.path / source
        verify_mount(llama_id, str(LLAMA_PACKAGE), file_identity(LLAMA_PACKAGE))
        listener_ms = int((time.monotonic() - started) * 1000)
        ev.event("llama_listener_attested", startup_budget_seconds=LLAMA_STARTUP_SECONDS, elapsed_ms=listener_ms)
        offloaded, model_mib, markers = wait_llama_ready(server, owned, path, deadline=deadline)
        ready_ms = int((time.monotonic() - started) * 1000)
        ev.event("llama_ready", elapsed_ms=ready_ms, markers=markers, health="ok", source=source)
        model_mechanism = verify_live_model(ev, llama_id, model, model_stat)
        aliases = provider_read(owned, "/v1/models")
        if not exact_alias(aliases):
            if isinstance(aliases, dict) and aliases.get("data"):
                raise Failure("live llama alias differs from the fixed profile")
            raise Blocked("live llama model alias unavailable")
        report.binary["llama_live"] = llama_id["sha256"]
        report.model.update(pid=number(llama_id["pid"]), start_ticks=number(int(llama_id["start_ticks"])),
                            alias_verified=True, gguf_sha256=APPROVED["gguf"], mount_read_only=True, live_model_identity_verified=True,
                            attestation_mechanism=model_mechanism, size_bytes=model_stat[2],
                            device="Vulkan0", offloaded_layers=offloaded, model_buffer_mib=model_mib, context=8192, slots=1,
                            startup={"budget_seconds": LLAMA_STARTUP_SECONDS, "listener_ms": listener_ms,
                                     "ready_ms": ready_ms, "cpu_backend_loaded": True, "vulkan_backend_loaded": True,
                                     "model_loaded": True, "health": "ok"},
                            endpoint={"host": LO, "port": provider},
                            argv=["llama-server", *argv[1:]], witness_ref="dispatch-events.jsonl")
        native_password = secrets.token_urlsafe(24)
        server, native_source = stack.enter_context(role(ev, "opencode", tree, opencode_scratch, command(opencode, port),
                                               hidden=hidden, extra_env={**ROLE_ENV, "OPENCODE_CONFIG": "/project/opencode.json",
                                                          "OPENCODE_SERVER_PASSWORD": native_password}))
        native = attest_role(ev, "opencode", server, native_source, port, APPROVED["opencode"], expected_ports=[provider, port])
        require(all(native["namespaces"][k] != llama_id["namespaces"][k] for k in ("mnt", "pid")), "role boundary collision")
        native_root = proc(native["pid"]) / "root"
        require(not any((native_root / p).exists() for p in ("model", "dev/dri", "sys/fs/cgroup")),
                "native role has unapproved hardware, model or control mount")
        verify_mount(native, "/project", file_identity(tree))
        report.env["role_mount_pid_separation"] = True
        report.binary["opencode_live"] = native["sha256"]
        report.pin = public_pin(prepared)
        window = None

        def arm():
            nonlocal window
            owned.verify()
            verify_live_model(ev, llama_id, model, model_stat)
            require({provider, port} == {int(row[1][-4:], 16) for row in listeners()}, "case listeners changed")
            # The only other role with access to this isolated loopback is the trusted runner,
            # which never issues a generation request. Both installed images have fresh private state.
            if any(local == local_address(provider) and state == "01" for _, local, _, state, _ in endpoints()):
                raise Blocked("provider was not idle before the sole turn")
            window = path.stat().st_size
            ev.event("generation_window_armed", source=source, byte_offset=window)

        live = LocalTransport(ev, Binding(ev, native, port), project=tree, before_prompt=arm, native_password=native_password)
        config = live.wire("GET", "/config", client="preflight")
        verify_effective(config, profile)
        report.config = {"pinned_sha256": prepared["digests"]["opencode.json"], "profile": profile,
                         "effective_matches": True, "credential_free": True, "tools": False}
        require(orch._inventory(tree) == prepared["digests"], "canonical pin changed before dispatch")

        def observe_llama():
            owned.verify()
            verify_live_model(ev, llama_id, model, model_stat)
            return startup_log(path, offset=window)

        execute_turn(ev, report, ws, work, prepared, live, observe_llama)


def execute_turn(ev, report, ws, work, prepared, live, observe_llama):
    """Bind the sole adapter dispatch to the two evidence gates before any write authorization."""
    record_path = work / "adapter-record.json"
    report.rows[0] = ("BLOCKED", "native_turn_unavailable")
    report.rows[1] = ("BLOCKED", "native_result_unavailable")
    data = None
    try:
        data = orch.execute(prepared, record_path, work / "dispatch.claim", live, "f02-owner", caller_mediated=True)
    except orch.AdapterError as exc:
        ev.event("adapter_error", code=exc.code, detail=exc.detail, facts=exc.facts)
        if exc.code == "workspace_changed":
            raise Failure("adapter pin changed after binding") from exc
    finally:
        report.result, report.dispatch = public_attempt(record_path, live)
    if live.contradiction:
        report.rows[1] = ("FAIL", "native_positive_mismatch")
    if data is not None and not live.contradiction:
        require(report.result.get("outcome") == "complete" and report.result.get("result_sha256") ==
                data["result"]["result_digest"], "execute and durable independent result differ")
        report.rows[1] = ("PASS", "independent_result_agrees")
    accepted = bool(report.dispatch and report.dispatch[0]["state"] == "accepted")
    if accepted:
        require(live.dispatches == 1, "one-send invariant changed")
        selected = live.terminal_row.get("model", {}) if live.terminal_row else {}
        try:
            witness = generation_witness(observe_llama(), isolated_sole_client=True,
                                         accepted=accepted, selected={k: selected.get(k) for k in live.selection}
                                         if isinstance(selected, dict) else None)
        except Blocked:
            report.rows[0] = ("BLOCKED", "scoped_generation_unavailable")
        else:
            report.dispatch.append(dict(event="positive_generation", sequence=2, **witness))
            report.rows[0] = ("PASS", "positive_generation")
    if all(verdict == "PASS" for verdict, _ in report.rows[:2]):
        guarded_writes(ev, report, ws, prepared, report.result["result_sha256"])


def candidate_images(args):
    images = {name: selected_binary(value) for name, value in (("opencode", args.binary), ("llama", args.llama_bin),
                                                               ("molt_launcher", args.molt_bin), ("kernel", args.kernel_bin))}
    images["python"] = Path(sys.executable).resolve(strict=True)
    launcher = images["molt_launcher"]
    interpreter = launcher.read_bytes().split(b"\n", 1)[0].removeprefix(b"#!")
    if Path(os.fsdecode(interpreter)).resolve() != images["python"] or Path(sys.prefix) != launcher.parent.parent:
        raise Blocked("candidate CLI interpreter not bound")
    imported = subprocess.check_output([sys.executable, "-c", "from molt import cli; print(cli.__file__)"],
                                       env={**STD, "HOME": str(args.evidence / "private")}, cwd="/", timeout=4, text=True)
    if Path(imported.strip()).resolve() != ROOT / "molt/cli.py":
        raise Blocked("candidate CLI source is not this checkout")
    return images



def pid_descends_from(pid, ancestor):
    # Read PPids: a multithreaded launcher may spawn from a nonleader thread.
    for _ in range(64):
        if pid == ancestor:
            return True
        if pid <= 1:
            return False
        pid = int((proc(pid) / "stat").read_text().rsplit(")", 1)[1].split()[1])
    return False

def capacity_sufficient(free):
    return number(free) is not None and free >= MIN_FREE_MIB


def incumbent_disposition(evidence, receipt):
    """Require a recorded Macro decision distinct from the caller's host observations."""
    disposition = evidence.get("incumbent_disposition")
    if (disposition not in ("confirmed_absent_no_stop", "authorized_release_verified") or
            evidence.get("host_llama_absent") is not True or evidence.get("host_8080_listener_absent") is not True):
        return None
    if disposition == "confirmed_absent_no_stop":
        if evidence.get("incumbent_signalled") is not False or evidence.get("dated_pid_absent") is not True:
            return None
    elif any(evidence.get(key) is not True for key in ("incumbent_signalled", "release_identity_verified",
                                                       "authorized_incumbent_exited")):
        return None
    for artifact in ("decision", "observations"):
        name = f"incumbent_{artifact}_sha256"
        expected = token(evidence.get(name))
        path = receipt.with_name(receipt.name.removesuffix(".preflight.json") + f".incumbent-{artifact}.txt")
        if not expected or path.is_symlink() or not path.is_file():
            return None
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077 or not 0 < info.st_size <= 65536:
            return None
        with path.open("rb") as file:
            raw = file.read(65537)
        if not 0 < len(raw) <= 65536 or hashlib.sha256(raw).hexdigest() != expected:
            return None
        if artifact == "decision" and json.loads(raw) != {"issuer": "macro", "run_root": evidence["run_root"],
                                                       "disposition": disposition}:
            return None
    return disposition


def containment(root):
    """Require the actual service cgroup, a live independent owner and a fresh release/control receipt."""
    unit = os.environ.get("MOLT_F02_UNIT", "")
    owner = os.environ.get("MOLT_F02_OWNER", "")
    if not re.fullmatch(r"molt-f02-[a-f0-9]{16}\.service", unit) or not re.fullmatch(r"[1-9][0-9]{0,9}", owner):
        raise Blocked("outer containment not authorized")
    base = root.parent / (unit + ".preflight.json")
    if base.is_symlink() or not base.is_file() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
        raise Blocked("outer preflight receipt unavailable")
    start = (proc(owner) / "stat").read_text().rsplit(")", 1)[1].split()[19]
    parent_group = (proc(owner) / "cgroup").read_text().strip()
    group = Path("/proc/self/cgroup").read_text().strip().removeprefix("0::")
    if not group.startswith("/user.slice/") or not group.endswith("/" + unit) or parent_group == "0::" + group:
        raise Blocked("trial not contained independently of the outer owner")
    keys = "ControlGroup,KillMode,SendSIGKILL,Delegate,RuntimeMaxUSec,TimeoutStopUSec,ActiveState,MainPID,InvocationID"
    probe = subprocess.check_output(["/usr/bin/systemctl", "--user", "show", "--property=" + keys, unit],
                                    timeout=4, text=True)
    properties = dict(row.split("=", 1) for row in probe.splitlines())
    expected = {"ControlGroup": group, "KillMode": "control-group", "SendSIGKILL": "yes", "Delegate": "no",
                "RuntimeMaxUSec": "7min", "TimeoutStopUSec": "5s", "ActiveState": "active"}
    if any(properties.get(k) != v for k, v in expected.items()):
        raise Blocked("outer service lifetime/kill policy unavailable")
    invocation = token(properties.get("InvocationID"), r"[a-f0-9]{32}")
    evidence = json.loads(base.read_bytes())
    if (not invocation or evidence.get("run_root") != str(root) or evidence.get("owner_pid") != int(owner)
            or evidence.get("owner_start_ticks") != start or evidence.get("runtime_timeout_control") is not True
            or evidence.get("owner_loss_control") is not True or evidence.get("temporary_kernel_control") is not True
            or not 0 <= time.time() - base.stat().st_mtime <= 300):
        raise Blocked("fresh outer controls or incumbent release unavailable")
    if int(properties["MainPID"]) <= 0 or not pid_descends_from(os.getpid(), int(properties["MainPID"])):
        raise Blocked("trial is not the intended contained process")
    return invocation, incumbent_disposition(evidence, base), number(evidence.get("outer_free_mib"))


def bind_assets(args, ev, report, images):
    digests = {name: sha(path) for name, path in images.items()}
    report.binary["observed"] = digests
    for name in ("opencode", "llama"):
        if digests[name] != APPROVED[name]:
            raise Blocked("approved binary unavailable")
    model = Path(args.model)
    if model.name != LOCAL_MODEL or model.resolve(strict=True) != model or not model.is_file():
        raise Blocked("approved model unavailable")
    info = file_identity(model)
    if info[2] != GGUF_SIZE or sha(model) != APPROVED["gguf"]:
        raise Blocked("approved model digest unavailable")
    require(file_identity(model) == info, "approved asset changed during identity verification")
    require(stat.S_ISCHR(RENDER.stat().st_mode), "selected GPU render node is not a character device")
    ev.event("assets_bound", executables={k: str(v) for k, v in images.items()}, model=str(model), inode=info)
    args.molt_bin, args.kernel_bin = str(images["molt_launcher"]), str(images["kernel"])
    return images["opencode"], images["llama"], model, info


def observe(ev, report, action):
    try:
        action()
    except (Blocked, orch.AdapterError, OSError, ValueError, KeyError, TypeError, StopIteration,
            subprocess.SubprocessError, http.client.HTTPException) as exc:
        # The private log deliberately retains the unredacted exception and inputs.
        ev.event("prerequisite_unavailable", detail=str(exc))
        if report.rows[0] == ("BLOCKED", "not_attempted"):
            report.rows[0] = ("BLOCKED", "setup_unavailable")
    except Failure as exc:
        ev.event("invariant_breach", detail=str(exc))
        # Preserve earlier PASS and positive mismatches; attach this breach to the first live row.
        i = next((i for i in range(4) if report.rows[i][0] == "BLOCKED" and
                  (i == 0 or report.rows[i][1] != "not_attempted")), None)
        if i is None:
            i = 0
        report.rows[i] = ("FAIL", "observed_invariant_breach")



def verify_postrun_binding(ev, report, before, images):
    """Evaluate all required identity checks; any observed mismatch outranks loss."""
    unavailable, mismatch = False, False

    def check(name, read, expected):
        nonlocal unavailable, mismatch
        try:
            equal = read() == expected
        except (Blocked, OSError, ValueError, subprocess.SubprocessError) as exc:
            unavailable = True
            ev.event("postrun_binding_unavailable", subject=name, detail=str(exc))
        except Failure as exc:
            mismatch = True
            ev.event("postrun_binding_mismatch", subject=name, detail=str(exc))
        else:
            if not equal:
                mismatch = True
                ev.event("postrun_binding_mismatch", subject=name)

    def source_after():
        after, manifest = candidate()
        report.binary["source_after"] = after
        ev.json("source-after.json", manifest)
        return after

    check("source", source_after, before)
    for name, path in images.items():
        check(name, lambda path=path: sha(path), report.binary["observed"][name])
    report.binary["postrun_binding"] = "mismatch" if mismatch else "unavailable" if unavailable else "verified"
    if mismatch or unavailable:
        ev.event("provisional_operational_rows", rows=report.rows)

def worker(args, private):
    (private / "worker-entered").touch(exist_ok=False)
    ev = Evidence(private)
    ev.case = "local-model"
    report = Report()
    report.env.update(containment="armed_outer_service", invocation_id=token(args.invocation, r"[a-f0-9]{32}"),
                      incumbent_disposition=args.disposition, outer_free_mib=number(args.free_mib))

    def action():
        before, manifest = candidate()
        report.binary["source_before"] = before
        ev.json("source-before.json", manifest)
        images = candidate_images(args)
        assets = bind_assets(args, ev, report, images)
        try:
            observe(ev, report, lambda: run_trial(args, private, ev, report, assets))
        finally:
            verify_postrun_binding(ev, report, before, images)
            require(not listeners(), "case-owned TCP listener remained after role cleanup")

    observe(ev, report, action)
    return report.finalize(private.parent)


def create_private(root):
    main_repo = Path(subprocess.check_output(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                            cwd=ROOT, text=True, timeout=3).strip()).parent
    if not root.is_absolute() or root != root.resolve() or any(root.is_relative_to(p) for p in (ROOT, main_repo)):
        raise ValueError("external canonical run root required")
    parent = root.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise ValueError("a private caller-owned parent is required")
    root.mkdir(mode=0o700)
    private = root / "private"
    private.mkdir(mode=0o700)
    (private / "raw").mkdir(mode=0o700)
    return private


def main(args):
    try:
        private = create_private(args.evidence)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        print("invalid local-model run root", file=sys.stderr)
        return 2
    os.umask(0o077)
    ev = Evidence(private)
    ev.json("invocation.json", {"argv": sys.argv, "cwd": str(ROOT)})
    report = Report()

    def finalize_setup():
        before, sources = candidate()
        report.binary["source_before"] = before
        ev.json("outer-sources.json", sources)
        after, sources = candidate()
        report.binary["source_after"] = after
        ev.json("outer-sources-after.json", sources)
        require(before == after, "candidate source changed during setup finalization")

    try:
        args.invocation, args.disposition, args.free_mib = containment(args.evidence)
        report.env.update(containment="armed_outer_service", invocation_id=args.invocation,
                          incumbent_disposition=args.disposition, outer_free_mib=args.free_mib)
        if args.disposition is None or not capacity_sufficient(args.free_mib):
            reason = "incumbent_release_unavailable" if args.disposition is None else "capacity_unavailable"
            ev.event(reason)
            report.rows[0] = ("BLOCKED", reason)
            observe(ev, report, finalize_setup)
            return report.finalize(args.evidence)
    except (Blocked, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        ev.event("containment_unavailable", detail=str(exc))
        report.rows[0] = ("BLOCKED", "outer_containment_or_release_unavailable")
        observe(ev, report, finalize_setup)
        return report.finalize(args.evidence)
    env = {**STD, "MOLT_KERNEL_BIN": args.kernel_bin}
    for key in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        p = private / key.lower()
        p.mkdir(mode=0o700)
        env[key] = str(p)
    script = ("import json,sys,subprocess,pathlib,argparse;"
              "from adapters.opencode.l3.local_model import worker;"
              "subprocess.run(['/usr/bin/ip','link','set','lo','up'],check=True);"
              "a=argparse.Namespace(**json.loads(sys.argv[1]));a.evidence=pathlib.Path(a.evidence);"
              "sys.exit(worker(a,a.evidence/'private'))")
    argv = ["/usr/bin/unshare", "--user", "--map-root-user", "--net", "--fork", "--kill-child",
            sys.executable, "-c", script, json.dumps(vars(args), default=str)]
    ev.json("launch.json", {"argv": argv, "env": env})
    with (private / "launch.log").open("xb") as log:
        try:
            result = subprocess.run(argv, env=env, cwd=ROOT, stdout=log, stderr=log, timeout=380)
        except OSError as exc:
            ev.event("namespace_not_started", detail=str(exc))
            report.rows[0] = ("BLOCKED", "namespace_unavailable")
            return report.finalize(args.evidence)
        except subprocess.TimeoutExpired as exc:
            ev.event("incomplete", detail=str(exc))
            return 4  # The service manager still owns the whole group; this is not cancellation.
    if result.returncode in (1, 3) and (args.evidence / "bundle" / "SUMMARY.md").is_file():
        return result.returncode
    # If unshare/ip never entered the worker, the empty event stream proves no case launch.
    if result.returncode == 1 and not (private / "worker-entered").exists():
        report.rows[0] = ("BLOCKED", "namespace_unavailable")
        return report.finalize(args.evidence)
    ev.event("incomplete", worker_exit=result.returncode)
    return 4
