"""Stable root entry point for running the shared conformance suite.

The suite itself stays under ``adapters/conformance/tests``; this module only
invokes pytest from the repository root, passes through pytest arguments, and
maps the result to explicit exit codes (0 ok, 1 failed, 2 timeout, 3 skipped
with ``--fail-on-skip``).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUITE = "adapters/conformance/tests"
DEFAULT_TIMEOUT = 300.0

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_TIMEOUT = 2
EXIT_SKIPPED = 3

USAGE = """\
usage: python -m conformance [--timeout SECONDS] [--fail-on-skip] [-- PYTEST_ARGS...]

Run the shared adapter conformance suite (adapters/conformance/tests) from the
repository root. Remaining arguments are passed through to pytest.

Exit codes:
  0  pytest succeeded (skips are reported in the summary line)
  1  pytest failed or wrapper usage was invalid
  2  pytest did not finish within the timeout
  3  pytest succeeded but skipped tests were present and --fail-on-skip was given
"""

_SKIPPED_RE = re.compile(r"\b(\d+) skipped\b")


@dataclass(frozen=True)
class Outcome:
    returncode: int
    skipped: int
    timed_out: bool = False


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    stdout: str
    stderr: str


def build_command(
    pytest_args: tuple[str, ...] = (), python: str | None = None
) -> list[str]:
    executable = python or sys.executable
    return [executable, "-m", "pytest", "-rs", SUITE, *pytest_args]


def parse_skipped(output: str) -> int:
    for line in reversed(output.splitlines()):
        if not line.strip():
            continue
        match = _SKIPPED_RE.search(line)
        return int(match[1]) if match else 0
    return 0


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def run(
    pytest_args: tuple[str, ...] = (),
    *,
    timeout: float = DEFAULT_TIMEOUT,
    cwd: Path = ROOT,
) -> Result:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        completed = subprocess.run(
            build_command(pytest_args),
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = _text(exc.stdout)
        stderr = _text(exc.stderr)
        skipped = parse_skipped(stdout + stderr)
        return Result(
            Outcome(EXIT_TIMEOUT, skipped, timed_out=True), stdout, stderr
        )
    skipped = parse_skipped(completed.stdout) or parse_skipped(completed.stderr)
    return Result(
        Outcome(completed.returncode, skipped),
        completed.stdout,
        completed.stderr,
    )


def _parse_timeout(raw: str) -> float | None:
    try:
        value = float(raw)
    except ValueError:
        return None
    if value <= 0 or value != value or value == float("inf"):
        return None
    return value


def _write_result(result: Result) -> None:
    for stream, text in ((sys.stdout, result.stdout), (sys.stderr, result.stderr)):
        if text:
            stream.write(text)
            if not text.endswith("\n"):
                stream.write("\n")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    timeout = DEFAULT_TIMEOUT
    fail_on_skip = False
    passthrough: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        if arg == "--":
            passthrough.extend(args[index + 1 :])
            break
        if arg in {"-h", "--help"}:
            print(USAGE)
            return EXIT_OK
        if arg == "--timeout" or arg.startswith("--timeout="):
            if arg == "--timeout":
                if index + 1 >= len(args):
                    print("conformance: --timeout requires a value", file=sys.stderr)
                    return EXIT_FAILED
                raw = args[index + 1]
                index += 2
            else:
                raw = arg.split("=", 1)[1]
                index += 1
            parsed = _parse_timeout(raw)
            if parsed is None:
                print(f"conformance: invalid timeout {raw!r}", file=sys.stderr)
                return EXIT_FAILED
            timeout = parsed
            continue
        if arg == "--fail-on-skip":
            fail_on_skip = True
            index += 1
            continue
        passthrough.append(arg)
        index += 1

    result = run(tuple(passthrough), timeout=timeout)
    _write_result(result)
    outcome = result.outcome
    if outcome.timed_out:
        print(f"conformance: TIMEOUT after {timeout:g}s", file=sys.stderr)
        return EXIT_TIMEOUT
    if outcome.returncode != 0:
        print(
            f"conformance: FAILED exit={outcome.returncode} skipped={outcome.skipped}",
            file=sys.stderr,
        )
        return EXIT_FAILED
    if outcome.skipped and fail_on_skip:
        print(
            f"conformance: SKIPPED count={outcome.skipped} (--fail-on-skip)",
            file=sys.stderr,
        )
        return EXIT_SKIPPED
    print(f"conformance: OK skipped={outcome.skipped}")
    return EXIT_OK
