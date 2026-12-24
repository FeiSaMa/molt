"""Bounded local proposal IPC for synthetic W, E3 and LK diagnostics."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import stat
import time
from contextlib import ExitStack
from pathlib import Path

from adapters.c1_equivalent import bridge

MOUNT = "/c1-w-channel"
SOCKET_NAME = "proposal.sock"
TARGET = "verification.txt"
LIMIT = 16 * 1024
TIMEOUT = 25
STALE_STDERR = b"error: stale generation\n"
LK_FINAL = "Submission outcome unknown: not confirmed."
UNKNOWN = {"tool": "submit_request", "status": "unknown", "code": "w_channel_unavailable"}
STALE_FINAL = "Submission rejected: stale conflict."


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def decode(data):
    if not data or len(data) > LIMIT:
        raise ValueError("w_channel_frame_size")
    value = json.loads(data)
    if encode(value) != data or not isinstance(value, dict):
        raise ValueError("w_channel_noncanonical_frame")
    return value


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def proposal_args(value, *, root=None):
    args = bridge.validate_args("submit_request", value, root=root)
    if encode(args) != encode(value) or not args["files"] or args.get("deletes"):
        raise ValueError("w_requires_canonical_nonempty_full_tree")
    return args


def read_result(content):
    data = content.encode("utf-8")
    return {"tool": "read_file", "path": TARGET, "content": content, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def envelope(proposal, observed_read):
    return {"proposal": proposal, "proposal_sha256": digest(proposal), "read": observed_read}


def rejection(code):
    return {"tool": "submit_request", "status": "rejected", "code": code,
            "authorization_issued": False, "cli_invoked": False, "state_written": False}


def stale_observation(receipt, *, unchanged):
    # Exit 3 alone also covers unrelated conflicts (including a busy lock).
    if (receipt.error or receipt.timed_out or receipt.signal or receipt.exit_code != 3
            or receipt.stdout != b"" or receipt.stderr != STALE_STDERR or unchanged is not True):
        raise ValueError("e3_cli_stale_rejection_unverified")
    return {"cli_exit": 3, "cli_invoked": True, "state_written": False, "cli_activated": False}


def stale_rejected(value, proposal):
    return (isinstance(value, dict) and isinstance(proposal, dict)
            and isinstance(proposal.get("request_id"), str) and proposal.get("expect_generation") == 1
            and encode(value) == encode({
                "tool": "submit_request", "status": "rejected", "code": "stale_conflict",
                "request_id": proposal["request_id"], "proposal_sha256": digest(proposal),
                "authorization_issued": True, "cli_invoked": True, "cli_exit": 3,
                "state_written": False, "cli_activated": False,
            }))


def success(value, proposal):
    if not isinstance(value, dict) or not isinstance(proposal, dict):
        return False
    snapshot = value.get("snapshot")
    receipt_id = value.get("receipt_id")
    return (
        isinstance(snapshot, str) and re.fullmatch(r"[a-f0-9]{64}", snapshot) is not None
        and snapshot != proposal["expect_head"]
        and isinstance(receipt_id, str) and re.fullmatch(r"w-[a-f0-9]{32}", receipt_id) is not None
        and encode(value) == encode({
            "tool": "submit_request", "status": "committed", "receipt_id": receipt_id,
            "request_id": proposal["request_id"], "proposal_sha256": digest(proposal),
            "authorization_issued": True, "cli_invoked": True, "state_written": True,
            "cli_exit": 0, "generation": proposal["expect_generation"] + 1,
            "snapshot": snapshot, "active": snapshot,
        })
    )


def open_channel(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        sock = os.stat(SOCKET_NAME, dir_fd=fd, follow_symlinks=False)
        if (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700
                or sock.st_uid != os.geteuid() or stat.S_IMODE(sock.st_mode) != 0o600
                or not stat.S_ISSOCK(sock.st_mode) or os.listdir(fd) != [SOCKET_NAME]):
            raise ValueError("w_channel_not_private")
        return fd
    except BaseException:
        os.close(fd)
        raise


def exchange(path, proposal, observed_read, *, timeout=TIMEOUT, e3_stale=False):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(timeout)
            client.connect(str(Path(path) / SOCKET_NAME))
            packet = encode(envelope(proposal, observed_read))
            if len(packet) > LIMIT or client.send(packet) != len(packet):
                return rejection("w_channel_frame_size")
            reply = decode(client.recv(LIMIT + 1))
        if e3_stale:
            if stale_rejected(reply, proposal) or (
                reply.get("code") in ("w_grant_already_consumed", "w_grant_expired", "w_proposal_mismatch")
                and encode(reply) == encode(rejection(reply["code"]))
            ):
                return reply
            return {"tool": "submit_request", "status": "unknown", "code": "e3_cli_outcome_unverified"}
        if success(reply, proposal) or (reply.get("status") in ("rejected", "unknown")):
            return reply
        return rejection("w_channel_invalid_reply")
    except (OSError, ValueError):
        # The caller may already have invoked the CLI. Transport failure is unknown.
        return UNKNOWN.copy()


class Caller:
    """One host-owned grant per private run. Never reopened or retried."""

    def __init__(self, proposal, expected_read, execute, *, deadline, e3_stale=False, lk_drop_local_receipt=False):
        self.proposal = proposal_args(proposal)
        if type(e3_stale) is not bool or (e3_stale and self.proposal["expect_generation"] != 1):
            raise ValueError("invalid_e3_caller_mode_or_generation")
        if type(lk_drop_local_receipt) is not bool or (lk_drop_local_receipt and (
            e3_stale or self.proposal["expect_generation"] != 2 or self.proposal["branch"] != "main"
        )):
            raise ValueError("invalid_lk_caller_mode_or_generation")
        self.lk_drop_local_receipt = lk_drop_local_receipt
        self.e3_stale = e3_stale
        self.expected = encode(envelope(self.proposal, expected_read))
        self.execute = execute
        self.deadline = deadline
        self.claimed = False
        self.authorizations = 0
        self.attempts = 0
        self.receipt = None

    def handle(self, packet):
        self.attempts += 1
        if self.claimed:
            return rejection("w_grant_already_consumed")
        self.claimed = True
        if time.monotonic() >= self.deadline:
            return rejection("w_grant_expired")
        if packet != self.expected:
            return rejection("w_proposal_mismatch")
        self.authorizations += 1
        try:
            # Only host-owned, byte-matched arguments are passed to the CLI adapter.
            observed = self.execute(decode(self.expected)["proposal"])
            outcome = ({"status": "rejected", "code": "stale_conflict"} if self.e3_stale else
                       {"status": "committed", "receipt_id": "w-" + secrets.token_hex(16)})
            reply = observed | outcome | {"tool": "submit_request",
                                "request_id": self.proposal["request_id"],
                                "proposal_sha256": digest(self.proposal),
                                "authorization_issued": True}
            verify = stale_rejected if self.e3_stale else success
            if not verify(reply, self.proposal):
                raise ValueError("w_cli_observation_invalid")
        except (ValueError, OSError) as exc:
            self.error = str(exc)
            if self.lk_drop_local_receipt:
                self.receipt = {"tool": "submit_request", "status": "rejected",
                                "code": "lk_cli_commit_unverified", "authorization_issued": True}
            else:
                self.receipt = {"tool": "submit_request", "status": "unknown",
                                "code": "w_cli_outcome_unverified", "authorization_issued": True}
        else:
            self.receipt = reply
            if self.lk_drop_local_receipt:
                return None  # Listener closes without sending the verified host receipt.
        return self.receipt


class Listener:
    """Polled on the host process loop. The mount contains only this socket."""

    def __init__(self, path, caller, stack: ExitStack):
        self.caller = caller
        self.endpoint = Path(path) / SOCKET_NAME
        Path(path).mkdir(mode=0o700)
        self.socket = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET))
        self.socket.bind(str(self.endpoint))
        self.endpoint.chmod(0o600)
        self.socket.listen(1)
        self.socket.setblocking(False)
        self.peer = None
        self.receipt_dropped = False
        stack.callback(self.close_peer)

    def close_peer(self):
        if self.peer is not None:
            self.peer.close()
            self.peer = None

    def poll(self):
        try:
            if self.peer is None:
                self.peer, _ = self.socket.accept()
                self.peer.setblocking(False)
            packet = self.peer.recv(LIMIT + 1)
        except BlockingIOError:
            return
        except OSError:
            self.close_peer()
            self.caller.claimed = True
            return
        try:
            reply = self.caller.handle(packet)
            if reply is None:
                self.close_peer()
                self.receipt_dropped = True
            else:
                self.peer.send(encode(reply))
        except OSError:
            # A disconnected consumer cannot undo the host decision.
            pass
        finally:
            self.close_peer()

    def replay(self, packet):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(0.5)
            client.connect(str(self.endpoint))
            client.sendall(packet)
            self.poll()
            return decode(client.recv(LIMIT + 1))
