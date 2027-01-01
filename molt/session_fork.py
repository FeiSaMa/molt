"""Session origin publication and read-only metadata reconstruction."""

import fcntl
import os
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime

from molt import session_state as s
from molt.core.hash import canonical_json_bytes, sha256_bytes
from molt.session_state import (
    SessionConflict,
    SessionCorrupt,
    SessionInvalid,
    SessionLimit,
    SessionNotFound,
)

S = s.SESSIONS_NAME
C = s.CHECKPOINTS_NAME
F = "forks.jsonl"
H = "fork-head.json"
TEMP = ".fork-head.tmp"
LABELS = ("synthetic", "local")
DENIAL = dict(execution_authorized=False, dispatch_authorized=False, execution_proof=False)


def _require(condition):
    if not condition:
        raise SessionCorrupt("inconsistent session fork state")


def _line(record):
    return canonical_json_bytes(record) + b"\n"


def _digest(record):
    return "sha256:" + sha256_bytes(_line(record))


def _head(edge):
    return canonical_json_bytes(
        dict(
            format="molt.session-fork-head/1",
            last_seq=edge["seq"],
            last_record_digest=_digest(edge),
        )
    )


def _child_id(value):
    # UUID version and RFC variant after the sess- prefix.
    return s._valid_session_id(value) and value[19] == "4" and value[24] in "89ab"


def _edge(child, origin, point, seq, prev):
    return dict(
        format="molt.session-fork/1",
        kind="fork",
        session_id=child["session_id"],
        origin_session_id=origin["session_id"],
        origin_checkpoint_id=point["checkpoint_id"],
        origin_session_digest=_digest(origin),
        origin_checkpoint_digest=_digest(point),
        session_digest=_digest(child),
        created_at=child["created_at"],
        provenance=child["provenance"],
        seq=seq,
        prev=prev,
    )


def _validate_edge(row):
    _require(
        _child_id(row.get("session_id"))
        and type(row.get("seq")) is int
        and s._valid_session_id(row.get("origin_session_id"))
        and s._valid_checkpoint_id(row.get("origin_checkpoint_id"))
    )
    return row


class _History:
    """Validate the entire visible graph once, including unrelated children.

    Global checkpoint sequence orders each linear path. Its first inconsistent
    label answers all prefix checks, including many siblings at the same point.
    """

    def __init__(self, raw):
        sessions = s._parse_sessions(raw[S])
        points = s._parse_checkpoints(raw[C])
        s._validate_references(sessions, points)
        self.sessions = {r["session_id"]: r for r in sessions}
        self.points = {r["checkpoint_id"]: r for r in points}
        self.paths = {sid: [] for sid in self.sessions}
        self.first_mismatch = {}
        for point in points:
            sid = point["session_id"]
            self.paths[sid].append(point)
            if point["provenance"] != self.sessions[sid]["provenance"]:
                self.first_mismatch.setdefault(sid, point["seq"])

        rows, self.edges = s._validate_chain(raw[F], _validate_edge, "session_id", "fork")
        _require(raw[H] == (_head(rows[-1]) if rows else b""))
        previous = 0
        for row in rows:
            sid = row["session_id"]
            source = row["origin_session_id"]
            child = self.sessions.get(sid)
            origin = self.sessions.get(source)
            point = self.points.get(row["origin_checkpoint_id"])
            _require(child and origin and point and point["session_id"] == source)
            _require(
                source not in self.edges
                and origin["seq"] < child["seq"]
                and previous < child["seq"]
            )
            previous = child["seq"]
            _require(not self.paths[sid] or point["seq"] < self.paths[sid][0]["seq"])
            _require(child["provenance"] in LABELS and self.consistent(point, child["provenance"]))
            _require(row == _edge(child, origin, point, row["seq"], row["prev"]))

    def consistent(self, point, label):
        sid = point["session_id"]
        return (
            self.sessions[sid]["provenance"] == label
            and self.first_mismatch.get(sid, s.MAX_RECORDS + 1) > point["seq"]
        )

    def select(self, sid, cid):
        if cid not in self.points or sid not in self.sessions:
            raise SessionNotFound("unknown session or checkpoint")
        point = self.points[cid]
        if point["session_id"] != sid:
            raise SessionInvalid("checkpoint belongs to another session")
        return point

    def lookup(self, sid):
        if sid not in self.edges:
            raise SessionNotFound("no recorded fork")
        edge = self.edges[sid]
        return dict(
            session=self.sessions[sid],
            fork=edge,
            fork_record_digest=_digest(edge),
            origin_checkpoint=self.points[edge["origin_checkpoint_id"]],
            **DENIAL,
        )

    def path(self, target):
        return [
            dict(checkpoint_id=row["checkpoint_id"], checkpoint_digest=_digest(row))
            for row in self.paths[target["session_id"]]
            if row["seq"] <= target["seq"]
        ]


