"""C1-IA/1 offline adapter skeleton: protocol, bridge and claims only.

This package is intentionally pure: no molt imports, no network modules, no
transport implementation. All I/O is injected by the caller. It is a P3
preparation skeleton and is not native evidence; C-1 remains unmet.
"""

from __future__ import annotations

PACKAGE = "c1_equivalent"
SKELETON_PHASE = "P3-pre"
__all__ = ["PACKAGE", "SKELETON_PHASE"]
