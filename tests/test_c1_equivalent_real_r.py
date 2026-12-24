"""Offline tests for the real fixed-snapshot R diagnostic."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tools.c1_equivalent import real_inference as ri
from tools.c1_equivalent import real_provider_probe, real_r


def _tokens():
    return {"A": "verify_aaaaaaaaaaaaaaaaaaaaaaaa", "B": "verify_bbbbbbbbbbbbbbbbbbbbbbbb",
            "C": "verify_cccccccccccccccccccccccc"}


def _probe(output=None, verdict="PASS", reason="isolated_mcp_tool_reply_observed",
           read_verified=True):
    return {
        **ri.MARKERS,
        "verdict": verdict,
        "reason": reason,
        "assistant": {"output": output if output is not None else "token=" + _tokens()["A"]},
        "mcp": {"snapshot_read_verified": read_verified},
    }


def _assess(probe, **overrides):
    values = {
        "probe": probe,
        "tokens": _tokens(),
        "export_unchanged": True,
        "active_before": "b" * 64,
        "active_after": "b" * 64,
        "expected_active": "b" * 64,
    }
    values.update(overrides)
    return real_r.assess(**values)


def test_assess_r_passes_only_with_a_token_and_integrity():
    assert _assess(_probe()) == ("PASS", "exported_a_read_while_b_active_and_c_uncommitted")
    assert _assess(_probe(), export_unchanged=False) == ("FAIL", "a_export_changed")
    assert _assess(_probe(), active_before="a" * 64) == ("FAIL", "active_snapshot_drift")
    assert _assess(_probe(), active_after="a" * 64) == ("FAIL", "active_snapshot_drift")
    assert _assess(_probe(output="leaked " + _tokens()["B"])) == (
        "FAIL", "assistant_reported_active_or_uncommitted_token"
    )
    assert _assess(_probe(output="leaked " + _tokens()["C"])) == (
        "FAIL", "assistant_reported_active_or_uncommitted_token"
    )
    assert _assess(_probe(output="no token")) == ("FAIL", "assistant_snapshot_a_token_missing")
    assert _assess(_probe(read_verified=False)) == ("BLOCKED", "verified_snapshot_read_missing")
    assert _assess(_probe(verdict="BLOCKED", reason="x")) == ("BLOCKED", "provider_probe:x")
    assert _assess(_probe(), export_unchanged=None) == (
        "BLOCKED", "snapshot_integrity_or_active_status_unobserved"
    )
    assert _assess({"verdict": "PASS"}) == (
        "BLOCKED", "provider_probe_result_missing_or_invalid"
    )


def test_snapshot_options_require_bridge_and_unique_token(tmp_path):
    snapshot = tmp_path / "snap"
    snapshot.mkdir()
    (snapshot / "one.txt").write_text("token verify_aaaaaaaaaaaaaaaaaaaaaaaa\n", encoding="utf-8")
    (snapshot / "two.txt").write_text("other\n", encoding="utf-8")
    args = SimpleNamespace(
        snapshot_dir=str(snapshot), snapshot_file="one.txt",
        expect_token="verify_aaaaaaaaaaaaaaaaaaaaaaaa", mcp_bridge=True,
    )
    options = real_provider_probe._snapshot_options(args)
    assert options["target"] == "one.txt"
    assert set(options["files"]) == {"one.txt", "two.txt"}
    args.mcp_bridge = False
    with pytest.raises(ri.Blocked, match="snapshot_requires_mcp_bridge"):
        real_provider_probe._snapshot_options(args)
    args.mcp_bridge = True
    args.expect_token = "verify_bbbbbbbbbbbbbbbbbbbbbbbb"
    with pytest.raises(ri.Blocked, match="snapshot_token_not_unique_in_target"):
        real_provider_probe._snapshot_options(args)
    args.expect_token = "bad token"
    with pytest.raises(ri.Blocked, match="snapshot_token_invalid"):
        real_provider_probe._snapshot_options(args)


def test_validate_requires_explicit_allow_and_hashes():
    path = "/tmp/x"
    digest = "a" * 64
    args = SimpleNamespace(
        allow_real_r=False, **{
            f"{role}": path for role in real_r.ROLES
        }, **{f"{role}_sha256": digest for role in real_r.ROLES},
        probe_deadline=120, ctx_size=8192, threads=4, max_tokens=512,
    )
    with pytest.raises(ri.Blocked, match="explicit_allow_real_r_required"):
        real_r._validate(args)
    args.allow_real_r = True
    real_r._validate(args)
    args.probe_deadline = 120
    args.ctx_size = 64
    with pytest.raises(ri.Blocked, match="provider_profile_out_of_range"):
        real_r._validate(args)


def test_codex_probe_args_selects_codex_and_pins_ctx_size():
    from pathlib import Path

    args = SimpleNamespace(
        harness="codex", probe_deadline=150, ctx_size=8192, threads=4, max_tokens=512,
        codex="/codex", codex_sha256="d" * 64,
    )
    for role in real_r.real_codex_provider_probe.TARGETS:
        setattr(args, role, f"/{role}")
        setattr(args, role + "_sha256", "a" * 64)
    evidence = SimpleNamespace(path=Path("/evidence"))
    argv = real_r._probe_args(args, evidence, Path("/snapshot"), "verify_aaaaaaaaaaaaaaaaaaaaaaaa")
    assert real_r.real_codex_provider_probe.__name__ in argv
    assert "--empty-base-instructions" in argv and "--mcp-bridge" in argv
    assert argv[argv.index("--ctx-size") + 1] == "8192"
    assert argv[argv.index("--deadline-seconds") + 1] == "150"


def test_codex_validation_requires_codex_pin_and_8192_context():
    args = SimpleNamespace(
        allow_real_r=True, harness="codex", kernel="/kernel", cli="/cli",
        server="/server", model="/model", codex="/codex",
        probe_deadline=150, ctx_size=8192, threads=4, max_tokens=512,
    )
    for role in ("kernel", "cli", *real_r.real_codex_provider_probe.TARGETS):
        setattr(args, role + "_sha256", "a" * 64)
    real_r._validate(args)
    args.ctx_size = 4096
    with pytest.raises(ri.Blocked, match="provider_profile_out_of_range"):
        real_r._validate(args)


def test_opencode_version_accepts_installed_2_6_7():
    from tools.c1_equivalent import _isolated_provider_worker as worker

    for raw in (b"2.6.4\n", b"opencode v2.6.4\n", b"2.6.7\n", b"opencode v2.6.7\n"):
        assert worker.version_matches(raw)
    assert not worker.version_matches(b"opencode v2.6.8\n")
    assert not worker.version_matches(b"2.6.7 extra")
