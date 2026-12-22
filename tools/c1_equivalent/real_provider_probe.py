"""Diagnose OpenCode 2.6.4 with a pinned CPU llama-server in one offline sandbox."""

from __future__ import annotations

import base64
import json
import math
import os
import re
import selectors
import subprocess
import time
from contextlib import ExitStack

from . import http_transport as http
from . import isolation
from . import local_inference as li
from . import provider_config as pc
from . import real_harness_isolated as harness
from . import real_inference as ri
from . import real_inference_isolated as iso
from ._isolated_harness_worker import STREAM_LIMIT, isolation_ok
from ._isolated_provider_worker import version_matches
from .gate import EXIT

PORTS = {"server": iso.PORT, "opencode": iso.PORT + 1}
OPENCODE = harness.BINARIES["opencode"]
TARGETS = {"server": iso.SERVER, "model": iso.MODEL, "opencode": OPENCODE}
CONFIG_PATH = harness.ROLE_ENV["XDG_CONFIG_HOME"] + "/opencode.json"
ENV = harness.ROLE_ENV | {
    "DO_NOT_TRACK": "1",
    "OPENCODE_CONFIG": CONFIG_PATH,
    "OPENCODE_DISABLE_AUTOUPDATE": "1",
    "OPENCODE_DISABLE_MODELS_FETCH": "1",
    "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
    "OPENCODE_DISABLE_FREE_MODELS": "1",
    "OPENCODE_DISABLE_FILEWATCHER": "1",
}
BUNDLE = (*harness.BUNDLE_FILES, "tools/c1_equivalent/_isolated_provider_worker.py")
CLEANUP_RESERVE = 4.0
ARTIFACT = re.compile(
    r"(?:server|version|opencode).(?:stdout|stderr).bin|"
    r"(?:health-[0-9]{2}|models|session|prompt|wait|messages-[0-9]{2}).(?:tx|rx|body).bin"
)


class Failed(ValueError):
    pass


class Launcher(iso.Launcher):
    control_limit = 18 * 1024 * 1024


def _prepare(args, stack, evidence, result, raw, deadline, received):
    if not args.allow_provider_probe:
        raise ri.Blocked("explicit_allow_provider_probe_required")
    if os.geteuid() == 0:
        raise ri.Blocked("unprivileged_host_user_required")
    if (
        not math.isfinite(args.deadline_seconds)
        or not CLEANUP_RESERVE < args.deadline_seconds <= 120
    ):
        raise ri.Blocked("deadline_out_of_range")
    profile = pc.LocalProviderProfile(
        host="127.0.0.1", port=PORTS["server"], model_alias=args.model_alias
    )
    if not (
        128 <= args.ctx_size <= 32768
        and 1 <= args.threads <= 64
        and 0 <= args.seed <= 2**32 - 2
        and 1 <= args.max_tokens <= 512
    ):
        raise ri.Blocked("profile_out_of_range")
    assets = result.setdefault("assets", {})
    pins = {}
    for role in TARGETS:
        pins[role] = iso._pin(
            role,
            getattr(args, role),
            getattr(args, role + "_sha256"),
            deadline,
            received,
            stack,
            assets.setdefault(role, {}),
        )
    server, model, opencode = (pins[role][0] for role in TARGETS)
    mode = os.fstat(opencode).st_mode
    if not mode & 0o111 or mode & 0o6000:
        raise ri.Blocked("opencode_not_safe_executable")
    if os.pread(model, 4, 0) != b"GGUF":
        raise ri.Blocked("model_gguf_magic_missing")
    inference = li.InferenceProfile(
        iso.MODEL,
        args.model_sha256,
        server_path=iso.SERVER,
        server_sha256=args.server_sha256,
        model_alias=args.model_alias,
        ctx_size=args.ctx_size,
        threads=args.threads,
        n_gpu_layers=0,
        device="none",
        port=PORTS["server"],
        seed=args.seed,
        max_tokens=args.max_tokens,
    )
    stdlib, server_mounts = iso._runtime(args.server, server, deadline, received)
    oc_stdlib, oc_mounts, _ = harness._runtime("opencode", opencode, deadline, received, stack)
    if stdlib != oc_stdlib or any(
        server_mounts[key] != oc_mounts[key] for key in server_mounts.keys() & oc_mounts.keys()
    ):
        raise ri.Blocked("sandbox_runtime_mount_conflict")
    mounts = server_mounts | oc_mounts
    bundle, bundle_sha256 = harness._bundle(stack, evidence, files=BUNDLE)
    config_bytes = pc.canonical_json_bytes(pc.render_opencode_config(profile))
    raw["opencode.config.json"] = config_bytes
    config = {
        "kind": "opencode",
        "env": ENV,
        "ports": PORTS,
        "alias": profile.model_alias,
        "deadline": deadline,
        "provider_config": config_bytes.decode(),
        "hidden": harness._hidden(evidence),
        "runtime_ro": ["/worker.zip", str(stdlib), *sorted(mounts)],
        "host_namespaces": {
            key: os.stat(f"/proc/self/ns/{entry}").st_ino
            for key, entry in isolation.PROC_NS_NAMES.items()
        },
        "asset_identities": {target: list(pins[role][1]) for role, target in TARGETS.items()},
        "argv": {
            "server": li.build_server_argv(inference)
            + [
                "--jinja",
                "--no-ui-mcp-proxy",
                "--n-predict",
                str(args.max_tokens),
            ],
            "version": [OPENCODE, "--version"],
            "opencode": [
                OPENCODE,
                "serve",
                "--hostname",
                "127.0.0.1",
                "--port",
                str(PORTS["opencode"]),
            ],
        },
    }
    argv = harness._command(
        config,
        opencode,
        bundle,
        (stdlib, mounts, None),
        extra_binds=((server, iso.SERVER), (model, iso.MODEL)),
        worker="_isolated_provider_worker",
    )
    raw["launch.json"] = ri._json(
        {
            "launcher_argv": argv,
            "launcher_env_allowlist": ri.ENV,
            "config": config,
            "worker_bundle_sha256": bundle_sha256,
            "runtime_readonly_paths": config["runtime_ro"],
        }
    )
    return config, argv, (server, model, opencode, bundle), pins


