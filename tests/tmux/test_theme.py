"""Unit tests for theme_ping.sh, theme_listeners.sh, and theme_osc11.sh."""

from __future__ import annotations

import os
import stat
import unittest
from pathlib import Path

from tests.common import IsolatedEnv, TMUX_DIR, TMUX_SCRIPTS_DIR, wait_for
from tests.tmux.helpers import reap_pids_from_file

THEME_PING_SH = TMUX_SCRIPTS_DIR / "theme_ping.sh"
THEME_LISTENERS_SH = TMUX_SCRIPTS_DIR / "theme_listeners.sh"
THEME_OSC11_SH = TMUX_SCRIPTS_DIR / "theme_osc11.sh"


class TestThemePingAndListeners(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_theme_")
        self.addCleanup(self.iso.cleanup)
        self.pid_file = self.iso.root / "listener.pids"
        self.addCleanup(reap_pids_from_file, self.pid_file)

    def _mock_tmux(
        self,
        *,
        adapters: str = "",
        listeners: str = "",
        clients: str = "",
    ) -> None:
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@agent_adapters"], "stdout": adapters + ("\n" if adapters else ""), "rc": 0},
                {"exact": ["show", "-gv", "@theme_listeners"], "stdout": listeners + ("\n" if listeners else ""), "rc": 0},
                {"prefix": ["list-clients"], "stdout": clients, "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )

    def _make_recording_listener(self, path: Path, out_file: Path) -> Path:
        path.write_text(
            f"""#!/usr/bin/env bash
echo $$ >> "{self.pid_file}"
printf '%s|%s\\n' "$1" "$TMUX_CONF_DIR" >> "{out_file}"
""",
            encoding="utf-8",
        )
        path.chmod(0o755)
        return path

    def test_theme_ping_valid_invalid_and_write_failure(self) -> None:
        log = self.iso.root / "ping_listener.log"
        listener = self._make_recording_listener(self.iso.root / "l.sh", log)
        self._mock_tmux(listeners=str(listener))

        # Invalid arguments exit 1 without touching state or running listeners
        for bad in ([], [""], ["LIGHT"], ["auto"], ["dark "]):
            with self.subTest(bad=bad):
                r = self.iso.run_bash(THEME_PING_SH, bad)
                self.assertEqual(r.returncode, 1)
                self.assertFalse((self.iso.state / "tmux-theme").exists())
                self.assertFalse(log.exists())

        # Valid light & dark write atomic tmux-theme (0644) and dispatch theme_listeners.sh
        for mode in ("light", "dark"):
            r = self.iso.run_bash(THEME_PING_SH, [mode])
            self.assertEqual(r.returncode, 0, r.stderr)
            state_file = self.iso.state / "tmux-theme"
            self.assertEqual(state_file.read_text(encoding="utf-8"), f"{mode}\n")
            self.assertEqual(state_file.stat().st_mode & 0o777, 0o644)
        self.assertTrue(wait_for(lambda: log.exists() and len(log.read_text().splitlines()) >= 2, timeout=3.0))

        # Write failure exits 1 and skips listeners
        blocker = self.iso.root / "not_a_dir"
        blocker.write_text("x", encoding="utf-8")
        r_fail = self.iso.run_bash(THEME_PING_SH, ["light"], extra_env={"XDG_STATE_HOME": str(blocker)})
        self.assertEqual(r_fail.returncode, 1)

    def test_theme_listeners_precedence_and_no_newline_state_file(self) -> None:
        # 1. Explicit arg beats everything and skips tmux list-clients
        self._mock_tmux(clients="dark\n")
        (self.iso.state / "theme").write_text("solarized-dark\n", encoding="utf-8")
        r_exp = self.iso.run_bash(THEME_LISTENERS_SH, ["light"])
        self.assertEqual(r_exp.returncode, 0)
        self.assertEqual((self.iso.state / "tmux-locks" / "desired-theme").read_text(encoding="utf-8").strip(), "light")
        self.assertFalse(any(c["argv"][0] == "list-clients" for c in self.iso.read_calls("tmux")))

        # Invalid explicit arg -> exit 1
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["invalid"]).returncode, 1)

        # 2. $state/theme WITHOUT trailing newline still resolves (regression check for our fix!)
        (self.iso.state / "theme").write_text("solarized-light", encoding="utf-8")
        self._mock_tmux(clients="dark\n")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual((self.iso.state / "tmux-locks" / "desired-theme").read_text(encoding="utf-8").strip(), "light")

        # 3. Missing/empty $state/theme -> first valid client_theme wins
        (self.iso.state / "theme").write_text("", encoding="utf-8")
        (self.iso.state / "tmux-theme").write_text("dark\n", encoding="utf-8")
        self._mock_tmux(clients="unknown\nlight\ndark\n")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual((self.iso.state / "tmux-locks" / "desired-theme").read_text(encoding="utf-8").strip(), "light")

        # 4. No valid client_theme -> $state/tmux-theme wins
        self._mock_tmux(clients="unknown\n")
        (self.iso.state / "tmux-theme").write_text("light", encoding="utf-8")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual((self.iso.state / "tmux-locks" / "desired-theme").read_text(encoding="utf-8").strip(), "light")

        # 5. Everything absent -> falls back to dark
        (self.iso.state / "theme").unlink()
        (self.iso.state / "tmux-theme").unlink()
        self._mock_tmux(clients="")
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH).returncode, 0)
        self.assertEqual((self.iso.state / "tmux-locks" / "desired-theme").read_text(encoding="utf-8").strip(), "dark")

    def test_theme_listeners_discovery_dedup_and_env(self) -> None:
        log = self.iso.root / "disc.log"
        ad1 = self.iso.root / "alpha.sh"
        ad1.write_text("", encoding="utf-8")
        th1 = self._make_recording_listener(self.iso.root / "alpha_theme.sh", log)

        # Adapter without _theme.sh -> ignored
        ad_no_th = self.iso.root / "plain.sh"
        ad_no_th.write_text("", encoding="utf-8")

        # Extra listener + unreadable listener
        extra = self._make_recording_listener(self.iso.root / "extra.sh", log)
        unreadable = self._make_recording_listener(self.iso.root / "secret.sh", log)
        unreadable.chmod(0o000)
        self.addCleanup(lambda: unreadable.chmod(0o644) if unreadable.exists() else None)

        # Duplicate ad1 in @agent_adapters AND th1 repeated in @theme_listeners -> runs ONLY ONCE!
        self._mock_tmux(
            adapters=f"{ad1} {ad1} {ad_no_th}",
            listeners=f"{th1} {extra} {extra} {unreadable}",
        )
        res = self.iso.run_bash(THEME_LISTENERS_SH, ["light"])
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "")
        self.assertTrue(wait_for(lambda: log.exists() and len(log.read_text().splitlines()) == 2, timeout=3.0))
        # Give a tiny beat to ensure no 3rd duplicate invocation slipped through
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2, f"Expected deduplicated 2 runs, got: {lines}")
        for ln in lines:
            self.assertEqual(ln, f"light|{TMUX_DIR}")

    def test_theme_listeners_latest_wins_serialization_and_parallel_distinct(self) -> None:
        entered1 = self.iso.root / "entered1"
        release1 = self.iso.root / "release1"
        guard = self.iso.root / "active.guard"
        overlap = self.iso.root / "overlap.err"
        results = self.iso.root / "results.log"

        gated = self.iso.root / "gated_theme.sh"
        gated.write_text(
            f"""#!/usr/bin/env bash
echo $$ >> "{self.pid_file}"
if ! mkdir "{guard}" 2>/dev/null; then
  echo OVERLAP >> "{overlap}"
  exit 1
fi
if [[ ! -e "{entered1}" ]]; then
  touch "{entered1}"
  for _ in $(seq 1 300); do [[ -e "{release1}" ]] && break; sleep 0.01; done
fi
echo "$1" >> "{results}"
rmdir "{guard}"
""",
            encoding="utf-8",
        )
        gated.chmod(0o755)

        self._mock_tmux(listeners=str(gated))
        # Call 1 acquires lock with light and pauses at gate (returns immediately because detached!)
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["light"]).returncode, 0)
        self.assertTrue(wait_for(entered1.exists, timeout=3.0))

        # Rapid switches while Call 1 holds lock -> desired-theme ends up "dark"
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["dark"]).returncode, 0)
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["light"]).returncode, 0)
        self.assertEqual(self.iso.run_bash(THEME_LISTENERS_SH, ["dark"]).returncode, 0)

        release1.touch()
        self.assertTrue(wait_for(lambda: results.exists() and len(results.read_text().splitlines()) == 4, timeout=5.0))
        self.assertFalse(overlap.exists(), "Same listener overlapped!")
        runs = results.read_text(encoding="utf-8").splitlines()
        self.assertEqual(runs[0], "light")
        # Every queued waiter reads latest desired-theme ("dark") inside the lock
        self.assertEqual(runs[1:], ["dark", "dark", "dark"])


