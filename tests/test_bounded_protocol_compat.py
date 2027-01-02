import json
from pathlib import Path

import pytest

from molt import bounded_wire as wire


def test_safety_tokens_zero_fixture_accepted_and_roundtrips():
    raw = (Path(__file__).parent / "fixtures/p2-4/completion-safety-usage.json").read_bytes()
    content, meta = wire.completion(raw)
    assert content == b"[-1,0,2,4,4]"
    assert meta["usage"]["completion_tokens_details"] == {"reasoning_tokens": 0, "safety_tokens": 0}
    assert wire.from_sse(wire.to_sse(raw)) == (content, meta)
    diag = wire.diagnose_response(raw)
    assert diag["valid"] is True and diag["first_rejection"] is None


def test_original_fixture_without_safety_tokens_still_accepted():
    raw = (Path(__file__).parent / "fixtures/p2-4/completion.json").read_bytes()
    assert wire.completion(raw)[0] == b"[-1,0,2,4,4]"


@pytest.mark.parametrize(
    "details",
    [
        None,
        [],
        {},
        {"safety_tokens": 0},
        {"reasoning_tokens": 1},
        {"reasoning_tokens": -1},
        {"reasoning_tokens": True},
        {"reasoning_tokens": 0.0},
        {"reasoning_tokens": "0"},
        {"reasoning_tokens": 0, "safety_tokens": 1},
        {"reasoning_tokens": 0, "safety_tokens": -1},
        {"reasoning_tokens": 0, "safety_tokens": True},
        {"reasoning_tokens": 0, "safety_tokens": 0.0},
        {"reasoning_tokens": 0, "safety_tokens": "0"},
        {"reasoning_tokens": 0, "safety_tokens": None},
        {"reasoning_tokens": 0, "safety_tokens": 0, "extra": 0},
    ],
)
def test_bad_completion_tokens_details_still_rejected(details):
    obj = json.loads((Path(__file__).parent / "fixtures/p2-4/completion-safety-usage.json").read_text())
    obj["usage"]["completion_tokens_details"] = details
    with pytest.raises(wire.ValidationFailure) as exc:
        wire.completion(json.dumps(obj).encode())
    assert exc.value.reason is wire.RejectionCode.COMPLETION_COMPLETION_DETAILS_INVALID
