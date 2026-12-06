"""The public molt CLI is the adapter's only molt interface."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .errors import AdapterError

_FAILURE_CODES = {2: "input_unavailable", 3: "commit_conflict", 4: "commit_unknown"}
_FAILURE_DETAILS = {
    "input_unavailable": "molt CLI validation failed",
    "commit_conflict": "molt CLI reported a conflict",
    "commit_unknown": "molt CLI requires recovery",
    "molt_cli_error": "molt CLI failed",
}
_REQUEST_ID = r"([A-Za-z0-9._:-]{1,128})"
_NEEDS_RECOVERY = re.compile(rf"error: request {_REQUEST_ID} needs recovery\n?")
_PENDING_REQUEST = re.compile(
    rf"error: pending request {_REQUEST_ID}; query request-status or run recover\n?"
)


def classify_failure(rc: int, stderr: str) -> tuple[str, str | None]:
    """Classify CLI failure and parse a reported ID without assigning ownership."""
    code = _FAILURE_CODES.get(rc, "molt_cli_error")
    if rc == 4:
        reported = _NEEDS_RECOVERY.fullmatch(stderr) or _PENDING_REQUEST.fullmatch(stderr)
        if reported:
            return code, reported[1]
    return code, None


class MoltCLI:
    def __init__(self, executable: str | Path, workspace: Path, timeout: float = 30):
        self.executable = os.fspath(executable)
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
            code, reported_id = classify_failure(result.returncode, result.stderr)
            facts = {"returncode": result.returncode}
            # A pending request from an earlier write does not belong to this call.
            if reported_id and argv[3:4] == ["commit-files"] and _NEEDS_RECOVERY.fullmatch(result.stderr):
                facts["molt_kernel_request_id"] = reported_id
            if code == "commit_conflict":
                for stale in ("stale generation", "stale branch head"):
                    if result.stderr.strip() == f"error: {stale}":
                        facts["diagnostic"] = stale
            raise AdapterError(code, _FAILURE_DETAILS[code], facts)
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
                     expect_generation: int, expect_head: str, *, allow_replay: bool = False) -> dict:
        if allow_replay is not False:
            raise AdapterError("commit_not_authorized", "local replay is unavailable in adapter v0")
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
