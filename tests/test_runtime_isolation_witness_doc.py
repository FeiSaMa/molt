"""F07 contract: structure, anchors and non-claims of the isolation architecture doc."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/research/runtime-isolation-witness-architecture.md"
TEXT = DOC.read_text(encoding="utf-8")
SECTIONS = ("Status and non-claims|Defects, with anchors|Trust model and non-goals|"
            "Domains and fixed edges|Identity model|Witness|Watchdog and closure|"
            "Mechanism comparison|Lifecycle and race analysis|Evidence format|"
            "Fault matrix|Prototype plan|Open items and BLOCKED").split("|")
COLUMNS = "capability identity race observer-death privilege portability evidence".split()
ANCHORS = (
    ("adapters/codex/l3/local_model.py", 'ident["namespaces"]["net"] == own["net"]'),
    ("adapters/l3_support/sandbox.py", "--unshare-pid"),
    ("adapters/codex/l3/wire_admission.py", "two snapshots are not continuity"),
    ("docs/operations/l3-observer-requirements.md", "OFD"),
    ("docs/operations/harness-adapters.md", "unshare -Urn"),
    ("docs/operations/codex-adapter-v0.md", "launcher-loss"),
)
BANNED = re.compile(r"effectively isolated|verified isolation|proven isolated"
                    r"|zero provider traffic|tamper-proof|isolation works", re.I)
NEGATED = re.compile(r"\b(not|never|no)\b", re.I)


def _rows(prefix: str) -> list[list[str]]:
    lines = (line for line in TEXT.splitlines() if line.startswith("|"))
    cells = ([cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines)
    return [row for row in cells if re.fullmatch(prefix + r"\d+", row[0])]


def test_sections_present_in_order() -> None:
    positions = [TEXT.find(f"## {n}. {name}") for n, name in enumerate(SECTIONS, 1)]
    assert all(position >= 0 for position in positions), "missing required section"
    assert positions == sorted(positions), "sections out of order"


def test_mechanism_rows_are_seven_and_complete() -> None:
    header = next(line for line in TEXT.splitlines() if "| capability |" in line)
    assert all(f"| {column} |" in header for column in COLUMNS)
    rows = _rows("M")
    assert [row[0] for row in rows] == [f"M{n}" for n in range(1, 8)]
    for row in rows:
        assert len(row) == 8 and row[5] and row[7], row[0]
        assert re.search(r"\[(obs|doc|intent|unv)\]", row[7]), row[0]


def test_fault_matrix_is_twelve_rows() -> None:
    rows = _rows("F")
    assert [row[0] for row in rows] == [f"F{n}" for n in range(1, 13)]
    for row in rows:
        assert len(row) == 6 and row[5], row[0]
        assert set(re.split(r"[\s/+]+", row[3])) <= {"witness", "watchdog", "closure", "seal"}
        assert re.fullmatch(r"(abort|deny|BLOCKED|pass).*", row[4]), row[0]


def test_non_claims_anchors_and_no_overclaim() -> None:
    flat = " ".join(TEXT.split())
    for claim in ("not evidence of effective isolation", "does not change F03", "N-1",
                  "N-5", "design record only", "unknown is not zero"):
        assert claim.lower() in flat.lower(), claim
    assert len(re.findall(r"^- C\d ", TEXT, re.M)) >= 7
    assert all(label in flat for label in ("W1", "W5", "B1", "B4"))
    for relative, token in ANCHORS:
        assert token in (ROOT / relative).read_text(encoding="utf-8"), relative
    for number, line in enumerate(TEXT.splitlines(), 1):
        assert not (BANNED.search(line) and not NEGATED.search(line)), f"line {number}"
