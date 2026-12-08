"""Unit tests for tmux/.config/tmux/scripts/status_agents.sh."""

from __future__ import annotations

import os
import time
import unittest

from tests.common import TMUX_SCRIPTS_DIR
from tests.tmux.helpers import (
    SEP,
    TmuxIsoTestCase,
    make_agy_db,
    make_fake_procfs,
    mock_tmux_panes,
    ps_snap,
    tmux_set_calls,
)

STATUS_AGENTS_SH = TMUX_SCRIPTS_DIR / "status_agents.sh"


class TestStatusAgentsScript(TmuxIsoTestCase):
    iso_prefix = "tmux_agents_"
    use_bsd_stat_shim = True

    def _mock_tmux(self, adapters: str, title_max: str, pane_rows: list[tuple[str, str, str, str, str]]) -> None:
        mock_tmux_panes(self.iso, display=f"{adapters}{SEP}{title_max}\n", panes=pane_rows)

    def _run_sa(self, extra_env: dict[str, str | None] | None = None, *, path: str | None = None) -> None:
        res = self.run_sh(STATUS_AGENTS_SH, extra_env=extra_env, path=path)
        self.assertEqual((res.returncode, res.stdout), (0, ""), res.stderr)

    def test_empty_adapters_and_empty_panes(self) -> None:
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        self._mock_tmux("", "50", [("%1", "100", "/dev/ttys001", "", "zsh")])
        self._run_sa()
        self.assertEqual(self.iso.read_calls("ps"), [])
        self.assertEqual(tmux_set_calls(self.iso), [])

        self.iso.clear_calls()
        self._mock_tmux("", "50", [("%1", "100", "/dev/ttys001", "[Old1]", "zsh"), ("%2", "200", "/dev/ttys002", "", "vim"), ("%3", "300", "/dev/ttys003", "[Old3]", "zsh")])
        self._run_sa()
        self.assertEqual(self.iso.read_calls("ps"), [])
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-pu", "-t", "%1", "@agent_label", ";", "set-option", "-pu", "-t", "%3", "@agent_label"]])

        self.iso.clear_calls()
        self._mock_tmux("/fake/claude.sh", "50", [])
        self._run_sa()
        self.assertEqual(tmux_set_calls(self.iso), [])

    def test_batched_diffing_and_generic_adapter_contract(self) -> None:
        args_log = self.iso.root / "adapter_args.txt"
        a1 = self.iso.root / "first.sh"
        a1.write_text(
            f"""#!/usr/bin/env bash
printf '%s|%s|%s|%s|%s\\n' "$1" "$2" "$3" "$TMUX_CONF_DIR" "${{TMUX_PROC_SNAPSHOT:+HAS_SNAP}}" >> "{args_log}"
case "$1" in 100) echo "[FirstNew]" ;; 200) echo "[SameLabel]" ;; 300) echo "[Updated]" ;; esac
""",
            encoding="utf-8",
        )
        a2 = self.iso.root / "second.sh"
        a2.write_text(f'#!/usr/bin/env bash\necho "SECOND_CALLED:$1" >> "{args_log}"\n[[ $1 == 400 ]] && echo "[FromSecond]"\n', encoding="utf-8")

        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 100 ttys001 zsh\n", "rc": 0})
        self._mock_tmux(
            f"{self.iso.root / 'missing.sh'} {a1} {a2}",
            "40",
            [
                ("%1", "100", "/dev/ttys001", "", "t1"),
                ("%2", "200", "/dev/ttys001", "[SameLabel]", "t2"),
                ("%3", "300", "/dev/ttys002", "[Old]", "t3"),
                ("%4", "400", "/dev/ttys002", "[Stale]", "t4"),
                ("%5", "500", "/dev/ttys003", "[ClearMe]", "t5"),
            ],
        )
        self._run_sa()

        ps_calls = self.iso.read_calls("ps")
        self.assertEqual(len(ps_calls), 1)
        self.assertIn("ttys001,ttys002,ttys003", ps_calls[0]["argv"])

        logged = args_log.read_text(encoding="utf-8")
        self.assertIn("100|/dev/ttys001|40|", logged)
        self.assertIn("HAS_SNAP", logged)
        for pid in ("100", "200", "300"):
            self.assertNotIn(f"SECOND_CALLED:{pid}", logged)
        self.assertIn("SECOND_CALLED:400", logged)

        self.assertEqual(
            tmux_set_calls(self.iso),
            [["set-option", "-p", "-t", "%1", "@agent_label", "[FirstNew]", ";", "set-option", "-p", "-t", "%3", "@agent_label", "[Updated]", ";", "set-option", "-p", "-t", "%4", "@agent_label", "[FromSecond]", ";", "set-option", "-pu", "-t", "%5", "@agent_label"]],
        )

    def test_inlined_claude_fast_path_yolo_glyphs_escaping_and_truncation(self) -> None:
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": ps_snap(
                    [
                        "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 /opt/bin/claude --dangerously-skip-permissions",
                        "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 node /x/@anthropic-ai/claude-code/cli.js --permission-mode=bypassPermissions",
                        "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 /home/u/.local/share/claude/versions/2.1.0",
                        "400 1 400 401 ttys004 -zsh", "401 400 401 401 ttys004 claude",
                    ]
                ),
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
        self._run_sa()
        self.assertEqual(
            tmux_set_calls(self.iso),
            [["set-option", "-p", "-t", "%1", "@agent_label", "(YOLO) [Fix ##4]", ";", "set-option", "-p", "-t", "%2", "@agent_label", "(YOLO) [123456789...]", ";", "set-option", "-p", "-t", "%3", "@agent_label", "[Claude Code]", ";", "set-option", "-p", "-t", "%4", "@agent_label", "[Short Title!]"]],
        )

    def test_inlined_agy_fast_path_sqlite_cache_and_fallback(self) -> None:
        agy_dir = self.iso.root / "agy_cfg"
        make_agy_db(agy_dir, [("11111111-2222-3333-4444-555555555555", "Debug #99\x1b issue")])

        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": ps_snap(
                    [
                        "999900 1 999900 999901 ttys001 -zsh", "999901 999900 999901 999901 ttys001 /usr/local/bin/agy --dangerously-skip-permissions",
                        "999910 1 999910 999911 ttys002 -zsh", "999911 999910 999911 999911 ttys002 agy",
                    ]
                ),
                "rc": 0,
            },
        )
        self.iso.add_dispatcher(
            "lsof",
            rules=[
                {"contains": ["999901"], "stdout": "p999901\nf104\nn/tmp/presence/11111111-2222-3333-4444-555555555555.lock\n", "rc": 0},
                {"contains": ["999911"], "stdout": "", "rc": 0},
            ],
        )
        self._mock_tmux("/any/path/agy.sh", "50", [("%1", "999900", "/dev/ttys001", "", ""), ("%2", "999910", "/dev/ttys002", "", "")])
        self._run_sa({"AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"})
        self.assertEqual(
            tmux_set_calls(self.iso),
            [["set-option", "-p", "-t", "%1", "@agent_label", "(YOLO) [Debug ##99 issue]", ";", "set-option", "-p", "-t", "%2", "@agent_label", "[Antigravity]"]],
        )
        cache_file = self.iso.cache / "tmux-agent" / "agy-999901.title"
        self.assertEqual(cache_file.read_text(encoding="utf-8"), "Debug #99 issue\n")
        self.assertFalse((self.iso.cache / "tmux-agent" / "agy-999911.title").exists())

        # Cache hit avoids lsof
        self.iso.clear_calls()
        self._mock_tmux("/any/path/agy.sh", "50", [("%1", "999900", "/dev/ttys001", "", "")])
        self._run_sa({"AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"})
        self.assertEqual(self.iso.read_calls("lsof"), [])
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-p", "-t", "%1", "@agent_label", "(YOLO) [Debug ##99 issue]"]])

        # Expired cache refreshes from DB
        make_agy_db(agy_dir, [("11111111-2222-3333-4444-555555555555", "Refreshed #2 Title")])
        old = time.time() - 120
        os.utime(cache_file, (old, old))
        self.iso.clear_calls()
        self._run_sa({"AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"})
        self.assertEqual(len(self.iso.read_calls("lsof")), 1)
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-p", "-t", "%1", "@agent_label", "(YOLO) [Refreshed ##2 Title]"]])

    def test_agy_sqlite_edge_cases_null_title_missing_tools_and_procfs_fd(self) -> None:
        id_null, id_valid, id_unmatched = (
            "11111111-1111-1111-1111-111111111111",
            "22222222-2222-2222-2222-222222222222",
            "33333333-3333-3333-3333-333333333333",
        )
        agy_dir = self.iso.root / "agy_edges"
        db_path = make_agy_db(agy_dir, [(id_null, None), (id_valid, "Good Title")])
        self.iso.add_dispatcher("ps", default={"stdout": "999920 1 999920 999921 ttys001 -zsh\n999921 999920 999921 999921 ttys001 agy\n", "rc": 0})
        cache_file = self.iso.cache / "tmux-agent" / "agy-999921.title"

        def run_case(lock_id: str, *, path: str | None = None) -> list[str]:
            cache_file.unlink(missing_ok=True)
            self.iso.clear_calls()
            self.iso.add_dispatcher("lsof", default={"stdout": f"p999921\nn/tmp/presence/{lock_id}.lock\n", "rc": 0})
            self._mock_tmux("/any/path/agy.sh", "50", [("%1", "999920", "/dev/ttys001", "", "")])
            self._run_sa({"AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"}, path=path)
            return tmux_set_calls(self.iso)[0]

        self.assertEqual(run_case(id_null), ["set-option", "-p", "-t", "%1", "@agent_label", "[Antigravity]"])
        self.assertEqual(run_case(id_unmatched), ["set-option", "-p", "-t", "%1", "@agent_label", "[Antigravity]"])
        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=True)
        self.assertEqual(run_case(id_valid, path=no_py), ["set-option", "-p", "-t", "%1", "@agent_label", "[Antigravity]"])

        self.iso.clear_calls()
        self._mock_tmux("/any/path/agy.sh", "50", [("%1", "999920", "/dev/ttys001", "", "")])
        (self.iso.bin_dir / "lsof").unlink(missing_ok=True)
        self._run_sa({"AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"}, path=self.iso.make_restricted_path(exclude={"lsof"}, extra_tools={"python3"}, prepend_shims=True))
        self.assertEqual(tmux_set_calls(self.iso)[0], ["set-option", "-p", "-t", "%1", "@agent_label", "[Antigravity]"])

        db_path.write_text("corrupt sqlite file", encoding="utf-8")
        self.assertEqual(run_case(id_valid), ["set-option", "-p", "-t", "%1", "@agent_label", "[Antigravity]"])
        db_path.unlink()
        self.assertEqual(run_case(id_valid), ["set-option", "-p", "-t", "%1", "@agent_label", "[Antigravity]"])
        self.assertFalse(cache_file.exists())

        # Synthetic /proc/<pid>/fd + Linux stat -c %Y
        make_agy_db(agy_dir, [(id_valid, "Linux Procfs Title")])
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {"pid": 600, "ppid": 1, "pgrp": 600, "tty_nr": 34817, "tpgid": 601, "cmdline": ["zsh"], "children": [601]},
                {"pid": 601, "ppid": 600, "pgrp": 601, "tty_nr": 34817, "tpgid": 601, "cmdline": ["agy"]},
            ],
        )
        fd_dir = proc_dir / "601" / "fd"
        fd_dir.mkdir()
        (fd_dir / "4").symlink_to(f"/tmp/agy/presence/{id_valid}.lock")
        stat_log = self.iso.root / "gnu_stat.log"
        self.iso.add_script_shim(
            "stat",
            f"""#!/usr/bin/env python3
import os, sys
with open({str(stat_log)!r}, "a", encoding="utf-8") as lf:
    lf.write(" ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:4] == ["-L", "-c", "%t %T"] and sys.argv[4] == "/dev/pts/1":
    print("88 1")
elif len(sys.argv) >= 4 and sys.argv[1] == "-c" and sys.argv[2] == "%Y":
    print(int(os.stat(sys.argv[3]).st_mtime))
else:
    sys.exit(1)
""",
        )
        self.iso.clear_calls()
        self.iso.add_dispatcher("lsof", default={"stdout": "", "rc": 1})
        self._mock_tmux("/any/path/agy.sh", "50", [("%1", "600", "/dev/pts/1", "", "")])
        self._run_sa({"TMUX_PROC_ROOT": str(proc_dir), "AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"})
        self.assertEqual(self.iso.read_calls("lsof"), [])
        self.assertEqual(tmux_set_calls(self.iso)[0], ["set-option", "-p", "-t", "%1", "@agent_label", "[Linux Procfs Title]"])

        stat_log.write_text("", encoding="utf-8")
        self.iso.clear_calls()
        self._run_sa({"TMUX_PROC_ROOT": str(proc_dir), "AGY_CONFIG_DIR": str(agy_dir), "AGY_TITLE_TTL": "60"})
        self.assertIn(f"-c %Y {self.iso.cache / 'tmux-agent' / 'agy-601.title'}", stat_log.read_text(encoding="utf-8"))

    def test_claude_variants_false_positives_title_max_batching_empty_cache_and_xdg(self) -> None:
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": ps_snap(
                    [
                        "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 node /usr/bin/claude --permission-mode bypassPermissions",
                        "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 myclaude",
                        "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 myagy",
                    ]
                ),
                "rc": 0,
            },
        )
        title_55 = "z" * 55
        for bad_max in ("", "0", "bad"):
            self.iso.clear_calls()
            self._mock_tmux("/any/claude.sh /any/agy.sh", bad_max, [("%1", "100", "/dev/ttys001", "", title_55), ("%2", "200", "/dev/ttys002", "[StaleC]", "t2"), ("%3", "300", "/dev/ttys003", "[StaleA]", "t3")])
            self._run_sa()
            self.assertEqual(
                tmux_set_calls(self.iso),
                [["set-option", "-p", "-t", "%1", "@agent_label", f"(YOLO) [{'z' * 47}...]", ";", "set-option", "-pu", "-t", "%2", "@agent_label", ";", "set-option", "-pu", "-t", "%3", "@agent_label"]],
            )

        self.iso.clear_calls()
        self._mock_tmux("/any/claude.sh /any/agy.sh", "50", [("%1", "100", "/dev/ttys001", f"(YOLO) [{'z' * 47}...]", title_55), ("%2", "200", "/dev/ttys002", "", "t2"), ("%3", "300", "/dev/ttys003", "", "t3")])
        self._run_sa()
        self.assertEqual(tmux_set_calls(self.iso), [])

        self.iso.clear_calls()
        self._mock_tmux("/any/claude.sh /any/agy.sh", "50", [("%2", "200", "/dev/ttys002", "[StaleFirst]", "t2"), ("%1", "100", "/dev/ttys001", "", "Short"), ("%3", "300", "/dev/ttys003", "[StaleLast]", "t3")])
        self._run_sa()
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-pu", "-t", "%2", "@agent_label", ";", "set-option", "-p", "-t", "%1", "@agent_label", "(YOLO) [Short]", ";", "set-option", "-pu", "-t", "%3", "@agent_label"]])

        # Empty cache file within TTL falls through; unset XDG defaults resolve under $HOME
        conv_id = "99999999-8888-7777-6666-555555555555"
        make_agy_db(self.iso.home / ".gemini" / "antigravity-cli", [(conv_id, "LongAgyTitle123456")])
        default_cache = self.iso.home / ".cache" / "tmux-agent" / "agy-999951.title"
        default_cache.parent.mkdir(parents=True, exist_ok=True)
        default_cache.write_text("", encoding="utf-8")
        self.iso.add_dispatcher("ps", default={"stdout": "999950 1 999950 999951 ttys001 -zsh\n999951 999950 999951 999951 ttys001 agy\n", "rc": 0})
        self.iso.add_dispatcher("lsof", default={"stdout": f"p999951\nn/tmp/presence/{conv_id}.lock\n", "rc": 0})
        self.iso.clear_calls()
        self._mock_tmux("/any/agy.sh", "12", [("%1", "999950", "/dev/ttys001", "", "")])
        self._run_sa({"XDG_CACHE_HOME": None, "AGY_CONFIG_DIR": None, "AGY_TITLE_TTL": "60"})
        self.assertEqual(len(self.iso.read_calls("lsof")), 1)
        self.assertEqual(default_cache.read_text(encoding="utf-8"), "LongAgyTitle123456\n")
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-p", "-t", "%1", "@agent_label", "[LongAgyTi...]"]])

    def test_native_layer_adapter_api_zero_forks_in_status_agents(self) -> None:
        fork_log = self.iso.root / "status_agents_forks.log"
        layer_a = self.iso.root / "layer_work.sh"
        layer_a.write_text(
            f"""#!/usr/bin/env bash
# tmux-agent-api: 1
AGENT_PROC_RE='^([^ ]*/)?work-cli( |$)'
agent_format_label() {{ local t=${{6:-Work}}; _AGENT_LABEL="[${{t//#/##}}]"; }}
if [[ ${{BASH_SOURCE[0]}} == "$0" ]]; then echo "FORKED" >> "{fork_log}"; exit 99; fi
""",
            encoding="utf-8",
        )
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 /opt/bin/work-cli\n200 1 200 200 ttys002 -zsh\n", "rc": 0})
        self._mock_tmux(str(layer_a), "50", [("%1", "100", "/dev/ttys001", "", "Feature #7"), ("%2", "200", "/dev/ttys002", "[Stale]", "zsh")])
        self._run_sa()
        self.assertFalse(fork_log.exists())
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-p", "-t", "%1", "@agent_label", "[Feature ##7]", ";", "set-option", "-pu", "-t", "%2", "@agent_label"]])


if __name__ == "__main__":
    unittest.main()
