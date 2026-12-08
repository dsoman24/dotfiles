#!/usr/bin/env python3
"""Lightweight interactive tmux agent status switcher popup (C-a a).

Zero external dependencies (Python 3.7+ stdlib only). Inspired by tmux's `C-a w`:
lists every live agent across all sessions, windows, and panes ordered by
priority (needs_attention -> waiting -> working -> idle, most recent first),
with single-key jump (1-9), vim/arrow navigation, incremental `/` filtering,
live auto-refresh, mouse support, and an optional compact ANSI pane preview.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib import tui  # noqa: E402
from lib.tui import (  # noqa: E402
    BLUE,
    BOLD,
    CYAN,
    DIM,
    RED,
    RESET,
    REVERSE,
    YELLOW,
    char_width,
    clip_ansi_line,
    display_width,
    read_key,
    truncate_plain,
)

STATUS_SCRIPT = SCRIPT_DIR / "agent_status.sh"

# Ordered by priority: state -> (row_badge, header_label, ansi_color)
STATUS_META: dict[str, tuple[str, str, str]] = {
    "needs_attention": ("● NEEDS ATTENTION", "needs attention", "\033[1;31m"),
    "waiting": ("◉ WAITING", "waiting", YELLOW),
    "working": ("◐ WORKING", "working", CYAN),
    "idle": ("○ IDLE", "idle", DIM),
}
MAX_BADGE_WIDTH = max(display_width(badge) for badge, _, _ in STATUS_META.values())

REFRESH_INTERVAL = 1.0
PREVIEW_REFRESH_INTERVAL = 0.2
DOUBLE_CLICK_WINDOW = 0.4


def filter_agents(agents: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Case-insensitive multi-term filter across title, dir, tag, status, location."""
    terms = query.lower().split()
    if not terms:
        return list(agents)
    matched: list[dict[str, Any]] = []
    for a in agents:
        badge_text = STATUS_META.get(a.get("state", "idle"), STATUS_META["idle"])[0]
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
    """Compute vertical line allocations for header, list, spacing, preview, footer."""
    height = max(5, height)
    header_rows = 2  # summary line + 1 blank line
    footer_rows = 1  # key hint / filter bar
    body = max(1, height - header_rows - footer_rows)
    spacer_rows = preview_rows = preview_bottom_gap = 0
    list_rows = body

    if show_preview and height >= 12:
        spacer_rows = 2  # generous spacing above preview divider
        preview_bottom_gap = 1
        overhead = spacer_rows + 1 + preview_bottom_gap  # +1 for divider
        avail = body - overhead
        min_list = 4 if avail >= 12 else 2
        preview_rows = min(24, max(4, (avail * 65) // 100), max(2, avail - min_list))
        list_rows = max(1, body - overhead - preview_rows)

    return {
        "header_rows": header_rows,
        "list_rows": list_rows,
        "spacer_rows": spacer_rows,
        "preview_rows": preview_rows,
        "preview_bottom_gap": preview_bottom_gap,
        "footer_rows": footer_rows,
    }


def format_header(agents: list[dict[str, Any]], width: int) -> str:
    """Format the top status-count summary line (popup border carries the title)."""
    counts = {st: 0 for st in STATUS_META}
    for a in agents:
        st = a.get("state", "idle")
        if st in counts:
            counts[st] += 1

    items = [
        (f"{counts[st]} {lbl}", f"{color}{counts[st]} {lbl}{RESET}")
        for st, (_, lbl, color) in STATUS_META.items()
        if counts[st] > 0
    ]
    return tui.join_summary_items(items, width)


def format_ctx_pct(raw_val: Any) -> tuple[str, str]:
    """Format optional context-window usage (0..100) as (text, ansi_color)."""
    if not isinstance(raw_val, (int, float)) or isinstance(raw_val, bool):
        return "", ""
    pct = max(0.0, min(100.0, float(raw_val)))
    color = RED if pct >= 85.0 else (YELLOW if pct >= 65.0 else DIM)
    return f"{round(pct)}%", color


def _pad_col(text: str, width: int, *, right: bool = False) -> str:
    clipped = truncate_plain(text, width)
    pad = " " * max(0, width - display_width(clipped))
    return (pad + clipped) if right else (clipped + pad)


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
    """Render one agent list row: [cursor] [1-9][*]  [badge]  [dir]  [title]  [model]  [ctx%]  [tag]."""
    shortcut = str(idx + 1) if idx < 9 else " "
    cur_mark = "*" if agent.get("is_current") else " "
    badge_text, _, badge_color = STATUS_META.get(agent.get("state", "idle"), STATUS_META["idle"])
    badge_padded = badge_text + (" " * max(0, MAX_BADGE_WIDTH - display_width(badge_text)))

    title_raw = str(agent.get("title") or "")
    dir_raw = str(agent.get("dir_name") or "")
    model_raw = str(agent.get("model") or "").strip()
    ctx_text, ctx_color = format_ctx_pct(agent.get("ctx_pct"))
    tag_raw = str(agent.get("tag") or "").upper()

    show_dir = dir_width > 0 and width >= 48
    show_tag = tag_width > 0 and width >= 40

    cursor = "▸" if selected else " "
    left_plain_w = 7 + MAX_BADGE_WIDTH + 2 + (dir_width + 2 if show_dir else 0)
    right_plain_w = 1 + (2 + tag_width if show_tag else 0)

    show_ctx = ctx_width > 0 and (width - left_plain_w - right_plain_w - (2 + ctx_width)) >= 14
    if show_ctx:
        right_plain_w += 2 + ctx_width

    eff_model_w = 0
    if model_width > 0:
        avail_for_model = width - left_plain_w - right_plain_w - 18
        if avail_for_model >= min(model_width, 8):
            eff_model_w = min(model_width, avail_for_model)
            right_plain_w += 2 + eff_model_w

    title_budget = max(4, width - left_plain_w - right_plain_w)
    title_col = _pad_col(title_raw, title_budget)

    def paint(text: str, color: str) -> str:
        return text if (selected or not color) else f"{color}{text}{RESET}"

    parts = [
        f" {cursor} {paint(shortcut + cur_mark, DIM)}  {paint(badge_padded, badge_color)}  ",
        f"{paint(_pad_col(dir_raw, dir_width), BLUE)}  " if show_dir else "",
        title_col,
        f"  {paint(_pad_col(model_raw, eff_model_w, right=True), DIM if model_raw else '')}" if eff_model_w > 0 else "",
        f"  {paint(_pad_col(ctx_text, ctx_width, right=True), ctx_color if ctx_text else '')}" if show_ctx else "",
        f"  {paint(_pad_col(tag_raw, tag_width, right=True), DIM)}" if show_tag else "",
        " ",
    ]
    line = "".join(parts)
    return f"{REVERSE}{line}{RESET}" if selected else line


def format_footer(width: int, *, filter_mode: bool, filter_query: str, show_preview: bool) -> str:
    """Format the bottom key-hint or filter-input bar."""
    if filter_mode:
        return tui.format_filter_footer(width, filter_query, "Enter: jump · Esc: clear")
    if filter_query:
        text = f" filter: {filter_query}  ·  Enter: jump · Esc: clear filter · /: edit · q: close"
    else:
        prev_hint = "p: hide preview" if show_preview else "p: preview"
        text = f" 1-9/Enter: jump · j/k: move · /: filter · {prev_hint} · q/Esc: close"
    return f"{DIM}{truncate_plain(text, max(1, width - 1))}{RESET}"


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
    lines: list[str] = [format_header(agents, width), ""]

    list_rows = layout["list_rows"]
    list_end = layout["header_rows"] + list_rows
    if not agents:
        if filter_query:
            msg = f"No agents match '{filter_query}'."
        elif not adapters_configured:
            msg = "No agent adapters configured in @agent_adapters."
        else:
            msg = "No agents running in tmux."
        tui.append_centered_message(lines, msg, width, list_end, list_rows)
    else:
        dir_width = min(22, max((display_width(str(a.get("dir_name") or "")) for a in agents), default=0))
        tag_width = min(8, max((display_width(str(a.get("tag") or "")) for a in agents), default=0))
        ctx_width = max((display_width(format_ctx_pct(a.get("ctx_pct"))[0]) for a in agents), default=0)
        model_width = min(24, max((display_width(str(a.get("model") or "").strip()) for a in agents), default=0))

        for offset, agent in enumerate(agents[scroll_offset : scroll_offset + list_rows]):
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
        while len(lines) < list_end:
            lines.append("")

    if layout["preview_rows"] > 0:
        lines.extend([""] * layout["spacer_rows"])
        sel_agent = agents[selected_idx] if 0 <= selected_idx < len(agents) else None
        meta = " · ".join(p for p in (sel_agent.get("dir_name") or "", sel_agent.get("agent") or "") if p) if sel_agent else ""
        lines.append(tui.format_divider(f"Preview: {meta}" if meta else "Preview", width))

        p_rows = layout["preview_rows"]
        clipped_preview = [clip_ansi_line(ln, max(1, width - 2)) for ln in preview_lines[-p_rows:]]
        lines.extend(f" {pl}" for pl in clipped_preview)
        lines.extend([""] * (p_rows - len(clipped_preview) + layout["preview_bottom_gap"]))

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
    rc, out = tui.run_cmd(["bash", str(STATUS_SCRIPT), "--list"], timeout=5.0)
    if rc == 0 and out.strip():
        try:
            parsed = json.loads(out)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {
        "current_session": "",
        "current_client": "",
        "adapters_configured": True,
        "agents": [],
    }


def read_preview_default() -> bool:
    """Read @agent_switcher_preview tmux option (defaults to False / off)."""
    rc, out = tui.run_cmd(["tmux", "show", "-gv", "@agent_switcher_preview"], timeout=1.5)
    return rc == 0 and out.strip() == "1"


def capture_preview(pane_id: str, max_lines: int) -> list[str]:
    """Capture the bottom non-empty ANSI-styled lines of target tmux pane."""
    if not pane_id or max_lines <= 0:
        return []
    rc, out = tui.run_cmd(["tmux", "capture-pane", "-ep", "-S", "-80", "-t", pane_id], timeout=1.5)
    if rc != 0:
        return []
    raw_lines = out.splitlines()
    while raw_lines and not tui.strip_ansi(raw_lines[-1]).strip():
        raw_lines.pop()
    return raw_lines[-max_lines:]


def jump_to_agent(agent: dict[str, Any], *, client_name: str, current_session: str) -> None:
    """Mark waiting pane seen and switch tmux focus to the selected pane."""
    pane_id = str(agent.get("pane_id") or "")
    if not pane_id:
        return
    if agent.get("state") == "waiting":
        tui.run_cmd(["bash", str(STATUS_SCRIPT), "--mark-seen", pane_id], timeout=1.5)
    tui.run_cmd(build_jump_commands(agent, client_name=client_name, current_session=current_session), timeout=2.0)


def adjust_scroll(selected_idx: int, scroll_offset: int, list_rows: int, total: int) -> int:
    """Keep selected_idx within [scroll_offset, scroll_offset + list_rows)."""
    if total <= 0 or list_rows <= 0:
        return 0
    selected_idx = max(0, min(selected_idx, total - 1))
    if selected_idx < scroll_offset:
        scroll_offset = selected_idx
    elif selected_idx >= scroll_offset + list_rows:
        scroll_offset = selected_idx - list_rows + 1
    return max(0, min(scroll_offset, max(0, total - list_rows)))


class AsyncRefresher:
    """Background workers refreshing agent status and pane previews off the input thread."""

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
        self._last_refresh_done = time.monotonic()
        self._status_requested = False

        self._preview_pane = ""
        self._preview_max_lines = 0
        self._preview_requested = False
        self._preview_result_pane = ""
        self._preview_lines: list[str] = []
        self._last_preview_done = 0.0

        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)

        self._thread = threading.Thread(
            target=self._poll_loop,
            args=(self._work_event, self._next_status_wait, self._step_status),
            name="agent-switcher-status",
            daemon=True,
        )
        self._preview_thread = threading.Thread(
            target=self._poll_loop,
            args=(self._preview_event, self._next_preview_wait, self._step_preview),
            name="agent-switcher-preview",
            daemon=True,
        )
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
        wfd = self._wake_w
        if wfd >= 0:
            try:
                os.write(wfd, b"1")
            except (BlockingIOError, OSError):
                pass

    def drain_wake(self) -> None:
        tui.drain_fd(self._wake_r)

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

    def _poll_loop(
        self,
        event: threading.Event,
        next_wait: Callable[[], float | None],
        step: Callable[[], None],
    ) -> None:
        while not self._stop_event.is_set():
            wait_s = next_wait()
            if wait_s is None:
                event.wait()
            elif wait_s > 0.0:
                event.wait(timeout=wait_s)
            event.clear()
            if self._stop_event.is_set():
                break
            step()

    def _next_status_wait(self) -> float:
        with self._lock:
            elapsed = time.monotonic() - self._last_refresh_done
            if self._status_requested or elapsed >= self._refresh_interval:
                return 0.0
            return max(0.01, self._refresh_interval - elapsed)

    def _step_status(self) -> None:
        with self._lock:
            if not (self._status_requested or (time.monotonic() - self._last_refresh_done) >= self._refresh_interval):
                return
            self._status_requested = False
        fresh = self._loader()
        done_at = time.monotonic()
        if self._stop_event.is_set():
            return
        with self._lock:
            self._data = fresh
            self._last_refresh_done = done_at
        self.wake()

    def _next_preview_wait(self) -> float | None:
        with self._lock:
            if not (self._preview_pane and self._preview_max_lines > 0):
                return None
            if self._preview_requested or self._last_preview_done == 0.0:
                return 0.0
            elapsed = time.monotonic() - self._last_preview_done
            return 0.0 if elapsed >= self._preview_interval else max(0.01, self._preview_interval - elapsed)

    def _step_preview(self) -> None:
        with self._lock:
            if not (self._preview_pane and self._preview_max_lines > 0):
                return
            due = (
                self._preview_requested
                or self._last_preview_done == 0.0
                or (time.monotonic() - self._last_preview_done) >= self._preview_interval
            )
            if not due:
                return
            p_pane = self._preview_pane
            p_lines_max = self._preview_max_lines
            self._preview_requested = False

        captured = self._previewer(p_pane, p_lines_max)
        done_at = time.monotonic()
        if self._stop_event.is_set():
            return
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
        for attr in ("_wake_r", "_wake_w"):
            pfd = getattr(self, attr)
            if pfd >= 0:
                setattr(self, attr, -1)
                try:
                    os.close(pfd)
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

    def _select_idx(visible: list[dict[str, Any]], idx: int) -> None:
        nonlocal selected_idx, selected_pane_id
        if not visible:
            selected_idx = 0
            selected_pane_id = ""
            return
        selected_idx = idx
        selected_pane_id = str(visible[selected_idx].get("pane_id") or "")

    try:
        with tui.TerminalSession(sys.stdin.fileno()) as term:
            while True:
                data, preview_pane, preview_lines = refresher.snapshot()
                visible = filter_agents(data.get("agents", []), filter_query)
                if visible:
                    found = (
                        next((i for i, a in enumerate(visible) if a.get("pane_id") == selected_pane_id), None)
                        if selected_pane_id
                        else None
                    )
                    _select_idx(visible, found if found is not None else max(0, min(selected_idx, len(visible) - 1)))
                else:
                    _select_idx(visible, 0)

                cols, rows = tui.terminal_size()
                layout = compute_layout(rows, show_preview)
                scroll_offset = adjust_scroll(selected_idx, scroll_offset, layout["list_rows"], len(visible))

                if layout["preview_rows"] > 0 and selected_pane_id:
                    refresher.request_preview(selected_pane_id, layout["preview_rows"])
                    shown_preview = preview_lines if preview_pane == selected_pane_id else []
                else:
                    refresher.request_preview("", 0)
                    shown_preview = []

                term.draw(
                    render_frame(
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
                )

                key = term.wait_key(extra_fd=refresher.wake_fd, on_extra=refresher.drain_wake)
                if key is None:
                    continue
                if key == "\x03":
                    break

                mouse = tui.parse_sgr_mouse(key)
                if mouse:
                    btn, _col, row_s, kind = mouse
                    if kind == "M" and visible:
                        if btn == 64:
                            _select_idx(visible, max(0, selected_idx - 1))
                        elif btn == 65:
                            _select_idx(visible, min(len(visible) - 1, selected_idx + 1))
                        elif btn == 0:
                            clicked_offset = row_s - (layout["header_rows"] + 1)
                            if 0 <= clicked_offset < layout["list_rows"]:
                                idx = scroll_offset + clicked_offset
                                if 0 <= idx < len(visible):
                                    now_click = time.monotonic()
                                    if idx == last_click_row and (now_click - last_click_time) <= DOUBLE_CLICK_WINDOW:
                                        chosen_agent = visible[idx]
                                        break
                                    _select_idx(visible, idx)
                                    last_click_row = idx
                                    last_click_time = now_click
                    continue

                if filter_mode:
                    action, filter_query, delta = tui.handle_filter_key(key, filter_query)
                    if action == "exit_clear":
                        filter_mode = False
                    elif action == "confirm":
                        if visible:
                            chosen_agent = visible[selected_idx]
                            break
                        filter_mode = False
                    elif action == "move" and visible:
                        _select_idx(visible, (selected_idx + delta) % len(visible))
                    continue

                if key == "q":
                    break
                if key == "\x1b":
                    if filter_query:
                        filter_query = ""
                    else:
                        break
                elif key in ("\r", "\n"):
                    if visible:
                        chosen_agent = visible[selected_idx]
                    break
                elif key in ("j", "\x1b[B", "\x1bOB", "\x0e", "\t") and visible:
                    _select_idx(visible, (selected_idx + 1) % len(visible))
                elif key in ("k", "\x1b[A", "\x1bOA", "\x10", "\x1b[Z") and visible:
                    _select_idx(visible, (selected_idx - 1) % len(visible))
                elif key in ("g", "\x1b[H", "\x1bOH") and visible:
                    _select_idx(visible, 0)
                elif key in ("G", "\x1b[F", "\x1bOF") and visible:
                    _select_idx(visible, len(visible) - 1)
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
        refresher.close()

    if chosen_agent is not None:
        jump_to_agent(
            chosen_agent,
            client_name=env_client or str(data.get("current_client") or ""),
            current_session=str(data.get("current_session") or ""),
        )
    return 0


if __name__ == "__main__":
    sys.exit(run_tui())
