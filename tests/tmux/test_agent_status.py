"""Unit tests for tmux/.config/tmux/scripts/agent_status.sh."""

from __future__ import annotations

import json
import unittest

from tests.common import IsolatedEnv, TMUX_DIR, TMUX_SCRIPTS_DIR

AGENT_STATUS_SH = TMUX_SCRIPTS_DIR / "agent_status.sh"
CLAUDE_SH = TMUX_DIR / "agents" / "claude.sh"
AGY_SH = TMUX_DIR / "agents" / "agy.sh"
SEP = "\x1f"


class TestAgentStatusCoordinator(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_agent_status_")
        self.addCleanup(self.iso.cleanup)
        self.no_proc = str(self.iso.root / "no_proc")

    def _write_pane_state(self, pane_num: str, data: dict) -> None:
        pdir = self.iso.state / "tmux-agent-status" / "panes"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / f"{pane_num}.json").write_text(json.dumps(data) + "\n", encoding="utf-8")

    def test_setup_runs_companions_and_skips_missing(self) -> None:
        log = self.iso.root / "setup.log"
        a1 = self.iso.root / "alpha.sh"
        a1.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        a1_st = self.iso.root / "alpha_status.sh"
        a1_st.write_text(f'#!/usr/bin/env bash\necho "alpha:$1" >> "{log}"\n', encoding="utf-8")
        a2 = self.iso.root / "beta.sh"  # no beta_status.sh
        a2.write_text("#!/usr/bin/env bash\n", encoding="utf-8")

        self.iso.add_dispatcher(
            "tmux",
            rules=[{"exact": ["show", "-gv", "@agent_adapters"], "stdout": f"{a1} {a2} {a1}\n", "rc": 0}],
        )
        res = self.iso.run_bash(AGENT_STATUS_SH, ["--setup"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(res.returncode, 0, res.stderr)
        # Deduplicated: alpha_status.sh setup ran exactly once
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["alpha:setup"])

        # Empty adapters -> no-op
        self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@agent_adapters"], "stdout": "\n", "rc": 0}])
        res2 = self.iso.run_bash(AGENT_STATUS_SH, ["--setup"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(res2.returncode, 0)

    def test_mark_seen_clears_only_waiting(self) -> None:
        self.iso.add_dispatcher("tmux", default={"stdout": "", "rc": 0})
        self._write_pane_state("1", {"agent": "claude", "pane_id": "%1", "state": "waiting", "reason": "done", "updated_at": 100})
        self._write_pane_state("2", {"agent": "agy", "pane_id": "%2", "state": "needs_attention", "reason": "reviewing", "updated_at": 100})
        self._write_pane_state("3", {"agent": "claude", "pane_id": "%3", "state": "working", "reason": "tool", "updated_at": 100})

        for pid in ("%1", "%2", "%3", "%99"):
            res = self.iso.run_bash(AGENT_STATUS_SH, ["--mark-seen", pid])
            self.assertEqual(res.returncode, 0, res.stderr)

        pdir = self.iso.state / "tmux-agent-status" / "panes"
        s1 = json.loads((pdir / "1.json").read_text(encoding="utf-8"))
        s2 = json.loads((pdir / "2.json").read_text(encoding="utf-8"))
        s3 = json.loads((pdir / "3.json").read_text(encoding="utf-8"))
        self.assertEqual(s1["state"], "idle")
        self.assertEqual(s1["reason"], "")
        self.assertIn("seen_at", s1)
        self.assertEqual(s2["state"], "needs_attention")
        self.assertEqual(s3["state"], "working")

        tmux_calls = [c["argv"] for c in self.iso.read_calls("tmux")]
        set_calls = [argv for argv in tmux_calls if argv and argv[0] == "set-option"]
        self.assertEqual(set_calls, [["set-option", "-pu", "-t", "%1", "@agent_unread"]])
        # --mark-seen also triggers --refresh-chip (which reads display-message once)
        dm_calls = [argv for argv in tmux_calls if argv and argv[0] == "display-message"]
        self.assertEqual(len(dm_calls), 1)

    def test_list_empty_adapters_skips_ps(self) -> None:
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{SEP}50{SEP}main{SEP}%1\n", "rc": 0},
            ],
        )
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        res = self.iso.run_bash(AGENT_STATUS_SH, ["--list"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertFalse(data["adapters_configured"])
        self.assertEqual(data["agents"], [])
        self.assertEqual(self.iso.read_calls("ps"), [])

    def test_list_discovery_sorting_tiebreak_custom_adapters_probe_and_pruning(self) -> None:
        # Custom work adapter WITH a companion _status.sh (probe fallback)
        work_a = self.iso.root / "workbot.sh"
        work_a.write_text(
            '#!/usr/bin/env bash\n[[ $1 == 500 ]] && echo "[Work ##1 Task]"\n',
            encoding="utf-8",
        )
        work_st = self.iso.root / "workbot_status.sh"
        work_st.write_text(
            '#!/usr/bin/env bash\n[[ $1 == probe ]] && echo "working running"\n',
            encoding="utf-8",
        )
        # Custom adapter WITHOUT any _status.sh -> still listed, defaults to idle
        plain_a = self.iso.root / "codex.sh"
        plain_a.write_text(
            '#!/usr/bin/env bash\n[[ $1 == 600 ]] && echo "[Codex Session]"\n',
            encoding="utf-8",
        )

        # Pre-seed pane state files (including a dead pane %99 and a mismatched agent on %5)
        self._write_pane_state("1", {"agent": "agy", "tag": "AGY", "pane_id": "%1", "state": "needs_attention", "reason": "reviewing", "updated_at": 100.0})
        self._write_pane_state("2", {"agent": "claude", "tag": "CC", "pane_id": "%2", "state": "needs_attention", "reason": "permission", "updated_at": 200.0})
        self._write_pane_state("3", {"agent": "claude", "tag": "CC", "pane_id": "%3", "state": "waiting", "reason": "done", "updated_at": 150.0})
        # %4 has NO state file, claude spinner in pane_title -> probe fallback = working
        # %5 has STALE claude state file, but is now running workbot -> must fall back to workbot_status.sh probe!
        self._write_pane_state("5", {"agent": "claude", "tag": "CC", "pane_id": "%5", "state": "needs_attention", "reason": "old", "updated_at": 999.0})
        # %99 does not exist anymore -> must be pruned
        self._write_pane_state("99", {"agent": "agy", "tag": "AGY", "pane_id": "%99", "state": "idle", "updated_at": 50.0})

        adapters = f"{CLAUDE_SH} {AGY_SH} {work_a} {plain_a}"
        pane_rows = [
            ("%1", "main", "2", "1", "100", "/dev/ttys001", "/u/dotfiles", "", "[Fix ##42]"),
            ("%2", "main", "1", "2", "200", "/dev/ttys002", "/u/api", "✳ API", "(YOLO) [API Auth]"),
            ("%3", "other", "1", "1", "300", "/dev/ttys003", "/u/notes", "✳ Notes", "[Write Notes]"),
            ("%4", "main", "3", "1", "400", "/dev/ttys004", "/u/web", "⠋ Build UI", "[Build UI]"),
            ("%5", "main", "4", "1", "500", "/dev/ttys005", "/u/workrepo", "", ""),
            ("%6", "main", "5", "1", "600", "/dev/ttys006", "/u/scratch", "", ""),
            ("%7", "main", "6", "1", "700", "/dev/ttys007", "/u/shell", "zsh", ""),  # plain shell, excluded
        ]
        panes_out = "\n".join(SEP.join(r) for r in pane_rows) + "\n"

        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{adapters}{SEP}50{SEP}main{SEP}%2{SEP}{SEP}/dev/ttys009\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": panes_out, "rc": 0},
            ],
        )
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "\n".join(
                    [
                        "100 1 100 101 ttys001 -zsh",
                        "101 100 101 101 ttys001 /usr/local/bin/agy",
                        "200 1 200 201 ttys002 -zsh",
                        "201 200 201 201 ttys002 claude --dangerously-skip-permissions",
                        "300 1 300 301 ttys003 -zsh",
                        "301 300 301 301 ttys003 claude",
                        "400 1 400 401 ttys004 -zsh",
                        "401 400 401 401 ttys004 claude",
                        "500 1 500 501 ttys005 -zsh",
                        "600 1 600 601 ttys006 -zsh",
                        "700 1 700 700 ttys007 -zsh",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )

        # Unexpanded tmux format strings in SWITCHER_PANE / SWITCHER_CLIENT (e.g. from
        # display-popup -e) must be ignored in favor of real display-message values.
        res = self.iso.run_bash(
            AGENT_STATUS_SH,
            ["--list"],
            extra_env={
                "TMUX_PROC_ROOT": self.no_proc,
                "SWITCHER_PANE": "#{pane_id}",
                "SWITCHER_CLIENT": "#{client_name}",
            },
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertTrue(data["adapters_configured"])
        self.assertTrue(data["multi_session"])
        self.assertEqual(data["current_session"], "main")
        self.assertEqual(data["current_pane"], "%2")
        self.assertEqual(data["current_client"], "/dev/ttys009")

        agents = data["agents"]
        # Exact ordering:
        # 1. %2 needs_attention (ts=200, most recent first!)
        # 2. %1 needs_attention (ts=100)
        # 3. %3 waiting (ts=150)
        # 4. %4 working (ts=0, win 3.1)
        # 5. %5 working (ts=0, win 4.1 via workbot_status.sh probe, overriding stale claude file!)
        # 6. %6 idle (ts=0, codex with no _status.sh)
        # (%7 excluded)
        self.assertEqual([a["pane_id"] for a in agents], ["%2", "%1", "%3", "%4", "%5", "%6"])
        self.assertEqual([a["state"] for a in agents], ["needs_attention", "needs_attention", "waiting", "working", "working", "idle"])

        # Simplified location: same session -> win.pane, other session -> session:win.pane
        by_id = {a["pane_id"]: a for a in agents}
        self.assertEqual(by_id["%2"]["location"], "1.2")
        self.assertTrue(by_id["%2"]["is_current"])
        self.assertEqual(by_id["%1"]["location"], "2.1")
        self.assertFalse(by_id["%1"]["is_current"])
        self.assertEqual(by_id["%3"]["location"], "other:1.1")

        # `##` unescaped back to `#` in titles
        self.assertEqual(by_id["%1"]["title"], "[Fix #42]")
        self.assertEqual(by_id["%5"]["title"], "[Work #1 Task]")
        self.assertEqual(by_id["%5"]["tag"], "WORKBO")
        self.assertEqual(by_id["%6"]["tag"], "CODEX")

        # Dead pane %99 pruned, live panes retained
        pdir = self.iso.state / "tmux-agent-status" / "panes"
        self.assertFalse((pdir / "99.json").exists())
        self.assertTrue((pdir / "1.json").exists())

    def test_chip_rendering_severity_backgrounds_idle_and_empty(self) -> None:
        # 1. Empty adapters -> silent empty stdout, zero ps calls
        self.iso.add_dispatcher(
            "tmux",
            rules=[{"prefix": ["display-message"], "stdout": f"{SEP}50{SEP}main{SEP}%1\n", "rc": 0}],
        )
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        r_empty = self.iso.run_bash(AGENT_STATUS_SH, ["--chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r_empty.returncode, 0, r_empty.stderr)
        self.assertEqual(r_empty.stdout, "")
        self.assertEqual(self.iso.read_calls("ps"), [])

        # Helper to run --chip with a specific state per pane
        def render_chip(states: list[tuple[str, str]]) -> str:
            pdir = self.iso.state / "tmux-agent-status" / "panes"
            if pdir.exists():
                for f in pdir.glob("*.json"):
                    f.unlink()
            pane_rows = []
            ps_lines = []
            for idx, (pid, st) in enumerate(states, start=1):
                pnum = pid.lstrip("%")
                self._write_pane_state(pnum, {"agent": "claude", "tag": "CC", "pane_id": pid, "state": st, "updated_at": 100.0})
                pane_rows.append((pid, "main", str(idx), "1", str(idx * 100), f"/dev/ttys00{idx}", "/u/repo", "✳ T", "[T]"))
                ps_lines.append(f"{idx * 100} 1 {idx * 100} {idx * 100 + 1} ttys00{idx} -zsh")
                ps_lines.append(f"{idx * 100 + 1} {idx * 100} {idx * 100 + 1} {idx * 100 + 1} ttys00{idx} claude")
            self.iso.add_dispatcher(
                "tmux",
                rules=[
                    {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1\n", "rc": 0},
                    {"prefix": ["list-panes"], "stdout": "\n".join(SEP.join(r) for r in pane_rows) + "\n", "rc": 0},
                ],
            )
            self.iso.add_dispatcher("ps", default={"stdout": "\n".join(ps_lines) + "\n", "rc": 0})
            res = self.iso.run_bash(AGENT_STATUS_SH, ["--chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
            self.assertEqual(res.returncode, 0, res.stderr)
            return res.stdout

        # 2. All 4 states -> ruby bg (#751f2b), non-zero glyphs in priority order, clickable range=user|agents
        chip_all = render_chip([("%1", "needs_attention"), ("%2", "waiting"), ("%3", "waiting"), ("%4", "working"), ("%5", "idle")])
        self.assertEqual(
            chip_all,
            "#[default]#[range=user|agents]#[bg=#751f2b]"
            "#[fg=#ffa39e,bold] ● 1 #[nobold]"
            "#[fg=#ffd66b] ◉ 2 "
            "#[fg=#8ce0d8] ◐ 1 "
            "#[fg=#eee8d5] ○ 1 "
            "#[default]#[range=right]\n",
        )

        # 3. Highest = waiting -> amber bg (#805314), omits 0 counts (no ●, no ○)
        chip_wait = render_chip([("%1", "waiting"), ("%2", "working")])
        self.assertEqual(
            chip_wait,
            "#[default]#[range=user|agents]#[bg=#805314]"
            "#[fg=#ffd66b] ◉ 1 "
            "#[fg=#8ce0d8] ◐ 1 "
            "#[default]#[range=right]\n",
        )

        # 4. Highest = working -> deep teal bg (#1c5466)
        chip_work = render_chip([("%1", "working"), ("%2", "working")])
        self.assertEqual(
            chip_work,
            "#[default]#[range=user|agents]#[bg=#1c5466]"
            "#[fg=#8ce0d8] ◐ 2 "
            "#[default]#[range=right]\n",
        )

        # 5. All idle -> quiet muted slate count (#586e75)
        chip_idle = render_chip([("%1", "idle"), ("%2", "idle")])
        self.assertEqual(
            chip_idle,
            "#[default]#[range=user|agents]#[bg=#586e75]"
            "#[fg=#eee8d5] ○ 2 "
            "#[default]#[range=right]\n",
        )

        # 6. No live agents (plain shell pane only) -> empty output
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": SEP.join(("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/r", "zsh", "")) + "\n", "rc": 0},
            ],
        )
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 100 ttys001 -zsh\n", "rc": 0})
        r_none = self.iso.run_bash(AGENT_STATUS_SH, ["--chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r_none.returncode, 0)
        self.assertEqual(r_none.stdout, "")

    def test_refresh_chip_diffing_client_refresh_and_unset(self) -> None:
        self._write_pane_state("1", {"agent": "claude", "tag": "CC", "pane_id": "%1", "state": "needs_attention", "updated_at": 100.0})
        pane_line = SEP.join(("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/r", "✳ T", "[T]")) + "\n"
        expected_chip = (
            "#[default]#[range=user|agents]#[bg=#751f2b]"
            "#[fg=#ffa39e,bold] ● 1 #[nobold]"
            "#[default]#[range=right]"
        )

        # 1. Changed chip with 2 attached clients -> single batched set-option + refresh-client -S per client
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": pane_line, "rc": 0},
                {"prefix": ["list-clients"], "stdout": "/dev/ttys001\n/dev/ttys002\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        self.iso.add_dispatcher(
            "ps",
            default={"stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 claude\n", "rc": 0},
        )
        r1 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout, "")
        set_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(
            set_calls,
            [
                [
                    "set-option", "-g", "@agent_status_chip", expected_chip,
                    ";", "refresh-client", "-S", "-t", "/dev/ttys001",
                    ";", "refresh-client", "-S", "-t", "/dev/ttys002",
                ]
            ],
        )

        # 2. Unchanged chip -> zero set-option, zero list-clients, zero refresh-client
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}{expected_chip}\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": pane_line, "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r2 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(r2.stdout, "")
        self.assertEqual(
            [c["argv"][0] for c in self.iso.read_calls("tmux") if c["argv"]],
            ["display-message", "list-panes"],
        )

        # 3. Empty adapters with stale @agent_status_chip -> unsets option + refreshes client, zero ps calls
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{SEP}50{SEP}main{SEP}%1{SEP}{expected_chip}\n", "rc": 0},
                {"prefix": ["list-clients"], "stdout": "/dev/ttys001\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r3 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertEqual(self.iso.read_calls("ps"), [])
        set_calls3 = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(
            set_calls3,
            [["set-option", "-gu", "@agent_status_chip", ";", "refresh-client", "-S", "-t", "/dev/ttys001"]],
        )

        # 4. Zero attached clients when chip changes -> sets option without refresh-client
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": pane_line, "rc": 0},
                {"prefix": ["list-clients"], "stdout": "\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r4 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r4.returncode, 0, r4.stderr)
        set_calls4 = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(set_calls4, [["set-option", "-g", "@agent_status_chip", expected_chip]])

    def test_native_layer_adapter_api_zero_forks_per_pane_and_probe(self) -> None:
        fork_log = self.iso.root / "unexpected_forks.log"
        # Native work-layer adapter opting into `# tmux-agent-api: 1` + `# tmux-agent-status-api: 1`
        work_a = self.iso.root / "workagent.sh"
        work_a.write_text(
            f"""#!/usr/bin/env bash
# tmux-agent-api: 1
AGENT_NAME=workagent
AGENT_TAG=WORK
AGENT_PROC_RE='^([^ ]*/)?work-cli( |$)'

agent_format_label() {{
    local title=$6
    title=${{title:-WorkAgent}}
    _AGENT_LABEL="[${{title//#/##}}]"
}}

if [[ ${{BASH_SOURCE[0]}} == "$0" ]]; then
    echo "FORKED_ADAPTER:$*" >> "{fork_log}"
    exit 99
fi
""",
            encoding="utf-8",
        )
        work_st = self.iso.root / "workagent_status.sh"
        work_st.write_text(
            f"""#!/usr/bin/env bash
# tmux-agent-status-api: 1
agent_status_probe() {{
    if [[ $4 == *RUN* ]]; then
        _AGENT_STATE=working
        _AGENT_REASON=probe
    else
        _AGENT_STATE=idle
        _AGENT_REASON=
    fi
}}

[[ ${{BASH_SOURCE[0]}} == "$0" ]] || return 0
echo "FORKED_PROBE:$*" >> "{fork_log}"
exit 99
""",
            encoding="utf-8",
        )
        # Hook-only native adapter (declares status API without agent_status_probe -> 0-fork idle)
        hook_only_a = self.iso.root / "hookonly.sh"
        hook_only_a.write_text(
            f"""#!/usr/bin/env bash
# tmux-agent-api: 1
AGENT_NAME=hookonly
AGENT_TAG=HOOK
AGENT_PROC_RE='^hookonly-cli( |$)'
agent_format_label() {{ _AGENT_LABEL="[HookOnly]"; }}
if [[ ${{BASH_SOURCE[0]}} == "$0" ]]; then
    echo "FORKED_HOOKONLY" >> "{fork_log}"
    exit 99
fi
""",
            encoding="utf-8",
        )
        hook_only_st = self.iso.root / "hookonly_status.sh"
        hook_only_st.write_text(
            f"""#!/usr/bin/env bash
# tmux-agent-status-api: 1
[[ ${{BASH_SOURCE[0]}} == "$0" ]] || return 0
echo "FORKED_HOOKONLY_PROBE" >> "{fork_log}"
exit 99
""",
            encoding="utf-8",
        )

        # %1 has push state (needs_attention), %2/%3/%4 have no push state (in-process probe!), %5 is plain shell
        self._write_pane_state(
            "1",
            {"agent": "workagent", "pane_id": "%1", "state": "needs_attention", "reason": "approval", "updated_at": 300.0},
        )
        pane_rows = [
            ("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/cloud/my-ws/google3", "Task #1", "", "my-ws"),
            ("%2", "main", "2", "1", "200", "/dev/ttys002", "/u/repo2", "RUN Task #2", "", ""),
            ("%3", "main", "3", "1", "300", "/dev/ttys003", "/", "Quiet", "", "   "),
            ("%4", "main", "4", "1", "400", "/dev/ttys004", "/u/repo4", "Other", ""),
            ("%5", "main", "5", "1", "500", "/dev/ttys005", "/u/shell", "zsh", "", "shell"),
        ]
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{work_a} {hook_only_a}{SEP}50{SEP}main{SEP}%1{SEP}\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "\n".join(SEP.join(r) for r in pane_rows) + "\n", "rc": 0},
            ],
        )
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "\n".join(
                    [
                        "100 1 100 101 ttys001 -zsh",
                        "101 100 101 101 ttys001 /opt/bin/work-cli",
                        "200 1 200 201 ttys002 -zsh",
                        "201 200 201 201 ttys002 work-cli --fast",
                        "300 1 300 301 ttys003 -zsh",
                        "301 300 301 301 ttys003 work-cli",
                        "400 1 400 401 ttys004 -zsh",
                        "401 400 401 401 ttys004 hookonly-cli",
                        "500 1 500 500 ttys005 -zsh",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )

        res = self.iso.run_bash(AGENT_STATUS_SH, ["--list"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(res.returncode, 0, res.stderr)
        # ZERO standalone adapter or probe subprocess forks across all 5 panes!
        self.assertFalse(fork_log.exists(), "Native layer adapter or probe should never fork per pane")

        data = json.loads(res.stdout)
        agents = data["agents"]
        self.assertEqual([a["pane_id"] for a in agents], ["%1", "%2", "%3", "%4"])
        self.assertEqual([a["state"] for a in agents], ["needs_attention", "working", "idle", "idle"])
        by_id = {a["pane_id"]: a for a in agents}
        # Declared AGENT_TAG honored even without push state file!
        self.assertEqual(by_id["%1"]["tag"], "WORK")
        self.assertEqual(by_id["%2"]["tag"], "WORK")
        self.assertEqual(by_id["%3"]["tag"], "WORK")
        self.assertEqual(by_id["%4"]["tag"], "HOOK")
        self.assertEqual(by_id["%1"]["title"], "[Task #1]")
        self.assertEqual(by_id["%2"]["title"], "[RUN Task #2]")
        self.assertEqual(by_id["%4"]["title"], "[HookOnly]")
        # #{E:@window_name} preferred for dir_name; empty/whitespace falls back to basename (or "/")
        self.assertEqual(by_id["%1"]["dir_name"], "my-ws")
        self.assertEqual(by_id["%2"]["dir_name"], "repo2")
        self.assertEqual(by_id["%3"]["dir_name"], "/")
        self.assertEqual(by_id["%4"]["dir_name"], "repo4")
        lp_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "list-panes"]
        self.assertEqual(len(lp_calls), 1)
        self.assertIn("#{E:@window_name}", lp_calls[0][-1])

    def test_jump_next_priority_cycling_cross_session_mark_seen_and_messages(self) -> None:
        panes_dir = self.iso.state / "tmux-agent-status" / "panes"
        # 1. Empty @agent_adapters -> "No urgent agents" on client, zero ps calls
        self.iso.add_dispatcher(
            "tmux",
            rules=[{"prefix": ["display-message", "-p"], "stdout": f"{SEP}50{SEP}main{SEP}%1{SEP}{SEP}/dev/ttys001\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
        )
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        r_empty = self.iso.run_bash(
            AGENT_STATUS_SH, ["--jump-next", "%1", "/dev/ttys001"], extra_env={"TMUX_PROC_ROOT": self.no_proc}
        )
        self.assertEqual(r_empty.returncode, 0, r_empty.stderr)
        self.assertEqual(self.iso.read_calls("ps"), [])
        msgs = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"][:2] == ["display-message", "-c"]]
        self.assertEqual(msgs, [["display-message", "-c", "/dev/ttys001", "No urgent agents"]])

        # Helper to configure 4 live claude panes across two sessions:
        #   %1 (main 1.1): needs_attention t=300
        #   %2 (work 1.1): needs_attention t=200  (cross-session)
        #   %3 (main 2.1): waiting         t=400
        #   %4 (main 3.1): working         t=500
        pane_rows = [
            ("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/r1", "Need1", "[Need1]", "r1"),
            ("%2", "work", "1", "1", "200", "/dev/ttys002", "/u/r2", "Need2", "[Need2]", "r2"),
            ("%3", "main", "2", "1", "300", "/dev/ttys003", "/u/r3", "Wait3", "[Wait3]", "r3"),
            ("%4", "main", "3", "1", "400", "/dev/ttys004", "/u/r4", "Work4", "[Work4]", "r4"),
        ]
        ps_out = "\n".join(
            [
                "100 1 100 101 ttys001 -zsh",
                "101 100 101 101 ttys001 claude",
                "200 1 200 201 ttys002 -zsh",
                "201 200 201 201 ttys002 claude",
                "300 1 300 301 ttys003 -zsh",
                "301 300 301 301 ttys003 claude",
                "400 1 400 401 ttys004 -zsh",
                "401 400 401 401 ttys004 claude",
            ]
        ) + "\n"
        self.iso.add_dispatcher("ps", default={"stdout": ps_out, "rc": 0})

        def setup_tmux(cur_chip: str = "", default_pane: str = "%4", default_client: str = "/dev/ttys001") -> None:
            self.iso.clear_calls()
            self.iso.add_dispatcher(
                "tmux",
                rules=[
                    {
                        "prefix": ["display-message", "-p"],
                        "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}{default_pane}{SEP}{cur_chip}{SEP}{default_client}\n",
                        "rc": 0,
                    },
                    {"prefix": ["list-panes"], "stdout": "\n".join(SEP.join(r) for r in pane_rows) + "\n", "rc": 0},
                    {"prefix": ["list-clients"], "stdout": "/dev/ttys001\n", "rc": 0},
                ],
                default={"stdout": "", "rc": 0},
            )

        self._write_pane_state("1", {"agent": "claude", "pane_id": "%1", "state": "needs_attention", "updated_at": 300.0})
        self._write_pane_state("2", {"agent": "claude", "pane_id": "%2", "state": "needs_attention", "updated_at": 200.0})
        self._write_pane_state("3", {"agent": "claude", "pane_id": "%3", "state": "waiting", "updated_at": 400.0})
        self._write_pane_state("4", {"agent": "claude", "pane_id": "%4", "state": "working", "updated_at": 500.0})

        # 2. From non-urgent %4 (same session main, no CLI args -> uses display-message fallback):
        #    jumps to highest-priority urgent %1 (needs_attention t=300), same-session (no switch-client)
        setup_tmux(default_pane="%4", default_client="/dev/ttys001")
        r_j1 = self.iso.run_bash(AGENT_STATUS_SH, ["--jump-next"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r_j1.returncode, 0, r_j1.stderr)
        jump_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] not in ("display-message", "list-panes")]
        self.assertEqual(jump_calls, [["select-window", "-t", "%1", ";", "select-pane", "-t", "%1"]])
        self.assertEqual(json.loads((panes_dir / "1.json").read_text())["state"], "needs_attention")

        # 3. From urgent %1 (session main): cycles to urgent %2 (cross-session work -> includes switch-client -c)
        setup_tmux()
        r_j2 = self.iso.run_bash(
            AGENT_STATUS_SH, ["--jump-next", "%1", "/dev/ttys001"], extra_env={"TMUX_PROC_ROOT": self.no_proc}
        )
        self.assertEqual(r_j2.returncode, 0, r_j2.stderr)
        jump_calls2 = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] not in ("display-message", "list-panes")]
        self.assertEqual(
            jump_calls2,
            [["switch-client", "-c", "/dev/ttys001", "-t", "%2", ";", "select-window", "-t", "%2", ";", "select-pane", "-t", "%2"]],
        )

        # 4. From urgent %2 (session work): cycles to %3 (waiting, cross-session main) ->
        #    unsets @agent_unread before switching, flips 3.json waiting->idle, and pushes updated chip!
        setup_tmux(cur_chip="OLD_CHIP")
        r_j3 = self.iso.run_bash(
            AGENT_STATUS_SH, ["--jump-next", "%2", "/dev/ttys001"], extra_env={"TMUX_PROC_ROOT": self.no_proc}
        )
        self.assertEqual(r_j3.returncode, 0, r_j3.stderr)
        p3 = json.loads((panes_dir / "3.json").read_text())
        self.assertEqual(p3["state"], "idle")
        self.assertIn("seen_at", p3)
        calls3 = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] not in ("display-message", "list-panes", "list-clients")]
        self.assertEqual(
            calls3[0],
            [
                "set-option", "-puq", "-t", "%3", "@agent_unread", ";",
                "switch-client", "-c", "/dev/ttys001", "-t", "%3", ";",
                "select-window", "-t", "%3", ";",
                "select-pane", "-t", "%3",
            ],
        )
        self.assertEqual(calls3[1][:3], ["set-option", "-g", "@agent_status_chip"])
        self.assertIn("● 2", calls3[1][3])
        self.assertNotIn("◉", calls3[1][3])
        self.assertIn("◐ 1", calls3[1][3])
        self.assertIn("○ 1", calls3[1][3])
        self.assertEqual(calls3[1][4:], [";", "refresh-client", "-S", "-t", "/dev/ttys001"])

        # 5. Three needs_attention panes (%1, %2, %3) -> proves cycling visits all 3 without ping-pong and wraps around
        self._write_pane_state("3", {"agent": "claude", "pane_id": "%3", "state": "needs_attention", "updated_at": 100.0})
        for cur, expected_target in (("%1", "%2"), ("%2", "%3"), ("%3", "%1")):
            setup_tmux()
            r_cyc = self.iso.run_bash(
                AGENT_STATUS_SH, ["--jump-next", cur, "/dev/ttys001"], extra_env={"TMUX_PROC_ROOT": self.no_proc}
            )
            self.assertEqual(r_cyc.returncode, 0, r_cyc.stderr)
            j_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] not in ("display-message", "list-panes")]
            self.assertEqual(len(j_calls), 1)
            self.assertEqual(j_calls[0][-2:], ["-t", expected_target])

        # 6. Already on the ONLY urgent pane (needs_attention) -> "Already on only urgent agent", state untouched
        self._write_pane_state("2", {"agent": "claude", "pane_id": "%2", "state": "idle", "updated_at": 200.0})
        self._write_pane_state("3", {"agent": "claude", "pane_id": "%3", "state": "idle", "updated_at": 100.0})
        setup_tmux()
        r_only_na = self.iso.run_bash(
            AGENT_STATUS_SH, ["--jump-next", "%1", "/dev/ttys001"], extra_env={"TMUX_PROC_ROOT": self.no_proc}
        )
        self.assertEqual(r_only_na.returncode, 0, r_only_na.stderr)
        msgs_na = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"][:2] == ["display-message", "-c"]]
        self.assertEqual(msgs_na, [["display-message", "-c", "/dev/ttys001", "Already on only urgent agent"]])
        self.assertEqual(json.loads((panes_dir / "1.json").read_text())["state"], "needs_attention")

        # 7. Already on the ONLY urgent pane (waiting) -> clears waiting->idle, updates chip, displays "No urgent agents"
        self._write_pane_state("1", {"agent": "claude", "pane_id": "%1", "state": "waiting", "updated_at": 300.0})
        setup_tmux(cur_chip="OLD_WAIT_CHIP")
        r_only_w = self.iso.run_bash(
            AGENT_STATUS_SH, ["--jump-next", "%1", "/dev/ttys001"], extra_env={"TMUX_PROC_ROOT": self.no_proc}
        )
        self.assertEqual(r_only_w.returncode, 0, r_only_w.stderr)
        self.assertEqual(json.loads((panes_dir / "1.json").read_text())["state"], "idle")
        t_calls_w = [c["argv"] for c in self.iso.read_calls("tmux")]
        self.assertIn(["set-option", "-puq", "-t", "%1", "@agent_unread"], t_calls_w)
        self.assertIn(["display-message", "-c", "/dev/ttys001", "No urgent agents"], t_calls_w)
        chip_sets = [a for a in t_calls_w if a[:3] == ["set-option", "-g", "@agent_status_chip"]]
        self.assertEqual(len(chip_sets), 1)
        self.assertNotIn("◉", chip_sets[0][3])

        # 8. Zero urgent agents (only working/idle) -> "No urgent agents", no jump and no chip write
        setup_tmux(cur_chip="")
        r_none = self.iso.run_bash(
            AGENT_STATUS_SH, ["--jump-next", "%4", "/dev/ttys001"], extra_env={"TMUX_PROC_ROOT": self.no_proc}
        )
        self.assertEqual(r_none.returncode, 0, r_none.stderr)
        t_calls_none = [c["argv"] for c in self.iso.read_calls("tmux")]
        self.assertEqual(
            [a for a in t_calls_none if a[:2] == ["display-message", "-c"]],
            [["display-message", "-c", "/dev/ttys001", "No urgent agents"]],
        )
        self.assertEqual([a for a in t_calls_none if a[0] in ("select-pane", "select-window", "switch-client", "set-option")], [])

    def test_record_statusline_helper_and_probe_metadata_backward_compat(self) -> None:
        panes_dir = self.iso.state / "tmux-agent-status" / "panes"

        # 1. Layer adapter calls `agent_status.sh --record-statusline workagent WORK` BEFORE any hook fires:
        #    writes metadata-only file (state="") so agent_status_probe still runs for state!
        r1 = self.iso.run_bash(
            AGENT_STATUS_SH,
            ["--record-statusline", "workagent", "WORK"],
            stdin=json.dumps(
                {
                    "session_id": "ws1",
                    "model": {"display_name": "Gemini 4 Argon (Medium)", "id": "gemini-4-argon"},
                    "context_window": {"used_percentage": 64.4},
                }
            ),
            extra_env={"TMUX_PANE": "%1", "TMUX_PROC_ROOT": self.no_proc},
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout, "")
        p1_file = panes_dir / "1.json"
        st1 = json.loads(p1_file.read_text(encoding="utf-8"))
        self.assertEqual(st1["agent"], "workagent")
        self.assertEqual(st1["tag"], "WORK")
        self.assertEqual(st1["state"], "")
        self.assertEqual(st1["model"], "Gemini 4 Argon (Medium)")
        self.assertEqual(st1["ctx_pct"], 64.4)

        # Unchanged payload preserves inode
        ino1 = p1_file.stat().st_ino
        r1b = self.iso.run_bash(
            AGENT_STATUS_SH,
            ["--record-statusline", "workagent", "WORK"],
            stdin=json.dumps({"session_id": "ws1", "model": "Gemini 4 Argon (Medium)", "ctx_pct": 64.4}),
            extra_env={"TMUX_PANE": "%1", "TMUX_PROC_ROOT": self.no_proc},
        )
        self.assertEqual(r1b.returncode, 0)
        self.assertEqual(p1_file.stat().st_ino, ino1)

        # 2. Existing hook-driven state on %2: --record-statusline merges model/ctx_pct WITHOUT touching state/reason/updated_at!
        #    Also tests remaining_percentage fallback and zero-percent preservation.
        self._write_pane_state(
            "2",
            {"agent": "workagent", "tag": "WORK", "pane_id": "%2", "session_id": "ws2", "state": "needs_attention", "reason": "approval", "updated_at": 555.0},
        )
        r2 = self.iso.run_bash(
            AGENT_STATUS_SH,
            ["--record-statusline", "workagent", "WORK"],
            stdin=json.dumps({"session_id": "ws2", "model": {"id": "work-xl"}, "context_window": {"remaining_percentage": 12.0}}),
            extra_env={"TMUX_PANE": "%2", "TMUX_PROC_ROOT": self.no_proc},
        )
        self.assertEqual(r2.returncode, 0)
        st2 = json.loads((panes_dir / "2.json").read_text(encoding="utf-8"))
        self.assertEqual(st2["state"], "needs_attention")
        self.assertEqual(st2["reason"], "approval")
        self.assertEqual(st2["updated_at"], 555.0)
        self.assertEqual(st2["model"], "work-xl")
        self.assertEqual(st2["ctx_pct"], 88.0)

        # Session switch clears stale ctx_pct when new payload only sends model
        r2_sw = self.iso.run_bash(
            AGENT_STATUS_SH,
            ["--record-statusline", "workagent", "WORK"],
            stdin=json.dumps({"session_id": "ws2-new", "model": "work-mini", "context_window": {"used_percentage": 0}}),
            extra_env={"TMUX_PANE": "%2", "TMUX_PROC_ROOT": self.no_proc},
        )
        self.assertEqual(r2_sw.returncode, 0)
        st2_sw = json.loads((panes_dir / "2.json").read_text(encoding="utf-8"))
        self.assertEqual(st2_sw["model"], "work-mini")
        self.assertEqual(st2_sw["ctx_pct"], 0.0)
        self.assertEqual(st2_sw["state"], "needs_attention")

        # current_usage / context_window_size ratio fallback + bool rejection
        r_ratio = self.iso.run_bash(
            AGENT_STATUS_SH,
            ["--record-statusline", "workagent", "WORK"],
            stdin=json.dumps(
                {
                    "context_window": {
                        "used_percentage": True,
                        "context_window_size": 1000,
                        "current_usage": {"input_tokens": 250, "cache_read_input_tokens": 100},
                    }
                }
            ),
            extra_env={"TMUX_PANE": "%2", "TMUX_PROC_ROOT": self.no_proc},
        )
        self.assertEqual(r_ratio.returncode, 0)
        self.assertEqual(json.loads((panes_dir / "2.json").read_text(encoding="utf-8"))["ctx_pct"], 35.0)

        # 3. End-to-end --list with:
        #    %1: metadata-only file -> probe STILL sets state=working, while model/ctx_pct come from file
        #    %2: push state + merged statusLine metadata
        #    %3: probe-only native adapter setting _AGENT_MODEL and _AGENT_CTX_PCT
        #    %4: plain adapter with NO model/ctx_pct (backward compatibility!)
        work_a = self.iso.root / "workagent.sh"
        work_a.write_text(
            """#!/usr/bin/env bash
# tmux-agent-api: 1
AGENT_NAME=workagent
AGENT_TAG=WORK
AGENT_PROC_RE='^work-cli( |$)'
agent_format_label() { _AGENT_LABEL="[Work]"; }
""",
            encoding="utf-8",
        )
        work_st = self.iso.root / "workagent_status.sh"
        work_st.write_text(
            """#!/usr/bin/env bash
# tmux-agent-status-api: 1
agent_status_probe() {
    if [[ $1 == "%1" ]]; then
        _AGENT_STATE=working
        _AGENT_REASON=probe
    elif [[ $1 == "%3" ]]; then
        _AGENT_STATE=idle
        _AGENT_MODEL="ProbeModel"
        _AGENT_CTX_PCT=42.5
    fi
}
""",
            encoding="utf-8",
        )
        plain_a = self.iso.root / "plain.sh"
        plain_a.write_text(
            """#!/usr/bin/env bash
# tmux-agent-api: 1
AGENT_NAME=plain
AGENT_TAG=PLAIN
AGENT_PROC_RE='^plain-cli( |$)'
agent_format_label() { _AGENT_LABEL="[Plain]"; }
""",
            encoding="utf-8",
        )

        pane_rows = [
            ("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/r1", "", "[W1]", "r1"),
            ("%2", "main", "2", "1", "200", "/dev/ttys002", "/u/r2", "", "[W2]", "r2"),
            ("%3", "main", "3", "1", "300", "/dev/ttys003", "/u/r3", "", "[W3]", "r3"),
            ("%4", "main", "4", "1", "400", "/dev/ttys004", "/u/r4", "", "[P4]", "r4"),
        ]
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{work_a} {plain_a}{SEP}50{SEP}main{SEP}%1{SEP}\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "\n".join(SEP.join(r) for r in pane_rows) + "\n", "rc": 0},
            ],
        )
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "\n".join(
                    [
                        "100 1 100 101 ttys001 -zsh",
                        "101 100 101 101 ttys001 work-cli",
                        "200 1 200 201 ttys002 -zsh",
                        "201 200 201 201 ttys002 work-cli",
                        "300 1 300 301 ttys003 -zsh",
                        "301 300 301 301 ttys003 work-cli",
                        "400 1 400 401 ttys004 -zsh",
                        "401 400 401 401 ttys004 plain-cli",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )
        res = self.iso.run_bash(AGENT_STATUS_SH, ["--list"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(res.returncode, 0, res.stderr)
        by_id = {a["pane_id"]: a for a in json.loads(res.stdout)["agents"]}
        self.assertEqual(by_id["%1"]["state"], "working")
        self.assertEqual(by_id["%1"]["model"], "Gemini 4 Argon (Medium)")
        self.assertEqual(by_id["%1"]["ctx_pct"], 64.4)
        self.assertEqual(by_id["%2"]["state"], "needs_attention")
        self.assertEqual(by_id["%2"]["model"], "work-mini")
        self.assertEqual(by_id["%2"]["ctx_pct"], 35.0)
        self.assertEqual(by_id["%3"]["state"], "idle")
        self.assertEqual(by_id["%3"]["model"], "ProbeModel")
        self.assertEqual(by_id["%3"]["ctx_pct"], 42.5)
        self.assertEqual(by_id["%4"]["state"], "idle")
        self.assertEqual(by_id["%4"]["model"], "")
        self.assertIsNone(by_id["%4"]["ctx_pct"])

    def test_window_agent_state_rollup_diffing_unset_and_jump_next(self) -> None:
        # 6 windows across multi-pane + plain-shell layouts:
        #   @1: %1 (idle), %2 (working), %3 (needs_attention) -> roll up to needs_attention
        #   @2: %4 (working), %5 (waiting)                    -> roll up to waiting
        #   @3: %6 (idle), %7 (working)                       -> roll up to working
        #   @4: %8 (idle), stale old state="waiting"          -> roll up to idle
        #   @5: %9 (plain shell, no agent), old="working"     -> unset (-wu)
        #   @6: %10 (plain shell, no agent), old=""           -> untouched
        states = {
            "1": "idle",
            "2": "working",
            "3": "needs_attention",
            "4": "working",
            "5": "waiting",
            "6": "idle",
            "7": "working",
            "8": "idle",
        }
        for pnum, st in states.items():
            self._write_pane_state(
                pnum,
                {"agent": "claude", "tag": "CC", "pane_id": f"%{pnum}", "state": st, "updated_at": 100.0},
            )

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
            tty = f"ttys00{idx}"
            ps_lines.append(f"{pid} 1 {pid} {pid + 1} {tty} -zsh")
            ps_lines.append(f"{pid + 1} {pid} {pid + 1} {pid + 1} {tty} claude")
        ps_lines.append("500 1 500 500 ttys009 -zsh")
        ps_lines.append("600 1 600 600 ttys010 -zsh")
        ps_out = "\n".join(ps_lines) + "\n"
        self.iso.add_dispatcher("ps", default={"stdout": ps_out, "rc": 0})

        expected_chip = (
            "#[default]#[range=user|agents]#[bg=#751f2b]"
            "#[fg=#ffa39e,bold] ● 1 #[nobold]"
            "#[fg=#ffd66b] ◉ 1 "
            "#[fg=#8ce0d8] ◐ 3 "
            "#[fg=#eee8d5] ○ 3 "
            "#[default]#[range=right]"
        )

        # 1. Single batched tmux call updates @agent_status_chip + 5 changed windows + refresh-client
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}{SEP}/dev/ttys001\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "\n".join(SEP.join(r) for r in pane_rows) + "\n", "rc": 0},
                {"prefix": ["list-clients"], "stdout": "/dev/ttys001\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r1 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout, "")
        set_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(
            set_calls,
            [
                [
                    "set-option", "-g", "@agent_status_chip", expected_chip,
                    ";", "set-option", "-w", "-t", "@1", "@window_agent_state", "needs_attention",
                    ";", "set-option", "-w", "-t", "@2", "@window_agent_state", "waiting",
                    ";", "set-option", "-w", "-t", "@3", "@window_agent_state", "working",
                    ";", "set-option", "-w", "-t", "@4", "@window_agent_state", "idle",
                    ";", "set-option", "-wu", "-t", "@5", "@window_agent_state",
                    ";", "refresh-client", "-S", "-t", "/dev/ttys001",
                ]
            ],
        )

        # 2. Unchanged chip AND unchanged window states -> zero set-option, zero refresh-client
        settled_rows = [
            ("%1", "main", "1", "1", "100", "/dev/ttys001", "/u/r", "✳ T", "[T]", "r1", "@1", "needs_attention"),
            ("%2", "main", "1", "2", "110", "/dev/ttys002", "/u/r", "✳ T", "[T]", "r1", "@1", "needs_attention"),
            ("%3", "main", "1", "3", "120", "/dev/ttys003", "/u/r", "✳ T", "[T]", "r1", "@1", "needs_attention"),
            ("%4", "main", "2", "1", "200", "/dev/ttys004", "/u/r", "✳ T", "[T]", "r2", "@2", "waiting"),
            ("%5", "main", "2", "2", "210", "/dev/ttys005", "/u/r", "✳ T", "[T]", "r2", "@2", "waiting"),
            ("%6", "main", "3", "1", "300", "/dev/ttys006", "/u/r", "✳ T", "[T]", "r3", "@3", "working"),
            ("%7", "main", "3", "2", "310", "/dev/ttys007", "/u/r", "✳ T", "[T]", "r3", "@3", "working"),
            ("%8", "main", "4", "1", "400", "/dev/ttys008", "/u/r", "✳ T", "[T]", "r4", "@4", "idle"),
            ("%9", "main", "5", "1", "500", "/dev/ttys009", "/u/r", "zsh", "", "r5", "@5", ""),
            ("%10", "main", "6", "1", "600", "/dev/ttys010", "/u/r", "zsh", "", "r6", "@6", ""),
        ]
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}{expected_chip}{SEP}/dev/ttys001\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "\n".join(SEP.join(r) for r in settled_rows) + "\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r2 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(
            [c["argv"][0] for c in self.iso.read_calls("tmux") if c["argv"]],
            ["display-message", "list-panes"],
        )

        # 3. Unchanged chip string, ONLY window states swapped (@1 needs_attention <-> @3 working):
        #    pushes window updates + refresh-client WITHOUT touching @agent_status_chip!
        self._write_pane_state("3", {"agent": "claude", "tag": "CC", "pane_id": "%3", "state": "working", "updated_at": 150.0})
        self._write_pane_state("7", {"agent": "claude", "tag": "CC", "pane_id": "%7", "state": "needs_attention", "updated_at": 150.0})
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%1{SEP}{expected_chip}{SEP}/dev/ttys001\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "\n".join(SEP.join(r) for r in settled_rows) + "\n", "rc": 0},
                {"prefix": ["list-clients"], "stdout": "/dev/ttys001\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r3 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r3.returncode, 0, r3.stderr)
        set_calls3 = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(
            set_calls3,
            [
                [
                    "set-option", "-w", "-t", "@1", "@window_agent_state", "working",
                    ";", "set-option", "-w", "-t", "@3", "@window_agent_state", "needs_attention",
                    ";", "refresh-client", "-S", "-t", "/dev/ttys001",
                ]
            ],
        )

        # 4. --jump-next jumping to waiting %5 on @2 (where %4 is working):
        #    clears %5 waiting->idle AND immediately downgrades @2 from waiting -> working!
        self._write_pane_state("7", {"agent": "claude", "tag": "CC", "pane_id": "%7", "state": "idle", "updated_at": 150.0})
        self.iso.clear_calls()
        jump_rows = [
            ("%4", "main", "2", "1", "200", "/dev/ttys004", "/u/r", "✳ T", "[T]", "r2", "@2", "waiting"),
            ("%5", "main", "2", "2", "210", "/dev/ttys005", "/u/r", "✳ T", "[T]", "r2", "@2", "waiting"),
        ]
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message", "-p"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%4{SEP}OLD_CHIP{SEP}/dev/ttys001\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "\n".join(SEP.join(r) for r in jump_rows) + "\n", "rc": 0},
                {"prefix": ["list-clients"], "stdout": "/dev/ttys001\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r4 = self.iso.run_bash(
            AGENT_STATUS_SH, ["--jump-next", "%4", "/dev/ttys001"], extra_env={"TMUX_PROC_ROOT": self.no_proc}
        )
        self.assertEqual(r4.returncode, 0, r4.stderr)
        push_calls4 = [
            c["argv"] for c in self.iso.read_calls("tmux")
            if c["argv"] and c["argv"][:3] == ["set-option", "-g", "@agent_status_chip"]
        ]
        self.assertEqual(len(push_calls4), 1)
        self.assertIn("working", push_calls4[0])
        self.assertEqual(
            push_calls4[0][4:],
            [
                ";", "set-option", "-w", "-t", "@2", "@window_agent_state", "working",
                ";", "refresh-client", "-S", "-t", "/dev/ttys001",
            ],
        )

        # 5. Last agent exits (chip -> empty) -> unsets BOTH @agent_status_chip and window state in one batch
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{CLAUDE_SH}{SEP}50{SEP}main{SEP}%9{SEP}{expected_chip}{SEP}/dev/ttys001\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": SEP.join(("%9", "main", "5", "1", "500", "/dev/ttys009", "/u/r", "zsh", "", "r5", "@5", "working")) + "\n", "rc": 0},
                {"prefix": ["list-clients"], "stdout": "/dev/ttys001\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r5 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r5.returncode, 0, r5.stderr)
        set_calls5 = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(
            set_calls5,
            [
                [
                    "set-option", "-gu", "@agent_status_chip",
                    ";", "set-option", "-wu", "-t", "@5", "@window_agent_state",
                    ";", "refresh-client", "-S", "-t", "/dev/ttys001",
                ]
            ],
        )

        # 6. Empty @agent_adapters with stale @window_agent_state -> unsets stale windows via list-windows
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": f"{SEP}50{SEP}main{SEP}%9{SEP}{SEP}/dev/ttys001\n", "rc": 0},
                {"prefix": ["list-windows"], "stdout": f"@1{SEP}needs_attention\n@2{SEP}\n", "rc": 0},
                {"prefix": ["list-clients"], "stdout": "/dev/ttys001\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        r6 = self.iso.run_bash(AGENT_STATUS_SH, ["--refresh-chip"], extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(r6.returncode, 0, r6.stderr)
        set_calls6 = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "set-option"]
        self.assertEqual(
            set_calls6,
            [
                [
                    "set-option", "-wu", "-t", "@1", "@window_agent_state",
                    ";", "refresh-client", "-S", "-t", "/dev/ttys001",
                ]
            ],
        )


if __name__ == "__main__":
    unittest.main()