def _decode(data, raw, result):
    events = result.setdefault("events", {})
    for line in data.splitlines():
        row = json.loads(line)
        kind = row["event"]
        if kind == "artifact":
            name = row["name"]
            if not ARTIFACT.fullmatch(name) or name in raw:
                raise Failed("invalid_or_duplicate_worker_artifact")
            raw[name] = base64.b64decode(row["base64"], validate=True)
        else:
            events.setdefault(kind, []).append(row)
    for kind in ("isolation", "cleanup", "session", "prompt", "assistant", "observed", "error"):
        rows = events.get(kind, [])
        if len(rows) > 1:
            raise Failed(f"duplicate_worker_event:{kind}")
        if rows:
            result[kind] = rows[0].get("facts", rows[0])
    for row in events.get("response", []):
        label = row["label"]
        if label.startswith("health-") or label == "models":
            body = raw.get(f"{label}.body.bin", b"")
            try:
                row["body_json"] = json.loads(body)
            except (ValueError, UnicodeError):
                pass


def _check_cleanup(result, raw):
    groups = result["events"].get("process", [])
    cleanup = result.get("cleanup")
    if cleanup is None and not groups:
        return  # Setup may fail before namespaced processes can start.
    if (
        not cleanup
        or cleanup.get("ok") is not True
        or cleanup.get("remaining_pids") != []
        or cleanup.get("remaining_listeners") != []
        or cleanup.get("errors") != []
    ):
        raise Failed("namespace_cleanup_unconfirmed")
    roles = cleanup["roles"]
    if len(groups) != len(roles) or {row["role"] for row in groups} != set(roles):
        raise Failed("process_cleanup_incomplete")
    for row in groups:
        role = row["role"]
        receipt = roles[role]
        if (
            receipt.get("pid") != row["pid"]
            or receipt.get("pgid") != row["pgid"]
            or type(receipt.get("returncode")) is not int
            or receipt.get("errors") != []
            or receipt.get("pipes_drained") is not True
        ):
            raise Failed(f"process_cleanup_unconfirmed:{role}")
        for stream in ("stdout", "stderr"):
            size = receipt["byte_counts"][stream]
            name = f"{role}.{stream}.bin"
            if size > STREAM_LIMIT or name not in raw or len(raw[name]) != size:
                raise Failed(f"process_stream_incomplete:{role}:{stream}")


def _check_wire(requests, responses, raw):
    for req, rx in zip(requests, responses, strict=True):
        label = req["label"]
        sent = raw.get(f"{label}.tx.bin")
        received = raw.get(f"{label}.rx.bin")
        body = raw.get(f"{label}.body.bin")
        if not sent or not received or body is None:
            raise Failed(f"http_bytes_missing:{label}")
        line = f"{req['method']} {req['path']} HTTP/1.1".encode("ascii")
        if sent.partition(b"\r\n")[0] != line:
            raise Failed(f"http_request_evidence_mismatch:{label}")
        try:
            try:
                parsed = http.parse_response_bytes(received)
            except http.HttpError as exc:
                if exc.message != "response without framing":
                    raise
                headers, _, eof_body = received.partition(b"\r\n\r\n")
                length = f"\r\nContent-Length: {len(eof_body)}\r\n\r\n".encode("ascii")
                parsed = http.parse_response_bytes(headers + length + eof_body)
        except http.HttpError as exc:
            raise Failed(f"http_response_evidence_invalid:{label}:{exc.code}") from exc
        if parsed.status != rx["status"] or parsed.body != body:
            raise Failed(f"http_response_evidence_mismatch:{label}")


