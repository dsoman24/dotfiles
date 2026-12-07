#!/usr/bin/env python3
"""Lightweight interactive tmux agent status switcher popup (C-a a).

Zero external dependencies (Python 3 stdlib only). Inspired by tmux's `C-a w`:
lists every live agent across all sessions, windows, and panes ordered by
priority (needs_attention -> waiting -> working -> idle, most recent first),
with single-key jump (1-9), vim/arrow navigation, incremental `/` filtering,
live auto-refresh, mouse support, and an optional compact ANSI pane preview.
"""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
import time
import tty
import unicodedata
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
STATUS_SCRIPT = SCRIPT_DIR / "agent_status.sh"

STATUS_ORDER = ("needs_attention", "waiting", "working", "idle")
STATUS_BADGES: dict[str, tuple[str, str]] = {
    "needs_attention": ("● NEEDS ATTENTION", "\033[1;31m"),
    "waiting": ("◉ WAITING", "\033[33m"),
    "working": ("◐ WORKING", "\033[36m"),
    "idle": ("○ IDLE", "\033[2m"),
}
STATUS_COUNT_LABELS: tuple[tuple[str, str, str], ...] = (
    ("needs_attention", "needs attention", "\033[1;31m"),
    ("waiting", "waiting", "\033[33m"),
    ("working", "working", "\033[36m"),
    ("idle", "idle", "\033[2m"),
)

RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[2m"
REVERSE = "\033[7m"
RED = "\033[31m"
YELLOW = "\033[33m"
BLUE = "\033[34m"
CYAN = "\033[36m"

_ANSI_ESC_RE = re.compile(
    r"\x1b(?:"
    r"\[[0-9;?]*[ -/]*[@-~]"  # CSI (SGR, cursor, etc.)
    r"|\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC (hyperlinks, titles)
    r"|[PX^_][^\x1b]*\x1b\\"  # DCS/SOS/PM/APC
    r"|[@-Z\\-_]"  # 2-byte escape
    r")"
)
_SGR_RE = re.compile(r"^\x1b\[[0-9;]*m$")
_SGR_MOUSE_RE = re.compile(r"^\x1b\[<(\d+);(\d+);(\d+)([Mm])$")

REFRESH_INTERVAL = 1.0
PREVIEW_REFRESH_INTERVAL = 0.2
DOUBLE_CLICK_WINDOW = 0.4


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


def clip_ansi_line(line: str, max_width: int) -> str:
    """Clip a line containing ANSI escapes to max_width visible columns.

    Preserves safe SGR color sequences, drops non-SGR escapes and control
    chars, and terminates with RESET when any escape sequence was emitted.
    """
    if max_width <= 0:
        return ""
    out: list[str] = []
    vis = 0
    saw_sgr = False
    pos = 0
    n = len(line)
    while pos < n and vis < max_width:
        if line[pos] == "\x1b":
            m = _ANSI_ESC_RE.match(line, pos)
            if m:
                seq = m.group(0)
                if _SGR_RE.match(seq):
                    out.append(seq)
                    saw_sgr = True
                pos = m.end()
                continue
            pos += 1
            continue
        ch = line[pos]
        pos += 1
        if ch == "\t":
            spaces = min(4 - (vis % 4), max_width - vis)
            out.append(" " * spaces)
            vis += spaces
            continue
        cw = char_width(ch)
        if cw == 0:
            continue
        if vis + cw > max_width:
            break
        out.append(ch)
        vis += cw
    if saw_sgr:
        out.append(RESET)
    return "".join(out)


def filter_agents(agents: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Case-insensitive multi-term filter across title, dir, tag, status, location."""
    terms = [t for t in query.strip().lower().split() if t]
    if not terms:
        return list(agents)
    matched: list[dict[str, Any]] = []
    for a in agents:
        badge_text = STATUS_BADGES.get(a.get("state", "idle"), ("", ""))[0]
        haystack = " ".join(
            str(x)
            for x in (
                a.get("title", ""),
                a.get("dir_name", ""),
                a.get("tag", ""),
                a.get("agent", ""),
                a.get("model", ""),
                a.get("state", ""),
                badge_text,
                a.get("location", ""),
                a.get("session_name", ""),
            )
        ).lower()
        if all(term in haystack for term in terms):
            matched.append(a)
    return matched


def compute_layout(height: int, show_preview: bool) -> dict[str, int]:
    """Compute vertical line allocations for header, list, spacing, preview, footer.

    Always leaves at least 2 blank breathing-room lines above the preview divider
    and allocates ~65% of remaining height to the preview (capped at 24 lines)
    while keeping enough rows for the agent list.
    """
    height = max(5, height)
    header_rows = 2  # title/counts line + 1 blank line
    footer_rows = 1  # key hint / filter bar
    body = max(1, height - header_rows - footer_rows)

    if show_preview and height >= 12:
        spacer_rows = 2  # generous spacing above preview divider
        preview_header = 1
        preview_bottom_gap = 1
        overhead = spacer_rows + preview_header + preview_bottom_gap
        avail = body - overhead
        min_list = 4 if avail >= 12 else 2
        preview_content = min(24, max(4, (avail * 65) // 100), max(2, avail - min_list))
        preview_total = overhead + preview_content
        list_rows = max(1, body - preview_total)
        return {
            "header_rows": header_rows,
            "list_rows": list_rows,
            "spacer_rows": spacer_rows,
            "preview_rows": preview_content,
            "preview_bottom_gap": preview_bottom_gap,
            "footer_rows": footer_rows,
        }

    return {
        "header_rows": header_rows,
        "list_rows": body,
        "spacer_rows": 0,
        "preview_rows": 0,
        "preview_bottom_gap": 0,
        "footer_rows": footer_rows,
    }


def format_header(agents: list[dict[str, Any]], width: int) -> str:
    """Format the top status-count summary line (popup border carries the title)."""
    counts = {st: 0 for st in STATUS_ORDER}
    for a in agents:
        st = a.get("state", "idle")
        if st in counts:
            counts[st] += 1

    plain_parts = [f"{counts[st]} {lbl}" for st, lbl, _ in STATUS_COUNT_LABELS if counts[st] > 0]
    if not plain_parts:
        return ""

    plain_summary = " · ".join(plain_parts)
    if display_width(f" {plain_summary}") > width:
        return f" {truncate_plain(plain_summary, max(1, width - 1))}"

    styled_parts = [
        f"{color}{counts[st]} {lbl}{RESET}"
        for st, lbl, color in STATUS_COUNT_LABELS
        if counts[st] > 0
    ]
    return f" {' · '.join(styled_parts)}"


def format_ctx_pct(raw_val: Any) -> tuple[str, str]:
    """Format optional context-window usage (0..100) as (text, ansi_color)."""
    if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
        return "", ""
    pct = max(0.0, min(100.0, float(raw_val)))
    text = f"{round(pct)}%"
    if pct >= 85.0:
        color = RED
    elif pct >= 65.0:
        color = YELLOW
    else:
        color = DIM
    return text, color


def format_row(
    idx: int,
    agent: dict[str, Any],
    width: int,
    *,
    selected: bool,
    dir_width: int,
    tag_width: int,
    model_width: int = 0,
    ctx_width: int = 0,
) -> str:
    """Render one agent list row with columns:

    [cursor] [1-9][*]  [badge]  [dir]  [title]  [model]  [ctx%]  [tag]
    """
    shortcut = str(idx + 1) if idx < 9 else " "
    is_current = bool(agent.get("is_current"))
    cur_mark = "*" if is_current else " "
    badge_text, badge_color = STATUS_BADGES.get(agent.get("state", "idle"), STATUS_BADGES["idle"])
    badge_width = max(display_width(text) for text, _ in STATUS_BADGES.values())
    badge_padded = badge_text + (" " * max(0, badge_width - display_width(badge_text)))

    title_raw = str(agent.get("title") or "")
    dir_raw = str(agent.get("dir_name") or "")
    model_raw = str(agent.get("model") or "").strip()
    ctx_text, ctx_color = format_ctx_pct(agent.get("ctx_pct"))
    tag_raw = str(agent.get("tag") or "").upper()

    show_dir = dir_width > 0 and width >= 48
    show_tag = tag_width > 0 and width >= 40
    if show_dir:
        dir_text = truncate_plain(dir_raw, dir_width)
        dir_col = dir_text + (" " * max(0, dir_width - display_width(dir_text)))
    else:
        dir_col = ""
    if show_tag:
        tag_text = truncate_plain(tag_raw, tag_width)
        tag_col = (" " * max(0, tag_width - display_width(tag_text))) + tag_text
    else:
        tag_col = ""

    # Fixed prefix: " ▸ 1*  ● NEEDS ATTENTION  [dir  ]"
    cursor = "▸" if selected else " "
    left_plain_w = 1 + 1 + 1 + 1 + 1 + 2 + badge_width + 2
    if show_dir:
        left_plain_w += dir_width + 2
    right_plain_w = 1  # trailing space
    if show_tag:
        right_plain_w += 2 + tag_width

    show_ctx = ctx_width > 0 and (width - left_plain_w - right_plain_w - (2 + ctx_width)) >= 14
    if show_ctx:
        right_plain_w += 2 + ctx_width
        ctx_col = (" " * max(0, ctx_width - display_width(ctx_text))) + ctx_text
    else:
        ctx_col = ""

    eff_model_w = 0
    if model_width > 0:
        avail_for_model = width - left_plain_w - right_plain_w - 16 - 2
        if avail_for_model >= min(model_width, 8):
            eff_model_w = min(model_width, avail_for_model)
            right_plain_w += 2 + eff_model_w
    if eff_model_w > 0:
        model_text = truncate_plain(model_raw, eff_model_w)
        model_col = (" " * max(0, eff_model_w - display_width(model_text))) + model_text
    else:
        model_col = ""

    title_budget = max(4, width - left_plain_w - right_plain_w)
    title_text = truncate_plain(title_raw, title_budget)
    title_pad = max(0, title_budget - display_width(title_text))

    if selected:
        # Reverse-video full-width bar works cleanly across Solarized light & dark.
        line = f"{REVERSE} {cursor} {shortcut}{cur_mark}  {badge_padded}  "
        if show_dir:
            line += f"{dir_col}  "
        line += f"{title_text}{' ' * title_pad}"
        if eff_model_w > 0:
            line += f"  {model_col}"
        if show_ctx:
            line += f"  {ctx_col}"
        if show_tag:
            line += f"  {tag_col}"
        line += f" {RESET}"
        return line

    line = f" {cursor} {DIM}{shortcut}{cur_mark}{RESET}  {badge_color}{badge_padded}{RESET}  "
    if show_dir:
        line += f"{BLUE}{dir_col}{RESET}  "
    line += f"{title_text}{' ' * title_pad}"
    if eff_model_w > 0:
        line += f"  {DIM}{model_col}{RESET}" if model_raw else f"  {model_col}"
    if show_ctx:
        line += f"  {ctx_color}{ctx_col}{RESET}" if ctx_text else f"  {ctx_col}"
    if show_tag:
        line += f"  {DIM}{tag_col}{RESET}"
    line += " "
    return line


def format_footer(width: int, *, filter_mode: bool, filter_query: str, show_preview: bool) -> str:
    """Format the bottom key-hint or filter-input bar."""
    if filter_mode:
        prompt = f" / {filter_query}█"
        hint = "Enter: jump · Esc: clear"
        gap = max(2, width - display_width(prompt) - display_width(hint) - 1)
        if display_width(prompt) + gap + display_width(hint) + 1 <= width:
            return f"{CYAN}{BOLD}{prompt}{RESET}{' ' * gap}{DIM}{hint}{RESET} "
        return f"{CYAN}{BOLD}{truncate_plain(prompt, width)}{RESET}"

    if filter_query:
        prefix = f" filter: {filter_query}  ·  "
        rest = "Enter: jump · Esc: clear filter · /: edit · q: close"
        text = truncate_plain(prefix + rest, max(1, width - 1))
        return f"{DIM}{text}{RESET}"

    prev_hint = "p: hide preview" if show_preview else "p: preview"
    full = f" 1-9/Enter: jump · j/k: move · /: filter · {prev_hint} · q/Esc: close"
    return f"{DIM}{truncate_plain(full, max(1, width - 1))}{RESET}"


def render_frame(
    agents: list[dict[str, Any]],
    *,
    width: int,
    height: int,
    selected_idx: int,
    scroll_offset: int,
    show_preview: bool,
    preview_lines: list[str],
    filter_mode: bool,
    filter_query: str,
    adapters_configured: bool = True,
) -> list[str]:
    """Render the full popup screen as exactly `height` terminal lines."""
    width = max(20, width)
    height = max(5, height)
    layout = compute_layout(height, show_preview)
    lines: list[str] = []

    # 1. Header + blank line
    lines.append(format_header(agents, width))
    lines.append("")

    # 2. Agent list viewport
    list_rows = layout["list_rows"]
    if not agents:
        if filter_query:
            msg = f"No agents match '{filter_query}'."
        elif not adapters_configured:
            msg = "No agent adapters configured in @agent_adapters."
        else:
            msg = "No agents running in tmux."
        pad_top = max(0, (list_rows - 1) // 2)
        for _ in range(pad_top):
            lines.append("")
        msg_clipped = truncate_plain(msg, max(1, width - 2))
        pad_left = max(1, (width - display_width(msg_clipped)) // 2)
        lines.append(f"{' ' * pad_left}{DIM}{msg_clipped}{RESET}")
        while len(lines) < layout["header_rows"] + list_rows:
            lines.append("")
    else:
        dir_width = min(22, max((display_width(str(a.get("dir_name") or "")) for a in agents), default=0))
        tag_width = min(8, max((display_width(str(a.get("tag") or "")) for a in agents), default=0))
        ctx_width = max((display_width(format_ctx_pct(a.get("ctx_pct"))[0]) for a in agents), default=0)
        model_width = min(24, max((display_width(str(a.get("model") or "").strip()) for a in agents), default=0))

        visible_slice = agents[scroll_offset : scroll_offset + list_rows]
        for offset, agent in enumerate(visible_slice):
            abs_idx = scroll_offset + offset
            lines.append(
                format_row(
                    abs_idx,
                    agent,
                    width,
                    selected=(abs_idx == selected_idx),
                    dir_width=dir_width,
                    tag_width=tag_width,
                    model_width=model_width,
                    ctx_width=ctx_width,
                )
            )
        while len(lines) < layout["header_rows"] + list_rows:
            lines.append("")

    # 3. Optional preview with generous spacing above
    if layout["preview_rows"] > 0:
        for _ in range(layout["spacer_rows"]):
            lines.append("")
        sel_agent = agents[selected_idx] if 0 <= selected_idx < len(agents) else None
        if sel_agent:
            dname = sel_agent.get("dir_name") or ""
            aname = sel_agent.get("agent") or ""
            meta = " · ".join(p for p in (dname, aname) if p)
            label = f" Preview: {meta} " if meta else " Preview "
        else:
            label = " Preview "
        rule_fill = max(0, width - 5 - display_width(label))
        divider = f" ───{label}{'─' * rule_fill} "
        lines.append(f"{DIM}{truncate_plain(divider, width)}{RESET}")

        p_rows = layout["preview_rows"]
        clipped_preview = [clip_ansi_line(ln, max(1, width - 2)) for ln in preview_lines[-p_rows:]]
        for pl in clipped_preview:
            lines.append(f" {pl}")
        for _ in range(p_rows - len(clipped_preview)):
            lines.append("")
        for _ in range(layout["preview_bottom_gap"]):
            lines.append("")

    # 4. Footer
    lines.append(
        format_footer(
            width,
            filter_mode=filter_mode,
            filter_query=filter_query,
            show_preview=(layout["preview_rows"] > 0),
        )
    )

    return lines[:height]


def build_jump_commands(
    agent: dict[str, Any],
    *,
    client_name: str,
    current_session: str,
) -> list[str]:
    """Build chained tmux argv to jump directly to the target agent pane."""
    pane_id = str(agent["pane_id"])
    target_session = str(agent.get("session_name") or "")
    argv: list[str] = ["tmux"]
    if target_session and current_session and target_session != current_session:
        argv.append("switch-client")
        if client_name:
            argv += ["-c", client_name]
        argv += ["-t", pane_id, ";"]
    argv += ["select-window", "-t", pane_id, ";", "select-pane", "-t", pane_id]
    return argv


def load_status_data() -> dict[str, Any]:
    """Invoke agent_status.sh --list and return parsed JSON."""
    try:
        res = subprocess.run(
            ["bash", str(STATUS_SCRIPT), "--list"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if res.returncode == 0 and res.stdout.strip():
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                return parsed
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    env_pane = os.environ.get("SWITCHER_PANE", "")
    return {
        "current_session": "",
        "current_pane": env_pane if env_pane.startswith("%") else "",
        "current_client": "",
        "multi_session": False,
        "adapters_configured": True,
        "agents": [],
    }


def read_preview_default() -> bool:
    """Read @agent_switcher_preview tmux option (defaults to False / off)."""
    try:
        res = subprocess.run(
            ["tmux", "show", "-gv", "@agent_switcher_preview"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if res.returncode == 0:
            return res.stdout.strip() == "1"
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def capture_preview(pane_id: str, max_lines: int) -> list[str]:
    """Capture the bottom non-empty ANSI-styled lines of target tmux pane."""
    if not pane_id or max_lines <= 0:
        return []
    try:
        res = subprocess.run(
            ["tmux", "capture-pane", "-ep", "-S", "-80", "-t", pane_id],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if res.returncode != 0:
            return []
        raw_lines = res.stdout.splitlines()
        while raw_lines and not _ANSI_ESC_RE.sub("", raw_lines[-1]).strip():
            raw_lines.pop()
        return raw_lines[-max_lines:]
    except (OSError, subprocess.SubprocessError):
        return []


def jump_to_agent(agent: dict[str, Any], *, client_name: str, current_session: str) -> None:
    """Mark waiting pane seen and switch tmux focus to the selected pane."""
    pane_id = str(agent.get("pane_id") or "")
    if not pane_id:
        return
    if agent.get("state") == "waiting":
        try:
            subprocess.run(
                ["bash", str(STATUS_SCRIPT), "--mark-seen", pane_id],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    cmd = build_jump_commands(agent, client_name=client_name, current_session=current_session)
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0)
    except (OSError, subprocess.SubprocessError):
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
        # Peek briefly for escape sequence bytes (arrows, Home/End, SGR mouse).
        while select.select([fd], [], [], 0.025)[0]:
            nxt = os.read(fd, 1)
            if not nxt:
                break
            buf.extend(nxt)
            if len(buf) >= 32:
                break
            if len(buf) >= 3 and buf[1:2] in (b"[", b"O"):
                last = buf[-1]
                # Final byte of CSI or SS3 sequence.
                if 0x40 <= last <= 0x7E:
                    break
        return buf.decode("utf-8", errors="ignore")
    # Handle multi-byte UTF-8 input cleanly (e.g., typing into filter).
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


def adjust_scroll(selected_idx: int, scroll_offset: int, list_rows: int, total: int) -> int:
    """Keep selected_idx within [scroll_offset, scroll_offset + list_rows)."""
    if total <= 0 or list_rows <= 0:
        return 0
    selected_idx = max(0, min(selected_idx, total - 1))
    if selected_idx < scroll_offset:
        scroll_offset = selected_idx
    elif selected_idx >= scroll_offset + list_rows:
        scroll_offset = selected_idx - list_rows + 1
    max_off = max(0, total - list_rows)
    return max(0, min(scroll_offset, max_off))


class AsyncRefresher:
    """Background workers refreshing agent status and pane previews off the input thread.

    Uses separate status and preview threads so fast pane captures (~0.2s) stay
    smooth and responsive even while a slower agent_status.sh reload runs, and
    only wakes the TUI select() loop when preview lines actually change.
    """

    def __init__(
        self,
        initial_data: dict[str, Any],
        *,
        loader: Callable[[], dict[str, Any]] = load_status_data,
        previewer: Callable[[str, int], list[str]] = capture_preview,
        refresh_interval: float = REFRESH_INTERVAL,
        preview_interval: float = PREVIEW_REFRESH_INTERVAL,
    ) -> None:
        self._loader = loader
        self._previewer = previewer
        self._refresh_interval = max(0.05, float(refresh_interval))
        self._preview_interval = max(0.05, float(preview_interval))
        self._lock = threading.Lock()
        self._work_event = threading.Event()
        self._preview_event = threading.Event()
        self._stop_event = threading.Event()

        self._data: dict[str, Any] = initial_data
        self._data_version = 0
        self._last_refresh_done = time.monotonic()
        self._status_requested = False

        self._preview_pane = ""
        self._preview_max_lines = 0
        self._preview_requested = False
        self._preview_result_pane = ""
        self._preview_lines: list[str] = []
        self._last_preview_done = 0.0

        self._wake_lock = threading.Lock()
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)
        self._closed = False

        self._thread = threading.Thread(target=self._run_status, name="agent-switcher-status", daemon=True)
        self._preview_thread = threading.Thread(target=self._run_preview, name="agent-switcher-preview", daemon=True)
        self._thread.start()
        self._preview_thread.start()

    @property
    def wake_fd(self) -> int:
        return self._wake_r

    @property
    def last_refresh_done(self) -> float:
        with self._lock:
            return self._last_refresh_done

    def wake(self) -> None:
        with self._wake_lock:
            if self._closed:
                return
            try:
                os.write(self._wake_w, b"1")
            except (BlockingIOError, OSError):
                pass

    def drain_wake(self) -> None:
        with self._wake_lock:
            if self._closed:
                return
            try:
                while os.read(self._wake_r, 4096):
                    pass
            except (BlockingIOError, OSError):
                pass

    def request_refresh(self) -> None:
        with self._lock:
            self._status_requested = True
            if self._preview_pane and self._preview_max_lines > 0:
                self._preview_requested = True
        self._work_event.set()
        self._preview_event.set()

    def request_preview(self, pane_id: str, max_lines: int) -> None:
        with self._lock:
            if not pane_id or max_lines <= 0:
                self._preview_pane = ""
                self._preview_max_lines = 0
                self._preview_requested = False
                self._preview_result_pane = ""
                self._preview_lines = []
                self._last_preview_done = 0.0
                return
            if (
                pane_id == self._preview_pane
                and max_lines == self._preview_max_lines
                and (self._preview_result_pane == pane_id or self._preview_requested)
            ):
                return
            changed_pane = pane_id != self._preview_pane
            self._preview_pane = pane_id
            self._preview_max_lines = max_lines
            self._preview_requested = True
            if changed_pane:
                self._preview_result_pane = ""
                self._preview_lines = []
                self._last_preview_done = 0.0
        self._preview_event.set()

    def snapshot(self) -> tuple[dict[str, Any], str, list[str]]:
        with self._lock:
            return self._data, self._preview_result_pane, list(self._preview_lines)

    def _run_status(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                elapsed = time.monotonic() - self._last_refresh_done
                want_status = self._status_requested or elapsed >= self._refresh_interval
                wait_s = 0.0 if want_status else max(0.01, self._refresh_interval - elapsed)

            if wait_s > 0.0:
                self._work_event.wait(timeout=wait_s)
            self._work_event.clear()
            if self._stop_event.is_set():
                break

            do_status = False
            with self._lock:
                if self._status_requested or (time.monotonic() - self._last_refresh_done) >= self._refresh_interval:
                    do_status = True
                    self._status_requested = False

            if do_status:
                fresh = self._loader()
                done_at = time.monotonic()
                if self._stop_event.is_set():
                    break
                with self._lock:
                    self._data = fresh
                    self._data_version += 1
                    self._last_refresh_done = done_at
                self.wake()

    def _run_preview(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                active = bool(self._preview_pane) and self._preview_max_lines > 0
                if not active:
                    wait_s: float | None = None
                elif self._preview_requested or self._last_preview_done == 0.0:
                    wait_s = 0.0
                else:
                    elapsed = time.monotonic() - self._last_preview_done
                    wait_s = 0.0 if elapsed >= self._preview_interval else max(0.01, self._preview_interval - elapsed)

            if wait_s is None:
                self._preview_event.wait()
            elif wait_s > 0.0:
                self._preview_event.wait(timeout=wait_s)
            self._preview_event.clear()
            if self._stop_event.is_set():
                break

            p_pane = ""
            p_lines_max = 0
            with self._lock:
                if self._preview_pane and self._preview_max_lines > 0:
                    due = (
                        self._preview_requested
                        or self._last_preview_done == 0.0
                        or (time.monotonic() - self._last_preview_done) >= self._preview_interval
                    )
                    if due:
                        p_pane = self._preview_pane
                        p_lines_max = self._preview_max_lines
                        self._preview_requested = False

            if not p_pane:
                continue

            captured = self._previewer(p_pane, p_lines_max)
            done_at = time.monotonic()
            if self._stop_event.is_set():
                break

            changed = False
            with self._lock:
                if self._preview_pane == p_pane:
                    self._last_preview_done = done_at
                    if self._preview_result_pane != p_pane or self._preview_lines != captured:
                        self._preview_result_pane = p_pane
                        self._preview_lines = captured
                        changed = True
            if changed:
                self.wake()

    def close(self) -> None:
        self._stop_event.set()
        self._work_event.set()
        self._preview_event.set()
        self._thread.join(timeout=0.3)
        self._preview_thread.join(timeout=0.3)
        with self._wake_lock:
            if self._closed:
                return
            self._closed = True
            for fd in (self._wake_r, self._wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass


def run_tui() -> int:
    """Run the interactive popup event loop."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        data = load_status_data()
        for idx, a in enumerate(data.get("agents", [])):
            mark = "*" if a.get("is_current") else " "
            meta_rhs = "  ".join(
                p for p in (str(a.get("model") or "").strip(), format_ctx_pct(a.get("ctx_pct"))[0], str(a.get("tag") or "")) if p
            )
            print(f"{idx + 1}{mark} {a.get('state', 'idle'):15s}  {a.get('dir_name', '')}  {a.get('title', '')}  {meta_rhs}")
        return 0

    fd = sys.stdin.fileno()
    old_tty = termios.tcgetattr(fd)
    raw_env_client = os.environ.get("SWITCHER_CLIENT", "")
    env_client = "" if "#{" in raw_env_client else raw_env_client
    show_preview = read_preview_default()
    filter_mode = False
    filter_query = ""
    selected_pane_id = ""
    selected_idx = 0
    scroll_offset = 0
    last_click_row = -1
    last_click_time = 0.0

    data = load_status_data()
    refresher = AsyncRefresher(data)
    chosen_agent: dict[str, Any] | None = None

    def _on_winch(_signum: int, _frame: Any) -> None:
        refresher.wake()

    prev_winch = signal.signal(signal.SIGWINCH, _on_winch)

    try:
        tty.setraw(fd)
        # Enter alternate screen, hide cursor, enable SGR mouse tracking.
        sys.stdout.write("\033[?1049h\033[?25l\033[?1000h\033[?1006h")
        sys.stdout.flush()

        while True:
            data, preview_pane, preview_lines = refresher.snapshot()

            all_agents = data.get("agents", [])
            visible = filter_agents(all_agents, filter_query)
            if visible:
                if selected_pane_id:
                    found = next((i for i, a in enumerate(visible) if a.get("pane_id") == selected_pane_id), None)
                    if found is not None:
                        selected_idx = found
                    else:
                        selected_idx = max(0, min(selected_idx, len(visible) - 1))
                else:
                    selected_idx = max(0, min(selected_idx, len(visible) - 1))
                selected_pane_id = str(visible[selected_idx].get("pane_id") or "")
            else:
                selected_idx = 0
                selected_pane_id = ""

            cols, rows = shutil.get_terminal_size((80, 24))
            layout = compute_layout(rows, show_preview)
            scroll_offset = adjust_scroll(selected_idx, scroll_offset, layout["list_rows"], len(visible))

            if layout["preview_rows"] > 0 and selected_pane_id:
                refresher.request_preview(selected_pane_id, layout["preview_rows"])
                shown_preview = preview_lines if preview_pane == selected_pane_id else []
            else:
                refresher.request_preview("", 0)
                shown_preview = []

            frame = render_frame(
                visible,
                width=cols,
                height=rows,
                selected_idx=selected_idx,
                scroll_offset=scroll_offset,
                show_preview=show_preview,
                preview_lines=shown_preview,
                filter_mode=filter_mode,
                filter_query=filter_query,
                adapters_configured=bool(data.get("adapters_configured", True)),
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
                rlist, _, _ = select.select([fd, refresher.wake_fd], [], [], None)
            except InterruptedError:
                continue

            if refresher.wake_fd in rlist:
                refresher.drain_wake()
            if fd not in rlist:
                continue

            key = read_key(fd, 0.0)
            if key is None:
                continue

            if key == "\x03":  # Ctrl-C
                break

            # SGR mouse events: \033[<button;col;rowM / m
            m_mouse = _SGR_MOUSE_RE.match(key)
            if m_mouse:
                btn, _col, row_s, kind = int(m_mouse.group(1)), int(m_mouse.group(2)), int(m_mouse.group(3)), m_mouse.group(4)
                if kind == "M":
                    if btn == 64 and visible:  # scroll up
                        selected_idx = max(0, selected_idx - 1)
                        selected_pane_id = str(visible[selected_idx].get("pane_id") or "")
                    elif btn == 65 and visible:  # scroll down
                        selected_idx = min(len(visible) - 1, selected_idx + 1)
                        selected_pane_id = str(visible[selected_idx].get("pane_id") or "")
                    elif btn == 0 and visible:  # left click
                        list_start = layout["header_rows"] + 1  # 1-based terminal row
                        clicked_offset = row_s - list_start
                        if 0 <= clicked_offset < layout["list_rows"]:
                            idx = scroll_offset + clicked_offset
                            if 0 <= idx < len(visible):
                                now_click = time.monotonic()
                                if idx == last_click_row and (now_click - last_click_time) <= DOUBLE_CLICK_WINDOW:
                                    chosen_agent = visible[idx]
                                    break
                                selected_idx = idx
                                selected_pane_id = str(visible[idx].get("pane_id") or "")
                                last_click_row = idx
                                last_click_time = now_click
                continue

            if filter_mode:
                if key == "\x1b":  # Esc clears filter and exits filter mode
                    filter_mode = False
                    filter_query = ""
                elif key in ("\r", "\n"):
                    if visible:
                        chosen_agent = visible[selected_idx]
                        break
                    filter_mode = False
                elif key in ("\x7f", "\b"):
                    filter_query = filter_query[:-1]
                elif key == "\x15":  # Ctrl-U clears query
                    filter_query = ""
                elif key in ("\x1b[B", "\x1bOB", "\x0e") and visible:
                    selected_idx = (selected_idx + 1) % len(visible)
                    selected_pane_id = str(visible[selected_idx].get("pane_id") or "")
                elif key in ("\x1b[A", "\x1bOA", "\x10") and visible:
                    selected_idx = (selected_idx - 1) % len(visible)
                    selected_pane_id = str(visible[selected_idx].get("pane_id") or "")
                elif len(key) == 1 and key.isprintable():
                    filter_query += key
                continue

            # Normal mode
            if key == "q":
                break
            elif key == "\x1b":
                if filter_query:
                    filter_query = ""
                else:
                    break
            elif key in ("\r", "\n"):
                if visible:
                    chosen_agent = visible[selected_idx]
                break
            elif key in ("j", "\x1b[B", "\x1bOB", "\x0e", "\t"):
                if visible:
                    selected_idx = (selected_idx + 1) % len(visible)
                    selected_pane_id = str(visible[selected_idx].get("pane_id") or "")
            elif key in ("k", "\x1b[A", "\x1bOA", "\x10", "\x1b[Z"):
                if visible:
                    selected_idx = (selected_idx - 1) % len(visible)
                    selected_pane_id = str(visible[selected_idx].get("pane_id") or "")
            elif key in ("g", "\x1b[H", "\x1bOH"):
                if visible:
                    selected_idx = 0
                    selected_pane_id = str(visible[0].get("pane_id") or "")
            elif key in ("G", "\x1b[F", "\x1bOF"):
                if visible:
                    selected_idx = len(visible) - 1
                    selected_pane_id = str(visible[selected_idx].get("pane_id") or "")
            elif key == "/":
                filter_mode = True
            elif key == "p":
                show_preview = not show_preview
            elif key == "r":
                refresher.request_refresh()
            elif len(key) == 1 and "1" <= key <= "9":
                target = int(key) - 1
                if 0 <= target < len(visible):
                    chosen_agent = visible[target]
                    break
    finally:
        signal.signal(signal.SIGWINCH, prev_winch)
        refresher.close()
        sys.stdout.write("\033[?1006l\033[?1000l\033[?25h\033[?1049l")
        sys.stdout.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, old_tty)

    if chosen_agent is not None:
        jump_to_agent(
            chosen_agent,
            client_name=env_client or str(data.get("current_client") or ""),
            current_session=str(data.get("current_session") or ""),
        )
    return 0


if __name__ == "__main__":
    sys.exit(run_tui())
