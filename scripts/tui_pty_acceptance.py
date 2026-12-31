#!/usr/bin/env python3
"""Real-PTY acceptance checks for `molt-tui` and the `molt tui` launcher.

The runner builds `molt-tui` offline unless given `--bin`, resolves the `molt`
launcher unless given `--molt-bin` / ``MOLT_BIN`, then launches both inside a
real pseudo-terminal with a temporary HOME/XDG tree, no API credentials, and
deterministic keystrokes. It verifies:

* startup enters the alternate-screen TUI;
* Tab switches Chat -> Tree -> Settings -> Diff -> Chat;
* `?` opens and closes the help overlay without typing into the composer;
* Ctrl+Q restores the terminal and exits 0;
* 80x24 and 120x40 render every primary view without panic;
* a mid-session TIOCSWINSZ resize re-lays out Chat and Diff (including the
  >=120 split threshold) without losing key handling;
* TERM=dumb prints a clear message and exits without entering raw mode;
* non-TTY stdout prints a clear message and exits;
* live mode never presents mock/demo data as real state.
* `molt tui` forwards arguments, starts the same TUI, honors TERM=dumb and
  non-TTY checks, and works offline without network/model access.
* `molt tui --version-workspace <temp-workspace>` against a temporary kernel
  workspace covers Versions (Ctrl+V), draft editing, synthetic commits,
  receipt/request ID, history/audit, fixed pin/read snapshots across commits,
  stale conflict with draft preservation, `b` file recovery, pending request
  `u` recovery through a fault-injection kernel, and 120x40 -> 80x24 resize.

No network or model call is made: the live check removes DEEPSEEK_API_KEY and
MOLT_API_KEY_HELPER and points --base-url at a closed loopback port. All
temporary state lives in a TemporaryDirectory and is removed before exit.
"""

from __future__ import annotations

import argparse
import codecs
import fcntl
import hashlib
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unicodedata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BIN = REPO_ROOT / "target" / "debug" / "molt-tui"
DEFAULT_TIMEOUT = 5.0


class AcceptanceError(RuntimeError):
    """A deterministic PTY acceptance expectation was not met."""


def display_width(character: str) -> int:
    if unicodedata.combining(character):
        return 0
    return 2 if unicodedata.east_asian_width(character) in ("W", "F") else 1


class TerminalScreen:
    """Minimal ANSI terminal emulator for the sequences ratatui/crossterm emits.

    Supports cursor positioning (H/f/G/d/A/B/C/D/E/F), erase (J/K/X), SGR and
    mode switches (m/h/l, ignored), and OSC strings (ignored). The grid holds
    display cells, so slicing rows by column matches the rendered layout and
    wide characters keep their continuation cell empty.
    """

    def __init__(self, cols: int, rows: int) -> None:
        self.cols = cols
        self.rows = rows
        self.grid: list[list[str]] = [[" "] * cols for _ in range(rows)]
        self.row = 0
        self.col = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._state = "text"
        self._sequence = ""

    def resize(self, cols: int, rows: int) -> None:
        """Resize the emulated grid, preserving the top-left overlap."""
        grid = [[" "] * cols for _ in range(rows)]
        for row in range(min(rows, self.rows)):
            for col in range(min(cols, self.cols)):
                grid[row][col] = self.grid[row][col]
        self.cols = cols
        self.rows = rows
        self.grid = grid
        self.row = min(self.row, rows - 1)
        self.col = min(self.col, cols - 1)

    def lines(self) -> list[str]:
        return ["".join(row) for row in self.grid]

    def text(self) -> str:
        return "\n".join(self.lines())

    def columns_from(self, start: int) -> str:
        return "\n".join("".join(row[start:]) for row in self.grid)

    def _clear_wide_at(self, row: int, col: int) -> None:
        if col < 0 or col >= self.cols:
            return
        cell = self.grid[row][col]
        if cell == "":
            if col > 0:
                self.grid[row][col - 1] = " "
            self.grid[row][col] = " "
        elif display_width(cell) == 2:
            self.grid[row][col] = " "
            if col + 1 < self.cols:
                self.grid[row][col + 1] = " "

    def _put(self, row: int, col: int, character: str) -> None:
        self._clear_wide_at(row, col)
        if display_width(character) == 2:
            if col + 1 >= self.cols:
                return
            self._clear_wide_at(row, col + 1)
            self.grid[row][col] = character
            self.grid[row][col + 1] = ""
        else:
            self.grid[row][col] = character

    def _erase_to_end(self, row: int, col: int) -> None:
        if 0 < col < self.cols and self.grid[row][col] == "":
            self.grid[row][col - 1] = " "
        for index in range(col, self.cols):
            self.grid[row][index] = " "

    def _erase_to_start(self, row: int, col: int) -> None:
        for index in range(0, min(col + 1, self.cols)):
            self.grid[row][index] = " "
        if col + 1 < self.cols and self.grid[row][col + 1] == "":
            self.grid[row][col + 1] = " "

    def feed(self, data: bytes) -> None:
        for character in self._decoder.decode(data):
            self._consume(character)

    def _consume(self, character: str) -> None:
        if self._state == "text":
            if character == "\x1b":
                self._state = "esc"
            elif character == "\r":
                self.col = 0
            elif character == "\n":
                self.row = min(self.rows - 1, self.row + 1)
            elif character == "\b":
                self.col = max(0, self.col - 1)
            elif character == "\t":
                self.col = min(self.cols, (self.col // 8 + 1) * 8)
            elif ord(character) >= 32 and ord(character) != 127:
                width = display_width(character)
                if width and 0 <= self.row < self.rows and 0 <= self.col < self.cols:
                    self._put(self.row, self.col, character)
                self.col = min(self.cols, self.col + width)
        elif self._state == "esc":
            if character == "[":
                self._state = "csi"
                self._sequence = ""
            elif character == "]":
                self._state = "osc"
            elif character in "()*+":
                self._state = "charset"
            else:
                self._state = "text"
        elif self._state == "charset":
            self._state = "text"
        elif self._state == "osc":
            if character == "\x07":
                self._state = "text"
            elif character == "\x1b":
                self._state = "osc_esc"
        elif self._state == "osc_esc":
            self._state = "text" if character == "\\" else "osc"
        elif self._state == "csi":
            if 0x40 <= ord(character) <= 0x7E:
                self._apply_csi(self._sequence, character)
                self._state = "text"
            else:
                self._sequence += character

    @staticmethod
    def _numbers(parameters: str) -> list[int | None]:
        cleaned = parameters.lstrip("?>!")
        values: list[int | None] = []
        for part in cleaned.split(";"):
            values.append(int(part) if part.isdigit() else None)
        return values

    def _apply_csi(self, parameters: str, final: str) -> None:
        numbers = self._numbers(parameters)
        first = numbers[0] if numbers and numbers[0] is not None else None
        second = numbers[1] if len(numbers) > 1 and numbers[1] is not None else None
        if final in ("H", "f"):
            self.row = max(0, min(self.rows - 1, (first or 1) - 1))
            self.col = max(0, min(self.cols - 1, (second or 1) - 1))
        elif final == "G":
            self.col = max(0, min(self.cols - 1, (first or 1) - 1))
        elif final == "d":
            self.row = max(0, min(self.rows - 1, (first or 1) - 1))
        elif final == "A":
            self.row = max(0, self.row - (first or 1))
        elif final == "B":
            self.row = min(self.rows - 1, self.row + (first or 1))
        elif final == "C":
            self.col = min(self.cols, self.col + (first or 1))
        elif final == "D":
            self.col = max(0, self.col - (first or 1))
        elif final == "E":
            self.row = min(self.rows - 1, self.row + (first or 1))
            self.col = 0
        elif final == "F":
            self.row = max(0, self.row - (first or 1))
            self.col = 0
        elif final == "J":
            mode = first if first is not None else 0
            if mode == 2:
                self.grid = [[" "] * self.cols for _ in range(self.rows)]
            elif mode == 1:
                for line in range(self.row):
                    self.grid[line] = [" "] * self.cols
                self._erase_to_start(self.row, self.col)
            else:
                self._erase_to_end(self.row, self.col)
                for line in range(self.row + 1, self.rows):
                    self.grid[line] = [" "] * self.cols
        elif final == "K":
            mode = first if first is not None else 0
            if mode == 2:
                self.grid[self.row] = [" "] * self.cols
            elif mode == 1:
                self._erase_to_start(self.row, self.col)
            else:
                self._erase_to_end(self.row, self.col)
        elif final == "X":
            count = first or 1
            for index in range(self.col, min(self.cols, self.col + count)):
                self.grid[self.row][index] = " "


def child_env(home: Path, term: str) -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "DEEPSEEK_API_KEY",
        "MOLT_API_KEY_HELPER",
        "MOLT_NO_TUI",
        "MOLT_TUI_BIN",
        "NO_COLOR",
        "COLORTERM",
        "PYTHONHOME",
        "PYTHONPATH",
    ):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for variable, subdirectory in (
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
        ("XDG_CACHE_HOME", "cache"),
    ):
        path = home / subdirectory
        path.mkdir(parents=True, exist_ok=True)
        env[variable] = str(path)
    temp = home / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    env["TMPDIR"] = str(temp)
    env["HOME"] = str(home)
    env["TERM"] = term
    env["LANG"] = "C.UTF-8"
    env["LC_ALL"] = "C.UTF-8"
    return env


class PtySession:
    """A child process attached to a real pseudo-terminal."""

    def __init__(
        self,
        binary: Path,
        args: list[str],
        cols: int,
        rows: int,
        home: Path,
        term: str = "xterm-256color",
        env_extra: dict[str, str] | None = None,
    ) -> None:
        self.cols = cols
        self.rows = rows
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        env = child_env(home, term)
        if env_extra:
            env.update(env_extra)
        try:
            self.process = subprocess.Popen(
                [str(binary), *args],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=env,
                cwd=REPO_ROOT,
                start_new_session=True,
                close_fds=True,
            )
        finally:
            os.close(slave)
        os.set_blocking(master, False)
        self.master = master
        self.screen = TerminalScreen(cols, rows)
        self.raw = bytearray()
        self._closed = False

    def resize(self, cols: int, rows: int, settle: float = 0.05) -> None:
        fcntl.ioctl(
            self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0)
        )
        self.cols = cols
        self.rows = rows
        self.screen.resize(cols, rows)
        # TIOCSWINSZ updates the window size; real terminals also deliver
        # SIGWINCH to the foreground process group. Do both explicitly since
        # PtySession starts the child in its own session without a controlling
        # terminal.
        try:
            os.killpg(self.process.pid, signal.SIGWINCH)
        except ProcessLookupError:
            pass
        self._drain(settle)

    def __enter__(self) -> PtySession:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=1.0)
        if not self._closed:
            self._closed = True
            try:
                os.close(self.master)
            except OSError:
                pass

    def diagnostics(self) -> str:
        numbered = [
            f"{index:02d}| {line.rstrip()}"
            for index, line in enumerate(self.screen.lines())
        ]
        return "\n".join(
            [
                f"child exit={self.process.poll()}",
                "visible screen:",
                *numbered,
                f"raw tail={bytes(self.raw[-300:])!r}",
            ]
        )

    def _drain(self, timeout: float) -> bool:
        got_data = False
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                ready, _, _ = select.select(
                    [self.master], [], [], min(0.02, remaining)
                )
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                chunk = os.read(self.master, 65536)
            except BlockingIOError:
                continue
            except OSError:
                break
            if not chunk:
                break
            got_data = True
            self.raw.extend(chunk)
            self.screen.feed(chunk)
        return got_data

    def send(self, data: bytes) -> None:
        view = memoryview(data)
        deadline = time.monotonic() + 2.0
        while view:
            if self.process.poll() is not None:
                raise AcceptanceError(
                    f"child exited before input {data!r} could be sent\n"
                    f"{self.diagnostics()}"
                )
            try:
                written = os.write(self.master, view)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise AcceptanceError(
                        f"timed out writing {data!r} to the PTY\n{self.diagnostics()}"
                    ) from None
                select.select([], [self.master], [], 0.05)
                continue
            view = view[written:]

    def settle(self, seconds: float = 0.15) -> None:
        """Drain output for a short fixed interval after a key sequence."""
        self._drain(seconds)

    def wait_for(self, predicate, description: str, timeout: float = DEFAULT_TIMEOUT) -> str:
        deadline = time.monotonic() + timeout
        while True:
            text = self.screen.text()
            if predicate(text):
                # Allow one more read to settle in case a diff update was split.
                self._drain(0.03)
                settled = self.screen.text()
                if predicate(settled):
                    return settled
            else:
                self._drain(0.05)
            code = self.process.poll()
            if code is not None:
                self._drain(0.1)
                text = self.screen.text()
                if predicate(text):
                    return text
                raise AcceptanceError(
                    f"{description}: child exited early with code {code}\n"
                    f"{self.diagnostics()}"
                )
            if time.monotonic() >= deadline:
                raise AcceptanceError(
                    f"{description}: timed out after {timeout:.1f}s\n"
                    f"{self.diagnostics()}"
                )

    def wait_exit(self, timeout: float = DEFAULT_TIMEOUT) -> int:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._drain(0.05)
            code = self.process.poll()
            if code is not None:
                self._drain(0.2)
                return code
        raise AcceptanceError(
            f"child did not exit within {timeout:.1f}s\n{self.diagnostics()}"
        )


