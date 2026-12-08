"""Pin input, dispatch one fixture attempt, and separately authorize a local write."""

import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

from adapters.conformance import claim, write_ledger
from adapters.conformance.model import (
    HARNESSES_NULL_REASONS,
    CapabilityStatus,
    ClaimError,
    IdentityRef,
)

from . import record
from .errors import AdapterError
from .transport import TransportError


def _opaque(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9._:/-]{1,200}", value))


def _sha(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-f0-9]{64}", value))


def _relative(value):
    return isinstance(value, str) and all(value.split("/")) and not any(
        part in (".", "..") or "\x00" in part or "\\" in part for part in value.split("/")
    )


def _file(root: Path, name: str) -> Path:
    if not _relative(name):
        raise ValueError("invalid file path")
    path = root
    for part in name.split("/"):
        path /= part
        if path.is_symlink():
            raise ValueError("symlink in tree")
    if not path.is_file():
        raise ValueError("expected a regular file")
    return path


def _inventory(root: Path) -> dict[str, str]:
    if not root.is_dir() or root.is_symlink():
        raise ValueError("invalid tree root")
    result = {}
    for directory, dirs, files in os.walk(root, onerror=_raise):
        if any((Path(directory) / name).is_symlink() for name in dirs):
            raise ValueError("symlink in tree")
        for name in files:
            path = (Path(directory) / name).relative_to(root).as_posix()
            with _file(root, path).open("rb") as file:
                result[path] = hashlib.file_digest(file, "sha256").hexdigest()
    return result


def _raise(error):
    raise error


def _show_manifest(cli, snapshot) -> dict:
    shown = cli.show(snapshot)
    if shown.get("snapshot") != snapshot or not isinstance(shown.get("files"), dict):
        raise ValueError("snapshot identity or file inventory missing")
    digests = {}
    for path, entry in shown["files"].items():
        digest = entry.get("sha256") if isinstance(entry, dict) else None
        if not _relative(path) or not isinstance(digest, str) or not _sha(digest.removeprefix("sha256:")):
            raise ValueError("invalid snapshot file inventory")
        digests[path] = digest.removeprefix("sha256:")
    return digests


def _export(cli, snapshot, into, digests):
    into = Path(into).resolve()
    exported = cli.export(snapshot, into)
    if exported.get("snapshot") != snapshot or not isinstance(exported.get("tree"), str):
        raise ValueError("invalid export identity")
    tree = Path(exported["tree"])
    if tree.absolute() != tree.resolve() or not tree.resolve().is_relative_to(into) or tree.resolve() == into:
        raise ValueError("invalid export path")
    if _inventory(tree) != digests:
        raise ValueError("export differs from pinned inventory")
    return tree


def _check_base(status, state_id, branch, generation, head):
    if (status.get("state_id") != state_id or type(status.get("generation")) is not int
            or not isinstance(status.get("branches"), dict)):
        raise ValueError("workspace identity or guards unavailable")
    if status["generation"] != generation or status["branches"].get(branch) != head:
        raise AdapterError("stale_base", "generation or branch head changed")


def prepare(cli, snapshot, state_id, branch, generation, head, export_dir,
            expected_files: dict[str, str] | None) -> dict:
    """Verify the requested pin and complete inventory through public molt output."""
    try:
        if (not all(_opaque(x) for x in (snapshot, state_id, branch, head))
                or type(generation) is not int or generation < 1
                or snapshot in ("latest", "active")):
            raise ValueError("invalid pin")
        _check_base(cli.status(), state_id, branch, generation, head)
        digests = _show_manifest(cli, snapshot)
        if expected_files is not None and (
            not isinstance(expected_files, dict)
            or any(not isinstance(digest, str) for digest in expected_files.values())
            or {path: sha.removeprefix("sha256:") for path, sha in expected_files.items()} != digests
        ):
            raise ValueError("pinned inventory differs from expectation")
        head_files = sorted(digests if snapshot == head else _show_manifest(cli, head))
        tree = _export(cli, snapshot, export_dir, digests)
        _check_base(cli.status(), state_id, branch, generation, head)
    except AdapterError as exc:
        if exc.code == "stale_base":
            raise
        raise AdapterError("input_unavailable", "pinned snapshot unavailable") from None
    except (OSError, ValueError, RuntimeError):
        raise AdapterError("input_unavailable", "pinned snapshot unavailable") from None
    return {"snapshot": snapshot, "state_id": state_id, "branch": branch,
            "generation": generation, "head": head, "head_files": head_files,
            "digests": digests, "export_path": str(tree)}


