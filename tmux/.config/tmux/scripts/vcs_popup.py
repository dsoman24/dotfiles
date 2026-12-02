#!/usr/bin/env python3
"""Lightweight interactive tmux VCS status & log popup (C-a g).

Zero external dependencies (Python 3 stdlib only). Matches the aesthetics and
interaction model of `agent_switcher.py`: top colored summary line, subtle
box-drawing section dividers, soft-wrapped ANSI output, vim/arrow/mouse-wheel
scrolling, incremental `/` filtering, live `r` refresh, and a dim bottom
key-hint bar that works cleanly across Solarized light & dark themes.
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
import tty
import unicodedata
from pathlib import Path
from typing import Any

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
BOLD_RED = "\033[1;31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
MAGENTA = "\033[35m"
CYAN = "\033[36m"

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

_JJ_WC_RE = re.compile(r"^Working copy\s+\(@\)\s*:\s*(\S+)\s+(\S+)(?:\s+([^|]+?)\s*\|)?")
_JJ_CHANGE_RE = re.compile(r"^([MADRC])\s+\S")

WHEEL_LINES = 3
CMD_TIMEOUT = 5.0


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
    if max_width <= 3:
        out: list[str] = []
        w = 0
        for ch in text:
            cw = char_width(ch)
            if w + cw > max_width:
                break
            out.append(ch)
            w += cw
        return "".join(out)
    target = max_width - 3
    out = []
    w = 0
    for ch in text:
        cw = char_width(ch)
        if w + cw > target:
            break
        out.append(ch)
        w += cw
    return "".join(out) + "..."


def _sgr_resets(params: str) -> bool:
    """Return True if an SGR parameter string contains a full reset."""
    if not params:
        return True
    return any(part in ("", "0") for part in params.split(";"))


def wrap_ansi_line(line: str, max_width: int) -> list[str]:
    """Soft-wrap a line containing ANSI SGR codes to fit within max_width columns.

    Preserves safe SGR color sequences across wrapped segments, drops non-SGR
    escapes and control characters, expands tabs to 4-column stops, and
    terminates styled segments with RESET.
    """
    if max_width <= 0:
        return [""]
    if not line:
        return [""]

    wrapped: list[str] = []
    cur: list[str] = []
    vis = 0
    saw_sgr_on_line = False
    active_sgr: list[str] = []

    pos = 0
    n = len(line)
    while pos < n:
        if line[pos] == "\x1b":
            m = _ANSI_ESC_RE.match(line, pos)
            if m:
                seq = m.group(0)
                sgr = _SGR_RE.match(seq)
                if sgr:
                    cur.append(seq)
                    saw_sgr_on_line = True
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
            if vis + spaces > max_width and vis > 0:
                if saw_sgr_on_line:
                    cur.append(RESET)
                wrapped.append("".join(cur))
                cur = list(active_sgr)
                saw_sgr_on_line = bool(active_sgr)
                vis = 0
                spaces = min(4, max_width)
            else:
                spaces = min(spaces, max_width - vis)
            cur.append(" " * spaces)
            vis += spaces
            continue

        cw = char_width(ch)
        if cw == 0:
            continue

        if vis + cw > max_width and vis > 0:
            if saw_sgr_on_line:
                cur.append(RESET)
            wrapped.append("".join(cur))
            cur = list(active_sgr)
            saw_sgr_on_line = bool(active_sgr)
            vis = 0

        if cw <= max_width:
            cur.append(ch)
            vis += cw

    if saw_sgr_on_line:
        cur.append(RESET)
    wrapped.append("".join(cur))
    return wrapped


def _run_cmd(
    argv: list[str],
    cwd: str,
    *,
    merge_stderr: bool = False,
    timeout: float = CMD_TIMEOUT,
) -> tuple[int, str]:
    """Run a subprocess safely and return (returncode, output)."""
    try:
        res = subprocess.run(
            argv,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        return res.returncode, res.stdout
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return -1, ""


def _trim_trailing_blank(lines: list[str]) -> list[str]:
    out = list(lines)
    while out and not strip_ansi(out[-1]).strip():
        out.pop()
    return out


def parse_git_porcelain(output: str) -> dict[str, Any]:
    """Parse `git status --porcelain=v2 --branch` into structured summary metadata."""
    meta: dict[str, Any] = {
        "oid": "",
        "branch": "",
        "detached": False,
        "unborn": False,
        "ahead": 0,
        "behind": 0,
        "staged": 0,
        "modified": 0,
        "untracked": 0,
        "conflicted": 0,
        "parsed": False,
    }
    if not output:
        return meta

    meta["parsed"] = True
    for raw in output.splitlines():
        if raw.startswith("# branch.oid "):
            oid = raw[len("# branch.oid ") :].strip()
            meta["oid"] = oid
            if oid == "(initial)":
                meta["unborn"] = True
        elif raw.startswith("# branch.head "):
            head = raw[len("# branch.head ") :].strip()
            if head == "(detached)":
                meta["detached"] = True
            else:
                meta["branch"] = head
        elif raw.startswith("# branch.ab "):
            parts = raw[len("# branch.ab ") :].split()
            if len(parts) >= 2:
                try:
                    meta["ahead"] = abs(int(parts[0]))
                    meta["behind"] = abs(int(parts[1]))
                except ValueError:
                    pass
        elif raw.startswith(("1 ", "2 ")):
            parts = raw.split(" ", 2)
            if len(parts) >= 2 and len(parts[1]) == 2:
                x, y = parts[1][0], parts[1][1]
                if x != ".":
                    meta["staged"] += 1
                if y != ".":
                    meta["modified"] += 1
        elif raw.startswith("u "):
            meta["conflicted"] += 1
        elif raw.startswith("? "):
            meta["untracked"] += 1
    return meta


def parse_jj_status(status_lines: list[str]) -> dict[str, Any]:
    """Parse plain `jj status` lines into structured summary metadata."""
    meta: dict[str, Any] = {
        "change_id": "",
        "bookmarks": "",
        "added": 0,
        "modified": 0,
        "deleted": 0,
        "renamed": 0,
        "copied": 0,
        "conflict": False,
        "clean": False,
    }
    in_changes = False
    code_map = {
        "A": "added",
        "M": "modified",
        "D": "deleted",
        "R": "renamed",
        "C": "copied",
    }
    for raw in status_lines:
        plain = strip_ansi(raw).strip()
        if not plain:
            in_changes = False
            continue
        if plain == "Working copy changes:":
            in_changes = True
            continue
        if plain == "The working copy has no changes.":
            meta["clean"] = True
            in_changes = False
            continue
        if "unresolved conflicts" in plain.lower() or "(conflict)" in plain:
            meta["conflict"] = True

        m_wc = _JJ_WC_RE.match(plain)
        if m_wc:
            in_changes = False
            meta["change_id"] = m_wc.group(1)
            bm = (m_wc.group(3) or "").strip()
            if bm:
                meta["bookmarks"] = bm
            continue

        if in_changes:
            m_chg = _JJ_CHANGE_RE.match(plain)
            if m_chg:
                key = code_map[m_chg.group(1)]
                meta[key] += 1
            else:
                in_changes = False
    return meta


def load_vcs_data(cwd: str | Path | None = None) -> dict[str, Any]:
    """Detect jj (preferred) or git in `cwd` and collect status + recent commits."""
    target = str(cwd) if cwd is not None else os.getcwd()

    if shutil.which("jj"):
        rc_root, _ = _run_cmd(["jj", "root"], target, merge_stderr=False)
        if rc_root == 0:
            _, st_out = _run_cmd(["jj", "--no-pager", "status", "--color", "always"], target, merge_stderr=True)
            _, log_out = _run_cmd(
                ["jj", "--no-pager", "log", "--color", "always", "--limit", "10"],
                target,
                merge_stderr=True,
            )
            status_lines = _trim_trailing_blank(st_out.splitlines())
            log_lines = _trim_trailing_blank(log_out.splitlines())
            meta = parse_jj_status(status_lines)
            return {
                "vcs": "jj",
                "cwd": target,
                "meta": meta,
                "sections": [
                    {"title": "Status", "lines": status_lines},
                    {"title": "Recent Commits", "lines": log_lines},
                ],
            }

    if shutil.which("git"):
        rc_wt, wt_out = _run_cmd(["git", "rev-parse", "--is-inside-work-tree"], target, merge_stderr=False)
        if rc_wt == 0 and wt_out.strip() == "true":
            rc_p, p_out = _run_cmd(["git", "--no-pager", "status", "--porcelain=v2", "--branch"], target)
            meta = parse_git_porcelain(p_out if rc_p == 0 else "")

            _, st_out = _run_cmd(
                ["git", "--no-pager", "-c", "color.status=always", "status"],
                target,
                merge_stderr=True,
            )
            status_lines = _trim_trailing_blank(st_out.splitlines())

            if meta["parsed"]:
                has_head = not meta["unborn"]
            else:
                rc_head, _ = _run_cmd(["git", "rev-parse", "--verify", "HEAD"], target, merge_stderr=False)
                has_head = rc_head == 0

            if has_head:
                _, log_out = _run_cmd(
                    ["git", "--no-pager", "log", "--color=always", "--graph", "--oneline", "--decorate", "-n", "10"],
                    target,
                    merge_stderr=True,
                )
                log_lines = _trim_trailing_blank(log_out.splitlines())
            else:
                log_lines = [f"{DIM}(no commits yet){RESET}"]

            return {
                "vcs": "git",
                "cwd": target,
                "meta": meta,
                "sections": [
                    {"title": "Status", "lines": status_lines},
                    {"title": "Recent Commits", "lines": log_lines},
                ],
            }

    return {
        "vcs": None,
        "cwd": target,
        "meta": {},
        "sections": [],
    }


def format_header(data: dict[str, Any], width: int) -> str:
    """Format the top VCS summary line (popup border carries the directory title)."""
    vcs = data.get("vcs")
    if not vcs:
        return ""
    meta = data.get("meta") or {}

    # Each entry is (plain_text, styled_text) so width checking matches agent_switcher.py.
    items: list[tuple[str, str]] = []

    if vcs == "git":
        items.append(("git", f"{CYAN}git{RESET}"))
        if meta.get("detached"):
            oid = str(meta.get("oid") or "")
            short_oid = oid[:7] if oid and oid != "(initial)" else ""
            ref = f"detached {short_oid}".strip()
            items.append((ref, f"{YELLOW}{ref}{RESET}"))
        elif meta.get("branch"):
            branch = str(meta["branch"])
            items.append((branch, f"{BLUE}{branch}{RESET}"))

        ahead = int(meta.get("ahead") or 0)
        behind = int(meta.get("behind") or 0)
        if ahead or behind:
            ab_plain_parts: list[str] = []
            ab_styled_parts: list[str] = []
            if ahead:
                ab_plain_parts.append(f"↑{ahead}")
                ab_styled_parts.append(f"{CYAN}↑{ahead}{RESET}")
            if behind:
                ab_plain_parts.append(f"↓{behind}")
                ab_styled_parts.append(f"{YELLOW}↓{behind}{RESET}")
            items.append((" ".join(ab_plain_parts), " ".join(ab_styled_parts)))

        if meta.get("unborn"):
            items.append(("unborn", f"{DIM}unborn{RESET}"))

        count_specs = (
            ("conflicted", "conflicted", BOLD_RED),
            ("staged", "staged", GREEN),
            ("modified", "modified", YELLOW),
            ("untracked", "untracked", DIM),
        )
        any_changes = False
        for key, lbl, color in count_specs:
            val = int(meta.get(key) or 0)
            if val > 0:
                any_changes = True
                txt = f"{val} {lbl}"
                items.append((txt, f"{color}{txt}{RESET}"))
        if not any_changes and not meta.get("unborn") and meta.get("parsed"):
            items.append(("clean", f"{GREEN}clean{RESET}"))

    elif vcs == "jj":
        items.append(("jj", f"{CYAN}jj{RESET}"))
        cid = str(meta.get("change_id") or "")
        if cid:
            items.append((cid, f"{BLUE}{cid}{RESET}"))
        bm = str(meta.get("bookmarks") or "")
        if bm:
            items.append((bm, f"{MAGENTA}{bm}{RESET}"))
        if meta.get("conflict"):
            items.append(("conflict", f"{BOLD_RED}conflict{RESET}"))

        count_specs = (
            ("added", "added", GREEN),
            ("modified", "modified", YELLOW),
            ("deleted", "deleted", RED),
            ("renamed", "renamed", CYAN),
            ("copied", "copied", CYAN),
        )
        any_changes = False
        for key, lbl, color in count_specs:
            val = int(meta.get(key) or 0)
            if val > 0:
                any_changes = True
                txt = f"{val} {lbl}"
                items.append((txt, f"{color}{txt}{RESET}"))
        if not any_changes and meta.get("clean"):
            items.append(("clean", f"{GREEN}clean{RESET}"))

    if not items:
        return ""

    plain_summary = " · ".join(p for p, _ in items)
    if display_width(f" {plain_summary}") > width:
        return f" {truncate_plain(plain_summary, max(1, width - 1))}"

    return f" {' · '.join(s for _, s in items)}"


def format_divider(label: str, width: int) -> str:
    """Format a subtle dim box-drawing section divider matching agent_switcher.py."""
    spaced = f" {label} "
    rule_fill = max(0, width - 5 - display_width(spaced))
    divider = f" ───{spaced}{'─' * rule_fill} "
    return f"{DIM}{truncate_plain(divider, width)}{RESET}"


def build_document_lines(
    data: dict[str, Any],
    width: int,
    *,
    filter_query: str = "",
) -> list[str]:
    """Build soft-wrapped, indented visual lines across all VCS sections."""
    terms = [t for t in filter_query.strip().lower().split() if t]
    content_w = max(1, width - 2)
    doc: list[str] = []
    emitted_sections = 0

    for sec in data.get("sections") or []:
        title = str(sec.get("title") or "")
        raw_lines = list(sec.get("lines") or [])
        if terms:
            matched = [ln for ln in raw_lines if all(t in strip_ansi(ln).lower() for t in terms)]
            if not matched:
                continue
            raw_lines = matched

        if emitted_sections > 0:
            doc.append("")
            doc.append("")

        if title:
            doc.append(format_divider(title, width))

        for raw in raw_lines:
            if not strip_ansi(raw).strip():
                doc.append("")
                continue
            for seg in wrap_ansi_line(raw, content_w):
                doc.append(f" {seg}")
        emitted_sections += 1

    return doc


def format_footer(
    width: int,
    *,
    filter_mode: bool,
    filter_query: str,
    scroll_offset: int,
    viewport_rows: int,
    total_lines: int,
    is_repo: bool,
) -> str:
    """Format the bottom key-hint or filter-input bar matching agent_switcher.py."""
    if filter_mode:
        prompt = f" / {filter_query}█"
        hint = "Enter: done · Esc: clear"
        gap = max(2, width - display_width(prompt) - display_width(hint) - 1)
        if display_width(prompt) + gap + display_width(hint) + 1 <= width:
            return f"{CYAN}{BOLD}{prompt}{RESET}{' ' * gap}{DIM}{hint}{RESET} "
        return f"{CYAN}{BOLD}{truncate_plain(prompt, width)}{RESET}"

    if filter_query:
        left = f" filter: {filter_query}  ·  Esc: clear filter · /: edit · q: close"
    elif not is_repo:
        left = " r: refresh · q/Esc: close"
    else:
        left = " j/k: scroll · d/u: page · /: filter · r: refresh · q/Esc: close"

    pos = ""
    if total_lines > viewport_rows > 0:
        first = scroll_offset + 1
        last = min(total_lines, scroll_offset + viewport_rows)
        pos = f"{first}-{last}/{total_lines}"

    if pos:
        pos_w = display_width(pos)
        max_left = width - pos_w - 3  # 2-space gap + 1 trailing space
        if max_left >= 12:
            left_clipped = truncate_plain(left, max_left)
            gap = max(2, width - display_width(left_clipped) - pos_w - 1)
            return f"{DIM}{left_clipped}{' ' * gap}{pos} {RESET}"

    return f"{DIM}{truncate_plain(left, max(1, width - 1))}{RESET}"


def render_frame(
    data: dict[str, Any],
    *,
    width: int,
    height: int,
    scroll_offset: int,
    filter_mode: bool,
    filter_query: str,
) -> tuple[list[str], int, int, int]:
    """Render the full popup screen as exactly `height` terminal lines.

    Returns (lines, clamped_scroll_offset, total_doc_lines, viewport_rows).
    """
    width = max(20, width)
    height = max(5, height)
    header_rows = 2  # summary line + 1 blank line
    footer_rows = 1
    bottom_gap = 1 if height >= 7 else 0
    viewport_rows = max(1, height - header_rows - bottom_gap - footer_rows)

    lines: list[str] = [format_header(data, width), ""]

    is_repo = data.get("vcs") is not None
    clamped_offset = 0
    total_lines = 0

    def _append_centered_message(msg: str) -> None:
        pad_top = max(0, (viewport_rows - 1) // 2)
        for _ in range(pad_top):
            lines.append("")
        clipped = truncate_plain(msg, max(1, width - 2))
        pad_left = max(1, (width - display_width(clipped)) // 2)
        lines.append(f"{' ' * pad_left}{DIM}{clipped}{RESET}")
        while len(lines) < header_rows + viewport_rows:
            lines.append("")

    if not is_repo:
        _append_centered_message(f"Not a jj or git repo: {data.get('cwd', '')}")
    else:
        doc_lines = build_document_lines(data, width, filter_query=filter_query)
        total_lines = len(doc_lines)
        if not doc_lines and filter_query:
            _append_centered_message(f"No lines match '{filter_query}'.")
        else:
            max_off = max(0, total_lines - viewport_rows)
            clamped_offset = max(0, min(scroll_offset, max_off))
            visible = doc_lines[clamped_offset : clamped_offset + viewport_rows]
            lines.extend(visible)
            while len(lines) < header_rows + viewport_rows:
                lines.append("")

    for _ in range(bottom_gap):
        lines.append("")

    lines.append(
        format_footer(
            width,
            filter_mode=filter_mode,
            filter_query=filter_query,
            scroll_offset=clamped_offset,
            viewport_rows=viewport_rows,
            total_lines=total_lines,
            is_repo=is_repo,
        )
    )

    return lines[:height], clamped_offset, total_lines, viewport_rows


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
            if len(buf) >= 3 and buf[1:2] in (b"[", b"O"):
                last = buf[-1]
                if 0x40 <= last <= 0x7E:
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


def format_non_tty_output(data: dict[str, Any], width: int = 80) -> str:
    """Render formatted VCS output for non-interactive stdout fallback."""
    if data.get("vcs") is None:
        return f"Not a jj or git repo: {data.get('cwd', '')}\n"
    out: list[str] = []
    hdr = format_header(data, width)
    if hdr:
        out.append(hdr)
        out.append("")
    out.extend(build_document_lines(data, width))
    return "\n".join(out) + "\n"


def run_tui(cwd: str | Path | None = None) -> int:
    """Run the interactive VCS popup event loop (or plain output if non-TTY)."""
    data = load_vcs_data(cwd)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        cols, _ = shutil.get_terminal_size((80, 24))
        sys.stdout.write(format_non_tty_output(data, width=max(40, cols)))
        sys.stdout.flush()
        return 0

    fd = sys.stdin.fileno()
    old_tty = termios.tcgetattr(fd)
    scroll_offset = 0
    filter_mode = False
    filter_query = ""

    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)

    def _on_winch(_signum: int, _frame: Any) -> None:
        try:
            os.write(wake_w, b"1")
        except (BlockingIOError, OSError):
            pass

    prev_winch = signal.signal(signal.SIGWINCH, _on_winch)

    try:
        tty.setraw(fd)
        # Enter alternate screen, hide cursor, enable SGR mouse tracking.
        sys.stdout.write("\033[?1049h\033[?25l\033[?1000h\033[?1006h")
        sys.stdout.flush()

        while True:
            cols, rows = shutil.get_terminal_size((80, 24))
            frame, scroll_offset, total_lines, viewport_rows = render_frame(
                data,
                width=cols,
                height=rows,
                scroll_offset=scroll_offset,
                filter_mode=filter_mode,
                filter_query=filter_query,
            )
            buf = ["\033[H"]
            for i, line in enumerate(frame):
                buf.append(line)
                buf.append("\033[K")
                if i < len(frame) - 1:
                    buf.append("\r\n")
            sys.stdout.write("".join(buf))
            sys.stdout.flush()

            try:
                rlist, _, _ = select.select([fd, wake_r], [], [], None)
            except InterruptedError:
                continue

            if wake_r in rlist:
                try:
                    while os.read(wake_r, 4096):
                        pass
                except (BlockingIOError, OSError):
                    pass
            if fd not in rlist:
                continue

            key = read_key(fd, 0.0)
            if key is None:
                continue

            if key == "\x03":  # Ctrl-C
                break

            # SGR mouse wheel scrolling
            m_mouse = _SGR_MOUSE_RE.match(key)
            if m_mouse:
                btn, kind = int(m_mouse.group(1)), m_mouse.group(4)
                if kind == "M":
                    if btn == 64:  # scroll up
                        scroll_offset = max(0, scroll_offset - WHEEL_LINES)
                    elif btn == 65:  # scroll down
                        scroll_offset += WHEEL_LINES
                continue

            if filter_mode:
                if key == "\x1b":  # Esc clears filter and exits filter mode
                    filter_mode = False
                    filter_query = ""
                    scroll_offset = 0
                elif key in ("\r", "\n"):
                    filter_mode = False
                elif key in ("\x7f", "\b"):
                    filter_query = filter_query[:-1]
                    scroll_offset = 0
                elif key == "\x15":  # Ctrl-U clears query
                    filter_query = ""
                    scroll_offset = 0
                elif key in ("\x1b[B", "\x1bOB", "\x0e"):
                    scroll_offset += 1
                elif key in ("\x1b[A", "\x1bOA", "\x10"):
                    scroll_offset = max(0, scroll_offset - 1)
                elif len(key) == 1 and key.isprintable():
                    filter_query += key
                    scroll_offset = 0
                continue

            # Normal mode
            if key == "q":
                break
            elif key == "\x1b":
                if filter_query:
                    filter_query = ""
                    scroll_offset = 0
                else:
                    break
            elif key in ("j", "\x1b[B", "\x1bOB", "\x0e"):
                scroll_offset += 1
            elif key in ("k", "\x1b[A", "\x1bOA", "\x10"):
                scroll_offset = max(0, scroll_offset - 1)
            elif key in ("d", "\x04"):
                scroll_offset += max(1, viewport_rows // 2)
            elif key in ("u", "\x15"):
                scroll_offset = max(0, scroll_offset - max(1, viewport_rows // 2))
            elif key in (" ", "\x1b[6~", "\x06"):
                scroll_offset += max(1, viewport_rows - 1)
            elif key in ("b", "\x1b[5~", "\x02"):
                scroll_offset = max(0, scroll_offset - max(1, viewport_rows - 1))
            elif key in ("g", "\x1b[H", "\x1bOH"):
                scroll_offset = 0
            elif key in ("G", "\x1b[F", "\x1bOF"):
                scroll_offset = max(0, total_lines - viewport_rows)
            elif key == "/":
                filter_mode = True
            elif key == "r":
                data = load_vcs_data(cwd)
    finally:
        signal.signal(signal.SIGWINCH, prev_winch)
        for pfd in (wake_r, wake_w):
            try:
                os.close(pfd)
            except OSError:
                pass
        sys.stdout.write("\033[?1006l\033[?1000l\033[?25h\033[?1049l")
        sys.stdout.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, old_tty)

    return 0


if __name__ == "__main__":
    sys.exit(run_tui())
