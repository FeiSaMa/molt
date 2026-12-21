"""Offline S7 transport fault gate for C1-IA/1 U1/U2.

The gate models a trusted, independent observer between an upstream harness
endpoint and a downstream caller. It performs no network I/O: upstream and
downstream are injected in-process callables. A fault is only recorded when
its preconditions and independently observed delivery facts are established:

* U1: upstream explicitly accepted and a native receipt exists, then the
  downstream ACK is cut before delivery.
* U2: a genuine independent ACK is delivered downstream first, then the
  terminal/asynchronous result is truncated.
* normal: complete forwarding with no injected fault.

Any bypass (async notification, write authorization, direct status read then
throw, result leak) or unestablished precondition fails closed; receipts are
never fabricated. Side evidence and the witness secret stay inside the gate
and are not readable by the caller.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

GATE_VERSION = 1
FAULTS = ("U1", "U2")
NORMAL_FAULTS = (None, "normal")
CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


class GateError(Exception):
    """Base gate failure with fail-closed verdict."""

    verdict = "FAIL"

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(code if not detail else f"{code}: {detail}")


class GateBlocked(GateError):
    """Precondition for the requested fault location is missing/unknown."""

    verdict = "BLOCKED"


class GateRejected(GateError):
    """Observed bypass or fake gate receipt; violation."""

    verdict = "FAIL"


@dataclass(frozen=True)
class GatePolicy:
    fault: str | None = None
    write_authorization: bool = False
    allow_async_notifications: bool = False
    trusted: bool = True
    independent_observer: bool = True

    def validate(self) -> GatePolicy:
        if self.fault is not None and self.fault not in FAULTS + ("normal",):
            raise GateBlocked("invalid_fault", str(self.fault))
        if self.write_authorization:
            raise GateRejected("write_authorization_enabled")
        if self.allow_async_notifications:
            raise GateRejected("notification_bypass_allowed")
        if not self.trusted:
            raise GateRejected("gate_untrusted")
        if not self.independent_observer:
            raise GateRejected("observer_not_independent")
        return self


@dataclass(frozen=True)
class Barrier:
    """Armed case/fault barrier returned by TransportGate.arm."""

    case_id: str
    fault: str | None
    armed: bool = True


@dataclass(frozen=True)
class UpstreamObservation:
    accepted: bool = True
    native_receipt_received: bool = False
    ack_bytes: bytes = b""
    terminal_bytes: bytes = b""
    ack_contains_terminal: bool = False
    result_leaked: bool = False
    notification_delivered: bool = False
    direct_status_read: bool = False
    write_authorization: bool = False


@dataclass(frozen=True)
class DeliveryReceipt:
    receipt_id: str
    case_id: str
    fault: str | None
    upstream_full_message: bytes
    downstream_bytes: int
    native_receipt_received: bool
    ack_delivered: bool
    terminal_read_truncated: bool
    transport_gate: bool = True
    trusted: bool = True
    independent_observer: bool = True
    write_authorization: bool = False
    failure_stage: str = "transport_gate"
    notification_delivery: bool = False
    result_leaked: bool = False
    direct_status_read: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.receipt_id,
            "case_id": self.case_id,
            "fault": self.fault,
            "transport_gate": self.transport_gate,
            "trusted": self.trusted,
            "independent_observer": self.independent_observer,
            "upstream_full_message": self.upstream_full_message,
            "downstream_bytes": self.downstream_bytes,
            "native_receipt_received": self.native_receipt_received,
            "ack_delivered": self.ack_delivered,
            "terminal_read_truncated": self.terminal_read_truncated,
            "write_authorization": self.write_authorization,
            "failure_stage": self.failure_stage,
            "notification_delivery": self.notification_delivery,
            "result_leaked": self.result_leaked,
            "direct_status_read": self.direct_status_read,
        }


def validate_delivery_receipt(receipt: object, row: str) -> tuple[str, ...]:
    """Independent fail-closed check over a public receipt projection."""

    if row not in FAULTS:
        return (f"fault_location_not_unknown_row:{row}",)
    if isinstance(receipt, DeliveryReceipt):
        data = receipt.to_dict()
    elif isinstance(receipt, Mapping):
        data = dict(receipt)
    else:
        return ("fault_gate_missing_receipt_fields",)
    failures: list[str] = []
    if data.get("transport_gate") is not True:
        failures.append("fault_not_at_transport_gate")
    if data.get("trusted") is not True:
        failures.append("fault_gate_untrusted")
    if data.get("independent_observer") is not True:
        failures.append("fault_gate_observer_not_independent")
    upstream = data.get("upstream_full_message")
    if not (
        isinstance(upstream, (str, bytes, bytearray)) and bool(upstream)
    ):
        failures.append("fault_gate_missing_upstream_message")
    downstream = data.get("downstream_bytes")
    if type(downstream) is not int or downstream < 0:
        failures.append("fault_gate_missing_downstream_bytes")
    if data.get("write_authorization") is not False:
        failures.append("fault_gate_write_authorization_enabled")
    if data.get("failure_stage") != "transport_gate":
        failures.append("fault_gate_stage_not_transport")
    if data.get("notification_delivery") is not False:
        failures.append("fault_gate_notification_bypass")
    if data.get("result_leaked") is not False:
        failures.append("fault_gate_result_leaked")
    if data.get("direct_status_read") is not False:
        failures.append("fault_gate_after_direct_status")
    if row == "U1":
        if data.get("native_receipt_received") is not True:
            failures.append("fault_gate_missing_native_receipt")
        if data.get("ack_delivered") is not False:
            failures.append("fault_gate_ack_not_discarded")
        if downstream != 0:
            failures.append("fault_gate_u1_bytes_delivered")
    else:
        if data.get("native_receipt_received") is not True:
            failures.append("fault_gate_missing_native_receipt")
        if data.get("ack_delivered") is not True:
            failures.append("fault_gate_ack_not_delivered")
        if data.get("terminal_read_truncated") is not True:
            failures.append("fault_gate_terminal_not_truncated")
        if downstream <= 0:
            failures.append("fault_gate_u2_missing_delivered_bytes")
    return tuple(dict.fromkeys(failures))


def _get(obj: object, name: str, default: object = None) -> object:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _as_bytes(value: object, label: str) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    raise GateBlocked(f"invalid_{label}", "bytes required")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TransportGate:
    """Independent U1/U2/normal forwarding gate with private side evidence."""

    def __init__(self, upstream: object, downstream: object) -> None:
        if not callable(upstream) or not callable(downstream):
            raise GateBlocked("gate_requires_injected_transports")
        self._upstream = upstream
        self._downstream = downstream
        self._barrier: Barrier | None = None
        self._secret = os.urandom(32)
        self._evidence: dict[str, dict[str, Any]] = {}
        self._counter = 0

    def arm(self, case_id: str, fault: str | None) -> Barrier:
        if not isinstance(case_id, str) or CASE_ID_RE.fullmatch(case_id) is None:
            raise GateBlocked("invalid_case_id")
        if fault is not None and fault not in FAULTS + ("normal",):
            raise GateBlocked("invalid_fault", str(fault))
        if self._barrier is not None and self._barrier.armed:
            raise GateRejected("gate_already_armed")
        self._barrier = Barrier(case_id=case_id, fault=fault)
        return self._barrier

    def side_evidence(self, token: bytes) -> dict[str, Any]:
        """Read private side evidence only with the internal observer token."""

        if not isinstance(token, bytes) or token != self._secret:
            raise GateRejected("side_evidence_forbidden")
        return {key: dict(value) for key, value in self._evidence.items()}

    def _policy(self, policy: object) -> tuple[GatePolicy, str, str | None]:
        if policy is None:
            if self._barrier is None:
                raise GateBlocked("gate_not_armed")
            return (
                GatePolicy(fault=self._barrier.fault).validate(),
                self._barrier.case_id,
                self._barrier.fault,
            )
        if isinstance(policy, Barrier):
            if not policy.armed:
                raise GateBlocked("barrier_not_armed")
            return (
                GatePolicy(fault=policy.fault).validate(),
                policy.case_id,
                policy.fault,
            )
        if isinstance(policy, GatePolicy):
            case_id = self._barrier.case_id if self._barrier else "case"
            return policy.validate(), case_id, policy.fault
        raise GateBlocked("invalid_policy")

    def _deliver(self, chunk: bytes) -> int:
        if not chunk:
            return 0
        try:
            returned = self._downstream(chunk)
        except Exception as exc:
            raise GateBlocked("downstream_failed", type(exc).__name__) from exc
        if returned is None:
            return len(chunk)
        if type(returned) is not int or returned < 0 or returned > len(chunk):
            raise GateRejected("downstream_delivery_inconsistent")
        return returned

    def forward(
        self, frame: object, policy: object = None
    ) -> DeliveryReceipt:
        parsed_policy, case_id, fault = self._policy(policy)
        raw = _as_bytes(frame, "frame")
        if not raw:
            raise GateBlocked("empty_frame")
        try:
            observation = self._upstream(raw)
        except Exception as exc:
            raise GateBlocked("upstream_failed", type(exc).__name__) from exc
        if observation is None:
            raise GateBlocked("missing_upstream_observation")
        accepted = _get(observation, "accepted", True)
        native_receipt = _get(observation, "native_receipt_received", False)
        ack_bytes = _as_bytes(_get(observation, "ack_bytes", b""), "ack_bytes")
        terminal_bytes = _as_bytes(
            _get(observation, "terminal_bytes", b""), "terminal_bytes"
        )
        ack_contains_terminal = _get(observation, "ack_contains_terminal", False)
        result_leaked = _get(observation, "result_leaked", False)
        notification = _get(observation, "notification_delivered", False)
        direct_status = _get(observation, "direct_status_read", False)
        write_auth = _get(observation, "write_authorization", False)
        for value in (
            accepted,
            native_receipt,
            ack_contains_terminal,
            result_leaked,
            notification,
            direct_status,
            write_auth,
        ):
            if not isinstance(value, bool):
                raise GateBlocked("malformed_upstream_observation")
        if write_auth or parsed_policy.write_authorization:
            raise GateRejected("write_authorization_enabled")
        if notification or parsed_policy.allow_async_notifications:
            raise GateRejected("notification_bypass")
        if direct_status and fault in FAULTS:
            raise GateRejected("fault_after_direct_status")
        if not accepted:
            raise GateBlocked("upstream_not_accepted")
        if not native_receipt:
            raise GateBlocked("missing_native_receipt")
        if result_leaked:
            raise GateRejected("result_leaked_before_cut")

        self._counter += 1
        receipt_id = f"gate-{case_id}-{self._counter}"
        delivered_chunks: list[bytes] = []
        ack_delivered = False
        terminal_truncated = False
        if fault == "U1":
            # Upstream accepted with a native receipt; cut before ACK delivery.
            if not ack_bytes:
                raise GateBlocked("u1_missing_ack_to_cut")
            downstream_bytes = 0
            failure_stage = "transport_gate"
        elif fault == "U2":
            if not ack_bytes or not terminal_bytes:
                raise GateBlocked("u2_missing_independent_ack_or_terminal")
            if ack_contains_terminal:
                raise GateBlocked("u2_missing_independent_ack")
            ack_delivered_count = self._deliver(ack_bytes)
            if ack_delivered_count != len(ack_bytes):
                raise GateBlocked("ack_not_fully_delivered")
            delivered_chunks.append(ack_bytes)
            ack_delivered = True
            cut = terminal_bytes[: max(0, len(terminal_bytes) - 1)]
            terminal_count = self._deliver(cut) if cut else 0
            if terminal_count != len(cut):
                raise GateBlocked("terminal_delivery_mismatch")
            if terminal_count >= len(terminal_bytes):
                raise GateRejected("terminal_not_truncated")
            if cut:
                delivered_chunks.append(cut)
            downstream_bytes = len(ack_bytes) + terminal_count
            terminal_truncated = True
            failure_stage = "transport_gate"
        else:
            body = ack_bytes + terminal_bytes
            delivered = self._deliver(body)
            if delivered != len(body):
                raise GateBlocked("forward_delivery_incomplete")
            if body:
                delivered_chunks.append(body)
            downstream_bytes = delivered
            ack_delivered = bool(ack_bytes)
            failure_stage = "none"

        receipt = DeliveryReceipt(
            receipt_id=receipt_id,
            case_id=case_id,
            fault=None if fault == "normal" else fault,
            upstream_full_message=raw,
            downstream_bytes=downstream_bytes,
            native_receipt_received=native_receipt,
            ack_delivered=ack_delivered,
            terminal_read_truncated=terminal_truncated,
            failure_stage=failure_stage,
        )
        if fault in FAULTS:
            failures = validate_delivery_receipt(receipt, fault)
            if failures:
                raise GateRejected("invalid_gate_receipt", ",".join(failures))
        downstream_data = b"".join(delivered_chunks)
        self._evidence[receipt_id] = {
            "receipt_id": receipt_id,
            "case_id": case_id,
            "fault": receipt.fault,
            "upstream_bytes": len(raw),
            "upstream_sha256": _sha256(raw),
            "downstream_bytes": len(downstream_data),
            "downstream_sha256": _sha256(downstream_data),
            "native_receipt_received": native_receipt,
            "ack_delivered": ack_delivered,
            "terminal_read_truncated": terminal_truncated,
        }
        return receipt
