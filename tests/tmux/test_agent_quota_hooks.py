"""Unit tests for real agents/agy_quota.sh and agents/claude_quota.sh hooks."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from tests.common import BASH, IsolatedEnv, PYTHON, TMUX_DIR, TMUX_SCRIPTS_DIR

AGY_QUOTA_SH = TMUX_DIR / "agents" / "agy_quota.sh"
CLAUDE_QUOTA_SH = TMUX_DIR / "agents" / "claude_quota.sh"
AGY_SH = TMUX_DIR / "agents" / "agy.sh"
CLAUDE_SH = TMUX_DIR / "agents" / "claude.sh"
STATUS_QUOTA_SH = TMUX_SCRIPTS_DIR / "status_quota.sh"


def _install_bsd_stat_shim_if_linux(iso: IsolatedEnv) -> None:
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


class TestAgyQuotaHook(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_agy_quota_")
        self.addCleanup(self.iso.cleanup)
        _install_bsd_stat_shim_if_linux(self.iso)
        self.no_proc = str(self.iso.root / "no_proc")

    def _run(
        self,
        args: list[str],
        *,
        script: Path = AGY_QUOTA_SH,
        stdin: str = "",
        extra_env: dict[str, str | None] | None = None,
        path: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env: dict[str, str | None] = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(script, args, extra_env=env, path=path, stdin=stdin)

    def test_state_and_unknown_subcommand(self) -> None:
        r_xdg = self._run(["state"])
        self.assertEqual(r_xdg.returncode, 0)
        self.assertEqual(r_xdg.stdout.strip(), str(self.iso.state / "tmux-quota" / "agy.json"))

        r_default = self._run(["state"], extra_env={"XDG_STATE_HOME": None})
        self.assertEqual(r_default.returncode, 0)
        self.assertEqual(
            r_default.stdout.strip(),
            str(self.iso.home / ".local" / "state" / "tmux-quota" / "agy.json"),
        )

        r_bad = self._run(["bogus"])
        self.assertEqual(r_bad.returncode, 1)
        self.assertEqual(r_bad.stdout, "")

        r_empty = self._run([])
        self.assertEqual(r_empty.returncode, 1)
        self.assertEqual(r_empty.stdout, "")

    def test_active_with_snapshot_and_missing_proc_lib(self) -> None:
        snap = "\n".join(
            [
                "100 1 100 101 ttys001 -zsh",
                "101 100 101 101 ttys001 myagy --flag",
                "200 1 200 201 ttys002 -zsh",
                "201 200 201 201 ttys002 /usr/local/bin/agy --dangerously-skip-permissions",
                "300 1 300 301 ttys003 -zsh",
                "301 300 301 301 ttys003 agy",
            ]
        )
        # Blank or incomplete lines -> inactive (rc=1)
        self.assertEqual(self._run(["active"], stdin="", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode, 1)
        self.assertEqual(
            self._run(["active"], stdin="\n   \n100\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode,
            1,
        )
        # False-positive `myagy` -> inactive (rc=1)
        self.assertEqual(
            self._run(["active"], stdin="100 /dev/ttys001\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode,
            1,
        )
        # Matching full path agy after non-matching pane -> active (rc=0, silent)
        r_match = self._run(
            ["active"],
            stdin="100 /dev/ttys001\n\n200 /dev/ttys002\n",
            extra_env={"TMUX_PROC_SNAPSHOT": snap},
        )
        self.assertEqual(r_match.returncode, 0)
        self.assertEqual(r_match.stdout, "")
        # Matching bare agy -> active (rc=0)
        self.assertEqual(
            self._run(["active"], stdin="300 /dev/ttys003\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode,
            0,
        )
        # Missing proc.sh -> rc=1
        self.assertEqual(
            self._run(
                ["active"],
                stdin="300 /dev/ttys003\n",
                extra_env={"TMUX_PROC_SNAPSHOT": snap, "TMUX_CONF_DIR": str(self.iso.root / "missing_conf")},
            ).returncode,
            1,
        )

    def test_setup_lifecycle_merge_idempotency_foreign_malformed_and_spaces(self) -> None:
        # 1. Absent AGY_CONFIG_DIR -> silent no-op, directory not created
        missing_dir = self.iso.root / "absent_agy"
        r_abs = self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(missing_dir)})
        self.assertEqual(r_abs.returncode, 0)
        self.assertEqual(r_abs.stdout, "")
        self.assertFalse(missing_dir.exists())

        # Unset AGY_CONFIG_DIR falls back to $HOME/.gemini/antigravity-cli
        default_dir = self.iso.home / ".gemini" / "antigravity-cli"
        self.assertEqual(self._run(["setup"], extra_env={"AGY_CONFIG_DIR": None}).returncode, 0)
        self.assertFalse(default_dir.exists())
        default_dir.mkdir(parents=True)
        self.assertEqual(self._run(["setup"], extra_env={"AGY_CONFIG_DIR": None}).returncode, 0)
        self.assertTrue((default_dir / "settings.json").is_file())

        # 2. Missing python3 -> silent no-op
        cfg_dir = self.iso.root / "agy_cfg"
        cfg_dir.mkdir()
        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        r_nopy = self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}, path=no_py)
        self.assertEqual(r_nopy.returncode, 0)
        self.assertFalse((cfg_dir / "settings.json").exists())

        # 3. Fresh settings.json created with mode 0644 and exact schema
        settings = cfg_dir / "settings.json"
        r_new = self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)})
        self.assertEqual(r_new.returncode, 0, r_new.stderr)
        self.assertEqual(r_new.stdout, "")
        self.assertEqual(settings.stat().st_mode & 0o777, 0o644)
        self.assertEqual([p.name for p in cfg_dir.iterdir()], ["settings.json"])
        expected_sl = {
            "type": "command",
            "command": f"bash {shlex.quote(str(AGY_QUOTA_SH))} record",
            "enabled": True,
            "stack_with_default": True,
            "padding": 0,
        }
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"statusLine": expected_sl})

        # 4. Idempotency preserves inode
        ino1 = settings.stat().st_ino
        self.assertEqual(self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino1)

        # 5. Merge preserving colorScheme and custom mode 0600
        settings.write_text(json.dumps({"colorScheme": "solarized dark", "nested": {"k": 1}}) + "\n", encoding="utf-8")
        settings.chmod(0o600)
        self.assertEqual(self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        merged = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(merged["colorScheme"], "solarized dark")
        self.assertEqual(merged["nested"], {"k": 1})
        self.assertEqual(merged["statusLine"], expected_sl)

        # 6. Foreign statusLine (dict and non-dict) untouched (preserves inode)
        for foreign in ({"type": "command", "command": "custom-bar"}, "legacy-string"):
            settings.write_text(json.dumps({"statusLine": foreign}) + "\n", encoding="utf-8")
            ino_f = settings.stat().st_ino
            self.assertEqual(self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
            self.assertEqual(settings.stat().st_ino, ino_f)
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"statusLine": foreign})

        # 7. Stale agy_quota.sh entry updated in place
        settings.write_text(
            json.dumps(
                {
                    "colorScheme": "solarized light",
                    "statusLine": {"type": "command", "command": "bash /old/agy_quota.sh record", "enabled": False},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertEqual(self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        updated = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(updated["colorScheme"], "solarized light")
        self.assertEqual(updated["statusLine"], expected_sl)

        # 8. Malformed JSON and JSON array left untouched
        for raw in ("{broken json", "[1, 2, 3]\n"):
            settings.write_text(raw, encoding="utf-8")
            ino_bad = settings.stat().st_ino
            self.assertEqual(self._run(["setup"], extra_env={"AGY_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
            self.assertEqual(settings.stat().st_ino, ino_bad)
            self.assertEqual(settings.read_text(encoding="utf-8"), raw)

        # 9. Script path with spaces uses shlex.quote
        spaced_dir = self.iso.root / "dir with spaces"
        spaced_dir.mkdir()
        spaced_script = spaced_dir / "agy_quota.sh"
        shutil.copy2(AGY_QUOTA_SH, spaced_script)
        spaced_cfg = self.iso.root / "spaced_cfg"
        spaced_cfg.mkdir()
        r_sp = self._run(["setup"], script=spaced_script, extra_env={"AGY_CONFIG_DIR": str(spaced_cfg)})
        self.assertEqual(r_sp.returncode, 0, r_sp.stderr)
        sp_data = json.loads((spaced_cfg / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(sp_data["statusLine"]["command"], f"bash {shlex.quote(str(spaced_script))} record")
        self.assertIn("'", sp_data["statusLine"]["command"])

    def test_record_normalization_edge_cases_and_preservation(self) -> None:
        iso_ts = 1893456000  # 2030-01-01T00:00:00Z
        payload = {
            "quota": {
                # Suffixes, gemini- prefix, aliases, alnum cleanup, truncation, QUOTA fallback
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
                # Proto3 omitted remaining_fraction + resets_at -> 0.0
                "proto3-zero": {"reset_in_seconds": 300},
                # disabled:true with fraction or reset -> 0.0; bare disabled -> skipped
                "disabled-frac": {"disabled": True, "remaining_fraction": 0.8},
                "disabled-reset": {"disabled": True, "reset_time": "2030-01-01T00:00:00Z"},
                "disabled-bare": {"disabled": True},
                # remaining_amount without fraction -> skipped
                "amount-only": {"remaining_amount": 100, "reset_in_seconds": 60},
                # bool rejection on remaining_fraction
                "bool-only": {"remaining_fraction": True},
                "bool-with-reset": {"remaining_fraction": False, "reset_in_seconds": 90},
                # empty / non-dict entries skipped
                "empty": {},
                "not-a-dict": "ignored",
            }
        }
        before = time.time()
        r = self._run(["record"], stdin=json.dumps(payload))
        after = time.time()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")

        state_file = self.iso.state / "tmux-quota" / "agy.json"
        self.assertTrue(state_file.is_file())
        self.assertEqual(state_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in state_file.parent.iterdir()], ["agy.json"])

        data = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(data["label"], "AGY")
        self.assertGreaterEqual(data["updated_at"], int(before) - 1)
        self.assertLessEqual(data["updated_at"], int(after) + 1)

        b = data["buckets"]
        # Skipped keys absent
        for skipped in ("disabled-bare", "amount-only", "bool-only", "empty", "not-a-dict"):
            self.assertNotIn(skipped, b)

        # Group names & values
        self.assertEqual(b["gemini-wtu-weekly"]["group"], "GEM")
        self.assertEqual(b["gemini-wtu-weekly"]["remaining"], 84.23)
        # reset_in_seconds=120 wins over reset_time=2030
        self.assertGreaterEqual(b["gemini-wtu-weekly"]["resets_at"], int(before) + 118)
        self.assertLessEqual(b["gemini-wtu-weekly"]["resets_at"], int(after) + 122)

        self.assertEqual(b["gemini-pro-5h"]["group"], "PRO")
        self.assertEqual(b["gemini-pro-5h"]["remaining"], 100.0)
        self.assertGreaterEqual(b["gemini-pro-5h"]["resets_at"], int(before) - 1)
        self.assertLessEqual(b["gemini-pro-5h"]["resets_at"], int(after) + 1)

        self.assertEqual(b["gemini-flash-24h"]["group"], "FLASH")
        self.assertEqual(b["gemini-flash-24h"]["remaining"], 0.0)
        self.assertEqual(b["gemini-flash-24h"]["resets_at"], iso_ts)

        self.assertEqual(b["gemini-exp-25-daily"]["group"], "EXP25")
        self.assertEqual(b["gemini-exp-25-daily"]["remaining"], 50.0)
        self.assertEqual(b["gemini-exp-25-daily"]["resets_at"], iso_ts)

        self.assertEqual(b["argon-wtu-7d"], {"group": "ARG", "remaining": 40.0, "resets_at": None})
        self.assertEqual(b["3p-wtu-5h"]["group"], "3P")
        self.assertEqual(b["third-party-weekly"]["group"], "3P")
        self.assertEqual(b["third_party-7d"]["group"], "3P")
        self.assertEqual(b["claude-1h"]["group"], "CLAUDE")
        self.assertEqual(b["superlongmodelname-session"]["group"], "SUPERL")
        self.assertEqual(b["---"]["group"], "QUOTA")
        self.assertEqual(b["-7d"]["group"], "7D")
        self.assertEqual(b["gemini-"]["group"], "GEMINI")

        # Proto3 zero & disabled & bool-with-reset
        self.assertEqual(b["proto3-zero"]["remaining"], 0.0)
        self.assertGreaterEqual(b["proto3-zero"]["resets_at"], int(before) + 298)
        self.assertEqual(b["disabled-frac"]["remaining"], 0.0)
        self.assertEqual(b["disabled-reset"], {"group": "DISABL", "remaining": 0.0, "resets_at": iso_ts})
        self.assertEqual(b["bool-with-reset"]["remaining"], 0.0)
        self.assertGreaterEqual(b["bool-with-reset"]["resets_at"], int(before) + 88)

        # Bad/empty/non-dict/all-skipped/non-UTF-8 inputs preserve existing agy.json (content & inode)
        orig_text = state_file.read_text(encoding="utf-8")
        orig_ino = state_file.stat().st_ino
        for bad_in in ("", "{not json", "[1,2]", '{"other":1}', '{"quota":{}}', '{"quota":{"a":{"remaining_amount":5}}}'):
            rb = self._run(["record"], stdin=bad_in)
            self.assertEqual(rb.returncode, 0)
            self.assertEqual(rb.stdout, "")
            self.assertEqual(rb.stderr, "")
            self.assertEqual(state_file.stat().st_ino, orig_ino)
            self.assertEqual(state_file.read_text(encoding="utf-8"), orig_text)

        # Non-UTF-8 raw bytes
        r_bytes = subprocess.run(
            [BASH, str(AGY_QUOTA_SH), "record"],
            input=b"\xff\xfe\x80invalid",
            env=self.iso.base_env({"TMUX_PROC_ROOT": self.no_proc}),
            capture_output=True,
            timeout=10.0,
        )
        self.assertEqual(r_bytes.returncode, 0)
        self.assertEqual(r_bytes.stdout, b"")
        self.assertEqual(r_bytes.stderr, b"")
        self.assertEqual(state_file.stat().st_ino, orig_ino)

        # Missing python3 -> silent rc=0, preserves file
        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        r_nopy = self._run(["record"], stdin=json.dumps(payload), path=no_py)
        self.assertEqual(r_nopy.returncode, 0)
        self.assertEqual(state_file.stat().st_ino, orig_ino)

    def test_e2e_record_to_status_quota_chip(self) -> None:
        payload = {
            "quota": {
                "3p-wtu-5h": {"remaining_fraction": 0.42, "reset_in_seconds": 3600},
                "gemini-wtu-weekly": {"remaining_fraction": 0.84, "reset_in_seconds": 7200},
            }
        }
        r_rec = self._run(["record"], stdin=json.dumps(payload))
        self.assertEqual(r_rec.returncode, 0)

        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@agent_adapters"], "stdout": f"{AGY_SH}\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "100 /dev/ttys001\n", "rc": 0},
            ],
        )
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 /usr/local/bin/agy\n",
                "rc": 0,
            },
        )
        res = self.iso.run_bash(STATUS_QUOTA_SH, extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            res.stdout,
            "#[default]#[bg=#805314,fg=#f5f2eb] AGY:#[fg=#ffd66b] 3P 42% #[fg=#f5f2eb] GEM 84% #[default]\n",
        )


class TestClaudeQuotaHook(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_claude_quota_")
        self.addCleanup(self.iso.cleanup)
        _install_bsd_stat_shim_if_linux(self.iso)
        self.no_proc = str(self.iso.root / "no_proc")

    def _run(
        self,
        args: list[str],
        *,
        script: Path = CLAUDE_QUOTA_SH,
        stdin: str = "",
        extra_env: dict[str, str | None] | None = None,
        path: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env: dict[str, str | None] = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(script, args, extra_env=env, path=path, stdin=stdin)

    def test_state_and_unknown_subcommand(self) -> None:
        r_xdg = self._run(["state"])
        self.assertEqual(r_xdg.returncode, 0)
        self.assertEqual(r_xdg.stdout.strip(), str(self.iso.state / "tmux-quota" / "claude.json"))

        r_default = self._run(["state"], extra_env={"XDG_STATE_HOME": None})
        self.assertEqual(r_default.returncode, 0)
        self.assertEqual(
            r_default.stdout.strip(),
            str(self.iso.home / ".local" / "state" / "tmux-quota" / "claude.json"),
        )

        self.assertEqual(self._run(["unknown"]).returncode, 1)
        self.assertEqual(self._run([]).returncode, 1)

    def test_active_all_four_process_forms_and_false_positive(self) -> None:
        snap = "\n".join(
            [
                "100 1 100 101 ttys001 -zsh",
                "101 100 101 101 ttys001 /usr/local/bin/claude --dangerously-skip-permissions",
                "200 1 200 201 ttys002 -zsh",
                "201 200 201 201 ttys002 node /opt/bin/claude",
                "300 1 300 301 ttys003 -zsh",
                "301 300 301 301 ttys003 /home/u/.local/share/claude/versions/2.1.0",
                "400 1 400 401 ttys004 -zsh",
                "401 400 401 401 ttys004 node /x/@anthropic-ai/claude-code/cli.js",
                "500 1 500 501 ttys005 -zsh",
                "501 500 501 501 ttys005 myclaude",
            ]
        )
        for pane_line in (
            "100 /dev/ttys001\n",
            "200 /dev/ttys002\n",
            "300 /dev/ttys003\n",
            "400 /dev/ttys004\n",
        ):
            r = self._run(["active"], stdin=pane_line, extra_env={"TMUX_PROC_SNAPSHOT": snap})
            self.assertEqual(r.returncode, 0, f"expected match for {pane_line!r}")
            self.assertEqual(r.stdout, "")

        # False-positive `myclaude` and blank stdin must not match
        self.assertEqual(
            self._run(["active"], stdin="500 /dev/ttys005\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode,
            1,
        )
        self.assertEqual(self._run(["active"], stdin="\n", extra_env={"TMUX_PROC_SNAPSHOT": snap}).returncode, 1)
        # Missing proc.sh -> rc=1
        self.assertEqual(
            self._run(
                ["active"],
                stdin="100 /dev/ttys001\n",
                extra_env={"TMUX_PROC_SNAPSHOT": snap, "TMUX_CONF_DIR": str(self.iso.root / "missing_conf")},
            ).returncode,
            1,
        )

    def test_setup_lifecycle_merge_idempotency_foreign_malformed_and_spaces(self) -> None:
        # Absent CLAUDE_CONFIG_DIR -> silent no-op
        absent = self.iso.root / "absent_claude"
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(absent)}).returncode, 0)
        self.assertFalse(absent.exists())

        # Unset CLAUDE_CONFIG_DIR falls back to $HOME/.claude
        default_dir = self.iso.home / ".claude"
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": None}).returncode, 0)
        self.assertFalse(default_dir.exists())
        default_dir.mkdir(parents=True)
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": None}).returncode, 0)
        self.assertTrue((default_dir / "settings.json").is_file())

        # Missing python3 -> silent no-op
        cfg_dir = self.iso.root / "claude_cfg"
        cfg_dir.mkdir()
        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        self.assertEqual(
            self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}, path=no_py).returncode,
            0,
        )
        self.assertFalse((cfg_dir / "settings.json").exists())

        # New settings.json with desired schema and mode 0644
        settings = cfg_dir / "settings.json"
        r_new = self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)})
        self.assertEqual(r_new.returncode, 0)
        self.assertEqual(r_new.stdout, "")
        self.assertEqual(settings.stat().st_mode & 0o777, 0o644)
        self.assertEqual([p.name for p in cfg_dir.iterdir()], ["settings.json"])
        expected_sl = {
            "type": "command",
            "command": f"bash {shlex.quote(str(CLAUDE_QUOTA_SH))} record",
            "padding": 0,
        }
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"statusLine": expected_sl})

        # Idempotency preserves inode
        ino1 = settings.stat().st_ino
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_ino, ino1)

        # Merge preserving existing keys & mode 0600
        settings.write_text(json.dumps({"theme": "dark", "model": "opus"}) + "\n", encoding="utf-8")
        settings.chmod(0o600)
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)
        merged = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(merged["theme"], "dark")
        self.assertEqual(merged["model"], "opus")
        self.assertEqual(merged["statusLine"], expected_sl)

        # Foreign statusLine (dict and non-dict) not clobbered
        for foreign in ({"type": "command", "command": "my-cc-status"}, 123):
            settings.write_text(json.dumps({"statusLine": foreign}) + "\n", encoding="utf-8")
            ino_f = settings.stat().st_ino
            self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
            self.assertEqual(settings.stat().st_ino, ino_f)
            self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"statusLine": foreign})

        # Stale claude_quota.sh entry updated
        settings.write_text(
            json.dumps({"statusLine": {"type": "command", "command": "bash /old/claude_quota.sh record"}}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"statusLine": expected_sl})

        # Malformed JSON & JSON array untouched
        for raw in ("{corrupt", "[]\n"):
            settings.write_text(raw, encoding="utf-8")
            ino_bad = settings.stat().st_ino
            self.assertEqual(self._run(["setup"], extra_env={"CLAUDE_CONFIG_DIR": str(cfg_dir)}).returncode, 0)
            self.assertEqual(settings.stat().st_ino, ino_bad)
            self.assertEqual(settings.read_text(encoding="utf-8"), raw)

        # Path with spaces uses shlex.quote
        spaced_dir = self.iso.root / "cc with spaces"
        spaced_dir.mkdir()
        spaced_script = spaced_dir / "claude_quota.sh"
        shutil.copy2(CLAUDE_QUOTA_SH, spaced_script)
        spaced_cfg = self.iso.root / "spaced_cc_cfg"
        spaced_cfg.mkdir()
        self.assertEqual(
            self._run(["setup"], script=spaced_script, extra_env={"CLAUDE_CONFIG_DIR": str(spaced_cfg)}).returncode,
            0,
        )
        sp_data = json.loads((spaced_cfg / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(sp_data["statusLine"]["command"], f"bash {shlex.quote(str(spaced_script))} record")

    def test_record_incremental_merge_precedence_skip_resets_and_errors(self) -> None:
        state_file = self.iso.state / "tmux-quota" / "claude.json"
        iso_ts = 1893456000  # 2030-01-01T00:00:00Z

        # 1. Corrupt prior claude.json recovery
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text("{corrupt prior state", encoding="utf-8")

        p1 = {
            "rate_limits": {
                "five_hour": {"remaining_percentage": 81.25, "used_percentage": 50, "utilization": 90, "resets_at": 1900000000},
                "extra_usage": {"remaining_percentage": 10},
                "seven_day_oauth_apps": {"remaining_percentage": 15},
            }
        }
        r1 = self._run(["record"], stdin=json.dumps(p1))
        self.assertEqual(r1.returncode, 0)
        self.assertEqual(r1.stdout, "")
        self.assertEqual(r1.stderr, "")
        self.assertEqual(state_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in state_file.parent.iterdir()], ["claude.json"])

        d1 = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(d1["label"], "CC")
        self.assertEqual(set(d1["buckets"].keys()), {"five_hour"})
        self.assertEqual(d1["buckets"]["five_hour"], {"group": "5H", "remaining": 81.25, "resets_at": 1900000000})

        # 2. Second sequential record merges while retaining five_hour; tests precedence, bool rejection,
        #    clamping, epoch ms, ISO-8601 Z/offset, aliases, prefixes, and QUOTA fallback.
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
        r2 = self._run(["record"], stdin=json.dumps(p2))
        self.assertEqual(r2.returncode, 0)
        d2 = json.loads(state_file.read_text(encoding="utf-8"))
        b = d2["buckets"]
        # Prior bucket retained!
        self.assertEqual(b["five_hour"], {"group": "5H", "remaining": 81.25, "resets_at": 1900000000})
        # New buckets normalized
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

        # 3. updated==False and malformed/empty/non-UTF-8 inputs preserve existing claude.json (content & inode)
        orig_text = state_file.read_text(encoding="utf-8")
        orig_ino = state_file.stat().st_ino
        for bad_in in (
            "",
            "{broken",
            "[]",
            '{"other": 1}',
            '{"rate_limits": {}}',
            '{"rate_limits": {"extra_usage": {"remaining_percentage": 50}, "seven_day_oauth_apps": {"remaining_percentage": 50}}}',
            '{"rate_limits": {"x": {"remaining_percentage": true}}}',
        ):
            rb = self._run(["record"], stdin=bad_in)
            self.assertEqual(rb.returncode, 0)
            self.assertEqual(rb.stdout, "")
            self.assertEqual(rb.stderr, "")
            self.assertEqual(state_file.stat().st_ino, orig_ino)
            self.assertEqual(state_file.read_text(encoding="utf-8"), orig_text)

        r_bytes = subprocess.run(
            [BASH, str(CLAUDE_QUOTA_SH), "record"],
            input=b"\xff\xfe\x00",
            env=self.iso.base_env({"TMUX_PROC_ROOT": self.no_proc}),
            capture_output=True,
            timeout=10.0,
        )
        self.assertEqual(r_bytes.returncode, 0)
        self.assertEqual(r_bytes.stdout, b"")
        self.assertEqual(state_file.stat().st_ino, orig_ino)

        no_py = self.iso.make_restricted_path(exclude={"python3"}, prepend_shims=False)
        self.assertEqual(self._run(["record"], stdin=json.dumps(p1), path=no_py).returncode, 0)
        self.assertEqual(state_file.stat().st_ino, orig_ino)

    def test_e2e_record_to_status_quota_cc_chip(self) -> None:
        payload = {
            "rate_limits": {
                "five_hour": {"used_percentage": 80, "resets_at": int(time.time()) + 3600},
                "seven_day": {"remaining_percentage": 65, "resets_at": int(time.time()) + 7200},
            }
        }
        self.assertEqual(self._run(["record"], stdin=json.dumps(payload)).returncode, 0)

        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@agent_adapters"], "stdout": f"{CLAUDE_SH}\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "100 /dev/ttys001\n", "rc": 0},
            ],
        )
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "100 1 100 101 ttys001 -zsh\n101 100 101 101 ttys001 /usr/local/bin/claude\n",
                "rc": 0,
            },
        )
        res = self.iso.run_bash(STATUS_QUOTA_SH, extra_env={"TMUX_PROC_ROOT": self.no_proc})
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(
            res.stdout,
            "#[default]#[bg=#751f2b,fg=#f5f2eb] CC:#[fg=#ffa39e] 5H 20% #[fg=#f5f2eb] 7D 65% #[default]\n",
        )


if __name__ == "__main__":
    unittest.main()
