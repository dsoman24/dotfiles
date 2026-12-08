"""Unit tests for standalone tmux/.config/tmux/agents/{claude,agy}.sh adapters."""

from __future__ import annotations

import unittest

from tests.common import TMUX_DIR, utf8_locale
from tests.tmux.helpers import TmuxIsoTestCase, make_agy_db, make_fake_procfs, ps_snap

CLAUDE_SH = TMUX_DIR / "agents" / "claude.sh"
AGY_SH = TMUX_DIR / "agents" / "agy.sh"


class TestClaudeAgent(TmuxIsoTestCase):
    iso_prefix = "tmux_agent_claude_"

    def test_process_match_forms_non_matches_and_yolo(self) -> None:
        self.iso.add_dispatcher("tmux", default={"stdout": "My Task\n", "rc": 0})
        snap = ps_snap(
            [
                "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 claude",
                "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 /opt/bin/claude --dangerously-skip-permissions",
                "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 node /usr/bin/claude --permission-mode=bypassPermissions",
                "400 1 400 401 ttys004 -zsh", "401 400 401 401 ttys004 /home/u/.local/share/claude/versions/2.1.0 --permission-mode bypassPermissions",
                "500 1 500 501 ttys005 -zsh", "501 500 501 501 ttys005 node /x/@anthropic-ai/claude-code/cli.js",
                "600 1 600 601 ttys006 -zsh", "601 600 601 601 ttys006 myclaude --dangerously-skip-permissions",
                "700 1 700 701 ttys007 -zsh", "701 700 701 701 ttys007 claude-helper",
            ]
        )
        for pid, tty, expected in (
            ("100", "/dev/ttys001", "[My Task]\n"),
            ("200", "/dev/ttys002", "(YOLO) [My Task]\n"),
            ("300", "/dev/ttys003", "(YOLO) [My Task]\n"),
            ("400", "/dev/ttys004", "(YOLO) [My Task]\n"),
            ("500", "/dev/ttys005", "[My Task]\n"),
            ("600", "/dev/ttys006", ""),
            ("700", "/dev/ttys007", ""),
        ):
            self.iso.clear_calls()
            res = self.run_sh(CLAUDE_SH, [pid, tty, "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap})
            self.assertEqual((res.returncode, res.stdout), (0, expected), f"pid={pid}")
            tmux_calls = self.iso.read_calls("tmux")
            if expected:
                self.assertEqual(tmux_calls[0]["argv"], ["list-panes", "-a", "-f", f"#{{==:#{{pane_tty}},{tty}}}", "-F", "#{pane_title}"])
            else:
                self.assertEqual(tmux_calls, [])

    def test_glyph_stripping_utf8_and_c_locale_and_ps_fallback(self) -> None:
        snap = "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 claude"
        for loc in (utf8_locale(), "C"):
            self.iso.add_dispatcher("tmux", default={"stdout": "  \t✳ ⠋ ⣾ ✻ ✽ ✶ ✢ · Fix #[fg=red] #4\x1b\x07\n", "rc": 0})
            res = self.run_sh(CLAUDE_SH, ["100", "/dev/ttys001", "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "LC_ALL": loc, "LANG": loc})
            self.assertEqual(res.stdout, "[Fix ##[fg=red] ##4]\n", f"locale={loc}")

            self.iso.add_dispatcher("tmux", default={"stdout": "✳ ⠋ \t \x07\n", "rc": 0})
            self.assertEqual(
                self.run_sh(CLAUDE_SH, ["100", "/dev/ttys001", "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "LC_ALL": loc, "LANG": loc}).stdout,
                "[Claude Code]\n",
            )

        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 101 -zsh\n101 100 101 101 claude\n", "rc": 0})
        self.iso.add_dispatcher("tmux", default={"stdout": "b" * 20 + "\n", "rc": 0})
        r_ps = self.run_sh(CLAUDE_SH, ["100", "/dev/ttys001", "12"])
        self.assertEqual((r_ps.stdout, len(self.iso.read_calls("ps"))), (f"[{'b' * 9}...]\n", 1))


class TestAgyAgent(TmuxIsoTestCase):
    iso_prefix = "tmux_agent_agy_"

    def test_process_match_non_match_and_yolo(self) -> None:
        snap = ps_snap(
            [
                "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 /usr/local/bin/agy --dangerously-skip-permissions",
                "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 agy",
                "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 myagy --dangerously-skip-permissions",
            ]
        )
        self.iso.add_dispatcher("lsof", default={"stdout": "", "rc": 0})
        agy_dir = self.iso.root / "empty_agy"
        agy_dir.mkdir()
        for pid, tty, expected in (("100", "/dev/ttys001", "(YOLO) [Antigravity]\n"), ("200", "/dev/ttys002", "[Antigravity]\n"), ("300", "/dev/ttys003", "")):
            res = self.run_sh(AGY_SH, [pid, tty, "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)})
            self.assertEqual((res.returncode, res.stdout), (0, expected))

    def test_open_files_via_procfs_lsof_neither_and_null_title_regression(self) -> None:
        id_valid, id_null = "11111111-2222-3333-4444-555555555555", "22222222-2222-2222-2222-222222222222"
        agy_dir = self.iso.root / "agy_cfg"
        make_agy_db(agy_dir, [(id_valid, "Procfs #1\x1b Title"), (id_null, None)])

        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {"pid": 100, "ppid": 1, "pgrp": 100, "tty_nr": 34817, "tpgid": 101, "cmdline": ["zsh"], "children": [101]},
                {"pid": 101, "ppid": 100, "pgrp": 101, "tty_nr": 34817, "tpgid": 101, "cmdline": ["agy"]},
            ],
        )
        fd_dir = proc_dir / "101" / "fd"
        fd_dir.mkdir()
        (fd_dir / "3").symlink_to(f"/tmp/agy/presence/{id_valid}.lock")
        self.iso.add_dispatcher("lsof", default={"stdout": "", "rc": 1})
        snap = "100 1 100 101 pts/1 zsh\n101 100 101 101 pts/1 agy"

        r_proc = self.run_sh(AGY_SH, ["100", "/dev/pts/1", "50"], extra_env={"TMUX_PROC_ROOT": str(proc_dir), "TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual((r_proc.stdout, self.iso.read_calls("lsof")), ("[Procfs ##1 Title]\n", []))

        self.iso.add_dispatcher("lsof", rules=[{"contains": ["101"], "stdout": f"p101\nf4\nn/home/u/.gemini/antigravity-cli/presence/{id_valid}.lock\n", "rc": 0}])
        r_lsof = self.run_sh(AGY_SH, ["100", "/dev/pts/1", "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual((r_lsof.stdout, len(self.iso.read_calls("lsof"))), ("[Procfs ##1 Title]\n", 1))

        # SQL NULL title must fall back to [Antigravity], never [None]
        self.iso.add_dispatcher("lsof", default={"stdout": f"p101\nn/tmp/presence/{id_null}.lock\n", "rc": 0})
        self.assertEqual(self.run_sh(AGY_SH, ["100", "/dev/pts/1", "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)}).stdout, "[Antigravity]\n")

        # Neither procfs fd nor lsof -> [Antigravity]
        no_lsof = self.iso.make_restricted_path(exclude={"lsof"}, extra_tools={"python3"}, prepend_shims=False)
        self.assertEqual(self.run_sh(AGY_SH, ["100", "/dev/pts/1", "50"], extra_env={"TMUX_PROC_SNAPSHOT": snap, "AGY_CONFIG_DIR": str(agy_dir)}, path=no_lsof).stdout, "[Antigravity]\n")

        # ps fallback when TMUX_PROC_SNAPSHOT unset
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 101 -zsh\n101 100 101 101 agy\n", "rc": 0})
        self.iso.add_dispatcher("lsof", default={"stdout": f"n/p/presence/{id_valid}.lock\n", "rc": 0})
        r_ps = self.run_sh(AGY_SH, ["100", "/dev/ttys001", "10"], extra_env={"AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual((r_ps.stdout, len(self.iso.read_calls("ps"))), ("[Procfs ...]\n", 1))


if __name__ == "__main__":
    unittest.main()
