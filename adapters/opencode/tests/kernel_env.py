"""Offline L2 fixture using only the real kernel binary and public CLI."""

import json
import os
import shlex
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[3]
CLI = (sys.executable, "-m", "molt")


def kernel_binary() -> Path:
    value = os.environ.get("MOLT_KERNEL_BIN")
    assert value, "set MOLT_KERNEL_BIN to a fault-injection build of molt-kernel"
    binary = Path(value).resolve()
    assert binary.is_file() and os.access(binary, os.X_OK), f"kernel binary unavailable: {binary}"
    return binary


def _env() -> dict[str, str]:
    return {**{key: value for key, value in os.environ.items() if not key.startswith("MOLT_")},
            "MOLT_KERNEL_BIN": str(kernel_binary()), "PYTHONDONTWRITEBYTECODE": "1"}


class Workspace:
    def __init__(self):
        self.kernel = kernel_binary()
        # Keep the Unix socket path short even when pytest's base temp is long.
        tmp_root = Path("/tmp/opencode")
        self._tmp = TemporaryDirectory(prefix="molt-l2-", dir=tmp_root if tmp_root.is_dir() else "/tmp")
        self.root = Path(self._tmp.name)
        self.path = self.root / "workspace"
        self.edits = self.root / "edits"
        self.edits.mkdir(mode=0o700)
        self.manifest = self.root / "files.json"
        self._seed_snapshot = None

    def close(self):
        self._tmp.cleanup()

    def init(self):
        return self.json("init", "--kernel", self.kernel, "--synthetic")

    @contextmanager
    def serve(self, env=None):
        with (self.root / "kernel.log").open("a+") as log, subprocess.Popen(
            [*CLI, "version", "--workspace", self.path, "serve", "--kernel", self.kernel], cwd=REPO,
            env={**_env(), **(env or {})}, stdout=log, stderr=log,
        ) as server:
            try:
                deadline = time.monotonic() + 10
                diagnostic = ""
                while server.poll() is None and time.monotonic() < deadline:
                    rc, _, diagnostic = self.cli("status", timeout=2)
                    if rc == 0:
                        break
                    time.sleep(0.01)
                else:
                    log.seek(0)
                    raise AssertionError(f"kernel {server.pid} did not start: {log.read()} {diagnostic}")
                yield server
            finally:
                if server.poll() is None:
                    server.kill()
                server.wait(timeout=5)

    def cli(self, *args, timeout=15) -> tuple[int, str, str]:
        process = subprocess.run([*CLI, "version", "--workspace", self.path, *map(str, args)],
                                 cwd=REPO, env=_env(), capture_output=True, text=True,
                                 timeout=timeout, check=False)
        return process.returncode, process.stdout, process.stderr

    def json(self, *args):
        rc, out, err = self.cli(*args)
        assert rc == 0, (args, rc, out, err)
        return json.loads(out)

    def molt_wrapper(self) -> Path:
        wrapper = self.root / "molt"
        wrapper.write_text(f'#!/bin/sh\ncd {shlex.quote(str(REPO))} || exit 1\n'
                           f'exec {shlex.join(CLI)} "$@"\n')
        wrapper.chmod(0o700)
        return wrapper

    def _commit(self, files: dict[str, bytes], generation: int, *guards) -> dict:
        for name, data in files.items():
            path = self.edits / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.manifest.write_text(json.dumps(sorted(files)))
        return self.json("commit-files", "--root", self.edits, "--manifest", self.manifest,
                         "--expect-generation", generation, "--include-request-id", *guards)

    def seed(self, files: dict[str, bytes]) -> tuple[dict, dict]:
        receipt = self._commit(files, 0)
        self._seed_snapshot = receipt["snapshot"]
        return receipt, self.status()

    def advance(self, files: dict[str, bytes]) -> dict:
        assert self._seed_snapshot is not None
        return self._commit(files, 1, "--expect-head", self._seed_snapshot)

    def status(self) -> dict:
        return self.json("status")

    def export(self, snapshot: str, into: Path) -> dict:
        into.mkdir(mode=0o700, exist_ok=True)
        return self.json("export", "--into", into, "--", snapshot)

    def history(self) -> list[dict]:
        return self.json("history")

    def request_status(self, request_id: str) -> dict:
        return self.json("request-status", "--", request_id)
