"""Contract for the synthetic missing-expect_head diagnostic."""

import json

from adapters.c1_equivalent import bridge

MAX_PROPOSAL_BYTES = 4096
FINAL = "Submission rejected: missing input."
ERROR = {
    "code": -32602,
    "message": "submit_request arguments incomplete",
    "data": {"code": "invalid_args"},
}


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def validate(proposal, *, root=None):
    """Accept exactly one missing field, with every supplied field canonical."""
    if type(proposal) is not dict or proposal.keys() != {"request_id", "branch", "expect_generation", "files"}:
        raise ValueError("e1_requires_only_expect_head_missing")
    try:
        raw = encode(proposal)
        if len(raw) > MAX_PROPOSAL_BYTES:
            raise ValueError("e1_proposal_too_large")
        if type(proposal["files"]) is not list or not proposal["files"]:
            raise ValueError("e1_requires_nonempty_files")
        # Validate the other fields on a copy. The probe sends only the original.
        complete = dict(proposal, expect_head="0" * 64)
        if encode(bridge.validate_args("submit_request", complete, root=root)) != encode(complete):
            raise ValueError("e1_noncanonical_proposal")
    except (bridge.BridgeError, TypeError, RecursionError) as exc:
        raise ValueError("e1_malformed_proposal") from exc
    return proposal
