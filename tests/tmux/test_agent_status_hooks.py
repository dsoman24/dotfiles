"""Unit tests for agents/agy_status.sh, agents/claude_status.sh, and agy_quota.sh forwarding."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.common import BASH, IsolatedEnv, TMUX_DIR
from tests.tmux.helpers import make_fake_procfs

AGY_STATUS_SH = TMUX_DIR / "agents" / "agy_status.sh"
AGY_QUOTA_SH = TMUX_DIR / "agents" / "agy_quota.sh"
CLAUDE_STATUS_SH = TMUX_DIR / "agents" / "claude_status.sh"
CLAUDE_QUOTA_SH = TMUX_DIR / "agents" / "claude_quota.sh"


class TestAgyStatusHook(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_agy_status_")
        self.addCleanup(self.iso.cleanup)
        self.no_proc = str(self.iso.root / "no_proc")

    def _run(
        self,
        args: list[str],
        *,
        script: Path = AGY_STATUS_SH,
        stdin: str = "",
        extra_env: dict[str, str | None] | None = None,
        path: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env: dict[str, str | None] = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(script, args, extra_env=env, path=path, stdin=stdin)

    def _pane_state(self, pane_num: str) -> dict:
        p = self.iso.state / "tmux-agent-status" / "panes" / f"{pane_num}.json"
        return json.loads(p.read_text(encoding="utf-8"))

    def test_unknown_subcommand_fails(self) -> None:
        self.assertEqual(self._run(["bogus"]).returncode, 1)
        self.assertEqual(self._run([]).returncode, 1)

    def test_setup_hooks_merge_idempotency_quota_cooperation_and_foreign_safety(self) -> None:
        # 1. Absent AGY_CONFIG_DIR -> silent no-op (no dirs created)
        absent_agy = self.iso.root / "absent_agy"
        hooks_dir = self.iso.root / "hooks_cfg"
        r = self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(absent_agy), "AGY_HOOKS_DIR": str(hooks_dir)})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertFalse(absent_agy.exists())
        self.assertFalse(hooks_dir.exists())

        # 2. Fresh setup creates hooks.json (preserving existing user hook) + settings.json statusLine
        agy_dir = self.iso.root / "agy_cfg"
        agy_dir.mkdir()
        hooks_dir.mkdir()
        hooks_file = hooks_dir / "hooks.json"
        hooks_file.write_text(json.dumps({"my-linter": {"PostToolUse": []}}) + "\n", encoding="utf-8")
        settings_file = agy_dir / "settings.json"
        settings_file.write_text(json.dumps({"colorScheme": "solarized dark"}) + "\n", encoding="utf-8")
        settings_file.chmod(0o600)

        r1 = self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(agy_dir), "AGY_HOOKS_DIR": str(hooks_dir)})
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout, "")

        hdata = json.loads(hooks_file.read_text(encoding="utf-8"))
        self.assertIn("my-linter", hdata)
        self.assertIn("tmux-agent-status", hdata)
        self.assertEqual(
            set(hdata["tmux-agent-status"].keys()),
            {"SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"},
        )
        for ev in ("SessionStart", "PreInvocation", "Stop"):
            self.assertEqual(
                hdata["tmux-agent-status"][ev][0]["command"],
                f"bash {shlex.quote(str(AGY_STATUS_SH))} record-hook {ev}",
            )
        for ev in ("PreToolUse", "PostToolUse"):
            self.assertEqual(hdata["tmux-agent-status"][ev][0]["matcher"], "ask_question")
            self.assertEqual(
                hdata["tmux-agent-status"][ev][0]["hooks"][0]["command"],
                f"bash {shlex.quote(str(AGY_STATUS_SH))} record-hook {ev}",
            )

        sdata = json.loads(settings_file.read_text(encoding="utf-8"))
        self.assertEqual(sdata["colorScheme"], "solarized dark")
        self.assertEqual(settings_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            sdata["statusLine"]["command"],
            f"bash {shlex.quote(str(AGY_STATUS_SH))} record-statusline",
        )

        # 3. Idempotency preserves inodes
        h_ino = hooks_file.stat().st_ino
        s_ino = settings_file.stat().st_ino
        self.assertEqual(
            self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(agy_dir), "AGY_HOOKS_DIR": str(hooks_dir)}).returncode,
            0,
        )
        self.assertEqual(hooks_file.stat().st_ino, h_ino)
        self.assertEqual(settings_file.stat().st_ino, s_ino)

        # 4. Cooperation with agy_quota.sh in BOTH orders:
        #    agy_quota.sh setup upgrades agy_status.sh statusLine -> agy_quota.sh record
        r_q = self._run(["setup"], script=AGY_QUOTA_SH, extra_env={"AGY_CONFIG_DIR": str(agy_dir)})
        self.assertEqual(r_q.returncode, 0, r_q.stderr)
        s_after_q = json.loads(settings_file.read_text(encoding="utf-8"))
        self.assertIn("agy_quota.sh", s_after_q["statusLine"]["command"])

        #    agy_status.sh setup then leaves agy_quota.sh statusLine intact (preserves inode)
        s_ino_q = settings_file.stat().st_ino
        r_s2 = self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(agy_dir), "AGY_HOOKS_DIR": str(hooks_dir)})
        self.assertEqual(r_s2.returncode, 0)
        self.assertEqual(settings_file.stat().st_ino, s_ino_q)

        # 5. Foreign statusLine is never clobbered
        foreign_sl = {"type": "command", "command": "custom-agy-bar"}
        settings_file.write_text(json.dumps({"statusLine": foreign_sl}) + "\n", encoding="utf-8")
        f_ino = settings_file.stat().st_ino
        self.assertEqual(
            self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(agy_dir), "AGY_HOOKS_DIR": str(hooks_dir)}).returncode,
            0,
        )
        self.assertEqual(settings_file.stat().st_ino, f_ino)
        self.assertEqual(json.loads(settings_file.read_text(encoding="utf-8")), {"statusLine": foreign_sl})

        # 6. Corrupt hooks.json and settings.json untouched
        hooks_file.write_text("{corrupt", encoding="utf-8")
        settings_file.write_text("[1,2]\n", encoding="utf-8")
        self.assertEqual(
            self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(agy_dir), "AGY_HOOKS_DIR": str(hooks_dir)}).returncode,
            0,
        )
        self.assertEqual(hooks_file.read_text(encoding="utf-8"), "{corrupt")
        self.assertEqual(settings_file.read_text(encoding="utf-8"), "[1,2]\n")

    def test_record_statusline_and_hooks_state_machine_and_quota_forwarding(self) -> None:
        conv_id = "11111111-2222-3333-4444-555555555555"

        # Pane unfocused by default ("0:1:1")
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"prefix": ["display-message"], "stdout": "0:1:1\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )

        # 1. Working via statusLine (with model + context_window)
        r1 = self._run(
            ["record-statusline"],
            stdin=json.dumps(
                {
                    "conversation_id": conv_id,
                    "conversation_title": "Auth Fix",
                    "agent_state": "working",
                    "model": {"display_name": "Gemini 4 Argon (Medium)", "id": "gemini-4-argon"},
                    "context_window": {"used_percentage": 42.6},
                }
            ),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout, "")
        st1 = self._pane_state("12")
        self.assertEqual(st1["state"], "working")
        self.assertEqual(st1["agent"], "agy")
        self.assertEqual(st1["tag"], "AGY")
        self.assertEqual(st1["title"], "Auth Fix")
        self.assertEqual(st1["model"], "Gemini 4 Argon (Medium)")
        self.assertEqual(st1["ctx_pct"], 42.6)

        # 2. Reviewing -> needs_attention (partial statusLine preserves model + ctx_pct!)
        r2 = self._run(
            ["record-statusline"],
            stdin=json.dumps({"conversation_id": conv_id, "agent_state": "reviewing"}),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual(r2.returncode, 0)
        st2 = self._pane_state("12")
        self.assertEqual(st2["state"], "needs_attention")
        self.assertEqual(st2["reason"], "reviewing")
        self.assertEqual(st2["model"], "Gemini 4 Argon (Medium)")
        self.assertEqual(st2["ctx_pct"], 42.6)

        # 3. Idle after active work while unfocused -> waiting + sets @agent_unread 1
        self.iso.clear_calls()
        r3 = self._run(
            ["record-statusline"],
            stdin=json.dumps({"conversation_id": conv_id, "agent_state": "idle"}),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual(r3.returncode, 0)
        st3 = self._pane_state("12")
        self.assertEqual(st3["state"], "waiting")
        set_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"][0] == "set-option"]
        self.assertIn(["set-option", "-p", "-t", "%12", "@agent_unread", "1"], set_calls)

        # 4. Repeated idle statusLine heartbeat preserves waiting, updated_at, and inode!
        pane_path = self.iso.state / "tmux-agent-status" / "panes" / "12.json"
        ino_wait = pane_path.stat().st_ino
        self.iso.clear_calls()
        r4 = self._run(
            ["record-statusline"],
            stdin=json.dumps({"conversation_id": conv_id, "agent_state": "idle"}),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual(r4.returncode, 0)
        self.assertEqual(pane_path.stat().st_ino, ino_wait)
        self.assertEqual(self.iso.read_calls("tmux"), [])

        # 5. record-hook PreInvocation (without TMUX_PANE, resolved by conversationId!) -> working + clears @agent_unread
        self.iso.clear_calls()
        r5 = self._run(
            ["record-hook", "PreInvocation"],
            stdin=json.dumps({"conversationId": conv_id, "hookEventName": "PreInvocation"}),
        )
        self.assertEqual(r5.returncode, 0)
        self.assertEqual(r5.stdout.strip(), "{}")
        st5 = self._pane_state("12")
        self.assertEqual(st5["state"], "working")
        # record-hook preserves model and ctx_pct from statusLine!
        self.assertEqual(st5["model"], "Gemini 4 Argon (Medium)")
        self.assertEqual(st5["ctx_pct"], 42.6)
        unset_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"][0] == "set-option"]
        self.assertIn(["set-option", "-pu", "-t", "%12", "@agent_unread"], unset_calls)

        # 5b. record-hook PreToolUse (ask_question) -> needs_attention (question),
        #     preserved across working statusLine ticks until PostToolUse resumes working!
        r5b = self._run(
            ["record-hook", "PreToolUse"],
            stdin=json.dumps(
                {
                    "conversationId": conv_id,
                    "hookEventName": "PreToolUse",
                    "toolCall": {"id": "t1", "name": "ask_question", "args": {}},
                }
            ),
        )
        self.assertEqual(r5b.returncode, 0)
        self.assertEqual(r5b.stdout.strip(), "{}")
        st5b = self._pane_state("12")
        self.assertEqual(st5b["state"], "needs_attention")
        self.assertEqual(st5b["reason"], "question")

        r5b_sl = self._run(
            ["record-statusline"],
            stdin=json.dumps({"conversation_id": conv_id, "agent_state": "working"}),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual(r5b_sl.returncode, 0)
        self.assertEqual(self._pane_state("12")["state"], "needs_attention")
        self.assertEqual(self._pane_state("12")["reason"], "question")

        r5c = self._run(
            ["record-hook", "PostToolUse"],
            stdin=json.dumps(
                {
                    "conversationId": conv_id,
                    "hookEventName": "PostToolUse",
                    "toolCall": {"id": "t1", "name": "ask_question", "args": {}},
                }
            ),
        )
        self.assertEqual(r5c.returncode, 0)
        self.assertEqual(r5c.stdout.strip(), "{}")
        self.assertEqual(self._pane_state("12")["state"], "working")
        self.assertEqual(self._pane_state("12")["reason"], "tool")

        # 6. record-hook Stop with fullyIdle=False -> stays working (background task running!)
        r6 = self._run(
            ["record-hook", "Stop"],
            stdin=json.dumps({"conversationId": conv_id, "fullyIdle": False, "terminationReason": "NO_TOOL_CALL"}),
        )
        self.assertEqual(r6.returncode, 0)
        self.assertEqual(r6.stdout.strip(), "{}")
        st6 = self._pane_state("12")
        self.assertEqual(st6["state"], "working")
        self.assertEqual(st6["reason"], "background")

        # statusLine reporting idle while conv has fully_idle=False STILL stays working
        r6b = self._run(
            ["record-statusline"],
            stdin=json.dumps({"conversation_id": conv_id, "agent_state": "idle"}),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual(r6b.returncode, 0)
        self.assertEqual(self._pane_state("12")["state"], "working")

        # 7. record-hook Stop with ERROR -> needs_attention
        r7 = self._run(
            ["record-hook", "Stop"],
            stdin=json.dumps({"conversationId": conv_id, "fullyIdle": True, "terminationReason": "ERROR"}),
        )
        self.assertEqual(r7.returncode, 0)
        self.assertEqual(r7.stdout.strip(), "{}")
        self.assertEqual(self._pane_state("12")["state"], "needs_attention")

        # 8. Focused pane (1:1:1) finishing cleanly -> idle (NOT waiting)
        self.iso.add_dispatcher(
            "tmux",
            rules=[{"prefix": ["display-message"], "stdout": "1:1:1\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
        )
        r8 = self._run(
            ["record-hook", "Stop"],
            stdin=json.dumps({"conversationId": conv_id, "fullyIdle": True, "terminationReason": "NO_TOOL_CALL"}),
        )
        self.assertEqual(r8.returncode, 0)
        self.assertEqual(self._pane_state("12")["state"], "idle")

        # 9. agy_quota.sh record forwards statusLine payload (even without quota) to sibling agy_status.sh when TMUX_PANE set
        r_fwd = self._run(
            ["record"],
            script=AGY_QUOTA_SH,
            stdin=json.dumps(
                {
                    "conversation_id": conv_id,
                    "agent_state": "tool_use",
                    "quota": {"gemini-weekly": {"remaining_fraction": 0.9, "reset_in_seconds": 3600}},
                }
            ),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual(r_fwd.returncode, 0)
        self.assertEqual(r_fwd.stdout, "")
        self.assertEqual(self._pane_state("12")["state"], "working")
        self.assertTrue((self.iso.state / "tmux-quota" / "agy.json").is_file())

        # Forwarding payload without quota still updates status!
        r_fwd2 = self._run(
            ["record"],
            script=AGY_QUOTA_SH,
            stdin=json.dumps({"conversation_id": conv_id, "agent_state": "authenticating"}),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual(r_fwd2.returncode, 0)
        self.assertEqual(self._pane_state("12")["state"], "needs_attention")

        # 10. Malformed/empty/non-UTF-8 inputs exit 0 cleanly
        for bad in ("", "{broken", "[]"):
            rb = self._run(["record-statusline"], stdin=bad, extra_env={"TMUX_PANE": "%12"})
            self.assertEqual(rb.returncode, 0)
            rh = self._run(["record-hook", "Stop"], stdin=bad)
            self.assertEqual(rh.returncode, 0)
            self.assertEqual(rh.stdout.strip(), "{}")

        r_bytes = subprocess.run(
            [BASH, str(AGY_STATUS_SH), "record-statusline"],
            input=b"\xff\xfe\x80",
            env=self.iso.base_env({"TMUX_PANE": "%12", "TMUX_PROC_ROOT": self.no_proc}),
            capture_output=True,
            timeout=10.0,
        )
        self.assertEqual(r_bytes.returncode, 0)
        self.assertEqual(r_bytes.stdout, b"")

    def test_probe_reads_agy_conv_via_procfs_and_lsof(self) -> None:
        conv_id = "aaaaaaaa-1111-2222-3333-444444444444"
        conv_dir = self.iso.state / "tmux-agent-status" / "agy-conv"
        conv_dir.mkdir(parents=True)
        (conv_dir / f"{conv_id}.json").write_text(
            json.dumps({"conversation_id": conv_id, "event": "Stop", "fully_idle": False, "termination_reason": "NO_TOOL_CALL"}),
            encoding="utf-8",
        )

        # 1. Via synthetic procfs /proc/<pid>/fd
        proc_dir = make_fake_procfs(
            self.iso.root,
            [
                {"pid": 200, "ppid": 1, "pgrp": 200, "tty_nr": 34817, "tpgid": 201, "cmdline": ["zsh"], "children": [201]},
                {"pid": 201, "ppid": 200, "pgrp": 201, "tty_nr": 34817, "tpgid": 201, "cmdline": ["agy"]},
            ],
        )
        fd_dir = proc_dir / "201" / "fd"
        fd_dir.mkdir()
        (fd_dir / "3").symlink_to(f"/tmp/agy/presence/{conv_id}.lock")
        snap = "200 1 200 201 pts/1 zsh\n201 200 201 201 pts/1 agy"

        r1 = self._run(
            ["probe", "%5", "200", "/dev/pts/1", ""],
            extra_env={"TMUX_PROC_ROOT": str(proc_dir), "TMUX_PROC_SNAPSHOT": snap},
        )
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout.strip(), "working background")

        # 2. Via lsof fallback when conv is PreInvocation
        (conv_dir / f"{conv_id}.json").write_text(
            json.dumps({"conversation_id": conv_id, "event": "PreInvocation", "fully_idle": True, "termination_reason": ""}),
            encoding="utf-8",
        )
        self.iso.add_dispatcher(
            "lsof",
            default={"stdout": f"p201\nn/tmp/presence/{conv_id}.lock\n", "rc": 0},
        )
        r2 = self._run(
            ["probe", "%5", "200", "/dev/pts/1", ""],
            extra_env={"TMUX_PROC_SNAPSHOT": snap},
        )
        self.assertEqual(r2.returncode, 0)
        self.assertEqual(r2.stdout.strip(), "working invocation")

        # 3. Probe reads PreToolUse (ask_question) -> needs_attention question
        (conv_dir / f"{conv_id}.json").write_text(
            json.dumps({"conversation_id": conv_id, "event": "PreToolUse", "tool_name": "ask_question"}),
            encoding="utf-8",
        )
        r3 = self._run(
            ["probe", "%5", "200", "/dev/pts/1", ""],
            extra_env={"TMUX_PROC_SNAPSHOT": snap},
        )
        self.assertEqual(r3.returncode, 0)
        self.assertEqual(r3.stdout.strip(), "needs_attention question")


class TestClaudeStatusHook(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_claude_status_")
        self.addCleanup(self.iso.cleanup)

    def _run(
        self,
        args: list[str],
        *,
        script: Path = CLAUDE_STATUS_SH,
        stdin: str = "",
        extra_env: dict[str, str | None] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return self.iso.run_bash(script, args, extra_env=extra_env, stdin=stdin)

    def _pane_state(self, pane_num: str) -> dict:
        p = self.iso.state / "tmux-agent-status" / "panes" / f"{pane_num}.json"
        return json.loads(p.read_text(encoding="utf-8"))

    def test_setup_merges_hooks_preserves_user_hooks_and_idempotency(self) -> None:
        # Absent dir -> no-op
        absent = self.iso.root / "absent_claude"
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(absent)}).returncode, 0)
        self.assertFalse(absent.exists())

        cfg_dir = self.iso.root / "claude_cfg"
        cfg_dir.mkdir()
        settings = cfg_dir / "settings.json"
        user_hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user-hook"}]}
        stale_managed = {"hooks": [{"type": "command", "command": "bash /old/claude_status.sh record Stop"}]}
        settings.write_text(
            json.dumps(
                {
                    "theme": "custom:terminal",
                    "statusLine": {"type": "command", "command": "bash /x/claude_quota.sh record"},
                    "hooks": {"PreToolUse": [user_hook], "Stop": [stale_managed]},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        settings.chmod(0o600)

        r1 = self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)})
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(r1.stdout, "")
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)

        data = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(data["theme"], "custom:terminal")
        self.assertEqual(data["statusLine"]["command"], "bash /x/claude_quota.sh record")
        # User PreToolUse hook preserved alongside our AskUserQuestion hook
        self.assertEqual(data["hooks"]["PreToolUse"][0], user_hook)
        self.assertEqual(data["hooks"]["PreToolUse"][1]["matcher"], "AskUserQuestion")
        # Stale Stop entry replaced cleanly (no duplicate!)
        self.assertEqual(len(data["hooks"]["Stop"]), 1)
        self.assertEqual(
            data["hooks"]["Stop"][0]["hooks"][0]["command"],
            f"bash {shlex.quote(str(CLAUDE_STATUS_SH))} record Stop",
        )

        # Idempotent second run preserves inode
        ino1 = settings.stat().st_ino
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino1)

        # Spaced script path uses shlex.quote
        spaced_dir = self.iso.root / "dir with spaces"
        spaced_dir.mkdir()
        spaced_script = spaced_dir / "claude_status.sh"
        shutil.copy2(CLAUDE_STATUS_SH, spaced_script)
        spaced_cfg = self.iso.root / "spaced_cfg"
        spaced_cfg.mkdir()
        self.assertEqual(
            self._run(["setup"], script=spaced_script, extra_env={"CLAUDE_CONFIG_DIR": str(spaced_cfg)}).returncode,
            0,
        )
        sp = json.loads((spaced_cfg / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(
            sp["hooks"]["Stop"][0]["hooks"][0]["command"],
            f"bash {shlex.quote(str(spaced_script))} record Stop",
        )
        # When statusLine was absent, claude_status.sh installs record-statusline;
        # claude_quota.sh setup then upgrades it cleanly, and claude_status.sh leaves quota in place!
        self.assertEqual(
            sp["statusLine"]["command"],
            f"bash {shlex.quote(str(spaced_script))} record-statusline",
        )
        r_cq = self._run(["setup"], script=CLAUDE_QUOTA_SH, extra_env={"CLAUDE_CONFIG_DIR": str(spaced_cfg)})
        self.assertEqual(r_cq.returncode, 0)
        self.assertIn("claude_quota.sh", json.loads((spaced_cfg / "settings.json").read_text(encoding="utf-8"))["statusLine"]["command"])
        ino_cq = (spaced_cfg / "settings.json").stat().st_ino
        self.assertEqual(
            self._run(["setup"], script=spaced_script, extra_env={"CLAUDE_CONFIG_DIR": str(spaced_cfg)}).returncode,
            0,
        )
        self.assertEqual((spaced_cfg / "settings.json").stat().st_ino, ino_cq)

        # Foreign statusLine is never clobbered by claude_status.sh setup
        foreign_cfg = self.iso.root / "foreign_claude_cfg"
        foreign_cfg.mkdir()
        foreign_sl = {"type": "command", "command": "my-custom-cc-bar"}
        (foreign_cfg / "settings.json").write_text(json.dumps({"statusLine": foreign_sl}) + "\n", encoding="utf-8")
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(foreign_cfg)}).returncode, 0)
        self.assertEqual(json.loads((foreign_cfg / "settings.json").read_text(encoding="utf-8"))["statusLine"], foreign_sl)

    def test_record_full_event_lifecycle_and_probe(self) -> None:
        self.iso.add_dispatcher(
            "tmux",
            rules=[{"prefix": ["display-message"], "stdout": "0:1:1\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
        )
        env = {"TMUX_PANE": "%7"}

        # SessionStart -> idle
        self._run(["record", "SessionStart"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual(self._pane_state("7")["state"], "idle")

        # claude_quota.sh record forwards statusLine model + context_window to claude_status.sh (even without rate_limits!)
        r_sl = self._run(
            ["record"],
            script=CLAUDE_QUOTA_SH,
            stdin=json.dumps(
                {
                    "session_id": "s1",
                    "model": {"display_name": "Opus 4.6", "id": "claude-opus-4-6"},
                    "context_window": {"used_percentage": 71.2},
                }
            ),
            extra_env=env,
        )
        self.assertEqual(r_sl.returncode, 0)
        self.assertEqual(r_sl.stdout, "")
        st_sl = self._pane_state("7")
        self.assertEqual(st_sl["state"], "idle")
        self.assertEqual(st_sl["model"], "Opus 4.6")
        self.assertEqual(st_sl["ctx_pct"], 71.2)

        # UserPromptSubmit -> working (preserves model + ctx_pct across hook events!)
        self._run(["record", "UserPromptSubmit"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        st_up = self._pane_state("7")
        self.assertEqual(st_up["state"], "working")
        self.assertEqual(st_up["model"], "Opus 4.6")
        self.assertEqual(st_up["ctx_pct"], 71.2)

        # PermissionRequest -> needs_attention
        self._run(["record", "PermissionRequest"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual(self._pane_state("7")["state"], "needs_attention")
        self.assertEqual(self._pane_state("7")["reason"], "permission")

        # idle_prompt notification MUST NOT downgrade needs_attention!
        self._run(
            ["record", "Notification"],
            stdin=json.dumps({"session_id": "s1", "notification_type": "idle_prompt"}),
            extra_env=env,
        )
        self.assertEqual(self._pane_state("7")["state"], "needs_attention")

        # PostToolUse -> back to working
        self._run(["record", "PostToolUse"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual(self._pane_state("7")["state"], "working")

        # PreToolUse(AskUserQuestion) -> needs_attention (question)
        self._run(
            ["record", "PreToolUse"],
            stdin=json.dumps({"session_id": "s1", "tool_name": "AskUserQuestion"}),
            extra_env=env,
        )
        self.assertEqual(self._pane_state("7")["state"], "needs_attention")
        self.assertEqual(self._pane_state("7")["reason"], "question")

        # SubagentStart + Stop -> stays working while subagent active!
        self._run(["record", "SubagentStart"], stdin=json.dumps({"session_id": "s1", "agent_id": "a1"}), extra_env=env)
        self._run(["record", "Stop"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        st_bg = self._pane_state("7")
        self.assertEqual(st_bg["state"], "working")
        self.assertEqual(st_bg["reason"], "background")
        self.assertEqual(st_bg["bg_subagents"], ["a1"])

        # SubagentStop finishes last subagent -> unfocused transitions to waiting + @agent_unread 1
        self.iso.clear_calls()
        self._run(["record", "SubagentStop"], stdin=json.dumps({"session_id": "s1", "agent_id": "a1"}), extra_env=env)
        self.assertEqual(self._pane_state("7")["state"], "waiting")
        self.assertEqual(self._pane_state("7")["bg_subagents"], [])
        set_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"][0] == "set-option"]
        self.assertIn(["set-option", "-p", "-t", "%7", "@agent_unread", "1"], set_calls)

        # Notification(idle_prompt) downgrades waiting -> idle + clears @agent_unread
        self.iso.clear_calls()
        self._run(
            ["record", "Notification"],
            stdin=json.dumps({"session_id": "s1", "notification_type": "idle_prompt"}),
            extra_env=env,
        )
        self.assertEqual(self._pane_state("7")["state"], "idle")
        unset_calls = [c["argv"] for c in self.iso.read_calls("tmux") if c["argv"][0] == "set-option"]
        self.assertIn(["set-option", "-pu", "-t", "%7", "@agent_unread"], unset_calls)

        # Stop with background_tasks payload -> stays working
        self._run(
            ["record", "Stop"],
            stdin=json.dumps({"session_id": "s1", "background_tasks": [{"id": "t1"}]}),
            extra_env=env,
        )
        self.assertEqual(self._pane_state("7")["state"], "working")

        # StopFailure -> needs_attention (error)
        self._run(["record", "StopFailure"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual(self._pane_state("7")["state"], "needs_attention")
        self.assertEqual(self._pane_state("7")["reason"], "error")

        # Stop while focused (1:1:1) -> idle directly
        self.iso.add_dispatcher(
            "tmux",
            rules=[{"prefix": ["display-message"], "stdout": "1:1:1\n", "rc": 0}],
            default={"stdout": "", "rc": 0},
        )
        self._run(["record", "Stop"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual(self._pane_state("7")["state"], "idle")

        # SessionEnd removes state file
        self._run(["record", "SessionEnd"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertFalse((self.iso.state / "tmux-agent-status" / "panes" / "7.json").exists())

        # Probe checks spinner vs idle
        self.assertEqual(self._run(["probe", "%7", "100", "/dev/ttys001", "  ⠋ Working"]).stdout.strip(), "working")
        self.assertEqual(self._run(["probe", "%7", "100", "/dev/ttys001", "✳ Done"]).stdout.strip(), "idle")
        self.assertEqual(self._run(["probe", "%7", "100", "/dev/ttys001", "plain"]).stdout.strip(), "idle")


if __name__ == "__main__":
    unittest.main()
