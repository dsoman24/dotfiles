"""Unit tests for standalone tmux/.config/tmux/agents/{claude,agy}.sh adapters."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, TMUX_DIR, utf8_locale
from tests.tmux.helpers import make_fake_procfs

CLAUDE_SH = TMUX_DIR / "agents" / "claude.sh"
AGY_SH = TMUX_DIR / "agents" / "agy.sh"


class TestClaudeAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_agent_claude_")
        self.addCleanup(self.iso.cleanup)
        self.no_proc = str(self.iso.root / "no_proc")

    def _run(
        self,
        args: list[str],
        *,
        extra_env: dict[str, str | None] | None = None,
        path: str | None = None,
    ):
        env: dict[str, str | None] = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(CLAUDE_SH, args, extra_env=env, path=path)

    def test_process_match_forms_non_matches_and_yolo(self) -> None:
        self.iso.add_dispatcher("tmux", default={"stdout": "My Task\n", "rc": 0})
        snap = "\n".join(
            [
                "100 1 100 101 ttys001 -zsh",
                "101 100 101 101 ttys001 claude",
                "200 1 200 201 ttys002 -zsh",
                "201 200 201 201 ttys002 /opt/bin/claude --dangerously-skip-permissions",
                "300 1 300 301 ttys003 -zsh",
                "301 300 301 301 ttys003 node /usr/bin/claude --permission-mode=bypassPermissions",
                "400 1 400 401 ttys004 -zsh",
                "401 400 401 401 ttys004 /home/u/.local/share/claude/versions/2.1.0 --permission-mode bypassPermissions",
                "500 1 500 501 ttys005 -zsh",
                "501 500 501 501 ttys005 node /x/@anthropic-ai/claude-code/cli.js",
                "600 1 600 601 ttys006 -zsh",
                "601 600 601 601 ttys006 myclaude --dangerously-skip-permissions",
                "700 1 700 701 ttys007 -zsh",
                "701 700 701 701 ttys007 claude-helper",
            ]
        )
        cases = [
            ("100", "/dev/ttys001", "[My Task]\n"),
            ("200", "/dev/ttys002", "(YOLO) [My Task]\n"),
            ("300", "/dev/ttys003", "(YOLO) [My Task]\n"),
            ("400", "/dev/ttys004", "(YOLO) [My Task]\n"),
            ("500", "/dev/ttys005", "[My Task]\n"),
            ("600", "/dev/ttys006", ""),
            ("700", "/dev/ttys007", ""),
        ]
        for pid, tty, expected in cases:
            self.iso.clear_calls()
            res = self._run([pid, tty, "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap})
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout, expected, f"pid={pid} tty={tty}")
            tmux_calls = self.iso.read_calls("tmux")
            if expected:
                self.assertEqual(len(tmux_calls), 1)
                self.assertEqual(
                    tmux_calls[0]["argv"],
                    ["list-panes", "-a", "-f", f"#{{==:#{{pane_tty}},{tty}}}", "-F", "#{pane_title}"],
                )
            else:
                self.assertEqual(tmux_calls, [])

    def test_glyph_stripping_utf8_and_c_locale_escaping_and_fallback(self) -> None:
        snap = "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 claude"
        for loc in (utf8_locale(), "C"):
            # Leading spaces, tabs, braille spinner, star glyphs, middle dot, ctrl chars, and `#` escaping
            self.iso.add_dispatcher(
                "tmux",
                default={"stdout": "  \t✳ ⠋ ⣾ ✻ ✽ ✶ ✢ · Fix #[fg=red] #4\x1b\x07\n", "rc": 0},
            )
            res = self._run(
                ["100", "/dev/ttys001", "50"],
                extra_env={"TMUX_PROC_SNAPSHOT": snap, "LC_ALL": loc, "LANG": loc},
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout, "[Fix ##[fg=red] ##4]\n", f"locale={loc}")

            # Glyph/space/ctrl-only title -> falls back to [Claude Code]
            self.iso.add_dispatcher("tmux", default={"stdout": "✳ ⠋ \t \x07\n", "rc": 0})
            res_fb = self._run(
                ["100", "/dev/ttys001", "50"],
                extra_env={"TMUX_PROC_SNAPSHOT": snap, "LC_ALL": loc, "LANG": loc},
            )
            self.assertEqual(res_fb.returncode, 0)
            self.assertEqual(res_fb.stdout, "[Claude Code]\n", f"locale={loc}")

    def test_default_max_50_truncation_and_snapshot_vs_ps(self) -> None:
        exact_50 = "a" * 50
        over_55 = "b" * 55
        snap = "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 claude"
        self.iso.add_dispatcher(
            "ps",
            default={"stdout": "100 1 100 101 -zsh\n101 100 101 101 claude\n", "rc": 0},
        )

        # Omit $3 -> default max=50 (50 kept, 55 truncated to 47 + "...")
        self.iso.add_dispatcher("tmux", default={"stdout": exact_50 + "\n", "rc": 0})
        r50 = self._run(["100", "/dev/ttys001"], extra_env={"TMUX_PROC_SNAPSHOT": snap})
        self.assertEqual(r50.stdout, f"[{exact_50}]\n")
        self.assertEqual(self.iso.read_calls("ps"), [])

        self.iso.add_dispatcher("tmux", default={"stdout": over_55 + "\n", "rc": 0})
        r55 = self._run(["100", "/dev/ttys001"], extra_env={"TMUX_PROC_SNAPSHOT": snap})
        self.assertEqual(r55.stdout, f"[{'b' * 47}...]\n")
        self.assertEqual(self.iso.read_calls("ps"), [])

        # Explicit max=12 without TMUX_PROC_SNAPSHOT -> invokes ps
        self.iso.clear_calls()
        r_ps = self._run(["100", "/dev/ttys001", "12"])
        self.assertEqual(r_ps.returncode, 0, r_ps.stderr)
        self.assertEqual(r_ps.stdout, f"[{'b' * 9}...]\n")
        self.assertEqual(len(self.iso.read_calls("ps")), 1)


class TestAgyAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_agent_agy_")
        self.addCleanup(self.iso.cleanup)
        self.no_proc = str(self.iso.root / "no_proc")

    def _make_db(self, db_dir: Path, rows: list[tuple[str, str | None]]) -> Path:
        db_dir.mkdir(parents=True, exist_ok=True)
        db_path = db_dir / "conversation_summaries.db"
        con = sqlite3.connect(str(db_path))
        con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT)")
        con.executemany("INSERT INTO conversation_summaries VALUES (?, ?)", rows)
        con.commit()
        con.close()
        return db_path

    def _run(
        self,
        args: list[str],
        *,
        extra_env: dict[str, str | None] | None = None,
        path: str | None = None,
    ):
        env: dict[str, str | None] = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(AGY_SH, args, extra_env=env, path=path)

    def test_process_match_non_match_and_yolo(self) -> None:
        snap = "\n".join(
            [
                "100 1 100 101 ttys001 -zsh",
                "101 100 101 101 ttys001 /usr/local/bin/agy --dangerously-skip-permissions",
                "200 1 200 201 ttys002 -zsh",
                "201 200 201 201 ttys002 agy",
                "300 1 300 301 ttys003 -zsh",
                "301 300 301 301 ttys003 myagy --dangerously-skip-permissions",
            ]
        )
        self.iso.add_dispatcher("lsof", default={"stdout": "", "rc": 0})
        agy_dir = self.iso.root / "empty_agy"
        agy_dir.mkdir()

        r1 = self._run(["100", "/dev/ttys001", "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout, "(YOLO) [Antigravity]\n")

        r2 = self._run(["200", "/dev/ttys002", "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(r2.stdout, "[Antigravity]\n")

        r3 = self._run(["300", "/dev/ttys003", "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual(r3.returncode, 0)
        self.assertEqual(r3.stdout, "")

    def test_open_files_via_procfs_lsof_and_neither(self) -> None:
        conv_id = "11111111-2222-3333-4444-555555555555"
        agy_dir = self.iso.root / "agy_cfg"
        self._make_db(agy_dir, [(conv_id, "Procfs #1\x1b Title")])

        # 1. Synthetic ${TMUX_PROC_ROOT}/<pid>/fd symlinks -> resolves title without calling lsof
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {"pid": 100, "ppid": 1, "pgrp": 100, "tty_nr": 34817, "tpgid": 101, "cmdline": ["zsh"], "children": [101]},
                {"pid": 101, "ppid": 100, "pgrp": 101, "tty_nr": 34817, "tpgid": 101, "cmdline": ["agy"]},
            ],
        )
        fd_dir = proc_dir / "101" / "fd"
        fd_dir.mkdir()
        (fd_dir / "0").symlink_to("/dev/null")
        (fd_dir / "3").symlink_to(f"/tmp/agy/presence/{conv_id}.lock")
        self.iso.add_dispatcher("lsof", default={"stdout": "", "rc": 1})
        snap = "100 1 100 101 pts/1 zsh\n101 100 101 101 pts/1 agy"

        r_proc = self._run(
            ["100", "/dev/pts/1", "50"],
            extra_env={"TMUX_PROC_ROOT": str(proc_dir), "TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)},
        )
        self.assertEqual(r_proc.returncode, 0, r_proc.stderr)
        self.assertEqual(r_proc.stdout, "[Procfs ##1 Title]\n")
        self.assertEqual(self.iso.read_calls("lsof"), [])

        # 2. lsof fallback when TMUX_PROC_ROOT has no <pid>/fd
        self.iso.add_dispatcher(
            "lsof",
            rules=[{"contains": ["101"], "stdout": f"p101\nf4\nn/home/u/.gemini/antigravity-cli/presence/{conv_id}.lock\n", "rc": 0}],
        )
        r_lsof = self._run(
            ["100", "/dev/pts/1", "50"],
            extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)},
        )
        self.assertEqual(r_lsof.returncode, 0)
        self.assertEqual(r_lsof.stdout, "[Procfs ##1 Title]\n")
        self.assertEqual(len(self.iso.read_calls("lsof")), 1)

        # 3. Neither /proc/<pid>/fd nor lsof -> clean [Antigravity] fallback
        no_lsof = self.iso.make_restricted_path(exclude={"lsof"}, extra_tools={"python3"}, prepend_shims=False)
        r_neither = self._run(
            ["100", "/dev/pts/1", "50"],
            extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)},
            path=no_lsof,
        )
        self.assertEqual(r_neither.returncode, 0)
        self.assertEqual(r_neither.stdout, "[Antigravity]\n")

    def test_sqlite_edge_cases_null_title_regression_and_missing_python(self) -> None:
        id_valid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        id_null = "11111111-1111-1111-1111-111111111111"
        id_empty = "22222222-2222-2222-2222-222222222222"
        id_missing = "33333333-3333-3333-3333-333333333333"
        snap = "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 agy"

        agy_dir = self.iso.root / "agy_sql"
        db_path = self._make_db(agy_dir, [(id_valid, "Real Title"), (id_null, None), (id_empty, "")])

        def run_with_lock(lock_id: str, *, cfg: Path | None = agy_dir, path: str | None = None) -> str:
            self.iso.add_dispatcher(
                "lsof",
                default={"stdout": f"p101\nn/tmp/presence/{lock_id}.lock\n", "rc": 0},
            )
            env: dict[str, str | None] = {"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(cfg) if cfg else None}
            res = self._run(["100", "/dev/ttys001", "50"], extra_env=env, path=path)
            self.assertEqual(res.returncode, 0, res.stderr)
            return res.stdout

        # Valid row
        self.assertEqual(run_with_lock(id_valid), "[Real Title]\n")
        # NULL title regression: MUST fall back to [Antigravity], never [None]!
        self.assertEqual(run_with_lock(id_null), "[Antigravity]\n")
        # Empty string title -> [Antigravity]
        self.assertEqual(run_with_lock(id_empty), "[Antigravity]\n")
        # Unmatched UUID -> [Antigravity]
        self.assertEqual(run_with_lock(id_missing), "[Antigravity]\n")

        # Missing python3 (lsof shim still executes via absolute shebang) -> [Antigravity]
        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=True)
        self.assertEqual(run_with_lock(id_valid, path=no_py), "[Antigravity]\n")

        # Corrupt DB -> [Antigravity]
        db_path.write_text("this is not sqlite", encoding="utf-8")
        self.assertEqual(run_with_lock(id_valid), "[Antigravity]\n")

        # Missing DB -> [Antigravity]
        db_path.unlink()
        self.assertEqual(run_with_lock(id_valid), "[Antigravity]\n")

        # Unset AGY_CONFIG_DIR defaults to $HOME/.gemini/antigravity-cli
        default_dir = self.iso.home / ".gemini" / "antigravity-cli"
        self._make_db(default_dir, [(id_valid, "Default Home DB")])
        self.assertEqual(run_with_lock(id_valid, cfg=None), "[Default Home DB]\n")

    def test_default_max_50_truncation_escaping_and_ps_fallback(self) -> None:
        id_50 = "aaaa0000-0000-0000-0000-000000000001"
        id_55 = "aaaa0000-0000-0000-0000-000000000002"
        agy_dir = self.iso.root / "agy_trunc"
        self._make_db(agy_dir, [(id_50, "x" * 50), (id_55, "y" * 45 + "#z" * 5)])
        self.iso.add_dispatcher(
            "ps",
            default={"stdout": "100 1 100 101 -zsh\n101 100 101 101 agy\n", "rc": 0},
        )
        snap = "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 agy"

        # Omit $3 -> default max=50
        self.iso.add_dispatcher("lsof", default={"stdout": f"n/p/presence/{id_50}.lock\n", "rc": 0})
        r50 = self._run(["100", "/dev/ttys001"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual(r50.stdout, f"[{'x' * 50}]\n")
        self.assertEqual(self.iso.read_calls("ps"), [])

        # 55-char title truncated to 47 + "..." then `#` escaped to `##`
        # "y"*45 + "#z"*5 -> first 47 chars are "y"*45 + "#z" -> escaped "y"*45 + "##z..."
        self.iso.add_dispatcher("lsof", default={"stdout": f"n/p/presence/{id_55}.lock\n", "rc": 0})
        r55 = self._run(["100", "/dev/ttys001"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual(r55.stdout, f"[{'y' * 45}##z...]\n")

        # Explicit max=12 without TMUX_PROC_SNAPSHOT -> uses ps
        self.iso.clear_calls()
        r_ps = self._run(["100", "/dev/ttys001", "12"], extra_env={"AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual(r_ps.returncode, 0)
        self.assertEqual(r_ps.stdout, f"[{'y' * 9}...]\n")
        self.assertEqual(len(self.iso.read_calls("ps")), 1)


if __name__ == "__main__":
    unittest.main()
