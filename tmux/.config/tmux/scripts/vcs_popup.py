#!/usr/bin/env python3
"""Lightweight interactive tmux VCS status & log popup (C-a g).

Zero external dependencies (Python 3.7+ stdlib only). Matches the aesthetics and
interaction model of `agent_switcher.py`: top colored summary line, subtle
box-drawing section dividers, soft-wrapped ANSI output, vim/arrow/mouse-wheel
scrolling, incremental `/` filtering, live `r` refresh, and a dim bottom
key-hint bar that works cleanly across Solarized light & dark themes.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib import tui  # noqa: E402
from lib.tui import (  # noqa: E402
    BLUE,
    BOLD_RED,
    CYAN,
    DIM,
    GREEN,
    MAGENTA,
    RED,
    RESET,
    YELLOW,
    char_width,
    display_width,
    format_divider,
    read_key,
    strip_ansi,
    truncate_plain,
    wrap_ansi_line,
)

_JJ_WC_RE = re.compile(r"^Working copy\s+\(@\)\s*:\s*(\S+)\s+(\S+)(?:\s+([^|]+?)\s*\|)?")
_JJ_CHANGE_RE = re.compile(r"^([MADRC])\s+\S")

WHEEL_LINES = 3
CMD_TIMEOUT = 5.0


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
            meta["unborn"] = oid == "(initial)"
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
    code_map = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "C": "copied"}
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
                meta[code_map[m_chg.group(1)]] += 1
            else:
                in_changes = False
    return meta


def _make_vcs_data(
    vcs: str,
    target: str,
    meta: dict[str, Any],
    status_lines: list[str],
    log_lines: list[str],
) -> dict[str, Any]:
    return {
        "vcs": vcs,
        "cwd": target,
        "meta": meta,
        "sections": [
            {"title": "Status", "lines": status_lines},
            {"title": "Recent Commits", "lines": log_lines},
        ],
    }


def load_vcs_data(cwd: str | Path | None = None) -> dict[str, Any]:
    """Detect jj (preferred) or git in `cwd` and collect status + recent commits."""
    target = str(cwd) if cwd is not None else os.getcwd()

    if shutil.which("jj"):
        rc_root, _ = tui.run_cmd(["jj", "root"], target, timeout=CMD_TIMEOUT)
        if rc_root == 0:
            _, st_out = tui.run_cmd(
                ["jj", "--no-pager", "status", "--color", "always"], target, merge_stderr=True, timeout=CMD_TIMEOUT
            )
            _, log_out = tui.run_cmd(
                ["jj", "--no-pager", "log", "--color", "always", "--limit", "10"],
                target,
                merge_stderr=True,
                timeout=CMD_TIMEOUT,
            )
            status_lines = _trim_trailing_blank(st_out.splitlines())
            return _make_vcs_data(
                "jj", target, parse_jj_status(status_lines), status_lines, _trim_trailing_blank(log_out.splitlines())
            )

    if shutil.which("git"):
        rc_wt, wt_out = tui.run_cmd(["git", "rev-parse", "--is-inside-work-tree"], target, timeout=CMD_TIMEOUT)
        if rc_wt == 0 and wt_out.strip() == "true":
            rc_p, p_out = tui.run_cmd(
                ["git", "--no-pager", "status", "--porcelain=v2", "--branch"], target, timeout=CMD_TIMEOUT
            )
            meta = parse_git_porcelain(p_out if rc_p == 0 else "")
            _, st_out = tui.run_cmd(
                ["git", "--no-pager", "-c", "color.status=always", "status"],
                target,
                merge_stderr=True,
                timeout=CMD_TIMEOUT,
            )

            has_head = (not meta["unborn"]) if meta["parsed"] else (
                tui.run_cmd(["git", "rev-parse", "--verify", "HEAD"], target, timeout=CMD_TIMEOUT)[0] == 0
            )
            if has_head:
                _, log_out = tui.run_cmd(
                    ["git", "--no-pager", "log", "--color=always", "--graph", "--oneline", "--decorate", "-n", "10"],
                    target,
                    merge_stderr=True,
                    timeout=CMD_TIMEOUT,
                )
                log_lines = _trim_trailing_blank(log_out.splitlines())
            else:
                log_lines = [f"{DIM}(no commits yet){RESET}"]

            return _make_vcs_data("git", target, meta, _trim_trailing_blank(st_out.splitlines()), log_lines)

    return {"vcs": None, "cwd": target, "meta": {}, "sections": []}


def _append_counts(
    items: list[tuple[str, str]],
    meta: dict[str, Any],
    specs: tuple[tuple[str, str, str], ...],
) -> bool:
    any_changes = False
    for key, lbl, color in specs:
        val = int(meta.get(key) or 0)
        if val > 0:
            any_changes = True
            txt = f"{val} {lbl}"
            items.append((txt, f"{color}{txt}{RESET}"))
    return any_changes


def format_header(data: dict[str, Any], width: int) -> str:
    """Format the top VCS summary line (popup border carries the directory title)."""
    vcs = data.get("vcs")
    if not vcs:
        return ""
    meta = data.get("meta") or {}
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

        ab_pairs = [
            (f"{arrow}{val}", f"{color}{arrow}{val}{RESET}")
            for val, arrow, color in ((int(meta.get("ahead") or 0), "↑", CYAN), (int(meta.get("behind") or 0), "↓", YELLOW))
            if val
        ]
        if ab_pairs:
            items.append((" ".join(p for p, _ in ab_pairs), " ".join(s for _, s in ab_pairs)))

        if meta.get("unborn"):
            items.append(("unborn", f"{DIM}unborn{RESET}"))

        any_changes = _append_counts(
            items,
            meta,
            (("conflicted", "conflicted", BOLD_RED), ("staged", "staged", GREEN), ("modified", "modified", YELLOW), ("untracked", "untracked", DIM)),
        )
        if not any_changes and not meta.get("unborn") and meta.get("parsed"):
            items.append(("clean", f"{GREEN}clean{RESET}"))

    elif vcs == "jj":
        items.append(("jj", f"{CYAN}jj{RESET}"))
        if meta.get("change_id"):
            cid = str(meta["change_id"])
            items.append((cid, f"{BLUE}{cid}{RESET}"))
        if meta.get("bookmarks"):
            bm = str(meta["bookmarks"])
            items.append((bm, f"{MAGENTA}{bm}{RESET}"))
        if meta.get("conflict"):
            items.append(("conflict", f"{BOLD_RED}conflict{RESET}"))

        any_changes = _append_counts(
            items,
            meta,
            (("added", "added", GREEN), ("modified", "modified", YELLOW), ("deleted", "deleted", RED), ("renamed", "renamed", CYAN), ("copied", "copied", CYAN)),
        )
        if not any_changes and meta.get("clean"):
            items.append(("clean", f"{GREEN}clean{RESET}"))

    return tui.join_summary_items(items, width)


def build_document_lines(
    data: dict[str, Any],
    width: int,
    *,
    filter_query: str = "",
) -> list[str]:
    """Build soft-wrapped, indented visual lines across all VCS sections."""
    terms = filter_query.lower().split()
    content_w = max(1, width - 2)
    doc: list[str] = []
    emitted_sections = 0

    for sec in data.get("sections") or []:
        title = str(sec.get("title") or "")
        raw_lines = list(sec.get("lines") or [])
        if terms:
            raw_lines = [ln for ln in raw_lines if all(t in strip_ansi(ln).lower() for t in terms)]
            if not raw_lines:
                continue

        if emitted_sections > 0:
            doc.extend(["", ""])
        if title:
            doc.append(format_divider(title, width))

        for raw in raw_lines:
            if not strip_ansi(raw).strip():
                doc.append("")
            else:
                doc.extend(f" {seg}" for seg in wrap_ansi_line(raw, content_w))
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
        return tui.format_filter_footer(width, filter_query, "Enter: done · Esc: clear")

    if filter_query:
        left = f" filter: {filter_query}  ·  Esc: clear filter · /: edit · q: close"
    elif not is_repo:
        left = " r: refresh · q/Esc: close"
    else:
        left = " j/k: scroll · d/u: page · /: filter · r: refresh · q/Esc: close"

    if total_lines > viewport_rows > 0:
        pos = f"{scroll_offset + 1}-{min(total_lines, scroll_offset + viewport_rows)}/{total_lines}"
        pos_w = display_width(pos)
        max_left = width - pos_w - 3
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
    """Render the full popup screen as exactly `height` terminal lines."""
    width = max(20, width)
    height = max(5, height)
    header_rows = 2
    footer_rows = 1
    bottom_gap = 1 if height >= 7 else 0
    viewport_rows = max(1, height - header_rows - bottom_gap - footer_rows)
    viewport_end = header_rows + viewport_rows

    lines: list[str] = [format_header(data, width), ""]
    is_repo = data.get("vcs") is not None
    clamped_offset = 0
    total_lines = 0

    if not is_repo:
        tui.append_centered_message(lines, f"Not a jj or git repo: {data.get('cwd', '')}", width, viewport_end, viewport_rows)
    else:
        doc_lines = build_document_lines(data, width, filter_query=filter_query)
        total_lines = len(doc_lines)
        if not doc_lines and filter_query:
            tui.append_centered_message(lines, f"No lines match '{filter_query}'.", width, viewport_end, viewport_rows)
        else:
            clamped_offset = max(0, min(scroll_offset, max(0, total_lines - viewport_rows)))
            lines.extend(doc_lines[clamped_offset : clamped_offset + viewport_rows])
            while len(lines) < viewport_end:
                lines.append("")

    lines.extend([""] * bottom_gap)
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


def format_non_tty_output(data: dict[str, Any], width: int = 80) -> str:
    """Render formatted VCS output for non-interactive stdout fallback."""
    if data.get("vcs") is None:
        return f"Not a jj or git repo: {data.get('cwd', '')}\n"
    out: list[str] = []
    hdr = format_header(data, width)
    if hdr:
        out.extend([hdr, ""])
    out.extend(build_document_lines(data, width))
    return "\n".join(out) + "\n"


def run_tui(cwd: str | Path | None = None) -> int:
    """Run the interactive VCS popup event loop (or plain output if non-TTY)."""
    data = load_vcs_data(cwd)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        cols, _ = tui.terminal_size()
        sys.stdout.write(format_non_tty_output(data, width=max(40, cols)))
        sys.stdout.flush()
        return 0

    scroll_offset = 0
    filter_mode = False
    filter_query = ""

    with tui.TerminalSession(sys.stdin.fileno()) as term:
        while True:
            cols, rows = tui.terminal_size()
            frame, scroll_offset, total_lines, viewport_rows = render_frame(
                data,
                width=cols,
                height=rows,
                scroll_offset=scroll_offset,
                filter_mode=filter_mode,
                filter_query=filter_query,
            )
            term.draw(frame)

            key = term.wait_key()
            if key is None:
                continue
            if key == "\x03":
                break

            mouse = tui.parse_sgr_mouse(key)
            if mouse:
                btn, _col, _row, kind = mouse
                if kind == "M":
                    if btn == 64:
                        scroll_offset = max(0, scroll_offset - WHEEL_LINES)
                    elif btn == 65:
                        scroll_offset += WHEEL_LINES
                continue

            if filter_mode:
                action, filter_query, delta = tui.handle_filter_key(key, filter_query)
                if action == "exit_clear":
                    filter_mode = False
                    scroll_offset = 0
                elif action == "confirm":
                    filter_mode = False
                elif action == "edit":
                    scroll_offset = 0
                elif action == "move":
                    scroll_offset = max(0, scroll_offset + delta)
                continue

            if key == "q":
                break
            if key == "\x1b":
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

    return 0


if __name__ == "__main__":
    sys.exit(run_tui())
