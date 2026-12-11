"""Unit tests for tmux/.config/tmux/scripts/agent_status.sh."""

from __future__ import annotations

import json
import unittest

from tests.common import TMUX_DIR, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import SEP, TmuxIsoTestCase, mock_tmux_panes, ps_snap, tmux_set_calls

AGENT_STATUS_SH = TMUX_SCRIPTS_DIR / "agent_status.sh"
CLAUDE_SH = TMUX_DIR / "agents" / "claude.sh"
AGY_SH = TMUX_DIR / "agents" / "agy.sh"


class TestAgentStatusCoordinator(TmuxIsoTestCase):
    iso_prefix = "tmux_agent_status_"

    def _run_as(self, args: list[str], *, stdin: str = "", extra_env: dict[str, str | None] | None = None, path: str | None = None):
        return self.run_sh(AGENT_STATUS_SH, args, stdin=stdin, extra_env=extra_env, path=path)

    def _claude_panes_and_ps(
        self,
        specs: list[tuple[str, str, str, str, str]],
        *,
        with_window: bool = False,
    ) -> tuple[list[tuple[str, ...]], str]:
        """Build (pane_rows, ps_snapshot) for specs = [(pid, st, sess, win_idx, pane_idx), ...]."""
        pane_rows: list[tuple[str, ...]] = []
        ps_lines: list[str] = []
        for idx, (pid, st, sess, widx, pidx) in enumerate(specs, start=1):
            pnum = pid.lstrip("%")
            if st:
                self.write_pane_state(pnum, {"agent": "claude", "tag": "CC", "pane_id": pid, "state": st, "updated_at": 100.0 * idx})
            base_pid = idx * 100
            tty = f"ttys{idx:03d}"
            row: tuple[str, ...] = (pid, sess, widx, pidx, str(base_pid), f"/dev/{tty}", f"/u/r{idx}", "✳ T", "[T]", f"r{idx}")
            if with_window:
                row = (*row, f"@{widx}", "")
            pane_rows.append(row)
            ps_lines.append(f"{base_pid} 1 {base_pid} {base_pid + 1} {tty} -zsh")
            ps_lines.append(f"{base_pid + 1} {base_pid} {base_pid + 1} {base_pid + 1} {tty} claude")
        return pane_rows, ps_snap(ps_lines)

    def test_setup_runs_companions_and_skips_missing(self) -> None:
        log = self.iso.root / "setup.log"
        a1 = self.iso.root / "alpha.sh"
        a1.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        (self.iso.root / "alpha_status.sh").write_text(
            f'#!/usr/bin/env bash\necho "alpha:$1" >> "{log}"\n', encoding="utf-8"
        )
        a2 = self.iso.root / "beta.sh"
        a2.write_text("#!/usr/bin/env bash\n", encoding="utf-8")

        self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@agent_adapters"], "stdout": f"{a1} {a2} {a1}\n", "rc": 0}])
        res = self._run_as(["--setup"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["alpha:setup"])

        self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@agent_adapters"], "stdout": "\n", "rc": 0}])
        self.assertEqual(self._run_as(["--setup"]).returncode, 0)

    def test_mark_seen_clears_only_waiting(self) -> None:
        self.iso.add_dispatcher("tmux", default={"stdout": "", "rc": 0})
        self.write_pane_state("1", {"agent": "claude", "pane_id": "%1", "state": "waiting", "reason": "done", "updated_at": 100})
        self.write_pane_state("2", {"agent": "agy", "pane_id": "%2", "state": "needs_attention", "reason": "reviewing", "updated_at": 100})
        self.write_pane_state("3", {"agent": "claude", "pane_id": "%3", "state": "working", "reason": "tool", "updated_at": 100})

        for pid in ("%1", "%2", "%3", "%99"):
            self.assertEqual(self._run_as(["--mark-seen", pid]).returncode, 0)

        s1 = self.read_pane_state("1")
        self.assertEqual((s1["state"], s1["reason"]), ("idle", ""))
        self.assertIn("seen_at", s1)
        self.assertEqual(self.read_pane_state("2")["state"], "needs_attention")
        self.assertEqual(self.read_pane_state("3")["state"], "working")

        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-pu", "-t", "%1", "@agent_unread"]])
        dm_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "display-message"]
        self.assertEqual(len(dm_calls), 1)

    def test_list_empty_adapters_skips_ps(self) -> None:
        mock_tmux_panes(self.iso, display=f"{SEP}50{SEP}main{SEP}%1\n")
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        res = self._run_as(["--list"])
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertFalse(data["adapters_configured"])
        self.assertEqual(data["agents"], [])
        self.assertEqual(self.iso.read_calls("ps"), [])

    def test_list_discovery_sorting_custom_adapters_probe_and_pruning(self) -> None:
        work_a = self.iso.root / "workbot.sh"
        work_a.write_text('#!/usr/bin/env bash\n[[ $1 == 500 ]] && echo "[Work ##1 Task]"\n', encoding="utf-8")
        (self.iso.root / "workbot_status.sh").write_text(
            '#!/usr/bin/env bash\n[[ $1 == probe ]] && echo "working running"\n', encoding="utf-8"
        )
        plain_a = self.iso.root / "codex.sh"
        plain_a.write_text('#!/usr/bin/env bash\n[[ $1 == 600 ]] && echo "[Codex Session]"\n', encoding="utf-8")

        self.write_pane_state("1", {"agent": "agy", "tag": "AGY", "pane_id": "%1", "state": "needs_attention", "reason": "reviewing", "updated_at": 100.0})
        self.write_pane_state("2", {"agent": "claude", "tag": "CC", "pane_id": "%2", "state": "needs_attention", "reason": "permission", "updated_at": 200.0})
        self.write_pane_state("3", {"agent": "claude", "tag": "CC", "pane_id": "%3", "state": "waiting", "reason": "done", "updated_at": 150.0})
        # %5 has stale claude state file while running workbot -> must fall back to workbot_status.sh probe
        self.write_pane_state("5", {"agent": "claude", "tag": "CC", "pane_id": "%5", "state": "needs_attention", "reason": "old", "updated_at": 999.0})
        self.write_pane_state("99", {"agent": "agy", "tag": "AGY", "pane_id": "%99", "state": "idle", "updated_at": 50.0})

        pane_rows = [
            ("%1", "main", "2", "1", "100", "/dev/ttys001", "/u/dotfiles", "", "[Fix ##42]"),
            ("%2", "main", "1", "2", "200", "/dev/ttys002", "/u/api", "✳ API", "(YOLO) [API Auth]"),
            ("%3", "other", "1", "1", "300", "/dev/ttys003", "/u/notes", "✳ Notes", "[Write Notes]"),
            ("%4", "main", "3", "1", "400", "/dev/ttys004", "/u/web", "⠋ Build UI", "[Build UI]"),
            ("%5", "main", "4", "1", "500", "/dev/ttys005", "/u/workrepo", "", ""),
            ("%6", "main", "5", "1", "600", "/dev/ttys006", "/u/scratch", "", ""),
            ("%7", "main", "6", "1", "700", "/dev/ttys007", "/u/shell", "zsh", ""),
        ]
        mock_tmux_panes(
            self.iso,
            display=f"{CLAUDE_SH} {AGY_SH} {work_a} {plain_a}{SEP}50{SEP}main{SEP}%2{SEP}{SEP}/dev/ttys009\n",
            panes=pane_rows,
        )
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": ps_snap(
                    [
                        "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 /usr/local/bin/agy",
                        "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 claude --dangerously-skip-permissions",
                        "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 claude",
                        "400 1 400 401 ttys004 -zsh", "401 400 401 401 ttys004 claude",
                        "500 1 500 501 ttys005 -zsh", "600 1 600 601 ttys006 -zsh", "700 1 700 700 ttys007 -zsh",
                    ]
                ),
                "rc": 0,
            },
        )
        res = self._run_as(["--list"], extra_env={"SWITCHER_PANE": "#{pane_id}", "SWITCHER_CLIENT": "#{client_name}"})
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["adapters_configured"] and data["multi_session"])
        self.assertEqual((data["current_session"], data["current_pane"], data["current_client"]), ("main", "%2", "/dev/ttys009"))

        agents = data["agents"]
        self.assertEqual([a["pane_id"] for a in agents], ["%2", "%1", "%3", "%4", "%5", "%6"])
        self.assertEqual([a["state"] for a in agents], ["needs_attention", "needs_attention", "waiting", "working", "working", "idle"])
        by_id = {a["pane_id"]: a for a in agents}
        self.assertEqual((by_id["%2"]["location"], by_id["%2"]["is_current"]), ("1.2", True))
        self.assertEqual((by_id["%1"]["location"], by_id["%1"]["is_current"]), ("2.1", False))
        self.assertEqual(by_id["%3"]["location"], "other:1.1")
        self.assertEqual((by_id["%1"]["title"], by_id["%5"]["title"]), ("[Fix #42]", "[Work #1 Task]"))
        self.assertEqual(by_id["%6"]["tag"], "CODEX")
        pdir = self.iso.state / "tmux-agent-status" / "panes"
        self.assertFalse((pdir / "99.json").exists())
        self.assertTrue((pdir / "1.json").exists())

    def test_chip_rendering_severity_backgrounds_and_empty(self) -> None:
        mock_tmux_panes(self.iso, display=f"{SEP}50{SEP}main{SEP}%1\n")
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        r_empty = self._run_as(["--chip"])
        self.assertEqual((r_empty.returncode, r_empty.stdout), (0, ""))
        self.assertEqual(self.iso.read_calls("ps"), [])

        pdir = self.iso.state / "tmux-agent-status" / "panes"
        for states, expected_bg_opt, must_have, must_omit in (
            (
                [("%1", "needs_attention"), ("%2", "waiting"), ("%3", "waiting"), ("%4", "working"), ("%5", "idle")],
                "@agent_chip_attn_bg",
                ("#[#{E:@agent_chip_attn_fg}] ● 1 #[nobold]", "#[#{E:@agent_chip_wait_fg}] ◉ 2 ", "#[#{E:@agent_chip_work_fg}] ◐ 1 ", "#[#{E:@agent_chip_idle_fg}] ○ 1 "),
                (),
            ),
            ([("%1", "waiting"), ("%2", "working")], "@agent_chip_wait_bg", ("◉ 1", "◐ 1"), ("●", "○")),
            ([("%1", "working"), ("%2", "working")], "@agent_chip_work_bg", ("◐ 2",), ("●", "◉", "○")),
            ([("%1", "idle"), ("%2", "idle")], "@agent_chip_idle_bg", ("○ 2",), ("●", "◉", "◐")),
        ):
            for f in pdir.glob("*.json"):
                f.unlink()
            pane_rows, snap = self._claude_panes_and_ps([(pid, st, "main", str(i), "1") for i, (pid, st) in enumerate(states, 1)])
            mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1\n", panes=pane_rows)
            self.iso.add_dispatcher("ps", default={"stdout": snap, "rc": 0})
            res = self._run_as(["--chip"])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(f"#[range=user|agents]#[#{{E:{expected_bg_opt}}}]", res.stdout)
            for tok in must_have:
                self.assertIn(tok, res.stdout)
            for tok in must_omit:
                self.assertNotIn(tok, res.stdout)

        mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1\n", panes=[("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/r", "zsh", "")])
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 100 ttys001 -zsh\n", "rc": 0})
        self.assertEqual(self._run_as(["--chip"]).stdout, "")

    def test_refresh_chip_diffing_client_refresh_and_unset(self) -> None:
        pane_rows, snap = self._claude_panes_and_ps([("%1", "needs_attention", "main", "1", "1")])
        self.iso.add_dispatcher("ps", default={"stdout": snap, "rc": 0})

        # 1. Changed chip with 2 clients -> sets @agent_status_chip + refresh-client -S per client
        mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}\n", panes=pane_rows, clients="/dev/ttys001\n/dev/ttys002\n")
        r1 = self._run_as(["--refresh-chip"])
        self.assertEqual((r1.returncode, r1.stdout), (0, ""))
        sets1 = tmux_set_calls(self.iso)
        self.assertEqual(len(sets1), 1)
        self.assertEqual(sets1[0][:3], ["set-option", "-g", "@agent_status_chip"])
        chip_val = sets1[0][3]
        self.assertIn("● 1", chip_val)
        self.assertEqual(sets1[0][4:], [";", "refresh-client", "-S", "-t", "/dev/ttys001", ";", "refresh-client", "-S", "-t", "/dev/ttys002"])

        # 2. Unchanged chip -> zero set-option, zero list-clients
        self.iso.clear_calls()
        mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}{chip_val}\n", panes=pane_rows)
        self.assertEqual(self._run_as(["--refresh-chip"]).returncode, 0)
        self.assertEqual([c["argv"][0] for c in self.iso.read_calls("tmux") if c["argv"]], ["display-message", "list-panes"])

        # 3. Empty adapters with stale chip -> unsets option + refreshes client, zero ps calls
        self.iso.clear_calls()
        mock_tmux_panes(self.iso, display=f"{SEP}50{SEP}main{SEP}%1{SEP}{chip_val}\n", clients="/dev/ttys001\n")
        self.assertEqual(self._run_as(["--refresh-chip"]).returncode, 0)
        self.assertEqual(self.iso.read_calls("ps"), [])
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-gu", "@agent_status_chip", ";", "refresh-client", "-S", "-t", "/dev/ttys001"]])

        # 4. Zero attached clients when chip changes -> sets option without refresh-client
        self.iso.clear_calls()
        mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}\n", panes=pane_rows, clients="\n")
        self.assertEqual(self._run_as(["--refresh-chip"]).returncode, 0)
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-g", "@agent_status_chip", chip_val]])

    def test_native_layer_adapter_api_zero_forks_per_pane_and_probe(self) -> None:
        fork_log = self.iso.root / "unexpected_forks.log"
        work_a = self.iso.root / "workagent.sh"
        work_a.write_text(
            f"""#!/usr/bin/env bash
# tmux-agent-api: 1
AGENT_NAME=workagent
AGENT_TAG=WORK
AGENT_PROC_RE='^([^ ]*/)?work-cli( |$)'
agent_format_label() {{ local t=${{6:-WorkAgent}}; _AGENT_LABEL="[${{t//#/##}}]"; }}
if [[ ${{BASH_SOURCE[0]}} == "$0" ]]; then echo "FORK" >> "{fork_log}"; exit 99; fi
""",
            encoding="utf-8",
        )
        (self.iso.root / "workagent_status.sh").write_text(
            f"""#!/usr/bin/env bash
# tmux-agent-status-api: 1
agent_status_probe() {{
    if [[ $4 == *RUN* ]]; then _AGENT_STATE=working; _AGENT_REASON=probe; else _AGENT_STATE=idle; _AGENT_REASON=; fi
}}
[[ ${{BASH_SOURCE[0]}} == "$0" ]] || return 0
echo "FORK" >> "{fork_log}"; exit 99
""",
            encoding="utf-8",
        )
        hook_only_a = self.iso.root / "hookonly.sh"
        hook_only_a.write_text(
            f"""#!/usr/bin/env bash
# tmux-agent-api: 1
AGENT_NAME=hookonly
AGENT_TAG=HOOK
AGENT_PROC_RE='^hookonly-cli( |$)'
agent_format_label() {{ _AGENT_LABEL="[HookOnly]"; }}
if [[ ${{BASH_SOURCE[0]}} == "$0" ]]; then echo "FORK" >> "{fork_log}"; exit 99; fi
""",
            encoding="utf-8",
        )
        (self.iso.root / "hookonly_status.sh").write_text("#!/usr/bin/env bash\n# tmux-agent-status-api: 1\n", encoding="utf-8")

        self.write_pane_state("1", {"agent": "workagent", "pane_id": "%1", "state": "needs_attention", "reason": "approval", "updated_at": 300.0})
        pane_rows = [
            ("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/cloud/my-ws/google3", "Task #1", "", "my-ws"),
            ("%2", "main", "2", "1", "200", "/dev/ttys002", "/u/repo2", "RUN Task #2", "", ""),
            ("%3", "main", "3", "1", "300", "/dev/ttys003", "/", "Quiet", "", "   "),
            ("%4", "main", "4", "1", "400", "/dev/ttys004", "/u/repo4", "Other", ""),
            ("%5", "main", "5", "1", "500", "/dev/ttys005", "/u/shell", "zsh", "", "shell"),
        ]
        mock_tmux_panes(self.iso, display=f"{work_a} {hook_only_a}{SEP}50{SEP}main{SEP}%1{SEP}\n", panes=pane_rows)
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": ps_snap(
                    [
                        "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 /opt/bin/work-cli",
                        "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 work-cli --fast",
                        "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 work-cli",
                        "400 1 400 401 ttys004 -zsh", "401 400 401 401 ttys004 hookonly-cli",
                        "500 1 500 500 ttys005 -zsh",
                    ]
                ),
                "rc": 0,
            },
        )
        res = self._run_as(["--list"])
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(fork_log.exists(), "Native layer adapter or probe should never fork per pane")
        by_id = {a["pane_id"]: a for a in json.loads(res.stdout)["agents"]}
        self.assertEqual([(by_id[p]["state"], by_id[p]["tag"], by_id[p]["dir_name"]) for p in ("%1", "%2", "%3", "%4")], [
            ("needs_attention", "WORK", "my-ws"),
            ("working", "WORK", "repo2"),
            ("idle", "WORK", "/"),
            ("idle", "HOOK", "repo4"),
        ])
        self.assertEqual((by_id["%1"]["title"], by_id["%4"]["title"]), ("[Task #1]", "[HookOnly]"))

    def test_jump_next_priority_cycling_cross_session_mark_seen_and_messages(self) -> None:
        mock_tmux_panes(self.iso, display=f"{SEP}50{SEP}main{SEP}%1{SEP}{SEP}/dev/ttys001\n")
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        self.assertEqual(self._run_as(["--jump-next", "%1", "/dev/ttys001"]).returncode, 0)
        self.assertEqual(self.iso.read_calls("ps"), [])
        self.assertEqual(
            [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"][:2] == ["display-message", "-c"]],
            [["display-message", "-c", "/dev/ttys001", "No urgent agents"]],
        )

        pane_rows, snap = self._claude_panes_and_ps(
            [
                ("%1", "", "main", "1", "1"),
                ("%2", "", "work", "1", "1"),
                ("%3", "", "main", "2", "1"),
                ("%4", "", "main", "3", "1"),
            ]
        )
        self.iso.add_dispatcher("ps", default={"stdout": snap, "rc": 0})

        def run_jump(args: list[str], *, cur_chip: str = "", default_pane: str = "%4") -> list[list[str]]:
            self.iso.clear_calls()
            mock_tmux_panes(
                self.iso,
                display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}{default_pane}{SEP}{cur_chip}{SEP}/dev/ttys001\n",
                panes=pane_rows,
                clients="/dev/ttys001\n",
            )
            res = self._run_as(["--jump-next", *args])
            self.assertEqual(res.returncode, 0, res.stderr)
            return [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] not in ("display-message", "list-panes", "list-clients")]

        self.write_pane_state("1", {"agent": "claude", "pane_id": "%1", "state": "needs_attention", "updated_at": 300.0})
        self.write_pane_state("2", {"agent": "claude", "pane_id": "%2", "state": "needs_attention", "updated_at": 200.0})
        self.write_pane_state("3", {"agent": "claude", "pane_id": "%3", "state": "waiting", "updated_at": 400.0})
        self.write_pane_state("4", {"agent": "claude", "pane_id": "%4", "state": "working", "updated_at": 500.0})

        # Same-session jump (no switch-client), needs_attention untouched
        self.assertEqual(run_jump([], default_pane="%4"), [["select-window", "-t", "%1", ";", "select-pane", "-t", "%1"]])
        self.assertEqual(self.read_pane_state("1")["state"], "needs_attention")

        # Cross-session jump
        self.assertEqual(run_jump(["%1", "/dev/ttys001"]), [["switch-client", "-c", "/dev/ttys001", "-t", "%2", ";", "select-window", "-t", "%2", ";", "select-pane", "-t", "%2"]])

        # Jump to waiting -> clears @agent_unread, flips waiting->idle, updates chip
        calls3 = run_jump(["%2", "/dev/ttys001"], cur_chip="OLD_CHIP")
        self.assertEqual(self.read_pane_state("3")["state"], "idle")
        self.assertEqual(calls3[0][:5], ["set-option", "-puq", "-t", "%3", "@agent_unread"])
        self.assertEqual(calls3[1][:3], ["set-option", "-g", "@agent_status_chip"])
        self.assertNotIn("◉", calls3[1][3])

        # 3-pane cycling wraps cleanly
        self.write_pane_state("3", {"agent": "claude", "pane_id": "%3", "state": "needs_attention", "updated_at": 100.0})
        for cur, target in (("%1", "%2"), ("%2", "%3"), ("%3", "%1")):
            self.assertEqual(run_jump([cur, "/dev/ttys001"])[0][-2:], ["-t", target])

        # Only urgent pane = needs_attention -> message, state untouched
        self.write_pane_state("2", {"agent": "claude", "pane_id": "%2", "state": "idle", "updated_at": 200.0})
        self.write_pane_state("3", {"agent": "claude", "pane_id": "%3", "state": "idle", "updated_at": 100.0})
        run_jump(["%1", "/dev/ttys001"])
        self.assertIn(["display-message", "-c", "/dev/ttys001", "Already on only urgent agent"], [c["argv"] for c in self.iso.read_calls("tmux")])
        self.assertEqual(self.read_pane_state("1")["state"], "needs_attention")

        # Only urgent pane = waiting -> clears waiting->idle + updates chip
        self.write_pane_state("1", {"agent": "claude", "pane_id": "%1", "state": "waiting", "updated_at": 300.0})
        calls_w = run_jump(["%1", "/dev/ttys001"], cur_chip="OLD")
        self.assertEqual(self.read_pane_state("1")["state"], "idle")
        self.assertIn(["set-option", "-puq", "-t", "%1", "@agent_unread"], calls_w)

        # Zero urgent -> message, no jump/set-option
        self.assertEqual(run_jump(["%4", "/dev/ttys001"]), [])
        self.assertIn(["display-message", "-c", "/dev/ttys001", "No urgent agents"], [c["argv"] for c in self.iso.read_calls("tmux")])

    def test_record_statusline_helper_and_probe_metadata_backward_compat(self) -> None:
        r1 = self._run_as(
            ["--record-statusline", "workagent", "WORK"],
            stdin=json.dumps({"session_id": "ws1", "model": {"display_name": "Gemini 4 Argon (Medium)", "id": "g4"}, "context_window": {"used_percentage": 64.4}}),
            extra_env={"TMUX_PANE": "%1"},
        )
        self.assertEqual((r1.returncode, r1.stdout), (0, ""))
        p1_file = self.iso.state / "tmux-agent-status" / "panes" / "1.json"
        st1 = self.read_pane_state("1")
        self.assertEqual((st1["state"], st1["model"], st1["ctx_pct"]), ("", "Gemini 4 Argon (Medium)", 64.4))

        ino1 = p1_file.stat().st_ino
        self._run_as(["--record-statusline", "workagent", "WORK"], stdin=json.dumps({"session_id": "ws1", "model": "Gemini 4 Argon (Medium)", "ctx_pct": 64.4}), extra_env={"TMUX_PANE": "%1"})
        self.assertEqual(p1_file.stat().st_ino, ino1)

        # Merges into existing hook state without overwriting state/reason/updated_at; tests remaining_percentage + 0 + current_usage ratio
        self.write_pane_state("2", {"agent": "workagent", "tag": "WORK", "pane_id": "%2", "session_id": "ws2", "state": "needs_attention", "reason": "approval", "updated_at": 555.0})
        self._run_as(["--record-statusline", "workagent", "WORK"], stdin=json.dumps({"session_id": "ws2", "model": {"id": "work-xl"}, "context_window": {"remaining_percentage": 12.0}}), extra_env={"TMUX_PANE": "%2"})
        st2 = self.read_pane_state("2")
        self.assertEqual((st2["state"], st2["reason"], st2["updated_at"], st2["model"], st2["ctx_pct"]), ("needs_attention", "approval", 555.0, "work-xl", 88.0))

        self._run_as(["--record-statusline", "workagent", "WORK"], stdin=json.dumps({"session_id": "ws2-new", "model": "work-mini", "context_window": {"used_percentage": 0}}), extra_env={"TMUX_PANE": "%2"})
        self.assertEqual(self.read_pane_state("2")["ctx_pct"], 0.0)

        self._run_as(
            ["--record-statusline", "workagent", "WORK"],
            stdin=json.dumps({"context_window": {"used_percentage": True, "context_window_size": 1000, "current_usage": {"input_tokens": 250, "cache_read_input_tokens": 100}}}),
            extra_env={"TMUX_PANE": "%2"},
        )
        self.assertEqual(self.read_pane_state("2")["ctx_pct"], 35.0)

        work_a = self.iso.root / "workagent.sh"
        work_a.write_text("#!/usr/bin/env bash\n# tmux-agent-api: 1\nAGENT_NAME=workagent\nAGENT_TAG=WORK\nAGENT_PROC_RE='^work-cli( |$)'\nagent_format_label() { _AGENT_LABEL='[Work]'; }\n", encoding="utf-8")
        (self.iso.root / "workagent_status.sh").write_text(
            '#!/usr/bin/env bash\n# tmux-agent-status-api: 1\nagent_status_probe() { if [[ $1 == "%1" ]]; then _AGENT_STATE=working; elif [[ $1 == "%3" ]]; then _AGENT_STATE=idle; _AGENT_MODEL="ProbeModel"; _AGENT_CTX_PCT=42.5; fi; }\n',
            encoding="utf-8",
        )
        plain_a = self.iso.root / "plain.sh"
        plain_a.write_text("#!/usr/bin/env bash\n# tmux-agent-api: 1\nAGENT_NAME=plain\nAGENT_TAG=PLAIN\nAGENT_PROC_RE='^plain-cli( |$)'\nagent_format_label() { _AGENT_LABEL='[Plain]'; }\n", encoding="utf-8")

        pane_rows = [
            ("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/r1", "", "[W1]", "r1"),
            ("%2", "main", "2", "1", "200", "/dev/ttys002", "/u/r2", "", "[W2]", "r2"),
            ("%3", "main", "3", "1", "300", "/dev/ttys003", "/u/r3", "", "[W3]", "r3"),
            ("%4", "main", "4", "1", "400", "/dev/ttys004", "/u/r4", "", "[P4]", "r4"),
        ]
        mock_tmux_panes(self.iso, display=f"{work_a} {plain_a}{SEP}50{SEP}main{SEP}%1{SEP}\n", panes=pane_rows)
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": ps_snap(
                    [
                        "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 work-cli",
                        "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 work-cli",
                        "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 work-cli",
                        "400 1 400 401 ttys004 -zsh", "401 400 401 401 ttys004 plain-cli",
                    ]
                ),
                "rc": 0,
            },
        )
        res = self._run_as(["--list"])
        by_id = {a["pane_id"]: a for a in json.loads(res.stdout)["agents"]}
        self.assertEqual((by_id["%1"]["state"], by_id["%1"]["model"], by_id["%1"]["ctx_pct"]), ("working", "Gemini 4 Argon (Medium)", 64.4))
        self.assertEqual((by_id["%2"]["state"], by_id["%2"]["model"], by_id["%2"]["ctx_pct"]), ("needs_attention", "work-mini", 35.0))
        self.assertEqual((by_id["%3"]["state"], by_id["%3"]["model"], by_id["%3"]["ctx_pct"]), ("idle", "ProbeModel", 42.5))
        self.assertEqual((by_id["%4"]["state"], by_id["%4"]["model"], by_id["%4"]["ctx_pct"]), ("idle", "", None))

    def test_window_agent_state_rollup_diffing_unset_and_jump_next(self) -> None:
        for pnum, st in {"1": "idle", "2": "working", "3": "needs_attention", "4": "working", "5": "waiting", "6": "idle", "7": "working", "8": "idle"}.items():
            self.write_pane_state(pnum, {"agent": "claude", "tag": "CC", "pane_id": f"%{pnum}", "state": st, "updated_at": 100.0})

        pane_rows = [
            ("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/r", "✳ T", "[T]", "r1", "@1", ""),
            ("%2", "main", "1", "2", "110", "/dev/ttys002", "/u/r", "✳ T", "[T]", "r1", "@1", ""),
            ("%3", "main", "1", "3", "120", "/dev/ttys003", "/u/r", "✳ T", "[T]", "r1", "@1", ""),
            ("%4", "main", "2", "1", "200", "/dev/ttys004", "/u/r", "✳ T", "[T]", "r2", "@2", ""),
            ("%5", "main", "2", "2", "210", "/dev/ttys005", "/u/r", "✳ T", "[T]", "r2", "@2", ""),
            ("%6", "main", "3", "1", "300", "/dev/ttys006", "/u/r", "✳ T", "[T]", "r3", "@3", ""),
            ("%7", "main", "3", "2", "310", "/dev/ttys007", "/u/r", "✳ T", "[T]", "r3", "@3", ""),
            ("%8", "main", "4", "1", "400", "/dev/ttys008", "/u/r", "✳ T", "[T]", "r4", "@4", "waiting"),
            ("%9", "main", "5", "1", "500", "/dev/ttys009", "/u/r", "zsh", "", "r5", "@5", "working"),
            ("%10", "main", "6", "1", "600", "/dev/ttys010", "/u/r", "zsh", "", "r6", "@6", ""),
        ]
        ps_lines = []
        for idx, pid in enumerate((100, 110, 120, 200, 210, 300, 310, 400), start=1):
            ps_lines += [f"{pid} 1 {pid} {pid + 1} ttys00{idx} -zsh", f"{pid + 1} {pid} {pid + 1} {pid + 1} ttys00{idx} claude"]
        ps_lines += ["500 1 500 500 ttys009 -zsh", "600 1 600 600 ttys010 -zsh"]
        self.iso.add_dispatcher("ps", default={"stdout": ps_snap(ps_lines), "rc": 0})

        # 1. Updates chip + 5 changed windows in one batch
        mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}{SEP}/dev/ttys001\n", panes=pane_rows, clients="/dev/ttys001\n")
        self.assertEqual(self._run_as(["--refresh-chip"]).returncode, 0)
        sets1 = tmux_set_calls(self.iso)
        self.assertEqual(len(sets1), 1)
        chip_val = sets1[0][3]
        self.assertEqual(
            sets1[0][4:],
            [
                ";", "set-option", "-w", "-t", "@1", "@window_agent_state", "needs_attention",
                ";", "set-option", "-w", "-t", "@2", "@window_agent_state", "waiting",
                ";", "set-option", "-w", "-t", "@3", "@window_agent_state", "working",
                ";", "set-option", "-w", "-t", "@4", "@window_agent_state", "idle",
                ";", "set-option", "-wu", "-t", "@5", "@window_agent_state",
                ";", "refresh-client", "-S", "-t", "/dev/ttys001",
            ],
        )

        # 2. Settled -> zero set-option
        settled_map = {"@1": "needs_attention", "@2": "waiting", "@3": "working", "@4": "idle", "@5": "", "@6": ""}
        settled_rows = [(*r[:-1], settled_map[r[10]]) for r in pane_rows]
        self.iso.clear_calls()
        mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}{chip_val}{SEP}/dev/ttys001\n", panes=settled_rows)
        self.assertEqual(self._run_as(["--refresh-chip"]).returncode, 0)
        self.assertEqual(tmux_set_calls(self.iso), [])

        # 3. Unchanged chip, swapped window states -> updates windows without touching @agent_status_chip
        self.write_pane_state("3", {"agent": "claude", "tag": "CC", "pane_id": "%3", "state": "working", "updated_at": 150.0})
        self.write_pane_state("7", {"agent": "claude", "tag": "CC", "pane_id": "%7", "state": "needs_attention", "updated_at": 150.0})
        self.iso.clear_calls()
        mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}{chip_val}{SEP}/dev/ttys001\n", panes=settled_rows, clients="/dev/ttys001\n")
        self.assertEqual(self._run_as(["--refresh-chip"]).returncode, 0)
        self.assertEqual(
            tmux_set_calls(self.iso),
            [["set-option", "-w", "-t", "@1", "@window_agent_state", "working", ";", "set-option", "-w", "-t", "@3", "@window_agent_state", "needs_attention", ";", "refresh-client", "-S", "-t", "/dev/ttys001"]],
        )

        # 4. --jump-next to waiting %5 on @2 downgrades @2 waiting -> working
        self.write_pane_state("7", {"agent": "claude", "tag": "CC", "pane_id": "%7", "state": "idle", "updated_at": 150.0})
        self.iso.clear_calls()
        jump_rows = [("%4", "main", "2", "1", "200", "/dev/ttys004", "/u/r", "✳ T", "[T]", "r2", "@2", "waiting"), ("%5", "main", "2", "2", "210", "/dev/ttys005", "/u/r", "✳ T", "[T]", "r2", "@2", "waiting")]
        mock_tmux_panes(self.iso, display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%4{SEP}OLD_CHIP{SEP}/dev/ttys001\n", panes=jump_rows, clients="/dev/ttys001\n")
        self.assertEqual(self._run_as(["--jump-next", "%4", "/dev/ttys001"]).returncode, 0)
        push4 = [a for a in tmux_set_calls(self.iso) if a[:3] == ["set-option", "-g", "@agent_status_chip"]]
        self.assertEqual(push4[0][4:], [";", "set-option", "-w", "-t", "@2", "@window_agent_state", "working", ";", "refresh-client", "-S", "-t", "/dev/ttys001"])

        # 5. Last agent exits -> unsets both chip & window state
        self.iso.clear_calls()
        mock_tmux_panes(
            self.iso,
            display=f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%9{SEP}{chip_val}{SEP}/dev/ttys001\n",
            panes=[("%9", "main", "5", "1", "500", "/dev/ttys009", "/u/r", "zsh", "", "r5", "@5", "working")],
            clients="/dev/ttys001\n",
        )
        self.assertEqual(self._run_as(["--refresh-chip"]).returncode, 0)
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-gu", "@agent_status_chip", ";", "set-option", "-wu", "-t", "@5", "@window_agent_state", ";", "refresh-client", "-S", "-t", "/dev/ttys001"]])

        # 6. Empty @agent_adapters with stale @window_agent_state -> unsets via list-windows
        self.iso.clear_calls()
        mock_tmux_panes(
            self.iso,
            display=f"{SEP}50{SEP}main{SEP}%9{SEP}{SEP}/dev/ttys001\n",
            extra_rules=[{"prefix": ["list-windows"], "stdout": f"@1{SEP}needs_attention\n@2{SEP}\n", "rc": 0}],
            clients="/dev/ttys001\n",
        )
        self.assertEqual(self._run_as(["--refresh-chip"]).returncode, 0)
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-wu", "-t", "@1", "@window_agent_state", ";", "refresh-client", "-S", "-t", "/dev/ttys001"]])

    def test_refresh_chip_without_python3_refreshes_labels_in_bash(self) -> None:
        mock_tmux_panes(
            self.iso,
            display=f"{CLAUDE_SH}{SEP}50\n",
            panes=[("%1", "100", "/dev/ttys001", "", "✳ Ship Feature")],
        )
        self.iso.add_dispatcher(
            "ps",
            default={"stdout": ps_snap(["100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 claude"]), "rc": 0},
        )
        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=True)
        res = self._run_as(["--refresh-chip"], path=no_py)
        self.assertEqual((res.returncode, res.stdout), (0, ""), res.stderr)
        self.assertEqual(tmux_set_calls(self.iso), [["set-option", "-p", "-t", "%1", "@agent_label", "[Ship Feature]"]])


if __name__ == "__main__":
    unittest.main()