def _directory(stack, path):
    _require(path.is_absolute())
    fd = os.open("/", s._DIR_FLAGS)
    stack.callback(os.close, fd)
    links = []
    for index, part in enumerate((*path.parts[1:], s.STATE_NAME)):
        if index == len(path.parts) - 1:
            _require(os.fstat(fd).st_uid == os.getuid())
        if part == "..":
            raise SessionInvalid("workspace traversal")
        try:
            child = os.open(part, s._DIR_FLAGS, dir_fd=fd)
        except FileNotFoundError as exc:
            if index == len(path.parts) - 1:
                raise SessionNotFound("missing session state") from exc
            raise SessionCorrupt("missing workspace") from exc
        except OSError as exc:
            raise SessionCorrupt("unsafe directory") from exc
        stack.callback(os.close, child)
        links.append((fd, part, child))
        fd = child
    _require(s._check_dir(os.fstat(fd)))
    return fd, links


class _Files:
    """Keep cooperative locks and the expected bytes alive across head replacement."""

    def __init__(self, stack, folder, links):
        self.links = links
        self.stack = stack
        self.folder = folder
        self.fds = {}
        self.raw = {}

    def lock(self, name, exclusive, create=False):
        flags = s._RW_FLAGS if exclusive else s._READ_FLAGS
        try:
            fd = os.open(
                name, flags | (os.O_CREAT | os.O_EXCL if create else 0), 0o600, dir_fd=self.folder
            )
        except FileNotFoundError:
            if create:
                raise
            self.raw[name] = b""
            return
        except OSError as exc:
            if create and not isinstance(exc, FileExistsError):
                raise
            raise SessionCorrupt("unsafe session file") from exc
        self.stack.callback(os.close, fd)
        if create:
            os.fchmod(fd, 0o600)
        _require(s._check_regular(os.fstat(fd)))
        s._flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        self.fds[name] = fd
        if name == H:
            _require(os.fstat(fd).st_size <= s.MAX_JSON_BYTES)
        self.raw[name] = s._read_checked(fd, self.folder, name)
        if create:
            _require(not self.raw[name])

    def check(self):
        for parent, name, fd in self.links:
            s._check_name(parent, name, fd)
        _require(os.fstat(self.links[-1][0]).st_uid == os.getuid())
        _require(s._check_dir(os.fstat(self.folder)))
        for name in (S, C, F, H, TEMP):
            if name in self.fds:
                _require(s._read_checked(self.fds[name], self.folder, name) == self.raw[name])
            else:
                try:
                    os.stat(name, dir_fd=self.folder, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise SessionCorrupt("unexpected session file")

    def append(self, name, data):
        self.check()
        fd = self.fds[name]
        old = self.raw[name]
        try:
            if os.write(fd, data) != len(data):
                raise OSError("short session write")
            s._fsync(fd)
            s._fsync(self.folder)
            _require(s._read_checked(fd, self.folder, name) == old + data)
        except Exception as exc:
            try:
                s._check_name(self.folder, name, fd)
                current = s._read_checked(fd, self.folder, name)
                _require(current.startswith(old) and (old + data).startswith(current))
                os.ftruncate(fd, len(old))
                s._fsync(fd)
                s._fsync(self.folder)
                _require(s._read_checked(fd, self.folder, name) == old)
            except Exception as failure:
                exc.add_note(f"session publication unknown: {failure!r}")
            raise
        self.raw[name] = old + data

    def publish(self, edge, child):
        self.check()
        if F not in self.fds:
            self.lock(F, True, create=True)
        self.append(F, _line(edge))
        self.check()
        self.lock(TEMP, True, create=True)
        self.append(TEMP, _head(edge))
        self.check()
        # The stack retains both head locks until S becomes visible.
        os.replace(TEMP, H, src_dir_fd=self.folder, dst_dir_fd=self.folder)
        self.fds[H] = self.fds.pop(TEMP)
        self.raw[H] = self.raw.pop(TEMP)
        s._fsync(self.folder)
        self.append(S, _line(child))


@contextmanager
def _locked(store, write=False):
    with ExitStack() as stack:
        files = _Files(stack, *_directory(stack, store.workspace))
        for name in (S, C, F, H):
            files.lock(name, write and name != C)
        files.check()
        # Only simultaneous absence represents an origin-free legacy store.
        if F in files.fds or H in files.fds:
            _require(files.raw[F] and files.raw[H])
        yield files, _History(files.raw)
        files.check()


def _ids(sid, cid):
    if not s._valid_session_id(sid) or not s._valid_checkpoint_id(cid):
        raise SessionInvalid("explicit session and checkpoint required")


def _capacity(raw, record):
    size = len(_line(record))
    if (
        record["seq"] > s.MAX_RECORDS
        or size > s.MAX_JSON_BYTES
        or len(raw) + size > s.MAX_STATE_BYTES
    ):
        raise SessionLimit("fork exceeds session storage limits")


def fork_session(store, source, cid, sid):
    _ids(source, cid)
    if not _child_id(sid) or sid == source:
        raise SessionInvalid("distinct UUID4 child required")
    label = store.provenance
    with _locked(store, True) as (files, history):
        if sid in history.sessions:
            existing = history.edges.get(sid)
            if existing and (
                existing["origin_session_id"],
                existing["origin_checkpoint_id"],
                existing["provenance"],
            ) == (source, cid, label):
                return history.lookup(sid)
            raise SessionConflict("child identity already used")
        point = history.select(source, cid)
        if label not in LABELS:
            raise SessionInvalid("unsupported fork provenance")
        if source in history.edges or not history.consistent(point, label):
            raise SessionConflict("nested fork or inconsistent provenance")
        raw = files.raw
        child = dict(
            format=s.SESSION_FORMAT,
            kind=s.SESSION_KIND,
            session_id=sid,
            created_at=datetime.now(UTC).isoformat(),
            provenance=label,
            seq=len(history.sessions) + 1,
            prev=s._chain_prev(raw[S]),
        )
        edge = _edge(
            child, history.sessions[source], point, len(history.edges) + 1, s._chain_prev(raw[F])
        )
        _capacity(raw[S], child)
        _capacity(raw[F], edge)
        # Check the exact bytes that will be published before creating F.
        proposed = _History(
            {S: raw[S] + _line(child), C: raw[C], F: raw[F] + _line(edge), H: _head(edge)}
        )
        files.publish(edge, child)
        return proposed.lookup(sid)


def get_fork(store, sid):
    if not s._valid_session_id(sid):
        raise SessionInvalid("invalid session")
    with _locked(store) as (_, history):
        return history.lookup(sid)


def plan_restore(store, sid, cid):
    _ids(sid, cid)
    with _locked(store) as (_, history):
        point = history.select(sid, cid)
        session = history.sessions[sid]
        lineage = []
        if sid in history.edges:
            result = history.lookup(sid)
            origin = result["origin_checkpoint"]
            lineage.append(
                dict(
                    fork=result["fork"],
                    fork_record_digest=result["fork_record_digest"],
                    origin_checkpoint=origin,
                    origin_path=history.path(origin),
                )
            )
        consistent = history.consistent(point, session["provenance"])
        snapshot = point["workspace_snapshot"]
        return dict(
            format="molt.session-restore-plan/1",
            session_id=sid,
            checkpoint_id=cid,
            checkpoint=point,
            workspace_snapshot=snapshot,
            session_digest=_digest(session),
            checkpoint_digest=_digest(point),
            path=history.path(point),
            lineage_status="recorded" if lineage else "no_recorded_origin",
            lineage=lineage,
            session_provenance=session["provenance"],
            provenance_consistent=consistent,
            metadata_ready=consistent,
            metadata_reason="metadata_reconstructed" if consistent else "mixed_provenance",
            snapshot_status="unavailable",
            snapshot_reason="snapshot_ref_absent" if snapshot is None else "snapshot_unverified",
            can_restore=False,
            restore_reason="apply_not_supported",
            read_only=True,
            snapshot_switched=False,
            applied=False,
            auto_execute=False,
            **DENIAL,
        )
