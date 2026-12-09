"""Structure-only checks for the F07 x F08 cross-review document.

No runtime assertions: this test runs no probe, reads no evidence directory and makes no design
claim. It checks shape, off-branch F08 citation, and that no F08 runtime item is above NOT_RUN.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/research/runtime-isolation-observer-cross-review.md"
TEXT = DOC.read_text(encoding="utf-8")
LINES = TEXT.splitlines()

SECTIONS = (
    "Status, scope and non-authorization",
    "Evidence inventory and method",
    "Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7",
    "Status table",
    "Undecidable with current evidence",
    "Non-claims",
)
ALLOWED = {"DESIGN_VERIFIED", "OFFLINE_PROTOTYPE_VERIFIED", "SYNTHETIC_CALIBRATION_VERIFIED",
           "LIVE_RUNTIME_VERIFIED", "NOT_RUN", "BLOCKED", "PARTIAL"}


def test_length_and_sections() -> None:
    assert 150 <= len(LINES) <= 260, len(LINES)
    positions = [TEXT.find(f"## {n}. {name}") for n, name in enumerate(SECTIONS, 1)]
    assert all(position >= 0 for position in positions), "missing required section"
    assert positions == sorted(positions), "sections out of order"


def test_status_table_values() -> None:
    lines = [line for line in LINES if line.startswith("| ") and line.count("|") == 6]
    rows = [line for line in lines if line.split("|")[1].strip() != "dimension"]
    assert len(rows) == 13, len(rows)
    for row in rows:
        cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
        assert cells[1] in ALLOWED and cells[2] in ALLOWED and cells[3] in ALLOWED, row
        assert cells[2] == "NOT_RUN", f"F08 runtime promoted: {row}"


def test_off_branch_citation_and_no_overclaim() -> None:
    flat = " ".join(TEXT.split())
    assert flat.count("feat/m3-offline-receiver` @`bcd62bd") >= 2
    assert "does not authorize integration" in flat
    assert "undecidable with current evidence" in flat
    for phrase in ("integration ready", "F03 ready", "D5 complete", "closure achieved"):
        assert phrase.lower() not in flat.lower(), phrase
