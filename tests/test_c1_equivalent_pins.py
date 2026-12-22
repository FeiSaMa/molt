"""Offline S1 tests: version CLI capture, pin seeding/verification and E1.

No real CLI/process is launched except a temporary fake executable under
``tmp_path``. No network, kernel, harness or model is touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from adapters.c1_equivalent import version_cli
from tests.test_adapter_import_isolation import _scan
from tools.c1_equivalent import collect, orchestrator, pins, verify

HEX40 = "1" * 40
SNAPSHOT = "a" * 64
STATE_ID = "sha256:" + "1" * 64
EVENT = "sha256:" + "2" * 64
REQUEST_ID = "synthetic-versions-506abbe7-7c24-4259-a876-42dda981d016"
FILES = {
    "a.txt": b"alpha\n",
    "dir/b.bin": b"\x00\x01binary\xff\n",
}


def _args_after_workspace(argv: list[str], workspace: str) -> list[str]:
    index = argv.index("--workspace")
    assert argv[index + 1] == workspace
    return argv[index + 2 :]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeCli:
    def __init__(
        self,
        workspace: str,
        files: dict[str, bytes] | None = None,
        *,
        exit_overrides: dict[str, int] | None = None,
        raw_overrides: dict[str, bytes] | None = None,
        status_override: object | None = None,
        show_override: object | None = None,
        export_snapshot: str | None = None,
        export_files: dict[str, bytes] | None = None,
    ) -> None:
        self.workspace = workspace
        self.files = dict(FILES if files is None else files)
        self.exit_overrides = dict(exit_overrides or {})
        self.raw_overrides = dict(raw_overrides or {})
        self.status_override = status_override
        self.show_override = show_override
        self.export_snapshot = export_snapshot
        self.export_files = self.files if export_files is None else export_files
        self.calls: list[list[str]] = []
        self.committed = False

    def status(self):
        return {
            "state_id": STATE_ID,
            "provenance": "synthetic",
            "generation": int(self.committed),
            "current": {"generation": 1} if self.committed else None,
            "branches": {"main": SNAPSHOT} if self.committed else {},
            "active": SNAPSHOT if self.committed else None,
            "last_event": EVENT if self.committed else None,
            "pending_request": None,
        }

    def _json_receipt(self, argv: list[str], payload: object, exit_code: int = 0):
        data = json.dumps(payload).encode("utf-8")
        return version_cli.CliReceipt(
            argv=tuple(argv),
            cwd="/tmp/fake-cli",
            env_allowlist={"PATH": "/usr/bin"},
            exit_code=exit_code,
            signal=None,
            stdout=data if exit_code == 0 else b"",
            stderr=b"fake-stderr",
            timed_out=False,
            duration_ms=1,
            error=None,
        )

    def __call__(self, argv: list[str]):
        assert isinstance(argv, list)
        assert all(isinstance(item, str) for item in argv)
        self.calls.append(list(argv))
        args = _args_after_workspace(argv, self.workspace)
        command = args[0]
        stage = "ready" if command == "status" and not self.committed else command
        if command in self.exit_overrides:
            code = self.exit_overrides[command]
            return version_cli.CliReceipt(
                argv=tuple(argv),
                cwd="/tmp/fake-cli",
                env_allowlist={"PATH": "/usr/bin"},
                exit_code=code,
                signal=None,
                stdout=b"partial-out",
                stderr=(
                    f"error: request {REQUEST_ID} needs recovery".encode()
                    if command == "commit-files" and code == 4 else b"partial-err"
                ),
                timed_out=False,
                duration_ms=1,
                error=None,
            )
        if stage in self.raw_overrides:
            raw = self.raw_overrides[stage]
            return version_cli.CliReceipt(
                argv=tuple(argv),
                cwd="/tmp/fake-cli",
                env_allowlist={"PATH": "/usr/bin"},
                exit_code=0,
                signal=None,
                stdout=raw,
                stderr=b"raw-stderr",
                timed_out=False,
                duration_ms=1,
                error=None,
            )
        if command == "init":
            return self._json_receipt(argv, {
                "workspace": self.workspace, "state": str(Path(self.workspace) / "state"),
                "provenance": "synthetic",
            })
        if command == "commit-files":
            self.committed = True
            return self._json_receipt(argv, {
                "snapshot": SNAPSHOT, "changed": True, "request_id": REQUEST_ID,
                "event": EVENT, "current": {"generation": 1},
            })
        if command == "status":
            payload = self.status()
            if self.committed and self.status_override is not None:
                payload = self.status_override
            return self._json_receipt(argv, payload)
        if command == "show":
            payload = self.show_override
            if payload is None:
                files = {
                    rel: {"sha256": f"sha256:{_sha(data)}", "size": len(data)}
                    for rel, data in self.files.items()
                }
                payload = {"snapshot": SNAPSHOT, "descriptor": {"files": files}, "files": files}
            return self._json_receipt(argv, payload)
        if command == "export":
            into = Path(args[args.index("--into") + 1])
            snapshot = args[args.index("--") + 1]
            tree = into / "tree-1"
            tree.mkdir(mode=0o700)
            for rel, data in self.export_files.items():
                target = tree / Path(*rel.split("/"))
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with open(target, "xb") as handle:
                    handle.write(data)
            return self._json_receipt(
                argv,
                {"snapshot": self.export_snapshot or snapshot, "tree": str(tree)},
            )
        raise AssertionError(f"unexpected command: {args}")


def _seed_spec(tmp_path: Path, *, seed_files=None, **overrides) -> pins.SeedSpec:
    tmp_path.mkdir(parents=True, exist_ok=True)
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700, exist_ok=True)
    seed_root = tmp_path / "seed-root"
    seed_root.mkdir(mode=0o700, exist_ok=True)
    manifest = tmp_path / "manifest.json"
    seed_files = FILES if seed_files is None else seed_files
    manifest.write_text(json.dumps(list(seed_files)), encoding="utf-8")
    for rel, data in seed_files.items():
        path = seed_root / rel
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(data)
    export_root = tmp_path / "exports"
    export_root.mkdir(mode=0o700, exist_ok=True)
    values = {
        "workspace": str(workspace),
        "kernel": str(tmp_path / "molt-kernel"),
        "seed_root": str(seed_root),
        "manifest": str(manifest),
        "export_root": str(export_root),
    }
    values.update(overrides)
    return pins.SeedSpec(**values)


def _copy_tree_for_test(src: Path, dst: Path) -> None:
    dst.mkdir(mode=0o700)
    for root, dirs, files in os.walk(src, followlinks=False):
        relative = Path(root).relative_to(src)
        target_dir = dst / relative
        target_dir.mkdir(mode=0o700, exist_ok=True)
        for name in dirs:
            info = os.lstat(Path(root) / name)
            assert stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
        for name in files:
            info = os.lstat(Path(root) / name)
            assert stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            (target_dir / name).write_bytes((Path(root) / name).read_bytes())


@pytest.fixture
def seeded(tmp_path: Path):
    spec = _seed_spec(tmp_path)
    fake = FakeCli(spec.workspace)
    pin = pins.seed_export(spec, fake, pins.SeedGrant(allow_first_activation=True))
    return spec, fake, pin


# ------------------------------------------------------------ version_cli


def _write_fake_executable(tmp_path: Path) -> Path:
    script = tmp_path / "fake-version-cli"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, os, signal, sys, time\n"
        "args = sys.argv[1:]\n"
        "if 'sleep' in args:\n"
        "    time.sleep(10)\n"
        "if 'fail' in args:\n"
        "    sys.stderr.buffer.write(b'fail-raw\\xff')\n"
        "    raise SystemExit(7)\n"
        "if 'signal' in args:\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n"
        "payload = {'argv': args, 'env_keys': sorted(os.environ)}\n"
        "sys.stdout.buffer.write(json.dumps(payload).encode('utf-8'))\n"
        "sys.stderr.buffer.write(b'stderr-raw\\xff')\n",
        encoding="utf-8",
    )
    os.chmod(script, 0o755)
    return script


def test_version_cli_builds_argv_without_shell():
    argv = version_cli.build_version_argv("/tmp/work space", "status")
    assert argv == ["molt", "version", "--workspace", "/tmp/work space", "status"]
    custom = version_cli.build_version_argv(
        "/tmp/w", "show", "--", "snap-a", executable_prefix=(sys.executable, "-m", "x")
    )
    assert custom == [
        sys.executable,
        "-m",
        "x",
        "--workspace",
        "/tmp/w",
        "show",
        "--",
        "snap-a",
    ]
    with pytest.raises(version_cli.CliArgumentError):
        version_cli.build_version_argv("", "status")
    with pytest.raises(version_cli.CliArgumentError):
        version_cli.build_version_argv("/tmp/w", "bad\x00arg")


def test_version_cli_invoke_captures_raw_streams_and_env(tmp_path: Path, monkeypatch):
    script = _write_fake_executable(tmp_path)
    monkeypatch.setenv("MOLT_TEST_SECRET_TOKEN", "must-not-leak")
    workspace = str(tmp_path / "ws with space")
    argv = version_cli.build_version_argv(
        workspace,
        "status",
        executable_prefix=(str(script),),
    )
    receipt = version_cli.invoke(
        workspace,
        argv,
        env_allowlist={"EXTRA_FLAG": "1"},
        executable_prefix=(str(script),),
    )
    assert receipt.ok
    assert receipt.exit_code == 0 and receipt.signal is None
    assert not receipt.timed_out and receipt.error is None
    assert receipt.argv == tuple(argv)
    assert receipt.stderr == b"stderr-raw\xff"
    assert "MOLT_TEST_SECRET_TOKEN" not in receipt.env_allowlist
    assert receipt.env_allowlist["EXTRA_FLAG"] == "1"
    data = json.loads(receipt.stdout.decode("utf-8"))
    assert data["argv"] == ["--workspace", workspace, "status"]
    assert "MOLT_TEST_SECRET_TOKEN" not in data["env_keys"]
    evidence = receipt.to_evidence()
    assert evidence["stdout_size"] == len(receipt.stdout)
    assert evidence["stdout_sha256"] == _sha(receipt.stdout)
    assert len(receipt.canonical_digest()) == 64
    assert receipt.canonical_digest() == receipt.canonical_digest()

    failed = version_cli.invoke(
        workspace,
        version_cli.build_version_argv(
            workspace, "fail", executable_prefix=(str(script),)
        ),
        executable_prefix=(str(script),),
    )
    assert not failed.ok
    assert failed.exit_code == 7 and failed.signal is None
    assert failed.stderr == b"fail-raw\xff"

    signalled = version_cli.invoke(
        workspace,
        version_cli.build_version_argv(
            workspace, "signal", executable_prefix=(str(script),)
        ),
        executable_prefix=(str(script),),
    )
    assert not signalled.ok
    assert signalled.exit_code is None and signalled.signal == 9

    timed = version_cli.invoke(
        workspace,
        version_cli.build_version_argv(
            workspace, "sleep", executable_prefix=(str(script),)
        ),
        deadline_seconds=0.2,
        executable_prefix=(str(script),),
    )
    assert not timed.ok and timed.timed_out
    assert timed.exit_code is None and timed.signal is None
    assert timed.duration_ms < 5000


def test_version_cli_invoke_rejects_bad_inputs(tmp_path: Path):
    with pytest.raises(version_cli.CliArgumentError):
        version_cli.invoke("/tmp/w", ["relative/exe"], executable_prefix=None)
    with pytest.raises(version_cli.CliArgumentError):
        version_cli.invoke("/tmp/w", "not-a-list")  # type: ignore[arg-type]
    with pytest.raises(version_cli.CliArgumentError):
        version_cli.invoke("/tmp/w", ["molt", "version"], deadline_seconds=0)
    prefix = ("/usr/bin/true",)
    with pytest.raises(version_cli.CliArgumentError):
        version_cli.invoke("/tmp/w", ["/usr/bin/false"], executable_prefix=prefix)


# ------------------------------------------------------------ seed / pin


def test_seed_export_command_order_and_pin(seeded):
    spec, fake, pin = seeded
    commands = []
    for call in fake.calls:
        args = _args_after_workspace(call, spec.workspace)
        commands.append(args)
    assert commands[0] == ["init", "--kernel", spec.kernel, "--synthetic"]
    assert commands[1] == ["status"]
    assert commands[2] == [
        "commit-files",
        "--root",
        spec.seed_root,
        "--manifest",
        spec.manifest,
        "--expect-generation",
        "0",
        "--include-request-id",
    ]
    assert commands[3] == ["status"]
    assert commands[4] == ["show", "--", SNAPSHOT]
    assert commands[5] == ["export", "--into", spec.export_root, "--", SNAPSHOT]
    assert len(fake.calls) == 6
    assert all(call[0] in ("molt",) for call in fake.calls)
    assert pin.state_id == STATE_ID
    assert pin.snapshot_id == SNAPSHOT
    assert pin.generation == 1
    assert pin.branch == "main"
    assert pin.files == {
        rel: {"sha256": _sha(data), "size": len(data)}
        for rel, data in FILES.items()
    }
    assert Path(pin.export_root).is_dir()
    assert pin.export_root == pin.export_tree
    assert pin.export_parent == str(Path(spec.export_root).resolve())


def test_seed_export_requires_grant_before_any_cli_call(tmp_path: Path):
    spec = _seed_spec(tmp_path)
    fake = FakeCli(spec.workspace)
    with pytest.raises(pins.SeedError) as excinfo:
        pins.seed_export(spec, fake, None)
    assert excinfo.value.error_code == "seed_not_authorized"
    assert fake.calls == []
    with pytest.raises(pins.SeedError) as excinfo:
        pins.seed_export(spec, fake, {"allow_first_activation": False})
    assert excinfo.value.error_code == "seed_not_authorized"
    assert fake.calls == []


@pytest.mark.parametrize(
    ("kwargs", "stage", "code"),
    [
        ({"exit_overrides": {"commit-files": 3}}, "commit", "cli_failed"),
        ({"raw_overrides": {"status": b"not-json"}}, "status", "receipt_parse_error"),
        (
            {"raw_overrides": {"show": b'{"snapshot":"x","snapshot":"y"}'}},
            "show",
            "receipt_parse_error",
        ),
        (
            {
                "status_override": {
                    "state_id": "state-1",
                    "provenance": {},
                    "generation": 1,
                    "branches": {"main": SNAPSHOT},
                    "active": SNAPSHOT,
                    "pending_request": "pending",
                }
            },
            "status",
            "receipt_parse_error",
        ),
        (
            {"export_snapshot": "different"},
            "export",
            "receipt_parse_error",
        ),
    ],
)
def test_seed_export_structured_failures(tmp_path: Path, kwargs, stage, code):
    spec = _seed_spec(tmp_path)
    fake = FakeCli(spec.workspace, **kwargs)
    with pytest.raises(pins.SeedError) as excinfo:
        pins.seed_export(spec, fake, pins.SeedGrant(True))
    assert excinfo.value.stage == stage
    assert excinfo.value.error_code == code
    assert excinfo.value.verdict in ("BLOCKED", "FAIL")
    assert isinstance(excinfo.value.to_dict(), dict)


def test_seed_export_rejects_unsafe_export_targets(tmp_path: Path):
    inside = _seed_spec(tmp_path)
    inside_export = Path(inside.workspace) / "exports"
    inside_export.mkdir(mode=0o700)
    spec = _seed_spec(
        tmp_path / "case2",
        workspace=inside.workspace,
        export_root=str(inside_export),
    )
    fake = FakeCli(spec.workspace)
    with pytest.raises(pins.SeedError) as excinfo:
        pins.seed_export(spec, fake, pins.SeedGrant(True))
    assert excinfo.value.error_code == "invalid_private_dir"

    base = tmp_path / "case3"
    base.mkdir()
    public = base / "exports"
    public.mkdir(mode=0o755)
    spec2 = _seed_spec(base, export_root=str(public))
    with pytest.raises(pins.SeedError) as excinfo:
        pins.seed_export(spec2, FakeCli(spec2.workspace), pins.SeedGrant(True))
    assert excinfo.value.error_code == "invalid_private_dir"

    base4 = tmp_path / "case4"
    base4.mkdir()
    real = base4 / "real-exports"
    real.mkdir(mode=0o700)
    link = base4 / "link-exports"
    link.symlink_to(real)
    spec3 = _seed_spec(base4, export_root=str(link))
    with pytest.raises(pins.SeedError) as excinfo:
        pins.seed_export(spec3, FakeCli(spec3.workspace), pins.SeedGrant(True))
    assert excinfo.value.error_code == "invalid_private_dir"


# ------------------------------------------------------------ verify_export


def test_verify_export_positive_and_failure_modes(seeded, tmp_path: Path):
    _, _, pin = seeded
    root = Path(pin.export_root)
    receipt = pins.verify_export(pin, root)
    assert receipt.verdict == "PASS" and receipt.error_code is None
    assert receipt.checked == len(FILES)
    assert receipt.tree_digest_sha256 == receipt.expected_tree_digest_sha256
    assert receipt.facts["mismatch"] == [] and receipt.facts["missing"] == []
    assert receipt.facts["extra"] == []

    # Missing file.
    missing = tmp_path / "missing"
    _copy_tree_for_test(root, missing)
    (missing / "a.txt").unlink()
    result = pins.verify_export(pin, missing)
    assert result.verdict == "FAIL" and result.error_code == "input_unavailable"
    assert result.missing == ("a.txt",)
    assert result.tree_digest_sha256 != result.expected_tree_digest_sha256

    # Equal-length tamper.
    tampered = tmp_path / "tampered"
    _copy_tree_for_test(root, tampered)
    target = tampered / "a.txt"
    data = bytearray(target.read_bytes())
    data[0] ^= 1
    target.write_bytes(bytes(data))
    result = pins.verify_export(pin, tampered)
    assert result.verdict == "FAIL" and result.error_code == "input_unavailable"
    assert "a.txt:sha256" in result.mismatch
    assert result.missing == () and result.extra == ()
    assert result.tree_digest_sha256 != result.expected_tree_digest_sha256

    # Size change.
    resized = tmp_path / "resized"
    _copy_tree_for_test(root, resized)
    with open(resized / "a.txt", "ab") as handle:
        handle.write(b"x")
    result = pins.verify_export(pin, resized)
    assert result.verdict == "FAIL"
    assert "a.txt:size" in result.mismatch and "a.txt:sha256" in result.mismatch

    # Extra file and extra directory.
    extra = tmp_path / "extra"
    _copy_tree_for_test(root, extra)
    (extra / "zzz.txt").write_bytes(b"x")
    (extra / "emptydir").mkdir(mode=0o700)
    result = pins.verify_export(pin, extra)
    assert result.verdict == "FAIL" and result.error_code == "input_unavailable"
    assert "zzz.txt" in result.extra and "emptydir/" in result.extra

    # Symlink (never followed).
    symlinked = tmp_path / "symlinked"
    _copy_tree_for_test(root, symlinked)
    (symlinked / "link").symlink_to(symlinked / "a.txt")
    result = pins.verify_export(pin, symlinked)
    assert result.verdict == "FAIL"
    assert "link:symlink" in result.rejected
    assert "link:symlink" in result.extra

    # Special FIFO.
    fifo_tree = tmp_path / "fifo"
    _copy_tree_for_test(root, fifo_tree)
    os.mkfifo(fifo_tree / "pipe")
    result = pins.verify_export(pin, fifo_tree)
    assert result.verdict == "FAIL"
    assert "pipe:special_file" in result.rejected

    # Hard link inside the copy.
    linked = tmp_path / "hardlinked"
    _copy_tree_for_test(root, linked)
    os.link(linked / "a.txt", linked / "alias.txt")
    result = pins.verify_export(pin, linked)
    assert result.verdict == "FAIL"
    assert any("hardlink" in item for item in result.rejected)

    # Missing root / symlink root / absent tree path.
    result = pins.verify_export(pin, tmp_path / "does-not-exist")
    assert result.verdict == "FAIL" and result.error_code == "input_unavailable"
    assert result.missing == tuple(sorted(FILES))
    root_link = tmp_path / "root-link"
    root_link.symlink_to(root)
    result = pins.verify_export(pin, root_link)
    assert result.verdict == "FAIL"
    assert "<root>:symlink" in result.rejected


# ------------------------------------------------------------ run_e1 / collect


def _writer(tmp_path: Path, *, case_id: str, input_digest: str) -> collect.EvidenceWriter:
    return collect.EvidenceWriter(
        tmp_path / "evidence",
        package_id=f"pkg-{case_id}",
        candidate_id="cand-s1",
        candidate_commit="a" * 40,
        binaries=[
            {
                "harness": "opencode",
                "path": "/tmp/fake-cli",
                "version": "s1-synthetic",
                "sha256": "b" * 64,
            }
        ],
        cases=[
            {
                "case_id": case_id,
                "harness": "opencode",
                "input_sha256": input_digest,
            }
        ],
    )


def _e1_spec(tmp_path: Path, variant: str, case_id: str) -> pins.E1Spec:
    spec = _seed_spec(tmp_path)
    private_parent = tmp_path / "private"
    private_parent.mkdir(mode=0o700)
    return pins.E1Spec(
        seed=spec,
        private_parent=str(private_parent),
        seed_grant=pins.SeedGrant(allow_first_activation=True),
        variant=variant,
        case_id=case_id,
    )


@pytest.mark.parametrize("variant", ["missing", "tampered"])
def test_run_e1_rejection_passes_evaluator_with_zero_counts(tmp_path: Path, variant):
    case_id = f"e1-{variant}"
    spec = _e1_spec(tmp_path, variant, case_id)
    fake = FakeCli(spec.seed.workspace)
    writer = _writer(tmp_path, case_id=case_id, input_digest=("c" if variant == "missing" else "d") * 64)
    observations = pins.run_e1(spec, fake, writer)

    state = orchestrator.evaluate_case_state("E1", observations)
    assert state.verdict == "PASS", state
    assert orchestrator.evaluate_case_outcome("E1", observations) == "PASS"
    observed = observations["observed"]
    assert observed["error_code"] == "input_unavailable"
    assert observed["selected_snapshot"] is None
    assert observed["dispatch_count"] == 0
    assert observed["write_count"] == 0
    assert observed["variant"] == variant
    receipt = observations["receipts"]["integrity_receipt"]
    assert receipt["verdict"] == "FAIL"
    assert receipt["error_code"] == "input_unavailable"
    if variant == "missing":
        assert receipt["missing"] == ["a.txt"]
    else:
        assert "a.txt:sha256" in receipt["mismatch"]

    refs = observations["evidence_refs"]
    assert len(refs) >= 4
    events = writer._events if hasattr(writer, "_events") else None
    package_root = writer.finalize()
    assert events is not None and len(events) == len(refs)
    event_lines = (package_root / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(event_lines) == len(refs)
    ref_set = {(ref["path"], ref["sha256"]) for ref in refs}
    event_ref_set = set()
    saw_cli_raw = False
    for event in map(json.loads, event_lines):
        raw_path = package_root / event["raw_ref"]
        assert raw_path.is_file() and not raw_path.is_symlink()
        raw_bytes = raw_path.read_bytes()
        assert _sha(raw_bytes) == event["raw_sha256"]
        event_ref_set.add((event["raw_ref"], event["raw_sha256"]))
        if event["raw_ref"].endswith("-cli-01.log"):
            assert b"--stdout--" in raw_bytes
            assert b"--stderr--" in raw_bytes
            assert b"fake-stderr" in raw_bytes
            assert b"init" in raw_bytes
            saw_cli_raw = True
    assert ref_set == event_ref_set
    assert saw_cli_raw
    report = verify.verify(package_root)
    assert isinstance(report, dict)
    assert report["schema"] == "C1-IA/1"
    assert "parse:" not in " ".join(report.get("gaps", []))


def test_run_e1_control_reaches_boundary_without_dispatch(tmp_path: Path):
    spec = _e1_spec(tmp_path, "control", "e1-control")
    fake = FakeCli(spec.seed.workspace)
    writer = _writer(tmp_path, case_id="e1-control", input_digest="e" * 64)
    observations = pins.run_e1(spec, fake, writer)
    observed = observations["observed"]
    assert observed["boundary_marker"] == "dispatch_boundary_reached"
    assert observed["selected_snapshot"] == SNAPSHOT
    assert observed["dispatch_count"] == 0 and observed["write_count"] == 0
    assert observations["receipts"]["integrity_receipt"]["verdict"] == "PASS"
    assert orchestrator.evaluate_case_outcome("E1", observations) != "PASS"


def test_run_e1_seed_failure_is_not_expected_rejection(tmp_path: Path):
    spec = _e1_spec(tmp_path, "missing", "e1-seed-fail")
    fake = FakeCli(spec.seed.workspace, exit_overrides={"commit-files": 3})
    writer = _writer(tmp_path, case_id="e1-seed-fail", input_digest="f" * 64)
    observations = pins.run_e1(spec, fake, writer)
    assert observations["observed"]["preflight_error"] == "seed:cli_failed"
    assert orchestrator.evaluate_case_outcome("E1", observations) == "BLOCKED"


def test_run_e1_without_sink_still_returns_evaluable_observations(tmp_path: Path):
    spec = _e1_spec(tmp_path, "tampered", "e1-no-sink")
    fake = FakeCli(spec.seed.workspace)
    observations = pins.run_e1(spec, fake, None)
    assert orchestrator.evaluate_case_outcome("E1", observations) == "PASS"
    assert observations["evidence_refs"]


def test_adapter_import_isolation_includes_new_adapter():
    findings = _scan()
    assert findings["molt"] == []
    assert findings["network"] == []
    assert findings["broker"] == []
    assert findings["unix_socket"] == []


def test_validate_files_payload_accepts_cli_sha256_prefix():
    digest = "a" * 64
    parsed = pins._validate_files_payload(
        {"files": {"notes.txt": {"sha256": f"sha256:{digest}", "size": 6}}},
        "show",
    )
    assert parsed == {"notes.txt": {"sha256": digest, "size": 6}}
    for bad in ("sha256:" + "A" * 64, "sha256:" + "a" * 63, "sha1:" + digest, digest + "0"):
        with pytest.raises(pins.SeedError) as excinfo:
            pins._validate_files_payload(
                {"files": {"notes.txt": {"sha256": bad, "size": 6}}}, "show"
            )
        assert excinfo.value.error_code == "receipt_parse_error"
