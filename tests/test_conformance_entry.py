"""Lightweight checks for the root conformance wrapper entry point."""

from __future__ import annotations

import sys

from conformance import cli


def test_wrapper_collects_shared_conformance_suite(capsys) -> None:
    code = cli.main(["--collect-only", "-q"])
    captured = capsys.readouterr()
    assert code == cli.EXIT_OK, captured.out + captured.err
    assert "adapters/conformance/tests/test_contract.py::" in captured.out
    assert "adapters/conformance/tests" in cli.SUITE
    assert "conformance: OK" in captured.out


def test_build_command_passes_pytest_arguments_through() -> None:
    command = cli.build_command(("-k", "catalog", "-q"), python="/usr/bin/python3")
    assert command == [
        "/usr/bin/python3",
        "-m",
        "pytest",
        "-rs",
        "adapters/conformance/tests",
        "-k",
        "catalog",
        "-q",
    ]
    assert cli.build_command() == [
        sys.executable,
        "-m",
        "pytest",
        "-rs",
        "adapters/conformance/tests",
    ]


def test_parse_skipped_reads_pytest_summary() -> None:
    assert cli.parse_skipped("32 passed in 0.05s\n") == 0
    assert cli.parse_skipped("30 passed, 2 skipped in 0.05s\n") == 2
    assert cli.parse_skipped("    \"3 skipped\" quoted\n32 passed\n") == 0


def test_exit_codes_for_failure_timeout_and_skip(monkeypatch, capsys) -> None:
    def fake_result(outcome: cli.Outcome) -> cli.Result:
        return cli.Result(outcome=outcome, stdout="pytest output\n", stderr="")

    monkeypatch.setattr(
        cli, "run", lambda *args, **kwargs: fake_result(cli.Outcome(1, 0))
    )
    assert cli.main([]) == cli.EXIT_FAILED
    captured = capsys.readouterr()
    assert "conformance: FAILED exit=1 skipped=0" in captured.err

    monkeypatch.setattr(
        cli, "run", lambda *args, **kwargs: fake_result(cli.Outcome(2, 0, timed_out=True))
    )
    assert cli.main([]) == cli.EXIT_TIMEOUT
    captured = capsys.readouterr()
    assert "conformance: TIMEOUT" in captured.err

    monkeypatch.setattr(
        cli, "run", lambda *args, **kwargs: fake_result(cli.Outcome(0, 2))
    )
    assert cli.main(["--fail-on-skip"]) == cli.EXIT_SKIPPED
    captured = capsys.readouterr()
    assert "conformance: SKIPPED count=2" in captured.err
    assert cli.main([]) == cli.EXIT_OK
    captured = capsys.readouterr()
    assert "conformance: OK skipped=2" in captured.out
