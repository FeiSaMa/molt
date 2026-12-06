"""Validate the Codex identity boundary using the shared contract."""

from adapters.conformance.model import (
    IdentityError,
    IdentityRecord,
    IdentityRef,
    validate_identity_domains,
)

ID_KEYS = (
    "adapter_record_id", "caller_correlation_ref", "molt_state_id", "molt_snapshot_id",
    "molt_kernel_request_id", "harness_request_id", "harness_request_id_null_reason",
    "codex_thread_id", "codex_turn_id",
)


def validate(data):
    identity = IdentityRecord(**{key: data[key] for key in ID_KEYS})
    validate_identity_domains(identity)
    if (identity.harness_request_id is not None
            or identity.harness_request_id_null_reason != "original_request_identity_unverified"
            or data["adapter_revision"] != "v0"):
        raise IdentityError("invalid Codex identity scope")
    def literal(value):
        return value.value if isinstance(value, IdentityRef) else value

    local_id = literal(identity.molt_kernel_request_id)
    if local_id is not None and local_id in (
        literal(identity.codex_thread_id), literal(identity.codex_turn_id),
    ):
        raise IdentityError("native identity cannot substitute for a local write ID")
    return identity
