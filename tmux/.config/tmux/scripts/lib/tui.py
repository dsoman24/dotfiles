"""Shared terminal, ANSI, Unicode-width, and input helpers for tmux TUI popups.

Zero external dependencies (Python 3.7+ stdlib only).
"""

from __future__ import annotations

import os
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
import tty
import unicodedata
from typing import Any, Callable

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
UNDERLINE = "\033[4m"
REVERSE = "\033[7m"
RED = "\033[31m"
BOLD_RED = "\033[1;31m"
GREEN = "\033[32m"
BOLD_GREEN = "\033[1;32m"
YELLOW = "\033[33m"
BOLD_YELLOW = "\033[1;33m"
BLUE = "\033[34m"
BOLD_BLUE = "\033[1;34m"
MAGENTA = "\033[35m"
BOLD_MAGENTA = "\033[1;35m"
CYAN = "\033[36m"
BOLD_CYAN = "\033[1;36m"

_ANSI_ESC_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-9;?]*[ -/]*[@-~]"  # CSI (SGR, cursor, etc.)
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC (hyperlinks, titles)
    r"|[PX^_][^\x1b]*\x1b\\"  # DCS/SOS/PM/APC
    r"|[@-Z\\-_]"  # 2-byte escape
    r")"
)
_SGR_RE = re.compile(r"^\x1b\[([0-9;]*)m$")
_SGR_MOUSE_RE = re.compile(r"^\x1b\[<(\d+);(\d+);(\d+)([Mm])$")


def char_width(ch: str) -> int:
    """Display column width of a single Unicode character."""
    if not ch or ord(ch) < 32 or ord(ch) == 127:
        return 0
    if unicodedata.combining(ch):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def display_width(text: str) -> int:
    """Visible column width of plain text (without ANSI escapes)."""
    return sum(char_width(ch) for ch in text)


def strip_ansi(text: str) -> str:
    """Remove ANSI escape sequences from text."""
    return _ANSI_ESC_RE.sub("", text)


def truncate_plain(text: str, max_width: int) -> str:
    """Truncate plain text to fit within max_width terminal columns."""
    if max_width <= 0:
        return ""
    if display_width(text) <= max_width:
        return text
    target = max_width if max_width <= 3 else max_width - 3
    suffix = "" if max_width <= 3 else "..."
    out: list[str] = []
    w = 0
    for ch in text:
        cw = char_width(ch)
        if w + cw > target:
            break
        out.append(ch)
        w += cw
    return "".join(out) + suffix


def _sgr_resets(params: str) -> bool:
    """Return True if an SGR parameter string contains a full reset."""
    if not params:
        return True
    return any(part in ("", "0") for part in params.split(";"))


def _layout_ansi_line(line: str, max_width: int, *, wrap: bool) -> list[str]:
    """Clip or soft-wrap a line containing ANSI SGR codes within max_width columns."""
    if max_width <= 0 or not line:
        return [""]

    lines: list[str] = []
    cur: list[str] = []
    vis = 0
    saw_sgr = False
    active_sgr: list[str] = []
    pos = 0
    n = len(line)

    def _flush_line() -> None:
        nonlocal cur, vis, saw_sgr
        if saw_sgr:
            cur.append(RESET)
        lines.append("".join(cur))
        cur = list(active_sgr)
        saw_sgr = bool(active_sgr)
        vis = 0

    while pos < n and (wrap or vis < max_width):
        if line[pos] == "\x1b":
            m = _ANSI_ESC_RE.match(line, pos)
            if m:
                seq = m.group(0)
                sgr = _SGR_RE.match(seq)
                if sgr:
                    cur.append(seq)
                    saw_sgr = True
                    if wrap:
                        if _sgr_resets(sgr.group(1)):
                            active_sgr.clear()
                        else:
                            active_sgr.append(seq)
                pos = m.end()
                continue
            pos += 1
            continue

        ch = line[pos]
        pos += 1
        if ch == "\t":
            spaces = 4 - (vis % 4)
            if wrap and vis + spaces > max_width and vis > 0:
                _flush_line()
                spaces = min(4, max_width)
            else:
                spaces = min(spaces, max_width - vis)
            cur.append(" " * spaces)
            vis += spaces
            continue

        cw = char_width(ch)
        if cw == 0:
            continue
        if vis + cw > max_width:
            if not wrap:
                break
            if vis > 0:
                _flush_line()
        if cw <= max_width:
            cur.append(ch)
            vis += cw

    if saw_sgr:
        cur.append(RESET)
    lines.append("".join(cur))
    return lines


