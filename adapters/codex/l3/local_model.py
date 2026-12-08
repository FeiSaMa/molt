"""F03 trusted worker. The outer operator owns launch, observations and closure."""

import os
import re
import stat
import sys
from contextlib import suppress
from hashlib import sha256
from pathlib import Path

from adapters.l3_support.evidence import Blocked, Failure, digest
from adapters.l3_support.sandbox import Binding, identity, network_facts

from ..errors import AdapterError
from ..molt_cli import MoltCLI
from ..orchestrator import execute, prepare
from ..record import atomic_write, load, outcome_of
from .responses_shim import LIMIT, Shim, pack, parse
from .transport import LocalTransport, gate

CODEX = "e18b4d036fcb5e49b978d31846234eb4090ebc71dfb22db6b4bfe914a23af670"
LLAMA = "3d86ec8664937c55c48007e47acc48b6deb6ee5654eb3029215f193aee330df5"
MODEL = "Qwen3.5-35B-A3B-UD-IQ4_XS.gguf"
PROMPT = ('Use the functions exec_command tool once: cmd="/usr/bin/cat -- /project/keep.txt", '
          'workdir="/project", login=false; omit other options. Return only {"seed":"<file bytes>"} '
          'with the exact file content as the JSON string. Do not use any other tools.')
REFS = {"macro_authorization", "profile_review", "limits", "timeout_control", "launcher_loss_control",
        "worker_loss_control", "custody", "capacity", "model_readiness", "observation_plan", "oracle_baseline"}

def private(path):
    info = path.lstat()
    gate(info.st_uid == os.getuid() and stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077 and 0 < info.st_size <= LIMIT, "private_input")
    return path.read_bytes()
def challenge(prepared):
    path = Path(prepared["export_path"]) / "keep.txt"
    gate(path.is_file() and not path.is_symlink() and path.stat().st_size == 48, "seed_custody")
    seed = path.read_text(encoding="ascii")
    gate(re.fullmatch("[a-f0-9]{48}", seed) and prepared["digests"] == {"keep.txt": digest(seed)}, "seed_custody")
    return digest(pack({"seed": seed}))

class PrivateEvidence:
    def __init__(self, path): self.path, self.pending = path, None
    def defer(self): self.pending = []
    def flush(self):
        pending, self.pending = self.pending or (), None
        gate(len(pending) <= 32, "evidence_limit")
        for name, details in pending:
            self.append(name, **details)
    def event(self, name, **details):
        if self.pending is None:
            return self.append(name, **details)
        if len(self.pending) <= 32:
            self.pending.append((name, details))  # Retain one overflow marker.
    def append(self, name, **details):
        payload = pack({"event": name, **details}).encode() + b"\n"
        fd = os.open(self.path / "events.jsonl", os.O_CREAT | os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "ab") as file:
            gate(os.fstat(file.fileno()).st_size + len(payload) <= 16 * LIMIT, "evidence_limit")
            file.write(payload)
def prepare_pin(manifest, root):
    cli = MoltCLI(manifest["molt"], root / "workspace", timeout=10)
    gate(cli.status().get("provenance") == "synthetic", "synthetic_workspace")
    challenge(prepared := prepare(cli, **manifest["pin"], export_dir=root / "export"))
    atomic_write(root / "pin.json", pack(prepared).encode())
def admit(manifest, root, ev):
    gate(set(refs := manifest["references"]) == REFS, "operator_references")
    for name in sorted(REFS):
        gate(sha256(private(root / f"{name}.json")).hexdigest() == refs[name], name)
    gate(sha256(raw := private(root / "profile.json")).hexdigest() == manifest["profile_digest"], "profile_review")
    gate(Shim(parse(raw)).base["model"] == MODEL, "profile_model")
    gate(Path("/proc/self/cgroup").read_text().strip() == manifest["cgroup"], "case_unit")
    network_facts()
    gate(set(roles := manifest["roles"]) == {"codex", "shim", "llama"}, "role_binding")
    own = identity(os.getpid())["namespaces"]
    for role in roles.values():
        ident, port = role["identity"], role["port"]
        gate(ident == identity(pid := ident["pid"]) and Path(f"/proc/{pid}/cgroup").read_text().strip() == manifest["cgroup"]
             and type(port) is int and 1024 <= port <= 65535 and ident["namespaces"]["net"] == own["net"], "role_binding")
        Binding(ev, ident, port).verify()
    gate(all(len({own[ns], *(r["identity"]["namespaces"][ns] for r in roles.values())}) == 4 for ns in ("pid", "mnt")), "role_isolation")
    gate(roles["codex"]["identity"]["sha256"] == CODEX and roles["llama"]["identity"]["sha256"] == LLAMA, "images")
    return Binding(ev, roles["codex"]["identity"], roles["codex"]["port"])
def run(manifest, root):
    # No formal dispatch until independent admissions and a fresh single-use arm exist.
    gate(False, "wire_admission_hold")
    binding = admit(manifest, root, ev := PrivateEvidence(root))
    prepared, pin = parse(private(root / "pin.json")), manifest["pin"]
    gate(all(prepared[k] == pin[k] for k in ("snapshot", "state_id", "head", "branch", "generation")) and prepared["digests"] == pin["expected_files"], "pin")
    gate((tree := Path(prepared["export_path"])).resolve().is_relative_to(root / "export"), "pin")
    proc = Path("/proc") / str(binding.ident["pid"])
    mounts = (line.split() for line in (proc / "mountinfo").read_text().splitlines())
    gate([(m[4], m[5].split(",")[0]) for m in mounts if m[4] == "/project" or m[4].startswith("/project/")] == [("/project", "ro")]
         and (proc / "root/project").samefile(tree), "readonly_mount")
    gate((answer_digest := challenge(prepared)) == manifest["answer_digest"], "seed_custody")
    return execute(prepared, root / "record.json", root / "attempt.claim", LocalTransport(ev, binding, project=tree, model=MODEL, prompt=PROMPT, answer_digest=answer_digest), manifest["owner"])

def main():
    if len(sys.argv) != 4 or sys.argv[1:3] not in (["--f03", "prepare"], ["--f03", "execute"]):
        return 3
    os.umask(0o077)
    root = (path := Path(sys.argv[3]).absolute()).parent.resolve()
    try:
        gate((info := root.stat()).st_uid == os.getuid() and not info.st_mode & 0o077, "private_workspace")
        manifest = parse(private(path))
        gate(manifest["case"] == "F03" and manifest["provenance"] == "synthetic", "opt_in")
        if sys.argv[2] == "execute":
            print(outcome_of(run(manifest, root)))  # Native status, not the spike verdict.
        else:
            prepare_pin(manifest, root)
        return 0
    except (Blocked, Failure, AdapterError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(str(exc) if type(exc) is Blocked and re.fullmatch("[a-z_]+", str(exc)) else "worker_boundary")
        with suppress(OSError, AdapterError):
            print(outcome_of(load(root / "record.json")))
        return 1 if type(exc) is Failure else 3
if __name__ == "__main__":
    raise SystemExit(main())
