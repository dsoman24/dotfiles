"""Unit tests for tmux/.config/tmux/scripts/lib/proc.sh (synthetic /proc + ps paths)."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

from tests.common import TMUX_SCRIPTS_DIR
from tests.tmux.helpers import TmuxIsoTestCase, make_fake_procfs, ps_snap

PROC_SH = TMUX_SCRIPTS_DIR / "lib" / "proc.sh"


class TestLibProcLinuxProcfs(TmuxIsoTestCase):
    """Exercise all Linux /proc code paths identically on macOS and gLinux via TMUX_PROC_ROOT."""

    iso_prefix = "tmux_proc_linux_"

    def setUp(self) -> None:
        super().setUp()
        self.iso.add_dispatcher(
            "stat",
            rules=[
                {"exact": ["-L", "-c", "%t %T", "/dev/pts/1"], "stdout": "88 1\n", "rc": 0},
                {"exact": ["-L", "-c", "%t %T", "/dev/pts/3"], "stdout": "88 3\n", "rc": 0},
                {"exact": ["-L", "-c", "%t %T", "/dev/pts/261"], "stdout": "88 105\n", "rc": 0},
            ],
            default={"stdout": "", "stderr": "stat: no such file\n", "rc": 1},
        )

    def _run_proc(self, proc_dir: Path, snippet: str, *, path: str | None = None) -> subprocess.CompletedProcess[str]:
        return self.iso.run_bash(
            f'source "{PROC_SH}" && {snippet}',
            extra_env={"TMUX_PROC_ROOT": str(proc_dir)},
            path=path,
            cmd_string=True,
        )

    def test_procfs_cmdline_comm_parens_high_minor_tty_and_snapshots(self) -> None:
        # tty_nr: /dev/pts/1 (0x88,1)=34817, /dev/pts/3 (0x88,3)=34819, /dev/pts/261 (0x88,0x105)=1083397
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {"pid": 100, "ppid": 1, "pgrp": 100, "tty_nr": 34817, "tpgid": 101, "comm": "my (weird) app)", "cmdline": b"claude\x00--flag\x00with\nnewline\x00"},
                {"pid": 102, "ppid": 100, "pgrp": 102, "tty_nr": 34817, "tpgid": 101, "cmdline": b"no_trailing_nul"},
                {"pid": 103, "ppid": 1, "pgrp": 103, "tty_nr": 34817, "tpgid": 101, "cmdline": b""},
                {"pid": 300, "ppid": 1, "pgrp": 300, "tty_nr": 34819, "tpgid": 300, "cmdline": ["other"]},
                {"pid": 400, "ppid": 1, "pgrp": 400, "tty_nr": 1083397, "tpgid": 400, "cmdline": ["highminor", "ok"]},
            ],
        )
        r = self._run_proc(
            proc_dir,
            """
            printf 'CMD100_BEGIN\\n%s\\nCMD100_END\\n' "$(proc_cmdline 100)"
            echo "CMD102:$(proc_cmdline 102)"
            ! proc_cmdline 103
            ! proc_cmdline 999
            proc_snapshot_ttys ""
            [[ -z $TMUX_PROC_SNAPSHOT ]] || exit 2
            proc_snapshot_ttys "/dev/pts/missing"
            [[ -z $TMUX_PROC_SNAPSHOT ]] || exit 3
            proc_snapshot_ttys "pts/1,/dev/pts/missing"
            printf 'SNAP1_BEGIN\\n%s\\nSNAP1_END\\n' "$TMUX_PROC_SNAPSHOT"
            proc_snapshot_ttys "pts/1,/dev/pts/3,/dev/pts/261"
            printf 'SNAPM_BEGIN\\n%s\\nSNAPM_END\\n' "$TMUX_PROC_SNAPSHOT"
            echo "PIDS_BARE:$(proc_tty_pids pts/1 | tr '\\n' ',')"
            echo "PIDS_DEV:$(proc_tty_pids /dev/pts/1 | tr '\\n' ',')"
            """,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("CMD100_BEGIN\nclaude --flag with\nnewline\nCMD100_END\n", r.stdout)
        self.assertIn("CMD102:no_trailing_nul", r.stdout.splitlines())
        snap1 = r.stdout.split("SNAP1_BEGIN\n", 1)[1].split("\nSNAP1_END", 1)[0]
        self.assertIn("100 1 100 101 pts/1 claude --flag with newline", snap1)
        self.assertNotIn("300 ", snap1)
        self.assertNotIn("103 ", snap1)
        snapm = r.stdout.split("SNAPM_BEGIN\n", 1)[1].split("\nSNAPM_END", 1)[0]
        self.assertIn("300 1 300 300 pts/3 other", snapm)
        self.assertIn("400 1 400 400 pts/261 highminor ok", snapm)
        self.assertIn("PIDS_BARE:100,102,103,", r.stdout)
        self.assertIn("PIDS_DEV:100,102,103,", r.stdout)

        # Pure-bash fallback (without python3) produces identical snapshot output
        no_py_path = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=True)
        r_nopy = self._run_proc(proc_dir, 'proc_snapshot_ttys "pts/1,/dev/pts/3" && printf "%s\\n" "$TMUX_PROC_SNAPSHOT"', path=no_py_path)
        self.assertEqual(r_nopy.returncode, 0, r_nopy.stderr)
        self.assertIn("100 1 100 101 pts/1 claude --flag with newline", r_nopy.stdout)
        self.assertIn("300 1 300 300 pts/3 other", r_nopy.stdout)
        self.assertNotIn("400 ", r_nopy.stdout)

    def test_linux_proc_children_empty_early_return_and_unsnapshotted_find_tiers(self) -> None:
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {"pid": 100, "ppid": 1, "pgrp": 100, "tty_nr": 34817, "tpgid": 102, "cmdline": ["zsh"], "children": [101], "extra_task_children": {105: [102]}},
                {"pid": 101, "ppid": 100, "pgrp": 101, "tty_nr": 34817, "tpgid": 102, "cmdline": ["claude", "child"]},
                {"pid": 102, "ppid": 100, "pgrp": 102, "tty_nr": 34817, "tpgid": 102, "cmdline": ["claude", "fg"]},
                {"pid": 103, "ppid": 1, "pgrp": 103, "tty_nr": 34817, "tpgid": 102, "cmdline": ["claude", "tty_bg"]},
                {"pid": 400, "ppid": 1, "pgrp": 400, "tty_nr": 34817, "tpgid": 400, "cmdline": ["idle"], "children": []},
                {"pid": 500, "ppid": 1, "pgrp": 500, "tty_nr": 34819, "tpgid": -1, "cmdline": ["zsh"]},
                {"pid": 501, "ppid": 500, "pgrp": 501, "tty_nr": 34819, "tpgid": -1, "cmdline": ["agy", "kid"]},
            ],
        )
        self.iso.add_dispatcher("pgrep", rules=[{"exact": ["-P", "500"], "stdout": "501\n", "rc": 0}], default={"stdout": "SHOULD_NOT_RUN\n", "rc": 0})
        r_empty = self._run_proc(proc_dir, 'echo "K400:$(proc_children 400)"')
        self.assertEqual((r_empty.stdout.strip(), self.iso.read_calls("pgrep")), ("K400:", []))
        r_pgrep = self._run_proc(proc_dir, 'echo "K500_PG:$(proc_children 500)"')
        self.assertEqual((r_pgrep.stdout.strip(), len(self.iso.read_calls("pgrep"))), ("K500_PG:501", 1))

        no_pgrep_path = self.iso.make_restricted_path(exclude={"pgrep"})
        r = self._run_proc(
            proc_dir,
            """
            echo "KIDS100:$(proc_children 100 | sort -n | tr '\\n' ',')"
            echo "KIDS500:$(proc_children 500 | tr '\\n' ',')"
            proc_find_with_cmd 100 /dev/pts/1 '^zsh$' && echo "RANK0:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 /dev/pts/1 '^claude' && echo "FIND100:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 /dev/pts/1 '^claude tty_bg$' && echo "TIER4:$_PROC_PID:$_PROC_CMD"
            if proc_find_with_cmd 100 /dev/pts/1 '^no_such_proc$'; then exit 7; fi
            echo "NOMATCH:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 500 pts/3 '^agy' && echo "FIND500:$_PROC_PID:$_PROC_CMD"
            """,
            path=no_pgrep_path,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        for expected in ("KIDS100:101,102,", "KIDS500:501,", "RANK0:100:zsh", "FIND100:102:claude fg", "TIER4:103:claude tty_bg", "NOMATCH::", "FIND500:501:agy kid"):
            self.assertIn(expected, lines)


class TestLibProcPsAndHelpers(TmuxIsoTestCase):
    """Exercise ps/snapshot paths, 5-tier ranking, strip_ctrl, and truncate."""

    iso_prefix = "tmux_proc_ps_"

    def _run_ps(self, snippet: str, *, path: str | None = None, extra_env: dict[str, str | None] | None = None) -> subprocess.CompletedProcess[str]:
        return self.iso.run_bash(f'source "{PROC_SH}" && {snippet}', extra_env={"TMUX_PROC_ROOT": self.no_proc, **(extra_env or {})}, path=path, cmd_string=True)

    def test_ps_snapshot_dedup_dev_stripping_and_cmdline_fast_path(self) -> None:
        self.iso.add_dispatcher(
            "ps",
            rules=[
                {"contains": ["-t", "ttys001,ttys002"], "stdout": "100 1 100 100 ttys001 -zsh\n101 100 101 101 ttys001 /bin/claude\n", "rc": 0},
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
        self.assertEqual(len(ps_calls), 2)
        self.assertIn("ttys001,ttys002", ps_calls[0]["argv"])

    def test_five_tier_ranking_in_snapshot_and_ps_with_blank_lines(self) -> None:
        snap_rows = "\n" + ps_snap(
            [
                "400 1 400 200 ttys001 claude rank4_bg",
                "300 250 200 200 ttys001 claude rank3_fg_member",
                "250 100 250 200 ttys001 claude rank2_direct_child",
                "200 150 200 200 ttys001 claude rank1_fg_leader",
                "500 1 500 500 ttys002 claude wrong_tty",
                "100 1 100 200 ttys001 -zsh",
            ]
        )
        ps_rows = "\n" + ps_snap(
            [
                "400 1 400 200 claude rank4_bg",
                "300 250 200 200 claude rank3_fg_member",
                "250 100 250 200 claude rank2_direct_child",
                "200 150 200 200 claude rank1_fg_leader",
                "100 1 100 200 -zsh",
            ]
        )
        self.iso.add_dispatcher("ps", default={"stdout": ps_rows, "rc": 0})
        r = self._run_ps(
            """
            proc_find_with_cmd 100 /dev/ttys001 '^claude' && echo "S1:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 ttys001 '^claude rank[234]' && echo "S2:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 /dev/ttys001 '^claude rank[34]' && echo "S3:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 /dev/ttys001 '^claude rank4' && echo "S4:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 /dev/ttys001 '^-zsh|^claude' && echo "S0:$_PROC_PID:$_PROC_CMD"
            if proc_find_with_cmd 100 /dev/ttys001 'wrong_tty'; then exit 8; fi
            echo "STALE:$_PROC_PID:$_PROC_CMD"

            TMUX_PROC_SNAPSHOT=
            proc_find_with_cmd 100 ttys001 '^-zsh|^claude' && echo "P0:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 ttys001 '^claude' && echo "P1:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 ttys001 '^claude rank[34]' && echo "P3:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 100 ttys001 '^claude rank4' && echo "P4:$_PROC_PID:$_PROC_CMD"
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
        for expected in (
            "S1:200:claude rank1_fg_leader", "S2:250:claude rank2_direct_child", "S3:300:claude rank3_fg_member",
            "S4:400:claude rank4_bg", "S0:100:-zsh", "STALE::",
            "P0:100:-zsh", "P1:200:claude rank1_fg_leader", "P3:300:claude rank3_fg_member",
            "P4:400:claude rank4_bg", "WRAP:250", "PNO::", "WRAP_FAIL:",
        ):
            self.assertIn(expected, lines)

    def test_ps_branches_pane_pid_absent_fallback_and_no_ps_no_procfs(self) -> None:
        self.iso.add_dispatcher("pgrep", rules=[{"exact": ["-P", "100"], "stdout": "101\n102\n", "rc": 0}], default={"stdout": "", "rc": 1})
        self.iso.add_dispatcher(
            "ps",
            rules=[
                {"exact": ["-o", "pid=", "-t", "/dev/ttys001"], "stdout": "  100 \n 101\n   205  \n", "rc": 0},
                {"exact": ["-o", "command=", "-p", "777"], "stdout": "claude --from-fallback\n", "rc": 0},
                {"exact": ["-o", "command=", "-p", "888"], "stdout": "-zsh\n", "rc": 0},
                {"contains": ["-t", "ttys009"], "stdout": "900 888 900 900 claude child_of_absent_pane\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r = self._run_ps(
            """
            echo "PGREP:$(proc_children 100 | tr '\\n' ',')"
            echo "TTYPIDS:$(proc_tty_pids /dev/ttys001 | tr '\\n' ',')"
            proc_find_with_cmd 777 /dev/ttys009 '^claude' && echo "SNAP_FB_MATCH:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 888 /dev/ttys009 '^claude' && echo "SNAP_FB_CHILD:$_PROC_PID:$_PROC_CMD"
            TMUX_PROC_SNAPSHOT=
            proc_find_with_cmd 777 ttys009 '^claude' && echo "PS_FB_MATCH:$_PROC_PID:$_PROC_CMD"
            proc_find_with_cmd 888 ttys009 '^claude' && echo "PS_FB_CHILD:$_PROC_PID:$_PROC_CMD"
            """,
            extra_env={"TMUX_PROC_SNAPSHOT": "900 888 900 900 ttys009 claude child_of_absent_pane"},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        for expected in ("PGREP:101,102,", "TTYPIDS:100,101,205,", "SNAP_FB_MATCH:777:claude --from-fallback", "SNAP_FB_CHILD:900:claude child_of_absent_pane", "PS_FB_MATCH:777:claude --from-fallback", "PS_FB_CHILD:900:claude child_of_absent_pane"):
            self.assertIn(expected, lines)

        no_ps_path = self.iso.make_restricted_path(exclude={"ps", "pgrep"}, prepend_shims=False)
        r_nops = self._run_ps(
            """
            proc_snapshot_ttys "ttys001"
            [[ -z $TMUX_PROC_SNAPSHOT && -z $(proc_cmdline 100) && -z $(proc_tty_pids ttys001) ]] || exit 2
            if proc_find_with_cmd 100 /dev/ttys001 '^claude'; then exit 6; fi
            echo "NOPS_OK:$_PROC_PID:$_PROC_CMD"
            """,
            path=no_ps_path,
        )
        self.assertIn("NOPS_OK::", r_nops.stdout.splitlines())

    def test_strip_ctrl_zero_fork_fast_path_and_truncate(self) -> None:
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
        self.assertEqual(self.iso.read_calls("tr"), [])
        self.assertEqual(
            r_clean.stdout.splitlines(),
            ["CLEAN:Hello 日本語 ✳ world", "T_LT:abc", "T_EQ:abcde", "T_GT:ab...", "T_M4_EQ:abcd", "T_M4_GT:a...", "T_UTF8:日本...", "T_M3:abcdef", "T_M0:abcdef"],
        )

        (self.iso.bin_dir / "tr").unlink()
        r_dirty = self._run_ps("proc_strip_ctrl $'a\\x07b\\x1bc\\td\\ne\\x7f日本語'")
        self.assertEqual((r_dirty.returncode, r_dirty.stdout), (0, "abcde日本語"))


if __name__ == "__main__":
    unittest.main()
