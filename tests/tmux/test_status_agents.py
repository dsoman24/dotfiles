"""Unit tests for tmux/.config/tmux/scripts/status_agents.sh."""

from __future__ import annotations

import os
import sqlite3
import sys
import time
import unittest

from tests.common import IsolatedEnv, PYTHON, TMUX_SCRIPTS_DIR

STATUS_AGENTS_SH = TMUX_SCRIPTS_DIR / "status_agents.sh"
SEP = "\x1f"


def _install_bsd_stat_shim_if_linux(iso: IsolatedEnv) -> None:
    """When forcing _proc_linux="" on Linux, emulate BSD `stat -f %m` for _file_mtime."""
    if sys.platform != "darwin":
        iso.add_script_shim(
            "stat",
            f"""#!{PYTHON}
import os, sys
if len(sys.argv) >= 4 and sys.argv[1] == "-f":
    st = os.stat(sys.argv[3])
    fmt = sys.argv[2]
    out = fmt.replace("%m", str(int(st.st_mtime))).replace("%z", str(st.st_size))
    print(out)
else:
    os.execv("/usr/bin/stat", sys.argv)
""",
        )


class TestStatusAgentsScript(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_agents_")
        self.addCleanup(self.iso.cleanup)
        _install_bsd_stat_shim_if_linux(self.iso)
        self.no_proc = str(self.iso.root / "no_proc")

    def _mock_tmux(self, adapters: str, title_max: str, pane_rows: list[tuple[str, str, str, str, str]]) -> None:
        panes_out = "\n".join(SEP.join(r) for r in pane_rows) + ("\n" if pane_rows else "")
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{adapters}{SEP}{title_max}\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": panes_out, "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )

    def _run(self, extra_env: dict[str, str | None] | None = None) -> None:
        env = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        res = self.iso.run_bash(STATUS_AGENTS_SH, extra_env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout, "")

    def test_empty_adapters_clears_stale_labels_without_ps(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        # Case 1: no stale labels -> zero set-option, zero ps
        self._mock_tmux("", "50", [("%1", "100", "/dev/ttys001", "", "zsh")])
        self._run()
        self.assertEqual(self.iso.read_calls("ps"), [])
        set_calls = [c for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(set_calls, [])

        # Case 2: stale labels on %1 and %3 -> single batched set-option -pu, zero ps
        self.iso.clear_calls()
        self._mock_tmux(
            "",
            "50",
            [
                ("%1", "100", "/dev/ttys001", "[Old1]", "zsh"),
                ("%2", "200", "/dev/ttys002", "", "vim"),
                ("%3", "300", "/dev/ttys003", "[Old3]", "zsh"),
            ],
        )
        self._run()
        self.assertEqual(self.iso.read_calls("ps"), [])
        set_calls = [c for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(len(set_calls), 1)
        self.assertEqual(
            set_calls[0]["argv"],
            ["set-option", "-pu", "-t", "%1", "@agent_label", ";", "set-option", "-pu", "-t", "%3", "@agent_label"],
        )

    def test_empty_panes_exits_cleanly(self) -> None:
        self._mock_tmux("/fake/claude.sh", "50", [])
        self._run()
        self.assertEqual([c for c in self.iso.read_calls("tmux") if c["argv"][0] == "set-option"], [])

    def test_batched_diffing_and_generic_adapter_contract(self) -> None:
        args_log = self.iso.root / "adapter_args.txt"
        a1 = self.iso.root / "first.sh"
        a1.write_text(
            f"""#!/usr/bin/env bash
printf '%s|%s|%s|%s|%s\\n' "$1" "$2" "$3" "$TMUX_CONF_DIR" "${{TMUX_PROC_SNAPSHOT:+HAS_SNAP}}" >> "{args_log}"
case "$1" in
  100) echo "[FirstNew]" ;;
  200) echo "[SameLabel]" ;;
  300) echo "[Updated]" ;;
esac
""",
            encoding="utf-8",
        )
        a2 = self.iso.root / "second.sh"
        a2.write_text(
            f"""#!/usr/bin/env bash
echo "SECOND_CALLED:$1" >> "{args_log}"
[[ $1 == 400 ]] && echo "[FromSecond]"
""",
            encoding="utf-8",
        )
        missing = self.iso.root / "does_not_exist.sh"

        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 100 ttys001 zsh\n", "rc": 0})
        self._mock_tmux(
            f"{missing} {a1} {a2}",
            "40",
            [
                ("%1", "100", "/dev/ttys001", "", "t1"),  # new label (a1 wins; a2 must not run)
                ("%2", "200", "/dev/ttys001", "[SameLabel]", "t2"),  # unchanged (omitted from tmux call)
                ("%3", "300", "/dev/ttys002", "[Old]", "t3"),  # updated
                ("%4", "400", "/dev/ttys002", "[Stale]", "t4"),  # a1 empty -> a2 wins
                ("%5", "500", "/dev/ttys003", "[ClearMe]", "t5"),  # both empty -> unset
            ],
        )
        self._run()

        # Exactly 1 deduplicated ps snapshot call
        ps_calls = self.iso.read_calls("ps")
        self.assertEqual(len(ps_calls), 1)
        self.assertIn("ttys001,ttys002,ttys003", ps_calls[0]["argv"])

        # First non-empty adapter wins: a2 NOT called for 100, 200, 300
        logged = args_log.read_text(encoding="utf-8")
        self.assertIn("100|/dev/ttys001|40|", logged)
        self.assertIn("HAS_SNAP", logged)
        self.assertNotIn("SECOND_CALLED:100", logged)
        self.assertNotIn("SECOND_CALLED:200", logged)
        self.assertNotIn("SECOND_CALLED:300", logged)
        self.assertIn("SECOND_CALLED:400", logged)

        # Exactly ONE batched tmux set-option call covering %1, %3, %4, %5 (NOT unchanged %2)
        set_calls = [c for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(len(set_calls), 1)
        self.assertEqual(
            set_calls[0]["argv"],
            [
                "set-option", "-p", "-t", "%1", "@agent_label", "[FirstNew]",
                ";", "set-option", "-p", "-t", "%3", "@agent_label", "[Updated]",
                ";", "set-option", "-p", "-t", "%4", "@agent_label", "[FromSecond]",
                ";", "set-option", "-pu", "-t", "%5", "@agent_label",
            ],
        )

    def test_inlined_claude_fast_path_yolo_glyphs_escaping_and_truncation(self) -> None:
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "\n".join(
                    [
                        "100 1 100 101 ttys001 -zsh",
                        "101 100 101 101 ttys001 /opt/bin/claude --dangerously-skip-permissions",
                        "200 1 200 201 ttys002 -zsh",
                        "201 200 201 201 ttys002 node /x/@anthropic-ai/claude-code/cli.js --permission-mode=bypassPermissions",
                        "300 1 300 301 ttys003 -zsh",
                        "301 300 301 301 ttys003 /home/u/.local/share/claude/versions/2.1.0",
                        "400 1 400 401 ttys004 -zsh",
                        "401 400 401 401 ttys004 claude",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )
        self._mock_tmux(
            "/any/path/claude.sh",
            "12",
            [
                ("%1", "100", "/dev/ttys001", "", "✳ ⠋ Fix #4\x1b"),
                ("%2", "200", "/dev/ttys002", "", "·\t123456789012345"),
                ("%3", "300", "/dev/ttys003", "", "✳   \x07"),
                ("%4", "400", "/dev/ttys004", "", "Short Title!"),
            ],
        )
        self._run()

        set_calls = [c for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(len(set_calls), 1)
        self.assertEqual(
            set_calls[0]["argv"],
            [
                "set-option", "-p", "-t", "%1", "@agent_label", "(YOLO) [Fix ##4]",
                ";", "set-option", "-p", "-t", "%2", "@agent_label", "(YOLO) [123456789...]",
                ";", "set-option", "-p", "-t", "%3", "@agent_label", "[Claude Code]",
                ";", "set-option", "-p", "-t", "%4", "@agent_label", "[Short Title!]",
            ],
        )

    def test_inlined_agy_fast_path_sqlite_cache_and_fallback(self) -> None:
        agy_dir = self.iso.root / "agy_cfg"
        agy_dir.mkdir()
        db_path = agy_dir / "conversation_summaries.db"
        con = sqlite3.connect(str(db_path))
        con.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, title TEXT)")
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?)",
            ("11111111-2222-3333-4444-555555555555", "Debug #99\x1b issue"),
        )
        con.commit()
        con.close()

        # High synthetic PIDs that cannot exist in real /proc/<pid>/fd on Linux
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "\n".join(
                    [
                        "999900 1 999900 999901 ttys001 -zsh",
                        "999901 999900 999901 999901 ttys001 /usr/local/bin/agy --dangerously-skip-permissions",
                        "999910 1 999910 999911 ttys002 -zsh",
                        "999911 999910 999911 999911 ttys002 agy",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )
        self.iso.add_dispatcher(
            "lsof",
            rules=[
                {
                    "contains": ["999901"],
                    "stdout": "p999901\nf104\nn/tmp/presence/11111111-2222-3333-4444-555555555555.lock\n",
                    "rc": 0,
                },
                {"contains": ["999911"], "stdout": "", "rc": 0},
            ],
        )
        self._mock_tmux(
            "/any/path/agy.sh",
            "50",
            [
                ("%1", "999900", "/dev/ttys001", "", ""),
                ("%2", "999910", "/dev/ttys002", "", ""),
            ],
        )
        self._run({"AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"})

        set_calls = [c for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(len(set_calls), 1)
        self.assertEqual(
            set_calls[0]["argv"],
            [
                "set-option", "-p", "-t", "%1", "@agent_label", "(YOLO) [Debug ##99 issue]",
                ";", "set-option", "-p", "-t", "%2", "@agent_label", "[Antigravity]",
            ],
        )

        # Cache file written for 999901, NOT for fallback 999911
        cache_file = self.iso.cache / "tmux-agent" / "agy-999901.title"
        self.assertTrue(cache_file.is_file())
        self.assertEqual(cache_file.read_text(encoding="utf-8"), "Debug #99 issue\n")
        self.assertFalse((self.iso.cache / "tmux-agent" / "agy-999911.title").exists())

        # Second run hits cache for 999901 without invoking lsof
        self.iso.clear_calls()
        self._mock_tmux("/any/path/agy.sh", "50", [("%1", "999900", "/dev/ttys001", "", "")])
        self._run({"AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"})
        self.assertEqual(self.iso.read_calls("lsof"), [])

        # Expired cache re-queries lsof
        old = time.time() - 120
        os.utime(cache_file, (old, old))
        self.iso.clear_calls()
        self._run({"AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"})
        self.assertEqual(len(self.iso.read_calls("lsof")), 1)


if __name__ == "__main__":
    unittest.main()
