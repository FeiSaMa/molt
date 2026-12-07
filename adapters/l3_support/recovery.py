"""Restart variants over records produced at the real adapter dispatch site."""

import os

from . import observer
from .evidence import Failure, inventory, require


def restart(ev, orch, prepared, path, caller, live, recorder_rows, *, case):
    state = caller.parent
    pins = list(state.glob(".intent-*.claim"))
    require(len(pins) == 1, "exactly one stable pin claim expected")
    pin = pins[0]
    record = path.read_bytes()
    pin_bytes = pin.read_bytes()
    calls = live.dispatches
    ingress = recorder_rows()

    def refusal(variant, *, prepare=prepared, rec=path, claim=caller, inspect=False):
        before = inventory(state)
        try:
            if inspect:
                orch.inspect(rec)
            else:
                orch.execute(prepare, rec, claim, live, "l3-restart")
        except orch.AdapterError as exc:
            require(exc.code in {"dispatch_unknown", "record_invalid", "record_missing"},
                    f"restart {variant} unexpected refusal: {exc.code}")
            ev.event("restart_refusal", variant=variant, code=exc.code, facts=exc.facts,
                     same_storage=inventory(state) == before, endpoint_delta=len(recorder_rows()) - len(ingress))
        else:
            raise Failure(f"restart {variant} was not refused")
        require(live.dispatches == calls and inventory(state) == before,
                f"restart {variant} dispatched or modified durable storage")

    if case == "05":
        pin.write_bytes(b"invalid stable pin claim\n")
        refusal("corrupt_stable_pin", rec=state / "new-record.json", claim=state / "new-caller.claim")
    else:
        refusal("intact_partial_record")
        refusal("alternate_record_and_caller", rec=state / "new-record.json", claim=state / "new-caller.claim")
        # Record/caller identity is not mutable recovery authority. Changed
        # pin/correlation evidence is inspected, never submitted as a new pin.
        refusal("changed_export_location", prepare={**prepared, "export_path": str(state / "other-export")})
        changed = {**prepared, "head": "not-the-original-head"}
        refusal("changed_correlation", prepare=changed)
        renamed = path.with_name("renamed-record.json")
        path.rename(renamed)
        refusal("renamed_record", rec=state / "restart.json")
        renamed.rename(path)
        path.write_bytes(b"corrupt record\n")
        refusal("corrupt_record")
        path.write_bytes(record)
        pin.write_bytes(b"invalid stable pin claim\n")
        refusal("corrupt_stable_pin", rec=state / "new-record.json", claim=state / "new-caller.claim")
        pin.write_bytes(pin_bytes)
        path.unlink()
        pin.unlink()
        caller.unlink()
        refusal("record_and_all_claims_missing_inspect_only", inspect=True)
        owner_death(ev, orch, prepared, path, caller, live, refusal)
    require(recorder_rows() == ingress, "fixture endpoint observed additional restart ingress")
    observer.require_zero()


def owner_death(ev, orch, prepared, rec, caller, live, refusal):
    pid = os.fork()
    if pid == 0:
        os.environ["MOLT_ADAPTER_CRASH_BEFORE_SEND"] = "1"
        try:
            orch.execute(prepared, rec, caller, live, "l3-faulted-owner")
        finally:
            os._exit(99)
    _, status = os.waitpid(pid, 0)
    require(os.waitstatus_to_exitcode(status) == 9, "pre-send owner death was not observed")
    ev.event("owner_death_before_send", pid=pid, exit_code=9)
    refusal("dead_owner_pre_send")


def contend(orch, prepared, claim, ev):
    """Called in start_session/thread while the original owner is executing."""
    pid = os.fork()
    if pid == 0:
        try:
            orch.execute(prepared, claim.parent / "live-contender.json", claim.parent / "alternate.claim",
                         NoSend(), "l3-contender")
        except orch.AdapterError as exc:
            os._exit(0 if exc.code == "dispatch_unknown" else 98)
        finally:
            os._exit(99)
    _, status = os.waitpid(pid, 0)
    require(os.waitstatus_to_exitcode(status) == 0, "live contender was not rejected before transport")
    ev.event("live_contender_refused", pid=pid, owner_pid=os.getpid())


class NoSend:
    def __getattr__(self, _name):
        raise Failure("restart reached transport")
