#!/usr/bin/env python3
"""Interactive read-only tmux VCS & diff viewer popup (C-a g).

Zero external dependencies (Python 3.7+ stdlib only). Works with both `jj` and
`git` (including colocated repos with `V` toggle). Features a side-by-side
split-pane layout (navigable Working Copy + Recent Commits sidebar on the left,
live unified/side-by-side diff viewer on the right), inline commit file
expansion, pane-aware `/` filtering & in-diff search, hunk/file/context
controls, async cached diff loading, mouse support, safe `y` yank and `e` open
in `$EDITOR`, and automatic single-pane fallback on narrow terminals.
"""

from __future__ import annotations

import base64
import getpass
import glob
import os
import shlex
import shutil
import stat
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lib import diff as diff_lib  # noqa: E402
from lib import tui  # noqa: E402
from lib import vcs as vcs_lib  # noqa: E402
from lib.diff import ParsedDiff, RenderedDiff  # noqa: E402
from lib.tui import (  # noqa: E402
    BLUE,
    BOLD,
    BOLD_CYAN,
    BOLD_GREEN,
    BOLD_RED,
    BOLD_YELLOW,
    CYAN,
    DIM,
    GREEN,
    MAGENTA,
    RED,
    RESET,
    REVERSE,
    YELLOW,
    display_width,
    format_divider,
    strip_ansi,
    truncate_plain,
    wrap_ansi_line,
)
from lib.vcs import (  # noqa: E402
    COMMIT_PAGE_STEP,
    DEFAULT_COMMIT_LIMIT,
    FULL_CONTEXT_LINES,
    CommitEntry,
    DiffPayload,
    DiffTarget,
    FileChange,
    RepoSnapshot,
    format_relative_age,
    parse_git_porcelain,
    parse_jj_status,
)

WHEEL_LINES = 3
HSCROLL_STEP = 8
NARROW_THRESHOLD = 100
DOUBLE_CLICK_WINDOW = 0.4
TOAST_DURATION = 2.5
CONTEXT_STEPS = (3, 6, 12, 25, FULL_CONTEXT_LINES)

_GIT_GROUP_LABELS = (
    ("conflicted", "Conflicted", BOLD_RED),
    ("staged", "Staged", GREEN),
    ("unstaged", "Unstaged", YELLOW),
    ("untracked", "Untracked", DIM),
)

_STATUS_COLORS = {
    "A": GREEN,
    "M": YELLOW,
    "D": RED,
    "R": CYAN,
    "C": CYAN,
    "U": BOLD_RED,
    "?": DIM,
}

_LANE_COLORS = (CYAN, YELLOW, MAGENTA, GREEN, BLUE)
_DOWNWARD_GRAPH_CHARS = frozenset("│├┤┬┼╭╮┌┐@○●◆×*|")
_GRAPH_LINE_CHARS = frozenset("○│├┤┬┴┼╭╮╯╰┌┐┘└─╱╲|/\\")
_RIGHT_CORNER_CHARS = frozenset("╮╯┤┐┘┬┴┼")


@dataclass(frozen=True)
class SidebarRow:
    """One visual row in the left navigation sidebar."""

    kind: str  # section, group, info, all_changes, file, commit, commit_sub, commit_file, graph_connector, load_more
    label: str = ""
    selectable: bool = False
    row_id: str = ""
    change: FileChange | None = None
    commit: CommitEntry | None = None
    parent_commit: CommitEntry | None = None
    group_color: str = DIM
    graph_rail: str = ""
    filtered: bool = False


@dataclass
class OpenEditorRequest:
    """Deferred request to open a file in a new tmux window after TUI exit."""

    repo_root: str
    rel_path: str
    line_no: int | None = None


def read_popup_options() -> tuple[str, str]:
    """Read @vcs_popup_diff_mode and @vcs_popup_jj_revset in one tmux call."""
    if not os.environ.get("TMUX"):
        return "unified", ""
    rc, out = tui.run_cmd(
        ["tmux", "display-message", "-p", "#{@vcs_popup_diff_mode}\x1f#{@vcs_popup_jj_revset}"],
        timeout=1.5,
    )
    if rc != 0:
        return "unified", ""
    line = out.splitlines()[0] if out else ""
    parts = line.split("\x1f", 1)
    mode_raw = parts[0].strip().lower() if parts else ""
    revset = parts[1].strip() if len(parts) > 1 else ""
    diff_mode = "split" if mode_raw in ("split", "side-by-side", "sbs") else "unified"
    return diff_mode, revset


def read_diff_mode_default() -> str:
    """Read @vcs_popup_diff_mode tmux option ('unified' or 'split')."""
    return read_popup_options()[0]


def yank_text(text: str, *, in_tmux: bool | None = None) -> tuple[bool, str]:
    """Copy text via `tmux load-buffer -w` (OSC 52 + tmux buffer) or direct OSC 52."""
    if not text:
        return False, "Nothing to copy"
    use_tmux = bool(os.environ.get("TMUX")) if in_tmux is None else in_tmux
    if use_tmux and shutil.which("tmux"):
        rc, _ = tui.run_cmd(["tmux", "load-buffer", "-w", "-"], input_text=text, timeout=2.0)
        if rc == 0:
            return True, f"Copied: {text}"
    if sys.stdout.isatty():
        b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
        sys.stdout.write(f"\033]52;c;{b64}\007")
        sys.stdout.flush()
        return True, f"Copied: {text}"
    return False, "Clipboard unavailable"


def resolve_editor(editor: str | None = None) -> tuple[list[str], str]:
    """Return (argv_prefix, executable_basename) for the configured $EDITOR."""
    raw_editor = (
        editor
        or os.environ.get("VISUAL")
        or os.environ.get("EDITOR")
        or ("nvim" if shutil.which("nvim") else "vi")
    )
    try:
        ed_parts = shlex.split(raw_editor)
    except ValueError:
        ed_parts = [raw_editor]
    if not ed_parts:
        ed_parts = ["vi"]
    return ed_parts, Path(ed_parts[0]).name


def build_editor_argv(
    repo_root: str,
    rel_path: str,
    line_no: int | None = None,
    *,
    editor: str | None = None,
) -> tuple[list[str] | None, str, str]:
    """Build editor argv for `rel_path` at `line_no`. Returns (argv, editor_name, err)."""
    if not rel_path:
        return None, "", "No file selected to open"
    full_path = Path(repo_root) / rel_path
    if not full_path.exists() or full_path.is_dir():
        return None, "", f"Not an editable file: {rel_path}"

    ed_parts, ed_name = resolve_editor(editor)
    ed_argv = list(ed_parts)
    if line_no and line_no > 0:
        if ed_name in ("nvim", "vim", "vi", "nano", "emacs", "emacsclient", "less"):
            ed_argv.extend([f"+{line_no}", str(full_path)])
        elif ed_name in ("hx", "helix"):
            ed_argv.append(f"{full_path}:{line_no}")
        else:
            ed_argv.append(str(full_path))
    else:
        ed_argv.append(str(full_path))
    return ed_argv, ed_name, ""


def _list_ps_table() -> list[tuple[int, int, str]]:
    """Return [(pid, ppid, comm_basename), ...] from a single `ps` call."""
    rc, out = tui.run_cmd(["ps", "-axo", "pid=,ppid=,comm="], timeout=2.0)
    if rc != 0:
        return []
    rows: list[tuple[int, int, str]] = []
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        comm = Path(parts[2].strip()).name.lstrip("-")
        rows.append((pid, ppid, comm))
    return rows


def list_window_panes(target_pane: str | None = None) -> list[dict[str, Any]]:
    """List panes in the current tmux window with geometry, command, path, and @is_vim."""
    sep = "\x1f"
    fmt = sep.join(
        (
            "#{pane_id}",
            "#{pane_active}",
            "#{pane_pid}",
            "#{pane_current_command}",
            "#{pane_width}",
            "#{pane_height}",
            "#{pane_current_path}",
            "#{@is_vim}",
        )
    )
    cmd = ["tmux", "list-panes"]
    pane_ref = target_pane if target_pane is not None else os.environ.get("TMUX_PANE", "")
    if pane_ref:
        cmd += ["-t", pane_ref]
    cmd += ["-F", fmt]
    rc, out = tui.run_cmd(cmd, timeout=2.0)
    if rc != 0:
        return []
    panes: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split(sep)
        if len(parts) < 8:
            continue
        try:
            pane_pid = int(parts[2])
        except ValueError:
            pane_pid = 0
        try:
            pw = int(parts[4])
            ph = int(parts[5])
        except ValueError:
            pw, ph = 120, 40
        panes.append(
            {
                "pane_id": parts[0],
                "active": parts[1] == "1",
                "pid": pane_pid,
                "cmd": Path(parts[3].strip()).name if parts[3].strip() else "",
                "width": pw,
                "height": ph,
                "path": parts[6],
                "is_vim": parts[7].strip(),
            }
        )
    return panes


def _descendant_pids(root_pid: int, ps_rows: list[tuple[int, int, str]]) -> list[tuple[int, str, int]]:
    """Return [(pid, comm, depth), ...] for root_pid and its descendants."""
    if root_pid <= 0:
        return []
    children_of: dict[int, list[tuple[int, str]]] = {}
    root_comm = ""
    for pid, ppid, comm in ps_rows:
        if pid == root_pid:
            root_comm = comm
        children_of.setdefault(ppid, []).append((pid, comm))

    found: list[tuple[int, str, int]] = []
    if root_comm:
        found.append((root_pid, root_comm, 0))
    stack: list[tuple[int, int]] = [(root_pid, 0)]
    seen = {root_pid}
    while stack:
        cur, depth = stack.pop()
        for cpid, ccomm in children_of.get(cur, ()):
            if cpid in seen:
                continue
            seen.add(cpid)
            found.append((cpid, ccomm, depth + 1))
            stack.append((cpid, depth + 1))
    return found


def _path_in_repo(pane_path: str, repo_root: str) -> bool:
    if not pane_path or not repo_root:
        return False
    try:
        p = os.path.realpath(pane_path)
        r = os.path.realpath(repo_root)
    except OSError:
        p, r = pane_path, repo_root
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def find_editor_pane(
    panes: list[dict[str, Any]],
    editor_name: str,
    *,
    repo_root: str = "",
    ps_rows: list[tuple[int, int, str]] | None = None,
) -> tuple[dict[str, Any] | None, list[int]]:
    """Find a pane in the current window running `editor_name` and its matching PIDs.

    Preference order: active pane -> pane inside `repo_root` -> first matching pane.
    """
    if not panes or not editor_name:
        return None, []
    proc_table = _list_ps_table() if ps_rows is None else ps_rows
    vim_family = editor_name in ("nvim", "vim", "vi")

    candidates: list[tuple[int, int, dict[str, Any], list[int]]] = []
    for idx, pane in enumerate(panes):
        matched_pids: list[int] = []
        is_vim_raw = str(pane.get("is_vim") or "").strip()
        if vim_family and is_vim_raw.isdigit():
            matched_pids.append(int(is_vim_raw))

        desc = _descendant_pids(int(pane.get("pid") or 0), proc_table)
        # Prefer deeper PIDs first (e.g. nvim --embed server child over UI wrapper parent)
        for dpid, dcomm, _depth in sorted(desc, key=lambda t: t[2], reverse=True):
            if dcomm == editor_name and dpid not in matched_pids:
                matched_pids.append(dpid)

        cmd_match = str(pane.get("cmd") or "") == editor_name
        if not matched_pids and not cmd_match:
            continue

        if pane.get("active"):
            prio = 0
        elif _path_in_repo(str(pane.get("path") or ""), repo_root):
            prio = 1
        else:
            prio = 2
        candidates.append((prio, idx, pane, matched_pids))

    if not candidates:
        return None, []
    candidates.sort(key=lambda c: (c[0], c[1]))
    _, _, best_pane, best_pids = candidates[0]
    return best_pane, best_pids


def _is_unix_socket(path: str) -> bool:
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def find_nvim_socket(
    pids: list[int],
    *,
    search_dirs: list[str] | None = None,
    use_lsof: bool = True,
) -> str | None:
    """Locate an active Neovim RPC Unix socket owned by one of `pids`."""
    if not pids:
        return None

    # 1. Fast filesystem probe of standard Neovim v:servername socket locations
    if search_dirs is None:
        dirs: list[str] = []
        for raw in (os.environ.get("XDG_RUNTIME_DIR"), os.environ.get("TMPDIR"), "/tmp"):
            if raw and raw not in dirs and os.path.isdir(raw):
                dirs.append(raw.rstrip(os.sep))
    else:
        dirs = [d.rstrip(os.sep) for d in search_dirs if d]

    try:
        user = getpass.getuser()
    except Exception:
        user = os.environ.get("USER", "")

    for pid in pids:
        for d in dirs:
            patterns = [f"{d}/nvim.{pid}.*"]
            if user:
                patterns.append(f"{d}/nvim.{user}/*/nvim.{pid}.*")
            patterns.append(f"{d}/nvim.*/nvim.{pid}.*")
            patterns.append(f"{d}/nvim.*/*/nvim.{pid}.*")
            for pat in patterns:
                for match in sorted(glob.glob(pat)):
                    if _is_unix_socket(match):
                        return match

    # 2. Fallback via lsof (finds custom --listen sockets on macOS & Linux)
    if use_lsof and shutil.which("lsof"):
        pid_arg = ",".join(str(p) for p in pids)
        rc, out = tui.run_cmd(["lsof", "-a", "-U", "-p", pid_arg, "-Fn"], timeout=2.0)
        if rc == 0 and out:
            fallback_sock: str | None = None
            for line in out.splitlines():
                if not line.startswith("n"):
                    continue
                cand = line[1:].strip()
                if not cand or not cand.startswith("/") or not _is_unix_socket(cand):
                    continue
                if "nvim" in Path(cand).name or "nvim" in cand:
                    return cand
                if fallback_sock is None:
                    fallback_sock = cand
            if fallback_sock:
                return fallback_sock

    return None


