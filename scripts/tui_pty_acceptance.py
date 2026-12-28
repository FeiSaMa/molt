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

No network or model call is made: the live check removes DEEPSEEK_API_KEY and
MOLT_API_KEY_HELPER and points --base-url at a closed loopback port. All
temporary state lives in a TemporaryDirectory and is removed before exit.
"""

from __future__ import annotations

import argparse
import codecs
import fcntl
import os
import pty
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
            lambda t: "TREE · unavailable" in t and "UNAVAILABLE · TREE" in t,
            "live Tree unavailable panel",
        )
        require(
            [
                "molt · v3 · live · demo panels unavailable",
                "UNAVAILABLE · TREE",
                "live mode · not connected to a real data source",
                "no real session-tree store is connected",
                "nothing on this screen reflects real state",
                "demo data is hidden · demo actions are disabled",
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
                "TREE · unavailable",
                ["UNAVAILABLE · TREE", "CONFIG · demo only"],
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
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    binary = build_or_resolve_binary(args)
    molt_bin = resolve_launcher(args)
    print(f"molt-tui binary: {binary}", flush=True)
    print(f"molt launcher: {molt_bin}", flush=True)
    scenarios = [
        (
            "mock-80x24-startup-tabs-help-quit",
            lambda root: scenario_mock_80x24(binary, root),
        ),
        ("mock-120x40-render", lambda root: scenario_mock_120x40(binary, root)),
        ("mid-session-resize", lambda root: scenario_mid_session_resize(binary, root)),
        ("term-dumb-and-non-tty", lambda root: scenario_terminal_rejections(binary, root)),
        ("live-mode-hides-mock-as-real", lambda root: scenario_live_mode(binary, root)),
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
            lambda root: scenario_launcher_terminal_rejections(molt_bin, binary, root),
        ),
    ]
    failures = 0
    with tempfile.TemporaryDirectory(prefix="molt-tui-pty-") as temp:
        root = Path(temp)
        for name, scenario in scenarios:
            try:
                detail = scenario(root)
            except AcceptanceError as error:
                failures += 1
                print(f"[FAIL] {name}: {error}", flush=True)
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
