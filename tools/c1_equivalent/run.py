"""C1-IA/1 run entry skeleton.

P1 does not execute a real harness, does not enter an isolation namespace and
does not collect native evidence. It always exits 3 (BLOCKED) with an explicit
reason so callers cannot mistake the skeleton for a successful run.
"""

from __future__ import annotations

import argparse
import json
import sys

from .gate import EXIT, SCHEMA_ID
from .isolation import P1_DETAIL, P1_GAP, status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--evidence-dir",
        help="reserved for the future collector; ignored in P1",
    )
    parser.parse_args(argv)
    report = {
        "schema": SCHEMA_ID,
        "verdict": "BLOCKED",
        "failures": [],
        "gaps": [P1_GAP],
        "detail": P1_DETAIL,
        "isolation": status(),
        "exit_code": EXIT["BLOCKED"],
    }
    sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    sys.stderr.write(f"BLOCKED: {P1_DETAIL}\n")
    return EXIT["BLOCKED"]


if __name__ == "__main__":
    raise SystemExit(main())
