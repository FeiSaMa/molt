"""F04 执行观察器重设计文档的契约测试（结构、词表与残余计数）。"""

from __future__ import annotations

from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs/research/execution-observer-redesign.md"
SECTIONS = ("范围与术语", "失败分析", "候选机制矩阵", "选定架构", "三写者", "watchdog 与完成谓词", "丢失检测", "权限与主机前置", "残余", "标定预算", "原型范围", "下一步")


def _text() -> str:
    return DOC.read_text(encoding="utf-8")


def test_sections_present_once_and_line_band() -> None:
    lines = _text().splitlines()
    assert 380 <= len(lines) <= 500
    for name in SECTIONS:
        assert len([line for line in lines if line.startswith("## ") and name in line]) == 1


def test_required_tables_are_complete() -> None:
    text = _text()
    for index in range(1, 8):
        assert f"| ID-{index} " in text
    for member in ("U1", "U2", "U3", "A1", "A2", "A3", "A4", "A5"):
        assert f"| {member} |" in text
    for index in range(1, 13):
        assert f"| R{index} |" in text
    for index in range(1, 7):
        assert f"CP-{index} " in text
    assert "| ID-8 " not in text and "| R13 |" not in text


def test_candidate_matrix_has_six_plus_hybrid_rows() -> None:
    rows = [
        line
        for line in _text().splitlines()
        if line.startswith("|") and "---" not in line and line.count("|") == 12
    ]
    assert len(rows) == 8  # 表头 + 6 个候选 + 结论行
    assert sum("选定 hybrid" in row for row in rows) == 1


def test_no_unqualified_closure_or_acceptance_claims() -> None:
    text = _text()
    assert "exhaustive" not in text
    assert "逐访问清单" not in text
    assert "验收通过" not in text