def _attempt_key(prepared):
    # Stable across export locations, record IDs and caller correlation values.
    return {key: prepared[key] for key in ("state_id", "snapshot", "branch", "generation", "head", "digests")}


def execute(prepared, record_path, claim_path, transport, owner_token) -> dict:
    """Start only a new attempt in a private, durable claim namespace.

    Keep one claim directory per adapter state. The pin also occupies a fixed
    claim in that directory, independent of caller paths and record IDs. A new
    claim directory is a new namespace and is out of scope for same-attempt
    recovery. A missing record or claim on restart never authorizes a send.
    """
    record_path, claim_path = Path(record_path).absolute(), Path(claim_path).absolute()
    intent = _attempt_key(prepared)
    digest = claim.intent_digest(intent)
    pin_claim = claim_path.parent / f".intent-{digest}.claim"
    if (record_path.resolve() in (claim_path.resolve(), pin_claim.resolve())
            or any(path.resolve().is_relative_to(Path(prepared["export_path"]).resolve())
                   for path in (record_path, claim_path, pin_claim))):
        raise AdapterError("record_invalid", "record and claims require separate adapter storage")
    if os.path.lexists(record_path):
        record.load(record_path)
        raise AdapterError("dispatch_unknown", "original attempt already recorded")
    # Bind the caller's claim to its record so an absent original is distinct
    # from a contender trying another record path. The pin claim stays shared.
    record_intent = {"attempt": digest, "record_path": str(record_path.resolve())}
    try:
        claim.acquire(pin_claim, owner_token, intent)
        if claim_path != pin_claim:
            claim.acquire(claim_path, owner_token, record_intent)
    except claim.ClaimHeld:
        if claim_path != pin_claim:
            try:
                original = claim.load(claim_path)
            except (OSError, ClaimError):
                pass
            else:
                if original["intent_digest"] == claim.intent_digest(record_intent):
                    record.load(record_path)
        raise AdapterError("dispatch_unknown", "claim held") from None
    except ClaimError:
        raise AdapterError("dispatch_unknown", "claim unavailable") from None
    live = getattr(transport, "separated_terminal", False)
    data = {
        "record_version": 1, "adapter_record_id": uuid.uuid4().hex,
        "molt_state_id": prepared["state_id"], "molt_snapshot_id": prepared["snapshot"],
        "molt_kernel_request_id": None, "harness_request_id": None,
        "harness_request_id_null_reason": HARNESSES_NULL_REASONS["codex"],
        "codex_thread_id": None, "codex_turn_id": None,
        "caller_correlation_ref": None,
        "adapter_revision": "v0",
        "input": {"verified": True, "input_digest": claim.intent_digest(prepared["digests"]),
                  "prepared": prepared},
        "dispatch": {"state": "intent", "intent_digest": digest},
        "result": {}, "commit": {}, "evidence": {"scope": "caller_mediated" if live else "synthetic_stub"},
    }
    # Concurrent invocations for different pins must not replace this record.
    # Owner death before publication leaves the reservation occupied.
    try:
        os.close(os.open(record_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        raise AdapterError("dispatch_unknown", "record path already occupied") from None
    except OSError:
        raise AdapterError("record_invalid", "cannot reserve record path") from None
    record.write(record_path, data)
    if os.environ.get("MOLT_ADAPTER_CRASH_BEFORE_SEND") == "1":
        os._exit(9)  # Synthetic fault injection after durable intent publication.
    dispatch, result = data["dispatch"], data["result"]

    def persist_terminal(state):
        if state is not None:
            result["terminal"] = state
        record.write(record_path, data)

    try:
        with tempfile.TemporaryDirectory(prefix="fixture-home-", dir=claim_path.parent) as home:
            try:
                _recheck_pin(prepared)
                thread_id = transport.start_thread(Path(prepared["export_path"]), Path(home))
                if not _opaque(thread_id):
                    raise TransportError("session_create_unknown", "invalid thread identity")
                data["codex_thread_id"] = thread_id
                if not _opaque(transport.instance_id):
                    raise TransportError("session_create_unknown", "invalid instance identity")
                dispatch["instance_id"] = transport.instance_id
                record.write(record_path, data)
                _recheck_pin(prepared)
                request = transport.send_request(thread_id, f"fixture:{digest}", digest)
                dispatch.update(state="sent_unknown", request_digest=claim.intent_digest(request))
                record.write(record_path, data)
                # This is the only send site. All failures leave both claims spent.
                turn_id = transport.send(request)
                if not _opaque(turn_id):
                    raise TransportError("dispatch_unknown", "invalid turn identity")
                data["codex_turn_id"] = turn_id
                dispatch["state"] = "accepted"
                if live:
                    transport.bind_terminal(turn_id, persist_terminal)
                else:
                    record.write(record_path, data)
                for path in dict.fromkeys((pin_claim, claim_path)):
                    claim.mark_sent(path, owner_token)
                for _ in range(10):
                    status = transport.status(thread_id, turn_id)
                    if status["state"] != "running":
                        result["terminal"] = status["state"]
                        break
                    time.sleep(0.02)
                if result.get("terminal") != "completed":
                    code = "execution_failed" if result.get("terminal") == "failed" else "execution_unknown"
                    raise TransportError(code, "fixture execution did not complete successfully")
                status = transport.verify_result(thread_id, turn_id) if live else status
                assistant = status.get("assistant_result_id")
                if not _opaque(assistant):
                    raise TransportError("result_unavailable", "assistant identity unavailable")
                event = status if live else transport.status(thread_id, turn_id)
                if event.get("state") != "completed" or event.get("assistant_result_id") != assistant:
                    raise TransportError("result_unavailable", "turn result changed")
                if not _sha(event.get("text_digest")):
                    raise TransportError("result_unavailable", "assistant digest unavailable")
                result["assistant_result_id"] = assistant
                result.update(verified=True, result_digest=event["text_digest"])
            finally:
                transport.close()
    except AdapterError as exc:
        if exc.code == "workspace_changed":
            data["input"]["verified"] = False
        if (not live or dispatch["state"] == "intent") and exc.code in (
                "session_create_failed", "session_create_unknown", "dispatch_not_sent", "turn_rejected", "workspace_changed"):
            dispatch["state"] = "not_sent"
        dispatch["diagnostic_code"] = exc.code
        record.write(record_path, data)
        raise AdapterError(exc.code, exc.detail, record.facts_of(data)) from None
    except (OSError, ClaimError):
        dispatch["diagnostic_code"] = (record.outcome_of(data) if live else
                                       "execution_unknown" if dispatch["state"] == "accepted" else "dispatch_unknown")
        record.write(record_path, data)
        raise AdapterError(dispatch["diagnostic_code"], "fixture attempt interrupted", record.facts_of(data)) from None
    record.write(record_path, data)
    return data


def _recheck_pin(prepared):
    try:
        tree = Path(prepared["export_path"])
        if tree != tree.resolve() or _inventory(tree) != prepared["digests"]:
            raise ValueError("pinned export changed")
    except (OSError, ValueError, RuntimeError):
        raise AdapterError("workspace_changed", "pinned export changed before dispatch") from None


def _manifest_digest(proposal):
    return claim.intent_digest({key: proposal[key] for key in (
        "manifest", "digests", "deletions", "state_dir", "write_namespace_id",
    )})


def _overlaps(stage: Path, state_dir: Path) -> bool:
    return stage.is_relative_to(state_dir) or state_dir.is_relative_to(stage)


def propose_commit(prepared, result_text_digest, stage_dir, files: list[str], *, state_dir) -> dict:
    """Stage a complete replacement inventory. Omitted head paths are deletions."""
    stage = Path(stage_dir).absolute()
    if (not _sha(result_text_digest) or not isinstance(files, list)
            or any(not _relative(path) or path.split("/")[0] == "result.json" for path in files)
            or len(set(files)) != len(files) or not set(files) <= prepared["digests"].keys()):
        raise AdapterError("input_unavailable", "invalid proposal inputs")
    _recheck_pin(prepared)
    try:
        with write_ledger.prepare_namespace(state_dir) as namespace:
            if _overlaps(stage.resolve(), namespace.root):
                raise ValueError("stage overlaps write namespace")
            stage.mkdir(mode=0o700)
            for name in files:
                data = _file(Path(prepared["export_path"]), name).read_bytes()
                if hashlib.sha256(data).hexdigest() != prepared["digests"][name]:
                    raise ValueError("source changed")
                path = stage / name
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                record.atomic_write(path, data)
            record.atomic_write(stage / "result.json", _json_bytes({"result_text_digest": result_text_digest}))
            digests = _inventory(stage)
            namespace.revalidate()
    except (ClaimError, OSError, TypeError, ValueError, RuntimeError):
        raise AdapterError("input_unavailable", "cannot stage pinned files or prepare write namespace") from None
    proposal = {key: prepared[key] for key in ("state_id", "branch", "generation", "head")}
    proposal.update(stage=str(stage), manifest=sorted(digests), digests=digests,
                    state_dir=str(namespace.root), write_namespace_id=namespace.namespace_id,
                    deletions=sorted(set(prepared["head_files"]) - digests.keys()),
                    authorization_ref=f"write:{uuid.uuid4().hex}")
    proposal["manifest_digest"] = _manifest_digest(proposal)
    return proposal


def _json_bytes(data):
    return (json.dumps(data, sort_keys=True, allow_nan=False) + "\n").encode()


def _check_grant(proposal, grant, *, state_dir) -> tuple[Path, Path, str]:
    scope = ("authorization_ref", "state_id", "branch", "generation", "head", "manifest_digest",
             "state_dir", "write_namespace_id")
    try:
        if (not isinstance(grant, dict) or grant.get("kind", "write") != "write"
                or any(key not in grant or type(grant[key]) is not type(proposal[key])
                       or grant[key] != proposal[key] for key in scope)
                or not all(_opaque(proposal[key]) for key in ("authorization_ref", "state_id", "branch", "head"))
                or type(proposal["generation"]) is not int or proposal["generation"] < 1
                or _manifest_digest(proposal) != proposal["manifest_digest"]):
            raise ValueError("mismatched approval")
        bound_root, namespace_id = proposal["state_dir"], proposal["write_namespace_id"]
        if type(bound_root) is not str or type(namespace_id) is not str or os.fspath(state_dir) != bound_root:
            raise ValueError("mismatched write namespace")
        stage = Path(proposal["stage"])
        if (not stage.is_absolute() or stage != stage.resolve() or _overlaps(stage, Path(bound_root))
                or sorted(proposal["digests"]) != proposal["manifest"]
                or not isinstance(proposal["deletions"], list)
                or any(not _relative(path) or path in proposal["digests"] for path in proposal["deletions"])
                or _inventory(stage) != proposal["digests"]):
            raise ValueError("stage changed")
        with write_ledger.open_namespace(bound_root, namespace_id) as namespace:
            return stage, namespace.root, namespace.namespace_id
    except (ClaimError, OSError, ValueError, KeyError, TypeError, RuntimeError):
        raise AdapterError("commit_not_authorized", "grant, stage, or namespace does not match the exact proposal") from None


def commit(cli, proposal, grant, *, state_dir, allow_replay: bool = False) -> dict:
    """Submit one approved write, preserving original guards and verifying the receipt."""
    if allow_replay is not False:
        raise AdapterError("commit_not_authorized", "local replay is unavailable in adapter v0")
    stage, bound_root, namespace_id = _check_grant(proposal, grant, state_dir=state_dir)
    try:
        with tempfile.TemporaryDirectory(prefix=".codex-write-", dir=stage.parent) as directory:
            root = Path(directory) / "tree"
            root.mkdir(mode=0o700)
            for name in proposal["manifest"]:
                data = _file(stage, name).read_bytes()
                if hashlib.sha256(data).hexdigest() != proposal["digests"][name]:
                    raise ValueError("stage changed")
                target = root / name
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                record.atomic_write(target, data)
            manifest = Path(directory) / "manifest.json"
            record.atomic_write(manifest, _json_bytes(proposal["manifest"]))
            # Check the workspace identity independently of caller approval. Leave
            # generation and head rejection to the atomic CLI write guards.
            status = cli.status()
            if status.get("state_id") != proposal["state_id"]:
                raise AdapterError("commit_not_authorized", "workspace state identity changed")
            head_paths = set(_show_manifest(cli, proposal["head"]))
            if sorted(head_paths - proposal["digests"].keys()) != proposal["deletions"]:
                raise ValueError("incomplete deletion list")
            _check_grant(proposal, grant, state_dir=state_dir)
            if _inventory(root) != proposal["digests"]:
                raise ValueError("submission inventory changed")
            # A grant remains spent across an ambiguous outcome. Keep the
            # validated namespace descriptors open through the submission.
            grant_key = claim.intent_digest({"state_id": proposal["state_id"],
                                             "authorization_ref": proposal["authorization_ref"]})
            with write_ledger.open_namespace(bound_root, namespace_id) as namespace:
                namespace.revalidate()
                claim.acquire(f"{grant_key}.claim", "local-write", grant, dir_fd=namespace.writes_fd)
                namespace.revalidate()
                try:
                    receipt = cli.commit_files(root, manifest, proposal["branch"], proposal["generation"], proposal["head"])
                except AdapterError as exc:
                    if exc.code in ("commit_conflict", "commit_unknown", "input_unavailable", "commit_not_authorized"):
                        raise
                    raise AdapterError("commit_unknown", "local write response unavailable") from None
                return _verify_receipt(cli, proposal, receipt, Path(directory))
    except ClaimError:
        raise AdapterError("commit_not_authorized", "write approval unavailable or already spent") from None
    except (OSError, ValueError):
        raise AdapterError("commit_not_authorized", "cannot verify approved staged bytes") from None


def _verify_receipt(cli, proposal, receipt, directory):
    request_id = None
    try:
        snapshot, current = receipt.get("snapshot"), receipt.get("current")
        if not _opaque(snapshot) or not isinstance(current, dict):
            raise ValueError("receipt identity unavailable")
        if receipt.get("changed") is False:
            if (snapshot != proposal["head"] or receipt.get("event") is not None
                    or receipt.get("request_id") is not None
                    or current.get("generation") != proposal["generation"]):
                raise ValueError("invalid no-change receipt")
            _export(cli, snapshot, directory, proposal["digests"])
            return {"changed": False, "molt_snapshot_id": snapshot, "molt_kernel_request_id": None}
        candidate, event = receipt.get("request_id"), receipt.get("event")
        if receipt.get("changed") is not True or not _opaque(candidate):
            raise ValueError("original write identity unavailable")
        request_id = candidate
        if not _opaque(event) or current.get("generation") != proposal["generation"] + 1:
            raise ValueError("invalid write receipt")
        query = cli.request_status(request_id)
        if query.get("status") != "committed" or query.get("result") != current:
            raise ValueError("original write status does not match receipt")
        evidence = cli.audit(event).get("evidence")
        if not isinstance(evidence, dict) or any(
            key not in evidence or evidence[key] != value for key, value in {
                "to": snapshot, "action": "commit", "branch": proposal["branch"],
                "previous_head": proposal["head"], "activate": False,
            }.items()
        ) or "from" not in evidence or evidence.get("active_after") != evidence["from"]:
            raise ValueError("audit does not match proposed write")
        if not isinstance(evidence.get("base"), dict) or evidence["base"].get("generation") != proposal["generation"]:
            raise ValueError("audit base does not match original guard")
        _export(cli, snapshot, directory, proposal["digests"])
        return {"changed": True, "molt_snapshot_id": snapshot, "molt_kernel_request_id": request_id,
                "audit_event": event, "generation": current["generation"], "request_status": "committed"}
    except (AdapterError, OSError, ValueError, RuntimeError):
        raise AdapterError("commit_unknown", "local write receipt not verified",
                           {"molt_kernel_request_id": request_id}) from None


def query_local_write(cli, *, state_id, original_id: IdentityRef, grant) -> dict:
    """Query an independently attributed original local write, even without its parameters.

    Attribution is a caller precondition. Return scoped status only. A query
    supplies no authority to verify staged bytes, recover, or replay.
    """
    if (not isinstance(original_id, IdentityRef) or original_id.field != "molt_kernel_request_id"
            or not _opaque(original_id.value)):
        raise AdapterError("commit_not_authorized", "query grant does not cover the original local write")
    return query_only(cli, original_id.value, state_id=state_id, grant=grant)


def query_only(cli, request_id: str, *, state_id: str, grant: dict) -> dict:
    """Query a caller-attributed ID with a matching grant, without write authority."""
    if (not _opaque(request_id) or not _opaque(state_id) or not isinstance(grant, dict)
            or grant.get("kind") != "query" or not _opaque(grant.get("authorization_ref"))
            or grant.get("molt_kernel_request_id") != request_id or grant.get("state_id") != state_id):
        raise AdapterError("commit_not_authorized", "query grant does not cover the original local write")
    if cli.status().get("state_id") != state_id:
        raise AdapterError("commit_not_authorized", "workspace state identity changed")
    status = cli.request_status(request_id).get("status")
    return {"molt_kernel_request_id": request_id,
            "request_status": status if status in ("committed", "not_found") else "unknown",
            "scope": "query_only"}


def require_capability(profile, *, capability_id, adapter_revision, harness_version, scope):
    """Guard a native action using a reviewed capability row for the exact scope."""
    reason = profile.get("reason")
    if profile.get("status") == CapabilityStatus.NOT_APPLICABLE and (
        not isinstance(reason, str) or not reason.strip()
    ):
        raise AdapterError("record_invalid", "not_applicable requires a reason")
    if (profile.get("status") != CapabilityStatus.SUPPORTED or profile.get("harness") != "codex"
            or profile.get("capability_id") != capability_id or adapter_revision == "v0"
            or profile.get("adapter_revision") != adapter_revision or profile.get("harness_version") != harness_version
            or profile.get("scope_limitation") != scope or not _opaque(profile.get("evidence"))
            or not _opaque(profile.get("evidence_test_id"))):
        raise AdapterError("probe_blocked", "no applicable native capability evidence")


def inspect(record_path) -> dict:
    data = record.load(record_path)
    return {"outcome": record.outcome_of(data), "facts": record.facts_of(data)}


def reattach(record_path, transport) -> dict:
    """Read the original turn only after verifying the live instance and durable mapping."""
    data = record.load(record_path)
    thread, turn = data["codex_thread_id"], data["codex_turn_id"]
    instance = data["dispatch"].get("instance_id")
    if not all(_opaque(value) for value in (thread, turn, instance)) or data["dispatch"].get("state") != "accepted":
        raise AdapterError("reattach_unverified", "durable turn mapping unavailable")
    with tempfile.TemporaryDirectory(prefix="codex-resume-") as home:
        try:
            if transport.connect(Path(home)) != instance:
                raise AdapterError("reattach_unverified", "fixture instance changed")
            resumed = transport.resume(thread)
            if (resumed.get("instance_id") != instance or resumed.get("thread_id") != thread
                    or resumed.get("ok") is not True):
                raise AdapterError("reattach_unverified", "original thread unavailable")
            status = transport.status(thread, turn)
        except TransportError:
            raise AdapterError("reattach_unverified", "original turn unavailable") from None
        finally:
            transport.close()
    # Only projected facts are returned; never create another turn.
    return {"codex_thread_id": thread, "codex_turn_id": turn, "state": status["state"]}
