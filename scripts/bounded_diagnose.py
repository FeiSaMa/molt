"""Offline read-only diagnostics for retained fixed-task responses.

Never mutates Run state, never accepts a response, and never relaxes validation.
"""

import argparse
import json
import os
import stat
from pathlib import Path

from molt.bounded_run import _require
from molt.bounded_wire import VALIDATOR_VERSION, decode, diagnose_response


def _read_private(path: Path, limit: int) -> bytes:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as handle:
        info = os.fstat(handle.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
        _require(stat.S_IMODE(info.st_mode) == 0o600)
        _require(os.geteuid() == 0 or info.st_uid == os.geteuid())
        data = handle.read(limit + 1)
    _require(len(data) <= limit)
    return data


def read_retained_response(path: Path) -> bytes:
    data = _read_private(path, 16400)
    text = decode(data, limit=16400)
    _require(isinstance(text, str))
    try:
        return bytes.fromhex(text)
    except ValueError:
        raise ValueError("invalid retained response encoding") from None


def read_recorded_metadata(path: Path) -> dict:
    data = _read_private(path, 4096)
    meta = decode(data, limit=4096)
    _require(type(meta) is dict)
    return meta


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("response", type=Path)
    parser.add_argument("--metadata", type=Path)
    args = parser.parse_args(argv)
    try:
        raw = read_retained_response(args.response)
        metadata_path = args.metadata
        if metadata_path is None and args.response.name == "response-rejected":
            candidate = args.response.with_name("diagnostic")
            if candidate.exists():
                metadata_path = candidate
        recorded = read_recorded_metadata(metadata_path) if metadata_path else None
        result = diagnose_response(raw)
    except (OSError, ValueError):
        print(json.dumps({"error": "unable_to_read_diagnostic_input"}, separators=(",", ":")))
        return 2
    output = dict(
        validator_version=VALIDATOR_VERSION,
        recorded_validator_version=(recorded or {}).get("validator_version"),
        validator_version_match=(recorded is None)
        or recorded.get("validator_version") == VALIDATOR_VERSION,
        recorded=recorded,
        diagnostic=result,
    )
    print(json.dumps(output, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