def wrap_ansi_line(line: str, max_width: int) -> list[str]:
    """Soft-wrap a line containing ANSI SGR codes to fit within max_width columns."""
    return _layout_ansi_line(line, max_width, wrap=True)


def clip_ansi_line(line: str, max_width: int) -> str:
    """Clip a line containing ANSI escapes to max_width visible columns."""
    return _layout_ansi_line(line, max_width, wrap=False)[0]


def pad_ansi_line(line: str, width: int) -> str:
    """Clip an ANSI-styled line to width and right-pad with spaces to exact column width."""
    if width <= 0:
        return ""
    clipped = clip_ansi_line(line, width)
    vis = display_width(strip_ansi(clipped))
    if vis < width:
        return clipped + (" " * (width - vis))
    return clipped


def slice_ansi_line(line: str, offset: int, max_width: int) -> str:
    """Slice visible columns [offset, offset + max_width) preserving active ANSI SGR state."""
    if max_width <= 0 or not line:
        return ""
    if offset <= 0:
        return clip_ansi_line(line, max_width)

    active_sgr: list[str] = []
    cur: list[str] = []
    saw_sgr = False
    started = False
    col = 0
    vis = 0
    pos = 0
    n = len(line)

    def _begin() -> None:
        nonlocal started, saw_sgr
        if not started:
            started = True
            if active_sgr:
                cur.extend(active_sgr)
                saw_sgr = True

    while pos < n and vis < max_width:
        if line[pos] == "\x1b":
            m = _ANSI_ESC_RE.match(line, pos)
            if m:
                seq = m.group(0)
                sgr = _SGR_RE.match(seq)
                if sgr:
                    if _sgr_resets(sgr.group(1)):
                        active_sgr.clear()
                    else:
                        active_sgr.append(seq)
                    if started:
                        cur.append(seq)
                        saw_sgr = True
                pos = m.end()
                continue
            pos += 1
            continue

        ch = line[pos]
        pos += 1
        if ch == "\t":
            spaces = 4 - (col % 4)
            for _ in range(spaces):
                if vis >= max_width:
                    break
                if col >= offset:
                    _begin()
                    cur.append(" ")
                    vis += 1
                col += 1
            continue

        cw = char_width(ch)
        if cw == 0:
            continue
        if col + cw <= offset:
            col += cw
            continue
        if col < offset:
            # Wide char straddling left edge: emit filler space for visible right half
            _begin()
            cur.append(" ")
            vis += 1
            col += cw
            continue
        if vis + cw > max_width:
            break
        _begin()
        cur.append(ch)
        vis += cw
        col += cw

    if saw_sgr:
        cur.append(RESET)
    return "".join(cur)


def format_divider(label: str, width: int) -> str:
    """Format a subtle dim box-drawing section divider."""
    spaced = f" {label} "
    rule_fill = max(0, width - 5 - display_width(spaced))
    divider = f" ───{spaced}{'─' * rule_fill} "
    return f"{DIM}{truncate_plain(divider, width)}{RESET}"


def join_summary_items(items: list[tuple[str, str]], width: int) -> str:
    """Join (plain, styled) header items, falling back to truncated plain text if tight."""
    if not items:
        return ""
    plain_summary = " · ".join(p for p, _ in items)
    if display_width(f" {plain_summary}") > width:
        return f" {truncate_plain(plain_summary, max(1, width - 1))}"
    return f" {' · '.join(s for _, s in items)}"


