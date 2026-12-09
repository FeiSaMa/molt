"""Structure-only checks for the F07-P/B2 cross-domain probe document.

No runtime assertions: this test never creates a namespace, spawns a process or reads evidence
files. It only checks that the document keeps the agreed shape and never states a verdict
without pointing at the evidence that produced it.
"""

import re
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs" / "research" / "f07-b2-cross-domain-probe.md"
TEXT = DOC.read_text(encoding="utf-8")
LINES = TEXT.splitlines()

HEADINGS = ("1. Status and scope", "2. Competing mechanisms", "3. Topology and construction",
            "4. Assumptions and falsification", "5. Reproducible process", "6. Results and the D1-D8 evidence map",
            "7. Failure cases", "8. Resources and permissions", "9. Remaining unknowns", "10. Non-claims")
STEP = re.compile(r"\bP[0-9][a-z]?\s*=\s*(?:PASS|FAIL|INCONCLUSIVE|BLOCKED)")
TABLE_ROW = re.compile(r"^\|\s*P[0-9]")
B2 = re.compile(r"B2-(?:PASS|FAIL|UNDECIDED)\b")


def test_section_headings():
    for heading in HEADINGS:
        assert f"## {heading}" in TEXT, heading


def test_mechanism_rows():
    for mechanism in ("M-A", "M-B", "M-C", "M-D"):
        assert any(ln.startswith("| ") and mechanism in ln for ln in LINES), mechanism


def test_decisions_present():
    for decision in ("D1", "D2", "D3", "D4", "D5", "D6", "D7", "D8"):
        assert re.search(rf"\b{decision}\b", TEXT), decision


def test_verdict_vocabulary():
    for verdict in ("PASS", "FAIL", "INCONCLUSIVE", "BLOCKED"):
        assert verdict in TEXT, verdict


def test_rule_and_class_counts():
    assert "972" in TEXT and "R1-R13" in TEXT and "T1-T14" in TEXT and "W2-UNDECIDED" in TEXT


def test_claims_cite_evidence():
    for line in LINES:
        if STEP.search(line) or TABLE_ROW.search(line) or B2.search(line):
            assert "out/" in line or "total-972" in line, line


def test_length_window():
    assert 200 <= len(LINES) <= 260, len(LINES)
