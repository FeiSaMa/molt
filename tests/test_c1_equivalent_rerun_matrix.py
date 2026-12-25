"""Offline rerun orchestration tests. Executors never launch real processes."""

import hashlib
import json
from pathlib import Path

import pytest

from tools.c1_equivalent import real_r
from tools.c1_equivalent import rerun_matrix as rm


@pytest.fixture
def options(tmp_path):
    argv = ["--evidence-root", str(tmp_path / "evidence")]
    for role in rm.DEFAULT_ASSETS:
        path = tmp_path / role
        path.write_text(role)
        path.chmod(0o700)
        argv.extend([f"--{role}", str(path), f"--{role}-sha256",
                     hashlib.sha256(role.encode()).hexdigest()])
    return argv


def load_manifest(options):
    root = Path(options[options.index("--evidence-root") + 1])
    return json.loads(next(root.glob("*/manifest.json")).read_text())


def fake_executor(verdicts, calls):
    def execute(row, directory):
        calls.append(row["case"])
        verdict = verdicts.get(row["case"], "PASS")
        path = Path(row["evidence_dir"])
        path.mkdir()
        (path / "RESULT.json").write_text(json.dumps({
            **rm.MARKERS, "verdict": verdict, "reason": "synthetic_test",
        }))
        return {"exit_code": {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[verdict],
                "timed_out": False, "remaining_pids": []}
    return execute


def test_defaults_and_selection():
    args = rm.parser().parse_args(["--evidence-root", "/tmp/example"])
    assert args.harness == "both"
    assert args.cases == list(rm.CASES)
    assert args.kernel == rm.DEFAULT_ASSETS["kernel"][0]
    assert args.stock_server_sha256 == rm.DEFAULT_ASSETS["stock-server"][1]
    assert rm.case_selection("E2,R,E2") == ["E2", "R"]


@pytest.mark.parametrize("extra", [["--cases", ""], ["--cases", "all,R"],
                                  ["--cases", "X"], ["--harness", "other"]])
def test_reject_invalid_selection(extra):
    with pytest.raises(SystemExit):
        rm.parser().parse_args(["--evidence-root", "/tmp/example", *extra])


def test_all_commands_match_existing_parsers_and_budgets(options, tmp_path):
    args = rm.parser().parse_args(options)
    plan = rm.build_plan(args, tmp_path)
    assert len(plan) == 16
    flags = {"E2": "e2", "W": "w", "E3": "e3", "E1": "e1_missing_input",
             "LK": "lk", "U1": "u1", "U2": "u2"}
    for row in plan:
        case, harness = row["case"], row["harness"]
        parsed = real_r._parser(**{flags[case]: True} if case in flags else {}).parse_args(row["argv"][3:])
        assert parsed.harness == harness
        assert parsed.ctx_size == 8192 and parsed.threads == 12
        assert parsed.server == (args.patched_server if harness == "codex" else args.stock_server)
        extended = harness == "codex" and case not in ("R", "E2")
        assert parsed.probe_deadline == (240 if extended else 150 if harness == "codex" else 120)
        assert parsed.max_tokens == (1024 if extended else 512)
        assert parsed.empty_base_instructions == (harness == "codex")
        expected = (300 if extended else 205 if case == "E2" else 190) if harness == "codex" else (175 if case in ("E2", "E1") else 190)
        assert row["case_budget_seconds"] == expected
        assert row["timeout_seconds"] == expected + 30


def test_dry_run_never_executes(options, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("dry run started a process")
    monkeypatch.setattr(rm.subprocess, "Popen", forbidden)
    assert rm.main([*options, "--dry-run"], executor=forbidden) == 1
    manifest = load_manifest(options)
    assert manifest["summary"] == {"PASS": 0, "FAIL": 0, "BLOCKED": 16}
    assert all(row["reason"] == "dry_run_not_executed" for row in manifest["cases"])
    assert len(manifest["git_head"]) == 40
    assert manifest["assets"]["model"]["actual_sha256"]
    assert manifest["formal"] is False and manifest["c1_status"] == "unmet"
    assert manifest["started_at"] and manifest["finished_at"]
    row = manifest["cases"][0]
    assert row["argv"] and row["exit_code"] is None and row["elapsed_seconds"] == 0
    assert (Path(row["evidence_dir"]).parent / "SUMMARY.md").is_file()


@pytest.mark.parametrize("mode", ["missing", "mismatch", "relative", "bad_hash"])
def test_asset_preflight_fails_closed(options, mode):
    calls = []
    if mode == "missing":
        options += ["--kernel", "/missing/kernel"]
    elif mode == "mismatch":
        options += ["--kernel-sha256", "0" * 64]
    elif mode == "relative":
        options += ["--kernel", "relative"]
    else:
        options += ["--kernel-sha256", "broken"]
    assert rm.main(options, executor=fake_executor({}, calls)) == 1
    assert calls == []
    manifest = load_manifest(options)
    assert manifest["preflight_errors"] and manifest["summary"]["BLOCKED"] == 16


@pytest.mark.parametrize("harness,count", [("opencode", 2), ("codex", 2), ("both", 4)])
def test_selected_all_pass(options, harness, count):
    calls = []
    assert rm.main([*options, "--harness", harness, "--cases", "R,U2"],
                   executor=fake_executor({}, calls)) == 0
    assert len(calls) == count
    assert load_manifest(options)["summary"]["PASS"] == count


@pytest.mark.parametrize("fast,expected", [(False, ["R", "E2", "W"]), (True, ["R"])])
def test_failed_and_blocked_summaries(options, fast, expected):
    calls = []
    args = [*options, "--harness", "codex", "--cases", "R,E2,W"]
    assert rm.main(args + (["--fail-fast"] if fast else []), executor=fake_executor(
        {"R": "FAIL", "E2": "BLOCKED"}, calls)) == 1
    assert calls == expected
    summary = load_manifest(options)["summary"]
    assert summary == ({"PASS": 0, "FAIL": 1, "BLOCKED": 2} if fast else
                       {"PASS": 1, "FAIL": 1, "BLOCKED": 1})


@pytest.mark.parametrize("override,verdict", [({"exit_code": 9}, "FAIL"),
    ({"timed_out": True}, "BLOCKED"), ({"remaining_pids": [42]}, "FAIL"),
    ({"interrupted": True}, "BLOCKED")])
def test_false_success_rejected(options, override, verdict):
    def executor(row, directory):
        return {**fake_executor({}, [])(row, directory), **override}
    assert rm.main([*options, "--cases", "R", "--harness", "codex"], executor=executor) == 1
    assert load_manifest(options)["cases"][0]["verdict"] == verdict


def test_missing_result_and_executor_error_continue(options):
    calls = []
    def executor(row, directory):
        calls.append(row["case"])
        if row["case"] == "R":
            raise OSError("cannot start")
        return {"exit_code": 0}
    assert rm.main([*options, "--harness", "opencode", "--cases", "R,E2"], executor=executor) == 1
    assert calls == ["R", "E2"]
    assert load_manifest(options)["summary"]["BLOCKED"] == 2


def test_evidence_safety_and_collision(tmp_path, monkeypatch):
    for path in (Path("relative"), Path("/"), tmp_path / ".." / "x", rm.REPO):
        with pytest.raises((ValueError, OSError)):
            rm.create_run(path)
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(OSError):
        rm.create_run(link / "child")
    original = rm.datetime
    class Clock:
        @staticmethod
        def now(tz):
            return original(2026, 12, 25, tzinfo=tz)
    monkeypatch.setattr(rm, "datetime", Clock)
    directory = rm.create_run(target)
    (directory / "keep").write_text("existing evidence")
    second = rm.create_run(target)
    assert second != directory
    assert second.name.endswith("-0002")
    assert (directory / "keep").read_text() == "existing evidence"


def test_repeated_runs_get_distinct_directories(tmp_path):
    assert rm.create_run(tmp_path) != rm.create_run(tmp_path)


@pytest.mark.parametrize("module_name,dispatch", [
    ("real_r", {}), ("real_e2", {"e2": True}),
    ("real_w", {"w": True}), ("real_e3", {"e3": True}),
    ("real_e1_input", {"e1_missing_input": True}), ("real_lk", {"lk": True}),
    ("real_u1", {"u1": True}), ("real_u2", {"u2": True}),
])
def test_existing_wrappers_keep_their_real_r_dispatch(monkeypatch, module_name, dispatch):
    module = __import__(f"tools.c1_equivalent.{module_name}", fromlist=["main"])
    received = {}

    def fake_main(argv=None, **kwargs):
        received.update(argv=argv, kwargs=kwargs)
        return 17

    monkeypatch.setattr(real_r, "main", fake_main)
    assert module.main(["--sentinel"]) == 17
    assert received["argv"] == ["--sentinel"]
    assert received["kwargs"] == dispatch


@pytest.mark.parametrize("result", [[], {"verdict": "PASS"},
    {**rm.MARKERS, "formal": True, "verdict": "PASS", "reason": "bad"},
    {**rm.MARKERS, "diagnostic": 1, "verdict": "PASS", "reason": "bad"},
    {**rm.MARKERS, "verdict": "PASS", "reason": None}])
def test_invalid_result_never_passes(options, result):
    def executor(row, directory):
        path = Path(row["evidence_dir"])
        path.mkdir()
        (path / "RESULT.json").write_text(json.dumps(result))
        return {"exit_code": 0}
    assert rm.main([*options, "--cases", "R", "--harness", "codex"], executor=executor) == 1
    assert load_manifest(options)["summary"]["BLOCKED"] == 1


@pytest.mark.parametrize("force_kill", [False, True])
def test_executor_timeout_cleanup_without_real_process(tmp_path, monkeypatch, force_kill):
    class Child:
        pid = 987654321
        returncode = None
        terminated = False
        killed = False

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminated = True
            if not force_kill:
                self.returncode = -15

        def kill(self):
            self.killed = True
            self.returncode = -9

        def wait(self, timeout):
            return self.returncode

    child = Child()
    popen_calls = []
    def popen(argv, **kwargs):
        popen_calls.append((argv, kwargs))
        return child
    original = Path.read_text
    def read_text(path, *args, **kwargs):
        if str(path) == f"/proc/{child.pid}/stat":
            return f"{child.pid} (fake) " + " ".join(["S", "1"] + ["0"] * 17 + ["1234"])
        return original(path, *args, **kwargs)
    ticks = iter(range(0, 1000, 2))
    monkeypatch.setattr(rm.subprocess, "Popen", popen)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(rm, "process_tree", lambda known: {})
    monkeypatch.setattr(rm.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(rm.time, "sleep", lambda seconds: None)
    argv = ["fake", "; touch injected"]
    receipt = rm.execute({"argv": argv, "harness": "codex", "case": "R",
                          "timeout_seconds": 0}, tmp_path)
    assert receipt["timed_out"] is True
    assert child.terminated and child.killed == force_kill
    assert receipt["exit_code"] == (-9 if force_kill else -15)
    assert popen_calls[0][0] == argv
    assert popen_calls[0][1]["start_new_session"] is True
    assert "shell" not in popen_calls[0][1]
