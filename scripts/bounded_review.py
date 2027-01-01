"""Read-only verification against a separately retained SHA-256."""

import argparse
import json
from pathlib import Path

from molt.bounded_custody import verify_copy


def review_bundle(manifest, anchor, report):
    from molt.bounded_run import _encode, _require
    from molt.core.hash import sha256_bytes
    from scripts.verify_bounded_execution_mock import review_export

    saved = verify_copy(manifest, anchor)
    _require(report["manifest_sha256"] == anchor and review_export(report))
    decision = report["evidence"]["approved"]["approval"]
    _require(saved["approval"] == sha256_bytes(_encode(decision)))
    _require(saved["observation"]["reference"] == "report#/upstream")
    _require(report["revoked_replay_denied"] and saved["revocation"])
    _require(saved["observation"]["hashes"] == report["upstream"])
    _require(saved["dispatch"] == report["coordinator"]["dispatch"])
    _require(saved["status"] == report["recovery"]["status"])
    for field, digest in saved["coordinator"].items():
        _require(report["coordinator"][field] == digest)
    _require(saved["coordinator"]["events"] == report["coordinator"]["events"])
    _require(set(saved["stages"]) == set(report["evidence"]))
    for stage, entry in saved["stages"].items():
        data = _encode(report["evidence"][stage]) + b"\n"
        _require(entry == dict(size=len(data), sha256=sha256_bytes(data)))
    return saved


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("anchor")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.report:
        from molt.bounded_run import _file
        from molt.bounded_wire import decode

        result = review_bundle(
            args.manifest,
            args.anchor,
            decode(_file(args.report, 65536, private=True), limit=65536),
        )
    else:
        result = verify_copy(args.manifest, args.anchor)
    print(json.dumps(result))
