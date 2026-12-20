"""Offline verifier for C1-IA/1 evidence packages.

Usage: python -m tools.c1_equivalent.verify EVIDENCE_DIR [--out PATH]
       [--expect-manifest-sha256 HEX]

Exits 0 only for a complete, explicitly synthetic package whose rows and raw
references are internally consistent (verifier test fixture). Real native
packages without P1 isolation support are BLOCKED (3). Observed violations
are FAIL (1). The verifier never runs a harness, never touches the network
and never writes outside --out.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .gate import EXIT, SCHEMA_ID, evaluate

MANIFEST = "manifest.json"
EVENTS = "events.jsonl"
RESULTS = "results.json"


class ParseGap(ValueError):
    """Raised when a package file is malformed or duplicated-key JSON."""


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ParseGap("duplicate_key")
    return obj


def _parse_json(raw: bytes, label: str) -> object:
    try:
        text = raw.decode("utf-8")
        return json.loads(text, object_pairs_hook=_unique_keys)
    except ParseGap:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ParseGap(f"parse:{label}") from exc


def _read_package_file(root: Path, name: str, gaps: list[str]) -> bytes | None:
    path = root / name
    if path.is_symlink():
        gaps.append(f"symlink:{name}")
        return None
    if not path.is_file():
        gaps.append(f"missing:{name}")
        return None
    try:
        return path.read_bytes()
    except OSError:
        gaps.append(f"io:{name}")
        return None


def verify(root: Path, expect_manifest_sha256: str | None = None) -> dict:
    root = Path(root)
    gaps: list[str] = []
    failures: list[str] = []

    raw_manifest = _read_package_file(root, MANIFEST, gaps)
    if raw_manifest is None:
        return _blocked_report(gaps, failures)
    if expect_manifest_sha256 is not None:
        if hashlib.sha256(raw_manifest).hexdigest() != expect_manifest_sha256:
            gaps.append("manifest_pin_mismatch")
    try:
        manifest = _parse_json(raw_manifest, "manifest")
    except ParseGap as exc:
        gaps.append(str(exc))
        return _blocked_report(gaps, failures)

    events: object = []
    raw_events = _read_package_file(root, EVENTS, gaps)
    if raw_events is not None:
        parsed_events: list[object] = []
        try:
            text = raw_events.decode("utf-8")
        except UnicodeDecodeError:
            gaps.append("parse:events")
            text = ""
        for lineno, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                gaps.append(f"empty_event_line:{lineno}")
                continue
            try:
                parsed_events.append(
                    json.loads(line, object_pairs_hook=_unique_keys)
                )
            except ParseGap:
                gaps.append(f"duplicate_key:events:{lineno}")
            except json.JSONDecodeError:
                gaps.append(f"parse:events:{lineno}")
        events = parsed_events

    results: object = None
    raw_results = _read_package_file(root, RESULTS, gaps)
    if raw_results is not None:
        try:
            results = _parse_json(raw_results, "results")
        except ParseGap as exc:
            gaps.append(str(exc))

    report = evaluate(manifest, events, results, root / "raw", gaps)
    if failures:
        report["failures"].extend(failures)
    return report


def _blocked_report(gaps: list[str], failures: list[str]) -> dict:
    return {
        "schema": SCHEMA_ID,
        "verdict": "FAIL" if failures else "BLOCKED",
        "failures": failures,
        "gaps": list(dict.fromkeys(gaps)),
        "refs": {},
        "exit_code": EXIT["FAIL"] if failures else EXIT["BLOCKED"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="C1-IA/1 evidence package directory")
    parser.add_argument("--out", type=Path, help="write JSON report to new file")
    parser.add_argument(
        "--expect-manifest-sha256",
        help="independently pinned manifest.json digest",
    )
    args = parser.parse_args(argv)
    report = verify(args.evidence, args.expect_manifest_sha256)
    text = json.dumps(report, sort_keys=True, indent=2) + "\n"
    if args.out:
        try:
            with args.out.open("x", encoding="utf-8") as output:
                output.write(text)
        except OSError as exc:
            parser.error(str(exc))
    else:
        sys.stdout.write(text)
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
