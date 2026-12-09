"""F08 合成标定计划文档的契约测试（结构、行带、冻结向量与 BLOCKED 措辞）。"""

from __future__ import annotations

import re
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs/research/f08-synthetic-calibration-plan.md"
VECTORS = (
    "51d287e2be5135066c62e287945aa814e6613be95f75eda1a1eb6da6233f44b5",
    "1a6c79764f14f51b2230b55b96fb8033c96a09cbaabf82015bd6c57862f5eeb7",
    "b1c272cad7a2299906bc28ad39d2daa4e36de702bdefb9babd49d4fad5039405",
    "0d948a49619213b55201b563b0083d7d041e343b26d4e63810d40bef3a8df5d9",
    "455ec110aa6f17246348aa24e70cef6c755755bbf6bdff1a06b87b63594e63bd",
    "4025393c504b667fa1744b029433a878dd08683ce5903f1fd421516b7afb4f42",
    "c1febdc0d11d16bf9a4076694a37d36e5ee521cafb5b620659d32bdfe41ac38d",
    "5ee2b3d68ea292fe0c2ee9bedfed00c1a108d2eb7a01e07b98d56b4ba6be7a51",
)
SECTIONS = ("授权边界", "合成载荷集", "seccomp fence", "逐成员探针", "scope 与排空五条", "事件模式 ptrace", "pidfd 与回收", "身份类", "三写者")
SECTIONS += ("注入矩阵", "预算表", "Stage C", "停止条件", "自检项", "BLOCKED", "决策", "实现提示", "风险与备选")
TEXT = DOC.read_text(encoding="utf-8")
LINES = TEXT.splitlines()


def region(start: str, end: str) -> list[str]:
    first = next(index for index, line in enumerate(LINES) if line.startswith(start))
    last = next(index for index, line in enumerate(LINES) if line.startswith(end))
    return LINES[first:last]


def test_structure() -> None:
    assert 200 <= len(LINES) <= 460
    assert len(region("## 0.", "## 1.")) <= 40
    assert sum(line.startswith("## ") for line in LINES) == 20
    for name in SECTIONS:
        assert sum(line.startswith("## ") and name in line for line in LINES) == 1
    assert sum(bool(re.match(r"^\| \d+ \|", line)) for line in region("### 9.2", "### 9.3")) == 21
    assert sum(bool(re.match(r"^\| (1|2|3|4|5|6|7|8|9|10|12) \| (T:|F:)", line)) for line in region("### 10.5", "## 11.")) == 11
    assert sum(line.rstrip().endswith("| pending |") for line in region("## 11.", "## 12.")) == 12
    assert sum(bool(re.match(r"^\| G[0-3] \|", line)) for line in LINES) == 4
    assert sum(bool(re.match(r"^\| CP-[1-6] ", line)) for line in LINES) == 6


def test_vectors_and_wording() -> None:
    for value in VECTORS:
        assert value in TEXT
    for tag in ("molt-f08-seal-v1", "molt-f08-chain-v1", "17 字节", "18 字节", "N_file ≥ 2", "seal-only", "Stage B BLOCKED", "执行未授权"):
        assert tag in TEXT
    for banned in ("验收通过", "已通过", "已验收", "exhaustive"):
        assert banned not in TEXT