def build_nvim_remote_expr(full_path: str, line_no: int | None = None) -> str:
    """Build a self-contained Neovim `--remote-expr` luaeval string to open a buffer at `line_no`."""
    esc = (
        full_path.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    jump = ""
    if line_no and line_no > 0:
        jump = (
            "local c=vim.api.nvim_buf_line_count(0);"
            f"vim.api.nvim_win_set_cursor(0,{{math.max(1,math.min({int(line_no)},c)),0}});"
            'vim.cmd("normal! zz")'
        )
    lua_expr = (
        "(function() vim.schedule(function() "
        'pcall(vim.cmd,"stopinsert");'
        'if vim.api.nvim_win_get_config(0).relative~="" or vim.bo.buftype~="" then '
        "local fb;"
        "for _,w in ipairs(vim.api.nvim_tabpage_list_wins(0)) do "
        'if vim.api.nvim_win_get_config(w).relative=="" then '
        "fb=fb or w;"
        'if vim.bo[vim.api.nvim_win_get_buf(w)].buftype=="" then fb=w;break end '
        "end end;"
        "if fb then vim.api.nvim_set_current_win(fb) end "
        "end;"
        f'vim.cmd("drop "..vim.fn.fnameescape("{esc}"));'
        f"{jump}"
        ' end) return "" end)()'
    )
    vim_arg = lua_expr.replace("\\", "\\\\").replace('"', '\\"')
    return f'luaeval("{vim_arg}")'


def _vim_ex_escape(path: str) -> str:
    out: list[str] = []
    for ch in path:
        if ch in "\\ \t#%\"'|!":
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def choose_split_flag(active_pane: dict[str, Any] | None) -> str:
    """Choose `-h` (side-by-side) when wide enough, else `-v` (stacked)."""
    if not active_pane:
        return "-h"
    pw = int(active_pane.get("width") or 0)
    ph = int(active_pane.get("height") or 0)
    if pw >= 100 or pw >= ph * 2:
        return "-h"
    return "-v"


def build_split_pane_command(
    repo_root: str,
    ed_argv: list[str],
    *,
    split_flag: str = "-h",
    target_pane: str = "",
) -> list[str]:
    """Build a `tmux split-window` argv to open the editor in a split in the current window."""
    cmd = ["tmux", "split-window", split_flag]
    if target_pane:
        cmd += ["-t", target_pane]
    cmd += ["-c", repo_root, "--", *ed_argv]
    return cmd


def open_file_in_editor(
    repo_root: str,
    rel_path: str,
    line_no: int | None = None,
    *,
    editor: str | None = None,
    target_pane: str | None = None,
) -> bool:
    """Open `rel_path` in an existing $EDITOR pane in the current window, or split a new pane."""
    ed_argv, ed_name, err = build_editor_argv(repo_root, rel_path, line_no, editor=editor)
    if ed_argv is None or err:
        return False

    full_path = str(Path(repo_root) / rel_path)
    if not (os.environ.get("TMUX") and shutil.which("tmux")):
        os.execvp(ed_argv[0], ed_argv)
        return True

    pane_ref = target_pane if target_pane is not None else os.environ.get("TMUX_PANE", "")
    panes = list_window_panes(pane_ref)
    editor_pane, pids = find_editor_pane(panes, ed_name, repo_root=repo_root)

    if editor_pane is not None:
        pane_id = str(editor_pane["pane_id"])
        if ed_name == "nvim":
            sock = find_nvim_socket(pids)
            if sock:
                expr = build_nvim_remote_expr(full_path, line_no)
                rc, _ = tui.run_cmd([ed_argv[0], "--server", sock, "--remote-expr", expr], timeout=3.0)
                if rc == 0:
                    tui.run_cmd(["tmux", "select-pane", "-t", pane_id], timeout=2.0)
                    return True
            # Fallback if nvim RPC socket could not be reached
            esc = _vim_ex_escape(full_path)
            ex_cmd = f":drop +{line_no} {esc}" if (line_no and line_no > 0) else f":drop {esc}"
            tui.run_cmd(["tmux", "select-pane", "-t", pane_id], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "Escape"], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "-l", ex_cmd], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "Enter"], timeout=2.0)
            return True

        if ed_name in ("vim", "vi"):
            esc = _vim_ex_escape(full_path)
            ex_cmd = f":e +{line_no} {esc}" if (line_no and line_no > 0) else f":e {esc}"
            tui.run_cmd(["tmux", "select-pane", "-t", pane_id], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "Escape"], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "-l", ex_cmd], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "Enter"], timeout=2.0)
            return True

        if ed_name in ("hx", "helix"):
            target_arg = f"{full_path}:{line_no}" if (line_no and line_no > 0) else full_path
            ex_cmd = f":open {shlex.quote(target_arg)}"
            tui.run_cmd(["tmux", "select-pane", "-t", pane_id], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "Escape"], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "-l", ex_cmd], timeout=2.0)
            tui.run_cmd(["tmux", "send-keys", "-t", pane_id, "Enter"], timeout=2.0)
            return True

    # No matching editor pane in current window -> split open a new pane in current window
    active_pane = next((p for p in panes if p.get("active")), panes[0] if panes else None)
    split_flag = choose_split_flag(active_pane)
    split_cmd = build_split_pane_command(repo_root, ed_argv, split_flag=split_flag, target_pane=pane_ref)
    rc, _ = tui.run_cmd(split_cmd, timeout=3.0)
    return rc == 0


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


def format_header(data: RepoSnapshot | dict[str, Any], width: int) -> str:
    """Format the top VCS summary line (accepts RepoSnapshot or legacy dict)."""
    if isinstance(data, RepoSnapshot):
        vcs = data.vcs
        meta = data.meta
        other_vcs = data.other_vcs
        wc_loading = data.wc_loading
        syncing_wc = data.syncing_wc
        wc_error = data.wc_error
    else:
        vcs = data.get("vcs")
        meta = data.get("meta") or {}
        other_vcs = data.get("other_vcs")
        wc_loading = False
        syncing_wc = False
        wc_error = ""

    if not vcs:
        return ""
    items: list[tuple[str, str]] = []

    if vcs == "git":
        items.append(("git", f"{CYAN}git{RESET}"))
        if wc_loading:
            items.append(("loading...", f"{DIM}loading...{RESET}"))
        else:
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
                for val, arrow, color in (
                    (int(meta.get("ahead") or 0), "↑", CYAN),
                    (int(meta.get("behind") or 0), "↓", YELLOW),
                )
                if val
            ]
            if ab_pairs:
                items.append((" ".join(p for p, _ in ab_pairs), " ".join(s for _, s in ab_pairs)))

            if meta.get("unborn"):
                items.append(("unborn", f"{DIM}unborn{RESET}"))

            any_changes = _append_counts(
                items,
                meta,
                (
                    ("conflicted", "conflicted", BOLD_RED),
                    ("staged", "staged", GREEN),
                    ("modified", "modified", YELLOW),
                    ("untracked", "untracked", DIM),
                ),
            )
            if not any_changes and not meta.get("unborn") and meta.get("parsed"):
                items.append(("clean", f"{GREEN}clean{RESET}"))
            elif wc_error and not meta.get("parsed"):
                items.append(("error", f"{RED}error{RESET}"))

    elif vcs == "jj":
        items.append(("jj", f"{CYAN}jj{RESET}"))
        if wc_loading:
            items.append(("loading...", f"{DIM}loading...{RESET}"))
        else:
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
                (
                    ("added", "added", GREEN),
                    ("modified", "modified", YELLOW),
                    ("deleted", "deleted", RED),
                    ("renamed", "renamed", CYAN),
                    ("copied", "copied", CYAN),
                ),
            )
            if not any_changes and meta.get("clean"):
                items.append(("clean", f"{GREEN}clean{RESET}"))
            elif wc_error and not meta.get("change_id"):
                items.append(("error", f"{RED}error{RESET}"))
            if syncing_wc:
                items.append(("syncing...", f"{DIM}syncing...{RESET}"))

    if other_vcs:
        hint = f"V: {other_vcs}"
        items.append((hint, f"{DIM}{hint}{RESET}"))

    return tui.join_summary_items(items, width)


def load_vcs_data(
    cwd: str | Path | None = None,
    *,
    prefer_vcs: str | None = None,
    commit_limit: int = DEFAULT_COMMIT_LIMIT,
    snapshot_wc: bool = True,
    jj_revset: str = "",
) -> RepoSnapshot:
    """Detect jj (preferred) or git in `cwd` and load a structured RepoSnapshot."""
    return vcs_lib.load_repo_snapshot(
        cwd,
        prefer_vcs=prefer_vcs,
        commit_limit=commit_limit,
        snapshot_wc=snapshot_wc,
        jj_revset=jj_revset,
    )


def format_non_tty_output(data: RepoSnapshot | dict[str, Any], width: int = 80) -> str:
    """Render formatted VCS status + commits output for non-interactive stdout fallback."""
    if isinstance(data, RepoSnapshot):
        if data.vcs is None:
            return f"Not a jj or git repo: {data.cwd}\n"
        sections = [
            {"title": "Status", "lines": data.status_lines},
            {"title": "Recent Commits", "lines": data.log_lines},
        ]
    else:
        if data.get("vcs") is None:
            return f"Not a jj or git repo: {data.get('cwd', '')}\n"
        sections = list(data.get("sections") or [])

    content_w = max(1, width - 2)
    out: list[str] = []
    hdr = format_header(data, width)
    if hdr:
        out.extend([hdr, ""])
    emitted = 0
    for sec in sections:
        title = str(sec.get("title") or "")
        raw_lines = list(sec.get("lines") or [])
        if emitted > 0:
            out.extend(["", ""])
        if title:
            out.append(format_divider(title, width))
        for raw in raw_lines:
            if not strip_ansi(raw).strip():
                out.append("")
            else:
                out.extend(f" {seg}" for seg in wrap_ansi_line(raw, content_w))
        emitted += 1
    return "\n".join(out) + "\n"


def _matches_terms(haystack: str, terms: list[str]) -> bool:
    if not terms:
        return True
    low = haystack.lower()
    return all(t in low for t in terms)


def _normalize_commit_graphs(commit: CommitEntry, *, filtered: bool = False) -> tuple[str, str]:
    """Return equal-width (line1_graph, line2_graph) prefixes for a 2-line commit entry."""
    if filtered:
        if commit.is_conflict:
            node = "×"
        elif commit.is_root:
            node = "◆"
        elif commit.is_working_copy:
            node = "●" if "●" in commit.graph else "@"
        elif commit.is_immutable:
            node = "◆"
        else:
            node = "○"
        return f"{node}  ", "   "

    g1 = commit.graph
    g2 = commit.graph_edge
    if g1 and not g1.endswith(" "):
        g1 += " "
    if g2 and not g2.endswith(" "):
        g2 += " "
    if not g2 and g1:
        g2 = " " * display_width(g1)
    gw = max(display_width(g1), display_width(g2))
    if display_width(g1) < gw:
        g1 += " " * (gw - display_width(g1))
    if display_width(g2) < gw:
        g2 += " " * (gw - display_width(g2))
    return g1, g2


def _downward_rail(graph_line: str, prev_graph_line: str = "") -> str:
    """Derive vertical `│` continuation rails beneath `graph_line` for expanded commit files.

    When `jj` draws a horizontal bridge (`─`) crossing over an existing live rail from
    `prev_graph_line` (e.g. `│ │ ○` above `├───╯`), that vertical rail is preserved too.
    """
    if not graph_line:
        return ""
    chars = list(graph_line)
    out = [" "] * len(chars)
    for i, ch in enumerate(chars):
        if ch in _DOWNWARD_GRAPH_CHARS:
            out[i] = "│"
        elif ch == "─" and i < len(prev_graph_line) and prev_graph_line[i] in _DOWNWARD_GRAPH_CHARS:
            out[i] = "│"
        elif ch in ("╲", "\\") and i + 1 < len(out):
            out[i + 1] = "│"
        elif ch in ("╱", "/") and i - 1 >= 0:
            out[i - 1] = "│"
    rail = "".join(out)
    if not rail.strip():
        return ""
    if not rail.endswith(" "):
        rail += " "
    return rail


