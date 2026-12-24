"""Offline tests for bounded snapshot capture passed to the isolated probe."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tools.c1_equivalent import snapshot_input


def test_worker_input_accepts_valid_tree_and_enforces_limits():
    data = snapshot_input.worker_input({"a.txt": "alpha\n", "sub/b.txt": "beta"}, "sub/b.txt")
    assert data == {"files": {"a.txt": "alpha\n", "sub/b.txt": "beta"}, "target": "sub/b.txt"}
    with pytest.raises(ValueError, match="snapshot_relative_path_invalid"):
        snapshot_input.worker_input({"a.txt": "x"}, "../a.txt")
    with pytest.raises(ValueError, match="snapshot_file_directory_conflict"):
        snapshot_input.worker_input({"a": "x", "a/b.txt": "y"}, "a/b.txt")
    with pytest.raises(ValueError, match="snapshot_file_size_exceeded"):
        snapshot_input.worker_input({"a.txt": "x" * (snapshot_input.MAX_FILE_BYTES + 1)}, "a.txt")
    with pytest.raises(ValueError, match="snapshot_files_or_target_invalid"):
        snapshot_input.worker_input({"a.txt": "x"}, "missing.txt")


def test_capture_reads_tree_without_following_symlinks(tmp_path: Path):
    root = tmp_path / "snap"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("alpha\n", encoding="utf-8")
    (root / "sub/b.txt").write_text("beta\n", encoding="utf-8")
    files, identities = snapshot_input.capture(root)
    assert files == {"a.txt": "alpha\n", "sub/b.txt": "beta\n"}
    assert {".", "a.txt", "sub", "sub/b.txt"} <= set(identities)
    os.symlink("a.txt", root / "link.txt")
    with pytest.raises(ValueError, match="snapshot_symlink_hardlink_or_special_file"):
        snapshot_input.capture(root)


def test_capture_rejects_non_utf8_and_oversized_files(tmp_path: Path):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "a.txt").write_bytes(b"\xff\xfe")
    with pytest.raises(UnicodeDecodeError):
        snapshot_input.capture(bad)
    big = tmp_path / "big"
    big.mkdir()
    (big / "a.txt").write_text("x" * (snapshot_input.MAX_FILE_BYTES + 1), encoding="utf-8")
    with pytest.raises(ValueError, match="snapshot_tree_size_exceeded"):
        snapshot_input.capture(big)
