"""Unit tests for agents/agy_status.sh, agents/claude_status.sh, and agy_quota.sh forwarding."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.common import BASH, TMUX_DIR
from tests.tmux.helpers import TmuxIsoTestCase, make_fake_procfs, tmux_set_calls

AGY_STATUS_SH = TMUX_DIR / "agents" / "agy_status.sh"
AGY_QUOTA_SH = TMUX_DIR / "agents" / "agy_quota.sh"
CLAUDE_STATUS_SH = TMUX_DIR / "agents" / "claude_status.sh"
CLAUDE_QUOTA_SH = TMUX_DIR / "agents" / "claude_quota.sh"


class _StatusHookBase(TmuxIsoTestCase):
    def _assert_setup_statusline_cooperation_and_spaced_copy(
        self,
        status_script: Path,
        quota_script: Path,
        env_var: str,
        *,
        extra_env: dict[str, str | None] | None = None,
    ) -> None:
        # 1. Absent config dir -> silent no-op
        absent = self.iso.root / f"absent_{status_script.stem}"
        r_abs = self.run_sh(status_script, ["setup"], extra_env={env_var: str(absent), **(extra_env or {})})
        self.assertEqual((r_abs.returncode, r_abs.stdout), (0, ""))
        self.assertFalse(absent.exists())

        # 2. Standalone copy in spaced dir: installs record-statusline, quota upgrades it, status leaves quota intact
        spaced_dir = self.iso.root / f"dir with spaces {status_script.stem}"
        spaced_dir.mkdir()
        spaced_script = spaced_dir / status_script.name
        shutil.copy2(status_script, spaced_script)
        spaced_cfg = self.iso.root / f"spaced_{status_script.stem}"
        spaced_cfg.mkdir()
        sp_env = {env_var: str(spaced_cfg)}
        if extra_env:
            sp_env[next(iter(extra_env))] = str(self.iso.root / "spaced_hooks")
            (self.iso.root / "spaced_hooks").mkdir()
        self.assertEqual(self.run_sh(spaced_script, ["setup"], extra_env=sp_env).returncode, 0)
        settings = spaced_cfg / "settings.json"
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["statusLine"]["command"], f"bash {shlex.quote(str(spaced_script))} record-statusline")

        self.assertEqual(self.run_sh(quota_script, ["setup"], extra_env={env_var: str(spaced_cfg)}).returncode, 0)
        self.assertIn(quota_script.name, json.loads(settings.read_text(encoding="utf-8"))["statusLine"]["command"])
        ino_q = settings.stat().st_ino
        self.assertEqual(self.run_sh(spaced_script, ["setup"], extra_env=sp_env).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino_q)

        # 3. Foreign statusLine is never clobbered
        foreign_cfg = self.iso.root / f"foreign_{status_script.stem}"
        foreign_cfg.mkdir()
        foreign_sl = {"type": "command", "command": "custom-user-bar"}
        (foreign_cfg / "settings.json").write_text(json.dumps({"statusLine": foreign_sl}) + "\n", encoding="utf-8")
        self.assertEqual(self.run_sh(status_script, ["setup"], extra_env={env_var: str(foreign_cfg), **(extra_env or {})}).returncode, 0)
        self.assertEqual(json.loads((foreign_cfg / "settings.json").read_text(encoding="utf-8"))["statusLine"], foreign_sl)


class TestAgyStatusHook(_StatusHookBase):
    iso_prefix = "tmux_agy_status_"

    def test_unknown_subcommand_fails(self) -> None:
        self.assertEqual(self.run_sh(AGY_STATUS_SH, ["bogus"]).returncode, 1)
        self.assertEqual(self.run_sh(AGY_STATUS_SH, []).returncode, 1)

    def test_setup_hooks_merge_idempotency_quota_cooperation_and_foreign_safety(self) -> None:
        hooks_dir = self.iso.root / "hooks_cfg"
        self._assert_setup_statusline_cooperation_and_spaced_copy(
            AGY_STATUS_SH, AGY_QUOTA_SH, "AGY_CONFIG_DIR", extra_env={"AGY_HOOKS_DIR": str(hooks_dir)}
        )

        agy_dir = self.iso.root / "agy_cfg"
        agy_dir.mkdir()
        hooks_dir.mkdir(exist_ok=True)
        hooks_file = hooks_dir / "hooks.json"
        hooks_file.write_text(json.dumps({"my-linter": {"PostToolUse": []}}) + "\n", encoding="utf-8")
        settings_file = agy_dir / "settings.json"
        settings_file.write_text(json.dumps({"colorScheme": "solarized dark"}) + "\n", encoding="utf-8")
        settings_file.chmod(0o600)

        env = {"AGY_CONFIG_DIR": str(agy_dir), "AGY_HOOKS_DIR": str(hooks_dir)}
        r1 = self.run_sh(AGY_STATUS_SH, ["setup"], extra_env=env)
        self.assertEqual((r1.returncode, r1.stdout), (0, ""), r1.stderr)
        hdata = json.loads(hooks_file.read_text(encoding="utf-8"))
        self.assertIn("my-linter", hdata)
        self.assertEqual(set(hdata["tmux-agent-status"].keys()), {"SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"})
        for ev in ("SessionStart", "PreInvocation", "Stop"):
            self.assertEqual(hdata["tmux-agent-status"][ev][0]["command"], f"bash {shlex.quote(str(AGY_STATUS_SH))} record-hook {ev}")
        for ev in ("PreToolUse", "PostToolUse"):
            self.assertEqual(hdata["tmux-agent-status"][ev][0]["matcher"], "ask_question")
            self.assertEqual(hdata["tmux-agent-status"][ev][0]["hooks"][0]["command"], f"bash {shlex.quote(str(AGY_STATUS_SH))} record-hook {ev}")

        sdata = json.loads(settings_file.read_text(encoding="utf-8"))
        self.assertEqual((sdata["colorScheme"], settings_file.stat().st_mode & 0o777), ("solarized dark", 0o600))
        h_ino, s_ino = hooks_file.stat().st_ino, settings_file.stat().st_ino
        self.assertEqual(self.run_sh(AGY_STATUS_SH, ["setup"], extra_env=env).returncode, 0)
        self.assertEqual((hooks_file.stat().st_ino, settings_file.stat().st_ino), (h_ino, s_ino))

        # Corrupt JSON untouched
        hooks_file.write_text("{corrupt", encoding="utf-8")
        settings_file.write_text("[1,2]\n", encoding="utf-8")
        self.assertEqual(self.run_sh(AGY_STATUS_SH, ["setup"], extra_env=env).returncode, 0)
        self.assertEqual((hooks_file.read_text(encoding="utf-8"), settings_file.read_text(encoding="utf-8")), ("{corrupt", "[1,2]\n"))

    def test_record_statusline_and_hooks_state_machine_and_quota_forwarding(self) -> None:
        conv_id = "11111111-2222-3333-4444-555555555555"
        self.iso.add_dispatcher("tmux", rules=[{"prefix": ["display-message"], "stdout": "0:1:1\n", "rc": 0}], default={"stdout": "", "rc": 0})

        r1 = self.run_sh(
            AGY_STATUS_SH,
            ["record-statusline"],
            stdin=json.dumps({"conversation_id": conv_id, "conversation_title": "Auth Fix", "agent_state": "working", "model": {"display_name": "Gemini 4 Argon (Medium)", "id": "g4"}, "context_window": {"used_percentage": 42.6}}),
            extra_env={"TMUX_PANE": "%12"},
        )
        self.assertEqual((r1.returncode, r1.stdout), (0, ""))
        st1 = self.read_pane_state("12")
        self.assertEqual((st1["state"], st1["agent"], st1["tag"], st1["title"], st1["model"], st1["ctx_pct"]), ("working", "agy", "AGY", "Auth Fix", "Gemini 4 Argon (Medium)", 42.6))

        self.run_sh(AGY_STATUS_SH, ["record-statusline"], stdin=json.dumps({"conversation_id": conv_id, "agent_state": "reviewing"}), extra_env={"TMUX_PANE": "%12"})
        st2 = self.read_pane_state("12")
        self.assertEqual((st2["state"], st2["reason"], st2["model"], st2["ctx_pct"]), ("needs_attention", "reviewing", "Gemini 4 Argon (Medium)", 42.6))

        # Idle after active work while unfocused -> waiting + sets @agent_unread 1; repeated idle preserves inode
        self.iso.clear_calls()
        self.run_sh(AGY_STATUS_SH, ["record-statusline"], stdin=json.dumps({"conversation_id": conv_id, "agent_state": "idle"}), extra_env={"TMUX_PANE": "%12"})
        self.assertEqual(self.read_pane_state("12")["state"], "waiting")
        self.assertIn(["set-option", "-p", "-t", "%12", "@agent_unread", "1"], tmux_set_calls(self.iso))

        pane_path = self.iso.state / "tmux-agent-status" / "panes" / "12.json"
        ino_wait = pane_path.stat().st_ino
        self.iso.clear_calls()
        self.run_sh(AGY_STATUS_SH, ["record-statusline"], stdin=json.dumps({"conversation_id": conv_id, "agent_state": "idle"}), extra_env={"TMUX_PANE": "%12"})
        self.assertEqual((pane_path.stat().st_ino, self.iso.read_calls("tmux")), (ino_wait, []))

        # record-hook PreInvocation resolves by conversationId, clears @agent_unread, preserves model/ctx_pct
        self.iso.clear_calls()
        r5 = self.run_sh(AGY_STATUS_SH, ["record-hook", "PreInvocation"], stdin=json.dumps({"conversationId": conv_id, "hookEventName": "PreInvocation"}))
        self.assertEqual((r5.returncode, r5.stdout.strip()), (0, "{}"))
        st5 = self.read_pane_state("12")
        self.assertEqual((st5["state"], st5["model"], st5["ctx_pct"]), ("working", "Gemini 4 Argon (Medium)", 42.6))
        self.assertIn(["set-option", "-pu", "-t", "%12", "@agent_unread"], tmux_set_calls(self.iso))

        # PreToolUse (ask_question) -> needs_attention preserved across statusLine working until PostToolUse
        r5b = self.run_sh(AGY_STATUS_SH, ["record-hook", "PreToolUse"], stdin=json.dumps({"conversationId": conv_id, "hookEventName": "PreToolUse", "toolCall": {"id": "t1", "name": "ask_question", "args": {}}}))
        self.assertEqual(r5b.stdout.strip(), "{}")
        self.assertEqual((self.read_pane_state("12")["state"], self.read_pane_state("12")["reason"]), ("needs_attention", "question"))
        self.run_sh(AGY_STATUS_SH, ["record-statusline"], stdin=json.dumps({"conversation_id": conv_id, "agent_state": "working"}), extra_env={"TMUX_PANE": "%12"})
        self.assertEqual(self.read_pane_state("12")["state"], "needs_attention")
        self.run_sh(AGY_STATUS_SH, ["record-hook", "PostToolUse"], stdin=json.dumps({"conversationId": conv_id, "hookEventName": "PostToolUse", "toolCall": {"id": "t1", "name": "ask_question", "args": {}}}))
        self.assertEqual((self.read_pane_state("12")["state"], self.read_pane_state("12")["reason"]), ("working", "tool"))

        # Stop fullyIdle=False stays working even when statusLine says idle; ERROR -> needs_attention; focused Stop -> idle
        self.run_sh(AGY_STATUS_SH, ["record-hook", "Stop"], stdin=json.dumps({"conversationId": conv_id, "fullyIdle": False, "terminationReason": "NO_TOOL_CALL"}))
        self.assertEqual((self.read_pane_state("12")["state"], self.read_pane_state("12")["reason"]), ("working", "background"))
        self.run_sh(AGY_STATUS_SH, ["record-statusline"], stdin=json.dumps({"conversation_id": conv_id, "agent_state": "idle"}), extra_env={"TMUX_PANE": "%12"})
        self.assertEqual(self.read_pane_state("12")["state"], "working")
        self.run_sh(AGY_STATUS_SH, ["record-hook", "Stop"], stdin=json.dumps({"conversationId": conv_id, "fullyIdle": True, "terminationReason": "ERROR"}))
        self.assertEqual(self.read_pane_state("12")["state"], "needs_attention")
        self.iso.add_dispatcher("tmux", rules=[{"prefix": ["display-message"], "stdout": "1:1:1\n", "rc": 0}], default={"stdout": "", "rc": 0})
        self.run_sh(AGY_STATUS_SH, ["record-hook", "Stop"], stdin=json.dumps({"conversationId": conv_id, "fullyIdle": True, "terminationReason": "NO_TOOL_CALL"}))
        self.assertEqual(self.read_pane_state("12")["state"], "idle")

        # agy_quota.sh record forwards statusLine payload (with and without quota)
        r_fwd = self.run_sh(AGY_QUOTA_SH, ["record"], stdin=json.dumps({"conversation_id": conv_id, "agent_state": "tool_use", "quota": {"gemini-weekly": {"remaining_fraction": 0.9, "reset_in_seconds": 3600}}}), extra_env={"TMUX_PANE": "%12"})
        self.assertEqual((r_fwd.returncode, r_fwd.stdout), (0, ""))
        self.assertEqual(self.read_pane_state("12")["state"], "working")
        self.assertTrue((self.iso.state / "tmux-quota" / "agy.json").is_file())
        self.run_sh(AGY_QUOTA_SH, ["record"], stdin=json.dumps({"conversation_id": conv_id, "agent_state": "authenticating"}), extra_env={"TMUX_PANE": "%12"})
        self.assertEqual(self.read_pane_state("12")["state"], "needs_attention")

        for bad in ("", "{broken", "[]"):
            self.assertEqual(self.run_sh(AGY_STATUS_SH, ["record-statusline"], stdin=bad, extra_env={"TMUX_PANE": "%12"}).returncode, 0)
            rh = self.run_sh(AGY_STATUS_SH, ["record-hook", "Stop"], stdin=bad)
            self.assertEqual((rh.returncode, rh.stdout.strip()), (0, "{}"))

        r_bytes = subprocess.run([BASH, str(AGY_STATUS_SH), "record-statusline"], input=b"\xff\xfe\x80", env=self.iso.base_env({"TMUX_PANE": "%12", "TMUX_PROC_ROOT": self.no_proc}), capture_output=True, timeout=10.0)
        self.assertEqual((r_bytes.returncode, r_bytes.stdout), (0, b""))

    def test_probe_reads_agy_conv_via_procfs_and_lsof(self) -> None:
        conv_id = "aaaaaaaa-1111-2222-3333-444444444444"
        conv_dir = self.iso.state / "tmux-agent-status" / "agy-conv"
        conv_dir.mkdir(parents=True)
        (conv_dir / f"{conv_id}.json").write_text(json.dumps({"conversation_id": conv_id, "event": "Stop", "fully_idle": False, "termination_reason": "NO_TOOL_CALL"}), encoding="utf-8")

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

        r1 = self.run_sh(AGY_STATUS_SH, ["probe", "%5", "200", "/dev/pts/1", ""], extra_env={"TMUX_PROC_ROOT": str(proc_dir), "TMUX_PROC_SNAPSHOT": snap})
        self.assertEqual(r1.stdout.strip(), "working background")

        (conv_dir / f"{conv_id}.json").write_text(json.dumps({"conversation_id": conv_id, "event": "PreInvocation", "fully_idle": True, "termination_reason": ""}), encoding="utf-8")
        self.iso.add_dispatcher("lsof", default={"stdout": f"p201\nn/tmp/presence/{conv_id}.lock\n", "rc": 0})
        self.assertEqual(self.run_sh(AGY_STATUS_SH, ["probe", "%5", "200", "/dev/pts/1", ""], extra_env={"TMUX_PROC_SNAPSHOT": snap}).stdout.strip(), "working invocation")

        (conv_dir / f"{conv_id}.json").write_text(json.dumps({"conversation_id": conv_id, "event": "PreToolUse", "tool_name": "ask_question"}), encoding="utf-8")
        self.assertEqual(self.run_sh(AGY_STATUS_SH, ["probe", "%5", "200", "/dev/pts/1", ""], extra_env={"TMUX_PROC_SNAPSHOT": snap}).stdout.strip(), "needs_attention question")


class TestClaudeStatusHook(_StatusHookBase):
    iso_prefix = "tmux_claude_status_"

    def test_setup_merges_hooks_preserves_user_hooks_and_idempotency(self) -> None:
        self._assert_setup_statusline_cooperation_and_spaced_copy(CLAUDE_STATUS_SH, CLAUDE_QUOTA_SH, "CLAUDE_CONFIG_DIR")

        cfg_dir = self.iso.root / "claude_cfg"
        cfg_dir.mkdir()
        settings = cfg_dir / "settings.json"
        user_hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user-hook"}]}
        stale_managed = {"hooks": [{"type": "command", "command": "bash /old/claude_status.sh record Stop"}]}
        settings.write_text(
            json.dumps({"theme": "custom:terminal", "statusLine": {"type": "command", "command": "bash /x/claude_quota.sh record"}, "hooks": {"PreToolUse": [user_hook], "Stop": [stale_managed]}}) + "\n",
            encoding="utf-8",
        )
        settings.chmod(0o600)

        r1 = self.run_sh(CLAUDE_STATUS_SH, ["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)})
        self.assertEqual((r1.returncode, r1.stdout, settings.stat().st_mode & 0o777), (0, "", 0o600))
        data = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual((data["theme"], data["statusLine"]["command"]), ("custom:terminal", "bash /x/claude_quota.sh record"))
        self.assertEqual(data["hooks"]["PreToolUse"][0], user_hook)
        self.assertEqual(data["hooks"]["PreToolUse"][1]["matcher"], "AskUserQuestion")
        self.assertEqual(len(data["hooks"]["Stop"]), 1)
        self.assertEqual(data["hooks"]["Stop"][0]["hooks"][0]["command"], f"bash {shlex.quote(str(CLAUDE_STATUS_SH))} record Stop")

        ino1 = settings.stat().st_ino
        self.assertEqual(self.run_sh(CLAUDE_STATUS_SH, ["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino1)

    def test_record_full_event_lifecycle_and_probe(self) -> None:
        self.iso.add_dispatcher("tmux", rules=[{"prefix": ["display-message"], "stdout": "0:1:1\n", "rc": 0}], default={"stdout": "", "rc": 0})
        env = {"TMUX_PANE": "%7"}

        self.run_sh(CLAUDE_STATUS_SH, ["record", "SessionStart"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual(self.read_pane_state("7")["state"], "idle")

        r_sl = self.run_sh(CLAUDE_QUOTA_SH, ["record"], stdin=json.dumps({"session_id": "s1", "model": {"display_name": "Opus 4.6", "id": "claude-opus-4-6"}, "context_window": {"used_percentage": 71.2}}), extra_env=env)
        self.assertEqual((r_sl.returncode, r_sl.stdout), (0, ""))
        self.assertEqual((self.read_pane_state("7")["model"], self.read_pane_state("7")["ctx_pct"]), ("Opus 4.6", 71.2))

        self.run_sh(CLAUDE_STATUS_SH, ["record", "UserPromptSubmit"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual((self.read_pane_state("7")["state"], self.read_pane_state("7")["model"], self.read_pane_state("7")["ctx_pct"]), ("working", "Opus 4.6", 71.2))

        self.run_sh(CLAUDE_STATUS_SH, ["record", "PermissionRequest"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual((self.read_pane_state("7")["state"], self.read_pane_state("7")["reason"]), ("needs_attention", "permission"))

        # idle_prompt must not downgrade needs_attention
        self.run_sh(CLAUDE_STATUS_SH, ["record", "Notification"], stdin=json.dumps({"session_id": "s1", "notification_type": "idle_prompt"}), extra_env=env)
        self.assertEqual(self.read_pane_state("7")["state"], "needs_attention")

        self.run_sh(CLAUDE_STATUS_SH, ["record", "PostToolUse"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual(self.read_pane_state("7")["state"], "working")

        self.run_sh(CLAUDE_STATUS_SH, ["record", "PreToolUse"], stdin=json.dumps({"session_id": "s1", "tool_name": "AskUserQuestion"}), extra_env=env)
        self.assertEqual((self.read_pane_state("7")["state"], self.read_pane_state("7")["reason"]), ("needs_attention", "question"))

        self.run_sh(CLAUDE_STATUS_SH, ["record", "SubagentStart"], stdin=json.dumps({"session_id": "s1", "agent_id": "a1"}), extra_env=env)
        self.run_sh(CLAUDE_STATUS_SH, ["record", "Stop"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual((self.read_pane_state("7")["state"], self.read_pane_state("7")["reason"], self.read_pane_state("7")["bg_subagents"]), ("working", "background", ["a1"]))

        self.iso.clear_calls()
        self.run_sh(CLAUDE_STATUS_SH, ["record", "SubagentStop"], stdin=json.dumps({"session_id": "s1", "agent_id": "a1"}), extra_env=env)
        self.assertEqual((self.read_pane_state("7")["state"], self.read_pane_state("7")["bg_subagents"]), ("waiting", []))
        self.assertIn(["set-option", "-p", "-t", "%7", "@agent_unread", "1"], tmux_set_calls(self.iso))

        self.iso.clear_calls()
        self.run_sh(CLAUDE_STATUS_SH, ["record", "Notification"], stdin=json.dumps({"session_id": "s1", "notification_type": "idle_prompt"}), extra_env=env)
        self.assertEqual(self.read_pane_state("7")["state"], "idle")
        self.assertIn(["set-option", "-pu", "-t", "%7", "@agent_unread"], tmux_set_calls(self.iso))

        self.run_sh(CLAUDE_STATUS_SH, ["record", "Stop"], stdin=json.dumps({"session_id": "s1", "background_tasks": [{"id": "t1"}]}), extra_env=env)
        self.assertEqual(self.read_pane_state("7")["state"], "working")

        self.run_sh(CLAUDE_STATUS_SH, ["record", "StopFailure"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual((self.read_pane_state("7")["state"], self.read_pane_state("7")["reason"]), ("needs_attention", "error"))

        self.iso.add_dispatcher("tmux", rules=[{"prefix": ["display-message"], "stdout": "1:1:1\n", "rc": 0}], default={"stdout": "", "rc": 0})
        self.run_sh(CLAUDE_STATUS_SH, ["record", "Stop"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertEqual(self.read_pane_state("7")["state"], "idle")

        self.run_sh(CLAUDE_STATUS_SH, ["record", "SessionEnd"], stdin=json.dumps({"session_id": "s1"}), extra_env=env)
        self.assertFalse((self.iso.state / "tmux-agent-status" / "panes" / "7.json").exists())

        self.assertEqual(self.run_sh(CLAUDE_STATUS_SH, ["probe", "%7", "100", "/dev/ttys001", "  ⠋ Working"]).stdout.strip(), "working")
        self.assertEqual(self.run_sh(CLAUDE_STATUS_SH, ["probe", "%7", "100", "/dev/ttys001", "✳ Done"]).stdout.strip(), "idle")
        self.assertEqual(self.run_sh(CLAUDE_STATUS_SH, ["probe", "%7", "100", "/dev/ttys001", "plain"]).stdout.strip(), "idle")


if __name__ == "__main__":
    unittest.main()
