"""P2 isolation qualification skeleton (netns + environment layer only).

This module implements offline-evaluable isolation facts and a real launcher
that creates a dedicated network namespace with
``unshare --user --map-root-user --net --fork --kill-child``, raises ``lo``,
drops capabilities / sets ``no_new_privs`` via ``setpriv`` and runs an internal
probe child with a whitelisted environment.

Scope of this P2 slice: network namespace + environment + child capabilities.
It deliberately does NOT implement the bwrap role isolation (mount/PID/IPC/UTS,
read-only project/private home, host path hiding). ``host_path_invisible`` is
therefore left as ``None`` (unattested) by the probe, so the evaluator is
fail-closed and returns BLOCKED. Formal evidence remains BLOCKED and C-1 is
not satisfied by this slice.

The P1 placeholder ``status()`` / ``require_isolation()`` keep returning the
fixed BLOCKED state used by run.py and the offline verifier.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .gate import EXIT, SCHEMA_ID

P1_GAP = "native_isolation_not_implemented_in_p1"
P1_DETAIL = "native isolation execution not implemented in P1"

ENETUNREACH = errno.ENETUNREACH
NONLOOPBACK_TARGETS = ("192.0.2.1:443", "2001:db8::1:443")
REQUIRED_NAMESPACES = ("user", "net", "pid", "mount")
PROC_NS_NAMES = {"user": "user", "net": "net", "pid": "pid", "mount": "mnt"}
STD_FDS = frozenset((0, 1, 2))
ALLOWED_ENV_KEYS = frozenset(("PATH", "LANG", "LC_ALL", "PYTHONDONTWRITEBYTECODE"))
PROXY_VAR_NAMES = frozenset(
    ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "ftp_proxy")
)
CREDENTIAL_VAR_NAMES = frozenset(
    (
        "aws_access_key_id",
        "aws_secret_access_key",
        "aws_session_token",
        "github_token",
        "gh_token",
        "openai_api_key",
        "anthropic_api_key",
        "codex_home",
        "ssh_auth_sock",
        "opencode_api_key",
    )
)
SUSPICIOUS_SUBSTRINGS = ("token", "secret", "api_key", "password", "passwd", "credential")
SUSPICIOUS_PREFIXES = ("aws_", "github_", "openai_", "anthropic_", "opencode_", "codex_")

REPO_ROOT = Path(__file__).resolve().parents[2]


class ProbeBlocked(Exception):
    """Raised when the host cannot establish the required P2 probe."""


def status() -> dict:
    """Report the fail-closed P1 placeholder state without probing the host."""

    return {
        "implemented": False,
        "verdict": "BLOCKED",
        "exit_code": EXIT["BLOCKED"],
        "gaps": [P1_GAP],
        "detail": P1_DETAIL,
    }


def require_isolation() -> dict:
    """Return BLOCKED unconditionally; P1/P2 never claims an isolated run."""

    return status()


@dataclass
class IsolationFacts:
    """Data model for isolation facts consumed by ``evaluate``."""

    namespaces: dict[str, str] | None = None
    uid_map: str | None = None
    lo_up: bool | None = None
    links: list[dict[str, Any]] | None = None
    routes: list[dict[str, Any]] | None = None
    nonloopback: dict[str, int] | None = None
    loopback_positive: bool | None = None
    environment: dict[str, Any] | None = None
    open_fds: list[int] | None = None
    host_path_invisible: bool | None = None
    capabilities: dict[str, str] | None = None
    no_new_privs: int | bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> IsolationFacts:
        fields = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in data.items() if key in fields})


REQUIRED_FACTS = frozenset(IsolationFacts.__dataclass_fields__)


def parse_route_json(payload: str | bytes | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse ``ip -j route`` output (or an already decoded list)."""

    if isinstance(payload, (str, bytes, bytearray)):
        parsed = json.loads(payload)
    else:
        parsed = payload
    if not isinstance(parsed, list) or any(not isinstance(row, dict) for row in parsed):
        raise ValueError("route JSON must be a list of objects")
    return parsed


