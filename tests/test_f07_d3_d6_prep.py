"""Prepared D3/D6 namespace-lab procedures; never run as ordinary unit tests."""

import os

import pytest

LAB_ENABLED = os.environ.get("MOLT_F07_NAMESPACE_LAB") == "1"


@pytest.mark.skipif(not LAB_ENABLED, reason="requires separately authorized namespace lab")
def test_d3_loopback_userns_variants():
    """Procedure (not executed here): compare baseline M-C PASS-relay with three separately recorded branches: plain bwrap --unshare-net (no implication of role CAP_NET_ADMIN in the original userns), bwrap --unshare-net --cap-add CAP_NET_ADMIN (record exact capability-bearing userns), and nested unshare -Urn (record capability relative to the nested userns). Preserve role identity and raw loopback stage/errno; cap-empty/NNP role lo-down must remain denied. Expected observable: capability availability and successful mutation belong only to the measured process/userns combination; relay capability is never attributed to role. Missing identity/readout or failed negative control is INCONCLUSIVE."""
    pytest.fail("D3 procedure is intentionally not implemented or executed in this preparation-only change")


@pytest.mark.skipif(not LAB_ENABLED, reason="requires separately authorized namespace lab")
def test_d6_unprivileged_peer_policy_denial():
    """Procedure (not executed here): from N0, connect an unprivileged synthetic peer to the witness-owned AF_UNIX path. Positive control: declared relay is accepted. Negative control: mismatched identity is denied by policy, with operation stage, raw errno if any, and decision preserved. Contract is DENIED, not a fixed errno. open(ns/net)=EACCES(13) is stage=open, not a setns test; record setns errno only if setns actually ran. Missing attribution/stage or transport-only failure is INCONCLUSIVE."""
    pytest.fail("D6 procedure is intentionally not implemented or executed in this preparation-only change")
