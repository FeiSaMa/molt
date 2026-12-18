"""Offline-only synthetic reference checks for the F08 integrity design."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

PREFIX = b"molt-f08-seal-v1\x00"
REQUIRED = (
    "main.jsonl", "witness.jsonl", "run-summary.json", "drain-observation.jsonl",
    "inputs.manifest.json", "evidence.manifest.json",
)
MANIFEST_MEMBER = "evidence.manifest.json"

# Explicit synthetic allowlist for the offline reference only; not a calibration claim.
ENVIRONMENT_ALLOWLIST: dict[str, frozenset[str]] = {
    "os": frozenset({"linux"}),
    "arch": frozenset({"x86_64", "aarch64"}),
    "locale": frozenset({"C", "C.UTF-8"}),
    "timezone": frozenset({"UTC"}),
    "python": frozenset({"3.12.13"}),
}

CP5_REQUIRED_FIELDS = (
    "identity_match", "populated", "procs", "threads", "scope_present", "late_read",
)

DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
RUN_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]*$")


def _validate_placeholders(mapping: dict[str, str]) -> dict[str, str]:
    """Validate the whole caller mapping before any normalization (collision fail-closed)."""
    if not isinstance(mapping, dict):
        raise ValueError("placeholder-mapping-invalid")
    reverse: dict[str, str] = {}
    for real, logical in mapping.items():
        if not isinstance(real, str) or not isinstance(logical, str):
            raise ValueError("placeholder-mapping-invalid")
        if not logical or logical.startswith("/") or "\x00" in logical:
            raise ValueError("placeholder-mapping-invalid")
        if ".." in Path(logical).parts:
            raise ValueError("placeholder-mapping-invalid")
        real_path = Path(real)
        if not real_path.is_absolute():
            raise ValueError("placeholder-path-not-absolute")
        if str(real_path.resolve()) != real:
            raise ValueError("placeholder-path-not-normalized")
        if logical in reverse and reverse[logical] != real:
            raise ValueError("placeholder-collision")
        reverse[logical] = real
    return reverse


def _validate_environment(environment: Any) -> dict[str, str]:
    """Fail closed for any environment key/value outside the explicit allowlist."""
    if not isinstance(environment, dict):
        raise ValueError("ineligible-unknown-env")
    validated: dict[str, str] = {}
    for key, value in environment.items():
        if not isinstance(key, str) or key not in ENVIRONMENT_ALLOWLIST:
            raise ValueError("ineligible-unknown-env")
        if not isinstance(value, str) or value not in ENVIRONMENT_ALLOWLIST[key]:
            raise ValueError("ineligible-unknown-env")
        validated[key] = value
    return validated


def canonical_manifest(value: dict[str, Any], root: Path, placeholders: dict[str, str] | None = None) -> bytes:
    """Canonicalize logical paths using caller-supplied mappings; reject unmapped absolutes."""
    mapping = {} if placeholders is None else placeholders
    if not isinstance(mapping, dict):
        raise ValueError("placeholder-mapping-invalid")
    _validate_placeholders(mapping)

    def normalize(item: Any) -> Any:
        if isinstance(item, str):
            if item.startswith(("SECRET:", "CANARY:")):
                raise ValueError("secret-input-rejected")
            real = str((root / item[5:]).resolve()) if item.startswith("path:") else item
            if Path(real).is_absolute() and real not in mapping:
                raise ValueError("unmapped-absolute-path")
            if real in mapping:
                return mapping[real]
            return item
        if isinstance(item, list):
            return [normalize(v) for v in item]
        if isinstance(item, dict):
            result: dict[str, Any] = {}
            for key in sorted(item):
                if key == "environment":
                    result[key] = _validate_environment(item[key])
                else:
                    result[key] = normalize(item[key])
            return result
        return item

    result = normalize(value)
    if isinstance(result, dict) and isinstance(result.get("entries"), list):
        result["entries"] = sorted(result["entries"], key=lambda e: json.dumps(e, sort_keys=True))
    return (json.dumps(result, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def seal_digest(fields: dict[str, Any]) -> str:
    if not isinstance(fields, dict):
        raise ValueError("seal-fields-invalid")
    required = ("chain_head", "line_count", "spec_hash", "disposition", "run_id")
    try:
        values = [fields[name] for name in required]
    except KeyError as exc:
        raise ValueError("seal-fields-invalid") from exc
    chain_head, line_count, spec_hash, disposition, run_id = values
    if not all(isinstance(v, str) for v in (chain_head, spec_hash, disposition, run_id)):
        raise ValueError("seal-fields-invalid")
    if type(line_count) is not int or line_count < 0:
        raise ValueError("seal-fields-invalid")
    if any("\x00" in v for v in (chain_head, spec_hash, disposition, run_id)):
        raise ValueError("seal-fields-invalid")
    if not RUN_ID_RE.fullmatch(run_id):
        raise ValueError("seal-fields-invalid")
    encoded = (chain_head, str(line_count), spec_hash, disposition, run_id)
    return hashlib.sha256(PREFIX + b"\x00".join(v.encode("utf-8") for v in encoded)).hexdigest()


def seal_frame(digest: str, count: int, run_id: str) -> bytes:
    if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
        raise ValueError("seal-frame-format-invalid")
    if type(count) is not int or count < 0:
        raise ValueError("seal-frame-format-invalid")
    if not isinstance(run_id, str) or not RUN_ID_RE.fullmatch(run_id):
        raise ValueError("seal-frame-format-invalid")
    return f"{digest}{count}{run_id}\n".encode("ascii")


def check_final_seal_digest(final_digest: str, seal: dict[str, Any]) -> str:
    try:
        computed = seal_digest(seal)
        stored = seal["digest"]
    except (KeyError, TypeError, ValueError):
        return "CP-3-seal-digest-invalid"
    if not isinstance(final_digest, str) or not isinstance(stored, str):
        return "CP-3-seal-digest-invalid"
    if stored != computed or final_digest != computed or final_digest != stored:
        return "CP-3-seal-digest-mismatch"
    return "CP-3-seal-digest-match"


def parse_seal_frame(data: bytes, seal: dict[str, Any]) -> tuple[str, int, str] | str:
    """Decode the frozen frame with a unique grammar, verify re-encoding, then bind tuple."""
    if not isinstance(data, bytes) or not data.endswith(b"\n"):
        return "seal-frame-format-invalid"
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        return "seal-frame-format-invalid"
    if text.count("\n") != 1:
        return "seal-frame-format-invalid"
    body = text[:-1]
    if len(body) < 64 + 1 + 1:
        return "seal-frame-format-invalid"
    digest = body[:64]
    if not DIGEST_RE.fullmatch(digest):
        return "seal-frame-format-invalid"
    index = 64
    while index < len(body) and "0" <= body[index] <= "9":
        index += 1
    count_text = body[64:index]
    run_id = body[index:]
    if not count_text:
        return "seal-frame-format-invalid"
    if len(count_text) > 1 and count_text[0] == "0":
        return "seal-frame-format-invalid"
    if not RUN_ID_RE.fullmatch(run_id):
        return "seal-frame-format-invalid"
    try:
        count = int(count_text)
        canonical = seal_frame(digest, count, run_id)
    except (TypeError, ValueError):
        return "seal-frame-format-invalid"
    if canonical != data:
        return "seal-frame-format-invalid"
    if not isinstance(seal, dict):
        return "seal-frame-format-invalid"
    try:
        expected = (seal["digest"], seal["line_count"], seal["run_id"])
    except KeyError:
        return "seal-frame-format-invalid"
    if (
        not isinstance(expected[0], str)
        or type(expected[1]) is not int
        or not isinstance(expected[2], str)
        or not DIGEST_RE.fullmatch(expected[0])
        or expected[1] < 0
        or not RUN_ID_RE.fullmatch(expected[2])
    ):
        return "seal-frame-format-invalid"
    received = (digest, count, run_id)
    return received if received == expected else "seal-frame-tuple-binding-mismatch"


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


def _legal_relative_path(name: Any) -> bool:
    return (
        isinstance(name, str)
        and bool(name)
        and not name.startswith("/")
        and "\x00" not in name
        and ".." not in Path(name).parts
    )


def _manifest_self_exclusion_status(
    manifest_bytes: bytes | None,
    receipt: bytes | None,
    pinned_receipt_digest: str | None,
) -> str:
    if manifest_bytes is None or receipt is None or pinned_receipt_digest is None:
        return "manifest-self-exclusion-unbound"
    if (
        not isinstance(manifest_bytes, (bytes, bytearray))
        or not isinstance(receipt, (bytes, bytearray))
        or not isinstance(pinned_receipt_digest, str)
    ):
        return "manifest-self-exclusion-unbound"
    if hashlib.sha256(receipt).hexdigest() != pinned_receipt_digest:
        return "receipt-package-mismatch"
    try:
        parsed = json.loads(bytes(receipt).decode("ascii"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "receipt-package-mismatch"
    expected_manifest_digest = hashlib.sha256(bytes(manifest_bytes)).hexdigest()
    if not isinstance(parsed, dict) or parsed.get("manifest_digest") != expected_manifest_digest:
        return "receipt-package-mismatch"
    return "manifest-self-exclusion-bound"


def closure(
    members: dict[str, bytes],
    manifest: dict[str, Any],
    *,
    d5_inputs: tuple[str, ...] = (),
    manifest_bytes: bytes | None = None,
    receipt: bytes | None = None,
    pinned_receipt_digest: str | None = None,
) -> str:
    if not isinstance(members, dict) or not all(
        isinstance(name, str) and isinstance(data, (bytes, bytearray)) for name, data in members.items()
    ):
        return "evidence-package-malformed"
    if not all(_legal_relative_path(name) for name in members):
        return "evidence-package-malformed"
    if not isinstance(manifest, dict) or not isinstance(manifest.get("members"), list):
        return "evidence-manifest-malformed"
    paths: list[str] = []
    for item in manifest["members"]:
        if not isinstance(item, dict):
            return "evidence-manifest-malformed"
        path = item.get("path")
        sha256 = item.get("sha256")
        if not isinstance(path, str) or not isinstance(sha256, str) or not _legal_relative_path(path):
            return "evidence-manifest-malformed"
        paths.append(path)
    if len(paths) != len(set(paths)):
        return "evidence-manifest-duplicate-path"
    if not isinstance(d5_inputs, (tuple, list)) or not all(_legal_relative_path(p) for p in d5_inputs):
        return "evidence-manifest-malformed"

    member_set = set(members)
    manifest_set = set(paths)
    required = set(REQUIRED) | set(d5_inputs)
    if required - member_set:
        return "evidence-package-member-missing"

    self_excluded = MANIFEST_MEMBER not in manifest_set
    if self_excluded:
        if MANIFEST_MEMBER not in member_set:
            return "evidence-package-member-missing"
        bound = _manifest_self_exclusion_status(manifest_bytes, receipt, pinned_receipt_digest)
        if bound != "manifest-self-exclusion-bound":
            return bound

    required_manifest = required - ({MANIFEST_MEMBER} if self_excluded else set())
    if required_manifest - manifest_set:
        return "evidence-manifest-mismatch"
    allowed_members = manifest_set | ({MANIFEST_MEMBER} if self_excluded else set())
    if member_set - allowed_members:
        return "evidence-package-member-unlisted"
    if manifest_set - member_set:
        return "evidence-package-member-missing"
    for item in manifest["members"]:
        name = item["path"]
        if hashlib.sha256(members[name]).hexdigest() != item["sha256"]:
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


def _is_bool(value: Any) -> bool:
    return type(value) is bool


def cp5(samples: dict[str, Any], independent_source_attested: bool = False) -> str:
    if independent_source_attested is not True:
        return "CP-5-UNCONFIRMED-source-separation"
    if not isinstance(samples, dict):
        return "CP-5-UNCONFIRMED-sample"
    if samples.get("missing"):
        return "CP-5-UNCONFIRMED-sample"
    if any(field not in samples for field in CP5_REQUIRED_FIELDS):
        return "CP-5-UNCONFIRMED-sample"
    if (
        not _is_bool(samples["identity_match"])
        or not _is_bool(samples["scope_present"])
        or not _is_bool(samples["late_read"])
    ):
        return "CP-5-UNCONFIRMED-sample"
    populated = samples["populated"]
    if type(populated) is not int:
        return "CP-5-UNCONFIRMED-sample"
    if not isinstance(samples["procs"], str) or not isinstance(samples["threads"], str):
        return "CP-5-UNCONFIRMED-sample"
    if samples["late_read"] is not False:
        return "CP-5-UNCONFIRMED-late-read"
    if samples["identity_match"] is not True:
        return "CP-5-UNCONFIRMED-identity"
    if populated != 0:
        return "CP-5-populated-nonzero"
    if samples["procs"] != "" or samples["threads"] != "":
        return "CP-5-cgroup-not-empty"
    if samples["scope_present"] is not False:
        return "CP-5-scope-still-present"
    return "CP-5-confirmed"


def outcome(fail: bool, incomplete: bool, matches: int) -> str:
    if fail:
        return "fail"
    if incomplete:
        return "incomplete-observation"
    return "complete" if matches else "observed-absent"
