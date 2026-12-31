"""Read-only Snapshot reference projection and reclaim guard.

This module projects the Snapshot references implied by validated
``molt.run-binding/1`` records (``<workspace>/run-state/bindings.jsonl``) into
a read-only protection view. It does not keep a second writable ledger and it
never creates, appends to, truncates or removes files under ``run-state/``.

Every reference is derived from a binding record that passed the full
``RunBindingStore.list_bindings`` validation. A reference is keyed by
``(scope, run_id)`` and records the canonical line digest of its source record
so it stays bound to one immutable binding.

A recorded reference is only a declaration recorded by a local binding. It does
not prove that the Snapshot exists in a kernel, that it was committed, or that
any execution consumed it. This module does not query the kernel or version
layers; real kernel verification is deferred to a later slice. It also does not
implement release, tombstone, terminal lifecycle states, deletion or garbage
collection: every valid binding is treated as active.
"""

from __future__ import annotations

from pathlib import Path

from molt.core.hash import canonical_json_bytes, is_sha256_hex, sha256_bytes
from molt.run_binding import (
    REASON_BINDINGS_CORRUPT,
    REASON_STORE_BUSY,
    RunBindingBusy,
    RunBindingCorrupt,
    RunBindingError,
    RunBindingInvalid,
    RunBindingStore,
)

STATUS_REFERENCED = "referenced"
STATUS_UNREFERENCED = "unreferenced"
STATUS_INDETERMINATE = "indeterminate"

REASON_REFERENCED = "REFERENCED"
REASON_UNREFERENCED = "UNREFERENCED"
REASON_NO_BINDINGS = "NO_BINDINGS"


class SnapshotReferenceError(RunBindingError):
    """Base class for Snapshot reference protection errors."""


class SnapshotReferenced(SnapshotReferenceError):
    """A Snapshot is still referenced by active run bindings."""

    def __init__(self, snapshot: str, references: list[dict]):
        self.snapshot = snapshot
        self.references = [dict(item) for item in references]
        run_ids = ", ".join(str(item["run_id"]) for item in self.references)
        super().__init__(
            f"snapshot {snapshot!r} is referenced by active run bindings: {run_ids}",
        )


class SnapshotReferenceIndeterminate(SnapshotReferenceError):
    """The reference status could not be determined safely (fail closed)."""

    def __init__(self, snapshot: str, reason_code: str):
        self.snapshot = snapshot
        self.reason_code = reason_code
        self.references: list[dict] = []
        super().__init__(
            f"snapshot {snapshot!r} reference status is indeterminate: {reason_code}",
        )


def _validate_snapshot(snapshot) -> str:
    if not isinstance(snapshot, str) or not snapshot.startswith("sha256:"):
        raise RunBindingInvalid("snapshot must be a deterministic sha256:<64 hex> digest")
    if not is_sha256_hex(snapshot[7:]):
        raise RunBindingInvalid("snapshot must be a deterministic sha256:<64 hex> digest")
    return snapshot


def _reference(record: dict) -> dict:
    line = canonical_json_bytes(record) + b"\n"
    return {
        "scope": record["scope"],
        "run_id": record["run_id"],
        "snapshot": record["snapshot"],
        "content_digest": record["content_digest"],
        "generation": record["generation"],
        "seq": record["seq"],
        "record_digest": "sha256:" + sha256_bytes(line),
    }


