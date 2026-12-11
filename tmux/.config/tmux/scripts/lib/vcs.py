"""Read-only git and jj VCS backend for tmux VCS popup (C-a g).

Zero external dependencies (Python 3.7+ stdlib only). Provides fast zero-fork
repo detection (including colocated .jj + .git repos and CitC workspaces),
single-call working-copy changes, paginated commit/change history, per-commit
file listing, and unified diff fetching with safe size/binary caps.

JJ snapshotting contract:
- Fast initial open runs `--ignore-working-copy` queries in parallel for instant
  display, while a background Phase-2 `@` query snapshots the working copy once
  and reconciles only if edits changed (manual `r` also snapshots once).
- All subsequent log, commit-file, diff, and show queries pass
  `--ignore-working-copy` so browsing is instant and never contends for the
  jj workspace lock.
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lib import tui

CMD_TIMEOUT = 15.0
DIFF_TIMEOUT = 20.0
DEFAULT_COMMIT_LIMIT = 15
COMMIT_PAGE_STEP = 15
MAX_DIFF_BYTES = 512 * 1024
MAX_DIFF_LINES = 8000
MAX_UNTRACKED_BYTES = 256 * 1024
MAX_UNTRACKED_LINES = 2000
MAX_ALL_UNTRACKED_FILES = 20
FULL_CONTEXT_LINES = 999999

_SEP = "\x1f"
_SUB_SEP = "\x02"
_JJ_WC_RE = re.compile(r"^Working copy\s+\(@\)\s*:\s*(\S+)\s+(\S+)(?:\s+([^|]+?)\s*\|)?")
_JJ_CHANGE_RE = re.compile(r"^([MADRC])\s+(.+)$")
_JJ_CONFLICT_LINE_RE = re.compile(r"^(.+?)\s+\d+-sided conflict\b")
_JJ_BRACE_RENAME_RE = re.compile(r"^(.*)\{([^{}]*)\s+=>\s+([^{}]*)\}(.*)$")

_JJ_LOG_TEMPLATE = (
    '"\\x1f" ++ change_id.short(8) ++ "\\x1f" ++ commit_id.short(12) ++ "\\x1f" ++ '
    'if(current_working_copy, "1", "0") ++ "\\x1f" ++ '
    'if(conflict, "1", "0") ++ "\\x1f" ++ '
    'if(empty, "1", "0") ++ "\\x1f" ++ '
    'if(root, "1", "0") ++ "\\x1f" ++ '
    'if(immutable, "1", "0") ++ "\\x1f" ++ '
    'committer.timestamp().format("%s") ++ "\\x1f" ++ '
    'bookmarks.join(" ") ++ "\\x1f" ++ '
    'description.first_line() ++ "\\n\\x02\\n"'
)

_JJ_FILES_TEMPLATE = (
    'self.diff().files().map(|f| "F\\x1f" ++ f.status_char() ++ "\\x1f" ++ '
    'f.source().path() ++ "\\x1f" ++ f.target().path() ++ "\\n").join("") ++ '
    'conflicted_files.map(|f| "C\\x1f" ++ f.path() ++ "\\n").join("")'
)

_JJ_WC_TEMPLATE = (
    '"M\\x1f" ++ change_id.short(8) ++ "\\x1f" ++ commit_id.short(12) ++ "\\x1f" ++ '
    'if(conflict, "1", "0") ++ "\\x1f" ++ if(empty, "1", "0") ++ "\\x1f" ++ '
    'committer.timestamp().format("%s") ++ "\\x1f" ++ '
    'bookmarks.join(" ") ++ "\\x1f" ++ description.first_line() ++ "\\n" ++ '
    + _JJ_FILES_TEMPLATE
)


@dataclass(frozen=True)
class FileChange:
    """A changed, conflicted, or untracked file in the working copy or a commit."""

    path: str
    status: str  # M, A, D, R, C, U, ?
    section: str  # conflicted, staged, unstaged, untracked, changes, commit
    old_path: str | None = None
    conflict: bool = False
    commit_id: str | None = None

    @property
    def display_path(self) -> str:
        if self.old_path and self.old_path != self.path:
            return f"{self.old_path} -> {self.path}"
        return self.path


@dataclass(frozen=True)
class CommitEntry:
    """A commit (git) or change (jj) entry in the recent history list."""

    commit_id: str
    display_id: str
    graph: str = ""
    graph_edge: str = ""
    graph_trail: tuple[str, ...] = ()
    refs: str = ""
    subject: str = ""
    timestamp: int | None = None
    is_working_copy: bool = False
    is_conflict: bool = False
    is_empty: bool = False
    is_root: bool = False
    is_immutable: bool = False
    raw_line: str = ""


@dataclass(frozen=True)
class DiffTarget:
    """Identifies what the right diff pane should fetch and display."""

    kind: str  # all_changes, file, commit, commit_file
    vcs: str  # git, jj
    path: str = ""
    old_path: str | None = None
    section: str = ""
    commit_id: str = ""
    display_id: str = ""
    status: str = ""
    conflict: bool = False
    label: str = ""

    @property
    def cache_key(self) -> tuple[str, ...]:
        return (
            self.vcs,
            self.kind,
            self.section,
            self.commit_id,
            self.path,
            self.old_path or "",
        )


@dataclass(frozen=True)
class DiffPayload:
    """Raw fetched diff output plus truncation/status metadata."""

    raw: str
    truncated: bool = False
    notice: str = ""
    is_plain_preview: bool = False


@dataclass
class RepoSnapshot:
    """Complete read-only snapshot of a git or jj repository for the popup."""

    vcs: str | None
    cwd: str
    repo_root: str
    available_vcs: tuple[str, ...]
    meta: dict[str, Any]
    changes: list[FileChange]
    commits: list[CommitEntry]
    has_more_commits: bool = False
    commit_limit: int = DEFAULT_COMMIT_LIMIT
    status_lines: list[str] = None  # type: ignore[assignment]
    log_lines: list[str] = None  # type: ignore[assignment]
    wc_loading: bool = False
    commits_loading: bool = False
    syncing_wc: bool = False
    wc_error: str = ""
    commits_error: str = ""

    def __post_init__(self) -> None:
        if self.status_lines is None:
            self.status_lines = []
        if self.log_lines is None:
            self.log_lines = []

    @property
    def colocated(self) -> bool:
        return "jj" in self.available_vcs and "git" in self.available_vcs

    @property
    def other_vcs(self) -> str | None:
        if not self.colocated or not self.vcs:
            return None
        return "git" if self.vcs == "jj" else "jj"


def _trim_trailing_blank(lines: list[str]) -> list[str]:
    out = list(lines)
    while out and not tui.strip_ansi(out[-1]).strip():
        out.pop()
    return out


def _cap_diff_text(raw: str) -> DiffPayload:
    """Enforce safe byte and line bounds so huge diffs stay instant in the TUI."""
    if not raw:
        return DiffPayload(raw="")
    truncated = False
    text = raw
    raw_bytes = text.encode("utf-8", errors="replace")
    if len(raw_bytes) > MAX_DIFF_BYTES:
        text = raw_bytes[:MAX_DIFF_BYTES].decode("utf-8", errors="ignore")
        last_nl = text.rfind("\n")
        if last_nl > 0:
            text = text[: last_nl + 1]
        truncated = True
    lines = text.splitlines()
    if len(lines) > MAX_DIFF_LINES:
        text = "\n".join(lines[:MAX_DIFF_LINES]) + "\n"
        truncated = True
    notice = "Diff truncated for responsiveness" if truncated else ""
    return DiffPayload(raw=text, truncated=truncated, notice=notice)


def _expand_jj_rename_path(raw_path: str) -> tuple[str | None, str]:
    """Expand jj summary rename syntax (`dir/{old => new}` or `old => new`) into (old, new)."""
    m = _JJ_BRACE_RENAME_RE.match(raw_path)
    if m:
        prefix, old_mid, new_mid, suffix = m.groups()
        old_p = f"{prefix}{old_mid}{suffix}".replace("//", "/").lstrip("/")
        new_p = f"{prefix}{new_mid}{suffix}".replace("//", "/").lstrip("/")
        return old_p, new_p
    if " => " in raw_path:
        old_p, new_p = raw_path.split(" => ", 1)
        return old_p.strip(), new_p.strip()
    return None, raw_path.strip()


def _unquote_git_path(path: str) -> str:
    """Unquote a C-quoted git path if present (non-`-z` porcelain fallback)."""
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        inner = path[1:-1]
        try:
            return bytes(inner, "utf-8").decode("unicode_escape").encode("latin1").decode("utf-8", errors="replace")
        except (UnicodeDecodeError, ValueError):
            return inner
    return path


def parse_git_porcelain_full(output: str) -> tuple[dict[str, Any], list[FileChange]]:
    """Parse `git status --porcelain=v2 --branch` (both `-z` and newline forms)."""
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
        return meta, []

    meta["parsed"] = True
    conflicted: list[FileChange] = []
    staged: list[FileChange] = []
    unstaged: list[FileChange] = []
    untracked: list[FileChange] = []

    is_nul = "\x00" in output
    tokens = output.split("\x00") if is_nul else output.splitlines()
    idx = 0
    total = len(tokens)

    while idx < total:
        raw = tokens[idx]
        idx += 1
        if not raw:
            continue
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
        elif raw.startswith("1 "):
            # 1 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <path>
            parts = raw.split(" ", 8)
            if len(parts) >= 9 and len(parts[1]) == 2:
                x, y = parts[1][0], parts[1][1]
                path = parts[8] if is_nul else _unquote_git_path(parts[8])
                if x != ".":
                    meta["staged"] += 1
                    staged.append(FileChange(path=path, status=x, section="staged"))
                if y != ".":
                    meta["modified"] += 1
                    unstaged.append(FileChange(path=path, status=y, section="unstaged"))
            elif len(parts) >= 2 and len(parts[1]) == 2:
                x, y = parts[1][0], parts[1][1]
                if x != ".":
                    meta["staged"] += 1
                if y != ".":
                    meta["modified"] += 1
        elif raw.startswith("2 "):
            # 2 <XY> <sub> <mH> <mI> <mW> <hH> <hI> <X><score> <path>[\t<origPath> | \0<origPath>]
            parts = raw.split(" ", 9)
            if len(parts) >= 10 and len(parts[1]) == 2:
                x, y = parts[1][0], parts[1][1]
                path_field = parts[9]
                orig_path: str | None = None
                if is_nul:
                    path = path_field
                    if idx < total:
                        orig_path = tokens[idx]
                        idx += 1
                elif "\t" in path_field:
                    p_new, p_old = path_field.split("\t", 1)
                    path = _unquote_git_path(p_new)
                    orig_path = _unquote_git_path(p_old)
                else:
                    path = _unquote_git_path(path_field)
                if x != ".":
                    meta["staged"] += 1
                    staged.append(FileChange(path=path, old_path=orig_path, status=x, section="staged"))
                if y != ".":
                    meta["modified"] += 1
                    unstaged.append(FileChange(path=path, old_path=orig_path, status=y, section="unstaged"))
            elif len(parts) >= 2 and len(parts[1]) == 2:
                x, y = parts[1][0], parts[1][1]
                if x != ".":
                    meta["staged"] += 1
                if y != ".":
                    meta["modified"] += 1
        elif raw.startswith("u "):
            # u <XY> <sub> <m1> <m2> <m3> <mW> <h1> <h2> <h3> <path>
            meta["conflicted"] += 1
            parts = raw.split(" ", 10)
            if len(parts) >= 11:
                path = parts[10] if is_nul else _unquote_git_path(parts[10])
                conflicted.append(FileChange(path=path, status="U", section="conflicted", conflict=True))
        elif raw.startswith("? "):
            meta["untracked"] += 1
            path = raw[2:] if is_nul else _unquote_git_path(raw[2:])
            untracked.append(FileChange(path=path, status="?", section="untracked"))

    return meta, conflicted + staged + unstaged + untracked


def parse_git_porcelain(output: str) -> dict[str, Any]:
    """Parse `git status --porcelain=v2 --branch` into structured summary metadata."""
    meta, _ = parse_git_porcelain_full(output)
    return meta


def parse_jj_status_full(status_lines: list[str]) -> tuple[dict[str, Any], list[FileChange]]:
    """Parse `jj status` lines into summary metadata and fallback FileChange items."""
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
    in_conflicts = False
    code_map = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "C": "copied"}
    changes: list[FileChange] = []
    conflict_paths: set[str] = set()

    for raw in status_lines:
        plain = tui.strip_ansi(raw).strip()
        if not plain:
            in_changes = False
            in_conflicts = False
            continue
        if plain == "Working copy changes:":
            in_changes = True
            in_conflicts = False
            continue
        if plain == "The working copy has no changes.":
            meta["clean"] = True
            in_changes = False
            in_conflicts = False
            continue
        if "unresolved conflicts" in plain.lower():
            meta["conflict"] = True
            in_changes = False
            in_conflicts = True
            continue
        if "(conflict)" in plain:
            meta["conflict"] = True

        m_wc = _JJ_WC_RE.match(plain)
        if m_wc:
            in_changes = False
            in_conflicts = False
            meta["change_id"] = m_wc.group(1)
            bm = (m_wc.group(3) or "").strip()
            if bm:
                meta["bookmarks"] = bm
            continue

        if in_changes:
            m_chg = _JJ_CHANGE_RE.match(plain)
            if m_chg:
                code = m_chg.group(1)
                meta[code_map[code]] += 1
                old_p, new_p = _expand_jj_rename_path(m_chg.group(2))
                changes.append(FileChange(path=new_p, old_path=old_p, status=code, section="changes"))
            else:
                in_changes = False
        elif in_conflicts:
            m_conf = _JJ_CONFLICT_LINE_RE.match(plain)
            if m_conf:
                conflict_paths.add(m_conf.group(1).strip())
            elif plain.startswith(("Hint:", "Parent commit")):
                in_conflicts = False

    if conflict_paths:
        updated: list[FileChange] = []
        seen: set[str] = set()
        for ch in changes:
            if ch.path in conflict_paths:
                updated.append(
                    FileChange(
                        path=ch.path,
                        old_path=ch.old_path,
                        status=ch.status,
                        section="conflicted",
                        conflict=True,
                    )
                )
                seen.add(ch.path)
            else:
                updated.append(ch)
        for cp in sorted(conflict_paths - seen):
            updated.insert(0, FileChange(path=cp, status="U", section="conflicted", conflict=True))
        changes = updated

    return meta, changes


def parse_jj_status(status_lines: list[str]) -> dict[str, Any]:
    """Parse plain `jj status` lines into structured summary metadata."""
    meta, _ = parse_jj_status_full(status_lines)
    return meta


def parse_jj_files_template(output: str, *, commit_id: str | None = None) -> list[FileChange]:
    """Parse structured `_JJ_FILES_TEMPLATE` output into FileChange entries."""
    files: list[FileChange] = []
    conflicts: set[str] = set()
    for line in output.splitlines():
        if line.startswith(f"F{_SEP}"):
            parts = line.split(_SEP, 3)
            if len(parts) == 4:
                code = (parts[1] or "M").strip()[:1] or "M"
                src = parts[2]
                dst = parts[3]
                path = dst or src
                old_path = src if (src and dst and src != dst) else None
                sec = "commit" if commit_id is not None else "changes"
                files.append(
                    FileChange(
                        path=path,
                        old_path=old_path,
                        status=code,
                        section=sec,
                        commit_id=commit_id,
                    )
                )
        elif line.startswith(f"C{_SEP}"):
            cpath = line[2:].strip()
            if cpath:
                conflicts.add(cpath)

    if not conflicts:
        return files

    seen: set[str] = set()
    merged: list[FileChange] = []
    for f in files:
        if f.path in conflicts:
            seen.add(f.path)
            merged.append(
                FileChange(
                    path=f.path,
                    old_path=f.old_path,
                    status=f.status,
                    section="commit" if commit_id is not None else "conflicted",
                    conflict=True,
                    commit_id=commit_id,
                )
            )
        else:
            merged.append(f)
    for cp in sorted(conflicts - seen):
        merged.insert(
            0,
            FileChange(
                path=cp,
                status="U",
                section="commit" if commit_id is not None else "conflicted",
                conflict=True,
                commit_id=commit_id,
            ),
        )
    return merged


def parse_jj_wc_template(output: str) -> tuple[dict[str, Any], list[FileChange], bool]:
    """Parse merged `_JJ_WC_TEMPLATE` output into (meta, changes, parsed_ok)."""
    meta: dict[str, Any] = {
        "change_id": "",
        "commit_id": "",
        "bookmarks": "",
        "subject": "",
        "timestamp": None,
        "added": 0,
        "modified": 0,
        "deleted": 0,
        "renamed": 0,
        "copied": 0,
        "conflict": False,
        "empty": False,
        "clean": False,
    }
    parsed_meta = False
    for raw_line in output.split("\n"):
        line = raw_line.rstrip("\r")
        if line.startswith(f"M{_SEP}"):
            parts = line.split(_SEP, 7)
            if len(parts) >= 8:
                parsed_meta = True
                meta["change_id"] = parts[1].strip()
                meta["commit_id"] = parts[2].strip()
                meta["conflict"] = parts[3] == "1"
                meta["empty"] = parts[4] == "1"
                meta["timestamp"] = _parse_int_ts(parts[5])
                meta["bookmarks"] = parts[6].strip()
                meta["subject"] = parts[7]
            break

    if not parsed_meta:
        return meta, [], False

    changes = parse_jj_files_template(output)
    code_map = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "C": "copied"}
    for ch in changes:
        key = code_map.get(ch.status)
        if key:
            meta[key] += 1
        if ch.conflict:
            meta["conflict"] = True
    meta["clean"] = (not changes) and (not meta["conflict"])
    return meta, changes, True


def _format_jj_status_plain_lines(meta: dict[str, Any], changes: list[FileChange]) -> list[str]:
    out: list[str] = []
    if changes:
        out.append("Working copy changes:")
        for ch in changes:
            out.append(f"{ch.status} {ch.display_path}")
    elif meta.get("clean"):
        out.append("The working copy has no changes.")
    cid = str(meta.get("change_id") or "")
    commit_id = str(meta.get("commit_id") or "")[:8]
    bm = str(meta.get("bookmarks") or "")
    subj = str(meta.get("subject") or "")
    if cid:
        head = f"Working copy (@) : {cid}"
        if commit_id:
            head += f" {commit_id}"
        if bm:
            head += f" {bm}"
        if subj:
            head += f" | {subj}"
        elif meta.get("empty"):
            head += " | (empty)"
        out.append(head)
    if meta.get("conflict"):
        conf_files = [ch.path for ch in changes if ch.conflict]
        if conf_files:
            out.append("Warning: There are unresolved conflicts at these paths:")
            for cp in conf_files:
                out.append(f"  {cp}")
    return out


def parse_jj_summary(output: str, *, commit_id: str | None = None) -> list[FileChange]:
    """Fallback parser for `jj diff --summary` output."""
    out: list[FileChange] = []
    sec = "commit" if commit_id is not None else "changes"
    for line in output.splitlines():
        plain = tui.strip_ansi(line).strip()
        m = _JJ_CHANGE_RE.match(plain)
        if m:
            old_p, new_p = _expand_jj_rename_path(m.group(2))
            out.append(FileChange(path=new_p, old_path=old_p, status=m.group(1), section=sec, commit_id=commit_id))
    return out


def format_relative_age(
    timestamp: int | None,
    *,
    now: float | None = None,
    style: str = "full",
) -> str:
    """Format a Unix epoch timestamp as a parenthesized relative age string.

    Styles:
    - ``full``:    ``(just now)``, ``(5 minutes ago)``, ``(3 hours ago)``,
                   ``(2 days ago)``, ``(3 weeks ago)``, ``(2 months ago)``, ``(1 year ago)``
    - ``short``:   ``(now)``, ``(5 mins ago)``, ``(3 hrs ago)``,
                   ``(2 days ago)``, ``(3 wks ago)``, ``(2 mos ago)``, ``(1 yr ago)``
    - ``compact``: ``(now)``, ``(5m ago)``, ``(3h ago)``,
                   ``(2d ago)``, ``(3w ago)``, ``(2mo ago)``, ``(1y ago)``
    """
    if timestamp is None or timestamp <= 0:
        return ""
    ref_now = time.time() if now is None else now
    delta = int(ref_now - timestamp)
    if delta < 60:
        return "(just now)" if style == "full" else "(now)"

    if delta < 3600:
        val = delta // 60
        units = ("minute", "minutes", "min", "mins", "m")
    elif delta < 86400:
        val = delta // 3600
        units = ("hour", "hours", "hr", "hrs", "h")
    elif delta < 7 * 86400:
        val = delta // 86400
        units = ("day", "days", "day", "days", "d")
    elif delta < 30 * 86400:
        val = delta // (7 * 86400)
        units = ("week", "weeks", "wk", "wks", "w")
    elif delta < 365 * 86400:
        val = delta // (30 * 86400)
        if val >= 12:
            val = 1
            units = ("year", "years", "yr", "yrs", "y")
        else:
            units = ("month", "months", "mo", "mos", "mo")
    else:
        val = delta // (365 * 86400)
        units = ("year", "years", "yr", "yrs", "y")

    sing, plur, s_sing, s_plur, comp = units
    if style == "compact":
        return f"({val}{comp} ago)"
    if style == "short":
        word = s_sing if val == 1 else s_plur
        return f"({val} {word} ago)"
    word = sing if val == 1 else plur
    return f"({val} {word} ago)"


def prettify_git_graph(graph: str, *, is_head: bool = False) -> str:
    """Convert ASCII `git log --graph` prefixes to width-preserving Unicode box drawing."""
    if not graph:
        return ""
    out: list[str] = []
    i = 0
    n = len(graph)
    while i < n:
        ch = graph[i]
        if ch == "|":
            nxt = graph[i + 1] if i + 1 < n else ""
            nxt2 = graph[i + 2] if i + 2 < n else ""
            if nxt == "\\" and nxt2 == " ":
                out.append("├─╮")
                i += 3
                continue
            if nxt == "/" and nxt2 == " ":
                out.append("├─╯")
                i += 3
                continue
            if nxt == "\\":
                out.append("├╲")
                i += 2
                continue
            if nxt == "/":
                out.append("├╱")
                i += 2
                continue
            out.append("│")
        elif ch == "*":
            out.append("●" if is_head else "○")
        elif ch == "_":
            out.append("─")
        elif ch == "-":
            out.append("─")
        elif ch == "/":
            out.append("╱")
        elif ch == "\\":
            out.append("╲")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _parse_int_ts(raw: str) -> int | None:
    s = raw.strip()
    if not s:
        return None
    try:
        val = int(s)
    except ValueError:
        return None
    return val if val > 0 else None


def _is_git_head_ref(refs: str) -> bool:
    if not refs:
        return False
    for part in refs.split(","):
        tok = part.strip()
        if tok == "HEAD" or tok.startswith("HEAD -> "):
            return True
    return False


def parse_jj_log(output: str) -> list[CommitEntry]:
    """Parse structured `_JJ_LOG_TEMPLATE` output into CommitEntry rows with full graph edges."""
    entries: list[dict[str, Any]] = []
    for raw_line in output.split("\n"):
        line = raw_line.rstrip("\r")
        if _SEP in line:
            graph, rest = line.split(_SEP, 1)
            parts = rest.split(_SEP)
            if len(parts) >= 10:
                change_id, commit_id, wc, conf, empty, is_root, imm, ts_raw, bookmarks, subject = parts[:10]
                timestamp = None if is_root == "1" else _parse_int_ts(ts_raw)
                is_immutable = imm == "1"
            elif len(parts) >= 8:
                change_id, commit_id, wc, conf, empty, is_root, bookmarks, subject = parts[:8]
                timestamp = None
                is_immutable = is_root == "1"
            else:
                continue
            entries.append(
                {
                    "commit_id": commit_id.strip() or change_id.strip(),
                    "display_id": change_id.strip(),
                    "graph": graph,
                    "graph_edge": "",
                    "graph_trail": [],
                    "refs": bookmarks.strip(),
                    "subject": subject,
                    "timestamp": timestamp,
                    "is_working_copy": (wc == "1"),
                    "is_conflict": (conf == "1"),
                    "is_empty": (empty == "1"),
                    "is_root": (is_root == "1"),
                    "is_immutable": is_immutable,
                    "has_sub": False,
                }
            )
        elif _SUB_SEP in line and entries:
            edge = line.split(_SUB_SEP, 1)[0]
            cur = entries[-1]
            if not cur["has_sub"]:
                cur["graph_edge"] = edge
                cur["has_sub"] = True
            elif edge.strip():
                cur["graph_trail"].append(edge.rstrip())
        elif entries and line.strip():
            entries[-1]["graph_trail"].append(line.rstrip())

    return [
        CommitEntry(
            commit_id=e["commit_id"],
            display_id=e["display_id"],
            graph=e["graph"],
            graph_edge=e["graph_edge"],
            graph_trail=tuple(e["graph_trail"]),
            refs=e["refs"],
            subject=e["subject"],
            timestamp=e["timestamp"],
            is_working_copy=e["is_working_copy"],
            is_conflict=e["is_conflict"],
            is_empty=e["is_empty"],
            is_root=e["is_root"],
            is_immutable=e["is_immutable"],
        )
        for e in entries
    ]


def parse_git_log(output: str) -> list[CommitEntry]:
    """Parse `git log --graph --format=%x1f%H%x1f%h%x1f%ct%x1f%D%x1f%s%n%x02` output."""
    entries: list[dict[str, Any]] = []
    for raw_line in output.split("\n"):
        line = raw_line.rstrip("\r")
        if _SEP in line:
            graph_raw, rest = line.split(_SEP, 1)
            parts = rest.split(_SEP)
            if len(parts) >= 5:
                full_hash, short_hash, ts_raw, refs = parts[:4]
                subject = _SEP.join(parts[4:])
                timestamp = _parse_int_ts(ts_raw)
            elif len(parts) >= 4:
                full_hash, short_hash, refs = parts[:3]
                subject = _SEP.join(parts[3:])
                timestamp = None
            else:
                continue
            refs_clean = refs.strip()
            is_head = _is_git_head_ref(refs_clean)
            entries.append(
                {
                    "commit_id": full_hash.strip(),
                    "display_id": short_hash.strip(),
                    "graph": prettify_git_graph(graph_raw, is_head=is_head),
                    "graph_edge": "",
                    "graph_trail": [],
                    "refs": refs_clean,
                    "subject": subject,
                    "timestamp": timestamp,
                    "is_working_copy": is_head,
                    "has_sub": False,
                }
            )
        elif _SUB_SEP in line and entries:
            edge_raw = line.split(_SUB_SEP, 1)[0]
            edge = prettify_git_graph(edge_raw)
            cur = entries[-1]
            if not cur["has_sub"]:
                cur["graph_edge"] = edge
                cur["has_sub"] = True
            elif edge.strip():
                cur["graph_trail"].append(edge.rstrip())
        elif entries and line.strip():
            entries[-1]["graph_trail"].append(prettify_git_graph(line.rstrip()))

    return [
        CommitEntry(
            commit_id=e["commit_id"],
            display_id=e["display_id"],
            graph=e["graph"],
            graph_edge=e["graph_edge"],
            graph_trail=tuple(e["graph_trail"]),
            refs=e["refs"],
            subject=e["subject"],
            timestamp=e["timestamp"],
            is_working_copy=e["is_working_copy"],
        )
        for e in entries
    ]


def parse_git_diff_tree_z(output: str, commit_id: str) -> list[FileChange]:
    """Parse `git diff-tree --no-commit-id --name-status -r -M -C --root -m --first-parent -z`."""
    if not output:
        return []
    tokens = output.split("\x00")
    out: list[FileChange] = []
    idx = 0
    total = len(tokens)
    while idx < total:
        status_tok = tokens[idx]
        idx += 1
        if not status_tok:
            continue
        code = status_tok[0]
        if code in ("R", "C"):
            if idx + 1 >= total:
                break
            old_p = tokens[idx]
            new_p = tokens[idx + 1]
            idx += 2
            out.append(FileChange(path=new_p, old_path=old_p, status=code, section="commit", commit_id=commit_id))
        else:
            if idx >= total:
                break
            path = tokens[idx]
            idx += 1
            out.append(FileChange(path=path, status=code, section="commit", commit_id=commit_id))
    return out


def _is_bare_git_dir(d: Path) -> bool:
    """Return True if `d` looks like a bare git repository directory."""
    try:
        return (d / "HEAD").is_file() and (d / "objects").is_dir() and (d / "refs").is_dir() and not (d / ".git").exists()
    except OSError:
        return False


def detect_repos(cwd: str | Path | None = None) -> tuple[str | None, str | None, str]:
    """Return (jj_root, git_root, target_cwd) via fast zero-subprocess parent walk-up.

    Avoids spawning `jj root` and `git rev-parse` on every open (critical on slow
    CitC/FUSE filesystems). Inside `.git`/`.jj` metadata dirs or bare git repos,
    returns (None, None, target). If cwd is inside a non-colocated jj repo nested
    inside an outer parent git repo, `git_root` is suppressed so the outer repo
    never leaks in.
    """
    target = str(cwd) if cwd is not None else os.getcwd()
    try:
        start = Path(target)
        if not start.exists():
            return None, None, target
        if start.is_file():
            start = start.parent
    except OSError:
        return None, None, target

    # Inside .git or .jj metadata directories -> not a working tree
    if any(part in (".git", ".jj") for part in start.parts):
        return None, None, target
    try:
        resolved = start.resolve()
        if any(part in (".git", ".jj") for part in resolved.parts):
            return None, None, target
    except OSError:
        resolved = start

    if _is_bare_git_dir(start):
        return None, None, target

    has_jj = bool(shutil.which("jj"))
    has_git = bool(shutil.which("git"))
    if not has_jj and not has_git:
        return None, None, target

    jj_root: str | None = None
    git_root: str | None = None

    cur = start
    while True:
        try:
            found_jj = has_jj and (cur / ".jj").is_dir()
            found_git = has_git and (cur / ".git").exists()
        except OSError:
            found_jj = False
            found_git = False

        if found_jj:
            jj_root = str(cur)
            if found_git:
                git_root = str(cur)
            break
        if found_git:
            git_root = str(cur)
            break
        if _is_bare_git_dir(cur):
            break

        parent = cur.parent
        if parent == cur:
            break
        cur = parent

    # Honor explicit GIT_DIR / GIT_WORK_TREE overrides only if fast walk-up found nothing
    if not jj_root and not git_root and has_git and (os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE")):
        rc_wt, wt_out = tui.run_cmd(["git", "rev-parse", "--is-inside-work-tree"], target, timeout=CMD_TIMEOUT)
        if rc_wt == 0 and wt_out.strip() == "true":
            rc_top, top_out = tui.run_cmd(["git", "rev-parse", "--show-toplevel"], target, timeout=CMD_TIMEOUT)
            git_root = top_out.strip() if (rc_top == 0 and top_out.strip()) else target

    return jj_root, git_root, target


def make_initial_snapshot(
    cwd: str | Path | None = None,
    *,
    prefer_vcs: str | None = None,
    commit_limit: int = DEFAULT_COMMIT_LIMIT,
) -> RepoSnapshot:
    """Detect repo roots in <1ms and build an initial loading placeholder snapshot."""
    jj_root, git_root, target = detect_repos(cwd)
    available: list[str] = []
    if jj_root:
        available.append("jj")
    if git_root:
        available.append("git")
    avail_tuple = tuple(available)

    if not avail_tuple:
        return RepoSnapshot(
            vcs=None,
            cwd=target,
            repo_root=target,
            available_vcs=(),
            meta={},
            changes=[],
            commits=[],
            commit_limit=commit_limit,
        )

    chosen = prefer_vcs if prefer_vcs in avail_tuple else avail_tuple[0]
    root = jj_root if chosen == "jj" else git_root
    assert root is not None
    return RepoSnapshot(
        vcs=chosen,
        cwd=target,
        repo_root=root,
        available_vcs=avail_tuple,
        meta={},
        changes=[],
        commits=[],
        commit_limit=commit_limit,
        wc_loading=True,
        commits_loading=True,
        syncing_wc=(chosen == "jj"),
    )


def _format_commit_plain_lines(
    commits: list[CommitEntry],
    *,
    fallback_lines: list[str] | None = None,
    now: float | None = None,
) -> list[str]:
    if not commits:
        return list(fallback_lines or [])
    out: list[str] = []
    for c in commits:
        g1 = c.graph
        if g1 and not g1.endswith(" "):
            g1 += " "
        parts = [f"{g1}{c.display_id}"]
        if c.refs:
            parts.append(f"({c.refs})")
        if c.is_conflict:
            parts.append("(conflict)")
        age = "" if c.is_root else format_relative_age(c.timestamp, now=now)
        if age:
            parts.append(age)
        out.append(" ".join(parts))

        subj = "root()" if c.is_root else (c.subject if c.subject else ("(empty)" if c.is_empty else ""))
        g2 = c.graph_edge if c.graph_edge else (" " * len(g1))
        if g2 and not g2.endswith(" "):
            g2 += " "
        if subj or g2.strip():
            out.append(f"{g2}{subj}".rstrip())
        for trail in c.graph_trail:
            out.append(trail)
    return out


def _format_git_status_plain_lines(meta: dict[str, Any], changes: list[FileChange]) -> list[str]:
    out: list[str] = []
    if meta.get("detached"):
        oid = str(meta.get("oid") or "")[:7]
        out.append(f"HEAD detached at {oid}".strip())
    elif meta.get("branch"):
        out.append(f"On branch {meta['branch']}")
    if not changes:
        out.append("nothing to commit, working tree clean")
        return out
    labels = (
        ("conflicted", "Unmerged paths:"),
        ("staged", "Changes to be committed:"),
        ("unstaged", "Changes not staged for commit:"),
        ("untracked", "Untracked files:"),
    )
    for sec_key, heading in labels:
        group = [c for c in changes if c.section == sec_key]
        if not group:
            continue
        if out:
            out.append("")
        out.append(heading)
        for ch in group:
            out.append(f"  {ch.status} {ch.display_path}")
    return out


def load_jj_working_copy(
    repo_root: str,
    *,
    snapshot_wc: bool = False,
    registry: tui.ProcessRegistry | None = None,
) -> tuple[dict[str, Any], list[FileChange], list[str], str]:
    """Load jj `@` metadata and changed/conflicted files in a single `jj log -r @` call.

    When `snapshot_wc=True`, omits `--ignore-working-copy` so jj snapshots the
    working copy once (and runs with `killable=False` so closing never SIGKILLs
    a CitC snapshot mid-flight).
    """
    cmd = ["jj", "--no-pager"]
    if not snapshot_wc:
        cmd.append("--ignore-working-copy")
    cmd += ["log", "--no-graph", "--color", "never", "-r", "@", "-T", _JJ_WC_TEMPLATE]
    rc, out = tui.run_cmd(
        cmd,
        repo_root,
        merge_stderr=True,
        timeout=CMD_TIMEOUT,
        registry=registry,
        killable=(not snapshot_wc),
    )
    if rc == tui.CMD_TIMEOUT_RC:
        return {}, [], [], "Timed out loading jj working copy (press r to retry)"
    if rc != 0:
        msg = out.strip().splitlines()[0] if out.strip() else "Failed to load jj working copy"
        return {}, [], _trim_trailing_blank(out.splitlines()), msg

    meta, changes, ok = parse_jj_wc_template(out)
    if ok:
        return meta, changes, _format_jj_status_plain_lines(meta, changes), ""
    # Fallback for custom/mock output that didn't emit the structured template
    raw_lines = _trim_trailing_blank(out.splitlines())
    fb_meta, fb_changes = parse_jj_status_full(raw_lines)
    return fb_meta, fb_changes, raw_lines, ""


def load_jj_log(
    repo_root: str,
    *,
    commit_limit: int = DEFAULT_COMMIT_LIMIT,
    revset: str = "",
    registry: tui.ProcessRegistry | None = None,
) -> tuple[list[CommitEntry], bool, list[str], str]:
    """Load curved jj commit history with `--ignore-working-copy`."""
    cmd = [
        "jj",
        "--no-pager",
        "--ignore-working-copy",
        "log",
        "--color",
        "never",
        "--config",
        "ui.graph.style=curved",
        "--limit",
        str(commit_limit + 1),
    ]
    if revset.strip():
        cmd += ["-r", revset.strip()]
    cmd += ["-T", _JJ_LOG_TEMPLATE]
    rc_log, log_out = tui.run_cmd(
        cmd,
        repo_root,
        merge_stderr=True,
        timeout=CMD_TIMEOUT,
        registry=registry,
        killable=True,
    )
    if rc_log == tui.CMD_TIMEOUT_RC:
        return [], False, [], "Timed out loading jj history (press r to retry)"
    if rc_log != 0:
        msg = log_out.strip().splitlines()[0] if log_out.strip() else "Failed to load jj history"
        return [], False, _trim_trailing_blank(log_out.splitlines()), msg

    parsed_commits = parse_jj_log(log_out)
    has_more = len(parsed_commits) > commit_limit
    commits = parsed_commits[:commit_limit]
    log_lines = _format_commit_plain_lines(commits) if commits else _trim_trailing_blank(log_out.splitlines())
    return commits, has_more, log_lines, ""


def load_git_working_copy(
    repo_root: str,
    *,
    registry: tui.ProcessRegistry | None = None,
) -> tuple[dict[str, Any], list[FileChange], list[str], str]:
    """Load git working-tree status and FileChange list."""
    rc_p, p_out = tui.run_cmd(
        ["git", "--no-pager", "status", "--porcelain=v2", "--branch", "--untracked-files=all", "-z"],
        repo_root,
        timeout=CMD_TIMEOUT,
        registry=registry,
        killable=True,
    )
    if rc_p == tui.CMD_TIMEOUT_RC:
        return {}, [], [], "Timed out loading git status (press r to retry)"
    if rc_p != 0:
        return {}, [], [], "Failed to load git status"
    meta, changes = parse_git_porcelain_full(p_out)
    return meta, changes, _format_git_status_plain_lines(meta, changes), ""


def load_git_log(
    repo_root: str,
    *,
    commit_limit: int = DEFAULT_COMMIT_LIMIT,
    has_head: bool = True,
    registry: tui.ProcessRegistry | None = None,
) -> tuple[list[CommitEntry], bool, list[str], str]:
    """Load 2-line Unicode-translated git commit history."""
    if not has_head:
        return [], False, [f"{tui.DIM}(no commits yet){tui.RESET}"], ""
    rc_log, log_out = tui.run_cmd(
        [
            "git",
            "--no-pager",
            "log",
            "--graph",
            "--date-order",
            "--format=%x1f%H%x1f%h%x1f%ct%x1f%D%x1f%s%n%x02",
            "-n",
            str(commit_limit + 1),
        ],
        repo_root,
        timeout=CMD_TIMEOUT,
        registry=registry,
        killable=True,
    )
    if rc_log == tui.CMD_TIMEOUT_RC:
        return [], False, [], "Timed out loading git history (press r to retry)"
    if rc_log != 0:
        # Unborn branch (no HEAD yet) exits 128 cleanly
        return [], False, [f"{tui.DIM}(no commits yet){tui.RESET}"], ""
    parsed = parse_git_log(log_out)
    has_more = len(parsed) > commit_limit
    commits = parsed[:commit_limit]
    return commits, has_more, _format_commit_plain_lines(commits), ""


def load_repo_snapshot(
    cwd: str | Path | None = None,
    *,
    prefer_vcs: str | None = None,
    commit_limit: int = DEFAULT_COMMIT_LIMIT,
    snapshot_wc: bool = True,
    jj_revset: str = "",
) -> RepoSnapshot:
    """Detect jj/git in `cwd` and load a complete structured snapshot."""
    jj_root, git_root, target = detect_repos(cwd)
    available: list[str] = []
    if jj_root:
        available.append("jj")
    if git_root:
        available.append("git")
    avail_tuple = tuple(available)

    if not avail_tuple:
        return RepoSnapshot(
            vcs=None,
            cwd=target,
            repo_root=target,
            available_vcs=(),
            meta={},
            changes=[],
            commits=[],
            commit_limit=commit_limit,
        )

    chosen = prefer_vcs if prefer_vcs in avail_tuple else avail_tuple[0]
    if chosen == "jj":
        assert jj_root is not None
        return _load_jj_snapshot(
            target,
            jj_root,
            avail_tuple,
            commit_limit=commit_limit,
            snapshot_wc=snapshot_wc,
            jj_revset=jj_revset,
        )
    assert git_root is not None
    return _load_git_snapshot(
        target,
        git_root,
        avail_tuple,
        commit_limit=commit_limit,
    )


def _load_jj_snapshot(
    cwd: str,
    repo_root: str,
    available_vcs: tuple[str, ...],
    *,
    commit_limit: int,
    snapshot_wc: bool,
    jj_revset: str = "",
) -> RepoSnapshot:
    if snapshot_wc:
        meta, changes, status_lines, wc_err = load_jj_working_copy(repo_root, snapshot_wc=True)
        commits, has_more, log_lines, log_err = load_jj_log(
            repo_root, commit_limit=commit_limit, revset=jj_revset
        )
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_wc = pool.submit(load_jj_working_copy, repo_root, snapshot_wc=False)
            f_log = pool.submit(load_jj_log, repo_root, commit_limit=commit_limit, revset=jj_revset)
            meta, changes, status_lines, wc_err = f_wc.result()
            commits, has_more, log_lines, log_err = f_log.result()

    return RepoSnapshot(
        vcs="jj",
        cwd=cwd,
        repo_root=repo_root,
        available_vcs=available_vcs,
        meta=meta,
        changes=changes,
        commits=commits,
        has_more_commits=has_more,
        commit_limit=commit_limit,
        status_lines=status_lines,
        log_lines=log_lines,
        wc_error=wc_err,
        commits_error=log_err,
    )


def _load_git_snapshot(
    cwd: str,
    repo_root: str,
    available_vcs: tuple[str, ...],
    *,
    commit_limit: int,
) -> RepoSnapshot:
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_wc = pool.submit(load_git_working_copy, repo_root)
        f_log = pool.submit(load_git_log, repo_root, commit_limit=commit_limit, has_head=True)
        meta, changes, status_lines, wc_err = f_wc.result()
        commits, has_more, log_lines, log_err = f_log.result()

    if meta.get("unborn"):
        commits = []
        has_more = False
        log_lines = [f"{tui.DIM}(no commits yet){tui.RESET}"]
        log_err = ""

    return RepoSnapshot(
        vcs="git",
        cwd=cwd,
        repo_root=repo_root,
        available_vcs=available_vcs,
        meta=meta,
        changes=changes,
        commits=commits,
        has_more_commits=has_more,
        commit_limit=commit_limit,
        status_lines=status_lines,
        log_lines=log_lines,
        wc_error=wc_err,
        commits_error=log_err,
    )


def load_commit_files(
    vcs: str,
    repo_root: str,
    commit_id: str,
    *,
    registry: tui.ProcessRegistry | None = None,
) -> list[FileChange]:
    """Load the changed files belonging to a single git commit or jj change."""
    if not commit_id:
        return []
    if vcs == "jj":
        rc, out = tui.run_cmd(
            [
                "jj",
                "--no-pager",
                "--ignore-working-copy",
                "log",
                "--no-graph",
                "--color",
                "never",
                "-r",
                commit_id,
                "-T",
                _JJ_FILES_TEMPLATE,
            ],
            repo_root,
            timeout=CMD_TIMEOUT,
            registry=registry,
            killable=True,
        )
        if rc == 0 and _SEP in out:
            return parse_jj_files_template(out, commit_id=commit_id)
        if rc == tui.CMD_TIMEOUT_RC:
            return []
        rc2, out2 = tui.run_cmd(
            [
                "jj",
                "--no-pager",
                "--ignore-working-copy",
                "diff",
                "--summary",
                "--color",
                "never",
                "-r",
                commit_id,
            ],
            repo_root,
            timeout=CMD_TIMEOUT,
            registry=registry,
            killable=True,
        )
        return parse_jj_summary(out2, commit_id=commit_id) if rc2 == 0 else []

    if vcs == "git":
        rc, out = tui.run_cmd(
            [
                "git",
                "--no-pager",
                "diff-tree",
                "--no-commit-id",
                "--name-status",
                "-r",
                "-M",
                "-C",
                "--root",
                "-m",
                "--first-parent",
                "-z",
                commit_id,
            ],
            repo_root,
            timeout=CMD_TIMEOUT,
            registry=registry,
            killable=True,
        )
        return parse_git_diff_tree_z(out, commit_id) if rc == 0 else []

    return []


def _synthesize_untracked_diff(repo_root: str, rel_path: str) -> DiffPayload:
    """Build a synthetic unified diff (or binary/dir preview) for an untracked file."""
    full_path = Path(repo_root) / rel_path
    if full_path.is_symlink():
        try:
            target = os.readlink(full_path)
        except OSError as exc:
            return DiffPayload(raw="", notice=f"Cannot read symlink: {exc}", is_plain_preview=True)
        raw = (
            f"diff --git a/{rel_path} b/{rel_path}\n"
            f"new file mode 120000\n"
            f"--- /dev/null\n"
            f"+++ b/{rel_path}\n"
            f"@@ -0,0 +1,1 @@\n"
            f"+{target}\n"
        )
        return DiffPayload(raw=raw)

    if full_path.is_dir():
        try:
            entries = sorted(p.name + ("/" if p.is_dir() else "") for p in full_path.iterdir())
        except OSError as exc:
            return DiffPayload(raw="", notice=f"Cannot list directory: {exc}", is_plain_preview=True)
        shown = entries[:100]
        extra = f"\n... ({len(entries) - 100} more)" if len(entries) > 100 else ""
        body = f"Untracked directory: {rel_path}\n\n" + "\n".join(f"  {e}" for e in shown) + extra
        return DiffPayload(raw=body, is_plain_preview=True)

    try:
        with full_path.open("rb") as fh:
            chunk = fh.read(MAX_UNTRACKED_BYTES + 1)
    except OSError as exc:
        return DiffPayload(raw="", notice=f"Cannot read {rel_path}: {exc}", is_plain_preview=True)

    truncated = len(chunk) > MAX_UNTRACKED_BYTES
    if truncated:
        chunk = chunk[:MAX_UNTRACKED_BYTES]

    if b"\x00" in chunk[:8192]:
        raw = (
            f"diff --git a/{rel_path} b/{rel_path}\n"
            f"new file mode 100644\n"
            f"Binary files /dev/null and b/{rel_path} differ\n"
        )
        return DiffPayload(raw=raw)

    text = chunk.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) > MAX_UNTRACKED_LINES:
        lines = lines[:MAX_UNTRACKED_LINES]
        truncated = True
    if not lines:
        raw = f"diff --git a/{rel_path} b/{rel_path}\nnew file mode 100644\n"
        return DiffPayload(raw=raw, notice="(empty file)")

    body_lines = [
        f"diff --git a/{rel_path} b/{rel_path}",
        "new file mode 100644",
        "--- /dev/null",
        f"+++ b/{rel_path}",
        f"@@ -0,0 +1,{len(lines)} @@",
        *(f"+{ln}" for ln in lines),
    ]
    notice = "Preview truncated for responsiveness" if truncated else ""
    return DiffPayload(raw="\n".join(body_lines) + "\n", truncated=truncated, notice=notice)


def _read_conflict_preview(repo_root: str, rel_path: str) -> DiffPayload:
    """Fallback preview showing working-tree conflict markers when VCS diff is empty."""
    full_path = Path(repo_root) / rel_path
    try:
        with full_path.open("rb") as fh:
            chunk = fh.read(MAX_UNTRACKED_BYTES + 1)
    except OSError as exc:
        return DiffPayload(raw="", notice=f"Unresolved conflict (cannot read {rel_path}: {exc})", is_plain_preview=True)

    truncated = len(chunk) > MAX_UNTRACKED_BYTES
    if truncated:
        chunk = chunk[:MAX_UNTRACKED_BYTES]
    if b"\x00" in chunk[:8192]:
        return DiffPayload(raw="", notice=f"Binary conflict in {rel_path}", is_plain_preview=True)

    text = chunk.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) > MAX_UNTRACKED_LINES:
        lines = lines[:MAX_UNTRACKED_LINES]
        truncated = True
    header = f"Unresolved conflict in {rel_path} (working copy contents):\n\n"
    return DiffPayload(
        raw=header + "\n".join(lines) + "\n",
        truncated=truncated,
        notice="Conflict preview truncated" if truncated else "",
        is_plain_preview=True,
    )


def _pathspecs(path: str, old_path: str | None) -> list[str]:
    if old_path and old_path != path:
        return [old_path, path]
    return [path]


def fetch_diff(
    repo_root: str,
    target: DiffTarget,
    *,
    context: int = 3,
    has_head: bool = True,
    untracked_paths: list[str] | None = None,
    conflict_paths: list[str] | None = None,
    registry: tui.ProcessRegistry | None = None,
) -> DiffPayload:
    """Fetch raw unified diff (or commit show / untracked preview) for `target`."""
    ctx = max(0, int(context))
    if target.vcs == "jj":
        return _fetch_jj_diff(repo_root, target, ctx, conflict_paths=conflict_paths or [], registry=registry)
    if target.vcs == "git":
        return _fetch_git_diff(
            repo_root,
            target,
            ctx,
            has_head=has_head,
            untracked_paths=untracked_paths or [],
            registry=registry,
        )
    return DiffPayload(raw="", notice="Unsupported VCS")


def _fetch_jj_diff(
    repo_root: str,
    target: DiffTarget,
    ctx: int,
    *,
    conflict_paths: list[str],
    registry: tui.ProcessRegistry | None = None,
) -> DiffPayload:
    base = ["jj", "--no-pager", "--ignore-working-copy"]
    if target.kind == "all_changes":
        rc, out = tui.run_cmd(
            base + ["diff", "--git", "--color", "never", "--context", str(ctx), "-r", "@"],
            repo_root,
            merge_stderr=True,
            timeout=DIFF_TIMEOUT,
            registry=registry,
            killable=True,
        )
        if rc == tui.CMD_TIMEOUT_RC:
            return DiffPayload(raw="", notice="Timed out loading jj diff (press r to retry)")
        if rc != 0:
            return DiffPayload(raw="", notice=out.strip() or "Failed to load jj diff")
        if out.strip():
            return _cap_diff_text(out)
        if conflict_paths:
            return _read_conflict_preview(repo_root, conflict_paths[0])
        return DiffPayload(raw="", notice="Working copy has no diff.")

    if target.kind == "file":
        rc, out = tui.run_cmd(
            base + ["diff", "--git", "--color", "never", "--context", str(ctx), "-r", "@", "--"]
            + _pathspecs(target.path, target.old_path),
            repo_root,
            merge_stderr=True,
            timeout=DIFF_TIMEOUT,
            registry=registry,
            killable=True,
        )
        if rc == tui.CMD_TIMEOUT_RC:
            return DiffPayload(raw="", notice="Timed out loading jj file diff (press r to retry)")
        if rc != 0:
            return DiffPayload(raw="", notice=out.strip() or "Failed to load jj file diff")
        if out.strip():
            return _cap_diff_text(out)
        if target.conflict:
            return _read_conflict_preview(repo_root, target.path)
        return DiffPayload(raw="", notice="No diff for selected file.")

    if target.kind == "commit":
        rc, out = tui.run_cmd(
            base + ["show", "--git", "--stat", "--color", "never", "--context", str(ctx), target.commit_id],
            repo_root,
            merge_stderr=True,
            timeout=DIFF_TIMEOUT,
            registry=registry,
            killable=True,
        )
        if rc == tui.CMD_TIMEOUT_RC:
            return DiffPayload(raw="", notice=f"Timed out loading jj change {target.display_id} (press r to retry)")
        if rc != 0:
            return DiffPayload(raw="", notice=out.strip() or f"Failed to load jj change {target.display_id}")
        if not out.strip():
            return DiffPayload(raw="", notice="(empty change)")
        return _cap_diff_text(out)

    if target.kind == "commit_file":
        rc, out = tui.run_cmd(
            base + ["diff", "--git", "--color", "never", "--context", str(ctx), "-r", target.commit_id, "--"]
            + _pathspecs(target.path, target.old_path),
            repo_root,
            merge_stderr=True,
            timeout=DIFF_TIMEOUT,
            registry=registry,
            killable=True,
        )
        if rc == tui.CMD_TIMEOUT_RC:
            return DiffPayload(raw="", notice="Timed out loading file diff (press r to retry)")
        if rc != 0:
            return DiffPayload(raw="", notice=out.strip() or "Failed to load file diff")
        if not out.strip():
            return DiffPayload(raw="", notice="No diff for file in this change.")
        return _cap_diff_text(out)

    return DiffPayload(raw="", notice="Unknown diff target.")


def _fetch_git_diff(
    repo_root: str,
    target: DiffTarget,
    ctx: int,
    *,
    has_head: bool,
    untracked_paths: list[str],
    registry: tui.ProcessRegistry | None = None,
) -> DiffPayload:
    base = ["git", "--no-pager"]
    if target.kind == "all_changes":
        parts: list[str] = []
        truncated = False
        if has_head:
            rc, out = tui.run_cmd(
                base + ["diff", "HEAD", "--no-color", "-M", f"-U{ctx}"],
                repo_root,
                timeout=DIFF_TIMEOUT,
                registry=registry,
                killable=True,
            )
            if rc == tui.CMD_TIMEOUT_RC:
                return DiffPayload(raw="", notice="Timed out loading git diff (press r to retry)")
            if rc == 0 and out:
                parts.append(out)
        else:
            rc, out = tui.run_cmd(
                base + ["diff", "--cached", "--no-color", "-M", f"-U{ctx}"],
                repo_root,
                timeout=DIFF_TIMEOUT,
                registry=registry,
                killable=True,
            )
            if rc == tui.CMD_TIMEOUT_RC:
                return DiffPayload(raw="", notice="Timed out loading git diff (press r to retry)")
            if rc == 0 and out:
                parts.append(out)

        extra_untracked = 0
        for idx_u, upath in enumerate(untracked_paths):
            if idx_u >= MAX_ALL_UNTRACKED_FILES:
                extra_untracked = len(untracked_paths) - MAX_ALL_UNTRACKED_FILES
                truncated = True
                break
            if sum(len(p) for p in parts) >= MAX_DIFF_BYTES:
                truncated = True
                break
            up = _synthesize_untracked_diff(repo_root, upath)
            if up.raw and not up.is_plain_preview:
                parts.append(up.raw)
                truncated = truncated or up.truncated

        combined = "\n".join(p.rstrip("\n") for p in parts if p.strip())
        if not combined:
            return DiffPayload(raw="", notice="Working tree has no diff.")
        payload = _cap_diff_text(combined + "\n")
        if truncated and not payload.truncated:
            note = (
                f"Showing first {MAX_ALL_UNTRACKED_FILES} untracked files ({extra_untracked} more)"
                if extra_untracked
                else "Diff truncated for responsiveness"
            )
            return DiffPayload(raw=payload.raw, truncated=True, notice=note)
        return payload

    if target.kind == "file":
        if target.section == "untracked":
            return _synthesize_untracked_diff(repo_root, target.path)
        cmd = base + ["diff", "--no-color", "-M", f"-U{ctx}"]
        if target.section == "staged":
            cmd.append("--cached")
        cmd += ["--", *_pathspecs(target.path, target.old_path)]
        rc, out = tui.run_cmd(
            cmd, repo_root, merge_stderr=True, timeout=DIFF_TIMEOUT, registry=registry, killable=True
        )
        if rc == tui.CMD_TIMEOUT_RC:
            return DiffPayload(raw="", notice="Timed out loading git diff (press r to retry)")
        if rc != 0:
            return DiffPayload(raw="", notice=out.strip() or "Failed to load git diff")
        if out.strip():
            return _cap_diff_text(out)
        if target.conflict:
            return _read_conflict_preview(repo_root, target.path)
        return DiffPayload(raw="", notice="No diff for selected file.")

    if target.kind == "commit":
        rc, out = tui.run_cmd(
            base + ["show", "--no-color", "--stat", "-M", "--first-parent", f"-U{ctx}", "--format=medium", target.commit_id],
            repo_root,
            merge_stderr=True,
            timeout=DIFF_TIMEOUT,
            registry=registry,
            killable=True,
        )
        if rc == tui.CMD_TIMEOUT_RC:
            return DiffPayload(raw="", notice=f"Timed out loading commit {target.display_id} (press r to retry)")
        if rc != 0:
            return DiffPayload(raw="", notice=out.strip() or f"Failed to load commit {target.display_id}")
        if not out.strip():
            return DiffPayload(raw="", notice="(empty commit)")
        return _cap_diff_text(out)

    if target.kind == "commit_file":
        rc, out = tui.run_cmd(
            base
            + ["show", "--no-color", "-M", "--first-parent", f"-U{ctx}", "--format=", target.commit_id, "--"]
            + _pathspecs(target.path, target.old_path),
            repo_root,
            merge_stderr=True,
            timeout=DIFF_TIMEOUT,
            registry=registry,
            killable=True,
        )
        if rc == tui.CMD_TIMEOUT_RC:
            return DiffPayload(raw="", notice="Timed out loading commit file diff (press r to retry)")
        if rc != 0:
            return DiffPayload(raw="", notice=out.strip() or "Failed to load commit file diff")
        if not out.strip():
            return DiffPayload(raw="", notice="No diff for file in this commit.")
        return _cap_diff_text(out)

    return DiffPayload(raw="", notice="Unknown diff target.")