def _assess(config, raw, result, issue):
    _check_cleanup(result, raw)
    if issue is not None:
        raise ri.Blocked(str(issue))
    if error := result.get("error"):
        raise ri.Blocked(error["reason"])
    if result["launcher_cleanup"].get("returncode") != 0:
        raise ri.Blocked("sandbox_setup_or_worker_failed")
    if not result.get("isolation") or not isolation_ok(result["isolation"], config):
        raise ri.Blocked("sandbox_attestation_missing_or_invalid")
    if not result.get("observed") or set(result.get("cleanup", {}).get("roles", {})) != {
        "server",
        "version",
        "opencode",
    }:
        raise Failed("probe_observation_missing")
    if not version_matches(raw.get("version.stdout.bin", b"")):
        raise Failed("opencode_version_evidence_invalid")
    events = result["events"]
    listeners = {(row["role"], row["host"], row["port"]) for row in events.get("listening", [])}
    if listeners != {(role, "127.0.0.1", port) for role, port in PORTS.items()}:
        raise Failed("listener_evidence_missing")
    requests = events.get("request", [])
    responses = [row for row in events.get("response", []) if row.get("complete") is True]
    tx = [row["label"] for row in requests]
    rx = [row["label"] for row in responses]
    if (
        tx != rx
        or len(tx) != len(set(tx))
        or not {"models", "session", "prompt", "wait"} <= set(tx)
        or not any(label.startswith("health-") for label in tx)
        or not any(label.startswith("messages-") for label in tx)
    ):
        raise Failed("http_evidence_missing")
    _check_wire(requests, responses, raw)
    if (
        not result.get("session", {}).get("session_id")
        or not result.get("prompt", {}).get("message_id")
        or not result.get("assistant", {}).get("message_id")
        or result["assistant"]["output"].strip() != "OK"
    ):
        raise Failed("assistant_evidence_missing_or_invalid")


def _run(args, stack, evidence, result, raw, received, started):
    deadline = started + args.deadline_seconds - CLEANUP_RESERVE
    config, argv, fds, pins = _prepare(args, stack, evidence, result, raw, deadline, received)
    for role, (fd, identity) in pins.items():
        if ri._identity(os.fstat(fd)) != identity:
            raise ri.Blocked(f"{role}_changed_before_launch")
    issue = None
    with selectors.DefaultSelector() as selector:
        launcher = Launcher(selector)
        try:
            ri._remaining(deadline, received)
            launcher.start(argv, fds)
            launcher.collect(deadline + 1.25, received)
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
    if not result["launcher_cleanup"]["ok"]:
        raise Failed("launcher_cleanup_unconfirmed")
    _decode(raw["sandbox.events.jsonl"], raw, result)
    if launcher.counts["stderr"] > ri.STREAM_LIMIT:
        raise Failed("sandbox_stderr_incomplete")
    for role, (fd, identity) in pins.items():
        if ri._identity(os.fstat(fd)) != identity:
            raise Failed(f"{role}_changed_during_run")
    _assess(config, raw, result, issue)
    ri._remaining(started + args.deadline_seconds, received)


def _parser():
    parser = ri.Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--allow-provider-probe", action="store_true")
    for role in TARGETS:
        parser.add_argument(f"--{role}", required=True)
        parser.add_argument(f"--{role}-sha256")
    parser.add_argument("--model-alias", default="local-model")
    parser.add_argument("--ctx-size", type=int, default=4096)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--deadline-seconds", type=float, default=90)
    parser.add_argument("--max-tokens", type=int, default=64)
    parser.add_argument("--evidence-dir", required=True)
    return parser


def main(argv=None):
    started = time.monotonic()
    result = dict(
        ri.MARKERS, verdict="BLOCKED", reason=None, result_path=None, started_at=ri._now()
    )
    raw = {}
    with ExitStack() as stack, ri._interrupts() as received:
        evidence = None
        try:
            args = _parser().parse_args(argv)
            evidence = harness.Evidence(args.evidence_dir, stack)
            result.update(
                result_path=str(evidence.path / "RESULT.json"),
                deadline_seconds=args.deadline_seconds,
                max_tokens=args.max_tokens,
                model_alias=args.model_alias,
            )
            _run(args, stack, evidence, result, raw, received, started)
            result.update(verdict="PASS", reason="isolated_provider_reply_observed")
        except (Failed, harness.Failed) as exc:
            result.update(verdict="FAIL", reason=str(exc))
        except (ri.Blocked, OSError, subprocess.TimeoutExpired) as exc:
            result.update(reason=str(exc))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            result.update(reason=f"invalid_input_or_evidence:{exc}")
        result["finished_at"] = ri._now()
        if evidence is not None:
            try:
                raw["lifecycle.json"] = ri._json(
                    {
                        key: result.get(key)
                        for key in (
                            "events",
                            "cleanup",
                            "launcher_cleanup",
                            "launcher_byte_counts",
                        )
                    }
                )
                result["raw_files"] = {
                    f"raw/{name}": evidence.publish(name, data, raw=True)
                    for name, data in sorted(raw.items())
                }
                summary = (
                    f"# Isolated OpenCode local provider diagnostic\n\n"
                    f"Verdict **{result['verdict']}**\n\n"
                    f"Reason {json.dumps(result['reason'], ensure_ascii=True)}\n\n"
                    "diagnostic=true, formal=false, synthetic=true\n"
                )
                evidence.publish("SUMMARY.md", summary.encode())
                evidence.publish("RESULT.json", ri._json(result))
                evidence.verify()
            except (OSError, Failed, harness.Failed, ValueError) as exc:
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