def require(markers: list[str], text: str, context: str) -> None:
    for marker in markers:
        if marker not in text:
            raise AcceptanceError(
                f"{context}: missing marker {marker!r}\n--- visible screen ---\n{text}"
            )


def forbid(markers: list[str], text: str, context: str) -> None:
    for marker in markers:
        if marker in text:
            raise AcceptanceError(
                f"{context}: unexpected marker {marker!r}\n--- visible screen ---\n{text}"
            )


def require_bytes(markers: list[bytes], data: bytes, context: str) -> None:
    for marker in markers:
        if marker not in data:
            raise AcceptanceError(
                f"{context}: missing raw sequence {marker!r}; tail={data[-300:]!r}"
            )


def forbid_bytes(markers: list[bytes], data: bytes, context: str) -> None:
    for marker in markers:
        if marker in data:
            raise AcceptanceError(
                f"{context}: unexpected raw sequence {marker!r}; tail={data[-300:]!r}"
            )


def assert_clean_exit(session: PtySession, label: str) -> None:
    code = session.wait_exit(DEFAULT_TIMEOUT)
    if code != 0:
        raise AcceptanceError(f"{label}: exit code {code}\n{session.diagnostics()}")
    raw = bytes(session.raw)
    require_bytes([b"\x1b[?1049l", b"\x1b[?25h"], raw, f"{label} terminal restore")
    forbid_bytes(
        [b"panicked at", b"Traceback (most recent call last)"], raw, f"{label} clean exit"
    )


def scenario_mock_80x24(binary: Path, root: Path) -> str:
    home = root / "home-mock-80x24"
    home.mkdir()
    with PtySession(binary, ["--mock"], 80, 24, home) as session:
        text = session.wait_for(
            lambda t: "press any key" in t and "molt · v3 · mock" in t,
            "startup splash at 80x24",
        )
        require(
            ["molt · v3 · mock", "MOLT", "v3 · mock", "press any key", "Ctrl+Q quits"],
            text,
            "startup splash",
        )
        raw = bytes(session.raw)
        require_bytes(
            [b"\x1b[?1049h", b"\x1b[?25l"], raw, "startup alternate-screen entry"
        )

        # Startup hands off to Chat on the first key; Tab then cycles views.
        session.send(b"\t")
        text = session.wait_for(
            lambda t: "CHAT · demo-6" in t and "SESSIONS" in t and "press any key" not in t,
            "Tab -> Chat",
        )
        require(
            ["CHAT", "SESSIONS", "MCP", "demo-6", "type to compose", "> _"],
            text,
            "Chat screen",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: (
                "TREE · demo-6" in t and "NODE n1" in t and "CHAT · demo-6" not in t
            ),
            "Tab -> Tree",
        )
        require(
            ["TREE", "NODE", "auto/config-B", "j/k move", "f fork"],
            text,
            "Tree screen",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: (
                "SETTINGS · fast-edit" in t
                and "CONFIG DAG" in t
                and "TREE · demo-6" not in t
            ),
            "Tab -> Settings",
        )
        require(
            ["SETTINGS", "CONFIG DAG", "base", "low/full", "fast-edit", "merge"],
            text,
            "Settings screen",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: "DIFF · 3 hunks" in t and "+++" in t and "@@" in t,
            "Tab -> Diff",
        )
        require(
            ["DIFF", "+++", "@@", "hunk", "unified"],
            text,
            "Diff screen",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: (
                "CHAT · demo-6" in t and "DIFF · 3 hunks" not in t and "SESSIONS" in t
            ),
            "Tab -> Chat (wrap)",
        )
        require(["CHAT", "SESSIONS", "> _"], text, "Chat after Tab wrap")

        # Help opens with ? and closes with ?; the key must not reach the composer.
        session.send(b"?")
        text = session.wait_for(
            lambda t: " HELP " in t and "Ctrl+Q   quit" in t,
            "help overlay opened",
        )
        require(
            [
                "HELP",
                "Ctrl+Q   quit",
                "Tab      Chat -> Tree -> Settings -> Diff",
                "? / Esc  close help",
                "composer disabled",
            ],
            text,
            "Help overlay",
        )

        session.send(b"?")
        text = session.wait_for(
            lambda t: (
                " HELP " not in t
                and "Ctrl+Q   quit" not in t
                and "CHAT · demo-6" in t
            ),
            "help overlay closed",
        )
        require(["CHAT", "SESSIONS", "> _"], text, "Chat after help close")
        forbid(["> ?"], text, "help toggle typed into the composer")

        session.send(b"\x11")  # Ctrl+Q
        assert_clean_exit(session, "mock 80x24")
    return "startup, Tab cycle Chat/Tree/Settings/Diff, help toggle, Ctrl+Q exit 0"


def scenario_mock_120x40(binary: Path, root: Path) -> str:
    home = root / "home-mock-120x40"
    home.mkdir()
    with PtySession(binary, ["--mock"], 120, 40, home) as session:
        text = session.wait_for(
            lambda t: "press any key" in t and "molt · v3 · mock" in t,
            "startup splash at 120x40",
        )
        require(["molt · v3 · mock", "MOLT", "press any key"], text, "120x40 startup")

        steps = [
            (b"\t", "CHAT · demo-6", ["CHAT", "SESSIONS", "context", "type to compose"]),
            (b"\t", "TREE · demo-6", ["TREE", "NODE", "auto/config-B", "f fork"]),
            (
                b"\t",
                "SETTINGS · fast-edit",
                ["SETTINGS", "CONFIG DAG", "base", "low/full", "fast-edit", "merge"],
            ),
            (b"\t", "DIFF · 3 hunks", ["DIFF", "+++", "@@", "hunk", "unified"]),
        ]
        for key, ready, markers in steps:
            session.send(key)
            text = session.wait_for(
                lambda visible, marker=ready: marker in visible,
                f"120x40 wait for {ready!r}",
            )
            require(markers, text, f"120x40 {ready!r}")

        session.send(b"\x11")
        assert_clean_exit(session, "mock 120x40")
    return "every primary view renders without panic at 120x40"


