"""Read-only git and jj VCS backend for tmux VCS popup (C-a g).

Zero external dependencies (Python 3.7+ stdlib only). Provides repo detection
(including colocated .jj + .git repos), structured working-copy changes,
paginated commit/change history, per-commit file listing, and unified diff
fetching with safe size/binary caps.

JJ snapshotting contract:
- Initial open and manual `r` refresh run `jj status` normally once so fresh
  working-copy edits appear immediately.
- All subsequent log, commit-file, diff, and show queries pass
  `--ignore-working-copy` so browsing is instant and never contends for the
  jj workspace lock.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lib import tui

CMD_TIMEOUT = 5.0
DIFF_TIMEOUT = 8.0
DEFAULT_COMMIT_LIMIT = 30
COMMIT_PAGE_STEP = 30
MAX_DIFF_BYTES = 512 * 1024
MAX_DIFF_LINES = 8000
MAX_UNTRACKED_BYTES = 256 * 1024
MAX_UNTRACKED_LINES = 2000
MAX_ALL_UNTRACKED_FILES = 20
FULL_CONTEXT_LINES = 999999

_SEP = "\x1f"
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
    'bookmarks.join(" ") ++ "\\x1f" ++ '
    'description.first_line() ++ "\\n"'
)

_JJ_FILES_TEMPLATE = (
    'self.diff().files().map(|f| "F\\x1f" ++ f.status_char() ++ "\\x1f" ++ '
    'f.source().path() ++ "\\x1f" ++ f.target().path() ++ "\\n").join("") ++ '
    'conflicted_files.map(|f| "C\\x1f" ++ f.path() ++ "\\n").join("")'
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
    refs: str = ""
    subject: str = ""
    is_working_copy: bool = False
    is_conflict: bool = False
    is_empty: bool = False
    is_root: bool = False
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


def parse_jj_log(output: str) -> list[CommitEntry]:
    """Parse structured `_JJ_LOG_TEMPLATE` output into CommitEntry rows."""
    commits: list[CommitEntry] = []
    for line in output.splitlines():
        if _SEP not in line:
            continue
        graph, rest = line.split(_SEP, 1)
        parts = rest.split(_SEP)
        if len(parts) < 8:
            continue
        change_id, commit_id, wc, conf, empty, is_root, bookmarks, subject = parts[:8]
        commits.append(
            CommitEntry(
                commit_id=commit_id.strip() or change_id.strip(),
                display_id=change_id.strip(),
                graph=graph,
                refs=bookmarks.strip(),
                subject=subject,
                is_working_copy=(wc == "1"),
                is_conflict=(conf == "1"),
                is_empty=(empty == "1"),
                is_root=(is_root == "1"),
            )
        )
    return commits


def parse_git_log(output: str) -> list[CommitEntry]:
    """Parse `git log --graph --format=%x1f%H%x1f%h%x1f%D%x1f%s` output."""
    commits: list[CommitEntry] = []
    for line in output.splitlines():
        if _SEP not in line:
            continue
        graph, rest = line.split(_SEP, 1)
        parts = rest.split(_SEP, 3)
        if len(parts) < 4:
            continue
        full_hash, short_hash, refs, subject = parts
        commits.append(
            CommitEntry(
                commit_id=full_hash.strip(),
                display_id=short_hash.strip(),
                graph=graph,
                refs=refs.strip(),
                subject=subject,
            )
        )
    return commits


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


def detect_repos(cwd: str | Path | None = None) -> tuple[str | None, str | None, str]:
    """Return (jj_root, git_root, target_cwd).

    If cwd is inside a non-colocated jj repo nested inside an outer parent git
    repo, `git_root` is suppressed so the outer repo never leaks in.
    """
    target = str(cwd) if cwd is not None else os.getcwd()
    jj_root: str | None = None
    git_root: str | None = None

    if shutil.which("jj"):
        rc_jj, out_jj = tui.run_cmd(["jj", "root"], target, timeout=CMD_TIMEOUT)
        if rc_jj == 0 and out_jj.strip():
            jj_root = out_jj.strip()

    if shutil.which("git"):
        rc_wt, wt_out = tui.run_cmd(["git", "rev-parse", "--is-inside-work-tree"], target, timeout=CMD_TIMEOUT)
        if rc_wt == 0 and wt_out.strip() == "true":
            rc_top, top_out = tui.run_cmd(["git", "rev-parse", "--show-toplevel"], target, timeout=CMD_TIMEOUT)
            git_root = top_out.strip() if (rc_top == 0 and top_out.strip()) else target

    if jj_root and git_root:
        try:
            jj_real = os.path.realpath(jj_root)
            git_real = os.path.realpath(git_root)
        except OSError:
            jj_real, git_real = jj_root, git_root
        if jj_real != git_real and not (Path(jj_root) / ".git").exists():
            git_root = None

    return jj_root, git_root, target


def _format_commit_plain_lines(commits: list[CommitEntry], *, fallback_lines: list[str] | None = None) -> list[str]:
    if not commits:
        return list(fallback_lines or [])
    out: list[str] = []
    for c in commits:
        parts = [f"{c.graph}{c.display_id}"]
        if c.refs:
            parts.append(f"({c.refs})")
        if c.is_conflict:
            parts.append("(conflict)")
        if c.subject:
            parts.append(c.subject)
        elif c.is_empty:
            parts.append("(empty)")
        out.append(" ".join(parts))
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


def load_repo_snapshot(
    cwd: str | Path | None = None,
    *,
    prefer_vcs: str | None = None,
    commit_limit: int = DEFAULT_COMMIT_LIMIT,
    snapshot_wc: bool = True,
) -> RepoSnapshot:
    """Detect jj/git in `cwd` and load a structured snapshot."""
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
) -> RepoSnapshot:
    st_cmd = ["jj", "--no-pager"]
    if not snapshot_wc:
        st_cmd.append("--ignore-working-copy")
    st_cmd += ["status", "--color", "never"]
    _, st_out = tui.run_cmd(st_cmd, cwd, merge_stderr=True, timeout=CMD_TIMEOUT)
    status_lines = _trim_trailing_blank(st_out.splitlines())
    meta, fallback_changes = parse_jj_status_full(status_lines)

    # Fetch exact working-copy file list + conflicts with --ignore-working-copy.
    rc_files, files_out = tui.run_cmd(
        [
            "jj",
            "--no-pager",
            "--ignore-working-copy",
            "log",
            "--no-graph",
            "--color",
            "never",
            "-r",
            "@",
            "-T",
            _JJ_FILES_TEMPLATE,
        ],
        repo_root,
        timeout=CMD_TIMEOUT,
    )
    if rc_files == 0 and (_SEP in files_out or (meta.get("clean") and not meta.get("conflict"))):
        changes = parse_jj_files_template(files_out)
    else:
        changes = fallback_changes

    # Fetch recent changes (+1 to detect whether more history exists).
    rc_log, log_out = tui.run_cmd(
        [
            "jj",
            "--no-pager",
            "--ignore-working-copy",
            "log",
            "--color",
            "never",
            "--limit",
            str(commit_limit + 1),
            "-T",
            _JJ_LOG_TEMPLATE,
        ],
        repo_root,
        merge_stderr=True,
        timeout=CMD_TIMEOUT,
    )
    parsed_commits = parse_jj_log(log_out) if rc_log == 0 else []
    has_more = len(parsed_commits) > commit_limit
    commits = parsed_commits[:commit_limit]
    if commits:
        log_lines = _format_commit_plain_lines(commits)
    else:
        log_lines = _trim_trailing_blank(log_out.splitlines())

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
    )


def _load_git_snapshot(
    cwd: str,
    repo_root: str,
    available_vcs: tuple[str, ...],
    *,
    commit_limit: int,
) -> RepoSnapshot:
    rc_p, p_out = tui.run_cmd(
        ["git", "--no-pager", "status", "--porcelain=v2", "--branch", "--untracked-files=all", "-z"],
        repo_root,
        timeout=CMD_TIMEOUT,
    )
    meta, changes = parse_git_porcelain_full(p_out if rc_p == 0 else "")
    status_lines = _format_git_status_plain_lines(meta, changes)

    has_head = (
        (not meta["unborn"])
        if meta["parsed"]
        else (tui.run_cmd(["git", "rev-parse", "--verify", "HEAD"], repo_root, timeout=CMD_TIMEOUT)[0] == 0)
    )
    commits: list[CommitEntry] = []
    has_more = False
    if has_head:
        rc_log, log_out = tui.run_cmd(
            [
                "git",
                "--no-pager",
                "log",
                "--graph",
                "--date-order",
                f"--format={_SEP}%H{_SEP}%h{_SEP}%D{_SEP}%s",
                "-n",
                str(commit_limit + 1),
            ],
            repo_root,
            timeout=CMD_TIMEOUT,
        )
        parsed = parse_git_log(log_out) if rc_log == 0 else []
        has_more = len(parsed) > commit_limit
        commits = parsed[:commit_limit]
        log_lines = _format_commit_plain_lines(commits)
    else:
        log_lines = [f"{tui.DIM}(no commits yet){tui.RESET}"]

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
    )


def load_commit_files(vcs: str, repo_root: str, commit_id: str) -> list[FileChange]:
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
        )
        if rc == 0 and _SEP in out:
            return parse_jj_files_template(out, commit_id=commit_id)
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
) -> DiffPayload:
    """Fetch raw unified diff (or commit show / untracked preview) for `target`."""
    ctx = max(0, int(context))
    if target.vcs == "jj":
        return _fetch_jj_diff(repo_root, target, ctx, conflict_paths=conflict_paths or [])
    if target.vcs == "git":
        return _fetch_git_diff(
            repo_root,
            target,
            ctx,
            has_head=has_head,
            untracked_paths=untracked_paths or [],
        )
    return DiffPayload(raw="", notice="Unsupported VCS")


def _fetch_jj_diff(
    repo_root: str,
    target: DiffTarget,
    ctx: int,
    *,
    conflict_paths: list[str],
) -> DiffPayload:
    base = ["jj", "--no-pager", "--ignore-working-copy"]
    if target.kind == "all_changes":
        rc, out = tui.run_cmd(
            base + ["diff", "--git", "--color", "never", "--context", str(ctx), "-r", "@"],
            repo_root,
            merge_stderr=True,
            timeout=DIFF_TIMEOUT,
        )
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
        )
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
        )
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
        )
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
            )
            if rc == 0 and out:
                parts.append(out)
        else:
            rc, out = tui.run_cmd(
                base + ["diff", "--cached", "--no-color", "-M", f"-U{ctx}"],
                repo_root,
                timeout=DIFF_TIMEOUT,
            )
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
        rc, out = tui.run_cmd(cmd, repo_root, merge_stderr=True, timeout=DIFF_TIMEOUT)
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
        )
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
        )
        if rc != 0:
            return DiffPayload(raw="", notice=out.strip() or "Failed to load commit file diff")
        if not out.strip():
            return DiffPayload(raw="", notice="No diff for file in this commit.")
        return _cap_diff_text(out)

    return DiffPayload(raw="", notice="Unknown diff target.")
