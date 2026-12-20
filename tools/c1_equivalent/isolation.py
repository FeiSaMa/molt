"""P1 isolation skeleton. No namespace, netns, root or BPF isolation is run."""

from __future__ import annotations

P1_GAP = "native_isolation_not_implemented_in_p1"
P1_DETAIL = "native isolation execution not implemented in P1"


def status() -> dict:
    """Report the fail-closed isolation state without probing the host."""

    return {
        "implemented": False,
        "verdict": "BLOCKED",
        "exit_code": 3,
        "gaps": [P1_GAP],
        "detail": P1_DETAIL,
    }


def require_isolation() -> dict:
    """Return BLOCKED unconditionally in P1; never claims an isolated run."""

    return status()