def _colorize_graph(graph: str, *, use_rev: bool) -> str:
    """Apply semantic node colors and per-lane Solarized colors to a graph prefix."""
    if use_rev or not graph:
        return graph
    n = len(graph)
    spans: list[tuple[str, str]] = []

    def _lane_col(col_idx: int) -> str:
        return _LANE_COLORS[(col_idx // 2) % len(_LANE_COLORS)]

    def _push(color: str, text: str) -> None:
        if spans and spans[-1][0] == color:
            spans[-1] = (color, spans[-1][1] + text)
        else:
            spans.append((color, text))

    i = 0
    while i < n:
        ch = graph[i]
        if ch == " ":
            _push("", " ")
        elif ch in ("@", "●"):
            _push(BOLD_GREEN, ch)
        elif ch == "◆":
            _push(CYAN, ch)
        elif ch == "×":
            _push(BOLD_RED, ch)
        elif ch == "~":
            _push(DIM, ch)
        elif ch == "─":
            j = i + 1
            while j < n and graph[j] in ("─", "┼", "┬", "┴"):
                j += 1
            col = _lane_col(j) if (j < n and graph[j] in _RIGHT_CORNER_CHARS) else _lane_col(i)
            _push(col, ch)
        elif ch in _GRAPH_LINE_CHARS:
            _push(_lane_col(i), ch)
        else:
            _push(DIM, ch)
        i += 1

    return "".join(f"{col}{txt}{RESET}" if col else txt for col, txt in spans)


def _fit_commit_age_and_refs(
    commit: CommitEntry,
    avail: int,
    *,
    now: float | None = None,
) -> tuple[str, str]:
    """Choose (bookmark_text, age_text) fitting within `avail` columns on Line 1."""
    if avail <= 0:
        return "", ""
    compact_ref = _compact_refs(commit.refs)
    if commit.is_root or commit.timestamp is None:
        if compact_ref and avail >= 3:
            return truncate_plain(compact_ref, max(0, avail - 1)), ""
        return "", ""

    cands: list[str] = []
    for style in ("full", "short", "compact"):
        txt = format_relative_age(commit.timestamp, now=now, style=style)
        if txt and txt not in cands:
            cands.append(txt)

    if not compact_ref:
        for cand in cands:
            if display_width(cand) + 1 <= avail:
                return "", cand
        return "", ""

    ref_min = min(display_width(compact_ref), 6)
    for cand in cands:
        ref_budget = avail - display_width(cand) - 2
        if ref_budget >= ref_min:
            ref_txt = truncate_plain(compact_ref, min(display_width(compact_ref), ref_budget))
            return ref_txt, cand

    # Very narrow fallback: prioritize keeping the age legible, then any remaining ref space
    chosen_age = ""
    for cand in cands:
        if display_width(cand) + 1 <= avail:
            chosen_age = cand
            break
    if chosen_age:
        ref_budget = avail - display_width(chosen_age) - 2
        ref_txt = truncate_plain(compact_ref, ref_budget) if ref_budget >= 4 else ""
        return ref_txt, chosen_age
    if avail >= 3:
        return truncate_plain(compact_ref, avail - 1), ""
    return "", ""


def build_sidebar_rows(
    snapshot: RepoSnapshot,
    *,
    expanded_commits: set[str],
    commit_files_map: dict[str, list[FileChange] | None],
    filter_query: str = "",
) -> list[SidebarRow]:
    """Build the ordered visual rows for the left sidebar (headers + selectable items)."""
    if not snapshot.vcs:
        return []

    terms = filter_query.lower().split()
    rows: list[SidebarRow] = []

    # --- Working Copy section ---
    wc_rows: list[SidebarRow] = []
    changes = snapshot.changes
    if snapshot.wc_loading and not changes:
        if not terms:
            wc_rows.append(SidebarRow(kind="info", label="Loading changes..."))
    elif snapshot.wc_error and not changes:
        if not terms:
            wc_rows.append(SidebarRow(kind="info", label=f"({snapshot.wc_error})"))
    elif changes:
        if not terms or _matches_terms("all changes working copy diff", terms):
            wc_rows.append(
                SidebarRow(
                    kind="all_changes",
                    label=f"All changes ({len(changes)})",
                    selectable=True,
                    row_id="wc:all",
                )
            )
        if snapshot.vcs == "git":
            for sec_key, sec_title, sec_color in _GIT_GROUP_LABELS:
                grp = [
                    ch
                    for ch in changes
                    if ch.section == sec_key
                    and _matches_terms(f"{ch.path} {ch.old_path or ''} {ch.status} {sec_key} {sec_title}", terms)
                ]
                if not grp:
                    continue
                wc_rows.append(SidebarRow(kind="group", label=f"{sec_title} ({len(grp)})", group_color=sec_color))
                for ch in grp:
                    wc_rows.append(
                        SidebarRow(
                            kind="file",
                            selectable=True,
                            row_id=f"wc:{ch.section}:{ch.path}",
                            change=ch,
                        )
                    )
        else:
            for ch in changes:
                hay = f"{ch.path} {ch.old_path or ''} {ch.status} {'conflict' if ch.conflict else ''}"
                if not _matches_terms(hay, terms):
                    continue
                wc_rows.append(
                    SidebarRow(
                        kind="file",
                        selectable=True,
                        row_id=f"wc:{ch.section}:{ch.path}",
                        change=ch,
                    )
                )
    elif not terms:
        wc_rows.append(SidebarRow(kind="info", label="(working copy clean)"))

    if wc_rows:
        rows.append(SidebarRow(kind="section", label="Working Copy"))
        rows.extend(wc_rows)

    # --- Recent Commits / Changes section ---
    log_rows: list[SidebarRow] = []
    filtered_mode = bool(terms)
    for commit in snapshot.commits:
        age_hay = "" if commit.is_root else format_relative_age(commit.timestamp)
        c_hay = " ".join(
            p
            for p in (
                commit.display_id,
                commit.commit_id,
                commit.refs,
                commit.subject,
                age_hay,
                "conflict" if commit.is_conflict else "",
                "empty" if commit.is_empty else "",
                "root" if commit.is_root else "",
            )
            if p
        )
        c_match = _matches_terms(c_hay, terms)
        is_exp = commit.commit_id in expanded_commits
        g1, g2 = _normalize_commit_graphs(commit, filtered=filtered_mode)
        child_rail = "" if filtered_mode else _downward_rail(g2 or g1, g1 if g2 else "")
        child_rows: list[SidebarRow] = []
        if is_exp:
            cfiles = commit_files_map.get(commit.commit_id)
            if cfiles is None:
                if c_match:
                    child_rows.append(SidebarRow(kind="info", label="    Loading files...", graph_rail=child_rail))
            elif not cfiles:
                if c_match:
                    child_rows.append(SidebarRow(kind="info", label="    (no files)", graph_rail=child_rail))
            else:
                for cf in cfiles:
                    f_hay = f"{cf.path} {cf.old_path or ''} {cf.status} {commit.display_id} {commit.subject}"
                    if c_match or _matches_terms(f_hay, terms):
                        child_rows.append(
                            SidebarRow(
                                kind="commit_file",
                                selectable=True,
                                row_id=f"cf:{commit.commit_id}:{cf.path}",
                                change=cf,
                                parent_commit=commit,
                                graph_rail=child_rail,
                            )
                        )

        if c_match or child_rows:
            cid_row = f"commit:{commit.commit_id}"
            log_rows.append(
                SidebarRow(
                    kind="commit",
                    selectable=True,
                    row_id=cid_row,
                    commit=commit,
                    filtered=filtered_mode,
                )
            )
            log_rows.append(
                SidebarRow(
                    kind="commit_sub",
                    selectable=False,
                    row_id=cid_row,
                    commit=commit,
                    filtered=filtered_mode,
                )
            )
            log_rows.extend(child_rows)
            if not filtered_mode and commit.graph_trail:
                for trail in commit.graph_trail:
                    log_rows.append(SidebarRow(kind="graph_connector", label=trail, selectable=False))

    if not snapshot.commits and not terms:
        if snapshot.commits_loading:
            log_rows.append(SidebarRow(kind="info", label="Loading history..."))
        elif snapshot.commits_error:
            log_rows.append(SidebarRow(kind="info", label=f"({snapshot.commits_error})"))
        else:
            log_rows.append(SidebarRow(kind="info", label="(no commits yet)"))
    elif snapshot.commits_loading and not terms:
        log_rows.append(SidebarRow(kind="info", label="Loading more..."))
    elif snapshot.has_more_commits and not terms:
        log_rows.append(
            SidebarRow(
                kind="load_more",
                label=f"Load more... (+{COMMIT_PAGE_STEP})",
                selectable=True,
                row_id="log:more",
            )
        )

    if log_rows:
        if rows:
            rows.append(SidebarRow(kind="info", label=""))
        sec_title = "Recent Changes" if snapshot.vcs == "jj" else "Recent Commits"
        rows.append(SidebarRow(kind="section", label=sec_title))
        rows.extend(log_rows)

    return rows


def row_to_diff_target(snapshot: RepoSnapshot, row: SidebarRow | None) -> DiffTarget | None:
    """Convert a selected SidebarRow into a DiffTarget (or None for load_more/non-diff)."""
    if row is None or not snapshot.vcs:
        return None
    vcs = snapshot.vcs
    if row.kind == "all_changes":
        return DiffTarget(kind="all_changes", vcs=vcs, label=f"All changes ({len(snapshot.changes)})")
    if row.kind == "file" and row.change is not None:
        ch = row.change
        sec_tag = f" [{ch.section}]" if vcs == "git" and ch.section in ("staged", "unstaged", "untracked", "conflicted") else ""
        return DiffTarget(
            kind="file",
            vcs=vcs,
            path=ch.path,
            old_path=ch.old_path,
            section=ch.section,
            status=ch.status,
            conflict=ch.conflict,
            label=f"{ch.display_path}{sec_tag}",
        )
    if row.kind == "commit" and row.commit is not None:
        c = row.commit
        subj = f" {c.subject}" if c.subject else ""
        return DiffTarget(
            kind="commit",
            vcs=vcs,
            commit_id=c.commit_id,
            display_id=c.display_id,
            label=f"{c.display_id}{subj}",
        )
    if row.kind == "commit_file" and row.change is not None and row.parent_commit is not None:
        ch = row.change
        c = row.parent_commit
        return DiffTarget(
            kind="commit_file",
            vcs=vcs,
            path=ch.path,
            old_path=ch.old_path,
            commit_id=c.commit_id,
            display_id=c.display_id,
            status=ch.status,
            conflict=ch.conflict,
            label=f"{c.display_id} · {ch.display_path}",
        )
    return None


def compute_layout(
    width: int,
    height: int,
    *,
    zoomed: bool,
    narrow_screen: str,
) -> dict[str, Any]:
    """Compute pane dimensions and mode (wide split, zoomed diff, or narrow single-pane)."""
    width = max(20, width)
    height = max(5, height)
    header_rows = 2 if height >= 6 else 1
    pane_header_rows = 1
    footer_rows = 1
    body_rows = max(1, height - header_rows - pane_header_rows - footer_rows)
    is_narrow = width < NARROW_THRESHOLD

    if zoomed:
        return {
            "width": width,
            "height": height,
            "header_rows": header_rows,
            "pane_header_rows": pane_header_rows,
            "body_rows": body_rows,
            "footer_rows": footer_rows,
            "is_narrow": is_narrow,
            "zoomed": True,
            "show_sidebar": False,
            "show_diff": True,
            "sidebar_w": 0,
            "diff_w": width,
            "sep_col": -1,
        }

    if is_narrow:
        show_diff = narrow_screen == "diff"
        return {
            "width": width,
            "height": height,
            "header_rows": header_rows,
            "pane_header_rows": pane_header_rows,
            "body_rows": body_rows,
            "footer_rows": footer_rows,
            "is_narrow": True,
            "zoomed": False,
            "show_sidebar": not show_diff,
            "show_diff": show_diff,
            "sidebar_w": 0 if show_diff else width,
            "diff_w": width if show_diff else 0,
            "sep_col": -1,
        }

    sidebar_w = max(28, min(54, int(width * 0.35)))
    diff_w = max(20, width - sidebar_w - 1)
    return {
        "width": width,
        "height": height,
        "header_rows": header_rows,
        "pane_header_rows": pane_header_rows,
        "body_rows": body_rows,
        "footer_rows": footer_rows,
        "is_narrow": False,
        "zoomed": False,
        "show_sidebar": True,
        "show_diff": True,
        "sidebar_w": sidebar_w,
        "diff_w": diff_w,
        "sep_col": sidebar_w,
    }


def _truncate_path(path: str, max_width: int) -> str:
    """Truncate a file path while preserving its trailing filename (`.../dir/file.py`)."""
    if max_width <= 0:
        return ""
    if display_width(path) <= max_width:
        return path
    if " -> " in path:
        old_p, new_p = path.split(" -> ", 1)
        arrow = " -> "
        budget = max_width - display_width(arrow)
        if budget >= 8:
            left_b = budget // 2
            right_b = budget - left_b
            return f"{_truncate_path(old_p, left_b)}{arrow}{_truncate_path(new_p, right_b)}"
    if "/" not in path or max_width <= 5:
        return truncate_plain(path, max_width)
    # Keep as much of the trailing path as fits after "..."
    prefix = "..."
    avail = max_width - len(prefix)
    if avail <= 0:
        return truncate_plain(path, max_width)
    # Walk backwards keeping characters within avail; prefer snapping to a '/' boundary if basename fits
    parts = path.split("/")
    base = parts[-1]
    if display_width(base) + 1 <= avail:
        tail = base
        for seg in reversed(parts[:-1]):
            cand = f"{seg}/{tail}"
            if display_width(cand) + 1 <= avail:
                tail = cand
            else:
                break
        return f"{prefix}/{tail}"
    return truncate_plain(base, max_width)


def _compact_refs(refs: str) -> str:
    """Shorten noisy git decorations (e.g. `HEAD -> main, origin/main, origin/HEAD`) for the sidebar."""
    if not refs:
        return ""
    parts = [p.strip() for p in refs.split(",") if p.strip()]
    cleaned: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if p.endswith("/HEAD"):
            continue
        if p.startswith("HEAD -> "):
            p = p[len("HEAD -> ") :]
        elif p.startswith("tag: "):
            p = p[len("tag: ") :]
        # Skip `origin/<name>` if `<name>` is already shown
        if "/" in p and p.split("/", 1)[1] in seen:
            continue
        if p not in seen:
            seen.add(p)
            cleaned.append(p)
    return " ".join(cleaned[:2]) if cleaned else refs


def format_sidebar_row(
    row: SidebarRow,
    width: int,
    *,
    selected: bool,
    focused: bool,
    expanded: bool = False,
    now: float | None = None,
) -> str:
    """Render one left-sidebar row padded to exact `width` terminal columns."""
    if width <= 0:
        return ""
    if row.kind == "section":
        return tui.pad_ansi_line(format_divider(row.label, width), width)
    if row.kind == "group":
        txt = truncate_plain(f"  {row.label}", width)
        return tui.pad_ansi_line(f"{row.group_color}{txt}{RESET}", width)
    if row.kind == "graph_connector":
        return tui.pad_ansi_line(f"   {_colorize_graph(row.label, use_rev=False)}", width)
    if row.kind == "info":
        if not row.label:
            return " " * width
        if row.graph_rail:
            rail_s = _colorize_graph(row.graph_rail, use_rev=False)
            avail = max(1, width - 3 - display_width(row.graph_rail) - 2)
            txt = truncate_plain(row.label.strip(), avail)
            return tui.pad_ansi_line(f"   {rail_s}  {DIM}{txt}{RESET}", width)
        txt = truncate_plain(f"  {row.label}", width)
        return tui.pad_ansi_line(f"{DIM}{txt}{RESET}", width)

    cursor = "▸" if selected else " "
    use_rev = selected and focused
    use_subtle_sel = selected and not focused

    def paint(text: str, color: str) -> str:
        if use_rev or not color:
            return text
        return f"{color}{text}{RESET}"

    if row.kind == "all_changes":
        line = f" {cursor} {paint('≡', CYAN)} {paint(row.label, BOLD if not use_rev else '')}"
    elif row.kind == "load_more":
        line = f" {cursor} {paint(row.label, CYAN if not use_rev else '')}"
    elif row.kind == "file" and row.change is not None:
        ch = row.change
        scol = _STATUS_COLORS.get(ch.status, YELLOW)
        conf_mark = f" {paint('!', BOLD_RED)}" if ch.conflict else ""
        avail = max(4, width - 6 - (2 if ch.conflict else 0))
        path_txt = _truncate_path(ch.display_path, avail)
        line = f" {cursor} {paint(ch.status, scol)} {path_txt}{conf_mark}"
    elif row.kind == "commit_file" and row.change is not None:
        ch = row.change
        scol = _STATUS_COLORS.get(ch.status, YELLOW)
        conf_mark = f" {paint('!', BOLD_RED)}" if ch.conflict else ""
        if row.graph_rail:
            rail_s = _colorize_graph(row.graph_rail, use_rev=use_rev)
            avail = max(4, width - 3 - display_width(row.graph_rail) - 4 - (2 if ch.conflict else 0))
            path_txt = _truncate_path(ch.display_path, avail)
            line = f" {cursor} {rail_s}  {paint(ch.status, scol)} {path_txt}{conf_mark}"
        else:
            avail = max(4, width - 9 - (2 if ch.conflict else 0))
            path_txt = _truncate_path(ch.display_path, avail)
            line = f" {cursor}   {paint(ch.status, scol)} {path_txt}{conf_mark}"
    elif row.kind == "commit" and row.commit is not None:
        c = row.commit
        g1, _ = _normalize_commit_graphs(c, filtered=row.filtered)
        g_part = _colorize_graph(g1, use_rev=use_rev)
        id_col = BOLD_CYAN if c.is_working_copy else BLUE
        id_part = paint(c.display_id, id_col)
        conf_part = f" {paint('!', BOLD_RED)}" if c.is_conflict else ""
        left_w = 3 + display_width(g1) + display_width(c.display_id) + (2 if c.is_conflict else 0)
        avail = max(0, width - left_w - 1)
        ref_txt, age_txt = _fit_commit_age_and_refs(c, avail, now=now)
        ref_part = f" {paint(ref_txt, MAGENTA)}" if ref_txt else ""
        left_used = left_w + (display_width(ref_txt) + 1 if ref_txt else 0)
        if age_txt:
            gap = max(1, width - left_used - display_width(age_txt) - 1)
            age_part = f"{' ' * gap}{paint(age_txt, YELLOW)}"
        else:
            age_part = ""
        line = f" {cursor} {g_part}{id_part}{ref_part}{conf_part}{age_part}"
    elif row.kind == "commit_sub" and row.commit is not None:
        c = row.commit
        _, g2 = _normalize_commit_graphs(c, filtered=row.filtered)
        g_part = _colorize_graph(g2, use_rev=use_rev)
        if c.is_empty or c.is_root:
            chev_part = ""
            chev_w = 0
        else:
            chev = "▾" if expanded else "▸"
            chev_part = f"{paint(chev, DIM)} "
            chev_w = 2
        if c.is_root:
            subj_raw = "root()"
            subj_dim = True
        elif c.subject:
            subj_raw = c.subject
            subj_dim = False
        elif c.is_empty:
            subj_raw = "(empty)"
            subj_dim = True
        else:
            subj_raw = ""
            subj_dim = False
        prefix_w = 3 + display_width(g2) + chev_w
        subj_budget = max(0, width - prefix_w - 1)
        subj_part = ""
        if subj_raw and subj_budget >= 1:
            subj_clip = truncate_plain(subj_raw, subj_budget)
            subj_part = paint(subj_clip, DIM if subj_dim else "")
        line = f"   {g_part}{chev_part}{subj_part}"
    else:
        line = f" {cursor} {row.label}"

    padded = tui.pad_ansi_line(line, width)
    if use_rev:
        return f"{REVERSE}{strip_ansi(padded)}{RESET}"
    if use_subtle_sel:
        return f"{BOLD}{padded}{RESET}"
    return padded


def _format_pane_bar(title: str, width: int, *, active: bool, right_tag: str = "") -> str:
    """Format a compact 1-line pane header bar with active/inactive styling."""
    if width <= 0:
        return ""
    mark = "▸ " if active else "  "
    tag_part = f" {right_tag}" if right_tag else ""
    max_title = max(4, width - display_width(mark) - display_width(tag_part) - 2)
    t_clip = truncate_plain(title, max_title)
    left = f" {mark}{t_clip}"
    if tag_part:
        gap = max(1, width - display_width(left) - display_width(tag_part) - 1)
        if display_width(left) + gap + display_width(tag_part) + 1 <= width:
            if active:
                bar = f"{BOLD_CYAN}{left}{RESET}{' ' * gap}{DIM}{tag_part} {RESET}"
            else:
                bar = f"{DIM}{left}{' ' * gap}{tag_part} {RESET}"
            return tui.pad_ansi_line(bar, width)
    styled = f"{BOLD_CYAN}{left}{RESET}" if active else f"{DIM}{left}{RESET}"
    return tui.pad_ansi_line(styled, width)


class AsyncVcsLoader:
    """Background worker + cache for non-blocking VCS metadata, history, diff, and file loading."""

    def __init__(
        self,
        *,
        diff_fetcher: Callable[..., DiffPayload] = vcs_lib.fetch_diff,
        commit_files_fetcher: Callable[..., list[FileChange]] = vcs_lib.load_commit_files,
        jj_wc_fetcher: Callable[..., tuple[dict[str, Any], list[FileChange], list[str], str]] = vcs_lib.load_jj_working_copy,
        jj_log_fetcher: Callable[..., tuple[list[CommitEntry], bool, list[str], str]] = vcs_lib.load_jj_log,
        git_wc_fetcher: Callable[..., tuple[dict[str, Any], list[FileChange], list[str], str]] = vcs_lib.load_git_working_copy,
        git_log_fetcher: Callable[..., tuple[list[CommitEntry], bool, list[str], str]] = vcs_lib.load_git_log,
    ) -> None:
        self._diff_fetcher = diff_fetcher
        self._commit_files_fetcher = commit_files_fetcher
        self._jj_wc_fetcher = jj_wc_fetcher
        self._jj_log_fetcher = jj_log_fetcher
        self._git_wc_fetcher = git_wc_fetcher
        self._git_log_fetcher = git_log_fetcher
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._stop = threading.Event()
        self._generation = 0
        self._procs = tui.ProcessRegistry()

        self._diff_cache: dict[tuple[Any, ...], DiffPayload] = {}
        self._parsed_cache: dict[tuple[Any, ...], ParsedDiff] = {}
        self._files_cache: dict[tuple[int, str, str], list[FileChange]] = {}
        self._events: list[tuple[int, str, Any]] = []

        self._pending_diff: tuple[int, DiffTarget, int, str, bool, list[str], list[str]] | None = None
        self._pending_files: list[tuple[int, str, str, str]] = []

        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)

        self._thread = threading.Thread(target=self._worker_loop, name="vcs-popup-loader", daemon=True)
        self._thread.start()

    @property
    def wake_fd(self) -> int:
        return self._wake_r

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def wake(self) -> None:
        wfd = self._wake_w
        if wfd >= 0:
            try:
                os.write(wfd, b"1")
            except (BlockingIOError, OSError):
                pass

    def drain_wake(self) -> None:
        tui.drain_fd(self._wake_r)

    def _emit(self, gen: int, kind: str, payload: Any) -> None:
        if self._stop.is_set():
            return
        with self._lock:
            if gen != self._generation:
                return
            self._events.append((gen, kind, payload))
        self.wake()

    def pop_events(self) -> list[tuple[int, str, Any]]:
        """Drain queued async completion events for the main UI thread."""
        with self._lock:
            if not self._events:
                return []
            ev = self._events
            self._events = []
            return ev

    def invalidate(self) -> None:
        """Advance generation, discard cached/pending items, and cancel stale read-only procs."""
        with self._lock:
            self._generation += 1
            self._diff_cache.clear()
            self._parsed_cache.clear()
            self._files_cache.clear()
            self._events.clear()
            self._pending_diff = None
            self._pending_files.clear()
        self._procs.cancel_all(only_killable=True)

    def invalidate_wc_diffs(self, old_wc_commit_id: str = "") -> None:
        """Drop cached working-copy diffs (and old `@` commit diffs) after a background jj snapshot."""
        with self._lock:
            gen = self._generation
            for cache in (self._diff_cache, self._parsed_cache):
                stale_keys = [
                    k
                    for k in cache
                    if k[0] == gen
                    and (
                        k[1][1] in ("all_changes", "file")
                        or (old_wc_commit_id and k[1][1] in ("commit", "commit_file") and k[1][3] == old_wc_commit_id)
                    )
                ]
                for sk in stale_keys:
                    cache.pop(sk, None)
            if old_wc_commit_id:
                self._files_cache.pop((gen, "jj", old_wc_commit_id), None)

    def _spawn_task(self, name: str, fn: Callable[[], None]) -> None:
        t = threading.Thread(target=fn, name=name, daemon=True)
        t.start()

    def request_initial_load(
        self,
        vcs: str,
        repo_root: str,
        *,
        commit_limit: int,
        jj_revset: str = "",
        snapshot_wc_bg: bool = True,
    ) -> None:
        """Launch parallel non-blocking Phase-1 (+ Phase-2 jj snapshot) loading tasks."""
        gen = self.generation
        if vcs == "jj":
            def _run_wc_fast() -> None:
                try:
                    res = (
                        self._jj_wc_fetcher(repo_root, snapshot_wc=False, registry=self._procs)
                        if self._jj_wc_fetcher is vcs_lib.load_jj_working_copy
                        else self._jj_wc_fetcher(repo_root, snapshot_wc=False)
                    )
                except Exception as exc:
                    res = ({}, [], [], f"Failed to load jj working copy: {exc}")
                self._emit(gen, "wc_loaded", res)

            def _run_log() -> None:
                try:
                    res = (
                        self._jj_log_fetcher(repo_root, commit_limit=commit_limit, revset=jj_revset, registry=self._procs)
                        if self._jj_log_fetcher is vcs_lib.load_jj_log
                        else self._jj_log_fetcher(repo_root, commit_limit=commit_limit, revset=jj_revset)
                    )
                except Exception as exc:
                    res = ([], False, [], f"Failed to load jj history: {exc}")
                self._emit(gen, "log_loaded", (commit_limit, res))

            self._spawn_task("vcs-jj-wc-fast", _run_wc_fast)
            self._spawn_task("vcs-jj-log", _run_log)

            if snapshot_wc_bg:
                def _run_wc_sync() -> None:
                    try:
                        res = (
                            self._jj_wc_fetcher(repo_root, snapshot_wc=True, registry=self._procs)
                            if self._jj_wc_fetcher is vcs_lib.load_jj_working_copy
                            else self._jj_wc_fetcher(repo_root, snapshot_wc=True)
                        )
                    except Exception as exc:
                        res = ({}, [], [], f"Failed to snapshot jj working copy: {exc}")
                    self._emit(gen, "wc_synced", res)

                self._spawn_task("vcs-jj-wc-sync", _run_wc_sync)
        elif vcs == "git":
            def _run_git_wc() -> None:
                try:
                    res = (
                        self._git_wc_fetcher(repo_root, registry=self._procs)
                        if self._git_wc_fetcher is vcs_lib.load_git_working_copy
                        else self._git_wc_fetcher(repo_root)
                    )
                except Exception as exc:
                    res = ({}, [], [], f"Failed to load git status: {exc}")
                self._emit(gen, "wc_loaded", res)

            def _run_git_log() -> None:
                try:
                    res = (
                        self._git_log_fetcher(repo_root, commit_limit=commit_limit, has_head=True, registry=self._procs)
                        if self._git_log_fetcher is vcs_lib.load_git_log
                        else self._git_log_fetcher(repo_root, commit_limit=commit_limit, has_head=True)
                    )
                except Exception as exc:
                    res = ([], False, [], f"Failed to load git history: {exc}")
                self._emit(gen, "log_loaded", (commit_limit, res))

            self._spawn_task("vcs-git-wc", _run_git_wc)
            self._spawn_task("vcs-git-log", _run_git_log)

    def request_log_load(
        self,
        vcs: str,
        repo_root: str,
        *,
        commit_limit: int,
        jj_revset: str = "",
        is_load_more: bool = False,
        prev_count: int = 0,
    ) -> None:
        """Fetch only the commit log asynchronously (used by Load more... and post-sync log refresh)."""
        gen = self.generation
        ev_kind = "log_more_loaded" if is_load_more else "log_loaded"

        def _run() -> None:
            try:
                if vcs == "jj":
                    res = (
                        self._jj_log_fetcher(repo_root, commit_limit=commit_limit, revset=jj_revset, registry=self._procs)
                        if self._jj_log_fetcher is vcs_lib.load_jj_log
                        else self._jj_log_fetcher(repo_root, commit_limit=commit_limit, revset=jj_revset)
                    )
                else:
                    res = (
                        self._git_log_fetcher(repo_root, commit_limit=commit_limit, has_head=True, registry=self._procs)
                        if self._git_log_fetcher is vcs_lib.load_git_log
                        else self._git_log_fetcher(repo_root, commit_limit=commit_limit, has_head=True)
                    )
            except Exception as exc:
                res = ([], False, [], f"Failed to load history: {exc}")
            payload = (commit_limit, prev_count, res) if is_load_more else (commit_limit, res)
            self._emit(gen, ev_kind, payload)

        self._spawn_task("vcs-log-page", _run)

    def get_or_request_diff(
        self,
        target: DiffTarget,
        context: int,
        *,
        repo_root: str,
        has_head: bool,
        untracked_paths: list[str],
        conflict_paths: list[str],
    ) -> ParsedDiff | None:
        """Return cached ParsedDiff immediately, or schedule async fetch and return None."""
        with self._lock:
            gen = self._generation
            key = (gen, target.cache_key, context)
            cached = self._parsed_cache.get(key)
            if cached is not None:
                return cached
            self._pending_diff = (gen, target, context, repo_root, has_head, list(untracked_paths), list(conflict_paths))
        self._event.set()
        return None

    def get_or_request_commit_files(self, vcs: str, repo_root: str, commit_id: str) -> list[FileChange] | None:
        """Return cached commit file list immediately, or schedule async load."""
        with self._lock:
            gen = self._generation
            key = (gen, vcs, commit_id)
            if key in self._files_cache:
                return self._files_cache[key]
            req = (gen, vcs, repo_root, commit_id)
            if req not in self._pending_files:
                self._pending_files.append(req)
        self._event.set()
        return None

    def cached_commit_files_map(self, vcs: str) -> dict[str, list[FileChange] | None]:
        """Return map of commit_id -> cached FileChange list for current generation."""
        with self._lock:
            gen = self._generation
            return {cid: list(files) for (g, v, cid), files in self._files_cache.items() if g == gen and v == vcs}

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            self._event.wait()
            self._event.clear()
            while not self._stop.is_set():
                diff_job = None
                files_job = None
                with self._lock:
                    if self._pending_diff is not None:
                        diff_job = self._pending_diff
                        self._pending_diff = None
                    elif self._pending_files:
                        files_job = self._pending_files.pop(0)
                    else:
                        break

                if diff_job is not None:
                    gen, target, ctx, repo_root, has_head, untracked, conflicts = diff_job
                    key = (gen, target.cache_key, ctx)
                    with self._lock:
                        if gen != self._generation or key in self._parsed_cache:
                            continue
                    try:
                        extra_kw: dict[str, Any] = (
                            {"registry": self._procs} if self._diff_fetcher is vcs_lib.fetch_diff else {}
                        )
                        payload = self._diff_fetcher(
                            repo_root,
                            target,
                            context=ctx,
                            has_head=has_head,
                            untracked_paths=untracked,
                            conflict_paths=conflicts,
                            **extra_kw,
                        )
                        parsed = diff_lib.parse_unified_diff(
                            payload.raw,
                            is_plain_preview=payload.is_plain_preview,
                            truncated=payload.truncated,
                            notice=payload.notice,
                        )
                    except Exception as exc:
                        payload = DiffPayload(raw="", notice=f"Failed to load diff: {exc}")
                        parsed = ParsedDiff(notice=payload.notice)
                    if self._stop.is_set():
                        return
                    with self._lock:
                        if gen == self._generation:
                            self._diff_cache[key] = payload
                            self._parsed_cache[key] = parsed
                    self.wake()

                elif files_job is not None:
                    gen, vcs_name, repo_root, commit_id = files_job
                    fkey = (gen, vcs_name, commit_id)
                    with self._lock:
                        if gen != self._generation or fkey in self._files_cache:
                            continue
                    try:
                        if self._commit_files_fetcher is vcs_lib.load_commit_files:
                            files = self._commit_files_fetcher(vcs_name, repo_root, commit_id, registry=self._procs)
                        else:
                            files = self._commit_files_fetcher(vcs_name, repo_root, commit_id)
                    except Exception:
                        files = []
                    if self._stop.is_set():
                        return
                    with self._lock:
                        if gen == self._generation:
                            self._files_cache[fkey] = files
                    self.wake()

    def close(self) -> None:
        """Cancel in-flight read-only subprocesses and release pipes without blocking."""
        self._stop.set()
        self._event.set()
        self._procs.cancel_all(only_killable=True)
        self._thread.join(timeout=0.02)
        for attr in ("_wake_r", "_wake_w"):
            pfd = getattr(self, attr)
            if pfd >= 0:
                setattr(self, attr, -1)
                try:
                    os.close(pfd)
                except OSError:
                    pass


def _overlay_help_modal(frame: list[str], width: int, height: int) -> list[str]:
    """Overlay a centered box-drawing keybinding help sheet onto `frame`."""
    help_rows = [
        ("Navigation", ""),
        ("j / k / ↑ / ↓", "Move selection or scroll diff"),
        ("d / u  ·  Space / b", "Half-page / full-page scroll"),
        ("g / G", "Jump to top / bottom"),
        ("Tab / h / l", "Switch sidebar ↔ diff focus"),
        ("Enter", "Expand commit files / focus diff"),
        ("z", "Zoom diff pane full-screen"),
        ("", ""),
        ("Diff & Search", ""),
        ("s", "Toggle unified ↔ side-by-side"),
        ("w", "Toggle wrap ↔ horizontal scroll (H/L)"),
        ("] / [", "Next / previous hunk"),
        ("} / {", "Next / previous file"),
        ("+ / - / 0", "More / less / reset context (3)"),
        ("/  ·  n / N", "Filter sidebar or search diff"),
        ("", ""),
        ("Actions", ""),
        ("y", "Copy file path or commit/change ID"),
        ("e", "Open file in $EDITOR pane (or split)"),
        ("V", "Toggle jj ↔ git (colocated repos)"),
        ("r", "Refresh VCS state & clear cache"),
        ("? / Esc / q", "Close help / clear / close popup"),
    ]
    inner_w = min(max(36, width - 6), 62)
    box_w = inner_w + 2
    max_body = max(3, height - 4)
    shown = help_rows[:max_body]
    box_h = len(shown) + 2

    top_row = max(0, (height - box_h) // 2)
    left_col = max(0, (width - box_w) // 2)

    title = " Keybindings "
    rule_r = max(0, inner_w - 2 - display_width(title))
    box_lines: list[str] = [
        f"{CYAN}╭─{BOLD}{title}{RESET}{CYAN}{'─' * rule_r}╮{RESET}"
    ]
    key_col_w = min(21, inner_w // 2 - 1)
    desc_w = max(8, inner_w - key_col_w - 3)
    for k, desc in shown:
        if not k and not desc:
            content = " " * inner_w
        elif not desc:
            sec = truncate_plain(f" {k}", inner_w)
            content = tui.pad_ansi_line(f"{BOLD_YELLOW}{sec}{RESET}", inner_w)
        else:
            k_str = truncate_plain(k, key_col_w)
            d_str = truncate_plain(desc, desc_w)
            raw_c = f" {CYAN}{k_str:<{key_col_w}}{RESET} {d_str}"
            content = tui.pad_ansi_line(raw_c, inner_w)
        box_lines.append(f"{CYAN}│{RESET}{content}{CYAN}│{RESET}")
    box_lines.append(f"{CYAN}╰{'─' * inner_w}╯{RESET}")

    out = list(frame)
    for i, bl in enumerate(box_lines):
        r = top_row + i
        if 0 <= r < len(out):
            pad_l = " " * left_col
            pad_r = " " * max(0, width - left_col - box_w)
            out[r] = f"{pad_l}{bl}{pad_r}"
    return out


class VcsPopupState:
    """Interactive state machine for the VCS & diff popup (fully testable without a PTY)."""

    def __init__(
        self,
        snapshot: RepoSnapshot,
        loader: AsyncVcsLoader,
        *,
        cwd: str | Path | None = None,
        diff_mode: str = "unified",
        jj_revset: str = "",
        auto_load: bool = False,
        snapshot_loader: Callable[..., RepoSnapshot] = load_vcs_data,
        yank_fn: Callable[[str], tuple[bool, str]] = yank_text,
    ) -> None:
        self.cwd = cwd
        self.snapshot = snapshot
        self.loader = loader
        self.jj_revset = jj_revset
        self._snapshot_loader = snapshot_loader
        self._yank_fn = yank_fn

        self.focus = "sidebar"  # sidebar | diff
        self._focus_before_zoom = "sidebar"
        self.narrow_screen = "sidebar"  # sidebar | diff (used when width < NARROW_THRESHOLD)
        self.zoomed = False
        self.show_help = False

        self.diff_mode = "split" if diff_mode == "split" else "unified"
        self.wrap_diff = True
        self.hscroll = 0
        self.context_idx = 0  # index into CONTEXT_STEPS (0 -> 3 lines)

        self.sidebar_filter = ""
        self.diff_search = ""
        self.active_match_idx = -1
        self.input_mode: str | None = None  # None | 'sidebar_filter' | 'diff_search'

        self.expanded_commits: set[str] = set()
        self.selected_row_id = ""
        self.sidebar_scroll = 0
        self.diff_scroll = 0
        self._last_diff_key: tuple[Any, ...] | None = None
        self._wc_synced_gen = -1

        self.toast_msg = ""
        self.toast_until = 0.0
        self._last_click_row = -1
        self._last_click_time = 0.0

        self.should_quit = False
        self.open_request: OpenEditorRequest | None = None

        self._rows_cache: list[SidebarRow] = []
        self._last_rendered_diff: RenderedDiff | None = None
        self._last_target: DiffTarget | None = None
        self._select_default_row()
        if auto_load and self.snapshot.vcs and (self.snapshot.wc_loading or self.snapshot.commits_loading):
            self.loader.request_initial_load(
                self.snapshot.vcs,
                self.snapshot.repo_root,
                commit_limit=self.snapshot.commit_limit,
                jj_revset=self.jj_revset,
                snapshot_wc_bg=(self.snapshot.vcs == "jj"),
            )

    @property
    def context_lines(self) -> int:
        return CONTEXT_STEPS[self.context_idx]

    @property
    def context_label(self) -> str:
        return "full" if self.context_lines >= FULL_CONTEXT_LINES else str(self.context_lines)

    def _set_toast(self, msg: str) -> None:
        self.toast_msg = msg
        self.toast_until = time.monotonic() + TOAST_DURATION

    def _active_toast(self) -> str:
        if self.toast_msg and time.monotonic() <= self.toast_until:
            return self.toast_msg
        self.toast_msg = ""
        return ""

    def _rebuild_rows(self) -> list[SidebarRow]:
        files_map = self.loader.cached_commit_files_map(self.snapshot.vcs) if self.snapshot.vcs else {}
        rows = build_sidebar_rows(
            self.snapshot,
            expanded_commits=self.expanded_commits,
            commit_files_map=files_map,
            filter_query=self.sidebar_filter,
        )
        self._rows_cache = rows
        return rows

    def _selectable_indices(self, rows: list[SidebarRow]) -> list[int]:
        return [i for i, r in enumerate(rows) if r.selectable]

    def _current_row_index(self, rows: list[SidebarRow]) -> int:
        sel = self._selectable_indices(rows)
        if not sel:
            self.selected_row_id = ""
            return -1
        if self.selected_row_id:
            for i in sel:
                if rows[i].row_id == self.selected_row_id:
                    return i
        self.selected_row_id = rows[sel[0]].row_id
        return sel[0]

    def _select_default_row(self) -> None:
        rows = self._rebuild_rows()
        sel = self._selectable_indices(rows)
        self.selected_row_id = rows[sel[0]].row_id if sel else ""
        self.sidebar_scroll = 0
        self.diff_scroll = 0
        self.hscroll = 0

    def _select_row_by_index(self, rows: list[SidebarRow], row_idx: int) -> None:
        if 0 <= row_idx < len(rows) and rows[row_idx].selectable:
            new_id = rows[row_idx].row_id
            if new_id != self.selected_row_id:
                self.selected_row_id = new_id
                self.diff_scroll = 0
                self.hscroll = 0
                self.active_match_idx = -1

    def _move_sidebar(self, delta: int) -> None:
        rows = self._rebuild_rows()
        sel = self._selectable_indices(rows)
        if not sel:
            return
        cur = self._current_row_index(rows)
        pos = sel.index(cur) if cur in sel else 0
        nxt = max(0, min(len(sel) - 1, pos + delta))
        self._select_row_by_index(rows, sel[nxt])

    def _adjust_sidebar_scroll(self, cur_idx: int, total: int, body_rows: int) -> int:
        if total <= 0 or body_rows <= 0:
            self.sidebar_scroll = 0
            return 0
        if cur_idx >= 0:
            # Keep preceding section/group header visible when landing on first item of a section,
            # and keep both lines of a 2-line commit entry visible together.
            want_top = cur_idx
            if cur_idx > 0 and self._rows_cache[cur_idx - 1].kind in ("section", "group"):
                want_top = cur_idx - 1
            want_bottom = (
                cur_idx + 1
                if (cur_idx + 1 < total and self._rows_cache[cur_idx + 1].kind == "commit_sub")
                else cur_idx
            )
            if want_top < self.sidebar_scroll:
                self.sidebar_scroll = want_top
            elif want_bottom >= self.sidebar_scroll + body_rows:
                self.sidebar_scroll = want_bottom - body_rows + 1
        self.sidebar_scroll = max(0, min(self.sidebar_scroll, max(0, total - body_rows)))
        return self.sidebar_scroll

    def _patch_jj_wc_commit(self, meta: dict[str, Any]) -> bool:
        """Update the `@` commit entry in `snapshot.commits` in place when Phase-2 snapshot changes it.

        Returns True if `@`'s change_id shifted (meaning full log needs refresh).
        """
        new_cid = str(meta.get("change_id") or "")
        new_commit_id = str(meta.get("commit_id") or "")
        if not new_cid or not self.snapshot.commits:
            return False
        for i, c in enumerate(self.snapshot.commits):
            if not c.is_working_copy:
                continue
            if c.display_id != new_cid:
                return True
            updated = CommitEntry(
                commit_id=new_commit_id or c.commit_id,
                display_id=c.display_id,
                graph=c.graph,
                graph_edge=c.graph_edge,
                graph_trail=c.graph_trail,
                refs=str(meta.get("bookmarks") or ""),
                subject=str(meta.get("subject") if meta.get("subject") is not None else c.subject),
                timestamp=meta.get("timestamp") if meta.get("timestamp") is not None else c.timestamp,
                is_working_copy=True,
                is_conflict=bool(meta.get("conflict")),
                is_empty=bool(meta.get("empty")),
                is_root=c.is_root,
                is_immutable=c.is_immutable,
                raw_line=c.raw_line,
            )
            if updated != c:
                old_row_id = f"commit:{c.commit_id}"
                new_row_id = f"commit:{updated.commit_id}"
                self.snapshot.commits[i] = updated
                if self.selected_row_id == old_row_id:
                    self.selected_row_id = new_row_id
                if c.commit_id in self.expanded_commits:
                    self.expanded_commits.discard(c.commit_id)
                    if not updated.is_empty:
                        self.expanded_commits.add(updated.commit_id)
            return False
        return False

    def poll_events(self) -> None:
        """Apply completed async metadata/history/snapshot events on the main UI thread."""
        events = self.loader.pop_events()
        if not events:
            return
        cur_gen = self.loader.generation
        for gen, kind, payload in events:
            if gen != cur_gen:
                continue
            if kind == "wc_loaded":
                if self._wc_synced_gen == gen:
                    continue
                meta, changes, status_lines, wc_err = payload
                self.snapshot.meta = meta
                self.snapshot.changes = changes
                self.snapshot.status_lines = status_lines
                self.snapshot.wc_error = wc_err
                self.snapshot.wc_loading = False
                if self.snapshot.vcs == "git" and meta.get("unborn"):
                    self.snapshot.commits = []
                    self.snapshot.has_more_commits = False
                    self.snapshot.commits_error = ""
                    self.snapshot.commits_loading = False
                if not self.selected_row_id and changes:
                    self.selected_row_id = "wc:all"
            elif kind == "log_loaded":
                limit, (commits, has_more, log_lines, log_err) = payload
                self.snapshot.commit_limit = limit
                if self.snapshot.vcs == "git" and self.snapshot.meta.get("unborn"):
                    self.snapshot.commits = []
                    self.snapshot.has_more_commits = False
                    self.snapshot.log_lines = log_lines
                    self.snapshot.commits_error = ""
                else:
                    self.snapshot.commits = commits
                    self.snapshot.has_more_commits = has_more
                    self.snapshot.log_lines = log_lines
                    self.snapshot.commits_error = log_err
                self.snapshot.commits_loading = False
                if self._wc_synced_gen == gen and self.snapshot.vcs == "jj" and self.snapshot.meta:
                    self._patch_jj_wc_commit(self.snapshot.meta)
                if not self.selected_row_id and self.snapshot.commits and not self.snapshot.changes:
                    self.selected_row_id = f"commit:{self.snapshot.commits[0].commit_id}"
            elif kind == "wc_synced":
                meta, changes, status_lines, wc_err = payload
                self.snapshot.syncing_wc = False
                if wc_err and not self.snapshot.wc_loading and (self.snapshot.meta or self.snapshot.changes):
                    # Keep already-loaded Phase-1 data intact if background snapshot hit a transient error
                    continue
                old_meta = self.snapshot.meta
                old_changes = self.snapshot.changes
                old_commit_id = str(old_meta.get("commit_id") or "")
                was_loading = self.snapshot.wc_loading
                self._wc_synced_gen = gen
                self.snapshot.wc_loading = False
                self.snapshot.wc_error = wc_err
                changed = was_loading or (meta != old_meta) or (changes != old_changes)
                if changed:
                    self.snapshot.meta = meta
                    self.snapshot.changes = changes
                    self.snapshot.status_lines = status_lines
                    need_log = self._patch_jj_wc_commit(meta)
                    self.loader.invalidate_wc_diffs(old_commit_id)
                    if self._last_target is not None and (
                        self._last_target.kind in ("all_changes", "file")
                        or (old_commit_id and self._last_target.commit_id == old_commit_id)
                    ):
                        self._last_diff_key = None
                        self._last_rendered_diff = None
                    if not self.selected_row_id:
                        if changes:
                            self.selected_row_id = "wc:all"
                        elif self.snapshot.commits:
                            self.selected_row_id = f"commit:{self.snapshot.commits[0].commit_id}"
                    if need_log and self.snapshot.vcs == "jj":
                        self.loader.request_log_load(
                            "jj",
                            self.snapshot.repo_root,
                            commit_limit=self.snapshot.commit_limit,
                            jj_revset=self.jj_revset,
                            is_load_more=False,
                        )
            elif kind == "log_more_loaded":
                new_limit, prev_count, (commits, has_more, log_lines, log_err) = payload
                self.snapshot.commits_loading = False
                if log_err and not commits:
                    self._set_toast(log_err)
                    continue
                self.snapshot.commit_limit = new_limit
                self.snapshot.commits = commits
                self.snapshot.has_more_commits = has_more
                self.snapshot.log_lines = log_lines
                self.snapshot.commits_error = log_err
                if len(commits) > prev_count:
                    self.selected_row_id = f"commit:{commits[prev_count].commit_id}"
                    self.diff_scroll = 0
                    self.hscroll = 0

    def _reload_snapshot(self, *, prefer_vcs: str | None = None, commit_limit: int | None = None, snapshot_wc: bool = True) -> None:
        limit = commit_limit if commit_limit is not None else self.snapshot.commit_limit
        self.loader.invalidate()
        self._wc_synced_gen = -1
        target_vcs = prefer_vcs if prefer_vcs is not None else self.snapshot.vcs
        self.expanded_commits.clear()
        self._last_diff_key = None
        self._last_rendered_diff = None
        if self._snapshot_loader is not load_vcs_data:
            self.snapshot = self._snapshot_loader(
                self.cwd,
                prefer_vcs=target_vcs,
                commit_limit=limit,
                snapshot_wc=snapshot_wc,
            )
            return
        self.snapshot = vcs_lib.make_initial_snapshot(
            self.cwd,
            prefer_vcs=target_vcs,
            commit_limit=limit,
        )
        self.selected_row_id = ""
        self.sidebar_scroll = 0
        self.diff_scroll = 0
        self.hscroll = 0
        if self.snapshot.vcs:
            self.loader.request_initial_load(
                self.snapshot.vcs,
                self.snapshot.repo_root,
                commit_limit=limit,
                jj_revset=self.jj_revset,
                snapshot_wc_bg=(self.snapshot.vcs == "jj" and snapshot_wc),
            )

    def _toggle_commit_expand(self, commit: CommitEntry) -> None:
        if commit.is_empty or commit.is_root:
            return
        cid = commit.commit_id
        if cid in self.expanded_commits:
            self.expanded_commits.remove(cid)
        else:
            self.expanded_commits.add(cid)
            if self.snapshot.vcs:
                self.loader.get_or_request_commit_files(self.snapshot.vcs, self.snapshot.repo_root, cid)

    def _load_more_commits(self) -> None:
        if not self.snapshot.vcs or self.snapshot.commits_loading:
            return
        prev_count = len(self.snapshot.commits)
        new_limit = self.snapshot.commit_limit + COMMIT_PAGE_STEP
        if self._snapshot_loader is not load_vcs_data:
            self.snapshot = self._snapshot_loader(
                self.cwd,
                prefer_vcs=self.snapshot.vcs,
                commit_limit=new_limit,
                snapshot_wc=False,
            )
            if len(self.snapshot.commits) > prev_count:
                self.selected_row_id = f"commit:{self.snapshot.commits[prev_count].commit_id}"
                self.diff_scroll = 0
                self.hscroll = 0
            return
        self.snapshot.commits_loading = True
        self.loader.request_log_load(
            self.snapshot.vcs,
            self.snapshot.repo_root,
            commit_limit=new_limit,
            jj_revset=self.jj_revset,
            is_load_more=True,
            prev_count=prev_count,
        )

    def _get_diff_for_current(
        self,
        row: SidebarRow | None,
        diff_w: int,
    ) -> tuple[DiffTarget | None, RenderedDiff | None, bool]:
        """Return (target, rendered_diff_or_none, is_loading)."""
        target = row_to_diff_target(self.snapshot, row)
        self._last_target = target
        if target is None or diff_w <= 0:
            self._last_rendered_diff = None
            return target, None, False

        diff_key = (self.loader.generation, target.cache_key, self.context_lines)
        if diff_key != self._last_diff_key:
            self._last_diff_key = diff_key
            self.diff_scroll = 0
            self.hscroll = 0
            self.active_match_idx = -1

        untracked = [c.path for c in self.snapshot.changes if c.section == "untracked"]
        conflicts = [c.path for c in self.snapshot.changes if c.conflict]
        has_head = not bool(self.snapshot.meta.get("unborn"))
        parsed = self.loader.get_or_request_diff(
            target,
            self.context_lines,
            repo_root=self.snapshot.repo_root,
            has_head=has_head,
            untracked_paths=untracked,
            conflict_paths=conflicts,
        )
        if parsed is None:
            self._last_rendered_diff = None
            return target, None, True

        # Render first pass to locate match rows when search is active
        active_row = -1
        rendered = diff_lib.render_diff(
            parsed,
            diff_w,
            mode=self.diff_mode,
            wrap=self.wrap_diff,
            hscroll=self.hscroll,
            search_query=self.diff_search,
            active_match_row=-1,
        )
        if self.diff_search.strip() and rendered.match_rows:
            if not (0 <= self.active_match_idx < len(rendered.match_rows)):
                self.active_match_idx = 0
            active_row = rendered.match_rows[self.active_match_idx]
            rendered = diff_lib.render_diff(
                parsed,
                diff_w,
                mode=self.diff_mode,
                wrap=self.wrap_diff,
                hscroll=self.hscroll,
                search_query=self.diff_search,
                active_match_row=active_row,
            )
        else:
            self.active_match_idx = -1

        self._last_rendered_diff = rendered
        return target, rendered, False

    def _jump_anchor(self, anchors: list[int], direction: int) -> None:
        if not anchors:
            return
        cur = self.diff_scroll
        if direction > 0:
            for a in anchors:
                if a > cur:
                    self.diff_scroll = a
                    return
            self.diff_scroll = anchors[0]
        else:
            for a in reversed(anchors):
                if a < cur:
                    self.diff_scroll = a
                    return
            self.diff_scroll = anchors[-1]

    def _jump_search_match(self, direction: int, body_rows: int) -> None:
        rd = self._last_rendered_diff
        q = self.diff_search.strip().lower()
        if rd is None or not q:
            return
        matches = rd.match_rows if rd.match_rows else [i for i, pl in enumerate(rd.plain_lines) if q in pl.lower()]
        if not matches:
            return
        n = len(matches)
        if self.active_match_idx < 0:
            self.active_match_idx = 0 if direction > 0 else n - 1
        else:
            self.active_match_idx = (self.active_match_idx + direction) % n
        target_row = matches[self.active_match_idx]
        self.diff_scroll = max(0, target_row - max(1, body_rows // 4))

    def _do_yank(self, row: SidebarRow | None) -> None:
        if row is None:
            return
        text = ""
        if row.kind in ("file", "commit_file") and row.change is not None:
            text = row.change.path
        elif row.kind == "commit" and row.commit is not None:
            text = row.commit.display_id
        elif row.kind == "all_changes":
            if self.snapshot.vcs == "jj":
                text = str(self.snapshot.meta.get("change_id") or "@")
            else:
                text = str(self.snapshot.meta.get("branch") or self.snapshot.meta.get("oid", "")[:7] or "HEAD")
        if not text:
            self._set_toast("Nothing to copy")
            return
        _, msg = self._yank_fn(text)
        self._set_toast(msg)

    def _do_open_editor(self, row: SidebarRow | None) -> None:
        if not self.snapshot.vcs:
            return
        rel_path = ""
        line_no: int | None = None
        rd = self._last_rendered_diff

        if row is not None and row.kind in ("file", "commit_file") and row.change is not None:
            if row.change.status == "D":
                self._set_toast(f"Deleted file cannot be opened: {row.change.path}")
                return
            rel_path = row.change.path

        # Extract line number (and file path for multi-file diffs) from current diff viewport
        if rd is not None and rd.lines:
            start_r = max(0, min(self.diff_scroll, len(rd.lines) - 1))
            for idx in range(start_r, len(rd.lines)):
                if not rel_path and rd.file_paths[idx]:
                    rel_path = rd.file_paths[idx]
                if rd.line_numbers[idx] is not None and (not rel_path or rd.file_paths[idx] in ("", rel_path)):
                    line_no = rd.line_numbers[idx]
                    break
            if not rel_path:
                for p in rd.file_paths:
                    if p:
                        rel_path = p
                        break

        if not rel_path:
            self._set_toast("Select a file to open in $EDITOR")
            return
        ed_argv, _, err = build_editor_argv(self.snapshot.repo_root, rel_path, line_no)
        if ed_argv is None:
            self._set_toast(err)
            return
        self.open_request = OpenEditorRequest(repo_root=self.snapshot.repo_root, rel_path=rel_path, line_no=line_no)
        self.should_quit = True

    def _is_diff_active(self, layout: dict[str, Any]) -> bool:
        if layout["zoomed"]:
            return True
        if layout["is_narrow"]:
            return bool(layout["show_diff"])
        return self.focus == "diff"

    def _format_footer(
        self,
        width: int,
        layout: dict[str, Any],
        rendered: RenderedDiff | None,
        diff_total: int,
    ) -> str:
        if self.input_mode == "sidebar_filter":
            return tui.format_filter_footer(width, self.sidebar_filter, "Enter: done · Esc: clear")
        if self.input_mode == "diff_search":
            cnt = ""
            if rendered and self.diff_search.strip():
                cnt = f" ({self.active_match_idx + 1}/{len(rendered.match_rows)})" if rendered.match_rows else " (0 matches)"
            return tui.format_filter_footer(width, self.diff_search, f"Enter: jump{cnt} · Esc: clear")

        toast = self._active_toast()
        if toast:
            return f" {CYAN}{truncate_plain(toast, max(1, width - 2))}{RESET}"

        if not self.snapshot.vcs:
            left = " r: refresh · q/Esc: close"
            return f"{DIM}{truncate_plain(left, max(1, width - 1))}{RESET}"

        if self._is_diff_active(layout):
            if self.diff_search:
                m_info = (
                    f"{self.active_match_idx + 1}/{len(rendered.match_rows)}"
                    if (rendered and rendered.match_rows)
                    else "0"
                )
                left = f" /{self.diff_search} ({m_info}) · n/N: match · Esc: clear · ?: help"
            else:
                left = " j/k: scroll · ]/[: hunk · s: split · w: wrap · +/-: ctx · z: zoom · y/e: copy/edit · ?: help"
        else:
            if self.sidebar_filter:
                left = f" filter: {self.sidebar_filter} · Esc: clear · Enter: open · ?: help"
            else:
                left = " j/k: move · Enter: expand/diff · Tab: diff · /: filter · s: split · z: zoom · y/e: copy/edit · ?: help"

        pos = ""
        if layout["show_diff"] and diff_total > layout["body_rows"] > 0:
            top = min(diff_total, self.diff_scroll + 1)
            bot = min(diff_total, self.diff_scroll + layout["body_rows"])
            pos = f"{top}-{bot}/{diff_total}"

        if pos:
            pos_w = display_width(pos)
            max_left = width - pos_w - 3
            if max_left >= 12:
                left_c = truncate_plain(left, max_left)
                gap = max(2, width - display_width(left_c) - pos_w - 1)
                return f"{DIM}{left_c}{' ' * gap}{pos} {RESET}"
        return f"{DIM}{truncate_plain(left, max(1, width - 1))}{RESET}"

    def render(self, width: int, height: int) -> list[str]:
        """Render the complete screen as exactly `height` lines."""
        self.poll_events()
        layout = compute_layout(width, height, zoomed=self.zoomed, narrow_screen=self.narrow_screen)
        w = layout["width"]
        h = layout["height"]
        body_rows = layout["body_rows"]

        lines: list[str] = [format_header(self.snapshot, w)]
        if layout["header_rows"] == 2:
            lines.append("")

        if not self.snapshot.vcs:
            target_end = h - layout["footer_rows"]
            tui.append_centered_message(
                lines,
                f"Not a jj or git repo: {self.snapshot.cwd}",
                w,
                target_end,
                target_end - len(lines),
            )
            lines.append(self._format_footer(w, layout, None, 0))
            return lines[:h]

        rows = self._rebuild_rows()
        cur_idx = self._current_row_index(rows)
        cur_row = rows[cur_idx] if 0 <= cur_idx < len(rows) else None
        self._adjust_sidebar_scroll(cur_idx, len(rows), body_rows)

        # Resolve diff pane content if visible (or if wide split)
        diff_w = layout["diff_w"]
        target, rendered, is_loading = self._get_diff_for_current(cur_row, diff_w)
        diff_lines = rendered.lines if rendered is not None else []
        diff_total = len(diff_lines)
        self.diff_scroll = max(0, min(self.diff_scroll, max(0, diff_total - body_rows)))

        # Pane header bar
        diff_active = self._is_diff_active(layout)
        sidebar_active = not diff_active
        sb_tag = f"/{self.sidebar_filter}" if self.sidebar_filter else ""
        sb_bar = _format_pane_bar("Files & Commits", layout["sidebar_w"], active=sidebar_active, right_tag=sb_tag)

        diff_title = target.label if target is not None else "Diff"
        badges: list[str] = []
        if layout["zoomed"]:
            badges.append("ZOOM")
        eff_mode = rendered.effective_mode if rendered is not None else self.diff_mode
        badges.append("split" if eff_mode == "split" else ("wrap" if self.wrap_diff else "nowrap"))
        badges.append(f"ctx {self.context_label}")
        if self.hscroll > 0 and (eff_mode == "split" or not self.wrap_diff):
            badges.append(f"col+{self.hscroll}")
        diff_bar = _format_pane_bar(diff_title, diff_w, active=diff_active, right_tag=" · ".join(badges))

        sep = f"{DIM}│{RESET}"
        if layout["show_sidebar"] and layout["show_diff"]:
            lines.append(sb_bar + sep + diff_bar)
        elif layout["show_sidebar"]:
            lines.append(sb_bar)
        else:
            lines.append(diff_bar)

        # Build sidebar viewport lines
        sb_view: list[str] = []
        if layout["show_sidebar"]:
            sb_w = layout["sidebar_w"]
            if not rows and self.sidebar_filter:
                tui.append_centered_message(sb_view, f"No match for '{self.sidebar_filter}'", sb_w, body_rows, body_rows)
                sb_view = [tui.pad_ansi_line(ln, sb_w) for ln in sb_view]
            else:
                frame_now = time.time()
                for i in range(self.sidebar_scroll, min(len(rows), self.sidebar_scroll + body_rows)):
                    r = rows[i]
                    is_selected = (i == cur_idx) or (
                        r.kind == "commit_sub" and cur_row is not None and r.row_id == cur_row.row_id
                    )
                    is_exp = (
                        r.kind in ("commit", "commit_sub")
                        and r.commit is not None
                        and r.commit.commit_id in self.expanded_commits
                    )
                    sb_view.append(
                        format_sidebar_row(
                            r,
                            sb_w,
                            selected=is_selected,
                            focused=sidebar_active,
                            expanded=is_exp,
                            now=frame_now,
                        )
                    )
                while len(sb_view) < body_rows:
                    sb_view.append(" " * sb_w)

        # Build diff viewport lines
        df_view: list[str] = []
        if layout["show_diff"]:
            if target is None:
                if self.snapshot.wc_loading or (self.snapshot.commits_loading and not self.snapshot.commits):
                    msg = "Loading..."
                elif cur_row and cur_row.kind == "load_more":
                    msg = "Press Enter to load more commits."
                else:
                    msg = "Select a file or commit to view diff."
                tui.append_centered_message(df_view, msg, diff_w, body_rows, body_rows)
            elif is_loading:
                tui.append_centered_message(df_view, "Loading diff...", diff_w, body_rows, body_rows)
            elif not diff_lines:
                tui.append_centered_message(df_view, "No diff output.", diff_w, body_rows, body_rows)
            else:
                chunk = diff_lines[self.diff_scroll : self.diff_scroll + body_rows]
                df_view.extend(tui.clip_ansi_line(ln, diff_w) for ln in chunk)
                while len(df_view) < body_rows:
                    df_view.append("")

        # Compose body rows
        if layout["show_sidebar"] and layout["show_diff"]:
            for i in range(body_rows):
                lines.append(sb_view[i] + sep + df_view[i])
        elif layout["show_sidebar"]:
            lines.extend(sb_view[:body_rows])
        else:
            lines.extend(df_view[:body_rows])

        lines.append(self._format_footer(w, layout, rendered, diff_total))
        frame = lines[:h]
        if self.show_help:
            frame = _overlay_help_modal(frame, w, h)
        return frame

    def handle_mouse(self, btn: int, col: int, row_s: int, kind: str, width: int, height: int) -> None:
        """Process an SGR mouse event (scroll wheel on hovered pane, click to select/focus)."""
        self.poll_events()
        if kind != "M" or not self.snapshot.vcs:
            return
        if self.show_help:
            self.show_help = False
            return
        layout = compute_layout(width, height, zoomed=self.zoomed, narrow_screen=self.narrow_screen)
        body_start_1 = layout["header_rows"] + layout["pane_header_rows"] + 1  # 1-based terminal row
        in_sidebar = layout["show_sidebar"] and (not layout["show_diff"] or col <= layout["sidebar_w"])

        if btn == 64:  # wheel up
            if in_sidebar:
                self._move_sidebar(-1)
            else:
                self.diff_scroll = max(0, self.diff_scroll - WHEEL_LINES)
            return
        if btn == 65:  # wheel down
            if in_sidebar:
                self._move_sidebar(1)
            else:
                self.diff_scroll += WHEEL_LINES
            return

        if btn == 0:  # left click
            if in_sidebar:
                self.focus = "sidebar"
                clicked_offset = row_s - body_start_1
                rows = self._rebuild_rows()
                if 0 <= clicked_offset < layout["body_rows"]:
                    idx = self.sidebar_scroll + clicked_offset
                    if 0 <= idx < len(rows) and rows[idx].kind == "commit_sub" and idx > 0 and rows[idx - 1].selectable:
                        idx -= 1
                    if 0 <= idx < len(rows) and rows[idx].selectable:
                        now = time.monotonic()
                        is_dbl = idx == self._last_click_row and (now - self._last_click_time) <= DOUBLE_CLICK_WINDOW
                        was_selected = rows[idx].row_id == self.selected_row_id
                        self._select_row_by_index(rows, idx)
                        self._last_click_row = idx
                        self._last_click_time = now
                        r = rows[idx]
                        if r.kind == "load_more":
                            self._load_more_commits()
                        elif r.kind == "commit" and r.commit is not None and (is_dbl or was_selected):
                            self._toggle_commit_expand(r.commit)
                        elif is_dbl and r.kind in ("file", "commit_file", "all_changes"):
                            self.focus = "diff"
                            if layout["is_narrow"]:
                                self.narrow_screen = "diff"
            elif layout["show_diff"]:
                self.focus = "diff"

    def handle_key(self, key: str, width: int, height: int) -> None:
        """Process one decoded keypress."""
        self.poll_events()
        self.toast_msg = ""
        if key == "\x03":
            self.should_quit = True
            return

        if self.show_help:
            self.show_help = False
            return

        layout = compute_layout(width, height, zoomed=self.zoomed, narrow_screen=self.narrow_screen)
        body_rows = layout["body_rows"]

        # Active `/` input modes
        if self.input_mode == "sidebar_filter":
            action, self.sidebar_filter, delta = tui.handle_filter_key(key, self.sidebar_filter)
            if action == "exit_clear":
                self.input_mode = None
                self.sidebar_scroll = 0
            elif action == "confirm":
                self.input_mode = None
            elif action == "edit":
                self.sidebar_scroll = 0
            elif action == "move":
                self._move_sidebar(delta)
            return

        if self.input_mode == "diff_search":
            action, self.diff_search, delta = tui.handle_filter_key(key, self.diff_search)
            if action == "exit_clear":
                self.input_mode = None
                self.active_match_idx = -1
            elif action == "confirm":
                self.input_mode = None
                if self.diff_search.strip():
                    self._jump_search_match(1, body_rows)
            elif action == "edit":
                self.active_match_idx = -1
            elif action == "move":
                self._jump_search_match(delta, body_rows)
            return

        # Global quit / help / refresh
        if key == "q":
            self.should_quit = True
            return
        if key == "?":
            self.show_help = True
            return
        if key == "r":
            self._reload_snapshot(snapshot_wc=True)
            self._set_toast("Refreshed")
            return

        if not self.snapshot.vcs:
            if key == "\x1b":
                self.should_quit = True
            return

        # Colocated repo toggle
        if key == "V":
            other = self.snapshot.other_vcs
            if other:
                self._reload_snapshot(prefer_vcs=other, snapshot_wc=(other == "jj"))
                self._select_default_row()
                self._set_toast(f"Switched to {other}")
            else:
                self._set_toast("Not a colocated jj + git repo")
            return

        rows = self._rebuild_rows()
        cur_idx = self._current_row_index(rows)
        cur_row = rows[cur_idx] if 0 <= cur_idx < len(rows) else None

        # Effective active pane
        in_diff = self._is_diff_active(layout)

        # Esc cascades cleanly: clear search/filter -> unzoom/leave narrow diff -> close popup
        if key == "\x1b":
            if in_diff and self.diff_search:
                self.diff_search = ""
                self.active_match_idx = -1
            elif not in_diff and self.sidebar_filter:
                self.sidebar_filter = ""
                self.sidebar_scroll = 0
            elif self.zoomed:
                self.zoomed = False
                self.focus = self._focus_before_zoom
            elif layout["is_narrow"] and self.narrow_screen == "diff":
                self.narrow_screen = "sidebar"
                self.focus = "sidebar"
            elif self.diff_search:
                self.diff_search = ""
                self.active_match_idx = -1
            elif self.sidebar_filter:
                self.sidebar_filter = ""
                self.sidebar_scroll = 0
            else:
                self.should_quit = True
            return

        # Safe utilities (work from either pane)
        if key == "y":
            self._do_yank(cur_row)
            return
        if key == "e":
            self._do_open_editor(cur_row)
            return

        # Global diff display controls (work from either pane for instant ergonomics)
        if key == "z":
            if not self.zoomed:
                self._focus_before_zoom = self.focus
                self.zoomed = True
                self.focus = "diff"
            else:
                self.zoomed = False
                self.focus = self._focus_before_zoom
            return
        if key == "s":
            self.diff_mode = "unified" if self.diff_mode == "split" else "split"
            self.hscroll = 0
            if self.diff_mode == "split" and layout["diff_w"] < diff_lib.MIN_SPLIT_DIFF_WIDTH and not layout["zoomed"]:
                self._set_toast("Split view needs wider pane (press z to zoom)")
            return
        if key == "w":
            self.wrap_diff = not self.wrap_diff
            self.hscroll = 0
            return
        if key in ("+", "="):
            if self.context_idx < len(CONTEXT_STEPS) - 1:
                self.context_idx += 1
                self._set_toast(f"Context: {self.context_label}")
            return
        if key == "-":
            if self.context_idx > 0:
                self.context_idx -= 1
                self._set_toast(f"Context: {self.context_label}")
            return
        if key == "0":
            if self.context_idx != 0:
                self.context_idx = 0
                self._set_toast("Context: 3")
            return
        if key == "]":
            if self._last_rendered_diff:
                self._jump_anchor(self._last_rendered_diff.hunk_anchors, 1)
            return
        if key == "[":
            if self._last_rendered_diff:
                self._jump_anchor(self._last_rendered_diff.hunk_anchors, -1)
            return
        if key == "}":
            if self._last_rendered_diff:
                self._jump_anchor(self._last_rendered_diff.file_anchors, 1)
            return
        if key == "{":
            if self._last_rendered_diff:
                self._jump_anchor(self._last_rendered_diff.file_anchors, -1)
            return

        # Focus switching
        if key == "\t":
            if layout["zoomed"]:
                self.zoomed = False
                self.focus = "sidebar"
            elif layout["is_narrow"]:
                self.narrow_screen = "sidebar" if self.narrow_screen == "diff" else "diff"
                self.focus = self.narrow_screen
            else:
                self.focus = "diff" if self.focus == "sidebar" else "sidebar"
            return

        # Pane-aware `/`
        if key == "/":
            self.input_mode = "diff_search" if in_diff else "sidebar_filter"
            return

        if not in_diff:
            # --- Sidebar-focused keys ---
            if key in ("j", "\x1b[B", "\x1bOB", "\x0e"):
                self._move_sidebar(1)
            elif key in ("k", "\x1b[A", "\x1bOA", "\x10"):
                self._move_sidebar(-1)
            elif key in ("d", "\x04"):
                self._move_sidebar(max(1, body_rows // 2))
            elif key in ("u", "\x15"):
                self._move_sidebar(-max(1, body_rows // 2))
            elif key in (" ", "\x1b[6~", "\x06"):
                self._move_sidebar(max(1, body_rows - 1))
            elif key in ("b", "\x1b[5~", "\x02"):
                self._move_sidebar(-max(1, body_rows - 1))
            elif key in ("g", "\x1b[H", "\x1bOH"):
                sel = self._selectable_indices(rows)
                if sel:
                    self._select_row_by_index(rows, sel[0])
            elif key in ("G", "\x1b[F", "\x1bOF"):
                sel = self._selectable_indices(rows)
                if sel:
                    self._select_row_by_index(rows, sel[-1])
            elif key in ("l", "\x1b[C", "\x1bOC"):
                self.focus = "diff"
                if layout["is_narrow"]:
                    self.narrow_screen = "diff"
            elif key in ("\r", "\n"):
                if cur_row is None:
                    return
                if cur_row.kind == "load_more":
                    self._load_more_commits()
                elif cur_row.kind == "commit" and cur_row.commit is not None:
                    if cur_row.commit.is_empty or cur_row.commit.is_root:
                        self.focus = "diff"
                        if layout["is_narrow"]:
                            self.narrow_screen = "diff"
                    else:
                        self._toggle_commit_expand(cur_row.commit)
                else:
                    self.focus = "diff"
                    if layout["is_narrow"]:
                        self.narrow_screen = "diff"
        else:
            # --- Diff-focused keys ---
            total = len(self._last_rendered_diff.lines) if self._last_rendered_diff else 0
            can_hscroll = self.diff_mode == "split" or not self.wrap_diff
            if key in ("j", "\x1b[B", "\x1bOB", "\x0e"):
                self.diff_scroll += 1
            elif key in ("k", "\x1b[A", "\x1bOA", "\x10"):
                self.diff_scroll = max(0, self.diff_scroll - 1)
            elif key in ("d", "\x04"):
                self.diff_scroll += max(1, body_rows // 2)
            elif key in ("u", "\x15"):
                self.diff_scroll = max(0, self.diff_scroll - max(1, body_rows // 2))
            elif key in (" ", "\x1b[6~", "\x06"):
                self.diff_scroll += max(1, body_rows - 1)
            elif key in ("b", "\x1b[5~", "\x02"):
                self.diff_scroll = max(0, self.diff_scroll - max(1, body_rows - 1))
            elif key in ("g", "\x1b[H", "\x1bOH"):
                self.diff_scroll = 0
            elif key in ("G", "\x1b[F", "\x1bOF"):
                self.diff_scroll = max(0, total - body_rows)
            elif key in ("H", "\x1b[D", "\x1bOD"):
                if can_hscroll and self.hscroll > 0:
                    self.hscroll = max(0, self.hscroll - HSCROLL_STEP)
                elif key == "\x1b[D" or key == "\x1bOD":
                    if not layout["zoomed"]:
                        self.focus = "sidebar"
                        if layout["is_narrow"]:
                            self.narrow_screen = "sidebar"
            elif key in ("L", "\x1b[C", "\x1bOC"):
                if can_hscroll:
                    self.hscroll += HSCROLL_STEP
            elif key == "h":
                if self.zoomed:
                    self.zoomed = False
                self.focus = "sidebar"
                if layout["is_narrow"]:
                    self.narrow_screen = "sidebar"
            elif key == "n":
                if self.diff_search.strip():
                    self._jump_search_match(1, body_rows)
                elif self._last_rendered_diff:
                    self._jump_anchor(self._last_rendered_diff.hunk_anchors, 1)
            elif key == "N":
                if self.diff_search.strip():
                    self._jump_search_match(-1, body_rows)
                elif self._last_rendered_diff:
                    self._jump_anchor(self._last_rendered_diff.hunk_anchors, -1)


def run_tui(cwd: str | Path | None = None) -> int:
    """Run the interactive VCS popup event loop (or plain output if non-TTY)."""
    diff_mode, jj_revset = read_popup_options()
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        snapshot = load_vcs_data(cwd, jj_revset=jj_revset)
        cols, _ = tui.terminal_size()
        sys.stdout.write(format_non_tty_output(snapshot, width=max(40, cols)))
        sys.stdout.flush()
        return 0

    snapshot = vcs_lib.make_initial_snapshot(cwd)
    loader = AsyncVcsLoader()
    state = VcsPopupState(
        snapshot,
        loader,
        cwd=cwd,
        diff_mode=diff_mode,
        jj_revset=jj_revset,
        auto_load=True,
    )

    try:
        with tui.TerminalSession(sys.stdin.fileno()) as term:
            while not state.should_quit:
                cols, rows = tui.terminal_size()
                term.draw(state.render(cols, rows))

                key = term.wait_key(extra_fd=loader.wake_fd, on_extra=loader.drain_wake)
                if key is None:
                    continue
                mouse = tui.parse_sgr_mouse(key)
                if mouse:
                    btn, col, row_s, kind = mouse
                    state.handle_mouse(btn, col, row_s, kind, cols, rows)
                else:
                    state.handle_key(key, cols, rows)
    finally:
        loader.close()

    if state.open_request is not None:
        open_file_in_editor(
            state.open_request.repo_root,
            state.open_request.rel_path,
            state.open_request.line_no,
        )

    return 0


if __name__ == "__main__":
    sys.exit(run_tui())
