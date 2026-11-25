"""Unit tests for tmux/.config/tmux/scripts/lib/proc.sh (synthetic /proc + ps paths)."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import make_fake_procfs

PROC_SH = TMUX_SCRIPTS_DIR / "lib" / "proc.sh"


class TestLibProcLinuxProcfs(unittest.TestCase):
    """Exercise all Linux /proc code paths identically on macOS and gLinux via TMUX_PROC_ROOT."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_proc_linux_")
        self.addCleanup(self.iso.cleanup)
        # Mock GNU stat `-L -c '%t %T'` for _proc_tty_nr
        self.iso.add_dispatcher(
            "stat",
            rules=[
                {"exact": ["-L", "-c", "%t %T", "/dev/pts/1"], "stdout": "88 1\n", "rc": 0},
                {"exact": ["-L", "-c", "%t %T", "/dev/pts/3"], "stdout": "88 3\n", "rc": 0},
                {"exact": ["-L", "-c", "%t %T", "/dev/pts/261"], "stdout": "88 105\n", "rc": 0},
            ],
            default={"stdout": "", "stderr": "stat: no such file\n", "rc": 1},
        )

    def _run_proc(
        self,
        proc_dir: Path,
        snippet: str,
        *,
        args: list[str] = (),
        path: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = f'source "{PROC_SH}" && {snippet}'
        return self.iso.run_bash(
            cmd,
            args=list(args),
            extra_env={"TMUX_PROC_ROOT": str(proc_dir)},
            path=path,
            cmd_string=True,
        )

    def test_proc_stat_cmdline_and_tty_nr(self) -> None:
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {
                    "pid": 100,
                    "ppid": 1,
                    "pgrp": 100,
                    "session": 100,
                    "tty_nr": 34817,
                    "tpgid": 101,
                    "comm": "my (weird) app)",
                    "cmdline": b"claude\x00--flag\x00with\nnewline\x00",
                },
                {
                    "pid": 102,
                    "ppid": 100,
                    "cmdline": b"no_trailing_nul",
                },
                {
                    "pid": 103,
                    "ppid": 1,
                    "cmdline": b"",
                },
            ],
        )
        r = self._run_proc(
            proc_dir,
            """
            [[ $_proc_linux == 1 ]] || exit 9
            _proc_stat 100 && set -- $_proc_fields && echo "STAT:$1:$2:$3:$5:$6"
            ! _proc_stat 999
            printf 'CMD100_BEGIN\\n%s\\nCMD100_END\\n' "$(_proc_linux_cmdline 100)"
            echo "CMD102:$(_proc_linux_cmdline 102)"
            ! _proc_linux_cmdline 103
            ! _proc_linux_cmdline 999
            echo "NR3:$(_proc_tty_nr /dev/pts/3)"
            echo "NR261:$(_proc_tty_nr /dev/pts/261)"
            ! _proc_tty_nr /dev/pts/missing
            """,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CMD100_BEGIN\nclaude --flag with\nnewline\nCMD100_END\n", r.stdout)
        lines = r.stdout.splitlines()
        self.assertIn("STAT:S:1:100:34817:101", lines)
        self.assertIn("CMD102:no_trailing_nul", lines)
        self.assertIn("NR3:34819", lines)  # (3 & 0xff) | (0x88 << 8)
        self.assertIn("NR261:1083397", lines)  # (0x105 & 0xff) | (0x88 << 8) | (0x100 << 12)

    def test_linux_snapshot_collapses_newlines_multi_tty_zero_tty_and_tty_pids(self) -> None:
        # tty_nr for /dev/pts/1 (0x88, 0x1) = 34817; /dev/pts/3 (0x88, 0x3) = 34819
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {"pid": 200, "ppid": 1, "pgrp": 200, "tty_nr": 34817, "tpgid": 201, "cmdline": ["zsh"]},
                {
                    "pid": 201,
                    "ppid": 200,
                    "pgrp": 201,
                    "tty_nr": 34817,
                    "tpgid": 201,
                    "cmdline": b"agy\x00line1\nline2\x00",
                },
                {"pid": 202, "ppid": 200, "pgrp": 202, "tty_nr": 34817, "tpgid": 201, "cmdline": b""},
                {"pid": 300, "ppid": 1, "pgrp": 300, "tty_nr": 34819, "tpgid": 300, "cmdline": ["other"]},
                {"pid": 400, "ppid": 1, "pgrp": 400, "tty_nr": 1083397, "tpgid": 400, "cmdline": ["excluded"]},
            ],
        )
        r = self._run_proc(
            proc_dir,
            """
            proc_snapshot_ttys ""
            [[ -z $TMUX_PROC_SNAPSHOT ]] || exit 2
            proc_snapshot_ttys "/dev/pts/missing"
            [[ -z $TMUX_PROC_SNAPSHOT ]] || exit 3
            proc_snapshot_ttys "pts/1,/dev/pts/missing"
            printf 'SNAP1_BEGIN\\n%s\\nSNAP1_END\\n' "$TMUX_PROC_SNAPSHOT"
            proc_snapshot_ttys "pts/1,/dev/pts/3"
            printf 'SNAPM_BEGIN\\n%s\\nSNAPM_END\\n' "$TMUX_PROC_SNAPSHOT"
            echo "PIDS_BARE:$(proc_tty_pids pts/1 | tr '\\n' ',')"
            echo "PIDS_DEV:$(proc_tty_pids /dev/pts/1 | tr '\\n' ',')"
            """,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        snap1 = r.stdout.split("SNAP1_BEGIN\n", 1)[1].split("\nSNAP1_END", 1)[0]
        self.assertIn("200 1 200 201 pts/1 zsh", snap1)
        self.assertIn("201 200 201 201 pts/1 agy line1 line2", snap1)
        self.assertNotIn("300 ", snap1)
        self.assertNotIn("202 ", snap1)
        snapm = r.stdout.split("SNAPM_BEGIN\n", 1)[1].split("\nSNAPM_END", 1)[0]
        self.assertIn("200 1 200 201 pts/1 zsh", snapm)
        self.assertIn("201 200 201 201 pts/1 agy line1 line2", snapm)
        self.assertIn("300 1 300 300 pts/3 other", snapm)
        self.assertNotIn("400 ", snapm)
        # Bare pts/1 and /dev/pts/1 return identical PIDs (regression check for proc_tty_pids fix)
        self.assertIn("PIDS_BARE:200,201,202,", r.stdout)
        self.assertIn("PIDS_DEV:200,201,202,", r.stdout)

        # Pure-bash fallback (without python3 in PATH) produces identical snapshot output
        no_py_path = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=True)
        r_nopy = self._run_proc(
            proc_dir,
            'proc_snapshot_ttys "pts/1,/dev/pts/3" && printf "%s\\n" "$TMUX_PROC_SNAPSHOT"',
            path=no_py_path,
        )
        self.assertEqual(r_nopy.returncode, 0, r_nopy.stderr)
        self.assertIn("200 1 200 201 pts/1 zsh", r_nopy.stdout)
        self.assertIn("201 200 201 201 pts/1 agy line1 line2", r_nopy.stdout)
        self.assertIn("300 1 300 300 pts/3 other", r_nopy.stdout)
        self.assertNotIn("400 ", r_nopy.stdout)

    def test_linux_proc_children_empty_early_return_and_unsnapshotted_find_tiers(self) -> None:
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {
                    "pid": 100,
                    "ppid": 1,
                    "pgrp": 100,
                    "tty_nr": 34817,
                    "tpgid": 102,
                    "cmdline": ["zsh"],
                    "children": [101],
                    "extra_task_children": {105: [102]},
                },
                {"pid": 101, "ppid": 100, "pgrp": 101, "tty_nr": 34817, "tpgid": 102, "cmdline": ["claude", "child"]},
                {"pid": 102, "ppid": 100, "pgrp": 102, "tty_nr": 34817, "tpgid": 102, "cmdline": ["claude", "fg"]},
                {"pid": 103, "ppid": 1, "pgrp": 103, "tty_nr": 34817, "tpgid": 102, "cmdline": ["claude", "tty_bg"]},
                # Process with empty task/<pid>/children -> early return with 0 pgrep calls
                {"pid": 400, "ppid": 1, "pgrp": 400, "tty_nr": 34817, "tpgid": 400, "cmdline": ["idle"], "children": []},
                # Process with tpgid=-1 and no task/children (tests full /proc scan fallback when pgrep missing)
                {"pid": 500, "ppid": 1, "pgrp": 500, "tty_nr": 34819, "tpgid": -1, "cmdline": ["zsh"]},
                {"pid": 501, "ppid": 500, "pgrp": 501, "tty_nr": 34819, "tpgid": -1, "cmdline": ["agy", "kid"]},
            ],
        )
        # First verify empty task/<pid>/children returns early without calling pgrep,
        # while missing task/<pid>/children calls pgrep when pgrep is available.
        self.iso.add_dispatcher(
            "pgrep",
            rules=[{"exact": ["-P", "500"], "stdout": "501\n", "rc": 0}],
            default={"stdout": "SHOULD_NOT_RUN\n", "rc": 0},
        )
        r_empty = self._run_proc(proc_dir, 'echo "K400:$(proc_children 400)"')
        self.assertEqual(r_empty.returncode, 0, r_empty.stderr)
        self.assertEqual(r_empty.stdout.strip(), "K400:")
        self.assertEqual(self.iso.read_calls("pgrep"), [])

        r_pgrep = self._run_proc(proc_dir, 'echo "K500_PG:$(proc_children 500)"')
        self.assertEqual(r_pgrep.returncode, 0, r_pgrep.stderr)
        self.assertEqual(r_pgrep.stdout.strip(), "K500_PG:501")
        self.assertEqual(len(self.iso.read_calls("pgrep")), 1)

        no_pgrep_path = self.iso.make_restricted_path(exclude={"pgrep"})
        r = self._run_proc(
            proc_dir,
            """
            echo "KIDS100:$(proc_children 100 | sort -n | tr '\\n' ',')"
            echo "KIDS500:$(proc_children 500 | tr '\\n' ',')"
            # Rank 0: pane_pid itself matches
            proc_find_with_cmd 100 /dev/pts/1 '^zsh$'
            echo "RANK0:$_PROC_PID:$_PROC_CMD"
            # Foreground leader 102 beats direct child 101 and tty process 103
            proc_find_with_cmd 100 /dev/pts/1 '^claude'
            echo "FIND100:$_PROC_PID:$_PROC_CMD"
            # Tier-4 proc_tty_pids loop (L264-271): pid 103 is neither pane_pid, fg, nor child of 100
            proc_find_with_cmd 100 /dev/pts/1 '^claude tty_bg$'
            echo "TIER4:$_PROC_PID:$_PROC_CMD"
            # No-match returns 1 and clears stale _PROC_PID/_PROC_CMD
            if proc_find_with_cmd 100 /dev/pts/1 '^no_such_proc$'; then exit 7; fi
            echo "NOMATCH:$_PROC_PID:$_PROC_CMD"
            # tpgid=-1 skipped cleanly; finds child 501 via fallback scan
            proc_find_with_cmd 500 pts/3 '^agy'
            echo "FIND500:$_PROC_PID:$_PROC_CMD"
            """,
            path=no_pgrep_path,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertIn("KIDS100:101,102,", lines)
        self.assertIn("KIDS500:501,", lines)
        self.assertIn("RANK0:100:zsh", lines)
        self.assertIn("FIND100:102:claude fg", lines)
        self.assertIn("TIER4:103:claude tty_bg", lines)
        self.assertIn("NOMATCH::", lines)
        self.assertIn("FIND500:501:agy kid", lines)


class TestLibProcPsAndHelpers(unittest.TestCase):
    """Exercise ps/snapshot paths, 5-tier ranking, strip_ctrl, and truncate."""

    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_proc_ps_")
        self.addCleanup(self.iso.cleanup)
        self.no_proc = str(self.iso.root / "no_proc")

    def _run_ps(
        self,
        snippet: str,
        *,
        path: str | None = None,
        extra_env: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = f'source "{PROC_SH}" && {snippet}'
        env: dict[str, str | None] = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(cmd, extra_env=env, path=path, cmd_string=True)

    def test_ps_snapshot_dedup_dev_stripping_and_cmdline_fast_path(self) -> None:
        self.iso.add_dispatcher(
            "ps",
            rules=[
                {
                    "contains": ["-t", "ttys001,ttys002"],
                    "stdout": "100 1 100 100 ttys001 -zsh\n101 100 101 101 ttys001 /bin/claude\n",
                    "rc": 0,
                },
                {"contains": ["-p", "999"], "stdout": "fallback-cmd\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r = self._run_ps(
            """
            proc_snapshot_ttys ",,"
            [[ -z $TMUX_PROC_SNAPSHOT ]] || exit 2
            proc_snapshot_ttys "/dev/ttys001,,ttys002"
            echo "HIT:$(proc_cmdline 101)"
            echo "MISS:$(proc_cmdline 999)"
            """
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("HIT:/bin/claude", r.stdout)
        self.assertIn("MISS:fallback-cmd", r.stdout)
        ps_calls = self.iso.read_calls("ps")
        # Exactly 2 ps calls: 1 batched snapshot + 1 fallback for 999 (0 extra for snapshot hit 101!)
        self.assertEqual(len(ps_calls), 2)
        self.assertIn("ttys001,ttys002", ps_calls[0]["argv"])

    def test_five_tier_ranking_in_snapshot_and_ps_with_blank_lines(self) -> None:
        # Place lower-ranked matches BEFORE higher-ranked matches to verify ranking beats table order!
        snap_rows = "\n".join(
            [
                "",  # blank line
                "400 1 400 200 ttys001 claude rank4_bg",
                "300 250 200 200 ttys001 claude rank3_fg_member",
                "250 100 250 200 ttys001 claude rank2_direct_child",
                "200 150 200 200 ttys001 claude rank1_fg_leader",
                "500 1 500 500 ttys002 claude wrong_tty",
                "100 1 100 200 ttys001 -zsh",
            ]
        )
        ps_rows = "\n".join(
            [
                "",  # blank ps line (regression check for _proc_find_ps blank line guard)
                "400 1 400 200 claude rank4_bg",
                "300 250 200 200 claude rank3_fg_member",
                "250 100 250 200 claude rank2_direct_child",
                "200 150 200 200 claude rank1_fg_leader",
                "100 1 100 200 -zsh",
            ]
        )
        self.iso.add_dispatcher("ps", default={"stdout": ps_rows + "\n", "rc": 0})

        r = self._run_ps(
            """
            # Rank 1 beats 2, 3, 4
            proc_find_with_cmd 100 /dev/ttys001 '^claude'
            echo "S1:$_PROC_PID:$_PROC_CMD"
            # Rank 2 beats 3, 4 (regex excludes rank1)
            proc_find_with_cmd 100 ttys001 '^claude rank[234]'
            echo "S2:$_PROC_PID:$_PROC_CMD"
            # Rank 3 (pgid==fg) beats 4
            proc_find_with_cmd 100 /dev/ttys001 '^claude rank[34]'
            echo "S3:$_PROC_PID:$_PROC_CMD"
            # Rank 4 fallback
            proc_find_with_cmd 100 /dev/ttys001 '^claude rank4'
            echo "S4:$_PROC_PID:$_PROC_CMD"
            # Rank 0 (pane_pid itself matches) beats everything
            proc_find_with_cmd 100 /dev/ttys001 '^-zsh|^claude'
            echo "S0:$_PROC_PID:$_PROC_CMD"
            # Cross-TTY isolation: wrong_tty on ttys002 never matches ttys001; clears stale _PROC_PID/_PROC_CMD
            if proc_find_with_cmd 100 /dev/ttys001 'wrong_tty'; then exit 8; fi
            echo "STALE:$_PROC_PID:$_PROC_CMD"

            # Same 5-tier check via _proc_find_ps (TMUX_PROC_SNAPSHOT unset)
            TMUX_PROC_SNAPSHOT=
            proc_find_with_cmd 100 ttys001 '^-zsh|^claude'
            echo "P0:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 ttys001 '^claude'
            echo "P1:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 ttys001 '^claude rank[34]'
            echo "P3:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 ttys001 '^claude rank4'
            echo "P4:$_PROC_PID:$_PROC_CMD"
            echo "WRAP:$(proc_find 100 ttys001 '^claude rank2')"
            if proc_find_with_cmd 100 ttys001 '^never_matches$'; then exit 9; fi
            echo "PNO:$_PROC_PID:$_PROC_CMD"
            if out=$(proc_find 100 ttys001 '^never_matches$'); then exit 10; fi
            echo "WRAP_FAIL:$out"
            """,
            extra_env={"TMUX_PROC_SNAPSHOT": snap_rows},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertIn("S1:200:claude rank1_fg_leader", lines)
        self.assertIn("S2:250:claude rank2_direct_child", lines)
        self.assertIn("S3:300:claude rank3_fg_member", lines)
        self.assertIn("S4:400:claude rank4_bg", lines)
        self.assertIn("S0:100:-zsh", lines)
        self.assertIn("STALE::", lines)
        self.assertIn("P0:100:-zsh", lines)
        self.assertIn("P1:200:claude rank1_fg_leader", lines)
        self.assertIn("P3:300:claude rank3_fg_member", lines)
        self.assertIn("P4:400:claude rank4_bg", lines)
        self.assertIn("WRAP:250", lines)
        self.assertIn("PNO::", lines)
        self.assertIn("WRAP_FAIL:", lines)

    def test_ps_branches_pane_pid_absent_fallback_and_no_ps_no_procfs(self) -> None:
        self.iso.add_dispatcher(
            "pgrep",
            rules=[{"exact": ["-P", "100"], "stdout": "101\n102\n", "rc": 0}],
            default={"stdout": "", "rc": 1},
        )
        self.iso.add_dispatcher(
            "ps",
            rules=[
                {"exact": ["-o", "pid=", "-t", "/dev/ttys001"], "stdout": "  100 \n 101\n   205  \n", "rc": 0},
                {"exact": ["-o", "tpgid=", "-p", "100"], "stdout": "   202  \n", "rc": 0},
                {"exact": ["-o", "command=", "-p", "777"], "stdout": "claude --from-fallback\n", "rc": 0},
                {"exact": ["-o", "command=", "-p", "888"], "stdout": "-zsh\n", "rc": 0},
                {
                    "contains": ["-t", "ttys009"],
                    "stdout": "900 888 900 900 claude child_of_absent_pane\n",
                    "rc": 0,
                },
            ],
            default={"stdout": "", "rc": 0},
        )
        snap_without_pane = "900 888 900 900 ttys009 claude child_of_absent_pane"
        r = self._run_ps(
            """
            echo "PGREP:$(proc_children 100 | tr '\\n' ',')"
            echo "TTYPIDS:$(proc_tty_pids /dev/ttys001 | tr '\\n' ',')"
            echo "FG:$(_proc_fg 100)"
            # pane_pid=777 absent from snapshot -> falls back to proc_cmdline 777 and matches Rank 0
            proc_find_with_cmd 777 /dev/ttys009 '^claude'
            echo "SNAP_FB_MATCH:$_PROC_PID:$_PROC_CMD"
            # pane_pid=888 absent from snapshot, fallback doesn't match -> ranks child 900
            proc_find_with_cmd 888 /dev/ttys009 '^claude'
            echo "SNAP_FB_CHILD:$_PROC_PID:$_PROC_CMD"
            # Same pane_pid-absent fallback in _proc_find_ps
            TMUX_PROC_SNAPSHOT=
            proc_find_with_cmd 777 ttys009 '^claude'
            echo "PS_FB_MATCH:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 888 ttys009 '^claude'
            echo "PS_FB_CHILD:$_PROC_PID:$_PROC_CMD"
            """,
            extra_env={"TMUX_PROC_SNAPSHOT": snap_without_pane},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertIn("PGREP:101,102,", lines)
        self.assertIn("TTYPIDS:100,101,205,", lines)
        self.assertIn("FG:202", lines)
        self.assertIn("SNAP_FB_MATCH:777:claude --from-fallback", lines)
        self.assertIn("SNAP_FB_CHILD:900:claude child_of_absent_pane", lines)
        self.assertIn("PS_FB_MATCH:777:claude --from-fallback", lines)
        self.assertIn("PS_FB_CHILD:900:claude child_of_absent_pane", lines)

        # No ps AND no procfs -> proc_find_with_cmd returns 1 cleanly
        no_ps_path = self.iso.make_restricted_path(exclude={"ps", "pgrep"}, prepend_shims=False)
        r_nops = self._run_ps(
            """
            proc_snapshot_ttys "ttys001"
            [[ -z $TMUX_PROC_SNAPSHOT ]] || exit 2
            [[ -z $(proc_cmdline 100) ]] || exit 3
            [[ -z $(proc_tty_pids ttys001) ]] || exit 4
            [[ -z $(_proc_fg 100) ]] || exit 5
            if proc_find_with_cmd 100 /dev/ttys001 '^claude'; then exit 6; fi
            echo "NOPS_OK:$_PROC_PID:$_PROC_CMD"
            """,
            path=no_ps_path,
        )
        self.assertEqual(r_nops.returncode, 0, r_nops.stderr)
        self.assertIn("NOPS_OK::", r_nops.stdout.splitlines())

    def test_strip_ctrl_zero_fork_fast_path_and_truncate(self) -> None:
        # Spy on `tr` to confirm clean strings never fork tr
        self.iso.add_dispatcher("tr", default={"stdout": "TR_FORKED", "rc": 0})
        r_clean = self._run_ps(
            """
            echo "CLEAN:$(proc_strip_ctrl 'Hello 日本語 ✳ world')"
            echo "T_LT:$(proc_truncate 'abc' 10)"
            echo "T_EQ:$(proc_truncate 'abcde' 5)"
            echo "T_GT:$(proc_truncate 'abcdef' 5)"
            echo "T_M4_EQ:$(proc_truncate 'abcd' 4)"
            echo "T_M4_GT:$(proc_truncate 'abcde' 4)"
            echo "T_UTF8:$(proc_truncate '日本語あいう' 5)"
            echo "T_M3:$(proc_truncate 'abcdef' 3)"
            echo "T_M0:$(proc_truncate 'abcdef' 0)"
            """
        )
        self.assertEqual(r_clean.returncode, 0, r_clean.stderr)
        self.assertEqual(self.iso.read_calls("tr"), [])
        lines = r_clean.stdout.splitlines()
        self.assertIn("CLEAN:Hello 日本語 ✳ world", lines)
        self.assertIn("T_LT:abc", lines)
        self.assertIn("T_EQ:abcde", lines)
        self.assertIn("T_GT:ab...", lines)
        self.assertIn("T_M4_EQ:abcd", lines)
        self.assertIn("T_M4_GT:a...", lines)
        self.assertIn("T_UTF8:日本...", lines)
        self.assertIn("T_M3:abcdef", lines)
        self.assertIn("T_M0:abcdef", lines)

        # Dirty string with real tr strips ASCII < 0x20 and 0x7f while preserving UTF-8
        (self.iso.bin_dir / "tr").unlink()
        r_dirty = self._run_ps("proc_strip_ctrl $'a\\x07b\\x1bc\\td\\ne\\x7f日本語'")
        self.assertEqual(r_dirty.returncode, 0)
        self.assertEqual(r_dirty.stdout, "abcde日本語")


if __name__ == "__main__":
    unittest.main()