def append_centered_message(lines: list[str], msg: str, width: int, target_len: int, rows: int) -> None:
    """Append a vertically and horizontally centered dim message up to target_len lines."""
    pad_top = max(0, (rows - 1) // 2)
    for _ in range(pad_top):
        lines.append("")
    clipped = truncate_plain(msg, max(1, width - 2))
    pad_left = max(1, (width - display_width(clipped)) // 2)
    lines.append(f"{' ' * pad_left}{DIM}{clipped}{RESET}")
    while len(lines) < target_len:
        lines.append("")


def format_filter_footer(width: int, query: str, confirm_hint: str) -> str:
    """Format the shared active `/` filter-input footer bar."""
    prompt = f" / {query}█"
    gap = max(2, width - display_width(prompt) - display_width(confirm_hint) - 1)
    if display_width(prompt) + gap + display_width(confirm_hint) + 1 <= width:
        return f"{CYAN}{BOLD}{prompt}{RESET}{' ' * gap}{DIM}{confirm_hint}{RESET} "
    return f"{CYAN}{BOLD}{truncate_plain(prompt, width)}{RESET}"


def parse_sgr_mouse(key: str) -> tuple[int, int, int, str] | None:
    """Parse an SGR mouse escape sequence into (button, col, row, kind)."""
    m = _SGR_MOUSE_RE.match(key)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)


def handle_filter_key(key: str, query: str) -> tuple[str | None, str, int]:
    """Handle common filter-mode keypresses. Returns (action, new_query, move_delta)."""
    if key == "\x1b":
        return "exit_clear", "", 0
    if key in ("\r", "\n"):
        return "confirm", query, 0
    if key in ("\x7f", "\b"):
        return "edit", query[:-1], 0
    if key == "\x15":
        return "edit", "", 0
    if key in ("\x1b[B", "\x1bOB", "\x0e"):
        return "move", query, 1
    if key in ("\x1b[A", "\x1bOA", "\x10"):
        return "move", query, -1
    if len(key) == 1 and key.isprintable():
        return "edit", query + key, 0
    return None, query, 0


CMD_TIMEOUT_RC = -2


class ProcessRegistry:
    """Thread-safe registry of active child Popen handles for instant cancellation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: dict[int, tuple[subprocess.Popen[Any], bool]] = {}

    def register(self, proc: subprocess.Popen[Any], *, killable: bool = True) -> None:
        with self._lock:
            self._procs[id(proc)] = (proc, killable)

    def unregister(self, proc: subprocess.Popen[Any]) -> None:
        with self._lock:
            self._procs.pop(id(proc), None)

    def cancel_all(self, *, only_killable: bool = True) -> None:
        """Send SIGTERM immediately to tracked subprocesses without blocking."""
        with self._lock:
            items = list(self._procs.values())
        for proc, killable in items:
            if only_killable and not killable:
                continue
            if proc.poll() is not None:
                continue
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.terminate()
                except OSError:
                    pass


def _terminate_proc(proc: subprocess.Popen[Any], *, isolated: bool) -> None:
    if proc.poll() is not None:
        return
    if isolated:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except OSError:
                pass
    else:
        try:
            proc.terminate()
        except OSError:
            pass


def _kill_proc(proc: subprocess.Popen[Any], *, isolated: bool) -> None:
    if proc.poll() is not None:
        return
    if isolated:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            proc.kill()
        except OSError:
            pass


def run_cmd(
    argv: list[str],
    cwd: str | None = None,
    *,
    merge_stderr: bool = False,
    timeout: float = 5.0,
    input_text: str | None = None,
    registry: ProcessRegistry | None = None,
    killable: bool = True,
    isolated: bool = False,
) -> tuple[int, str]:
    """Run a subprocess safely and return (returncode, stdout_or_combined).

    Returns ``CMD_TIMEOUT_RC`` (-2) on timeout and ``-1`` on OS/launch errors.
    When ``isolated`` or ``registry`` is set, spawns in a new session with
    ``stdin=DEVNULL`` (unless ``input_text`` is provided) so child processes
    never touch the popup PTY and can be cancelled instantaneously.
    """
    use_isolated = isolated or (registry is not None)
    stdin_arg = subprocess.PIPE if input_text is not None else subprocess.DEVNULL
    stderr_arg = subprocess.STDOUT if merge_stderr else subprocess.PIPE
    try:
        proc: subprocess.Popen[str] = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=stdin_arg,
            stdout=subprocess.PIPE,
            stderr=stderr_arg,
            text=True,
            errors="replace",
            start_new_session=use_isolated,
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return -1, ""

    if registry is not None:
        registry.register(proc, killable=killable)
    try:
        out, _ = proc.communicate(input=input_text, timeout=timeout)
        return proc.returncode if proc.returncode is not None else -1, out or ""
    except subprocess.TimeoutExpired:
        if killable:
            _terminate_proc(proc, isolated=use_isolated)
            try:
                proc.communicate(timeout=0.3)
            except subprocess.TimeoutExpired:
                _kill_proc(proc, isolated=use_isolated)
                try:
                    proc.communicate(timeout=0.2)
                except (subprocess.TimeoutExpired, OSError):
                    pass
            except OSError:
                pass
        else:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        return CMD_TIMEOUT_RC, ""
    except (OSError, subprocess.SubprocessError):
        return -1, ""
    finally:
        if registry is not None:
            registry.unregister(proc)


def drain_fd(fd: int) -> None:
    """Drain all available bytes from a non-blocking pipe file descriptor."""
    if fd < 0:
        return
    try:
        while os.read(fd, 4096):
            pass
    except (BlockingIOError, OSError):
        pass


def read_key(fd: int, timeout: float) -> str | None:
    """Read a keypress or ANSI escape/mouse sequence with timeout."""
    rlist, _, _ = select.select([fd], [], [], max(0.0, timeout))
    if not rlist:
        return None
    b = os.read(fd, 1)
    if not b:
        return None
    if b == b"\x1b":
        buf = bytearray(b)
        while select.select([fd], [], [], 0.025)[0]:
            nxt = os.read(fd, 1)
            if not nxt:
                break
            buf.extend(nxt)
            if len(buf) >= 32:
                break
            if len(buf) >= 3 and buf[1:2] in (b"[", b"O") and 0x40 <= buf[-1] <= 0x7E:
                break
        return buf.decode("utf-8", errors="ignore")
    first = b[0]
    if first >= 0xC0:
        expected = 2 if first < 0xE0 else (3 if first < 0xF0 else 4)
        buf = bytearray(b)
        while len(buf) < expected and select.select([fd], [], [], 0.01)[0]:
            nxt = os.read(fd, 1)
            if not nxt:
                break
            buf.extend(nxt)
        return buf.decode("utf-8", errors="ignore")
    return b.decode("utf-8", errors="ignore")


def terminal_size() -> tuple[int, int]:
    """Return current (columns, rows) with a safe fallback."""
    return shutil.get_terminal_size((80, 24))


class TerminalSession:
    """Context manager for raw TTY, alt-screen, SGR mouse, SIGWINCH wake pipe, and frame output."""

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self._old_tty: Any = None
        self._prev_winch: Any = None
        self._wake_r = -1
        self._wake_w = -1

    def __enter__(self) -> TerminalSession:
        self._old_tty = termios.tcgetattr(self.fd)
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)
        wake_w = self._wake_w

        def _on_winch(_signum: int, _frame: Any) -> None:
            try:
                os.write(wake_w, b"1")
            except (BlockingIOError, OSError):
                pass

        self._prev_winch = signal.signal(signal.SIGWINCH, _on_winch)
        try:
            tty.setraw(self.fd)
            sys.stdout.write("\033[?1049h\033[?25l\033[?1000h\033[?1006h")
            sys.stdout.flush()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        if self._prev_winch is not None:
            signal.signal(signal.SIGWINCH, self._prev_winch)
            self._prev_winch = None
        for pfd in (self._wake_r, self._wake_w):
            if pfd >= 0:
                try:
                    os.close(pfd)
                except OSError:
                    pass
        self._wake_r = self._wake_w = -1
        try:
            sys.stdout.write("\033[?1006l\033[?1000l\033[?25h\033[?1049l")
            sys.stdout.flush()
        finally:
            if self._old_tty is not None:
                termios.tcsetattr(self.fd, termios.TCSADRAIN, self._old_tty)
                self._old_tty = None

    def draw(self, lines: list[str]) -> None:
        """Draw full-screen frame lines cleanly with clear-to-EOL."""
        buf = ["\033[H"]
        for i, line in enumerate(lines):
            buf.append(line)
            buf.append("\033[K")
            if i < len(lines) - 1:
                buf.append("\r\n")
        sys.stdout.write("".join(buf))
        sys.stdout.flush()

    def wait_key(self, extra_fd: int = -1, on_extra: Callable[[], None] | None = None) -> str | None:
        """Block until input, SIGWINCH, or extra_fd fires; return decoded key if ready."""
        fds = [self.fd, self._wake_r]
        if extra_fd >= 0:
            fds.append(extra_fd)
        try:
            rlist, _, _ = select.select(fds, [], [], None)
        except InterruptedError:
            return None
        if self._wake_r in rlist:
            drain_fd(self._wake_r)
        if extra_fd >= 0 and extra_fd in rlist and on_extra is not None:
            on_extra()
        if self.fd not in rlist:
            return None
        return read_key(self.fd, 0.0)
