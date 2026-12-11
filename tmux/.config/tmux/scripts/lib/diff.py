"""Pure-Python unified diff parser and Solarized-safe TUI renderer.

Zero external dependencies (Python 3.7+ stdlib only). Renders unified diffs
produced by both `git` and `jj --git` with:
- Styled commit metadata & diffstat headers
- File header dividers with +add/-del counts and binary/rename badges
- Dual old/new line-number gutters
- Intra-line word-level emphasis via difflib.SequenceMatcher
- Unified view (soft-wrap or horizontal scroll) and side-by-side split view
- In-diff search highlighting and hunk/file/line-number anchor maps
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from lib import tui
from lib.tui import (
    BLUE,
    BOLD,
    BOLD_BLUE,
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
    YELLOW,
)

EMPH_ADD = "\033[1;4;32m"
EMPH_DEL = "\033[1;4;31m"
MATCH_STYLE = "\033[7;33m"
ACTIVE_MATCH_STYLE = "\033[1;7;36m"

MIN_SPLIT_DIFF_WIDTH = 80
MAX_WORD_DIFF_LINE_LEN = 400
MAX_WORD_DIFF_BLOCK = 25

_DIFF_GIT_RE = re.compile(r"^diff --git (?:a/|\"a/)(.+?) (?:b/|\"b/)(.+)$")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_STAT_LINE_RE = re.compile(r"^(\s*.+?\s+\|\s+\d+\s+)([+-]+)(\s*)$")
_WORD_TOK_RE = re.compile(r"\w+|\s+|[^\w\s]+")
_CONFLICT_MARKER_RE = re.compile(r"^(<{7}|={7}|>{7}|%{7}|\+{7}|\\{7})")


@dataclass(frozen=True)
class DiffLine:
    """One line inside a parsed unified diff hunk."""

    kind: str  # ' ', '-', '+', '\\'
    text: str
    old_no: int | None = None
    new_no: int | None = None


@dataclass
class DiffHunk:
    """A single `@@ ... @@` hunk inside a DiffFile."""

    header: str
    old_start: int
    new_start: int
    func_ctx: str = ""
    lines: list[DiffLine] = field(default_factory=list)


@dataclass
class DiffFile:
    """A single file section inside a parsed unified diff."""

    old_path: str
    new_path: str
    status: str = "M"  # M, A, D, R, C
    is_binary: bool = False
    additions: int = 0
    deletions: int = 0
    meta_lines: list[str] = field(default_factory=list)
    hunks: list[DiffHunk] = field(default_factory=list)

    @property
    def display_path(self) -> str:
        if self.old_path and self.new_path and self.old_path != self.new_path:
            return f"{self.old_path} -> {self.new_path}"
        return self.new_path or self.old_path

    @property
    def target_path(self) -> str:
        return self.new_path or self.old_path

    @property
    def max_line_no(self) -> int:
        mx = 1
        for h in self.hunks:
            for ln in h.lines:
                if ln.old_no and ln.old_no > mx:
                    mx = ln.old_no
                if ln.new_no and ln.new_no > mx:
                    mx = ln.new_no
        return mx


@dataclass
class ParsedDiff:
    """Structured representation of a unified diff (plus optional commit header)."""

    header_lines: list[str] = field(default_factory=list)
    files: list[DiffFile] = field(default_factory=list)
    plain_preview_lines: list[str] = field(default_factory=list)
    is_plain_preview: bool = False
    truncated: bool = False
    notice: str = ""


@dataclass
class RenderedDiff:
    """Rendered viewport-ready diff document with navigation anchors."""

    lines: list[str]
    plain_lines: list[str]
    file_anchors: list[int]
    hunk_anchors: list[int]
    line_numbers: list[int | None]
    file_paths: list[str]
    match_rows: list[int]
    effective_mode: str = "unified"  # unified | split


def _clean_diff_path(raw: str, prefix: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
        try:
            s = bytes(s, "utf-8").decode("unicode_escape").encode("latin1").decode("utf-8", errors="replace")
        except (UnicodeDecodeError, ValueError):
            pass
    if s == "/dev/null":
        return ""
    if s.startswith(prefix):
        s = s[len(prefix) :]
    return s


def _parse_diff_git_header(line: str) -> tuple[str, str]:
    rest = line[len("diff --git ") :]
    # Fast path for standard unquoted `a/<p> b/<p>` when both sides match
    if rest.startswith("a/") and " b/" in rest:
        # Try symmetrical split first (handles paths with spaces reliably!)
        mid = len(rest) // 2
        if rest[mid : mid + 1] == " " and rest[mid + 1 : mid + 3] == "b/":
            left = rest[2:mid]
            right = rest[mid + 3 :]
            if left == right:
                return left, right
        a_part, b_part = rest.split(" b/", 1)
        return _clean_diff_path(a_part, "a/"), _clean_diff_path("b/" + b_part, "b/")
    m = _DIFF_GIT_RE.match(line)
    if m:
        return _clean_diff_path(m.group(1), "a/"), _clean_diff_path(m.group(2), "b/")
    return "", ""


def parse_unified_diff(
    raw_text: str,
    *,
    is_plain_preview: bool = False,
    truncated: bool = False,
    notice: str = "",
) -> ParsedDiff:
    """Parse raw `git` or `jj --git` diff/show output into a ParsedDiff."""
    if is_plain_preview:
        return ParsedDiff(
            plain_preview_lines=raw_text.splitlines(),
            is_plain_preview=True,
            truncated=truncated,
            notice=notice,
        )

    parsed = ParsedDiff(truncated=truncated, notice=notice)
    if not raw_text:
        return parsed

    cur_file: DiffFile | None = None
    cur_hunk: DiffHunk | None = None
    old_no = 0
    new_no = 0

    for line in raw_text.splitlines():
        if line.startswith("diff --git "):
            old_p, new_p = _parse_diff_git_header(line)
            cur_file = DiffFile(old_path=old_p, new_path=new_p)
            parsed.files.append(cur_file)
            cur_hunk = None
            continue

        if cur_file is None:
            parsed.header_lines.append(line)
            continue

        if cur_hunk is None:
            if line.startswith("new file mode"):
                cur_file.status = "A"
                cur_file.meta_lines.append(line)
            elif line.startswith("deleted file mode"):
                cur_file.status = "D"
                cur_file.meta_lines.append(line)
            elif line.startswith("rename from "):
                cur_file.status = "R"
                cur_file.old_path = line[len("rename from ") :].strip()
                cur_file.meta_lines.append(line)
            elif line.startswith("rename to "):
                cur_file.status = "R"
                cur_file.new_path = line[len("rename to ") :].strip()
                cur_file.meta_lines.append(line)
            elif line.startswith("copy from "):
                cur_file.status = "C"
                cur_file.old_path = line[len("copy from ") :].strip()
                cur_file.meta_lines.append(line)
            elif line.startswith("copy to "):
                cur_file.status = "C"
                cur_file.new_path = line[len("copy to ") :].strip()
                cur_file.meta_lines.append(line)
            elif line.startswith(("Binary files ", "GIT binary patch")):
                cur_file.is_binary = True
                cur_file.meta_lines.append(line)
            elif line.startswith("--- "):
                p = _clean_diff_path(line[4:], "a/")
                if p:
                    cur_file.old_path = p
            elif line.startswith("+++ "):
                p = _clean_diff_path(line[4:], "b/")
                if p:
                    cur_file.new_path = p
            elif line.startswith("@@ "):
                m = _HUNK_RE.match(line)
                if m:
                    old_no = int(m.group(1))
                    new_no = int(m.group(3))
                    cur_hunk = DiffHunk(
                        header=line,
                        old_start=old_no,
                        new_start=new_no,
                        func_ctx=m.group(5).strip(),
                    )
                    cur_file.hunks.append(cur_hunk)
            elif line.startswith(("old mode ", "new mode ", "similarity index ")):
                cur_file.meta_lines.append(line)
            continue

        # Inside an active hunk
        if line.startswith("@@ "):
            m = _HUNK_RE.match(line)
            if m:
                old_no = int(m.group(1))
                new_no = int(m.group(3))
                cur_hunk = DiffHunk(
                    header=line,
                    old_start=old_no,
                    new_start=new_no,
                    func_ctx=m.group(5).strip(),
                )
                cur_file.hunks.append(cur_hunk)
                continue

        if line.startswith("+"):
            cur_hunk.lines.append(DiffLine(kind="+", text=line[1:], old_no=None, new_no=new_no))
            new_no += 1
            cur_file.additions += 1
        elif line.startswith("-"):
            cur_hunk.lines.append(DiffLine(kind="-", text=line[1:], old_no=old_no, new_no=None))
            old_no += 1
            cur_file.deletions += 1
        elif line.startswith(" "):
            cur_hunk.lines.append(DiffLine(kind=" ", text=line[1:], old_no=old_no, new_no=new_no))
            old_no += 1
            new_no += 1
        elif line.startswith("\\"):
            cur_hunk.lines.append(DiffLine(kind="\\", text=line, old_no=None, new_no=None))
        elif line == "":
            # Some diffs omit leading space on empty context lines
            cur_hunk.lines.append(DiffLine(kind=" ", text="", old_no=old_no, new_no=new_no))
            old_no += 1
            new_no += 1
        else:
            # Unexpected non-hunk line (e.g., trailing note)
            cur_hunk.lines.append(DiffLine(kind=" ", text=line, old_no=None, new_no=None))

    while parsed.header_lines and not parsed.header_lines[-1].strip():
        parsed.header_lines.pop()

    return parsed


def _word_diff_spans(old_text: str, new_text: str) -> tuple[list[tuple[str, bool]], list[tuple[str, bool]]] | None:
    """Compute word-level changed spans for a paired (- / +) line, or None if dissimilar."""
    if not old_text or not new_text:
        return None
    if len(old_text) > MAX_WORD_DIFF_LINE_LEN or len(new_text) > MAX_WORD_DIFF_LINE_LEN:
        return None
    old_toks = _WORD_TOK_RE.findall(old_text)
    new_toks = _WORD_TOK_RE.findall(new_text)
    if not old_toks or not new_toks:
        return None
    sm = difflib.SequenceMatcher(None, old_toks, new_toks, autojunk=False)
    if sm.quick_ratio() < 0.35 or sm.ratio() < 0.35:
        return None

    old_spans: list[tuple[str, bool]] = []
    new_spans: list[tuple[str, bool]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            if i1 < i2:
                old_spans.append(("".join(old_toks[i1:i2]), False))
            if j1 < j2:
                new_spans.append(("".join(new_toks[j1:j2]), False))
        elif tag == "replace":
            if i1 < i2:
                old_spans.append(("".join(old_toks[i1:i2]), True))
            if j1 < j2:
                new_spans.append(("".join(new_toks[j1:j2]), True))
        elif tag == "delete":
            if i1 < i2:
                old_spans.append(("".join(old_toks[i1:i2]), True))
        elif tag == "insert":
            if j1 < j2:
                new_spans.append(("".join(new_toks[j1:j2]), True))
    return old_spans, new_spans


def _style_spans(spans: list[tuple[str, bool]] | None, fallback_text: str, base_color: str, emph_color: str) -> str:
    if not spans:
        return f"{base_color}{fallback_text}{RESET}" if fallback_text else ""
    out: list[str] = []
    for chunk, changed in spans:
        if not chunk:
            continue
        color = emph_color if changed else base_color
        out.append(f"{color}{chunk}{RESET}")
    return "".join(out)


def _pair_hunk_lines(
    lines: list[DiffLine],
) -> list[tuple[DiffLine | None, DiffLine | None, list[tuple[str, bool]] | None, list[tuple[str, bool]] | None]]:
    """Group hunk lines into aligned (old_line, new_line, old_spans, new_spans) rows."""
    out: list[tuple[DiffLine | None, DiffLine | None, list[tuple[str, bool]] | None, list[tuple[str, bool]] | None]] = []
    idx = 0
    n = len(lines)
    while idx < n:
        ln = lines[idx]
        if ln.kind in (" ", "\\"):
            out.append((ln, ln, None, None))
            idx += 1
            continue

        dels: list[DiffLine] = []
        adds: list[DiffLine] = []
        while idx < n and lines[idx].kind == "-":
            dels.append(lines[idx])
            idx += 1
        while idx < n and lines[idx].kind == "+":
            adds.append(lines[idx])
            idx += 1

        paired = min(len(dels), len(adds))
        do_word = paired > 0 and len(dels) <= MAX_WORD_DIFF_BLOCK and len(adds) <= MAX_WORD_DIFF_BLOCK
        total = max(len(dels), len(adds))
        for k in range(total):
            d = dels[k] if k < len(dels) else None
            a = adds[k] if k < len(adds) else None
            d_sp = a_sp = None
            if do_word and d is not None and a is not None:
                res = _word_diff_spans(d.text, a.text)
                if res is not None:
                    d_sp, a_sp = res
            out.append((d, a, d_sp, a_sp))
    return out


def _style_commit_header_line(line: str) -> str:
    """Style git/jj commit preamble and diffstat lines using 16-color ANSI."""
    if not line.strip():
        return ""
    if line.startswith(("commit ", "Commit ID:")):
        return f"{BOLD_YELLOW}{line}{RESET}"
    if line.startswith("Change ID:"):
        return f"{BOLD_BLUE}{line}{RESET}"
    if line.startswith(("Bookmarks:", "Tags:")):
        return f"{MAGENTA}{line}{RESET}"
    if line.startswith(("Author:", "Author   :", "Committer:", "Date:", "Merge:")):
        return f"{DIM}{line}{RESET}"
    if line.startswith("    "):
        return f"{BOLD}{line}{RESET}"
    m_stat = _STAT_LINE_RE.match(line)
    if m_stat:
        prefix, bar, suffix = m_stat.groups()
        styled_bar = "".join(f"{GREEN}+{RESET}" if ch == "+" else f"{RED}-{RESET}" for ch in bar)
        return f"{DIM}{prefix}{RESET}{styled_bar}{suffix}"
    if "file changed" in line or "files changed" in line:
        return f"{DIM}{line}{RESET}"
    return line


def _format_file_header(df: DiffFile, width: int) -> str:
    """Format a file banner divider: `─── path/to/file.py (+12 -4) ───`."""
    status_meta = {
        "A": ("A", GREEN),
        "D": ("D", RED),
        "R": ("R", CYAN),
        "C": ("C", CYAN),
        "M": ("M", YELLOW),
    }
    badge, badge_color = status_meta.get(df.status, ("M", YELLOW))
    stats_plain = ""
    stats_styled = ""
    if df.is_binary:
        stats_plain = " [binary]"
        stats_styled = f" {MAGENTA}[binary]{RESET}"
    elif df.additions or df.deletions:
        parts_p: list[str] = []
        parts_s: list[str] = []
        if df.additions:
            parts_p.append(f"+{df.additions}")
            parts_s.append(f"{GREEN}+{df.additions}{RESET}")
        if df.deletions:
            parts_p.append(f"-{df.deletions}")
            parts_s.append(f"{RED}-{df.deletions}{RESET}")
        stats_plain = f" ({' '.join(parts_p)})"
        stats_styled = f" {DIM}({RESET}{' '.join(parts_s)}{DIM}){RESET}"

    label_budget = max(8, width - 8 - tui.display_width(stats_plain))
    path_disp = tui.truncate_plain(df.display_path, label_budget)
    plain_core = f" ─── {badge} {path_disp}{stats_plain} "
    fill = max(0, width - tui.display_width(plain_core) - 1)
    return (
        f"{DIM} ─── {RESET}{badge_color}{BOLD}{badge}{RESET} "
        f"{BOLD}{path_disp}{RESET}{stats_styled}"
        f"{DIM} {'─' * fill} {RESET}"
    )


def _highlight_search_in_ansi(line: str, query_lower: str, *, active: bool) -> str:
    """Highlight case-insensitive occurrences of `query_lower` in an ANSI-styled line."""
    if not query_lower:
        return line
    plain = tui.strip_ansi(line)
    plain_low = plain.lower()
    if query_lower not in plain_low:
        return line

    # Find non-overlapping visible character ranges in `plain`
    ranges: list[tuple[int, int]] = []
    qlen = len(query_lower)
    start = 0
    while True:
        idx = plain_low.find(query_lower, start)
        if idx < 0:
            break
        ranges.append((idx, idx + qlen))
        start = idx + qlen
    if not ranges:
        return line

    hl = ACTIVE_MATCH_STYLE if active else MATCH_STYLE
    out: list[str] = []
    active_sgr: list[str] = []
    in_hl = False
    r_idx = 0
    vis_idx = 0
    pos = 0
    n = len(line)

    while pos < n:
        if line[pos] == "\x1b":
            m = tui._ANSI_ESC_RE.match(line, pos)
            if m:
                seq = m.group(0)
                sgr = tui._SGR_RE.match(seq)
                if sgr:
                    if tui._sgr_resets(sgr.group(1)):
                        active_sgr.clear()
                    else:
                        active_sgr.append(seq)
                if not in_hl:
                    out.append(seq)
                pos = m.end()
                continue
            pos += 1
            continue

        while r_idx < len(ranges) and vis_idx >= ranges[r_idx][1]:
            if in_hl:
                out.append(RESET)
                if active_sgr:
                    out.extend(active_sgr)
                in_hl = False
            r_idx += 1

        if r_idx < len(ranges) and vis_idx == ranges[r_idx][0] and not in_hl:
            out.append(hl)
            in_hl = True

        out.append(line[pos])
        vis_idx += 1
        pos += 1

        if in_hl and r_idx < len(ranges) and vis_idx >= ranges[r_idx][1]:
            out.append(RESET)
            if active_sgr:
                out.extend(active_sgr)
            in_hl = False
            r_idx += 1

    if in_hl:
        out.append(RESET)
    return "".join(out)


def _finalize_search(
    lines: list[str],
    plain_lines: list[str],
    search_query: str,
    active_match_row: int,
) -> tuple[list[str], list[int]]:
    q = search_query.strip().lower()
    if not q:
        return lines, []
    match_rows = [i for i, pl in enumerate(plain_lines) if q in pl.lower()]
    if not match_rows:
        return lines, []
    highlighted = list(lines)
    for row in match_rows:
        highlighted[row] = _highlight_search_in_ansi(highlighted[row], q, active=(row == active_match_row))
    return highlighted, match_rows


def _render_plain_preview(
    parsed: ParsedDiff,
    width: int,
    *,
    wrap: bool,
    hscroll: int,
    search_query: str,
    active_match_row: int,
) -> RenderedDiff:
    lines: list[str] = []
    plain_lines: list[str] = []
    line_numbers: list[int | None] = []
    file_paths: list[str] = []
    num_w = max(3, len(str(max(1, len(parsed.plain_preview_lines)))))
    gutter_w = num_w + 3
    code_w = max(8, width - gutter_w)

    for idx, raw in enumerate(parsed.plain_preview_lines, 1):
        gutter = f"{DIM}{idx:>{num_w}} │{RESET} "
        if _CONFLICT_MARKER_RE.match(raw):
            styled = f"{BOLD_YELLOW}{raw}{RESET}"
        else:
            styled = raw
        if wrap:
            segs = tui.wrap_ansi_line(styled, code_w)
            cont_gutter = f"{DIM}{' ' * num_w} ·{RESET} "
            for s_i, seg in enumerate(segs):
                full = (gutter if s_i == 0 else cont_gutter) + seg
                lines.append(full)
                plain_lines.append(tui.strip_ansi(full))
                line_numbers.append(idx)
                file_paths.append("")
        else:
            full = gutter + tui.slice_ansi_line(styled, hscroll, code_w)
            lines.append(full)
            plain_lines.append(tui.strip_ansi(full))
            line_numbers.append(idx)
            file_paths.append("")

    if parsed.notice:
        lines.append("")
        plain_lines.append("")
        line_numbers.append(None)
        file_paths.append("")
        note = f" {YELLOW}{parsed.notice}{RESET}"
        lines.append(note)
        plain_lines.append(tui.strip_ansi(note))
        line_numbers.append(None)
        file_paths.append("")

    lines, match_rows = _finalize_search(lines, plain_lines, search_query, active_match_row)
    return RenderedDiff(
        lines=lines,
        plain_lines=plain_lines,
        file_anchors=[],
        hunk_anchors=[],
        line_numbers=line_numbers,
        file_paths=file_paths,
        match_rows=match_rows,
        effective_mode="unified",
    )


def render_unified(
    parsed: ParsedDiff,
    width: int,
    *,
    wrap: bool = True,
    hscroll: int = 0,
    search_query: str = "",
    active_match_row: int = -1,
) -> RenderedDiff:
    """Render a ParsedDiff in unified mode with dual gutters and inline word diff."""
    width = max(20, width)
    if parsed.is_plain_preview:
        return _render_plain_preview(
            parsed,
            width,
            wrap=wrap,
            hscroll=hscroll,
            search_query=search_query,
            active_match_row=active_match_row,
        )

    lines: list[str] = []
    plain_lines: list[str] = []
    file_anchors: list[int] = []
    hunk_anchors: list[int] = []
    line_numbers: list[int | None] = []
    file_paths: list[str] = []

    def _emit(styled: str, *, lineno: int | None = None, fpath: str = "") -> int:
        idx = len(lines)
        lines.append(styled)
        plain_lines.append(tui.strip_ansi(styled))
        line_numbers.append(lineno)
        file_paths.append(fpath)
        return idx

    # Commit preamble & diffstat
    if parsed.header_lines:
        content_w = max(8, width - 2)
        for hline in parsed.header_lines:
            styled = _style_commit_header_line(hline)
            if not styled:
                _emit("")
            elif wrap:
                for seg in tui.wrap_ansi_line(styled, content_w):
                    _emit(f" {seg}")
            else:
                _emit(f" {tui.slice_ansi_line(styled, hscroll, content_w)}")
        if parsed.files:
            _emit("")

    for f_idx, df in enumerate(parsed.files):
        if f_idx > 0:
            _emit("")
        fpath = df.target_path
        hdr_row = _emit(_format_file_header(df, width), lineno=1, fpath=fpath)
        file_anchors.append(hdr_row)

        if df.is_binary:
            _emit(f" {DIM}Binary file differs{RESET}", fpath=fpath)
            continue

        if not df.hunks:
            if df.meta_lines:
                for ml in df.meta_lines:
                    _emit(f" {DIM}{tui.truncate_plain(ml, max(8, width - 2))}{RESET}", fpath=fpath)
            else:
                _emit(f" {DIM}(no content changes){RESET}", fpath=fpath)
            continue

        num_w = max(3, len(str(df.max_line_no)))
        gutter_w = num_w * 2 + 5  # ` <old> <new> │ `
        code_w = max(8, width - gutter_w - 1)  # -1 for +/-/space sign
        cont_gutter = f"{DIM} {' ' * (num_w * 2 + 1)} ·{RESET}  "

        for h_idx, hunk in enumerate(df.hunks):
            if h_idx > 0:
                _emit(f"{DIM} {' ' * (num_w * 2 + 2)}⋮{RESET}", fpath=fpath)
            h_hdr = f" {CYAN}{tui.truncate_plain(hunk.header, max(8, width - 2))}{RESET}"
            hunk_anchors.append(_emit(h_hdr, lineno=hunk.new_start or hunk.old_start, fpath=fpath))

            # Build per-line word spans while preserving sequential unified order (- block then + block)
            idx = 0
            hlines = hunk.lines
            hn = len(hlines)
            while idx < hn:
                ln = hlines[idx]
                if ln.kind in (" ", "\\"):
                    batch: list[tuple[DiffLine, list[tuple[str, bool]] | None]] = [(ln, None)]
                    idx += 1
                else:
                    dels: list[DiffLine] = []
                    adds: list[DiffLine] = []
                    while idx < hn and hlines[idx].kind == "-":
                        dels.append(hlines[idx])
                        idx += 1
                    while idx < hn and hlines[idx].kind == "+":
                        adds.append(hlines[idx])
                        idx += 1
                    paired = min(len(dels), len(adds))
                    do_word = paired > 0 and len(dels) <= MAX_WORD_DIFF_BLOCK and len(adds) <= MAX_WORD_DIFF_BLOCK
                    del_spans: list[list[tuple[str, bool]] | None] = [None] * len(dels)
                    add_spans: list[list[tuple[str, bool]] | None] = [None] * len(adds)
                    if do_word:
                        for k in range(paired):
                            res = _word_diff_spans(dels[k].text, adds[k].text)
                            if res is not None:
                                del_spans[k], add_spans[k] = res
                    batch = [(dels[k], del_spans[k]) for k in range(len(dels))] + [
                        (adds[k], add_spans[k]) for k in range(len(adds))
                    ]

                for item, spans in batch:
                    old_s = str(item.old_no) if item.old_no is not None else ""
                    new_s = str(item.new_no) if item.new_no is not None else ""
                    gutter = f"{DIM} {old_s:>{num_w}} {new_s:>{num_w}} │{RESET} "
                    src_line = item.new_no if item.new_no is not None else item.old_no

                    if item.kind == "+":
                        sign = f"{GREEN}+{RESET}"
                        code_styled = _style_spans(spans, item.text, GREEN, EMPH_ADD)
                    elif item.kind == "-":
                        sign = f"{RED}-{RESET}"
                        code_styled = _style_spans(spans, item.text, RED, EMPH_DEL)
                    elif item.kind == "\\":
                        sign = " "
                        code_styled = f"{DIM}{item.text}{RESET}"
                    else:
                        sign = " "
                        code_styled = item.text

                    if wrap:
                        segs = tui.wrap_ansi_line(code_styled, code_w)
                        for s_i, seg in enumerate(segs):
                            prefix = (gutter + sign) if s_i == 0 else cont_gutter
                            _emit(prefix + seg, lineno=src_line, fpath=fpath)
                    else:
                        sliced = tui.slice_ansi_line(code_styled, hscroll, code_w)
                        _emit(gutter + sign + sliced, lineno=src_line, fpath=fpath)

    if parsed.notice:
        if lines:
            _emit("")
        _emit(f" {YELLOW}{parsed.notice}{RESET}")

    lines, match_rows = _finalize_search(lines, plain_lines, search_query, active_match_row)
    return RenderedDiff(
        lines=lines,
        plain_lines=plain_lines,
        file_anchors=file_anchors,
        hunk_anchors=hunk_anchors,
        line_numbers=line_numbers,
        file_paths=file_paths,
        match_rows=match_rows,
        effective_mode="unified",
    )


def render_side_by_side(
    parsed: ParsedDiff,
    width: int,
    *,
    hscroll: int = 0,
    search_query: str = "",
    active_match_row: int = -1,
) -> RenderedDiff:
    """Render a ParsedDiff in side-by-side split mode (falls back to unified if narrow)."""
    width = max(20, width)
    if parsed.is_plain_preview or width < MIN_SPLIT_DIFF_WIDTH:
        return render_unified(
            parsed,
            width,
            wrap=True,
            hscroll=hscroll,
            search_query=search_query,
            active_match_row=active_match_row,
        )

    lines: list[str] = []
    plain_lines: list[str] = []
    file_anchors: list[int] = []
    hunk_anchors: list[int] = []
    line_numbers: list[int | None] = []
    file_paths: list[str] = []

    def _emit(styled: str, *, lineno: int | None = None, fpath: str = "") -> int:
        idx = len(lines)
        lines.append(styled)
        plain_lines.append(tui.strip_ansi(styled))
        line_numbers.append(lineno)
        file_paths.append(fpath)
        return idx

    # Commit preamble & diffstat span full diff width
    if parsed.header_lines:
        content_w = max(8, width - 2)
        for hline in parsed.header_lines:
            styled = _style_commit_header_line(hline)
            if not styled:
                _emit("")
            else:
                for seg in tui.wrap_ansi_line(styled, content_w):
                    _emit(f" {seg}")
        if parsed.files:
            _emit("")

    center_sep = f"{DIM} │ {RESET}"
    left_w = (width - 3) // 2
    right_w = width - 3 - left_w

    for f_idx, df in enumerate(parsed.files):
        if f_idx > 0:
            _emit("")
        fpath = df.target_path
        hdr_row = _emit(_format_file_header(df, width), lineno=1, fpath=fpath)
        file_anchors.append(hdr_row)

        if df.is_binary:
            _emit(f" {DIM}Binary file differs{RESET}", fpath=fpath)
            continue

        if not df.hunks:
            if df.meta_lines:
                for ml in df.meta_lines:
                    _emit(f" {DIM}{tui.truncate_plain(ml, max(8, width - 2))}{RESET}", fpath=fpath)
            else:
                _emit(f" {DIM}(no content changes){RESET}", fpath=fpath)
            continue

        num_w = max(3, len(str(df.max_line_no)))
        left_gutter_w = num_w + 4  # ` <no> │ `
        right_gutter_w = num_w + 3  # `<no> │ `
        left_code_w = max(4, left_w - left_gutter_w - 1)
        right_code_w = max(4, right_w - right_gutter_w - 1)
        blank_left = tui.pad_ansi_line(f"{DIM} {' ' * num_w} │{RESET}", left_w)
        blank_right = tui.pad_ansi_line(f"{DIM}{' ' * num_w} │{RESET}", right_w)

        for h_idx, hunk in enumerate(df.hunks):
            if h_idx > 0:
                _emit(f"{DIM}{' ' * (left_w + 1)}⋮{RESET}", fpath=fpath)
            h_hdr = f" {CYAN}{tui.truncate_plain(hunk.header, max(8, width - 2))}{RESET}"
            hunk_anchors.append(_emit(h_hdr, lineno=hunk.new_start or hunk.old_start, fpath=fpath))

            for old_ln, new_ln, old_sp, new_sp in _pair_hunk_lines(hunk.lines):
                if old_ln is not None:
                    o_no = str(old_ln.old_no) if old_ln.old_no is not None else ""
                    if old_ln.kind == "-":
                        o_sign = f"{RED}-{RESET}"
                        o_code = _style_spans(old_sp, old_ln.text, RED, EMPH_DEL)
                    elif old_ln.kind == "\\":
                        o_sign = " "
                        o_code = f"{DIM}{old_ln.text}{RESET}"
                    else:
                        o_sign = " "
                        o_code = old_ln.text
                    o_sliced = tui.slice_ansi_line(o_code, hscroll, left_code_w)
                    left_cell = tui.pad_ansi_line(f"{DIM} {o_no:>{num_w}} │{RESET} {o_sign}{o_sliced}", left_w)
                else:
                    left_cell = blank_left

                if new_ln is not None:
                    n_no = str(new_ln.new_no) if new_ln.new_no is not None else ""
                    if new_ln.kind == "+":
                        n_sign = f"{GREEN}+{RESET}"
                        n_code = _style_spans(new_sp, new_ln.text, GREEN, EMPH_ADD)
                    elif new_ln.kind == "\\":
                        n_sign = " "
                        n_code = f"{DIM}{new_ln.text}{RESET}"
                    else:
                        n_sign = " "
                        n_code = new_ln.text
                    n_sliced = tui.slice_ansi_line(n_code, hscroll, right_code_w)
                    right_cell = tui.pad_ansi_line(f"{DIM}{n_no:>{num_w}} │{RESET} {n_sign}{n_sliced}", right_w)
                else:
                    right_cell = blank_right

                src_line = (
                    new_ln.new_no
                    if (new_ln is not None and new_ln.new_no is not None)
                    else (old_ln.old_no if old_ln is not None else None)
                )
                _emit(left_cell + center_sep + right_cell, lineno=src_line, fpath=fpath)

    if parsed.notice:
        if lines:
            _emit("")
        _emit(f" {YELLOW}{parsed.notice}{RESET}")

    lines, match_rows = _finalize_search(lines, plain_lines, search_query, active_match_row)
    return RenderedDiff(
        lines=lines,
        plain_lines=plain_lines,
        file_anchors=file_anchors,
        hunk_anchors=hunk_anchors,
        line_numbers=line_numbers,
        file_paths=file_paths,
        match_rows=match_rows,
        effective_mode="split",
    )


def render_diff(
    parsed: ParsedDiff,
    width: int,
    *,
    mode: str = "unified",
    wrap: bool = True,
    hscroll: int = 0,
    search_query: str = "",
    active_match_row: int = -1,
) -> RenderedDiff:
    """Render `parsed` in either 'unified' or 'split' mode."""
    if mode == "split":
        return render_side_by_side(
            parsed,
            width,
            hscroll=hscroll,
            search_query=search_query,
            active_match_row=active_match_row,
        )
    return render_unified(
        parsed,
        width,
        wrap=wrap,
        hscroll=hscroll,
        search_query=search_query,
        active_match_row=active_match_row,
    )
