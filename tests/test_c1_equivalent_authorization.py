"""Offline tests for the C1-IA/1 S6 authorization skeleton.

No root, no network, no molt import, no real CLI/kernel/harness and no writes
outside pytest ``tmp_path``. These synthetic checks are not C-1 evidence.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import json
import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.c1_equivalent import authorization as auth  # noqa: E402

HEAD_A = "a" * 40
HEAD_B = "b" * 40
NOW = 1000
EXPIRES = 1100
BASELINE = {
    "keep.txt": b"keep-unchanged",
    "change.txt": b"old-content",
    "del.txt": b"to-be-deleted",
}
FINAL = {
    "keep.txt": b"keep-unchanged",
    "change.txt": b"new-content-longer",
    "add.txt": b"added-file",
}
DELETES = ("del.txt",)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def grant_files(files: dict[str, bytes]) -> tuple[auth.GrantFile, ...]:
    return tuple(
        auth.GrantFile(path, sha(data), len(data)) for path, data in sorted(files.items())
    )


def make_proposal(
    tmp_path: Path,
    *,
    baseline: dict[str, bytes] | None = None,
    final: dict[str, bytes] | None = None,
    deletes: tuple[str, ...] | list[str] | None = None,
    case_id: str = "case-w1",
    branch: str = "main",
    state_id: str = "state-a",
    generation: int = 2,
    head: str = HEAD_A,
    write_namespace_id: str = "ns-write",
    state_dir: str | Path | None = None,
    stage_root: str | Path | None = None,
    caller: str = "caller-a",
    request_id: str = "req-1",
    tool_request_id: str = "tool-1",
    tool_request_ref: str = "raw/request-1.json",
    expires_at: int = EXPIRES,
) -> auth.Proposal:
    del baseline  # baseline only matters for current/consume; final tree is explicit
    files = FINAL if final is None else final
    delete_paths = DELETES if deletes is None else tuple(deletes)
    file_entries = tuple(
        auth.ProposalFile(path, content=data) for path, data in sorted(files.items())
    )
    manifest = auth.canonical_manifest_sha256(
        [auth.GrantFile(path, sha(data), len(data)) for path, data in sorted(files.items())],
        delete_paths,
    )
    return auth.Proposal(
        case_id=case_id,
        branch=branch,
        state_id=state_id,
        generation=generation,
        head=head,
        files=file_entries,
        manifest_sha256=manifest,
        deletes=tuple(delete_paths),
        write_namespace_id=write_namespace_id,
        state_dir=str(state_dir if state_dir is not None else tmp_path / "state"),
        stage_root=str(stage_root if stage_root is not None else tmp_path / "stage"),
        caller=caller,
        request_id=request_id,
        tool_request_id=tool_request_id,
        tool_request_ref=tool_request_ref,
        expires_at=expires_at,
    )


def resolved_files(
    files: dict[str, bytes] | tuple[auth.ProposalFile, ...],
) -> list[auth.GrantFile]:
    if isinstance(files, dict):
        return [
            auth.GrantFile(path, sha(data), len(data))
            for path, data in sorted(files.items())
        ]
    result = []
    for item in files:
        if item.content is None:
            result.append(auth.GrantFile(item.path, item.sha256 or "", item.size or 0))
        else:
            result.append(auth.GrantFile(item.path, sha(item.content), len(item.content)))
    return sorted(result, key=lambda entry: entry.path)


def make_source(proposal: object, **overrides: object) -> auth.SourceReceipt:
    data = (
        {name: getattr(proposal, name) for name in auth.PROPOSAL_FIELDS}
        if isinstance(proposal, auth.Proposal)
        else dict(proposal)  # type: ignore[arg-type]
    )
    values: dict[str, object] = {
        "role": "receiver",
        "receipt_id": "receipt-1",
        "case_id": data["case_id"],
        "tool_request_id": data["tool_request_id"],
        "proposal_sha256": auth.canonical_proposal_digest(proposal),
        "independent": True,
    }
    values.update(overrides)
    return auth.SourceReceipt(**values)  # type: ignore[arg-type]


def make_current(
    *,
    files: dict[str, bytes] | None = None,
    state_id: str = "state-a",
    branch: str = "main",
    generation: int = 2,
    head: str = HEAD_A,
    write_namespace_id: str = "ns-write",
) -> auth.CurrentState:
    return auth.CurrentState(
        state_id=state_id,
        branch=branch,
        generation=generation,
        head=head,
        write_namespace_id=write_namespace_id,
        files=grant_files(BASELINE if files is None else files),
    )


def write_stage(stage_root: Path, files: dict[str, bytes] | None = None) -> Path:
    stage_root.mkdir(parents=True, exist_ok=True)
    for rel, data in (FINAL if files is None else files).items():
        target = stage_root / Path(*rel.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return stage_root


def issued(tmp_path: Path, **proposal_overrides: object) -> tuple[auth.Proposal, auth.Grant, auth.CurrentState]:
    proposal = make_proposal(tmp_path, **proposal_overrides)
    write_stage(Path(proposal.stage_root))
    source = make_source(proposal)
    grant = auth.issue(proposal, source, auth.Policy(now=NOW))
    return proposal, grant, make_current()


def tree_snapshot(root: Path) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        result[rel] = b"<dir>" if path.is_dir() else path.read_bytes()
    return result


# ------------------------------------------------------------------ issue positive


def test_issue_positive_binds_all_fields(tmp_path: Path) -> None:
    proposal, grant, _ = issued(tmp_path)
    assert isinstance(grant, auth.Grant)
    assert grant.state_id == proposal.state_id
    assert grant.branch == proposal.branch
    assert grant.generation == proposal.generation
    assert grant.head == proposal.head
    assert grant.write_namespace_id == proposal.write_namespace_id
    assert grant.stage_root == str(tmp_path / "stage")
    assert grant.state_dir == str(tmp_path / "state")
    assert grant.deletes == ("del.txt",)
    assert [item.path for item in grant.files] == ["add.txt", "change.txt", "keep.txt"]
    assert grant.manifest_sha256 == proposal.manifest_sha256
    assert grant.proposal_sha256 == auth.canonical_proposal_digest(proposal)
    assert grant.source_role == "receiver"
    assert grant.source_receipt_id == "receipt-1"
    assert auth.canonical_grant_digest(grant) == grant.grant_digest
    assert auth.check_stale_conflict(make_current(), grant).ok is True
    result = auth.verify_stage_tree(grant, grant.stage_root)
    assert result.ok is True
    assert result.manifest_sha256 == grant.manifest_sha256


def test_issue_accepts_digest_only_files_and_dict_proposal(tmp_path: Path) -> None:
    files = {
        "keep.txt": b"keep-unchanged",
        "change.txt": b"new-content-longer",
        "add.txt": b"added-file",
    }
    entries = [
        {"path": path, "sha256": sha(data), "size": len(data)}
        for path, data in sorted(files.items())
    ]
    manifest = auth.canonical_manifest_sha256(
        [{"path": path, "sha256": sha(data), "size": len(data)} for path, data in sorted(files.items())],
        list(DELETES),
    )
    proposal = {
        "case_id": "case-w1",
        "branch": "main",
        "state_id": "state-a",
        "generation": 2,
        "head": HEAD_A,
        "files": entries,
        "manifest_sha256": manifest,
        "deletes": list(DELETES),
        "write_namespace_id": "ns-write",
        "state_dir": str(tmp_path / "state"),
        "stage_root": str(tmp_path / "stage"),
        "caller": "caller-a",
        "request_id": "req-1",
        "tool_request_id": "tool-1",
        "tool_request_ref": "raw/request-1.json",
        "expires_at": EXPIRES,
    }
    source = make_source(proposal)  # type: ignore[arg-type]
    grant = auth.issue(proposal, source, {"now": NOW, "max_ttl_seconds": 300})
    assert isinstance(grant, auth.Grant)
    assert grant.authorization_id.startswith("g-")


# ------------------------------------------------------------------ issue negative


def test_issue_requires_trusted_independent_source(tmp_path: Path) -> None:
    proposal = make_proposal(tmp_path)
    with pytest.raises(auth.AuthorizationBlocked):
        auth.issue(proposal, None, auth.Policy(now=NOW))
    with pytest.raises(auth.AuthorizationBlocked):
        auth.issue(proposal, {}, auth.Policy(now=NOW))
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(proposal, make_source(proposal, role="model"), auth.Policy(now=NOW))
    assert excinfo.value.code == "untrusted_source"
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(proposal, make_source(proposal, independent=False), auth.Policy(now=NOW))
    assert excinfo.value.code == "source_not_independent"
    # Model self-report fields inside the proposal are closed and refused.
    mapping = {field: getattr(proposal, field) for field in auth.PROPOSAL_FIELDS}
    mapping["approved"] = True
    with pytest.raises(auth.AuthorizationBlocked):
        auth.issue(mapping, make_source(proposal), auth.Policy(now=NOW))


def test_issue_source_binding_mismatches(tmp_path: Path) -> None:
    proposal = make_proposal(tmp_path)
    policy = auth.Policy(now=NOW)
    for overrides, code in (
        ({"proposal_sha256": "0" * 64}, "source_proposal_digest_mismatch"),
        ({"case_id": "other-case"}, "source_case_mismatch"),
        ({"tool_request_id": "other-tool"}, "source_tool_request_mismatch"),
        ({"receipt_id": "other-receipt", "proposal_sha256": "0" * 64}, "source_proposal_digest_mismatch"),
    ):
        source = make_source(proposal, **overrides)
        with pytest.raises(auth.AuthorizationRejected) as excinfo:
            auth.issue(proposal, source, policy)
        assert excinfo.value.code == code


def test_issue_consistency_and_path_rejections(tmp_path: Path) -> None:
    proposal = make_proposal(tmp_path)
    source = make_source(proposal)
    policy = auth.Policy(now=NOW)

    # Manifest mismatch against full bytes.
    bad_manifest = dataclasses.replace(proposal, manifest_sha256="0" * 64)
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(bad_manifest, source, policy)
    assert excinfo.value.code == "manifest_mismatch"

    # File bytes disagree with declared digest/size.
    bad_bytes = dataclasses.replace(
        proposal,
        files=(
            auth.ProposalFile("keep.txt", content=b"x", sha256="0" * 64, size=1),
        ),
        manifest_sha256=proposal.manifest_sha256,
    )
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(bad_bytes, source, policy)
    assert excinfo.value.code == "file_digest_mismatch"

    # Deletes cannot overlap files.
    overlap_manifest = auth.canonical_manifest_sha256(
        resolved_files(proposal.files),
        ("del.txt", "keep.txt"),
    )
    overlap = dataclasses.replace(
        proposal, deletes=("del.txt", "keep.txt"), manifest_sha256=overlap_manifest
    )
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(overlap, source, policy)
    assert excinfo.value.code == "delete_overlaps_file"

    # Unsafe or duplicate relative paths.
    for bad_path in ("/abs.txt", "../escape.txt", "a/../b.txt", "a//b.txt", "~home.txt", "a\\b.txt"):
        files = (auth.ProposalFile(bad_path, content=b"x"),)
        manifest = "0" * 64
        bad = dataclasses.replace(proposal, files=files, deletes=(), manifest_sha256=manifest)
        with pytest.raises(auth.AuthorizationError):
            auth.issue(bad, source, policy)
    duplicate = dataclasses.replace(
        proposal,
        files=(
            auth.ProposalFile("dup.txt", content=b"a"),
            auth.ProposalFile("dup.txt", content=b"b"),
        ),
        deletes=(),
        manifest_sha256="0" * 64,
    )
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(duplicate, source, policy)
    assert excinfo.value.code == "duplicate_path"


def test_issue_policy_expiry_and_bounds(tmp_path: Path) -> None:
    proposal = make_proposal(tmp_path)
    source = make_source(proposal)
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(proposal, source, auth.Policy(now=EXPIRES))
    assert excinfo.value.code == "authorization_expired"
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(proposal, source, auth.Policy(now=NOW, max_ttl_seconds=10))
    assert excinfo.value.code == "expires_at_exceeds_policy"
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(proposal, source, auth.Policy(now=NOW, max_files=1))
    assert excinfo.value.code == "too_many_files"
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(proposal, source, auth.Policy(now=NOW, max_total_bytes=1))
    assert excinfo.value.code == "total_bytes_exceeds_policy"
    with pytest.raises(auth.AuthorizationBlocked):
        auth.issue(dataclasses.replace(proposal, head="short"), source, auth.Policy(now=NOW))
    with pytest.raises(auth.AuthorizationBlocked):
        auth.issue(dataclasses.replace(proposal, generation=-1), source, auth.Policy(now=NOW))


def test_issue_rejects_symlink_or_overlapping_roots(tmp_path: Path) -> None:
    real_stage = write_stage(tmp_path / "real-stage")
    link_stage = tmp_path / "stage-link"
    link_stage.symlink_to(real_stage)
    proposal = make_proposal(tmp_path, stage_root=link_stage)
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(proposal, make_source(proposal), auth.Policy(now=NOW))
    assert excinfo.value.code == "stage_root_symlink"

    real_state = tmp_path / "real-state"
    real_state.mkdir()
    link_state = tmp_path / "state-link"
    link_state.symlink_to(real_state)
    proposal = make_proposal(tmp_path, state_dir=link_state)
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(proposal, make_source(proposal), auth.Policy(now=NOW))
    assert excinfo.value.code == "state_dir_symlink"

    nested = make_proposal(tmp_path, state_dir=tmp_path / "outer", stage_root=tmp_path / "outer" / "stage")
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.issue(nested, make_source(nested), auth.Policy(now=NOW))
    assert excinfo.value.code == "state_stage_overlap"


# ------------------------------------------------------------------ consume


def test_consume_success_once_and_persists_receipt(tmp_path: Path) -> None:
    _, grant, current = issued(tmp_path)
    lock_path, claim_path = auth.authorization_paths(grant)
    state_dir = Path(grant.state_dir)
    assert not state_dir.exists()

    claimed = auth.consume(grant, current, grant.stage_root, NOW)
    assert isinstance(claimed, auth.ClaimedWrite)
    assert claimed.one_shot is True
    assert claimed.authorization_id == grant.authorization_id
    assert claimed.grant_digest == grant.grant_digest
    assert claimed.consumed_at == NOW
    assert claimed.manifest_sha256 == grant.manifest_sha256
    assert claimed.stage_tree_manifest_sha256 == grant.manifest_sha256
    assert lock_path.is_file() and not lock_path.is_symlink()
    assert claim_path.is_file() and not claim_path.is_symlink()
    assert claim_path.stat().st_mode & 0o077 == 0
    record = json.loads(claim_path.read_text("utf-8"))
    assert record["one_shot"] is True
    assert record["grant_digest"] == grant.grant_digest
    assert record["stage_tree_manifest_sha256"] == grant.manifest_sha256
    assert claimed.claim_sha256 == hashlib.sha256(claim_path.read_bytes()).hexdigest()

    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(grant, current, grant.stage_root, NOW)
    assert excinfo.value.code == "authorization_already_consumed"


def test_consume_accepts_policy_and_clock_objects(tmp_path: Path) -> None:
    _, grant, current = issued(tmp_path)
    clock = lambda: NOW  # noqa: E731
    claimed = auth.consume(grant, current, grant.stage_root, clock)
    assert claimed.consumed_at == NOW
    # A second grant with a separate state dir exercises Policy input.
    proposal = make_proposal(
        tmp_path / "second", stage_root=tmp_path / "second" / "stage"
    )
    write_stage(Path(proposal.stage_root))
    grant2 = auth.issue(proposal, make_source(proposal), auth.Policy(now=NOW))
    claimed2 = auth.consume(grant2, current, grant2.stage_root, auth.Policy(now=NOW + 1))
    assert claimed2.consumed_at == NOW + 1


def test_consume_tampered_grant_rejected_before_write(tmp_path: Path) -> None:
    _, grant, current = issued(tmp_path)
    tampered = dataclasses.replace(grant, head=HEAD_B)
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(tampered, current, grant.stage_root, NOW)
    assert excinfo.value.code in ("tampered_grant", "stale_head")
    assert not Path(grant.state_dir).exists()


def test_consume_expired_and_current_mismatch_write_nothing(tmp_path: Path) -> None:
    _, grant, current = issued(tmp_path)
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(grant, current, grant.stage_root, EXPIRES)
    assert excinfo.value.code == "authorization_expired"

    cases = (
        (dataclasses.replace(current, state_id="other-state"), "state_mismatch"),
        (dataclasses.replace(current, branch="other-branch"), "branch_mismatch"),
        (dataclasses.replace(current, generation=3), "stale_generation"),
        (dataclasses.replace(current, head=HEAD_B), "stale_head"),
        (dataclasses.replace(current, write_namespace_id="other-ns"), "write_namespace_mismatch"),
    )
    for bad_current, code in cases:
        with pytest.raises(auth.AuthorizationRejected) as excinfo:
            auth.consume(grant, bad_current, grant.stage_root, NOW)
        assert excinfo.value.code == code
        assert not Path(grant.state_dir).exists()
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(grant, current, str(tmp_path / "other-stage"), NOW)
    assert excinfo.value.code == "stage_root_mismatch"
    assert not Path(grant.state_dir).exists()


def test_consume_requires_explicit_deletes_without_implicit_removal(tmp_path: Path) -> None:
    _, grant, _ = issued(tmp_path)
    extra_base = dict(BASELINE)
    extra_base["ghost.txt"] = b"removed-without-delete"
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(grant, make_current(files=extra_base), grant.stage_root, NOW)
    assert excinfo.value.code == "implicit_delete"
    assert not Path(grant.state_dir).exists()

    baseline_without_del = {
        "keep.txt": BASELINE["keep.txt"],
        "change.txt": BASELINE["change.txt"],
    }
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(grant, make_current(files=baseline_without_del), grant.stage_root, NOW)
    assert excinfo.value.code == "delete_not_in_baseline"
    assert not Path(grant.state_dir).exists()


def test_consume_concurrent_threads_only_one_succeeds(tmp_path: Path) -> None:
    _, grant, current = issued(tmp_path)
    workers = 8
    barrier = threading.Barrier(workers)
    successes: list[auth.ClaimedWrite] = []
    failures: list[auth.AuthorizationError] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait()
        try:
            claimed = auth.consume(grant, current, grant.stage_root, NOW)
        except auth.AuthorizationError as exc:
            with lock:
                failures.append(exc)
        else:
            with lock:
                successes.append(claimed)

    threads = [threading.Thread(target=worker) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(successes) == 1
    assert len(failures) == workers - 1
    assert all(isinstance(item, auth.ClaimedWrite) for item in successes)
    _, claim_path = auth.authorization_paths(grant)
    assert claim_path.is_file()
    assert len(list(claim_path.parent.glob("*.claim.json"))) == 1


def test_consume_handles_existing_lock_corrupt_claim_and_claim_without_lock(tmp_path: Path) -> None:
    _, grant, current = issued(tmp_path)
    lock_path, claim_path = auth.authorization_paths(grant)
    lock_path.parent.mkdir(parents=True, mode=0o700)

    # Lock leftover with no claim: fail closed and never clean it up.
    lock_path.write_bytes(b"leftover")
    with pytest.raises(auth.AuthorizationBlocked) as excinfo:
        auth.consume(grant, current, grant.stage_root, NOW)
    assert excinfo.value.code == "occupancy_lock_leftover"
    assert lock_path.read_bytes() == b"leftover"
    assert not claim_path.exists()
    lock_path.unlink()

    # Pre-existing corrupted claim: blocked and not overwritten.
    bad = b"{not-json"
    claim_path.write_bytes(bad)
    with pytest.raises(auth.AuthorizationBlocked) as excinfo:
        auth.consume(grant, current, grant.stage_root, NOW)
    assert excinfo.value.code == "claim_corrupt"
    assert claim_path.read_bytes() == bad
    assert not lock_path.exists()
    claim_path.unlink()

    # Consume successfully, then simulate a valid claim without its lock.
    auth.consume(grant, current, grant.stage_root, NOW)
    original = claim_path.read_bytes()
    lock_path.unlink()
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(grant, current, grant.stage_root, NOW)
    assert excinfo.value.code == "authorization_already_consumed"
    assert claim_path.read_bytes() == original
    assert not lock_path.exists()

    # Corrupting the persisted claim fails closed.
    claim_path.write_bytes(b"garbage")
    with pytest.raises(auth.AuthorizationBlocked) as excinfo:
        auth.consume(grant, current, grant.stage_root, NOW)
    assert excinfo.value.code == "claim_corrupt"


# ------------------------------------------------------------------ stage tree


def test_stage_tree_negatives_and_no_consume_on_failure(tmp_path: Path) -> None:
    _, grant, current = issued(tmp_path)

    scenarios: dict[str, tuple[object, tuple[str, ...]]] = {
        "modified_byte": (
            lambda root: (root / "keep.txt").write_bytes(b"keep-unchangeD"),
            ("sha256_mismatch", "manifest_mismatch"),
        ),
        "size_change": (
            lambda root: (root / "add.txt").write_bytes(b"added-file-extra"),
            ("size_mismatch", "manifest_mismatch"),
        ),
        "missing": (
            lambda root: (root / "change.txt").unlink(),
            ("missing:change.txt",),
        ),
        "extra": (
            lambda root: (root / "extra.txt").write_bytes(b"extra"),
            ("extra:extra.txt",),
        ),
        "deleted_present": (
            lambda root: (root / "del.txt").write_bytes(b"to-be-deleted"),
            ("deleted_path_present:del.txt",),
        ),
        "extra_dir": (
            lambda root: (root / "nested" / "dir").mkdir(parents=True),
            ("extra:nested/",),
        ),
        "type_change": (
            lambda root: (
                (root / "keep.txt").unlink(),
                (root / "keep.txt").mkdir(),
            ),
            ("missing:keep.txt", "extra:keep.txt/"),
        ),
        "symlink_file": (
            lambda root: (
                (root / "keep.txt").unlink(),
                (root / "keep.txt").symlink_to(root / "add.txt"),
            ),
            ("rejected:keep.txt:symlink",),
        ),
    }
    for name, (mutate, expected_substrings) in scenarios.items():
        case_root = tmp_path / f"stage-{name}"
        proposal = make_proposal(
            tmp_path / f"case-{name}",
            stage_root=case_root,
            state_dir=tmp_path / f"case-{name}" / "state",
        )
        write_stage(case_root)
        source = make_source(proposal)
        case_grant = auth.issue(proposal, source, auth.Policy(now=NOW))
        assert auth.verify_stage_tree(case_grant, case_root).ok is True
        assert isinstance(mutate, object)
        return_value = mutate(case_root)  # type: ignore[operator]
        del return_value
        result = auth.verify_stage_tree(case_grant, case_root)
        assert result.ok is False, name
        joined = "|".join(result.failures + result.mismatch + result.missing + result.extra + result.rejected)
        for expected in expected_substrings:
            assert expected in joined, f"{name}: missing {expected} in {joined}"
        with pytest.raises(auth.AuthorizationRejected):
            auth.consume(case_grant, current, case_root, NOW)
        assert not Path(case_grant.state_dir).exists(), name

    # Symlink root, hardlink and special file are rejected strictly.
    proposal = make_proposal(tmp_path / "rootcase", stage_root=tmp_path / "rootcase" / "stage")
    real_stage = write_stage(Path(proposal.stage_root))
    root_grant = auth.issue(proposal, make_source(proposal), auth.Policy(now=NOW))
    moved = tmp_path / "rootcase" / "real-stage"
    real_stage.rename(moved)
    real_stage.symlink_to(moved)
    root_result = auth.verify_stage_tree(root_grant, real_stage)
    assert root_result.ok is False
    assert "stage_root:symlink" in root_result.failures

    proposal = make_proposal(tmp_path / "hard", stage_root=tmp_path / "hard" / "stage")
    hard_stage = write_stage(Path(proposal.stage_root))
    hard_grant = auth.issue(proposal, make_source(proposal), auth.Policy(now=NOW))
    os.link(hard_stage / "keep.txt", tmp_path / "hard" / "outside-link")
    hard_result = auth.verify_stage_tree(hard_grant, hard_stage)
    assert hard_result.ok is False
    assert any("hardlink" in item for item in hard_result.rejected)

    if hasattr(os, "mkfifo"):
        proposal = make_proposal(tmp_path / "fifo", stage_root=tmp_path / "fifo" / "stage")
        fifo_stage = write_stage(Path(proposal.stage_root))
        fifo_grant = auth.issue(proposal, make_source(proposal), auth.Policy(now=NOW))
        os.mkfifo(fifo_stage / "pipe")
        fifo_result = auth.verify_stage_tree(fifo_grant, fifo_stage)
        assert fifo_result.ok is False
        assert any("special_file" in item for item in fifo_result.rejected)


# ------------------------------------------------------------------ E2 / E3


def test_e2_rejection_produces_no_grant_and_no_write(tmp_path: Path) -> None:
    proposal = make_proposal(tmp_path)
    write_stage(Path(proposal.stage_root))
    before = tree_snapshot(Path(proposal.stage_root))
    source = make_source(proposal)
    result = auth.evaluate_e2_rejection(
        proposal, source, auth.Policy(now=NOW), decision="denied", reason="policy_denied"
    )
    assert result["verdict"] == "PASS"
    assert result["authorization_decision"] == "denied"
    assert result["authorization_issued"] is False
    assert result["grant"] is None
    assert result["cli_write_count"] == 0
    assert result["write_count"] == 0
    assert result["retry_count"] == 0
    assert result["refresh_allowed"] is False
    assert result["resubmit_allowed"] is False
    assert result["native_tool_error"] == "authorization_denied"
    assert not Path(proposal.state_dir).exists()
    assert tree_snapshot(Path(proposal.stage_root)) == before

    with pytest.raises(auth.AuthorizationRejected):
        auth.evaluate_e2_rejection(proposal, source, auth.Policy(now=NOW), decision="allow")
    with pytest.raises(auth.AuthorizationBlocked):
        auth.evaluate_e2_rejection(proposal, source, auth.Policy(now=NOW), reason=" ")


def test_e3_stale_generation_or_head_rejected_without_refresh_or_write(tmp_path: Path) -> None:
    _, grant, current = issued(tmp_path)
    stage = Path(grant.stage_root)
    before = tree_snapshot(stage)

    stale_gen = dataclasses.replace(current, generation=3)
    conflict = auth.check_stale_conflict(stale_gen, grant)
    assert conflict.conflict is True
    assert conflict.conflict_kind == "stale_generation"
    assert "stale_generation" in conflict.failures
    assert conflict.refresh_allowed is False
    assert conflict.resubmit_allowed is False
    assert conflict.to_dict()["refresh_allowed"] is False
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(grant, stale_gen, stage, NOW)
    assert excinfo.value.code == "stale_generation"
    assert "stale_generation" in excinfo.value.failures

    stale_both = dataclasses.replace(current, generation=3, head=HEAD_B)
    conflict_both = auth.check_stale_conflict(stale_both, grant)
    assert conflict_both.conflict_kind == "stale_generation"
    assert "stale_head" in conflict_both.failures
    with pytest.raises(auth.AuthorizationRejected) as excinfo:
        auth.consume(grant, stale_both, stage, NOW)
    assert excinfo.value.code == "stale_generation"
    assert not Path(grant.state_dir).exists()
    assert tree_snapshot(stage) == before

    # A real competitor changed the baseline/head; still no refresh/resubmit.
    competitor_files = dict(BASELINE)
    competitor_files["change.txt"] = b"competitor-content"
    competitor_current = dataclasses.replace(
        current, generation=3, head=HEAD_B, files=grant_files(competitor_files)
    )
    competitor_conflict = auth.check_stale_conflict(competitor_current, grant)
    assert competitor_conflict.conflict is True
    assert competitor_conflict.refresh_allowed is False
    assert competitor_conflict.resubmit_allowed is False
    with pytest.raises(auth.AuthorizationRejected):
        auth.consume(grant, competitor_current, stage, NOW)
    assert not Path(grant.state_dir).exists()
    assert tree_snapshot(stage) == before


# ------------------------------------------------------------------ static constraints


def test_static_no_network_or_molt_or_subprocess_imports() -> None:
    source_path = ROOT / "tools" / "c1_equivalent" / "authorization.py"
    source = source_path.read_text("utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            module = (node.module or "").split(".")[0]
            imported.add(module)
    allowed = {
        "__future__",
        "hashlib",
        "json",
        "os",
        "re",
        "stat",
        "collections",
        "dataclasses",
        "pathlib",
        "typing",
    }
    assert imported <= allowed
    for forbidden in (
        "socket",
        "ssl",
        "http",
        "urllib",
        "requests",
        "httpx",
        "aiohttp",
        "websockets",
        "molt",
        "subprocess",
        "multiprocessing",
        "asyncio",
    ):
        assert forbidden not in imported
    forbidden_calls = {"system", "popen", "spawnv", "execv", "execve", "fork"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in forbidden_calls:
                if isinstance(func.value, ast.Name) and func.value.id == "os":
                    raise AssertionError(f"forbidden os.{func.attr} call")
            if isinstance(func, ast.Name) and func.id in forbidden_calls:
                raise AssertionError(f"forbidden call {func.id}")
    assert "subprocess" not in imported
    # run.py remains the fixed BLOCKED entry point and is not imported here.
    assert "from .run" not in source and "import run" not in source


def test_static_no_real_cli_or_adapter_import() -> None:
    source = (ROOT / "tools" / "c1_equivalent" / "authorization.py").read_text("utf-8")
    assert "version_cli" not in source
    assert "adapters" not in source.split('"""', 2)[2]