def scenario_mid_session_resize(binary: Path, root: Path) -> str:
    home = root / "home-resize"
    home.mkdir()
    with PtySession(binary, ["--mock"], 80, 24, home) as session:
        session.wait_for(
            lambda t: "press any key" in t and "molt · v3 · mock" in t,
            "startup before resize",
        )
        session.send(b"\t")
        text = session.wait_for(
            lambda t: "CHAT · demo-6" in t and "press any key" not in t,
            "Chat at 80x24 before resize",
        )
        lines = session.screen.lines()
        if len(lines) != 24 or len(lines[0]) != 80:
            raise AcceptanceError(
                f"expected an 80x24 grid before resize, got {len(lines[0])}x{len(lines)}\n"
                f"{session.diagnostics()}"
            )
        require(["SESSIONS", "│┌ CHAT · demo-6"], lines[3], "80x24 Chat layout")

        session.resize(120, 40)

        def chat_120(visible: str) -> bool:
            rows = visible.splitlines()
            return (
                len(rows) == 40
                and len(rows[0]) == 120
                and "│┌ CHAT · demo-6" in rows[3]
                and rows[3].index("│┌ CHAT · demo-6") == 27
            )

        text = session.wait_for(chat_120, "resize 80x24 -> 120x40 Chat")
        require(["CHAT", "SESSIONS", "│┌ CHAT · demo-6"], text, "120x40 Chat after resize")

        session.send(b"\t")
        text = session.wait_for(
            lambda t: "TREE · demo-6" in t and "NODE n1" in t,
            "120x40 Tab -> Tree after resize",
        )
        require(["TREE", "NODE"], text, "Tree after resize")

        session.send(b"\t")
        text = session.wait_for(
            lambda t: "SETTINGS · fast-edit" in t and "CONFIG DAG" in t,
            "120x40 Tab -> Settings after resize",
        )
        require(["SETTINGS", "CONFIG DAG"], text, "Settings after resize")

        session.send(b"\t")
        text = session.wait_for(
            lambda t: "DIFF · 3 hunks" in t and "2 files · 3 hunks · unified" in t,
            "120x40 Tab -> Diff after resize",
        )
        session.send(b"s")
        text = session.wait_for(
            lambda t: "2 files · 3 hunks · split" in t,
            "120x40 Diff split layout",
        )
        require(["DIFF", "2 files · 3 hunks · split"], text, "split Diff at 120x40")

        session.resize(80, 24)

        def diff_80(visible: str) -> bool:
            rows = visible.splitlines()
            return (
                len(rows) == 24
                and len(rows[0]) == 80
                and "2 files · 3 hunks · unified" in visible
                and "│┌ DIFF · 3 hunks" in rows[3]
                and rows[3].index("│┌ DIFF · 3 hunks") == 19
            )

        text = session.wait_for(diff_80, "resize 120x40 -> 80x24 Diff")
        require(
            ["DIFF", "2 files · 3 hunks · unified"],
            text,
            "unified Diff after shrink",
        )

        session.send(b"s")
        text = session.wait_for(
            lambda t: "split needs a terminal ≥120 wide (current 80)" in t,
            "80x24 split rejection after shrink",
        )
        require(
            ["split needs a terminal ≥120 wide (current 80)"],
            text,
            "80x24 split rejection status",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: "CHAT · demo-6" in t and "DIFF · 3 hunks" not in t,
            "80x24 Tab -> Chat after shrink",
        )
        require(["CHAT", "SESSIONS"], text, "Chat after shrink")

        session.send(b"\x11")
        assert_clean_exit(session, "mid-session resize")
    return "mid-session 80x24 <-> 120x40 resize re-flows Chat/Diff and keeps keys working"


