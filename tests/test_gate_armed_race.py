"""Regression: the gate handshake is published atomically and read completely.

``tests/test_real_harness_pinned_inputs.py`` used to write four lines straight
into ``armed.txt`` and wait for ``Path.exists()``; a reader could observe the
file after one line and fail with ``KeyError: 'home'`` (reproduced 14/200 on
this host, 1/800 with a 5 ms poll).  The wrapper now writes a sibling temporary
file and ``mv``s it into place, and the readers poll for the complete key set
instead of trusting existence.  These tests exercise that contract directly,
without the kernel, sandbox or harness binaries, in every ordinary run.
"""

from __future__ import annotations

import os
import random
import subprocess
import threading
import time
from pathlib import Path

from test_real_harness_pinned_inputs import ARMED_KEYS, Gate, parse_armed

STRESS_ROUNDS = 200
HANDSHAKE = ("pid", "cwd", "argv", "home")


def _stub_harness(directory: Path) -> Path:
    stub = directory / "real-opencode"
    stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    stub.chmod(0o700)
    return stub


def _write_later(path: Path, text: str, delay: float) -> threading.Thread:
    def finish() -> None:
        time.sleep(delay)
        path.write_text(text, encoding="utf-8")

    thread = threading.Thread(target=finish)
    thread.start()
    return thread


def test_wrapper_publishes_complete_handshake_immediately(tmp_path: Path) -> None:
    """200 write-then-read rounds must never expose a partial handshake."""
    gate = Gate(tmp_path / "gate")
    stub = _stub_harness(tmp_path)
    partial: list[str] = []
    for round_number in range(STRESS_ROUNDS):
        gate.armed.unlink(missing_ok=True)
        gate.release.unlink(missing_ok=True)
        environment = {
            **os.environ,
            **gate.environment(stub),
            "PWD": str(tmp_path),
        }
        process = subprocess.Popen(
            [str(gate.wrapper), "debug", "agents"],
            cwd=tmp_path,
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            armed = None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    text = gate.armed.read_text(encoding="utf-8")
                except FileNotFoundError:
                    time.sleep(0)
                    continue
                parsed = parse_armed(text)
                if parsed is None:
                    partial.append(f"round {round_number}: {text!r}")
                    break
                armed = parsed
                break
            assert armed is not None, "gate never armed"
            assert armed.keys() == ARMED_KEYS
            assert all(armed.values())
            gate.release_gate()
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        leftovers = sorted(name.name for name in gate.directory.glob("armed.txt.tmp.*"))
        assert leftovers == [], leftovers
    assert partial == []


def test_readers_retry_until_handshake_is_complete(tmp_path: Path) -> None:
    """``read_armed`` must not split a half-written file: wait, never KeyError."""
    gate = Gate(tmp_path / "gate")
    rng = random.Random(20261202)
    for _ in range(STRESS_ROUNDS):
        lines = [f"{key}={key}-value" for key in HANDSHAKE]
        rng.shuffle(lines)
        gate.armed.write_text("\n".join(lines[:3]) + "\n", encoding="utf-8")
        complete = "\n".join(lines) + "\n"
        delay = rng.uniform(0.0, 0.003)
        writer = _write_later(gate.armed, complete, delay)
        try:
            armed = gate.read_armed(timeout=5)
        finally:
            writer.join()
        assert armed.keys() == ARMED_KEYS
        assert all(armed.values())
        assert set(armed.items()) == {tuple(line.split("=", 1)) for line in lines}
