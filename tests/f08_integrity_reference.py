"""Offline-only synthetic reference checks for the F08 integrity design."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

PREFIX = b"molt-f08-seal-v1\x00"
REQUIRED = (
    "main.jsonl", "witness.jsonl", "run-summary.json", "drain-observation.jsonl",
    "inputs.manifest.json", "evidence.manifest.json",
)


def canonical_manifest(value: dict[str, Any], root: Path, placeholders: dict[str, str] | None = None) -> bytes:
    """Canonicalize logical paths using caller-supplied mappings; reject unmapped absolutes."""
    placeholders = placeholders or {}
    reverse: dict[str, str] = {}

    def normalize(item: Any) -> Any:
        if isinstance(item, str):
            if item.startswith(("SECRET:", "CANARY:")):
                raise ValueError("secret-input-rejected")
            real = str((root / item[5:]).resolve()) if item.startswith("path:") else item
            if Path(real).is_absolute() and real not in placeholders:
                raise ValueError("unmapped-absolute-path")
            if real in placeholders:
                logical = placeholders[real]
                if logical in reverse and reverse[logical] != real:
                    raise ValueError("placeholder-collision")
                reverse[logical] = real
                return logical
            return item
        if isinstance(item, list):
            return [normalize(v) for v in item]
        if isinstance(item, dict):
            if item.get("kind") == "unknown-env":
                raise ValueError("ineligible-unknown-env")
            return {k: normalize(item[k]) for k in sorted(item)}
        return item

    result = normalize(value)
    if isinstance(result, dict) and isinstance(result.get("entries"), list):
        result["entries"] = sorted(result["entries"], key=lambda e: json.dumps(e, sort_keys=True))
    return (json.dumps(result, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def seal_digest(fields: dict[str, Any]) -> str:
    values = (fields["chain_head"], fields["line_count"], fields["spec_hash"], fields["disposition"], fields["run_id"])
    return hashlib.sha256(PREFIX + b"\x00".join(str(v).encode() for v in values)).hexdigest()


def seal_frame(digest: str, count: int, run_id: str) -> bytes:
    return f"{digest}{count}{run_id}\n".encode("ascii")


def check_final_seal_digest(final_digest: str, seal: dict[str, Any]) -> str:
    computed = seal_digest(seal)
    return "CP-3-seal-digest-mismatch" if final_digest != computed else "CP-3-seal-digest-match"


def parse_seal_frame(data: bytes, seal: dict[str, Any]) -> tuple[str, int, str] | str:
    """Decode frozen concatenation using seal widths, then bind all tuple members."""
    try:
        body = data.decode("ascii").removesuffix("\n")
        count_width = len(str(seal["line_count"]))
        run_width = len(str(seal["run_id"]))
        if len(body) != 64 + count_width + run_width:
            return "seal-frame-tuple-binding-mismatch"
        digest = body[:64]
        count_text = body[64:64 + count_width]
        run_id = body[64 + count_width:]
        if not count_text.isdecimal():
            return "seal-frame-format-invalid"
        received = (digest, int(count_text), run_id)
        expected = (str(seal["digest"]), int(seal["line_count"]), str(seal["run_id"]))
        return received if received == expected else "seal-frame-tuple-binding-mismatch"
    except (UnicodeDecodeError, KeyError, ValueError):
        return "seal-frame-format-invalid"


def compare_scope_identity(declared: str, committed: str) -> str:
    return "scope-identity-mismatch" if declared != committed else "scope-identity-match"


def _commitment(observed: bytes | None, digest: str, missing: str, mismatch: str) -> str:
    if observed is None:
        return missing
    return "commitment-match" if hashlib.sha256(observed).hexdigest() == digest else mismatch


def check_arm_ack(observed: bytes | None, committed_digest: str) -> str:
    return _commitment(observed, committed_digest, "arm-ack-missing", "arm-ack-byte-commitment-mismatch")


def check_pre_removal(observed: bytes | None, committed_digest: str) -> str:
    return _commitment(observed, committed_digest, "pre-removal-observation-missing", "pre-removal-observation-commitment-mismatch")


def check_writer_order(records: list[dict[str, Any]], expected: list[str]) -> str:
    return "writer-order-match" if [record.get("writer") for record in records] == expected else "writer-order-mismatch"


def closure(members: dict[str, bytes], manifest: dict[str, Any]) -> str:
    listed = manifest.get("members", [])
    names = [item.get("path") for item in listed]
    if len(names) != len(set(names)):
        return "evidence-manifest-duplicate-path"
    if set(REQUIRED) - set(names) or set(REQUIRED) - set(members):
        return "evidence-package-member-missing"
    for item in listed:
        name = item["path"]
        if name not in members or hashlib.sha256(members[name]).hexdigest() != item.get("sha256"):
            return "evidence-manifest-mismatch"
    return "complete"


def package_digest(members: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for name in sorted(members):
        digest.update(name.encode() + b"\x00" + hashlib.sha256(members[name]).digest())
    return digest.hexdigest()


def receipt_mismatch(expected_digest: str, receipt: bytes | None, pinned_digest: str | None, actual_digest: str) -> str:
    if receipt is None or pinned_digest is None:
        return "coordinated-rewrite-undecidable"
    if hashlib.sha256(receipt).hexdigest() != pinned_digest or actual_digest != expected_digest:
        return "receipt-package-mismatch"
    return "receipt-bound"


def publication_state(final_present: bool, seal_present: bool, receipt_present: bool) -> str:
    if not final_present:
        return "missing-final"
    if not seal_present:
        return "missing-seal"
    if not receipt_present:
        return "no-receipt"
    return "publication-complete"


def interrupt_publication(surviving: dict[str, bytes], final_present: bool, seal_present: bool, receipt_present: bool) -> tuple[str, dict[str, bytes]]:
    """Classify an interrupted publication without synthesizing/backfilling artifacts."""
    return publication_state(final_present, seal_present, receipt_present), dict(surviving)


def partial_tail(data: bytes, declared_digest: str | None = None) -> str:
    """Parse one LF-framed JSON record and classify completeness or digest contradiction."""
    if not data:
        return "bytes-only"
    if not data.endswith(b"\n"):
        return "incomplete"
    try:
        record = json.loads(data[:-1])
    except (json.JSONDecodeError, UnicodeDecodeError):
        return "bytes-only"
    if not isinstance(record, dict) or "payload" not in record:
        return "bytes-only"
    actual = hashlib.sha256(str(record["payload"]).encode()).hexdigest()
    expected = declared_digest if declared_digest is not None else record.get("digest")
    return "integrity-failure" if expected is not None and actual != expected else "complete"


def cp5(samples: dict[str, Any], independent_source_attested: bool = False) -> str:
    if not independent_source_attested:
        return "CP-5-UNCONFIRMED-source-separation"
    if samples.get("missing") or samples.get("identity_match") is False or "populated" not in samples:
        return "CP-5-UNCONFIRMED-sample"
    if samples.get("populated") != 0:
        return "CP-5-populated-nonzero"
    if samples.get("procs") != "" or samples.get("threads") != "":
        return "CP-5-cgroup-not-empty"
    if samples.get("scope_present"):
        return "CP-5-scope-still-present"
    return "CP-5-confirmed"


def outcome(fail: bool, incomplete: bool, matches: int) -> str:
    if fail:
        return "fail"
    if incomplete:
        return "incomplete-observation"
    return "complete" if matches else "observed-absent"
