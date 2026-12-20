"""P1 offline skeleton for C1-IA/1 isolation-attested native evidence.

An independent package (not part of schemas/v1). P1 implements only the
evidence format, collector helpers, fail-closed gate and offline verifier.
Native isolation, real harness execution, local inference and the formal
matrix are deliberately not implemented.
"""

from __future__ import annotations

SCHEMA_ID = "C1-IA/1"
SCHEMA_VERSION = 1

__all__ = ["SCHEMA_ID", "SCHEMA_VERSION"]