def scenario_terminal_rejections(binary: Path, root: Path) -> str:
    home = root / "home-term-dumb"
    home.mkdir()
    with PtySession(binary, ["--mock"], 80, 24, home, term="dumb") as session:
        code = session.wait_exit(DEFAULT_TIMEOUT)
        raw = bytes(session.raw)
        if code != 0:
            raise AcceptanceError(
                f"TERM=dumb exit code {code}\n{session.diagnostics()}"
            )
        message = raw.decode("utf-8", "replace")
        require(
            ["TERM=dumb", "use a real terminal or --selftest"],
            message,
            "TERM=dumb message",
        )
        forbid_bytes(
            [b"\x1b[", b"panicked at", b"Traceback (most recent call last)"],
            raw,
            "TERM=dumb must not enter raw mode or crash",
        )

    home = root / "home-non-tty"
    home.mkdir()
    try:
        completed = subprocess.run(
            [str(binary), "--mock"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=child_env(home, "xterm-256color"),
            timeout=DEFAULT_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise AcceptanceError("non-TTY run did not exit within the timeout") from None
    if completed.returncode != 0:
        raise AcceptanceError(
            f"non-TTY exit code {completed.returncode}: {completed.stderr!r}"
        )
    combined = completed.stdout + completed.stderr
    require(
        ["requires a TTY", "use --selftest"],
        combined.decode("utf-8", "replace"),
        "non-TTY message",
    )
    forbid_bytes(
        [b"\x1b[", b"panicked at", b"Traceback (most recent call last)"],
        combined,
        "non-TTY must not enter raw mode or crash",
    )
    return "TERM=dumb and non-TTY print clear messages and exit without raw mode"


def scenario_live_mode(binary: Path, root: Path) -> str:
    home = root / "home-live"
    home.mkdir()
    # Missing credentials + closed loopback endpoint guarantee no network/model call.
    args = ["--base-url", "http://127.0.0.1:9"]
    with PtySession(binary, args, 80, 24, home) as session:
        text = session.wait_for(
            lambda t: "live chat · demo panels unavailable" in t and "CHAT · " in t,
            "live mode initial Chat",
        )
        require(
            [
                "molt · v3 · live chat · demo panels unavailable",
                "provider unavailable · set DEEPSEEK_API_KEY or MOLT_API_KEY_HELPER",
                "provider unavailable: set DEEPSEEK_API_KEY or MOLT_API_KEY",
            ],
            text,
            "live Chat sidebar and header",
        )
        # The demo sidebar may stay visible only under explicit demo-only labels.
        for demo_item, demo_heading in (
            ("github ok", "MCP · demo only"),
            ("核对 CJK 宽度", "TODOS · demo only"),
            ("fast-edit", "CONFIG · demo only"),
        ):
            if demo_item in text:
                require(
                    [demo_heading],
                    text,
                    f"live sidebar demo label for {demo_item!r}",
                )
        forbid(
            ["v3 · mock", "press any key", "CHAT · demo-6"],
            text,
            "live Chat must not reuse mock startup or sessions",
        )
        main = session.screen.columns_from(20)
        forbid(
            [
                "demo-6",
                "auto/config-B",
                "NODE n",
                "+++",
                "@@",
                "cargo test -p molt-tui",
                "mock shell",
                "fast-edit",
            ],
            main,
            "live Chat main pane",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: "TREE · live JSONL" in t and "LIVE JSONL" in t,
            "live Tree real JSONL panel",
        )
        require(
            [
                "molt · v3 · live · session tree read-only",
                "TREE · live JSONL",
                "LIVE JSONL",
                "read-only · append-only",
                "CONFIG · demo only",
            ],
            text,
            "live Tree",
        )
        main = session.screen.columns_from(20)
        forbid(
            ["demo-6", "NODE n", "auto/config-B", "f fork", "j/k move", "fast-edit"],
            main,
            "live Tree main pane",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: (
                "SETTINGS · provider unavailable" in t and "PROVIDER · read-only" in t
            ),
            "live Settings read-only panel",
        )
        require(
            [
                "molt · v3 · live · settings read-only",
                "SETTINGS · provider unavailable",
                "PROVIDER · read-only",
                "status     unavailable",
                "reason     set DEEPSEEK_API_KEY or MOLT_API_KEY_HELPER",
                "model      unavailable",
                "endpoint   unavailable",
                "credential unavailable",
                "WORKSPACE",
                "status     not connected",
                "config DAG · unavailable",
                "config diff · unavailable",
                "routing · unavailable",
                "apply · unavailable",
                "CONFIG · demo only",
            ],
            text,
            "live Settings",
        )
        main = session.screen.columns_from(20)
        forbid(
            [
                "CONFIG DAG · routing",
                "low/full",
                "merge",
                "fast-edit",
                "allow-edit",
                "routing suggest",
                "a apply",
            ],
            main,
            "live Settings main pane",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: "DIFF · unavailable" in t and "UNAVAILABLE · DIFF" in t,
            "live Diff unavailable panel",
        )
        require(
            [
                "molt · v3 · live · demo panels unavailable",
                "UNAVAILABLE · DIFF",
                "live mode · not connected to a real data source",
                "no real diff backend is connected",
                "nothing on this screen reflects real state",
                "start with --version-workspace for the read-only snapshot",
                "CONFIG · demo only",
            ],
            text,
            "live Diff",
        )
        main = session.screen.columns_from(20)
        forbid(
            ["+++", "@@", "hunk", "unified", "restore", "apply", "fast-edit"],
            main,
            "live Diff main pane",
        )

        session.send(b"\t")
        text = session.wait_for(
            lambda t: (
                "live chat · demo panels unavailable" in t
                and "CHAT · " in t
                and "UNAVAILABLE · DIFF" not in t
            ),
            "live Tab -> Chat",
        )
        require(["live chat", "CHAT", "SESSIONS"], text, "live Chat after cycle")

        session.send(b"\x11")
        assert_clean_exit(session, "live mode")
    return "live mode hides mock panels and labels sidebar demo data"


def launcher_env(tui_binary: Path) -> dict[str, str]:
    # Pin the checkout's Python sources so a venv/router launcher executes the
    # branch's launcher code while still using its own interpreter. Point the
    # launcher at the exact TUI binary under test.
    return {
        "MOLT_TUI_BIN": str(tui_binary),
        "PYTHONPATH": str(REPO_ROOT),
    }


class KernelProcess:
    """A temporary `molt version serve` kernel process."""

    def __init__(self, process: subprocess.Popen[bytes], log_path: Path) -> None:
        self.process = process
        self.log_path = log_path

    def stop(self, *, force: bool = False) -> None:
        if self.process.poll() is not None:
            return
        try:
            if force:
                self.process.kill()
            else:
                self.process.terminate()
            self.process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            self.process.kill()
            try:
                self.process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass


def file_tail(path: Path, limit: int = 2000) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return data[-limit:]


def workspace_cli_env(home: Path, molt_bin: Path) -> dict[str, str]:
    env = child_env(home, "xterm-256color")
    env["MOLT_NO_TUI"] = "1"
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PATH"] = os.pathsep.join(
        [str(molt_bin.parent), env.get("PATH", "")]
    )
    return env


def version_cli(
    molt_bin: Path,
    env: dict[str, str],
    workspace: Path,
    arguments: list[str],
    timeout: float = 20.0,
) -> subprocess.CompletedProcess[str]:
    command = [
        str(molt_bin),
        "version",
        "--workspace",
        str(workspace),
        *arguments,
    ]
    try:
        return subprocess.run(
            command,
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AcceptanceError(
            f"molt version {' '.join(arguments)} timed out after {timeout:.1f}s"
        ) from exc
    except OSError as exc:
        raise AcceptanceError(
            f"molt version {' '.join(arguments)} failed to start: {exc}"
        ) from exc


def version_json(
    molt_bin: Path,
    env: dict[str, str],
    workspace: Path,
    arguments: list[str],
    context: str,
) -> dict[str, object]:
    completed = version_cli(molt_bin, env, workspace, arguments)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise AcceptanceError(
            f"{context}: molt version {' '.join(arguments)} exited "
            f"{completed.returncode}: {detail}"
        )
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise AcceptanceError(
            f"{context}: invalid JSON from molt version {' '.join(arguments)}: "
            f"{completed.stdout!r}"
        ) from exc
    if not isinstance(result, dict):
        raise AcceptanceError(
            f"{context}: expected JSON object from molt version "
            f"{' '.join(arguments)}, got {result!r}"
        )
    return result


def mapping_field(
    data: dict[str, object], key: str, context: str
) -> dict[str, object]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise AcceptanceError(f"{context}: expected object field {key!r}: {data!r}")
    return value


def string_field(data: dict[str, object], key: str, context: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise AcceptanceError(f"{context}: expected string field {key!r}: {data!r}")
    return value


def init_temp_workspace(
    molt_bin: Path, env: dict[str, str], workspace: Path, kernel: Path
) -> dict[str, object]:
    result = version_json(
        molt_bin,
        env,
        workspace,
        ["init", "--synthetic", "--kernel", str(kernel)],
        "initialize temporary workspace",
    )
    if not isinstance(result, dict) or result.get("provenance") != "synthetic":
        raise AcceptanceError(f"workspace init did not record synthetic provenance: {result}")
    return result


def start_temp_kernel(
    molt_bin: Path,
    env: dict[str, str],
    workspace: Path,
    kernel: Path,
    log_path: Path,
    extra_env: dict[str, str] | None = None,
) -> KernelProcess:
    command = [
        str(molt_bin),
        "version",
        "--workspace",
        str(workspace),
        "serve",
        "--kernel",
        str(kernel),
    ]
    process_env = dict(env)
    if extra_env:
        process_env.update(extra_env)
    log = log_path.open("ab")
    try:
        process = subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env=process_env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        log.close()
    kernel_process = KernelProcess(process, log_path)
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AcceptanceError(
                f"kernel server {log_path.name} exited early with code "
                f"{process.returncode}\n{file_tail(log_path)}"
            )
        try:
            status = version_cli(
                molt_bin, env, workspace, ["status"], timeout=2.0
            )
        except AcceptanceError:
            status = None
        if status is not None and status.returncode == 0:
            return kernel_process
        time.sleep(0.05)
    kernel_process.stop(force=True)
    raise AcceptanceError(
        f"kernel server {log_path.name} was not ready within 15s\n{file_tail(log_path)}"
    )


def write_managed_edit(
    directory: Path, config_text: str, tool_text: str = '{"tool":"echo","output_format":"config"}'
) -> Path:
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "config.json").write_text(config_text, encoding="utf-8")
    (directory / "tool.json").write_text(tool_text, encoding="utf-8")
    (directory / "manifest.json").write_text(
        '["config.json","tool.json"]', encoding="utf-8"
    )
    return directory


def commit_files_cli(
    molt_bin: Path,
    env: dict[str, str],
    workspace: Path,
    edit: Path,
    expect_generation: int,
    expect_head: str | None,
    reason: str,
    context: str,
) -> dict[str, object]:
    arguments = [
        "commit-files",
        "--root",
        str(edit),
        "--manifest",
        str(edit / "manifest.json"),
        "--branch",
        "main",
        "--expect-generation",
        str(expect_generation),
        "--activate",
        "--reason",
        reason,
        "--reason-source",
        "PTY acceptance operator",
        "--include-request-id",
    ]
    if expect_head is not None:
        arguments.extend(["--expect-head", expect_head])
    result = version_json(molt_bin, env, workspace, arguments, context)
    if not isinstance(result, dict) or result.get("changed") is not True:
        raise AcceptanceError(f"{context}: commit-files did not report changed: {result}")
    return result


def build_fault_kernel(root: Path) -> tuple[Path | None, str | None]:
    target_dir = root / "kernel-target"
    command = [
        "cargo",
        "build",
        "--offline",
        "--locked",
        "-q",
        "-p",
        "molt-kernel",
        "--features",
        "fault-injection",
        "--target-dir",
        str(target_dir),
    ]
    print(f"+ {' '.join(command)}", flush=True)
    try:
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        return None, detail[-1200:]
    kernel = target_dir / "debug" / "molt-kernel"
    if not is_executable(kernel):
        return None, f"build did not produce {kernel}"
    return kernel, None


def replace_editor_draft(session: PtySession, draft: str, label: str) -> None:
    """Open the Versions draft editor and replace its content with `draft`."""
    session.send(b"e")
    session.wait_for(
        lambda t: "editing config.json" in t and "draft bytes " not in t,
        f"{label}: open draft editor",
    )
    # One Backspace makes the editor render the current byte count. The
    # default or previous draft is always nonempty, so this is deterministic.
    session.send(b"\x7f")
    text = session.wait_for(
        lambda t: "draft bytes " in t and "editing config.json" in t,
        f"{label}: editor draft byte count",
    )
    match = re.search(r"draft bytes (\d+)", text)
    if match is None:
        raise AcceptanceError(f"{label}: editor omitted draft byte count\n{text}")
    remaining = int(match.group(1))
    session.send(b"\x7f" * remaining + draft.encode("utf-8"))
    expected = len(draft.encode("utf-8"))
    session.wait_for(
        lambda t: f"draft bytes {expected}" in t and draft in t,
        f"{label}: draft replaced",
    )
    session.send(b"\x1b")
    session.settle(0.2)


def save_and_wait(session: PtySession, generation: int, label: str) -> str:
    session.send(b"s")
    return session.wait_for(
        lambda t: (
            f"saved generation {generation}" in t
            and f"generation {generation}" in t
            and "LAST SUCCESSFUL SAVE" not in t
        ),
        f"{label}: saved generation {generation}",
        timeout=10.0,
    )


def receipt_value(text: str, label: str) -> str:
    lines = [line.replace("│", "").strip() for line in text.splitlines()]
    for index, line in enumerate(lines):
        if line == label:
            for value in lines[index + 1 :]:
                if value:
                    return value
    raise AcceptanceError(f"receipt field {label!r} missing\n{text}")


def connector_env(molt_bin: Path, binary: Path) -> dict[str, str]:
    env = launcher_env(binary)
    env["PATH"] = os.pathsep.join(
        [str(molt_bin.parent), os.environ.get("PATH", "")]
    )
    return env


def version_panel_text(session: PtySession) -> str:
    width = max(1, min(88, session.cols - 8))
    height = max(1, min(16, session.rows - 6))
    left = (session.cols - width) // 2
    top = (session.rows - height) // 2
    rows = session.screen.lines()[top : top + height]
    return "\n".join(row[left : left + width] for row in rows)


def assert_no_tui_temp_dirs(home: Path, label: str) -> None:
    temp = home / "tmp"
    leftovers = sorted(temp.glob("molt-tui-*")) if temp.is_dir() else []
    if leftovers:
        names = ", ".join(str(path.name) for path in leftovers)
        raise AcceptanceError(f"{label}: TUI temporary directories remained: {names}")


def scenario_launcher_mock(molt_bin: Path, binary: Path, root: Path) -> str:
    home = root / "home-launcher-mock"
    home.mkdir()
    env = launcher_env(binary)
    with PtySession(
        molt_bin, ["tui", "--mock"], 80, 24, home, env_extra=env
    ) as session:
        text = session.wait_for(
            lambda t: "press any key" in t and "molt · v3 · mock" in t,
            "molt tui --mock startup splash",
        )
        require(
            ["molt · v3 · mock", "MOLT", "press any key", "Ctrl+Q quits"],
            text,
            "molt tui startup splash",
        )
        raw = bytes(session.raw)
        require_bytes(
            [b"\x1b[?1049h", b"\x1b[?25l"], raw, "molt tui alt-screen entry"
        )

        steps = [
            (b"\t", "CHAT · demo-6", ["CHAT", "SESSIONS", "demo-6", "type to compose"]),
            (b"\t", "TREE · demo-6", ["TREE", "NODE", "auto/config-B"]),
            (b"\t", "SETTINGS · fast-edit", ["SETTINGS", "CONFIG DAG", "fast-edit"]),
            (b"\t", "DIFF · 3 hunks", ["DIFF", "+++", "@@"]),
            (b"\t", "CHAT · demo-6", ["CHAT", "SESSIONS"]),
        ]
        for key, ready, markers in steps:
            session.send(key)
            text = session.wait_for(
                lambda visible, marker=ready: marker in visible
                and "press any key" not in visible,
                f"molt tui wait for {ready!r}",
            )
            require(markers, text, f"molt tui {ready!r}")

        session.send(b"\x11")
        assert_clean_exit(session, "molt tui --mock")
    return "molt tui --mock starts TUI, Tab cycles views, Ctrl+Q exits 0"


def scenario_launcher_live_offline(molt_bin: Path, binary: Path, root: Path) -> str:
    home = root / "home-launcher-live"
    home.mkdir()
    env = launcher_env(binary)
    args = ["tui", "--base-url", "http://127.0.0.1:9"]
    with PtySession(molt_bin, args, 80, 24, home, env_extra=env) as session:
        text = session.wait_for(
            lambda t: "live chat · demo panels unavailable" in t and "CHAT · " in t,
            "molt tui live initial Chat",
            timeout=8.0,
        )
        require(
            [
                "molt · v3 · live chat · demo panels unavailable",
                "provider unavailable · set DEEPSEEK_API_KEY or MOLT_API_KEY_HELPER",
                "provider unavailable: set DEEPSEEK_API_KEY or MOLT_API_KEY",
            ],
            text,
            "molt tui live Chat",
        )
        forbid(
            ["v3 · mock", "press any key", "CHAT · demo-6"],
            text,
            "molt tui live must not reuse mock startup or sessions",
        )

        steps = [
            (
                b"\t",
                "TREE · live JSONL",
                ["LIVE JSONL", "read-only · append-only", "CONFIG · demo only"],
            ),
            (
                b"\t",
                "SETTINGS · provider unavailable",
                ["PROVIDER · read-only", "status     unavailable", "CONFIG · demo only"],
            ),
            (b"\t", "DIFF · unavailable", ["UNAVAILABLE · DIFF", "CONFIG · demo only"]),
            (
                b"\t",
                "live chat · demo panels unavailable",
                ["CHAT · ", "SESSIONS"],
            ),
        ]
        for key, ready, markers in steps:
            session.send(key)
            text = session.wait_for(
                lambda visible, marker=ready: marker in visible,
                f"molt tui live wait for {ready!r}",
            )
            require(markers, text, f"molt tui live {ready!r}")

        session.send(b"\x11")
        assert_clean_exit(session, "molt tui live offline")
    return "molt tui starts live TUI offline, Tab cycles unavailable views, Ctrl+Q exits 0"


def scenario_launcher_terminal_rejections(
    molt_bin: Path, binary: Path, root: Path
) -> str:
    env = launcher_env(binary)
    home = root / "home-launcher-term-dumb"
    home.mkdir()
    with PtySession(
        molt_bin, ["tui"], 80, 24, home, term="dumb", env_extra=env
    ) as session:
        code = session.wait_exit(DEFAULT_TIMEOUT)
        raw = bytes(session.raw)
        if code != 0:
            raise AcceptanceError(
                f"molt tui TERM=dumb exit code {code}\n{session.diagnostics()}"
            )
        message = raw.decode("utf-8", "replace")
        require(
            ["TERM=dumb", "use a real terminal or --selftest"],
            message,
            "molt tui TERM=dumb message",
        )
        forbid_bytes(
            [b"\x1b[", b"panicked at", b"Traceback (most recent call last)"],
            raw,
            "molt tui TERM=dumb must not enter raw mode or crash",
        )

    home = root / "home-launcher-non-tty"
    home.mkdir()
    run_env = child_env(home, "xterm-256color")
    run_env.update(env)
    try:
        completed = subprocess.run(
            [str(molt_bin), "tui"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=run_env,
            cwd=REPO_ROOT,
            timeout=DEFAULT_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise AcceptanceError(
            "molt tui non-TTY run did not exit within the timeout"
        ) from None
    if completed.returncode != 0:
        raise AcceptanceError(
            f"molt tui non-TTY exit code {completed.returncode}: {completed.stderr!r}"
        )
    combined = completed.stdout + completed.stderr
    require(
        ["requires a TTY", "use --selftest"],
        combined.decode("utf-8", "replace"),
        "molt tui non-TTY message",
    )
    forbid_bytes(
        [b"\x1b[", b"panicked at", b"Traceback (most recent call last)"],
        combined,
        "molt tui non-TTY must not enter raw mode or crash",
    )
    return "molt tui TERM=dumb and non-TTY print clear messages and exit without raw mode"


def scenario_launcher_missing_tui_q11(
    molt_bin: Path, root: Path
) -> str:
    """Q11/X2: dual-TTY bare `molt` with no molt-tui exits 2; non-TTY stays help+0."""
    empty_bin = root / "empty-path"
    empty_bin.mkdir()
    env = {"PATH": str(empty_bin), "PYTHONPATH": str(REPO_ROOT)}

    home = root / "home-launcher-missing-tui"
    home.mkdir()
    with PtySession(molt_bin, [], 80, 24, home, env_extra=env) as session:
        code = session.wait_exit(DEFAULT_TIMEOUT)
        raw = bytes(session.raw)
        if code != 2:
            raise AcceptanceError(
                f"bare molt missing TUI dual-TTY exit code {code}\n{session.diagnostics()}"
            )
        message = raw.decode("utf-8", "replace")
        require(
            ["molt-tui not found; install it or set MOLT_TUI_BIN"],
            message,
            "bare molt missing TUI diagnostic",
        )
        forbid_bytes(
            [b"\x1b[", b"panicked at", b"Traceback (most recent call last)"],
            raw,
            "bare molt missing TUI must exit cleanly without raw mode",
        )

    home = root / "home-launcher-missing-tui-non-tty"
    home.mkdir()
    run_env = child_env(home, "xterm-256color")
    run_env.update(env)
    try:
        completed = subprocess.run(
            [str(molt_bin)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=run_env,
            cwd=REPO_ROOT,
            timeout=DEFAULT_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise AcceptanceError(
            "bare molt missing TUI non-TTY run did not exit within the timeout"
        ) from None
    if completed.returncode != 0:
        raise AcceptanceError(
            f"bare molt missing TUI non-TTY exit code {completed.returncode}: "
            f"{completed.stderr!r}"
        )
    if b"usage: molt" not in completed.stdout or completed.stderr:
        raise AcceptanceError(
            f"bare molt missing TUI non-TTY expected help only; "
            f"stdout={completed.stdout!r} stderr={completed.stderr!r}"
        )
    return "bare molt missing molt-tui: dual-TTY exit 2, non-TTY help exit 0"


def scenario_workspace_session(
    molt_bin: Path,
    binary: Path,
    kernel: Path | None,
    kernel_error: str | None,
    root: Path,
) -> str:
    if kernel is None:
        raise AcceptanceError(
            f"temporary kernel unavailable: {kernel_error or 'unknown build failure'}"
        )
    home = root / "h1"
    home.mkdir()
    env = workspace_cli_env(home, molt_bin)
    workspace = root / "ws1"
    kernel_process: KernelProcess | None = None
    try:
        init_temp_workspace(molt_bin, env, workspace, kernel)
        kernel_process = start_temp_kernel(
            molt_bin, env, workspace, kernel, root / "kernel-ws1.log"
        )
        status0 = version_json(
            molt_bin, env, workspace, ["status"], "initial workspace status"
        )
        state_id = string_field(status0, "state_id", "initial workspace status")
        if (
            status0.get("provenance") != "synthetic"
            or status0.get("generation") != 0
            or status0.get("pending_request") is not None
        ):
            raise AcceptanceError(f"unexpected fresh workspace status: {status0}")

        draft_one = '{"reply_format":"plain","prefix":"pty-one"}'
        draft_two = '{"reply_format":"plain","prefix":"pty-two"}'
        with PtySession(
            molt_bin,
            [
                "tui",
                "--version-workspace",
                str(workspace),
                "--base-url",
                "http://127.0.0.1:9",
            ],
            120,
            40,
            home,
            env_extra=connector_env(molt_bin, binary),
        ) as session:
            text = session.wait_for(
                lambda t: "molt connected" in t and "CHAT" in t,
                "workspace TUI connects in live mode",
                timeout=10.0,
            )
            require(
                ["molt · v3 · live chat · molt connected", "CHAT", "SESSIONS"],
                text,
                "workspace TUI initial Chat",
            )

            session.send(b"\x16")
            text = session.wait_for(
                lambda t: " VERSIONS " in t and f"state_id {state_id}" in t,
                "Ctrl+V opens Versions workspace",
            )
            require(
                [
                    " VERSIONS ",
                    f"state_id {state_id}",
                    "generation 0",
                    "active none",
                    "main head none",
                    "pending none",
                    "e edit",
                    "s save",
                ],
                text,
                "fresh Versions panel",
            )

            replace_editor_draft(session, draft_one, "first commit")
            text = save_and_wait(session, 1, "first commit")
            require(
                [
                    "saved generation 1 · v view receipt",
                    f"state_id {state_id}",
                    "generation 1",
                    "pending none",
                ],
                text,
                "first commit panel",
            )

            session.send(b"v")
            text = session.wait_for(
                lambda t: (
                    "LAST SUCCESSFUL SAVE" in t
                    and "snapshot ID" in t
                    and "request ID" in t
                ),
                "save receipt overlay",
            )
            require(
                [
                    "LAST SUCCESSFUL SAVE",
                    "generation 1",
                    "snapshot ID",
                    "event ID",
                    "request ID",
                    "Esc back",
                ],
                text,
                "save receipt overlay",
            )
            panel = version_panel_text(session)
            snapshot_one = receipt_value(panel, "snapshot ID")
            event_one = receipt_value(panel, "event ID")
            request_one = receipt_value(panel, "request ID")
            if not re.fullmatch(r"[0-9a-f]{64}", snapshot_one):
                raise AcceptanceError(
                    f"unexpected snapshot ID in receipt: {snapshot_one!r}"
                )
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", event_one):
                raise AcceptanceError(f"unexpected event ID in receipt: {event_one!r}")
            if not request_one.startswith("synthetic-versions-"):
                raise AcceptanceError(f"unexpected request ID in receipt: {request_one!r}")

            status_one = version_json(
                molt_bin, env, workspace, ["status"], "status after first TUI commit"
            )
            branches_one = mapping_field(
                status_one, "branches", "status after first TUI commit"
            )
            if (
                status_one.get("generation") != 1
                or status_one.get("active") != snapshot_one
                or branches_one.get("main") != snapshot_one
                or status_one.get("last_event") != event_one
                or status_one.get("pending_request") is not None
            ):
                raise AcceptanceError(
                    f"CLI status does not match TUI save receipt: {status_one}"
                )
            request_status = version_json(
                molt_bin,
                env,
                workspace,
                ["request-status", request_one],
                "request ID receipt",
            )
            request_result = mapping_field(
                request_status, "result", "request ID receipt"
            )
            if (
                request_status.get("status") != "committed"
                or request_result.get("generation") != 1
            ):
                raise AcceptanceError(
                    f"request-status did not confirm the TUI save: {request_status}"
                )
            audit_one = version_json(
                molt_bin,
                env,
                workspace,
                ["audit", event_one],
                "audit first TUI commit",
            )
            evidence_one = mapping_field(audit_one, "evidence", "audit first commit")
            reason_one = mapping_field(evidence_one, "reason", "audit first commit")
            projection_one = mapping_field(
                audit_one, "projection", "audit first commit"
            )
            after_one = mapping_field(projection_one, "after", "audit first commit")
            files_one = mapping_field(after_one, "files", "audit first commit")
            if (
                reason_one.get("text")
                != "Saved from the TUI synthetic Versions panel"
                or "config.json" not in files_one
                or audit_one.get("digest_status") != "pending"
            ):
                raise AcceptanceError(
                    f"TUI commit audit evidence unexpected: {audit_one}"
                )

            session.send(b"\x1b")
            session.wait_for(
                lambda t: "LAST SUCCESSFUL SAVE" not in t and " VERSIONS " in t,
                "leave save receipt",
            )
            session.send(b"h")
            text = session.wait_for(
                lambda t: "history 1-1 of 1" in t and "g1 commit" in t,
                "history loaded",
            )
            require(
                ["history 1-1 of 1", "g1 commit", event_one[:20]],
                text,
                "history page",
            )
            session.send(b"a")
            text = session.wait_for(
                lambda t: f"event {event_one}" in t and "digest pending" in t,
                "audit receipt",
            )
            require(
                [
                    f"event {event_one}",
                    "action commit",
                    "reason Saved from the TUI synthetic Versions panel",
                    "digest pending",
                    "after file config.json sha256:",
                    "after file tool.json sha256:",
                ],
                text,
                "audit receipt",
            )

            session.send(b"p")
            text = session.wait_for(
                lambda t: f"reader ID to load {snapshot_one}" in t,
                "pin reader at snapshot one",
            )
            require(
                [f"reader ID to load {snapshot_one}", "displayed tree none"],
                text,
                "pin snapshot one",
            )
            session.send(b"l")
            session.wait_for(
                lambda t: "reader snapshot displayed" in t and "managed files 2" in t,
                "read pinned snapshot one",
            )
            panel = version_panel_text(session)
            require([snapshot_one, "managed files 2"], panel, "read snapshot one")

            session.send(b"t")
            text = session.wait_for(
                lambda t: (
                    f"TREE · snapshot {snapshot_one}" in t
                    and "FILES 2" in t
                    and "pty-one" in t
                ),
                "managed tree shows pinned snapshot one",
            )
            require(
                ["TREE · snapshot ", "FILES 2", "config.json", "tool.json", "pty-one"],
                text,
                "managed tree snapshot one",
            )

            session.send(b"\x16")
            session.wait_for(
                lambda t: " VERSIONS " in t and "generation 1" in t,
                "reopen Versions at generation 1",
            )
            replace_editor_draft(session, draft_two, "second commit")
            save_and_wait(session, 2, "second commit")
            status_two = version_json(
                molt_bin, env, workspace, ["status"], "status after second TUI commit"
            )
            snapshot_two = string_field(
                mapping_field(status_two, "branches", "status after second TUI commit"),
                "main",
                "status after second TUI commit",
            )
            if status_two.get("generation") != 2 or snapshot_two == snapshot_one:
                raise AcceptanceError(
                    f"second TUI commit did not advance generation 2: {status_two}"
                )

            session.send(b"l")
            session.wait_for(
                lambda t: "reader snapshot displayed" in t and "managed files 2" in t,
                "old pinned reader after second commit",
            )
            panel = version_panel_text(session)
            require([snapshot_one, "managed files 2"], panel, "old pinned reader")
            forbid([snapshot_two], panel, "old pinned reader stayed on snapshot one")
            session.send(b"t")
            text = session.wait_for(
                lambda t: (
                    f"TREE · snapshot {snapshot_one}" in t
                    and "pty-one" in t
                    and "pty-two" not in t
                ),
                "tree still shows pinned snapshot one",
            )
            require(
                [f"TREE · snapshot {snapshot_one}", "pty-one"],
                text,
                "fixed snapshot one after second commit",
            )

            session.send(b"\x16")
            session.wait_for(
                lambda t: " VERSIONS " in t and "generation 2" in t,
                "reopen Versions at generation 2",
            )
            session.send(b"p")
            session.wait_for(
                lambda t: f"reader ID to load {snapshot_two}" in t,
                "pin reader at snapshot two",
            )
            session.send(b"l")
            session.wait_for(
                lambda t: "reader snapshot displayed" in t and "managed files 2" in t,
                "read pinned snapshot two",
            )
            panel = version_panel_text(session)
            require([snapshot_two, "managed files 2"], panel, "read snapshot two")
            session.send(b"t")
            text = session.wait_for(
                lambda t: (
                    f"TREE · snapshot {snapshot_two}" in t
                    and "pty-two" in t
                    and "pty-one" not in t
                ),
                "tree shows newly pinned snapshot two",
            )
            require(
                [f"TREE · snapshot {snapshot_two}", "pty-two"],
                text,
                "new pinned snapshot two",
            )

            session.send(b"\x16")
            session.wait_for(
                lambda t: " VERSIONS " in t and "generation 2" in t,
                "Versions panel before resize",
            )
            session.resize(80, 24)

            def panel_80(visible: str) -> bool:
                rows = visible.splitlines()
                return (
                    len(rows) == 24
                    and len(rows[0]) == 80
                    and " VERSIONS " in visible
                    and "generation 2" in visible
                )

            text = session.wait_for(panel_80, "Versions panel resized to 80x24")
            require(
                [" VERSIONS ", "state_id", "generation 2"],
                text,
                "Versions panel at 80x24",
            )
            session.send(b"\x1b")
            text = session.wait_for(
                lambda t: (
                    " VERSIONS " not in t
                    and "TREE · snapshot" in t
                    and "FILES 2" in t
                ),
                "close Versions panel at 80x24",
            )
            require(["TREE · snapshot", "FILES 2"], text, "managed tree at 80x24")
            session.send(b"\x11")
            assert_clean_exit(session, "workspace session")

        final_status = version_json(
            molt_bin, env, workspace, ["status"], "final workspace status"
        )
        final_branches = mapping_field(
            final_status, "branches", "final workspace status"
        )
        if (
            final_status.get("generation") != 2
            or final_status.get("active") != snapshot_two
            or final_branches.get("main") != snapshot_two
            or final_status.get("pending_request") is not None
        ):
            raise AcceptanceError(f"workspace changed after TUI exit: {final_status}")
        assert_no_tui_temp_dirs(home, "workspace session")
        return (
            "Ctrl+V workspace commit g1 receipt/request ID g2 history/audit, "
            "fixed pin/read across commits, resize 80x24, clean exit"
        )
    finally:
        if kernel_process is not None:
            kernel_process.stop(force=True)


def scenario_workspace_conflict_recovery(
    molt_bin: Path,
    binary: Path,
    kernel: Path | None,
    fault_kernel: Path | None,
    kernel_error: str | None,
    root: Path,
) -> str:
    if kernel is None or fault_kernel is None:
        raise AcceptanceError(
            f"temporary kernel unavailable: {kernel_error or 'unknown build failure'}"
        )
    home = root / "h2"
    home.mkdir()
    env = workspace_cli_env(home, molt_bin)
    workspace = root / "ws2"
    kernels: list[KernelProcess] = []
    try:
        init_temp_workspace(molt_bin, env, workspace, kernel)
        kernels.append(
            start_temp_kernel(molt_bin, env, workspace, kernel, root / "kernel-ws2.log")
        )
        draft_one = '{"reply_format":"plain","prefix":"pty-one"}'
        draft_two = '{"reply_format":"plain","prefix":"pty-two"}'
        draft_keep = '{"reply_format":"plain","prefix":"pty-keep-draft"}'
        pending_config = '{"reply_format":"plain","prefix":"pending-pty"}'

        with PtySession(
            molt_bin,
            [
                "tui",
                "--version-workspace",
                str(workspace),
                "--base-url",
                "http://127.0.0.1:9",
            ],
            120,
            40,
            home,
            env_extra=connector_env(molt_bin, binary),
        ) as session:
            session.wait_for(
                lambda t: "molt connected" in t and "CHAT" in t,
                "conflict TUI connects in live mode",
                timeout=10.0,
            )
            session.send(b"\x16")
            session.wait_for(
                lambda t: " VERSIONS " in t and "generation 0" in t,
                "open Versions for conflict scenario",
            )
            replace_editor_draft(session, draft_one, "conflict baseline g1")
            save_and_wait(session, 1, "conflict baseline g1")
            replace_editor_draft(session, draft_two, "conflict baseline g2")
            save_and_wait(session, 2, "conflict baseline g2")

            status_two = version_json(
                molt_bin, env, workspace, ["status"], "baseline generation 2"
            )
            snapshot_two = string_field(
                mapping_field(status_two, "branches", "baseline generation 2"),
                "main",
                "baseline generation 2",
            )
            if status_two.get("generation") != 2:
                raise AcceptanceError(f"baseline did not reach generation 2: {status_two}")

            replace_editor_draft(session, draft_keep, "stale draft")
            edit_three = write_managed_edit(
                root / "edit-external-three",
                '{"reply_format":"plain","prefix":"external-three"}',
            )
            third = commit_files_cli(
                molt_bin,
                env,
                workspace,
                edit_three,
                2,
                snapshot_two,
                "external commit while TUI panel was open",
                "external generation 3 commit",
            )
            snapshot_three = string_field(
                third, "snapshot", "external generation 3 commit"
            )
            event_three = string_field(third, "event", "external generation 3 commit")

            session.send(b"s")
            text = session.wait_for(
                lambda t: (
                    "operation failed" in t
                    and "stale" in t
                    and "draft bytes" in t
                    and draft_keep in t
                ),
                "stale conflict preserves draft",
                timeout=10.0,
            )
            require(
                ["operation failed", "stale", "draft bytes", draft_keep],
                text,
                "stale conflict panel",
            )
            status_after_conflict = version_json(
                molt_bin, env, workspace, ["status"], "status after stale conflict"
            )
            if (
                status_after_conflict.get("generation") != 3
                or status_after_conflict.get("last_event") != event_three
                or status_after_conflict.get("active") != snapshot_three
            ):
                raise AcceptanceError(
                    f"stale TUI save changed workspace: {status_after_conflict}"
                )

            session.send(b"r")
            text = session.wait_for(
                lambda t: (
                    "generation 3" in t
                    and f"main head {snapshot_three}" in t
                    and "pending none" in t
                ),
                "refresh to external generation 3",
            )
            require(
                [
                    "generation 3",
                    f"active {snapshot_three}",
                    f"main head {snapshot_three}",
                    "pending none",
                ],
                text,
                "refreshed external generation 3 panel",
            )

            session.send(b"b")
            text = session.wait_for(
                lambda t: (
                    "file recovery committed · generation 4" in t
                    and "stage commit-files" in t
                    and "request ID" in t
                ),
                "b restores previous main tree as generation 4",
                timeout=10.0,
            )
            require(
                ["file recovery committed · generation 4", "stage commit-files"],
                text,
                "file recovery report",
            )
            status_four = version_json(
                molt_bin, env, workspace, ["status"], "status after b recovery"
            )
            snapshot_four = string_field(status_four, "active", "status after b recovery")
            event_four = string_field(status_four, "last_event", "status after b recovery")
            if (
                status_four.get("generation") != 4
                or status_four.get("pending_request") is not None
            ):
                raise AcceptanceError(f"b recovery did not reach generation 4: {status_four}")
            show_four = version_json(
                molt_bin,
                env,
                workspace,
                ["show", snapshot_four],
                "show recovered generation 4",
            )
            show_two = version_json(
                molt_bin,
                env,
                workspace,
                ["show", snapshot_two],
                "show predecessor generation 2",
            )
            show_three = version_json(
                molt_bin,
                env,
                workspace,
                ["show", snapshot_three],
                "show external generation 3",
            )
            if (
                show_four.get("files") != show_two.get("files")
                or show_four.get("files") == show_three.get("files")
            ):
                raise AcceptanceError(
                    "b recovery did not restore the predecessor file tree as a forward commit"
                )
            audit_four = version_json(
                molt_bin,
                env,
                workspace,
                ["audit", event_four],
                "audit b recovery",
            )
            if (
                mapping_field(
                    mapping_field(audit_four, "evidence", "audit b recovery"),
                    "reason",
                    "audit b recovery",
                ).get("text")
                != "TUI file recovery to the previous main tree"
            ):
                raise AcceptanceError(f"b recovery audit reason unexpected: {audit_four}")

            # Leave the TUI panel open, stop the kernel, and leave a real pending
            # request from a crash after the kernel journal was persisted.
            kernels.pop().stop(force=True)
            marker = root / "pending-ws2-marker"
            if marker.exists():
                marker.unlink()
            fault_process = start_temp_kernel(
                molt_bin,
                env,
                workspace,
                fault_kernel,
                root / "kernel-ws2-fault.log",
                extra_env={
                    "MOLT_KERNEL_PAUSE_AT": "journal.persisted",
                    "MOLT_KERNEL_PAUSE_MARKER": str(marker),
                },
            )
            kernels.append(fault_process)
            edit_pending = write_managed_edit(root / "edit-pending", pending_config)
            fault_args = [
                "commit-files",
                "--root",
                str(edit_pending),
                "--manifest",
                str(edit_pending / "manifest.json"),
                "--branch",
                "main",
                "--expect-generation",
                "4",
                "--expect-head",
                snapshot_four,
                "--activate",
                "--reason",
                "PTY pending recovery",
                "--reason-source",
                "PTY acceptance operator",
                "--include-request-id",
            ]
            fault_command = [
                str(molt_bin),
                "version",
                "--workspace",
                str(workspace),
                *fault_args,
            ]
            fault_cli = subprocess.Popen(
                fault_command,
                cwd=REPO_ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 20.0
                while not marker.exists():
                    if fault_cli.poll() is not None:
                        out, err = fault_cli.communicate()
                        raise AcceptanceError(
                            "faulted pending commit exited before pause marker: "
                            f"code {fault_cli.returncode}; stdout {out.strip()}; "
                            f"stderr {err.strip()}"
                        )
                    if time.monotonic() >= deadline:
                        fault_cli.kill()
                        fault_cli.wait()
                        raise AcceptanceError(
                            "timed out waiting for kernel journal.persisted pause marker"
                        )
                    time.sleep(0.05)
                fault_process.stop(force=True)
                kernels.remove(fault_process)
                try:
                    stdout, stderr = fault_cli.communicate(timeout=10.0)
                except subprocess.TimeoutExpired:
                    fault_cli.kill()
                    stdout, stderr = fault_cli.communicate()
                    raise AcceptanceError(
                        "faulted pending commit did not exit after kernel kill"
                    ) from None
            finally:
                if fault_cli.poll() is None:
                    fault_cli.kill()
                    fault_cli.wait()
            if fault_cli.returncode != 4 or "needs recovery" not in stderr:
                raise AcceptanceError(
                    "faulted pending commit did not report recovery-required exit 4: "
                    f"code {fault_cli.returncode}; stdout {stdout.strip()}; "
                    f"stderr {stderr.strip()}"
                )
            broker = json.loads(
                (workspace / "broker.json").read_text(encoding="utf-8")
            )
            pending = mapping_field(broker, "pending", "broker pending request")
            request_id = string_field(
                mapping_field(pending, "params", "broker pending request"),
                "request_id",
                "broker pending request",
            )
            if request_id not in stderr:
                raise AcceptanceError(
                    f"faulted commit stderr omitted pending request {request_id}: {stderr}"
                )

            kernels.append(
                start_temp_kernel(
                    molt_bin,
                    env,
                    workspace,
                    kernel,
                    root / "kernel-ws2-restart.log",
                )
            )
            pending_status = version_json(
                molt_bin, env, workspace, ["status"], "status with pending request"
            )
            if (
                pending_status.get("generation") != 4
                or pending_status.get("pending_request") != request_id
            ):
                raise AcceptanceError(
                    f"restarted kernel did not preserve pending request: {pending_status}"
                )

            session.send(b"r")
            text = session.wait_for(
                lambda t: (
                    f"pending {request_id}" in t and "generation 4" in t
                ),
                "panel shows pending request after refresh",
                timeout=10.0,
            )
            require(
                [f"pending {request_id}", "generation 4", "state_id"],
                text,
                "pending refresh panel",
            )

            session.send(b"u")
            text = session.wait_for(
                lambda t: (
                    "generation 5" in t
                    and "pending none" in t
                    and "state_id" in t
                ),
                "u recovers pending request to generation 5",
                timeout=10.0,
            )
            require(
                ["generation 5", "pending none", "state_id"],
                text,
                "recovered generation 5 panel",
            )
            status_five = version_json(
                molt_bin, env, workspace, ["status"], "status after u recovery"
            )
            snapshot_five = string_field(
                status_five, "active", "status after u recovery"
            )
            event_five = string_field(
                status_five, "last_event", "status after u recovery"
            )
            branches_five = mapping_field(
                status_five, "branches", "status after u recovery"
            )
            if (
                status_five.get("generation") != 5
                or status_five.get("pending_request") is not None
                or snapshot_five == snapshot_four
                or branches_five.get("main") != snapshot_five
            ):
                raise AcceptanceError(
                    f"u recovery did not commit generation 5: {status_five}"
                )
            request_five = version_json(
                molt_bin,
                env,
                workspace,
                ["request-status", request_id],
                "request-status after u recovery",
            )
            if (
                request_five.get("status") != "committed"
                or mapping_field(
                    request_five, "result", "request-status after u recovery"
                ).get("generation")
                != 5
            ):
                raise AcceptanceError(
                    f"u recovery did not commit the original request ID: {request_five}"
                )
            show_five = version_json(
                molt_bin,
                env,
                workspace,
                ["show", snapshot_five],
                "show recovered generation 5",
            )
            files_five = mapping_field(
                show_five, "files", "show recovered generation 5"
            )
            config_entry = mapping_field(
                files_five, "config.json", "show recovered generation 5"
            )
            if config_entry.get("sha256") != (
                "sha256:" + hashlib.sha256(pending_config.encode("utf-8")).hexdigest()
            ):
                raise AcceptanceError(
                    "u recovery did not apply the original pending edit content"
                )
            audit_five = version_json(
                molt_bin,
                env,
                workspace,
                ["audit", event_five],
                "audit u recovery",
            )
            if (
                mapping_field(
                    mapping_field(audit_five, "evidence", "audit u recovery"),
                    "reason",
                    "audit u recovery",
                ).get("text")
                != "PTY pending recovery"
            ):
                raise AcceptanceError(f"u recovery audit reason unexpected: {audit_five}")

            session.send(b"\x11")
            assert_clean_exit(session, "workspace conflict and recovery")

        final_status = version_json(
            molt_bin, env, workspace, ["status"], "final conflict status"
        )
        if (
            final_status.get("generation") != 5
            or final_status.get("pending_request") is not None
        ):
            raise AcceptanceError(
                f"workspace changed after recovery TUI exit: {final_status}"
            )
        with PtySession(
            molt_bin,
            ["tui", "--version-workspace", str(workspace), "--base-url", "http://127.0.0.1:9"],
            120,
            40,
            home,
            env_extra=connector_env(molt_bin, binary),
        ) as session:
            session.wait_for(lambda t: "molt connected" in t, "A+ connected", timeout=10.0)
            session.send(b"\x16")
            session.wait_for(lambda t: "x switch" in t, "A+ Versions")
            for key, action, target, generation in (
                (b"z", "rollback", snapshot_four, 6),
                (b"x", "switch", snapshot_five, 7),
            ):
                session.send(key)
                session.wait_for(
                    lambda t, action=action, target=target: f"Confirm {action}" in t and f"to {target}" in t,
                    f"confirm {action}",
                )
                session.send(b"y")
                session.wait_for(
                    lambda t, action=action, generation=generation: f"{action} committed" in t and f"generation {generation}" in t,
                    f"{action} receipt",
                    timeout=10.0,
                )
                status = version_json(molt_bin, env, workspace, ["status"], action)
                if (
                    status.get("active") != target
                    or status.get("generation") != generation
                    or mapping_field(status, "branches", action).get("main") != snapshot_five
                ):
                    raise AcceptanceError(f"unexpected {action} status: {status}")
            session.send(b"q\t\t")
            session.wait_for(lambda t: "g preview active config.json" in t, "Live Settings")
            session.send(b"g")
            text = session.wait_for(
                lambda t: "reply_format plain" in t and "other fields redacted" in t,
                "read-only active config preview",
                timeout=10.0,
            )
            if "pending-pty" in text:
                raise AcceptanceError("Settings exposed free-form prefix")
            session.send(b"\x11")
            assert_clean_exit(session, "A+ active operations")
        assert_no_tui_temp_dirs(home, "workspace conflict and recovery")
        return (
            "stale conflict kept draft without writing, b restored predecessor at g4, "
            "faulted pending request recovered with u at g5, rollback g6, switch g7, redacted Settings, clean exit"
        )
    finally:
        for process in kernels:
            process.stop(force=True)


def is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def build_or_resolve_binary(args: argparse.Namespace) -> Path:
    if args.bin:
        binary = Path(args.bin).resolve()
        if not is_executable(binary):
            raise SystemExit(f"molt-tui binary is not executable: {binary}")
        return binary
    if not args.no_build:
        command = ["cargo", "build", "-p", "molt-tui", "--offline"]
        print(f"+ {' '.join(command)}", flush=True)
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            sys.stderr.write(completed.stdout)
            raise SystemExit(f"build failed with exit code {completed.returncode}")
    if not is_executable(DEFAULT_BIN):
        raise SystemExit(
            f"molt-tui binary not found at {DEFAULT_BIN}; run cargo build -p molt-tui --offline"
        )
    return DEFAULT_BIN


def resolve_launcher(args: argparse.Namespace) -> Path:
    raw = args.molt_bin or os.environ.get("MOLT_BIN")
    if raw:
        path = Path(raw).expanduser().resolve()
        if not is_executable(path):
            raise SystemExit(f"molt launcher is not executable: {path}")
        return path

    candidates = [REPO_ROOT / ".venv" / "bin" / "molt"]
    try:
        completed = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "worktree", "list", "--porcelain"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        completed = None
    if completed is not None and completed.returncode == 0:
        for line in completed.stdout.splitlines():
            if line.startswith("worktree "):
                main = Path(line.removeprefix("worktree "))
                candidates.append(main / ".venv" / "bin" / "molt")
                break

    for candidate in candidates:
        if is_executable(candidate):
            return candidate.resolve()
    checked = ", ".join(str(candidate) for candidate in candidates)
    raise SystemExit(
        "molt launcher not found; pass --molt-bin PATH or set MOLT_BIN "
        f"(checked {checked})"
    )


def resolve_kernels(
    args: argparse.Namespace, root: Path
) -> tuple[Path | None, Path | None, str | None]:
    normal: Path | None = None
    if args.kernel_bin:
        normal = Path(args.kernel_bin).expanduser().resolve()
        if not is_executable(normal):
            raise SystemExit(f"molt-kernel is not executable: {normal}")
    fault: Path | None = None
    if args.fault_kernel_bin:
        fault = Path(args.fault_kernel_bin).expanduser().resolve()
        if not is_executable(fault):
            raise SystemExit(f"fault-injection kernel is not executable: {fault}")
    build_error: str | None = None
    if fault is None:
        fault, build_error = build_fault_kernel(root)
        if build_error is not None:
            print(f"fault-injection kernel build failed: {build_error}", flush=True)
    if normal is None:
        normal = fault
    return normal, fault, build_error


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bin",
        help="explicit molt-tui binary path (skips the offline cargo build)",
    )
    parser.add_argument(
        "--molt-bin",
        help=(
            "explicit molt CLI launcher path for `molt tui` checks "
            "(default: MOLT_BIN, repo .venv, or main worktree .venv)"
        ),
    )
    parser.add_argument(
        "--no-build",
        action="store_true",
        help="reuse target/debug/molt-tui without running cargo build",
    )
    parser.add_argument(
        "--kernel-bin",
        help=(
            "molt-kernel executable for temporary workspace scenarios "
            "(default: temp fault-injection build)"
        ),
    )
    parser.add_argument(
        "--fault-kernel-bin",
        help=(
            "fault-injection molt-kernel executable for pending-recovery "
            "scenarios (default: temp offline build)"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    binary = build_or_resolve_binary(args)
    molt_bin = resolve_launcher(args)
    print(f"molt-tui binary: {binary}", flush=True)
    print(f"molt launcher: {molt_bin}", flush=True)
    failures = 0
    with tempfile.TemporaryDirectory(prefix="molt-tui-pty-") as temp:
        root = Path(temp)
        kernel, fault_kernel, kernel_error = resolve_kernels(args, root)
        print(f"kernel: {kernel or 'unavailable'}", flush=True)
        print(f"fault kernel: {fault_kernel or 'unavailable'}", flush=True)
        scenarios = [
            (
                "mock-80x24-startup-tabs-help-quit",
                lambda root: scenario_mock_80x24(binary, root),
            ),
            ("mock-120x40-render", lambda root: scenario_mock_120x40(binary, root)),
            (
                "mid-session-resize",
                lambda root: scenario_mid_session_resize(binary, root),
            ),
            (
                "term-dumb-and-non-tty",
                lambda root: scenario_terminal_rejections(binary, root),
            ),
            (
                "live-mode-hides-mock-as-real",
                lambda root: scenario_live_mode(binary, root),
            ),
            (
                "launcher-molt-tui-mock",
                lambda root: scenario_launcher_mock(molt_bin, binary, root),
            ),
            (
                "launcher-molt-tui-live-offline",
                lambda root: scenario_launcher_live_offline(molt_bin, binary, root),
            ),
            (
                "launcher-term-dumb-and-non-tty",
                lambda root: scenario_launcher_terminal_rejections(
                    molt_bin, binary, root
                ),
            ),
            (
                "launcher-missing-tui-q11-x2",
                lambda root: scenario_launcher_missing_tui_q11(molt_bin, root),
            ),
            (
                "workspace-session-commit-receipt-history-pin-resize",
                lambda root: scenario_workspace_session(
                    molt_bin, binary, kernel, kernel_error, root
                ),
            ),
            (
                "workspace-conflict-b-recovery-pending-u",
                lambda root: scenario_workspace_conflict_recovery(
                    molt_bin, binary, kernel, fault_kernel, kernel_error, root
                ),
            ),
        ]
        for name, scenario in scenarios:
            try:
                detail = scenario(root)
            except AcceptanceError as error:
                failures += 1
                print(f"[FAIL] {name}: {error}", flush=True)
            except Exception as error:  # noqa: BLE001 - keep reporting all scenarios
                failures += 1
                print(
                    f"[FAIL] {name}: unexpected {type(error).__name__}: {error}",
                    flush=True,
                )
            else:
                print(f"[PASS] {name}: {detail}", flush=True)
        temp_path = root
    if temp_path.exists():
        print(f"[FAIL] cleanup: temporary directory still exists: {temp_path}", flush=True)
        failures += 1
    if failures:
        print(f"PTY ACCEPTANCE FAILED: {failures} failed", flush=True)
        return 1
    print(
        f"PTY ACCEPTANCE OK: {len(scenarios)} scenarios passed; temporary state removed",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
