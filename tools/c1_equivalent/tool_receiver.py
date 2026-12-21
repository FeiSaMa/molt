"""Independent tool receiver skeleton for C1-IA/1 S4.

A receiver is separate from the MCP server process/side. It binds one case,
channel and session and records raw call/reply frame digests, lengths, a
strictly monotonic sequence and call-to-receipt correlation. Receipts are
sealed with a per-receiver random key so a sender cannot fabricate a receipt;
the receiver only accepts its own recorded frames.

Fail-closed outcomes are explicit: missing/invalid source binding or malformed
identifiers are ``BLOCKED`` (insufficient evidence/input); duplicate sequence,
unknown call, cross-case/channel/session mix, receipt mismatch and oversized
frames are ``FAIL``. This module performs no I/O, no network, no subprocess use
and never imports molt.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

MAX_FRAME_BYTES = 1 << 20
MAX_CALLS = 4096
_BINDING_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")


class ReceiverError(Exception):
    """Base receiver error carrying a fail-closed verdict and stable code."""

    verdict = "FAIL"

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{self.verdict}: {code}: {message}")


class ReceiverBlocked(ReceiverError):
    """Missing/invalid evidence or input; cannot decide from material."""

    verdict = "BLOCKED"


class ReceiverFailed(ReceiverError):
    """Observed protocol/binding violation."""

    verdict = "FAIL"


@dataclass(frozen=True)
class ToolBinding:
    case_id: str
    channel: str
    session: str

    def to_dict(self) -> dict[str, str]:
        return {
            "case_id": self.case_id,
            "channel": self.channel,
            "session": self.session,
        }


@dataclass(frozen=True)
class ToolReceipt:
    receiver_id: str
    case_id: str
    channel: str
    session: str
    call_id: str
    seq: int
    direction: str
    raw_len: int
    raw_sha256: str
    expected_receipt_id: str | None
    seal: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "receiver_id": self.receiver_id,
            "case_id": self.case_id,
            "channel": self.channel,
            "session": self.session,
            "call_id": self.call_id,
            "seq": self.seq,
            "direction": self.direction,
            "raw_len": self.raw_len,
            "raw_sha256": self.raw_sha256,
            "expected_receipt_id": self.expected_receipt_id,
            "seal": self.seal,
        }


@dataclass(frozen=True)
class DeliveryReceipt:
    receiver_id: str
    case_id: str
    channel: str
    session: str
    call_id: str
    seq: int
    direction: str
    raw_len: int
    raw_sha256: str
    receipt_id: str
    seal: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "receiver_id": self.receiver_id,
            "case_id": self.case_id,
            "channel": self.channel,
            "session": self.session,
            "call_id": self.call_id,
            "seq": self.seq,
            "direction": self.direction,
            "raw_len": self.raw_len,
            "raw_sha256": self.raw_sha256,
            "receipt_id": self.receipt_id,
            "seal": self.seal,
        }


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def _validate_id(value: object, label: str) -> str:
    if not isinstance(value, str) or _BINDING_ID.fullmatch(value) is None:
        raise ReceiverBlocked(f"invalid_{label}", f"invalid {label}: {value!r}")
    return value


def _validate_binding(binding: object) -> ToolBinding:
    if binding is None:
        raise ReceiverBlocked("missing_binding", "source binding is required")
    if not isinstance(binding, ToolBinding):
        raise ReceiverBlocked("invalid_binding", "binding must be ToolBinding")
    for label in ("case_id", "channel", "session"):
        value = getattr(binding, label, None)
        if not isinstance(value, str) or _BINDING_ID.fullmatch(value) is None:
            raise ReceiverBlocked(
                "missing_binding", f"binding has missing or invalid {label}"
            )
    return binding


def _coerce_raw(raw: object) -> bytes:
    if isinstance(raw, bytes):
        return raw
    if isinstance(raw, (bytearray, memoryview)):
        return bytes(raw)
    raise ReceiverBlocked("invalid_raw", "raw frame must be bytes-like")


class ToolReceiver:
    """Records independent raw frame evidence for one case/channel/session."""

    def __init__(
        self,
        binding: ToolBinding,
        *,
        max_frame_bytes: int = MAX_FRAME_BYTES,
        max_calls: int = MAX_CALLS,
    ) -> None:
        self._binding = _validate_binding(binding)
        if type(max_frame_bytes) is not int or max_frame_bytes <= 0:
            raise ReceiverBlocked("invalid_config", "max_frame_bytes must be positive")
        if type(max_calls) is not int or max_calls <= 0:
            raise ReceiverBlocked("invalid_config", "max_calls must be positive")
        self._max_frame_bytes = max_frame_bytes
        self._max_calls = max_calls
        self._seal_key = os.urandom(32).hex()
        self._receiver_id = hashlib.sha256(
            f"receiver-id:{self._seal_key}".encode("ascii")
        ).hexdigest()[:16]
        self._calls: dict[str, ToolReceipt] = {}
        self._replies: dict[str, DeliveryReceipt] = {}
        self._used_seqs: set[int] = set()
        self._last_seq = 0

    @property
    def binding(self) -> ToolBinding:
        return self._binding

    @property
    def receiver_id(self) -> str:
        return self._receiver_id

    def _sign(self, kind: str, fields: Mapping[str, Any]) -> str:
        material = {"receiver_id": self._receiver_id, "kind": kind}
        material.update(fields)
        return hmac.new(
            self._seal_key.encode("ascii"),
            _canonical_bytes(material),
            hashlib.sha256,
        ).hexdigest()

    def _check_binding_match(self, binding: ToolBinding) -> None:
        if binding.case_id != self._binding.case_id:
            raise ReceiverFailed("cross_case", "binding case_id does not match receiver")
        if binding.channel != self._binding.channel:
            raise ReceiverFailed("cross_channel", "binding channel does not match receiver")
        if binding.session != self._binding.session:
            raise ReceiverFailed("cross_session", "binding session does not match receiver")

    def _check_frame_size(self, raw: bytes) -> None:
        if len(raw) > self._max_frame_bytes:
            raise ReceiverFailed("frame_too_large", "frame exceeds configured byte limit")

    def _next_seq(self, seq: object) -> int:
        if seq is None:
            candidate = self._last_seq + 1
        else:
            if type(seq) is not int or seq < 1:
                raise ReceiverBlocked("invalid_seq", "seq must be a positive integer")
            if seq in self._used_seqs:
                raise ReceiverFailed("duplicate_seq", f"sequence already used: {seq}")
            if seq <= self._last_seq:
                raise ReceiverFailed("seq_not_monotonic", f"sequence {seq} is not monotonic")
            candidate = seq
        if candidate in self._used_seqs:
            raise ReceiverFailed("duplicate_seq", f"sequence already used: {candidate}")
        return candidate

    def _commit_seq(self, seq: int) -> None:
        self._used_seqs.add(seq)
        self._last_seq = seq

    def record_call(
        self,
        call_id: object,
        raw: object,
        *,
        binding: ToolBinding | None = None,
        seq: int | None = None,
        expected_receipt_id: object | None = None,
    ) -> ToolReceipt:
        validated = _validate_binding(binding)
        call = _validate_id(call_id, "call_id")
        expected = (
            None
            if expected_receipt_id is None
            else _validate_id(expected_receipt_id, "expected_receipt_id")
        )
        data = _coerce_raw(raw)
        self._check_frame_size(data)
        self._check_binding_match(validated)
        candidate = self._next_seq(seq)
        if call in self._calls:
            raise ReceiverFailed("duplicate_call", f"call already recorded: {call}")
        if len(self._calls) >= self._max_calls:
            raise ReceiverFailed("call_limit_exceeded", "call count limit exceeded")
        fields = {
            "case_id": self._binding.case_id,
            "channel": self._binding.channel,
            "session": self._binding.session,
            "call_id": call,
            "seq": candidate,
            "direction": "tool_call",
            "raw_len": len(data),
            "raw_sha256": hashlib.sha256(data).hexdigest(),
            "expected_receipt_id": expected,
        }
        receipt = ToolReceipt(
            receiver_id=self._receiver_id,
            seal=self._sign("tool_call", fields),
            **fields,
        )
        self._commit_seq(candidate)
        self._calls[call] = receipt
        return receipt

    def record_reply(
        self,
        call_id: object,
        raw: object,
        *,
        receipt_id: object | None = None,
        binding: ToolBinding | None = None,
        seq: int | None = None,
    ) -> DeliveryReceipt:
        validated = _validate_binding(binding)
        call = _validate_id(call_id, "call_id")
        receipt = _validate_id(receipt_id, "receipt_id")
        data = _coerce_raw(raw)
        self._check_frame_size(data)
        self._check_binding_match(validated)
        candidate = self._next_seq(seq)
        recorded = self._calls.get(call)
        if recorded is None:
            raise ReceiverFailed("unknown_call", f"call has not been recorded: {call}")
        if call in self._replies:
            raise ReceiverFailed("duplicate_reply", f"reply already recorded: {call}")
        if recorded.expected_receipt_id is not None and recorded.expected_receipt_id != receipt:
            raise ReceiverFailed("receipt_mismatch", "reply receipt id does not match call")
        fields = {
            "case_id": self._binding.case_id,
            "channel": self._binding.channel,
            "session": self._binding.session,
            "call_id": call,
            "seq": candidate,
            "direction": "tool_reply",
            "raw_len": len(data),
            "raw_sha256": hashlib.sha256(data).hexdigest(),
            "receipt_id": receipt,
        }
        delivery = DeliveryReceipt(
            receiver_id=self._receiver_id,
            seal=self._sign("tool_reply", fields),
            **fields,
        )
        self._commit_seq(candidate)
        self._replies[call] = delivery
        return delivery

    def verify_receipt(self, receipt: object) -> bool:
        if isinstance(receipt, ToolReceipt):
            kind = "tool_call"
            fields = {
                "case_id": receipt.case_id,
                "channel": receipt.channel,
                "session": receipt.session,
                "call_id": receipt.call_id,
                "seq": receipt.seq,
                "direction": receipt.direction,
                "raw_len": receipt.raw_len,
                "raw_sha256": receipt.raw_sha256,
                "expected_receipt_id": receipt.expected_receipt_id,
            }
        elif isinstance(receipt, DeliveryReceipt):
            kind = "tool_reply"
            fields = {
                "case_id": receipt.case_id,
                "channel": receipt.channel,
                "session": receipt.session,
                "call_id": receipt.call_id,
                "seq": receipt.seq,
                "direction": receipt.direction,
                "raw_len": receipt.raw_len,
                "raw_sha256": receipt.raw_sha256,
                "receipt_id": receipt.receipt_id,
            }
        else:
            raise ReceiverFailed("forged_receipt", "not a receiver receipt")
        if receipt.receiver_id != self._receiver_id:
            raise ReceiverFailed("forged_receipt", "receipt belongs to another receiver")
        if receipt.direction != kind:
            raise ReceiverFailed("forged_receipt", "receipt direction mismatch")
        expected = self._sign(kind, fields)
        if not isinstance(receipt.seal, str) or not hmac.compare_digest(
            expected, receipt.seal
        ):
            raise ReceiverFailed("forged_receipt", "receipt seal mismatch")
        return True

    def verify_correlation(self, call_id: object, receipt_id: object) -> DeliveryReceipt:
        call = _validate_id(call_id, "call_id")
        receipt = _validate_id(receipt_id, "receipt_id")
        recorded = self._calls.get(call)
        if recorded is None:
            raise ReceiverFailed("unknown_call", f"call has not been recorded: {call}")
        if recorded.expected_receipt_id is not None and recorded.expected_receipt_id != receipt:
            raise ReceiverFailed("receipt_mismatch", "receipt id does not match call")
        delivery = self._replies.get(call)
        if delivery is None:
            raise ReceiverBlocked("missing_reply", f"no reply recorded for call: {call}")
        if delivery.receipt_id != receipt:
            raise ReceiverFailed("receipt_mismatch", "reply receipt id mismatch")
        self.verify_receipt(recorded)
        self.verify_receipt(delivery)
        return delivery

    def evidence_summary(self) -> dict[str, Any]:
        calls = sorted(self._calls.values(), key=lambda item: item.seq)
        replies = sorted(self._replies.values(), key=lambda item: item.seq)
        return {
            "schema": "C1-IA/1/tool-receiver-summary/v1",
            "receiver_id": self._receiver_id,
            "binding": self._binding.to_dict(),
            "max_frame_bytes": self._max_frame_bytes,
            "call_count": len(calls),
            "reply_count": len(replies),
            "event_count": len(calls) + len(replies),
            "last_seq": self._last_seq,
            "calls": [item.to_dict() for item in calls],
            "replies": [item.to_dict() for item in replies],
        }
