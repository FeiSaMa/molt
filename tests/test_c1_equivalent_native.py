"""Native C1-IA/1 suite placeholder.

Opt-in via MOLT_C1_EQUIV_NATIVE=1; P1 has no native isolation or real harness
execution, so this test always skips and never fakes a pass.
"""

from __future__ import annotations

import os

import pytest


def test_c1_equivalent_native():
    if os.environ.get("MOLT_C1_EQUIV_NATIVE") != "1":
        pytest.skip("native C1-IA/1 suite is opt-in (MOLT_C1_EQUIV_NATIVE=1)")
    pytest.skip("native P1 not implemented")
