"""Unit tests for real agents/agy_quota.sh and agents/claude_quota.sh hooks."""

from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import time
import unittest
from pathlib import Path

from tests.common import BASH, TMUX_DIR, TMUX_SCRIPTS_DIR
from tests.tmux.helpers import TmuxIsoTestCase, ps_snap

AGY_QUOTA_SH = TMUX_DIR / "agents" / "agy_quota.sh"
CLAUDE_QUOTA_SH = TMUX_DIR / "agents" / "claude_quota.sh"
AGY_SH = TMUX_DIR / "agents" / "agy.sh"
CLAUDE_SH = TMUX_DIR / "agents" / "claude.sh"
STATUS_QUOTA_SH = TMUX_SCRIPTS_DIR / "status_quota.sh"


class _QuotaHookBase(TmuxIsoTestCase):
    use_bsd_stat_shim = True

    def _assert_state_and_bad_subcommands(self, script: Path, state_name: str) -> None:
        r_xdg = self.run_sh(script, ["state"])
        self.assertEqual((r_xdg.returncode, r_xdg.stdout.strip()), (0, str(self.iso.state / "tmux-quota" / state_name)))
        r_def = self.run_sh(script, ["state"], extra_env={"XDG_STATE_HOME": None})
        self.assertEqual((r_def.returncode, r_def.stdout.strip()), (0, str(self.iso.home / ".local" / "state" / "tmux-quota" / state_name)))
        for bad in ([], ["bogus"]):
            r = self.run_sh(script, bad)
            self.assertEqual((r.returncode, r.stdout), (1, ""))

    def _assert_setup_contract(
        self,
        script: Path,
        env_var: str,
        default_subpath: Path,
        expected_sl_for,
        preserve_sample: dict,
        foreign_samples: tuple,
        stale_cmd: str,
    ) -> None:
        absent = self.iso.root / f"absent_{script.stem}"
        r_abs = self.run_sh(script, ["setup"], extra_env={env_var: str(absent)})
        self.assertEqual((r_abs.returncode, r_abs.stdout), (0, ""))
        self.assertFalse(absent.exists())

        default_dir = self.iso.home / default_subpath
        self.assertEqual(self.run_sh(script, ["setup"], extra_env={env_var: None}).returncode, 0)
        self.assertFalse(default_dir.exists())
        default_dir.mkdir(parents=True)
        self.assertEqual(self.run_sh(script, ["setup"], extra_env={env_var: None}).returncode, 0)
        self.assertTrue((default_dir / "settings.json").is_file())

        cfg_dir = self.iso.root / f"cfg_{script.stem}"
        cfg_dir.mkdir()
        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        self.assertEqual(self.run_sh(script, ["setup"], extra_env={env_var: str(cfg_dir)}, path=no_py).returncode, 0)
        self.assertFalse((cfg_dir / "settings.json").exists())

        settings = cfg_dir / "settings.json"
        expected_sl = expected_sl_for(script)
        r_new = self.run_sh(script, ["setup"], extra_env={env_var: str(cfg_dir)})
        self.assertEqual((r_new.returncode, r_new.stdout), (0, ""))
        self.assertEqual(settings.stat().st_mode & 0o777, 0o644)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"statusLine": expected_sl})

        ino1 = settings.stat().st_ino
        self.assertEqual(self.run_sh(script, ["setup"], extra_env={env_var: str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino1)

        settings.write_text(json.dumps(preserve_sample) + "\n", encoding="utf-8")
        settings.chmod(0o600)
        self.assertEqual(self.run_sh(script, ["setup"], extra_env={env_var: str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        merged = json.loads(settings.read_text(encoding="utf-8"))
        for k, v in preserve_sample.items():
            self.assertEqual(merged[k], v)
        self.assertEqual(merged["statusLine"], expected_sl)

        for foreign in foreign_samples:
            settings.write_text(json.dumps({"statusLine": foreign}) + "\n", encoding="utf-8")
            self.assertEqual(self.run_sh(script, ["setup"], extra_env={env_var: str(cfg_dir)}).returncode, 0)
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"statusLine": foreign})

        settings.write_text(json.dumps({"statusLine": {"type": "command", "command": stale_cmd, "enabled": False}}) + "\n", encoding="utf-8")
        self.assertEqual(self.run_sh(script, ["setup"], extra_env={env_var: str(cfg_dir)}).returncode, 0)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["statusLine"], expected_sl)

        for raw in ("{broken json", "[1, 2, 3]\n"):
            settings.write_text(raw, encoding="utf-8")
            self.assertEqual(self.run_sh(script, ["setup"], extra_env={env_var: str(cfg_dir)}).returncode, 0)
            self.assertEqual(settings.read_text(encoding="utf-8"), raw)

        # Standalone copy in spaced dir (without scripts/lib/ or TMUX_CONF_DIR)
        spaced_dir = self.iso.root / f"dir with spaces {script.stem}"
        spaced_dir.mkdir()
        spaced_script = spaced_dir / script.name
        shutil.copy2(script, spaced_script)
        spaced_cfg = self.iso.root / f"spaced_{script.stem}"
        spaced_cfg.mkdir()
        self.assertEqual(self.run_sh(spaced_script, ["setup"], extra_env={env_var: str(spaced_cfg)}).returncode, 0)
        sp_data = json.loads((spaced_cfg / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(sp_data["statusLine"]["command"], f"bash {shlex.quote(str(spaced_script))} record")
        self.assertIn("'", sp_data["statusLine"]["command"])

    def _assert_record_preserves_bad_inputs(self, script: Path, state_file: Path, valid_payload: dict, bad_inputs: tuple[str, ...]) -> None:
        orig_text = state_file.read_text(encoding="utf-8")
        orig_ino = state_file.stat().st_ino
        for bad_in in bad_inputs:
            rb = self.run_sh(script, ["record"], stdin=bad_in)
            self.assertEqual((rb.returncode, rb.stdout, rb.stderr), (0, "", ""))
            self.assertEqual(state_file.read_text(encoding="utf-8"), orig_text)

        r_bytes = subprocess.run(
            [BASH, str(script), "record"],
            input=b"\xff\xfe\x80invalid",
            env=self.iso.base_env({"TMUX_PROC_ROOT": self.no_proc}),
            capture_output=True,
            timeout=10.0,
        )
        self.assertEqual((r_bytes.returncode, r_bytes.stdout, r_bytes.stderr), (0, b"", b""))
        self.assertEqual(state_file.stat().st_ino, orig_ino)

        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        self.assertEqual(self.run_sh(script, ["record"], stdin=json.dumps(valid_payload), path=no_py).returncode, 0)
        self.assertEqual(state_file.stat().st_ino, orig_ino)


class TestAgyQuotaHook(_QuotaHookBase):
    iso_prefix = "tmux_agy_quota_"

    def test_state_and_unknown_subcommand(self) -> None:
        self._assert_state_and_bad_subcommands(AGY_QUOTA_SH, "agy.json")

    def test_active_with_snapshot_and_missing_proc_lib(self) -> None:
        snap = ps_snap(
            [
                "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 myagy --flag",
                "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 /usr/local/bin/agy --dangerously-skip-permissions",
                "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 agy",
            ]
        )
        self.assertEqual(self.run_sh(AGY_QUOTA_SH, ["active"], stdin="", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode, 1)
        self.assertEqual(self.run_sh(AGY_QUOTA_SH, ["active"], stdin="\n   \n100\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode, 1)
        self.assertEqual(self.run_sh(AGY_QUOTA_SH, ["active"], stdin="100 /dev/ttys001\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode, 1)
        r_match = self.run_sh(AGY_QUOTA_SH, ["active"], stdin="100 /dev/ttys001\n\n200 /dev/ttys002\n", extra_env={"TMUX_PROC_SNAPSHOT": snap})
        self.assertEqual((r_match.returncode, r_match.stdout), (0, ""))
        self.assertEqual(self.run_sh(AGY_QUOTA_SH, ["active"], stdin="300 /dev/ttys003\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode, 0)
        self.assertEqual(
            self.run_sh(AGY_QUOTA_SH, ["active"], stdin="300 /dev/ttys003\n", extra_env={"TMUX_PROC_SNAPSHOT": snap, "TMUX_CONF_DIR": str(self.iso.root / "missing")}).returncode,
            1,
        )

    def test_setup_lifecycle_merge_idempotency_foreign_malformed_and_spaces(self) -> None:
        self._assert_setup_contract(
            AGY_QUOTA_SH,
            "AGY_CONFIG_DIR",
            Path(".gemini/antigravity-cli"),
            lambda p: {"type": "command", "command": f"bash {shlex.quote(str(p))} record", "enabled": True, "stack_with_default": True, "padding": 0},
            {"colorScheme": "solarized dark", "nested": {"k": 1}},
            ({"type": "command", "command": "custom-bar"}, "legacy-string"),
            "bash /old/agy_quota.sh record",
        )

    def test_record_normalization_edge_cases_and_preservation(self) -> None:
        iso_ts = 1893456000
        payload = {
            "quota": {
                "gemini-wtu-weekly": {"remaining_fraction": 0.8423, "reset_in_seconds": 120, "reset_time": "2030-01-01T00:00:00Z"},
                "gemini-pro-5h": {"remaining_fraction": 1.5, "reset_in_seconds": 0},
                "gemini-flash-24h": {"remaining_fraction": -0.25, "reset_in_seconds": True, "reset_time": "2030-01-01T02:00:00+02:00"},
                "gemini-exp-25-daily": {"remaining_fraction": 0.5, "reset_in_seconds": -5, "reset_time": "2030-01-01T00:00:00Z"},
                "argon-wtu-7d": {"remaining_fraction": 0.4, "reset_time": "not-a-date"},
                "3p-wtu-5h": {"remaining_fraction": 0.3},
                "third-party-weekly": {"remaining_fraction": 0.25},
                "third_party-7d": {"remaining_fraction": 0.2},
                "claude-1h": {"remaining_fraction": 0.6},
                "superlongmodelname-session": {"remaining_fraction": 0.7},
                "---": {"remaining_fraction": 0.9},
                "-7d": {"remaining_fraction": 0.55},
                "gemini-": {"remaining_fraction": 0.45},
                "proto3-zero": {"reset_in_seconds": 300},
                "disabled-frac": {"disabled": True, "remaining_fraction": 0.8},
                "disabled-reset": {"disabled": True, "reset_time": "2030-01-01T00:00:00Z"},
                "disabled-bare": {"disabled": True},
                "amount-only": {"remaining_amount": 100, "reset_in_seconds": 60},
                "bool-only": {"remaining_fraction": True},
                "bool-with-reset": {"remaining_fraction": False, "reset_in_seconds": 90},
                "empty": {},
                "not-a-dict": "ignored",
            }
        }
        before = time.time()
        r = self.run_sh(AGY_QUOTA_SH, ["record"], stdin=json.dumps(payload))
        after = time.time()
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

        state_file = self.iso.state / "tmux-quota" / "agy.json"
        self.assertEqual(state_file.stat().st_mode & 0o777, 0o600)
        data = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(data["label"], "AGY")
        b = data["buckets"]
        for skipped in ("disabled-bare", "amount-only", "bool-only", "empty", "not-a-dict"):
            self.assertNotIn(skipped, b)

        self.assertEqual((b["gemini-wtu-weekly"]["group"], b["gemini-wtu-weekly"]["remaining"]), ("GEM", 84.23))
        self.assertGreaterEqual(b["gemini-wtu-weekly"]["resets_at"], int(before) + 118)
        self.assertLessEqual(b["gemini-wtu-weekly"]["resets_at"], int(after) + 122)
        self.assertEqual((b["gemini-pro-5h"]["group"], b["gemini-pro-5h"]["remaining"]), ("PRO", 100.0))
        self.assertEqual((b["gemini-flash-24h"]["group"], b["gemini-flash-24h"]["remaining"], b["gemini-flash-24h"]["resets_at"]), ("FLASH", 0.0, iso_ts))
        self.assertEqual((b["gemini-exp-25-daily"]["group"], b["gemini-exp-25-daily"]["remaining"], b["gemini-exp-25-daily"]["resets_at"]), ("EXP25", 50.0, iso_ts))
        self.assertEqual(b["argon-wtu-7d"], {"group": "ARG", "remaining": 40.0, "resets_at": None})
        self.assertEqual(b["3p-wtu-5h"]["group"], "3P")
        self.assertEqual(b["third-party-weekly"]["group"], "3P")
        self.assertEqual(b["third_party-7d"]["group"], "3P")
        self.assertEqual(b["claude-1h"]["group"], "CLAUDE")
        self.assertEqual(b["superlongmodelname-session"]["group"], "SUPERL")
        self.assertEqual(b["---"]["group"], "QUOTA")
        self.assertEqual(b["-7d"]["group"], "7D")
        self.assertEqual(b["gemini-"]["group"], "GEMINI")
        self.assertEqual(b["proto3-zero"]["remaining"], 0.0)
        self.assertEqual(b["disabled-frac"]["remaining"], 0.0)
        self.assertEqual(b["disabled-reset"], {"group": "DISABL", "remaining": 0.0, "resets_at": iso_ts})
        self.assertEqual(b["bool-with-reset"]["remaining"], 0.0)

        self._assert_record_preserves_bad_inputs(
            AGY_QUOTA_SH,
            state_file,
            payload,
            ("", "{not json", "[1,2]", '{"other":1}', '{"quota":{}}', '{"quota":{"a":{"remaining_amount":5}}}'),
        )

    def test_e2e_record_to_status_quota_chip(self) -> None:
        payload = {"quota": {"3p-wtu-5h": {"remaining_fraction": 0.42, "reset_in_seconds": 3600}, "gemini-wtu-weekly": {"remaining_fraction": 0.84, "reset_in_seconds": 7200}}}
        self.assertEqual(self.run_sh(AGY_QUOTA_SH, ["record"], stdin=json.dumps(payload)).returncode, 0)
        self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@agent_adapters"], "stdout": f"{AGY_SH}\n", "rc": 0}, {"prefix": ["list-panes"], "stdout": "100 /dev/ttys001\n", "rc": 0}])
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 /usr/local/bin/agy\n", "rc": 0})
        res = self.run_sh(STATUS_QUOTA_SH)
        self.assertEqual(
            res.stdout,
            "#[default]#[#{E:@quota_chip_warn_bg}]#[#{E:@quota_chip_ok_fg}] AGY:"
            "#[#{E:@quota_chip_warn_fg}] 3P 42% #[#{E:@quota_chip_ok_fg}] GEM 84% #[default]\n",
        )


class TestClaudeQuotaHook(_QuotaHookBase):
    iso_prefix = "tmux_claude_quota_"

    def test_state_and_unknown_subcommand(self) -> None:
        self._assert_state_and_bad_subcommands(CLAUDE_QUOTA_SH, "claude.json")

    def test_active_all_four_process_forms_and_false_positive(self) -> None:
        snap = ps_snap(
            [
                "100 1 100 101 ttys001 -zsh", "101 100 101 101 ttys001 /usr/local/bin/claude --dangerously-skip-permissions",
                "200 1 200 201 ttys002 -zsh", "201 200 201 201 ttys002 node /opt/bin/claude",
                "300 1 300 301 ttys003 -zsh", "301 300 301 301 ttys003 /home/u/.local/share/claude/versions/2.1.0",
                "400 1 400 401 ttys004 -zsh", "401 400 401 401 ttys004 node /x/@anthropic-ai/claude-code/cli.js",
                "500 1 500 501 ttys005 -zsh", "501 500 501 501 ttys005 myclaude",
            ]
        )
        for pane_line in ("100 /dev/ttys001\n", "200 /dev/ttys002\n", "300 /dev/ttys003\n", "400 /dev/ttys004\n"):
            r = self.run_sh(CLAUDE_QUOTA_SH, ["active"], stdin=pane_line, extra_env={"TMUX_PROC_SNAPSHOT": snap})
            self.assertEqual((r.returncode, r.stdout), (0, ""), f"expected match for {pane_line!r}")

        self.assertEqual(self.run_sh(CLAUDE_QUOTA_SH, ["active"], stdin="500 /dev/ttys005\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode, 1)
        self.assertEqual(self.run_sh(CLAUDE_QUOTA_SH, ["active"], stdin="\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode, 1)
        self.assertEqual(self.run_sh(CLAUDE_QUOTA_SH, ["active"], stdin="100 /dev/ttys001\n", extra_env={"TMUX_PROC_SNAPSHOT": snap, "TMUX_CONF_DIR": str(self.iso.root / "missing")}).returncode, 1)

    def test_setup_lifecycle_merge_idempotency_foreign_malformed_and_spaces(self) -> None:
        self._assert_setup_contract(
            CLAUDE_QUOTA_SH,
            "CLAUDE_CONFIG_DIR",
            Path(".claude"),
            lambda p: {"type": "command", "command": f"bash {shlex.quote(str(p))} record", "padding": 0},
            {"theme": "dark", "model": "opus"},
            ({"type": "command", "command": "my-cc-status"}, 123),
            "bash /old/claude_quota.sh record",
        )

    def test_record_incremental_merge_precedence_skip_resets_and_errors(self) -> None:
        state_file = self.iso.state / "tmux-quota" / "claude.json"
        iso_ts = 1893456000
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text("{corrupt prior state", encoding="utf-8")

        p1 = {"rate_limits": {"five_hour": {"remaining_percentage": 81.25, "used_percentage": 50, "utilization": 90, "resets_at": 1900000000}, "extra_usage": {"remaining_percentage": 10}, "seven_day_oauth_apps": {"remaining_percentage": 15}}}
        r1 = self.run_sh(CLAUDE_QUOTA_SH, ["record"], stdin=json.dumps(p1))
        self.assertEqual((r1.returncode, r1.stdout, r1.stderr), (0, "", ""))
        self.assertEqual(state_file.stat().st_mode & 0o777, 0o600)
        d1 = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual((d1["label"], set(d1["buckets"].keys())), ("CC", {"five_hour"}))
        self.assertEqual(d1["buckets"]["five_hour"], {"group": "5H", "remaining": 81.25, "resets_at": 1900000000})

        p2 = {
            "rate_limits": {
                "seven_day": {"remaining_percentage": True, "used_percentage": 30, "utilization": 90, "resets_at": 1900000500000},
                "seven_day_sonnet": {"remaining_percentage": None, "used_percentage": False, "utilization": 45.5, "resets_at": "2030-01-01T00:00:00Z"},
                "seven_day_opus": {"remaining_percentage": 140, "resets_at": "2030-01-01T02:00:00+02:00"},
                "seven_day_haiku": {"remaining_percentage": -12, "resets_at": 0},
                "seven_day_custommodel": {"used_percentage": 120, "resets_at": -5},
                "five_hour_burst": {"used_percentage": 10, "resets_at": True},
                "seven_day_": {"remaining_percentage": 50, "resets_at": "bad-iso"},
                "---": {"remaining_percentage": 33},
                "all_bools": {"remaining_percentage": True, "used_percentage": False, "utilization": True},
                "not_a_dict": "skipme",
            }
        }
        self.assertEqual(self.run_sh(CLAUDE_QUOTA_SH, ["record"], stdin=json.dumps(p2)).returncode, 0)
        b = json.loads(state_file.read_text(encoding="utf-8"))["buckets"]
        self.assertEqual(b["five_hour"], {"group": "5H", "remaining": 81.25, "resets_at": 1900000000})
        self.assertEqual(b["seven_day"], {"group": "7D", "remaining": 70.0, "resets_at": 1900000500})
        self.assertEqual(b["seven_day_sonnet"], {"group": "SON", "remaining": 54.5, "resets_at": iso_ts})
        self.assertEqual(b["seven_day_opus"], {"group": "OPUS", "remaining": 100.0, "resets_at": iso_ts})
        self.assertEqual(b["seven_day_haiku"], {"group": "HAIKU", "remaining": 0.0, "resets_at": None})
        self.assertEqual(b["seven_day_custommodel"], {"group": "CUSTOM", "remaining": 0.0, "resets_at": None})
        self.assertEqual(b["five_hour_burst"], {"group": "BURST", "remaining": 90.0, "resets_at": None})
        self.assertEqual(b["seven_day_"], {"group": "SEVEND", "remaining": 50.0, "resets_at": None})
        self.assertEqual(b["---"], {"group": "QUOTA", "remaining": 33.0, "resets_at": None})
        self.assertNotIn("all_bools", b)
        self.assertNotIn("not_a_dict", b)

        self._assert_record_preserves_bad_inputs(
            CLAUDE_QUOTA_SH,
            state_file,
            p1,
            ("", "{broken", "[]", '{"other": 1}', '{"rate_limits": {}}', '{"rate_limits": {"extra_usage": {"remaining_percentage": 50}}}', '{"rate_limits": {"x": {"remaining_percentage": true}}}'),
        )

    def test_e2e_record_to_status_quota_cc_chip(self) -> None:
        payload = {"rate_limits": {"five_hour": {"used_percentage": 80, "resets_at": int(time.time()) + 3600}, "seven_day": {"remaining_percentage": 65, "resets_at": int(time.time()) + 7200}}}
        self.assertEqual(self.run_sh(CLAUDE_QUOTA_SH, ["record"], stdin=json.dumps(payload)).returncode, 0)
        self.iso.add_dispatcher("tmux", rules=[{"exact": ["show", "-gv", "@agent_adapters"], "stdout": f"{CLAUDE_SH}\n", "rc": 0}, {"prefix": ["list-panes"], "stdout": "100 /dev/ttys001\n", "rc": 0}])
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 /usr/local/bin/claude\n", "rc": 0})
        res = self.run_sh(STATUS_QUOTA_SH)
        self.assertEqual(
            res.stdout,
            "#[default]#[#{E:@quota_chip_crit_bg}]#[#{E:@quota_chip_ok_fg}] CC:"
            "#[#{E:@quota_chip_crit_fg}] 5H 20% #[#{E:@quota_chip_ok_fg}] 7D 65% #[default]\n",
        )


if __name__ == "__main__":
    unittest.main()
