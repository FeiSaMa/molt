"""Offline tests for the C1-IA/1 P2 isolation facts evaluator and CLI.

Synthetic facts exercise fail-closed verdict logic without running namespaces.
The real netns probe is opt-in via MOLT_C1_EQUIV_ISOLATION=1 and skips with a
reason when the host lacks unprivileged userns/unshare/ip/setpriv support.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import isolation  # noqa: E402


def complete_facts() -> dict:
    return {
        "namespaces": {
            "user": "user:[4026532837]",
            "net": "net:[4026532900]",
            "pid": "pid:[4026532836]",
            "mount": "mnt:[4026532841]",
            "ipc": "ipc:[4026532842]",
            "uts": "uts:[4026532843]",
        },
        "parent_namespaces": {
            "user": "user:[4026531837]",
            "net": "net:[4026531833]",
            "pid": "pid:[4026531836]",
            "mount": "mnt:[4026531832]",
            "ipc": "ipc:[4026531839]",
            "uts": "uts:[4026531838]",
        },
        "uid_map": "0 1000 1\n",
        "lo_up": True,
        "links": [
            {
                "ifname": "lo",
                "flags": ["LOOPBACK", "UP", "LOWER_UP"],
                "operstate": "UNKNOWN",
            }
        ],
        "routes": [],
        "nonloopback": {
            "192.0.2.1:443": errno.ENETUNREACH,
            "2001:db8::1:443": errno.ENETUNREACH,
        },
        "loopback_positive": True,
        "environment": {
            "whitelist_enforced": True,
            "keys": [
                "HOME",
                "LANG",
                "PATH",
                "PYTHONDONTWRITEBYTECODE",
                "TMPDIR",
                "XDG_CACHE_HOME",
                "XDG_CONFIG_HOME",
                "XDG_DATA_HOME",
                "XDG_RUNTIME_DIR",
                "XDG_STATE_HOME",
            ],
            "proxy_vars": [],
            "credential_vars": [],
        },
        "open_fds": [0, 1, 2],
        "host_path_invisible": True,
        "state_path_invisible": True,
        "root_readonly": True,
        "project_readonly": True,
        "tmp_writable": True,
        "capabilities": {"cap_eff": "0000000000000000", "cap_bnd": "0000000000000000"},
        "no_new_privs": 1,
    }


def test_complete_facts_pass() -> None:
    result = isolation.evaluate(complete_facts())
    assert result["verdict"] == "PASS"
    assert result["exit_code"] == 0
    assert result["gaps"] == []
    assert result["failures"] == []
    assert isolation.evaluate(isolation.IsolationFacts.from_dict(complete_facts()))["verdict"] == "PASS"


@pytest.mark.parametrize("key", sorted(isolation.REQUIRED_FACTS))
def test_missing_required_fact_is_blocked(key: str) -> None:
    facts = complete_facts()
    del facts[key]
    result = isolation.evaluate(facts)
    assert result["verdict"] == "BLOCKED"
    assert result["exit_code"] == 3
    assert f"missing_fact:{key}" in result["gaps"]


def test_unattested_host_path_is_blocked_not_pass() -> None:
    facts = complete_facts()
    facts["host_path_invisible"] = None
    result = isolation.evaluate(facts)
    assert result["verdict"] == "BLOCKED"
    assert "missing_fact:host_path_invisible" in result["gaps"]


def test_nonloopback_reachable_fails() -> None:
    facts = complete_facts()
    facts["nonloopback"]["192.0.2.1:443"] = 0
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    assert result["exit_code"] == 1
    assert any("nonloopback_not_enetunreach:192.0.2.1:443" in item for item in result["failures"])


def test_ipv6_nonloopback_not_enetunreach_fails() -> None:
    facts = complete_facts()
    facts["nonloopback"]["2001:db8::1:443"] = errno.EHOSTUNREACH
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    assert any("2001:db8::1:443" in item for item in result["failures"])


def test_default_route_fails() -> None:
    facts = complete_facts()
    facts["routes"] = [{"dst": "default", "gateway": "10.0.0.1", "dev": "eth0"}]
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    assert "default_route_present" in result["failures"]


def test_credential_or_proxy_inherited_fails() -> None:
    facts = complete_facts()
    facts["environment"] = {
        "whitelist_enforced": False,
        "keys": ["PATH", "HTTP_PROXY", "GITHUB_TOKEN"],
        "proxy_vars": ["HTTP_PROXY"],
        "credential_vars": ["GITHUB_TOKEN"],
    }
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    failures = set(result["failures"])
    assert "credential_or_proxy_inherited" in failures
    assert "proxy_inherited" in failures
    assert "credential_inherited" in failures
    assert "environment_not_whitelisted" in failures


def test_nonzero_capabilities_and_unset_no_new_privs_fail() -> None:
    facts = complete_facts()
    facts["capabilities"] = {"cap_eff": "000001ffffffffff"}
    facts["no_new_privs"] = 0
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    assert "capabilities_present" in result["failures"]
    assert "no_new_privs_unset" in result["failures"]


def test_host_path_visible_fails() -> None:
    facts = complete_facts()
    facts["host_path_invisible"] = False
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    assert "host_path_visible" in result["failures"]


def test_role_filesystem_violations_fail() -> None:
    facts = complete_facts()
    facts["root_readonly"] = False
    facts["project_readonly"] = False
    facts["tmp_writable"] = False
    facts["state_path_invisible"] = False
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    failures = set(result["failures"])
    assert "root_writable" in failures
    assert "project_writable" in failures
    assert "tmp_not_writable" in failures
    assert "state_path_visible" in failures


def test_shared_role_namespace_fails() -> None:
    facts = complete_facts()
    facts["namespaces"]["mount"] = facts["parent_namespaces"]["mount"]
    facts["namespaces"]["ipc"] = facts["parent_namespaces"]["ipc"]
    facts["namespaces"]["uts"] = facts["parent_namespaces"]["uts"]
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    failures = set(result["failures"])
    assert "namespace_shared:mount" in failures
    assert "namespace_shared:ipc" in failures
    assert "namespace_shared:uts" in failures


def test_missing_mount_namespace_or_host_path_is_blocked() -> None:
    for key in ("mount", "ipc", "uts"):
        facts = complete_facts()
        del facts["namespaces"][key]
        result = isolation.evaluate(facts)
        assert result["verdict"] == "BLOCKED"
        assert f"missing_fact:namespaces.{key}" in result["gaps"]
    facts = complete_facts()
    del facts["host_path_invisible"]
    assert isolation.evaluate(facts)["verdict"] == "BLOCKED"
    facts = complete_facts()
    del facts["parent_namespaces"]
    assert isolation.evaluate(facts)["verdict"] == "BLOCKED"


def test_extra_fd_loopback_down_and_positive_control_fail() -> None:
    facts = complete_facts()
    facts["open_fds"] = [0, 1, 2, 7]
    facts["loopback_positive"] = False
    facts["links"] = [{"ifname": "eth0", "flags": ["UP"]}]
    facts["lo_up"] = False
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    assert "extra_fds_open" in result["failures"]
    assert "loopback_positive_failed" in result["failures"]
    assert "non_loopback_interface" in result["failures"]
    assert "loopback_down" in result["failures"]


def test_fail_precedes_blocked_and_blocked_precedes_pass() -> None:
    facts = complete_facts()
    del facts["uid_map"]
    facts["loopback_positive"] = False
    result = isolation.evaluate(facts)
    assert result["verdict"] == "FAIL"
    assert "missing_fact:uid_map" in result["gaps"]
    assert "loopback_positive_failed" in result["failures"]


def test_route_and_link_json_parsing() -> None:
    routes = isolation.parse_route_json(
        json.dumps([{"dst": "192.0.2.0/24", "dev": "lo"}, {"dst": "default", "dev": "eth0"}])
    )
    assert isolation.has_default_route(routes) is True
    assert isolation.has_default_route([{"dst": "192.0.2.0/24"}]) is False
    ipv6_default = isolation.parse_route_json(b'[{"dst": "::/0", "dev": "eth0"}]')
    assert isolation.has_default_route(ipv6_default) is True

    links = isolation.parse_link_json(
        json.dumps(
            [
                {"ifname": "lo", "flags": ["LOOPBACK", "UP"]},
                {"ifname": "eth0", "flags": ["UP"]},
            ]
        )
    )
    only_lo, lo_up = isolation.links_only_loopback_up(links)
    assert only_lo is False
    assert lo_up is True

    lo_only = isolation.parse_link_json('[{"ifname": "lo", "flags": ["LOOPBACK", "UP"]}]')
    assert isolation.links_only_loopback_up(lo_only) == (True, True)
    assert isolation.links_only_loopback_up([]) == (False, False)
    with pytest.raises(ValueError):
        isolation.parse_route_json('{"dst": "default"}')


def test_proc_status_and_environment_helpers() -> None:
    parsed = isolation.parse_proc_status(
        "Name:\tpython\nCapEff:\t0000000000000000\nNoNewPrivs:\t1\nCapBnd:\t0\n"
    )
    assert parsed["CapEff"] == "0000000000000000"
    assert parsed["NoNewPrivs"] == "1"
    proxies, credentials = isolation.classify_env_keys(
        ["PATH", "HTTPS_PROXY", "OPENAI_API_KEY", "SSH_AUTH_SOCK"]
    )
    assert proxies == ["HTTPS_PROXY"]
    assert credentials == ["OPENAI_API_KEY", "SSH_AUTH_SOCK"]
    env = isolation.environment_facts({"PATH": "/usr/bin", "GITHUB_TOKEN": "x"})
    assert env["whitelist_enforced"] is False
    assert env["credential_vars"] == ["GITHUB_TOKEN"]


def test_cli_does_not_claim_pass_when_probe_blocked(monkeypatch, capsys) -> None:
    def blocked(*_args, **_kwargs):
        raise isolation.ProbeBlocked("missing_tool:unshare")

    monkeypatch.setattr(isolation, "collect_isolated_role_facts", blocked)
    rc = isolation.main(["--check"])
    out = capsys.readouterr().out
    report = json.loads(out)
    assert rc == 3
    assert report["verdict"] == "BLOCKED"
    assert report["exit_code"] == 3
    assert report["layer"] == "all"
    assert report["facts"] is None
    assert "probe_blocked:missing_tool:unshare" in report["gaps"]


def test_cli_reflects_evaluator_verdicts(monkeypatch, capsys) -> None:
    facts = complete_facts()
    facts["host_path_invisible"] = None
    monkeypatch.setattr(isolation, "collect_isolated_role_facts", lambda timeout=15.0: facts)
    rc = isolation.main(["--check"])
    report = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert report["verdict"] == "BLOCKED"
    assert "missing_fact:host_path_invisible" in report["gaps"]

    monkeypatch.setattr(
        isolation, "collect_isolated_role_facts", lambda timeout=15.0: complete_facts()
    )
    rc = isolation.main(["--check", "--layer", "role"])
    report = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert report["verdict"] == "PASS"
    assert report["layer"] == "role"

    monkeypatch.setattr(isolation, "collect_isolated_facts", lambda timeout=10.8: complete_facts())
    rc = isolation.main(["--layer", "netns"])
    report = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert report["layer"] == "netns"


def test_cli_subprocess_blocked_never_exit_zero() -> None:
    """The netns-only layer lacks P2b role facts, so it stays BLOCKED (exit 3)."""

    proc = subprocess.run(
        [sys.executable, "-m", "tools.c1_equivalent.isolation", "--layer", "netns"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert proc.returncode == 3
    report = json.loads(proc.stdout)
    assert report["verdict"] == "BLOCKED"
    assert report["exit_code"] == 3
    assert report["layer"] == "netns"
    if report["facts"] is not None:
        assert report["facts"]["host_path_invisible"] is None
        assert "missing_fact:host_path_invisible" in report["gaps"]
    else:
        assert any(gap.startswith("probe_blocked:") for gap in report["gaps"])


@pytest.mark.skipif(
    os.environ.get("MOLT_C1_EQUIV_ISOLATION") != "1",
    reason="netns probe is opt-in (MOLT_C1_EQUIV_ISOLATION=1)",
)
def test_isolated_netns_probe_opt_in() -> None:
    try:
        facts = isolation.collect_isolated_facts()
    except isolation.ProbeBlocked as exc:
        pytest.skip(f"isolation probe unavailable: {exc}")

    assert facts["lo_up"] is True
    only_lo, lo_up = isolation.links_only_loopback_up(facts["links"])
    assert only_lo is True and lo_up is True
    assert isolation.has_default_route(facts["routes"]) is False
    for target in isolation.NONLOOPBACK_TARGETS:
        assert facts["nonloopback"][target] == errno.ENETUNREACH
    assert facts["loopback_positive"] is True
    assert facts["environment"]["whitelist_enforced"] is True
    assert facts["environment"]["proxy_vars"] == []
    assert facts["environment"]["credential_vars"] == []
    assert set(facts["open_fds"]) <= {0, 1, 2}
    assert int(facts["capabilities"]["cap_eff"], 16) == 0
    assert facts["no_new_privs"] == 1

    result = isolation.evaluate(facts)
    # P2b host/mount/PID/IPC isolation is not attested by this netns-only
    # slice, so it must stay fail-closed BLOCKED rather than claiming PASS.
    assert facts["host_path_invisible"] is None
    assert result["verdict"] == "BLOCKED"
    assert "missing_fact:host_path_invisible" in result["gaps"]
    assert result["failures"] == []


@pytest.mark.skipif(
    os.environ.get("MOLT_C1_EQUIV_ISOLATION") != "1",
    reason="role probe is opt-in (MOLT_C1_EQUIV_ISOLATION=1)",
)
def test_isolated_role_probe_opt_in() -> None:
    try:
        facts = isolation.collect_isolated_role_facts()
    except isolation.ProbeBlocked as exc:
        pytest.skip(f"role isolation probe unavailable: {exc}")

    for name in isolation.REQUIRED_NAMESPACES:
        assert facts["namespaces"][name] != facts["parent_namespaces"][name], name
    assert facts["uid_map"].strip().startswith("0 ")
    assert facts["lo_up"] is True
    only_lo, lo_up = isolation.links_only_loopback_up(facts["links"])
    assert only_lo is True and lo_up is True
    assert isolation.has_default_route(facts["routes"]) is False
    for target in isolation.NONLOOPBACK_TARGETS:
        assert facts["nonloopback"][target] == errno.ENETUNREACH
    assert facts["loopback_positive"] is True
    assert facts["environment"]["whitelist_enforced"] is True
    assert facts["environment"]["proxy_vars"] == []
    assert facts["environment"]["credential_vars"] == []
    assert set(facts["open_fds"]) <= {0, 1, 2}
    assert facts["host_path_invisible"] is True
    assert facts["state_path_invisible"] is True
    assert facts["root_readonly"] is True
    assert facts["project_readonly"] is True
    assert facts["tmp_writable"] is True
    assert int(facts["capabilities"]["cap_eff"], 16) == 0
    assert facts["no_new_privs"] == 1

    result = isolation.evaluate(facts)
    # Record the real verdict; PASS is only valid when all facts are present.
    assert result["gaps"] == [], result
    assert result["failures"] == [], result
    assert result["verdict"] == "PASS", result
