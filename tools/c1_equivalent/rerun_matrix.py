"""Offline orchestration of existing synthetic diagnostics, with pinned assets."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CASES = {
    "R": "r", "E2": "e2", "W": "w", "E3": "e3",
    "E1": "e1_input", "LK": "lk", "U1": "u1", "U2": "u2",
}
MARKERS = {"diagnostic": True, "formal": False, "synthetic": True, "c1_status": "unmet"}
PROFILES = {
    "opencode": {
        "R": (120, 512, 190), "E2": (120, 512, 175),
        "W": (120, 512, 190), "E3": (120, 512, 190),
        "E1": (120, 512, 175), "LK": (120, 512, 190),
        "U1": (120, 512, 190), "U2": (120, 512, 190),
    },
    "codex": {
        "R": (150, 512, 190), "E2": (150, 512, 205),
        "W": (240, 1024, 300), "E3": (240, 1024, 300),
        "E1": (240, 1024, 300), "LK": (240, 1024, 300),
        "U1": (240, 1024, 300), "U2": (240, 1024, 300),
    },
}
# Historical pins from C1-IA-DIAGNOSTIC-MATRIX.md. Always rehash before use.
DEFAULT_ASSETS = {
    "kernel": ("/home/feisama/dev/molt-wt/c1-run-main/target/debug/molt-kernel",
               "c52746ec96f00bc760b9a611f72f87bb47155cfb4a2b558d527f2ce3d19adfe5"),
    "cli": ("/home/feisama/dev/molt/.venv/bin/molt",
            "d107a6a4fa5b4191f020a69df3d3eabcf74732d645a5d155e7706f41293fbbbc"),
    "stock-server": ("/usr/lib/llama.cpp-vulkan/llama-server",
                     "b2a258d5aa30eb78174382fce65f3b7eb7248b3f5e5a68458a96b948818978e8"),
    "patched-server": ("/home/feisama/dev/llama.cpp-mcp-ns-35213/build-static/bin/llama-server",
                       "8fa023fcf9aa94f64feb7df6954839fec48f7775434da6b2308c01967bc96697"),
    "model": ("/home/feisama/.local/share/models/qwen3.5-9B-Q4_K_M.gguf",
              "02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d"),
    "opencode": ("/usr/bin/opencode",
                 "cff1806e924875ca92d97f15c9c50d3a61c85a8d7d5a6a5f1d5ab3e82ccab9f1"),
    "codex": ("/opt/openai-codex/bin/codex",
              "edfc602904a8b44824d8741ee1c38574ba880734157e17181de72aa56deac316"),
}


def now():
    return datetime.now(UTC).isoformat()


def case_selection(value):
    if value == "all":
        return list(CASES)
    selected = value.split(",")
    if not selected or any(case not in CASES for case in selected):
        raise argparse.ArgumentTypeError("cases must be all or R,E2,W,E3,E1,LK,U1,U2")
    return list(dict.fromkeys(selected))


def parser():
    result = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    result.add_argument("--harness", choices=("opencode", "codex", "both"), default="both")
    result.add_argument("--cases", type=case_selection, default=list(CASES))
    result.add_argument("--evidence-root", type=Path, required=True)
    result.add_argument("--dry-run", action="store_true")
    result.add_argument("--fail-fast", action="store_true")
    for role, (path, digest) in DEFAULT_ASSETS.items():
        result.add_argument(f"--{role}", default=path)
        result.add_argument(f"--{role}-sha256", default=digest)
    return result


def harnesses(args):
    return ["opencode", "codex"] if args.harness == "both" else [args.harness]


def verify_assets(args):
    roles = ["kernel", "cli", "model"]
    for harness in harnesses(args):
        roles.extend([harness, "patched-server" if harness == "codex" else "stock-server"])
    assets = {}
    errors = []
    for role in roles:
        path = Path(getattr(args, role.replace("-", "_")))
        expected = getattr(args, role.replace("-", "_") + "_sha256")
        asset = assets[role] = {"path": str(path), "sha256": expected, "actual_sha256": None}
        try:
            if not path.is_absolute() or not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise ValueError("absolute path and lowercase SHA-256 required")
            if not path.is_file():
                raise ValueError("asset must be an existing regular file")
            with path.open("rb") as stream:
                asset["actual_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
            if asset["actual_sha256"] != expected:
                raise ValueError("SHA-256 mismatch")
            if role != "model" and not os.access(path, os.X_OK):
                raise ValueError("executable permission required")
        except (OSError, ValueError) as exc:
            errors.append(f"{role}: {exc}")
    return assets, errors


def create_run(root):
    # Walk with O_NOFOLLOW directory FDs, including creation, to reject symlink ancestors.
    if not root.is_absolute() or root == Path("/") or ".." in root.parts:
        raise ValueError("unsafe evidence root")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for component in root.parts[1:]:
            try:
                os.mkdir(component, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            try:
                os.stat(".git", dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ValueError("evidence root inside repository")
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        for sequence in range(1, 10000):
            name = f"{stamp}-{sequence:04d}"
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
            except FileExistsError:
                continue
            return root / name
        raise FileExistsError("evidence run sequence exhausted")
    finally:
        os.close(fd)


def build_plan(args, run_dir):
    rows = []
    for harness in harnesses(args):
        for case in args.cases:
            probe, tokens, budget = PROFILES[harness][case]
            directory = run_dir / f"{harness}-{case}"
            module = CASES[case]
            argv = [sys.executable, "-m", f"tools.c1_equivalent.real_{module}",
                    f"--allow-real-{module.replace('_', '-')}",
                    "--harness", harness, "--evidence-dir", str(directory),
                    "--probe-deadline", str(probe), "--ctx-size", "8192",
                    "--threads", "12", "--max-tokens", str(tokens)]
            for role in ("kernel", "cli", "model", harness, "server"):
                source = ("patched_server" if harness == "codex" else "stock_server") if role == "server" else role
                argv.extend([f"--{role}", getattr(args, source),
                             f"--{role}-sha256", getattr(args, source + "_sha256")])
            if harness == "codex":
                argv.append("--empty-base-instructions")
            rows.append({"case": case, "harness": harness, "argv": argv,
                         "case_budget_seconds": budget, "timeout_seconds": budget + 30,
                         "evidence_dir": str(directory), "exit_code": None,
                         "elapsed_seconds": 0, "verdict": "BLOCKED",
                         "reason": "not_executed", "result": None})
    return rows


def process_tree(known):
    """Track descendants across separate sessions, binding PIDs to start times."""
    table = {}
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rsplit(")", 1)[1].split()
            table[int(path.parent.name)] = (int(fields[1]), fields[19], fields[0])
        except (OSError, ValueError, IndexError):
            continue
    changed = True
    while changed:
        changed = False
        for pid, (parent, started, _) in table.items():
            if pid not in known and parent in known and table.get(parent, (None, None))[1] == known[parent]:
                known[pid] = started
                changed = True
    return {pid: stamp for pid, stamp in known.items()
            if pid in table and table[pid][1] == stamp and table[pid][2] != "Z"}


def execute(row, log_dir):
    known = {}
    timed_out = False
    interrupted = False
    with (log_dir / f"{row['harness']}-{row['case']}.stdout.log").open("xb") as stdout, (log_dir / f"{row['harness']}-{row['case']}.stderr.log").open("xb") as stderr:
        child = subprocess.Popen(row["argv"], cwd=REPO, stdout=stdout, stderr=stderr,
                                 env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                                 start_new_session=True)
        deadline = time.monotonic() + row["timeout_seconds"]
        try:
            fields = Path(f"/proc/{child.pid}/stat").read_text().rsplit(")", 1)[1].split()
            known[child.pid] = fields[19]
            while child.poll() is None:
                process_tree(known)
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                time.sleep(0.1)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            if child.poll() is None:
                child.terminate()
                # Existing entry catches TERM and cleans its separately-sessioned children.
                until = time.monotonic() + 10
                while child.poll() is None and time.monotonic() < until:
                    process_tree(known)
                    time.sleep(0.1)
            for sig in (signal.SIGTERM, signal.SIGKILL):
                alive = process_tree(known)
                for pid in alive:
                    try:
                        os.kill(pid, sig)
                    except ProcessLookupError:
                        pass
                if alive:
                    time.sleep(0.2)
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
    return {"exit_code": child.returncode, "timed_out": timed_out,
            "interrupted": interrupted, "pid": child.pid,
            "tracked_pids": sorted(known), "remaining_pids": sorted(process_tree(known))}


def read_result(row):
    try:
        path = Path(row["evidence_dir"]) / "RESULT.json"
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("symlink result")
        result = json.loads(path.read_text())
        row["result"] = result
        if not isinstance(result, dict) or any(
            type(result.get(key)) is not type(value) or result.get(key) != value
            for key, value in MARKERS.items()
        ):
            raise ValueError("invalid diagnostic markers")
        verdict = result.get("verdict")
        if verdict not in ("PASS", "FAIL", "BLOCKED") or not isinstance(result.get("reason"), str):
            raise ValueError("invalid verdict/reason")
        row.update(verdict=verdict, reason=result["reason"])
        if row.get("remaining_pids"):
            row.update(verdict="FAIL", reason="process_cleanup_unconfirmed")
        elif verdict != "FAIL" and (row.get("timed_out") or row.get("interrupted")):
            row.update(verdict="BLOCKED", reason="timeout_or_interruption")
        elif verdict == "PASS" and row["exit_code"] != 0:
            row.update(verdict="FAIL", reason="PASS_result_with_nonzero_exit")
    except (OSError, ValueError, TypeError) as exc:
        row.update(verdict="BLOCKED", reason=f"result_unavailable_or_invalid: {exc}")


def publish(manifest, directory):
    counts = {verdict: sum(row["verdict"] == verdict for row in manifest["cases"])
              for verdict in ("PASS", "FAIL", "BLOCKED")}
    manifest["summary"] = counts
    manifest["finished_at"] = now()
    manifest["exit_code"] = 0 if counts["PASS"] == len(manifest["cases"]) else 1
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    lines = ["# C1-IA/1 diagnostic rerun", "",
             "diagnostic=true, formal=false, synthetic=true, c1_status=unmet", "",
             f"Dry run = {manifest['dry_run']}. PASS {counts['PASS']}, FAIL {counts['FAIL']}, BLOCKED {counts['BLOCKED']}.",
             "", "| Harness | Case | Verdict | Reason | Exit | Seconds |",
             "| --- | --- | --- | --- | --- | --- |"]
    for row in manifest["cases"]:
        reason = row["reason"].replace("|", "/").replace("\n", " ")
        lines.append(f"| {row['harness']} | {row['case']} | {row['verdict']} | {reason} | {row['exit_code']} | {row['elapsed_seconds']:.2f} |")
    (directory / "SUMMARY.md").write_text("\n".join(lines) + "\n")


def _main(argv=None, *, executor=execute):
    args = parser().parse_args(argv)
    started_at = now()
    try:
        directory = create_run(args.evidence_root)
    except (OSError, ValueError) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    rows = build_plan(args, directory)
    # Read Git metadata directly so dry-run launches no child, including git.
    git_dir = REPO / ".git"
    if git_dir.is_file():
        git_dir = (REPO / git_dir.read_text().strip().removeprefix("gitdir: ")).resolve()
    head = (git_dir / "HEAD").read_text().strip()
    if head.startswith("ref: "):
        ref = head[5:]
        common = git_dir
        if (git_dir / "commondir").is_file():
            common = (git_dir / (git_dir / "commondir").read_text().strip()).resolve()
        ref_path = common / ref
        if ref_path.is_file():
            head = ref_path.read_text().strip()
        else:
            head = next((line.split()[0] for line in (common / "packed-refs").read_text().splitlines()
                         if line.endswith(" " + ref)), "unknown")
    assets, errors = verify_assets(args)
    sources = {}
    for folder in ("tools/c1_equivalent", "adapters/c1_equivalent"):
        for path in sorted((REPO / folder).glob("*.py")):
            sources[str(path.relative_to(REPO))] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {"schema": "c1-diagnostic-rerun/1", **MARKERS, "started_at": started_at,
                "git_head": head, "cwd": str(REPO), "dry_run": args.dry_run,
                "source_sha256": sources,
                "environment": {"PYTHONDONTWRITEBYTECODE": "1"},
                "assets": assets, "preflight_errors": errors, "cases": rows}
    stopped = False
    publish(manifest, directory)
    for row in rows:
        if errors:
            row["reason"] = "asset_preflight_failed"
        elif args.dry_run:
            row["reason"] = "dry_run_not_executed"
        elif stopped:
            row["reason"] = "fail_fast_or_interrupted"
        else:
            started = time.monotonic()
            row["started_at"] = now()
            try:
                row.update(executor(row, directory))
                read_result(row)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                row.update(verdict="BLOCKED", reason=f"executor_error: {exc}")
            except KeyboardInterrupt:
                row.update(verdict="BLOCKED", reason="interrupted", interrupted=True)
            row["elapsed_seconds"] = time.monotonic() - started
            row["finished_at"] = now()
            stopped = row.get("interrupted", False) or (args.fail_fast and row["verdict"] != "PASS")
        publish(manifest, directory)
    print(json.dumps({"evidence_dir": str(directory), "summary": manifest["summary"],
                      "preflight_errors": errors, **MARKERS}))
    return manifest["exit_code"]


def main(argv=None, *, executor=execute):
    def interrupt(signum, frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        return _main(argv, executor=executor)
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