def parse_link_json(payload: str | bytes | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse ``ip -j link`` output (or an already decoded list)."""

    if isinstance(payload, (str, bytes, bytearray)):
        parsed = json.loads(payload)
    else:
        parsed = payload
    if not isinstance(parsed, list) or any(not isinstance(row, dict) for row in parsed):
        raise ValueError("link JSON must be a list of objects")
    return parsed


def _has_flag(row: Mapping[str, Any], flag: str) -> bool:
    flags = row.get("flags", [])
    if isinstance(flags, str):
        normalized = {part.strip().upper() for part in flags.replace(",", " ").split()}
    elif isinstance(flags, (list, tuple)):
        normalized = {str(part).strip().upper() for part in flags}
    else:
        normalized = set()
    return flag.upper() in normalized


def has_default_route(routes: list[dict[str, Any]]) -> bool:
    """Return True if any route is a default route (IPv4 or IPv6)."""

    for row in routes:
        for key in ("dst", "destination"):
            value = row.get(key)
            if isinstance(value, str) and value in ("default", "0.0.0.0/0", "::/0"):
                return True
    return False


def links_only_loopback_up(links: list[dict[str, Any]]) -> tuple[bool, bool]:
    """Return ``(only_loopback, lo_up)`` for parsed link rows."""

    if not links:
        return False, False
    only_lo = all(row.get("ifname") == "lo" for row in links)
    lo_up = any(row.get("ifname") == "lo" and _has_flag(row, "UP") for row in links)
    return only_lo, lo_up


def parse_proc_status(text: str) -> dict[str, str]:
    """Parse selected key/value lines from ``/proc/<pid>/status``."""

    wanted = {
        "CapEff",
        "CapBnd",
        "CapPrm",
        "CapInh",
        "CapAmb",
        "NoNewPrivs",
    }
    result: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        if key in wanted:
            result[key] = value.strip()
    return result


def read_proc_facts(pid: int | str = "self") -> dict[str, Any]:
    """Read namespace inodes, uid map and capability status for ``/proc/<pid>``."""

    base = Path(f"/proc/{pid}")
    namespaces = {}
    for name in REQUIRED_NAMESPACES:
        namespaces[name] = os.readlink(base / "ns" / PROC_NS_NAMES[name])
    uid_map = (base / "uid_map").read_text().strip()
    status = parse_proc_status((base / "status").read_text())
    return {
        "namespaces": namespaces,
        "uid_map": uid_map,
        "capabilities": {
            "cap_eff": status.get("CapEff", ""),
            "cap_bnd": status.get("CapBnd", ""),
            "cap_prm": status.get("CapPrm", ""),
            "cap_inh": status.get("CapInh", ""),
            "cap_amb": status.get("CapAmb", ""),
        },
        "no_new_privs": int(status.get("NoNewPrivs", "0") or 0),
    }


def _list_open_fds() -> list[int]:
    fds: list[int] = []
    for name in os.listdir("/proc/self/fd"):
        try:
            os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            # The directory descriptor opened by os.listdir vanishes here.
            continue
        if name.isdigit():
            fds.append(int(name))
    return sorted(fds)


def classify_env_keys(keys: list[str]) -> tuple[list[str], list[str]]:
    """Return ``(proxy_vars, credential_vars)`` found among environment keys."""

    proxies: list[str] = []
    credentials: list[str] = []
    for key in keys:
        lowered = key.lower()
        if lowered in PROXY_VAR_NAMES or lowered.endswith("_proxy"):
            proxies.append(key)
        elif (
            lowered in CREDENTIAL_VAR_NAMES
            or any(part in lowered for part in SUSPICIOUS_SUBSTRINGS)
            or lowered.startswith(SUSPICIOUS_PREFIXES)
        ):
            credentials.append(key)
    return sorted(proxies), sorted(credentials)


def environment_facts(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    keys = sorted(env.keys())
    proxies, credentials = classify_env_keys(keys)
    whitelist_enforced = set(keys) <= set(ALLOWED_ENV_KEYS)
    return {
        "whitelist_enforced": whitelist_enforced,
        "keys": keys,
        "proxy_vars": proxies,
        "credential_vars": credentials,
    }


def _connect_errno(family: int, address: str, port: int = 443) -> int:
    with socket.socket(family) as sock:
        sock.settimeout(0.2)
        if family == socket.AF_INET6:
            return sock.connect_ex((address, port, 0, 0))
        return sock.connect_ex((address, port))


def loopback_positive() -> bool:
    """Open a loopback listener and confirm a real connect/echo round-trip."""

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(1.0)
            port = listener.getsockname()[1]
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
                client.settimeout(1.0)
                client.connect(("127.0.0.1", port))
                conn, _ = listener.accept()
                with conn:
                    conn.sendall(b"ok")
                    return client.recv(2) == b"ok"
    except OSError:
        return False


def _ip_json(ip_bin: str, *args: str) -> list[dict[str, Any]]:
    proc = subprocess.run(
        [ip_bin, "-j", *args],
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
        env=dict(ENV_WHITELIST),
    )
    if proc.returncode != 0:
        raise ProbeBlocked(f"ip_command_failed:{' '.join(args)}:{proc.stderr.strip()[:200]}")
    try:
        return parse_route_json(proc.stdout)
    except (ValueError, json.JSONDecodeError) as exc:
        raise ProbeBlocked(f"ip_json_invalid:{' '.join(args)}:{exc}") from exc


def collect_child_facts() -> dict[str, Any]:
    """Collect P2 netns+env facts from inside the probe child.

    Host/mount/PID role isolation is out of scope (P2b), so
    ``host_path_invisible`` stays ``None`` and the evaluator stays BLOCKED.
    """

    proc = read_proc_facts("self")
    ip_bin = shutil.which("ip", path=ENV_WHITELIST.get("PATH", "/usr/bin:/bin"))
    if not ip_bin:
        raise ProbeBlocked("missing_tool:ip")
    links = _ip_json(ip_bin, "link", "show")
    routes = [
        *_ip_json(ip_bin, "-4", "route", "show", "table", "all"),
        *_ip_json(ip_bin, "-6", "route", "show", "table", "all"),
    ]
    _only_lo, lo_up = links_only_loopback_up(links)
    nonloopback = {
        "192.0.2.1:443": _connect_errno(socket.AF_INET, "192.0.2.1"),
        "2001:db8::1:443": _connect_errno(socket.AF_INET6, "2001:db8::1"),
    }
    return {
        **proc,
        "lo_up": lo_up,
        "links": links,
        "routes": routes,
        "nonloopback": nonloopback,
        "loopback_positive": loopback_positive(),
        "environment": environment_facts(),
        "open_fds": _list_open_fds(),
        # P2b must attest bwrap mount/PID/IPC role and host path hiding.
        "host_path_invisible": None,
    }


ENV_WHITELIST = {
    "PATH": "/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "PYTHONDONTWRITEBYTECODE": "1",
}


def _probe_child_argv() -> list[str]:
    return [sys.executable, "-m", "tools.c1_equivalent.isolation", "--probe-child"]


def collect_isolated_facts(timeout: float = 10.8) -> dict[str, Any]:
    """Launch the netns probe and return its JSON facts.

    Raises ``ProbeBlocked`` with a reason if userns/unshare/ip/caps drop or the
    probe itself is unavailable; callers turn that into BLOCKED, never PASS.
    """

    for tool in ("unshare", "ip", "setpriv"):
        if shutil.which(tool, path=ENV_WHITELIST["PATH"]) is None:
            raise ProbeBlocked(f"missing_tool:{tool}")
    unshare = shutil.which("unshare", path=ENV_WHITELIST["PATH"])
    shell = shutil.which("sh", path=ENV_WHITELIST["PATH"]) or "/bin/sh"
    script = (
        "ip link set lo up || exit 97; "
        "exec /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 "
        "PYTHONDONTWRITEBYTECODE=1 "
        "setpriv --no-new-privs --bounding-set=-all --inh-caps=-all "
        '--ambient-caps=-all -- "$@"'
    )
    argv = [
        unshare,
        "--user",
        "--map-root-user",
        "--net",
        "--fork",
        "--kill-child",
        "--",
        shell,
        "-c",
        script,
        "sh",
        *_probe_child_argv(),
    ]
    try:
        proc = subprocess.run(
            argv,
            cwd=str(REPO_ROOT),
            env=dict(ENV_WHITELIST),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProbeBlocked(f"probe_launcher_timeout:{timeout}s") from exc
    except OSError as exc:
        raise ProbeBlocked(f"probe_launcher_error:{exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip() or (proc.stdout or "").strip()
        line = detail.splitlines()[-1:] or [""]
        raise ProbeBlocked(
            f"probe_launcher_failed:rc={proc.returncode}:{line[0][:200]}"
        )
    try:
        facts = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ProbeBlocked(f"probe_output_invalid:{exc}") from exc
    if not isinstance(facts, dict):
        raise ProbeBlocked("probe_output_not_object")
    return facts


def evaluate(facts: IsolationFacts | Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed evaluation of isolation facts.

    Missing or malformed facts -> BLOCKED. Observed violations (reachable
    non-loopback target, default route, inherited credentials/proxy, extra
    FDs, capabilities, host path visible, loopback down/missing, positive
    control failed) -> FAIL. Complete and all satisfied -> PASS.
    """

    data = facts.to_dict() if isinstance(facts, IsolationFacts) else dict(facts)
    gaps: list[str] = []
    failures: list[str] = []

    for key in sorted(REQUIRED_FACTS):
        if key not in data or data[key] is None:
            gaps.append(f"missing_fact:{key}")

    namespaces = data.get("namespaces")
    if namespaces is not None:
        if not isinstance(namespaces, Mapping):
            gaps.append("invalid_fact:namespaces")
        else:
            for name in REQUIRED_NAMESPACES:
                value = namespaces.get(name)
                if not isinstance(value, str) or not value:
                    gaps.append(f"missing_fact:namespaces.{name}")

    uid_map = data.get("uid_map")
    if uid_map is not None:
        if not isinstance(uid_map, str) or not uid_map.strip():
            gaps.append("invalid_fact:uid_map")
        elif not any(line.strip().startswith("0 ") for line in uid_map.splitlines()):
            failures.append("uid_map_missing_root")

    links = data.get("links")
    lo_up = data.get("lo_up")
    if links is not None:
        if not isinstance(links, list) or any(not isinstance(row, dict) for row in links):
            gaps.append("invalid_fact:links")
        else:
            only_lo, parsed_lo_up = links_only_loopback_up(links)
            if not links:
                failures.append("no_network_links")
            elif not only_lo:
                failures.append("non_loopback_interface")
            if not parsed_lo_up:
                failures.append("loopback_down")
    if lo_up is not None:
        if not isinstance(lo_up, bool):
            gaps.append("invalid_fact:lo_up")
        elif not lo_up:
            failures.append("loopback_down")

    routes = data.get("routes")
    if routes is not None:
        if not isinstance(routes, list) or any(not isinstance(row, dict) for row in routes):
            gaps.append("invalid_fact:routes")
        elif has_default_route(routes):
            failures.append("default_route_present")

    nonloopback = data.get("nonloopback")
    if nonloopback is not None:
        if not isinstance(nonloopback, Mapping):
            gaps.append("invalid_fact:nonloopback")
        else:
            for target in NONLOOPBACK_TARGETS:
                if target not in nonloopback:
                    gaps.append(f"missing_fact:nonloopback.{target}")
                    continue
                value = nonloopback[target]
                if not isinstance(value, int) or isinstance(value, bool):
                    gaps.append(f"invalid_fact:nonloopback.{target}")
                elif value != ENETUNREACH:
                    failures.append(f"nonloopback_not_enetunreach:{target}:{value}")

    loopback = data.get("loopback_positive")
    if loopback is not None:
        if not isinstance(loopback, bool):
            gaps.append("invalid_fact:loopback_positive")
        elif not loopback:
            failures.append("loopback_positive_failed")

    environment = data.get("environment")
    if environment is not None:
        if not isinstance(environment, Mapping):
            gaps.append("invalid_fact:environment")
        else:
            for key in ("whitelist_enforced", "keys", "proxy_vars", "credential_vars"):
                if key not in environment or environment[key] is None:
                    gaps.append(f"missing_fact:environment.{key}")
            if "whitelist_enforced" in environment:
                if not isinstance(environment["whitelist_enforced"], bool):
                    gaps.append("invalid_fact:environment.whitelist_enforced")
                elif not environment["whitelist_enforced"]:
                    failures.append("environment_not_whitelisted")
            for key in ("keys", "proxy_vars", "credential_vars"):
                value = environment.get(key)
                if value is not None and (
                    not isinstance(value, list)
                    or any(not isinstance(item, str) for item in value)
                ):
                    gaps.append(f"invalid_fact:environment.{key}")
            proxies = environment.get("proxy_vars")
            credentials = environment.get("credential_vars")
            keys = environment.get("keys")
            if isinstance(keys, list) and all(isinstance(item, str) for item in keys):
                detected_proxies, detected_credentials = classify_env_keys(keys)
                if detected_proxies or detected_credentials:
                    failures.append("credential_or_proxy_inherited")
            if isinstance(proxies, list) and proxies:
                failures.append("proxy_inherited")
            if isinstance(credentials, list) and credentials:
                failures.append("credential_inherited")

    open_fds = data.get("open_fds")
    if open_fds is not None:
        if not isinstance(open_fds, list) or any(
            not isinstance(fd, int) or isinstance(fd, bool) for fd in open_fds
        ):
            gaps.append("invalid_fact:open_fds")
        elif set(open_fds) - set(STD_FDS):
            failures.append("extra_fds_open")

    host_path = data.get("host_path_invisible")
    if host_path is not None:
        if not isinstance(host_path, bool):
            gaps.append("invalid_fact:host_path_invisible")
        elif not host_path:
            failures.append("host_path_visible")

    capabilities = data.get("capabilities")
    if capabilities is not None:
        if not isinstance(capabilities, Mapping):
            gaps.append("invalid_fact:capabilities")
        else:
            cap_eff = capabilities.get("cap_eff")
            if not isinstance(cap_eff, str) or not cap_eff:
                gaps.append("missing_fact:capabilities.cap_eff")
            elif int(cap_eff, 16) != 0:
                failures.append("capabilities_present")
            for key in ("cap_bnd", "cap_prm", "cap_inh", "cap_amb"):
                value = capabilities.get(key)
                if isinstance(value, str) and value:
                    try:
                        if int(value, 16) != 0:
                            failures.append(f"capabilities_present:{key}")
                    except ValueError:
                        gaps.append(f"invalid_fact:capabilities.{key}")

    no_new_privs = data.get("no_new_privs")
    if no_new_privs is not None:
        if isinstance(no_new_privs, bool):
            if not no_new_privs:
                failures.append("no_new_privs_unset")
        elif isinstance(no_new_privs, int):
            if no_new_privs != 1:
                failures.append("no_new_privs_unset")
        else:
            gaps.append("invalid_fact:no_new_privs")

    if failures:
        verdict = "FAIL"
    elif gaps:
        verdict = "BLOCKED"
    else:
        verdict = "PASS"
    return {
        "verdict": verdict,
        "exit_code": EXIT[verdict],
        "gaps": sorted(set(gaps)),
        "failures": sorted(set(failures)),
    }


def run_check(timeout: float = 10.8) -> dict[str, Any]:
    """Run the isolated probe and evaluate it, returning a JSON-ready report."""

    try:
        facts = collect_isolated_facts(timeout=timeout)
    except ProbeBlocked as exc:
        reason = str(exc)
        return {
            "schema": SCHEMA_ID,
            "verdict": "BLOCKED",
            "exit_code": EXIT["BLOCKED"],
            "facts": None,
            "gaps": [f"probe_blocked:{reason}"],
            "failures": [],
            "detail": reason,
        }
    result = evaluate(facts)
    return {
        "schema": SCHEMA_ID,
        **result,
        "facts": facts,
        "detail": "P2 netns+env slice only; host/mount/PID/IPC role isolation is P2b",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="run isolated probe and verdict")
    group.add_argument(
        "--probe-child",
        action="store_true",
        help="internal: collect facts inside the launcher-created netns",
    )
    args = parser.parse_args(argv)
    if args.probe_child:
        try:
            facts = collect_child_facts()
        except Exception as exc:  # noqa: BLE001 - child must report, never crash
            sys.stdout.write(json.dumps({"error": f"{type(exc).__name__}:{exc}"}) + "\n")
            return EXIT["BLOCKED"]
        sys.stdout.write(json.dumps(facts, sort_keys=True) + "\n")
        return 0
    report = run_check()
    sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    if report["verdict"] != "PASS":
        reasons = report["failures"] or report["gaps"]
        sys.stderr.write(f"{report['verdict']}: {','.join(reasons)}\n")
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
