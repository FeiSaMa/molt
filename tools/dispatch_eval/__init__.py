"""M6/M7 pre-research prototype: deterministic dispatch-policy evaluation.

This package only validates task/policy definitions and aggregates recorded
observations.  It does not call models, providers or the network, and it is
not an M6/M7 acceptance or real-experiment evidence artifact.
"""

from .evaluator import evaluate, render_markdown
from .loader import (
    ValidationError,
    load_observations,
    load_policies,
    load_suite,
    validate_pair,
)

__all__ = [
    "ValidationError",
    "evaluate",
    "load_observations",
    "load_policies",
    "load_suite",
    "render_markdown",
    "validate_pair",
]