class SnapshotReferenceManager:
    """Read-only Snapshot reference protection view for one workspace and scope.

    The manager reuses ``RunBindingStore(workspace, scope=scope).list_bindings``
    for every query, so it inherits the full record, chain, scope and file
    safety validation of Binding v1. Queries never create ``run-state/`` and
    never modify files or bindings.

    Every valid binding is treated as an active reference. This slice provides
    no release, tombstone, terminal release, reference deletion or GC operation.
    References are recorded local declarations only; this manager does not
    check whether a Snapshot exists or is committed in the kernel.
    """

    def __init__(self, workspace: Path | str, scope: str):
        self._store = RunBindingStore(workspace, scope=scope)
        self.workspace = self._store.workspace
        self.scope = self._store.scope

    @property
    def bindings_path(self) -> Path:
        return self._store.bindings_path

    @staticmethod
    def _result(
        snapshot: str,
        status: str,
        reason_code: str,
        references: list[dict] | None = None,
    ) -> dict:
        return {
            "snapshot": snapshot,
            "status": status,
            "reason_code": reason_code,
            "references": list(references or []),
        }

    def _references_for_records(self, records: list[dict], snapshot: str) -> list[dict]:
        return [
            _reference(record) for record in records if record["snapshot"] == snapshot
        ]

    def protected_snapshots(self) -> list[str]:
        """Return sorted unique Snapshots protected by valid bindings.

        Missing ``run-state/`` or a missing binding file is valid and yields an
        empty list. Corrupt/unsafe storage raises ``RunBindingCorrupt`` and lock
        contention raises ``RunBindingBusy``; errors are never converted into an
        empty list.
        """
        records = self._store.list_bindings()
        return sorted({record["snapshot"] for record in records})

    def references_for(self, snapshot: str) -> list[dict]:
        """Return the source references for ``snapshot`` in append order.

        An unreferenced Snapshot yields an empty list. An invalid Snapshot
        digest raises ``RunBindingInvalid``. Corrupt/unsafe storage raises
        ``RunBindingCorrupt`` and lock contention raises ``RunBindingBusy``
        (fail closed; storage errors are never reported as no references).
        """
        _validate_snapshot(snapshot)
        records = self._store.list_bindings()
        return self._references_for_records(records, snapshot)

    def lookup(self, snapshot: str) -> dict:
        """Return a three-valued, fail-closed reference view for ``snapshot``.

        ``status`` is ``referenced`` (with all source references),
        ``unreferenced`` (valid storage with no matching binding, including a
        missing ``run-state/`` directory or file, reason ``NO_BINDINGS`` or
        ``UNREFERENCED``) or ``indeterminate`` (storage corrupt/unsafe or
        conflicting records with ``BINDINGS_CORRUPT``; lock busy with
        ``STORE_BUSY``). Invalid Snapshot digests raise ``RunBindingInvalid``.

        ``unreferenced`` is not deletion authorization: complete file removal,
        whole-chain rewrite and suffix truncation cannot be detected locally.
        """
        _validate_snapshot(snapshot)
        try:
            records = self._store.list_bindings()
        except RunBindingCorrupt:
            return self._result(snapshot, STATUS_INDETERMINATE, REASON_BINDINGS_CORRUPT)
        except RunBindingBusy:
            return self._result(snapshot, STATUS_INDETERMINATE, REASON_STORE_BUSY)
        if not records:
            return self._result(snapshot, STATUS_UNREFERENCED, REASON_NO_BINDINGS)
        references = self._references_for_records(records, snapshot)
        if references:
            return self._result(
                snapshot, STATUS_REFERENCED, REASON_REFERENCED, references,
            )
        return self._result(snapshot, STATUS_UNREFERENCED, REASON_UNREFERENCED)

    def assert_reclaimable(self, snapshot: str) -> dict:
        """Return the lookup result only when ``snapshot`` is unreferenced.

        A referenced Snapshot raises ``SnapshotReferenced`` carrying all source
        references. An indeterminate status raises
        ``SnapshotReferenceIndeterminate`` with its reason code. Both inherit
        ``SnapshotReferenceError`` and therefore ``RunBindingError``.

        Passing this guard is a necessary precondition for future Snapshot,
        CAS or Tree reclamation, never a deletion authorization. This slice
        does not trigger garbage collection and cannot prove that a deleted or
        rewritten binding file never held a reference.
        """
        result = self.lookup(snapshot)
        if result["status"] == STATUS_REFERENCED:
            raise SnapshotReferenced(snapshot, result["references"])
        if result["status"] == STATUS_INDETERMINATE:
            raise SnapshotReferenceIndeterminate(snapshot, result["reason_code"])
        return result


__all__ = [
    "REASON_BINDINGS_CORRUPT",
    "REASON_NO_BINDINGS",
    "REASON_REFERENCED",
    "REASON_STORE_BUSY",
    "REASON_UNREFERENCED",
    "STATUS_INDETERMINATE",
    "STATUS_REFERENCED",
    "STATUS_UNREFERENCED",
    "SnapshotReferenceError",
    "SnapshotReferenceIndeterminate",
    "SnapshotReferenceManager",
    "SnapshotReferenced",
]