class TestThemeOsc11(unittest.TestCase):
    def setUp(self) -> None:
        self.iso = IsolatedEnv(prefix="tmux_osc11_")
        self.addCleanup(self.iso.cleanup)
        self.no_proc = str(self.iso.root / "no_proc")

    def _run(self, args: list[str], extra_env: dict[str, str | None] | None = None):
        env = {"TMUX_PROC_ROOT": self.no_proc}
        if extra_env:
            env.update(extra_env)
        return self.iso.run_bash(THEME_OSC11_SH, args, extra_env=env)

    def test_validation_errors(self) -> None:
        ad = self.iso.root / "claude.sh"
        ad.write_text("", encoding="utf-8")
        unreadable = self.iso.root / "unreadable.sh"
        unreadable.write_text("", encoding="utf-8")
        unreadable.chmod(0o000)
        self.addCleanup(lambda: unreadable.chmod(0o644) if unreadable.exists() else None)

        self.iso.add_dispatcher("tmux", default={"stdout": "#fdf6e3\n", "rc": 0})
        for bad_args in (
            [],
            ["blue", str(ad)],
            ["DARK", str(ad)],
            ["light", str(self.iso.root / "missing.sh")],
            ["light", str(unreadable)],
        ):
            with self.subTest(bad_args=bad_args):
                self.assertEqual(self._run(bad_args).returncode, 1)

        # Malformed hex colors in @theme_bg_light
        for bad_color in ("", "#fff", "fdf6e3", "#gggggg", "#fdf6e300"):
            with self.subTest(bad_color=bad_color):
                self.iso.add_dispatcher(
                    "tmux",
                    rules=[{"exact": ["show", "-gv", "@theme_bg_light"], "stdout": bad_color + "\n", "rc": 0}],
                )
                self.assertEqual(self._run(["light", str(ad)]).returncode, 1)

    def test_osc11_hex_encoding_copy_mode_guard_and_builtin_fast_path(self) -> None:
        sentinel = self.iso.root / "adapter_exec_sentinel"
        claude_ad = self.iso.root / "claude.sh"
        claude_ad.write_text(f"#!/usr/bin/env bash\ntouch '{sentinel}'\n", encoding="utf-8")
        claude_ad.chmod(0o755)

        # 1. All panes in copy-mode (in_mode=1) -> 0 ps calls, 0 send-keys
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@theme_bg_light"], "stdout": "#fdf6e3\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "%1 100 /dev/ttys001 1\n%2 200 /dev/ttys002 1\n", "rc": 0},
            ],
        )
        self.iso.add_dispatcher("ps", default={"stdout": "", "rc": 0})
        self.assertEqual(self._run(["light", str(claude_ad)]).returncode, 0)
        self.assertEqual(self.iso.read_calls("ps"), [])
        self.assertFalse(any(c["argv"][0] == "if-shell" for c in self.iso.read_calls("tmux")))

        # 2. Mixed panes: %1 matches claude, %2 in_mode=1 skipped, %3 matches node claude, %4 is false-positive myclaude
        self.iso.clear_calls()
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@theme_bg_light"], "stdout": "#AbCdEf\n", "rc": 0},
                {
                    "prefix": ["list-panes"],
                    "stdout": "\n".join(
                        [
                            "%1 100 /dev/ttys001 0",
                            "%2 200 /dev/ttys002 1",
                            "%3 300 /dev/ttys003 0",
                            "%4 400 /dev/ttys004 0",
                        ]
                    )
                    + "\n",
                    "rc": 0,
                },
            ],
            default={"stdout": "", "rc": 0},
        )
        self.iso.add_dispatcher(
            "ps",
            default={
                "stdout": "\n".join(
                    [
                        "100 1 100 101 ttys001 -zsh",
                        "101 100 101 101 ttys001 /usr/local/bin/claude --flag",
                        "300 1 300 301 ttys003 -zsh",
                        "301 300 301 301 ttys003 node /x/@anthropic-ai/claude-code/cli.js",
                        "400 1 400 401 ttys004 -zsh",
                        "401 400 401 401 ttys004 myclaude",
                    ]
                )
                + "\n",
                "rc": 0,
            },
        )
        res = self._run(["light", str(claude_ad)])
        self.assertEqual(res.returncode, 0, res.stderr)
        # Built-in fast path must NOT execute claude.sh itself!
        self.assertFalse(sentinel.exists())

        # Snapshot excluded ttys002 (pane_in_mode=1)
        ps_calls = self.iso.read_calls("ps")
        self.assertEqual(len(ps_calls), 1)
        self.assertIn("ttys001,ttys003,ttys004", ps_calls[0]["argv"])

        # Verify exact single batched tmux call + exact 25-byte OSC 11 payload + TOCTOU if-shell guard
        expected_bytes = b"\x1b]11;rgb:AbAb/CdCd/EfEf\x1b\\"
        expected_hex = " ".join(f"{b:02x}" for b in expected_bytes)
        send_calls = [c for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "if-shell"]
        self.assertEqual(len(send_calls), 1)
        self.assertEqual(
            send_calls[0]["argv"],
            [
                "if-shell", "-t", "%1", "-F", "#{!:#{pane_in_mode}}", f"send-keys -t '%1' -H {expected_hex}",
                ";",
                "if-shell", "-t", "%3", "-F", "#{!:#{pane_in_mode}}", f"send-keys -t '%3' -H {expected_hex}",
            ],
        )

    def test_custom_adapter_parallel_dispatch_and_env(self) -> None:
        env_log = self.iso.root / "custom_env.log"
        custom = self.iso.root / "custom_agent.sh"
        custom.write_text(
            f"""#!/usr/bin/env bash
printf '%s|%s|%s|%s|%s\\n' "$1" "$2" "$3" "$TMUX_CONF_DIR" "${{TMUX_PROC_SNAPSHOT:+SNAP}}" >> "{env_log}"
[[ $1 == 100 ]] && echo "[Custom]"
""",
            encoding="utf-8",
        )
        custom.chmod(0o755)
        self.iso.add_dispatcher(
            "tmux",
            rules=[
                {"exact": ["show", "-gv", "@theme_bg_dark"], "stdout": "#002b36\n", "rc": 0},
                {"prefix": ["list-panes"], "stdout": "%1 100 /dev/ttys001 0\n%2 200 /dev/ttys002 0\n", "rc": 0},
            ],
            default={"stdout": "", "rc": 0},
        )
        self.iso.add_dispatcher("ps", default={"stdout": "100 1 100 100 ttys001 custom\n", "rc": 0})
        res = self._run(["dark", str(custom)], extra_env={"TMUX_CONF_DIR": "/custom/conf"})
        self.assertEqual(res.returncode, 0, res.stderr)

        logged = env_log.read_text(encoding="utf-8")
        self.assertIn("100|/dev/ttys001|50|/custom/conf|SNAP", logged)
        self.assertIn("200|/dev/ttys002|50|/custom/conf|SNAP", logged)

        expected_hex = " ".join(f"{b:02x}" for b in b"\x1b]11;rgb:0000/2b2b/3636\x1b\\")
        send_calls = [c for c in self.iso.read_calls("tmux") if c["argv"] and c["argv"][0] == "if-shell"]
        self.assertEqual(len(send_calls), 1)
        self.assertEqual(
            send_calls[0]["argv"],
            ["if-shell", "-t", "%1", "-F", "#{!:#{pane_in_mode}}", f"send-keys -t '%1' -H {expected_hex}"],
        )


if __name__ == "__main__":
    unittest.main()
