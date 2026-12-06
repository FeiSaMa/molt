"""The public molt CLI is the adapter's only molt interface."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .errors import AdapterError


class MoltCLI:
    def __init__(self, executable: str, workspace: Path, timeout: float = 30):
        self.executable = executable
        self.workspace = Path(workspace).resolve()
        self.timeout = timeout

    def _run(self, argv, expect=(0,)) -> subprocess.CompletedProcess:
        env = {key: value for key, value in os.environ.items() if not key.startswith("MOLT_")}
        if "MOLT_KERNEL_BIN" in os.environ:
            env["MOLT_KERNEL_BIN"] = os.environ["MOLT_KERNEL_BIN"]
        try:
            result = subprocess.run(
                [self.executable, *argv], capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=self.timeout, env=env, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise AdapterError("molt_cli_error", "molt CLI invocation failed") from None
        if result.returncode not in expect:
            code, detail = {
                2: ("input_unavailable", "molt CLI validation failed"),
                3: ("commit_conflict", "molt CLI reported a conflict"),
                4: ("commit_unknown", "molt CLI requires recovery"),
            }.get(result.returncode, ("molt_cli_error", "molt CLI failed"))
            facts = {"returncode": result.returncode}
            # Only this exact diagnostic attributes the ID to the current write.
            # An unrelated pending request diagnostic never supplies attribution.
            needs_recovery = re.fullmatch(
                r"error: request ([A-Za-z0-9._:-]{1,128}) needs recovery\n?", result.stderr,
            )
            if code == "commit_unknown" and argv[3:4] == ["commit-files"] and needs_recovery:
                facts["molt_kernel_request_id"] = needs_recovery[1]
            if code == "commit_conflict":
                for stale in ("stale generation", "stale branch head"):
                    if result.stderr.strip() == f"error: {stale}":
                        facts["diagnostic"] = stale
            raise AdapterError(code, detail, facts)
        return result

    def version_profile(self) -> dict:
        executable = shutil.which(self.executable)
        if executable is None:
            raise AdapterError("input_unavailable", "molt executable not found")
        path = Path(executable).resolve()
        try:
            with path.open("rb") as file:
                digest = hashlib.file_digest(file, "sha256").hexdigest()
        except OSError:
            raise AdapterError("input_unavailable", "molt executable unreadable") from None
        version = self._run(["--version"]).stdout.strip()
        if not version or len(version) > 200 or len(version.splitlines()) != 1:
            raise AdapterError("molt_cli_error", "invalid molt version")
        return {"version": version, "executable": str(path), "sha256": digest}

    def _json(self, *argv) -> dict:
        result = self._run(["version", "--workspace", str(self.workspace), *argv])
        try:
            value = json.loads(result.stdout)
        except (ValueError, RecursionError):
            value = None
        if not isinstance(value, dict):
            raise AdapterError("molt_cli_error", "invalid molt CLI JSON object")
        return value

    def status(self) -> dict:
        return self._json("status")

    def show(self, snapshot: str) -> dict:
        return self._json("show", "--", snapshot)

    def export(self, snapshot: str, into: Path) -> dict:
        return self._json("export", "--into", str(Path(into).absolute()), "--", snapshot)

    def commit_files(self, root: Path, manifest: Path, branch: str,
                     expect_generation: int, expect_head: str) -> dict:
        if (type(expect_generation) is not int or expect_generation < 1
                or not isinstance(expect_head, str) or not expect_head or expect_head.startswith("-")
                or not isinstance(branch, str) or not branch or branch.startswith("-")):
            raise AdapterError("commit_not_authorized", "existing branch guards required")
        return self._json(
            "commit-files", "--root", str(Path(root).absolute()),
            "--manifest", str(Path(manifest).absolute()), "--branch", branch,
            "--expect-generation", str(expect_generation), "--expect-head", expect_head,
            "--include-request-id",
        )

    def request_status(self, request_id: str) -> dict:
        return self._json("request-status", "--", request_id)

    def audit(self, event: str) -> dict:
        return self._json("audit", "--", event)
